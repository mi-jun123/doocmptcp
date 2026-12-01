"""End-to-end natural-mode replay through loopback-only UDP relays."""
from contextlib import ExitStack
import json
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from air import experiment_config
from report import analyse, read


class NaturalIntegration(unittest.TestCase):
    def test_automatic_detection_waits_for_backup_and_can_switch_both_ways(self):
        v3 = Path(__file__).resolve().parent.parent / 'tc04_v3'
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            run = Path(tmp)
            configs = [experiment_config(role, 'loopback', 'natural', 8, '5g') for role in ('client', 'peer')]
            configs[1]['max_duration_s'] = 10
            relays = {}
            with ExitStack() as reservations:
                for path in range(4):
                    proxies = []
                    endpoints = []
                    for cfg in configs:
                        proxy = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                        endpoint = reservations.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                        proxy.bind(('127.0.0.1', 0))
                        endpoint.bind(('127.0.0.1', 0))
                        proxies.append(proxy)
                        endpoints.append(endpoint.getsockname())
                        cfg['channels'][path] = dict(local=endpoints[-1], remote=proxy.getsockname(), interface=None)
                    for side in (0, 1):
                        relays[proxies[side]] = (path, proxies[1-side], endpoints[1-side])
            workers = []
            try:
                for cfg, role in zip(configs, ('client', 'peer')):
                    config_path = run / f'{role}.json'
                    config_path.write_text(json.dumps(cfg), encoding='utf-8')
                    workers.append(subprocess.Popen([sys.executable, '-B', str(v3/'endpoint.py'), '--config', str(config_path),
                                                     '--output', str(run/'raw'/role)], stdout=subprocess.DEVNULL))
                start = time.monotonic()
                while any(worker.poll() is None for worker in workers):
                    elapsed = time.monotonic() - start
                    self.assertLess(elapsed, 14, 'Loopback endpoints exceeded their execution bound')
                    blocked = set()
                    if 2.5 <= elapsed < 3.3:
                        blocked = {1, 2}
                    elif 3.3 <= elapsed < 4.4:
                        blocked = {0, 1, 2, 3}
                    elif 4.4 <= elapsed < 5.4:
                        blocked = {0, 3}
                    elif elapsed >= 6.6:
                        blocked = {1, 2}
                    for source in select.select(list(relays), [], [], .015)[0]:
                        path, destination, endpoint = relays[source]
                        try:
                            payload = source.recv(4096)
                        except ConnectionResetError:
                            continue
                        if path not in blocked:
                            destination.sendto(payload, endpoint)
                self.assertEqual([worker.returncode for worker in workers], [0, 0])
            finally:
                for worker in workers:
                    if worker.poll() is None:
                        worker.kill()
                        worker.wait(timeout=3)

            (run/'metadata.json').write_text(json.dumps({'event_mode':'natural','session':'loopback'}), encoding='utf-8')
            summary = analyse(run)
            events = json.loads((run/'analysis/natural_events.json').read_text(encoding='utf-8'))
            self.assertEqual((summary['natural_events'], summary['switches']), (2, 2),
                             [(event['detect'], event['outcome']) for event in events])
            self.assertEqual([row['switch']['new_path'] for row in events], [1, 0])
            self.assertFalse(events[0]['detect']['target_ready'])
            self.assertGreater(events[0]['detection_to_switch_ms'], 500)
            self.assertTrue(events[1]['detect']['target_ready'])
            for event in events:
                self.assertEqual(event['outcome'], '连续五包确认')
                self.assertIsNotNone(event['detect']['last_confirmed_probe'])
                self.assertIsNotNone(event['detect']['first_unconfirmed_probe'])
                self.assertIsNotNone(event['mapped_first_target']['probe_ack_line'])
                self.assertGreater(event['gap_ms'], 0)
                self.assertFalse(event['capture_match'])
            self.assertFalse(any(row['kind'] in ('fault_start', 'drop_tx') for row in read(run/'raw/client/events.jsonl')))


if __name__ == '__main__':
    unittest.main()
