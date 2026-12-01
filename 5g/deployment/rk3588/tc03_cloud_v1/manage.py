"""PC deployment and control through 201 and WireGuard. Cloud SSH uses port 443."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import time

HERE=Path(__file__).resolve().parent;ROOT=HERE.parents[2]
sys.path.insert(0,str(HERE.parent/'tc04_air_v1'))
from access import JumpBoards
from common import digest,identifier,read_json,validate_config,write_json
from sender_devices import sender_folder,sender_id

CLOUD='ubuntu@49.235.168.27';CLOUD_PORT=443


def batch_local_run(group, run_id):
    prefix = group.name + '_'
    if not run_id.startswith(prefix):
        raise ValueError('Attempt is not part of the batch round')
    suffix = run_id[len(prefix):]
    if re.fullmatch(r'release_[0-9a-f]{6}', suffix):
        return group/'deployment'/suffix
    match = re.fullmatch(r'([ABC])_([0-9a-f]{10})', suffix)
    if not match:
        raise ValueError('Invalid batch attempt identifier')
    mode, attempt = match.groups()
    return group/mode/attempt


def openssh(name):
    if os.name!='nt':
        return Path('/usr/bin')/name
    exe=name+'.exe'
    native=Path(os.environ.get('SystemRoot','C:/Windows'))/'System32/OpenSSH'/exe
    return native if native.is_file() else Path(shutil.which(exe) or native)


SSH=openssh('ssh')
SCP=openssh('scp')


def connect_control_boards(sender_device='206'):
    """Use 201 as the SSH jump, with only the frozen sender's WireGuard address."""
    options={'sender_device':sender_device} if sender_device!='206' else {}
    return JumpBoards(os.environ['RK3588_SSH_PASSWORD'], entry='201', only='5g', **options)


def runtime_files(folder):
    files=[p for p in folder.glob('*.py') if p.name not in ('manage.py','inspect_boards.py','flight_control.py')
           and not p.name.startswith('test_')]
    return sorted(files)+[folder/'README.md']


def cloud(source,input_data=None,timeout=25):
    argv=[str(SSH),'-p',str(CLOUD_PORT),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=7',CLOUD,
          'python3 -c '+shlex.quote(source)]
    p=subprocess.run(argv,input=input_data,capture_output=True,text=True,timeout=timeout)
    if p.returncode:raise RuntimeError('Cloud SSH command failed: '+p.stderr[-2000:])
    return p.stdout

def board_source(b,role,source,input_data=None,sudo=False):
    cmd=('sudo -n ' if sudo else '')+'python3 -c '+shlex.quote(source)
    stdin,stdout,stderr=b.clients[role].exec_command(cmd,timeout=30)
    if input_data:stdin.write(input_data);stdin.flush()
    stdin.channel.shutdown_write()
    out=stdout.read().decode();err=stderr.read().decode();rc=stdout.channel.recv_exit_status()
    if rc:raise RuntimeError(role+' command failed: '+err[-2000:])
    return out

def mkdir_sftp(sftp,path):
    parts=Path(path).as_posix().split('/');current=''
    for part in parts:
        if not part:continue
        current+='/'+part
        try:sftp.mkdir(current)
        except IOError:
            if not stat.S_ISDIR(sftp.stat(current).st_mode):raise

def download(sftp,remote,local):
    local.mkdir(parents=True,exist_ok=False)
    for item in sftp.listdir_attr(remote):
        rp=remote+'/'+item.filename;lp=local/item.filename
        if stat.S_ISLNK(item.st_mode):continue
        if stat.S_ISDIR(item.st_mode):download(sftp,rp,lp)
        elif stat.S_ISREG(item.st_mode):sftp.get(rp,str(lp))

def download_cloud_archive(remote, local):
    """Download the archive from the PC over the public SSH endpoint."""
    start = time.monotonic()
    p=subprocess.run([str(SCP),'-P',str(CLOUD_PORT),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
                      '-o','ProxyJump=none','-o','ProxyCommand=none','-o','ControlPath=none',
                      CLOUD+':'+remote,str(local)],capture_output=True,text=True,timeout=600)
    if p.returncode:
        raise RuntimeError('Cloud archive direct SCP failed: '+p.stderr)
    return dict(via='native OpenSSH',elapsed_s=time.monotonic()-start)


def remote_layout(run_id,sender_device='206'):
    result={}
    for role,home in [('client','/home/firefly'),('peer','/home/firefly'),('cloud','/home/ubuntu')]:
        base=home+'/5g-ddqn-lab'
        result[role]=dict(release=base+'/tc03_cloud_v1/releases/'+run_id,run=base+'/runs/'+run_id)
        if sender_device!='206':result[role]['sender_device']=sender_device
    return result

CHECK_CODE=r'''
import hashlib,json,pathlib
base=pathlib.Path(RELEASE)
data={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in base.iterdir() if p.suffix in ('.py','.json','.md')}
for p in base.glob('*.py'):compile(p.read_text(),str(p),'exec')
print(json.dumps({'hashes':data,'syntax':'OK'}))
'''

BOOT_CODE=r'''
import json,os,pathlib,subprocess
d=json.loads(__import__('sys').stdin.read());env=os.environ.copy();env['TC03_PSK']=d.pop('key')
log=pathlib.Path(d['log']);log.parent.mkdir(parents=True,exist_ok=True)
with log.open('x') as f:
 p=subprocess.Popen(d['argv'],stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,env=env,start_new_session=True,cwd=d['cwd'])
start=pathlib.Path('/proc')/str(p.pid)/'stat'
result={'boot_id':pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip(),'pid':p.pid,'start_ticks':start.read_text().rsplit(')',1)[1].split()[19],'argv':d['argv'],'log':d['log']}
with pathlib.Path(d['pid_file']).open('x') as f:json.dump(result,f)
print(json.dumps(result))
'''

