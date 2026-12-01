"""201 local-origin wwan0 TCP uplink, no route/NAT/default-CC changes."""
import hashlib,json,os,shlex,subprocess,sys,tarfile,time,secrets
from pathlib import Path
from types import SimpleNamespace
import paramiko
HERE=Path(__file__).resolve().parent;ROOT=HERE.parents[2];ORIGINAL=HERE.parent/'tc03_v1_3'
sys.path.insert(0,str(ORIGINAL))
from manage import board_source,cloud,boot,status_code,mkdir_sftp,download,SSH,SCP,CLOUD,CLOUD_PORT
from common import digest
sys.path.insert(0,str(HERE.parent/'event_trace_201_v1'))
from remote201 import Boards,Verify
sys.path.insert(0,str(HERE.parent/'parallel_tcp_v1'))
from control import STATE
RID='uplink201_20261103_172227';OUT=ROOT/'experiments/new_runs/rk3588'/RID

def save(name,data):(OUT/name).write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
def remote(b,role,code,sudo=False):return cloud(code,timeout=35) if role=='cloud' else board_source(b,role,code,sudo=sudo)
def state(b):return {r:json.loads(remote(b,r,STATE)) for r in ('peer','cloud')}

def stage_media(b,remote_run):
    peer=b.clients['peer'];channel=peer.get_transport().open_channel('direct-tcpip',('192.168.1.206',22),('127.0.0.1',0),timeout=6)
    source=paramiko.SSHClient();source.set_missing_host_key_policy(Verify())
    target=None;origin=None
    try:
        source.connect('192.168.1.206',username='firefly',password=os.environ['RK3588_SSH_PASSWORD'],sock=channel,
                       timeout=6,banner_timeout=6,auth_timeout=6,look_for_keys=False,allow_agent=False)
        origin=source.open_sftp();target=peer.open_sftp();target.mkdir(remote_run)
        src='/home/firefly/rmptcp_deploy/media/uav_dji_agriculture_aigei_42mb.mp4';dest=remote_run+'/source.mp4'
        h=hashlib.sha256();total=0
        with origin.open(src,'rb') as reader,target.open(dest,'wb') as writer:
            while True:
                chunk=reader.read(1024*1024)
                if not chunk:break
                writer.write(chunk);h.update(chunk);total+=len(chunk)
        sha=h.hexdigest()
        if total!=44496573 or sha!='d91989c4a9af810f667df0029fa2035fda8e1a1427754c5d9d51bf8824ba6fb7':raise RuntimeError('SOURCE_BASELINE_MISMATCH')
        code='import hashlib,pathlib,json;p=pathlib.Path('+repr(dest)+');print(json.dumps({"sha256":hashlib.sha256(p.read_bytes()).hexdigest(),"bytes":p.stat().st_size}))'
        copied=json.loads(board_source(b,'peer',code));assert copied['sha256']==sha and copied['bytes']==total
        save('media.json',dict(origin_board='206',origin_path=src,destination_board='201',destination=dest,**copied))
        return dest
    finally:
        if origin:origin.close()
        if target:target.close()
        source.close()

