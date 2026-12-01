"""Receiver-side shaping linked to the receiver's own A and B results."""
import hashlib
import json
import math
from fractions import Fraction
from pathlib import Path

from auto_plan import AutoPaused,case_path_limits,settings
from cloud_paths import mappings,validate_ids
from cloud_tc import CloudLease,validate as validate_lease
from common import split_warmup_matches,write_json


def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)


def signature(hello):
    fields=('run_id','pair_id','profile','warmup_s','window_s','n','payload_bytes','congestion_control',
            'source_kind','source_sha256','max_mbps','io')
    values={k:hello.get(k) for k in fields}
    values['cloud_settings']=(hello.get('cloud_shaping') or {}).get('settings')
    return canonical(values)


def check_plan(hello,own_a):
    control=hello['cloud_shaping'];plan=control['plan']
    options=settings({'auto_shaping':control['settings'],'max_mbps':None,'modes':['A','B','C'],
                      'shaping_backend':'cloud_ingress'})
    base=plan['baseline_A'];window=own_a['window']
    if (own_a['status']!='COMPLETE' or not own_a['complete_window'] or own_a.get('error')
        or base['session_id']!=own_a['session_id'] or base['unique_bytes']!=window['unique_bytes']
        or base['window_s']!=window['window_s'] or plan['run_id']!=hello['run_id'] or plan['pair_id']!=hello['pair_id']):
        raise AutoPaused('CLOUD_A_BASELINE_MISMATCH')
    a=Fraction(window['unique_bytes']*8)/Fraction(str(window['window_s']))
    if a<=0:raise AutoPaused('CLOUD_A_BASELINE_ZERO')
    for name,ratio in [('5g',Fraction(1)),('radio',Fraction(str(options['radio_ratio'])))]:
        expected=math.ceil(a*ratio*Fraction(str(options['wire_factor_'+name]))/8)*8
        if plan['paths'][name]['rate_bps']!=expected or plan['paths'][name]['ceil_bps']!=expected:
            raise AutoPaused('CLOUD_A_DERIVED_RATE_MISMATCH')
        if not math.isclose(plan['paths'][name]['effective_target_mbps'],float(a*ratio/1_000_000),rel_tol=1e-12):
            raise AutoPaused('CLOUD_PAYLOAD_TARGET_MISMATCH')
    if (type(plan.get('c_radio_unlimited',False)) is not bool
        or plan.get('c_radio_unlimited',False)!=options['c_radio_unlimited']
        or type(plan.get('c_5g_unlimited',False)) is not bool
        or plan.get('c_5g_unlimited',False)!=options['c_5g_unlimited']
        or plan['lease_s']!=options['lease_s'] or plan.get('c_total_cap_bps') is not None or plan.get('retune_after_B')):
        raise AutoPaused('CLOUD_PLAN_POLICY_MISMATCH')
    return plan


def resume_record(path,evidence):
    raw=path.read_bytes()
    value=json.loads(raw)
    if not isinstance(value,dict):raise ValueError('Expected a JSON object in '+str(path))
    evidence.append(dict(path=str(path),sha256=hashlib.sha256(raw).hexdigest()))
    return value


def completed_stage(root,mode,evidence):
    paths=list(root.glob('*/result.json'))
    if len(paths)!=1:raise AutoPaused('CLOUD_RESUME_RESULT_COUNT',str(root))
    path=paths[0]
    result=resume_record(path,evidence)
    session=resume_record(path.with_name('session.json'),evidence)
    hello=session['hello'];window=result['window']
    if (hello!=result['configuration'] or session['transport']!='mptcp' or result['transport']!='mptcp'
        or result['status']!='COMPLETE' or result['complete_window'] is not True or result.get('error')
        or result['local_test'] is not False or hello.get('local_test')
        or any(result[k]!=hello[k] for k in ('run_id','pair_id','session_id','profile','mode'))
        or result['mode']!=mode or result['profile']!='split' or result['session_id']!=path.parent.name
        or result['path_readiness']['ready'] is not True or hello['warmup_s'] not in (0,10) or hello['window_s']!=60
        or not split_warmup_matches(window,hello['warmup_s'])
        or window['window_s']!=60 or window['window_end_ns']-window['window_start_ns']!=60_000_000_000
        or type(window['unique_bytes']) is not int or window['unique_bytes']<=0 or window['bytes_conserved'] is not True
        or window['n'] not in (5,10) or window['n']!=hello['n'] or not path.with_name('frames.jsonl').is_file()):
        raise AutoPaused('CLOUD_RESUME_RESULT_UNVERIFIED',str(path))
    return hello,result


