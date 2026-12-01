"""Run only TC03 B using the frozen sender and the existing Windows uplink."""

import argparse
import json
import os
import secrets
import sys
import time

from control import (HERE, RUNS, TC03, gateway_inspect, gateway_remote,
                     probe_windows_forwarding, require_ready)
from common import digest, identifier, read_json, write_json
from manage import (CHECK_CODE, JumpBoards, board_source, boot, cloud, collect_available,
                    mkdir_sftp, node_state, release_owned_path, remote_layout)
from report import analyze, replay_frames


ORIGINAL = 'tc03_split_20261119_150435'
MEDIA_SHA256 = 'd91989c4a9af810f667df0029fa2035fda8e1a1427754c5d9d51bf8824ba6fb7'
PORT = 35943
TTL = '240'

SIGNALS = '''
import signal, threading
stop = threading.Event()
for sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, lambda *_: stop.set())
'''
SEND = SIGNALS + '''
from pathlib import Path
from runpy import run_path
import sender
from common import read_json, write_json
config = read_json(CONFIG)
folder = Path(OUTPUT)
folder.mkdir(exist_ok=False)
write_json(folder / 'config.json', config)
gate = run_path(CC_GATE)['ensure_system']
sender.ensure_system = lambda: gate(set_default=False)
result = sender.run_case(config, 'B', folder / 'B', stop)
write_json(folder / 'pair_result.json', dict(results=[result], cancelled=stop.is_set(), paused=False))
raise SystemExit(0 if result['status'] == 'COMPLETE' else 2)
'''
RECEIVE = SIGNALS + '''
import time
from pathlib import Path
import receiver

original = receiver.receive_session
def receive_once(*args, **kwargs):
    deadline = time.monotonic() + 6
    while not Path(RELEASE_MARKER).is_file() and not stop.is_set() and time.monotonic() < deadline:
        stop.wait(.05)
    if not Path(RELEASE_MARKER).is_file() or stop.is_set():
        raise RuntimeError('CONTROL_RELEASE_NOT_CONFIRMED')
    result = original(*args, **kwargs)
    stop.set()
    return result

receiver.receive_session = receive_once
receiver.serve('0.0.0.0', PORT, OUTPUT, seconds=125, stop=stop)
'''
SNAPSHOT = '''
from common import command
import json
checks = {
    'addresses': ['ip', '-j', '-4', 'addr'],
    'routes': ['ip', '-j', '-4', 'route', 'show', 'table', 'main'],
    'endpoints': ['ip', 'mptcp', 'endpoint', 'show'],
    'cc': ['sysctl', '-n', 'net.ipv4.tcp_congestion_control'],
    'nat': ['iptables', '-t', 'nat', '-S'],
    'filter': ['iptables', '-S'],
}
print(json.dumps({name: command(argv) for name, argv in checks.items()}))
'''


