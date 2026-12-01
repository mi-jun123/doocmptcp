"""Bounded diagnostic runner. Existing services/default routes are preserved."""
import hashlib,json,os,secrets,shlex,subprocess,sys,tarfile,time
from pathlib import Path
HERE=Path(__file__).resolve().parent;ROOT=HERE.parents[2];ORIGINAL=HERE.parent/'tc03_v1_3'
sys.path.insert(0,str(ORIGINAL))
from manage import JumpBoards,board_source,cloud,boot,status_code,mkdir_sftp,download,SSH,SCP,CLOUD,CLOUD_PORT
from common import digest
RID='parallel201_20261103_171308';OUT=ROOT/'experiments/new_runs/rk3588'/RID
STATE=r'''
import json,pathlib,subprocess
r={'boot_id':pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip(),'commands':{},'processes':[]}
cmds={'addresses':['ip','-j','-4','addr'],'routes':['ip','-j','-4','route'],'endpoints':['ip','mptcp','endpoint','show'],
 'limits':['ip','mptcp','limits','show'],'filter':['sudo','-n','iptables','-S'],'nat':['sudo','-n','iptables','-t','nat','-S'],
 'cc':['sysctl','-n','net.ipv4.tcp_congestion_control'],'cc_available':['sysctl','-n','net.ipv4.tcp_available_congestion_control'],
 'listeners':['ss','-H','-lnt'],'udp_listeners':['ss','-H','-lnu'],'connections':['ss','-Hnt','dst','49.235.168.27:35943']}
for k,v in cmds.items():
 p=subprocess.run(v,capture_output=True,text=True,timeout=5);r['commands'][k]={'exit':p.returncode,'stdout':p.stdout,'stderr':p.stderr}
for p in pathlib.Path('/proc').iterdir():
 if not p.name.isdigit():continue
 try:
  args=[x.decode(errors='replace') for x in (p/'cmdline').read_bytes().split(b'\0') if x]
  if any(x.endswith('/tc03.py') or x.endswith('/parallel_tcp.py') or x.endswith('/gateway_monitor.py') or x.endswith('/path_lease.py') for x in args):r['processes'].append({'pid':int(p.name),'argv':args})
 except OSError:pass
print(json.dumps(r))
'''
def save(name,r):
 (OUT/name).write_text(json.dumps(r,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
def remote(b,role,code,sudo=False):return cloud(code,timeout=35) if role=='cloud' else board_source(b,role,code,sudo=sudo)
def state(b):return {r:json.loads(remote(b,r,STATE)) for r in ('client','peer','cloud')}
def lease(b,role,layout,action):
 folder=layout[role]['run']+'/path_lease';argv=['python3',layout[role]['release']+'/path_lease.py',action,'--output',folder]
 if action=='acquire':argv+=['--role','air' if role=='client' else 'gateway','--run-id',RID,'--seconds','300']
 code='import subprocess;p=subprocess.run('+repr(argv)+',capture_output=True,text=True,timeout=20);print(p.stdout,end="");raise SystemExit(p.returncode)'
 r=json.loads(board_source(b,role,code,sudo=True));save('lease_'+role+'_'+action+'.json',r);return r

def main():
 OUT.mkdir(parents=True,exist_ok=False);b=JumpBoards(os.environ['RK3588_SSH_PASSWORD'],entry='201')
 layout={r:dict(release=h+'/5g-ddqn-lab/parallel_tcp_v1_1/releases/'+RID,run=h+'/5g-ddqn-lab/runs/'+RID) for r,h in [('client','/home/firefly'),('peer','/home/firefly'),('cloud','/home/ubuntu')]}
 applied=[];launched=[];key=secrets.token_urlsafe(32);failure=None
 config=dict(run_id=RID,server_ipv4='49.235.168.27',server_port=35943,warmup_s=10,window_s=60,n=10,
             payload_bytes=16384,congestion_control='rmptcp',interfaces={'5g':'wwan0','radio':'eth1'},
             source_path='/home/firefly/rmptcp_deploy/media/uav_dji_agriculture_aigei_42mb.mp4',local_test=False,
             gateway_ipv4='192.168.1.201',gateway_observer_port=35944)
 try:
  b.require_air();before=state(b);save('nodes_before.json',before)
  if any(s['processes'] for s in before.values()):raise RuntimeError('EXISTING_TEST_PROCESS: no test started')
  for role,s in before.items():
   if s['commands']['listeners']['exit']!=0 or s['commands']['connections']['exit']!=0:raise RuntimeError('PORT_INVENTORY_FAILED')
   if any(line.split()[3].endswith(':35943') for line in s['commands']['listeners']['stdout'].splitlines()):raise RuntimeError('TEST_PORT_OCCUPIED '+role)
   if s['commands']['connections']['stdout'].strip():raise RuntimeError('EXISTING_TEST_CONNECTION '+role)
  if 'rmptcp' not in before['client']['commands']['cc_available']['stdout'].split():raise RuntimeError('RMPTCP_UNAVAILABLE')
  udp=before['peer']['commands']['udp_listeners']
  if udp['exit']!=0 or any(line.split()[3].endswith(':35944') for line in udp['stdout'].splitlines()):raise RuntimeError('GATEWAY_UDP_PORT_BUSY_OR_UNKNOWN')
  save('config.json',config)
  files=[HERE/n for n in ('parallel_tcp.py','test_parallel.py','gateway_monitor.py')]+[ORIGINAL/n for n in ('common.py','native.py','monitor.py','guard.py','path_lease.py')]+[OUT/'config.json']
  manifest={p.name:digest(p) for p in files};save('prepared.json',dict(layout=layout,manifest=manifest))
  for role in ('client','peer'):
   sftp=b.clients[role].open_sftp()
   try:
    parent=layout[role]['release'].rsplit('/',1)[0];mkdir_sftp(sftp,parent);sftp.mkdir(layout[role]['release'])
    for p in files:sftp.put(str(p),layout[role]['release']+'/'+p.name)
   finally:sftp.close()
  cloud('from pathlib import Path;p=Path('+repr(layout['cloud']['release'])+');p.mkdir(parents=True,exist_ok=False)')
  p=subprocess.run([str(SCP),'-P',str(CLOUD_PORT),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',*[str(f) for f in files],CLOUD+':'+layout['cloud']['release']+'/'],capture_output=True,text=True,timeout=60)
  if p.returncode:raise RuntimeError('CLOUD_DEPLOY_FAILED '+p.stderr)
  checks={}
  for role in layout:
   code='import json,pathlib,hashlib;p=pathlib.Path('+repr(layout[role]['release'])+');print(json.dumps({x.name:hashlib.sha256(x.read_bytes()).hexdigest() for x in p.iterdir() if x.is_file()}))'
   checks[role]=json.loads(remote(b,role,code));assert checks[role]==manifest
  save('release_checks.json',checks)
  code='import subprocess;p=subprocess.run(["python3","test_parallel.py"],cwd='+repr(layout['client']['release'])+',capture_output=True,text=True,timeout=25);print(p.stdout+p.stderr);raise SystemExit(p.returncode)'
  test=b.execute('client','python3 -c '+shlex.quote(code),check=False,timeout=35)
  save('board_loopback_tests.json',test)
  if test['exit']!=0:raise RuntimeError('BOARD_LOOPBACK_TEST_FAILED: see saved output')
  print('Three-node hashes and Linux two-connection loopback tests passed.',flush=True)
  for role in ('peer','client'):
   lease(b,role,layout,'acquire');applied.append(role)
  # Inspect both real source routes and source file before launching any traffic.
  code='import json,sys,pathlib;sys.path.insert(0,'+repr(layout['client']['release'])+');from common import ipv4_addresses,command;a=ipv4_addresses();r={};\nfor f,i in [("5g","wwan0"),("radio","eth1")]:\n p=command(["ip","-j","route","get","49.235.168.27","from",a[i][0],"oif",i]);r[f]=p;route=json.loads(p["stdout"])[0];assert p["exit"]==0 and route["dev"]==i;assert f!="radio" or route.get("gateway")=="192.168.1.201"\nassert pathlib.Path('+repr(config['source_path'])+').is_file();print(json.dumps(r))'
  save('preflight.json',json.loads(board_source(b,'client',code)))
  argv=['python3',layout['peer']['release']+'/gateway_monitor.py','--config',layout['peer']['release']+'/config.json','--output',layout['peer']['run']+'/gateway201']
  pid=boot(b,'peer',layout['peer'],'gateway',argv,key);launched.append(('peer','gateway'));save('started_peer.json',pid)
  time.sleep(.5)
  ready=json.loads(board_source(b,'peer','import pathlib,json;p=pathlib.Path('+repr(layout['peer']['run']+'/gateway201/ready.json')+');print(p.read_text())'))
  save('gateway_ready.json',ready)
  for role,name,action,folder in [('cloud','receiver','receive','receiver_cloud'),('client','sender','send','sender206')]:
   argv=['python3',layout[role]['release']+'/parallel_tcp.py',action,'--config',layout[role]['release']+'/config.json','--output',layout[role]['run']+'/'+folder]
   pid=boot(b,role,layout[role],name,argv,key);launched.append((role,name));save('started_'+role+'.json',pid)
   if role=='cloud':time.sleep(1)
  deadline=time.monotonic()+120
  while time.monotonic()<deadline:
   time.sleep(8);s=json.loads(board_source(b,'client',status_code(layout['client'],'sender')))
   save('status_'+str(time.time_ns())+'.json',s)
   if not s.get('alive'):break
  else:raise TimeoutError('BOUNDED_SENDER_WAIT_EXCEEDED')
 except BaseException as exc:
  failure=type(exc).__name__+': '+str(exc);save('failure.json',{'error':failure});print(failure,flush=True)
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
  for role in reversed(applied):
   try:lease(b,role,layout,'release')
   except BaseException as e:cleanup.append({'lease':role,'error':str(e)})
  save('cleanup.json',cleanup)
  time.sleep(.5)
  try:
   after=state(b);save('nodes_after.json',after)
   comparisons={r:{k:before[r]['commands'][k]['exit']==after[r]['commands'][k]['exit']==0 and before[r]['commands'][k]['stdout']==after[r]['commands'][k]['stdout'] for k in ('addresses','routes','endpoints','limits','filter','nat','cc')} for r in after}
   for r in comparisons:
    comparisons[r]['boot_unchanged']=before[r]['boot_id']==after[r]['boot_id'];comparisons[r]['no_test_processes']=not after[r]['processes']
    comparisons[r]['test_port_free']=after[r]['commands']['listeners']['exit']==0 and not any(line.split()[3].endswith(':35943') for line in after[r]['commands']['listeners']['stdout'].splitlines())
    if r=='peer':comparisons[r]['observer_port_free']=after[r]['commands']['udp_listeners']['exit']==0 and not any(line.split()[3].endswith(':35944') for line in after[r]['commands']['udp_listeners']['stdout'].splitlines())
   save('network_validation.json',{'checks':comparisons,'all_checks_pass':all(all(x.values()) for x in comparisons.values())})
  except BaseException as e:save('snapshot_error.json',{'error':str(e)})
  for role,folder in [('client','sender206'),('peer','gateway201'),('peer','path_lease')]:
   sftp=b.clients[role].open_sftp()
   try:download(sftp,layout[role]['run']+'/'+folder,OUT/('path_lease201' if folder=='path_lease' else folder))
   except OSError as e:save('missing_'+role+'.json',{'error':str(e)})
   finally:sftp.close()
  if 'client' in applied:
   sftp=b.clients['client'].open_sftp()
   try:download(sftp,layout['client']['run']+'/path_lease',OUT/'path_lease206')
   finally:sftp.close()
  if launched:
   try:
    dest=layout['cloud']['run']+'/receiver.tar.gz'
    code='import tarfile,hashlib,pathlib,json;p=pathlib.Path('+repr(dest)+');\nwith tarfile.open(p,"x:gz") as t:t.add('+repr(layout['cloud']['run']+'/receiver_cloud')+',arcname="receiver_cloud")\nprint(json.dumps({"bytes":p.stat().st_size,"sha256":hashlib.sha256(p.read_bytes()).hexdigest()}))'
    packed='import subprocess;p=subprocess.run(["sudo","-n","python3","-c",'+repr(code)+'],capture_output=True,text=True,timeout=40);print(p.stdout,end="");raise SystemExit(p.returncode)'
    packing=json.loads(cloud(packed,timeout=45));save('cloud_archive_metadata.json',packing)
    archive=OUT/'receiver.tar.gz'
    p=subprocess.run([str(SCP),'-P',str(CLOUD_PORT),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',CLOUD+':'+dest,str(archive)],capture_output=True,text=True,timeout=120)
    if p.returncode:raise RuntimeError(p.stderr)
    assert digest(archive)==packing['sha256']
    with tarfile.open(archive) as t:
     for m in t.getmembers():
      assert (OUT/m.name).resolve().is_relative_to(OUT.resolve()) and (m.isfile() or m.isdir()) and '\\' not in m.name
     t.extractall(OUT,filter='data')
   except BaseException as e:save('cloud_collection_error.json',{'error':str(e)})
  b.close()
 if failure:raise RuntimeError(failure)
 r=json.loads((OUT/'receiver_cloud/result.json').read_text());s=json.loads((OUT/'sender206/result.json').read_text())
 save('summary.json',dict(run_id=RID,diagnostic_only=True,single_session_aggregation=False,
                        status='COMPLETE' if r['status']==s['status']=='COMPLETE' else 'FAILED',sum_mbps=r['sum_mbps'],
                        flow_mbps={f:x['window']['average_mbps'] for f,x in r['flows'].items()},common_window=True))
 print(json.dumps(read_summary:=json.loads((OUT/'summary.json').read_text()),ensure_ascii=False),flush=True)
if __name__=='__main__':main()
