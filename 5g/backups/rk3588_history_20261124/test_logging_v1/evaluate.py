"""Offline evidence tables for inclusive500ms. Never sends or changes network traffic."""
import argparse
from collections import defaultdict
import csv
import json
import math
from pathlib import Path

from logbook import load_rows,save_new,verify


def identity(ts):
    if not ts or not ts.get('node_id') or not ts.get('clock_id') or not ts.get('boot_id'):return None
    if not isinstance(ts.get('t_ns'),int) or isinstance(ts.get('t_ns'),bool):return None
    return (ts['node_id'],ts['clock_id'],ts['boot_id'])


def error_ns(value):
    return value if isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and value>=0 else None


def elapsed(t0,t1,sync):
    """Offset convention: reference_ns = local_ns + offset_ns, within signed validity."""
    a,b=identity(t0),identity(t1)
    if a is None or b is None:return None,None,'CLOCK_IDENTITY_MISSING'
    u0,u1=error_ns(t0.get('uncertainty_ns')),error_ns(t1.get('uncertainty_ns'))
    if a==b:
        return (t1['t_ns']-t0['t_ns'])/1e6,(u0+u1)/1e6 if u0 is not None and u1 is not None else None,'SAME_CLOCK'
    def mapped(ts):
        matches=[r for r in sync if r.get('approved') is True and r.get('reviewer') and r.get('evidence_id')
                 and (r.get('node_id'),r.get('clock_id'),r.get('boot_id'))==identity(ts)
                 and isinstance(r.get('valid_from_ns'),int) and isinstance(r.get('valid_to_ns'),int)
                 and r['valid_from_ns']<=ts['t_ns']<=r['valid_to_ns']
                 and isinstance(r.get('offset_ns'),int) and error_ns(r.get('max_error_ns')) is not None
                 and r.get('reference_clock_id')]
        if len(matches)!=1:return None
        r=matches[0]
        return ts['t_ns']+r['offset_ns'],r['max_error_ns'],r['reference_clock_id']
    x,y=mapped(t0),mapped(t1)
    if not x or not y or x[2]!=y[2]:return None,None,'SYNC_UNVERIFIED_OR_AMBIGUOUS'
    uncertainty=(x[1]+y[1]+u0+u1)/1e6 if u0 is not None and u1 is not None else None
    return (y[0]-x[0])/1e6,uncertainty,'SIGNED_COMMON_REFERENCE'


def timing_verdict(delay_ms,uncertainty_ms):
    if delay_ms is None:return 'CLOCK_UNVERIFIED'
    if delay_ms<0:return 'INVALID_NEGATIVE_DELAY'
    if uncertainty_ms is None:return 'ERROR_BOUND_MISSING'
    if delay_ms+uncertainty_ms<=500:return 'PASS'
    if delay_ms-uncertainty_ms>500:return 'FAIL_OVER_500MS'
    return 'UNCERTAIN_AT_500MS'


