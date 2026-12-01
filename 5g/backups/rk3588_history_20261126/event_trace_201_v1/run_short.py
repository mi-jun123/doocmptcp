"""One bounded node-trace run using a deployed, unchanged V2 core."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE.parent / 'ack_switch_v2'))
from remote201 import Boards, HOSTS, REMOTE, ROOT, check_snapshot, save, stamp

RELEASE = REMOTE + '/event_trace_201_v1/releases/trace_deploy_20261024_02'
DEFAULT_CASE = 'main_break_main_5g_p20_r1'


def remote_json(boards, role, path):
    with boards.clients[role].open_sftp() as sftp:
        with sftp.open(path, 'rb') as stream:
            return json.loads(stream.read().decode('utf-8'))


def stop_own(boards, role, folder):
    try:
        launch = remote_json(boards, role, folder + '/launch.json')
    except (OSError, ValueError) as exc:
        return dict(action='no_launch_record', error=str(exc))
    pid = int(launch['pid'])
    marker = folder + '/config.json'
    source = """import pathlib,os,signal,json
pid=PID
try:
 args=(pathlib.Path('/proc')/str(pid)/'cmdline').read_bytes().split(b'\\0')
 if MARKER.encode() not in args:print(json.dumps({'action':'already_exited_or_not_our_job','pid':pid}))
 else:
  os.killpg(pid,signal.SIGTERM)
  print(json.dumps({'action':'terminated_own_group','pid':pid}))
