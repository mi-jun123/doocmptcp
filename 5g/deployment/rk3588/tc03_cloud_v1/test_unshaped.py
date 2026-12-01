"""C both paths unshaped, B cleanup ordering, and no false unlimited receipts."""
import copy
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from auto_plan import AutoPaused,case_path_limits,make_plan,settings
from cloud_coordinator import Coordinator,UnshapedSession,check_plan
from cloud_flow import execute
from cloud_tc import CloudLease,shape_topology
from common import write_json
from stage_control import StageControl, issue_start, stage_state
from test_auto import cfg,observed
from test_cloud import evidence,hello


def configuration():
    c=cfg();c['shaping_backend']='cloud_ingress'
    c['auto_shaping'].update(c_radio_unlimited=True,c_5g_unlimited=True)
    return c


class Lease:
    def __init__(self,folder,plan):
        self.plan=plan;self.counts={'5g':0,'radio':0};self.closed=False;self.absent=True
        self.added=[];self.events=[];self.restore=True
    def __enter__(self):self.events.append('apply_B');return self
    def add_flow(self,key,path,session):self.added.append((key,path,session));self.events.append('add_'+path)
    def snapshot(self,label):return {'class_bytes':dict(self.counts)}
    def remove_session(self,session):self.events.append('remove_B_filters')
    def __exit__(self,*args):
        self.closed=True;self.events.append('cleanup_B');self.result={'restored':self.restore}
    def released_checkpoint(self,label):
        if not self.closed or not self.result['restored']:raise AutoPaused('CLOUD_B_SHAPER_NOT_RELEASED')
        if not self.absent:raise AutoPaused('CLOUD_UNSHAPED_TOPOLOGY_CHANGED')
        self.events.append(label);return {'test_shaper_absent':True}


class Sock:
    def getpeername(self):return ('203.0.113.1',40000)
    def getsockname(self):return ('10.0.0.10',35943)


class Observer:
    def __init__(self):self.current=None
    def snapshot_for(self,sock):return self.current