def status_code(layout,name,stop=False):
    file=layout['run']+'/control/'+name+'.json'
    return '''import json,pathlib,os,signal,time
p=pathlib.Path(FILE)
boot=pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip()
if not p.exists(): print(json.dumps({'state':'NOT_STARTED','alive':False,'boot_id':boot}))
else:
 d=json.loads(p.read_text());s=pathlib.Path('/proc')/str(d['pid'])
 def matches():
  try:
   fields=(s/'stat').read_text().rsplit(')',1)[1].split()
   argv=[x.decode() for x in (s/'cmdline').read_bytes().split(b'\\0') if x]
   return fields[19]==d['start_ticks'] and fields[0]!='Z' and argv==d['argv'] and (not d.get('boot_id') or d['boot_id']==boot)
  except (OSError,UnicodeError):return False
 alive=matches();requested=bool(alive and STOP)
 if requested:
  os.kill(d['pid'],signal.SIGTERM);deadline=time.monotonic()+10
  while matches() and time.monotonic()<deadline:time.sleep(.1)
 alive=matches()
 print(json.dumps({'process':d,'alive':alive,'stop_requested':requested,'identity_basis':'boot_pid_ticks_argv' if d.get('boot_id') else 'legacy_pid_ticks_argv'}))
'''.replace('FILE',repr(file)).replace('STOP',repr(stop))


