import json,os,sys,time
from pathlib import Path
HERE=Path(__file__).resolve().parent;ROOT=HERE.parents[2]
sys.path.insert(0,str(HERE.parent/'tc03_v1_3'))
from manage import JumpBoards,board_source,cloud
rid='parallel201_20261103_171308';base='/home/firefly/5g-ddqn-lab/runs/'+rid+'/sender206'
code=r'''
import json,pathlib
p=pathlib.Path(BASE);r={}
f=p/'samples.jsonl'
if f.exists():
 with f.open('rb') as stream:stream.seek(max(0,f.stat().st_size-65536));lines=stream.read().splitlines()
 rows=[]
 for line in lines:
  try:rows.append(json.loads(line))
  except ValueError:pass
 r['last_samples']=rows[-2:]
for flow in ('5g','radio'):
 f=p/flow/'connected.json'
 if f.exists():r[flow]=json.loads(f.read_text())
f=p/'result.json'
if f.exists():r['result']=json.loads(f.read_text())
print(json.dumps(r))
'''.replace('BASE',repr(base))
b=JumpBoards(os.environ['RK3588_SSH_PASSWORD'],entry='201')
try:
 r=json.loads(board_source(b,'client',code))
 gateway_code='import pathlib,json;p=pathlib.Path('+repr('/home/firefly/5g-ddqn-lab/runs/'+rid+'/gateway201/interfaces.jsonl')+');\nwith p.open("rb") as s:s.seek(max(0,p.stat().st_size-16384));lines=s.read().splitlines()\nrows=[]\nfor line in lines:\n try:rows.append(json.loads(line))\n except ValueError:pass\nprint(json.dumps(rows[-2:]))'
 r['gateway201_last_samples']=json.loads(board_source(b,'peer',gateway_code))
finally:b.close()
out=ROOT/'experiments/new_runs/rk3588'/rid
(out/('progress_'+str(time.time_ns())+'.json')).write_text(json.dumps(r,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
brief={'connected':{f:{'interface':r[f]['interface'],'tcp':r[f]['tcp']} for f in ('5g','radio') if f in r},'status':r.get('result',{}).get('status','RUNNING')}
rows=r.get('last_samples',[])
if len(rows)==2:
 a,z=[x['sample'] for x in rows];dt=(z['monotonic_ns']-a['monotonic_ns'])/1e9
 brief['interface_mbps']={i:8*(z['interfaces'][i]['tx_bytes']-a['interfaces'][i]['tx_bytes'])/dt/1e6 for i in ('wwan0','eth1')}
for f in brief['connected']:brief['connected'][f]['tcp'].pop('raw_hex',None)
gateway=r.get('gateway201_last_samples',[])
if len(gateway)==2:
 a,z=[x['sample'] for x in gateway];dt=(z['monotonic_ns']-a['monotonic_ns'])/1e9
 brief['gateway201_mbps']={i+'_'+direction:8*(z['interfaces'][i][direction+'_bytes']-a['interfaces'][i][direction+'_bytes'])/dt/1e6 for i,direction in [('eth1','rx'),('wwan0','tx')]}
print(json.dumps(brief,ensure_ascii=False,indent=2))