def assess(event,packets,paths,sync,evidence,metadata,resets=()):
    rules=metadata.get('timing_rules') or {};missing=[]
    source,target=event.get('source_path'),event.get('target_path')
    if {source,target}!={'5g','radio'}:missing.append('INVALID_SWITCH_DIRECTION')
    if event.get('event_class') not in ('CONTROLLED','NATURAL'):missing.append('EVENT_CLASS_MISSING')
    if event.get('t0_basis')!=('controlled_effective' if event.get('event_class')=='CONTROLLED' else 'natural_first_breach'):
        missing.append('T0_BASIS_UNVERIFIED')
    if event.get('source_path_was_active') is not True:missing.append('SOURCE_PATH_NOT_CONFIRMED_ACTIVE')
    if not isinstance(event.get('probe_seq_min'),int):missing.append('PROBE_SEQUENCE_BOUND_MISSING')
    if not event.get('session_id') or not event.get('flow_id'):missing.append('SESSION_OR_FLOW_MISSING')
    if event.get('event_class')=='NATURAL':
        criterion=rules.get('natural_criterion')
        confirmed=event.get('natural_confirmed_at')
        dwell,_,_=elapsed(event.get('t0'),confirmed,sync)
        duration=criterion.get('duration_ms') if isinstance(criterion,dict) else None
        if not criterion or criterion!=event.get('criterion_snapshot') or dwell is None or error_ns(duration) is None or dwell<duration:
            missing.append('NATURAL_SUSTAINED_CRITERION_UNVERIFIED')
    matching=[p for p in packets if p.get('session_id')==event.get('session_id') and p.get('flow_id')==event.get('flow_id')
              and p.get('traffic_role')=='probe' and p.get('valid') is True]
    candidates=[]
    for p in matching:
        if p.get('observation')!='rx' or p.get('node_id')!=event.get('rx_node_id') or p.get('path')!=target:continue
        minimum=event.get('probe_seq_min') if isinstance(event.get('probe_seq_min'),int) else 0
        if not isinstance(p.get('seq'),int) or p['seq']<minimum:continue
        if event.get('probe_seq_max') is not None and p['seq']>event['probe_seq_max']:continue
        dt,_,_=elapsed(event.get('t0'),p.get('timestamp'),sync)
        if dt is not None and dt<0:continue
        candidates.append(p)
    candidates.sort(key=lambda p:((p.get('timestamp') or {}).get('t_ns') if isinstance((p.get('timestamp') or {}).get('t_ns'),int) else -1,p.get('_line',0)))
    unique=[];seen=set()
    for p in candidates:
        if p['seq'] not in seen:unique.append(p);seen.add(p['seq'])
    first=unique[0] if unique else None;chain=unique[:5]
    stable=False;stable_reason='NO_VALID_TARGET_PROBE'
    gaps=[]
    if first:
        if len(chain)<5:stable_reason='FEWER_THAN_FIVE_PACKETS'
        elif [p['seq'] for p in chain]!=list(range(first['seq'],first['seq']+5)):stable_reason='NONCONTIGUOUS_FIRST_FIVE'
        elif len({identity(p.get('timestamp')) for p in chain})!=1 or identity(first.get('timestamp')) is None:stable_reason='RECEIVE_CLOCK_CHANGED'
        else:
            gaps=[(b['timestamp']['t_ns']-a['timestamp']['t_ns'])/1e6 for a,b in zip(chain,chain[1:])]
            limit=rules.get('max_stable_rx_gap_ms')
            if error_ns(limit) is None:stable_reason='STABILITY_GAP_RULE_UNSIGNED'
            elif not all(0<=g<=limit for g in gaps):stable_reason='STABILITY_GAP_EXCEEDED'
            else:stable=True;stable_reason='FIRST_FIVE_CONFIRMED'
    delay,uncertainty,clock=elapsed(event.get('t0'),first.get('timestamp') if first else None,sync)
    timing=timing_verdict(delay,uncertainty)
    if not first:timing='NO_T1'
    cadence_source='tx_attempt' if any(p.get('observation')=='tx_attempt' for p in matching) else 'tx'
    tx={p['seq']:p for p in matching if p.get('observation')==cadence_source and p.get('node_id')==event.get('tx_node_id') and isinstance(p.get('seq'),int)
        and p['seq']>=(event.get('probe_seq_min') if isinstance(event.get('probe_seq_min'),int) else 0)
        and (event.get('probe_seq_max') is None or p['seq']<=event['probe_seq_max'])}
    tx_chain=[p for _,p in sorted(tx.items())]
    tx_gaps=[];cadence='PROBE_TX_EVIDENCE_MISSING'
    if len(tx_chain)>=5 and all(tx_chain):
        clocks={identity(p.get('timestamp')) for p in tx_chain}
        if len(clocks)==1 and None not in clocks and [p['seq'] for p in tx_chain]==list(range(tx_chain[0]['seq'],tx_chain[0]['seq']+len(tx_chain))):
            tx_gaps=[(b['timestamp']['t_ns']-a['timestamp']['t_ns'])/1e6 for a,b in zip(tx_chain,tx_chain[1:])]
            tolerance=rules.get('tx_interval_tolerance_ms')
            if error_ns(tolerance) is None:cadence='INTERVAL_TOLERANCE_UNSIGNED'
            else:cadence='PASS_10MS' if all(g>0 and abs(g-10)<=tolerance for g in tx_gaps) else 'NOT_10MS'
    if cadence!='PASS_10MS':missing.append(cadence)
    changes=[p for p in paths if p.get('event_id')==event.get('event_id') and p.get('old_path')==source
             and p.get('new_path')==target and p.get('autonomous') is True]
    if not changes:missing.append('AUTONOMOUS_PATH_CHANGE_LOG_MISSING')
    if not rules.get('approved') or not rules.get('reviewer') or not rules.get('signed_at'):missing.append('TIMING_RULES_UNSIGNED')
    if event.get('waypoint_id') not in (metadata.get('planned_waypoints') or []):missing.append('WAYPOINT_UNVERIFIED')
    height=event.get('actual_altitude_m')
    if height is None or event.get('planned_altitude_m') not in (30,60,90) or not event.get('altitude_reference'):
        missing.append('ACTUAL_HEIGHT_OR_REFERENCE_MISSING')
    tolerance=rules.get('altitude_tolerance_m')
    if error_ns(tolerance) is None:missing.append('ALTITUDE_TOLERANCE_UNSIGNED')
    elif error_ns(height) is None or event.get('planned_altitude_m') not in (30,60,90) or abs(height-event['planned_altitude_m'])>tolerance:
        missing.append('HEIGHT_NOT_AT_PLANNED_BAND')
    trajectory=event.get('trajectory_id',metadata.get('trajectory_id'))
    if not trajectory or trajectory!=metadata.get('trajectory_id'):missing.append('TRAJECTORY_UNVERIFIED')
    review=event.get('review') or {}
    for key in ('approved','position_checked','t0_effective_checked','session_checked','captures_checked','evidence_consistent'):
        if review.get(key) is not True:missing.append('REVIEW_'+key.upper()+'_MISSING')
    if not review.get('reviewer'):missing.append('EVENT_REVIEWER_MISSING')
    refs=[evidence.get(k) for k in (event.get('evidence_ids') or []) if k in evidence]
    kinds={r['kind'] for r in refs}
    for kind in ('trigger_log','packet_log','path_log','position_log','configuration'):
        if kind not in kinds:missing.append('EVIDENCE_'+kind.upper()+'_MISSING')
    for node in (event.get('tx_node_id'),event.get('rx_node_id')):
        if not any(r['kind']=='capture' and r.get('node_id')==node for r in refs):missing.append('CAPTURE_MISSING_'+str(node))
    reset_rows=[r for r in resets if r.get('event_id')==event.get('event_id')]
    completed=[r for r in reset_rows if r.get('kind')=='reset_complete' and r.get('restored_path')==source and r.get('ready') is True]
    reset_time=completed[-1].get('timestamp') if completed else None
    if reset_time is None:missing.append('RESET_COMPLETE_MISSING')
    if not matching:missing.append('PROBE_STREAM_NOT_LOGGED')
    if event.get('session_failed') is True:recovery='SESSION_FAILED'
    elif not matching:recovery='PROBE_LOG_MISSING'
    elif not first:recovery='NOT_RECOVERED' if event.get('closed') else 'NOT_YET_OBSERVED'
    elif not stable:recovery='UNSTABLE_OR_UNVERIFIED'
    else:recovery='STABLE'
    if not event.get('closed'):missing.append('OBSERVATION_NOT_CLOSED')
    if missing:verdict='NOT_EVALUABLE'
    elif recovery!='STABLE':verdict='FAIL_RECOVERY'
    elif timing=='PASS':verdict='PASS'
    elif timing=='FAIL_OVER_500MS':verdict='FAIL'
    else:verdict='NOT_EVALUABLE'
    return dict(event_id=event.get('event_id'),trajectory_id=trajectory,waypoint_id=event.get('waypoint_id'),planned_altitude_m=event.get('planned_altitude_m'),
                actual_altitude_m=height,altitude_reference=event.get('altitude_reference'),direction=str(source)+'_to_'+str(target),
                event_class=event.get('event_class'),event_category=event.get('event_category'),flow_id=event.get('flow_id'),session_id=event.get('session_id'),
                t0=event.get('t0'),t1=first.get('timestamp') if first else None,t1_seq=first['seq'] if first else None,
                stable5_seq=[p['seq'] for p in chain],stable5_confirmation_time=chain[-1].get('timestamp') if len(chain)==5 else None,
                stable_receive_gaps_ms=gaps,probe_tx_gaps_ms=tx_gaps,probe_cadence_status=cadence,probe_cadence_source=cadence_source,
                observed_delay_ms=delay,error_bound_ms=uncertainty,delay_lower_ms=delay-uncertainty if delay is not None and uncertainty is not None else None,
                delay_upper_ms=delay+uncertainty if delay is not None and uncertainty is not None else None,
                clock_status=clock,timing_status=timing,recovery_status=recovery,stability_reason=stable_reason,case_verdict=verdict,
                missing_evidence=sorted(set(missing)),path_change_record_ids=[p.get('record_id') for p in changes],
                packet_record_ids=[p.get('record_id') for p in chain],evidence_ids=event.get('evidence_ids',[]),
                annotation_record_id=event.get('annotation_record_id'),
                reset_time=reset_time,reset_record_ids=[r.get('record_id') for r in reset_rows],
                actual_test_interval_ms=None,interval_since_previous_reset_ms=None)


