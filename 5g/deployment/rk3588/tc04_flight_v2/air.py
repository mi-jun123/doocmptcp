"""Split prepare/arm/start/status/collect controller. PC uses the selected wired entry and a pinned radio/WG SSH jump."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys
import uuid
from dataclasses import asdict
from health_policy import PolicyConfig, VERSION

from access import JumpBoards, ENTRY, board_layout
from tc03_cloud_v1.sender_devices import SENDERS, sender_id
BASE=Path(__file__).resolve().parent
ROOT=BASE.parents[2]
V3=BASE
sys.path.append(str(BASE.parent/'tc04_v3'))
sys.path.append(str(V3))
from run_suite import config
from remote201 import check_snapshot,stamp


def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('x',encoding='utf-8') as f:json.dump(value,f,ensure_ascii=False,indent=2)


def read(path):return json.loads(path.read_text(encoding='utf-8'))
def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def marker(boards,role,folder,name):
    if name not in ('start_requested','cancel_requested'):raise ValueError('Unknown marker')
    # Atomic mkdir; duplicates never create another command or replay a run.
    source="from pathlib import Path; import json; p=Path("+repr(folder)+")/"+repr(name)+"; new=not p.exists(); p.mkdir(exist_ok=True); print(json.dumps({'created':new}))"
    return json.loads(boards.python(role,source)['stdout'])


def state(boards,role,folder):
    source="""import json,pathlib
