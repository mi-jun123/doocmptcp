"""Cloud ingress shaping on an owned IFB. eth0's root qdisc/routes stay intact."""
import contextlib
try:import fcntl
except ImportError:fcntl=None
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

from auto_plan import AutoPaused
from auto_tc import owner_alive,owner_record
from common import command,write_json

PREF=49321


def burst_bytes(rate_bps):
    value=max(32768,math.ceil(rate_bps/8*.01))
    if value>8*1024*1024:raise AutoPaused('CLOUD_BURST_BUDGET_EXCEEDS_IMPLEMENTED_BOUND')
    return value


def parse_classes(raw):
    rows=[]
    for block in re.split(r'(?=^class )',raw,flags=re.M):
        match=re.match(r'class htb ([0-9a-f]+:[0-9a-f]+)\s',block)
        if not match:continue
        count=re.search(r'^\s*Sent (\d+) bytes\b',block,re.M)
        rows.append({'kind':'htb','handle':match[1],'bytes':int(count[1]) if count else None,'raw':block})
    if not rows:raise AutoPaused('CLOUD_CLASS_TEXT_UNRECOGNIZED')
    return rows


def parse_filters(raw):
    rows=[]
    for block in re.split(r'(?=^filter )',raw,flags=re.M):
        match=re.match(r'filter protocol (\S+) pref (\d+) flower\b[^\n]*handle (0x[0-9a-f]+|\d+)',block)
        if not match:continue
        options={'handle':int(match[3],0),'keys':{}}
        for key in ('ip_proto','src_ip','dst_ip','src_port','dst_port'):
            value=re.search(r'^\s*'+key+r'\s+(\S+)',block,re.M)
            if value:options['keys'][key]=int(value[1]) if key.endswith('_port') else value[1]
        classid=re.search(r'\bclassid ([0-9a-f]+:[0-9a-f]+)',block)
        if classid:options['classid']=classid[1]
        action=re.search(r'mirred[^\n]*Egress Redirect to device (\S+)',block)
        if action:options['actions']=[{'kind':'mirred','to_dev':action[1].rstrip(')'), 'eaction':'redirect','direction':'egress'}]
        rows.append({'kind':'flower','protocol':match[1],'pref':int(match[2]),'options':options})
    if not rows and raw.strip():raise AutoPaused('CLOUD_FILTER_TEXT_UNRECOGNIZED')
    return rows


def query(argv,empty=False):
    r=command(argv)
    if r['exit']!=0:raise AutoPaused('CLOUD_TC_QUERY_FAILED',str(r))
    raw=r.get('stdout','').strip()
    try:return [] if empty and not raw else json.loads(raw)
    except ValueError:
        if 'class' in argv and raw.startswith('class '):return parse_classes(raw)
        if 'filter' in argv and raw.startswith('filter '):return parse_filters(raw)
        raise AutoPaused('CLOUD_TC_JSON_INVALID',str(r))


def run(argv):
    r=command(argv)
    if r['exit']!=0:raise AutoPaused('CLOUD_TC_APPLY_FAILED',str(r))
    return r


def shape_topology(qdiscs):
    return [{k:r.get(k) for k in ('kind','handle','parent','root','options')} for r in qdiscs]


def flow_key(value):
    if len(value)!=4:raise AutoPaused('CLOUD_TUPLE_INVALID')
    source,sport,destination,dport=value
    ipaddress.IPv4Address(source)
    if destination!='10.0.0.10' or dport!=35943 or type(sport) is not int or not 1<=sport<=65535:
        raise AutoPaused('CLOUD_TUPLE_SCOPE_INVALID')
    return source,sport,destination,dport


