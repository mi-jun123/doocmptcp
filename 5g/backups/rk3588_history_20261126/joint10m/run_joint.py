"""Ten-minute duplex radio plus independent RX201 cellular observation."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import sys
import time

BASE=Path(__file__).resolve().parent
sys.path.insert(0,str(BASE.parent/'event_trace_201_v1'))
from remote201 import Boards, HOSTS, REMOTE, ROOT, save, stamp
from deploy_only import mkdirs


def remote_json(boards,role,path):
    with boards.clients[role].open_sftp() as s:
        s.get_channel().settimeout(5)
        with s.open(path,'rb') as f:return json.loads(f.read().decode())


def stop_own(boards,role,folder,worker,release):
    try:pid=int(remote_json(boards,role,folder+'/'+worker+'_pid.json')['pid'])
    except Exception as exc:return dict(status='NO_PID',error=repr(exc))
    script="""import pathlib,os,signal,json
pid=PID
try:
 args=(pathlib.Path('/proc')/str(pid)/'cmdline').read_bytes().split(b'\\0')
 if WORKER.encode() in args and MARKER.encode() in args:
  os.kill(pid,signal.SIGTERM);print(json.dumps({'status':'SIGTERM_OWN_PID','pid':pid}))
 else:print(json.dumps({'status':'ALREADY_EXITED_OR_OTHER_PROCESS','pid':pid}))
