"""Incremental read-only flight telemetry; event timestamps stay on their own boards."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import sys
import tarfile
import time

BASE=Path(__file__).resolve().parent
ROOT=BASE.parents[2]
sys.path.insert(0,str(BASE))
from access import JumpBoards
from remote201 import stamp

FILES = {
    'agent_events.jsonl': 'agents/{role}/agent_events.jsonl',
    'agent_stdout.txt': 'agents/{role}/agent_stdout.txt',
    'endpoint/events.jsonl': 'raw/{role}/events.jsonl',
    'endpoint/config.json': 'raw/{role}/config.json',
    'capture/index.jsonl': 'capture/{role}/index.jsonl',
    'capture/packets.pcap': 'capture/{role}/packets.pcap',
}

def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()

def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('x',encoding='utf-8') as f:
        json.dump(value,f,ensure_ascii=False,indent=2)

CODE=r'''
import json,pathlib,time,subprocess,collections
folder=pathlib.Path(FOLDER)
log=folder/'endpoint/events.jsonl'
result={'wall_ns':time.time_ns(),'monotonic_ns':time.monotonic_ns(),
        'current_boot_id':pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
        'events':[],'counts':{},'last_ack_ns_by_path':{}}
state={'offset':OFFSET,'lines':LINES}
if log.exists():
 with log.open('rb') as f:
  f.seek(OFFSET)
  data=f.read()
 pos=data.rfind(b'\n')+1
 complete=data[:pos]
 rows=complete.splitlines()
 counts=collections.Counter()
 for number,line in enumerate(rows,LINES+1):
  try:r=json.loads(line)
  except ValueError:continue
  kind=r.get('kind');counts[kind]+=1
  if kind in ('start','observation_begin','natural_detect','natural_source_resumed','switch','natural_event','stop','exception','preflight_failed'):
   r['source_line']=number;result['events'].append(r)
  if kind=='ack' and r.get('matched'):
   result['last_ack_ns_by_path'][r['path']]=r['t_ns']
 result['counts']=dict(counts)
 state={'offset':OFFSET+pos,'lines':LINES+len(rows)}
result['cursor']=state
a=folder/'agent_events.jsonl'
if a.exists():
 rows=[json.loads(s) for s in a.read_text().splitlines() if s.strip()]
 result['agent']=rows[-1] if rows else None
for key,argv in [('addresses',['ip','-j','-4','addr']),('neighbours',['ip','-j','neigh','show'])]:
 p=subprocess.run(argv,capture_output=True,text=True,timeout=3)
 result[key]={'exit':p.returncode,'stdout':p.stdout,'stderr':p.stderr}
print(json.dumps(result))
'''

def watch(run_id, quiet=False):
    out=ROOT/'experiments/new_runs/rk3588'/run_id
    plan=json.loads((out/'plan.json').read_text('utf-8'))
    monitor=out/'live_monitor';monitor.mkdir(exist_ok=True)
    cursor_file=monitor/'cursor.json'
    cursors=json.loads(cursor_file.read_text('utf-8')) if cursor_file.exists() else {}
    boards=None
    report={'at':stamp(),'run_id':run_id,'nodes':{}}
    try:
        boards=JumpBoards(os.environ['RK3588_SSH_PASSWORD'],preferred='5g',entry='201',sender_device=plan.get('sender_device','206'))
        report['management_path']=boards.air_path
        report['access_attempts']=boards.access_attempts
        def one(role):
            if role not in boards.clients:
                return {'error':'Management unavailable; bounded board-local capture remains independent'}
            state=cursors.get(role,{'offset':0,'lines':0})
            code=CODE.replace('FOLDER',repr(plan['remote_run'])).replace('OFFSET',str(state['offset'])).replace('LINES',str(state['lines']))
            try:
                return json.loads(boards.execute(role,'python3 -c '+shlex.quote(code),timeout=30)['stdout'])
            except Exception as exc:
                return {'error':repr(exc)}
        with ThreadPoolExecutor(max_workers=2) as pool:
            fs={r:pool.submit(one,r) for r in ('client','peer')}
            report['nodes']={r:f.result() for r,f in fs.items()}
        for role,result in report['nodes'].items():
            if 'cursor' in result:cursors[role]=result['cursor']
        with (monitor/'samples.jsonl').open('a',encoding='utf-8') as f:
            f.write(json.dumps(report,ensure_ascii=False)+'\n')
        cursor_file.write_text(json.dumps(cursors,indent=2),encoding='utf-8')
        brief={'at':report['at'],'nodes':{}}
        fields=('kind','event_id','t_ns','source_path','target_path','old_path','new_path','target_ready','reason','source_line')
        for role,value in report['nodes'].items():
            brief['nodes'][role]={k:v for k,v in value.items() if k in ('counts','agent','error','last_ack_ns_by_path')}
            brief['nodes'][role]['events']=[{k:v for k,v in r.items() if k in fields} for r in value.get('events',[]) if r['kind']!='start']
        if not quiet:print(json.dumps(brief,ensure_ascii=False,indent=2))
        return report
    finally:
        if boards:boards.close()


def monitor(run_id,seconds):
    if not 30<=seconds<=1500:raise ValueError('Local monitor needs a finite 30..1500 second bound')
    out=ROOT/'experiments/new_runs/rk3588'/run_id
    until=time.monotonic()+seconds
    totals={'natural_detect':0,'switch':0,'natural_source_resumed':0}
    terminal={'COMPLETED','INTERRUPTED_AFTER_START','WORKER_FAILED','EXECUTION_TIMEOUT','AGENT_ERROR'}
    expected_boot={}
    history=out/'live_monitor/samples.jsonl'
    if history.exists():
        for line in history.read_text('utf-8').splitlines():
            for role,node in json.loads(line).get('nodes',{}).items():
                for event in node.get('events',[]):
                    if event.get('kind')=='start':expected_boot.setdefault(role,event.get('boot_id'))
    while time.monotonic()<until:
        if (out/'monitor_stop_requested').exists():break
        try:
            result=watch(run_id,quiet=True)
            for row in result['nodes'].get('client',{}).get('events',[]):
                if row.get('kind') in totals:totals[row['kind']]+=1
            states={r:v.get('agent',{}).get('state') for r,v in result['nodes'].items()}
            rebooted=[r for r,v in result['nodes'].items() if expected_boot.get(r) and v.get('current_boot_id')
                      and expected_boot[r]!=v['current_boot_id']]
            print(json.dumps({'at':result['at'],'states':states,'totals_since_monitor_start':totals,
                              'management_path':result.get('management_path'),
                              'nodes_with_changed_boot_id':rebooted},ensure_ascii=False),flush=True)
            if len(states)==2 and all(s in terminal for s in states.values()):break
        except Exception as exc:
            print(json.dumps({'at':stamp(),'monitor_error':repr(exc),'board_capture_independent':True}),flush=True)
        remaining=min(30,max(0,until-time.monotonic()))
        # Short slices allow the local stop file to end monitoring promptly.
        tick_end=time.monotonic()+remaining
        while time.monotonic()<tick_end and not (out/'monitor_stop_requested').exists():time.sleep(.5)


def flush_storage(run_id):
    out=ROOT/'experiments/new_runs/rk3588'/run_id
    plan=json.loads((out/'plan.json').read_text('utf-8'))
    boards=JumpBoards(os.environ['RK3588_SSH_PASSWORD'],preferred='5g',entry='201',sender_device=plan.get('sender_device','206'))
    try:
        result={'at':stamp(),'nodes':{}}
        for role in ('client','peer'):
            if role not in boards.clients:
                result['nodes'][role]={'error':'Currently unreachable; flush not confirmed'}
                continue
            code=r'''
import pathlib,subprocess,json
folder=pathlib.Path(FOLDER)
r=subprocess.run(['sync','-f',str(folder)],capture_output=True,text=True,timeout=30)
value={'sync_exit':r.returncode,'sync_stderr':r.stderr,'files':{}}
for name in NAMES:
 p=folder/name
 info={'bytes':p.stat().st_size}
 if name.endswith('events.jsonl') or name.endswith('index.jsonl'):
  with p.open('rb') as f:
   f.seek(max(0,p.stat().st_size-8192)); lines=f.read().splitlines()
  try:info['last']=json.loads(lines[-1]) if lines else None
  except ValueError:info['last']='INCOMPLETE_FINAL_LINE'
 value['files'][name]=info
print(json.dumps(value))
'''.replace('FOLDER',repr(plan['remote_run'])).replace('NAMES',repr(list(FILES)))
            result['nodes'][role]=json.loads(boards.execute(role,'python3 -c '+shlex.quote(code),timeout=40)['stdout'])
        write(out/('storage_flush_'+str(time.time_ns())+'.json'),result)
        print(json.dumps(result,ensure_ascii=False,indent=2))
    finally:boards.close()


def collect(run_id):
    """Transfer compressed evidence only after both board-local workers stop."""
    out=ROOT/'experiments/new_runs/rk3588'/run_id
    if (out/'collection_completed.json').exists():
        raise RuntimeError('Completed collection is immutable; use its existing index')
    plan=json.loads((out/'plan.json').read_text('utf-8'))
    if plan.get('policy_version')!='tc04-rolling-v1':
        raise ValueError('Use the collector belonging to this prepared policy version')
    action=out/'control'/('compressed_collect_'+str(time.time_ns()))
    dataset=action/'downloaded';dataset.mkdir(parents=True)
    boards=None
    receipts={};snapshots={}
    try:
        boards=JumpBoards(os.environ['RK3588_SSH_PASSWORD'],preferred='5g',entry='201',sender_device=plan.get('sender_device','206'))
        roles=list(boards.clients)
        errors=[]
        def one(role):
            state_code="""import json,pathlib,subprocess
