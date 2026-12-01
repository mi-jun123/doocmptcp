"""PC-side TC03 round journal for independently interruptible flight attempts."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

from common import digest, identifier, read_json, validate_config, write_json
from manage import HERE, ROOT, batch_local_run, runtime_files
from sender_devices import sender_folder

sys.path.insert(0, str(HERE.parent))
from csv_records.store import atomic_text, writer_lock

RUNS = ROOT / 'experiments/new_runs/rk3588'
MODES = ('A', 'B', 'C')
DEFAULT_CONFIG = HERE/'profiles/05_flight.json'
BATCH_MARKER = 'batch_flight_group.json'


def create_group(group, config_path=DEFAULT_CONFIG, *, gateway_uplink=None, sender_device=None):
    config = read_json(config_path)
    config.update(run_id=group.name, pair_id=group.name + '_g01')
    if gateway_uplink is not None:
        config['gateway_uplink'] = gateway_uplink
    if sender_device is not None:
        config['sender_device'] = sender_device
    validate_config(config)
    if config['warmup_s'] != 10 or config['window_s'] != 60:
        raise ValueError('A new flight round requires 10 s of warmup followed by 60 s of measurement')
    shaping = config.get('auto_shaping', {})
    if (config.get('profile') != 'split' or config.get('shaping_backend') != 'cloud_ingress'
            or not shaping.get('enabled') or not shaping.get('c_5g_unlimited')
            or config.get('modes') != list(MODES)):
        raise ValueError('A resumable flight round requires the split ABC cloud profile with B-only shaping')
    # Publish the group only after the config and runtime bundle are complete.
    staging = group.with_name('.' + group.name + '.' + uuid.uuid4().hex + '.preparing')
    staging.mkdir()
    try:
        payload = staging / 'payload'
        payload.mkdir()
        (staging / 'attempts').mkdir()
        write_json(staging / 'config.json', config)
        for path in runtime_files(HERE):
            shutil.copyfile(path, payload / path.name)
        manifest = {path.name: digest(path) for path in runtime_files(payload)}
        manifest['config.json'] = digest(staging / 'config.json')
        write_json(staging / 'manifest.json', manifest)
        write_json(staging / 'flight_group.json', {'run_id': group.name, 'version': 1})
        staging.rename(group)
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def accepted_modes(group):
    accepted = {}
    for mode in MODES:
        path = group / ('completed_' + mode + '.json')
        if not path.exists():
            break
        accepted[mode] = read_json(path)
    return accepted


def open_attempt(group):
    pending = [p for p in (group/'attempts').iterdir() if p.is_dir() and not (p/'settled.json').exists()]
    if len(pending) > 1:
        raise RuntimeError('Multiple unclosed attempts; inspect the round journal')
    return pending[0] if pending else None


def physical_run(attempt):
    group = attempt.parent.parent
    marker = group/BATCH_MARKER
    legacy = RUNS/attempt.name
    if marker.is_file():
        nested = batch_local_run(group, attempt.name)
        if nested.is_dir() or read_json(marker)['version'] >= 3:
            return nested
    return legacy


def invoke(action, attempt, *options):
    filename = attempt / (action+'_'+str(time.time_ns())+'.log')
    argv = [sys.executable, '-X', 'utf8', '-B', '-u', str(HERE/'manage.py'),
            action, '--run-id', attempt.name, *options]
    if physical_run(attempt) != RUNS/attempt.name:
        argv.extend(['--batch-group', attempt.parent.parent.name])
    print(f'{action} {attempt.name}', flush=True)
    with filename.open('x', encoding='utf-8') as log:
        launch = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  encoding='utf-8', errors='replace')
        try:
            for line in launch.stdout:
                log.write(line)
                log.flush()
                print(line, end='', flush=True)
            return launch.wait()
        finally:
            launch.stdout.close()


def record_action(action, attempt, name, *options):
    pattern = action+'_*'+'/'+name
    run = physical_run(attempt)
    before = set(run.glob(pattern))
    code = invoke(action, attempt, *options)
    files = sorted(set(run.glob(pattern)) - before)
    return code, files[-1] if files else None


def sender_state(attempt, *, sender_only=False):
    options = ('--sender-only',) if sender_only else ()
    _, record = record_action('status', attempt, 'status.json', *options)
    return read_json(record).get('client', {}).get('alive') if record else None


def publish(path, value):
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2)+'\n')


def collection_success(group, attempt, collection):
    entry = read_json(attempt/'attempt.json')
    mode = entry['mode']
    config = read_json(group/'config.json')
    sender = collection/sender_folder(config)
    if not (sender/'pair_result.json').is_file():
        return None
    pair = read_json(sender/'pair_result.json')
    rows = pair.get('results') or []
    if pair.get('stage') != mode or pair.get('paused') or pair.get('cancelled') or len(rows) != 1:
        return None
    row = rows[0]
    if row.get('status') != 'COMPLETE' or row.get('error'):
        return None
    session = identifier(row['session_id'])
    from report import completed_attempt, replay_frames
    sr, rr = completed_attempt(config, mode, sender/mode)
    receiver = collection/'receiver_cloud'/session
    if row != sr or read_json(receiver/'result.json') != rr:
        raise RuntimeError('The sender, cloud archive and attempt receipt disagree')
    if not sr['path_and_counter_evidence']['path_evidence']['verified']:
        raise RuntimeError('The attempt has no verified sender path')
    if not replay_frames(rr, receiver/'frames.jsonl')['verified']:
        raise RuntimeError('Cloud frame replay failed')
    return {'attempt': attempt.name, 'mode': mode, 'session_id': session,
            'collection': collection.relative_to(RUNS).as_posix(), 'unique_bytes': rr['window']['unique_bytes'],
            'window_s': rr['window']['window_s']}


def group_report(group):
    from report import analyze
    folder = sender_folder(read_json(group/'config.json'))
    sources = {}
    for mode, record in accepted_modes(group).items():
        collected = RUNS/record['collection']
        sources[mode] = {'sender': collected/folder, 'gateway': collected/'gateway201',
                         'cloud': collected/'receiver_cloud'}
    output = group/('analysis_'+str(time.time_ns()))
    report = analyze(group, output, mode_sources=sources)
    publish(group/'latest_report.json', {'report':output.name, 'status':report['status'],
                                         'completed_modes':list(sources)})
    print(f'Group report: {output}', flush=True)


def settle(group, attempt, *, request_stop):
    run = RUNS/attempt.name
    if not (run/'prepared.json').exists():
        publish(attempt/'settled.json', {'state':'DEPLOYMENT_INCOMPLETE'})
        print('Attempt stopped before deployment completed. Its control logs are retained.', flush=True)
        return
    if not request_stop:
        alive = sender_state(attempt)
        if alive is None:
            invoke('collect', attempt)
            raise RuntimeError('Sender state is unknown; reachable stopped nodes were checked for logs')
        if alive:
            raise RuntimeError('Sender is still running. Use flight-pause to stop it.')
    stop_code, stop_receipt = record_action('stop', attempt, 'recovery.json')
    stopped = read_json(stop_receipt)['states'] if stop_receipt else {}
    if stop_code or not all(stopped.get(role,{}).get('alive') is False for role in ('client','peer','cloud')):
        # Collect whichever nodes are safe, without releasing a route a live sender may still need.
        invoke('collect',attempt)
        raise RuntimeError('Some workers could not be confirmed stopped; partial records were retained')
    release = attempt/'paths_released.json'
    if not release.exists():
        release_code, release_receipt = record_action('path-release', attempt, 'recovery.json')
        if release_code == 0 and release_receipt and read_json(release_receipt).get('complete') is True:
            publish(release, {'receipt':release_receipt.relative_to(RUNS).as_posix()})
    collect_code, collected = record_action('collect', attempt, 'collection.json')
    if not release.exists() or collect_code or not collected or read_json(collected).get('partial') is not False:
        raise RuntimeError('Cleanup or log collection is incomplete; retry flight-collect with this RunId')
    collection = collected.parent
    mode = read_json(attempt/'attempt.json')['mode']
    try:
        accepted = collection_success(group,attempt,collection)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        write_json(attempt/f'acceptance_error_{time.time_ns()}.json', {'error':str(exc)})
        accepted = None
    if accepted:
        destination = group/('completed_'+mode+'.json')
        if destination.exists():
            previous = read_json(destination)
            if (previous['attempt'], previous['session_id']) != (attempt.name, accepted['session_id']):
                raise RuntimeError('A different attempt has already been accepted for '+mode)
        else:
            publish(destination, accepted)
    state = 'COMPLETE' if accepted else 'INCOMPLETE'
    publish(attempt/'settled.json', {'state':state, 'collection':collection.relative_to(RUNS).as_posix()})
    print(f'{mode} {state}; original records: {collection}', flush=True)
    group_report(group)


def launch(group, requested):
    accepted = accepted_modes(group)
    if len(accepted)==len(MODES):
        latest = group/'latest_report.json'
        if not latest.exists() or read_json(latest).get('completed_modes') != list(accepted):
            group_report(group)
        print('All three stages already completed.', flush=True)
        return
    mode = MODES[len(accepted)]
    if requested and requested!=mode:
        raise ValueError(f'The next stage for {group.name} is {mode}')
    attempt = group/'attempts'/f'{group.name}_{mode}_{uuid.uuid4().hex[:10]}'
    attempt.mkdir()
    publish(attempt/'attempt.json', {'mode':mode, 'created_ns':time.time_ns(), 'run_id':group.name})
    options = ['--flight-group',group.name,'--flight-stage',mode]
    for previous in accepted.values():
        options.extend(['--resume-run',previous['attempt']])
    if invoke('deploy',attempt,*options):
        if not (RUNS/attempt.name/'prepared.json').exists():
            settle(group,attempt,request_stop=False)
        raise RuntimeError('Flight deployment failed; see the attempt logs')
    if invoke('start',attempt):
        raise RuntimeError('Start did not complete cleanly; use flight-status or flight-collect before retrying')
    return attempt


def await_attempt(group, attempt):
    deadline = time.monotonic()+150
    while time.monotonic() < deadline:
        if (attempt/'settled.json').exists():
            return
        if sender_state(attempt) is False:
            with writer_lock(group):
                if not (attempt/'settled.json').exists():
                    settle(group, attempt, request_stop=False)
            return
        time.sleep(8)
    raise RuntimeError('Sender end was not confirmed; use flight-status or flight-collect to continue')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['start','pause','resume','status','collect'])
    parser.add_argument('--run-id', required=True, type=identifier)
    parser.add_argument('--mode', choices=MODES)
    parser.add_argument('--config', type=Path)
    args = parser.parse_args()
    if len(args.run_id) > 45:
        parser.error('Flight RunId must contain at most 45 characters')
    if args.mode and args.action not in ('start','resume'):
        parser.error('--mode applies only to start or resume')
    group = RUNS/args.run_id
    if args.action == 'start' and group.exists():
        parser.error('This RunId already exists; use flight-resume for an existing flight round')
    if args.config and args.action != 'start':
        parser.error('--config applies only when creating a new flight round')
    if not group.exists() and args.action == 'start':
        if args.mode not in (None,'A'):
            parser.error('The first stage must be A')
        create_group(group, args.config or DEFAULT_CONFIG)
    if not (group/'flight_group.json').exists():
        parser.error('Use flight-start with a new RunId to create a resumable round')
    if args.action == 'status':
        pending = open_attempt(group)
        if pending and (RUNS/pending.name/'prepared.json').exists():
            invoke('status', pending)
        pending = open_attempt(group)
        accepted = accepted_modes(group)
        next_mode = MODES[len(accepted)] if len(accepted) < len(MODES) else None
        print(json.dumps({'run_id':group.name, 'completed':accepted,
                          'current_attempt':pending.name if pending else None,
                          'next_mode':next_mode}, ensure_ascii=False))
        return
    started = None
    with writer_lock(group):
        pending = open_attempt(group)
        if args.action in ('pause','collect'):
            if pending:
                settle(group, pending, request_stop=args.action=='pause')
            elif args.action == 'collect':
                group_report(group)
            else:
                print('No active attempt. Completed stages and collected files are already retained.')
        else:
            if pending:
                settle(group, pending, request_stop=False)
            started = launch(group, args.mode)
    if started:
        await_attempt(group, started)
        if read_json(started/'settled.json')['state'] != 'COMPLETE':
            raise SystemExit(2)


if __name__=='__main__':
    main()