def run(run_id, radio):
    local = RUNS / run_id
    local.mkdir(parents=True, exist_ok=False)
    config = read_json(RUNS / ORIGINAL / 'config.json')
    config.update(run_id=run_id, pair_id=run_id + '_g01', modes=['B'])
    config['auto_shaping']['enabled'] = False
    write_json(local / 'config.json', config)
    original = read_json(RUNS / ORIGINAL / 'prepared.json')
    layout = remote_layout(run_id)
    for role, item in layout.items():
        item['release'] = original['layout'][role]['release']

    def connect():
        return JumpBoards(os.environ['RK3588_SSH_PASSWORD'], entry='201', only='radio' if radio else '5g')

    def remote(role, code, sudo=False):
        if role != 'cloud':
            return board_source(boards, role, code, sudo=sudo)
        if sudo:
            code = ('import subprocess; p=subprocess.run(["sudo","-n","python3","-c",'
                    + repr(code) + ']); raise SystemExit(p.returncode)')
        return cloud(code)

    def snapshot(role):
        source = 'import sys;sys.path.insert(0,' + repr(layout[role]['release']) + ')\n' + SNAPSHOT
        result = json.loads(remote(role, source, sudo=True))
        if any(check['exit'] != 0 for check in result.values()):
            raise RuntimeError('NETWORK_SNAPSHOT_FAILED: ' + role)
        return result

    def wait_until(wait_code, deadline_s, role='cloud'):
        deadline = time.monotonic() + deadline_s
        while not json.loads(remote(role, wait_code)):
            if time.monotonic() >= deadline:
                raise TimeoutError(role + ' did not reach the expected state')
            time.sleep(.5)

    def upload(role, sources):
        with boards.clients[role].open_sftp() as sftp:
            mkdir_sftp(sftp, layout[role]['run'])
            for source, name in sources:
                destination = layout[role]['run'] + '/' + name
                with sftp.open(destination, 'wx') as stream:
                    stream.write(source.read_bytes())
                code = f'import hashlib;from pathlib import Path;print(hashlib.sha256(Path({destination!r}).read_bytes()).hexdigest())'
                if digest(source) != remote(role, code).strip():
                    raise RuntimeError('UPLOAD_HASH_MISMATCH: ' + name)

    def spawn(role, name, argv, key):
        attempted.append(role)
        write_json(local / ('started_' + role + '.json'), boot(boards, role, layout[role], name, argv, key))

    boards = connect()
    before, after, states, leases, errors = {}, {}, {}, {}, {}
    attempted = []
    quiet = False
    try:
        write_json(local / 'ssh_attempts.json', boards.access_attempts)
        boards.require_air()
        write_json(local / 'gateway_before.json', info := gateway_inspect(boards))
        require_ready(info)
        for role, item in layout.items():
            actual = json.loads(remote(role, CHECK_CODE.replace('RELEASE', repr(item['release']))))
            if actual['hashes'] != original['manifest']:
                raise RuntimeError('ORIGINAL_RELEASE_HASH_MISMATCH: ' + role)
            before[role] = snapshot(role)
        write_json(local / 'frozen_release.json', dict(original=ORIGINAL, manifest=original['manifest']))
        write_json(local / 'before.json', before)
        pending_port = f'import subprocess;print("true" if subprocess.check_output(["ss","-H","-ltn","sport = :{PORT}"]).strip() else "false")'
        if json.loads(remote('cloud', pending_port)):
            raise RuntimeError('CLOUD_TEST_PORT_IN_USE')
        media = config['source']['path']
        media_hash = f'from pathlib import Path;import hashlib;print(hashlib.sha256(Path({media!r}).read_bytes()).hexdigest())'
        if remote('client', media_hash).strip() != MEDIA_SHA256:
            raise RuntimeError('ORIGINAL_MEDIA_HASH_MISMATCH')

        upload('peer', [(HERE / 'gateway_lease.py', 'windows_gateway.py')])
        lease_files = [(TC03 / name, name) for name in ('path_lease.py', 'common.py', 'measurement.py')]
        upload('client', lease_files + [(TC03 / 'cc_gate.py', 'scoped_cc_gate.py'),
                                        (local / 'config.json', 'config.json')])
        leases['peer'] = None
        leases['peer'] = gateway_remote(boards, layout['peer'], run_id, 'acquire')
        write_json(local / 'windows_forwarding_probe.json', probe_windows_forwarding(boards))
        air = layout['client']['run']
        lease_argv = ['python3', air + '/path_lease.py', 'acquire', '--output', air + '/path_lease',
                      '--role', 'air', '--run-id', run_id, '--seconds', TTL, '--radio-only']
        leases['client'] = None
        leases['client'] = json.loads(remote('client', 'import subprocess; subprocess.run(' + repr(lease_argv)
                                            + ', check=True)', sudo=True))
        write_json(local / 'leases.json', leases)

        key = secrets.token_urlsafe(32)
        peer = layout['peer']
        cloud_run = layout['cloud']['run']
        receiver_output = cloud_run + '/receiver_cloud'
        marker = cloud_run + '/control/radio_released.json'
        peer_output = peer['run'] + '/gateway201'
        spawn('peer', 'gateway', ['python3', '-B', peer['release'] + '/tc03.py', 'gateway',
                                  '--run-id', run_id, '--output', peer_output, '--seconds', '130'], key)
        wait_until(f'from pathlib import Path; print("true" if Path({(peer_output + "/gateway.json")!r}).is_file() else "false")',
                   10, 'peer')
        recv_code = f'OUTPUT={receiver_output!r}\nPORT={PORT!r}\nRELEASE_MARKER={marker!r}\n' + RECEIVE
        spawn('cloud', 'receiver', ['python3', '-B', '-c', recv_code], key)
        wait_until(pending_port, 10)
        send_code = (f'CONFIG={air + "/config.json"!r}\nOUTPUT={air + "/sender206"!r}\n'
                     f'CC_GATE={air + "/scoped_cc_gate.py"!r}\n' + SEND)
        spawn('client', 'sender', ['python3', '-B', '-c', send_code], key)
        if radio:
            boards.clients.pop('client').close()
            quiet = True
        release = f'''
import json,time
from pathlib import Path
with Path({marker!r}).open("x") as stream:
    receipt = dict(monotonic_ns=time.monotonic_ns(), radio_ssh_closed={quiet!r})
    json.dump(receipt, stream)
print(json.dumps(receipt))
'''
        write_json(local / 'radio_release.json', json.loads(remote('cloud', release, sudo=True)))
        print('B started: original sender, Guard, 201 eth0 to Windows, 60 s effective window', flush=True)
        deadline = time.monotonic() + 108
        while node_state(boards, 'cloud', layout['cloud'])['alive']:
            if time.monotonic() >= deadline:
                raise TimeoutError('Cloud receiver did not finish')
            time.sleep(2)
    except BaseException as error:
        errors['run'] = str(error)
    finally:
        for role in ('cloud', 'peer', 'client'):
            if role not in attempted:
                continue
            try:
                if role == 'client' and quiet:
                    if states.get('cloud', {}).get('alive') is not False:
                        raise RuntimeError('Cloud exit is unconfirmed')
                    boards.close()
                    boards = connect()
                    boards.require_air()
                if role == 'client':
                    # Receiver EOF and sender publication can finish a few ms apart.
                    for _ in range(12):
                        if not node_state(boards, role, layout[role])['alive']:
                            break
                        time.sleep(.25)
                states[role] = node_state(boards, role, layout[role], stop=True)
                if states[role]['alive']:
                    raise RuntimeError('Owned process is still running')
            except Exception as error:
                errors['stop_' + role] = str(error)

        cleanup = {}
        for role in leases:
            try:
                if role == 'peer':
                    cleanup[role] = gateway_remote(boards, layout[role], run_id, 'release')
                    restored = cleanup[role]['restored']
                else:
                    path_layout = dict(layout[role], release=layout[role]['run'])
                    cleanup[role] = release_owned_path(boards, role, path_layout, run_id, flight=True)
                    restored = not cleanup[role]['errors']
                if not restored:
                    errors['cleanup_' + role] = 'Lease cleanup unconfirmed'
            except Exception as error:
                errors['cleanup_' + role] = str(error)
        for role in before:
            try:
                after[role] = snapshot(role)
                if after[role] != before[role]:
                    errors['network_' + role] = 'Network snapshot differs'
            except Exception as error:
                errors['network_' + role] = str(error)
        write_json(local / 'after.json', after)
        write_json(local / 'recovery.json', dict(states=states, leases=cleanup, errors=errors))
        try:
            if attempted:
                collect_available(boards, layout, local, states, errors, split=True, flight=True)
        finally:
            boards.close()

    if not errors:
        try:
            validate(local, config, radio)
        except Exception as error:
            errors['validation'] = str(error) or type(error).__name__
    write_json(local / 'errors.json', errors)
    if errors:
        print(json.dumps(errors, ensure_ascii=False), flush=True)
    return 2 if errors else 0


