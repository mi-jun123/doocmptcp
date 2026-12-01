"""TC03 cross-flight rounds with one release and deferred bulk collection."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
import time
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).with_name('tc03_cloud_v1')))
import flight_control as flight
import manage
from auto_plan import AutoPaused
from cloud_flow import verify_shaping
from common import GATEWAY_UPLINKS, digest, identifier, read_json, write_json
from report import completed_attempt, uplink_evidence
from sender_devices import SENDERS, data_sender_folder, sender_folder, sender_id
import tc03_cloud_bundle as cloud_bundle
from csv_records.store import WriterLockTimeout


MARKER = flight.BATCH_MARKER
MAX_RECEIPT_BYTES = 2 * 1024 * 1024


def create_group(group, config, gateway_uplink=None, sender_device=None):
    # Publish only the new marker. The previous controller cannot open this round.
    group.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.batch_', dir=group.parent) as directory:
        staged = Path(directory)/group.name
        selected = gateway_uplink if gateway_uplink is not None else read_json(config).get('gateway_uplink','wwan0')
        flight.create_group(staged, config, gateway_uplink=selected, sender_device=sender_device)
        (staged/'flight_group.json').unlink()
        write_json(staged/MARKER, {'run_id':group.name, 'version':4})
        staged.rename(group)


def remember_deployment(group, attempt, state):
    if (state['flight']['group']!=group.name or state['flight']['stage']!='A'
            or state['manifest']!=read_json(group/'manifest.json')):
        raise RuntimeError('Deployment receipt does not describe the frozen A release')
    flight.publish(group/'deployment.json', {'attempt':attempt.name, 'manifest':state['manifest'],
                   'release':{role:paths['release'] for role,paths in state['layout'].items()}})


def prepare_attempt(group, attempt, mode, accepted):
    deployment = group/'deployment.json'
    prior = [entry['attempt'] for entry in accepted.values()]
    physical = flight.physical_run(attempt)
    if not deployment.exists():
        # A deploy receipt is written last by manage.py, after all three nodes
        # have returned matching hashes. Recover it after a lost CLI response.
        prepared = physical/'prepared.json'
        code = 0
        if not prepared.is_file():
            options = ['--flight-group',group.name,'--flight-stage',mode]
            code = flight.invoke('deploy',attempt,*options)
        if not prepared.is_file():
            flight.publish(attempt/'settled.json', {'state':'DEPLOYMENT_INCOMPLETE'})
            raise RuntimeError(f'Three-node deployment did not finish (exit {code})')
        remember_deployment(group,attempt,read_json(prepared))
        return
    shared = read_json(deployment)
    manifest = read_json(group/'manifest.json')
    if shared['manifest'] != manifest or digest(group/'config.json') != manifest['config.json']:
        raise RuntimeError('Frozen round configuration or version changed')
    if (physical/'prepared.json').is_file():
        return
    config=read_json(group/'config.json')
    device=sender_id(config)
    layout = manage.remote_layout(attempt.name,device) if device!='206' else manage.remote_layout(attempt.name)
    for role, paths in layout.items():
        paths['release'] = shared['release'][role]
    physical.mkdir(parents=True,exist_ok=True)
    flight.publish(physical/'config.json',read_json(group/'config.json'))
    # manage.py start rechecks the shared release on all three nodes.
    flight.publish(physical/'prepared.json', {'run_id':attempt.name,'manifest':manifest,'layout':layout,
                   'deployed_only':True,'flight':{'stage':mode,'group':group.name,'previous':prior}})


def prepare_only(group):
    if (group/'deployment.json').is_file():
        print(f'{group.name}: deployment already verified.',flush=True)
        return
    staging = group/'deployment'
    staging.mkdir(exist_ok=True)
    # Keep deployment receipts outside the measurement attempts. A can use the
    # verified release without attaching any old run directory or start markers.
    prior = sorted(staging.glob(group.name+'_release_*'))
    candidate = next((path for path in prior if (flight.physical_run(path)/'prepared.json').is_file()),None)
    if candidate is None:
        candidate = staging/f'{group.name}_release_{uuid4().hex[:6]}'
        candidate.mkdir()
    prepare_attempt(group,candidate,'A',{})
    print(f'{group.name}: deployed and verified on all three nodes. Use flight-resume -Mode A to start.',flush=True)


def get_small_board(layout, role, folder, names):
    source = f'ROOT={layout["run"]+"/"+folder!r}\nNAMES={names!r}\nLIMIT={MAX_RECEIPT_BYTES!r}\n'+"""\
