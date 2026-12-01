"""Finite, endpoint-only HTB experiment with owner/expiry rollback.

Only an untouched kernel-default root (handle 0:) is eligible. Custom trees,
classes or filters are refused. Delete only the UUID-owned root; verify that
the kernel's original default topology returns. Never touches routes/PM/eth0.
"""
import contextlib
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid
import platform
try:import fcntl
except ImportError:fcntl=None

from auto_plan import AutoPaused
from common import boot_id,command,write_json


def kernel_config_text():
    for name in ('/proc/config.gz','/boot/config-'+platform.release()):
        try:
            raw=Path(name).read_bytes()
            return name,gzip.decompress(raw).decode() if name.endswith('.gz') else raw.decode()
        except (OSError,ValueError,UnicodeError):continue
    return None,None


def module_ready(name):
    loaded=(Path('/sys/module')/name).is_dir()
    result=command(['modinfo','-F','filename',name])
    installed=result['exit']==0 and bool(result.get('stdout','').strip())
    return dict(loaded=loaded,installed=installed,query=result)


def kernel_tc_capability():
    source,text=kernel_config_text();features={};missing=[]
    for option,module in [('CONFIG_NET_SCH_HTB','sch_htb'),('CONFIG_NET_CLS_FLOWER','cls_flower'),('CONFIG_NET_SCH_FQ_CODEL','sch_fq_codel')]:
        flag=None
        if text:
            if '# '+option+' is not set' in text:flag='n'
            else:
                match=re.search(r'^'+option+r'=(y|m)$',text,re.M)
                if match:flag=match[1]
        status=module_ready(module) if flag in ('n','m') else {'loaded':False,'installed':False,'query':None}
        known_missing=flag in ('n','m') and not (status['loaded'] or status['installed'])
        if known_missing:missing.append(option)
        features[option]=dict(config=flag,module=module,known_missing=known_missing,**status)
    return dict(kernel=platform.release(),config_source=source,
        config_sha256=hashlib.sha256(text.encode()).hexdigest() if text else None,
        features=features,known_missing=missing,ready_for_apply_attempt=not missing,
        note='Read-only capability gate, not proof of shaping; unknown config defers to actual apply/readback')


def observe(iface):
    if iface not in ('wwan0','eth1'):raise AutoPaused('SHAPER_INTERFACE_NOT_ALLOWED',iface)
    result={}
    for name,noun in [('qdiscs','qdisc'),('classes','class'),('filters','filter')]:
        r=command(['tc','-j','-s','-d',noun,'show','dev',iface])
        if r['exit']!=0:raise AutoPaused('TC_INSPECTION_UNAVAILABLE',str(r))
        # Some board iproute2 builds print nothing for an empty class/filter dump.
        # A missing qdisc dump is not evidence of a safe default topology.
        raw=r.get('stdout','').strip()
        try:result[name]=[] if not raw and name in ('classes','filters') else json.loads(raw)
        except ValueError:raise AutoPaused('TC_JSON_UNAVAILABLE',name)
        if not isinstance(result[name],list):raise AutoPaused('TC_JSON_UNAVAILABLE',name)
    result['class_text']=command(['tc','-s','-d','class','show','dev',iface])
    return result


def topology(state):
    return dict(qdiscs=[{k:r.get(k) for k in ('kind','handle','parent','root','options')} for r in state['qdiscs']],
                classes=[{k:r.get(k) for k in ('kind','handle','parent','options')} for r in state['classes']],
                filters=state['filters'])


def default_eligible(state):
    rows=state['qdiscs']
    return (len(rows)==1 and rows[0].get('root') is True and rows[0].get('handle')=='0:'
        and rows[0].get('kind') in ('noqueue','pfifo_fast','fq_codel')
        and not state['classes'] and not state['filters'])


def precheck(config,folder):
    if config.get('local_test'):raise AutoPaused('LIVE_TC_DISABLED_FOR_LOCAL_TEST')
    if (config['server_ipv4'],config['server_port'])!=('49.235.168.27',35943):
        raise AutoPaused('SHAPER_ENDPOINT_NOT_ALLOWED')
    capabilities=kernel_tc_capability()
    write_json(Path(folder)/'kernel_tc_capability.json',capabilities)
    if capabilities['known_missing']:
        raise AutoPaused('KERNEL_TC_FEATURES_UNAVAILABLE',','.join(capabilities['known_missing'])+'; no baseline/traffic or shaper started')
    result={iface:observe(iface) for iface in ('wwan0','eth1')}
    write_json(Path(folder)/'qdisc_before_A.json',result)
    if not all(default_eligible(s) for s in result.values()):
        raise AutoPaused('EXISTING_QDISC_TREE_NOT_COMPATIBLE','No custom qdisc/filter/class is replaced; review read-only inventory first')
    return result


