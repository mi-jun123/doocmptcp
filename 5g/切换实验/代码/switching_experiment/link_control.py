"""Board-side dual-link control using the existing bounded /32 route runtime."""
import argparse
import json
import os
from common import RUNTIME,ROLES,now,run_id,snapshot
import overlay_route


def execute(action,role,run,mode=None,seconds=180):
    run_id(run)
    if action=='status':
        return {'at':now(),'role':role,'config':ROLES[role],'snapshot':snapshot()}
    if not hasattr(os,'geteuid') or os.geteuid()!=0:raise PermissionError('Run route operations with sudo -n')
    if action=='start':result=overlay_route.start(role,run,seconds)
    elif action=='select':
        if mode not in ['5g','radio']:raise ValueError('select needs --mode 5g or radio')
        result=overlay_route.select(role,run,mode)
    elif action=='reset':result=overlay_route.reset(role,run)
    else:raise ValueError('Unknown action')
    with (RUNTIME/'runs'/run/'link_events.jsonl').open('a',encoding='utf8') as f:
        f.write(json.dumps({'at':now(),'action':action,'result':result},ensure_ascii=False)+'\n')
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['status','start','select','reset'])
    p.add_argument('--role',required=True,choices=ROLES);p.add_argument('--run-id',required=True,type=run_id)
    p.add_argument('--mode',choices=['5g','radio']);p.add_argument('--seconds',type=int,default=180)
    a=p.parse_args()
    print(json.dumps(execute(a.action,a.role,a.run_id,a.mode,a.seconds),ensure_ascii=False))


if __name__=='__main__':main()
