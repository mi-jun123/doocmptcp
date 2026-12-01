"""600-second independent RX201 cellular observation; no configuration writes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime
import json
from pathlib import Path
import re
import signal
import socket
import struct
import subprocess
import threading
import time


def command(argv,timeout=3):
    try:
        p=subprocess.run(argv,capture_output=True,text=True,timeout=timeout)
        return dict(exit=p.returncode,stdout=p.stdout.strip(),stderr=p.stderr.strip())
    except Exception as exc:return dict(exit=None,stdout='',stderr=repr(exc))


def ping(iface,target):
    out=command(['ping','-n','-I',iface,'-c','1','-W','1',target],2)
    m=re.search(r'time[=<]([\d.]+) ms',out['stdout'])
    return dict(target=target,interface=iface,success=out['exit']==0,rtt_ms=float(m.group(1)) if m else None,raw=out)


def dns(target):
    sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
    result=dict(target=target,interface='wwan0',test='dns',success=False)
    try:
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b'wwan0\0');sock.settimeout(1.5)
        data=struct.pack('!HHHHHH',2028,0x100,1,0,0,0)+b'\x07example\x03com\0'+struct.pack('!HH',1,1)
        start=time.monotonic();sock.sendto(data,(target,53));packet,source=sock.recvfrom(2048)
        result.update(elapsed_ms=(time.monotonic()-start)*1000,response_bytes=len(packet))
        if len(packet)>=12:
            header=struct.unpack('!HHHHHH',packet[:12]);result.update(rcode=header[1]&15,answers=header[3])
            result['success']=source==(target,53) and header[0]==2028 and result['rcode']==0 and header[3]>0
    except Exception as exc:result['error']=repr(exc)
    finally:sock.close()
    return result


def tcp():
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    result=dict(target='223.5.5.5:443',test='tcp_connect',interface='wwan0',success=False)
    try:
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b'wwan0\0');sock.settimeout(1.5)
        start=time.monotonic();sock.connect(('223.5.5.5',443));result.update(success=True,elapsed_ms=(time.monotonic()-start)*1000)
    except Exception as exc:result['error']=repr(exc)
    finally:sock.close()
    return result


def run(output,at_source):
    stop=[False]
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:stop.__setitem__(0,True))
    (output/'cellular_pid.json').write_text(json.dumps(dict(pid=__import__('os').getpid(),output=str(output))))
    start_wait=time.monotonic()
    while not stop[0] and time.monotonic()-start_wait<20 and not (output/'go.json').exists():time.sleep(.05)
    if not (output/'go.json').exists():raise RuntimeError('No controller go marker')
    start=time.monotonic()+1
    log=(output/'cellular.jsonl').open('x',buffering=1)
    rf=(output/'radio_frequency.jsonl').open('x',buffering=1)
    def emit(row):log.write(json.dumps(row)+'\n')
    def sample_rf(index):
        result=command(['python3','-B',str(at_source)],timeout=35)
        rf.write(json.dumps(dict(index=index,t=time.monotonic(),elapsed_s=time.monotonic()-start,raw=result))+'\n')
    initial=command(['ip','-j','-4','route','show','table','main'])
    emit(dict(kind='start',utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),business_start=start,routes=initial))
    index=0;count=0
    with ThreadPoolExecutor(max_workers=8) as pool, ThreadPoolExecutor(max_workers=1) as rfpool:
        last_rf=None
        while not stop[0] and time.monotonic()<start+600:
            wait=start+index*5-time.monotonic()
            if wait>0:time.sleep(wait)
            if time.monotonic()>=start+600:break
            now=time.monotonic()
            row=dict(kind='sample',index=index,t=now,elapsed_s=now-start,utc=datetime.datetime.now(datetime.timezone.utc).isoformat())
            jobs=[pool.submit(ping,iface,target) for iface,target in [('wwan0','47.102.118.202'),('wwan0','223.5.5.5'),('wg0','10.0.0.1')]]
            dns_jobs=[pool.submit(dns,target) for target in ('112.4.12.200','112.4.1.36','223.5.5.5')] if index%2==0 else []
            tcp_job=pool.submit(tcp) if index%2==0 else None
            row['services']=command(['systemctl','is-active','ec20','wg-quick@wg0'])
            row['handshakes']=command(['wg','show','wg0','latest-handshakes'])
            row['endpoint_route']=command(['ip','-j','-4','route','get','47.102.118.202'])
            row['wwan_address']=command(['ip','-j','-4','addr','show','dev','wwan0'])
            row['pings']=[j.result() for j in jobs]
            row['dns']=[j.result() for j in dns_jobs]
            row['tcp']=tcp_job.result() if tcp_job else None
            if index%6==0:
                row['https_default_resolver']=command(['curl','-4','-I','-sS','--interface','wwan0','--connect-timeout','2','--max-time','3','https://www.baidu.com'],timeout=4)
            if index%12==0 and (last_rf is None or last_rf.done()):last_rf=rfpool.submit(sample_rf,index)
            emit(row);count+=1;(output/'cellular_status.json').write_text(json.dumps(row))
            index=max(index+1,int((time.monotonic()-start)//5)+1)
        if not stop[0]:time.sleep(max(0,start+600-time.monotonic()))
    after=command(['ip','-j','-4','route','show','table','main'])
    end=dict(kind='stop',status='SIGNAL_STOPPED' if stop[0] else 'DURATION_COMPLETE',elapsed_s=time.monotonic()-start,samples=count,next_index=index,
             utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),routes=after,routes_unchanged=initial==after)
    emit(end);log.close();rf.close()
    (output/'cellular_summary.json').write_text(json.dumps(end,indent=2)+'\n')
    return 0 if end['status']=='DURATION_COMPLETE' else 2


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True);p.add_argument('--at-source',type=Path,required=True)
    a=p.parse_args();raise SystemExit(run(a.output,a.at_source))
