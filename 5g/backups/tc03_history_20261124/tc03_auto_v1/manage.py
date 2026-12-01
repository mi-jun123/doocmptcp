"""PC deployment/control. the configured board is the direct SSH entry; cloud SSH is 443."""
import argparse
import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import paramiko

HERE=Path(__file__).resolve().parent;ROOT=HERE.parents[2]
sys.path.insert(0,str(HERE.parent/'tc04_air_v1'))
from access import JumpBoards
from common import digest,identifier,read_json,validate_config,write_json

CLOUD='ubuntu@49.235.168.27';CLOUD_PORT=443
SSH=Path('C:/Windows/System32/OpenSSH/ssh.exe') if os.name=='nt' else Path('/usr/bin/ssh')
SCP=Path('C:/Windows/System32/OpenSSH/scp.exe') if os.name=='nt' else Path('/usr/bin/scp')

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

def download_cloud_archive(boards,remote,local):
    """Use the selected entry when possible; native SSH works without boards."""
    start=time.monotonic();tunnel_error=None
    if boards is not None and boards.direct_role in boards.clients:
        client=paramiko.SSHClient();client.load_system_host_keys();client.set_missing_host_key_policy(paramiko.RejectPolicy())
        try:
            channel=boards.clients[boards.direct_role].get_transport().open_channel('direct-tcpip',('49.235.168.27',443),('127.0.0.1',0),timeout=8)
            client.connect('49.235.168.27',port=443,username='ubuntu',sock=channel,look_for_keys=True,allow_agent=True,
                           timeout=8,banner_timeout=8,auth_timeout=10)
            client.get_transport().set_keepalive(15)
            with client.open_sftp() as sftp:
                sftp.get_channel().settimeout(30)
                def bounded(received,total):
                    if time.monotonic()-start>600:raise RuntimeError('Cloud archive transfer exceeded 600s')
                sftp.get(remote,str(local),callback=bounded)
            return dict(via=boards.entry+' SSH direct-tcpip',elapsed_s=time.monotonic()-start)
        except (OSError,paramiko.SSHException,RuntimeError) as exc:tunnel_error=str(exc)
        finally:client.close()
    p=subprocess.run([str(SCP),'-P',str(CLOUD_PORT),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
                      CLOUD+':'+remote,str(local)],capture_output=True,text=True,timeout=600)
    if p.returncode:raise RuntimeError('Cloud archive native copy failed: '+p.stderr+'; tunnel: '+str(tunnel_error))
    return dict(via='native OpenSSH',elapsed_s=time.monotonic()-start,tunnel_error=tunnel_error)


def remote_layout(run_id):
    result={}
    for role,home in [('client','/home/firefly'),('peer','/home/firefly'),('cloud','/home/ubuntu')]:
        base=home+'/5g-ddqn-lab'
        result[role]=dict(release=base+'/tc03_auto_v1/releases/'+run_id,run=base+'/runs/'+run_id)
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
if not p.exists(): print(json.dumps({'state':'NOT_STARTED','alive':False}))
else:
 d=json.loads(p.read_text());s=pathlib.Path('/proc')/str(d['pid'])
 boot=pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip()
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


def release_owned_path(boards,role,layout,run_id):
    folder=layout['run']+'/path_lease'
    argv=['python3',layout['release']+'/path_lease.py','release','--output',folder]
    source="""import pathlib,json,subprocess
p=pathlib.Path(FOLDER)/'lease.json'
if not p.exists():print(json.dumps({'state':'NOT_ACQUIRED','errors':[]}))
else:
 d=json.loads(p.read_text())
 if d['run_id']!=RUN_ID:raise RuntimeError('LEASE_OWNER_MISMATCH')
 r=subprocess.run(ARGV,capture_output=True,text=True,timeout=20);print(r.stdout,end='');raise SystemExit(r.returncode)
""".replace('FOLDER',repr(folder)).replace('RUN_ID',repr(run_id)).replace('ARGV',repr(argv))
    return json.loads(board_source(boards,role,source,sudo=True))


