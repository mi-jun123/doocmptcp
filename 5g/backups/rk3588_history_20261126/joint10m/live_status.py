"""Read live bounded-run counters; does not start or modify a remote job."""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import sys

BASE=Path(__file__).resolve().parent
sys.path.insert(0,str(BASE.parent/'event_trace_201_v1'))
from remote201 import Boards,REMOTE,ROOT,stamp,save


def main(run_id):
    password=os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('SSH password: ')
    boards=Boards(password)
    result=dict(at=stamp())
    try:
        for role in ('client','peer'):
            with boards.clients[role].open_sftp() as s:
                with s.open(REMOTE+'/runs/'+run_id+'/'+role+'/radio_stats.jsonl','rb') as f:
                    rows=[]
                    for line in f.read().decode().splitlines():
                        try:rows.append(json.loads(line))
                        except ValueError:pass
                first,last=rows[0],rows[-1]
                result[role]=dict(elapsed_s=last['elapsed_s'],counters=last['counters'],
                                  wwan_rx_errors_delta=last['interface_counters']['wwan0']['rx_errors']-first['interface_counters']['wwan0']['rx_errors'],
                                  radio_rx_errors_delta=last['interface_counters']['eth1']['rx_errors']-first['interface_counters']['eth1']['rx_errors'])
                if role=='peer':
                    with s.open(REMOTE+'/runs/'+run_id+'/peer/cellular.jsonl','rb') as f:
                        samples=[]
                        for line in f.read().decode().splitlines():
                            try:
                                row=json.loads(line)
                                if row['kind']=='sample':samples.append(row)
                            except ValueError:pass
                    result['cellular']=dict(samples=len(samples),ping_success=[sum(r['pings'][i]['success'] for r in samples) for i in range(3)],
                                            dns_tests=sum(len(r['dns']) for r in samples),dns_success=sum(d['success'] for r in samples for d in r['dns']),
                                            tcp_tests=sum(r['tcp'] is not None for r in samples),tcp_success=sum(bool(r['tcp'] and r['tcp']['success']) for r in samples),
                                            https_tests=sum('https_default_resolver' in r for r in samples),
                                            https_exit0=sum(r['https_default_resolver']['exit']==0 for r in samples if 'https_default_resolver' in r))
                    with s.open(REMOTE+'/runs/'+run_id+'/peer/radio_frequency.jsonl','rb') as f:
                        rf=[json.loads(x) for x in f.read().decode().splitlines() if x.strip()]
                    result['rf']=dict(samples=len(rf),tty_restored=sum('TTY_RESTORED True' in r['raw']['stdout'] for r in rf),all_exit0=all(r['raw']['exit']==0 for r in rf))
        save(ROOT/'experiments/new_runs/rk3588'/run_id/'live_checks'/('check_'+result['at'].replace(':','').replace('.','')+'.json'),result)
        print(json.dumps(result,ensure_ascii=False),flush=True)
    finally:boards.close();password=None


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-id',required=True);a=p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',a.run_id):p.error('Invalid run ID')
    main(a.run_id)