def validate(data):
    if data['interface']!='eth0' or not re.fullmatch(r'tcc[a-f0-9]{8}',data['ifb']):raise AutoPaused('CLOUD_LEASE_SCOPE_INVALID')
    if not re.fullmatch(r'TC03CLOUD_[a-f0-9]{32}',data['alias']):raise AutoPaused('CLOUD_LEASE_OWNER_INVALID')
    if not 0<data['expires_ns']-data['created_ns']<=360_000_000_000:raise AutoPaused('CLOUD_LEASE_DURATION_INVALID')
    for name in ('5g','radio'):
        path=data['plan']['paths'][name]
        if type(path['rate_bps']) is not int or path['rate_bps']!=path['ceil_bps'] or not 1024<=path['rate_bps']<=100_000_000_000:
            raise AutoPaused('CLOUD_RATE_INVALID')
    for row in data['flows']:
        flow_key(row['tuple'])
        if row['path'] not in ('5g','radio') or type(row['id']) is not int or not 1<=row['id']<=32:
            raise AutoPaused('CLOUD_FLOW_ID_INVALID')
    for row in data.get('bypass_flows',[]):
        flow_key(row['tuple'])
        if row['path']!='radio' or row.get('mode')!='C' or not data['plan'].get('c_radio_unlimited'):
            raise AutoPaused('CLOUD_BYPASS_POLICY_INVALID')


def link(name):
    values=query(['ip','-j','-d','link','show'])
    return next((r for r in values if r['ifname']==name),None)


def owned_link(data,cleanup_partial=False):
    row=link(data['ifb'])
    if row is None:return None
    partial=(cleanup_partial and data.get('creation_confirmed') and data.get('ifindex')==row['ifindex']
        and not row.get('ifalias') and (row.get('linkinfo') or {}).get('info_kind')=='ifb')
    if (row.get('ifalias')!=data['alias'] and not partial) or (data.get('ifindex') and row['ifindex']!=data['ifindex']):
        raise AutoPaused('CLOUD_IFB_FOREIGN_OWNER')
    return row


def filters(device,parent):
    return query(['tc','-j','-s','-d','filter','show','dev',device,'parent',parent],empty=True)


def filter_id(row):
    value=(row.get('options') or {}).get('handle',row.get('handle'))
    if isinstance(value,int):return value
    try:return int(str(value),0)
    except ValueError:return None


def tuple_matches(row,flow):
    opts=row.get('options') or {};keys=opts.get('keys') or {};source,sport,dest,dport=flow['tuple']
    return (row.get('kind')=='flower' and row.get('protocol')=='ip' and row.get('pref')==PREF
        and filter_id(row)==flow['id'] and keys.get('ip_proto')=='tcp'
        and keys.get('src_ip') in (source,source+'/32') and keys.get('dst_ip') in (dest,dest+'/32')
        and keys.get('src_port') in (sport,str(sport)) and keys.get('dst_port') in (dport,str(dport)))


def selected(rows,flow):return [r for r in rows if tuple_matches(r,flow)]


def redirect_matches(row,data):
    actions=(row.get('options') or {}).get('actions') or []
    return any(a.get('kind')=='mirred' and a.get('to_dev')==data['ifb']
        and a.get('eaction') in ('redirect',None) and a.get('direction') in ('egress',None) for a in actions)


def commands_for(data,flow):
    source,sport,dest,dport=flow_key(flow['tuple']);classid='1:10' if flow['path']=='5g' else '1:20'
    scope=['protocol','ip','pref',str(PREF),'handle',str(flow['id']),'flower','skip_hw',
        'ip_proto','tcp','src_ip',source+'/32','src_port',str(sport),'dst_ip',dest+'/32','dst_port',str(dport)]
    return [['tc','filter','add','dev',data['ifb'],'parent','1:']+scope+['classid',classid],
        ['tc','filter','add','dev','eth0','parent','ffff:']+scope+['action','mirred','egress','redirect','dev',data['ifb']]]


@contextlib.contextmanager
def lock(folder):
    with (Path(folder)/'operations.lock').open('a') as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        try:yield
        finally:fcntl.flock(f,fcntl.LOCK_UN)


