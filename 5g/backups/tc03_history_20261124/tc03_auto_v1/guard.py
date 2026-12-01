"""Leased IPv4/TCP endpoint filter. Own chain only; never routes/PM/defaults."""
import argparse
try:import fcntl
except ImportError:fcntl=None
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

from common import command, write_json

def plan(server,port,allowed,chain):
    ipaddress.IPv4Address(server)
    if not 1024<=port<=65535 or not re.fullmatch(r'TC03_[a-f0-9]{16}',chain):raise ValueError('Invalid guard scope')
    if not allowed or len(allowed)>2:raise ValueError('One or two allowed interface/source pairs required')
    prefix=['iptables','-w','3']
    jump=['OUTPUT','-p','tcp','-d',server+'/32','--dport',str(port),'-j',chain]
    add=[prefix+['-N',chain]]
    for iface,address in allowed:
        if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,15}',iface):raise ValueError('Invalid interface')
        ipaddress.IPv4Address(address)
        add.append(prefix+['-A',chain,'-o',iface,'-s',address+'/32','-j','RETURN'])
    add.append(prefix+['-A',chain,'-j','DROP'])
    add.append(prefix+['-I']+jump)
    return dict(add=add,jump=jump,prefix=prefix,chain=chain)

def cleanup(spec):
    p=spec['prefix'];errors=[]
    exists=command(p+['-C']+spec['jump'])
    if exists['exit'] not in (0,1):errors.append(exists)
    if exists['exit']==0:
        r=command(p+['-D']+spec['jump'])
        if r['exit']!=0:errors.append(r)
    exists=command(p+['-S',spec['chain']])
    if exists['exit'] not in (0,1):errors.append(exists)
    if exists['exit']==0:
        for argv in (p+['-F',spec['chain']],p+['-X',spec['chain']]):
            r=command(argv)
            if r['exit']!=0:errors.append(r)
    return errors

def watch(lease):
    lease=Path(lease);data=json.loads(lease.read_text())
    # Rebuild from validated data, never execute an arbitrary stored command.
    spec=plan(data['server'],data['port'],data['allowed'],data['chain'])
    if not 1<=data['ttl_s']<=180:raise ValueError('Invalid lease duration')
    ready=lease.with_suffix('.watcher_ready');ready.touch(exist_ok=False)
    deadline=time.monotonic()+data['ttl_s']
    def owner_alive():
        try:
            fields=(Path('/proc')/str(data['owner_pid'])/'stat').read_text().rsplit(')',1)[1].split()
            return fields[0]!='Z' and fields[19]==data['owner_start_ticks']
        except OSError:return False
    while time.monotonic()<deadline and owner_alive() and not lease.with_suffix('.done').exists():time.sleep(.2)
    errors=cleanup(spec)
    write_json(lease.with_suffix('.watcher_result.json'),dict(cleanup_errors=errors,reason='done' if lease.with_suffix('.done').exists() else 'owner_exit_or_lease_expiry'))
    return 1 if errors else 0

def inspect_endpoint(server,port):
    """Record the unchanged conflict check; extra process data is diagnostic only."""
    endpoint=server+':'+str(port)
    existing=command(['ss','-Hnt','dst',endpoint])
    reason='ss_unavailable' if existing['exit']!=0 else 'existing_connection' if existing.get('stdout','').strip() else 'clear'
    result=dict(monotonic_ns=time.monotonic_ns(),wall_ns=time.time_ns(),server=server,port=port,
                reason=reason,check=existing,
                states=[line.split()[0] for line in existing.get('stdout','').splitlines() if line.strip()])
    if reason=='existing_connection':
        result['process_details']=command(['ss','-Hntpe','dst',endpoint])
    return result