def main():
    OUT.mkdir(parents=True,exist_ok=False)
    b=SimpleNamespace(clients={'peer':Boards.connect('192.168.50.201',os.environ['RK3588_SSH_PASSWORD'])})
    layout={r:dict(release=h+'/5g-ddqn-lab/uplink201_v1/releases/'+RID,run=h+'/5g-ddqn-lab/runs/'+RID) for r,h in [('peer','/home/firefly'),('cloud','/home/ubuntu')]}
    launched=[];failure=None;key=secrets.token_urlsafe(32)
    try:
        before=state(b);save('nodes_before.json',before)
        if any(r['processes'] for r in before.values()):raise RuntimeError('EXISTING_TEST_PROCESS')
        for role,r in before.items():
            for k in ('listeners','connections'):
                if r['commands'][k]['exit']!=0:raise RuntimeError('UNKNOWN_ENDPOINT_STATE')
            if r['commands']['connections']['stdout'].strip():raise RuntimeError('EXISTING_CLOUD_ENDPOINT_CONNECTION')
            if any(x.split()[3].endswith(':35943') for x in r['commands']['listeners']['stdout'].splitlines()):raise RuntimeError('TEST_PORT_OCCUPIED '+role)
        if 'rmptcp' not in before['peer']['commands']['cc_available']['stdout'].split():raise RuntimeError('201_RMPTCP_UNAVAILABLE')
        media=stage_media(b,layout['peer']['run'])
        config=dict(run_id=RID,flows=['5g'],server_ipv4='49.235.168.27',server_port=35943,warmup_s=10,window_s=60,n=10,
                    payload_bytes=16384,congestion_control='rmptcp',interfaces={'5g':'wwan0'},source_path=media,local_test=False,
                    sender_board='201',diagnostic='local_201_to_same_cloud_no_radio')
        save('config.json',config)
        files=[HERE/'parallel_tcp.py',HERE/'test_parallel.py']+[ORIGINAL/n for n in ('common.py','native.py','monitor.py','guard.py')]+[OUT/'config.json']
        manifest={p.name:digest(p) for p in files};save('prepared.json',dict(layout=layout,manifest=manifest))
        sftp=b.clients['peer'].open_sftp()
        try:
            mkdir_sftp(sftp,layout['peer']['release'].rsplit('/',1)[0]);sftp.mkdir(layout['peer']['release'])
            for p in files:sftp.put(str(p),layout['peer']['release']+'/'+p.name)
        finally:sftp.close()
        cloud('from pathlib import Path;Path('+repr(layout['cloud']['release'])+').mkdir(parents=True,exist_ok=False)')
        p=subprocess.run([str(SCP),'-P',str(CLOUD_PORT),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',*[str(f) for f in files],CLOUD+':'+layout['cloud']['release']+'/'],capture_output=True,text=True,timeout=60)
        if p.returncode:raise RuntimeError('CLOUD_DEPLOY_FAILED '+p.stderr)
        checks={}
        for role in layout:
            code='import pathlib,hashlib,json;p=pathlib.Path('+repr(layout[role]['release'])+');print(json.dumps({x.name:hashlib.sha256(x.read_bytes()).hexdigest() for x in p.iterdir() if x.is_file()}))'
            checks[role]=json.loads(remote(b,role,code));assert checks[role]==manifest
        save('release_checks.json',checks)
        code='import subprocess;p=subprocess.run(["python3","test_parallel.py"],cwd='+repr(layout['peer']['release'])+',capture_output=True,text=True,timeout=30);print(p.stdout+p.stderr);raise SystemExit(p.returncode)'
        test=b.clients['peer'].exec_command('python3 -c '+shlex.quote(code),timeout=35)
        stdin,stdout,stderr=test;stdin.close();result=dict(stdout=stdout.read().decode(),stderr=stderr.read().decode(),exit=stdout.channel.recv_exit_status());save('board_tests.json',result)
        if result['exit']:raise RuntimeError('201_LOOPBACK_CHECK_FAILED')
        code='import json,sys;sys.path.insert(0,'+repr(layout['peer']['release'])+');from common import ipv4_addresses,command;a=ipv4_addresses();p=command(["ip","-j","route","get","49.235.168.27","from",a["wwan0"][0],"oif","wwan0"]);assert p["exit"]==0 and json.loads(p["stdout"])[0]["dev"]=="wwan0";print(json.dumps(p))'
        save('route_preflight.json',json.loads(board_source(b,'peer',code)))
        print('201 media/hash/route and real TCP loopback tests passed; starting one uplink.',flush=True)
        for role,name,action,folder in [('cloud','receiver','receive','receiver_cloud'),('peer','sender','send','sender201')]:
            argv=['python3',layout[role]['release']+'/parallel_tcp.py',action,'--config',layout[role]['release']+'/config.json','--output',layout[role]['run']+'/'+folder]
            result=boot(b,role,layout[role],name,argv,key);launched.append((role,name));save('started_'+role+'.json',result)
            if role=='cloud':time.sleep(1)
        deadline=time.monotonic()+120
        while time.monotonic()<deadline:
            time.sleep(8);s=json.loads(board_source(b,'peer',status_code(layout['peer'],'sender')));save('status_'+str(time.time_ns())+'.json',s)
            if not s.get('alive'):break
        else:raise TimeoutError('BOUNDED_UPLINK_WAIT')
    except BaseException as e:
        failure=type(e).__name__+': '+str(e);save('failure.json',{'error':failure});print(failure,flush=True)
    finally:
        cleanup=[]
        for role,name in reversed(launched):
            try:
                code=status_code(layout[role],name,stop=True)
                if role=='cloud':
                    p=subprocess.run([str(SSH),'-p',str(CLOUD_PORT),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',CLOUD,'sudo -n python3 -c '+shlex.quote(code)],capture_output=True,text=True,timeout=25)
                    if p.returncode:raise RuntimeError(p.stderr)
                    s=json.loads(p.stdout)
                else:s=json.loads(board_source(b,role,code,sudo=True))
                cleanup.append({'role':role,'status':s});assert not s.get('alive')
            except BaseException as e:cleanup.append({'role':role,'error':str(e)})
        save('cleanup.json',cleanup)
        try:
            after=state(b);save('nodes_after.json',after)
            comparisons={r:{k:before[r]['commands'][k]['exit']==after[r]['commands'][k]['exit']==0 and before[r]['commands'][k]['stdout']==after[r]['commands'][k]['stdout'] for k in ('addresses','routes','endpoints','limits','filter','nat','cc')} for r in after}
            for r in comparisons:
                comparisons[r].update(boot_unchanged=before[r]['boot_id']==after[r]['boot_id'],no_test_processes=not after[r]['processes'],
                    test_port_free=not any(x.split()[3].endswith(':35943') for x in after[r]['commands']['listeners']['stdout'].splitlines()))
            save('network_validation.json',dict(checks=comparisons,all_checks_pass=all(all(x.values()) for x in comparisons.values())))
        except BaseException as e:save('network_snapshot_error.json',{'error':str(e)})
        if launched:
            sftp=b.clients['peer'].open_sftp()
            try:download(sftp,layout['peer']['run']+'/sender201',OUT/'sender201')
            except OSError as e:save('sender_missing.json',{'error':str(e)})
            finally:sftp.close()
            try:
                dest=layout['cloud']['run']+'/receiver.tar.gz'
                code='import tarfile,pathlib,json,hashlib;p=pathlib.Path('+repr(dest)+');\nwith tarfile.open(p,"x:gz") as t:t.add('+repr(layout['cloud']['run']+'/receiver_cloud')+',arcname="receiver_cloud")\nprint(json.dumps({"bytes":p.stat().st_size,"sha256":hashlib.sha256(p.read_bytes()).hexdigest()}))'
                packed='import subprocess;p=subprocess.run(["sudo","-n","python3","-c",'+repr(code)+'],capture_output=True,text=True,timeout=40);print(p.stdout,end="");raise SystemExit(p.returncode)'
                archive_meta=json.loads(cloud(packed,timeout=45));save('cloud_archive_metadata.json',archive_meta)
                archive=OUT/'receiver.tar.gz';p=subprocess.run([str(SCP),'-P',str(CLOUD_PORT),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',CLOUD+':'+dest,str(archive)],capture_output=True,text=True,timeout=120)
                if p.returncode:raise RuntimeError(p.stderr)
                assert digest(archive)==archive_meta['sha256']
                with tarfile.open(archive) as t:
                    for m in t.getmembers():assert (OUT/m.name).resolve().is_relative_to(OUT.resolve()) and (m.isfile() or m.isdir()) and '\\' not in m.name
                    t.extractall(OUT,filter='data')
            except BaseException as e:save('cloud_collection_error.json',{'error':str(e)})
        b.clients['peer'].close()
    if failure:raise RuntimeError(failure)
    r=json.loads((OUT/'receiver_cloud/result.json').read_text());s=json.loads((OUT/'sender201/result.json').read_text())
    summary=dict(run_id=RID,diagnostic_only=True,path='201_wwan0_to_same_cloud',status='COMPLETE' if r['status']==s['status']=='COMPLETE' else 'FAILED',cloud_mbps=r['sum_mbps'])
    save('summary.json',summary);print(json.dumps(summary),flush=True)
if __name__=='__main__':main()