import json
from pathlib import Path
root=Path(ROOT)
def load(name):
    try:
        with (root/name).open('rb') as stream:
            data=stream.read(LIMIT+1)
    except FileNotFoundError:
        return None
    if len(data)>LIMIT:raise ValueError('Board receipt too large')
    return json.loads(data)
print(json.dumps({name:load(name) for name in NAMES}))
"""
    device = sender_id(layout)
    boards = manage.connect_control_boards(device) if device!='206' else manage.connect_control_boards()
    try:
        boards.require_air()
        return json.loads(manage.board_source(boards,role,source,sudo=True))
    finally:
        boards.close()


def get_small_sender(layout, mode):
    names = ('config.json','pair_result.json',f'{mode}/sender_result.json',f'{mode}/receiver_result.json')
    return get_small_board(layout,'client',sender_folder(layout),names)


def get_cloud_receipt(layout, session):
    root = layout['run']+'/receiver_cloud/'+identifier(session)
    source = f'ROOT={root!r}\nRELEASE={layout["release"]!r}\nLIMIT={MAX_RECEIPT_BYTES!r}\n'+"""\
import sys,json
from pathlib import Path
sys.path.insert(0,RELEASE)
from common import digest
from report import replay_frames
folder=Path(ROOT)
with (folder/'result.json').open('rb') as stream:
    data=stream.read(LIMIT+1)
