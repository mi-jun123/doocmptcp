"""Synthetic semantic checks only; real local UDP integration is a separate fresh run."""
import unittest
from report import causal_bounds,five_packets,timing
from wire import choose_path,encode,decode


class Tc04Tests(unittest.TestCase):
    def test_causal_bounds_dont_subtract_independent_clocks(self):
        samples=[dict(a_send_ns=100,a_recv_ns=140,b_recv_ns=9010,b_send_ns=9020,b_boot_id='B',sync_seq=1),
                 dict(a_send_ns=200,a_recv_ns=240,b_recv_ns=9110,b_send_ns=9120,b_boot_id='B',sync_seq=2)]
        r=causal_bounds(9050,samples,'B',1,1)
        self.assertEqual((r['lower_ns'],r['upper_ns']),(99,241))
        self.assertIsNone(causal_bounds(9050,samples,'rebooted'))

    def test_missing_after_sample_is_unverified(self):
        s=[dict(a_send_ns=100,a_recv_ns=140,b_recv_ns=9010,b_send_ns=9020,b_boot_id='B',sync_seq=1)]
        self.assertIsNone(causal_bounds(9050,s,'B'))

    def test_500_inclusive_with_uncertainty(self):
        self.assertEqual(timing(480,500),'PASS')
        self.assertEqual(timing(501,510),'FAIL_OVER_500MS')
        self.assertEqual(timing(499,501),'UNCERTAIN_AT_500MS')
        self.assertEqual(timing(None,None),'CLOCK_UNVERIFIED')

    def test_first_packet_not_replaced_by_favorable_later_chain(self):
        a=[dict(seq=7,t_ns=0)]+[dict(seq=x,t_ns=x) for x in range(10,17)]
        chain,stable=five_packets(a)
        self.assertEqual(chain[0]['seq'],7);self.assertFalse(stable)

    def test_duplicate_not_counted_as_fifth(self):
        chain,stable=five_packets([dict(seq=x,t_ns=i) for i,x in enumerate([1,2,2,3,4])])
        self.assertEqual(len(chain),4);self.assertFalse(stable)

    def test_fifth_confirmation_does_not_change_first(self):
        chain,stable=five_packets([dict(seq=x,t_ns=x*10000000) for x in range(5)])
        self.assertTrue(stable);self.assertEqual(chain[0]['t_ns'],0);self.assertEqual(chain[-1]['t_ns'],40000000)

    def test_failover_requires_ready_target_and_no_external_force(self):
        self.assertEqual(choose_path(0,[False,True],[False,False],True),0)
        self.assertEqual(choose_path(0,[False,True],[False,True],True),1)
        self.assertEqual(choose_path(1,[True,True],[True,True],False),1)
        self.assertEqual(choose_path(1,[True,True],[True,True],True),0)

    def test_wire_rejects_other_session_and_bad_payload(self):
        p=dict(kind='data',node='206',session='S',path=1,seq=1,payload='x'*1000)
        self.assertEqual(decode(encode(p),'S','206',1)['seq'],1)
        with self.assertRaises(ValueError):decode(encode(p),'OTHER','206',1)
        p['payload']='bad'
        with self.assertRaises(ValueError):decode(encode(p),'S','206',1)


if __name__=='__main__':unittest.main()