p=pathlib.Path(FOLDER)/'agent_events.jsonl'
text=p.read_text() if p.exists() else ''
text=text[:text.rfind('\\n')+1]
rows=[json.loads(s) for s in text.splitlines() if s.strip()]
print(json.dumps({'last':rows[-1] if rows else None,'start_requested':(p.parent/'start_requested').exists(),'cancel_requested':(p.parent/'cancel_requested').exists()}))
""".replace('FOLDER',repr(folder))
    return json.loads(boards.python(role,source)['stdout'])


def experiment_config(role, session, mode, observe_seconds, initial_path, policy_file=None, *, software_seconds=26, sender_device='206'):
    cfg = config(role, session, False, 'radio', 450, sender_device=sender_device)
    if mode == 'software':
        cfg['max_duration_s'] = software_seconds
    policy = PolicyConfig.from_mapping(read(Path(policy_file) if policy_file else BASE/'profiles/rolling_20ms.json'))
    cfg.update(timeout_ms=policy.failure_timeout_ms, health_policy=asdict(policy), policy_version=VERSION)
    if mode == 'natural':
        wg = cfg['channels'][0]
        cfg['channels'].append(dict(wg, local=[wg['local'][0],35935], remote=[wg['remote'][0],35935]))
        cfg.update(event_mode=mode, initial_path=0 if initial_path=='5g' else 1, cases=[],
                   max_duration_s=observe_seconds+(5 if role=='peer' else 0), clock_control='dual',
                   adaptive_initial_path=True, startup_timeout_s=60)
    elif mode != 'software':
        raise ValueError('Unknown event mode')
    return cfg


def controller(action,run_id,preferred='5g',wait_seconds=600,mode='natural',observe_seconds=60,initial_path='radio',policy_file=None,*,software_seconds=26,sender_device=None):
    if mode not in ('natural','software'):raise ValueError('Unknown event mode')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',run_id):raise ValueError('Invalid fresh run id')
    output=ROOT/'experiments/new_runs/rk3588'/run_id
    plan=read(output/'plan.json') if action not in ('verify','prepare') else None
    device=sender_id(plan if plan is not None else {'sender_device':sender_device or '206'})
    if sender_device is not None and sender_device!=device:
        raise ValueError('Sender does not match the frozen round')
    entry='201' if ENTRY=='201' else device
    if plan and plan.get('ground_entry'):
        entry=device if plan.get('direct_board_role')=='client' else '201'
    access_layout=board_layout(entry,device)
    ground=access_layout['ground']; paths=access_layout['paths']
    direct_role=access_layout['direct_role']; jump_role=access_layout['jump_role']
    topology='PC_TO_'+entry+'_TO_'+(device if entry=='201' else '201')
    connection={}
    if entry!=ENTRY:connection['entry']=entry
    if device!='206':connection['sender_device']=device
    if action=='verify':
        output.mkdir(parents=True,exist_ok=False)
        answers=[]
        for path in ('radio','5g'):
            b=JumpBoards(os.environ['RK3588_SSH_PASSWORD'],only=path,**connection)
            try:
                b.require_air()
                ident=json.loads(b.python(jump_role,"import json,pathlib,subprocess; print(json.dumps({'boot_id':pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip(),'addresses':json.loads(subprocess.check_output(['ip','-j','-4','addr']))}))")['stdout'])
                addresses={a['local'] for i in ident['addresses'] for a in i.get('addr_info',[])}
                if not set(paths.values())<=addresses:raise RuntimeError('Jump target address identity mismatch')
                answers.append(dict(path=path,status='VERIFIED',attempts=b.access_attempts,identity=ident,commands=b.events))
            except Exception as exc:
                answers.append(dict(path=path,status='FAILED',error=repr(exc),attempts=b.access_attempts,commands=b.events))
            finally:b.close()
        ok=all(r['status']=='VERIFIED' for r in answers)
        same_boot=ok and len({r['identity']['boot_id'] for r in answers})==1
        write(output/'access_verification.json',dict(at=stamp(),ground_entry=ground,jump_direct_management_used=False,management_topology=topology,direct_board_role=direct_role,jump_board_role=jump_role,
                                                    results=answers,both_paths_verified=ok,same_jump_boot=same_boot,
                                                    remote_writes=False,trial_started=False))
        if not ok or not same_boot:raise RuntimeError('Jump verification incomplete; original results retained')
        print('Pinned '+ground+' jump: radio and 5G SSH both verified; no trial started.');return
    if action=='prepare':
        if mode=='natural' and not 8<=observe_seconds<=1200:
            raise ValueError('Natural duration must be 8..1200 seconds')
        if mode=='software' and not 23<=software_seconds<=1200:
            raise ValueError('Software duration must be 23..1200 seconds')
        output.mkdir(parents=True,exist_ok=False)
        session=uuid.uuid4().hex
        release='/home/firefly/5g-ddqn-lab/tc04_flight_v2/releases/'+run_id
        remote='/home/firefly/5g-ddqn-lab/runs/'+run_id
        payload=output/'payload';payload.mkdir()
        names = ['endpoint.py','wire.py','health_policy.py','policy_analysis.py','capture.py','report.py']
        if mode == 'natural':
            names.append('natural.py')
        for name in names:
            shutil.copyfile(V3/name,payload/name)
        shutil.copyfile(BASE/'board_agent.py',payload/'board_agent.py')
        manifest={p.name:digest(p) for p in payload.iterdir()}
        plan=dict(run_id=run_id,session=session,release=release,remote_run=remote,wait_seconds=wait_seconds,
                  ground_entry=ground,management_topology=topology,direct_board_role=direct_role,jump_board_role=jump_role,jump_candidates=paths,preferred=preferred,payload=manifest,
                  external_fields=None,prepared_at=stamp(),event_mode=mode,observe_seconds=observe_seconds if mode=='natural' else None,
                  policy_version=VERSION)
        if mode=='software':
            plan['software_seconds']=software_seconds
        plan['sender_device']=device
        write(output/'plan.json',plan)
        for role in ('client','peer'):
            cfg=experiment_config(role,session,mode,observe_seconds,initial_path,policy_file,software_seconds=software_seconds,sender_device=device)
            write(output/(role+'_config.json'),cfg)
    action_dir=output/'control'/('action_'+stamp().replace(':','').replace('+','_')+'_'+action)
    action_dir.mkdir(parents=True,exist_ok=False)
    boards=JumpBoards(os.environ['RK3588_SSH_PASSWORD'],preferred=preferred,**connection)
    snapshots={};notes={}
    try:
        roles=list(boards.clients)
        if action in ('prepare','arm','start'):boards.require_air()
        if action=='prepare':
            for role in ('peer','client'):
                snapshots[role]=boards.snapshot(role);check_snapshot(snapshots[role])
                code="from pathlib import Path; Path("+repr(plan['release'])+").mkdir(parents=True,exist_ok=False); Path("+repr(plan['remote_run'])+").mkdir(parents=True,exist_ok=False)"
                boards.python(role,code)
                with boards.clients[role].open_sftp() as sftp:
                    for name in plan['payload']:
                        sftp.put(str(output/'payload'/name),plan['release']+'/'+name)
                        with sftp.open(plan['release']+'/'+name,'rb') as f:
                            if hashlib.sha256(f.read()).hexdigest()!=plan['payload'][name]:raise RuntimeError('SFTP code hash mismatch')
                    sftp.put(str(output/(role+'_config.json')),plan['remote_run']+'/config.json')
                    with sftp.open(plan['remote_run']+'/config.json','rb') as f:
                        if hashlib.sha256(f.read()).hexdigest()!=digest(output/(role+'_config.json')):raise RuntimeError('Config transfer mismatch')
                    with sftp.open(plan['remote_run']+'/config.sha256','w') as f:f.write(digest(output/(role+'_config.json')))
                    with sftp.open(plan['remote_run']+'/payload_sha.json','w') as f:f.write(json.dumps(plan['payload']))
                notes[role]='PREPARED_NOT_STARTED'
        elif action=='arm':
            for role in ('peer','client'):
                current=state(boards,role,plan['remote_run'])
                if current['last'] or current['start_requested'] or current['cancel_requested']:
                    raise RuntimeError('Already used/armed run: '+role)
                # Include waiting agents in idle checks, not just occupied UDP ports.
                idle="""import pathlib,json,subprocess
