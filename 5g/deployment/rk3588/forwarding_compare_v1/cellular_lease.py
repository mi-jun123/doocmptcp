"""Bounded 201 cloud host-route override. The Windows host route is restored."""

import argparse
import fcntl
import ipaddress
import json
from pathlib import Path
import subprocess
import sys
import time

from common import identifier, read_json, write_json


SERVER = '49.235.168.27'
DEST = SERVER + '/32'
WINDOWS = '192.168.50.1'


def command(*args, check=True):
    return subprocess.run(args, check=check, capture_output=True, text=True, timeout=8)


def route():
    return json.loads(command('ip', '-j', '-4', 'route', 'show', 'exact', DEST).stdout)


def cellular():
    defaults = json.loads(command('ip', '-j', '-4', 'route', 'show', 'default', 'dev', 'wwan0').stdout)
    addr = json.loads(command('ip', '-j', '-4', 'addr', 'show', 'dev', 'wwan0').stdout)[0]
    sources = [row['local'] for row in addr['addr_info'] if row['family'] == 'inet']
    if len(defaults) != 1 or len(sources) != 1:
        raise RuntimeError('WWAN_SESSION_UNAVAILABLE')
    return {'gateway': str(ipaddress.IPv4Address(defaults[0]['gateway'])),
            'source': sources[0], 'ifindex': addr['ifindex'],
            'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip()}


def nat_args(run):
    return ['-s', '192.168.2.206/32', '-d', DEST, '-o', 'wwan0', '-p', 'tcp', '--dport', '35943',
            '-m', 'comment', '--comment', 'TC03SAME_' + identifier(run), '-j', 'MASQUERADE']


def stop_path(data):
    errors = []
    rule = nat_args(data['run_id'])
    probe = command('iptables', '-w', '3', '-t', 'nat', '-C', 'POSTROUTING', *rule, check=False)
    if probe.returncode == 0:
        removed = command('iptables', '-w', '3', '-t', 'nat', '-D', 'POSTROUTING', *rule, check=False)
        if removed.returncode:
            errors.append(removed.stderr)
    elif probe.returncode != 1:
        errors.append(probe.stderr)
    current = route()
    if current != data['original']:
        ours = (len(current) == 1 and current[0].get('dev') == 'wwan0'
                and str(current[0].get('protocol')) in ('186', 'bgp')
                and current[0].get('gateway') == data['cellular']['gateway'])
        if ours:
            if data['original']:
                command('ip', 'route', 'replace', DEST, 'via', WINDOWS, 'dev', 'eth0')
            else:
                command('ip', 'route', 'del', DEST, 'via', data['cellular']['gateway'], 'dev', 'wwan0', 'proto', '186')
        if route() != data['original']:
            errors.append('Original host route could not be verified after cleanup')
    return dict(restored=not errors, errors=errors, current=route())


def watch(folder, run_id, allow_windows):
    with open('/run/lock/tc03_path_gateway.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        active = command('ss', '-Hant', 'state', 'established', 'dst', SERVER).stdout
        if active.strip():
            raise RuntimeError('ACTIVE_CLOUD_FLOWS_ON_201')
        original = route()
        if original:
            expected = {'dst': SERVER, 'gateway': WINDOWS, 'dev': 'eth0', 'flags': []}
            if not allow_windows or original != [expected]:
                raise RuntimeError('EXISTING_EXACT_ROUTE_NOT_AUTHORIZED: ' + repr(original))
        other = command('wg', 'show', 'all', 'endpoints').stdout
        if any(line.split()[-1].rsplit(':', 1)[0] == SERVER for line in other.splitlines()):
            raise RuntimeError('TEST_DESTINATION_IS_WIREGUARD_ENDPOINT')
        data = dict(run_id=run_id, original=original, cellular=cellular())
        write_json(folder / 'original.json', data)
        if Path('/proc/sys/net/ipv4/ip_forward').read_text().strip() != '1':
            raise RuntimeError('201_FORWARDING_DISABLED')
        try:
            command('ip', 'route', 'replace' if original else 'add', DEST, 'via', data['cellular']['gateway'],
                    'dev', 'wwan0', 'proto', '186')
            command('iptables', '-w', '3', '-t', 'nat', '-I', 'POSTROUTING', *nat_args(run_id))
            for args in ((), ('from', '192.168.2.206', 'iif', 'eth1')):
                selected = json.loads(command('ip', '-j', '-4', 'route', 'get', SERVER, *args).stdout)[0]
                if selected.get('dev') != 'wwan0' or selected.get('gateway') != data['cellular']['gateway']:
                    raise RuntimeError('201_WWAN_ROUTE_NOT_VERIFIED')
            write_json(folder / 'ready.json', data)
            expires = time.monotonic() + 420
            while time.monotonic() < expires and not (folder / 'release').exists():
                time.sleep(.25)
        finally:
            write_json(folder / 'cleanup.json', stop_path(data))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('run_id', type=identifier)
    parser.add_argument('--allow-windows-route', action='store_true')
    args = parser.parse_args()
    args.folder.mkdir(exist_ok=False)
    watch(args.folder, args.run_id, args.allow_windows_route)
