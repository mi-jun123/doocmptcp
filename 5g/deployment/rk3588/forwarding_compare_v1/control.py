"""Run an isolated, sequential forwarding and transport comparison."""

import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time


HERE = Path(__file__).resolve().parent
TC03 = HERE.with_name('tc03_cloud_v1')
RUNS = HERE.parents[2] / 'experiments/new_runs/rk3588'
sys.path.insert(0, str(TC03))
from common import digest, identifier, read_json, write_json
from manage import (CHECK_CODE, CLOUD, CLOUD_PORT, SCP, JumpBoards, board_source, boot, cloud,
                    download, mkdir_sftp, node_state, release_owned_path, status_code)


MEDIA_HASH = 'd91989c4a9af810f667df0029fa2035fda8e1a1427754c5d9d51bf8824ba6fb7'
FILES = {'client': '/home/firefly/rmptcp_deploy/media/uav_dji_agriculture_aigei_42mb.mp4',
         'peer': '/home/firefly/5g-ddqn-lab/runs/uplink201_20261103_172227/source.mp4'}
CASES = (
    ('local_tcp', 'peer', '5g', 'tcp', 'rmptcp'),
    ('forward_tcp', 'client', 'radio', 'tcp', 'rmptcp'),
    ('forward_mptcp', 'client', 'radio', 'mptcp', 'rmptcp'),
    ('forward_guard', 'client', 'radio', 'mptcp', 'rmptcp_guard'),
)
BUFFER_CASES = (
    ('guard_auto_buffer', 'client', 'radio', 'mptcp', 'rmptcp_guard'),
    ('guard_requested_buffer', 'client', 'radio', 'mptcp', 'rmptcp_guard'),
)
SNAPSHOT = '''
import json, sys
sys.path.insert(0, RELEASE)
from common import command, snapshot
state = snapshot()
for name, argv in {
    'cc': ['sysctl','-n','net.ipv4.tcp_congestion_control'],
    'nat': ['iptables','-t','nat','-S'],
    'filter': ['iptables','-S'],
    'default4': ['ip','-j','-4','route','show','default'],
}.items(): state['commands'][name] = command(argv)
print(json.dumps(state))
'''


def connect():
    return JumpBoards(os.environ['RK3588_SSH_PASSWORD'], entry='201', only='radio')


