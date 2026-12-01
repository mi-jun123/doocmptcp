"""Read-only late verification; preserves the original cleanup-time evidence."""
import argparse
import datetime
import getpass
import hashlib
import json
import os
from pathlib import Path

from handover_report import manifest
from run_short import BASE, Boards, HOSTS, REMOTE, ROOT, check_snapshot, save, stamp


def verify(folder):
    output = folder/'postcheck'/datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    output.mkdir(parents=True, exist_ok=False)
    plan = json.loads((folder/'run_plan.json').read_text(encoding='utf-8'))
    reference = json.loads((BASE/'original_v2/reference.json').read_text(encoding='utf-8'))['source_sha256']
    password = os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('Board SSH password: ')
    boards = Boards.__new__(Boards)
    boards.clients, boards.events = {}, []
    results = {}
    try:
        for role, host in HOSTS.items():
            result = dict(at=stamp(), status='UNVERIFIED')
            results[role] = result
            try:
                boards.clients[role] = Boards.connect(host, password)
                snapshot = boards.snapshot(role)
                save(output/(role+'_snapshot.json'), snapshot)
                before = json.loads((folder/(role+'_before.json')).read_text(encoding='utf-8'))
                result.update(routes_unchanged=json.loads(before['commands']['routes']['stdout']) == json.loads(snapshot['commands']['routes']['stdout']),
                              eth0_unchanged=[x for x in json.loads(before['commands']['addresses']['stdout']) if x['ifname']=='eth0'] == [x for x in json.loads(snapshot['commands']['addresses']['stdout']) if x['ifname']=='eth0'],
                              no_experiment_endpoint_processes=not snapshot['processes'])
                try:
                    check_snapshot(snapshot)
                    result['independent_routes_verified'] = True
                except Exception as exc:
                    result.update(independent_routes_verified=False, route_error=repr(exc))
                hashes = {}
                with boards.clients[role].open_sftp() as sftp:
                    sftp.get_channel().settimeout(10)
                    for release in ([plan['release']] + ([REMOTE+'/ack_switch_v2/releases/32fec453a914f0ba'] if role == 'client' else [])):
                        prefix = '/original_v2/' if release == plan['release'] else '/'
                        hashes[release] = {}
                        for name in reference:
                            with sftp.open(release+prefix+name, 'rb') as stream:
                                hashes[release][name] = hashlib.sha256(stream.read()).hexdigest()
                save(output/(role+'_source_hashes.json'), hashes)
                result['core_unchanged'] = all(h == reference for h in hashes.values())
                kernel = boards.execute(role, 'sudo -n journalctl -k -n 240 --no-pager -o short-monotonic', check=False)
                save(output/(role+'_kernel.json'), kernel)
                keys = ('routes_unchanged', 'eth0_unchanged', 'no_experiment_endpoint_processes',
                        'independent_routes_verified', 'core_unchanged')
                result['status'] = 'VERIFIED_CURRENT_STATE' if all(result.get(k) is True for k in keys) else 'CURRENT_STATE_ANOMALY'
            except Exception as exc:
                result['error'] = repr(exc)
    finally:
        boards.close()
        password = None
        save(output/'summary.json', dict(at=stamp(), roles=results, modifies_network=False,
                                         original_final_state_preserved=True))
        save(output/'orchestration.json', boards.events)
        (output/'verify_after.py').write_bytes(Path(__file__).read_bytes())
        manifest(output)
    print(json.dumps(dict(output=str(output), roles=results), ensure_ascii=False), flush=True)
    return 0 if all(r['status']=='VERIFIED_CURRENT_STATE' for r in results.values()) else 2


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    raise SystemExit(verify(args.folder))
