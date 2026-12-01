"""Run an explicit onboarding step on the new .213 board; never save credentials."""
import argparse
import base64
import getpass
import hashlib
import json
import os
from pathlib import Path
from pathlib import PurePosixPath
import time

import paramiko


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--script', required=True)
    p.add_argument('--output', required=True)
    p.add_argument('--fingerprint')
    p.add_argument('--sudo', action='store_true')
    p.add_argument('--timeout', type=int, default=90)
    p.add_argument('--upload-dir')
    p.add_argument('--remote-dir')
    a = p.parse_args()
    output = Path(a.output)
    if output.exists():
        raise FileExistsError('Refusing to rerun a step with an existing output record')
    password = os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('SSH password: ')
    script = Path(a.script).read_text(encoding='utf-8-sig')
    result = {'host': '192.168.50.213', 'started_unix': time.time(),
              'script': Path(a.script).name,
              'script_sha256': hashlib.sha256(script.encode()).hexdigest()}

    class Verify(paramiko.MissingHostKeyPolicy):
        def missing_host_key(self, client, hostname, key):
            fp = 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')
            result['host_key_type'] = key.get_name()
            result['host_key_sha256'] = fp
            if a.fingerprint and fp != a.fingerprint:
                raise RuntimeError('SSH host fingerprint mismatch')
            if not a.fingerprint and a.sudo:
                raise RuntimeError('Privileged steps require an observed pinned fingerprint')
            print('HOST_KEY ' + fp, flush=True)

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(Verify())
    try:
        client.connect('192.168.50.213', username='firefly', password=password,
                       look_for_keys=False, allow_agent=False,
                       timeout=10, auth_timeout=10, banner_timeout=15)
        if a.upload_dir:
            if not a.fingerprint:
                raise RuntimeError('Uploads require a pinned fingerprint')
            remote = PurePosixPath(a.remote_dir or '')
            allowed = PurePosixPath('/home/firefly/5g-ddqn-lab/runs')
            if allowed not in remote.parents or '..' in remote.parts:
                raise ValueError('Upload destination must be inside project runs/')
            with client.open_sftp() as sftp:
                current = PurePosixPath('/')
                for part in remote.parts[1:]:
                    current /= part
                    try:
                        sftp.stat(str(current))
                    except FileNotFoundError:
                        sftp.mkdir(str(current))
                result['uploads'] = []
                for local in sorted(Path(a.upload_dir).iterdir()):
                    if not local.is_file():
                        continue
                    target = str(remote / local.name)
                    try:
                        sftp.stat(target)
                    except FileNotFoundError:
                        pass
                    else:
                        raise FileExistsError('Refusing to overwrite remote file: ' + target)
                    sftp.put(str(local), target, confirm=True)
                    with sftp.open(target, 'rb') as saved:
                        actual = hashlib.sha256(saved.read()).hexdigest()
                    expected = hashlib.sha256(local.read_bytes()).hexdigest()
                    if actual != expected:
                        raise RuntimeError('Uploaded file SHA256 mismatch')
                    result['uploads'].append({'remote': target, 'sha256': actual})
        stdin, stdout, stderr = client.exec_command(
            'sudo -n bash -s' if a.sudo else 'bash -s', timeout=a.timeout)
        stdin.write(script)
        stdin.flush()
        stdin.channel.shutdown_write()
        result['stdout'] = stdout.read().decode(errors='replace')
        result['stderr'] = stderr.read().decode(errors='replace')
        result['exit_code'] = stdout.channel.recv_exit_status()
    except Exception as exc:
        result['error'] = str(exc)
        result['exit_code'] = 1
    finally:
        client.close()
        result['finished_unix'] = time.time()
        if output.exists():
            raise RuntimeError('Refusing to overwrite an existing step record')
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    raise SystemExit(result['exit_code'])


if __name__ == '__main__':
    main()