class Guard:
    def __init__(self,folder,server,port,allowed,ttl_s=120):
        self.folder=Path(folder);self.server=server;self.port=port;self.allowed=allowed;self.ttl=ttl_s
        self.chain='TC03_'+uuid.uuid4().hex[:16]
        self.spec=plan(server,port,allowed,self.chain);self.active=False;self.lock=None;self.child=None
    def __enter__(self):
        if fcntl is None or os.geteuid()!=0:raise RuntimeError('ROOT_REQUIRED_FOR_SCOPED_FILTER: use Linux sudo; no global config changes are needed')
        self.lock=open('/run/lock/tc03_%s_%d.lock'%(self.server,self.port),'a')
        try:fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:self.lock.close();self.lock=None;raise RuntimeError('TEST_ENDPOINT_ALREADY_OWNED')
        # Any existing connection to the dedicated endpoint is a conflict.
        try:
            endpoint=inspect_endpoint(self.server,self.port)
            write_json(self.folder/'endpoint_guard_check.json',endpoint)
            if endpoint['reason']!='clear':
                raise RuntimeError('TEST_ENDPOINT_HAS_EXISTING_CONNECTION_OR_SS_UNAVAILABLE: '+endpoint['reason']+' states='+','.join(endpoint['states']))
        except BaseException:
            self.lock.close();self.lock=None;raise
        self.lease=self.folder/'guard_lease.json'
        try:
            ticks=Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19]
            write_json(self.lease,dict(server=self.server,port=self.port,allowed=self.allowed,chain=self.chain,owner_pid=os.getpid(),owner_start_ticks=ticks,ttl_s=self.ttl))
            with (self.folder/'watcher_output.log').open('x') as f:
                env={k:v for k,v in os.environ.items() if k!='TC03_PSK'}
                self.child=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'watch',str(self.lease)],
                                            stdout=f,stderr=subprocess.STDOUT,start_new_session=True,close_fds=True,env=env)
            for _ in range(50):
                if self.lease.with_suffix('.watcher_ready').exists():break
                if self.child.poll() is not None:raise RuntimeError('GUARD_WATCHER_FAILED')
                time.sleep(.02)
            else:raise RuntimeError('GUARD_WATCHER_NOT_READY')
            for argv in self.spec['add']:
                result=command(argv)
                if result['exit']!=0:raise RuntimeError('SCOPED_FILTER_APPLY_FAILED: '+str(result))
            write_json(self.folder/'guard_plan.json',self.spec)
            self.active=True;return self
        except BaseException:
            self.__exit__(None,None,None);raise
    def __exit__(self,*_):
        counter_result=command(self.spec['prefix']+['-n','-v','-x','-L',self.chain])
        # Cleanup must run even when the evidence disk is full/unwritable.
        errors=cleanup(self.spec);storage_errors=[]
        counts=self.folder/'guard_counters.json'
        try:
            try:
                if not counts.exists():write_json(counts,counter_result)
            except Exception as e:storage_errors.append(str(e))
            if hasattr(self,'lease'):
                try:self.lease.with_suffix('.done').touch(exist_ok=True)
                except OSError as e:storage_errors.append(str(e))
                if self.child:
                    try:self.child.wait(timeout=12)
                    except subprocess.TimeoutExpired:errors.append({'error':'watcher did not exit within cleanup bound'})
                path=self.folder/'guard_cleanup.json'
                try:
                    if not path.exists():write_json(path,dict(errors=errors,chain=self.chain,clean=not errors,storage_errors=storage_errors))
                except Exception as e:storage_errors.append(str(e))
        finally:
            if self.lock:self.lock.close();self.lock=None
            self.active=False
        if errors:raise RuntimeError('GUARD_CLEANUP_INCOMPLETE: inspect guard_cleanup.json; watcher remains bounded')
        if storage_errors:raise RuntimeError('GUARD_EVIDENCE_SAVE_FAILED_AFTER_CLEANUP: '+str(storage_errors))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['watch']);p.add_argument('lease');a=p.parse_args()
    raise SystemExit(watch(a.lease))
