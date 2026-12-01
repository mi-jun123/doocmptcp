"""Read-only snapshots and three finite probes per independent path, TX206/RX201."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import getpass
import json
import os
import re

from remote201 import Boards, HOSTS, ROOT, check_snapshot, save, stamp


def main(run_id):
    folder = ROOT/'experiments/new_runs/rk3588'/run_id
    folder.mkdir(parents=True, exist_ok=False)
    password = os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('Board SSH password: ')
    boards = Boards.__new__(Boards)
    boards.clients, boards.events = {}, []

    def inspect(role, host):
        result = dict(host=host, at=stamp(), status='UNVERIFIED')
        try:
            boards.clients[role] = Boards.connect(host, password)
            snapshot = boards.snapshot(role)
            save(folder/(role+'_snapshot.json'), snapshot)
            try:
                check_snapshot(snapshot)
                result['routing_preflight'] = True
            except Exception as exc:
                result.update(routing_preflight=False, routing_error=repr(exc))
            expected = {'client': {'eth0':'192.168.50.206','wg0':'10.0.0.4','eth1':'192.168.1.206'},
                        'peer': {'eth0':'192.168.50.201','wg0':'10.0.0.5','eth1':'192.168.1.201'}}[role]
            addresses = json.loads(snapshot['commands']['addresses']['stdout'])
            result['expected_addresses_present'] = all(any(x['ifname']==iface and any(a.get('local')==ip for a in x.get('addr_info',[])) for x in addresses) for iface,ip in expected.items())
            other = ('10.0.0.5','192.168.1.201') if role=='client' else ('10.0.0.4','192.168.1.206')
            probes = {}
            for iface, ip in zip(('wg0','eth1'), other):
                probe = boards.execute(role, f'ping -n -I {iface} -c 3 -i 0.2 -W 2 {ip}', check=False, timeout=12)
                save(folder/(role+'_ping_'+iface+'.json'), probe)
                probes[iface] = probe['exit']==0
            result['finite_ping_success'] = probes
            commands = {'wg_state':'sudo -n wg show wg0', 'kernel':'sudo -n journalctl -k -n 100 --no-pager -o short-monotonic',
                        'listeners':"sudo -n ss -lunp 'sport = :35924'", 'boot':'cat /proc/sys/kernel/random/boot_id'}
            for key, command in commands.items():
                save(folder/(role+'_'+key+'.json'), boards.execute(role, command, check=False))
            result['status'] = 'PREFLIGHT_READY' if result['routing_preflight'] and result['expected_addresses_present'] and all(probes.values()) else 'PREFLIGHT_FAILED'
        except Exception as exc:
            result['error'] = repr(exc)
        return result

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = {role: pool.submit(inspect, role, host) for role,host in HOSTS.items()}
            results = {role: job.result() for role,job in jobs.items()}
    finally:
        boards.close()
        password = None
        save(folder/'orchestration.json', boards.events)
    save(folder/'summary.json', dict(profile='tx206_rx201_v1', at=stamp(), roles=results, modifies_network=False,
                                     short_probe_only=True, switching_test_started=False))
    print(json.dumps(results, ensure_ascii=False), flush=True)
    return 0 if all(r['status']=='PREFLIGHT_READY' for r in results.values()) else 2


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}', args.run_id):
        parser.error('Invalid run ID')
    raise SystemExit(main(args.run_id))