if len(data)>LIMIT:raise ValueError('Cloud receipt too large')
result=json.loads(data)
frames=folder/'frames.jsonl'
replay=replay_frames(result,frames)
print(json.dumps(dict(result=result,replay=replay,frames_sha256=digest(frames) if replay['verified'] else None)))
"""
    # Run the frame replay on the cloud host. Only a summary and a digest cross SSH.
    wrapper = ("import subprocess; p=subprocess.run(['sudo','-n','python3','-B','-c',"
               +repr(source)+"],capture_output=True,text=True,timeout=90);"
               "print(p.stdout,end='');print(p.stderr,end='',file=__import__('sys').stderr);"
               "raise SystemExit(p.returncode)")
    return json.loads(manage.cloud(wrapper,timeout=100))


def stage_receipt(group, attempt, mode, release):
    prepared = read_json(flight.physical_run(attempt)/'prepared.json')
    out = attempt/f'receipt_{time.time_ns()}'
    out.mkdir()
    layout = prepared['layout']
    config = read_json(group/'config.json')
    folder = sender_folder(config)
    sender = get_small_sender(layout['client'],mode)
    for name,value in sender.items():
        if name not in ('config.json','pair_result.json',f'{mode}/sender_result.json',f'{mode}/receiver_result.json'):
            raise ValueError('Unexpected sender receipt name')
        if value is not None:
            dest = out/folder/name
            dest.parent.mkdir(parents=True,exist_ok=True)
            write_json(dest,value)
    pair = sender['pair_result.json']
    if not pair or pair.get('paused') or pair.get('cancelled'):
        return None
    rows = pair.get('results') or []
    if pair.get('stage') != mode or len(rows)!=1 or rows[0].get('status')!='COMPLETE':
        return None
    sr,rr = completed_attempt(config,mode,out/folder/mode)
    if (rows != [sr] or not sr['path_and_counter_evidence']['path_evidence']['verified']
            or not rr['path_readiness']['ready'] or rr['window']['unique_bytes'] <= 0):
        raise ValueError('Stage is missing matched path or measurement evidence')
    if mode in ('B','C'):
        plan = verify_shaping(mode,rr,(rr.get('cloud_shaping') or {}).get('plan') or {})['plan']
        a = read_json(group/'completed_A.json')
        baseline = plan['baseline_A']
        if (baseline['session_id'],baseline['unique_bytes'],baseline['window_s']) != (
                a['session_id'],a['unique_bytes'],a['window_s']):
            raise ValueError('Stage does not match the accepted A baseline')
    evidence = None
    if mode in ('B','C') and 'gateway_uplink' in config:
        gateway = get_small_board(layout['peer'],'peer','gateway201',('gateway.json','result.json'))
        write_json(out/'gateway201_receipt.json',gateway)
        evidence = uplink_evidence(config,mode,sr['session_id'],gateway['gateway.json'],gateway['result.json'])
        if not evidence['verified']:
            raise ValueError(f"201 uplink proof failed: expected {evidence['expected']}, observed {evidence['actual']}")
    if mode == 'B' and release['results'].get('cloud',{}).get('state') != 'RESTORED':
        raise ValueError('B shaping cleanup was not verified')
    cloud = get_cloud_receipt(layout['cloud'],sr['session_id'])
    write_json(out/'cloud_receipt.json',cloud)
    if (cloud['result']!=rr or not cloud['replay']['verified']
            or cloud['replay']['unique_bytes']!=rr['window']['unique_bytes'] or not cloud['frames_sha256']):
        raise ValueError('Cloud frame replay or result matching failed')
    receipt = {'attempt':attempt.name,'mode':mode,'session_id':sr['session_id'],
            'receipt':out.relative_to(group).as_posix(),'frames_sha256':cloud['frames_sha256'],
            'unique_bytes':rr['window']['unique_bytes'],'window_s':rr['window']['window_s']}
    if evidence is not None:
        receipt['gateway_uplink'] = evidence
    if 'sender_device' in config:
        receipt['sender_device'] = sender_id(config)
    return receipt


def settle(group, attempt, *, pause=False, sender_stopped=False):
    run = flight.physical_run(attempt)
    if not (run/'prepared.json').is_file():
        flight.publish(attempt/'settled.json',{'state':'DEPLOYMENT_INCOMPLETE'})
        return
    if not (group/'deployment.json').is_file():
        remember_deployment(group,attempt,read_json(run/'prepared.json'))
    if not pause and not sender_stopped and flight.sender_state(attempt,sender_only=True) is not False:
        raise RuntimeError('Sender is active or unreachable; check status or explicitly pause')
    code, receipt = flight.record_action('stop',attempt,'recovery.json')
    states = read_json(receipt)['states'] if receipt else {}
    if code or any(states.get(role,{}).get('alive') is not False for role in ('client','peer','cloud')):
        raise RuntimeError('Three-node stop not verified; retry recovery. Raw data remains on the nodes.')
    released = attempt/'paths_released.json'
    if not released.is_file():
        code, receipt = flight.record_action('path-release',attempt,'recovery.json')
        if code or not receipt or read_json(receipt).get('complete') is not True:
            raise RuntimeError('Temporary path release unconfirmed; retry recovery')
        flight.publish(released, {'receipt':receipt.relative_to(flight.RUNS).as_posix()})
    release = read_json(flight.RUNS/read_json(released)['receipt'])
    mode = read_json(attempt/'attempt.json')['mode']
    index = group/f'completed_{mode}.json'
    if index.is_file():
        accepted = read_json(index)
        if accepted['attempt'] != attempt.name:
            raise RuntimeError('A different attempt has already been accepted for this stage')
    else:
        try:
            accepted = stage_receipt(group,attempt,mode,release)
        except (ValueError, KeyError, TypeError, AutoPaused) as exc:
            write_json(attempt/f'receipt_error_{time.time_ns()}.json',{'error':str(exc)})
            print(f'{mode} receipt rejected: {exc}',flush=True)
            accepted = None
        if accepted:
            flight.publish(index,accepted)
    state = 'COMPLETE' if accepted else 'INCOMPLETE'
    flight.publish(attempt/'settled.json',{'state':state})
    print(f'{mode} {state}; stage receipts saved; raw data retained on the nodes',flush=True)


def check_board_archive(group, collection, baseline):
    if not baseline:
        return
    mode = baseline['mode']
    folder = sender_folder(read_json(group/'config.json'))
    original = group/baseline['receipt']/folder
    for name in ('config.json','pair_result.json',f'{mode}/sender_result.json',f'{mode}/receiver_result.json'):
        if read_json(collection/folder/name)!=read_json(original/name):
            raise ValueError('Board files differ from the accepted stage receipt: '+name)
    if 'gateway_uplink' in baseline:
        gateway = collection/'gateway201'
        evidence = uplink_evidence(read_json(group/'config.json'),mode,baseline['session_id'],
                                   read_json(gateway/'gateway.json'),read_json(gateway/'result.json'))
        if evidence!=baseline['gateway_uplink']:
            raise ValueError('Board archive has different 201 uplink evidence')


def collect_boards(group, attempt, baseline):
    index = attempt/'boards_archive.json'
    candidates = []
    if index.is_file():
        candidates.append(flight.RUNS/read_json(index)['collection']/'boards_collection.json')
    candidates.extend(sorted(flight.physical_run(attempt).glob('collect_*/boards_collection.json'),reverse=True))
    for receipt in dict.fromkeys(candidates):
        try:
            if read_json(receipt).get('partial') is False and (receipt.parent/'recovery.json').is_file():
                check_board_archive(group,receipt.parent,baseline)
                return receipt.parent
        except (OSError,ValueError,KeyError):
            continue
    code, receipt = flight.record_action('collect',attempt,'boards_collection.json','--boards-only')
    if code or not receipt or read_json(receipt).get('partial') is not False:
        raise RuntimeError('Board transfer incomplete; retry flight-collect')
    collection = receipt.parent
    check_board_archive(group,collection,baseline)
    flight.publish(index,{'collection':collection.relative_to(flight.RUNS).as_posix()})
    return collection


def collect_round_bundle(group, attempts, accepted, *, report_only=False):
    plan = {attempt.name:accepted.get(attempt.name,{}).get('session_id') for attempt in attempts}
    board_data, errors = {}, {}
    with ThreadPoolExecutor(max_workers=1) as executor:
        options = {'report_only':True} if report_only else {}
        cloud = executor.submit(cloud_bundle.fetch,group,plan,**options)
        for attempt in attempts:
            if (attempt/'archive.json').is_file():
                continue
            try:
                board_data[attempt.name] = collect_boards(group,attempt,accepted.get(attempt.name))
            except (OSError,ValueError,RuntimeError,KeyError) as exc:
                errors[attempt.name] = str(exc)
        try:
            extracted, metadata = cloud.result()
        except (OSError,ValueError,RuntimeError,KeyError) as exc:
            errors['cloud'] = str(exc)
            return board_data,None,errors
    return board_data,(extracted,metadata),errors


def publish_batch_collection(attempt, collection, metadata, analyze):
    receipt = read_json(collection/'boards_collection.json')
    released = read_json(attempt/'paths_released.json')['receipt']
    receipt['live_states']['cloud'] = read_json(flight.RUNS/released)['states']['cloud']
    receipt['cloud_state_basis'] = 'stage settlement'
    receipt['cloud_archive'] = {'bundle':'cloud_archive/'+cloud_bundle.ARCHIVE,
                                'relative_to':'round','sha256':metadata['sha256'],
                                'missing':metadata['missing'][attempt.name]}
    analysis = collection/'analysis'
    sender = data_sender_folder(collection)
    if (sender/'config.json').is_file():
        try:
            if not analysis.is_dir():
                with tempfile.TemporaryDirectory(prefix='.analysis_',dir=collection) as directory:
                    target = Path(directory)/'analysis'
                    analyze(sender,target,collection/'gateway201',collection/'receiver_cloud')
                    target.rename(analysis)
            receipt['report_status'] = read_json(analysis/'summary.json')['status']
        except Exception as exc:
            flight.publish(collection/'analysis_error.json',{'error':str(exc)})
    flight.publish(collection/'collection.json',receipt)
    flight.publish(collection/'evidence_manifest.json',manage.collection_manifest(collection))


def full_archive_complete(group):
    latest = group/'latest_report.json'
    return ((group/'full_archive.json').is_file()
            or (latest.is_file() and read_json(latest).get('archive_scope')!='report'))


def archive_round(group, *, report_only=False):
    accepted = flight.accepted_modes(group)
    if len(accepted) != len(flight.MODES):
        return
    combined = read_json(group/MARKER)['version'] >= 4
    report_only = report_only and combined
    latest = group/'latest_report.json'
    if full_archive_complete(group) or (report_only and latest.is_file()):
        return
    from report import analyze
    config = read_json(group/'config.json')
    by_attempt = {record['attempt']:record for record in accepted.values()}
    attempts = [path for path in sorted((group/'attempts').iterdir())
                if path.is_dir() and (flight.physical_run(path)/'prepared.json').is_file()]
    sources, errors = {}, {}
    if combined:
        if (not set(by_attempt)<= {attempt.name for attempt in attempts}
                or any(not (attempt/'settled.json').is_file() for attempt in attempts)):
            raise RuntimeError('Cloud round archive requires all attempts to be settled')
        if report_only:
            attempts = [attempt for attempt in attempts if attempt.name in by_attempt]
        board_data,bundle,errors = collect_round_bundle(group,attempts,by_attempt,report_only=report_only)
        if bundle is not None:
            extracted,metadata = bundle
    for attempt in attempts:
        index = attempt/'archive.json'
        baseline = by_attempt.get(attempt.name)
        try:
            if index.is_file():
                collection = flight.RUNS/read_json(index)['collection']
            else:
                if combined:
                    if bundle is None or attempt.name not in board_data:
                        continue
                    collection = board_data[attempt.name]
                    cloud_bundle.attach(extracted,attempt.name,collection)
                else:
                    code, receipt = flight.record_action('collect',attempt,'collection.json')
                    if code or not receipt or read_json(receipt).get('partial') is not False:
                        raise RuntimeError('Full transfer incomplete; retry flight-collect')
                    collection = receipt.parent
                if baseline:
                    checked = flight.collection_success(group,attempt,collection)
                    frames = collection/'receiver_cloud'/baseline['session_id']/'frames.jsonl'
                    original = read_json(group/baseline['receipt']/'cloud_receipt.json')['result']
                    fields = ('attempt','mode','session_id','unique_bytes','window_s')
                    if (not checked or any(checked[key]!=baseline[key] for key in fields)
                            or digest(frames)!=baseline['frames_sha256']
                            or read_json(frames.with_name('result.json'))!=original):
                        raise RuntimeError('Downloaded archive differs from the accepted stage receipt')
            if baseline:
                if 'gateway_uplink' in baseline:
                    gateway = collection/'gateway201'
                    evidence = uplink_evidence(config,baseline['mode'],baseline['session_id'],
                                               read_json(gateway/'gateway.json'),read_json(gateway/'result.json'))
                    if evidence != baseline['gateway_uplink']:
                        raise RuntimeError('Downloaded 201 uplink evidence differs from the accepted stage receipt')
                sources[baseline['mode']] = {'sender':collection/sender_folder(config),'gateway':collection/'gateway201',
                                             'cloud':collection/'receiver_cloud'}
            if not report_only and not index.is_file():
                if combined:
                    publish_batch_collection(attempt,collection,metadata,analyze)
                flight.publish(index,{'collection':collection.relative_to(flight.RUNS).as_posix()})
        except (OSError,ValueError,RuntimeError,KeyError) as exc:
            errors[attempt.name] = str(exc)
    if errors or set(sources)!=set(flight.MODES):
        write_json(group/f'archive_error_{time.time_ns()}.json',errors)
        raise RuntimeError('Round archive is incomplete; retry flight-collect with the same RunId')
    if not latest.is_file():
        folder = group/f'analysis_{time.time_ns()}'
        report = analyze(group,folder,mode_sources=sources)
        flight.publish(latest, {'report':folder.name,'status':report['status'],'completed_modes':list(accepted),
                                'archive_scope':'report' if report_only else 'full'})
        print(f'Group report: {folder}',flush=True)
    if not report_only:
        flight.publish(group/'full_archive.json', {'archive_scope':'full','completed_modes':list(accepted)})
        print('Full round archive verified.',flush=True)


def launch(group, requested, *, defer_report=False):
    accepted = flight.accepted_modes(group)
    if len(accepted) == len(flight.MODES):
        if not defer_report:
            archive_round(group)
        return None
    mode = flight.MODES[len(accepted)]
    if requested and requested != mode:
        raise ValueError(f'The next stage for {group.name} is {mode}')
    attempt = group/'attempts'/f'{group.name}_{mode}_{uuid4().hex[:10]}'
    attempt.mkdir()
    flight.publish(attempt/'attempt.json',{'mode':mode,'run_id':group.name,'created_ns':time.time_ns()})
    prepare_attempt(group,attempt,mode,accepted)
    if flight.invoke('start',attempt):
        raise RuntimeError('Start did not finish cleanly; inspect or recover this attempt')
    return attempt


def wait_for_stage(group, attempt, *, defer_report=False):
    started = time.monotonic()
    deadline = started+150
    config = read_json(group/'config.json')
    fast_poll = started+max(0,config['warmup_s']+config['window_s']-8)
    while time.monotonic()<deadline:
        if (attempt/'settled.json').is_file() or flight.sender_state(attempt,sender_only=True) is False:
            with flight.writer_lock(group):
                if not (attempt/'settled.json').is_file():
                    settle(group,attempt,sender_stopped=True)
                if not defer_report:
                    archive_round(group)
                elif len(flight.accepted_modes(group))==len(flight.MODES):
                    print('ABC complete; use the report page to collect and generate the report.',flush=True)
            return read_json(attempt/'settled.json')['state']=='COMPLETE'
        now = time.monotonic()
        interval = min(8,fast_poll-now) if now<fast_poll else 2
        time.sleep(max(0,min(interval,deadline-now)))
    raise RuntimeError('Sender exit not confirmed; check status or recover this attempt')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('prepare','start','resume','status','pause','collect'))
    parser.add_argument('--run-id',required=True,type=identifier)
    parser.add_argument('--mode',choices=flight.MODES)
    parser.add_argument('--config',type=Path)
    parser.add_argument('--gateway-uplink',choices=GATEWAY_UPLINKS)
    parser.add_argument('--defer-report',action='store_true')
    parser.add_argument('--report-only',action='store_true')
    parser.add_argument('--sender-device',choices=SENDERS)
    args = parser.parse_args()
    if len(args.run_id)>45 or ((args.mode or args.defer_report) and args.action not in ('start','resume')):
        parser.error('Invalid batch round identifier or mode')
    if args.report_only and args.action!='collect':
        parser.error('--report-only applies only to collect')
    if (args.config or args.gateway_uplink or args.sender_device) and (args.action not in ('prepare','start') or (flight.RUNS/args.run_id).exists()):
        parser.error('Config and 201 uplink apply only to new rounds; sender is also frozen')
    group = flight.RUNS/args.run_id
    if args.action=='start':
        if group.exists() or args.mode not in (None,'A'):
            parser.error('Start requires a new batch round beginning with A')
        create_group(group,args.config or flight.DEFAULT_CONFIG,args.gateway_uplink,args.sender_device)
    elif args.action=='prepare' and not group.exists():
        create_group(group,args.config or flight.DEFAULT_CONFIG,args.gateway_uplink,args.sender_device)
    if not (group/MARKER).is_file():
        parser.error('This controller requires a new batch round')
    if digest(group/'config.json')!=read_json(group/'manifest.json')['config.json']:
        raise RuntimeError('Frozen round configuration changed')
    if args.action=='prepare':
        with flight.writer_lock(group):
            if flight.open_attempt(group):
                raise RuntimeError('This round has a measurement attempt pending; use its existing controls')
            prepare_only(group)
        return
    if args.action=='status':
        pending = flight.open_attempt(group)
        if pending and (flight.physical_run(pending)/'prepared.json').is_file():
            flight.invoke('status',pending)
        accepted = flight.accepted_modes(group)
        print(json.dumps({'run_id':group.name,'completed':accepted,
              'gateway_uplink':read_json(group/'config.json').get('gateway_uplink','wwan0'),
              'sender_device':sender_id(read_json(group/'config.json')),
              'current_attempt':pending.name if pending else None,
              'next_mode':flight.MODES[len(accepted)] if len(accepted)<3 else None,
              'report_ready':(group/'latest_report.json').is_file(),
              'archive_complete':full_archive_complete(group)},ensure_ascii=False))
        return
    started = None
    try:
        with flight.writer_lock(group,timeout_s=0 if args.action=='collect' else 45):
            pending = flight.open_attempt(group)
            if pending:
                if args.report_only:
                    raise RuntimeError('Finish the active attempt before generating the report')
                settle(group,pending,pause=args.action=='pause')
            if args.action in ('start','resume'):
                started = launch(group,args.mode,defer_report=args.defer_report)
            elif args.action=='collect':
                if args.report_only:
                    archive_round(group,report_only=True)
                else:
                    archive_round(group)
    except WriterLockTimeout:
        if args.action!='collect':
            raise
        print('本轮已有操作正在运行。回收会继续使用当前任务和已保存的断点。',flush=True)
        return
    if started and not wait_for_stage(group,started,defer_report=args.defer_report):
        raise SystemExit(2)


if __name__=='__main__':
    main()
