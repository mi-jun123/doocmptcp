"""Optional finite test-path setup. Exact cloud /32 routes and scoped 201 SNAT.

Never changes defaults, WG, endpoint configuration, or existing exact routes.
Run as root; detached watcher starts before apply and always has a finite TTL.
"""
import argparse
try:import fcntl
except ImportError:fcntl=None
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time

from common import GATEWAY_UPLINKS,RADIO_GATEWAY_IPV4,boot_id,command,identifier,ipv4_addresses,snapshot,write_json
from sender_devices import SENDERS

SERVER='49.235.168.27'
PORT=35943
WINDOWS_GATEWAY='192.168.50.1'
GROUND_ETHERNET='192.168.50.201'

def build_plan(role,run_id,gateway=None,radio_only=False,gateway_uplink='wwan0',sender_device='206'):
    identifier(run_id)
    if role=='air':
        routes=[(RADIO_GATEWAY_IPV4,'eth1',42731)]
        if not radio_only:
            import ipaddress
            ipaddress.IPv4Address(gateway)
            routes.insert(0,(gateway,'wwan0',42730))
        return [['ip','route','add',SERVER+'/32','via',gw,'dev',dev,'proto','186','metric',str(metric)]
                for gw,dev,metric in routes]
    if role!='gateway':raise ValueError('Unknown role')
    if gateway_uplink not in GATEWAY_UPLINKS:raise ValueError('Invalid 201 uplink')
    nat=['iptables','-w','3','-t','nat','-I','POSTROUTING','-s',SENDERS[sender_device]['radio']+'/32',
         '-d',SERVER+'/32','-o',gateway_uplink,'-p','tcp','--dport',str(PORT),
         '-m','comment','--comment','TC03PATH_'+run_id]
    if gateway_uplink=='wwan0':
        return [nat+['-j','MASQUERADE']]
    metric=43000+int(hashlib.sha256(run_id.encode('ascii')).hexdigest()[:7],16)
    route=['ip','route','add',SERVER+'/32','via',WINDOWS_GATEWAY,'dev','eth0','proto','186','metric',str(metric)]
    return [route,nat+['-j','SNAT','--to-source',GROUND_ETHERNET]]


def forwarded_route(server=SERVER,sender_device='206'):
    return command(['ip','-j','-4','route','get',server,'from',SENDERS[sender_device]['radio'],'iif','eth1'])


def checked_route(result):
    if result['exit']:
        raise RuntimeError('201 route lookup failed: '+result.get('stderr',''))
    return json.loads(result['stdout'])[0]


def check_windows_prerequisites(addresses):
    if GROUND_ETHERNET not in addresses.get('eth0',[]):
        raise RuntimeError('WRONG_201_ETH0_ADDRESS')
    neighbor=checked_route(command(['ip','-j','-4','route','get',WINDOWS_GATEWAY,'from',GROUND_ETHERNET]))
    if neighbor.get('dev')!='eth0' or neighbor.get('gateway'):
        raise RuntimeError('WINDOWS_NOT_ON_ETH0_LINK')
    exact=command(['ip','-j','-4','route','show','exact',SERVER+'/32'])
    if exact['exit'] or json.loads(exact['stdout']):
        raise RuntimeError('EXISTING_EXACT_ROUTE: not changed')
    for protocol in ('-ant','-anu'):
        active=command(['ss','-H',protocol,'dst',SERVER])
        connections=[line for line in active['stdout'].splitlines() if line.split() and line.split()[0]!='TIME-WAIT']
        if active['exit'] or connections:
            raise RuntimeError('EXISTING_CLOUD_CONNECTION: not changed')
    endpoints=command(['wg','show','all','endpoints'])
    if endpoints['exit'] or any(row.split()[-1].rsplit(':',1)[0]==SERVER for row in endpoints['stdout'].splitlines() if row.strip()):
        raise RuntimeError('CLOUD_IP_MAY_BE_WIREGUARD_ENDPOINT: not changed')


def probe_windows_forwarding():
    with socket.socket() as connection:
        connection.settimeout(5)
        connection.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b'eth0\0')
        connection.bind((GROUND_ETHERNET,0))
        connection.connect((SERVER,443))
        if not connection.recv(256).startswith(b'SSH-'):
            raise RuntimeError('WINDOWS_CLOUD_SSH_BANNER_MISSING')
        return {'interface':'eth0','local':connection.getsockname(),'remote':connection.getpeername(),'ssh_banner':True}

def cleanup(data):
    errors=[];records=[]
    for argv in reversed(build_plan(data['role'],data['run_id'],data.get('gateway'),data.get('radio_only',False),
                                    data.get('gateway_uplink','wwan0'),data.get('sender_device','206'))):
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
    # A rejected Windows preflight owns neither the host route nor the SNAT.
    result=(cleanup(data) if data.get('gateway_uplink')!='eth0' or (folder/'armed').exists()
            else {'errors':[],'commands':[]})
    result.update(after=snapshot(),nat_after=command(['iptables','-t','nat','-S']),reason='release' if (folder/'release').exists() else 'lease_expired')
    write_json(folder/'cleanup.json',result)
    lock.close()