def save_data(folder,data):
    validate(data);temp=Path(folder)/('lease_'+uuid.uuid4().hex+'.tmp')
    try:
        with temp.open('x',encoding='utf-8') as f:json.dump(data,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
        os.replace(temp,Path(folder)/'lease.json')
    finally:
        if temp.exists():temp.unlink()


def delete_flow(data,flow):
    errors=[]
    for device,parent in [('eth0','ffff:'),(data['ifb'],'1:')]:
        try:
            if device==data['ifb'] and owned_link(data) is None:continue
            rows=filters(device,parent)
            matching=selected(rows,flow)
            same_id=[r for r in rows if filter_id(r)==flow['id'] and r.get('pref')==PREF]
            if not matching:
                if same_id:raise AutoPaused('CLOUD_FILTER_FOREIGN_OWNER')
                continue
            if len(matching)!=1:raise AutoPaused('CLOUD_FILTER_AMBIGUOUS')
            if device=='eth0' and not redirect_matches(matching[0],data):raise AutoPaused('CLOUD_REDIRECT_FOREIGN_OWNER')
            run(['tc','filter','del','dev',device,'parent',parent,'protocol','ip','pref',str(PREF),'handle',str(flow['id']),'flower'])
        except Exception as exc:errors.append(str(exc))
    return errors


def cleanup(data):
    validate(data);errors=[]
    for row in reversed(data['flows']):errors.extend(delete_flow(data,row))
    try:
        current=query(['tc','-j','-d','qdisc','show','dev','eth0'])
        ingress=[r for r in current if r.get('kind') in ('ingress','clsact')]
        if data.get('ingress_added') and ingress:
            remaining=[r for r in filters('eth0','ffff:') if r.get('options')]
            if remaining:raise AutoPaused('CLOUD_FOREIGN_INGRESS_FILTER_RETAINED')
            if len(ingress)!=1 or ingress[0].get('kind')!='ingress' or ingress[0].get('handle')!='ffff:':raise AutoPaused('CLOUD_INGRESS_FOREIGN_OWNER')
            run(['tc','qdisc','del','dev','eth0','handle','ffff:','ingress'])
        if owned_link(data,cleanup_partial=True):run(['ip','link','del','dev',data['ifb']])
        after=query(['tc','-j','-d','qdisc','show','dev','eth0'])
        if shape_topology(after)!=data['before_topology']:raise AutoPaused('CLOUD_ETH0_QDISC_RESTORE_MISMATCH')
        if link(data['ifb']) is not None:raise AutoPaused('CLOUD_IFB_REMAINS')
    except Exception as exc:errors.append(str(exc))
    return dict(restored=not errors,errors=errors,ifb=data['ifb'],root_qdisc_replaced=False)


def watcher(folder):
    folder=Path(folder);data=json.loads((folder/'lease.json').read_text());validate(data)
    with open('/run/lock/tc03_cloud_ingress.lock','a') as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB);write_json(folder/'watcher_ready.json',{'pid':os.getpid()})
        while time.monotonic_ns()<data['expires_ns'] and owner_alive(data) and not (folder/'release').exists():time.sleep(.1)
        if not owner_alive(data):time.sleep(7) # Let an in-flight bounded tc command finish after owner exit.
        with lock(folder):
            data=json.loads((folder/'lease.json').read_text());result=cleanup(data)
        result['reason']='release' if (folder/'release').exists() else 'owner_exit_or_expiry'
        write_json(folder/'watcher_result.json',result)
    return result


