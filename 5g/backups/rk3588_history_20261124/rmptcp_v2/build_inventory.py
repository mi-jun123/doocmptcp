import json,os,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'deployment/rk3588/tc03_v1'))
from manage import JumpBoards,board_source
source=r'''
import json,pathlib,platform,subprocess
r={}
for name in ('build','source'):
 p=pathlib.Path('/lib/modules')/platform.release()/name
 r[str(p)]={'target':str(p.resolve()),'exists':p.exists(),'symlink':p.is_symlink()}
 if p.exists():r[str(p)]['contents']=[x.name for x in p.iterdir()][:45]
for folder in ('/home/firefly/rmptcp_deploy','/home/firefly/usr','/home/firefly/uav','/opt','/usr/local/src'):
 p=pathlib.Path(folder)
 try:r[folder]=[str(x) for x in p.iterdir()][:50]
 except OSError as e:r[folder]={'error':str(e)}
r['builtin']=[x for x in pathlib.Path('/lib/modules/'+platform.release()+'/modules.builtin').read_text().splitlines() if 'mptcp' in x]
print(json.dumps(r))
'''
b=JumpBoards(os.environ['RK3588_SSH_PASSWORD'])
try:b.require_air();r=json.loads(board_source(b,'client',source))
finally:b.close()
(ROOT/'experiments/new_runs/rk3588/rmptcp_v2_20261102_194955/build_inventory.json').write_text(json.dumps(r,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
print(json.dumps(r,ensure_ascii=False,indent=2))