def boot(b,role,layout,name,argv,key):
    data=dict(key=key,argv=argv,cwd=layout['release'],log=layout['run']+'/control/'+name+'.log',pid_file=layout['run']+'/control/'+name+'.json')
    raw=json.dumps(data)
    if role=='cloud':
        # sudo reads only Python code argv; the application secret arrives through encrypted stdin.
        remote='sudo -n python3 -c '+shlex.quote(BOOT_CODE)
        p=subprocess.run([str(SSH),'-p',str(CLOUD_PORT),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',CLOUD,remote],input=raw,capture_output=True,text=True,timeout=30)
        if p.returncode:raise RuntimeError('Cloud boot failed: '+p.stderr[-2000:])
        return json.loads(p.stdout)
    return json.loads(board_source(b,role,BOOT_CODE,raw,sudo=True))

def node_state(boards,role,layout,stop=False):
    name={'client':'sender','peer':'gateway','cloud':'receiver'}[role]
    src=status_code(layout,name,stop=stop)
    if role=='cloud' and stop:
        p=subprocess.run([str(SSH),'-p',str(CLOUD_PORT),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',CLOUD,
                          'sudo -n python3 -c '+shlex.quote(src)],capture_output=True,text=True,timeout=25)
        if p.returncode:raise RuntimeError(p.stderr)
        result=json.loads(p.stdout)
    else:result=json.loads(cloud(src) if role=='cloud' else board_source(boards,role,src,sudo=stop))
    return dict(result,reachable=True)


def release_owned_path(boards,role,layout,run_id,*,flight=False):
    folder=layout['run']+'/path_lease'
    argv=['python3',layout['release']+'/path_lease.py','release','--output',folder]
    if flight:argv.append('--flight')
    source="""import pathlib,json,subprocess
p=pathlib.Path(FOLDER)/'lease.json'
if not p.exists():print(json.dumps({'state':'NOT_ACQUIRED','errors':[]}))
else:
 d=json.loads(p.read_text())
 if d['run_id']!=RUN_ID:raise RuntimeError('LEASE_OWNER_MISMATCH')
 r=subprocess.run(ARGV,capture_output=True,text=True,timeout=20);print(r.stdout,end='');raise SystemExit(r.returncode)
""".replace('FOLDER',repr(folder)).replace('RUN_ID',repr(run_id)).replace('ARGV',repr(argv))
    return json.loads(board_source(boards,role,source,sudo=True))


def flight_shaper_state(layout):
    source=(f'RELEASE={layout["release"]!r}\nRUN={layout["run"]!r}\n'+"""import json,sys,time
from pathlib import Path
sys.path.insert(0,RELEASE)
from cloud_tc import link, query, shape_topology, validate
from common import read_json
lease=Path(RUN)/'receiver_cloud/cloud_shaping/lease.json'
result={'state':'NOT_ACQUIRED'}
if lease.exists():
    data=read_json(lease);validate(data)
    deadline=time.monotonic()+12
    while True:
        topology=shape_topology(query(['tc','-j','-d','qdisc','show','dev','eth0']))
        if topology==data['before_topology'] and link(data['ifb']) is None:
            result={'state':'RESTORED','ifb':data['ifb'],'eth0_topology':topology}
            break
        if time.monotonic()>=deadline:raise RuntimeError('B_SHAPER_CLEANUP_UNVERIFIED')
        time.sleep(.5)
print(json.dumps(result))
""")
    return json.loads(cloud(source))


def acquire_paths(boards,layout,run_id,manifest,action_dir,reuse=False,existing_only=False,*,flight=False,
                  gateway_uplink='wwan0'):
    device=sender_id(layout['client'])
    for role in ('client','peer'):
        checked=json.loads(board_source(boards,role,CHECK_CODE.replace('RELEASE',repr(layout[role]['release']))))
        if checked['hashes']!=manifest:raise RuntimeError('Frozen code changed: '+role)
    results={};applied=[]
    try:
        for role,name in (('peer','gateway'),('client','air')):
            folder=layout[role]['run']+'/path_lease'
            argv=['python3',layout[role]['release']+'/path_lease.py','acquire','--output',folder,
                  '--role',name,'--run-id',run_id,'--seconds','540']
            if role=='peer' and gateway_uplink=='eth0':
                argv.extend(['--gateway-uplink','eth0'])
            if device!='206':
                argv.extend(['--sender-device',device])
            source=(f'FOLDER={folder!r}\nREUSE={reuse!r}\nEXISTING_ONLY={existing_only!r}\n'
                    f'RUN_ID={run_id!r}\nROLE={name!r}\nARGV={argv!r}\n'+"""import json,pathlib,subprocess,time
folder=pathlib.Path(FOLDER)
if REUSE and folder.exists():
    lease=json.loads((folder/'lease.json').read_text())
    if (lease['run_id']!=RUN_ID or lease['role']!=ROLE or not (folder/'applied.json').exists()
        or (folder/'release').exists() or (folder/'cleanup.json').exists()
        or lease.get('deadline_ns',0)-time.monotonic_ns()<100_000_000_000):
        raise RuntimeError('Existing test-path lease is not reusable; finish and collect this run')
    print(json.dumps({'active':True,'reused':True,'role':ROLE,'folder':str(folder)}))
elif EXISTING_ONLY:
    raise RuntimeError('B test-path lease is missing; finish and collect this run')
else:
    p=subprocess.run(ARGV,capture_output=True,text=True,timeout=20)
    print(p.stdout,end='');print(p.stderr,end='',file=__import__('sys').stderr);raise SystemExit(p.returncode)
""")
            result=json.loads(board_source(boards,role,source,sudo=True))
            results[role]=result
            if not result.get('reused'):applied.append(role)
        write_json(action_dir/'paths.json',results)
        print('Leased test paths ready (540s maximum).')
    except BaseException:
        for role in reversed(applied):
            try:
                if flight:release_owned_path(boards,role,layout[role],run_id,flight=True)
                else:release_owned_path(boards,role,layout[role],run_id)
            except Exception as e:write_json(action_dir/(role+'_rollback_error.json'),dict(error=str(e)))
        raise


def stage_command(boards,client,function,mode):
    source=("import json,sys;sys.path.insert(0,"+repr(client['release'])+");from stage_control import "+function+
            ";print(json.dumps("+function+"("+repr(client['run']+'/'+sender_folder(client))+","+repr(mode)+")))")
    return json.loads(board_source(boards,'client',source,sudo=function=='issue_start'))


def path_preflight(boards,client,action_dir,mode=None,*,flight=False):
    source=(f'RELEASE={client["release"]!r}\nCONFIG={(client["release"]+"/config.json")!r}\n'
            f'MODE={mode!r}\nFLIGHT={flight!r}\nB_RESULT={(client["run"]+"/"+sender_folder(client)+"/B/receiver_result.json")!r}\n'+"""import json, sys
sys.path.insert(0, RELEASE)
from sender import preflight
from common import command, read_json
from cloud_paths import endpoint_ids
c=read_json(CONFIG)
mode=MODE
checks={m:preflight(c,m) for m in ([mode] if mode else c.get('modes',['A','B','C']))}
if c.get('profile')=='split' and mode in ('B','C') and not checks[mode]['problems']:
    try:
        ep=command(['ip','mptcp','endpoint','show'])
        if ep['exit']:raise RuntimeError('MPTCP_ENDPOINT_ID_QUERY_FAILED')
        ids=endpoint_ids(c,checks[mode]['addresses'],ep['stdout'])
        if mode=='C' and not FLIGHT and ids!=read_json(B_RESULT)['configuration']['cloud_shaping']['path_ids']:
            raise RuntimeError('MPTCP_PATH_IDS_CHANGED_AFTER_B')
        checks[mode]['path_ids']=ids
    except Exception as exc:checks[mode]['problems'].append(str(exc))
print(json.dumps(checks))
""")
    checks=json.loads(board_source(boards,'client',source));write_json(action_dir/'preflight.json',checks)
    for mode,item in checks.items():print(mode,item['problems'] or 'path prerequisites available',item['warnings'])
    if any(item['problems'] for item in checks.values()):raise SystemExit(2)


def collect_available(boards,layout,action_dir,states,errors,split=False,*,flight=False,boards_only=False):
    absent=[]
    for role,name in (('client',sender_folder(layout['client'])),('peer','gateway201')):
        try:
            if boards is None or role not in boards.clients:raise RuntimeError('BOARD_UNREACHABLE')
            if states[role].get('alive') is not False:raise RuntimeError('WORKER_NOT_CONFIRMED_STOPPED')
            with boards.clients[role].open_sftp() as sftp:
                if flight:sftp.get_channel().settimeout(45)
                suffix=sender_id(layout['client']) if role=='client' else '201'
                folders=[(name,name,True),('path_lease','path_lease'+suffix,False)]
                if split:folders.append(('control','control'+suffix,True))
                for remote_name,dest,required in folders:
                    try:
                        remote=layout[role]['run']+'/'+remote_name
                        sftp.stat(remote)
                        download(sftp,remote,action_dir/dest)
                    except FileNotFoundError as exc:
                        if flight:absent.append(dest)
                        elif required:errors[dest]=str(exc)
                    except Exception as exc:errors[dest]=str(exc)
        except Exception as exc:
            errors[name]=str(exc);write_json(action_dir/(name+'_missing.json'),dict(error=str(exc)))
    if boards_only:
        write_json(action_dir/'remote_paths_absent.json',absent)
        return
    try:
        if states['cloud'].get('alive') is not False:raise RuntimeError('CLOUD_NOT_CONFIRMED_STOPPED')
        remote_archive=layout['cloud']['run']+'/control/collect_'+str(time.time_ns())+'.tar.gz'
        sources={'receiver_cloud':layout['cloud']['run']+'/receiver_cloud'}
        if split:
            sources.update({'cloud_control/'+name:layout['cloud']['run']+'/control/'+name
                            for name in ('receiver.json','receiver.log')})
        pack=(f'archive_name={remote_archive!r}\nsources={sources!r}\ncompression={1 if split else 9}\n'+"""import hashlib,json,tarfile
from pathlib import Path
p=Path(archive_name)
p.parent.mkdir(parents=True,exist_ok=True)
missing=[]
with tarfile.open(p,'x:gz',compresslevel=compression) as bundle:
    for name,source in sources.items():
        if Path(source).exists():bundle.add(source,arcname=name)
        else:missing.append(name)
h=hashlib.sha256()
with p.open('rb') as f:
    for block in iter(lambda:f.read(1048576),b''):h.update(block)
print(json.dumps({'sha256':h.hexdigest(),'bytes':p.stat().st_size,'missing':missing}))
""")
        pack_timeout=150 if split else 40
        packing=json.loads(cloud("import subprocess;p=subprocess.run(['sudo','-n','python3','-c',"+repr(pack)+"],capture_output=True,text=True,timeout="+str(pack_timeout)+");print(p.stdout,end='');raise SystemExit(p.returncode)",timeout=pack_timeout+10))
        archive=action_dir/'receiver_cloud.tar.gz';packing['transfer']=download_cloud_archive(remote_archive,archive)
        if digest(archive)!=packing['sha256']:raise RuntimeError('Cloud archive hash mismatch')
        with tarfile.open(archive,'r:gz') as bundle:
            members=bundle.getmembers()
            for member in members:
                target=(action_dir/member.name).resolve()
                if not target.is_relative_to(action_dir.resolve()) or '\\' in member.name or not (member.isfile() or member.isdir()):raise RuntimeError('Unsafe cloud archive member')
            bundle.extractall(action_dir,members=members,filter='data')
        write_json(action_dir/'cloud_archive.json',packing)
        if flight:absent.extend(packing.get('missing',[]))
        elif packing.get('missing'):errors['cloud_files_missing']=packing['missing']
    except Exception as exc:
        errors['cloud_archive']=str(exc);write_json(action_dir/'cloud_missing.json',dict(error=str(exc)))
    if flight:write_json(action_dir/'remote_paths_absent.json',absent)


def recover_controller(args,run_id,local):
    """Best-effort per node; cloud recovery never depends on board reachability."""
    prepared=read_json(local/'prepared.json');layout=prepared['layout'];flight=prepared.get('flight')
    device=sender_id(layout['client'])
    boards_only=getattr(args,'boards_only',False)
    sender_only=getattr(args,'sender_only',False)
    if boards_only and (args.action!='collect' or not flight):
        raise ValueError('Board-only collection requires a flight attempt')
    if sender_only and (args.action!='status' or not flight):
        raise ValueError('Sender-only status requires a flight attempt')
    action_dir=local/(args.action+'_'+str(time.time_ns()));action_dir.mkdir()
    boards=None;errors={};states={};results={}
    started_path=local/'started.json'
    started=read_json(started_path).get('processes',{}) if flight and started_path.exists() else {}
    try:
        try:boards=connect_control_boards(device) if device!='206' else connect_control_boards()
        except Exception as exc:errors['board_entry']=str(exc)
        roles = ('client',) if sender_only else ('client','peer') if boards_only else ('client','peer','cloud')
        for role in roles:
            try:
                if role!='cloud' and (boards is None or role not in boards.clients):raise RuntimeError('BOARD_UNREACHABLE')
                states[role]=node_state(boards,role,layout[role],stop=args.action=='stop')
                if started_path.exists() and states[role].get('state')=='NOT_STARTED':
                    recorded_boot=started.get(role,{}).get('boot_id')
                    current_boot=states[role].get('boot_id')
                    if recorded_boot and current_boot and recorded_boot!=current_boot:
                        states[role]['state']='REBOOTED_SINCE_START'
                    else:
                        states[role]['alive']=None
                        raise RuntimeError('EXPECTED_PID_METADATA_MISSING')
                if args.action=='stop' and states[role].get('alive'):raise RuntimeError('STOP_PENDING: bounded graceful wait expired')
            except Exception as exc:
                errors[role]=str(exc)
                states.setdefault(role,dict(reachable=False,alive=None,error=str(exc)))
        write_json(action_dir/'status.json',states)
        if (args.action=='status' and not prepared.get('flight') and boards and states['client'].get('alive') and (local/'config.json').exists()
            and read_json(local/'config.json').get('profile')=='split'):
            try:
                stages={mode:stage_command(boards,layout['client'],'stage_state',mode) for mode in ('A','B','C')}
                write_json(action_dir/'stages.json',stages)
                print(json.dumps(dict(stages=stages),ensure_ascii=False))
            except Exception as exc:
                print('Stage status unavailable: '+str(exc))
        if args.action=='path-release':
            for role in ('client','peer'):
                try:
                    if boards is None or role not in boards.clients:raise RuntimeError('BOARD_UNREACHABLE: independent lease remains bounded')
                    if flight:
                        if states[role].get('alive') is not False:raise RuntimeError('WORKER_NOT_CONFIRMED_STOPPED')
                        results[role]=release_owned_path(boards,role,layout[role],run_id,flight=True)
                    else:results[role]=release_owned_path(boards,role,layout[role],run_id)
                except Exception as exc:errors['release_'+role]=str(exc)
            if flight and flight['stage']=='B':
                try:
                    if states['cloud'].get('alive') is not False:raise RuntimeError('WORKER_NOT_CONFIRMED_STOPPED')
                    results['cloud']=flight_shaper_state(layout['cloud'])
                except Exception as exc:errors['release_cloud']=str(exc)
            write_json(action_dir/'paths.json',results)
        elif args.action=='collect':
            split=(local/'config.json').exists() and read_json(local/'config.json').get('profile')=='split'
            if boards_only:collect_available(boards,layout,action_dir,states,errors,split=True,flight=True,boards_only=True)
            elif prepared.get('flight'):collect_available(boards,layout,action_dir,states,errors,split=True,flight=True)
            elif split:collect_available(boards,layout,action_dir,states,errors,split=True)
            else:collect_available(boards,layout,action_dir,states,errors)
            summary=None
            sender_dir=action_dir/sender_folder(layout['client'])
            if not boards_only and (sender_dir/'config.json').exists():
                try:
                    from report import analyze
                    summary=analyze(sender_dir,action_dir/'analysis',action_dir/'gateway201',action_dir/'receiver_cloud')
                except Exception as exc:
                    if prepared.get('flight'):write_json(action_dir/'analysis_error.json',{'error':str(exc)})
                    else:errors['analysis']=str(exc)
            partial=bool(errors) or any(not s.get('reachable') or s.get('alive') is not False for s in states.values())
            receipt=dict(live_states=states,partial=partial,errors=errors,report_status=summary['status'] if summary else None)
            if flight:receipt['flight']=flight
            write_json(action_dir/('boards_collection.json' if boards_only else 'collection.json'),receipt)
            if summary and not prepared.get('flight'):
                try:
                    sys.path.insert(0,str(HERE.parent))
                    from csv_records.integration import record_collection
                    record_collection(action_dir,'aggregation',run_id,action_dir)
                except Exception as exc:errors['csv_export']=str(exc)
        write_json(action_dir/'recovery.json',dict(action=args.action,states=states,results=results,errors=errors,complete=not errors))
        if args.action=='collect' and split and not boards_only:
            write_json(action_dir/'evidence_manifest.json',collection_manifest(action_dir))
        print(json.dumps(dict(action=args.action,complete=not errors,states=states,errors=errors,output=str(action_dir)),ensure_ascii=False))
        if errors:raise SystemExit(2)
    finally:
        if boards:boards.close()


def collection_manifest(folder):
    return {p.relative_to(folder).as_posix():dict(bytes=p.stat().st_size,sha256=digest(p))
            for p in sorted(folder.rglob('*')) if p.is_file() and p!=folder/'evidence_manifest.json'}


def enforce_cc_gate(boards,layout,action_dir,c,manifest,*,set_default=True):
    from cc_gate import TARGET,configured_target,paused
    target=configured_target(c)
    if c.get('congestion_control',TARGET)!=target:result=paused('CONFIG_TARGET_MISMATCH',target=target)
    else:
        dest=layout['client']['run']+'/control/cc_check_'+str(time.time_ns())+'.json'
        probe='ensure_rmptcp()' if target=='rmptcp' else 'ensure_system(set_default='+repr(set_default)+')'
        source="import sys,json;from pathlib import Path;sys.path.insert(0,"+repr(layout['client']['release'])+");from cc_gate import ensure_rmptcp,ensure_system;from common import write_json;r="+probe+";Path("+repr(dest)+").parent.mkdir(parents=True,exist_ok=True);write_json("+repr(dest)+",r);print(json.dumps(r,ensure_ascii=False))"
        try:
            checked=json.loads(board_source(boards,'client',CHECK_CODE.replace('RELEASE',repr(layout['client']['release']))))
            if checked['hashes']!=manifest:raise RuntimeError('Frozen release hash mismatch; algorithm was not changed')
            result=json.loads(board_source(boards,'client',source,sudo=True))
        except Exception as exc:result=paused('CURRENT_UNDETECTED',str(exc),target=target)
    write_json(action_dir/'cc_check.json',result)
    print(('READY: ' if result['ready'] else 'PAUSED: ')+result['message'],flush=True)
    if not result['ready']:raise SystemExit(2)
    return result


def controller(args):
    run_id=identifier(args.run_id)
    runs=ROOT/'experiments/new_runs/rk3588'
    batch_group=getattr(args,'batch_group',None)
    batch_folder=runs/identifier(batch_group) if batch_group else None
    local=runs/run_id
    if batch_folder is not None:
        section='deployment' if run_id.startswith(batch_group+'_release_') else 'attempts'
        if (not (batch_folder/'batch_flight_group.json').is_file()
                or not (batch_folder/section/run_id).is_dir()):
            raise ValueError('Batch attempt journal not found')
        local=batch_local_run(batch_folder,run_id)
    device='206'
    if batch_folder is not None:
        config_file=batch_folder/'config.json'
        if digest(config_file)!=read_json(batch_folder/'manifest.json')['config.json']:
            raise RuntimeError('Frozen round configuration changed')
        device=sender_id(read_json(config_file))
        if (local/'prepared.json').is_file() and sender_id(read_json(local/'prepared.json')['layout']['client'])!=device:
            raise RuntimeError('Prepared sender does not match frozen round')
    elif (local/'prepared.json').is_file():
        device=sender_id(read_json(local/'prepared.json')['layout']['client'])
    mode=getattr(args,'mode',None)
    if mode and args.action not in ('start','preflight'):
        raise ValueError('--mode only applies to start and preflight')
    if args.action in ('status','stop','path-release','collect'):return recover_controller(args,run_id,local)
    try:b=connect_control_boards(device) if device!='206' else connect_control_boards()
    except Exception as exc:
        if args.action not in ('cc-check','preflight','start'):raise
        from cc_gate import paused
        result=paused('CURRENT_UNDETECTED',str(exc));dest=local/(args.action+'_'+str(time.time_ns()));dest.mkdir(parents=True)
        write_json(dest/'cc_check.json',result);print('PAUSED: '+result['message'],flush=True);raise SystemExit(2)
    try:
        if args.action!='cc-check':b.require_air()
        if args.action=='deploy':
            group=getattr(args,'flight_group',None)
            stage=getattr(args,'flight_stage',None)
            prior=getattr(args,'resume_run',None) or []
            if bool(group)!=bool(stage) or prior and not stage:
                raise ValueError('Flight deployment requires both group and stage')
            if batch_group and group!=batch_group:
                raise ValueError('Batch deployment does not match the flight group')
            flight=None
            if stage:
                group=identifier(group)
                folder=runs/group
                c=read_json(folder/'config.json')
                if c.get('profile')!='split' or c['run_id']!=group or c['pair_id']!=group+'_g01':
                    raise ValueError('Invalid frozen flight configuration')
                if len(prior)!='ABC'.index(stage):raise ValueError('Completed stages required in A/B order')
                refs=[]
                for expected,previous in zip('ABC',prior):
                    previous=identifier(previous)
                    if read_json(folder/('completed_'+expected+'.json'))['attempt']!=previous:
                        raise ValueError('Prior attempt was not accepted by the flight journal')
                    previous_run=batch_local_run(folder,previous) if batch_group else runs/previous
                    previous_prepared=read_json(previous_run/'prepared.json')
                    if (previous_prepared.get('flight',{}).get('stage')!=expected
                        or previous_prepared['flight']['group']!=group):
                        raise ValueError('Previous stage belongs to a different flight group')
                    refs.append(previous)
                flight=dict(stage=stage,group=group,previous=refs)
            else:
                c=read_json(args.config);c['run_id']=run_id
                if 'REPLACE' in c.get('pair_id',''):c['pair_id']=run_id+'_g01'
            validate_config(c)
            if sender_id(c)!=device:raise ValueError('Alternate sender requires a frozen batch round')
            local.mkdir(parents=True,exist_ok=False)
            write_json(local/'config.json',c);layout=remote_layout(run_id,device) if device!='206' else remote_layout(run_id)
            code_files=runtime_files(HERE if not flight else folder/'payload')
            manifest={p.name:digest(p) for p in code_files};manifest['config.json']=digest(local/'config.json')
            if flight and manifest!=read_json(folder/'manifest.json'):
                raise ValueError('Frozen flight payload or configuration hash mismatch')
            files=code_files+[local/'config.json']
            cloud('from pathlib import Path; p=Path('+repr(layout['cloud']['release'])+'); p.mkdir(parents=True,exist_ok=False)')
            for role in ('client','peer'):
                sftp=b.clients[role].open_sftp()
                try:
                    # Parent creation only; exclusive release directory prevents overwrites.
                    parent=layout[role]['release'].rsplit('/',1)[0];mkdir_sftp(sftp,parent);sftp.mkdir(layout[role]['release'])
                    for p in files:sftp.put(str(p),layout[role]['release']+'/'+p.name)
                finally:sftp.close()
            p=subprocess.run([str(SCP),'-P',str(CLOUD_PORT),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',*[str(f) for f in files],CLOUD+':'+layout['cloud']['release']+'/'],capture_output=True,text=True,timeout=90)
            if p.returncode:raise RuntimeError('Cloud copy failed: '+p.stderr[-2000:])
            checks={}
            for role in ('client','peer','cloud'):
                src=CHECK_CODE.replace('RELEASE',repr(layout[role]['release']))
                checks[role]=json.loads(cloud(src) if role=='cloud' else board_source(b,role,src))
                if checks[role]['hashes']!=manifest:raise RuntimeError('Release hash mismatch: '+role)
            state=dict(run_id=run_id,layout=layout,manifest=manifest,checks=checks,configuration='config.json',cloud_ssh=CLOUD+':443',deployed_only=True)
            if flight:state['flight']=flight
            write_json(local/'prepared.json',state)
            print(f'Deployed and hash/syntax checked on {device}, 201 and cloud. No experiment started.');return
        prepared=read_json(local/'prepared.json');layout=prepared['layout'];c=read_json(local/'config.json')
        action_dir=local/(args.action+'_'+str(time.time_ns()));action_dir.mkdir()
        split=c.get('profile')=='split'
        flight=prepared.get('flight')
        if flight and mode and mode!=flight['stage']:raise ValueError('Mode differs from this attempt')
        if flight:mode=flight['stage']
        if mode and not split:raise ValueError('--mode requires the split profile')
        if split and args.action=='start' and mode is None:
            raise ValueError('Start the split profile explicitly with --mode A, B, or C')
        if split and (not c.get('auto_shaping',{}).get('enabled') or c.get('shaping_backend')!='cloud_ingress'
                      or not c['auto_shaping'].get('c_5g_unlimited')):
            raise ValueError('Split profile requires a cloud ABC pair with B-only shaping')
        resuming_stage=split and not flight and args.action=='start' and mode in ('B','C')
        if args.action in ('cc-check','preflight','start') and not resuming_stage:
            if flight:enforce_cc_gate(b,layout,action_dir,c,prepared['manifest'],set_default=False)
            else:enforce_cc_gate(b,layout,action_dir,c,prepared['manifest'])
            if args.action=='cc-check':return
        if args.action=='path-prepare':
            if (c['server_ipv4'],c['server_port'])!=('49.235.168.27',35943):raise RuntimeError('Leased setup is explicitly scoped to 49.235.168.27:35943')
            if split:raise ValueError('Split mode acquires paths on explicit start B')
            acquire_paths(b,layout,run_id,prepared['manifest'],action_dir)
            return
        if args.action=='preflight':
            path_preflight(b,layout['client'],action_dir,(mode or 'A') if split else None,flight=bool(flight))
            return
        if args.action=='start':
            if digest(local/'config.json')!=prepared['manifest']['config.json']:raise RuntimeError('Local frozen config changed; deploy a fresh run instead of mixing parameters')
            if resuming_stage:
                if not (local/'started.json').exists():raise RuntimeError('Start A before B or C')
                for role in ('client','peer','cloud'):
                    if not node_state(b,role,layout[role]).get('alive'):
                        raise RuntimeError('Split worker stopped; collect the existing records: '+role)
                stage=stage_command(b,layout['client'],'stage_state',mode)
                if stage['state'] not in ('QUEUED','ACCEPTED'):
                    if stage['state']!='READY':raise RuntimeError('Mode %s is %s; check the current round status'%(mode,stage['state']))
                    if (c['server_ipv4'],c['server_port'])!=('49.235.168.27',35943):raise RuntimeError('Split paths require the configured test endpoint')
                    enforce_cc_gate(b,layout,action_dir,c,prepared['manifest'])
                    acquire_paths(b,layout,run_id,prepared['manifest'],action_dir,reuse=True,existing_only=mode=='C')
                    path_preflight(b,layout['client'],action_dir,mode)
                    stage=stage_command(b,layout['client'],'issue_start',mode)
                write_json(action_dir/'stage.json',stage);print(json.dumps(stage,ensure_ascii=False));return
            if (local/'started.json').exists():raise RuntimeError('This prepared run has already been started; choose a new run')
            if flight:
                if (local/'start_attempt.json').exists():raise RuntimeError('Collect this attempt before starting a new one')
                write_json(local/'start_attempt.json',dict(action=str(action_dir.name),mode=mode))
            for role in ('client','peer','cloud'):
                src=CHECK_CODE.replace('RELEASE',repr(layout[role]['release']))
                checked=json.loads(cloud(src) if role=='cloud' else board_source(b,role,src))
                if checked['hashes']!=prepared['manifest']:raise RuntimeError('Frozen release changed: '+role)
            if flight and mode in ('B','C'):
                if (c['server_ipv4'],c['server_port'])!=('49.235.168.27',35943):
                    raise RuntimeError('Flight paths require the configured test endpoint')
                acquire_paths(b,layout,run_id,prepared['manifest'],action_dir,flight=True,
                              gateway_uplink=c.get('gateway_uplink','wwan0'))
            path_preflight(b,layout['client'],action_dir,mode if split else None,flight=bool(flight))
            # Existing services are never replaced to obtain a test port.
            listen_code="import json,subprocess; print(json.dumps({'tcp':subprocess.check_output(['ss','-H','-lnt']).decode(),'udp':subprocess.check_output(['ss','-H','-lnu']).decode()}))"
            cloud_listen=json.loads(cloud(listen_code));gateway_listen=json.loads(board_source(b,'peer',listen_code))
            if any(line.split()[3].endswith(':'+str(c['server_port'])) for line in cloud_listen['tcp'].splitlines()):raise RuntimeError('CLOUD_TEST_PORT_IN_USE')
            if any(line.split()[3].endswith(':'+str(c.get('gateway_observer_port',35944))) for line in gateway_listen['udp'].splitlines()):raise RuntimeError('GATEWAY_OBSERVER_PORT_IN_USE')
            key=os.environ.get('TC03_PSK') or secrets.token_urlsafe(32)
            if len(key)<16:raise RuntimeError('TC03_PSK is too short')
            results={};attempted=[];lifetime='600'
            if flight:
                lifetime='180'
            elif split:
                from stage_control import MAX_STAGED_LIFETIME_S
                lifetime=str(MAX_STAGED_LIFETIME_S)
                write_json(local/'start_attempt.json',dict(action=str(action_dir.name),mode='A'))
            commands={
                'peer':('gateway',['python3',layout['peer']['release']+'/tc03.py','gateway','--run-id',c['run_id'],'--output',layout['peer']['run']+'/gateway201','--seconds',lifetime,'--server',c['server_ipv4'],'--port',str(c.get('gateway_observer_port',35944)),'--data-port',str(c['server_port'])]),
                'cloud':('receiver',['python3',layout['cloud']['release']+'/tc03.py','receive','--output',layout['cloud']['run']+'/receiver_cloud','--seconds',lifetime,'--port',str(c['server_port'])]),
                'client':('sender',['python3',layout['client']['release']+'/tc03.py','pair','--config',layout['client']['release']+'/config.json','--output',layout['client']['run']+'/'+sender_folder(c)])}
            if device!='206':
                commands['peer'][1].extend(['--sender-device',device])
            if flight:
                if mode in ('B','C') and 'gateway_uplink' in c:
                    commands['peer'][1].extend(['--expected-uplink',c['gateway_uplink']])
                for role,folder_name in (('client',sender_folder(c)),('cloud','receiver_cloud')):
                    argv=commands[role][1]
                    argv.extend(['--stage',mode])
                    for previous in flight['previous']:
                        argv.extend(['--resume-from',remote_layout(previous)[role]['run']+'/'+folder_name])
            try:
                for role in ('peer','cloud','client'):
                    attempted.append(role)
                    name,argv=commands[role]
                    try:results[role]=boot(b,role,layout[role],name,argv,key)
                    except Exception as exc:
                        if not split:raise
                        state=node_state(b,role,layout[role])
                        process=state.get('process') or {}
                        if process.get('argv')!=argv or role!='client' and not state.get('alive'):raise
                        write_json(action_dir/('start_receipt_recovered_'+role+'.json'),dict(error=type(exc).__name__,state=state))
                        results[role]=process
                    write_json(action_dir/('started_'+role+'.json'),results[role])
                    if role!='client':
                        time.sleep(1)
                        src=status_code(layout[role],name)
                        state=json.loads(cloud(src) if role=='cloud' else board_source(b,role,src))
                        if not state.get('alive'):raise RuntimeError('OBSERVER_EXITED_DURING_START: '+role)
            except BaseException:
                # Stop only tasks created by this start attempt and matching PID/start ticks.
                for role in reversed(attempted if split else list(results)):
                    name,_=commands[role];src=status_code(layout[role],name,stop=True)
                    try:
                        if role=='cloud':
                            subprocess.run([str(SSH),'-p',str(CLOUD_PORT),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',CLOUD,'sudo -n python3 -c '+shlex.quote(src)],capture_output=True,text=True,timeout=20)
                        else:board_source(b,role,src,sudo=True)
                    except Exception as exc:write_json(action_dir/('cleanup_error_'+role+'.json'),dict(error=str(exc)))
                raise
            write_json(local/'started.json',dict(processes=results,key_saved=False))
            print('Started flight attempt '+mode if flight else 'Started A; B and C require explicit start.' if split else 'Started bounded local tasks; no key persisted.');return
        if args.action=='watchdog-check':
            code=r'''
import json,pathlib,socket,subprocess,sys,time
sys.path.insert(0,RELEASE)
from common import command,write_json,snapshot
from guard import cleanup,plan
out=pathlib.Path(DEST);out.mkdir(parents=True,exist_ok=False)
before=snapshot()
port_socket=socket.socket();port_socket.bind(('127.0.0.1',0));port=port_socket.getsockname()[1];port_socket.close()
child="import os,sys;from pathlib import Path;sys.path.insert(0,"+repr(RELEASE)+");from guard import Guard;g=Guard(Path("+repr(str(out))+"),'127.0.0.1',"+str(port)+",[('lo','127.0.0.1')],ttl_s=15);g.__enter__();os._exit(17)"
p=subprocess.run([sys.executable,'-c',child],capture_output=True,text=True,timeout=12)
deadline=time.monotonic()+8
while time.monotonic()<deadline and not (out/'guard_lease.watcher_result.json').exists():time.sleep(.1)
lease=json.loads((out/'guard_lease.json').read_text());spec=plan(lease['server'],lease['port'],lease['allowed'],lease['chain'])
result_file=out/'guard_lease.watcher_result.json'
watch=json.loads(result_file.read_text()) if result_file.exists() else None
remaining=command(['iptables','-w','3','-S',lease['chain']])
automatic=bool(p.returncode==17 and watch and not watch['cleanup_errors'] and remaining['exit']==1)
if not automatic:cleanup(spec)
after=snapshot();stable=all(before['commands'][k]==after['commands'][k] for k in ('addresses','routes','endpoints','limits'))
result={'passed':automatic and stable,'owner_exit_code':p.returncode,'watcher':watch,'network_configuration_unchanged':stable,'chain_after':remaining,'stdout':p.stdout,'stderr':p.stderr,'endpoint':['127.0.0.1',port],'physical_traffic':False}
write_json(out/'verification.json',result);print(json.dumps(result))
'''.replace('RELEASE',repr(layout['client']['release'])).replace('DEST',repr(layout['client']['run']+'/watchdog_'+str(time.time_ns())))
            result=json.loads(board_source(b,'client',code,sudo=True));write_json(action_dir/'watchdog.json',result)
            print('Independent watcher crash cleanup:',result['passed'])
            if not result['passed']:raise SystemExit(2)
            return
        if args.action=='native-smoke':
            results={}
            from cc_gate import TARGET
            for role,cc in (('client',TARGET),('cloud','cubic')):
                dest=layout[role]['run']+'/native_smoke_'+str(time.time_ns())
                argv=['sudo','-n','python3',layout[role]['release']+'/native_smoke.py','--output',dest,'--cc',cc]
                if role=='cloud':argv+=['--no-filter']
                command=' '.join(shlex.quote(x) for x in argv)
                if role=='cloud':
                    p=subprocess.run([str(SSH),'-p',str(CLOUD_PORT),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',CLOUD,command],capture_output=True,text=True,timeout=35)
                    result=dict(exit=p.returncode,stdout=p.stdout,stderr=p.stderr)
                    result['verification']=json.loads(cloud('from pathlib import Path;print(Path('+repr(dest+'/verification.json')+').read_text())'))
                else:
                    result=b.execute(role,command,check=False,timeout=35)
                    result['verification']=json.loads(board_source(b,role,'from pathlib import Path;print(Path('+repr(dest+'/verification.json')+').read_text())'))
                results[role]=result
            write_json(action_dir/'native_smoke.json',results)
            print('Native loopback results:',{r:x['verification']['passed'] for r,x in results.items()})
            if not all(x['verification']['passed'] for x in results.values()):raise SystemExit(2)
            return
        raise ValueError('Unsupported strict action: '+args.action)
    finally:b.close()

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['deploy','cc-check','preflight','start','status','stop','collect','native-smoke','watchdog-check','path-prepare','path-release']);p.add_argument('--run-id',required=True)
    p.add_argument('--config',type=Path,default=HERE/'config.example.json')
    p.add_argument('--mode',choices=['A','B','C'])
    p.add_argument('--flight-group');p.add_argument('--flight-stage',choices=['A','B','C'])
    p.add_argument('--batch-group',help=argparse.SUPPRESS)
    p.add_argument('--boards-only',action='store_true',help=argparse.SUPPRESS)
    p.add_argument('--sender-only',action='store_true',help=argparse.SUPPRESS)
    p.add_argument('--resume-run',action='append');controller(p.parse_args())

