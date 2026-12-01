"""IPv4 TCP/MPTCP header evidence, including a receiver fallback for Linux 5.15."""
import hashlib
import socket
import struct
import threading
import time
from pathlib import Path
from common import Log,RADIO_SENDER_IPV4,now

ETH_P_ALL = 0x0003
SO_RCVBUFFORCE = 33  # Linux socket option scoped to this capture socket.
CAPTURE_RECEIVE_BUFFER = 16 * 1024 * 1024

def decode_tcp(data):
    if len(data)<40 or data[0]>>4!=4 or data[9]!=6:return None
    ihl=(data[0]&15)*4
    if ihl<20 or len(data)<ihl+20 or struct.unpack_from('!H',data,6)[0]&0x3fff:return None
    size=struct.unpack_from('!H',data,2)[0];sport,dport,seq,ack=struct.unpack_from('!HHII',data,ihl)
    thl=(data[ihl+12]>>4)*4
    if thl<20 or len(data)<ihl+thl:return None
    result=dict(source=socket.inet_ntoa(data[12:16]),destination=socket.inet_ntoa(data[16:20]),
                sport=sport,dport=dport,seq=seq,ack=ack,flags=data[ihl+13],payload_bytes=max(0,size-ihl-thl),options=[])
    pos=ihl+20
    while pos<ihl+thl:
        kind=data[pos]
        if kind==0:break
        if kind==1:pos+=1;continue
        if pos+1>=ihl+thl:break
        length=data[pos+1]
        if length<2 or pos+length>ihl+thl:break
        opt=data[pos:pos+length]
        if kind==30 and length>=4:
            subtype=opt[2]>>4
            item=dict(subtype=subtype,length=length,raw_hex=opt.hex())
            if subtype==0:
                item['version']=opt[2]&15
                if length>=12:item['sender_key']=opt[4:12].hex()
                if length>=20:item['receiver_key']=opt[12:20].hex()
            if subtype==1 and result['flags']&2 and not result['flags']&16 and length>=12:
                item['receiver_token']=int.from_bytes(opt[4:8],'big')
                item['sender_address_id']=opt[3]
            result['options'].append(item)
        pos+=length
    return result

def key_token(key_hex,version):
    algorithm=hashlib.sha256 if version==1 else hashlib.sha1
    return int.from_bytes(algorithm(bytes.fromhex(key_hex)).digest()[:4],'big')

class ForwardProof:
    def __init__(self,source,ingress,uplink):
        self.source=source;self.ingress=ingress;self.uplink=uplink;self.pending={};self.results={};self.context={};self.overflow=0
    def set_context(self,message):self.context={k:message.get(k) for k in ('session_id','mode','kind','pair_id')}
    def add(self,row,iface,direction):
        session=self.context.get('session_id')
        if not session or row['payload_bytes']<=0:return
        side='in' if iface==self.ingress and direction=='in' and row['source']==self.source else 'out' if iface==self.uplink and direction=='out' else None
        if side is None:return
        signature=(session,row['destination'],row['dport'],row['seq'],row['ack'],row['flags'],row['payload_bytes'],tuple(o['raw_hex'] for o in row['options']))
        counts=self.pending.setdefault(signature,{'in':0,'out':0});counts[side]+=1
        if counts['in'] and counts['out']:
            counts['in']-=1;counts['out']-=1
            r=self.results.setdefault(session,dict(mode=self.context.get('mode'),matched_upload_packets=0,matched_tcp_payload_bytes=0))
            r['matched_upload_packets']+=1;r['matched_tcp_payload_bytes']+=row['payload_bytes']
            if not counts['in'] and not counts['out']:del self.pending[signature]
        if len(self.pending)>4096:self.pending.pop(next(iter(self.pending)));self.overflow+=1

