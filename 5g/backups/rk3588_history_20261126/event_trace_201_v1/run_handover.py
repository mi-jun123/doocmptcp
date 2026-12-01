"""One command: immutable deployment, main-link fault, collection, report, evidence hash."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import getpass
import hashlib
import json
import os
import re
import sys

from deploy_only import deploy_board
from handover_report import manifest, report
from run_short import BASE, HOSTS, REMOTE, ROOT, run, save, stamp
from verify_after import verify

CASE = 'main_break_main_5g_p20_r1'


def main(run_id, fault_at_s=0.2):
    output = ROOT/'experiments/new_runs/rk3588'/run_id
    if output.exists():
        raise FileExistsError('Use a fresh run ID; existing evidence is preserved')
    reference = json.loads((BASE/'original_v2/reference.json').read_text(encoding='utf-8'))['source_sha256']
    # Deploy just the bounded launcher, one prepared case and exact frozen core.
    files = ['board_run.py', 'plans/index.json', 'plans/'+CASE+'/client.json', 'plans/'+CASE+'/peer.json',
             'original_v2/reference.json'] + ['original_v2/'+name for name in reference]
    for name, expected in reference.items():
        for path in (BASE/'original_v2'/name, BASE.parent/'ack_switch_v2'/name):
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise RuntimeError('Original core hash differs: '+str(path))
    payload = {name: hashlib.sha256((BASE/name).read_bytes()).hexdigest() for name in files}
    target = REMOTE+'/event_trace_201_v1/releases/'+run_id+'_tools'
    password = os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('Board SSH password: ')
    previous = os.environ.get('RK3588_SSH_PASSWORD')
    try:
        os.environ['RK3588_SSH_PASSWORD'] = password
        print(stamp()+' deploying isolated launcher/configuration; original core hash verified', flush=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            work = {role: pool.submit(deploy_board, role, host, password, target, payload, reference)
                    for role, host in HOSTS.items()}
            deployment = {role: future.result() for role, future in work.items()}
        if all(r['status'] == 'DEPLOYED_FILES_VERIFIED_NOT_EXECUTED' for r in deployment.values()):
            run(run_id, CASE, release=target, fault_at_s=fault_at_s, duration_s=12)
        else:
            output.mkdir(parents=True, exist_ok=False)
            save(output/'error.json', dict(error='Deployment failed; no experiment started'))
        save(output/'deployment.json', dict(at=stamp(), release=target, files=payload, roles=deployment))
        for name in ('run_handover.py', 'run_local.ps1', 'run_short.py', 'handover_report.py',
                     'board_run.py', 'extract_events.py', 'deploy_only.py', 'verify_after.py', 'test_handover_report.py'):
            dest = output/'analysis_source'/name
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes((BASE/name).read_bytes())
        result = report(output)
        if result['issues']:
            print(stamp()+' anomaly recorded; independently verifying current state (original record preserved)', flush=True)
            verify(output)
        manifest(output)
        print(stamp()+' '+json.dumps(dict(status=result['status'], metrics=result['metrics'], issues=result['issues']), ensure_ascii=False), flush=True)
        print('REPORT: '+str(output/'RESULTS.md'), flush=True)
        return 0 if not result['issues'] else 2
    finally:
        if previous is None:
            os.environ.pop('RK3588_SSH_PASSWORD', None)
        else:
            os.environ['RK3588_SSH_PASSWORD'] = previous
        password = None


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--fault-at-s', type=float, default=0.2)
    parser.add_argument('--verify-only', action='store_true', help='No traffic/fault; new late-state snapshot for an existing run')
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}', args.run_id):
        parser.error('Run ID: 1..60 ASCII letters/digits/underscore/hyphen')
    if not 0.1 <= args.fault_at_s <= 6:
        parser.error('fault-at-s must be 0.1..6 (fault must end during business)')
    if args.verify_only:
        sys.exit(verify(ROOT/'experiments/new_runs/rk3588'/args.run_id))
    sys.exit(main(args.run_id, args.fault_at_s))