def acquire(args):
    if os.geteuid()!=0:raise RuntimeError('ROOT_REQUIRED')
    folder=Path(args.output);folder.mkdir(parents=True,exist_ok=False)
    device=getattr(args,'sender_device','206')
    addresses=ipv4_addresses();expected=SENDERS[device]['radio'] if args.role=='air' else RADIO_GATEWAY_IPV4
    if expected not in addresses.get('eth1',[]):raise RuntimeError('WRONG_BOARD_IDENTITY')
    radio_only=getattr(args,'radio_only',False)
    uplink=getattr(args,'gateway_uplink','wwan0')
    via_windows=args.role=='gateway' and uplink=='eth0'
    if args.role=='air' and uplink!='wwan0':raise ValueError('201 uplink applies to the gateway role')
    if radio_only and args.role!='air':raise ValueError('Radio-only route is limited to the air role')
    if not radio_only and not via_windows and not addresses.get('wwan0'):raise RuntimeError('WWAN_MISSING')
    before=snapshot();before['nat']=command(['iptables','-t','nat','-S']);write_json(folder/'before.json',before)
    gateway=None
    if args.role=='air':
        exact=command(['ip','-j','route','show','exact',SERVER+'/32'])
        if exact['exit'] or json.loads(exact['stdout']):raise RuntimeError('EXISTING_EXACT_ROUTE: not changed')
        connections=command(['ss','-Hnt','dst',SERVER])
        if connections['exit'] or connections['stdout'].strip():raise RuntimeError('EXISTING_CLOUD_CONNECTION: not changed')
        if not radio_only:
            routes=json.loads(command(['ip','-j','route','show','default','dev','wwan0'])['stdout'])
            gateway=routes[0]['gateway']
    else:
        if Path('/proc/sys/net/ipv4/ip_forward').read_text().strip()!='1':raise RuntimeError('IP_FORWARD_NOT_ENABLED: not changed')
        if not via_windows and checked_route(command(['ip','-j','route','get',SERVER]))['dev']!='wwan0':
            raise RuntimeError('EXPECTED_WWAN_UPLINK: not changed')
    data=dict(role=args.role,run_id=identifier(args.run_id),gateway=gateway,seconds=args.seconds,boot_id=boot_id(),
              deadline_ns=time.monotonic_ns()+args.seconds*1_000_000_000)
    if radio_only:data['radio_only']=True
    if via_windows:data['gateway_uplink']=uplink
    if device!='206':data['sender_device']=device
    plan=build_plan(args.role,args.run_id,gateway,radio_only,uplink,device);write_json(folder/'lease.json',data);write_json(folder/'plan.json',plan)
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
        if via_windows:
            check_windows_prerequisites(addresses)
            (folder/'armed').touch(exist_ok=False)
        applied=[]
        for argv in plan:
            r=command(argv);applied.append(r)
            if r['exit']:raise RuntimeError('PATH_APPLY_FAILED: '+str(r))
        write_json(folder/'applied.json',applied)
        receipt={'active':True,'role':args.role,'ttl_s':args.seconds,'folder':str(folder)}
        if via_windows:
            route=checked_route(forwarded_route(sender_device=device) if device!='206' else forwarded_route())
            if route.get('dev')!='eth0' or route.get('gateway')!=WINDOWS_GATEWAY:
                raise RuntimeError('EXPECTED_WINDOWS_UPLINK')
            probe=probe_windows_forwarding()
            write_json(folder/'windows_forwarding_probe.json',probe)
            receipt.update(gateway_uplink=route['dev'],windows_forwarding_probe=probe)
        print(json.dumps(receipt))
    except BaseException:
        # A rejected watcher never owned this role's routes.
        if (folder/'watcher.json').exists():
            if not via_windows or (folder/'armed').exists():cleanup(data)
            (folder/'release').touch(exist_ok=True)
        raise

def release_flight(folder, data):
    """Leave a newer flight's routes alone when retrying an old collection."""
    finished = folder/'cleanup.json'
    if finished.exists():
        prior = json.loads(finished.read_text())
        if not prior['errors']:
            return {'state':'ALREADY_RELEASED','errors':[]}
    current_boot = boot_id()
    if current_boot and data.get('boot_id') and current_boot != data['boot_id']:
        return {'state':'EXPIRED_ON_REBOOT','errors':[]}
    if not (folder/'watcher.json').exists():
        return {'state':'NOT_APPLIED','errors':[]}
    (folder/'release').touch(exist_ok=True)
    deadline = time.monotonic()+12
    with open('/run/lock/tc03_path_'+data['role']+'.lock','a') as lock:
        while True:
            if finished.exists() and not json.loads(finished.read_text())['errors']:
                return {'state':'RELEASED_BY_WATCHER','errors':[]}
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    return {'state':'RELEASE_PENDING','errors':['PATH_WATCHER_LOCK_BUSY']}
                time.sleep(.2)
            else:
                # With no watcher, inspect only. The current exact routes could belong to
                # another run that acquired and released the same lock in the meantime.
                return {'state':'RELEASE_UNVERIFIED','errors':['PATH_WATCHER_CLEANUP_MISSING']}


def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['acquire','release','watch']);p.add_argument('--output',required=True)
    p.add_argument('--role',choices=['air','gateway']);p.add_argument('--run-id');p.add_argument('--seconds',type=int,default=540)
    p.add_argument('--flight',action='store_true')
    p.add_argument('--radio-only',action='store_true')
    p.add_argument('--gateway-uplink',choices=GATEWAY_UPLINKS,default='wwan0')
    p.add_argument('--sender-device',choices=SENDERS,default='206')
    a=p.parse_args()
    if a.action=='acquire':
        if not 10<=a.seconds<=600:p.error('seconds must be 10..600')
        acquire(a)
    elif a.action=='watch':watch(a.output)
    else:
        folder=Path(a.output);data=json.loads((folder/'lease.json').read_text())
        if a.flight:result=release_flight(folder,data)
        else:
            result=cleanup(data);(folder/'release').touch(exist_ok=True)
        print(json.dumps(result))
        if result['errors']:raise SystemExit(2)

if __name__=='__main__':main()
