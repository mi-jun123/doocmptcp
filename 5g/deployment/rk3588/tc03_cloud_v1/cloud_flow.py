"""Board-side A-derived plan; all traffic shaping is done by the cloud receiver."""
from pathlib import Path
from auto_plan import AutoPaused,case_path_limits,make_plan,radio_condition
from common import read_json,split_warmup_matches,write_json
from measurement import throughput_mbps


def verify_shaping(mode, receiver, plan):
    shape = receiver.get('cloud_shaping') or {}
    if not shape.get('verified'):
        raise AutoPaused('CLOUD_'+mode+'_SHAPING_NOT_VERIFIED')
    if mode == 'C' and plan.get('c_radio_unlimited'):
        if (not shape.get('radio_unlimited') or not shape.get('radio_bypass_verified')
                or shape.get('path_limits') != case_path_limits(plan, 'C')):
            raise AutoPaused('CLOUD_C_RADIO_BYPASS_NOT_VERIFIED')
    if plan.get('c_5g_unlimited'):
        if mode == 'B' and (not shape.get('cleanup_verified') or not shape.get('B_shaper_released_before_C')):
            raise AutoPaused('CLOUD_B_SHAPER_NOT_RELEASED')
        if mode == 'C' and (shape.get('applied') is not False or not shape.get('fiveg_bypass_verified')
                or set(shape.get('unlimited_paths', [])) != {'5g', 'radio'}
                or not shape.get('B_shaper_released_before_C')):
            raise AutoPaused('CLOUD_C_BOTH_PATHS_UNLIMITED_NOT_VERIFIED')
    if mode == 'C' and not shape.get('cleanup_verified'):
        raise AutoPaused('CLOUD_SHAPING_RESTORE_NOT_VERIFIED')
    return shape


def verify_stage(config, mode, sender, receiver):
    identity = (config['run_id'], config['pair_id'], mode, sender.get('session_id'))
    keys = ('run_id', 'pair_id', 'mode', 'session_id')
    if (any(tuple(record.get(k) for k in keys) != identity for record in (sender, receiver))
            or not identity[-1]):
        raise AutoPaused('STAGE_IDENTITY_MISMATCH', mode)
    if (sender.get('status') != 'COMPLETE' or sender.get('error') or receiver.get('status') != 'COMPLETE'
            or receiver.get('error') or receiver.get('complete_window') is not True):
        raise AutoPaused('STAGE_WINDOW_INCOMPLETE', mode)
    window = receiver['window']
    if not split_warmup_matches(window,config.get('warmup_s',0)):
        raise AutoPaused('STAGE_WARMUP_MISMATCH', mode)
    duration = config.get('window_s', 60)
    start, end = window.get('window_start_ns'), window.get('window_end_ns')
    if (window.get('window_s') != duration or window.get('n') != config.get('n', 10)
            or type(start) is not int or type(end) is not int or end-start != round(duration*1e9)):
        raise AutoPaused('STAGE_WINDOW_MISMATCH', mode)
    if not (sender.get('path_and_counter_evidence', {}).get('path_evidence') or {}).get('verified'):
        raise AutoPaused('STAGE_PATH_EVIDENCE_MISSING', mode)


def prior_stage(folder, local_folder, config, mode):
    if (read_json(folder/'config.json') != config
            or read_json(folder/'source_sha256.json') != read_json(local_folder/'source_sha256.json')):
        raise AutoPaused('STAGE_RELEASE_MISMATCH', mode)
    pair = read_json(folder/'pair_result.json')
    sender = read_json(folder/mode/'sender_result.json')
    receiver = read_json(folder/mode/'receiver_result.json')
    if pair.get('stage') != mode or pair.get('cancelled') or pair.get('paused') or pair.get('results') != [sender]:
        raise AutoPaused('STAGE_COMPLETION_NOT_CONFIRMED', mode)
    verify_stage(config, mode, sender, receiver)
    return sender, receiver