def collect_available(boards,layout,action_dir,states,errors):
    for role,name in (('client','sender206'),('peer','gateway201')):
        try:
            if boards is None or role not in boards.clients:raise RuntimeError('BOARD_UNREACHABLE')
            if states[role].get('alive') is not False:raise RuntimeError('WORKER_NOT_CONFIRMED_STOPPED')
            with boards.clients[role].open_sftp() as sftp:
                download(sftp,layout[role]['run']+'/'+name,action_dir/name)
                try:sftp.stat(layout[role]['run']+'/path_lease')
                except FileNotFoundError:continue
                download(sftp,layout[role]['run']+'/path_lease',action_dir/('path_lease206' if role=='client' else 'path_lease201'))
        except Exception as exc:
            errors[name]=str(exc);write_json(action_dir/(name+'_missing.json'),dict(error=str(exc)))
    try:
        if states['cloud'].get('alive') is not False:raise RuntimeError('CLOUD_NOT_CONFIRMED_STOPPED')
        remote_archive=layout['cloud']['run']+'/control/collect_'+str(time.time_ns())+'.tar.gz'
        pack="import hashlib,json,tarfile;from pathlib import Path\np=Path("+repr(remote_archive)+")\np.parent.mkdir(parents=True,exist_ok=True)\nwith tarfile.open(p,'x:gz') as t:t.add("+repr(layout['cloud']['run']+'/receiver_cloud')+",arcname='receiver_cloud')\nprint(json.dumps({'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'bytes':p.stat().st_size}))"
        packing=json.loads(cloud("import subprocess;p=subprocess.run(['sudo','-n','python3','-c',"+repr(pack)+"],capture_output=True,text=True,timeout=40);print(p.stdout,end='');raise SystemExit(p.returncode)",timeout=50))
        archive=action_dir/'receiver_cloud.tar.gz';packing['transfer']=download_cloud_archive(boards,remote_archive,archive)
        if digest(archive)!=packing['sha256']:raise RuntimeError('Cloud archive hash mismatch')
        with tarfile.open(archive,'r:gz') as bundle:
            members=bundle.getmembers()
            for member in members:
                target=(action_dir/member.name).resolve()
                if not target.is_relative_to(action_dir.resolve()) or '\\' in member.name or not (member.isfile() or member.isdir()):raise RuntimeError('Unsafe cloud archive member')
            bundle.extractall(action_dir,members=members,filter='data')
        write_json(action_dir/'cloud_archive.json',packing)
    except Exception as exc:
        errors['cloud_archive']=str(exc);write_json(action_dir/'cloud_missing.json',dict(error=str(exc)))


