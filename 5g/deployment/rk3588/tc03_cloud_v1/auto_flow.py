"""A completes first; derive immutable budgets once, then execute B and C."""
from pathlib import Path
import time

from auto_plan import AutoPaused,make_plan,radio_condition
from auto_tc import Lease,precheck
from common import read_json,write_json
from measurement import throughput_mbps


def execute(config,folder,stop,run_case,precheck_fn=None,lease_factory=None):
    folder=Path(folder);results=[];owned=[];cc_pause=None;pause=None;plan=None
    checkpoints={};classification=False;radio=None
    def mode_run(mode):
        nonlocal cc_pause
        if stop.is_set():raise AutoPaused('CANCELLED_BEFORE_'+mode)
        result=run_case(config,mode,folder/mode,stop,previous_endpoints=owned)
        results.append(result)
        for item in result.get('owned_endpoint_tuples',[]):
            if item not in owned:owned.append(item)
        if result.get('pause_requested'):
            cc_pause=result['pause_reason'];raise AutoPaused('CC_GATE_PAUSED',cc_pause['message'])
        return result
    try:
        before=(precheck_fn or precheck)(config,folder)
        a=mode_run('A')
        observation=dict(a)
        file=folder/'A/receiver_result.json'
        observation['receiver_result']=read_json(file) if file.exists() else None
        plan=make_plan(config,observation)
        write_json(folder/'auto_plan.json',plan)
        if stop.is_set():raise AutoPaused('CANCELLED_AFTER_A')
        # A socket/Guard has already closed before entering this context.
        with (lease_factory or Lease)(folder/'auto_shaping',plan,before) as lease:
            checkpoints['before_B']=lease.checkpoint('before_B')
            b=mode_run('B');checkpoints['after_B']=lease.checkpoint('after_B')
            if b.get('status')!='COMPLETE' or b.get('error'):raise AutoPaused('B_FAILED_STOP_BEFORE_C')
            rr=read_json(folder/'B/receiver_result.json')
            actual=throughput_mbps(rr['window'].get('unique_bytes'),rr['window'].get('window_s')) if rr.get('complete_window') else None
            radio=radio_condition(plan,actual)
            write_json(folder/'after_B_decision.json',dict(radio=radio,limits_changed=False,
                c_path_limits=plan['paths'],c_total_cap_bps=None,
                note='C continues with the limits frozen after A; B is not used to retune the denominator'))
            if stop.wait(1):raise AutoPaused('CANCELLED_AFTER_B')
            checkpoints['before_C']=lease.checkpoint('before_C')
            c=mode_run('C');checkpoints['after_C']=lease.checkpoint('after_C')
            if c.get('status')!='COMPLETE' or c.get('error'):raise AutoPaused('C_FAILED')
            def progressed(begin,end,path):
                first=checkpoints[begin][path].get('class_bytes');last=checkpoints[end][path].get('class_bytes')
                return type(first) is int and type(last) is int and last>first
            classification=(progressed('before_B','after_B','radio')
                and all(progressed('before_C','after_C',path) for path in ('5g','radio')))
            if not classification:raise AutoPaused('TEST_CLASS_COUNTER_PROGRESS_NOT_VERIFIED')
    except Exception as exc:
        pause=exc.result if isinstance(exc,AutoPaused) else AutoPaused('AUTO_WORKFLOW_ERROR',type(exc).__name__+': '+str(exc)).result
        write_json(folder/'auto_pause.json',pause)
    result=dict(design='A_unshaped_then_frozen_BC_paths_v1',status='PAUSED' if pause else 'COMPLETE',
        pause_reason=pause,plan=plan,checkpoints=checkpoints,classification_verified=classification,
        radio_target_condition=radio,shaping_applied_in_A=False,limits_retuned_after_B=False,
        c_total_cap_bps=None,cleanup_verified=False,formal_flight_acceptance=False)
    cleanup=folder/'auto_shaping/cleanup.json'
    if cleanup.exists():result['cleanup_verified']=read_json(cleanup).get('restored',False)
    if not pause and not result['cleanup_verified']:
        pause=AutoPaused('SHAPER_CLEANUP_NOT_VERIFIED').result;result.update(status='PAUSED',pause_reason=pause)
        write_json(folder/'auto_pause.json',pause)
    write_json(folder/'auto_result.json',result)
    return results,cc_pause,pause,result
