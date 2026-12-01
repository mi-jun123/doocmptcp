"""Deploy, measure and collect the TC03 single-hop radio diagnostic."""

import argparse
import json
import os
from pathlib import Path
import secrets
import sys
import time


HERE = Path(__file__).resolve().parent
TC03 = HERE.with_name('tc03_cloud_v1')
RUNS = HERE.parents[2] / 'experiments/new_runs/rk3588'
sys.path.insert(0, str(TC03))
from common import digest, identifier, read_json, validate_config, write_json
from manage import CHECK_CODE, JumpBoards, board_source, boot, connect_control_boards, download, mkdir_sftp, status_code
from report import replay_frames


WORKERS = {'client': 'sender', 'peer': 'receiver'}
BOARD_SNAPSHOT = '''
import json, sys
sys.path.insert(0, RELEASE)
from common import command, snapshot
state = snapshot()
for name, argv in {
    'cc': ['sysctl', '-n', 'net.ipv4.tcp_congestion_control'],
    'filter': ['iptables', '-S'], 'nat': ['iptables', '-t', 'nat', '-S'],
}.items():
    state['commands'][name] = command(argv)
print(json.dumps(state))
'''
CHECK_GUARD = '''
import hashlib, json, pathlib, subprocess
def run(args):
    p = subprocess.run(args, text=True, capture_output=True, timeout=12)
    return dict(exit=p.returncode, stdout=p.stdout, stderr=p.stderr)
def available():
    return run(['sysctl', '-n', 'net.ipv4.tcp_available_congestion_control'])
result = {'initial': available(), 'load': None}
if 'rmptcp_guard' not in result['initial']['stdout'].split():
    module = pathlib.Path('/lib/modules/6.1.118/extra/rmptcp_guard.ko')
    if hashlib.sha256(module.read_bytes()).hexdigest() != '46c0ea65e8b630a97c3dc6583c1fd3fc09a2d531f68f2f29ee8bfa2fcf3d10c7':
        raise RuntimeError('Guard module checksum changed')
    result['module_info'] = run(['modinfo', str(module)])
    assert result['module_info']['exit'] == 0 and '6.1.118 SMP mod_unload aarch64' in result['module_info']['stdout']
    assert subprocess.check_output(['uname','-r'], text=True).strip() == '6.1.118'
    result['load'] = run(['insmod', str(module)])
result['final'] = available()
result['ready'] = 'rmptcp_guard' in result['final']['stdout'].split()
print(json.dumps(result))
'''


