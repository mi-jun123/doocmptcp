"""Stream a bounded monitor through pinned SSH; credentials are never persisted."""
import argparse
import base64
import getpass
import hashlib
import json
import os
from pathlib import Path
import time
import paramiko

p = argparse.ArgumentParser()
p.add_argument('--output-dir', required=True)
a = p.parse_args()
out = Path(a.output_dir)
out.mkdir(parents=True, exist_ok=False)
source = Path(__file__).with_name('monitor_201_remote.py').read_text(encoding='utf-8')
(out/'monitor_remote.py').write_text(source, encoding='utf-8')
password = os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('SSH password: ')
metadata = {'host': '192.168.50.201', 'started_unix': time.time(),
            'remote_source_sha256': hashlib.sha256(source.encode()).hexdigest()}

class Pinned(paramiko.MissingHostKeyPolicy):
    def missing_host_key(self, client, hostname, key):
        fp = 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')
        if fp != 'SHA256:YGej878YoTOys8JiIjWoY1BlI4UeWVoPvzXsbjuObUc':
            raise RuntimeError('SSH fingerprint mismatch')
        metadata['host_key'] = fp

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(Pinned())
try:
    ssh.connect('192.168.50.201', username='firefly', password=password,
                allow_agent=False, look_for_keys=False, timeout=10, auth_timeout=10, banner_timeout=15)
    ssh.get_transport().set_keepalive(15)
    stdin, stdout, stderr = ssh.exec_command('sudo -n timeout 660 python3 -u -', timeout=700)
    stdin.write(source)
    stdin.flush()
    stdin.channel.shutdown_write()
    with (out/'samples.jsonl').open('x', encoding='utf-8') as f:
        for line in stdout:
            f.write(line)
            f.flush()
            row = json.loads(line)
            if row['type'] != 'sample' or row['index'] % 12 == 0:
                print(json.dumps({k: row[k] for k in ('type','index','elapsed_s','utc') if k in row}), flush=True)
    metadata['stderr'] = stderr.read().decode(errors='replace')
    metadata['exit_code'] = stdout.channel.recv_exit_status()
except Exception as exc:
    metadata['error'] = str(exc)
    metadata['exit_code'] = 1
finally:
    ssh.close()
    metadata['finished_unix'] = time.time()
    (out/'transport.json').write_text(json.dumps(metadata, indent=2), encoding='utf-8')
print(json.dumps(metadata), flush=True)
raise SystemExit(metadata['exit_code'])
