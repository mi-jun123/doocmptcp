"""Tests for failure-detector invariants and real loopback data/ACK failover."""
import copy
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

from protocol import DATA, DATA_ACK, HEARTBEAT, HEARTBEAT_ACK, Health, encode, decode
from analyze import analyze_direction, analyze_trial
from endpoint import refresh_channels

BASE = Path(__file__).resolve().parent


class ProtocolTests(unittest.TestCase):
    def test_interface_recreation_clears_old_confirmation_and_pending(self):
        old, new = Mock(), Mock()
        sockets, indices = [old], [2]
        health = [Health(.12, .1)]
        health[0].ack(1.0, DATA_ACK)
        pending = {(0, DATA, 3): 1.0}
        events = []
        with patch('endpoint.socket.if_nametoindex', return_value=7), patch('endpoint.open_channel', return_value=new):
            refresh_channels(sockets, indices, [{'interface':'eth1'}], health, pending,
                             lambda kind,**fields:events.append((kind,fields)))
        old.close.assert_called_once()
        self.assertEqual(indices,[7])
        self.assertIs(sockets[0],new)
        self.assertIsNone(health[0].frontier)
        self.assertEqual(pending,{})
        self.assertEqual(events[0][0],'socket_rebound')

    def test_identity_and_size(self):
        session = bytes.fromhex('01' * 16)
        packet = encode(DATA, 1, 0, session, 7, 1000)
        self.assertEqual(decode(packet, session, 1, 0), (DATA, 7, 1000))
        for s, path, role in [(bytes(16), 1, 0), (session, 0, 0), (session, 1, 1)]:
            with self.assertRaises(ValueError):
                decode(packet, s, path, role)
        with self.assertRaises(ValueError):
            encode(DATA, 0, 0, session, 1, 1200)

    def test_old_ack_never_resets_clock(self):
        h = Health(.1, .02)
        h.ack(1.0, HEARTBEAT_ACK)
        h.ack(.5, DATA_ACK)
        self.assertEqual(h.frontier, 1.0)
        self.assertTrue(h.tick(1.05))
        self.assertFalse(h.tick(1.11))
        h.ack(1.0, HEARTBEAT_ACK)
        self.assertFalse(h.tick(1.11))

    def test_suppression_requires_business_ack_and_recent_business(self):
        h = Health(.12, .01)
        h.ack(1.0, HEARTBEAT_ACK)
        self.assertFalse(h.suppress_heartbeat(1.01, 1.0, .01))
        h.ack(1.0, DATA_ACK)
        self.assertTrue(h.suppress_heartbeat(1.01, 1.005, .01))
        self.assertFalse(h.suppress_heartbeat(1.04, 1.0, .01))
        self.assertFalse(h.suppress_heartbeat(1.1, 1.099, .01))

    def test_recovery_qualification_restarts_after_expiry(self):
        h = Health(.1, .03)
        h.ack(1.0, HEARTBEAT_ACK)
        self.assertFalse(h.ready(1.01))
        self.assertTrue(h.ready(1.05))
        self.assertFalse(h.ready(1.2))
        h.ack(1.2, HEARTBEAT_ACK)
        self.assertFalse(h.ready(1.21))
        self.assertTrue(h.ready(1.25))

    def test_recovery_must_ack_post_fault_alternate_data(self):
        cfg = dict(duration_s=2, idle_windows=[], initial_path=0)
        sender = [dict(kind='start', t=0, business_start=0, config=cfg),
                  dict(kind='generated', t=.5, seq=1, payload_bytes=100),
                  dict(kind='fault_start', t=1, path=0, fault_id=0, active=0, next_data_seq=2),
                  dict(kind='generated', t=1.1, seq=2, payload_bytes=100),
                  dict(kind='ack', t=1.15, path=1, seq=1, sent_at=.5, message='data_ack'),
                  dict(kind='ack', t=1.25, path=1, seq=2, sent_at=1.1, message='data_ack'),
                  dict(kind='stop', t=3, reason='duration_complete', counters={})]
        receiver = [dict(kind='deliver', t=10, seq=1, payload_bytes=100, path=0),
                    dict(kind='deliver', t=10.1, seq=2, payload_bytes=100, path=1)]
        result = analyze_direction(sender, receiver)
        self.assertAlmostEqual(result['recoveries'][0]['fault_to_business_ack_ms'], 250)
        self.assertFalse(result['recoveries'][0]['under_200ms'])
        self.assertAlmostEqual(result['max_active_receive_progress_gap_ms'], 100)


class IntegrationTests(unittest.TestCase):
    def test_two_periods_idle_and_faults_on_real_udp(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for period in (10, 20):
                handles = []
                for _ in range(4):
                    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    s.bind(('127.0.0.1', 0))
                    handles.append(s)
                ports = [s.getsockname()[1] for s in handles]
                for s in handles:
                    s.close()
                session = uuid.uuid4().hex
                configs = []
                for role in (0, 1):
                    cfg = dict(label=f'loopback_{period}', session=session, role_id=role,
                               period_ms=period, timeout_ms=120, qualify_ms=100,
                               warmup_s=1, startup_grace_s=2, duration_s=6, drain_s=1, initial_path=0,
                               bitrate_bps=250000, payload_bytes=250, adaptive_heartbeat=True,
                               fixed_path=False, fault_targets_current_active=True, idle_windows=[[3, 3.5]],
                               faults=[] if role else [dict(at_s=1.5,path=1,duration_s=1),
                                                       dict(at_s=4.5,path=1,duration_s=1)],
                               channels=[dict(local=['127.0.0.1',ports[role*2+i]],
                                              remote=['127.0.0.1',ports[(1-role)*2+i]]) for i in (0,1)])
                    configs.append(cfg)
                processes, logs = [], []
                trial = root / str(period)
                try:
                    for role, cfg in zip(('client','peer'),configs):
                        folder = trial / role
                        folder.mkdir(parents=True)
                        config = folder / 'config.json'
                        config.write_text(json.dumps(cfg))
                        log = (folder / 'endpoint.log').open('wb')
                        logs.append(log)
                        processes.append(subprocess.Popen([sys.executable,'-B',str(BASE/'endpoint.py'),
                                                           '--config',str(config),'--output',str(folder)],
                                                          stdout=log,stderr=subprocess.STDOUT))
                    for process in processes:
                        code = process.wait(timeout=15)
                        diagnostics = []
                        for role in ('client', 'peer'):
                            for name in ('endpoint.log', 'endpoint_summary.json'):
                                path = trial / role / name
                                if path.exists():
                                    diagnostics.append(path.read_text(errors='replace'))
                        self.assertEqual(code, 0, '\n'.join(diagnostics))
                finally:
                    for process in processes:
                        if process.poll() is None:
                            process.terminate()
                            process.wait(timeout=5)
                    for log in logs:
                        log.close()
                result = analyze_trial(trial,require_capture=False)
                for direction in result['directions'].values():
                    self.assertGreater(direction['heartbeat_suppressed'],0)
                    self.assertGreater(direction['heartbeat_phase_counts'].get('idle_main',0),0)
                    self.assertGreater(direction['heartbeat_phase_counts'].get('busy_standby',0),0)
                    self.assertEqual(set(direction['business_rx_paths']),{'0','1'})
                    self.assertTrue(direction['complete'])
                for recovery in result['directions']['client']['recoveries']:
                    self.assertTrue(recovery['fault_hit_active'])
                    self.assertIsNotNone(recovery['fault_to_business_ack_ms'])
                # Host scheduling is not used as board-performance evidence.


if __name__ == '__main__':
    unittest.main(verbosity=2)
