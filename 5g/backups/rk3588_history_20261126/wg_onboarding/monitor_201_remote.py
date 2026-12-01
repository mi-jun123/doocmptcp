"""Bounded, read-only cellular/WG observation. Stdout is JSONL; no network changes."""
import concurrent.futures
import datetime
import json
from pathlib import Path
import re
import subprocess
import time


def command(argv, timeout=4):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return {'rc': p.returncode, 'out': p.stdout.strip(), 'err': p.stderr.strip()}
    except Exception as exc:
        return {'rc': None, 'out': '', 'err': str(exc)}


def ping(interface, target):
    result = command(['ping', '-n', '-I', interface, '-c', '1', '-W', '2', target], 3)
    match = re.search(r'time[=<]([\d.]+) ms', result['out'])
    result.update(target=target, interface=interface,
                  rtt_ms=float(match.group(1)) if match else None)
    return result


def emit(item):
    print(json.dumps(item), flush=True)


start = time.monotonic()
routes = command(['ip', '-4', 'route', 'show', 'table', 'main'])
emit({'type': 'start', 'utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
      'duration_s': 600, 'interval_s': 5,
      'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
      'routes': routes, 'addresses': command(['ip', '-4', '-br', 'addr'])})
with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
    for index in range(120):
        time.sleep(max(0, start + index * 5 - time.monotonic()))
        sample = {'type': 'sample', 'index': index, 'elapsed_s': time.monotonic()-start,
                  'utc': datetime.datetime.now(datetime.timezone.utc).isoformat()}
        stats = {}
        for name in ('rx_bytes', 'tx_bytes', 'rx_errors', 'tx_errors', 'rx_dropped', 'tx_dropped'):
            try:
                stats[name] = int((Path('/sys/class/net/wwan0/statistics')/name).read_text())
            except Exception:
                stats[name] = None
        sample['wwan_stats'] = stats
        sample['wwan_address'] = command(['ip', '-4', '-o', 'addr', 'show', 'dev', 'wwan0'])
        sample['dialer'] = command(['systemctl', 'is-active', 'ec20'])
        sample['wg_service'] = command(['systemctl', 'is-active', 'wg-quick@wg0'])
        sample['handshakes'] = command(['wg', 'show', 'wg0', 'latest-handshakes'])
        sample['endpoint_route'] = command(['ip', '-4', 'route', 'get', '47.102.118.202'])
        futures = [pool.submit(ping, iface, ip) for iface, ip in
                   [('wwan0', '47.102.118.202'), ('wg0', '10.0.0.1'), ('wg0', '10.0.0.4')]]
        sample['pings'] = [future.result() for future in futures]
        emit(sample)
time.sleep(max(0, start + 600 - time.monotonic()))
after = command(['ip', '-4', 'route', 'show', 'table', 'main'])
emit({'type': 'end', 'utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
      'elapsed_s': time.monotonic()-start, 'routes': after,
      'routes_unchanged': routes == after,
      'addresses': command(['ip', '-4', '-br', 'addr']),
      'dialer_log': command(['journalctl', '-u', 'ec20', '-b', '-n', '45', '--no-pager']),
      'kernel_log': command(['journalctl', '-k', '-b', '-n', '70', '--no-pager'])})
