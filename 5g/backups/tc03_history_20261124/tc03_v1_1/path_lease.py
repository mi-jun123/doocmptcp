"""Optional finite test-path setup. Exact cloud /32 routes and scoped 201 SNAT.

Never changes defaults, WG, endpoint configuration, or existing exact routes.
Run as root; detached watcher starts before apply and always has a finite TTL.
"""
import argparse
try:import fcntl
except ImportError:fcntl=None
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from common import command,identifier,ipv4_addresses,snapshot,write_json

SERVER='49.235.168.27'
PORT=35943

def build_plan(role,run_id,gateway=None):
    identifier(run_id)
    if role=='air':
        import ipaddress
        ipaddress.IPv4Address(gateway)
        return [['ip','route','add',SERVER+'/32','via',gw,'dev',dev,'proto','186','metric',str(metric)]
                for gw,dev,metric in ((gateway,'wwan0',42730),('192.168.1.201','eth1',42731))]
    if role!='gateway':raise ValueError('Unknown role')
    return [['iptables','-w','3','-t','nat','-I','POSTROUTING','-s','192.168.1.206/32',
             '-d',SERVER+'/32','-o','wwan0','-p','tcp','--dport',str(PORT),
             '-m','comment','--comment','TC03PATH_'+run_id,'-j','MASQUERADE']]

def cleanup(data):
    errors=[];records=[]
    for argv in reversed(build_plan(data['role'],data['run_id'],data.get('gateway'))):
        if argv[0]=='ip':
            remove=argv.copy();remove[2]='del'
            r=command(remove);records.append(r)
            if r['exit']:
                current=command(['ip','-j','route','show','exact',SERVER+'/32'])
                try:remaining=[x for x in json.loads(current['stdout']) if x.get('metric')==int(argv[-1]) and str(x.get('protocol'))=='186']
                except (ValueError,TypeError):remaining=[True]
                if current['exit'] or remaining:errors.append(r)
        else:
            check=argv.copy();check[5]='-C'
            exists=command(check);records.append(exists)
            if exists['exit']==0:
                remove=argv.copy();remove[5]='-D';r=command(remove);records.append(r)
                if r['exit']:errors.append(r)
            elif exists['exit']!=1:errors.append(exists)
    return {'errors':errors,'commands':records}

def watch(folder):
    folder=Path(folder);data=json.loads((folder/'lease.json').read_text())
    identifier(data['run_id'])
    if not 10<=data['seconds']<=600:raise ValueError('Invalid lease')
    lock=open('/run/lock/tc03_path_'+data['role']+'.lock','a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    write_json(folder/'watcher.json',{'pid':os.getpid(),'ready':True})
    deadline=time.monotonic()+data['seconds']
    # Parent acknowledgement prevents applying after an already expired watcher.
    while time.monotonic()<deadline and not (folder/'release').exists():time.sleep(.2)
    result=cleanup(data)
    result.update(after=snapshot(),nat_after=command(['iptables','-t','nat','-S']),reason='release' if (folder/'release').exists() else 'lease_expired')
    write_json(folder/'cleanup.json',result)
    lock.close()

def acquire(args):
    if os.geteuid()!=0:raise RuntimeError('ROOT_REQUIRED')
    folder=Path(args.output);folder.mkdir(parents=True,exist_ok=False)
    addresses=ipv4_addresses();expected='192.168.1.206' if args.role=='air' else '192.168.1.201'
    if expected not in addresses.get('eth1',[]):raise RuntimeError('WRONG_BOARD_IDENTITY')
    if not addresses.get('wwan0'):raise RuntimeError('WWAN_MISSING')
    before=snapshot();before['nat']=command(['iptables','-t','nat','-S']);write_json(folder/'before.json',before)
    gateway=None
    if args.role=='air':
        exact=command(['ip','-j','route','show','exact',SERVER+'/32'])
        if exact['exit'] or json.loads(exact['stdout']):raise RuntimeError('EXISTING_EXACT_ROUTE: not changed')
        connections=command(['ss','-Hnt','dst',SERVER])
        if connections['exit'] or connections['stdout'].strip():raise RuntimeError('EXISTING_CLOUD_CONNECTION: not changed')
        routes=json.loads(command(['ip','-j','route','show','default','dev','wwan0'])['stdout'])
        gateway=routes[0]['gateway']
    else:
        if Path('/proc/sys/net/ipv4/ip_forward').read_text().strip()!='1':raise RuntimeError('IP_FORWARD_NOT_ENABLED: not changed')
        route=json.loads(command(['ip','-j','route','get',SERVER])['stdout'])[0]
        if route['dev']!='wwan0':raise RuntimeError('EXPECTED_WWAN_UPLINK: not changed')
    data=dict(role=args.role,run_id=identifier(args.run_id),gateway=gateway,seconds=args.seconds)
    plan=build_plan(args.role,args.run_id,gateway);write_json(folder/'lease.json',data);write_json(folder/'plan.json',plan)
    env=os.environ.copy();env.pop('TC03_PSK',None);env.pop('RK3588_SSH_PASSWORD',None)
    with (folder/'watcher.log').open('x') as log:
        child=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'watch','--output',str(folder)],
            stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True,env=env)
    try:
        deadline=time.monotonic()+4
        while not (folder/'watcher.json').exists() and time.monotonic()<deadline:
            if child.poll() is not None:raise RuntimeError('WATCHER_FAILED')
            time.sleep(.05)
        if not (folder/'watcher.json').exists():raise RuntimeError('WATCHER_NOT_READY')
        applied=[]
        for argv in plan:
            r=command(argv);applied.append(r)
            if r['exit']:raise RuntimeError('PATH_APPLY_FAILED: '+str(r))
        write_json(folder/'applied.json',applied)
        print(json.dumps({'active':True,'role':args.role,'ttl_s':args.seconds,'folder':str(folder)}))
    except BaseException:
        # Cleanup first even when saving evidence fails.
        cleanup(data)
        (folder/'release').touch()
        raise

def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['acquire','release','watch']);p.add_argument('--output',required=True)
    p.add_argument('--role',choices=['air','gateway']);p.add_argument('--run-id');p.add_argument('--seconds',type=int,default=540)
    a=p.parse_args()
    if a.action=='acquire':
        if not 10<=a.seconds<=600:p.error('seconds must be 10..600')
        acquire(a)
    elif a.action=='watch':watch(a.output)
    else:
        folder=Path(a.output);data=json.loads((folder/'lease.json').read_text());result=cleanup(data)
        (folder/'release').touch(exist_ok=True)
        print(json.dumps(result))
        if result['errors']:raise SystemExit(2)

if __name__=='__main__':main()