active=[]
for p in pathlib.Path('/proc').iterdir():
 if not p.name.isdigit():continue
 try:
  args=(p/'cmdline').read_bytes().split(b'\\0')
  if any(x.endswith(b'/endpoint.py') or x.endswith(b'/board_agent.py') or x.endswith(b'/capture.py') for x in args):active.append(p.name)
 except OSError:pass
r=subprocess.run(['sudo','-n','ss','-H','-lunp','( sport = :35934 or sport = :35935 )'],capture_output=True,text=True)
print(json.dumps({'active':active,'listeners':r.stdout,'exit':r.returncode}))
"""
                value=json.loads(boards.python(role,idle)['stdout'])
                if value['active'] or value['listeners'] or value['exit']:raise RuntimeError('Another experiment active: '+role)
            for role in ('peer','client'):
                budget = plan['observe_seconds']+20 if plan.get('event_mode')=='natural' else max(50,plan.get('software_seconds',26)+20)
                argv=['sudo','-n','timeout','--signal=TERM','--kill-after=2',str(plan['wait_seconds']+budget)+'s','python3','-B',
                      plan['release']+'/board_agent.py','--release',plan['release'],'--folder',plan['remote_run'],
                      '--wait-seconds',str(plan['wait_seconds'])]
                code="import subprocess,json; f=open("+repr(plan['remote_run']+'/agent_stdout.txt')+",'xb'); p=subprocess.Popen("+repr(argv)+",stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,start_new_session=True); print(json.dumps({'pid':p.pid}))"
                notes[role]=json.loads(boards.python(role,code)['stdout'])
            # No start marker is issued by arm.
        elif action=='start':
            for role in ('peer','client'):
                current=state(boards,role,plan['remote_run'])
                if not current['last'] or current['last']['state']!='ARMED':raise RuntimeError('Not ARMED: '+role)
                snapshots[role]=boards.snapshot(role);check_snapshot(snapshots[role])
            # Preserve the actual flight/bench conditions immediately before START.
            write(output/'before_start.json',snapshots)
            for role in ('peer','client'):notes[role]=marker(boards,role,plan['remote_run'],'start_requested')
        elif action=='cancel':
            for role in roles:notes[role]=marker(boards,role,plan['remote_run'],'cancel_requested')
        elif action=='status':
            for role in roles:notes[role]=state(boards,role,plan['remote_run'])
        elif action=='collect':
            if (output/'collection_completed.json').exists():raise RuntimeError('Already collected; preserved dataset is indexed in collection_completed.json')
            for role in roles:
                current=state(boards,role,plan['remote_run'])
                if not current['last'] or current['last']['state'] in ('ARMED','RUNNING','CHILD_STARTED','CHILD_STOPPED'):
                    raise RuntimeError('Still running or incomplete agent state; status first: '+role)
            # Full logs are collected only after workers finish; no payload streaming during measurement.
            errors=[]
            dataset=action_dir/'downloaded'
            for role in roles:
                snapshots[role]=boards.snapshot(role)
                with boards.clients[role].open_sftp() as sftp:
                    files={'agent_events.jsonl':dataset/'agents'/role/'agent_events.jsonl',
                           'endpoint/events.jsonl':dataset/'raw'/role/'events.jsonl',
                           'endpoint/config.json':dataset/'raw'/role/'config.json',
                           'capture/index.jsonl':dataset/'capture'/role/'index.jsonl',
                           'capture/packets.pcap':dataset/'capture'/role/'packets.pcap',
                           'agent_stdout.txt':dataset/'agents'/role/'agent_stdout.txt'}
                    for name,dest in files.items():
                        dest.parent.mkdir(parents=True,exist_ok=True)
                        try:sftp.get(plan['remote_run']+'/'+name,str(dest))
                        except OSError as exc:errors.append(dict(role=role,file=name,error=str(exc)))
            before=read(output/'before_start.json') if (output/'before_start.json').exists() else {}
            unchanged=len(snapshots)==2 and bool(before) and all(snapshots[r]['commands'][k]['stdout']==before[r]['commands'][k]['stdout'] for r in snapshots for k in ('routes','addresses'))
            natural = plan.get('event_mode')=='natural'
            write(dataset/'metadata.json',dict(run_id=run_id,session=plan['session'],environment=topology,management_topology=topology,sender_device=device,
                                             waypoint_id=None,actual_altitude_m=None,planned_altitude_m=None,coordinates=None,
                                             event_mode='natural' if natural else 'software',clock_control='dual' if natural else 'radio',clock_period_ms=20,
                                             timeout_ms=read(output/'client_config.json')['timeout_ms'],policy_version=plan['policy_version'],
                                             network_snapshot_unchanged=unchanged))
            write(dataset/'collection.json',errors)
            if len(roles)<2 or errors:
                notes['collection_state']='PARTIAL_OR_MISSING_FILES_RETRY_WHEN_AVAILABLE'
                notes['partial_dataset']=str(dataset.relative_to(output))
                notes['errors']=errors
            else:
                # Analyse with the report version frozen at PREPARE, not a later edited V3.
                report_file=output/'payload/report.py'
                if digest(report_file)!=plan['payload']['report.py']:raise RuntimeError('Frozen analysis code hash changed')
                if natural and digest(output/'payload/natural.py')!=plan['payload']['natural.py']:
                    raise RuntimeError('Frozen natural analysis code hash changed')
                spec=importlib.util.spec_from_file_location('prepared_tc04_report',report_file)
                module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
                notes['analysis']=module.analyse(dataset)
                write(dataset/'prepared_plan.json',plan)
                write(dataset/'evidence_manifest.json',{p.relative_to(dataset).as_posix():digest(p) for p in dataset.rglob('*') if p.is_file()})
                write(output/'collection_completed.json',dict(dataset=str(dataset.relative_to(output)),completed_at=stamp()))
                if natural:
                    notes['natural_csv'] = str(dataset/'analysis/natural_events.csv')
                    notes['natural_nodes_csv'] = str(dataset/'analysis/natural_nodes.csv')
                else:
                    sys.path.insert(0,str(BASE.parent))
                    from csv_records.integration import record_collection
                    notes['csv_records']=record_collection(dataset,'switch',run_id,action_dir)
        else:raise ValueError('Unknown action')
    except BaseException as exc:
        notes['error']=repr(exc)
        raise
    finally:
        write(action_dir/'access.json',dict(ground_entry=ground,air_path=boards.air_path,attempts=boards.access_attempts))
        write(action_dir/'commands.json',boards.events);write(action_dir/'snapshots.json',snapshots);write(action_dir/'result.json',notes)
        boards.close()
    print(json.dumps(notes,ensure_ascii=False))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['verify','prepare','arm','start','status','cancel','collect'])
    p.add_argument('--run-id',required=True);p.add_argument('--preferred',choices=['radio','5g'],default='radio')
    p.add_argument('--wait-seconds',type=int,default=600)
    p.add_argument('--mode',choices=['natural','software'],default='natural')
    p.add_argument('--policy-config',type=Path)
    p.add_argument('--observe-seconds',type=int,choices=range(8,1201),default=60,metavar='8..1200')
    p.add_argument('--initial-path',choices=['5g','radio'],default='5g')
    p.add_argument('--software-seconds',type=int,choices=range(23,1201),default=26,metavar='23..1200')
    p.add_argument('--sender-device',choices=SENDERS)
    a=p.parse_args()
    if not 30<=a.wait_seconds<=3600:raise ValueError('Finite waiting bound required')
    controller(a.action,a.run_id,a.preferred,a.wait_seconds,a.mode,a.observe_seconds,a.initial_path,a.policy_config,software_seconds=a.software_seconds,sender_device=a.sender_device)