def execute(config,folder,stop,run_case,admit=None,*,stage=None,resume_from=()):
    folder=Path(folder);results=[];owned=[];plan=None;pause=None;cc_pause=None;shapes={};radio=None
    try:
        modes = ('A','B','C') if stage is None else (stage,)
        if stage is not None:
            expected = {'A':(), 'B':('A',), 'C':('A','B')}[stage]
            if len(resume_from) != len(expected):
                raise AutoPaused('STAGE_HISTORY_REQUIRED', stage)
            for mode, earlier in zip(expected, map(Path, resume_from)):
                sender, receiver = prior_stage(earlier, folder, config, mode)
                owned.extend(x for x in sender.get('owned_endpoint_tuples', []) if x not in owned)
                if mode == 'A':
                    plan = make_plan(config, dict(sender, receiver_result=receiver))
                if read_json(earlier/'auto_plan.json') != plan:
                    raise AutoPaused('STAGE_FROZEN_PLAN_MISMATCH', mode)
                if mode == 'B':
                    shape = verify_shaping('B', receiver, plan)
                    if shape.get('plan') != plan:
                        raise AutoPaused('STAGE_B_PLAN_MISMATCH')
                    shapes[mode] = shape
                    radio = radio_condition(plan, throughput_mbps(receiver['window']['unique_bytes'], receiver['window']['window_s']))
            if plan is not None:
                write_json(folder/'auto_plan.json',plan)
        for mode in modes:
            if stop.is_set():raise AutoPaused('CLOUD_WORKFLOW_CANCELLED')
            if admit is not None:admit(mode)
            current=dict(config)
            if plan:current['_cloud_plan']=plan
            value=run_case(current,mode,folder/mode,stop,previous_endpoints=owned);results.append(value)
            if value.get('pause_requested'):
                cc_pause=value['pause_reason'];raise AutoPaused('CC_GATE_PAUSED',cc_pause['message'])
            if value.get('status')!='COMPLETE' or value.get('error'):raise AutoPaused(mode+'_FAILED')
            for row in value.get('owned_endpoint_tuples',[]):
                if row not in owned:owned.append(row)
            rr=read_json(folder/mode/'receiver_result.json')
            if stage is not None:verify_stage(config, mode, value, rr)
            if mode=='A':
                plan=make_plan(config,dict(value,receiver_result=rr));write_json(folder/'auto_plan.json',plan)
            else:
                shape=verify_shaping(mode, rr, plan)
                if stage is not None and shape.get('plan') != plan:
                    raise AutoPaused('STAGE_'+mode+'_PLAN_MISMATCH')
                shapes[mode]=shape
                if mode=='B':
                    radio=radio_condition(plan,throughput_mbps(rr['window']['unique_bytes'],rr['window']['window_s']))
                    write_json(folder/'after_B_decision.json',dict(radio=radio,limits_changed=bool(plan.get('c_5g_unlimited')),
                        B_budget_retuned=False,change_basis='predeclared mode policy; B budget not recomputed',
                        B_shaper_released_before_C=bool(shape.get('B_shaper_released_before_C')),
                        c_path_limits=case_path_limits(plan,'C'),c_radio_unlimited=plan.get('c_radio_unlimited',False),
                        c_5g_unlimited=plan.get('c_5g_unlimited',False)))
            if stage is None and mode!='C' and stop.wait(1):raise AutoPaused('CLOUD_WORKFLOW_CANCELLED')
    except Exception as exc:
        pause=exc.result if isinstance(exc,AutoPaused) else AutoPaused('CLOUD_WORKFLOW_ERROR',str(exc)).result
        write_json(folder/'auto_pause.json',pause)
    unlimited=bool(plan and plan.get('c_radio_unlimited'));both=bool(plan and plan.get('c_5g_unlimited'))
    result={'design':'A_unshaped_B_radio_C_unshaped_cloud_ingress_v3' if both else 'A_unshaped_B_radio_C_5g_radio_unlimited_cloud_ingress_v2' if unlimited else 'A_unshaped_then_frozen_BC_cloud_ingress_v1','status':'PAUSED' if pause else 'COMPLETE',
        'pause_reason':pause,'plan':plan,'classification_verified':bool(shapes.get('B',{}).get('verified') and shapes.get('C',{}).get('verified')),
        'cleanup_verified':bool(shapes.get('C',{}).get('cleanup_verified')),'radio_target_condition':radio,
        'location':'cloud_ingress','board_kernel_replaced':False,'limits_retuned_after_B':False,'c_total_cap_bps':None,
        'c_radio_unlimited':unlimited,'c_5g_unlimited':both,'matched_BC_radio_limits':not unlimited,
        'C_path_limits':case_path_limits(plan,'C') if plan else None}
    if stage is not None:result['stage']=stage
    write_json(folder/'auto_result.json',result)
    return results,cc_pause,pause,result
