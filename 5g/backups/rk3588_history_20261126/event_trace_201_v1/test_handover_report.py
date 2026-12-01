"""Evidence selection tests; synthetic clocks never represent board measurements."""
import unittest

from handover_report import analyze


def example():
    a = [dict(kind='start', t=100., config={'session': 'same'}),
         dict(kind='ack', t=101.9, sent_at=101.8, rtt_ms=100., path=0, seq=9, message='data_ack'),
         dict(kind='fault_start', t=102., path=0, active=0, next_data_seq=10),
         dict(kind='drop_tx', t=102.01, path=0),
         dict(kind='switch', t=102.15, old_path=0, new_path=1),
         dict(kind='tx', t=102.16, path=1, seq=12, message='data'),
         dict(kind='ack', t=102.19, sent_at=102.16, rtt_ms=30., path=1, seq=12, message='data_ack'),
         dict(kind='stop', t=114., reason='duration_complete', errors=[])]
    b = [dict(kind='start', t=5000., config={'session': 'same'}),
         dict(kind='rx', t=5002.17, path=1, seq=12, message='data'),
         dict(kind='deliver', t=5002.171, path=1, seq=12),
         dict(kind='tx', t=5002.172, path=1, seq=12, message='data_ack'),
         dict(kind='stop', t=5014., reason='duration_complete', errors=[])]
    return dict(client=a, peer=b)


class ReportTests(unittest.TestCase):
    def test_clock_domains_and_known_intervals(self):
        result = analyze(example())
        self.assertFalse(result['issues'])
        self.assertAlmostEqual(result['metrics']['fault_to_switch_ms'], 150.)
        self.assertAlmostEqual(result['metrics']['fault_to_radio_ack_ms'], 190.)
        self.assertTrue(all(r['since_fault_ms'] is None for r in result['timeline'] if r['board']=='201'))

    def test_old_ack_is_not_new_path_recovery(self):
        logs = example()
        logs['client'].insert(4, dict(kind='ack', t=102.151, sent_at=101., rtt_ms=1151.,
                                     path=1, seq=9, message='data_ack'))
        result = analyze(logs)
        self.assertEqual(result['matched_business_seq'], 12)
        self.assertAlmostEqual(result['metrics']['fault_to_radio_ack_ms'], 190.)

    def test_auxiliary_fault_is_rejected(self):
        logs = example()
        next(r for r in logs['client'] if r['kind']=='fault_start')['active'] = 1
        self.assertIn('Fault did not hit the active 5G channel', analyze(logs)['issues'])

    def test_missing_delivery_is_incomplete(self):
        logs = example()
        logs['peer'] = [r for r in logs['peer'] if r['kind'] != 'deliver']
        self.assertTrue(analyze(logs)['issues'])

    def test_different_session_is_rejected(self):
        logs = example()
        logs['peer'][0]['config']['session'] = 'other'
        self.assertTrue(analyze(logs)['issues'])

    def test_early_switch_is_rejected(self):
        logs = example()
        logs['client'].insert(1, dict(kind='switch', t=101., old_path=0, new_path=1))
        self.assertIn('Client switched before the planned fault', analyze(logs)['issues'])

    def test_later_interface_fault_preserves_measured_failover_but_flags_run(self):
        logs = example()
        logs['peer'].insert(-1, dict(kind='interface_disappeared', t=5008., path=1))
        result = analyze(logs)
        self.assertTrue(result['failover_evidence_valid'])
        self.assertTrue(result['issues'])
        self.assertAlmostEqual(result['metrics']['fault_to_radio_ack_ms'], 190.)


if __name__ == '__main__':
    unittest.main()
