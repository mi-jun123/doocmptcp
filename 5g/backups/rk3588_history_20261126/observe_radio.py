"""Bounded direct-radio observation; no address, route, service or RF changes."""
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import time
from network_lab import command,snapshot,save
from overlay_route import ROLES


def observe(role,output):
    output.mkdir(parents=True,exist_ok=False)
    before=snapshot();started=time.time()
    since=datetime.datetime.fromtimestamp(started,datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
    result={'role':role,'type':'direct_radio_stability_observation','route_changes_performed':False,
            'source_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),'before':before}
    save(output/'observation.json',result)
    result['ping']=command(['ping','-4','-n','-D','-I','eth1','-c','200','-i','0.1','-W','1',ROLES[role]['radio_peer']],timeout=30)
    result['kernel_during_probe']=command(['journalctl','-k','--since',since,'--no-pager','-n','250'],timeout=10)
    result['after']=snapshot();result['elapsed_s']=time.time()-started
    save(output/'observation.json',result)
    print(json.dumps({'role':role,'output':str(output),'ping_exit':result['ping']['exit'],
                      'ping_tail':result['ping']['stdout'].splitlines()[-4:],'kernel':result['kernel_during_probe']['stdout']}))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--role',choices=ROLES,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    observe(a.role,a.output)
