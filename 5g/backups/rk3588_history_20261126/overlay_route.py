"""Lease-scoped, symmetric /32 routing for the two authorized RK3588 peers.

5G uses the existing wg0 connection. Radio uses a direct eth1 route to the
same peer VIP. No default/management/WireGuard configuration is modified.
"""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from network_lab import command,save,now,snapshot,exact_routes,owned_routes,cleanup,PROTO,METRIC

BASE=Path(__file__).resolve().parent
ROLES={'client':{'management':'192.168.50.206','local_vip':'10.0.0.4','peer_vip':'10.0.0.2','radio_peer':'192.168.1.204'},
       'peer':{'management':'192.168.50.204','local_vip':'10.0.0.2','peer_vip':'10.0.0.4','radio_peer':'192.168.1.206'}}

def state_path(run):
    if not re.fullmatch('[A-Za-z0-9_-]{1,80}',run):raise ValueError('Invalid run ID')
    return BASE/'runs'/run/'overlay_lease.json'

def verify_role(role,require_radio=True):
    cfg=ROLES[role]
    addrs=json.loads(command(['ip','-j','-4','addr','show'],check=True)['stdout'])
    bydev={a['ifname']:[x['local'] for x in a['addr_info'] if x['family']=='inet'] for a in addrs}
    if cfg['management'] not in bydev.get('eth0',[]) or cfg['local_vip'] not in bydev.get('wg0',[]):raise RuntimeError('Board identity/address mismatch')
    if require_radio and not any(ipaddress.IPv4Address(cfg['radio_peer']) in ipaddress.IPv4Network(a+'/24',strict=False) for a in bydev.get('eth1',[])):raise RuntimeError('Radio interface/address unavailable')
    return cfg

def start(role,run,seconds):
    if not 30<=seconds<=300:raise ValueError('Lease must be 30..300 seconds')
    cfg=verify_role(role);path=state_path(run)
    if path.exists():raise RuntimeError('Run lease already exists; choose a new run ID')
    if exact_routes(cfg['peer_vip']):raise RuntimeError('Existing exact peer route; refusing to replace')
    route=command(['ip','route','get',cfg['peer_vip']],check=True)
    if 'dev wg0' not in route['stdout']:raise RuntimeError('Expected original VPN path')
    state={'role':role,'config':cfg,'started_at':now(),'deadline_monotonic':time.monotonic()+seconds,'finished':False,'mode':'5g','before':snapshot()}
    save(path,state)
    subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'watchdog','--role',role,'--run',run],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
    return {'lease_started':True,'role':role,'seconds':seconds,'original_route':route}

def select(role,run,mode):
    request_at=now();request_monotonic=time.monotonic()
    cfg=verify_role(role,require_radio=(mode=='radio'));path=state_path(run);state=json.loads(path.read_text())
    if state['finished'] or state['role']!=role or time.monotonic()>=state['deadline_monotonic']:raise RuntimeError('Inactive or expired lease')
    if exact_routes(cfg['peer_vip']) and not owned_routes(cfg['peer_vip']):raise RuntimeError('Peer route belongs to another owner')
    t=time.perf_counter_ns()
    if mode=='radio':
        command(['ip','route','replace',cfg['peer_vip']+'/32','via',cfg['radio_peer'],'dev','eth1','src',cfg['local_vip'],'proto',str(PROTO),'metric',str(METRIC)],check=True)
    else:cleanup(cfg['peer_vip'])
    route=command(['ip','route','get',cfg['peer_vip']],check=True)
    expected='eth1' if mode=='radio' else 'wg0'
    if 'dev '+expected not in route['stdout']:raise RuntimeError('Egress route verification failed')
    state['mode']=mode;state['last_selected_at']=now();save(path,state)
    return {'role':role,'mode':mode,'at':now(),'request_at':request_at,'request_monotonic':request_monotonic,
            'completed_monotonic':time.monotonic(),'change_ms':(time.perf_counter_ns()-t)/1e6,'route':route,
            'vpn_underlay':command(['ip','route','get','47.102.118.202'])}

def reset(role,run):
    cfg=verify_role(role,require_radio=False);path=state_path(run);state=json.loads(path.read_text())
    cleanup(cfg['peer_vip']);state['finished']=True;state['finished_at']=now();save(path,state)
    after=snapshot();save(path.with_name('after_reset.json'),after)
    original=json.loads(state['before']['routes']['stdout']);current=json.loads(after['routes']['stdout'])
    return {'reset':True,'role':role,'owned_route_absent':not owned_routes(cfg['peer_vip']),
            'main_routes_restored':sorted(original,key=str)==sorted(current,key=str),
            'management_route_unchanged':state['before']['management_route']['stdout']==after['management_route']['stdout']}

def watchdog(role,run):
    path=state_path(run)
    while True:
        state=json.loads(path.read_text())
        if state['finished']:return
        if time.monotonic()>=state['deadline_monotonic']:
            result=reset(role,run);result['watchdog_expired']=True;save(path.with_name('watchdog_reset.json'),result);return
        time.sleep(.3)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['start','select','reset','watchdog']);p.add_argument('--role',choices=ROLES,required=True);p.add_argument('--run',required=True);p.add_argument('--mode',choices=['5g','radio']);p.add_argument('--seconds',type=int,default=180)
    a=p.parse_args()
    if os.geteuid()!=0:raise PermissionError('Run with sudo -n')
    if a.action=='start':result=start(a.role,a.run,a.seconds)
    elif a.action=='select':
        if not a.mode:p.error('--mode required')
        result=select(a.role,a.run,a.mode)
    elif a.action=='reset':result=reset(a.role,a.run)
    else:watchdog(a.role,a.run);result={'watchdog':'finished'}
    print(json.dumps(result,ensure_ascii=False))