def recover_controller(args,run_id,local):
    """Best-effort per node; cloud recovery never depends on board reachability."""
    layout=read_json(local/'prepared.json')['layout']
    action_dir=local/(args.action+'_'+str(time.time_ns()));action_dir.mkdir()
    boards=None;errors={};states={};results={}
    try:
        try:boards=JumpBoards(os.environ['RK3588_SSH_PASSWORD'])
        except Exception as exc:errors['board_entry']=str(exc)
        for role in ('client','peer','cloud'):
            try:
                if role!='cloud' and (boards is None or role not in boards.clients):raise RuntimeError('BOARD_UNREACHABLE')
                states[role]=node_state(boards,role,layout[role],stop=args.action=='stop')
                if (local/'started.json').exists() and states[role].get('state')=='NOT_STARTED':raise RuntimeError('EXPECTED_PID_METADATA_MISSING')
                if args.action=='stop' and states[role].get('alive'):raise RuntimeError('STOP_PENDING: bounded graceful wait expired')
            except Exception as exc:
                errors[role]=str(exc)
                states.setdefault(role,dict(reachable=False,alive=None,error=str(exc)))
        write_json(action_dir/'status.json',states)
        if args.action=='path-release':
            for role in ('client','peer'):
                try:
                    if boards is None or role not in boards.clients:raise RuntimeError('BOARD_UNREACHABLE: independent lease remains bounded')
                    results[role]=release_owned_path(boards,role,layout[role],run_id)
                except Exception as exc:errors['release_'+role]=str(exc)
            write_json(action_dir/'paths.json',results)
        elif args.action=='collect':
            collect_available(boards,layout,action_dir,states,errors)
            summary=None
            if (action_dir/'sender206/config.json').exists():
                try:
                    from report import analyze
                    summary=analyze(action_dir/'sender206',action_dir/'analysis',action_dir/'gateway201',action_dir/'receiver_cloud')
                except Exception as exc:errors['analysis']=str(exc)
            partial=bool(errors) or any(not s.get('reachable') or s.get('alive') is not False for s in states.values())
            write_json(action_dir/'collection.json',dict(live_states=states,partial=partial,errors=errors,report_status=summary['status'] if summary else None))
            if summary:
                sys.path.insert(0,str(HERE.parent))
                from csv_records.integration import record_collection
                record_collection(action_dir,'aggregation',run_id,action_dir)
        write_json(action_dir/'recovery.json',dict(action=args.action,states=states,results=results,errors=errors,complete=not errors))
        print(json.dumps(dict(action=args.action,complete=not errors,states=states,errors=errors,output=str(action_dir)),ensure_ascii=False))
        if errors:raise SystemExit(2)
    finally:
        if boards:boards.close()


def enforce_cc_gate(boards,layout,action_dir,c,manifest):
    from cc_gate import paused
    if c.get('congestion_control','rmptcp')!='rmptcp':result=paused('CONFIG_TARGET_MISMATCH')
    else:
        dest=layout['client']['run']+'/control/cc_check_'+str(time.time_ns())+'.json'
        source="import sys,json;from pathlib import Path;sys.path.insert(0,"+repr(layout['client']['release'])+");from cc_gate import ensure_system;from common import write_json;r=ensure_system();Path("+repr(dest)+").parent.mkdir(parents=True,exist_ok=True);write_json("+repr(dest)+",r);print(json.dumps(r,ensure_ascii=False))"
        try:
            checked=json.loads(board_source(boards,'client',CHECK_CODE.replace('RELEASE',repr(layout['client']['release']))))
            if checked['hashes']!=manifest:raise RuntimeError('Frozen release hash mismatch; algorithm was not changed')
            result=json.loads(board_source(boards,'client',source,sudo=True))
        except Exception as exc:result=paused('CURRENT_UNDETECTED',str(exc))
    write_json(action_dir/'cc_check.json',result)
    print(('READY: ' if result['ready'] else 'PAUSED: ')+result['message'],flush=True)
    if not result['ready']:raise SystemExit(2)
    return result


