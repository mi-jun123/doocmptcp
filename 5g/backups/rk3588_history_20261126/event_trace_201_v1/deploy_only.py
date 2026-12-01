"""SFTP deployment only. Never executes a remote command or experiment entry point."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import datetime
import getpass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import socket
import time
import zipfile

import paramiko

BASE = Path(__file__).resolve().parent
ROOT = BASE.parents[2]
REMOTE = '/home/firefly/5g-ddqn-lab'
ORIGINAL_RELEASE = REMOTE + '/ack_switch_v2/releases/32fec453a914f0ba'
HOSTS = {'client': '192.168.50.206', 'peer': '192.168.50.201'}
FINGERPRINT = 'SHA256:YGej878YoTOys8JiIjWoY1BlI4UeWVoPvzXsbjuObUc'


def stamp():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat()


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


class Verify(paramiko.MissingHostKeyPolicy):
    def missing_host_key(self, client, hostname, key):
        actual = 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')
        if actual != FINGERPRINT:
            raise RuntimeError('Unexpected board identity: ' + hostname)
        client._host_keys.add(hostname, key.get_name(), key)


def mkdirs(sftp, target):
    target = PurePosixPath(target)
    base = PurePosixPath(REMOTE)
    target.relative_to(base)
    current = base
    for part in target.relative_to(base).parts:
        current = current / part
        try:
            sftp.stat(str(current))
        except FileNotFoundError:
            sftp.mkdir(str(current), mode=0o755)


def remote_hash(sftp, path):
    value = hashlib.sha256()
    with sftp.open(path, 'rb') as stream:
        while True:
            block = stream.read(65536)
            if not block:
                break
            value.update(block)
    return value.hexdigest()


def deploy_board(role, host, password, target, payload, core_reference):
    result = dict(role=role, host=host, started_at=stamp(), target=target,
                  status='NOT_DEPLOYED', uploaded=[], verified=[], original_before={}, original_after={},
                  original_baseline_required=(role == 'client'), receiver_fresh_install=(role == 'peer'),
                  remote_commands_executed=0, experiments_started=0, tests_run=0)
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(Verify())
    try:
        client.connect(host, username='firefly', password=password, timeout=8, banner_timeout=8,
                       auth_timeout=8, allow_agent=False, look_for_keys=False)
        client.get_transport().set_keepalive(10)
        with client.open_sftp() as sftp:
            sftp.get_channel().settimeout(15)
            for name in (core_reference if role == 'client' else {}):
                path = ORIGINAL_RELEASE + '/' + name
                result['original_before'][name] = remote_hash(sftp, path)
                if result['original_before'][name] != core_reference[name]:
                    raise RuntimeError('Reference original release hash mismatch: ' + name)
            mkdirs(sftp, str(PurePosixPath(target).parent))
            try:
                sftp.stat(target)
            except FileNotFoundError:
                sftp.mkdir(target, mode=0o755)
            else:
                raise FileExistsError('Deployment target already exists; use a new deployment ID')
            for relative, expected in payload.items():
                remote_file = target + '/' + relative
                mkdirs(sftp, str(PurePosixPath(remote_file).parent))
                with (BASE / relative).open('rb') as local, sftp.open(remote_file, 'wx') as remote:
                    while True:
                        block = local.read(65536)
                        if not block:
                            break
                        remote.write(block)
                result['uploaded'].append(relative)
                if remote_hash(sftp, remote_file) != expected:
                    raise RuntimeError('Transferred file hash mismatch: ' + relative)
                result['verified'].append(relative)
            for name in (core_reference if role == 'client' else {}):
                result['original_after'][name] = remote_hash(sftp, ORIGINAL_RELEASE + '/' + name)
            if result['original_before'] != result['original_after']:
                raise RuntimeError('Original release changed during deployment')
            result['status'] = 'DEPLOYED_FILES_VERIFIED_NOT_EXECUTED'
    except Exception as exc:
        result.update(status='FAILED_OR_PARTIAL', error=repr(exc))
    finally:
        result['finished_at'] = stamp()
        client.close()
    return result


def main(deployment_id):
    record = ROOT / 'experiments/new_runs/rk3588' / deployment_id
    record.mkdir(parents=True, exist_ok=False)
    reference = json.loads((BASE / 'original_v2/reference.json').read_text(encoding='utf-8'))['source_sha256']
    for name, expected in reference.items():
        original = BASE.parent / 'ack_switch_v2' / name
        bundled = BASE / 'original_v2' / name
        if hashlib.sha256(original.read_bytes()).hexdigest() != expected or hashlib.sha256(bundled.read_bytes()).hexdigest() != expected:
            raise RuntimeError('Local original core differs from frozen reference: ' + name)
    allowed = {'.py', '.ps1', '.md', '.json'}
    payload = {p.relative_to(BASE).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
               for p in sorted(BASE.rglob('*')) if p.is_file() and p.suffix in allowed
               and '__pycache__' not in p.parts and p.name != 'package_manifest.json'}
    manifest = dict(kind='deployment_only_no_experiment', created_at=stamp(), deployment_id=deployment_id,
                    original_reference=reference, files=payload, tests_run=0, experiments_started=0)
    save(BASE / 'package_manifest.json', manifest)
    payload = dict(payload, **{'package_manifest.json': hashlib.sha256((BASE/'package_manifest.json').read_bytes()).hexdigest()})
    save(record / 'package_manifest.json', manifest)
    with zipfile.ZipFile(record / 'event_trace_v1_package.zip', 'x', zipfile.ZIP_DEFLATED) as archive:
        for relative in payload:
            archive.write(BASE / relative, 'event_trace_v1/' + relative)
    target = REMOTE + '/event_trace_201_v1/releases/' + deployment_id
    password = os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('Board SSH password: ')
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            work = {role: pool.submit(deploy_board, role, host, password, target, payload, reference)
                    for role, host in HOSTS.items()}
            results = {role: future.result() for role, future in work.items()}
    finally:
        password = None
    for role, result in results.items():
        save(record / (role + '_deployment.json'), result)
        print(json.dumps({k: result[k] for k in ('role', 'host', 'target', 'status', 'experiments_started', 'tests_run')}, ensure_ascii=False), flush=True)
    current = {name: hashlib.sha256((BASE.parent/'ack_switch_v2'/name).read_bytes()).hexdigest() for name in reference}
    summary = dict(deployment_id=deployment_id, at=stamp(), target=target, roles=results,
                   all_boards_deployed=all(r['status']=='DEPLOYED_FILES_VERIFIED_NOT_EXECUTED' for r in results.values()),
                   local_original_unchanged=current==reference, remote_commands_executed=0,
                   experiments_started=0, tests_run=0, started_business=False, injected_fault=False)
    save(record / 'deployment_summary.json', summary)
    return 0 if summary['all_boards_deployed'] and summary['local_original_unchanged'] else 2


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--deployment-id', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,70}', args.deployment_id):
        parser.error('Invalid deployment ID')
    raise SystemExit(main(args.deployment_id))
