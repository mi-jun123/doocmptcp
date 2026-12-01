"""Run a supplied diagnostic Python source on .205; never persist credentials."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shlex
import time

import paramiko


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--fingerprint')
    p.add_argument('--sudo', action='store_true')
    p.add_argument('--timeout', type=int, default=60)
    a = p.parse_args()
    if a.output.exists():
        raise FileExistsError(a.output)
    source = a.source.read_text(encoding='utf-8-sig')
    result = dict(host='192.168.50.205', started_unix=time.time(),
                  source_sha256=hashlib.sha256(source.encode()).hexdigest(),
                  privileged=a.sudo, credentials_saved=False)

    class Verify(paramiko.MissingHostKeyPolicy):
        def missing_host_key(self, client, hostname, key):
            fp = 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')
            result.update(host_key_sha256=fp, host_key_type=key.get_name())
            if a.fingerprint and fp != a.fingerprint:
                raise RuntimeError('Host key mismatch')
            if a.sudo and not a.fingerprint:
                raise RuntimeError('Privileged collection requires observed fingerprint')

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(Verify())
    try:
        password = os.environ.get('RK3588_SSH_PASSWORD')
        if not password:
            raise RuntimeError('Missing environment credential')
        client.connect('192.168.50.205', username='firefly', password=password,
                       look_for_keys=False, allow_agent=False,
                       timeout=10, auth_timeout=10, banner_timeout=10)
        command = ('sudo -n ' if a.sudo else '') + 'timeout ' + str(a.timeout) + 's python3 -c ' + shlex.quote(source)
        _, stdout, stderr = client.exec_command(command, timeout=a.timeout + 10)
        result.update(stdout=stdout.read().decode(errors='replace'),
                      stderr=stderr.read().decode(errors='replace'),
                      exit_code=stdout.channel.recv_exit_status())
    except Exception as exc:
        result.update(error=str(exc), exit_code=1)
    finally:
        client.close()
        result['finished_unix'] = time.time()
        a.output.parent.mkdir(parents=True, exist_ok=True)
        with a.output.open('x', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    raise SystemExit(result['exit_code'])


if __name__ == '__main__':
    main()
