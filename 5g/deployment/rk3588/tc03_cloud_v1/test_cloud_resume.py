"""Receiver checkpoints for separate attempts in the same TC03 round."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from auto_plan import AutoPaused,make_plan
from cloud_coordinator import Coordinator,UnshapedSession
from cloud_tc import shape_topology
from common import read_json,write_json
from test_auto import observed
from test_cloud import evidence,hello
from test_unshaped import Observer,Sock,configuration


class ReceiverResumeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.config=configuration();self.plan=make_plan(self.config,observed(self.config))
        self.old_a=self.root/'A'/'receiver_cloud';self.old_b=self.root/'B'/'receiver_cloud'
        self.new=self.root/'retry'/'receiver_cloud';self.new.mkdir(parents=True)
        self.a_shaping=dict(enabled=True,mode='A',applied=False,baseline_only=True)
        self.b_shaping=dict(enabled=True,mode='B',verified=True,cleanup_verified=True,
            lease_held_for_C=False,B_shaper_released_before_C=True,class_byte_deltas={'radio':123},plan=self.plan)
        self.save_stage(self.old_a,'A',self.a_shaping)
        self.save_stage(self.old_b,'B',self.b_shaping)
        self.b_lease=self.old_b/'cloud_shaping';self.b_lease.mkdir()
        self.qdiscs=[{'kind':'fq_codel','handle':'0:','root':True,'options':{}}]
        self.ifb='tccabcdef01'
        write_json(self.b_lease/'lease.json',dict(interface='eth0',ifb=self.ifb,
            alias='TC03CLOUD_abcdef01'+'0'*24,created_ns=1,expires_ns=300_000_000_001,plan=self.plan,
            flows=[],bypass_flows=[],before_topology=shape_topology(self.qdiscs)))
        cleanup=dict(restored=True,errors=[],ifb=self.ifb,root_qdisc_replaced=False)
        watcher=dict(cleanup,reason='release')
        write_json(self.b_lease/'cleanup.json',dict(cleanup,watcher=watcher))
        write_json(self.b_lease/'watcher_result.json',watcher)
        (self.b_lease/'release').touch()

    def split_hello(self,mode):
        value=hello(self.config,mode,None if mode=='A' else self.plan)
        value.update(profile='split',warmup_s=0)
        if mode=='A':value['cloud_shaping']['path_ids']=None
        return value

    def save_stage(self,root,mode,shaping):
        saved=observed(self.config,mode)['receiver_result']
        announcement=self.split_hello(mode)
        saved.update(configuration=announcement,profile='split',local_test=False,
                     transport='mptcp',path_readiness={'ready':True},cloud_shaping=shaping)
        saved['window'].update(window_start_ns=100,window_end_ns=60_000_000_100,bytes_conserved=True)
        folder=root/saved['session_id'];folder.mkdir(parents=True)
        write_json(folder/'session.json',dict(hello=announcement,transport='mptcp'))
        write_json(folder/'result.json',saved)
        (folder/'frames.jsonl').touch()

    def test_B_restores_receiver_A_in_fresh_output(self):
        co=Coordinator(self.new,stage='B',resume_from=[self.old_a])
        self.assertEqual(co.a['session_id'],'synthetic_A')
        self.assertIsNone(co.lease)
        self.assertFalse(co.b_done)
        audit=json.loads((self.new/'resume_inputs.json').read_text())
        self.assertEqual(audit['stage'],'B')
        self.assertEqual(len(audit['evidence']),2)
        self.assertFalse((self.old_a/'resume_inputs.json').exists())

    def test_restores_new_A_warmup_and_rejects_a_short_one(self):
        folder=self.old_a/'synthetic_A'
        session=read_json(folder/'session.json')
        result=read_json(folder/'result.json')
        session['hello']['warmup_s']=10
        result['configuration']=session['hello']
        result['window'].update(first_frame_ns=5,path_ready_ns=100,
                                window_start_ns=10_000_000_100,window_end_ns=70_000_000_100)
        for name,data in [('session.json',session),('result.json',result)]:
            (folder/name).write_text(json.dumps(data),encoding='utf-8')
        co=Coordinator(self.new,stage='B',resume_from=[self.old_a])
        self.assertEqual(co.a['configuration']['warmup_s'],10)
        result['window']['path_ready_ns']=101
        (folder/'result.json').write_text(json.dumps(result),encoding='utf-8')
        with self.assertRaisesRegex(AutoPaused,'CLOUD_RESUME_RESULT_UNVERIFIED'):
            Coordinator(self.root/'invalid',stage='B',resume_from=[self.old_a])

    def test_C_resumes_with_valid_new_endpoint_ids_and_fresh_absence_proofs(self):
        co=Coordinator(self.new,stage='C',resume_from=[self.old_a,self.old_b])
        announcement=self.split_hello('C')
        announcement['cloud_shaping']['path_ids']={'9':'radio','12':'5g'}
        old_files=set(self.b_lease.iterdir())
        observer=Observer()
        with patch('cloud_tc.query',return_value=self.qdiscs),patch('cloud_tc.link',return_value=None):
            session=co.prepare(announcement,Sock(),observer)
            self.assertIsInstance(session,UnshapedSession)
            observer.current=evidence(session.primary)
            observer.current['flows'][1]['sender_address_id']=9
            session.window_start(observer.current)
            for row in observer.current['flows']:row['incoming_payload_bytes']+=1000
            session.window_end()
            self.assertTrue(session.finish(True)['verified'])
        self.assertEqual(set(self.b_lease.iterdir()),old_files)
        self.assertEqual(len(list((self.new/'cloud_shaping').glob('C_unshaped_*.json'))),3)

    def test_C_rejects_changed_live_eth0_qdisc(self):
        co=Coordinator(self.new,stage='C',resume_from=[self.old_a,self.old_b])
        with patch('cloud_tc.query',return_value=[]),self.assertRaisesRegex(AutoPaused,'TOPOLOGY_CHANGED'):
            co.prepare(self.split_hello('C'),Sock(),Observer())

    def test_C_rejects_missing_release(self):
        (self.b_lease/'release').unlink()
        with self.assertRaisesRegex(AutoPaused,'B_SHAPER_NOT_RELEASED'):
            Coordinator(self.new,stage='C',resume_from=[self.old_a,self.old_b])

    def test_B_requires_matching_round_and_does_not_accept_A_connection(self):
        co=Coordinator(self.new,stage='B',resume_from=[self.old_a])
        with self.assertRaisesRegex(AutoPaused,'STAGE_MISMATCH'):
            co.prepare(self.split_hello('A'),Sock(),Observer())
        self.assertFalse(co.attempt_started)
        announcement=self.split_hello('B');announcement['run_id']='other_round'
        with self.assertRaisesRegex(AutoPaused,'MATCHED_A_CONFIGURATION_MISSING'):
            co.prepare(announcement,Sock(),Observer())
        self.assertTrue(co.attempt_started)


if __name__=='__main__':unittest.main()
