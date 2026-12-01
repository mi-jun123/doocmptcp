"""Three 60-second comparisons on 201's active cellular uplink."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import secrets
import subprocess
import tarfile
import time

from control import FILES, HERE, MEDIA_HASH, RUNS, SNAPSHOT, TC03
from common import digest, identifier, read_json, write_json
from manage import (CHECK_CODE, CLOUD, CLOUD_PORT, SCP, board_source, boot, cloud,
                    connect_control_boards, download_cloud_archive, mkdir_sftp,
                    release_owned_path, remote_layout, status_code)

ORIGINAL = 'tc03_split_20261119_150435'
CASES = (('local_tcp', 'peer'), ('forward_tcp', 'client'), ('original_b_guard', 'client'))
PORT = 35943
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
from common import read_json
config = read_json(CONFIG)
folder = Path(OUTPUT)
folder.mkdir(exist_ok=False)
gate = run_path(CC_GATE)['ensure_system']
sender.ensure_system = lambda: gate(set_default=False)
result = sender.run_case(config, 'B', folder / 'B', stop)
raise SystemExit(0 if result['status'] == 'COMPLETE' else 2)
'''
RECEIVE = SIGNALS + '''
import receiver
original = receiver.receive_session
def receive_once(*args, **kwargs):
    result = original(*args, **kwargs)
    stop.set()
    return result
receiver.receive_session = receive_once
receiver.serve('0.0.0.0', PORT, OUTPUT, seconds=100, stop=stop)
'''


def run(run_id, allow_windows):
    output = RUNS / run_id
    output.mkdir(parents=True, exist_ok=False)
    frozen = read_json(RUNS / ORIGINAL / 'prepared.json')
    original = read_json(RUNS / ORIGINAL / 'config.json')
    original.update(run_id=run_id, pair_id=run_id + '_g01', modes=['B'])
    original['auto_shaping']['enabled'] = False
    write_json(output / 'original_b_guard.json', original)
    for name, owner in CASES[:2]:
        flow = '5g' if owner == 'peer' else 'radio'
        config = dict(run_id=run_id + '_' + name, flows=[flow], server_ipv4='49.235.168.27', server_port=PORT,
                      payload_bytes=16384, interfaces={flow: 'wwan0' if owner == 'peer' else 'eth1'},
                      source_path=FILES[owner], congestion_control='rmptcp', transport='tcp', warmup_s=3,
                      window_s=60, n=10, send_buffer_bytes=None, local_test=False)
        write_json(output / (name + '.json'), config)
    files = [TC03 / name for name in ('common.py', 'native.py', 'monitor.py', 'guard.py', 'path_lease.py',
                                     'measurement.py', 'supply.py', 'auto_plan.py', 'capture.py', 'cc_gate.py')]
    files.extend([HERE / name for name in ('worker.py', 'ack_tap.py', 'cellular_lease.py')])
    files.append(HERE.with_name('uplink201_v1') / 'parallel_tcp.py')
    files.extend(output.glob('*.json'))
    hashes = {item.name: digest(item) for item in files}
    write_json(output / 'release_hashes.json', hashes)
    write_json(output / 'frozen_release.json', {'run_id': ORIGINAL, 'manifest': frozen['manifest']})
    layout = remote_layout(run_id)
    layout = {role: dict(paths, release=paths['release'].replace('/tc03_cloud_v1/', '/forwarding_compare_v1/'))
              for role, paths in layout.items()}
    boards = connect_control_boards()
    processes, phases, errors, before, after, stopped = [], {}, {}, {}, {}, {}
    applied_air = False
    lease_folder = layout['peer']['run'] + '/cellular_lease'
    lease = None

    def remote(role, source, sudo=False, timeout=30):
        if role != 'cloud':
            return board_source(boards, role, source, sudo=sudo)
        if sudo:
            source = ('import subprocess; p=subprocess.run(["sudo","-n","python3","-c",'
                      + repr(source) + ']); raise SystemExit(p.returncode)')
        return cloud(source, timeout=timeout)

    def snapshot(role):
        code = SNAPSHOT.replace('RELEASE', repr(layout[role]['release']))
        return json.loads(remote(role, code, sudo=True))

    def case_layout(role, case, use_frozen=False):
        paths = layout[role]
        return dict(release=frozen['layout'][role]['release'] if use_frozen else paths['release'],
                    run=paths['run'] + '/' + case)

    def remote_file(role, path, optional=False):
        code = f'from pathlib import Path; p=Path({path!r}); print(p.read_text() if p.is_file() else "null")'
        value = json.loads(remote(role, code))
        if value is None and not optional:
            raise RuntimeError('Missing remote record ' + path)
        return value

    def await_file(role, path, seconds=12):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            value = remote_file(role, path, optional=True)
            if value is not None:
                return value
            time.sleep(.3)
        raise TimeoutError('Missing readiness record ' + path)

    def state(role, where, name, stop=False):
        return json.loads(remote(role, status_code(where, name, stop=stop), sudo=stop))

    def start(role, where, name, argv, key):
        processes.append((role, where, name))
        return boot(boards, role, where, name, argv, key)

    def finish(role, where, name):
        result = state(role, where, name, stop=True)
        stopped[role + '/' + where['run'].rsplit('/', 1)[-1] + '/' + name] = result
        if result['alive']:
            raise RuntimeError('Owned process still running: ' + name)
        processes.remove((role, where, name))

    def busy(role):
        code = r"""import json, subprocess
