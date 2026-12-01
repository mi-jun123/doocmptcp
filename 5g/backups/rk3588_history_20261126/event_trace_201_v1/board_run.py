"""Explicit future manual launcher for the unchanged V2 core. Deployment does not call it."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time

BASE = Path(__file__).resolve().parent
PROJECT = Path('/home/firefly/5g-ddqn-lab')


def write_new(path, value):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def clock_identity():
    return dict(wall_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                monotonic_s=time.monotonic(), monotonic_ns=time.monotonic_ns(),
                boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip())


def network_snapshot(config):
    results = {}
    commands = {
        'addresses': ['ip', '-j', '-4', 'addr'],
        'routes': ['ip', '-j', '-4', 'route', 'show', 'table', 'main'],
        'marked_routes': ['ip', '-j', 'route', 'show', 'proto', '186', 'metric', '35880'],
        'vip_route': ['ip', '-j', '-4', 'route', 'get', config['channels'][0]['remote'][0]],
        'radio_route': ['ip', '-j', '-4', 'route', 'get', config['channels'][1]['remote'][0]],
    }
    for name, command in commands.items():
        result = subprocess.run(command, capture_output=True, text=True, timeout=5)
        results[name] = dict(exit=result.returncode, stdout=result.stdout, stderr=result.stderr)
    return results


def check_idle(config):
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit() or int(proc.name) == os.getpid():
            continue
        try:
            args = (proc / 'cmdline').read_bytes().split(b'\0')
        except OSError:
            continue
        if any(arg.endswith(b'/endpoint.py') for arg in args):
            raise RuntimeError('Another V2 endpoint is running; do not share its experiment port')
    state = network_snapshot(config)
    for key, value in state.items():
        if value['exit']:
            raise RuntimeError('Read-only preflight failed: ' + key)
    if json.loads(state['marked_routes']['stdout']):
        raise RuntimeError('Old marked route experiment is still present')
    for name, expected in (('vip_route', 'wg0'), ('radio_route', 'eth1')):
        if json.loads(state[name]['stdout'])[0].get('dev') != expected:
            raise RuntimeError('Wrong independent channel route: ' + name)
    return state


def start(case, role, run_id, fault_at_s=None, duration_s=None):
    if os.name != 'posix' or os.geteuid() != 0:
        raise PermissionError('Use sudo -n python3 board_run.py start on the intended Linux board')
    index = json.loads((BASE / 'plans/index.json').read_text())
    if case not in {entry['case'] for entry in index['cases']}:
        raise ValueError('Unknown prepared case')
    config = json.loads((BASE / 'plans' / case / (role + '.json')).read_text())
    # Configuration-only short main-failure variant; the endpoint stays byte-identical.
    if duration_s is not None:
        config['duration_s'] = duration_s
        if role == 'peer':
            config['idle_windows'] = [[0, duration_s]]
    if fault_at_s is not None:
        for fault in config['faults']:
            fault['at_s'] = fault_at_s
    for fault in config['faults']:
        if fault['at_s'] + fault['duration_s'] >= config['duration_s']:
            raise ValueError('The fault must end before the business window ends')
    config['session'] = hashlib.sha256((config['trace_session_seed'] + ':' + run_id + ':' + case).encode()).hexdigest()[:32]
    config['trace_run_id'] = run_id
    reference = json.loads((BASE / 'original_v2/reference.json').read_text())
    for name, expected in reference['source_sha256'].items():
        if hashlib.sha256((BASE / 'original_v2' / name).read_bytes()).hexdigest() != expected:
            raise RuntimeError('Unchanged core hash mismatch: ' + name)
    before = check_idle(config)
    folder = PROJECT / 'runs' / run_id / case / role
    folder.mkdir(parents=True, exist_ok=False)
    write_new(folder / 'config.json', config)
    write_new(folder / 'clock_identity.json', clock_identity())
    write_new(folder / 'before.json', before)
    bound = config['warmup_s'] + config['startup_grace_s'] + config['duration_s'] + config['drain_s'] + 5
    command = ['timeout', '--signal=TERM', '--kill-after=2', str(bound), 'python3', '-B',
               str(BASE / 'original_v2/endpoint.py'), '--config', str(folder / 'config.json'), '--output', str(folder)]
    child = None
    outcome = dict(status='NOT_STARTED', board_role=role, output=str(folder))
    try:
        with (folder / 'endpoint.log').open('xb') as log:
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                                     stderr=subprocess.STDOUT, start_new_session=True)
            write_new(folder / 'launch.json', dict(pid=child.pid, argv=command, clock=clock_identity(),
                                                   package=str(BASE), reference=reference))
            outcome['status'] = 'PROCESS_FINISHED'
            outcome['exit'] = child.wait(timeout=bound + 5)
    except BaseException as exc:
        outcome.update(status='INTERRUPTED_OR_ERROR', error=repr(exc))
        raise
    finally:
        if child is not None and child.poll() is None:
            try:
                os.killpg(child.pid, signal.SIGTERM)
                child.wait(timeout=3)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                if child.poll() is None:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait(timeout=3)
        outcome['final_clock'] = clock_identity()
        try:
            outcome['after'] = network_snapshot(config)
        except Exception as exc:
            outcome['after_error'] = repr(exc)
        write_new(folder / 'launcher_final.json', outcome)
    print(json.dumps(outcome, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    begin = sub.add_parser('start', help='EXPLICITLY starts a future experiment; deployment never invokes this')
    begin.add_argument('--case', required=True)
    begin.add_argument('--role', choices=('client', 'peer'), required=True)
    begin.add_argument('--run-id', required=True)
    begin.add_argument('--fault-at-s', type=float)
    begin.add_argument('--duration-s', type=float)
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,70}', args.run_id):
        parser.error('Invalid run-id')
    if args.fault_at_s is not None and not 0.1 <= args.fault_at_s <= 8:
        parser.error('fault-at-s must be 0.1..8')
    if args.duration_s is not None and not 9 <= args.duration_s <= 18:
        parser.error('duration-s must be 9..18')
    start(args.case, args.role, args.run_id, args.fault_at_s, args.duration_s)
