"""Finite read-only 201 interface sampler with authenticated sender markers."""
import argparse,json,signal,socket,threading,time
from pathlib import Path
from common import Log,key_bytes,read_json,unwrap,write_json
from monitor import sample

def accept_marker(packet,key,run_id,seen):
    try:msg=unwrap(json.loads(packet),key)
    except (ValueError,TypeError,KeyError):return None
    if msg.get('run_id')!=run_id or msg.get('flow') not in ('5g','radio') or msg.get('kind') not in ('WINDOW_START','WINDOW_END'):return None
    token=(msg['flow'],msg['kind'])
    if token in seen:return None
    seen.add(token);return msg

def observe(config,output):
    folder=Path(output);folder.mkdir(parents=True,exist_ok=False)
    stop=threading.Event();signal.signal(signal.SIGTERM,lambda *_:stop.set())
    key=key_bytes(config.get('local_test',False));log=Log(folder/'interfaces.jsonl');seen=set();markers=[]
    sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);sock.bind((config['gateway_ipv4'],config['gateway_observer_port']));sock.settimeout(.1)
    write_json(folder/'ready.json',dict(pid=__import__('os').getpid(),bind=sock.getsockname(),max_seconds=130))
    deadline=time.monotonic()+130;next_sample=0;count=0
    try:
        while time.monotonic()<deadline and not stop.is_set():
            if time.monotonic()>=next_sample:
                log.add('SAMPLE',sample=sample(['eth1','wwan0']));count+=1;next_sample=time.monotonic()+.5
            try:data,peer=sock.recvfrom(8192)
            except socket.timeout:continue
            if peer[0]!='192.168.1.206':continue
            msg=accept_marker(data,key,config['run_id'],seen)
            if msg:
                row=dict(message=msg,peer=peer,received_ns=time.monotonic_ns(),sample=sample(['eth1','wwan0']))
                markers.append(row);log.add('MARKER',**row)
    finally:
        log.add('SAMPLE',sample=sample(['eth1','wwan0']));log.close();sock.close()
        write_json(folder/'result.json',dict(run_id=config['run_id'],markers=markers,periodic_samples=count,
                    stopped='signal' if stop.is_set() else 'finite_deadline',role='201_readonly_interface_monitor'))
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',required=True);p.add_argument('--output',required=True);a=p.parse_args()
    observe(read_json(a.config),a.output)
