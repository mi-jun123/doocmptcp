import json,os,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'deployment/rk3588/tc03_v1'))
from manage import JumpBoards,board_source
SOURCE=r'''
import hashlib,json,pathlib,platform,subprocess
r={'kernel':platform.release(),'commands':{},'files':{},'directories':{}}
commands={'cc':['sysctl','net.ipv4.tcp_available_congestion_control','net.ipv4.tcp_congestion_control','net.ipv4.tcp_rmem','net.ipv4.tcp_wmem'],
 'modules':['lsmod'],'module_info':['modinfo','rmptcp'],'compiler':['gcc','--version'],
 'disk':['df','-h','/home/firefly'],'kernel':['uname','-a']}
for k,v in commands.items():
 p=subprocess.run(v,capture_output=True,text=True,timeout=5);r['commands'][k]={'exit':p.returncode,'stdout':p.stdout,'stderr':p.stderr}
for folder in ['/home/firefly','/usr/src','/lib/modules/'+platform.release(),'/sys/module/rmptcp/parameters']:
 p=pathlib.Path(folder)
 try:r['directories'][folder]=[str(x) for x in p.iterdir()]
 except OSError as e:r['directories'][folder]={'error':str(e)}
 if folder.endswith('/parameters') and p.is_dir():
  for x in p.iterdir():r['files'][str(x)]=x.read_text().strip()
for p in pathlib.Path('/home/firefly').glob('*/rmptcp*.c'):
 r['files'][str(p)]={'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'bytes':p.stat().st_size}
print(json.dumps(r))
'''
b=JumpBoards(os.environ['RK3588_SSH_PASSWORD'])
try:
 b.require_air();r=json.loads(board_source(b,'client',SOURCE))
finally:b.close()
out=ROOT/'experiments/new_runs/rk3588/rmptcp_v2_20261102_194955/inventory.json'
out.write_text(json.dumps(r,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
print(json.dumps(r,ensure_ascii=False,indent=2))
