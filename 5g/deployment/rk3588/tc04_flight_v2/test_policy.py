"""Safety and behavior checks independent of networking and wall-clock sleeps."""
from dataclasses import replace
import json
from pathlib import Path
import unittest

from health_policy import AckLedger, PolicyConfig, RollingHealth, SwitchPolicy

MS=1_000_000


def confirmed(h, times=(0,20,40), delay=10, kind='heartbeat'):
    for seq,t in enumerate(times): h.observe(t*MS,(t+delay)*MS,kind,seq)


class HealthTests(unittest.TestCase):
    def setUp(self): self.cfg=PolicyConfig();self.h=RollingHealth(self.cfg)

    def test_three_spaced_replies_qualify_without_500ms(self):
        confirmed(self.h)
        self.assertTrue(self.h.snapshot(50*MS)['fast_ready'])
        self.assertFalse(self.h.snapshot(50*MS)['return_ready'])

    def test_reply_is_not_service_ready_by_itself(self):
        self.h.observe(0,10*MS,'heartbeat',1)
        s=self.h.snapshot(10*MS)
        self.assertEqual(s['state'],'reachable');self.assertFalse(s['fast_ready'])

    def test_fourteen_second_reply_cannot_establish_health(self):
        self.assertEqual(self.h.observe(0,14000*MS,'heartbeat',1),'rtt_exceeded')
        s=self.h.snapshot(14000*MS)
        self.assertFalse(s['alive']);self.assertEqual(s['state'],'historical_reply')

    def test_rejected_old_reply_does_not_clear_good_history(self):
        confirmed(self.h)
        self.h.observe(-2000*MS,55*MS,'heartbeat',99)
        self.assertTrue(self.h.snapshot(55*MS)['fast_ready'])
        self.assertEqual(self.h.frontier_ns,40*MS)

    def test_duplicate_cannot_supply_three_confirmations(self):
        for _ in range(3): self.h.observe(0,10*MS,'heartbeat',1)
        self.assertEqual(self.h.snapshot(10*MS)['confirmations'],1)

    def test_same_burst_transmission_does_not_qualify(self):
        for seq in range(3): self.h.observe(seq*MS,10*MS,'heartbeat',seq)
        self.assertFalse(self.h.snapshot(10*MS)['fast_ready'])

    def test_reordering_does_not_move_frontier_back(self):
        self.h.observe(40*MS,50*MS,'heartbeat',3)
        self.h.observe(20*MS,55*MS,'heartbeat',2)
        self.assertEqual(self.h.frontier_ns,40*MS)

    def test_short_gap_keeps_window_then_ages_out(self):
        confirmed(self.h)
        self.assertTrue(self.h.snapshot(110*MS)['fast_ready'])
        self.assertFalse(self.h.snapshot(220*MS)['fast_ready'])
        self.assertTrue(self.h.snapshot(220*MS)['alive'])
        self.assertFalse(self.h.snapshot(491*MS)['alive'])

    def test_recent_receipt_of_old_send_cannot_bypass_service_age(self):
        for seq,t in enumerate((0,20,40)):self.h.observe(t*MS,(t+149)*MS,'heartbeat',seq)
        self.assertTrue(self.h.snapshot(189*MS)['fast_ready'])
        self.assertFalse(self.h.snapshot(221*MS)['fast_ready'])

    def test_future_send_and_unknown_matching_rejected(self):
        self.assertEqual(self.h.observe(100*MS,90*MS,'heartbeat',1),'invalid_time_order')
        self.h.observe(None,100*MS,'heartbeat',2,False)
        self.assertFalse(self.h.snapshot(100*MS)['alive'])

    def test_business_frontier_only_advances_for_accepted_data(self):
        self.h.observe(0,10*MS,'heartbeat',1)
        self.assertIsNone(self.h.data_frontier)
        self.h.observe(20*MS,30*MS,'data',1)
        self.assertEqual(self.h.data_frontier,.02)
        self.h.observe(30*MS,500*MS,'data',2)
        self.assertEqual(self.h.data_frontier,.02)

    def test_pending_expires_even_when_only_one_entry(self):
        ledger=AckLedger(self.cfg);key=(0,'heartbeat',1);ledger.sent(key,0)
        self.assertEqual(ledger.prune(151*MS),1)
        r=ledger.acknowledge(key,200*MS)
        self.assertEqual(r['sent_ns'],0);self.assertFalse(r['control_eligible']);self.assertEqual(r['status'],'expired')

    def test_duplicate_ack_cannot_be_accepted_again(self):
        l=AckLedger(self.cfg);k=(0,'heartbeat',1);l.sent(k,0)
        self.assertTrue(l.acknowledge(k,10*MS)['control_eligible'])
        self.assertEqual(l.acknowledge(k,11*MS)['status'],'already_acknowledged')

    def test_exact_rtt_boundary_and_diagnostic_bounds(self):
        l=AckLedger(replace(self.cfg,max_diagnostics=32,max_pending=32))
        l.sent((0,'heartbeat',0),0)
        self.assertTrue(l.acknowledge((0,'heartbeat',0),150*MS)['control_eligible'])
        for n in range(100):l.sent((1,'heartbeat',n),(1000+n)*MS)
        self.assertLessEqual(len(l.pending),32);self.assertLessEqual(len(l.history),32)
        l.prune(30000*MS)
        l.prune(60000*MS)
        self.assertFalse(l.history)

    def test_eviction_is_diagnostic_only_even_if_reply_is_fast(self):
        l=AckLedger(replace(self.cfg,max_pending=32))
        for n in range(33):l.sent((0,'heartbeat',n),n*MS)
        r=l.acknowledge((0,'heartbeat',0),40*MS)
        self.assertEqual(r['status'],'capacity_evicted');self.assertFalse(r['control_eligible'])

    def test_profile_validation(self):
        for changes in ({'rtt_limit_ms':500},{'service_fresh_ms':100},{'min_confirmations':1},
                        {'heartbeat_period_ms':15},{'min_send_span_ms':0},
                        {'failure_timeout_ms':float('nan')},{'rtt_limit_ms':True}):
            with self.assertRaises(ValueError):replace(self.cfg,**changes)
        for path in (Path(__file__).parent/'profiles').glob('*.json'):
            PolicyConfig.from_mapping(json.loads(path.read_text('utf-8')))