def validate(local, config, radio):
    folder = local / 'sender206' / 'B'
    sender = read_json(folder / 'sender_result.json')
    receiver = read_json(folder / 'receiver_result.json')
    session = local / 'receiver_cloud' / identifier(receiver['session_id'])
    proof = read_json(local / 'gateway201' / 'result.json')
    marker = read_json(local / 'radio_release.json')
    replay = replay_frames(receiver, session / 'frames.jsonl')
    window = receiver['window']
    assert sender['status'] == receiver['status'] == 'COMPLETE' and replay['verified']
    assert receiver == read_json(session / 'result.json')
    assert window['window_end_ns'] - window['window_start_ns'] == 60_000_000_000
    assert radio == marker['radio_ssh_closed'] and marker['monotonic_ns'] < window['window_start_ns']
    assert read_json(folder / 'socket_cc_connected.json')['after'] == 'rmptcp_guard'
    assert sender['path_and_counter_evidence']['path_evidence']['verified']
    assert proof['actual_uplink'] == 'eth0'
    assert read_json(session / 'session.json')['hello']['source_sha256'] == MEDIA_SHA256
    forwarding = proof['forwarding_proof']
    matched = forwarding['sessions'][receiver['session_id']]['matched_tcp_payload_bytes']
    assert matched > 0
    analyze(local / 'sender206', local / 'analysis', local / 'gateway201', local / 'receiver_cloud')
    result = dict(mode='B', runtime_original=ORIGINAL, uplink='Windows via 201 eth0',
                  mbps=replay['unique_bytes'] * 8 / 60_000_000, window_s=60,
                  cloud_unique_bytes=replay['unique_bytes'], session_id=receiver['session_id'],
                  gateway_matched_tcp_payload_bytes=matched, gateway_capture_drops=forwarding['capture_drops'],
                  original_a_based_shaping=False, cloud_replay=replay, radio_control=radio)
    write_json(local / 'verification.json', result)
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True, type=identifier)
    parser.add_argument('--radio-control-authorized', action='store_true')
    args = parser.parse_args()
    raise SystemExit(run(args.run_id, args.radio_control_authorized))
