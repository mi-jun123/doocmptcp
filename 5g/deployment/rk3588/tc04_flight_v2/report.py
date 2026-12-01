"""Offline TC04 analysis. External flight fields stay null; bench is not flight acceptance."""
import argparse
from collections import defaultdict
import csv
import hashlib
import importlib.util
import json
from pathlib import Path


def read(path):
    if not path.exists():return []
    return [dict(json.loads(line),source_line=i) for i,line in enumerate(path.read_text(encoding='utf-8').splitlines(),1) if line.strip()]


def save(path,value):
    with path.open('x',encoding='utf-8') as f:json.dump(value,f,ensure_ascii=False,indent=2)


def causal_bounds(t_peer, samples, boot, peer_resolution=1, reference_resolution=1):
    """No cross-clock subtraction or assumed symmetric delay/drift.

    A sends -> B sends (before target RX) gives a lower bound in A's clock.
    target RX -> B receives a later request -> A receives gives an upper bound.
    Only local B ordering and message causality are used. Same boots required.
    """
    valid=[s for s in samples if s.get('b_boot_id')==boot and s['a_send_ns']<=s['a_recv_ns']
           and s['b_recv_ns']<=s['b_send_ns']]
    before=[s for s in valid if s['b_send_ns']+peer_resolution<=t_peer-peer_resolution]
    after=[s for s in valid if s['b_recv_ns']-peer_resolution>=t_peer+peer_resolution]
    if not before or not after:return None
    lower=max(before,key=lambda s:s['a_send_ns']);upper=min(after,key=lambda s:s['a_recv_ns'])
    lo,hi=lower['a_send_ns']-reference_resolution,upper['a_recv_ns']+reference_resolution
    if lo>hi:return None
    return dict(lower_ns=lo,upper_ns=hi,lower_sync_seq=lower['sync_seq'],upper_sync_seq=upper['sync_seq'],
                method='causal_control_bracket',lower_source_line=lower.get('source_line'),upper_source_line=upper.get('source_line'))


def five_packets(packets):
    seen=set();chain=[]
    for p in sorted(packets,key=lambda x:(x['t_ns'],x.get('source_line',0))):
        if p['seq'] not in seen:chain.append(p);seen.add(p['seq'])
    chain=chain[:5]
    stable=len(chain)==5 and [p['seq'] for p in chain]==list(range(chain[0]['seq'],chain[0]['seq']+5))
    return chain,stable


def timing(lower_ms,upper_ms):
    if lower_ms is None:return 'CLOCK_UNVERIFIED'
    if upper_ms<0:return 'INVALID_NEGATIVE_DELAY'
    if lower_ms<0:return 'ORDER_UNCERTAIN'
    if upper_ms<=500:return 'PASS'
    if lower_ms>500:return 'FAIL_OVER_500MS'
    return 'UNCERTAIN_AT_500MS'


