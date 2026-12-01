"""Run the entire bounded dual-board experiment from 192.168.50.206.

Uses only Python stdlib and installed ssh/scp. SSH asks for the peer password
once on the terminal; it is never an argument, file, or log entry.
"""
import argparse
import base64
import datetime
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from common import RUNTIME,ROLES,now,run_id,write,evidence_file
from run_switch_test import Experiment,FILES,HOST_KEY,REMOTE,parameters
import overlay_route

PEER=ROLES['peer']['management']


def verified_keyscan(text,expected=HOST_KEY):
    matches=[]
    for line in text.splitlines():
        parts=line.split()
        if len(parts)!=3 or parts[0]!=PEER:continue
        try:key=base64.b64decode(parts[2],validate=True)
        except ValueError:continue
        fingerprint='SHA256:'+base64.b64encode(hashlib.sha256(key).digest()).decode().rstrip('=')
        if fingerprint==expected:matches.append(line)
    if not matches:raise RuntimeError('Peer SSH host key does not match the previously verified fingerprint')
    return '\n'.join(matches)+'\n'


def copy_local_evidence(source,target):
    # target is inside source: only copy the named evidence, never the whole tree.
    target.mkdir(exist_ok=True)
    for name in ['overlay_lease.json','after_reset.json','watchdog_reset.json','final_state.json',
                 'icmp_headers.jsonl','ping_process.log','link_events.jsonl']:
        if (source/name).is_file():shutil.copy2(source/name,target/name)
    if (source/'ping').is_dir():shutil.copytree(source/'ping',target/'ping',dirs_exist_ok=True)


