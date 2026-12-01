"""Read-only final-state record after an experiment; no route mutations."""
import argparse
import json
from pathlib import Path
from network_lab import snapshot,command,save
from overlay_route import ROLES

def collect(role,run):
    cfg=ROLES[role];root=Path(__file__).resolve().parent
    state=snapshot();original=json.loads((root/'runs'/run/'overlay_lease.json').read_text())
    before=json.loads(original['before']['routes']['stdout']);after=json.loads(state['routes']['stdout'])
    leftovers=command(['ip','-j','route','show','proto','186','metric','35880'])
    active=[]
    for d in Path('/proc').iterdir():
        if not d.name.isdigit():continue
        try:
            args=(d/'cmdline').read_bytes().split(b'\0')
            if any(Path(x.decode(errors='replace')).name in {'udp_probe.py','capture_headers.py','overlay_route.py','ping_test.py','capture_ping.py'} for x in args):active.append({'pid':int(d.name),'argv':[x.decode(errors='replace') for x in args if x]})
        except (OSError,PermissionError):pass
    return {'role':role,'state':state,'peer_route':command(['ip','route','get',cfg['peer_vip']]),
            'main_routes_equal_to_pilot_start':sorted(before,key=str)==sorted(after,key=str),
            'tagged_routes':json.loads(leftovers['stdout']) if leftovers['exit']==0 else leftovers,
            'active_experiment_processes':active}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--role',choices=ROLES,required=True);p.add_argument('--run',required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    result=collect(a.role,a.run);save(a.output,result);print(json.dumps({k:v for k,v in result.items() if k!='state'}))