class Coordinator:
    def __init__(self,root,lease_factory=CloudLease,*,stage=None,resume_from=()):
        self.root=Path(root);self.lease_factory=lease_factory;self.a=None;self.a_signature=None
        self.lease=None;self.frozen=None;self.b_done=False;self.identities=None
        self.b_cleanup=None;self.released_b_lease=None;self.c_started=False;self.b_session_id=None
        self.stage=stage;self.attempt_started=False
        self.reverse_plan=None;self.reverse_modes=[];self.reverse_pair=None;self.reverse_released=[]
        if stage not in (None,'A','B','C') or len(resume_from)!={None:0,'A':0,'B':1,'C':2}[stage]:
            raise ValueError('Receiver stage A/B/C requires 0/1/2 completed receiver roots respectively')
        if resume_from:
            roots=[Path(path).resolve() for path in resume_from]
            output=self.root.resolve()
            if (len(set(roots))!=len(roots) or any(output==root or root in output.parents or output in root.parents
                                                   for root in roots)):
                raise ValueError('Resume requires completed receiver roots separate from the new output root')
            try:self.restore(roots)
            except (OSError,ValueError,TypeError,KeyError) as exc:
                raise AutoPaused('CLOUD_RESUME_EVIDENCE_INVALID',str(exc)) from exc

    def restore(self,roots):
        evidence=[]
        a_hello,self.a=completed_stage(roots[0],'A',evidence)
        a_control=a_hello['cloud_shaping'];a_shaping=self.a['cloud_shaping']
        if (a_control['path_ids'] is not None or a_control.get('plan') is not None
            or a_shaping['enabled'] is not True or a_shaping['mode']!='A'
            or a_shaping['applied'] is not False or a_shaping['baseline_only'] is not True):
            raise AutoPaused('CLOUD_RESUME_A_BASELINE_INVALID')
        self.a_signature=signature(a_hello)
        if self.stage=='C':
            b_hello,b_result=completed_stage(roots[1],'B',evidence)
            if signature(b_hello)!=self.a_signature or b_result['session_id']==self.a['session_id']:
                raise AutoPaused('CLOUD_MATCHED_A_CONFIGURATION_MISSING')
            self.b_session_id=b_result['session_id']
            plan=check_plan(b_hello,self.a);self.frozen=canonical(plan)
            self.identities=canonical(validate_ids(b_hello['cloud_shaping']['path_ids']))
            self.restore_released_b(roots[1]/'cloud_shaping',b_result['cloud_shaping'],plan,evidence)
        write_json(self.root/'resume_inputs.json',dict(stage=self.stage,run_id=self.a['run_id'],
            pair_id=self.a['pair_id'],receiver_roots=[str(path) for path in roots],evidence=evidence))

    def restore_released_b(self,folder,receipt,plan,evidence):
        data=resume_record(folder/'lease.json',evidence)
        cleanup=resume_record(folder/'cleanup.json',evidence)
        watcher=resume_record(folder/'watcher_result.json',evidence)
        validate_lease(data)
        if (plan.get('c_5g_unlimited') is not True or plan.get('c_radio_unlimited') is not True
            or receipt['enabled'] is not True or receipt['mode']!='B' or receipt['verified'] is not True
            or receipt['cleanup_verified'] is not True or receipt['lease_held_for_C'] is not False
            or receipt['B_shaper_released_before_C'] is not True or receipt['class_byte_deltas']['radio']<=0
            or canonical(receipt['plan'])!=self.frozen or canonical(data['plan'])!=self.frozen
            or not isinstance(data['before_topology'],list) or data['flows']!=[] or data.get('bypass_flows')
            or not (folder/'release').is_file() or cleanup['watcher']!=watcher or watcher['reason']!='release'
            or any(row['restored'] is not True or row['errors']!=[] or row['ifb']!=data['ifb']
                   or row['root_qdisc_replaced'] is not False for row in (cleanup,watcher))):
            raise AutoPaused('CLOUD_B_SHAPER_NOT_RELEASED')
        # Use the released lease only for live readback. Write new checkpoints in C's root.
        lease=CloudLease(self.root/'cloud_shaping',plan)
        lease.folder.mkdir()
        lease.data=data;lease.result=cleanup;lease.closed=True
        self.released_b_lease=lease;self.b_cleanup=cleanup;self.b_done=True

    def prepare(self,hello,sock,observer):
        control=hello.get('cloud_shaping')
        if hello.get('reverse_fixed') is not None or self.reverse_plan is not None:
            return self.prepare_reverse(hello,sock,observer,control)
        if self.stage:
            if hello.get('mode')!=self.stage or hello.get('profile')!='split' or self.attempt_started:
                raise AutoPaused('CLOUD_RECEIVER_STAGE_MISMATCH')
            self.attempt_started=True
            options=(control or {}).get('settings') or {}
            if (options.get('enabled') is not True or options.get('c_5g_unlimited') is not True
                or options.get('c_radio_unlimited') is not True):
                raise AutoPaused('CLOUD_RECEIVER_STAGE_POLICY_INVALID')
            if self.stage=='A' and control.get('plan') is not None:
                raise AutoPaused('CLOUD_RESUME_A_BASELINE_INVALID')
        if not control:return None
        if hello.get('local_test') or observer is None:raise AutoPaused('CLOUD_REAL_CAPTURE_REQUIRED')
        mode=hello['mode']
        defer_ids=hello.get('profile')=='split' and mode=='A'
        ids=control['path_ids']
        if defer_ids:
            if ids is not None:raise AutoPaused('CLOUD_SPLIT_A_PATH_IDS_MUST_BE_DEFERRED')
        else:validate_ids(ids)
        if mode=='A':
            if self.lease:raise AutoPaused('CLOUD_PREVIOUS_LEASE_ACTIVE')
            self.a=None;self.b_done=False;self.b_cleanup=None;self.released_b_lease=None;self.c_started=False
            self.a_signature=signature(hello)
            self.identities=None if defer_ids else canonical(ids)
            return Session(self,hello,sock,observer,None)
        first_ids=hello.get('profile')=='split' and mode=='B' and self.identities is None
        # Each fresh C connection independently proves its current endpoint IDs in same-token capture.
        fresh_c_ids=self.stage=='C'
        if (self.a is None or signature(hello)!=self.a_signature
            or (not first_ids and not fresh_c_ids and canonical(ids)!=self.identities)
            or (self.stage and hello['session_id'] in (self.a['session_id'],self.b_session_id))):
            raise AutoPaused('CLOUD_MATCHED_A_CONFIGURATION_MISSING')
        plan=check_plan(hello,self.a);frozen=canonical(plan)
        if mode=='B':
            if self.lease or self.b_done:raise AutoPaused('CLOUD_B_REPLAY_NOT_ALLOWED')
            self.lease=self.lease_factory(self.root/'cloud_shaping',plan)
            self.lease.__enter__();self.frozen=frozen
            self.identities=canonical(ids)
        elif mode=='C':
            if not self.b_done or frozen!=self.frozen or self.c_started:raise AutoPaused('CLOUD_C_FROZEN_PLAN_NOT_READY')
            if plan.get('c_5g_unlimited'):
                if self.lease is not None or not self.released_b_lease or not (self.b_cleanup or {}).get('restored'):
                    raise AutoPaused('CLOUD_B_SHAPER_NOT_RELEASED')
                self.c_started=True
                return UnshapedSession(self,hello,sock,observer,plan)
            if not self.lease:raise AutoPaused('CLOUD_C_FROZEN_PLAN_NOT_READY')
            self.c_started=True
        else:raise AutoPaused('CLOUD_MODE_INVALID')
        return Session(self,hello,sock,observer,self.lease)
    def prepare_reverse(self,hello,sock,observer,control):
        from reverse_fixed import ALGORITHM,FixedSession,plan
        if (self.stage or control or self.a or self.lease
                or hello.get('profile')!='formal' or hello.get('local_test')
                or not observer or hello.get('congestion_control')!=ALGORITHM
                or hello.get('max_mbps') is not None):
            raise AutoPaused('REVERSE_FIXED_SESSION_POLICY_INVALID')
        value=plan(hello.get('reverse_fixed'))
        pair=(hello['run_id'],hello['pair_id'])
        mode=hello['mode']
        if len(self.reverse_modes)>=3 or mode!='ABC'[len(self.reverse_modes)]:
            raise AutoPaused('REVERSE_FIXED_STAGE_ORDER')
        if mode=='A' and self.reverse_plan is None:
            self.reverse_plan=value;self.reverse_pair=pair
        elif value!=self.reverse_plan or pair!=self.reverse_pair:
            raise AutoPaused('REVERSE_FIXED_PLAN_OR_PAIR_MISMATCH')
        if mode=='C':
            for lease in self.reverse_released:lease.released_checkpoint('C_before_ready')
            return None
        self.lease=self.lease_factory(self.root/('reverse_fixed_'+mode),value)
        self.lease.__enter__()
        return FixedSession(self.lease,hello,sock)
    def record(self,hello,result):
        if hello.get('reverse_fixed') is not None:
            lease=self.lease
            self.close()
            if result['status']=='COMPLETE':
                capped=result.get('cloud_shaping') or {}
                if hello['mode']=='C' or (capped.get('verified') and capped.get('cleanup_verified')):
                    self.reverse_modes.append(hello['mode'])
                    if lease is not None:self.reverse_released.append(lease)
            return
        if hello.get('cloud_shaping') and hello['mode']=='A' and result['status']=='COMPLETE':self.a=result
    def close(self):
        if self.lease:
            lease=self.lease;self.lease=None;lease.__exit__(None,None,None)