p=subprocess.run(['ss','-Hnt','state','established','dst','49.235.168.27'],check=True,capture_output=True,text=True)
print(json.dumps(p.stdout.splitlines()))
"""
        return json.loads(remote(role, code))

    def run_case(name, owner):
        folder = output / name
        folder.mkdir()
        guard = name == 'original_b_guard'
        key = secrets.token_urlsafe(32)
        peer = case_layout('peer', name)
        receiver = case_layout('cloud', name, guard)
        sender = case_layout(owner, name, guard)
        taps = [('peer', peer)]
        if not guard:
            taps.append(('cloud', receiver))
        for role, where in taps:
            argv = ['python3', '-B', layout[role]['release'] + '/ack_tap.py', where['run'] + '/tap']
            if role == 'peer':
                argv.append('--gateway')
            start(role, where, 'tap', argv, key)
            await_file(role, where['run'] + '/tap/ready.json')
        receive_dir = receiver['run'] + '/receive'
        sender_dir = sender['run'] + '/send'
        if guard:
            recv_code = f'OUTPUT={receive_dir!r}\nPORT={PORT!r}\n' + RECEIVE
            recv_argv = ['python3', '-B', '-c', recv_code]
            config = layout['client']['release'] + '/original_b_guard.json'
            cc_gate = layout['client']['release'] + '/cc_gate.py'
            send_code = f'CONFIG={config!r}\nOUTPUT={sender_dir!r}\nCC_GATE={cc_gate!r}\n' + SEND
            send_argv = ['python3', '-B', '-c', send_code]
        else:
            recv_argv = ['python3', '-B', receiver['release'] + '/worker.py', 'receive', '--config',
                         receiver['release'] + '/' + name + '.json', '--output', receive_dir]
            send_argv = ['python3', '-B', sender['release'] + '/worker.py', 'send', '--config',
                         sender['release'] + '/' + name + '.json', '--output', sender_dir]
        start('cloud', receiver, 'receiver', recv_argv, key)
        await_file('cloud', receive_dir + '/listener.json')
        if guard:
            gw = case_layout('peer', name, True)
            gw_argv = ['python3', '-B', gw['release'] + '/tc03.py', 'gateway', '--run-id', run_id,
                       '--output', gw['run'] + '/gateway201', '--seconds', '110']
            start('peer', gw, 'gateway', gw_argv, key)
            await_file('peer', gw['run'] + '/gateway201/gateway.json')
        start(owner, sender, 'sender', send_argv, key)
        print(name + ' started', flush=True)
        until = time.monotonic() + 90
        while state('cloud', receiver, 'receiver')['alive']:
            if time.monotonic() >= until:
                raise TimeoutError(name + ' receiver did not finish')
            time.sleep(2)
        if guard:
            sr = await_file(owner, sender_dir + '/B/receiver_result.json')
            receipt = remote_file('cloud', receive_dir + '/' + identifier(sr['session_id']) + '/result.json')
            assert receipt == sr
            window = receipt['window']
            assert window['window_end_ns'] - window['window_start_ns'] == 60_000_000_000
            phases[name] = window['average_mbps']
        else:
            receipt = remote_file('cloud', receive_dir + '/result.json')
            window = next(iter(receipt['flows'].values()))['window']
            assert window['end_ns'] - window['start_ns'] == 60_000_000_000
            phases[name] = receipt['sum_mbps']
        if receipt['status'] != 'COMPLETE':
            raise RuntimeError(name + ' incomplete')
        write_json(folder / 'receipt.json', receipt)
        deadline = time.monotonic() + 5
        while state(owner, sender, 'sender')['alive'] and time.monotonic() < deadline:
            time.sleep(.25)
        finish(owner, sender, 'sender')
        finish('cloud', receiver, 'receiver')
        if guard:
            finish('peer', gw, 'gateway')
        for role, where in taps:
            finish(role, where, 'tap')
        print(f'{name} complete {phases[name]:.6f} Mbps', flush=True)

    try:
        write_json(output / 'ssh_attempts.json', boards.access_attempts)
        boards.require_air()
        for role, paths in layout.items():
            release = paths['release']
            if role == 'cloud':
                cloud(f'from pathlib import Path; Path({release!r}).mkdir(parents=True,exist_ok=False)')
                argv = [str(SCP), '-P', str(CLOUD_PORT), '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                        *[str(file) for file in files], CLOUD + ':' + release + '/']
                subprocess.run(argv, check=True, capture_output=True, text=True, timeout=60)
            else:
                with boards.clients[role].open_sftp() as sftp:
                    mkdir_sftp(sftp, release.rsplit('/', 1)[0])
                    sftp.mkdir(release)
                    for file in files:
                        sftp.put(str(file), release + '/' + file.name)
                media = f'from pathlib import Path; import hashlib; print(hashlib.sha256(Path({FILES[role]!r}).read_bytes()).hexdigest())'
                if remote(role, media).strip() != MEDIA_HASH:
                    raise RuntimeError('MEDIA_HASH_MISMATCH: ' + role)
            for path, expected in ((release, hashes), (frozen['layout'][role]['release'], frozen['manifest'])):
                checked = json.loads(remote(role, CHECK_CODE.replace('RELEASE', repr(path))))
                if checked['hashes'] != expected:
                    raise RuntimeError('RELEASE_HASH_MISMATCH: ' + path)
            before[role] = snapshot(role)
        listener = "import subprocess; print('true' if subprocess.check_output(['ss','-Hln','sport = :35943']).strip() else 'false')"
        if json.loads(remote('cloud', listener)):
            raise RuntimeError('CLOUD_TEST_PORT_IN_USE')
        abandoned = time.monotonic() + 210
        if active := busy('client') + busy('peer'):
            print('waiting for pre-existing traffic to finish', flush=True)
        while active:
            if time.monotonic() >= abandoned:
                raise RuntimeError('EXISTING_CLOUD_TRAFFIC: ' + repr(active))
            time.sleep(3)
            active = busy('client') + busy('peer')
        for role in layout:
            before[role] = snapshot(role)
        write_json(output / 'before.json', before)

        argv = ['python3', '-B', layout['peer']['release'] + '/cellular_lease.py', lease_folder, run_id]
        if allow_windows:
            argv.append('--allow-windows-route')
        lease = layout['peer']
        write_json(output / 'lease_start.json', boot(boards, 'peer', lease, 'cellular_lease', argv,
                                                    secrets.token_urlsafe(32)))
        write_json(output / 'lease_ready.json', await_file('peer', lease_folder + '/ready.json'))
        run_case(*CASES[0])
        route_check = '''
import json,subprocess
server='49.235.168.27'
r=json.loads(subprocess.check_output(['ip','-j','-4','route','show','exact',server+'/32']))
if not r: print('null')
else:
 route=json.loads(subprocess.check_output(['ip','-j','-4','route','get',server,'from','192.168.2.206','oif','eth1']))[0]
 if route.get('dev')!='eth1' or route.get('gateway')!='192.168.2.201':raise RuntimeError('206_EXISTING_EXACT_ROUTE_MISMATCH')
 print(json.dumps(r))
'''
        air_route = json.loads(remote('client', route_check))
        if air_route is None:
            air = layout['client']
            argv = ['python3', air['release'] + '/path_lease.py', 'acquire', '--output', air['run'] + '/path_lease',
                    '--role', 'air', '--run-id', run_id, '--seconds', '270', '--radio-only']
            applied_air = True
            air_route = json.loads(remote('client', 'import subprocess;subprocess.run(' + repr(argv) + ',check=True)', sudo=True))
        write_json(output / '206_route.json', air_route)
        for case in CASES[1:]:
            run_case(*case)
    except BaseException as error:
        errors['run'] = str(error) or type(error).__name__
    finally:
        for role, where, name in reversed(processes[:]):
            try:
                finish(role, where, name)
            except Exception as error:
                errors[role + '/' + name] = str(error)
        if lease is not None:
            try:
                remote('peer', f'from pathlib import Path; p=Path({lease_folder!r}); (p/"release").touch() if p.is_dir() else None', sudo=True)
                recovered = await_file('peer', lease_folder + '/cleanup.json')
                write_json(output / 'lease_cleanup.json', recovered)
                if not recovered['restored']:
                    errors['cellular_lease'] = recovered['errors']
            except Exception as error:
                errors['cellular_lease'] = str(error)
        if applied_air:
            try:
                record = release_owned_path(boards, 'client', layout['client'], run_id, flight=True)
                write_json(output / '206_cleanup.json', record)
                if record['errors']:
                    errors['206_cleanup'] = record['errors']
            except Exception as error:
                errors['206_cleanup'] = str(error)
        keys = ('addresses', 'routes', 'default4', 'endpoints', 'cc', 'nat', 'filter')
        for role, old in before.items():
            try:
                after[role] = snapshot(role)
                new = after[role]
                if old['boot_id'] != new['boot_id'] or any(old['commands'][key] != new['commands'][key] for key in keys):
                    errors['network_' + role] = 'Network snapshot differs'
            except Exception as error:
                errors['network_' + role] = str(error)
        write_json(output / 'after.json', after)
        write_json(output / 'stopped.json', stopped)
        write_json(output / 'run_summary.json', dict(mbps=phases, errors=errors))
        print(json.dumps(dict(mbps=phases, errors=errors)), flush=True)

    if phases:
        with ThreadPoolExecutor(max_workers=3) as pool:
            transfers = {role: pool.submit(collect, remote, boards, role, paths['run'], output, list(phases))
                         for role, paths in layout.items()}
            for role, future in transfers.items():
                try:
                    write_json(output / ('archive_' + role + '.json'), future.result())
                except Exception as error:
                    errors['collection_' + role] = str(error)
    boards.close()
    write_json(output / 'errors.json', errors)
    print(json.dumps(dict(mbps=phases, errors=errors)), flush=True)
    return 2 if errors else 0


def collect(remote, boards, role, folder, output, names):
    archive = folder + '/evidence.tar.gz'
    source = f'ROOT={folder!r}\nARCHIVE={archive!r}\nNAMES={names!r}\n' + '''
import hashlib,json,os,tarfile
from pathlib import Path
root=Path(ROOT)
archive=Path(ARCHIVE)
with tarfile.open(archive,'x:gz',compresslevel=1) as bundle:
    for name in NAMES:
        directory=root/name
        if directory.is_dir(): bundle.add(directory,arcname=name)
os.chmod(archive,0o644)
h=hashlib.sha256()
with archive.open('rb') as stream:
    for block in iter(lambda:stream.read(1048576),b''):h.update(block)
print(json.dumps(dict(bytes=archive.stat().st_size,sha256=h.hexdigest())))
'''
    # The board SSH function has a short command timeout. Use a bounded detached pack
    # process and a receipt so large raw captures cannot wedge cleanup or collection.
    stamp = folder + '/pack_receipt.json'
    code = ('import subprocess\nwith open(' + repr(stamp) + ',"x") as log:\n'
            ' subprocess.Popen(["python3","-c",' + repr(source) + '],stdin=subprocess.DEVNULL,'
            'stdout=log,stderr=log,start_new_session=True)')
    remote(role, code, sudo=True)
    until = time.monotonic() + 120
    while True:
        result = remote(role, f'from pathlib import Path;print(Path({stamp!r}).read_text())').strip()
        if result:
            metadata = json.loads(result)
            break
        if time.monotonic() >= until:
            raise TimeoutError('Remote archive was not published')
        time.sleep(2)
    target = output / (role + '.tar.gz')
    if role == 'cloud':
        download_cloud_archive(archive, target)
    else:
        with boards.clients[role].open_sftp() as sftp:
            sftp.get_channel().settimeout(40)
            sftp.get(archive, str(target))
    if target.stat().st_size != metadata['bytes'] or digest(target) != metadata['sha256']:
        raise RuntimeError('Archive hash mismatch: ' + role)
    dest = output / role
    dest.mkdir()
    with tarfile.open(target, 'r:gz') as bundle:
        bundle.extractall(dest, filter='data')
    return metadata


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True, type=identifier)
    parser.add_argument('--allow-windows-route', action='store_true')
    args = parser.parse_args()
    raise SystemExit(run(args.run_id, args.allow_windows_route))