class BoardExperiment(Experiment):
    def __init__(self,run):
        if os.name!='posix' or not hasattr(os,'geteuid'):raise RuntimeError('Run this entry on the 206 Linux board')
        if os.geteuid()==0:raise RuntimeError('Run as firefly without sudo; individual privileged commands use sudo -n')
        if RUNTIME!=Path(REMOTE):raise RuntimeError('Run the deployed copy under '+REMOTE)
        overlay_route.verify_role('client',require_radio=False)
        for binary in ['ssh','scp','ssh-keyscan']:
            if shutil.which(binary) is None:raise RuntimeError('Missing system tool: '+binary)
        self.run=run_id(run);self.out=RUNTIME/'runs'/run;self.out.mkdir(parents=True,exist_ok=False)
        self.events=[];self.leases=[];self.lock=threading.RLock();self.clients={};self.master_started=False
        self.session=tempfile.TemporaryDirectory(prefix='rk3588-ssh-')
        self.control=Path(self.session.name)/'control';self.known=Path(self.session.name)/'known_hosts'
        self.options=['-o','UserKnownHostsFile='+str(self.known),'-o','GlobalKnownHostsFile=/dev/null',
                      '-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=8',
                      '-o','ServerAliveInterval=5','-o','ServerAliveCountMax=2']
        self.save()
        try:
            scan=subprocess.run(['ssh-keyscan','-T','5',PEER],capture_output=True,text=True,timeout=18)
            self.known.write_text(verified_keyscan(scan.stdout),encoding='utf8')
            print('Connecting from 206 to 204 over eth0; enter the peer SSH password if asked.',flush=True)
            subprocess.run(['ssh','-M','-S',str(self.control),'-o','ControlPersist=120',*self.options,
                            '-N','-f','firefly@'+PEER],check=True,timeout=90)
            self.master_started=True
            print('Peer connected. Starting bounded link experiment.',flush=True)
        except BaseException:
            self.close();raise

    def save(self):
        with self.lock:write(self.out/'orchestration.json',{'at':now(),'run_id':self.run,
            'controller':'206 local control plus system SSH to 204; forced ICMP switching, no DDQN','events':self.events})

    def command(self,role,command,check=True):
        if role not in ROLES:raise ValueError('Unknown role')
        args=['/bin/sh','-c',command] if role=='client' else ['ssh','-S',str(self.control),
              *self.options,'-o','BatchMode=yes','firefly@'+PEER,command]
        started=time.monotonic();result=subprocess.run(args,capture_output=True,text=True,timeout=25)
        event={'role':role,'at':now(),'command':command,'stdout':result.stdout,'stderr':result.stderr,
               'exit':result.returncode,'elapsed_s':time.monotonic()-started}
        with self.lock:self.events.append(event);self.save()
        if check and result.returncode:raise RuntimeError(json.dumps(event,ensure_ascii=False))
        return event

    def scp(self,sources,destination):
        result=subprocess.run(['scp','-r','-o','ControlPath='+str(self.control),*self.options,
                               '-o','BatchMode=yes',*sources,destination],capture_output=True,text=True,timeout=35)
        if result.returncode:raise RuntimeError('Evidence/code transfer failed: '+result.stderr)

    def deploy(self):
        for role,cfg in ROLES.items():
            exact=self.command(role,shlex.join(['ip','-j','route','show','exact',cfg['peer_vip']+'/32']))
            if json.loads(exact['stdout']):raise RuntimeError('Existing exact business route; refusing to replace it')
            route=self.command(role,shlex.join(['ip','route','get',cfg['peer_vip']]))
            if 'dev wg0' not in route['stdout']:raise RuntimeError('Original business path must be wg0')
            status=self.command(role,'cd '+shlex.quote(str(RUNTIME))+' && '+shlex.join([
                'python3','switching_experiment/link_control.py','status','--role',role,'--run-id',self.run]))
            write(self.out/(role+'_preflight.json'),json.loads(status['stdout']))
        self.command('peer','mkdir -p '+shlex.quote(str(RUNTIME/'switching_experiment')))
        self.command('peer','mkdir '+shlex.quote(str(RUNTIME/'runs'/self.run)))
        for folder in ['', 'switching_experiment']:
            sources=[str(RUNTIME/name) for name in FILES if str(Path(name).parent)==(folder or '.')]
            self.scp(sources,'firefly@'+PEER+':'+str(RUNTIME/(folder or '.'))+'/')
        expected={name:evidence_file(RUNTIME/name) for name in FILES}
        script='import pathlib,hashlib,json; print(json.dumps({n:hashlib.sha256(pathlib.Path(n).read_bytes()).hexdigest() for n in '+repr(FILES)+'}))'
        actual=json.loads(self.command('peer','cd '+shlex.quote(str(RUNTIME))+' && python3 -c '+shlex.quote(script))['stdout'])
        if actual!=expected:raise RuntimeError('Peer deployed source hash mismatch')
        for name in FILES:
            dest=self.out/'source_snapshot'/name;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes((RUNTIME/name).read_bytes())
        write(self.out/'source_manifest.json',{'at':now(),'files':expected,'controller_host':'192.168.50.206',
              'peer_host_key':HOST_KEY,'credentials_saved':False,'model_used':False})

    def download(self):
        errors=[]
        copy_local_evidence(self.out,self.out/'client')
        try:self.scp(['firefly@'+PEER+':'+str(RUNTIME/'runs'/self.run)],str(self.out/'peer'))
        except Exception as exc:errors.append({'role':'peer','error':str(exc)})
        write(self.out/'collection.json',{'at':now(),'errors':errors,'all_results_on':'206'})

    def close(self):
        try:
            if self.leases:self.reset()
        finally:
            self.save()
            try:
                if self.master_started:
                    subprocess.run(['ssh','-S',str(self.control),*self.options,'-O','exit','firefly@'+PEER],
                                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            finally:self.session.cleanup()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-id',type=run_id,default='board206_'+datetime.datetime.fromisoformat(now()).strftime('%Y%m%d_%H%M%S'))
    p.add_argument('--switches',type=int,default=4);p.add_argument('--dwell',type=float,default=3)
    p.add_argument('--hz',type=float,default=100);p.add_argument('--check-only',action='store_true');a=p.parse_args()
    try:parameters(a.switches,a.dwell,a.hz)
    except ValueError as exc:p.error(str(exc))
    experiment=None
    def interrupted(signum,frame):raise KeyboardInterrupt
    previous=signal.signal(signal.SIGTERM,interrupted)
    try:
        experiment=BoardExperiment(a.run_id);experiment.deploy()
        if a.check_only:
            print('206/204 checks and source verification complete; no route changes. Results: '+str(experiment.out));return 0
        experiment.run_test(a.switches,a.dwell,a.hz)
        from analyze_ping import analyze
        result=analyze(experiment.out);write(experiment.out/'summary.json',result)
        print(json.dumps({k:v for k,v in result.items() if k not in ['transitions','phases']},ensure_ascii=False,indent=2))
        print('Results saved on 206: '+str(experiment.out),flush=True)
        return 0 if result['icmp_gaps_below_200ms_this_run'] else 2
    except KeyboardInterrupt:
        print('Interrupted; cleaning experiment routes.',flush=True);return 130
    finally:
        if experiment:experiment.close()
        signal.signal(signal.SIGTERM,previous)


if __name__=='__main__':raise SystemExit(main())
