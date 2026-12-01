"""Six supplementary explicit-DNS HTTPS probes during the existing observation."""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import sys

BASE=Path(__file__).resolve().parent
sys.path.insert(0,str(BASE.parent/'event_trace_201_v1'))
from remote201 import Boards,HOSTS,ROOT,save,stamp


def main(run_id):
    output=ROOT/'experiments/new_runs/rk3588'/run_id/'https_supplement'
    output.mkdir(parents=True,exist_ok=False)
    source=r'''import socket,struct,json,time,subprocess,pathlib
name='www.baidu.com';start=time.monotonic()
def skip(data,pos):
 while True:
  n=data[pos];pos+=1
  if n==0:return pos
  if n&192==192:return pos+1
  pos+=n
print(json.dumps({'kind':'start','t':start,'resolv_conf':pathlib.Path('/etc/resolv.conf').read_text(),'queries':6,'interval_s':30}),flush=True)
for i in range(6):
 time.sleep(max(0,start+i*30-time.monotonic()))
 record={'kind':'probe','index':i,'t':time.monotonic(),'dns':[]};addresses=[]
 for server in ('112.4.12.200','112.4.1.36'):
  row={'server':server,'answers':[]}
  try:
   packet=struct.pack('!6H',2028+i,256,1,0,0,0)+b''.join(bytes([len(x)])+x.encode() for x in name.split('.'))+b'\0'+struct.pack('!HH',1,1)
   with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as s:
    s.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b'wwan0\0');s.settimeout(1.5);s.sendto(packet,(server,53));data,peer=s.recvfrom(4096)
   ident,flags,nq,na,_,_=struct.unpack_from('!6H',data);assert ident==2028+i and peer[0]==server and flags&32768
   pos=12;row['rcode']=flags&15
   for _ in range(nq):pos=skip(data,pos)+4
   for _ in range(na):
    pos=skip(data,pos);kind,cls,ttl,size=struct.unpack_from('!HHIH',data,pos);pos+=10
    if kind==1 and cls==1 and size==4:row['answers'].append(socket.inet_ntoa(data[pos:pos+4]))
    pos+=size
   addresses.extend(row['answers'])
  except Exception as exc:row['error']=repr(exc)
  record['dns'].append(row)
 if addresses:
  p=subprocess.run(['curl','-4','-I','-sS','--interface','wwan0','--resolve',name+':443:'+addresses[0],'--connect-timeout','2','--max-time','3','https://'+name],capture_output=True,text=True,timeout=4)
  record['https']={'exit':p.returncode,'stdout':p.stdout,'stderr':p.stderr,'resolved_address':addresses[0]}
 else:record['https']=None
 print(json.dumps(record),flush=True)
print(json.dumps({'kind':'stop','t':time.monotonic(),'duration_s':time.monotonic()-start}),flush=True)'''
    (output/'remote_source.py').write_text(source+'\n',encoding='utf-8')
    password=os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('SSH password: ')
    ssh=Boards.connect(HOSTS['peer'],password)
    metadata=dict(at=stamp(),host=HOSTS['peer'],supplementary_not_full_600_seconds=True)
    try:
        stdin,stdout,stderr=ssh.exec_command('sudo -n timeout 200 python3 -u -',timeout=210)
        stdin.write(source);stdin.flush();stdin.channel.shutdown_write()
        with (output/'samples.jsonl').open('x',encoding='utf-8') as f:
            for line in stdout:
                f.write(line);f.flush();r=json.loads(line)
                if r['kind']=='probe':print(json.dumps(dict(index=r['index'],exit=r['https']['exit'] if r['https'] else None)),flush=True)
        metadata.update(exit=stdout.channel.recv_exit_status(),stderr=stderr.read().decode(errors='replace'))
    except Exception as exc:metadata['error']=repr(exc)
    finally:
        ssh.close();password=None;save(output/'transport.json',metadata)
    return 0 if metadata.get('exit')==0 else 2


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-id',required=True);a=p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',a.run_id):p.error('Invalid run ID')
    raise SystemExit(main(a.run_id))