except (FileNotFoundError,ProcessLookupError):print(json.dumps({'action':'already_exited','pid':pid}))
""".replace('PID', str(pid)).replace('MARKER', repr(marker))
    return boards.execute(role, 'sudo -n python3 -c ' + shlex.quote(source), check=False)


def run(run_id, case=DEFAULT_CASE, release=RELEASE, fault_at_s=None, duration_s=None):
    output = ROOT / 'experiments/new_runs/rk3588' / run_id
    output.mkdir(parents=True, exist_ok=False)
    password = os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('Board SSH password: ')
    boards = None
    before, launch_results, recovery, collection = {}, {}, {}, []
    reference = json.loads((BASE/'original_v2/reference.json').read_text(encoding='utf-8'))
    folders = {role: REMOTE + '/runs/' + run_id + '/' + case + '/' + role for role in HOSTS}
    main = 'radio' if '_main_radio_' in case else '5g'
    save(output / 'run_plan.json', dict(at=stamp(), run_id=run_id, case=case, release=release,
                                       scenario='MAIN_BREAK' if case.startswith('main_break_') else 'AUX_BREAK',
                                       main=main, auxiliary='5g' if main=='radio' else 'radio',
                                       period_ms=10 if '_p10_' in case else 20, fault_s=5,
                                       fault_at_s=8 if fault_at_s is None else fault_at_s,
                                       business_window_s=18 if duration_s is None else duration_s,
                                       model=None, performance_verdict=None))
    sources = ('run_short.py', 'extract_events.py')
    for name in sources:
        target = output / 'analysis_source' / name
        target.parent.mkdir(exist_ok=True)
        target.write_bytes((BASE/name).read_bytes())
    try:
        boards = Boards(password)
        for role in HOSTS:
            before[role] = boards.snapshot(role)
            save(output / (role + '_before.json'), before[role])
            check_snapshot(before[role])
            reference = remote_json(boards, role, release + '/original_v2/reference.json')
            hashes = {}
            with boards.clients[role].open_sftp() as sftp:
                for name, expected in reference['source_sha256'].items():
                    with sftp.open(release + '/original_v2/' + name, 'rb') as stream:
                        hashes[name] = hashlib.sha256(stream.read()).hexdigest()
                    if hashes[name] != expected:
                        raise RuntimeError('Deployed core mismatch: ' + role + '/' + name)
            save(output / (role + '_source_hashes.json'), hashes)
        print(stamp() + ' preflight: both independent routes, no existing endpoints, unchanged core verified', flush=True)
        jobs = {}
        seen = set()
        role_changed = False
        with ThreadPoolExecutor(max_workers=2) as pool:
            for role in ('peer', 'client'):
                argv = ['sudo', '-n', 'python3', '-B', release + '/board_run.py', 'start',
                        '--case', case, '--role', role, '--run-id', run_id]
                if fault_at_s is not None:
                    argv += ['--fault-at-s', str(fault_at_s)]
                if duration_s is not None:
                    argv += ['--duration-s', str(duration_s)]
                jobs[role] = pool.submit(boards.execute, role, shlex.join(argv), False, 60)
                print(stamp() + ' launched ' + role, flush=True)
            started = time.monotonic()
            while not all(f.done() for f in jobs.values()) and time.monotonic() - started < 47:
                for role in HOSTS:
                    try:
                        with boards.clients[role].open_sftp() as sftp:
                            sftp.get_channel().settimeout(5)
                            with sftp.open(folders[role] + '/events.jsonl', 'rb') as stream:
                                text = stream.read().decode('utf-8')
                        rows = []
                        for line in text.splitlines():
                            try:
                                rows.append(json.loads(line))
                            except ValueError:
                                pass
                        for row in rows:
                            if row['kind'] in ('business_begin', 'fault_start', 'fault_end', 'switch', 'preflight_failed', 'stop', 'interface_disappeared', 'socket_rebound'):
                                key = (role, row['kind'], row['t'])
                                if key not in seen:
                                    seen.add(key)
                                    print(stamp() + ' ' + role + ' ' + json.dumps(row, ensure_ascii=False), flush=True)
                        if role == 'client':
                            fault_t = min((r['t'] for r in rows if r['kind']=='fault_start'), default=float('inf'))
                            role_changed = any(r['kind']=='switch' and r['t'] < fault_t for r in rows)
                    except Exception:
                        pass  # Final collection retains explicit errors for unavailable records.
                if role_changed:
                    print(stamp() + ' role changed before planned fault; stopping this run', flush=True)
                    for role in HOSTS:
                        try:
                            save(output / (role + '_role_change_stop.json'), stop_own(boards, role, folders[role]))
                        except Exception as exc:
                            save(output / (role + '_role_change_stop_error.json'), dict(error=repr(exc)))
                    break
                time.sleep(1)
            for role, future in jobs.items():
                try:
                    launch_results[role] = future.result(timeout=10)
                except Exception as exc:
                    launch_results[role] = dict(error=repr(exc))
            save(output / 'launch_results.json', launch_results)
    except Exception as exc:
        save(output / 'error.json', dict(at=stamp(), error=repr(exc)))
    finally:
        if boards:
            for role in HOSTS:
                try:
                    transport = boards.clients[role].get_transport()
                    if not transport or not transport.is_active():
                        boards.clients[role].close()
                        boards.clients[role] = Boards.connect(HOSTS[role], password)
                    recovery[role] = dict(cleanup=stop_own(boards, role, folders[role]))
                except Exception as exc:
                    recovery[role] = dict(error=repr(exc))
                local = output / 'raw' / role
                local.mkdir(parents=True, exist_ok=True)
                try:
                    with boards.clients[role].open_sftp() as sftp:
                        for name in ('config.json', 'clock_identity.json', 'before.json', 'launch.json',
                                     'events.jsonl', 'endpoint.log', 'endpoint_summary.json', 'launcher_final.json'):
                            try:
                                sftp.get(folders[role] + '/' + name, str(local/name))
                            except OSError as exc:
                                collection.append(dict(role=role, file=name, error=repr(exc)))
                except Exception as exc:
                    collection.append(dict(role=role, error=repr(exc)))
                try:
                    after = boards.snapshot(role)
                    save(output / (role + '_after.json'), after)
                    old = before.get(role)
                    recovery.setdefault(role, {}).update(
                        routes_unchanged=bool(old and json.loads(old['commands']['routes']['stdout']) == json.loads(after['commands']['routes']['stdout'])),
                        eth0_unchanged=bool(old and [a for a in json.loads(old['commands']['addresses']['stdout']) if a['ifname']=='eth0'] == [a for a in json.loads(after['commands']['addresses']['stdout']) if a['ifname']=='eth0']),
                        no_experiment_endpoint_processes=not after['processes'])
                    try:
                        check_snapshot(after)
                        recovery[role]['independent_routes_verified'] = True
                    except Exception as exc:
                        recovery[role]['independent_routes_verified'] = False
                        recovery[role]['route_verification_error'] = repr(exc)
                except Exception as exc:
                    recovery.setdefault(role, {})['state_error'] = repr(exc)
                # Hash verification is independent of interface/route availability.
                try:
                    with boards.clients[role].open_sftp() as sftp:
                        sftp.get_channel().settimeout(10)
                        final_hashes = {}
                        for name, expected in reference['source_sha256'].items():
                            with sftp.open(release + '/original_v2/' + name, 'rb') as stream:
                                final_hashes[name] = hashlib.sha256(stream.read()).hexdigest()
                        recovery[role]['core_unchanged'] = final_hashes == reference['source_sha256']
                        save(output / (role + '_source_hashes_after.json'), final_hashes)
                except Exception as exc:
                    recovery.setdefault(role, {})['hash_verification_error'] = repr(exc)
            save(output / 'orchestration.json', boards.events)
            boards.close()
        password = None
        save(output / 'collection.json', dict(at=stamp(), missing=collection))
        save(output / 'final_state.json', dict(at=stamp(), roles=recovery))
        print(stamp() + ' collection and final-state records saved: ' + str(output), flush=True)
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--case', choices=(DEFAULT_CASE,), default=DEFAULT_CASE)
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,70}', args.run_id):
        parser.error('Invalid run-id')
    run(args.run_id,args.case)