def spec_for(plan,handles):
    if plan['scope']!={'server':'49.235.168.27','port':35943,'protocol':'IPv4/TCP'}:
        raise AutoPaused('SHAPER_ENDPOINT_NOT_ALLOWED')
    out=[]
    for name in ('radio','5g'):
        path=plan['paths'][name];iface=path['interface'];major=handles[name]
        if iface!=('eth1' if name=='radio' else 'wwan0') or not re.fullmatch(r'[1-9a-f][0-9a-f]{3}',major):
            raise AutoPaused('SHAPER_OBJECT_ID_INVALID')
        rate=path['rate_bps']
        if type(rate) is not int or rate!=path['ceil_bps'] or not 1024<=rate<=100_000_000_000:
            raise AutoPaused('SHAPER_RATE_INVALID')
        root=major+':';classid=major+':10'
        commands=[['tc','qdisc','add','dev',iface,'root','handle',root,'htb','default','0','direct_qlen','1000'],
            ['tc','class','add','dev',iface,'parent',root,'classid',classid,'htb','rate',str(rate)+'bit','ceil',str(rate)+'bit','quantum','1514'],
            ['tc','qdisc','add','dev',iface,'parent',classid,'handle',major+':','fq_codel','limit','256','target','5ms','interval','100ms'],
            ['tc','filter','add','dev',iface,'parent',root,'protocol','ip','pref','49151','handle','1',
             'flower','skip_hw','ip_proto','tcp','dst_ip','49.235.168.27/32','dst_port','35943','classid',classid]]
        # A qdisc's handle is unique even when its parent is a class with the same major.
        # Allocate a separate leaf major, deterministically disjoint from the root.
        leaf=format(int(major,16)^0x8000,'x')
        if not int(leaf,16):leaf='1'
        commands[2][commands[2].index('handle')+1]=leaf+':'
        out.append(dict(name=name,interface=iface,handle=root,classid=classid,rate_bps=rate,commands=commands))
    return out


def root_owned(state,spec):
    return any(r.get('root') is True and r.get('handle')==spec['handle'] and r.get('kind')=='htb' for r in state['qdiscs'])


def verify_active(state,spec):
    if not root_owned(state,spec):raise AutoPaused('OWNED_HTB_ROOT_MISSING',spec['interface'])
    root=next(r for r in state['qdiscs'] if r.get('root') is True)
    default=(root.get('options') or {}).get('default')
    if default not in (0,'0','0x0'):raise AutoPaused('HTB_BACKGROUND_BYPASS_NOT_CONFIRMED')
    row=next((r for r in state['classes'] if (r.get('handle') or r.get('classid'))==spec['classid'] and r.get('kind')=='htb'),None)
    if row is None:raise AutoPaused('HTB_CLASS_MISSING',spec['interface'])
    # iproute2 6.1 omits HTB rate/ceil from JSON; validate kernel readback text.
    text=state['class_text']
    if text['exit']!=0:raise AutoPaused('HTB_CLASS_READBACK_FAILED')
    line=next((s for s in text['stdout'].splitlines() if re.search(r'^class htb '+re.escape(spec['classid'])+r'\s',s)),None)
    if line is None:raise AutoPaused('HTB_CLASS_READBACK_FAILED')
    display={}
    for key in ('rate','ceil'):
        m=re.search(r'\b'+key+r'\s+([0-9.]+)([kKMGT]?)bit\b',line)
        if not m:raise AutoPaused('HTB_RATE_FORMAT_UNKNOWN',line)
        value=float(m[1])*{'':1,'k':1000,'K':1000,'M':1e6,'G':1e9,'T':1e12}[m[2]]
        # Human readback is rounded by tc, so this verifies its displayed precision.
        if abs(value-spec['rate_bps'])>max(8,spec['rate_bps']*.002):
            raise AutoPaused('HTB_RATE_READBACK_MISMATCH',line)
        display[key+'_display_bps']=value
    filters=[]
    for row in state['filters']:
        opts=row.get('options') or {};keys=opts.get('keys') or {}
        if (row.get('kind')=='flower' and row.get('protocol')=='ip' and row.get('pref')==49151
            and opts.get('classid')==spec['classid'] and keys.get('ip_proto')=='tcp'
            and keys.get('dst_ip') in ('49.235.168.27','49.235.168.27/32')
            and keys.get('dst_port') in (35943,'35943')):
            filters.append(row)
    if len(filters)!=1:raise AutoPaused('ENDPOINT_FLOWER_READBACK_NOT_CONFIRMED',spec['interface'])
    display.update(rate_readback_is_rounded=True,class_bytes=row_bytes(state,spec))
    return display


