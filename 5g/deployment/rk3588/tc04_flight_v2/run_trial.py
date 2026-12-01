"""Explicit automatic test entry: prepare, arm, start, finite wait, collect.

Executing this script intentionally deploys and starts a real two-board trial.
No code import, local_check, replay or unit test invokes it automatically.
"""
import argparse
import json
from pathlib import Path
import time
import uuid

import air
import flight_tools

TERMINAL={'COMPLETED','INTERRUPTED_AFTER_START','WORKER_FAILED','EXECUTION_TIMEOUT','AGENT_ERROR',
          'CANCELLED_BEFORE_START','WAIT_EXPIRED'}


def current_states(output):
    dirs=sorted((output/'control').glob('action_*_status'))
    if not dirs:return {}
    r=json.loads((dirs[-1]/'result.json').read_text('utf-8'))
    return {role:r.get(role,{}).get('last',{}).get('state') for role in ('peer','client')}


def run(run_id,mode='software',observe_seconds=60,profile=None,preferred='5g',initial_path='5g',*,software_seconds=26,sender_device=None):
    output=air.ROOT/'experiments/new_runs/rk3588'/run_id
    arm_attempted=False;finished=False
    try:
        air.controller('prepare',run_id,preferred,600,mode,observe_seconds,initial_path,profile,
                       software_seconds=software_seconds,sender_device=sender_device)
        arm_attempted=True
        air.controller('arm',run_id,preferred)
        air.controller('start',run_id,preferred)
        cfg=json.loads((output/'client_config.json').read_text('utf-8'))
        deadline=time.monotonic()+cfg['max_duration_s']+20
        while time.monotonic()<deadline:
            air.controller('status',run_id,preferred)
            states=current_states(output)
            if len(states)==2 and all(v in TERMINAL for v in states.values()):
                finished=True;break
            time.sleep(3)
        if not finished:raise TimeoutError('Finite trial wait exceeded; cancelling this run only')
        if mode=='software':
            # Reuse the existing controlled-test collector and daily CSV exporter.
            air.controller('collect',run_id,preferred)
        else:
            flight_tools.collect(run_id)
        if not (output/'collection_completed.json').exists():
            raise RuntimeError('Partial collection; preserve this run and retry collect when reachable')
        index=json.loads((output/'collection_completed.json').read_text('utf-8'))
        dataset=output/index['dataset']
        if not (dataset/'analysis/summary.json').exists():
            raise RuntimeError('Raw evidence collected but analysis incomplete; inspect analysis_error.json')
        summary=json.loads((dataset/'analysis/summary.json').read_text('utf-8'))
        good=(summary.get('communication_status')=='PASS' if mode=='software' else summary.get('observation_started') is True)
        print(json.dumps({'run_id':run_id,'collection':str(output/'collection_completed.json'),
                          'summary':summary,'communication_or_observation_passed':good},ensure_ascii=False))
        if not good:raise RuntimeError('Trial failed or observation never started; all evidence retained')
        return output
    finally:
        if arm_attempted and not finished:
            # A failed/partial ARM can leave a gate waiting; cancel is also required then.
            try:air.controller('cancel',run_id,preferred)
            except Exception as exc:
                print(json.dumps({'cancel_error':str(exc),'run_id':run_id,
                    'board_local_deadline_retained':True},ensure_ascii=False))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-id',default='tc04_roll_'+time.strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:4])
    p.add_argument('--mode',choices=['software','natural'],default='software')
    p.add_argument('--observe-seconds',type=int,choices=range(8,1201),default=60,metavar='8..1200')
    p.add_argument('--policy-config',type=Path)
    p.add_argument('--preferred',choices=['5g','radio'],default='5g')
    p.add_argument('--initial-path',choices=['5g','radio'],default='5g')
    p.add_argument('--software-seconds',type=int,choices=range(23,1201),default=26,metavar='23..1200')
    p.add_argument('--sender-device',choices=['206','213'])
    a=p.parse_args();run(a.run_id,a.mode,a.observe_seconds,a.policy_config,a.preferred,a.initial_path,
                        software_seconds=a.software_seconds,sender_device=a.sender_device)