class FullUnshapedTests(unittest.TestCase):
    def setUp(self):
        self.c=configuration();self.a=observed(self.c);self.plan=make_plan(self.c,self.a)
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.instances=[]
        def factory(folder,plan):
            lease=Lease(folder,plan);self.instances.append(lease);return lease
        self.co=Coordinator(Path(self.temp.name),lease_factory=factory);self.observer=Observer()
        h=hello(self.c,'A',None);self.co.prepare(h,Sock(),self.observer);self.co.record(h,self.a['receiver_result'])
    def finish_B(self,restore=True):
        b=self.co.prepare(hello(self.c,'B',self.plan),Sock(),self.observer)
        b.window_start(evidence(b.primary,join=False));self.instances[0].counts['radio']+=1000
        b.window_end();self.instances[0].restore=restore
        return b.finish(True)
    def begin_C(self):
        c=self.co.prepare(hello(self.c,'C',self.plan),Sock(),self.observer)
        self.observer.current=evidence(c.primary);c.window_start(self.observer.current)
        return c
    def test_plan_exposes_no_C_path_or_total_limit_and_keeps_B_limit(self):
        self.assertEqual(case_path_limits(self.plan,'C'),{'5g':None,'radio':None})
        self.assertEqual(case_path_limits(self.plan,'B')['radio']['rate_bps'],12_960_000)
        self.assertIsNone(self.plan['c_total_cap_bps'])
        self.assertEqual(self.plan['design'],'A_unshaped_B_radio_C_unshaped_v3')
    def test_B_is_fully_released_before_C_and_C_never_installs_a_filter(self):
        b=self.finish_B();self.assertTrue(b['cleanup_verified']);self.assertFalse(b['lease_held_for_C'])
        self.assertIsNone(self.co.lease);lease=self.instances[0];calls=list(lease.added)
        c=self.begin_C();self.assertIsInstance(c,UnshapedSession)
        self.assertLess(lease.events.index('cleanup_B'),lease.events.index('C_unshaped_before_ready'))
        self.observer.current=copy.deepcopy(self.observer.current)
        self.observer.current['flows'][0]['incoming_payload_bytes']+=2000
        self.observer.current['flows'][1]['incoming_payload_bytes']+=1000
        c.window_end();r=c.finish(True)
        self.assertTrue(r['verified']);self.assertFalse(r['applied']);self.assertTrue(r['cleanup_verified'])
        self.assertEqual(r['path_limits'],{'5g':None,'radio':None})
        self.assertEqual(r['capture_tcp_payload_deltas'],{'5g':2000,'radio':1000})
        self.assertEqual(r['class_byte_deltas'],{})
        self.assertEqual(lease.added,calls);self.assertEqual(len(self.instances),1)
        with self.assertRaises(AutoPaused):self.co.prepare(hello(self.c,'C',self.plan),Sock(),self.observer)
    def test_C_is_blocked_if_B_is_still_active(self):
        self.co.prepare(hello(self.c,'B',self.plan),Sock(),self.observer)
        with self.assertRaisesRegex(AutoPaused,'FROZEN_PLAN_NOT_READY'):
            self.co.prepare(hello(self.c,'C',self.plan),Sock(),self.observer)
    def test_cleanup_failure_blocks_C_instead_of_leaving_B_limits(self):
        with self.assertRaisesRegex(AutoPaused,'B_SHAPER_NOT_RELEASED'):self.finish_B(restore=False)
        with self.assertRaises(AutoPaused):self.co.prepare(hello(self.c,'C',self.plan),Sock(),self.observer)
    def test_new_filter_or_qdisc_before_C_blocks_READY(self):
        self.finish_B();self.instances[0].absent=False
        with self.assertRaisesRegex(AutoPaused,'TOPOLOGY_CHANGED'):
            self.co.prepare(hello(self.c,'C',self.plan),Sock(),self.observer)
    def test_both_paths_must_progress_during_formal_window(self):
        self.finish_B();c=self.begin_C()
        self.observer.current=copy.deepcopy(self.observer.current)
        self.observer.current['flows'][0]['incoming_payload_bytes']+=2000
        c.window_end()
        with self.assertRaisesRegex(AutoPaused,'EVIDENCE_NOT_VERIFIED'):c.finish(True)
    def test_new_formal_subflow_is_not_silently_accepted(self):
        self.finish_B();c=self.begin_C();d=copy.deepcopy(self.observer.current)
        d['flows'][1]['key'][1]+=2
        with self.assertRaisesRegex(AutoPaused,'NEW_SUBFLOW'):c.sync(d)
    def test_receiver_rejects_mismatched_full_unlimited_policy(self):
        h=hello(self.c,'C',copy.deepcopy(self.plan));h['cloud_shaping']['plan']['c_5g_unlimited']=False
        with self.assertRaisesRegex(AutoPaused,'POLICY_MISMATCH'):check_plan(h,self.a['receiver_result'])
    def test_invalid_flags_cannot_silently_select_old_shaping(self):
        for change in ({'c_5g_unlimited':'yes'},{'c_radio_unlimited':False}):
            c=copy.deepcopy(self.c);c['auto_shaping'].update(change)
            with self.assertRaises(ValueError):settings(c)
    def test_board_rejects_C_receipt_that_still_reports_applied_shaping(self):
        seen=[]
        def runner(config,mode,folder,*args,**kwargs):
            seen.append(mode);folder.mkdir();v=observed(self.c,mode,{'A':20,'B':10.8,'C':30}[mode])
            rr=v.pop('receiver_result')
            rr['cloud_shaping']={'verified':True,'cleanup_verified':True,'B_shaper_released_before_C':True,
                'radio_unlimited':True,'radio_bypass_verified':True,'fiveg_bypass_verified':True,
                'unlimited_paths':['5g','radio'],'path_limits':{'5g':None,'radio':None},'applied':True}
            write_json(folder/'receiver_result.json',rr);return v
        root=Path(self.temp.name)/'flow';root.mkdir()
        r=execute(self.c,root,threading.Event(),runner)
        self.assertEqual(seen,['A','B','C'])
        self.assertEqual(r[2]['reason'],'CLOUD_C_BOTH_PATHS_UNLIMITED_NOT_VERIFIED')


class ReleasedReadbackTests(unittest.TestCase):
    def test_released_checkpoint_is_read_only_and_rejects_remaining_IFB_or_changed_qdisc(self):
        c=configuration();plan=make_plan(c,observed(c));baseline=[{'kind':'mq','handle':'0:','root':True,'options':{}}]
        with tempfile.TemporaryDirectory() as td:
            lease=CloudLease(Path(td),plan);lease.closed=True;lease.result={'restored':True}
            lease.data={'interface':'eth0','ifb':'tcc12345678','alias':'TC03CLOUD_'+'a'*32,
                'created_ns':1,'expires_ns':1_000_000_001,'plan':plan,'flows':[],
                'before_topology':shape_topology(baseline)}
            with patch('cloud_tc.query',return_value=baseline),patch('cloud_tc.link',return_value=None),patch('cloud_tc.run') as mutate:
                self.assertTrue(lease.released_checkpoint('clean')['test_shaper_absent']);mutate.assert_not_called()
            with patch('cloud_tc.query',return_value=baseline),patch('cloud_tc.link',return_value={'ifname':'tcc12345678'}):
                with self.assertRaisesRegex(AutoPaused,'IFB_REMAINS'):lease.released_checkpoint('bad_ifb')
            with patch('cloud_tc.query',return_value=[{'kind':'ingress','handle':'ffff:'}]):
                with self.assertRaisesRegex(AutoPaused,'TOPOLOGY_CHANGED'):lease.released_checkpoint('bad_qdisc')


