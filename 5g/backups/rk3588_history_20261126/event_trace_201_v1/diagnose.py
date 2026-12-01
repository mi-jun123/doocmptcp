"""Finite board-side reachability diagnostics; no network configuration changes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import getpass
import json
import os
import re

from remote201 import Boards, HOSTS, ROOT, save, stamp


def main(run_id):
    output = ROOT/'experiments/new_runs/rk3588'/run_id
    output.mkdir(parents=True, exist_ok=False)
    password = os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('SSH password: ')
    boards = Boards(password)
    def inspect(role):
        results = {}
        commands = {
            'hub_ping': 'ping -n -I wg0 -c 3 -i 0.2 -W 2 10.0.0.1',
            'public_ping': 'ping -n -I wwan0 -c 3 -i 0.2 -W 2 47.102.118.202',
            'services': 'systemctl is-active ec20 wg-quick@wg0',
            'wg': 'sudo -n wg show wg0',
            'wwan_counters': 'ip -s link show dev wwan0',
            'wg_service': 'sudo -n journalctl -u wg-quick@wg0 -n 20 --no-pager -o short-monotonic',
            'cpu': 'ps -eo pid,comm,pcpu --sort=-pcpu',
        }
        for key, command in commands.items():
            value=boards.execute(role,command,check=False,timeout=15)
            save(output/(role+'_'+key+'.json'),value)
            results[key]=dict(exit=value['exit'], stdout=value['stdout'] if key in ('hub_ping','public_ping','services','wg') else 'saved')
        save(output/(role+'_snapshot.json'),boards.snapshot(role))
        return results
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs={r:pool.submit(inspect,r) for r in HOSTS}
            results={r:j.result() for r,j in jobs.items()}
        save(output/'summary.json',dict(at=stamp(),roles=results,modifies_network=False))
        print(json.dumps(results,ensure_ascii=False),flush=True)
    finally:
        save(output/'orchestration.json',boards.events)
        boards.close()
        password=None


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-id',required=True)
    a=p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',a.run_id): p.error('Invalid run ID')
    main(a.run_id)
