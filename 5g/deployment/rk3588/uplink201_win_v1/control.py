"""Independent TC03 run with 201 Ethernet egress and a bounded Windows NAT."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
TC03 = HERE.parent / 'tc03_cloud_v1'
ROOT = HERE.parents[2]
RUNS = ROOT / 'experiments/new_runs/rk3588'
TTL = 540
os.environ['RK3588_SSH_ENTRY'] = '201'
sys.path.insert(0, str(TC03))
from manage import (connect_control_boards, board_source, digest, mkdir_sftp, read_json,
                    release_owned_path, write_json)
from common import identifier
from gateway_lease import require_ready


def windows(action, folder, run_id):
    process = subprocess.run(
        ['powershell.exe', '-NoProfile', '-File', str(HERE / 'windows_nat.ps1'),
         '-Action', action, '-Folder', str(folder), '-RunId', run_id],
        capture_output=True, encoding='utf-8', errors='replace', timeout=55,
    )
    if process.returncode:
        raise RuntimeError(f'Windows {action}: {process.stderr.strip()}')
    return json.loads(process.stdout)


def stage(action, run_id, config=None):
    argv = [sys.executable, '-X', 'utf8', '-B', str(TC03 / 'manage.py'), action, '--run-id', run_id]
    if config is not None:
        argv.extend(['--config', str(config)])
    subprocess.run(argv, check=True, timeout=1500 if action == 'collect' else 120)


def gateway_remote(boards, layout, run_id, action):
    path = layout['run'] + '/windows_gateway.py'
    folder = layout['run'] + '/path_lease'
    argv = ['python3', path, action, folder, run_id]
    if action == 'acquire':
        argv.append(str(TTL))
    code = f'import subprocess; subprocess.run({argv!r}, check=True, timeout=25)'
    if action == 'release':
        code = (f'import pathlib,subprocess; p=pathlib.Path({path!r}); '
                f'subprocess.run({argv!r}, check=True, timeout=25) if p.is_file() and '
                f'pathlib.Path({folder!r}).is_dir() else print(\'{{"restored":true,"applied":false}}\')')
    return json.loads(board_source(boards, 'peer', code, sudo=True))


def gateway_inspect(boards):
    source = (HERE / 'gateway_lease.py').read_text(encoding='utf-8')
    code = f'import sys; sys.argv=["gateway.py","inspect"]; exec(compile({source!r},"gateway.py","exec"))'
    return json.loads(board_source(boards, 'peer', code, sudo=True))


def probe_windows_forwarding(boards):
    # Use a separate service on the same cloud IP before starting the data listener.
    code = '''import json,socket
with socket.socket() as connection:
    connection.settimeout(5)
    connection.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b'eth0\\0')
    connection.bind(('192.168.50.201',0))
    connection.connect(('49.235.168.27',443))
    banner=connection.recv(256)
    if not banner.startswith(b'SSH-'): raise RuntimeError('Cloud SSH banner missing')
    print(json.dumps({'interface':'eth0','local':connection.getsockname(),'remote':connection.getpeername(),'ssh_banner':True}))
'''
    return json.loads(board_source(boards, 'peer', code, sudo=True))


def acquire_paths(boards, layout, run_id):
    peer = layout['peer']
    path = peer['run'] + '/windows_gateway.py'
    source = HERE / 'gateway_lease.py'
    with boards.clients['peer'].open_sftp() as sftp:
        mkdir_sftp(sftp, peer['run'])
        with sftp.open(path, 'wx') as destination:
            destination.write(source.read_bytes())
    check = f'import pathlib,hashlib; print(hashlib.sha256(pathlib.Path({path!r}).read_bytes()).hexdigest())'
    if board_source(boards, 'peer', check).strip() != digest(source):
        raise RuntimeError('WINDOWS_GATEWAY_SOURCE_HASH_MISMATCH')
    gateway = gateway_remote(boards, peer, run_id, 'acquire')
    air = layout['client']
    argv = ['python3', air['release'] + '/path_lease.py', 'acquire', '--output', air['run'] + '/path_lease',
            '--role', 'air', '--run-id', run_id, '--seconds', str(TTL)]
    code = f'import subprocess; subprocess.run({argv!r}, check=True, timeout=20)'
    return {'peer': gateway, 'client': json.loads(board_source(boards, 'client', code, sudo=True))}


def release_paths(boards, layout, run_id):
    result = {}
    for role in ('client', 'peer'):
        try:
            if role == 'client':
                entry = release_owned_path(boards, role, layout[role], run_id)
                entry['restored'] = not entry['errors']
            else:
                entry = gateway_remote(boards, layout[role], run_id, 'release')
            result[role] = entry
        except Exception as error:
            result[role] = {'restored': False, 'error': str(error)}
    return result


def watch_windows(folder, run_id):
    deadline = time.monotonic() + TTL
    expires = datetime.now(timezone.utc) + timedelta(seconds=TTL)
    with (folder / 'windows_watch_ready').open('x', encoding='ascii') as stream:
        stream.write(expires.isoformat())
    while time.monotonic() < deadline and not (folder / 'windows_release').exists():
        time.sleep(.25)
    try:
        result = windows('Release', folder, run_id)
    except Exception as error:
        result = {'restored': False, 'error': str(error)}
    write_json(folder / 'windows_cleanup.json', result)


def start_watcher(folder, run_id):
    env = os.environ.copy()
    for name in ('RK3588_SSH_PASSWORD', 'TC03_PSK'):
        env.pop(name, None)
    with (folder / 'windows_watcher.log').open('x') as log:
        child = subprocess.Popen(
            [sys.executable, '-X', 'utf8', '-B', __file__, 'watch-windows', run_id],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    deadline = time.monotonic() + 6
    while not (folder / 'windows_watch_ready').exists() and child.poll() is None and time.monotonic() < deadline:
        time.sleep(.05)
    if child.poll() is not None or not (folder / 'windows_watch_ready').exists():
        (folder / 'windows_release').touch()
        raise RuntimeError('WINDOWS_WATCHER_NOT_READY')
    return child


def wait_for_sender(local, folder, run_id, sample_nat):
    deadline = time.monotonic() + 390
    while time.monotonic() < deadline:
        time.sleep(12)
        stage('status', run_id)
        status_path = max(local.glob('status_*/status.json'), key=lambda path: path.parent.name)
        client = read_json(status_path)['client']
        if sample_nat:
            sample = windows('Sessions', folder, run_id)
            sample['wall_ns'] = time.time_ns()
            with (folder / 'windows_sessions.jsonl').open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(sample) + '\n')
        if client.get('alive') is False:
            return
        if client.get('alive') is not True:
            raise RuntimeError('SENDER_STATUS_UNAVAILABLE')
    raise RuntimeError('SENDER_TEST_DEADLINE')


def finish(folder, run_id, layout, boards, watcher, started, collect):
    errors = []
    if started:
        try:
            stage('stop', run_id)
        except Exception as error:
            errors.append(f'stop: {error}')
    try:
        result = release_paths(boards, layout, run_id)
        write_json(folder / f'board_cleanup_{time.time_ns()}.json', result)
        if any(not row['restored'] for row in result.values()):
            errors.append('Board path cleanup incomplete')
    except Exception as error:
        errors.append(f'board cleanup: {error}')
    try:
        if (folder / 'windows_existing_forwarding.json').is_file():
            result = {'restored': True, 'applied': False}
            write_json(folder / f'windows_manual_cleanup_{time.time_ns()}.json', result)
        elif watcher is not None:
            (folder / 'windows_release').touch()
            watcher.wait(timeout=60)
            result = read_json(folder / 'windows_cleanup.json')
        else:
            (folder / 'windows_release').touch()
            result = windows('Release', folder, run_id)
            write_json(folder / f'windows_manual_cleanup_{time.time_ns()}.json', result)
        if not result['restored']:
            errors.append('Windows NAT cleanup incomplete')
    except Exception as error:
        errors.append(f'Windows cleanup: {error}')
    if started and collect:
        try:
            stage('collect', run_id)
        except Exception as error:
            errors.append(f'collect: {error}')
    if errors:
        raise RuntimeError(' | '.join(errors))


def run(local, run_id, config, existing_forwarding):
    settings = read_json(config)
    modes = settings.get('modes', ['A', 'B', 'C'])
    if (settings['server_ipv4'] != '49.235.168.27' or settings['server_port'] != 35943
            or settings.get('gateway_ipv4', '192.168.2.201') != '192.168.2.201'
            or settings.get('interfaces', {'5g': 'wwan0', 'radio': 'eth1'}) != {'5g': 'wwan0', 'radio': 'eth1'}
            or not {'B', 'C'}.intersection(modes)):
        raise ValueError('Windows uplink requires the TC03 cloud endpoint and a 201 radio mode')
    if not existing_forwarding:
        windows_before = windows('Inspect', local, run_id)
        if not windows_before['ready']:
            raise RuntimeError(f'Windows NAT prerequisites unavailable: {windows_before}')
    boards = connect_control_boards()
    try:
        boards.require_air()
        gateway_before = gateway_inspect(boards)
        require_ready(gateway_before)
        stage('deploy', run_id, config)
        stage('cc-check', run_id)
        layout = read_json(local / 'prepared.json')['layout']
        folder = local / 'windows_uplink'
        folder.mkdir()
        write_json(folder / 'gateway_before.json', gateway_before)
        write_json(folder / 'source_hashes.json', {name: digest(HERE / name) for name in
                   ('control.py', 'gateway_lease.py', 'windows_nat.ps1', 'run_local.ps1')})
        watcher = None
        if existing_forwarding:
            write_json(folder / 'windows_existing_forwarding.json', {'windows_nat_applied': False})
        else:
            write_json(folder / 'windows_before.json', windows_before)
            watcher = start_watcher(folder, run_id)
        started = False
        try:
            if watcher is not None:
                write_json(folder / 'windows_active.json', windows('Apply', folder, run_id))
            write_json(folder / 'board_active.json', acquire_paths(boards, layout, run_id))
            if existing_forwarding:
                write_json(folder / 'windows_forwarding_probe.json', probe_windows_forwarding(boards))
            stage('preflight', run_id)
            started = True
            stage('start', run_id)
            wait_for_sender(local, folder, run_id, sample_nat=not existing_forwarding)
        finally:
            finish(folder, run_id, layout, boards, watcher, started, collect=True)
        collect = max((p for p in local.glob('collect_*') if (p / 'collection.json').exists()), key=lambda p: p.name)
        pair = read_json(collect / 'sender206/pair_result.json')
        gateway = read_json(collect / 'gateway201/result.json')
        summary = read_json(collect / 'analysis/summary.json')
        session_observed = None
        if not existing_forwarding:
            samples = (folder / 'windows_sessions.jsonl').read_text().splitlines()
            session_observed = any(json.loads(line)['sessions'] for line in samples)
        completed = [row['mode'] for row in pair['results'] if row['status'] == 'COMPLETE']
        sessions = (gateway.get('forwarding_proof') or {}).get('sessions', {})
        radio_bytes = {row['mode']: sessions.get(row['session_id'], {}).get('matched_tcp_payload_bytes', 0)
                       for row in pair['results'] if row['mode'] in ('B', 'C') and row['status'] == 'COMPLETE'}
        observed = (all(radio_bytes.get(mode, 0) > 0 for mode in {'B', 'C'}.intersection(modes))
                    if existing_forwarding else session_observed)
        evidence = {'gateway_uplink': gateway['actual_uplink'], 'windows_nat_session_observed': session_observed,
                    'existing_windows_forwarding': existing_forwarding, 'matched_radio_payload_bytes': radio_bytes,
                    'gateway_forwarding_verified': summary['gateway_forwarding_verified'],
                    'completed_modes': completed, 'pair_paused': pair['paused'],
                    'report_status': summary['status'], 'collection': str(collect)}
        write_json(folder / 'uplink_result.json', evidence)
        print(json.dumps(evidence, ensure_ascii=False))
        if evidence['gateway_uplink'] != 'eth0' or not observed or pair['paused'] or completed != modes:
            raise RuntimeError('WINDOWS_UPLINK_NOT_VERIFIED')
    finally:
        boards.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['inspect', 'run', 'restore', 'watch-windows'])
    parser.add_argument('run_id', type=identifier)
    parser.add_argument('--config', type=Path, default=TC03 / 'profiles/01_auto_buffer.json')
    parser.add_argument('--use-existing-windows-forwarding', action='store_true')
    args = parser.parse_args()
    if args.use_existing_windows_forwarding and args.action != 'run':
        parser.error('--use-existing-windows-forwarding requires run')
    local = RUNS / args.run_id
    folder = local / 'windows_uplink'
    if args.action == 'watch-windows':
        watch_windows(folder, args.run_id)
    elif args.action == 'run':
        run(local, args.run_id, args.config, args.use_existing_windows_forwarding)
    elif args.action == 'restore':
        if not folder.is_dir():
            raise RuntimeError('No Windows uplink run to restore')
        layout = read_json(local / 'prepared.json')['layout']
        boards = None
        try:
            try:
                boards = connect_control_boards()
            except Exception as error:
                print(f'Board entry unavailable: {error}', file=sys.stderr)
            finish(folder, args.run_id, layout, boards, None, (local / 'started.json').exists(), collect=False)
        finally:
            if boards is not None:
                boards.close()
    else:
        local.mkdir(parents=True, exist_ok=False)
        result = {'windows': windows('Inspect', local, args.run_id)}
        try:
            boards = connect_control_boards()
            try:
                result['201'] = gateway_inspect(boards)
                require_ready(result['201'])
            finally:
                boards.close()
        except Exception as error:
            result['201_error'] = str(error)
        write_json(local / 'preflight.json', result)
        print(json.dumps({'windows_ready': result['windows']['ready'],
                          'windows_reason': result['windows'].get('reason'),
                          'gateway_route': result.get('201', {}).get('cloud_route'),
                          'gateway_error': result.get('201_error'), 'evidence': str(local)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