def row_bytes(state,spec):
    row=next((r for r in state['classes'] if (r.get('handle') or r.get('classid'))==spec['classid']),{})
    # Basic tc statistics are top-level bytes on supported iproute2 versions.
    value=row.get('bytes')
    return value if type(value) is int and value>=0 else None


def deletion_eligible(state,spec):
    """Also refuse a foreign class/filter grafted under our root handle."""
    if not root_owned(state,spec):return False
    root=next(r for r in state['qdiscs'] if r.get('root') is True)
    if (root.get('options') or {}).get('default') not in (0,'0','0x0'):return False
    if any((r.get('handle') or r.get('classid'))!=spec['classid'] or r.get('kind')!='htb' for r in state['classes']):return False
    for row in state['qdiscs']:
        if row is root:continue
        if row.get('kind')!='fq_codel' or row.get('parent')!=spec['classid']:return False
    for row in state['filters']:
        if row.get('kind')!='flower' or row.get('pref')!=49151 or row.get('protocol')!='ip':return False
        opts=row.get('options') or {}
        if opts:
            keys=opts.get('keys') or {}
            if (opts.get('classid')!=spec['classid'] or opts.get('actions')
                or keys.get('ip_proto')!='tcp' or keys.get('dst_port') not in (35943,'35943')
                or keys.get('dst_ip') not in ('49.235.168.27','49.235.168.27/32')):return False
    return True


@contextlib.contextmanager
def locked(folder):
    with (Path(folder)/'operations.lock').open('a') as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        try:yield
        finally:fcntl.flock(f,fcntl.LOCK_UN)


def cleanup(data):
    errors=[];after={};commands=[]
    for spec in reversed(spec_for(data['plan'],data['handles'])):
        iface=spec['interface']
        try:
            state=observe(iface)
            if root_owned(state,spec):
                if not deletion_eligible(state,spec):raise RuntimeError('FOREIGN_OBJECT_UNDER_OWN_ROOT; automatic deletion refused')
                r=command(['tc','qdisc','del','dev',iface,'root','handle',spec['handle']]);commands.append(r)
                if r['exit']!=0:raise RuntimeError(str(r))
                state=observe(iface)
            if topology(state)!=topology(data['before'][iface]):
                raise RuntimeError('QDISC_RESTORE_MISMATCH_OR_FOREIGN_OWNER; did not delete foreign qdisc')
            after[iface]=state
        except Exception as exc:errors.append(dict(interface=iface,error=str(exc)))
    return dict(errors=errors,after=after,commands=commands,restored=not errors)


def owner_alive(data):
    try:
        fields=(Path('/proc')/str(data['owner_pid'])/'stat').read_text().rsplit(')',1)[1].split()
        return boot_id()==data['boot_id'] and fields[0]!='Z' and fields[19]==data['owner_ticks']
    except OSError:return False


def owner_record():
    return dict(owner_pid=os.getpid(),owner_ticks=Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19],boot_id=boot_id())


def watch(folder):
    folder=Path(folder);data=json.loads((folder/'lease.json').read_text())
    spec_for(data['plan'],data['handles'])
    if not 0<data['expires_ns']-data['created_ns']<=360_000_000_000:raise RuntimeError('INVALID_LEASE')
    with open('/run/lock/tc03_auto_shape.lock','a') as ownership:
        fcntl.flock(ownership,fcntl.LOCK_EX|fcntl.LOCK_NB)
        write_json(folder/'watcher_ready.json',dict(pid=os.getpid(),boot_id=boot_id()))
        while time.monotonic_ns()<data['expires_ns'] and owner_alive(data) and not (folder/'release').exists():time.sleep(.1)
        with locked(folder):result=cleanup(data)
        result['reason']='release' if (folder/'release').exists() else 'owner_exit_or_lease_expiry'
        write_json(folder/'watcher_result.json',result)
    return result