class SwitchingTests(unittest.TestCase):
    def setUp(self):
        self.cfg=PolicyConfig();self.policy=SwitchPolicy(self.cfg)

    def states(self, a=True,b=True):
        return [dict(alive=a,fast_ready=a,return_ready=a),dict(alive=b,fast_ready=b,return_ready=b)]

    def test_emergency_bypasses_dwell(self):
        self.policy.switched(0)
        self.assertEqual(self.policy.choose(0,self.states(False,True),False,10*MS),(1,'emergency_failover'))

    def test_both_down_does_not_invent_a_target(self):
        self.assertEqual(self.policy.choose(0,self.states(False,False),True,10*MS),(0,'waiting_target_service_ready'))

    def test_reachable_target_is_not_enough(self):
        s=self.states(False,True);s[1]['fast_ready']=False
        self.assertEqual(self.policy.choose(0,s,True,10*MS)[0],0)

    def test_no_healthy_return_by_default(self):
        self.assertEqual(self.policy.choose(1,self.states(),False,10000*MS,True),(1,'hold'))

    def test_return_needs_stability_and_dwell_but_failure_takes_precedence(self):
        p=SwitchPolicy(replace(self.cfg,auto_return_preferred=True));p.switched(0)
        self.assertEqual(p.choose(1,self.states(),False,1000*MS,True),(1,'hold'))
        s=self.states();s[0]['return_ready']=False
        self.assertEqual(p.choose(1,s,False,2000*MS,True),(1,'hold'))
        self.assertEqual(p.choose(1,self.states(),False,2000*MS,True),(0,'preferred_return'))
        self.assertEqual(p.choose(1,self.states(True,False),False,10*MS,True),(0,'emergency_failover'))

    def test_software_mode_never_returns_healthy_preferred_path(self):
        p=SwitchPolicy(replace(self.cfg,auto_return_preferred=True))
        self.assertEqual(p.choose(1,self.states(),False,10000*MS,False),(1,'hold'))

    def test_return_ready_needs_continuous_fast_readiness(self):
        h=RollingHealth(self.cfg)
        for seq,t in enumerate(range(0,641,20)):
            h.observe(t*MS,(t+10)*MS,'heartbeat',seq)
            s=h.snapshot((t+10)*MS)
        self.assertTrue(s['return_ready'])
        self.assertFalse(h.snapshot(900*MS)['return_ready'])


if __name__=='__main__':unittest.main()