class HeaderObserver:
    def __init__(self,folder,port,gateway_server=None,gateway_uplink=None,gateway_source=RADIO_SENDER_IPV4,capture_interface=None):
        self.port=port;self.log=Log(Path(folder)/'mptcp_packets.jsonl');self.events={};self.lock=threading.Lock()
        self.gateway_server=gateway_server
        self.capture_interface=capture_interface
        self.forward=ForwardProof(gateway_source,'eth1',gateway_uplink) if gateway_server else None
        self.stop=threading.Event();self.error=None;self.drops=0;self.packets=0
        self.sock=socket.socket(socket.AF_PACKET,socket.SOCK_DGRAM,socket.htons(ETH_P_ALL))
        try:
            if capture_interface is not None:
                self.sock.bind((capture_interface, ETH_P_ALL))
            try:
                self.sock.setsockopt(socket.SOL_SOCKET, SO_RCVBUFFORCE, CAPTURE_RECEIVE_BUFFER)
            except OSError:
                self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, CAPTURE_RECEIVE_BUFFER)
            self.receive_buffer_bytes=self.sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
            self.sock.settimeout(.1)
        except OSError:
            self.sock.close()
            self.log.close()
            raise
        self.pcap=(Path(folder)/'tcp_headers.pcap').open('xb',buffering=1024*1024)
        self.pcap.write(struct.pack('<IHHIIII',0xa1b2c3d4,2,4,0,0,256,101))
        self.thread=threading.Thread(target=self.loop,daemon=True)
    def start(self):self.thread.start();return self
    def ingest(self,row,incoming,interface=None):
        key=(row['source'],row['sport'],row['destination'],row['dport']) if incoming else (row['destination'],row['dport'],row['source'],row['sport'])
        with self.lock:
            state=self.events.setdefault(key,dict(key=key,token=None,capable_synack=False,capable_confirmed=False,join_confirmed=False,incoming_payload_bytes=0))
            if incoming and interface is not None:state['incoming_interface']=interface
            for opt in row['options']:
                if opt['subtype']==0:
                    if not incoming and row['flags']&2 and row['flags']&16 and 'sender_key' in opt:
                        state['token']=key_token(opt['sender_key'],opt['version']);state['capable_synack']=True
                    if incoming and not row['flags']&2 and 'receiver_key' in opt:
                        token=key_token(opt['receiver_key'],opt['version'])
                        if state['token']==token and state['capable_synack']:state['capable_confirmed']=True
                elif opt['subtype']==1:
                    if 'receiver_token' in opt:state['token']=opt['receiver_token']
                    if incoming and 'sender_address_id' in opt:state['sender_address_id']=opt['sender_address_id']
                    if incoming and not row['flags']&2 and opt['length']==24:state['join_confirmed']=True
            if incoming:state['incoming_payload_bytes']+=row['payload_bytes']
    def loop(self):
        try:
            while not self.stop.is_set():
                try:data,address=self.sock.recvfrom(256)
                except socket.timeout:continue
                if self.capture_interface is not None and address[0]!=self.capture_interface:continue
                row=decode_tcp(data)
                if not row or self.port not in (row['sport'],row['dport']):continue
                if self.gateway_server:
                    if not (row['destination']==self.gateway_server and row['dport']==self.port or row['source']==self.gateway_server and row['sport']==self.port):continue
                    direction='out' if address[2]==4 else 'in'
                    with self.lock:
                        if row['destination']==self.gateway_server:self.forward.add(row,address[0],direction)
                        context=dict(self.forward.context)
                    self.log.add('FORWARD_HEADER',interface=address[0],direction=direction,context=context,packet=row)
                    wall=time.time_ns();self.packets+=1
                    self.pcap.write(struct.pack('<IIII',wall//10**9,(wall%10**9)//1000,len(data),struct.unpack_from('!H',data,2)[0])+data)
                    continue
                incoming=row['dport']==self.port and address[2]!=4
                outgoing=row['sport']==self.port and address[2]==4
                if not (incoming or outgoing):continue
                stamp=now();self.ingest(row,incoming,address[0]);self.packets+=1
                self.log.add('TCP_HEADER',interface=address[0],direction='in' if incoming else 'out',packet=row)
                wall=stamp['wall_ns'];original=struct.unpack_from('!H',data,2)[0]
                self.pcap.write(struct.pack('<IIII',wall//10**9,(wall%10**9)//1000,len(data),original)+data)
        except BaseException as e:self.error=str(e)
    def snapshot_for(self,sock):
        peer,local=sock.getpeername(),sock.getsockname();key=(peer[0],peer[1],local[0],local[1])
        with self.lock:
            first=self.events.get(key,{})
            token=first.get('token')
            rows=[dict(v) for v in self.events.values() if token is not None and v['token']==token]
        try:
            received,dropped=struct.unpack('=II',self.sock.getsockopt(263,6,8));self.drops+=dropped
        except OSError:pass
        return dict(primary_key=key,token=token,capable_confirmed=first.get('capable_confirmed',False),
                    flows=rows,capture_drops=self.drops,capture_error=self.error,
                    capture_receive_buffer_bytes=self.receive_buffer_bytes,
                    byte_basis='observed TCP payload including retransmissions and framing; not application goodput')
    def close(self):
        self.stop.set();self.thread.join(timeout=2);self.sock.close();self.pcap.flush();self.pcap.close();self.log.close()
    def set_context(self,message):
        with self.lock:
            if self.forward:self.forward.set_context(message)
    def forward_result(self):
        with self.lock:
            try:
                _,dropped=struct.unpack('=II',self.sock.getsockopt(263,6,8));self.drops+=dropped
            except OSError:pass
            return dict(sessions=dict(self.forward.results) if self.forward else {},capture_drops=self.drops,
                        capture_receive_buffer_bytes=self.receive_buffer_bytes,
                        capture_error=self.error,signature_cache_overflow=self.forward.overflow if self.forward else 0,
                        matching='same TCP sequence/ACK/length/options before and after NAT; source port may be translated',
                        limitation='GRO/GSO or loss can prevent exact packet matching; unmatched packets are not invented')
