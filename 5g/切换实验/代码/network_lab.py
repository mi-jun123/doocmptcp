"""Bounded two-interface diagnostics and destination-scoped route experiments.

Existing defaults, management NIC, VPN and services are never changed. A route
experiment owns one otherwise absent /32 route, tagged proto186/metric35880.
Legacy model inference and live route-control validation are distinct stages.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime
try:
    import fcntl
except ImportError:
    fcntl=None  # Allow offline plan/unit checks on the Windows authoring host.
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

BASE=Path(__file__).resolve().parent
PROTO=186
METRIC=35880

def now():return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat()
def save(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.tmp');temp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf8');temp.replace(path)

def command(args,timeout=15,check=False):
    p=subprocess.run(args,capture_output=True,text=True,timeout=timeout,env=dict(os.environ,LC_ALL='C'))
    result={'argv':args,'exit':p.returncode,'stdout':p.stdout,'stderr':p.stderr}
    if check and p.returncode:raise RuntimeError(json.dumps(result))
    return result

def snapshot():
    return {'at':now(),'addresses':command(['ip','-j','-4','addr','show']),
            'routes':command(['ip','-j','-4','route','show','table','main']),
            'rules':command(['ip','rule','show']),
            'neighbors':command(['ip','neigh','show']),
            'management_route':command(['ip','route','get','192.168.50.1'])}

def probe(target,interface=None,count=3,wait=1):
    ipaddress.IPv4Address(target)
    if not 1<=count<=20 or not .1<=wait<=3:raise ValueError('Probe bounds')
    argv=['ping','-4','-n','-c',str(count),'-i','0.25','-W',str(wait)]
    if interface:argv+=['-I',interface]
    argv.append(target);start=time.monotonic()
    raw=command(argv,timeout=count*wait+count*.25+5)
    m=re.search(r'(\d+) packets transmitted, (\d+) (?:packets )?received',raw['stdout'])
    transmitted=int(m[1]) if m else count;received=int(m[2]) if m else 0
    rtt=re.search(r'(?:rtt|round-trip) min/avg/max/(?:mdev|stddev) = ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+)',raw['stdout'])
    return {'at':now(),'target':target,'interface':interface,'elapsed_s':time.monotonic()-start,
            'transmitted':transmitted,'received':received,'loss_fraction':1-received/transmitted,
            'rtt_ms':dict(zip(['min','avg','max','mdev'],map(float,rtt.groups()))) if rtt else None,
            'reachable':received>0,'raw':raw}

def interface_info(interface):
    if interface not in {'eth1','wwan0'}:raise ValueError('Only approved experimental interfaces allowed')
    addresses=json.loads(command(['ip','-j','-4','addr','show','dev',interface],check=True)['stdout'])
    a=next(x for x in addresses[0]['addr_info'] if x['family']=='inet' and x['scope']=='global')
    routes=json.loads(command(['ip','-j','-4','route','show','dev',interface],check=True)['stdout'])
    default=next((r for r in routes if r.get('dst')=='default'),{})
    return {'interface':interface,'source':a['local'],'prefixlen':a['prefixlen'],'gateway':default.get('gateway')}

def route_plan(target,link):
    address=ipaddress.IPv4Address(target)
    if address.is_multicast or address.is_loopback or address.is_unspecified or address.is_link_local or address.is_reserved:raise ValueError('Invalid test target')
    if address in ipaddress.IPv4Network('192.168.50.0/24') or address in ipaddress.IPv4Network('10.0.0.0/24'):raise ValueError('Management/VPN prefixes excluded from route experiments')
    info=interface_info(link)
    if str(address)==info['source']:raise ValueError('Target is local interface address')
    direct=address in ipaddress.IPv4Network(f"{info['source']}/{info['prefixlen']}",strict=False)
    argv=['ip','route','replace',str(address)+'/32']
    if not direct:
        if not info['gateway']:raise ValueError('No gateway available for target')
        argv+=['via',info['gateway'],'onlink']
    argv+=['dev',link,'src',info['source'],'proto',str(PROTO),'metric',str(METRIC)]
    return argv

def exact_routes(target):return json.loads(command(['ip','-j','route','show','exact',target+'/32'],check=True)['stdout'])
def owned_routes(target):
    # Ask iproute2 to filter numerically: JSON may render 186 as the name "bgp".
    return json.loads(command(['ip','-j','route','show','exact',target+'/32','proto',str(PROTO),'metric',str(METRIC)],check=True)['stdout'])

def cleanup(target):
    if owned_routes(target):command(['ip','route','del',target+'/32','proto',str(PROTO),'metric',str(METRIC)],check=True)

def watchdog(statefile,owner,timeout):
    # This process has a separate session and survives an SSH/session loss.
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        state=json.loads(statefile.read_text())
        if state.get('finished'):return
        if not Path('/proc/'+str(owner)).exists():break
        time.sleep(.25)
    state=json.loads(statefile.read_text())
    try:cleanup(state['target']);save(statefile.with_name('watchdog_result.json'),{'at':now(),'rolled_back':True})
    except Exception as e:save(statefile.with_name('watchdog_result.json'),{'at':now(),'rolled_back':False,'error':repr(e)})

class ScopedHostRoute:
    def __init__(self,target,out,duration=60):self.target=target;self.out=out;self.duration=duration;self.statefile=out/'route_owner.json';self.guard=None;self.lock=None
    def __enter__(self):
        if fcntl is None or not hasattr(os,'geteuid') or os.geteuid()!=0:raise PermissionError('Route test requires Linux sudo; diagnostics do not')
        self.out.mkdir(parents=True,exist_ok=True)
        # Inter-process lock for this lab's fixed route tag; never touch others.
        self.lock=open(BASE/'.route_test.lock','a')
        fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if exact_routes(self.target):raise RuntimeError('Pre-existing exact /32 route; refusing to replace')
        save(self.statefile,{'target':self.target,'owner_pid':os.getpid(),'finished':False,'started_at':now(),'max_seconds':self.duration})
        self.guard=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'_watchdog','--state',str(self.statefile),'--owner',str(os.getpid()),'--max-seconds',str(self.duration)],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
        return self
    def select(self,interface):
        if exact_routes(self.target) and not owned_routes(self.target):raise RuntimeError('Route ownership changed')
        command(route_plan(self.target,interface),check=True)
        route=command(['ip','route','get',self.target],check=True)
        if 'dev '+interface not in route['stdout']:raise RuntimeError('Kernel selected an unexpected egress')
        return route
    def __exit__(self,*args):
        try:
            cleanup(self.target)
            state=json.loads(self.statefile.read_text());state['finished']=True;state['finished_at']=now();save(self.statefile,state)
            if self.guard:self.guard.wait(timeout=3)
        finally:
            if self.lock:self.lock.close()

def baseline(config,out,count):
    links=config['links'];targets=sorted(set([config['public_probe_target'],links['radio']['peer']]))
    tasks=[(t,v['interface']) for t in targets for v in links.values()]
    before=snapshot()
    with ThreadPoolExecutor(max_workers=4) as pool:measurements=list(pool.map(lambda x:probe(*x,count=count),tasks))
    data={'type':'link_baseline','started_at':before['at'],'config':config,'before':before,'measurements':measurements,'after':snapshot(),
          'note':'Different probe targets are not a same-peer handover test. ICMP does not prove 5G NR RAT or RF frequency.'}
    save(out/'baseline.json',data)
    return data

def switch_test(config,out,target,count,fault_smoke):
    # Require explicit common target for a valid two-way experiment.
    interfaces=[config['links']['5g']['interface'],config['links']['radio']['interface']]
    before=snapshot()
    with ThreadPoolExecutor(max_workers=2) as pool:preflight=list(pool.map(lambda i:probe(target,i,count),interfaces))
    report={'type':'route_switch_fault_smoke' if fault_smoke else 'same_target_route_switch',
            'target':target,'started_at':now(),'preflight':preflight,'before':before,'events':[],
            'controller':'forced schedule with availability fallback; not DDQN','same_session_continuity_tested':False}
    if not all(x['reachable'] for x in preflight) and not fault_smoke:
        report.update(status='blocked_preflight',reason='Target is not reachable through both links; no route change made')
        save(out/'switch_result.json',report);return report
    if fault_smoke and not preflight[0]['reachable']:raise RuntimeError('5G recovery link unavailable; do not force a failed path')
    try:
        with ScopedHostRoute(target,out) as router:
            for interface in [interfaces[0],interfaces[1],interfaces[0]]:
                t=time.perf_counter_ns();route=router.select(interface)
                event={'requested_interface':interface,'selected_route':route,'route_change_ms':(time.perf_counter_ns()-t)/1e6,'at':now(),
                       'measurement':probe(target,count=count)}
                report['events'].append(event);save(out/'switch_result.json',report)
                if not event['measurement']['reachable'] and interface==interfaces[1]:
                    t=time.perf_counter_ns();route=router.select(interfaces[0])
                    report['events'].append({'kind':'availability_fallback','selected_route':route,'route_change_ms':(time.perf_counter_ns()-t)/1e6,'at':now(),'measurement':probe(target,count=count)})
            report['status']='completed_fault_recovery' if fault_smoke else 'completed_route_switch'
    except Exception as e:
        report['status']='error';report['error']=repr(e)
    finally:
        report['after']=snapshot();report['route_cleaned']=not owned_routes(target)
        before_routes=json.loads(before['routes']['stdout']);after_routes=json.loads(report['after']['routes']['stdout'])
        report['original_main_routes_restored']=sorted(before_routes,key=str)==sorted(after_routes,key=str)
        report['management_route_unchanged']=before['management_route']['stdout']==report['after']['management_route']['stdout']
        successful_interfaces=sorted(set(e.get('requested_interface') for e in report['events'] if e.get('requested_interface') and e['measurement']['reachable']))
        report['successful_requested_interfaces']=successful_interfaces
        report['two_way_success']=report['status']=='completed_route_switch' and len(successful_interfaces)==2
        save(out/'switch_result.json',report)
    return report

def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='mode',required=True)
    for name in ['baseline','switch']:
        p=sub.add_parser(name);p.add_argument('--config',type=Path,default=BASE/'board.json');p.add_argument('--output',type=Path,required=True);p.add_argument('--count',type=int,default=3)
        if name=='switch':p.add_argument('--target',required=True);p.add_argument('--fault-smoke',action='store_true')
    p=sub.add_parser('_watchdog');p.add_argument('--state',type=Path,required=True);p.add_argument('--owner',type=int,required=True);p.add_argument('--max-seconds',type=int,default=60)
    args=parser.parse_args()
    if args.mode=='_watchdog':watchdog(args.state,args.owner,args.max_seconds);return
    if not 1<=args.count<=10:parser.error('count must be 1..10')
    config=json.loads(args.config.read_text());args.output.mkdir(parents=True,exist_ok=True)
    if args.mode=='baseline':result=baseline(config,args.output,args.count)
    else:result=switch_test(config,args.output,str(ipaddress.IPv4Address(args.target)),args.count,args.fault_smoke)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    if result.get('status') in {'error','blocked_preflight'}:sys.exit(2)

if __name__=='__main__':
    signal.signal(signal.SIGTERM,lambda *_:(_ for _ in ()).throw(KeyboardInterrupt()))
    main()
