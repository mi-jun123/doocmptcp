"""Pinned-host SSH and read-only snapshots; credentials only from environment/input."""
import base64
from concurrent.futures import ThreadPoolExecutor
import datetime
import hashlib
import json
import os
from pathlib import Path
import shlex
import time
import paramiko

BASE = Path(__file__).resolve().parent
ROOT = BASE.parents[2]
REMOTE = '/home/firefly/5g-ddqn-lab'
HOSTS = {'client': '192.168.50.206', 'peer': '192.168.50.201'}
KEY = 'SHA256:YGej878YoTOys8JiIjWoY1BlI4UeWVoPvzXsbjuObUc'


def stamp():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat()


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


class Verify(paramiko.MissingHostKeyPolicy):
    def missing_host_key(self, client, hostname, key):
        value = 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')
        if value != KEY:
            raise RuntimeError('Host identity does not match observed board key: ' + hostname)
        client._host_keys.add(hostname, key.get_name(), key)


class Boards:
    def __init__(self, password):
        self.clients, self.events = {}, []
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = {role: pool.submit(self.connect, host, password) for role, host in HOSTS.items()}
                failures = []
                for role, future in results.items():
                    try:
                        self.clients[role] = future.result()
                    except Exception as exc:
                        failures.append(f'{role}: {type(exc).__name__}: {exc}')
                if failures:
                    raise RuntimeError('; '.join(failures))
        except Exception:
            self.close()
            raise

    @staticmethod
    def connect(host, password):
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(Verify())
        try:
            client.connect(host, username='firefly', password=password, timeout=8,
                           banner_timeout=8, auth_timeout=8, look_for_keys=False, allow_agent=False)
            client.get_transport().set_keepalive(15)
            return client
        except Exception:
            client.close()
            raise

    def execute(self, role, command, check=True, timeout=20):
        started = time.monotonic()
        stdin, out, err = self.clients[role].exec_command(command, timeout=timeout)
        stdin.close()
        stdout, stderr = out.read().decode(errors='replace'), err.read().decode(errors='replace')
        code = out.channel.recv_exit_status()
        event = dict(role=role, at=stamp(), command=command, exit=code, stdout=stdout,
                     stderr=stderr, elapsed_s=time.monotonic() - started)
        self.events.append(event)
        if check and code:
            raise RuntimeError(f'{role} command failed: {stderr or stdout}')
        return event

    def python(self, role, source, check=True):
        return self.execute(role, 'python3 -c ' + shlex.quote(source), check=check)

    def snapshot(self, role):
        peer_vip = '10.0.0.5' if role == 'client' else getattr(self,'sender_wg','10.0.0.4')
        peer_radio = '192.168.2.201' if role == 'client' else getattr(self,'sender_radio','192.168.2.206')
        commands = {
            'addresses': ['ip', '-j', '-4', 'addr'],
            'routes': ['ip', '-j', '-4', 'route', 'show', 'table', 'main'],
            'vip_route': ['ip', '-j', '-4', 'route', 'get', peer_vip],
            'radio_route': ['ip', '-j', '-4', 'route', 'get', peer_radio],
            'hub_route': ['ip', '-j', '-4', 'route', 'get', '47.102.118.202'],
            'marked_routes': ['ip', '-j', 'route', 'show', 'proto', '186', 'metric', '35880'],
            'sudo': ['sudo', '-n', 'true'],
            'python': ['python3', '--version'],
            'disk': ['df', '-h', REMOTE],
        }
        code = """import json,subprocess,pathlib,time
commands = COMMANDS
result = {'wall_time':time.time(),'commands':{}}
for name, argv in commands.items():
 p=subprocess.run(argv,capture_output=True,text=True,timeout=6)
 result['commands'][name]={'exit':p.returncode,'stdout':p.stdout,'stderr':p.stderr}
result['processes']=[]
for p in pathlib.Path('/proc').iterdir():
 if not p.name.isdigit():continue
 try:
  args=(p/'cmdline').read_bytes().split(b'\\0')
  if any(x.endswith(b'/endpoint.py') or x.endswith(b'/radio_udp_probe.py') or x.endswith(b'/capture_headers.py') or x.endswith(b'/capture_v2.py') for x in args):
   result['processes'].append({'pid':int(p.name),'argv':[x.decode(errors='replace') for x in args if x]})
 except OSError:pass
result['interface_counters']={}
for iface in ('eth0','eth1','wwan0','wg0'):
 base=pathlib.Path('/sys/class/net')/iface/'statistics'
 result['interface_counters'][iface]={}
 for k in ('rx_bytes','tx_bytes','rx_errors','tx_errors','rx_dropped','tx_dropped'):
  try:result['interface_counters'][iface][k]=int((base/k).read_text())
  except OSError:result['interface_counters'][iface][k]=None
print(json.dumps(result))
""".replace('COMMANDS', repr(commands))
        return json.loads(self.python(role, code)['stdout'])

    def close(self):
        for client in self.clients.values():
            client.close()


def check_snapshot(snapshot):
    c = snapshot['commands']
    for name in ('addresses', 'routes', 'vip_route', 'radio_route', 'hub_route', 'marked_routes', 'sudo'):
        if c[name]['exit']:
            raise RuntimeError('Preflight command failed: ' + name)
    for name, interface in (('vip_route', 'wg0'), ('radio_route', 'eth1'), ('hub_route', 'wwan0')):
        if json.loads(c[name]['stdout'])[0].get('dev') != interface:
            raise RuntimeError('Wrong preflight path: ' + name)
    if json.loads(c['marked_routes']['stdout']):
        raise RuntimeError('Previous marked experiment routes present')
    if snapshot['processes']:
        raise RuntimeError('An existing endpoint/capture experiment is running')


if __name__ == '__main__':
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    boards = None
    try:
        boards = Boards(os.environ['RK3588_SSH_PASSWORD'])
        for role in HOSTS:
            result = boards.snapshot(role)
            save(a.output / (role + '.json'), result)
            check_snapshot(result)
            print(role + ': pinned SSH, sudo, independent route preflight PASS', flush=True)
    finally:
        if boards:
            save(a.output / 'orchestration.json', boards.events)
            boards.close()
