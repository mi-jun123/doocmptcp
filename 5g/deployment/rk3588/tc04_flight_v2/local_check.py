"""Finite local UDP integration; never connects to boards or changes routes."""
import argparse
import json
from pathlib import Path
import socket
import subprocess
import sys
import time
import uuid

from air import experiment_config
from report import analyse

BASE=Path(__file__).resolve().parent
ROOT=BASE.parents[2]


def run(output=None):
    out=Path(output) if output else ROOT/'experiments/new_runs/rk3588'/('rolling_local_'+time.strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:4])
    out.mkdir(parents=True,exist_ok=False)
    session=uuid.uuid4().hex
    holders=[];addresses=[]
    try:
        for _ in range(6):
            s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);s.bind(('127.0.0.1',0))
            holders.append(s);addresses.append(list(s.getsockname()))
        configs={}
        for role in ('client','peer'):
            cfg=experiment_config(role,session,'software',30,'5g')
            cfg.update(warmup_s=.3,baseline_s=.3,fault_s=.7,reset_timeout_s=3,startup_timeout_s=3,max_duration_s=12)
            for p,ch in enumerate(cfg['channels']):
                a,b=addresses[2*p:2*p+2]
                ch.update(local=a if role=='client' else b,remote=b if role=='client' else a,interface=None)
            configs[role]=cfg
            (out/(role+'_config.json')).write_text(json.dumps(cfg,indent=2),encoding='utf-8')
    finally:
        for s in holders:s.close()
    processes=[];files=[];commands=[]
    try:
        for role in ('peer','client'):
            log=(out/(role+'_stdout.txt')).open('xb');files.append(log)
            proc=subprocess.Popen([sys.executable,'-X','utf8','-B',str(BASE/'endpoint.py'),
                '--config',str(out/(role+'_config.json')),'--output',str(out/'raw'/role)],stdout=log,stderr=subprocess.STDOUT)
            processes.append(proc)
            if role=='peer':time.sleep(.1)
        for role,proc in zip(('peer','client'),processes):
            commands.append(dict(role=role,exit=proc.wait(timeout=18)))
        assert all(r['exit']==0 for r in commands),commands
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=2)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
        for f in files:f.close()
    (out/'metadata.json').write_text(json.dumps(dict(run_id=out.name,session=session,environment='LOCAL_UDP_INTEGRATION',
        event_mode='software',clock_control='radio',clock_period_ms=20,timeout_ms=450,network_snapshot_unchanged=None)),encoding='utf-8')
    result=analyse(out)
    (out/'commands.json').write_text(json.dumps(commands,indent=2),encoding='utf-8')
    return verify_existing(out,result)


def verify_existing(out,result=None):
    out=Path(out)
    if result is None:result=json.loads((out/'analysis/summary.json').read_text('utf-8'))
    events=json.loads((out/'analysis/events.json').read_text('utf-8'))
    assert len(events)==2 and all(e['stable_five'] for e in events)
    assert all(e['autonomous_switch']['policy_reason']=='emergency_failover' for e in events)
    assert all(e['reset_complete'] for e in events)
    assert result['stop_reason']=='cases_completed'
    validation=dict(output=str(out),summary=result,local_only=True,events=len(events),
                    functional_checks_passed=True,
                    timing_acceptance_verified=result['communication_status']=='LOCAL_INTEGRATION_PASS',
                    note='Functional delivery/switch/reset checks are separate from timing acceptance; Windows monotonic resolution may leave 500 ms timing uncertain. No radio/5G/flight performance claim.')
    path=out/'local_validation.json'
    with path.open('x',encoding='utf-8') as f:json.dump(validation,f,ensure_ascii=False,indent=2)
    print(json.dumps(validation,ensure_ascii=False))
    return out


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path);p.add_argument('--verify-existing',type=Path)
    args=p.parse_args()
    if args.verify_existing:verify_existing(args.verify_existing)
    else:run(args.output)
