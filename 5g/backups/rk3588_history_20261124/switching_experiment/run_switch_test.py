"""Windows/Linux controller: deploy, build the dual path, run ping and roll back.

No cellular dialing or VPN configuration changes. The existing 5G overlay must
already work on both boards. Password comes from getpass or a transient env var.
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import getpass
import hashlib
import json
import os
from pathlib import Path
import shlex
import threading
import time
try:
    import paramiko
except ImportError:
    paramiko=None  # The 206 entry uses system SSH and needs no Paramiko.
from common import HERE,RUNTIME,ROLES,now,run_id,write,evidence_file
REMOTE='/home/firefly/5g-ddqn-lab'
HOST_KEY='SHA256:YGej878YoTOys8JiIjWoY1BlI4UeWVoPvzXsbjuObUc'


class Verify(paramiko.MissingHostKeyPolicy if paramiko else object):
    def missing_host_key(self,client,hostname,key):
        actual='SHA256:'+base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')
        if actual!=HOST_KEY:raise RuntimeError('Unexpected SSH host key: '+hostname)
        client._host_keys.add(hostname,key.get_name(),key)

FILES=['network_lab.py','overlay_route.py','collect_final_state.py','analyze_handover.py']
FILES+=['switching_experiment/'+name for name in ['common.py','link_control.py','ping_test.py','capture_ping.py','run_switch_test.py','run_on_206.py','analyze_ping.py','run_local.ps1','README.md']]


def parameters(switches,dwell,hz):
    if switches not in range(2,21,2):raise ValueError('switches must be even, 2..20')
    if not 2<=dwell<=10 or not 1<=hz<=100:raise ValueError('dwell=2..10 seconds, hz=1..100')
    seconds=switches*dwell+5
    if seconds>90:raise ValueError('Total probe must be <=90 seconds')
    return seconds


class Experiment:
    def __init__(self,run,password):
        if paramiko is None:raise RuntimeError('Host entry needs Paramiko; on 206 use run_on_206.py instead')
        self.run=run_id(run);self.out=RUNTIME.parents[1]/'experiments/new_runs/rk3588'/run
        self.out.mkdir(parents=True,exist_ok=False)
        self.clients={};self.events=[];self.leases=[];self.lock=threading.RLock()
        try:
            for role,cfg in ROLES.items():
                client=paramiko.SSHClient();self.clients[role]=client;client.set_missing_host_key_policy(Verify())
                client.connect(cfg['management'],username='firefly',password=password,timeout=8,auth_timeout=8,banner_timeout=8,allow_agent=False,look_for_keys=False)
                client.get_transport().set_keepalive(15)
        except Exception:
            self.close();raise
        self.save()

    def save(self):
        with self.lock:write(self.out/'orchestration.json',{'at':now(),'run_id':self.run,'controller':'forced ICMP path switching, no DDQN','events':self.events})

    def command(self,role,command,check=True):
        started=time.monotonic()
        stdin,out,err=self.clients[role].exec_command(command,timeout=15);stdin.close()
        event={'role':role,'at':now(),'command':command,'stdout':out.read().decode(errors='replace'),
               'stderr':err.read().decode(errors='replace'),'exit':out.channel.recv_exit_status(),'elapsed_s':time.monotonic()-started}
        with self.lock:self.events.append(event);self.save()
        if check and event['exit']:raise RuntimeError(json.dumps(event,ensure_ascii=False))
        return event

    def parallel(self,commands,check=True):
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(lambda role:self.command(role,commands[role],check),ROLES))

    def deploy(self):
        # Read-only preflight before uploading runtime files or claiming a lease.
        for role,cfg in ROLES.items():
            event=self.command(role,shlex.join(['ip','-j','route','show','exact',cfg['peer_vip']+'/32']))
            if json.loads(event['stdout']):raise RuntimeError('Existing peer /32 route; no deployment or route replacement')
            event=self.command(role,shlex.join(['ip','route','get',cfg['peer_vip']]))
            if 'dev wg0' not in event['stdout']:raise RuntimeError('Expected original wg0 business path')
        for role,client in self.clients.items():
            self.command(role,'mkdir -p '+shlex.quote(REMOTE+'/switching_experiment'))
            # Create the result directory as the SSH user before sudo creates lease files.
            # Refuse an existing remote run so evidence is never overwritten.
            self.command(role,'mkdir '+shlex.quote(REMOTE+'/runs/'+self.run))
            with client.open_sftp() as sftp:
                for name in FILES:sftp.put(str(RUNTIME/name),REMOTE+'/'+name)
        hashes={name:evidence_file(RUNTIME/name) for name in FILES}
        for role in ROLES:
            script='import pathlib,hashlib,json; print(json.dumps({n:hashlib.sha256(pathlib.Path(n).read_bytes()).hexdigest() for n in '+repr(FILES)+'}))'
            actual=json.loads(self.command(role,'cd '+shlex.quote(REMOTE)+' && python3 -c '+shlex.quote(script))['stdout'])
            if actual!=hashes:raise RuntimeError('Deployed source hash mismatch')
        for name in FILES:
            target=self.out/'source_snapshot'/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes((RUNTIME/name).read_bytes())
        write(self.out/'source_manifest.json',{'at':now(),'files':hashes,'model_used':False,'credentials_in_package':False})

    def route(self,role,action,mode=None,check=True):
        args=['sudo','-n','python3','switching_experiment/link_control.py',action,'--role',role,'--run-id',self.run]
        if mode:args+=['--mode',mode]
        return self.command(role,'cd '+shlex.quote(REMOTE)+' && '+shlex.join(args),check)

    def select(self,mode):
        with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(lambda role:self.route(role,'select',mode),ROLES))
        print(now()+' selected '+mode,flush=True)

    def background(self,role,args,log):
        script='import subprocess; f=open('+repr(REMOTE+'/'+log)+',"xb"); p=subprocess.Popen('+repr(args)+',cwd='+repr(REMOTE)+',stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,start_new_session=True,close_fds=True); print(p.pid)'
        return self.command(role,'python3 -c '+shlex.quote(script))

    def reset(self):
        for role in list(self.leases):
            event=self.route(role,'reset',check=False)
            if event['exit']==0:
                result=json.loads(event['stdout'])
                if result['owned_route_absent'] and result['management_route_unchanged']:self.leases.remove(role)
        if self.leases:raise RuntimeError('Route cleanup could not be verified; bounded watchdog remains responsible')

    def download(self):
        errors=[]
        for role,client in self.clients.items():
            with client.open_sftp() as sftp:
                def tree(remote,local):
                    import stat
                    local.mkdir(parents=True,exist_ok=True)
                    for item in sftp.listdir_attr(remote):
                        if stat.S_ISDIR(item.st_mode):tree(remote+'/'+item.filename,local/item.filename)
                        elif stat.S_ISREG(item.st_mode):sftp.get(remote+'/'+item.filename,str(local/item.filename))
                try:tree(REMOTE+'/runs/'+self.run,self.out/role)
                except OSError as exc:errors.append({'role':role,'error':str(exc)})
        write(self.out/'collection.json',{'at':now(),'errors':errors})

    def run_test(self,switches,dwell,hz):
        seconds=parameters(switches,dwell,hz)
        write(self.out/'config.json',{'at':now(),'switches':switches,'dwell_s':dwell,'seconds':seconds,'hz':hz,'roles':ROLES,
                                    'icmp_identity':'Determined from unique bidirectional packet headers; legacy ping has no -e option'})
        end=None
        try:
            for role in ROLES:
                self.leases.append(role);self.route(role,'start')
            self.select('5g')
            end=time.monotonic()+seconds+7
            for role in ROLES:
                self.background(role,['sudo','-n','python3','-u','switching_experiment/capture_ping.py','--seconds',str(seconds+5)],f'runs/{self.run}/icmp_headers.jsonl')
            self.background('client',['sudo','-n','python3','-u','switching_experiment/ping_test.py','--role','client','--seconds',str(seconds),'--hz',str(hz),'--output',f'runs/{self.run}/ping'],f'runs/{self.run}/ping_process.log')
            time.sleep(.3)
            script='import pathlib,json,sys; d=pathlib.Path('+repr(f'runs/{self.run}/ping')+'); p=d/"summary.json"; v=json.loads(p.read_text()) if p.exists() else {}; print(json.dumps(v)); sys.exit(0 if (d/"ping.log").exists() and v.get("exit",0)==0 else 1)'
            self.command('client','cd '+shlex.quote(REMOTE)+' && python3 -c '+shlex.quote(script))
            start=time.monotonic();end=start+seconds+7
            for i in range(1,switches+1):
                delay=start+i*dwell-time.monotonic()
                if delay>0:time.sleep(delay)
                self.select('radio' if i%2 else '5g')
        finally:
            try:self.reset()
            finally:
                if end:
                    # Finite probe and capture processes finish without broad kill commands.
                    while time.monotonic()<end:time.sleep(max(0,min(.2,end-time.monotonic())))
                for role in ROLES:
                    self.command(role,'cd '+shlex.quote(REMOTE)+' && '+shlex.join(['python3','collect_final_state.py','--role',role,'--run',self.run,'--output',f'runs/{self.run}/final_state.json']),check=False)
                self.download()

    def close(self):
        try:
            if self.leases:self.reset()
        finally:
            self.save()
            for client in self.clients.values():client.close()


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-id',required=True,type=run_id)
    p.add_argument('--switches',type=int,default=4);p.add_argument('--dwell',type=float,default=3)
    p.add_argument('--hz',type=float,default=100);p.add_argument('--deploy-only',action='store_true');a=p.parse_args()
    try:parameters(a.switches,a.dwell,a.hz)
    except ValueError as exc:p.error(str(exc))
    password=os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('SSH password: ');experiment=None
    try:
        experiment=Experiment(a.run_id,password);password=None;experiment.deploy()
        if not a.deploy_only:
            experiment.run_test(a.switches,a.dwell,a.hz)
            from analyze_ping import analyze
            result=analyze(experiment.out);write(experiment.out/'summary.json',result)
            print(json.dumps({k:v for k,v in result.items() if k not in ['phases','transitions']},ensure_ascii=False,indent=2))
            return 0 if result['icmp_gaps_below_200ms_this_run'] else 2
        return 0
    finally:
        password=None
        if experiment:experiment.close()


if __name__=='__main__':raise SystemExit(main())