folder=pathlib.Path(FOLDER)
p=folder/'agent_events.jsonl'
rows=[json.loads(s) for s in p.read_text().splitlines() if s.strip()]
current_boot=pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip()
armed=next((r for r in rows if r.get('state')=='ARMED'),{})
processes=[]
for proc in pathlib.Path('/proc').iterdir():
 if not proc.name.isdigit():continue
 try:
  args=(proc/'cmdline').read_bytes().split(b'\\0')
  if any(x.endswith(b'/endpoint.py') or x.endswith(b'/board_agent.py') or x.endswith(b'/capture.py') for x in args):processes.append(proc.name)
 except OSError:pass
ports=subprocess.run(['sudo','-n','ss','-H','-lunp','( sport = :35934 or sport = :35935 )'],capture_output=True,text=True)
print(json.dumps({'last':rows[-1] if rows else None,'armed_boot_id':armed.get('boot_id'),
 'current_boot_id':current_boot,'test_processes':processes,'ports_exit':ports.returncode,'ports':ports.stdout}))
""".replace('FOLDER',repr(plan['remote_run']))
            inspected=json.loads(boards.python(role,state_code)['stdout'])
            state=inspected['last']
            terminal={'COMPLETED','INTERRUPTED_AFTER_START','WORKER_FAILED','EXECUTION_TIMEOUT','AGENT_ERROR','CANCELLED_BEFORE_START','WAIT_EXPIRED'}
            if not state or state.get('state') not in terminal:
                rebooted=bool(inspected['armed_boot_id'] and inspected['armed_boot_id']!=inspected['current_boot_id'])
                idle=not inspected['test_processes'] and inspected['ports_exit']==0 and not inspected['ports'].strip()
                if rebooted and idle:
                    state={'state':'NODE_REBOOTED_DURING_OBSERVATION','original_last_state':state,
                           'armed_boot_id':inspected['armed_boot_id'],'current_boot_id':inspected['current_boot_id']}
                else:
                    raise RuntimeError('Refusing to collect live workers: '+role+' '+repr(inspected))
            snapshots[role]=boards.snapshot(role)
            archive_name='evidence_transfer_'+str(time.time_ns())+'.tar.gz'
            code=r'''
import json,pathlib,hashlib,tarfile,time
folder=pathlib.Path(FOLDER)
names=NAMES
expected={}
for name in names:
 p=folder/name
 h=hashlib.sha256()
 with p.open('rb') as f:
  for chunk in iter(lambda:f.read(1048576),b''):h.update(chunk)
 expected[name]={'bytes':p.stat().st_size,'sha256':h.hexdigest()}
archive=folder/ARCHIVE
with tarfile.open(str(archive),'x:gz',compresslevel=3) as t:
 for name in names:t.add(str(folder/name),arcname=name,recursive=False)
h=hashlib.sha256()
with archive.open('rb') as f:
 for chunk in iter(lambda:f.read(1048576),b''):h.update(chunk)
print(json.dumps({'archive':str(archive),'bytes':archive.stat().st_size,'sha256':h.hexdigest(),'files':expected}))
'''.replace('FOLDER',repr(plan['remote_run'])).replace('NAMES',repr(list(FILES))).replace('ARCHIVE',repr(archive_name))
            receipt=json.loads(boards.execute(role,'python3 -c '+shlex.quote(code),timeout=180)['stdout'])
            local=action/(role+'.tar.gz')
            with boards.clients[role].open_sftp() as sftp:
                sftp.get_channel().settimeout(45)
                sftp.get(receipt['archive'],str(local))
            if digest(local)!=receipt['sha256']:raise RuntimeError('Archive hash mismatch: '+role)
            with tarfile.open(local,'r:gz') as archive:
                members=archive.getmembers()
                if {m.name for m in members}!=set(FILES) or any(not m.isfile() for m in members):
                    raise RuntimeError('Unexpected archive members')
                for member in members:
                    destination=dataset/FILES[member.name].format(role=role)
                    destination.parent.mkdir(parents=True,exist_ok=True)
                    source=archive.extractfile(member)
                    if source is None:raise RuntimeError('Missing archive member')
                    with source, destination.open('xb') as target:
                        for chunk in iter(lambda:source.read(1024*1024),b''):target.write(chunk)
                    expected=receipt['files'][member.name]
                    if digest(destination)!=expected['sha256'] or destination.stat().st_size!=expected['bytes']:
                        raise RuntimeError('Raw evidence mismatch: '+role+' '+member.name)
            receipt['agent_terminal']=state
            receipt['worker_inspection']=inspected
            write(action/(role+'_receipt.json'),receipt)
            write(action/(role+'_snapshot.json'),snapshots[role])
            return receipt
        with ThreadPoolExecutor(max_workers=2) as pool:
            fs={r:pool.submit(one,r) for r in roles}
            for role,future in fs.items():
                try:receipts[role]=future.result()
                except Exception as exc:errors.append({'role':role,'error':repr(exc)})
        for role in ('client','peer'):
            if role not in roles:errors.append({'role':role,'error':'Pinned WireGuard management currently unreachable'})
        write(action/'transfer_receipts.json',receipts)
        write(action/'snapshots.json',snapshots)
        write(action/'collection_errors.json',errors)
        if set(receipts)!={'client','peer'} or errors:
            partial={'status':'PARTIAL','dataset':str(dataset.relative_to(out)),
                     'verified_roles':list(receipts),'errors':errors,'at':stamp()}
            write(action/'partial_collection.json',partial)
            print(json.dumps(partial,ensure_ascii=False,indent=2))
            return
        before=json.loads((out/'before_start.json').read_text('utf-8'))
        unchanged=all(snapshots[r]['commands'][k]['stdout']==before[r]['commands'][k]['stdout']
                      for r in snapshots for k in ('routes','addresses'))
        metadata={'run_id':run_id,'session':plan['session'],'environment':'OPERATOR_REPORTED_FLIGHT',
                  'sender_device':plan.get('sender_device','206'),
                  'management_topology':plan['management_topology'],'event_mode':plan['event_mode'],
                  'policy_version':plan['policy_version'],
                  'collection_management_path':boards.air_path,
                  'waypoint_id':None,'actual_altitude_m':None,'planned_altitude_m':None,'coordinates':None,
                  'clock_control':'dual' if plan['event_mode']=='natural' else 'radio','clock_period_ms':20,
                  'timeout_ms':json.loads((out/'client_config.json').read_text('utf-8'))['timeout_ms'],
                  'network_snapshot_unchanged':unchanged,
                  'operator_marks':'../../../operator_marks.jsonl',
                  'external_fields_note':'Refer to operator annotations; frozen endpoint configuration was not edited in flight',
                  'compressed_transfer_verified':True}
        write(dataset/'metadata.json',metadata);write(dataset/'collection.json',[])
        for name,expected in plan['payload'].items():
            if digest(out/'payload'/name)!=expected:raise RuntimeError('Frozen payload changed: '+name)
        sys.path.insert(0,str(out/'payload'))
        spec=importlib.util.spec_from_file_location('flight_frozen_report',out/'payload/report.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        try:
            analysis=module.analyse(dataset)
        except Exception as exc:
            # Raw bytes, hash receipts and transfer archives remain authoritative after a reboot.
            # Never rewrite a truncated original merely to make analysis succeed.
            analysis={'status':'RAW_COLLECTED_ANALYSIS_INCOMPLETE','error':repr(exc)}
            write(dataset/'analysis_error.json',analysis)
        write(dataset/'prepared_plan.json',plan)
        write(dataset/'evidence_manifest.json',{p.relative_to(dataset).as_posix():digest(p) for p in dataset.rglob('*') if p.is_file()})
        write(out/'collection_completed.json',{'dataset':str(dataset.relative_to(out)),'completed_at':stamp(),
                                               'transfer_method':'per-board gzip archive with archive and individual-file SHA-256'})
        print(json.dumps({'analysis':analysis,'dataset':str(dataset),'transfer_bytes':{r:v['bytes'] for r,v in receipts.items()},
                          'network_snapshot_unchanged':unchanged},ensure_ascii=False,indent=2))
    finally:
        if boards:
            # These read-only commands contain no credentials.
            write(action/'commands.json',boards.events)
            boards.close()

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['watch','collect','monitor','flush']);p.add_argument('--run-id',required=True)
    p.add_argument('--seconds',type=int,default=1300)
    args=p.parse_args()
    if args.action=='watch':watch(args.run_id)
    elif args.action=='monitor':monitor(args.run_id,args.seconds)
    elif args.action=='flush':flush_storage(args.run_id)
    else:collect(args.run_id)
