"""Host orchestrator: deploy to both authorized boards and run a bounded pilot.

Run from a host with Paramiko. Password is read with getpass and never saved.
This forced-route pilot is a network baseline, not live DDQN policy validation.
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import datetime
import getpass
import hashlib
import json
import os
from pathlib import Path
import shlex
import time
import paramiko

BASE=Path(__file__).resolve().parent
ROOT=BASE.parents[1]
REMOTE='/home/firefly/5g-ddqn-lab'
KEY='SHA256:YGej878YoTOys8JiIjWoY1BlI4UeWVoPvzXsbjuObUc'
HOSTS={'client':'192.168.50.206','peer':'192.168.50.204'}
FILES=['inference.py','network_lab.py','overlay_route.py','udp_probe.py','capture_headers.py','collect_final_state.py','board.json','models/legacy_online.npz','models/legacy_online.json']

def stamp():return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat()
def write(path,obj):path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
def say(text):print(text,flush=True)

class Verify(paramiko.MissingHostKeyPolicy):
    def missing_host_key(self,client,hostname,key):
        actual='SHA256:'+base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')
        if actual!=KEY:raise RuntimeError('Unexpected host key: '+hostname)
        client._host_keys.add(hostname,key.get_name(),key)

class Pilot:
    def __init__(self,run,password,handover=False,collect=False):
        self.run=run;self.out=ROOT/'experiments/new_runs/rk3588'/run
        if collect:
            previous=json.loads((self.out/'orchestration.json').read_text(encoding='utf8'))
            handover=previous.get('profile')=='handover_200ms'
        else:self.out.mkdir(parents=True,exist_ok=False)
        self.clients={};self.log=[];self.leases=[];self.handover=handover
        if collect:self.log=previous['events']
        try:
            for role,host in HOSTS.items():
                c=paramiko.SSHClient();self.clients[role]=c;c.set_missing_host_key_policy(Verify());c.connect(host,username='firefly',password=password,allow_agent=False,look_for_keys=False,timeout=12);c.get_transport().set_keepalive(20)
        except Exception:
            self.save()
            for c in self.clients.values():c.close()
            raise
        self.save()
    def save(self):write(self.out/'orchestration.json',{'run_id':self.run,'updated_at':stamp(),'controller':'forced_schedule','profile':'handover_200ms' if self.handover else 'pilot','events':self.log})
    def exec(self,role,cmd,timeout=30,check=True):
        start=time.monotonic();stdin,out,err=self.clients[role].exec_command(cmd,timeout=timeout);stdin.close()
        stdout=out.read().decode('utf8',errors='replace');stderr=err.read().decode('utf8',errors='replace');code=out.channel.recv_exit_status()
        event={'role':role,'host':HOSTS[role],'at':stamp(),'command':cmd,'exit':code,'stdout':stdout,'stderr':stderr,'duration_s':time.monotonic()-start}
        self.log.append(event)
        if check and code:raise RuntimeError(json.dumps(event,ensure_ascii=False))
        return event
    def both(self,cmds,check=True):
        with ThreadPoolExecutor(max_workers=2) as pool:return list(pool.map(lambda role:self.exec(role,cmds[role],check=check),HOSTS))
    def get(self,role,rel,local):
        with self.clients[role].open_sftp() as sftp:
            local.parent.mkdir(parents=True,exist_ok=True);sftp.get(REMOTE+'/'+rel,str(local))
    def deploy(self):
        for role,c in self.clients.items():
            self.exec(role,f'mkdir -p {REMOTE}/models {REMOTE}/runs/{self.run}')
            with c.open_sftp() as sftp:
                for name in FILES:sftp.put(str(BASE/name),REMOTE+'/'+name)
            self.exec(role,"cd "+REMOTE+" && python3 -c "+shlex.quote("import hashlib,json,pathlib; print(json.dumps({p:hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest() for p in "+repr(FILES)+"}))"))
        write(self.out/'deployment_manifest.json',{'at':stamp(),'remote_root':REMOTE,'files':{n:hashlib.sha256((BASE/n).read_bytes()).hexdigest() for n in FILES},'hosts':HOSTS,'credentials_saved':False})
        sources=FILES+['run_experiment.py','analyze_run.py','analyze_handover.py','tests/test_runtime.py','tests/test_handover.py']
        for name in sources:
            target=self.out/'source_snapshot'/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes((BASE/name).read_bytes())
        write(self.out/'source_manifest.json',{n:hashlib.sha256((BASE/n).read_bytes()).hexdigest() for n in sources})
        say('Deployed isolated runtime and model to both boards; hashes collected.')
    def start_leases(self):
        for role in HOSTS:
            self.exec(role,f'cd {REMOTE} && sudo -n python3 overlay_route.py start --role {role} --run {self.run} --seconds 150');self.leases.append(role)
    def select(self,mode):
        events=self.both({r:f'cd {REMOTE} && sudo -n python3 overlay_route.py select --role {r} --run {self.run} --mode {mode}' for r in HOSTS})
        self.save();say(f'{stamp()} selected {mode} on both boards')
        return events
    def background(self,role,argv,log):
        script="import subprocess; f=open("+repr(REMOTE+'/'+log)+",'wb'); p=subprocess.Popen("+repr(argv)+",cwd="+repr(REMOTE)+",stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,start_new_session=True,close_fds=True); print(p.pid)"
        return self.exec(role,'python3 -c '+shlex.quote(script),timeout=10)
    def run_pilot(self):
        hz=100 if self.handover else 10
        schedule=[(i*2,'radio' if i%2 else '5g') for i in range(21)] if self.handover else [(0,'5g'),(8,'radio'),(16,'5g'),(24,'radio'),(32,'5g')]
        duration=46 if self.handover else 44
        self.deploy()
        self.exec('client',f'cd {REMOTE} && OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python3 inference.py --model models/legacy_online.npz --benchmark 1000 --output runs/{self.run}/inference.json')
        self.exec('client',f'cd {REMOTE} && python3 network_lab.py baseline --count 5 --output runs/{self.run}/baseline',timeout=30)
        self.start_leases()
        self.background('peer',['python3','-u','udp_probe.py','server','--bind','10.0.0.2','--seconds','55','--output',f'runs/{self.run}/server.json','--receive-log',f'runs/{self.run}/receiver.jsonl'],f'runs/{self.run}/server.log')
        time.sleep(.5)
        self.exec('peer',f'test -s {REMOTE}/runs/{self.run}/receiver.jsonl')
        # Header-only capture, restricted to the test port and existing VPN hub.
        for role in HOSTS:
            self.background(role,['sudo','-n','python3','-u','capture_headers.py','--seconds','52'],f'runs/{self.run}/packets.log')
        self.background('client',['python3','-u','udp_probe.py','client','--bind','10.0.0.4','--peer','10.0.0.2','--seconds',str(duration),'--hz',str(hz),'--output',f'runs/{self.run}/udp.jsonl'],f'runs/{self.run}/udp.log')
        started=time.monotonic()
        for offset,mode in schedule:
            delay=started+offset-time.monotonic()
            if delay>0:time.sleep(delay)
            self.select(mode)
            # Measure the same stable VIP under the selected route.
            if not self.handover:self.exec('client',f'ping -n -I 10.0.0.4 -c 3 -i 0.25 -W 1 10.0.0.2',timeout=8,check=False)
            self.save()
        delay=started+57-time.monotonic()
        if delay>0:time.sleep(delay)
        self.reset()
        for role in HOSTS:
            self.exec(role,f'cd {REMOTE} && python3 collect_final_state.py --role {role} --run {self.run} --output runs/{self.run}/final_state.json')
        for role in HOSTS:
            for name in ['overlay_lease.json','after_reset.json','packets.log','final_state.json']:
                self.get(role,f'runs/{self.run}/{name}',self.out/role/name)
        for name in ['udp.jsonl','udp.summary.json','udp.log','inference.json','baseline/baseline.json']:
            self.get('client',f'runs/{self.run}/{name}',self.out/'client'/name)
        for name in ['receiver.jsonl','server.json','server.log']:
            self.get('peer',f'runs/{self.run}/{name}',self.out/'peer'/name)
        self.save();say('Pilot finished; routes restored and raw results downloaded.')
    def reset(self):
        for role in list(self.leases):
            event=self.exec(role,f'cd {REMOTE} && sudo -n python3 overlay_route.py reset --role {role} --run {self.run}',check=False)
            if event['exit']==0:
                verification=json.loads(event['stdout'])
                if not verification['owned_route_absent'] or not verification['management_route_unchanged']:raise RuntimeError('Rollback verification failed')
                self.leases.remove(role)
        self.save()
    def download_available(self):
        missing=[]
        for role in HOSTS:
            names=['overlay_lease.json','after_reset.json','watchdog_reset.json','packets.log','final_state.json']
            names+=['udp.jsonl','udp.summary.json','udp.log','inference.json','baseline/baseline.json'] if role=='client' else ['receiver.jsonl','server.json','server.log']
            for name in names:
                try:self.get(role,f'runs/{self.run}/{name}',self.out/role/name)
                except OSError as exc:missing.append({'role':role,'file':name,'error':str(exc)})
        write(self.out/'collection.json',{'at':stamp(),'missing_or_unavailable':missing,'note':'Bounded background logs may still be running after an aborted test; use --collect-only after 60 seconds.'})
    def close(self):
        try:
            if self.leases:self.reset()
        finally:
            self.save()
            try:self.download_available()
            except Exception as exc:write(self.out/'collection_error.json',{'at':stamp(),'error':str(exc)})
            for c in self.clients.values():c.close()

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-id',required=True);p.add_argument('--handover-200ms',action='store_true',help='100 Hz, 20 alternating transitions, receiver packet timestamps');p.add_argument('--collect-only',action='store_true',help='Download available logs from an existing run without route changes');a=p.parse_args()
    if not a.run_id.replace('_','').replace('-','').isalnum() or len(a.run_id)>70:p.error('Invalid run ID')
    password=os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('SSH password for both authorized boards: ')
    pilot=None
    try:
        pilot=Pilot(a.run_id,password,a.handover_200ms,a.collect_only);password=None
        if a.collect_only:pilot.download_available()
        else:pilot.run_pilot()
    finally:
        password=None
        if pilot:pilot.close()