def run(args):
    run_id = identifier(args.run_id)
    output = RUNS / run_id
    output.mkdir(parents=True, exist_ok=True)
    release = '/home/firefly/5g-ddqn-lab/tc03_radio_direct_v1/releases/' + run_id
    remote_run = '/home/firefly/5g-ddqn-lab/runs/' + run_id
    layout = dict(release=release, run=remote_run)
    conf = read_json(TC03 / 'profiles/04_split.json')
    conf.update(run_id=run_id, pair_id=run_id + '_g01', server_ipv4='192.168.2.201', server_port=35953,
                gateway_ipv4=None, modes=['B'], auto_shaping={'enabled': False},
                shaping_backend=None, diagnostic='radio_direct_206_to_201', control_path=args.control_path)
    validate_config(conf)
    write_json(output / 'config.json', conf)
    files = [p for p in TC03.glob('*.py') if not p.name.startswith('test_')
             and p.name not in ('manage.py', 'inspect_boards.py', 'flight_control.py')]
    files.extend((HERE / 'worker.py', output / 'config.json'))
    manifest = {p.name: digest(p) for p in files}
    write_json(output / 'release_manifest.json', manifest)

    def status(boards, role, stop=False):
        return json.loads(board_source(boards, role, status_code(layout, WORKERS[role], stop), sudo=stop))

    def board_snapshot(boards, role):
        return json.loads(board_source(boards, role, BOARD_SNAPSHOT.replace('RELEASE', repr(release)), sudo=True))

    radio_control = args.control_path == 'radio'

    def connect_boards():
        if radio_control:
            return JumpBoards(os.environ['RK3588_SSH_PASSWORD'], entry='201', only='radio')
        return connect_control_boards()

    error = None
    before = {}
    cleanup = {}
    expected_workers = set()
    boards = None
    radio_disconnected = False
    try:
        boards = connect_boards()
        attempts = list(boards.access_attempts)
        for delay in (2, 4, 6):
            if 'client' in boards.clients:
                break
            boards.close()
            time.sleep(delay)
            boards = connect_boards()
            attempts.extend(boards.access_attempts)
        write_json(output / 'ssh_attempts.json', attempts)
        boards.require_air()
        for role in WORKERS:
            with boards.clients[role].open_sftp() as sftp:
                sftp.get_channel().settimeout(20)
                mkdir_sftp(sftp, release.rsplit('/', 1)[0])
                sftp.mkdir(release)
                for path in files:
                    sftp.put(str(path), release + '/' + path.name)
            check = json.loads(board_source(boards, role, CHECK_CODE.replace('RELEASE', repr(release))))
            if check['hashes'] != manifest or check['syntax'] != 'OK':
                raise RuntimeError(f'Release mismatch on {role}')
            before[role] = board_snapshot(boards, role)
        write_json(output / 'before.json', before)
        gate = json.loads(board_source(boards, 'client', CHECK_GUARD, sudo=True))
        write_json(output / 'guard_admission.json', gate)
        if not gate['ready']:
            raise RuntimeError('rmptcp_guard unavailable on 206')
        key = secrets.token_urlsafe(32)

        def start(role):
            worker = WORKERS[role]
            expected_workers.add(role)
            argv = ['python3', '-B', release + '/worker.py', worker, release + '/config.json', remote_run + '/' + worker]
            if radio_control and role == 'peer':
                argv.append('--wait-for-release')
            info = boot(boards, role, layout, worker, argv, key)
            write_json(output / f'started_{worker}.json', info)

        start('peer')
        ready_file = remote_run + '/receiver/listening.json'
        start_deadline = time.monotonic() + 12
        while time.monotonic() < start_deadline:
            listening = json.loads(board_source(boards, 'peer', 'import json,pathlib;print(json.dumps(pathlib.Path('
                                                + repr(ready_file) + ').is_file()))'))
            if listening:
                break
            if not status(boards, 'peer')['alive']:
                raise RuntimeError('201 receiver exited before listening')
            time.sleep(.3)
        else:
            raise RuntimeError('201 receiver readiness timed out')
        start('client')
        if radio_control:
            boards.clients.pop('client').close()
            radio_disconnected = True
            marker = remote_run + '/receiver/radio_control_released.json'
            src = ("import json,pathlib,time\np=pathlib.Path(" + repr(marker)
                   + ")\nwith p.open('x') as f: json.dump({'monotonic_ns':time.monotonic_ns()},f)")
            board_source(boards, 'peer', src, sudo=True)
        print(f'{run_id}: 206 to 201 radio measurement started.', flush=True)
        deadline = time.monotonic() + 106
        watched_role = 'peer' if radio_control else 'client'
        while status(boards, watched_role)['alive']:
            if time.monotonic() >= deadline:
                raise RuntimeError('Radio trial exceeded the runtime bound')
            time.sleep(3)
    except Exception as exc:
        error = str(exc)
    finally:
        if radio_disconnected:
            try:
                cleanup['peer'] = status(boards, 'peer', stop=True)
                if cleanup['peer']['alive']:
                    raise RuntimeError('201 receiver exit is unconfirmed')
                restored = connect_boards()
                try:
                    write_json(output / 'ssh_recovery_attempts.json', restored.access_attempts)
                    restored.require_air()
                except Exception:
                    restored.close()
                    raise
                boards.close()
                boards = restored
            except Exception as exc:
                cleanup['client'] = {'alive': None, 'error': str(exc)}
        for role in expected_workers.difference(cleanup):
            try:
                cleanup[role] = status(boards, role, stop=True)
            except Exception as exc:
                cleanup[role] = {'alive': None, 'error': str(exc)}
        after = {}
        for role in before:
            try:
                after[role] = board_snapshot(boards, role)
            except Exception as exc:
                after[role] = {'error': str(exc)}
        write_json(output / 'after.json', after)
        write_json(output / 'recovery.json', dict(states=cleanup, error=error))
        collection_errors = {}
        for role, state in cleanup.items():
            if state.get('alive') is not False:
                collection_errors[role] = 'Worker exit is unconfirmed'
                continue
            try:
                with boards.clients[role].open_sftp() as sftp:
                    sftp.get_channel().settimeout(30)
                    download(sftp, remote_run, output / role)
            except Exception as exc:
                collection_errors[role] = str(exc)
        if boards is not None:
            boards.close()
        write_json(output / 'collection.json', dict(errors=collection_errors))

    if error or collection_errors:
        raise RuntimeError(f'Trial error: {error}; collection errors: {collection_errors}')
    sender_folder = output / 'client/sender'
    sender = read_json(sender_folder / 'sender_result.json')
    if sender['status'] != 'COMPLETE':
        raise RuntimeError(sender['error'])
    receiver_folder = output / 'peer/receiver' / sender['session_id']
    receiver = read_json(receiver_folder / 'result.json')
    if read_json(sender_folder / 'receiver_result.json') != receiver:
        raise RuntimeError('Sender and receiver receipts disagree')
    replay = replay_frames(receiver, receiver_folder / 'frames.jsonl')
    packet = receiver['diagnostic_final']['packet_evidence']
    session = read_json(receiver_folder / 'session.json')
    window = receiver['window']
    control_quiet = None
    if radio_control:
        control_quiet = (read_json(output / 'peer/receiver/radio_control_released.json')['monotonic_ns']
                         <= window['window_start_ns'] and cleanup['peer']['alive'] is False)
    keys = ('addresses', 'routes', 'endpoints', 'limits', 'listeners', 'cc', 'filter', 'nat')
    unchanged = {role: before[role]['boot_id'] == after[role]['boot_id']
                 and all(before[role]['commands'][key] == after[role]['commands'][key] for key in keys)
                 for role in WORKERS}
    paths = sender['path_and_counter_evidence']['path_evidence']
    verified = (receiver['complete_window'] and window['window_s'] == 60 and replay['verified']
                and session['peer'][0] == '192.168.2.206' and session['local'] == [conf['server_ipv4'], conf['server_port']]
                and packet['capable_confirmed'] and packet['capture_error'] is None
                and all(r['incoming_interface'] == 'eth1' for r in packet['flows'] if r['incoming_payload_bytes'] > 0)
                and paths['verified'] and all(unchanged.values()) and control_quiet is not False)
    summary = dict(run_id=run_id, status='COMPLETE' if verified else 'EVIDENCE_INCOMPLETE',
                   average_mbps=window['average_mbps'], window_s=window['window_s'], unique_bytes=window['unique_bytes'],
                   subwindows=window['subwindows'], path=paths, capture_drops=packet['capture_drops'],
                   receiver_frame_replay=replay, socket_cc=read_json(sender_folder / 'socket_cc_ready.json'),
                   network_snapshot_unchanged=unchanged, control_path=args.control_path,
                   radio_control_disconnected_during_window=control_quiet)
    write_json(output / 'summary.json', summary)
    write_json(output / 'evidence_manifest.json', {p.relative_to(output).as_posix(): dict(bytes=p.stat().st_size, sha256=digest(p))
                                                 for p in sorted(output.rglob('*')) if p.is_file()})
    print(json.dumps({k: summary[k] for k in ('status', 'average_mbps', 'window_s', 'unique_bytes', 'capture_drops',
                                              'network_snapshot_unchanged')}, ensure_ascii=False), flush=True)
    return 0 if verified else 2


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--control-path', choices=('wireguard', 'radio'), default='wireguard')
    raise SystemExit(run(parser.parse_args()))
