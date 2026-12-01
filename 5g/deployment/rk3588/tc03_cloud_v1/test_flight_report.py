import json
from pathlib import Path
import tempfile
import unittest

from common import Window, read_json, write_json
from report import analyze, uplink_evidence


class FlightReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.group = self.root / 'flight_group'
        self.group.mkdir()
        self.config = read_json(Path(__file__).with_name('profiles') / '04_split.json')
        self.config.update(run_id=self.group.name, pair_id='flight_group_g01')
        write_json(self.group / 'config.json', self.config)

    def attempt(self, mode, frames, *, gateway_mode=None, pair_id=None):
        attempt = self.root / ('attempt_' + mode)
        roots = {name: attempt / name for name in ('sender', 'gateway', 'cloud')}
        mode_dir = roots['sender'] / mode
        mode_dir.mkdir(parents=True)
        write_json(roots['sender'] / 'config.json', self.config)
        session = 'session_' + mode
        cloud_session = roots['cloud'] / session
        cloud_session.mkdir(parents=True)
        identity = dict(run_id=self.config['run_id'], pair_id=pair_id or self.config['pair_id'],
                        mode=mode, session_id=session, status='COMPLETE', error=None)
        proof = dict(path_evidence={'verified': True},
                     marker_observed_interfaces=[
                         dict(interface=iface, delta_tx_bytes=1234, delta_tx_packets=1)
                         for iface in ('wwan0', 'eth1')
                     ])
        write_json(mode_dir / 'sender_result.json', dict(identity, warnings=[], path_and_counter_evidence=proof))
        window = Window(self.config['warmup_s'], self.config['window_s'], self.config['n'])
        with (cloud_session / 'frames.jsonl').open('w', encoding='utf-8') as log:
            size = self.config['payload_bytes']
            for seq in range(frames):
                data = dict(sequence=seq, offset=seq * size, payload_bytes=size, sender_ns=seq + 1)
                delivery = 100 + seq
                phase = window.accept(data, delivery)
                log.write(json.dumps(dict(data, kind='FRAME', session_id=session, delivery_ns=delivery, phase=phase)) + '\n')
        receipt = dict(identity, window=window.result(), complete_window=True, configuration=self.config)
        write_json(mode_dir / 'receiver_result.json', receipt)
        write_json(cloud_session / 'result.json', receipt)
        if mode != 'A':
            roots['gateway'].mkdir()
            write_json(roots['gateway'] / 'gateway.json', {})
            write_json(roots['gateway'] / 'result.json', dict(
                run_id=self.config['run_id'], actual_uplink='wwan0',
                forwarding_proof=dict(capture_drops=0, capture_error=None, signature_cache_overflow=0,
                                      sessions={session: dict(mode=gateway_mode or mode, matched_tcp_payload_bytes=1234)})))
        if mode == 'C':
            write_json(roots['sender'] / 'auto_result.json', dict(
                status='COMPLETE', classification_verified=True, cleanup_verified=True,
                radio_target_condition={'within_frozen_target_band': True}))
        return roots

    def test_group_replays_independent_archives_and_keeps_exact_thresholds(self):
        sources = {mode: self.attempt(mode, count) for mode, count in (('A', 2), ('B', 1), ('C', 3))}
        output = self.group / 'analysis'
        report = analyze(self.group, output, mode_sources=sources)
        self.assertEqual(report['status'], 'SPLIT_B_CAPPED_C_UNSHAPED_GROUP_PASS')
        self.assertEqual((report['gain_5g_pct'], report['gain_radio_pct']), (50, 200))
        self.assertTrue(all(row['cloud_raw_replay'] for row in report['rows']))
        manifest_paths = {Path(row['path']) for row in read_json(output / 'source_manifest.json')}
        self.assertEqual(sum(path.name == 'frames.jsonl' for path in manifest_paths), 3)
        self.assertIn(sources['C']['sender'] / 'auto_result.json', manifest_paths)

    def test_partial_report_has_no_incompatible_or_missing_mode_measurement(self):
        sources = {'A': self.attempt('A', 2), 'B': self.attempt('B', 1, pair_id='wrong_group')}
        report = analyze(self.group, self.group / 'analysis', mode_sources=sources)
        self.assertEqual(report['status'], 'SPLIT_NOT_VERIFIED')
        self.assertEqual([row['status'] for row in report['rows']], ['COMPLETE', 'NOT_RUN', 'NOT_RUN'])
        self.assertIsNone(report['rows'][1]['cloud_average_mbps'])
        self.assertIsNone(report['rows'][2]['cloud_average_mbps'])
        self.assertIsNone(report['numeric_pass'])

    def test_matching_other_mode_observer_does_not_verify_b_forwarding(self):
        sources = {'A': self.attempt('A', 2), 'B': self.attempt('B', 1, gateway_mode='C'), 'C': self.attempt('C', 3)}
        report = analyze(self.group, self.group / 'analysis', mode_sources=sources)
        self.assertTrue(report['numeric_pass'])
        self.assertFalse(report['gateway_forwarding_verified'])
        self.assertEqual(report['status'], 'SPLIT_NOT_VERIFIED')

    def test_frozen_observer_interface_alias_requires_matching_sender_routes(self):
        config = dict(self.config, sender_device='213', gateway_uplink='eth0')
        route = {'dst':config['server_ipv4'], 'from':'192.168.2.213', 'iif':'eth1', 'dev':'eth0'}
        snapshot = {'exit':0, 'stdout':json.dumps([route])}
        metadata = dict(run_id=config['run_id'], sender_device='213', actual_uplink='eth0',
                        expected_uplink='eth0', route=snapshot.copy())
        result = dict(run_id=config['run_id'], sender_device='eth0', actual_uplink='eth0',
                      window_routes={'WINDOW_START':{'actual_uplink':'eth0','route':snapshot.copy()}},
                      forwarding_proof={'sessions':{'session_B':{'mode':'B','matched_tcp_payload_bytes':124}}})
        self.assertTrue(uplink_evidence(config,'B','session_B',metadata,result)['verified'])
        self.assertFalse(uplink_evidence(config,'B','other_session',metadata,result)['verified'])
        result['window_routes']['WINDOW_START']['route']['stdout'] = json.dumps([dict(route, **{'from':'192.168.2.206'})])
        self.assertFalse(uplink_evidence(config,'B','session_B',metadata,result)['verified'])


if __name__ == '__main__':
    unittest.main()
