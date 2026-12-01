"""Run isolated V2 baseline and alternating 10/20 ms comparisons on both boards."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import getpass
import hashlib
import json
from pathlib import Path
import os
import re
import shlex
import shutil
import time
import uuid

from analyze import analyze_trial
from remote import BASE, ROOT, REMOTE, HOSTS, Boards, check_snapshot, save, stamp


def configuration(role, session, period, timeout, bitrate, initial, label, baseline=False):
    client = role == 'client'
    local = ['10.0.0.4', '192.168.1.206'] if client else ['10.0.0.2', '192.168.1.204']
    remote = ['10.0.0.2', '192.168.1.204'] if client else ['10.0.0.4', '192.168.1.206']
    return dict(label=label, session=session, role_id=0 if client else 1,
                channels=[dict(local=[a, 35924], remote=[b, 35924], interface=i)
                          for a, b, i in zip(local, remote, ['wg0', 'eth1'])],
                period_ms=period, timeout_ms=500 if baseline else timeout, qualify_ms=500,
                warmup_s=3, startup_grace_s=7, duration_s=10 if baseline else 28, drain_s=2,
                initial_path=initial, bitrate_bps=bitrate, payload_bytes=1000,
                fixed_path=baseline, adaptive_heartbeat=True, fault_targets_current_active=True,
                idle_windows=[[4, 5]] if baseline else [[14, 16]],
                faults=[] if baseline or not client else [dict(at_s=8, path=initial, duration_s=4),
                                                         dict(at_s=20, path=1-initial, duration_s=4)])


class Comparison:
    def __init__(self, run_id, repeats, timeout, bitrate):
        self.run_id, self.repeats, self.timeout, self.bitrate = run_id, repeats, timeout, bitrate
        self.out = ROOT / 'experiments/new_runs/rk3588' / run_id
        self.out.mkdir(parents=True, exist_ok=False)
        self.boards = None
        self.jobs = []
        self.results = []
        self.before = {}
        self.source_hashes = {}
        self.remote_run = REMOTE + '/runs/' + run_id

    def deploy(self):
        sources = list(BASE.glob('*.py')) + list(BASE.glob('*.ps1')) + list(BASE.glob('*.md'))
        for src in sources:
            name = src.name
            target = self.out / 'source_snapshot' / name
            target.parent.mkdir(exist_ok=True)
            shutil.copyfile(src, target)
            self.source_hashes[name] = hashlib.sha256(src.read_bytes()).hexdigest()
        revision = hashlib.sha256(json.dumps(self.source_hashes, sort_keys=True).encode()).hexdigest()[:16]
        self.release = REMOTE + '/ack_switch_v2/releases/' + revision
        save(self.out / 'manifest.json', dict(at=stamp(), remote_release=self.release, source_sha256=self.source_hashes,
                                              model=None, mutation_scope='new files and bounded experiment processes only'))
        for role in HOSTS:
            self.boards.execute(role, 'mkdir -p ' + shlex.quote(self.release))
            self.boards.execute(role, 'mkdir ' + shlex.quote(self.remote_run))
            with self.boards.clients[role].open_sftp() as sftp:
                for name in self.source_hashes:
                    remote_name = self.release + '/' + name
                    try:
                        with sftp.open(remote_name, 'rb') as f:
                            actual = hashlib.sha256(f.read()).hexdigest()
                        if actual != self.source_hashes[name]:
                            raise RuntimeError('Existing release has different bytes')
                    except FileNotFoundError:
                        sftp.put(str(self.out / 'source_snapshot' / name), remote_name)
            response = self.boards.python(role, 'import pathlib,hashlib,json; root=pathlib.Path(' + repr(self.release)
                                         + '); print(json.dumps({n:hashlib.sha256((root/n).read_bytes()).hexdigest() for n in '
                                         + repr(list(self.source_hashes)) + '}))')
            if json.loads(response['stdout']) != self.source_hashes:
                raise RuntimeError('Deployment hash mismatch')

    def launch(self, role, argv, log_path, marker):
        source = ('import subprocess,json; f=open(' + repr(log_path) + ",'xb'); p=subprocess.Popen("
                  + repr(argv) + ',stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,'
                  + 'start_new_session=True,close_fds=True); print(json.dumps({"pid":p.pid}))')
        pid = json.loads(self.boards.python(role, source)['stdout'])['pid']
        self.jobs.append(dict(role=role, pid=pid, marker=marker))

    def cleanup_jobs(self):
        for job in self.jobs:
            # Inspect the exact leader's command before signaling its process group.
            source = """import pathlib,os,signal,json
pid=PID
try:
 args=(pathlib.Path('/proc')/str(pid)/'cmdline').read_bytes().split(b'\\0')
 if MARKER.encode() not in args:print(json.dumps({'pid':pid,'action':'not_our_live_job'}))
 else:
  os.killpg(pid,signal.SIGTERM)
  print(json.dumps({'pid':pid,'action':'term_own_group'}))