class Lease:
    def __init__(self,folder,plan,before):
        self.folder=Path(folder);self.plan=plan;self.before=before;self.child=None;self.data=None
    def assert_live(self):
        if (not self.data or self.child.poll() is not None or time.monotonic_ns()>=self.data['expires_ns']
            or (self.folder/'release').exists()):raise AutoPaused('SHAPER_LEASE_NOT_LIVE')
    def __enter__(self):
        if fcntl is None or os.geteuid()!=0:raise AutoPaused('LINUX_ROOT_REQUIRED_FOR_TC')
        self.folder.mkdir(parents=True,exist_ok=False)
        current={iface:observe(iface) for iface in self.before}
        if any(not default_eligible(s) or topology(s)!=topology(self.before[iface]) for iface,s in current.items()):
            raise AutoPaused('QDISC_CHANGED_AFTER_A')
        handles={name:format(0x1000+int(uuid.uuid4().hex[:4],16)%0x7000,'04x') for name in ('5g','radio')}
        created=time.monotonic_ns()
        self.data=dict(plan=self.plan,handles=handles,before=self.before,created_ns=created,
            expires_ns=created+self.plan['lease_s']*1_000_000_000,**owner_record())
        write_json(self.folder/'lease.json',self.data)
        env={k:v for k,v in os.environ.items() if k not in ('TC03_PSK','RK3588_SSH_PASSWORD')}
        with (self.folder/'watcher.log').open('x') as f:
            self.child=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'watch',str(self.folder)],
                stdin=subprocess.DEVNULL,stdout=f,stderr=f,env=env,start_new_session=True,close_fds=True)
        applied=[]
        try:
            deadline=time.monotonic()+3
            while not (self.folder/'watcher_ready.json').exists():
                if self.child.poll() is not None or time.monotonic()>=deadline:raise AutoPaused('SHAPER_WATCHER_NOT_READY')
                time.sleep(.02)
            with locked(self.folder):
                for spec in spec_for(self.plan,handles):
                    for argv in spec['commands']:
                        self.assert_live();r=command(argv);applied.append(r)
                        if r['exit']!=0:raise AutoPaused('TC_APPLY_FAILED',str(r))
                    self.assert_live();verify_active(observe(spec['interface']),spec)
            write_json(self.folder/'applied.json',applied)
            return self
        except BaseException as exc:
            try:self.__exit__(None,None,None)
            finally:write_json(self.folder/'apply_failure.json',dict(error=type(exc).__name__+': '+str(exc),commands=applied))
            raise
    def checkpoint(self,label):
        with locked(self.folder):
            self.assert_live();states={};checks={}
            for spec in spec_for(self.plan,self.data['handles']):
                states[spec['name']]=observe(spec['interface'])
                checks[spec['name']]=verify_active(states[spec['name']],spec)
            write_json(self.folder/(label+'.json'),dict(states=states,checks=checks))
        return checks
    def __exit__(self,*_):
        if not self.data:return
        # Cleanup precedes any evidence write, including an unwritable disk failure.
        with locked(self.folder):result=cleanup(self.data)
        try:(self.folder/'release').touch(exist_ok=True)
        finally:
            if self.child:
                try:self.child.wait(timeout=30)
                except subprocess.TimeoutExpired:result['errors'].append({'error':'WATCHER_EXIT_PENDING; independent expiry remains bounded'})
        watcher=self.folder/'watcher_result.json'
        if watcher.exists():
            result['watcher']=json.loads(watcher.read_text())
            if result['watcher'].get('errors'):result['errors'].append({'error':'WATCHER_RESTORE_ERRORS','details':result['watcher']['errors']})
        elif (self.folder/'watcher_ready.json').exists():result['errors'].append({'error':'WATCHER_RESULT_MISSING'})
        result['restored']=not result['errors']
        if not (self.folder/'cleanup.json').exists():write_json(self.folder/'cleanup.json',result)
        if result['errors']:raise AutoPaused('SHAPER_RESTORE_NOT_VERIFIED',str(result['errors']))


def release(folder):
    folder=Path(folder);data=json.loads((folder/'lease.json').read_text())
    if not data.get('boot_id') or data['boot_id']!=boot_id():
        raise AutoPaused('SHAPER_RECOVERY_BOOT_MISMATCH','Do not apply an old lease to a new boot')
    with locked(folder):
        # Prevent the still-running owner from adding objects after this cleanup.
        try:(folder/'release').touch(exist_ok=True)
        finally:result=cleanup(data)
    write_json(folder/('manual_release_'+str(time.time_ns())+'.json'),result)
    return result


if __name__=='__main__':
    if len(sys.argv)!=3 or sys.argv[1] not in ('watch','release'):raise SystemExit('Usage: auto_tc.py watch|release LEASE_FOLDER')
    if fcntl is None or os.geteuid()!=0:raise SystemExit('Linux root required')
    result=watch(sys.argv[2]) if sys.argv[1]=='watch' else release(sys.argv[2])
    print(json.dumps(result));raise SystemExit(1 if result['errors'] else 0)