except (FileNotFoundError,ProcessLookupError):print(json.dumps({'status':'ALREADY_EXITED','pid':pid}))
""".replace('PID',str(pid)).replace('WORKER',repr(release+'/'+worker+'_worker.py')).replace('MARKER',repr(folder+'/config.json' if worker=='radio' else folder))
    return boards.execute(role,'sudo -n python3 -c '+shlex.quote(script),check=False)


def main(run_id):
    output=ROOT/'experiments/new_runs/rk3588'/run_id;output.mkdir(parents=True,exist_ok=False)
    release=REMOTE+'/joint10m/releases/'+run_id
    folders={r:REMOTE+'/runs/'+run_id+'/'+r for r in HOSTS}
    session=hashlib.sha256((run_id+':radio-duplex').encode()).hexdigest()[:32]
    plan=dict(at=stamp(),run_id=run_id,duration_s=600,session=session,hosts=HOSTS,
              radio_port=35926,payload_bytes=1000,phases=[dict(start_s=a,end_s=b,target_bps_per_direction=c) for a,b,c in [(0,150,100000),(150,300,250000),(300,450,1000000),(450,600,250000)]],
              cellular_probe_period_s=5,dns_tcp_period_s=10,https_period_s=30,rf_period_s=60,
              independent_radio_and_cellular=True,switching_test=False,network_configuration_changes=False)
    save(output/'run_plan.json',plan)
    for f in BASE.glob('*'):
        if f.is_file() and f.suffix in ('.py','.ps1','.md'):
            target=output/'source'/f.name;target.parent.mkdir(exist_ok=True);target.write_bytes(f.read_bytes())
    password=os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('Board SSH password: ')
    boards=None;before={};results={};final={};issues=[]
    try:
        boards=Boards(password)
        for role in HOSTS:
            before[role]=boards.snapshot(role);save(output/(role+'_before.json'),before[role])
            route=json.loads(before[role]['commands']['radio_route']['stdout'])
            if not route or route[0].get('dev')!='eth1':raise RuntimeError(role+': radio peer route does not use eth1')
            addresses=json.loads(before[role]['commands']['addresses']['stdout'])
            expected='192.168.1.206' if role=='client' else '192.168.1.201'
            if not any(x['ifname']=='eth1' and any(a.get('local')==expected for a in x.get('addr_info',[])) for x in addresses):raise RuntimeError(role+': missing expected radio address')
            if before[role]['processes']:raise RuntimeError(role+': existing endpoint/capture')
            ports=boards.execute(role,"sudo -n ss -H -lunp 'sport = :35926'",check=True)
            if ports['stdout'].strip():raise RuntimeError(role+': port35926 occupied')
            with boards.clients[role].open_sftp() as s:
                s.get_channel().settimeout(10)
                try:s.stat(release)
                except FileNotFoundError:mkdirs(s,release)
                else:raise FileExistsError('Remote release already exists')
                try:s.stat(folders[role])
                except FileNotFoundError:mkdirs(s,folders[role])
                else:raise FileExistsError('Remote run already exists')
                hashes={}
                for name in ('radio_worker.py','cellular_worker.py','rf_collect.py'):
                    data=(BASE/name).read_bytes()
                    with s.open(release+'/'+name,'wx') as f:f.write(data)
                    with s.open(release+'/'+name,'rb') as f:actual=hashlib.sha256(f.read()).hexdigest()
                    expected_hash=hashlib.sha256(data).hexdigest()
                    if actual!=expected_hash:raise RuntimeError('Upload hash mismatch')
                    hashes[name]=actual
                save(output/(role+'_deployed_hashes.json'),hashes)
                cfg=dict(role=role,local=expected,remote='192.168.1.201' if role=='client' else '192.168.1.206',
                         port=35926,session=session,duration_s=600,payload_bytes=1000)
                save(output/(role+'_config.json'),cfg)
                with s.open(folders[role]+'/config.json','wx') as f:f.write(json.dumps(cfg).encode())
            save(output/(role+'_kernel_before.json'),boards.execute(role,'sudo -n journalctl -k -n 180 --no-pager -o short-monotonic',check=False))
        print(stamp()+' both boards online; radio routes verified; isolated tools deployed',flush=True)
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs={}
            for role in HOSTS:
                argv=['sudo','-n','timeout','--signal=TERM','--kill-after=3','645','python3','-B',release+'/radio_worker.py','--config',folders[role]+'/config.json','--output',folders[role]]
                jobs[role+'_radio']=pool.submit(boards.execute,role,shlex.join(argv),False,670)
            argv=['sudo','-n','timeout','--signal=TERM','--kill-after=3','645','python3','-B',release+'/cellular_worker.py','--output',folders['peer'],'--at-source',release+'/rf_collect.py']
            jobs['peer_cellular']=pool.submit(boards.execute,'peer',shlex.join(argv),False,670)
            ready=False
            for _ in range(30):
                try:
                    for role in HOSTS:remote_json(boards,role,folders[role]+'/radio_pid.json')
                    remote_json(boards,'peer',folders['peer']+'/cellular_pid.json');ready=True;break
                except Exception:
                    if any(j.done() for j in jobs.values()):break
                    time.sleep(.2)
            if not ready:raise RuntimeError('A worker failed before readiness')
            for role in HOSTS:
                with boards.clients[role].open_sftp() as s:
                    with s.open(folders[role]+'/go.json','wx') as f:f.write(json.dumps(dict(session=session,at=stamp())).encode())
            print(stamp()+' GO:600seconds radio duplex and independent201cellular observation',flush=True)
            started=time.monotonic();next_progress=0
            while not all(j.done() for j in jobs.values()) and time.monotonic()-started<650:
                if time.monotonic()-started>=next_progress:
                    progress=dict(elapsed_control_s=round(time.monotonic()-started,1),at=stamp())
                    for role in HOSTS:
                        try:
                            s=remote_json(boards,role,folders[role]+'/radio_status.json')
                            progress[role]=dict(elapsed_s=round(s['elapsed_s'],1),sent=s['counters'].get('sent',0),confirmed=s['counters'].get('confirmed',0),delivered=s['counters'].get('unique_delivered',0),send_errors=s['counters'].get('data_send_errors',0))
                        except Exception as exc:progress[role]=dict(status='WAITING_STATUS',error=str(exc))
                    try:
                        s=remote_json(boards,'peer',folders['peer']+'/cellular_status.json')
                        progress['cellular201']=dict(index=s['index'],ping_success=[p['success'] for p in s['pings']],dns_success=[d['success'] for d in s['dns']],tcp=s['tcp'].get('success') if s['tcp'] else None)
                    except Exception:pass
                    print(json.dumps(progress,ensure_ascii=False),flush=True)
                    with (output/'progress.jsonl').open('a',encoding='utf-8') as f:f.write(json.dumps(progress)+'\n')
                    next_progress+=30
                time.sleep(2)
            for key,j in jobs.items():
                try:results[key]=j.result(timeout=20)
                except Exception as exc:results[key]=dict(error=repr(exc))
            save(output/'launch_results.json',results)
    except Exception as exc:
        issues.append(repr(exc));save(output/'error.json',dict(at=stamp(),error=repr(exc)))
    finally:
        if boards:
            for role in HOSTS:
                try:
                    transport=boards.clients[role].get_transport()
                    if not transport or not transport.is_active():boards.clients[role]=Boards.connect(HOSTS[role],password)
                    final[role]={'cleanup_radio':stop_own(boards,role,folders[role],'radio',release)}
                    if role=='peer':final[role]['cleanup_cellular']=stop_own(boards,role,folders[role],'cellular',release)
                    names=['config.json','radio_pid.json','radio_events.jsonl','radio_stats.jsonl','radio_summary.json']
                    if role=='peer':names+=['cellular_pid.json','cellular.jsonl','radio_frequency.jsonl','cellular_summary.json']
                    local=output/'raw'/role;local.mkdir(parents=True,exist_ok=True)
                    with boards.clients[role].open_sftp() as s:
                        s.get_channel().settimeout(20)
                        for name in names:
                            try:s.get(folders[role]+'/'+name,str(local/name))
                            except Exception as exc:issues.append(role+'/'+name+': '+repr(exc))
                    after=boards.snapshot(role);save(output/(role+'_after.json'),after)
                    old=before.get(role)
                    final[role]['routes_unchanged']=bool(old and json.loads(old['commands']['routes']['stdout'])==json.loads(after['commands']['routes']['stdout']))
                    final[role]['eth0_unchanged']=bool(old and [x for x in json.loads(old['commands']['addresses']['stdout']) if x['ifname']=='eth0']==[x for x in json.loads(after['commands']['addresses']['stdout']) if x['ifname']=='eth0'])
                    port=boards.execute(role,"sudo -n ss -H -lunp 'sport = :35926'",check=False)
                    final[role]['radio_port_released']=port['exit']==0 and not port['stdout'].strip()
                    source="import pathlib,json;print(json.dumps([int(p.name) for p in pathlib.Path('/proc').iterdir() if p.name.isdigit() and p.name!=str(__import__('os').getpid()) and (p/'cmdline').exists() and any(x.endswith(b'/radio_worker.py') or x.endswith(b'/cellular_worker.py') for x in (p/'cmdline').read_bytes().split(b'\\0'))]))"
                    scan=boards.execute(role,'sudo -n python3 -c '+shlex.quote(source),check=False)
                    final[role]['worker_scan']=scan
                    final[role]['no_workers']=scan['exit']==0 and json.loads(scan['stdout'])==[]
                    save(output/(role+'_kernel_after.json'),boards.execute(role,'sudo -n journalctl -k -n 240 --no-pager -o short-monotonic',check=False))
                except Exception as exc:final.setdefault(role,{})['error']=repr(exc);issues.append(role+':final:'+repr(exc))
            save(output/'orchestration.json',boards.events);boards.close()
        password=None
        save(output/'final_state.json',dict(at=stamp(),roles=final,issues=issues))
        print(stamp()+' raw collection complete:'+str(output),flush=True)
    return 0 if not issues and all(r.get('exit')==0 for r in results.values()) and len(results)==3 else 2


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-id',required=True);a=p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',a.run_id):p.error('Invalid run ID')
    raise SystemExit(main(a.run_id))
