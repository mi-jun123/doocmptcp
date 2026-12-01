"""Bounded, read-only radio checks; each board can fail independently."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import time

import paramiko
from ack_switch_v2.remote import Boards, Verify, save, stamp


REMOTE_SOURCE = r'''
import json, os, pathlib, subprocess, time
def command(args, timeout=8):
 try:
  p=subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                   env=dict(os.environ, LC_ALL='C'))
  return dict(argv=args, exit=p.returncode, stdout=p.stdout, stderr=p.stderr)
 except Exception as e: return dict(argv=args, exit=None, error=type(e).__name__+': '+str(e))
def interface():
 base=pathlib.Path('/sys/class/net/eth1')
 result={'at_monotonic':time.monotonic(), 'exists':base.exists(),
         'device_path':str((base/'device').resolve()) if base.exists() else None}
 for name in ('ifindex','carrier','operstate','address'):
  try: result[name]=(base/name).read_text().strip()
  except OSError: result[name]=None
 return result
def snapshot():
 commands={
  'addresses':['ip','-j','-4','addr'],
  'links':['ip','-j','-s','link'],
  'routes':['ip','-j','-4','route','show','table','main'],
  'radio_route':['ip','-j','-4','route','get',TARGET],
  'neighbors':['ip','-j','neigh','show','dev','eth1'],
  'usb':['lsusb'],
  'kernel':['sudo','-n','dmesg'],
 }
 result={'at_unix':time.time(),'uptime':pathlib.Path('/proc/uptime').read_text(),
         'eth1':interface(),'commands':{k:command(v) for k,v in commands.items()}}
 kernel=result['commands']['kernel']
 if 'stdout' in kernel:
  kernel['stdout']='\n'.join(x for x in kernel['stdout'].splitlines()
   if any(w in x.lower() for w in ('usb','rndis','eth1','disconnect','error -')))[-40000:]
 return result
result={'target':TARGET,'interface':'eth1','before':snapshot(),'samples':[]}
args=['ping','-4','-n','-D','-I','eth1','-c','200','-i','0.1','-W','1','-w','25',TARGET]
started=time.monotonic()
p=subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                   env=dict(os.environ,LC_ALL='C'))
while p.poll() is None and time.monotonic()-started<28:
 result['samples'].append(interface());time.sleep(.2)
if p.poll() is None: p.kill()
out,err=p.communicate(timeout=3)
result['ping']={'argv':args,'exit':p.returncode,'stdout':out,'stderr':err,
                'elapsed_s':time.monotonic()-started}
result['after']=snapshot()
print(json.dumps(result))
'''


def collect(client, target):
    source = REMOTE_SOURCE.replace('TARGET', repr(target))
    stdin, stdout, stderr = client.exec_command('python3 -c ' + shlex.quote(source), timeout=50)
    stdin.close()
    out, err = stdout.read().decode(), stderr.read().decode()
    code = stdout.channel.recv_exit_status()
    if code:
        raise RuntimeError(f'remote exit {code}: {err}')
    result = json.loads(out)
    result['ssh_stderr'] = err
    raw = result['ping']['stdout']
    counts = re.search(r'(\d+) packets transmitted, (\d+) received', raw)
    rtt = re.search(r'rtt min/avg/max/mdev = ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+)', raw)
    result['summary'] = {
        'transmitted': int(counts[1]) if counts else None,
        'received': int(counts[2]) if counts else None,
        'rtt_ms': dict(zip(('min','avg','max','mdev'),map(float,rtt.groups()))) if rtt else None,
        'interface_changed_during_samples': len({json.dumps({k:v for k,v in x.items() if k != 'at_monotonic'},sort_keys=True) for x in result['samples']})>1,
        'main_routes_unchanged': result['before']['commands']['routes'].get('stdout') == result['after']['commands']['routes'].get('stdout'),
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    password = os.environ['RK3588_SSH_PASSWORD']
    clients, connections = {}, {}
    manifest = {'started_at':stamp(),'route_changes_performed':False,'model':None,
                'sources':{str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in (Path(__file__),Path(__file__).parent/'ack_switch_v2/remote.py')},
                'connections':connections}
    save(args.output/'manifest.json',manifest)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs={role:pool.submit(Boards.connect,host,password) for role,host in
                  {'client':'192.168.50.206','peer':'192.168.50.204'}.items()}
            for role,job in jobs.items():
                try:
                    clients[role]=job.result();connections[role]={'path':'management','connected':True}
                except Exception as e:
                    connections[role]={'path':'management','connected':False,'error':type(e).__name__+': '+str(e)}
        if 'peer' not in clients and 'client' in clients:
            try:
                channel=clients['client'].get_transport().open_channel('direct-tcpip',('192.168.1.204',22),('192.168.1.206',0),timeout=5)
                peer=paramiko.SSHClient();peer.set_missing_host_key_policy(Verify())
                try:
                    peer.connect('192.168.1.204',sock=channel,username='firefly',password=password,
                                 timeout=5,banner_timeout=5,auth_timeout=5,look_for_keys=False,allow_agent=False)
                except Exception:
                    peer.close();channel.close();raise
                clients['peer']=peer
                connections['peer']['radio_fallback']={'connected':True,'via':'206 SSH direct-tcpip to 192.168.1.204:22'}
            except Exception as e:
                connections['peer']['radio_fallback']={'connected':False,'error':type(e).__name__+': '+str(e)}
        save(args.output/'manifest.json',manifest)
        print(json.dumps(connections),flush=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs={role:pool.submit(collect,client,'192.168.1.204' if role=='client' else '192.168.1.206') for role,client in clients.items()}
            for role,job in jobs.items():
                try:
                    result=job.result();save(args.output/(role+'.json'),result)
                    print(role,json.dumps(result['summary']),flush=True)
                except Exception as e:
                    save(args.output/(role+'_error.json'),{'at':stamp(),'error':type(e).__name__+': '+str(e)})
                    print(role,type(e).__name__,str(e),flush=True)
    finally:
        for client in clients.values(): client.close()
        manifest['finished_at']=stamp();save(args.output/'manifest.json',manifest)


if __name__ == '__main__':
    main()
