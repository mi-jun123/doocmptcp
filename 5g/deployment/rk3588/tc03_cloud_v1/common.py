"""TC03 immutable records, bounded framing and receiver-time accounting (stdlib)."""
import csv
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import threading
import time
import zlib
from measurement import reference_ranges, throughput_mbps

VERSION = 1
SPLIT_PATH_READY_TIMEOUT_S = 10
HEADER = struct.Struct('!4sB3xQQQII')
MAGIC = b'TC03'
MAX_JSON = 2 * 1024 * 1024
RADIO_SENDER_IPV4 = '192.168.2.206'
RADIO_GATEWAY_IPV4 = '192.168.2.201'
GATEWAY_UPLINKS = ('wwan0', 'eth0')

def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', value):
        raise ValueError('Invalid run/pair/session identifier')
    return value

def now():
    return dict(monotonic_ns=time.monotonic_ns(), wall_ns=time.time_ns())

def boot_id():
    try:return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except OSError:return None

def write_json(path, value):
    with Path(path).open('x', encoding='utf-8') as f:
        json.dump(value, f, ensure_ascii=False, indent=2);f.write('\n')

def read_json(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
    return h.hexdigest()

class Log:
    def __init__(self,path):
        self.f=Path(path).open('x',encoding='utf-8',buffering=65536)
        self.lock=threading.Lock();self.last_flush=time.monotonic()
    def add(self,kind,**fields):
        with self.lock:
            self.f.write(json.dumps(dict(kind=kind,**now(),**fields),ensure_ascii=False,separators=(',',':'))+'\n')
            if time.monotonic()-self.last_flush>.5 or kind in ('ERROR','STOP','WARNING','WINDOW_START','WINDOW_END'):
                self.f.flush();self.last_flush=time.monotonic()
    def close(self):
        with self.lock:self.f.flush();self.f.close()

def command(argv,timeout=6):
    try:
        p=subprocess.run(argv,capture_output=True,text=True,timeout=timeout)
        return dict(argv=argv,exit=p.returncode,stdout=p.stdout,stderr=p.stderr)
    except (OSError,subprocess.TimeoutExpired) as e:return dict(argv=argv,exit=None,error=str(e))

def snapshot():
    commands={
        'addresses':['ip','-j','-4','addr'], 'routes':['ip','-j','-4','route'],
        'endpoints':['ip','mptcp','endpoint','show'],'limits':['ip','mptcp','limits','show'],
        'listeners':['ss','-lnt'],'resources':['cat','/proc/loadavg']}
    return dict(**now(),boot_id=boot_id(),commands={k:command(v) for k,v in commands.items()})

def ipv4_addresses():
    r=command(['ip','-j','-4','addr'])
    if r['exit']!=0:raise RuntimeError('IP_ADDRESS_INVENTORY_UNAVAILABLE')
    result={}
    for item in json.loads(r['stdout']):
        addresses=[x['local'] for x in item.get('addr_info',[]) if x.get('family')=='inet']
        if addresses:result[item['ifname']]=addresses
    return result

def key_bytes(local_test=False):
    value=os.environ.get('TC03_PSK')
    if value and len(value)>=16:return value.encode()
    if local_test:return b'tc03-loopback-test-only-not-a-real-credential'
    raise RuntimeError('MISSING_TC03_PSK: set a shared key of at least 16 characters in environment; never in JSON/logs')

def sign(data,key):
    raw=json.dumps(data,sort_keys=True,separators=(',',':')).encode()
    return hmac.new(key,raw,hashlib.sha256).hexdigest()

def envelope(data,key):return dict(body=data,signature=sign(data,key))

def unwrap(packet,key):
    if not isinstance(packet,dict) or not isinstance(packet.get('body'),dict):raise ValueError('Invalid authenticated message')
    if not hmac.compare_digest(str(packet.get('signature','')),sign(packet['body'],key)):raise ValueError('Authentication failed')
    return packet['body']

class JsonStream:
    def __init__(self,sock):self.sock=sock;self.buffer=bytearray()
    def send(self,value):self.sock.sendall(json.dumps(value,separators=(',',':')).encode()+b'\n')
    def receive(self):
        while b'\n' not in self.buffer:
            block=self.sock.recv(65536)
            if not block:raise EOFError('Control stream closed')
            self.buffer.extend(block)
            if len(self.buffer)>MAX_JSON:raise ValueError('Control message too large')
        line,_,tail=self.buffer.partition(b'\n');self.buffer=bytearray(tail)
        return json.loads(line)

def frame(sequence,payload,sender_ns=None):
    return HEADER.pack(MAGIC,VERSION,sequence,sequence*len(payload),sender_ns or time.monotonic_ns(),len(payload),zlib.crc32(payload)&0xffffffff)+payload

class Frames:
    def __init__(self,payload_bytes):self.buffer=bytearray();self.payload_bytes=payload_bytes
    def feed(self,data):
        self.buffer.extend(data)
        while len(self.buffer)>=HEADER.size:
            magic,version,seq,offset,sender_ns,size,crc=HEADER.unpack_from(self.buffer)
            if magic!=MAGIC or version!=VERSION or size!=self.payload_bytes:raise ValueError('Invalid frame header/length')
            if len(self.buffer)<HEADER.size+size:return
            payload=bytes(self.buffer[HEADER.size:HEADER.size+size]);del self.buffer[:HEADER.size+size]
            if zlib.crc32(payload)&0xffffffff!=crc:raise ValueError('Payload CRC mismatch')
            if offset!=seq*size:raise ValueError('Invalid logical offset')
            yield dict(sequence=seq,offset=offset,payload_bytes=size,sender_ns=sender_ns,crc32=crc)
        if len(self.buffer)>2*1024*1024:raise ValueError('Frame parser memory bound')

class Window:
    def __init__(self,warmup_s,window_s,n,*,defer_start=False):
        if not 0<=warmup_s<=30 or not 0<window_s<=60 or not isinstance(n,int) or not 1<=n<=120:raise ValueError('Invalid window/N')
        self.warmup_ns=round(warmup_s*1e9);self.duration_ns=round(window_s*1e9);self.n=n
        self.start=None;self.end=None;self.first=None;self.bins=[0]*n;self.bytes=0;self.frames=0
        self.last_sequence=-1;self.duplicates=0;self.warmup_bytes=0;self.tail_bytes=0;self.lower_witness=None
        self.defer_start=defer_start
        self.path_ready_ns=None
        self.pre_ready_bytes=0
    def start_at(self,received_ns):
        if self.start is not None or self.first is None or received_ns<self.first:
            raise ValueError('Invalid measurement window start')
        self.start=received_ns
        self.end=received_ns+self.duration_ns
    def qualify_at(self,received_ns):
        if not self.defer_start:raise ValueError('Path qualification requires a deferred window')
        self.start_at(received_ns+self.warmup_ns)
        self.path_ready_ns=received_ns
    def accept(self,record,received_ns):
        seq=record['sequence']
        if seq<=self.last_sequence:self.duplicates+=1;return 'duplicate'
        if seq!=self.last_sequence+1:raise ValueError('Application sequence gap')
        self.last_sequence=seq
        if self.first is None:
            self.first=received_ns
            if not self.defer_start:self.start_at(received_ns+self.warmup_ns)
        size=record['payload_bytes']
        if self.defer_start and self.path_ready_ns is None:
            self.pre_ready_bytes+=size;phase='pre_ready'
        elif received_ns<self.start:self.warmup_bytes+=size;phase='warmup'
        elif received_ns>=self.end:self.tail_bytes+=size;phase='tail'
        else:
            j=(received_ns-self.start)*self.n//self.duration_ns
            self.bins[j]+=size;self.bytes+=size;self.frames+=1;phase='window'
        self.lower_witness=dict(sender_ns=record['sender_ns'],sequence=seq,receiver_ns=received_ns)
        return phase
    def result(self):
        seconds=self.duration_ns/1e9;dt=seconds/self.n
        rates=[throughput_mbps(b,dt) for b in self.bins]
        result=dict(window_start_ns=self.start,window_end_ns=self.end,window_s=seconds,n=self.n,
                    subwindow_s=dt,unique_bytes=self.bytes,unique_frames=self.frames,
                    subwindows=[dict(index=i,start_ns=None if self.start is None else self.start+i*self.duration_ns//self.n,
                                     end_ns=None if self.start is None else self.start+(i+1)*self.duration_ns//self.n,
                                     unique_bytes=b,mbps=rates[i]) for i,b in enumerate(self.bins)],
                    average_mbps=throughput_mbps(self.bytes,seconds),
                    subwindow_mean_mbps=sum(r/self.n for r in rates) if all(r is not None for r in rates) else None,
                    bytes_conserved=sum(self.bins)==self.bytes,duplicates=self.duplicates,
                    warmup_bytes=self.warmup_bytes,observed_tail_bytes=self.tail_bytes)
        if self.defer_start:
            result.update(first_frame_ns=self.first,path_ready_ns=self.path_ready_ns,
                          pre_ready_bytes=self.pre_ready_bytes,
                          pre_ready_s=(self.path_ready_ns-self.first)/1e9 if self.path_ready_ns is not None else None)
        return result

def split_warmup_matches(window,warmup_s):
    # Original zero-warmup archives have no path_ready_ns.
    if warmup_s==0:return True
    first=window.get('first_frame_ns');ready=window.get('path_ready_ns');start=window.get('window_start_ns')
    return (all(type(value) is int for value in (first,ready,start))
            and 0<=ready-first<SPLIT_PATH_READY_TIMEOUT_S*1_000_000_000
            and start-ready==warmup_s*1_000_000_000)

def create_window(profile,warmup_s,window_s,n):
    window=Window(warmup_s,window_s,n,defer_start=profile=='split')
    if profile=='formal' and (warmup_s!=10 or window_s!=60 or n not in (5,10)):
        raise ValueError('Formal profile requires 10s warmup, 60s window, N=5 or 10')
    if profile=='split' and (warmup_s not in (0,10) or window_s!=60 or n not in (5,10)):
        raise ValueError('Split profile requires 0s or 10s fixed warmup, 60s window, N=5 or 10')
    return window

def csv_rows(path,rows,fields):
    with Path(path).open('x',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');w.writeheader();w.writerows(rows)

def validate_config(c):
    from sender_devices import sender_id
    sender_id(c)
    from supply import io_settings
    from auto_plan import settings as auto_settings
    io_settings(c)
    auto_settings(c)
    reference_ranges(c)
    if 'gateway_uplink' in c and c['gateway_uplink'] not in GATEWAY_UPLINKS:
        raise ValueError('201 uplink must be wwan0 or eth0')
    for k in ('run_id','pair_id'):identifier(c[k])
    ipaddress.IPv4Address(c['server_ipv4'])
    if not 1024<=c['server_port']<=65535:raise ValueError('Use a dedicated test port >=1024')
    create_window(c.get('profile','formal'),c.get('warmup_s',10),c.get('window_s',60),c.get('n',10))
    if not 256<=c.get('payload_bytes',16384)<=1024*1024:raise ValueError('Invalid payload size')
    if c.get('transport','mptcp')!='mptcp' and not c.get('local_test'):raise ValueError('TCP allowed only in explicit loopback tests')
    if c.get('local_test') and not ipaddress.ip_address(c['server_ipv4']).is_loopback:raise ValueError('local_test requires loopback destination')
    if any(k for k in c if re.search(r'password|secret|token|private_key|psk',k,re.I)):raise ValueError('Credentials belong in environment, not JSON')
    if c.get('max_mbps') is not None and not 0<c['max_mbps']<=10000:raise ValueError('Invalid source rate limit')
    if not .05<=c.get('sample_s',.5)<=5:raise ValueError('sample_s must be 0.05..5 seconds')
    if isinstance(c.get('mode_settle_s',20),bool) or not isinstance(c.get('mode_settle_s',20),(int,float)) or not 1<=c.get('mode_settle_s',20)<=30:raise ValueError('mode_settle_s must be 1..30 seconds')
    if isinstance(c.get('close_timeout_s',10),bool) or not isinstance(c.get('close_timeout_s',10),(int,float)) or not 1<=c.get('close_timeout_s',10)<=15:raise ValueError('close_timeout_s must be 1..15 seconds')
    modes=c.get('modes',['A','B','C'])
    if not modes or len(set(modes))!=len(modes) or any(m not in ('A','B','C') for m in modes):raise ValueError('Invalid mode order')
    if c.get('source',{}).get('kind')=='file' and not c['source'].get('path'):raise ValueError('Missing input path')
    interfaces=c.get('interfaces',{'5g':'wwan0','radio':'eth1'})
    if set(interfaces)!=set(('5g','radio')) or any(not isinstance(v,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,15}',v) for v in interfaces.values()):raise ValueError('Invalid interface mapping')
    if not c.get('local_test') and len(set(interfaces.values()))!=2:raise ValueError('Two distinct physical interfaces required')
    if c.get('reverse_fixed') is not None:
        from reverse_fixed import validate_config as validate_reverse
        validate_reverse(c)
    return c