class Session:
    def __init__(self,parent,hello,sock,observer,lease):
        self.parent=parent;self.hello=hello;self.observer=observer;self.lease=lease;self.sock=sock
        self.mode=hello['mode'];self.session=hello['session_id'];self.formal=False;self.paths={}
        self.finished=False
        self.start=None;self.end=None;self.radio_start=None;self.radio_end=None
        self.radio_unlimited=bool(lease and self.mode=='C' and lease.plan.get('c_radio_unlimited'))
        peer,local=sock.getpeername(),sock.getsockname();self.primary=(peer[0],peer[1],local[0],local[1])
        if lease:
            path='radio' if self.mode=='B' else '5g'
            self.lease.add_flow(self.primary,path,self.session);self.paths[self.primary]=path
    def sync(self,packet_evidence):
        if not self.lease or self.finished:return
        if not packet_evidence.get('capable_confirmed'):
            if self.formal:raise AutoPaused('CLOUD_PRIMARY_CAPTURE_LOST')
            return
        current=mappings(self.mode,self.primary,packet_evidence,self.hello['cloud_shaping']['path_ids'])
        if self.formal and any(tuple(r['key']) not in self.paths for r in packet_evidence.get('flows',[])):
            raise AutoPaused('CLOUD_NEW_SUBFLOW_DURING_FORMAL_WINDOW')
        for key,path in current.items():
            if key in self.paths:
                if self.paths[key]!=path:raise AutoPaused('CLOUD_PATH_MAPPING_CHANGED')
            elif self.formal:raise AutoPaused('CLOUD_UNSHAPED_FLOW_DURING_WINDOW')
            else:
                if self.radio_unlimited and path=='radio':self.lease.add_bypass_flow(key,path,self.session)
                else:self.lease.add_flow(key,path,self.session)
                self.paths[key]=path
    def radio_payload_bytes(self,packet_evidence):
        total=0
        for row in packet_evidence.get('flows',[]):
            if self.paths.get(tuple(row['key']))!='radio':continue
            value=row.get('incoming_payload_bytes')
            if type(value) is not int or value<0:raise AutoPaused('CLOUD_RADIO_CAPTURE_COUNTER_MISSING')
            total+=value
        return total
    def window_start(self,packet_evidence):
        if not self.lease:return
        self.sync(packet_evidence)
        expected={'radio'} if self.mode=='B' else {'5g','radio'}
        if set(self.paths.values())!=expected:raise AutoPaused('CLOUD_REQUIRED_PATH_MAPPING_MISSING')
        if self.radio_unlimited:self.radio_start=self.radio_payload_bytes(packet_evidence)
        self.start=self.lease.snapshot(self.mode+'_window_start');self.formal=True
    def window_end(self):
        if self.radio_unlimited:
            packet_evidence=self.observer.snapshot_for(self.sock)
            self.sync(packet_evidence);self.radio_end=self.radio_payload_bytes(packet_evidence)
        if self.lease:self.end=self.lease.snapshot(self.mode+'_window_end')
    def finish(self,success):
        self.finished=True
        if not self.lease:return {'enabled':True,'mode':'A','applied':False,'baseline_only':True}
        counts={};expected=['radio'] if self.mode=='B' else ['5g'] if self.radio_unlimited else ['5g','radio']
        verified=bool(success and self.start and self.end)
        if self.start and self.end:
            counts={p:self.end['class_bytes'][p]-self.start['class_bytes'][p] for p in ('5g','radio')}
            verified=verified and all(counts[p]>0 for p in expected)
        bypass_verified=None;radio_delta=None
        if self.radio_unlimited:
            radio_keys={k for k,p in self.paths.items() if p=='radio'}
            bypass_verified=bool(radio_keys and self.start and self.end and all(
                radio_keys<={tuple(r['tuple']) for r in checkpoint.get('bypass_flows',[]) if r['path']=='radio' and r['session']==self.session}
                and not any(tuple(r['tuple']) in radio_keys for r in checkpoint['flows']) for checkpoint in (self.start,self.end)))
            if self.radio_start is not None and self.radio_end is not None:radio_delta=self.radio_end-self.radio_start
            verified=verified and bypass_verified and radio_delta is not None and radio_delta>0
        result={'enabled':True,'mode':self.mode,'location':'cloud_eth0_ingress_owned_IFB','verified':verified,
            'path_mappings':[{'tuple':list(k),'path':v} for k,v in self.paths.items()],
            'window_start_checkpoint':self.start,'window_end_checkpoint':self.end,'class_byte_deltas':counts,
            'class_bytes_are_goodput':False,'plan':self.lease.plan,'cleanup_verified':False,
            'path_limits':case_path_limits(self.lease.plan,self.mode),'radio_unlimited':self.radio_unlimited,
            'radio_bypass_verified':bypass_verified,'radio_capture_tcp_payload_delta':radio_delta,
            'radio_capture_bytes_are_goodput':False}
        if self.mode=='B' and success and verified:
            self.lease.remove_session(self.session)
            if self.lease.plan.get('c_5g_unlimited'):
                self.parent.close()
                self.parent.b_cleanup=getattr(self.lease,'result',{})
                if not self.parent.b_cleanup.get('restored'):raise AutoPaused('CLOUD_B_SHAPER_NOT_RELEASED')
                self.parent.released_b_lease=self.lease
                result.update(cleanup_verified=True,lease_held_for_C=False,B_shaper_released_before_C=True)
            else:result['lease_held_for_C']=True
            self.parent.b_done=True
        else:
            self.parent.close();result['cleanup_verified']=bool(getattr(self.lease,'result',{}).get('restored'))
        if not verified:raise AutoPaused('CLOUD_SHAPING_PROGRESS_NOT_VERIFIED')
        return result


