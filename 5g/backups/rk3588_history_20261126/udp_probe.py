"""Bounded UDP echo and fixed-socket continuity probe, JSONL raw samples."""
import argparse
import datetime
import json
from pathlib import Path
import socket
import statistics
import struct
import time

MAGIC=b'DDQN-LAB-v1:'

def now():return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat()
def server(bind,port,seconds,output,receive_log=None):
    sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);sock.bind((bind,port));sock.settimeout(.5)
    deadline=time.monotonic()+seconds;n=0
    log=None
    if receive_log:
        receive_log.parent.mkdir(parents=True,exist_ok=True)
        log=receive_log.open('x',encoding='utf8',buffering=1)
    def record(row):
        if log:log.write(json.dumps(dict(row,at=now()))+'\n')
    record({'kind':'receiver_start','t':time.monotonic(),'bind':bind,'port':port,'seconds':seconds})
    try:
        while time.monotonic()<deadline:
            try:
                data,peer=sock.recvfrom(2048)
                received=time.monotonic()
                if data.startswith(MAGIC) and len(MAGIC)+16<=len(data)<=1200:
                    seq,sent=struct.unpack('!Qd',data[len(MAGIC):len(MAGIC)+16])
                    record({'kind':'data','seq':seq,'t':received,'sender_t':sent,'source':list(peer),'bytes':len(data)})
                    sock.sendto(data,peer);n+=1
            except socket.timeout:pass
    finally:
        record({'kind':'receiver_stop','t':time.monotonic(),'received':n})
        sock.close()
        if log:log.close()
    output.parent.mkdir(parents=True,exist_ok=True);output.write_text(json.dumps({'at':now(),'echoed':n,'bind':bind,'port':port})+'\n')

def client(bind,peer,port,seconds,hz,output):
    sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);sock.bind((bind,0));sock.connect((peer,port));sock.setblocking(False)
    output.parent.mkdir(parents=True,exist_ok=True)
    started=time.monotonic();deadline=started+seconds;next_send=started;seq=0;pending={};rows=[]
    with output.open('w',encoding='utf8',buffering=1) as f:
        def record(row):rows.append(row);f.write(json.dumps(row)+'\n')
        record({'kind':'start','at':now(),'monotonic':started,'local':sock.getsockname(),'peer':[peer,port],'hz':hz,'seconds':seconds})
        while time.monotonic()<deadline or pending:
            t=time.monotonic()
            if t<deadline and t>=next_send:
                payload=MAGIC+struct.pack('!Qd',seq,t)
                try:sock.send(payload);pending[seq]=t;record({'kind':'sent','seq':seq,'t':t,'at':now()})
                except OSError as e:record({'kind':'send_error','seq':seq,'t':t,'error':str(e)})
                seq+=1
                # Skip missed slots instead of a catch-up burst hiding a stalled sender.
                next_send=max(next_send+1/hz,t+1/hz)
            while True:
                try:data=sock.recv(2048)
                except (BlockingIOError,ConnectionRefusedError):break
                if data.startswith(MAGIC) and len(data)>=len(MAGIC)+16:
                    number,sent=struct.unpack('!Qd',data[len(MAGIC):len(MAGIC)+16]);received=time.monotonic()
                    if number in pending and sent==pending[number]:pending.pop(number);record({'kind':'received','seq':number,'t':received,'rtt_ms':(received-sent)*1000,'at':now()})
            for number,sent in list(pending.items()):
                if t-sent>2:pending.pop(number);record({'kind':'timeout','seq':number,'t':t,'sent_t':sent})
            time.sleep(.001)
        sock.close()
    received=[r for r in rows if r['kind']=='received'];sent=[r for r in rows if r['kind']=='sent'];rtts=[r['rtt_ms'] for r in received]
    gaps=[b['t']-a['t'] for a,b in zip(received,received[1:])]
    report={'at':now(),'sent':len(sent),'received':len(received),'loss_fraction':1-len(received)/len(sent) if sent else None,
            'rtt_ms':{'mean':statistics.mean(rtts),'max':max(rtts)} if rtts else None,
            'max_receive_gap_ms':max(gaps)*1000 if gaps else None,'same_socket':True,'peer':[peer,port],
            'note':'Receive gap includes normal packet interval; no one-way delay claim.'}
    output.with_suffix('.summary.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('mode',choices=['server','client']);p.add_argument('--bind',required=True);p.add_argument('--peer');p.add_argument('--port',type=int,default=35888);p.add_argument('--seconds',type=float,default=90);p.add_argument('--hz',type=float,default=10);p.add_argument('--output',type=Path,required=True);p.add_argument('--receive-log',type=Path)
    a=p.parse_args()
    if not 1<=a.seconds<=300 or not 1<=a.hz<=200 or not 1024<=a.port<=65535:p.error('Bounds exceeded')
    if a.mode=='server':server(a.bind,a.port,a.seconds,a.output,a.receive_log)
    else:
        if not a.peer:p.error('--peer required')
        client(a.bind,a.peer,a.port,a.seconds,a.hz,a.output)