class CloudLease:
    def __init__(self,folder,plan):self.folder=Path(folder);self.plan=plan;self.data=None;self.child=None;self.audit=[];self.closed=False
    def check_live(self):
        if not self.child or self.child.poll() is not None or time.monotonic_ns()>=self.data['expires_ns'] or (self.folder/'release').exists():
            raise AutoPaused('CLOUD_SHAPING_LEASE_NOT_LIVE')
    def __enter__(self):
        if fcntl is None or os.geteuid()!=0:raise AutoPaused('CLOUD_LINUX_ROOT_REQUIRED')
        self.folder.mkdir(parents=True,exist_ok=False)
        before=query(['tc','-j','-d','qdisc','show','dev','eth0'])
        if any(r.get('kind') in ('ingress','clsact') for r in before):raise AutoPaused('CLOUD_EXISTING_INGRESS_NOT_REPLACED')
        ident=uuid.uuid4().hex;created=time.monotonic_ns();name='tcc'+ident[:8]
        if link(name) is not None:raise AutoPaused('CLOUD_IFB_NAME_CONFLICT')
        self.data=dict(interface='eth0',ifb=name,alias='TC03CLOUD_'+ident,ifindex=None,plan=self.plan,flows=[],
            next_id=1,created_ns=created,expires_ns=created+self.plan['lease_s']*1_000_000_000,
            ingress_added=False,before_topology=shape_topology(before),**owner_record())
        save_data(self.folder,self.data)
        env={k:v for k,v in os.environ.items() if k not in ('TC03_PSK','RK3588_SSH_PASSWORD')}
        with (self.folder/'watcher.log').open('x') as f:
            self.child=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'watch',str(self.folder)],
                stdin=subprocess.DEVNULL,stdout=f,stderr=f,start_new_session=True,env=env,close_fds=True)
        try:
            deadline=time.monotonic()+3
            while not (self.folder/'watcher_ready.json').exists():
                if self.child.poll() is not None or time.monotonic()>=deadline:raise AutoPaused('CLOUD_WATCHER_NOT_READY')
                time.sleep(.02)
            with lock(self.folder):
                self.check_live()
                if not Path('/sys/module/ifb').exists():self.audit.append(run(['modprobe','ifb','numifbs=0']))
                self.audit.append(run(['ip','link','add','name',name,'alias',self.data['alias'],'type','ifb']))
                self.data['ifindex']=link(name)['ifindex'];self.data['creation_confirmed']=True;save_data(self.folder,self.data)
                self.audit.append(run(['ip','link','set','dev',name,'alias',self.data['alias']]))
                owned_link(self.data)
                self.audit.append(run(['ip','link','set','dev',name,'up']))
                self.audit.append(run(['tc','qdisc','add','dev',name,'root','handle','1:','htb','default','0']))
                for path,minor,leaf in [('5g','10','10:'),('radio','20','20:')]:
                    rate=self.plan['paths'][path]['rate_bps']
                    burst=burst_bytes(rate)
                    self.audit.append(run(['tc','class','add','dev',name,'parent','1:','classid','1:'+minor,'htb','rate',str(rate)+'bit','ceil',str(rate)+'bit',
                        'burst',str(burst),'cburst',str(burst),'quantum','1514']))
                    self.audit.append(run(['tc','qdisc','add','dev',name,'parent','1:'+minor,'handle',leaf,'fq_codel','limit','256']))
                self.check_live()
                self.audit.append(run(['tc','qdisc','add','dev','eth0','handle','ffff:','ingress']))
                self.data['ingress_added']=True;save_data(self.folder,self.data)
            write_json(self.folder/'applied.json',self.audit);self.snapshot('initial')
            return self
        except BaseException as exc:
            try:self.__exit__(None,None,None)
            finally:write_json(self.folder/'apply_failure.json',{'error':str(exc),'commands':self.audit})
            raise
    def add_flow(self,key,path,session):
        key=flow_key(key)
        with lock(self.folder):
            self.check_live()
            if any(tuple(r['tuple'])==key for r in self.data.get('bypass_flows',[])):
                raise AutoPaused('CLOUD_BYPASS_TUPLE_REASSIGNED')
            previous=next((r for r in self.data['flows'] if tuple(r['tuple'])==key),None)
            if previous:
                if previous['path']!=path or previous['session']!=session:raise AutoPaused('CLOUD_TUPLE_REASSIGNED')
                return previous
            index=self.data['next_id']
            if index>32 or len(self.data['flows'])+len(self.data.get('bypass_flows',[]))>=32:
                raise AutoPaused('CLOUD_FLOW_COUNT_BOUND_EXCEEDED')
            row={'tuple':list(key),'path':path,'id':index,'session':session,'installed_ns':None}
            self.data['next_id']+=1;self.data['flows'].append(row);save_data(self.folder,self.data)
            for argv in commands_for(self.data,row):self.check_live();self.audit.append(run(argv))
            self.verify_flow(row);row['installed_ns']=time.monotonic_ns();save_data(self.folder,self.data)
            return dict(row)
    def verify_bypass_flow(self,key):
        key=flow_key(key)
        if any(tuple(r['tuple'])==key for r in self.data['flows']):
            raise AutoPaused('CLOUD_BYPASS_TUPLE_IS_SHAPED')
        # Every installed filter must still be one of our other exact tuples.
        # An external/wildcard filter makes an unlimited-path claim unprovable.
        for device,parent in [('eth0','ffff:'),(self.data['ifb'],'1:')]:
            for row in filters(device,parent):
                if row.get('options') and not any(tuple_matches(row,flow) for flow in self.data['flows']):
                    raise AutoPaused('CLOUD_BYPASS_FOREIGN_FILTER')
    def add_bypass_flow(self,key,path,session):
        key=flow_key(key)
        with lock(self.folder):
            self.check_live()
            if path!='radio' or not self.plan.get('c_radio_unlimited'):
                raise AutoPaused('CLOUD_BYPASS_POLICY_INVALID')
            previous=next((r for r in self.data.get('bypass_flows',[]) if tuple(r['tuple'])==key),None)
            if previous:
                if previous['session']!=session:raise AutoPaused('CLOUD_BYPASS_TUPLE_REASSIGNED')
                self.verify_bypass_flow(key);return dict(previous)
            if len(self.data['flows'])+len(self.data.get('bypass_flows',[]))>=32:
                raise AutoPaused('CLOUD_FLOW_COUNT_BOUND_EXCEEDED')
            self.verify_bypass_flow(key)
            row={'tuple':list(key),'path':path,'session':session,'mode':'C','verified_ns':time.monotonic_ns()}
            self.data.setdefault('bypass_flows',[]).append(row);save_data(self.folder,self.data)
            return dict(row)
    def verify_flow(self,flow):
        incoming=selected(filters('eth0','ffff:'),flow)
        outgoing=selected(filters(self.data['ifb'],'1:'),flow)
        if len(incoming)!=1 or not redirect_matches(incoming[0],self.data):raise AutoPaused('CLOUD_REDIRECT_READBACK_FAILED')
        if len(outgoing)!=1 or outgoing[0]['options'].get('classid')!=('1:10' if flow['path']=='5g' else '1:20'):
            raise AutoPaused('CLOUD_CLASSIFIER_READBACK_FAILED')
    def snapshot(self,label):
        with lock(self.folder):
            self.check_live();owned_link(self.data)
            classes=query(['tc','-j','-s','-d','class','show','dev',self.data['ifb']])
            text=command(['tc','-s','-d','class','show','dev',self.data['ifb']])
            if text['exit']!=0:raise AutoPaused('CLOUD_RATE_READBACK_FAILED')
            counts={}
            for path,minor in [('5g','10'),('radio','20')]:
                classid='1:'+minor;row=next((r for r in classes if r.get('handle')==classid),None)
                line=next((s for s in text['stdout'].splitlines() if re.search(r'^class htb '+classid+r'\s',s)),None)
                if row is None or line is None:raise AutoPaused('CLOUD_CLASS_MISSING')
                expected=self.plan['paths'][path]['rate_bps']
                for kind in ('rate','ceil'):
                    match=re.search(r'\b'+kind+r'\s+([0-9.]+)([kKMGT]?)bit\b',line)
                    if not match:raise AutoPaused('CLOUD_RATE_FORMAT_UNKNOWN',line)
                    actual=float(match[1])*{'':1,'k':1000,'K':1000,'M':1e6,'G':1e9,'T':1e12}[match[2]]
                    if abs(actual-expected)>max(8,expected*.002):raise AutoPaused('CLOUD_RATE_READBACK_MISMATCH',line)
                counts[path]=row.get('bytes')
                if type(counts[path]) is not int or counts[path]<0:raise AutoPaused('CLOUD_CLASS_BYTES_UNAVAILABLE')
            for row in self.data['flows']:self.verify_flow(row)
            for row in self.data.get('bypass_flows',[]):self.verify_bypass_flow(row['tuple'])
            value={'monotonic_ns':time.monotonic_ns(),'class_bytes':counts,'classes':classes,'text':text,
                   'flows':[dict(r) for r in self.data['flows']],
                   'bypass_flows':[dict(r) for r in self.data.get('bypass_flows',[])]}
            write_json(self.folder/(label+'.json'),value);return value
    def remove_session(self,session):
        with lock(self.folder):
            self.check_live();rows=[r for r in self.data['flows'] if r['session']==session]
            for row in rows:
                errors=delete_flow(self.data,row)
                if errors:raise AutoPaused('CLOUD_SESSION_FILTER_CLEANUP_FAILED',str(errors))
                self.data['flows'].remove(row)
            self.data['bypass_flows']=[r for r in self.data.get('bypass_flows',[]) if r['session']!=session]
            save_data(self.folder,self.data)
    def released_checkpoint(self,label):
        if not self.closed or not getattr(self,'result',{}).get('restored'):
            raise AutoPaused('CLOUD_B_SHAPER_NOT_RELEASED')
        validate(self.data)
        current=query(['tc','-j','-d','qdisc','show','dev','eth0'])
        topology=shape_topology(current)
        if topology!=self.data['before_topology']:raise AutoPaused('CLOUD_UNSHAPED_TOPOLOGY_CHANGED')
        if link(self.data['ifb']) is not None:raise AutoPaused('CLOUD_UNSHAPED_IFB_REMAINS')
        value={'monotonic_ns':time.monotonic_ns(),'test_shaper_absent':True,
               'released_ifb':self.data['ifb'],'eth0_topology':topology,'qdiscs':current,
               'basis':'B cleanup restored baseline; owned IFB absent and eth0 qdisc topology equals pre-B baseline'}
        write_json(self.folder/(label+'.json'),value);return value
    def __exit__(self,*_):
        if not self.data or self.closed:return
        with lock(self.folder):result=cleanup(self.data)
        try:(self.folder/'release').touch(exist_ok=True)
        finally:
            if self.child:
                try:self.child.wait(timeout=35)
                except subprocess.TimeoutExpired:result['errors'].append('CLOUD_WATCHER_EXIT_PENDING')
        p=self.folder/'watcher_result.json'
        if p.exists():
            result['watcher']=json.loads(p.read_text())
            result['errors'].extend(result['watcher'].get('errors',[]))
        elif (self.folder/'watcher_ready.json').exists():result['errors'].append('CLOUD_WATCHER_RESULT_MISSING')
        result['restored']=not result['errors']
        self.closed=True;write_json(self.folder/'cleanup.json',result);self.result=result
        if result['errors']:raise AutoPaused('CLOUD_SHAPING_RESTORE_FAILED',str(result['errors']))


if __name__=='__main__':
    if len(sys.argv)!=3 or sys.argv[1]!='watch':raise SystemExit('Usage: cloud_tc.py watch FOLDER')
    result=watcher(sys.argv[2]);raise SystemExit(0 if result['restored'] else 2)