except (FileNotFoundError,ProcessLookupError):print(json.dumps({'pid':pid,'action':'already_exited'}))
""".replace('PID', str(job['pid'])).replace('MARKER', repr(job['marker']))
            self.boards.execute(job['role'], 'sudo -n python3 -c ' + shlex.quote(source), check=False)
        self.jobs.clear()

    def collect(self, label):
        for role in HOSTS:
            local = self.out / label / role
            local.mkdir(parents=True, exist_ok=True)
            with self.boards.clients[role].open_sftp() as sftp:
                for name in ('config.json', 'events.jsonl', 'endpoint_summary.json', 'endpoint.log', 'packets.log'):
                    try:
                        sftp.get(self.remote_run + '/' + label + '/' + role + '/' + name, str(local / name))
                    except OSError as exc:
                        save(local / (name + '.missing.json'), dict(error=str(exc)))

    def trial(self, label, period, initial, baseline=False):
        session = uuid.uuid4().hex
        cfgs = {role: configuration(role, session, period, self.timeout, self.bitrate, initial, label, baseline)
                for role in HOSTS}
        total = (cfgs['client']['warmup_s'] + cfgs['client']['startup_grace_s']
                 + cfgs['client']['duration_s'] + cfgs['client']['drain_s'])
        capture_s = total + 2
        for role in HOSTS:
            folder = self.remote_run + '/' + label + '/' + role
            self.boards.execute(role, 'mkdir -p ' + shlex.quote(folder))
            save(self.out / label / role / 'config.json', cfgs[role])
            with self.boards.clients[role].open_sftp() as sftp:
                sftp.put(str(self.out / label / role / 'config.json'), folder + '/config.json')
            capture = self.release + '/capture_v2.py'
            self.launch(role, ['sudo', '-n', 'timeout', '--signal=TERM', '--kill-after=2', str(capture_s+3),
                               'python3', '-u', capture, '--port', '35924', '--seconds', str(capture_s)],
                        folder + '/packets.log', capture)
        def launch_endpoint(role):
            folder = self.remote_run + '/' + label + '/' + role
            self.launch(role, ['sudo', '-n', 'timeout', '--signal=TERM', '--kill-after=2', str(total+3),
                               'python3', '-B', self.release + '/endpoint.py', '--config', folder + '/config.json',
                               '--output', folder], folder + '/endpoint.log', folder + '/config.json')
        print(stamp() + ' starting ' + label, flush=True)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                for future in [pool.submit(launch_endpoint, role) for role in HOSTS]:
                    future.result()
            # Every job also has its own timeout, independent of this controller.
            time.sleep(capture_s + 1)
        finally:
            self.cleanup_jobs()
            self.collect(label)
            save(self.out / 'orchestration.json', self.boards.events)
        result = analyze_trial(self.out / label)
        self.results.append(dict(label=label, baseline=baseline, **result))
        print(label + ': ' + result['conservative_200ms_status'] + ' ' + json.dumps(
            {role: dict(goodput=round(d['delivered_payload_mbps'], 3), loss=d['loss_fraction'],
                        hb_kbps=round(d['heartbeat_udp_kbps'] or 0, 2),
                        recoveries_ms=[round(r['fault_to_business_ack_ms'], 2) if r['fault_to_business_ack_ms'] is not None else None
                                       for r in d['recoveries']]) for role, d in result['directions'].items()}), flush=True)
        return result

    def finish(self):
        if not self.boards:
            return
        self.cleanup_jobs()
        verification = {}
        for role in HOSTS:
            try:
                after = self.boards.snapshot(role)
                save(self.out / (role + '_after.json'), after)
                original = self.before.get(role)
                verification[role] = dict(
                    main_routes_unchanged=bool(original and json.loads(original['commands']['routes']['stdout']) == json.loads(after['commands']['routes']['stdout'])),
                    management_addresses_unchanged=bool(original and [a for a in json.loads(original['commands']['addresses']['stdout']) if a['ifname']=='eth0'] == [a for a in json.loads(after['commands']['addresses']['stdout']) if a['ifname']=='eth0']),
                    no_marked_routes=after['commands']['marked_routes']['exit'] == 0 and not json.loads(after['commands']['marked_routes']['stdout']),
                    no_experiment_processes=not after['processes'])
            except Exception as exc:
                verification[role] = dict(error=str(exc))
        save(self.out / 'restoration.json', verification)
        save(self.out / 'suite.json', dict(at=stamp(), trials=self.results, restoration=verification))
        save(self.out / 'orchestration.json', self.boards.events)
        self.boards.close()

    def run(self):
        password = os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('Board SSH password: ')
        try:
            self.boards = Boards(password)
            password = None
            for role in HOSTS:
                self.before[role] = self.boards.snapshot(role)
                save(self.out / (role + '_before.json'), self.before[role])
                check_snapshot(self.before[role])
            self.deploy()
            # Both fixed business paths are checked before injecting any fault.
            for period in (10, 20):
                for initial in (0, 1):
                    result = self.trial(f'baseline_p{period}_{initial}', period, initial, True)
                    if not result['logs_and_paths_valid'] or any(
                            d['loss_fraction'] is None or d['loss_fraction'] > .05 for d in result['directions'].values()):
                        raise RuntimeError('Baseline path/traffic failed; fault tests not started')
            for repeat in range(self.repeats):
                periods = (10, 20) if repeat % 2 == 0 else (20, 10)
                for period in periods:
                    self.trial(f'fault_r{repeat+1}_p{period}', period, repeat % 2)
        except Exception as exc:
            save(self.out / 'error.json', dict(at=stamp(), error=repr(exc)))
            raise
        finally:
            password = None
            self.finish()


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-id', required=True)
    p.add_argument('--repeats', type=int, default=3)
    p.add_argument('--timeout-ms', type=int, default=120)
    p.add_argument('--bitrate', type=int, default=1000000)
    a = p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,70}', a.run_id) or not 1 <= a.repeats <= 5:
        p.error('Invalid run/repeats')
    if not 70 <= a.timeout_ms <= 250 or not 10000 <= a.bitrate <= 2000000:
        p.error('Timing/traffic limits')
    Comparison(a.run_id, a.repeats, a.timeout_ms, a.bitrate).run()
