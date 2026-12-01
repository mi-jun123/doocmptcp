"""Local checks for the path-qualified measurement start."""
import json
from pathlib import Path
import queue
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from common import Window, create_window, key_bytes, split_warmup_matches
from receiver import serve
from report import replay_frames
from sender import run_case


class SplitWindowTests(unittest.TestCase):
    def test_split_configuration_keeps_the_legacy_formal_contract(self):
        self.assertTrue(create_window('split', 0, 60, 10).defer_start)
        self.assertTrue(create_window('split', 10, 60, 10).defer_start)
        self.assertFalse(create_window('formal', 10, 60, 10).defer_start)
        for profile, warmup, window, count in (
            ('split', 9, 60, 10), ('split', 0, 30, 10),
            ('split', 0, 60, 3), ('formal', 0, 60, 10),
        ):
            with self.subTest(profile=profile, warmup=warmup, window=window, count=count):
                with self.assertRaises(ValueError):
                    create_window(profile, warmup, window, count)

    def test_exact_flight_warmup_and_window_boundaries(self):
        window=create_window('split',10,60,10)
        ns=1_000_000_000
        def frame(seq, t):
            return window.accept(dict(sequence=seq,payload_bytes=1024,sender_ns=0),t)
        self.assertEqual(frame(0,ns),'pre_ready')
        window.qualify_at(2*ns)
        self.assertEqual(frame(1,2*ns),'warmup')
        self.assertEqual(frame(2,12*ns-1),'warmup')
        self.assertEqual(frame(3,12*ns),'window')
        self.assertEqual(frame(4,72*ns-1),'window')
        self.assertEqual(frame(5,72*ns),'tail')
        result=window.result()
        self.assertTrue(split_warmup_matches(result,10))
        self.assertFalse(split_warmup_matches(dict(result,path_ready_ns=3*ns),10))
        self.assertEqual(result['window_end_ns']-result['window_start_ns'],60*ns)
        self.assertEqual((result['pre_ready_bytes'],result['warmup_bytes'],result['unique_bytes']),(1024,2048,2048))

    def exercise_receiver(self, drop, with_warmup=False):
        class Observer:
            def __init__(self, folder, port):
                self.first_snapshot = None
                self.drops = int(drop)
                self.error = None

            def start(self):
                return self

            def snapshot_for(self, sock):
                now = time.monotonic()
                if self.first_snapshot is None:
                    self.first_snapshot = now
                qualified = now - self.first_snapshot >= .15
                return {
                    'capable_confirmed': True,
                    'capture_error': None,
                    'capture_drops': self.drops,
                    'flows': [{
                        'key': ['fixture-flow'],
                        'capable_confirmed': True,
                        'join_confirmed': False,
                        'incoming_payload_bytes': int((now-self.first_snapshot)*100_000) if qualified else 0,
                    }],
                }

            def close(self):
                pass

        def short_window(profile, warmup, duration, count):
            create_window(profile, warmup, duration, count)
            return Window(.12 if with_warmup else 0, .2, count, defer_start=True)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            listener_port = queue.Queue()
            stop = threading.Event()
            with patch('receiver.open_socket', side_effect=lambda _: socket.socket()), \
                 patch('receiver.HeaderObserver', Observer), \
                 patch('receiver.diagnostic', side_effect=lambda _: {'mptcp_error': 'fixture EOPNOTSUPP'}), \
                 patch('receiver.SPLIT_PATH_READY_TIMEOUT_S', .4), \
                 patch('receiver.create_window', side_effect=short_window):
                worker = threading.Thread(
                    target=serve, daemon=True,
                    args=('127.0.0.1', 0, root / 'cloud', 'mptcp', 5,
                          key_bytes(True), stop, listener_port.put),
                )
                worker.start()
                try:
                    config = {
                        'run_id': 'fixture', 'pair_id': 'fixture', 'profile': 'split',
                        'local_test': True, 'server_ipv4': '127.0.0.1',
                        'server_port': listener_port.get(timeout=3), 'transport': 'tcp',
                        'interfaces': {'5g': 'lo', 'radio': 'lo'},
                        'modes': ['A'], 'warmup_s': 10 if with_warmup else 0, 'window_s': 60, 'n': 5,
                        'source': {'kind': 'synthetic'}, 'max_mbps': 2,
                        'payload_bytes': 1024, 'sample_s': .05,
                    }
                    sender = run_case(config, 'A', root / 'sender')
                    result = json.loads((root / 'sender' / 'receiver_result.json').read_text())
                    window = result['window']
                    self.assertGreater(window['pre_ready_bytes'], 0)
                    self.assertEqual(window['warmup_bytes']>0, with_warmup and not drop)
                    if drop:
                        self.assertEqual(result['status'], 'NOT_READY')
                        self.assertIn('PATH_NOT_READY_BEFORE_DEADLINE', result['error'])
                        self.assertFalse(result['markers'])
                        self.assertIsNone(window['window_start_ns'])
                        self.assertIsNone(window['unique_bytes'])
                    else:
                        self.assertEqual(sender['status'], 'COMPLETE', sender.get('error'))
                        start = result['markers'][0]
                        self.assertEqual(start['kind'], 'WINDOW_START')
                        self.assertLessEqual(start['lower_witness']['receiver_ns'], window['window_start_ns'])
                        self.assertGreater(window['pre_ready_s'], 0)
                        self.assertLess(window['pre_ready_s'], .4)
                        self.assertEqual(window['window_end_ns'] - window['window_start_ns'], 200_000_000)
                        frames = root / 'cloud' / result['session_id'] / 'frames.jsonl'
                        if with_warmup:
                            self.assertEqual(window['window_start_ns']-window['path_ready_ns'],120_000_000)
                            events=[json.loads(line)['kind'] for line in frames.with_name('events.jsonl').read_text().splitlines()]
                            stages=['PATH_READY','WARMUP_START','WARMUP_END','WINDOW_START','WINDOW_END']
                            self.assertEqual([event for event in events if event in stages], stages)
                        self.assertTrue(replay_frames(result, frames)['verified'])
                finally:
                    stop.set()
                    worker.join(timeout=3)
                self.assertFalse(worker.is_alive())

    def test_path_qualification_starts_measurement_and_retains_witness(self):
        self.exercise_receiver(drop=False)

    def test_capture_loss_leaves_only_pre_ready_data_and_no_window(self):
        self.exercise_receiver(drop=True)

    def test_flight_receiver_logs_warmup_before_measurement(self):
        self.exercise_receiver(drop=False,with_warmup=True)