class SplitFlowTests(unittest.TestCase):
    def test_failed_b_preserves_b_logs_and_c_is_never_armed(self):
        c=configuration()
        c.update(profile='split',warmup_s=0)
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            stop=Mock()
            stop.is_set.return_value=False
            admit=StageControl(root,stop)

            def issue_b(_):
                if stage_state(root,'B')['state']=='READY':issue_start(root,'B')
                return False

            def runner(config,mode,folder,*args,**kwargs):
                self.assertNotEqual(mode,'C')
                folder.mkdir()
                result=observed(c,mode,status='COMPLETE' if mode=='A' else 'FAILED')
                write_json(folder/'receiver_result.json',result.pop('receiver_result'))
                return result

            stop.wait.side_effect=issue_b
            results,_,pause,_=execute(c,root,stop,runner,admit=admit)
            self.assertEqual(pause['reason'],'B_FAILED')
            self.assertEqual(len(results),2)
            self.assertTrue((root/'A/receiver_result.json').is_file())
            self.assertTrue((root/'B/receiver_result.json').is_file())
            self.assertEqual(stage_state(root,'C')['state'],'NOT_READY')

    def test_split_waits_for_both_starts_and_reuses_matched_a(self):
        c=configuration()
        c.update(profile='split',warmup_s=0)
        started=[]
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            stop=Mock()
            stop.is_set.return_value=False
            admit=StageControl(root,stop)

            def next_start(_):
                if started==['A'] and stage_state(root,'B')['state']=='READY':
                    self.assertTrue((root/'auto_plan.json').is_file())
                    self.assertEqual(stage_state(root,'C')['state'],'NOT_READY')
                    issue_start(root,'B')
                elif started==['A','B'] and stage_state(root,'C')['state']=='READY':
                    self.assertTrue((root/'after_B_decision.json').is_file())
                    issue_start(root,'C')
                return False

            def runner(config,mode,folder,*args,**kwargs):
                if mode!='A':
                    self.assertEqual(config['_cloud_plan']['baseline_A']['session_id'],'synthetic_A')
                    self.assertEqual(stage_state(root,mode)['state'],'ACCEPTED')
                started.append(mode)
                folder.mkdir()
                result=observed(c,mode,{'A':20,'B':10.8,'C':30}[mode])
                rr=result.pop('receiver_result')
                rr['cloud_shaping']=dict(verified=True,cleanup_verified=True,B_shaper_released_before_C=True,
                    radio_unlimited=True,radio_bypass_verified=True,fiveg_bypass_verified=True,
                    unlimited_paths=['5g','radio'],path_limits={'5g':None,'radio':None},applied=mode=='B')
                write_json(folder/'receiver_result.json',rr)
                return result

            stop.wait.side_effect=next_start
            results,cc_pause,pause,auto=execute(c,root,stop,runner,admit=admit)
            self.assertEqual(started,['A','B','C'])
            self.assertIsNone(cc_pause)
            self.assertIsNone(pause)
            self.assertEqual(len(results),3)
            self.assertTrue(auto['classification_verified'])

    def test_cloud_defers_radio_id_until_b_but_requires_c_to_match(self):
        c=configuration()
        a=observed(c)
        plan=make_plan(c,a)
        with tempfile.TemporaryDirectory() as td:
            co=Coordinator(td,lease_factory=Lease)
            observer=Observer()
            first=hello(c,'A',None)
            first.update(profile='split',warmup_s=0)
            first['cloud_shaping']['path_ids']=None
            co.prepare(first,Sock(),observer)
            co.record(first,a['receiver_result'])
            self.assertIsNone(co.identities)
            b_hello=hello(c,'B',plan)
            b_hello.update(profile='split',warmup_s=0)
            b=co.prepare(b_hello,Sock(),observer)
            b.window_start(evidence(b.primary,join=False))
            co.lease.counts['radio']=1000
            b.window_end()
            b.finish(True)
            c_hello=hello(c,'C',plan)
            c_hello.update(profile='split',warmup_s=0)
            c_hello['cloud_shaping']['path_ids']={'4':'radio','3':'5g'}
            with self.assertRaisesRegex(AutoPaused,'MATCHED_A_CONFIGURATION_MISSING'):
                co.prepare(c_hello,Sock(),observer)
            c_hello['cloud_shaping']['path_ids']=b_hello['cloud_shaping']['path_ids']
            self.assertIsInstance(co.prepare(c_hello,Sock(),observer),UnshapedSession)


if __name__=='__main__':unittest.main()
