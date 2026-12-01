import json,os,sys,time
from pathlib import Path
from types import SimpleNamespace
HERE=Path(__file__).resolve().parent;ROOT=HERE.parents[2]
sys.path.insert(0,str(HERE.parent/'tc03_v1_3'))
from manage import board_source
sys.path.insert(0,str(HERE.parent/'event_trace_201_v1'))
from remote201 import Boards
rid='uplink201_20261103_172227';base='/home/firefly/5g-ddqn-lab/runs/'+rid
code=r'''
import json,pathlib
base=pathlib.Path(BASE);r={}
p=base/'source.mp4';r['staged_media_bytes']=p.stat().st_size if p.exists() else None
p=base/'sender201/samples.jsonl'
if p.exists():
 with p.open('rb') as s:s.seek(max(0,p.stat().st_size-16384));lines=s.read().splitlines()
 rows=[]
 for line in lines:
  try:rows.append(json.loads(line))
  except ValueError:pass
 r['last_samples']=rows[-2:]
p=base/'sender201/5g/connected.json'
if p.exists():r['connected']=json.loads(p.read_text())
p=base/'sender201/result.json'
if p.exists():r['result']=json.loads(p.read_text())
print(json.dumps(r))
'''.replace('BASE',repr(base))
b=SimpleNamespace(clients={'peer':Boards.connect('192.168.50.201',os.environ['RK3588_SSH_PASSWORD'])})
try:r=json.loads(board_source(b,'peer',code))
finally:b.clients['peer'].close()
out=ROOT/'experiments/new_runs/rk3588'/rid
(out/('progress_'+str(time.time_ns())+'.json')).write_text(json.dumps(r,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
brief={'media_bytes':r['staged_media_bytes'],'status':r.get('result',{}).get('status','STAGING_OR_RUNNING')}
if 'connected' in r:
 t=r['connected']['tcp'];brief['socket']={k:t[k] for k in ('local','peer','cc','protocol','sndbuf')}
rows=r.get('last_samples',[])
if len(rows)==2:
 a,z=[x['sample'] for x in rows];dt=(z['monotonic_ns']-a['monotonic_ns'])/1e9
 brief['wwan0_tx_mbps']=8*(z['interfaces']['wwan0']['tx_bytes']-a['interfaces']['wwan0']['tx_bytes'])/dt/1e6
print(json.dumps(brief,ensure_ascii=False,indent=2))
