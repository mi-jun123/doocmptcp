"""Bounded fresh-release deployment and real two-board TC04 test, or local UDP integration."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import uuid

BASE=Path(__file__).resolve().parent
ROOT=BASE.parents[2]
sys.path.append(str(BASE.parent/'event_trace_201_v1'))
from remote201 import Boards, HOSTS, check_snapshot, stamp
sys.path.append(str(BASE.parent))
from tc03_cloud_v1.sender_devices import SENDERS
from report import analyse, save


def config(role,session,local=False,clock_control='radio',timeout_ms=450,*,sender_device='206'):
    sender=role=='client'
    device=SENDERS[sender_device]
    a,b=(sender_device,'201') if sender else ('201',sender_device)
    pairs=[(device['wg'],'10.0.0.5','wg0',35934),(device['radio'],'192.168.2.201','eth1',35934),
           (device['lan'],'192.168.50.201','eth0',35935)]
    if clock_control=='radio':pairs[2]=(device['radio'],'192.168.2.201','eth1',35935)
    channels=[]
    for i,(x,y,iface,port) in enumerate(pairs):
        if local:
            la,ra=['127.0.0.1',41060+i*2],['127.0.0.1',41061+i*2]
            iface=None
        else:la,ra=[x,port],[y,port]
        channels.append(dict(local=la if sender else ra,remote=ra if sender else la,interface=iface))
    return dict(role='sender' if sender else 'receiver',node=a,remote_node=b,session=session,channels=channels,
                initial_path=0,cases=[0,1],timeout_ms=timeout_ms,qualify_ms=500,warmup_s=2,baseline_s=1.5,
                fault_s=2,reset_timeout_s=4,startup_timeout_s=7,max_duration_s=26,
                probe_period_ms=10,clock_control=clock_control,clock_period_ms=20 if clock_control=='radio' else 10,
                business_payload_bytes=1000,business_interval_ms=32,
                trajectory_id=None,waypoint_id=None,actual_altitude_m=None,planned_altitude_m=None)


def file_hash(p):return hashlib.sha256(p.read_bytes()).hexdigest()


def main(run_id,local=False,clock_control='radio',timeout_ms=450):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',run_id):raise ValueError('Fresh bounded run id required')
    out=ROOT/'experiments/new_runs/rk3588'/run_id
    out.mkdir(parents=True,exist_ok=False)
    session=uuid.uuid4().hex
    configs={role:config(role,session,local,clock_control,timeout_ms) for role in HOSTS}
    meta=dict(run_id=run_id,session=session,environment='LOCAL_UDP_INTEGRATION' if local else 'REAL_206_201_COMMUNICATION_BENCH',
              created_at=stamp(),waypoint_id=None,actual_altitude_m=None,planned_altitude_m=None,coordinates=None,
              network_snapshot_unchanged=False,scope='software_channel_tx_rx_only',timeout_ms=timeout_ms,
              clock_control=clock_control,clock_period_ms=20 if clock_control=='radio' else 10,
              clock_control_shares_radio_bandwidth=clock_control=='radio',
              stable_rule='five consecutive valid unique probe sequence numbers; receive intervals reported, no extra gap threshold')
    sources=[BASE/name for name in ('endpoint.py','wire.py','health_v2.py','capture.py','report.py','run_suite.py')]
    (out/'source').mkdir()
    for p in sources:shutil.copyfile(p,out/'source'/p.name)
    save(out/'source_manifest.json',{p.name:file_hash(p) for p in sources})
    for role,cfg in configs.items():save(out/(role+'_config.json'),cfg)
    save(out/'metadata_initial.json',meta)
    boards=None;pids={};local_processes=[];commands=[];before={};after={};collection=[];error=None
    try:
        if local:
            for role in ('peer','client'):
                target=out/'raw'/role
                log=(out/(role+'_stdout.txt')).open('xb')
                proc=subprocess.Popen([sys.executable,'-B',str(BASE/'endpoint.py'),'--config',str(out/(role+'_config.json')),
                                       '--output',str(target)],stdout=log,stderr=subprocess.STDOUT)
                local_processes.append((role,proc,log))
                if role=='peer':time.sleep(.4)
            for role,proc,_ in local_processes:
                code=proc.wait(timeout=34);commands.append(dict(role=role,exit=code))
        else:
            boards=Boards(os.environ['RK3588_SSH_PASSWORD'])
            with ThreadPoolExecutor(max_workers=2) as pool:
                fs={r:pool.submit(boards.snapshot,r) for r in HOSTS}
                before={r:f.result() for r,f in fs.items()}
            for role,s in before.items():
                save(out/(role+'_before.json'),s);check_snapshot(s)
                available=boards.execute(role,"sudo -n ss -H -lunp '( sport = :35934 or sport = :35935 )'")
                if available['stdout'].strip():raise RuntimeError('Experiment UDP ports occupied: '+role)
            release='/home/firefly/5g-ddqn-lab/tc04_v3/releases/'+run_id
            remote_run='/home/firefly/5g-ddqn-lab/runs/'+run_id
            for role in HOSTS:
                boards.python(role,'from pathlib import Path; Path('+repr(release)+').mkdir(parents=True,exist_ok=False); Path('+repr(remote_run)+').mkdir(parents=True,exist_ok=False)')
                with boards.clients[role].open_sftp() as sftp:
                    for p in sources:sftp.put(str(p),release+'/'+p.name)
                    sftp.put(str(out/(role+'_config.json')),release+'/config.json')
                    verified={}
                    for p in sources:
                        with sftp.open(release+'/'+p.name,'rb') as f:verified[p.name]=hashlib.sha256(f.read()).hexdigest()
                        if verified[p.name]!=file_hash(p):raise RuntimeError('Deployment SHA mismatch')
                save(out/(role+'_deployed_sha.json'),verified)
                commands.append(dict(role=role,release=release,run=remote_run))
            # Each child has an independent hard timeout; a disconnected controller leaves no unbounded worker.
            for kind,roles in [('capture',('peer','client')),('endpoint',('peer','client'))]:
                for role in roles:
                    output=remote_run+'/'+kind
                    argv=['sudo','-n','timeout','--signal=TERM','--kill-after=2','36s','python3','-B',release+'/'+('capture.py' if kind=='capture' else 'endpoint.py')]
                    argv+=['--output',output,'--seconds','31'] if kind=='capture' else ['--config',release+'/config.json','--output',output]
                    source="import subprocess,json; f=open("+repr(remote_run+'/'+kind+'_stdout.txt')+",'xb'); p=subprocess.Popen("+repr(argv)+",stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,start_new_session=True); print(json.dumps({'pid':p.pid}))"
                    reply=json.loads(boards.python(role,source)['stdout']);pids[(role,kind)]=reply['pid']
                    commands.append(dict(role=role,kind=kind,argv=argv,pid=reply['pid'],at=stamp()))
                if kind=='capture':time.sleep(.5)
            print(stamp()+' both endpoints launched: 206 DATA/probe source; 201 sink/ACK; two controlled directions',flush=True)
            # Bounded wait for the independent 26 s endpoints / 31 s capture.
            time.sleep(32)
    except BaseException as exc:
        error=repr(exc)
        print('Run issue recorded: '+error,flush=True)
    finally:
        for role,proc,log in local_processes:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=3)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            log.close()
        if boards:
            for (role,kind),pid in pids.items():
                # Verify exact argv scope before signalling only our process group.
                code="import pathlib,os,signal,json; p=pathlib.Path('/proc')/"+repr(str(pid))+"; args=(p/'cmdline').read_bytes().split(b'\\0') if p.exists() else []; match=any("+repr(('/home/firefly/5g-ddqn-lab/tc04_v3/releases/'+run_id+'/').encode())+" in a for a in args); os.killpg("+str(pid)+",signal.SIGTERM) if match else None; print(json.dumps({'pid':"+str(pid)+",'scope_match':match}))"
                try:boards.python(role,code)
                except Exception as exc:collection.append(dict(role=role,cleanup_error=repr(exc)))
            for role in HOSTS:
                try:
                    with boards.clients[role].open_sftp() as sftp:
                        for sub,names in [('endpoint',['config.json','events.jsonl']),('capture',['index.jsonl','packets.pcap'])]:
                            dest=out/('raw' if sub=='endpoint' else 'capture')/role;dest.mkdir(parents=True,exist_ok=True)
                            for name in names:
                                try:sftp.get('/home/firefly/5g-ddqn-lab/runs/'+run_id+'/'+sub+'/'+name,str(dest/name))
                                except OSError as exc:collection.append(dict(role=role,file=sub+'/'+name,error=repr(exc)))
                        for name in ('endpoint_stdout.txt','capture_stdout.txt'):
                            try:sftp.get('/home/firefly/5g-ddqn-lab/runs/'+run_id+'/'+name,str(out/(role+'_'+name)))
                            except OSError:pass
                    after[role]=boards.snapshot(role);save(out/(role+'_after.json'),after[role])
                except Exception as exc:collection.append(dict(role=role,error=repr(exc)))
            meta['network_snapshot_unchanged']=bool(before and len(after)==2 and all(
                before[r]['commands'][k]['stdout']==after[r]['commands'][k]['stdout'] for r in HOSTS for k in ('routes','addresses')))
            save(out/'ssh_commands.json',boards.events);boards.close()
        save(out/'run_commands.json',commands);save(out/'collection.json',collection)
        save(out/'run_error.json',dict(error=error));save(out/'metadata.json',meta)
    result=analyse(out)
    save(out/'evidence_manifest.json',{p.relative_to(out).as_posix():file_hash(p) for p in out.rglob('*') if p.is_file()})
    if not local:
        sys.path.insert(0,str(BASE.parent))
        from csv_records.integration import record_collection
        record_collection(out,'switch',run_id)
    print(json.dumps(result,ensure_ascii=False),flush=True)
    return 0 if result['communication_status'] in ('PASS','LOCAL_INTEGRATION_PASS') else 2


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--run-id',required=True);p.add_argument('--local',action='store_true')
    p.add_argument('--clock-control',choices=['management','radio'],default='radio')
    p.add_argument('--timeout-ms',type=int,choices=[180,300,450],default=450);a=p.parse_args()
    raise SystemExit(main(a.run_id,a.local,a.clock_control,a.timeout_ms))
