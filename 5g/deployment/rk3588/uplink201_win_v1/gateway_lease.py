"""Finite 201 eth0 uplink lease for the TC03 radio flow."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

SERVER = '49.235.168.27'
WINDOWS = '192.168.50.1'
BOARD = '192.168.50.201'
RADIO = '192.168.2.206'


def command(*argv):
    process = subprocess.run(argv, capture_output=True, text=True, timeout=6)
    return {'argv': argv, 'exit': process.returncode, 'stdout': process.stdout, 'stderr': process.stderr}


def checked(*argv):
    result = command(*argv)
    if result['exit']:
        raise RuntimeError(str(result))
    return result['stdout']


def save(path, data):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def inspect():
    return {
        'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
        'interfaces': json.loads(checked('ip', '-j', '-4', 'addr')),
        'routes': json.loads(checked('ip', '-j', '-4', 'route', 'show', 'table', 'main')),
        'cloud_route': json.loads(checked('ip', '-j', '-4', 'route', 'get', SERVER)),
        'forwarded_radio_route': json.loads(checked('ip', '-j', '-4', 'route', 'get', SERVER, 'from', RADIO, 'iif', 'eth1')),
        'windows_route': json.loads(checked('ip', '-j', '-4', 'route', 'get', WINDOWS, 'from', BOARD)),
        'exact_routes': json.loads(checked('ip', '-j', '-4', 'route', 'show', 'exact', SERVER + '/32')),
        'cloud_tcp': checked('ss', '-H', '-ant', 'dst', SERVER),
        'cloud_udp': checked('ss', '-H', '-anu', 'dst', SERVER),
        'wg_endpoints': [line.split()[-1] for line in checked('wg', 'show', 'all', 'endpoints').splitlines()],
        'ip_forward': Path('/proc/sys/net/ipv4/ip_forward').read_text().strip(),
        'nat': checked('iptables', '-w', '3', '-t', 'nat', '-S'),
    }


def require_ready(state):
    eth0 = next((interface for interface in state['interfaces'] if interface['ifname'] == 'eth0'), {})
    eth1 = next((interface for interface in state['interfaces'] if interface['ifname'] == 'eth1'), {})
    if not any(row['local'] == BOARD and row['prefixlen'] == 24 for row in eth0.get('addr_info', [])):
        raise RuntimeError('WRONG_201_ETH0_ADDRESS')
    if not any(row['local'] == '192.168.2.201' for row in eth1.get('addr_info', [])):
        raise RuntimeError('WRONG_201_RADIO_ADDRESS')
    if state['windows_route'][0].get('dev') != 'eth0' or state['windows_route'][0].get('gateway'):
        raise RuntimeError('WINDOWS_NOT_ON_ETH0_LINK')
    if state['ip_forward'] != '1':
        raise RuntimeError('201_FORWARDING_DISABLED')
    if state['exact_routes'] or state['cloud_tcp'].strip() or state['cloud_udp'].strip():
        raise RuntimeError('CLOUD_ROUTE_OR_CONNECTION_ALREADY_IN_USE')
    if any(endpoint.rsplit(':', 1)[0].removeprefix('[').removesuffix(']') == SERVER
           for endpoint in state['wg_endpoints']):
        raise RuntimeError('CLOUD_IP_IS_WIREGUARD_ENDPOINT')


def plan(run_id):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}', run_id):
        raise ValueError('Invalid run ID')
    metric = 43000 + int(hashlib.sha256(run_id.encode('ascii')).hexdigest()[:7], 16)
    route = ['ip', 'route', 'add', SERVER + '/32', 'via', WINDOWS, 'dev', 'eth0', 'proto', '186', 'metric', str(metric)]
    nat = ['iptables', '-w', '3', '-t', 'nat', '-I', 'POSTROUTING', '-s', RADIO + '/32', '-d', SERVER + '/32',
           '-o', 'eth0', '-p', 'tcp', '--dport', '35943', '-m', 'comment', '--comment', 'TC03WIN_' + run_id,
           '-j', 'SNAT', '--to-source', BOARD]
    return route, nat


def cleanup(run_id):
    route, nat = plan(run_id)
    records = []
    check = command(*nat[:5], '-C', *nat[6:])
    records.append(check)
    if check['exit'] == 0:
        records.append(command(*nat[:5], '-D', *nat[6:]))
    route[2] = 'del'
    records.append(command(*route))
    remaining = json.loads(checked('ip', '-j', '-4', 'route', 'show', 'exact', SERVER + '/32', 'proto', '186'))
    nat_after = command(*nat[:5], '-C', *nat[6:])
    records.append(nat_after)
    route_left = any(row.get('gateway') == WINDOWS and row.get('dev') == 'eth0'
                     and row.get('metric') == int(route[-1]) for row in remaining)
    return {'restored': not route_left and nat_after['exit'] == 1, 'commands': records, 'after': inspect()}


def watch(folder, run_id, seconds):
    import fcntl
    # Share the gateway lock with the normal cellular-uplink lease.
    with open('/run/lock/tc03_path_gateway.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        deadline = time.monotonic() + seconds
        save(folder / 'ready.json', {'deadline': deadline})
        while time.monotonic() < deadline and not (folder / 'release').exists():
            time.sleep(.2)
        with (folder / 'operations.lock').open('a') as operations:
            fcntl.flock(operations, fcntl.LOCK_EX)
            if (folder / 'armed').exists():
                save(folder / 'cleanup.json', cleanup(run_id))


def acquire(folder, run_id, seconds):
    import fcntl
    folder.mkdir(parents=True, exist_ok=False)
    route, nat = plan(run_id)
    before = inspect()
    save(folder / 'before.json', before)
    require_ready(before)
    save(folder / 'plan.json', [route, nat])
    with (folder / 'watcher.log').open('x') as log:
        child = subprocess.Popen(
            [sys.executable, __file__, 'watch', str(folder), run_id, str(seconds)],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
        )
    try:
        deadline = time.monotonic() + 4
        while not (folder / 'ready.json').exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(.05)
        with (folder / 'operations.lock').open('a') as operations:
            fcntl.flock(operations, fcntl.LOCK_EX)
            ready = json.loads((folder / 'ready.json').read_text())
            if child.poll() is not None or time.monotonic() >= ready['deadline']:
                raise RuntimeError('GATEWAY_WATCHER_NOT_READY')
            require_ready(inspect())
            (folder / 'armed').touch(exist_ok=False)
            checked(*route)
            checked(*nat)
            after = inspect()
            save(folder / 'active.json', after)
            for key in ('cloud_route', 'forwarded_radio_route'):
                selected = after[key][0]
                if selected.get('dev') != 'eth0' or selected.get('gateway') != WINDOWS:
                    raise RuntimeError('201_ETH0_CLOUD_ROUTE_NOT_SELECTED: ' + key)
            return {'active': True, 'route': after['cloud_route']}
    except BaseException:
        (folder / 'release').touch()
        raise


def release(folder, run_id):
    (folder / 'release').touch()
    if not (folder / 'armed').exists():
        return {'restored': True, 'applied': False}
    deadline = time.monotonic() + 12
    while not (folder / 'cleanup.json').exists() and time.monotonic() < deadline:
        time.sleep(.2)
    result_path = folder / 'cleanup.json'
    if result_path.exists():
        result = json.loads(result_path.read_text())
        if result['restored']:
            return result
    import fcntl
    with open('/run/lock/tc03_path_gateway.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if json.loads((folder / 'plan.json').read_text()) != list(plan(run_id)):
            raise RuntimeError('201_LEASE_OWNER_MISMATCH')
        result = cleanup(run_id)
        save(folder / f'manual_cleanup_{time.time_ns()}.json', result)
        return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['inspect', 'acquire', 'release', 'watch'])
    parser.add_argument('folder', nargs='?', type=Path)
    parser.add_argument('run_id', nargs='?')
    parser.add_argument('seconds', nargs='?', type=int, default=540)
    args = parser.parse_args()
    if args.action == 'inspect':
        print(json.dumps(inspect()))
    elif args.action == 'release':
        print(json.dumps(release(args.folder, args.run_id)))
    else:
        if not 30 <= args.seconds <= 600:
            parser.error('seconds must be between 30 and 600')
        if args.action == 'watch':
            watch(args.folder, args.run_id, args.seconds)
        else:
            print(json.dumps(acquire(args.folder, args.run_id, args.seconds)))


if __name__ == '__main__':
    main()