class UnshapedSession:
    """C has no test qdisc/filter; retain identity, progress and absence proofs."""
    def __init__(self,parent,hello,sock,observer,plan):
        self.parent=parent;self.hello=hello;self.sock=sock;self.observer=observer;self.plan=plan
        self.mode='C';self.session=hello['session_id'];self.formal=False;self.finished=False
        peer,local=sock.getpeername(),sock.getsockname()
        self.primary=(peer[0],peer[1],local[0],local[1]);self.paths={self.primary:'5g'}
        self.start=None;self.end=None;self.start_payload=None;self.end_payload=None
        self.before_ready=self.checkpoint('C_unshaped_before_ready')
    def checkpoint(self,label):
        return self.parent.released_b_lease.released_checkpoint(label)
    def sync(self,packet_evidence):
        if self.finished:return
        if not packet_evidence.get('capable_confirmed'):
            if self.formal:raise AutoPaused('CLOUD_PRIMARY_CAPTURE_LOST')
            return
        current=mappings('C',self.primary,packet_evidence,self.hello['cloud_shaping']['path_ids'])
        if self.formal and any(tuple(r['key']) not in self.paths for r in packet_evidence.get('flows',[])):
            raise AutoPaused('CLOUD_NEW_SUBFLOW_DURING_FORMAL_WINDOW')
        for key,path in current.items():
            if key in self.paths:
                if self.paths[key]!=path:raise AutoPaused('CLOUD_PATH_MAPPING_CHANGED')
            elif self.formal:raise AutoPaused('CLOUD_UNIDENTIFIED_FLOW_DURING_WINDOW')
            else:self.paths[key]=path
    def payload_counts(self,packet_evidence):
        totals={'5g':0,'radio':0}
        for row in packet_evidence.get('flows',[]):
            path=self.paths.get(tuple(row['key']))
            if path is None:continue
            value=row.get('incoming_payload_bytes')
            if type(value) is not int or value<0:raise AutoPaused('CLOUD_PATH_CAPTURE_COUNTER_MISSING')
            totals[path]+=value
        return totals
    def window_start(self,packet_evidence):
        self.sync(packet_evidence)
        if set(self.paths.values())!={'5g','radio'}:raise AutoPaused('CLOUD_REQUIRED_PATH_MAPPING_MISSING')
        self.start_payload=self.payload_counts(packet_evidence)
        self.start=self.checkpoint('C_unshaped_window_start');self.formal=True
    def window_end(self):
        evidence=self.observer.snapshot_for(self.sock);self.sync(evidence)
        self.end_payload=self.payload_counts(evidence)
        self.end=self.checkpoint('C_unshaped_window_end')
    def finish(self,success):
        self.finished=True
        deltas=None
        if self.start_payload is not None and self.end_payload is not None:
            deltas={p:self.end_payload[p]-self.start_payload[p] for p in ('5g','radio')}
        absent=bool(self.before_ready.get('test_shaper_absent') and self.start and self.end
                    and self.start.get('test_shaper_absent') and self.end.get('test_shaper_absent'))
        restored=bool((self.parent.b_cleanup or {}).get('restored'))
        verified=bool(success and absent and restored and deltas and all(v>0 for v in deltas.values()))
        result={'enabled':True,'mode':'C','location':'cloud_unshaped_after_B_cleanup','applied':False,
            'verified':verified,'plan':self.plan,'path_limits':case_path_limits(self.plan,'C'),
            'unlimited_paths':['5g','radio'],'c_5g_unlimited':True,'radio_unlimited':True,
            'fiveg_bypass_verified':bool(absent and deltas and deltas['5g']>0),
            'radio_bypass_verified':bool(absent and deltas and deltas['radio']>0),
            'B_shaper_released_before_C':restored,'cleanup_verified':bool(restored and absent),
            'path_mappings':[{'tuple':list(k),'path':v} for k,v in self.paths.items()],
            'before_ready_checkpoint':self.before_ready,'window_start_checkpoint':self.start,
            'window_end_checkpoint':self.end,'capture_tcp_payload_deltas':deltas,
            'capture_bytes_are_goodput':False,'class_byte_deltas':{},
            'progress_basis':'Same-token mapped TCP payload counters on both paths; includes framing, control and retransmissions, not unique application goodput'}
        if not verified:raise AutoPaused('CLOUD_UNSHAPED_C_EVIDENCE_NOT_VERIFIED')
        return result
