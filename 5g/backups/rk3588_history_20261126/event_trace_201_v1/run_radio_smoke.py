"""Five-second TX206 -> RX201 radio UDP echo proof; not a switching test."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import time

from deploy_only import deploy_board, mkdirs
from handover_report import manifest
from remote201 import Boards, HOSTS, REMOTE, ROOT, check_snapshot, save, stamp

BASE = Path(__file__).resolve().parent


def main(run_id):
    output = ROOT/'experiments/new_runs/rk3588'/run_id
    output.mkdir(parents=True, exist_ok=False)
    release = REMOTE+'/event_trace_201_v1/releases/'+run_id+'_radio_tools'
    folders = {r:REMOTE+'/runs/'+run_id+'/radio_smoke/'+r for r in HOSTS}
    password = os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('Board SSH password: ')
    reference = json.loads((BASE/'original_v2/reference.json').read_text(encoding='utf-8'))['source_sha256']
    payload = {'radio_udp_probe.py':hashlib.sha256((BASE/'radio_udp_probe.py').read_bytes()).hexdigest()}
    boards = None
    results, before, final, issues = {}, {}, {}, []
    save(output/'run_plan.json',dict(at=stamp(),run_id=run_id,profile='tx206_rx201_v1',test='radio_only_udp_echo',
                                    sender='192.168.1.206',receiver='192.168.1.201',port=35925,
                                    client_duration_s=5,server_duration_s=7,hz=30,switching_test=False))
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs={r:pool.submit(deploy_board,r,h,password,release,payload,reference) for r,h in HOSTS.items()}
            deployed={r:j.result() for r,j in jobs.items()}
        save(output/'deployment.json',deployed)
        if not all(x['status']=='DEPLOYED_FILES_VERIFIED_NOT_EXECUTED' for x in deployed.values()):
            raise RuntimeError('Radio probe deployment failed')
        boards=Boards(password)
        for role in HOSTS:
            before[role]=boards.snapshot(role)
            save(output/(role+'_before.json'),before[role])
            check_snapshot(before[role])
            state=boards.execute(role,"sudo -n ss -H -lunp 'sport = :35925'",check=True)
            if state['stdout'].strip():raise RuntimeError('Radio smoke port occupied: '+role)
            with boards.clients[role].open_sftp() as sftp:
                try:sftp.stat(folders[role])
                except FileNotFoundError:mkdirs(sftp,folders[role])
                else:raise FileExistsError('Remote radio smoke directory already exists')
        def command(role):
            argv=['sudo','-n','timeout','--signal=TERM','--kill-after=2','11','python3','-B',release+'/radio_udp_probe.py',
                  'server' if role=='peer' else 'client','--bind','192.168.1.201' if role=='peer' else '192.168.1.206',
                  '--port','35925','--seconds','7' if role=='peer' else '5','--output',folders[role]+('/server.json' if role=='peer' else '/client.jsonl')]
            argv += ['--receive-log',folders[role]+'/receiver.jsonl'] if role=='peer' else ['--peer','192.168.1.201','--hz','30']
            return shlex.join(argv)
        print(stamp()+' radio receiver201 starting; dedicated port35925, no fault/config changes',flush=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            peer=pool.submit(boards.execute,'peer',command('peer'),False,15)
            ready=False
            for _ in range(20):
                try:
                    with boards.clients['peer'].open_sftp() as sftp:
                        sftp.get_channel().settimeout(2)
                        with sftp.open(folders['peer']+'/receiver.jsonl','rb') as stream:
                            ready=b'"receiver_start"' in stream.read()
                    if ready:break
                except OSError:pass
                if peer.done():break
                time.sleep(.1)
            if ready:
                print(stamp()+' receiver ready; sender206 transmitting for5seconds at30Hz',flush=True)
                client=pool.submit(boards.execute,'client',command('client'),False,15)
                results['client']=client.result(timeout=17)
            else:issues.append('Receiver did not become ready; sender not started')
            results['peer']=peer.result(timeout=17)
        save(output/'launch_results.json',results)
    except Exception as exc:
        issues.append(repr(exc))
        save(output/'error.json',dict(at=stamp(),error=repr(exc)))
    finally:
        if boards:
            for role in HOSTS:
                try:
                    with boards.clients[role].open_sftp() as sftp:
                        files=('server.json','receiver.jsonl') if role=='peer' else ('client.jsonl','client.summary.json')
                        local=output/'raw'/role
                        local.mkdir(parents=True,exist_ok=True)
                        for name in files:sftp.get(folders[role]+'/'+name,str(local/name))
                    after=boards.snapshot(role)
                    save(output/(role+'_after.json'),after)
                    final[role]=dict(routes_unchanged=json.loads(before[role]['commands']['routes']['stdout'])==json.loads(after['commands']['routes']['stdout']),
                                     eth0_unchanged=[x for x in json.loads(before[role]['commands']['addresses']['stdout']) if x['ifname']=='eth0']==[x for x in json.loads(after['commands']['addresses']['stdout']) if x['ifname']=='eth0'],
                                     no_experiment_processes=not after['processes'])
                    listener=boards.execute(role,"sudo -n ss -H -lunp 'sport = :35925'",check=False)
                    save(output/(role+'_port_after.json'),listener)
                    final[role]['port_released']=listener['exit']==0 and not listener['stdout'].strip()
                    if not all(final[role].values()):issues.append(role+': final state check failed')
                except Exception as exc:issues.append(role+': collection/state: '+repr(exc))
            save(output/'orchestration.json',boards.events)
            boards.close()
        password=None
        save(output/'final_state.json',dict(at=stamp(),roles=final))
    measured={}
    try:
        measured=json.loads((output/'raw/client/client.summary.json').read_text(encoding='utf-8'))
        a=[json.loads(s) for s in (output/'raw/client/client.jsonl').read_text(encoding='utf-8').splitlines()]
        b=[json.loads(s) for s in (output/'raw/peer/receiver.jsonl').read_text(encoding='utf-8').splitlines()]
        sent={r['seq'] for r in a if r['kind']=='sent'}
        confirmed={r['seq'] for r in a if r['kind']=='received'}
        delivered={r['seq'] for r in b if r['kind']=='data'}
        measured.update(peer_unique_received=len(delivered),sequence_sets_equal=bool(sent) and sent==confirmed==delivered)
        if not measured['sequence_sets_equal']:issues.append('Sent/receiver/ACK sequence sets differ')
        if any(results.get(r,{}).get('exit')!=0 for r in HOSTS):issues.append('A bounded job failed')
    except Exception as exc:issues.append('Radio measurements incomplete: '+repr(exc))
    status='RADIO_SOURCE_SINK_VERIFIED' if not issues else 'RADIO_TEST_INCOMPLETE'
    save(output/'summary.json',dict(at=stamp(),status=status,measured=measured,issues=issues,switching_test=False,performance_verdict=None))
    lines=['# 206发送 → 201接收：5秒电台单路UDP短测','',f'状态：`{status}`。','',
           '本轮只测试192.168.1.206→192.168.1.201电台单路的小UDP回显，30 Hz、5秒；不是V2主备切换或吞吐容量测试。', '',
           json.dumps(measured,ensure_ascii=False,indent=2),'', '异常：'+('; '.join(issues) if issues else '无')]
    (output/'RESULTS.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    for name in ('run_radio_smoke.py','radio_udp_probe.py'):
        (output/name).write_bytes((BASE/name).read_bytes())
    manifest(output)
    print(json.dumps(dict(output=str(output),status=status,measured=measured,issues=issues),ensure_ascii=False),flush=True)
    return 0 if not issues else 2


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-id',required=True)
    a=p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',a.run_id):p.error('Invalid run ID')
    raise SystemExit(main(a.run_id))