def controller(args):
    run_id=identifier(args.run_id);local=ROOT/'experiments/new_runs/rk3588'/run_id
    if args.action in ('status','stop','path-release','collect'):return recover_controller(args,run_id,local)
    try:b=JumpBoards(os.environ['RK3588_SSH_PASSWORD'])
    except Exception as exc:
        if args.action not in ('cc-check','preflight','start'):raise
        from cc_gate import paused
        result=paused('CURRENT_UNDETECTED',str(exc));dest=local/(args.action+'_'+str(time.time_ns()));dest.mkdir(parents=True)
        write_json(dest/'cc_check.json',result);print('PAUSED: '+result['message'],flush=True);raise SystemExit(2)
    try:
        if args.action!='cc-check':b.require_air()
        if args.action=='deploy':
            c=read_json(args.config);c['run_id']=run_id
            if 'REPLACE' in c.get('pair_id',''):c['pair_id']=run_id+'_g01'
            validate_config(c);local.mkdir(parents=True,exist_ok=False)
            write_json(local/'config.json',c);layout=remote_layout(run_id)
            code_files=[p for p in HERE.glob('*.py') if p.name not in ('manage.py','inspect_boards.py') and not p.name.startswith('test_')]
            code_files.append(HERE/'README.md')
            manifest={p.name:digest(p) for p in code_files};manifest['config.json']=digest(local/'config.json')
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
            write_json(local/'prepared.json',dict(run_id=run_id,layout=layout,manifest=manifest,checks=checks,configuration='config.json',cloud_ssh=CLOUD+':443',deployed_only=True))
            print('Deployed and hash/syntax checked on 206, 201 and cloud. No experiment started.');return
        prepared=read_json(local/'prepared.json');layout=prepared['layout'];c=read_json(local/'config.json')
        action_dir=local/(args.action+'_'+str(time.time_ns()));action_dir.mkdir()
        if args.action in ('cc-check','preflight','start'):
            enforce_cc_gate(b,layout,action_dir,c,prepared['manifest'])
            if args.action=='cc-check':return
        if args.action in ('path-prepare','path-release'):
            if (c['server_ipv4'],c['server_port'])!=('49.235.168.27',35943):raise RuntimeError('Leased setup is explicitly scoped to 49.235.168.27:35943')
            if args.action=='path-prepare':
                for role in ('client','peer'):
                    checked=json.loads(board_source(b,role,CHECK_CODE.replace('RELEASE',repr(layout[role]['release']))))
                    if checked['hashes']!=prepared['manifest']:raise RuntimeError('Frozen code changed: '+role)
            results={};applied=[]
            try:
                for role,name in (('peer','gateway'),('client','air')):
                    folder=layout[role]['run']+'/path_lease'
                    argv=['python3',layout[role]['release']+'/path_lease.py',
                          'acquire' if args.action=='path-prepare' else 'release','--output',folder]
                    if args.action=='path-prepare':argv+=['--role',name,'--run-id',run_id,'--seconds','540']
                    source="import subprocess; p=subprocess.run("+repr(argv)+",capture_output=True,text=True,timeout=20);print(p.stdout,end='');raise SystemExit(p.returncode)"
                    results[role]=json.loads(board_source(b,role,source,sudo=True));applied.append(role)
                write_json(action_dir/'paths.json',results)
                print('Leased test paths ready (540s maximum).' if args.action=='path-prepare' else 'Owned test routes/NAT released.')
                return
            except BaseException:
                if args.action=='path-prepare':
                    for role in reversed(applied):
                        argv=['python3',layout[role]['release']+'/path_lease.py','release','--output',layout[role]['run']+'/path_lease']
                        try:board_source(b,role,"import subprocess;subprocess.run("+repr(argv)+",check=True)",sudo=True)
                        except Exception as e:write_json(action_dir/(role+'_rollback_error.json'),dict(error=str(e)))
                raise
        if args.action=='preflight':
            source="import json,sys;sys.path.insert(0,"+repr(layout['client']['release'])+");from sender import preflight;from common import read_json;c=read_json("+repr(layout['client']['release']+'/config.json')+");print(json.dumps({m:preflight(c,m) for m in c.get('modes',['A','B','C'])}))"
            checks=json.loads(board_source(b,'client',source));write_json(action_dir/'preflight.json',checks)
            for mode,item in checks.items():print(mode,item['problems'] or 'path prerequisites available',item['warnings'])
            if any(item['problems'] for item in checks.values()):raise SystemExit(2)
            return
        if args.action=='start':
            if digest(local/'config.json')!=prepared['manifest']['config.json']:raise RuntimeError('Local frozen config changed; deploy a fresh run instead of mixing parameters')
            if (local/'started.json').exists():raise RuntimeError('This prepared run has already been started; choose a new run')
            for role in ('client','peer','cloud'):
                src=CHECK_CODE.replace('RELEASE',repr(layout[role]['release']))
                checked=json.loads(cloud(src) if role=='cloud' else board_source(b,role,src))
                if checked['hashes']!=prepared['manifest']:raise RuntimeError('Frozen release changed: '+role)
            source="import json,sys;sys.path.insert(0,"+repr(layout['client']['release'])+");from sender import preflight;from common import read_json;c=read_json("+repr(layout['client']['release']+'/config.json')+");print(json.dumps({m:preflight(c,m) for m in c.get('modes',['A','B','C'])}))"
            checks=json.loads(board_source(b,'client',source));write_json(action_dir/'preflight.json',checks)
            if any(x['problems'] for x in checks.values()):
                print(json.dumps(checks,ensure_ascii=False,indent=2));raise RuntimeError('NOT_READY: no observers or business launched; fix listed prerequisites')
            # Existing services are never replaced to obtain a test port.
            listen_code="import json,subprocess; print(json.dumps({'tcp':subprocess.check_output(['ss','-H','-lnt']).decode(),'udp':subprocess.check_output(['ss','-H','-lnu']).decode()}))"
            cloud_listen=json.loads(cloud(listen_code));gateway_listen=json.loads(board_source(b,'peer',listen_code))
            if any(line.split()[3].endswith(':'+str(c['server_port'])) for line in cloud_listen['tcp'].splitlines()):raise RuntimeError('CLOUD_TEST_PORT_IN_USE')
            if any(line.split()[3].endswith(':'+str(c.get('gateway_observer_port',35944))) for line in gateway_listen['udp'].splitlines()):raise RuntimeError('GATEWAY_OBSERVER_PORT_IN_USE')
            key=os.environ.get('TC03_PSK') or secrets.token_urlsafe(32)
            if len(key)<16:raise RuntimeError('TC03_PSK is too short')
            results={}
            commands={
                'peer':('gateway',['python3',layout['peer']['release']+'/tc03.py','gateway','--run-id',run_id,'--output',layout['peer']['run']+'/gateway201','--seconds','600','--server',c['server_ipv4'],'--port',str(c.get('gateway_observer_port',35944)),'--data-port',str(c['server_port'])]),
                'cloud':('receiver',['python3',layout['cloud']['release']+'/tc03.py','receive','--output',layout['cloud']['run']+'/receiver_cloud','--seconds','600','--port',str(c['server_port'])]),
                'client':('sender',['python3',layout['client']['release']+'/tc03.py','pair','--config',layout['client']['release']+'/config.json','--output',layout['client']['run']+'/sender206'])}
            try:
                for role in ('peer','cloud','client'):
                    name,argv=commands[role];results[role]=boot(b,role,layout[role],name,argv,key)
                    write_json(action_dir/('started_'+role+'.json'),results[role])
                    if role!='client':
                        time.sleep(1)
                        src=status_code(layout[role],name)
                        state=json.loads(cloud(src) if role=='cloud' else board_source(b,role,src))
                        if not state.get('alive'):raise RuntimeError('OBSERVER_EXITED_DURING_START: '+role)
            except BaseException:
                # Stop only tasks created by this start attempt and matching PID/start ticks.
                for role in reversed(list(results)):
                    name,_=commands[role];src=status_code(layout[role],name,stop=True)
                    try:
                        if role=='cloud':
                            subprocess.run([str(SSH),'-p',str(CLOUD_PORT),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',CLOUD,'sudo -n python3 -c '+shlex.quote(src)],capture_output=True,text=True,timeout=20)
                        else:board_source(b,role,src,sudo=True)
                    except Exception as exc:write_json(action_dir/('cleanup_error_'+role+'.json'),dict(error=str(exc)))
                raise
            write_json(local/'started.json',dict(processes=results,key_saved=False));print('Started bounded local tasks; no key persisted.');return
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
            for role,cc in (('client','rmptcp'),('cloud','cubic')):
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
    p.add_argument('--config',type=Path,default=HERE/'config.example.json');controller(p.parse_args())