def csv_write(path,rows,fields=None):
    if fields is None:fields=list(rows[0]) if rows else ['event_id','case_verdict']
    with path.open('x',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');writer.writeheader()
        for row in rows:writer.writerow({k:json.dumps(row.get(k),ensure_ascii=False) if isinstance(row.get(k),(dict,list)) else row.get(k) for k in fields})


def evaluate(folder,output):
    problems=verify(folder)
    if problems:raise ValueError('Evidence integrity failed: '+'; '.join(problems))
    metadata=json.loads((folder/'metadata.json').read_text(encoding='utf-8'))
    records={s:load_rows(folder/(s+'.jsonl')) for s in ('events','packets','paths','sync','evidence','resets')}
    evidence={r['record_id']:r for r in records['evidence']}
    # A clock approval without its archived raw synchronization evidence is not usable.
    sync=[r for r in records['sync'] if r.get('evidence_id') in evidence and evidence[r['evidence_id']]['kind']=='sync_validation']
    events=[r for r in records['events'] if r.get('kind')=='switch_trial']
    if any(not e.get('event_id') for e in events) or len({e['event_id'] for e in events})!=len(events):raise ValueError('Missing/duplicate event IDs')
    annotations=[r for r in records['events'] if r.get('kind')=='trial_annotation']
    if len({r.get('event_id') for r in annotations})!=len(annotations):raise ValueError('Multiple annotations for one event; create a new archive revision')
    by_id={e['event_id']:e for e in events}
    allowed={'trajectory_id','waypoint_id','planned_altitude_m','actual_altitude_m','altitude_reference','review','evidence_ids','t0_uncertainty_ns'}
    for note in annotations:
        if note.get('event_id') not in by_id:raise ValueError('Annotation refers to an unknown event')
        event=by_id[note['event_id']]
        for key in allowed & note.keys():
            if key=='t0_uncertainty_ns':
                event['t0']=dict(event['t0'],uncertainty_ns=note[key])
            elif key=='evidence_ids':event[key]=list(dict.fromkeys(event.get(key,[])+note[key]))
            else:event[key]=note[key]
        event['annotation_record_id']=note.get('record_id')
    rows=[assess(e,records['packets'],records['paths'],sync,evidence,metadata,records['resets']) for e in events]
    previous={}
    for row in rows:
        key=(row['trajectory_id'],row['waypoint_id'],row['planned_altitude_m'],row['altitude_reference'],row['flow_id'])
        if key in previous:
            prior=previous[key]
            row['actual_test_interval_ms']=elapsed(prior['t0'],row['t0'],sync)[0]
            if prior['reset_time']:row['interval_since_previous_reset_ms']=elapsed(prior['reset_time'],row['t0'],sync)[0]
        previous[key]=row
    output.mkdir(parents=True,exist_ok=False)
    save_new(output/'event_table.json',rows);csv_write(output/'event_table.csv',rows)
    timeline=[]
    for event,row in zip(events,rows):
        def mark(label,timestamp,record_id,origin):
            delta,error,status=elapsed(event.get('t0'),timestamp,sync)
            timeline.append(dict(event_id=event['event_id'],label=label,timestamp=timestamp,
                                 record_id=record_id,origin=origin,offset_from_t0_ms=delta,
                                 offset_error_ms=error,clock_status=status))
        mark('T0_EFFECTIVE' if event.get('event_class')=='CONTROLLED' else 'T0_NATURAL_FIRST_BREACH',event.get('t0'),event.get('record_id'),'events')
        if event.get('natural_confirmed_at'):mark('NATURAL_CRITERION_CONFIRMED',event['natural_confirmed_at'],event.get('record_id'),'events')
        for stream in ('events','paths','resets'):
            for record in records[stream]:
                if record.get('event_id')!=event['event_id'] or record.get('kind') in ('switch_trial','trial_annotation'):continue
                mark(record.get('label') or record.get('kind') or 'PATH_CHANGE',record.get('timestamp'),record.get('record_id'),stream)
        if row['t1']:mark('T1_FIRST_VALID_TARGET_RX',row['t1'],row['packet_record_ids'][0],'packets')
        if row['stable5_confirmation_time']:mark('FIFTH_RX_CANDIDATE_STABLE_'+str(row['recovery_status']=='STABLE').upper(),row['stable5_confirmation_time'],row['packet_record_ids'][-1],'packets')
    save_new(output/'event_timeline.json',timeline);csv_write(output/'event_timeline.csv',timeline)
    groups=defaultdict(list)
    for row in rows:groups[(row['trajectory_id'],row['waypoint_id'],row['planned_altitude_m'],row['altitude_reference'],row['direction'],row['event_class'],row['event_category'],row['flow_id'])].append(row)
    summary=[]
    for key,items in groups.items():
        delays=[r['observed_delay_ms'] for r in items if r['recovery_status']=='STABLE' and r['observed_delay_ms'] is not None and r['observed_delay_ms']>=0]
        summary.append(dict(trajectory_id=key[0],waypoint_id=key[1],planned_altitude_m=key[2],altitude_reference=key[3],direction=key[4],event_class=key[5],event_category=key[6],flow_id=key[7],
                            events=len(items),stable_observed=len(delays),average_observed_ms=sum(delays)/len(delays) if delays else None,
                            maximum_observed_ms=max(delays) if delays else None,formal_pass=sum(r['case_verdict']=='PASS' for r in items),
                            formal_fail=sum(r['case_verdict'].startswith('FAIL') for r in items),not_recovered=sum(r['recovery_status']=='NOT_RECOVERED' for r in items),
                            session_failed=sum(r['recovery_status']=='SESSION_FAILED' for r in items),
                            observed_over_500=sum(r['observed_delay_ms'] is not None and r['observed_delay_ms']>500 for r in items),
                            uncertainty_cases=sum(r['timing_status']=='UNCERTAIN_AT_500MS' for r in items),
                            not_evaluable=sum(r['case_verdict']=='NOT_EVALUABLE' for r in items)))
    save_new(output/'group_summary.json',summary);csv_write(output/'group_summary.csv',summary)
    matrix=[]
    for waypoint in metadata.get('planned_waypoints',[]) or [None]:
        for height in (30,60,90):
            for direction in ('5g_to_radio','radio_to_5g'):
                selected=[r for r in rows if r['waypoint_id']==waypoint and r['planned_altitude_m']==height and r['direction']==direction and r['event_class']=='CONTROLLED']
                categories=sorted({r['event_category'] for r in selected if r.get('event_category')})
                matrix.append(dict(waypoint_id=waypoint,planned_altitude_m=height,direction=direction,event_class='CONTROLLED',
                                   recorded_event_categories=categories,recorded_events=len(selected),
                                   result='NOT_RUN' if not selected else 'HAS_UNVERIFIED_OR_FAILED_EVENT' if any(r['case_verdict']!='PASS' for r in selected) else 'RECORDED_EVENTS_PASS_COVERAGE_REQUIRES_SIGNOFF'))
    csv_write(output/'controlled_coverage.csv',matrix)
    candidates=[r for r in rows if r['observed_delay_ms'] is not None and r['observed_delay_ms']>=0]
    replay={r['event_id']:r for r in rows if r['case_verdict']!='PASS'}
    if candidates:
        worst=max(candidates,key=lambda r:r['observed_delay_ms']);replay[worst['event_id']]=worst
    save_new(output/'replay_index.json',list(replay.values()))
    lines=['# 多模链路自主切换时延：日志核验','',f'原始归档：{folder.resolve()}；共{len(rows)}次事件。门限固定为≤500 ms。','',
           't1取目标链路首个有效探测包；后续连续5包验证稳定，不把第5包时间当作t1，不向后挑选更有利的一组替换首包。未恢复、会话失败、超限、误差跨界及证据不全分别列出。','',
           '| 事件 | 航点 | 计划/实际高度m | 方向/事件类 | t1−t0 ms | 误差界ms | 稳定性 | 500ms核验 | 用例核验 |','|---|---|---|---|---:|---:|---|---|---|']
    for r in rows:
        lines.append('| '+ ' | '.join(str(x) if x is not None else 'null' for x in (r['event_id'],r['waypoint_id'],str(r['planned_altitude_m'])+'/'+str(r['actual_altitude_m']),r['direction']+'/'+str(r['event_class']),r['observed_delay_ms'],r['error_bound_ms'],r['recovery_status'],r['timing_status'],r['case_verdict']))+' |')
    lines+=['','观测平均/最大仅纳入已确认稳定且时钟可比的事件；其余事件保留在分母及分类计数，缺值不是0。自然事件不混入受控覆盖表。','',
            '按计划高度分组不等于已证实实际飞行高度；实际高度、参考面、位置签认仍逐事件检查。controlled_coverage.csv只显示已记录事件，不替代未提供的事件类别/重复次数签认。','',
            '当前日志工具只归档和离线核验，不生成10ms探测、不制造断链、不设置路由或时钟同步，也不修改原实验。全部原始证据的SHA已核对。缺失项见event_table.json；最大时延/异常回放索引见replay_index.json。']
    (output/'RESULTS.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    save_new(output/'evaluation.json',dict(events=len(rows),formal_pass=sum(r['case_verdict']=='PASS' for r in rows),
                                          integrity_verified=True,threshold_ms=500,threshold_inclusive=True,source_run_id=metadata.get('run_id'),
                                          no_network_operations=True))
    return rows


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--input',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();result=evaluate(a.input,a.output);print(json.dumps(dict(events=len(result),formal_pass=sum(r['case_verdict']=='PASS' for r in result)),ensure_ascii=False))