def execute(run_id, compare_buffers=False):
    local = RUNS / identifier(run_id)
    local.mkdir(exist_ok=True, parents=True)
    layouts = {}
    for role in ('client', 'peer', 'cloud'):
        base = ('/home/ubuntu' if role == 'cloud' else '/home/firefly') + '/5g-ddqn-lab'
        layouts[role] = dict(release=base + '/forwarding_compare_v1/releases/' + run_id,
                             run=base + '/runs/' + run_id)

    configs = []
    cases = BUFFER_CASES if compare_buffers else CASES
    for name, owner, flow, transport, cc in cases:
        config = dict(run_id=run_id + '_' + name, flows=[flow], server_ipv4='49.235.168.27', server_port=35943,
                      payload_bytes=16384, interfaces={flow: 'wwan0' if owner == 'peer' else 'eth1'},
                      source_path=FILES[owner], congestion_control=cc, transport=transport,
                      warmup_s=3, window_s=20, n=10, local_test=False)
        if compare_buffers:
            config['send_buffer_bytes'] = None if name == 'guard_auto_buffer' else 512 * 1024
        dest = local / (name + '.json')
        write_json(dest, config)
        configs.append(dest)

    files = [TC03 / name for name in ('common.py', 'native.py', 'monitor.py', 'guard.py', 'path_lease.py',
                                     'measurement.py', 'supply.py', 'auto_plan.py')]
    files.extend([HERE / 'worker.py', HERE.with_name('uplink201_v1') / 'parallel_tcp.py', *configs])
    hashes = {p.name: digest(p) for p in files}
    write_json(local / 'release_manifest.json', hashes)
    boards = connect()
    quiet = False
    leases = set()
    snapshots = {}
    launched = []
    results = {}
    recovery = {}
    error = None

    def remote(role, code, sudo=False):
        if role == 'cloud':
            if sudo:
                wrapper = ('import subprocess,sys\np=subprocess.run(["sudo","-n","python3","-c",'
                           + repr(code) + '],capture_output=True,text=True)\nprint(p.stdout,end="");'
                           'print(p.stderr,end="",file=sys.stderr);raise SystemExit(p.returncode)')
                return cloud(wrapper, timeout=35)
            return cloud(code)
        return board_source(boards, role, code, sudo=sudo)

    def snapshot(role):
        return json.loads(remote(role, SNAPSHOT.replace('RELEASE', repr(layouts[role]['release'])), sudo=True))

    def restore_control():
        nonlocal boards, quiet
        reconnected = connect()
        try:
            reconnected.require_air()
        except Exception:
            reconnected.close()
            raise
        boards.close()
        boards = reconnected
        quiet = False

    def case_layout(role, name):
        base = layouts[role]
        return {**base, 'run': base['run'] + '/' + name}

    def state(role, name, stop=False):
        where = case_layout(role, name)
        if role == 'cloud':
            return node_state(boards, 'cloud', where, stop=stop)
        return json.loads(remote(role, status_code(where, 'sender', stop=stop), sudo=stop))

    def lease(role):
        layout = layouts[role]
        name = 'air' if role == 'client' else 'gateway'
        argv = ['python3', layout['release'] + '/path_lease.py', 'acquire', '--output', layout['run'] + '/path_lease',
                '--role', name, '--run-id', run_id, '--seconds', '300']
        if role == 'client':
            argv.append('--radio-only')
        leases.add(role)
        source = 'import subprocess;raise SystemExit(subprocess.call(' + repr(argv) + '))'
        write_json(local / ('lease_' + role + '.json'), json.loads(remote(role, source, sudo=True)))

    def marker_sample():
        source = '''import json,pathlib,time
fields=('rx_bytes','rx_errors','rx_dropped','tx_bytes','tx_errors','tx_dropped')
result={dev:{k:int((pathlib.Path('/sys/class/net')/dev/'statistics'/k).read_text()) for k in fields} for dev in ('eth1','wwan0')}
result['monotonic_ns']=time.monotonic_ns()
print(json.dumps(result))
'''
        return json.loads(remote('peer', source))

    def run_one(name, owner):
        nonlocal quiet
        key = secrets.token_urlsafe(32)
        case_dir = local / name
        case_dir.mkdir()
        receiver_layout = case_layout('cloud', name)
        marker = receiver_layout['run'] + '/control/radio_released.json'
        for role, action in [('cloud', 'receive'), (owner, 'send')]:
            where = case_layout(role, name)
            argv = ['python3', '-B', where['release'] + '/worker.py', action,
                    '--config', where['release'] + '/' + name + '.json', '--output', where['run'] + '/' + action]
            if owner == 'client' and role == 'cloud':
                argv.extend(['--release-file', marker])
            launched.append((role, name))
            write_json(case_dir / ('start_' + role + '.json'),
                       boot(boards, role, where, 'receiver' if role == 'cloud' else 'sender', argv, key))
            if role == 'cloud':
                listener = where['run'] + '/receive/listener.json'
                deadline = time.monotonic() + 13
                while not json.loads(cloud('import json,pathlib;print(json.dumps(pathlib.Path(' + repr(listener) + ').is_file()))')):
                    if time.monotonic() >= deadline or not state('cloud', name)['alive']:
                        raise RuntimeError('Cloud receiver failed to listen')
                    time.sleep(.2)
                write_json(case_dir / '201_before.json', marker_sample())
        if owner == 'client':
            boards.clients.pop('client').close()
            quiet = True
            src = ('import json,pathlib,time\np=pathlib.Path(' + repr(marker)
                   + ')\nwith p.open("x") as f:json.dump({"monotonic_ns":time.monotonic_ns()},f)\nprint(p.read_text())')
            write_json(case_dir / 'radio_release.json', json.loads(remote('cloud', src, sudo=True)))
        print(name + ' started', flush=True)
        deadline = time.monotonic() + 51
        while state('cloud', name)['alive']:
            if time.monotonic() >= deadline:
                raise TimeoutError('Cloud receiver did not finish within the bound')
            time.sleep(2.0)
        write_json(case_dir / '201_after.json', marker_sample())
        if quiet:
            restore_control()
        receipt = json.loads(cloud('from pathlib import Path; print(Path('
                                   + repr(receiver_layout['run'] + '/receive/result.json') + ').read_text())'))
        if receipt['status'] != 'COMPLETE':
            raise RuntimeError(name + ' incomplete')
        write_json(case_dir / 'receiver_receipt.json', receipt)
        results[name] = receipt['sum_mbps']
        print(f'{name} {receipt["sum_mbps"]:.6f} Mbps', flush=True)

    try:
        boards.require_air()
        write_json(local / 'ssh_attempts.json', boards.access_attempts)
        for role, layout in layouts.items():
            release = layout['release']
            if role == 'cloud':
                cloud('from pathlib import Path;Path(' + repr(release) + ').mkdir(parents=True,exist_ok=False)')
                argv = [str(SCP), '-P', str(CLOUD_PORT), '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                        *[str(p) for p in files], CLOUD + ':' + release + '/']
                subprocess.run(argv, check=True, timeout=60, capture_output=True, text=True)
            else:
                with boards.clients[role].open_sftp() as sftp:
                    mkdir_sftp(sftp, release.rsplit('/', 1)[0])
                    sftp.mkdir(release)
                    for p in files:
                        sftp.put(str(p), release + '/' + p.name)
                source = ('import hashlib;from pathlib import Path;print(hashlib.sha256(Path('
                          + repr(FILES[role]) + ').read_bytes()).hexdigest())')
                if remote(role, source).strip() != MEDIA_HASH:
                    raise RuntimeError('Source does not match the original TC03 run')
            check = json.loads(remote(role, CHECK_CODE.replace('RELEASE', repr(release))))
            if check['hashes'] != hashes or check['syntax'] != 'OK':
                raise RuntimeError('Release mismatch on ' + role)
            snapshots[role] = snapshot(role)
        write_json(local / 'before.json', snapshots)
        for name, owner, *_rest in cases:
            if owner == 'client' and not leases:
                lease('peer')
                lease('client')
            run_one(name, owner)
    except Exception as exc:
        error = str(exc)
    finally:
        for role, name in reversed(launched):
            if role == 'cloud':
                try:
                    recovery[role + '_' + name] = state(role, name, stop=True)
                except Exception as exc:
                    recovery[role + '_' + name] = {'error': str(exc)}
        if quiet:
            try:
                if any(item.get('alive', True) for key, item in recovery.items() if key.startswith('cloud_')):
                    raise RuntimeError('Cloud receiver exit is unconfirmed')
                restore_control()
            except Exception as exc:
                recovery['radio_reconnect'] = {'error': str(exc)}
        for role, name in reversed(launched):
            if role == 'cloud':
                continue
            try:
                recovery[role + '_' + name] = state(role, name, stop=True)
            except Exception as exc:
                recovery[role + '_' + name] = {'error': str(exc)}
        for role in reversed(('peer', 'client')):
            if role in leases:
                try:
                    recovery['path_' + role] = release_owned_path(boards, role, layouts[role], run_id, flight=True)
                except Exception as exc:
                    recovery['path_' + role] = {'error': str(exc)}
        after = {}
        for role in snapshots:
            try:
                after[role] = snapshot(role)
            except Exception as exc:
                after[role] = {'error': str(exc)}
        write_json(local / 'after.json', after)
        write_json(local / 'recovery.json', recovery)
        for name, owner, *_rest in cases:
            if name not in results:
                continue
            case_dir = local / name
            source = case_layout(owner, name)['run'] + '/send'
            try:
                with boards.clients[owner].open_sftp() as sftp:
                    sftp.get_channel().settimeout(25)
                    download(sftp, source, case_dir / 'send')
            except Exception as exc:
                write_json(case_dir / 'sender_collection_error.json', {'error': str(exc)})
        boards.close()

    unchanged = {}
    keys = ('addresses', 'routes', 'default4', 'endpoints', 'cc', 'nat', 'filter')
    for role, before in snapshots.items():
        final = after[role]
        unchanged[role] = (final.get('boot_id') == before['boot_id']
                           and all(final['commands'][key] == before['commands'][key] for key in keys))
    report = dict(run_id=run_id, completed_mbps=results, error=error, network_unchanged=unchanged,
                  archive_complete=False, measurement_validated=False)
    write_json(local / 'summary.json', report)
    print(json.dumps(report), flush=True)
    return 2 if error or not all(unchanged.values()) else 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--radio-control-authorized', action='store_true', required=True)
    parser.add_argument('--compare-buffers', action='store_true')
    args = parser.parse_args()
    raise SystemExit(execute(args.run_id, args.compare_buffers))