def table(path,rows):
    fields=list(rows[0]) if rows else ['event_id','result']
    with path.open('x',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader()
        for r in rows:writer.writerow({k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in r.items()})


def analyse(run,output_name='analysis'):
    if not output_name.replace('_','').isalnum():raise ValueError('Output must be a new direct child directory name')
    run=Path(run);out=run/output_name;out.mkdir(exist_ok=False)
    meta=json.loads((run/'metadata.json').read_text(encoding='utf-8'))
    a=read(run/'raw/client/events.jsonl');b=read(run/'raw/peer/events.jsonl')
    astart=next((r for r in a if r['kind']=='start'),None);bstart=next((r for r in b if r['kind']=='start'),None)
    sync=[r for r in a if r['kind']=='sync_sample']
    peer_capture=read(run/'capture/peer/index.jsonl');source_capture=read(run/'capture/client/index.jsonl')
    policy_spec=importlib.util.spec_from_file_location('frozen_rolling_policy_analysis',Path(__file__).with_name('policy_analysis.py'))
    policy_module=importlib.util.module_from_spec(policy_spec);policy_spec.loader.exec_module(policy_module)
    save(out/'policy_analysis.json',policy_module.summarise_policy(a))
    if meta.get('event_mode') == 'natural':
        spec = importlib.util.spec_from_file_location('prepared_tc04_natural', Path(__file__).with_name('natural.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.analyse_observation(out, meta, a, b, source_capture, peer_capture, causal_bounds, five_packets)
    rows=[];timeline=[]
    for trial in (r for r in a if r['kind']=='trial_begin'):
        eid=trial['event_id'];path=trial['target_path']
        events=[r for r in a if r.get('event_id')==eid]
        fault=next((r for r in events if r['kind']=='fault_start'),None)
        cancelled=any(r['kind']=='trial_cancelled' for r in events)
        receiver=[r for r in b if r['kind']=='deliver' and r.get('message')=='probe' and r.get('unique') is True
                  and r.get('event_id')==eid and r.get('path')==path]
        chain,stable=five_packets(receiver)
        first=chain[0] if chain else None
        bounds=None;lower=upper=None
        clocks_ok=astart and bstart and len({r['boot_id'] for r in a})==1 and len({r['boot_id'] for r in b})==1
        if first and fault and clocks_ok:
            bounds=causal_bounds(first['t_ns'],sync,first['boot_id'],bstart['resolution_ns'],astart['resolution_ns'])
            if bounds:
                lower=(bounds['lower_ns']-fault['effective_after_ns']-astart['resolution_ns'])/1e6
                upper=(bounds['upper_ns']-fault['effective_before_ns']+astart['resolution_ns'])/1e6
        tstatus=timing(lower,upper)
        switch=next((r for r in events if r['kind']=='switch' and r['new_path']==path and r['old_path']==trial['source_path']),None)
        reset=next((r for r in events if r['kind']=='reset_complete'),None)
        gaps=[(y['t_ns']-x['t_ns'])/1e6 for x,y in zip(chain,chain[1:])]
        tx=[r for r in events if r['kind']=='tx_attempt' and r.get('message')=='probe']
        txg=[(y['t_ns']-x['t_ns'])/1e6 for x,y in zip(tx,tx[1:])]
        captured=[]
        transmitted=[]
        for r in chain:
            captured.append([c['packet_number'] for c in peer_capture if c.get('kind')=='probe' and c.get('seq')==r['seq']
                             and c.get('event_id')==eid and c.get('path')==path and c.get('direction')=='in'
                             and c.get('session')==meta['session'] and c.get('interface')==bstart['config']['channels'][path]['interface']])
            transmitted.append([c['packet_number'] for c in source_capture if c.get('kind')=='probe' and c.get('seq')==r['seq']
                                and c.get('event_id')==eid and c.get('path')==path and c.get('direction')=='out'
                                and c.get('session')==meta['session'] and c.get('interface')==astart['config']['channels'][path]['interface']])
        # For loopback integration no physical interface/capture claim is made.
        cap_ok=bool(source_capture and peer_capture and chain and all(captured) and all(transmitted))
        reset_ok=bool(reset and all(reset['ready']) and reset['active']==reset['next_source_path'])
        source_ok=bool(fault and fault['active']==trial['source_path'] and fault['path']==trial['source_path'])
        problems=[]
        if cancelled:problems.append('TRIAL_CANCELLED')
        if not source_ok:problems.append('FAULT_SOURCE_UNVERIFIED')
        if not switch:problems.append('AUTONOMOUS_SWITCH_MISSING')
        if not stable:problems.append('RECOVERY_FIRST_FIVE_UNCONFIRMED')
        if not reset_ok:problems.append('RESET_INCOMPLETE')
        if tstatus!='PASS':problems.append(tstatus)
        if not cap_ok and meta['environment']!='LOCAL_UDP_INTEGRATION':problems.append('DUAL_CAPTURE_PACKET_MATCH_MISSING')
        if not meta.get('network_snapshot_unchanged',False) and meta['environment']!='LOCAL_UDP_INTEGRATION':problems.append('NETWORK_RESTORE_UNVERIFIED')
        result='PASS' if not problems else 'NOT_EVALUABLE' if tstatus=='CLOCK_UNVERIFIED' else 'FAIL_OR_INCOMPLETE'
        row=dict(event_id=eid,direction=('5g_to_radio' if trial['source_path']==0 else 'radio_to_5g'),
                 event_class='CONTROLLED',event_category='software_channel_tx_rx',waypoint_id=None,actual_altitude_m=None,
                 planned_altitude_m=None,altitude_reference=None,t0=fault,t1=first,mapped_t1=bounds,
                 delay_ms=(lower+upper)/2 if lower is not None else None,
                 uncertainty_ms=(upper-lower)/2 if lower is not None else None,delay_lower_ms=lower,delay_upper_ms=upper,
                 timing_status=tstatus,stable_five=stable,first_five_seq=[r['seq'] for r in chain],receive_gaps_ms=gaps,
                 fifth_confirmation_ns=chain[-1]['t_ns'] if len(chain)==5 else None,
                 probe_interval_mean_ms=sum(txg)/len(txg) if txg else None,probe_interval_max_ms=max(txg) if txg else None,
                 probe_attempts=len(tx),probe_tx_gaps_ms=txg,autonomous_switch=switch,reset=reset,
                 reset_complete=reset_ok,capture_packets=captured,source_capture_packets=transmitted,capture_match=cap_ok,communication_result=result,
                 formal_flight_result='NOT_ASSESSED_EXTERNAL_FIELDS_EMPTY',problems=problems,
                 inter_trigger_interval_ms=None,wait_after_previous_reset_ms=None,
                 replay_consistency='CONSISTENT' if not problems else 'MISSING_OR_ANOMALOUS')
        if rows and fault and rows[-1]['t0']:
            row['inter_trigger_interval_ms']=(fault['t_ns']-rows[-1]['t0']['t_ns'])/1e6
            if rows[-1]['reset']:row['wait_after_previous_reset_ms']=(fault['t_ns']-rows[-1]['reset']['t_ns'])/1e6
        rows.append(row)
        for r in events:
            if r['kind'] in ('trial_begin','fault_start','first_actual_drop','switch','fault_end','reset_begin','reset_complete','reset_failed','trial_end','trial_cancelled'):
                timeline.append(dict(event_id=eid,node=r['node'],clock='monotonic_ns',label=r['kind'],t_ns=r['t_ns'],
                                     offset_from_t0_ms=(r['t_ns']-fault['t_ns'])/1e6 if fault else None,source='client/events.jsonl',line=r['source_line']))
        for i,r in enumerate(chain):
            timeline.append(dict(event_id=eid,node=r['node'],clock='monotonic_ns',label='TARGET_FIRST_RX' if i==0 else f'TARGET_RX_{i+1}',
                                 t_ns=r['t_ns'],offset_from_t0_ms=None,source='peer/events.jsonl',line=r['source_line']))
    stop=next((r for r in reversed(a) if r['kind']=='stop'),{})
    groups=defaultdict(list)
    for r in rows:groups[(r['direction'],r['event_class'],r['event_category'])].append(r)
    summaries=[];replay={r['event_id']:r for r in rows if r['communication_result']!='PASS'}
    for key,items in groups.items():
        measured=[r for r in items if r['stable_five'] and r['delay_ms'] is not None and r['delay_lower_ms']>=0]
        if measured:
            worst=max(measured,key=lambda r:r['delay_ms']);replay[worst['event_id']]=worst
        summaries.append(dict(direction=key[0],event_class=key[1],event_category=key[2],events=len(items),
                              comparable_recovered=len(measured),average_ms=sum(r['delay_ms'] for r in measured)/len(measured) if measured else None,
                              maximum_ms=max((r['delay_ms'] for r in measured),default=None),
                              over_limit=sum(r['timing_status']=='FAIL_OVER_500MS' for r in items),
                              incomplete=sum(r['communication_result']!='PASS' for r in items)))
    pass_all=len(rows)==2 and all(r['communication_result']=='PASS' for r in rows) and stop.get('reason')=='cases_completed'
    result=dict(environment=meta['environment'],communication_status=('PASS' if pass_all else 'INCOMPLETE_OR_FAILED'),
                controlled_events=len(rows),directions=[r['direction'] for r in rows],external_fields=None,
                formal_flight_acceptance=False,natural_events=[r for r in a if r['kind']=='natural_event'],
                natural_status='OBSERVED' if any(r['kind']=='natural_event' for r in a) else '未观测',stop_reason=stop.get('reason'),
                clock_method='causal dedicated control packet bracketing; no OS clock adjustment',
                clock_control_transport=meta.get('clock_control'),clock_period_ms=meta.get('clock_period_ms'),
                sync_samples=len(sync),threshold_ms=500,reset_definition='fault cleared + both paths ready + next source active')
    if meta['environment']=='LOCAL_UDP_INTEGRATION':result['communication_status']='LOCAL_INTEGRATION_PASS' if pass_all else 'LOCAL_INTEGRATION_FAILED'
    save(out/'events.json',rows);table(out/'events.csv',rows)
    save(out/'timeline.json',timeline);table(out/'timeline.csv',timeline)
    save(out/'groups.json',summaries);table(out/'groups.csv',summaries)
    save(out/'replay.json',list(replay.values()));save(out/'summary.json',result)
    expected_two=len(rows)==2
    checks={1:expected_two and all(r['t0'] and r['t0']['active']==r['t0']['source_path'] for r in rows),
            2:expected_two and all(r['autonomous_switch'] for r in rows),
            3:expected_two and all(r['stable_five'] for r in rows),
            4:expected_two and all(r['reset_complete'] for r in rows),
            5:expected_two and all(r['timing_status']=='PASS' for r in rows),
            6:expected_two and all(r['capture_match'] for r in rows) and bool(meta.get('network_snapshot_unchanged'))}
    notes={1:'Actual probe cadence reported; exact interval tolerance not configured. Dual paths/source checked.',
           2:'Software business-channel fault only; no physical outage claim.',
           3:'First plus four consecutive unique valid probes; intervals retained, no added gap limit.',
           4:'Both paths ready and next source active; no forced automatic failback.',
           5:'Causal reference intervals include capture brackets; D+U <= 500 ms.',
           6:'Original logs and both-side probe capture matches; per-group worst and all anomalies retained.'}
    criteria=[dict(item=i,scope='COMMUNICATION_BENCH_ONLY',status='PASS' if checks[i] else 'INCOMPLETE',
                   external_fields='NOT_ASSESSED',basis=notes[i]) for i in range(1,7)]
    save(out/'outline_coverage.json',criteria)
    calibration_traffic=[]
    for node,packets in [(meta.get('sender_device','206'),source_capture),('201',peer_capture)]:
        emitted=[p for p in packets if p.get('path')==2 and p.get('direction')=='out' and p.get('kind') in ('sync','sync_ack')]
        span=(emitted[-1]['monotonic_ns']-emitted[0]['monotonic_ns'])/1e9 if len(emitted)>1 else None
        total=sum(p['bytes'] for p in emitted)
        calibration_traffic.append(dict(node=node,packets=len(emitted),ipv4_bytes=total,active_span_s=span,
                                        active_ip_kbit_s=8*total/span/1000 if span else None))
    save(out/'clock_traffic.json',calibration_traffic)
    lines=['# TC04 软件中断与通信切换结果','',f"环境：{meta['environment']}；通信流程：{result['communication_status']}。",'',
           f"航点、实际高度、坐标等外部字段均为空；不作为30/60/90 m飞行验收。确认超时{meta.get('timeout_ms')} ms；测时通道{meta.get('clock_control')}，周期{meta.get('clock_period_ms')} ms。原始接收时间来自201，以独立测时消息因果关系建立映射区间，不修改系统时钟、不假设网络单向对称。",'',
           '| 事件 | 方向 | 时延点估计±误差 ms | 时延区间 ms | 首包seq/连续5包 | 复位 | 通信核验 |','|---|---|---|---|---|---|---|']
    for r in rows:
        lines.append(f"| {r['event_id']} | {r['direction']} | {r['delay_ms']} ± {r['uncertainty_ms']} | [{r['delay_lower_ms']}, {r['delay_upper_ms']}] | {r['first_five_seq']} / {r['stable_five']} | {r['reset_complete']} | {r['communication_result']} |")
    lines+=['','包含首包共5包，仅按已确认的连续有效唯一序号记录，接收间隔原样保存，不额外设置稳定间隔上限。发送标称10 ms，实际调度间隔见events.csv，未擅自设容差判据。','',
            '如clock_control=radio，测时走独立电台UDP35935、与业务共享物理电台带宽，但不参与业务健康/选路；本软件中断只屏蔽业务通道，不屏蔽测时通道。测时实际IPv4流量见clock_traffic.json，不应当成空载性能或物理电台断链结果。','',
            f"自然事件：{result['natural_status']}。停止原因：{result['stop_reason']}。",'',
            '时间点按各板本地时钟保存；跨板首包只提供可验证参考区间，不直接相减独立monotonic。原始日志行号、首包/5包抓包索引、故障前后状态及逐组最大/异常见timeline、events及replay。','',
            '成功标准是双路就绪、实际源路软件中断、自主选路、目标原会话首包/5包、复位和下一方向，以及500 ms误差区间核验。字段或证据不全保留为失败/未核验；未恢复时延不填0。']
    (out/'RESULTS.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);p.add_argument('--output-name',default='analysis');a=p.parse_args()
    print(json.dumps(analyse(a.run,a.output_name),ensure_ascii=False))
