"""Normalize archived observations. No sockets, subprocesses or network edits."""
import json
from pathlib import Path
from tc03_cloud_v1.sender_devices import data_sender_folder, sender_id

ROOT=Path(__file__).resolve().parents[3]
LABELS={'T0':'断链生效','T_DROP':'首次实际丢弃','T_SWITCH':'自主切换决策','T1':'目标链路首包',
        'T_5TH':'第五包确认','T_FAULT_END':'解除软件中断','T_RESET':'复位完成'}

def read(path,default=None):
    return json.loads(Path(path).read_text(encoding='utf-8-sig')) if Path(path).is_file() else default

def lines(path):
    if not Path(path).is_file():return
    with Path(path).open(encoding='utf-8-sig') as f:
        for number,line in enumerate(f,1):
            if line.strip():yield number,json.loads(line)

def reference(path):
    p=Path(path).resolve()
    return p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else str(p)

def ns(value):return 'ns:'+str(value) if value is not None else None

def bounds(t,samples,boot,peer_resolution=1,reference_resolution=1):
    valid=[s for s in samples if s.get('b_boot_id')==boot and s['a_send_ns']<=s['a_recv_ns'] and s['b_recv_ns']<=s['b_send_ns']]
    before=[s for s in valid if s['b_send_ns']+peer_resolution<=t-peer_resolution]
    after=[s for s in valid if s['b_recv_ns']-peer_resolution>=t+peer_resolution]
    if not before or not after:return None
    a=max(before,key=lambda s:s['a_send_ns']);b=min(after,key=lambda s:s['a_recv_ns'])
    lo=a['a_send_ns']-reference_resolution;hi=b['a_recv_ns']+reference_resolution
    return None if lo>hi else (lo,hi,a['_line'],b['_line'])

def clock(row):return str(row.get('node',''))+':'+str(row.get('boot_id','unknown'))

def switch_records(dataset,run_id):
    dataset=Path(dataset);ap=dataset/'raw/client/events.jsonl';bp=dataset/'raw/peer/events.jsonl'
    a=[dict(r,_line=n) for n,r in lines(ap)];b=[dict(r,_line=n) for n,r in lines(bp)]
    result_path=dataset/'analysis/events.json';events=read(result_path,[])
    summary=read(dataset/'analysis/summary.json',{});meta=read(dataset/'metadata.json',{})
    device=sender_id(meta)
    samples=[r for r in a if r['kind']=='sync_sample']
    resolutions={r['node']:r.get('resolution_ns',1) for r in a+b if r['kind']=='start'}
    session=meta.get('session') or next((r.get('config',{}).get('session') for r in a if r['kind']=='start'),None)
    annotation=next((p/'manual_field_record.json' for p in (dataset,*dataset.parents) if p.name==run_id and (p/'manual_field_record.json').is_file()),None)
    field=read(annotation,{}) if annotation else {}
    if field.get('run_id')!=run_id:field={};annotation=None
    faults={e['event_id']:e.get('t0') for e in events}
    yield 'switch_events',dict(record_id=f'{run_id}:{session}:RUN',label='RUN_SUMMARY',label_cn='整轮切换状态',
        run_id=run_id,session_id=session,run_status=summary.get('communication_status'),
        status='OBSERVED' if events else 'NO_EVENTS',source_file=reference(dataset/'analysis/summary.json'),source_pointer='/communication_status')
    for index,e in enumerate(events):
        eid=e['event_id'];t0=e.get('t0');direction=e.get('direction');target=1 if direction=='5g_to_radio' else 0
        own=[r for r in a if r.get('event_id')==eid]
        base=dict(run_id=run_id,event_id=eid,direction=direction,session_id=session,
                  communication_status=e.get('communication_result'),run_status=summary.get('communication_status'),
                  waypoint_id=meta.get('waypoint_id'),measured_height_m=meta.get('actual_altitude_m'),
                  user_reported_height_m=field.get('user_reported_altitude_m'),
                  height_reference=field.get('altitude_reference'),field_annotation_file=reference(annotation) if annotation else None,
                  t0_ns_text=ns(t0.get('t_ns')) if t0 else None,
                  t0_effective_before_ns_text=ns(t0.get('effective_before_ns')) if t0 else None,
                  t0_effective_after_ns_text=ns(t0.get('effective_after_ns')) if t0 else None)
        yield 'switch_events',dict(base,record_id=f'{run_id}:{session}:{eid}:EVENT',label='EVENT',label_cn='切换事件',
            recovery_ms=e.get('delay_ms'),lower_ms=e.get('delay_lower_ms'),upper_ms=e.get('delay_upper_ms'),
            uncertainty_ms=e.get('uncertainty_ms'),timing_status=e.get('timing_status'),stable_five=e.get('stable_five'),
            first_sequence=(e.get('first_five_seq') or [None])[0],threshold_ms=500,
            problems=';'.join(e.get('problems',[])),source_file=reference(result_path),source_pointer=f'/{index}')
        chosen=[]
        for label,kind in [('T0','fault_start'),('T_DROP','first_actual_drop'),('T_SWITCH','switch'),
                           ('T_FAULT_END','fault_end'),('T_RESET','reset_complete')]:
            chosen.append((label,next((r for r in own if r['kind']==kind),None),ap))
        seqs=e.get('first_five_seq',[])
        received=[r for r in b if r['kind']=='deliver' and r.get('message')=='probe' and r.get('event_id')==eid and r.get('path')==target and r.get('unique')]
        chosen += [('T1',next((r for r in received if seqs and r['seq']==seqs[0]),None),bp),
                   ('T_5TH',next((r for r in received if len(seqs)==5 and r['seq']==seqs[4]),None),bp)]
        previous={}
        for label,r,path in sorted(chosen,key=lambda item:list(LABELS).index(item[0])):
            item=dict(base,record_id=f'{run_id}:{session}:{eid}:{label}',label=label,label_cn=LABELS[label],
                      node='201' if label in ('T1','T_5TH') else device,status='OBSERVED' if r else 'NOT_OBSERVED')
            if r:
                mapped=bounds(r['t_ns'],samples,r['boot_id'],resolutions.get('201',1),resolutions.get(device,1)) if r['node']=='201' else None
                same=r['node']==device and t0 and r.get('boot_id')==t0.get('boot_id')
                low=(r['t_ns'] if same else mapped[0] if mapped else None)
                high=(r['t_ns'] if same else mapped[1] if mapped else None)
                lower=(low-t0['effective_after_ns'])/1e6 if low is not None and t0 else None
                upper=(high-t0['effective_before_ns'])/1e6 if high is not None and t0 else None
                if label=='T0' and same:lower=upper=0
                prev=previous.get(clock(r));previous[clock(r)]=r['t_ns']
                item.update(clock_id=clock(r),raw_ns_text=ns(r['t_ns']),relative_ms=(lower+upper)/2 if lower is not None else None,
                            lower_ms=lower,upper_ms=upper,gap_prev_same_clock_ms=(r['t_ns']-prev)/1e6 if prev is not None else None,
                            sequence=r.get('seq'),source_file=reference(path),source_line=r['_line'],source_field='t_ns',
                            time_method=f'same_{device}_clock' if same else 'causal_interval' if mapped else 'CLOCK_UNVERIFIED',
                            sync_source_file=reference(ap) if mapped else None,
                            sync_lower_line=mapped[2] if mapped else None,sync_upper_line=mapped[3] if mapped else None)
            else:item['missing_reason']='No matching raw observation; not zero'
            yield 'switch_labels',item
    for rows,path in ((a,ap),(b,bp)):
        previous={}
        for r in rows:
            if r.get('message')!='probe' or r['kind'] not in ('tx','drop_tx','deliver'):continue
            eid=r.get('event_id') or '';t0=faults.get(eid);key=(clock(r),eid,r.get('path'),r['kind'])
            prev=previous.get(key);previous[key]=r['t_ns']
            yield 'switch_packets',dict(record_id=f'{run_id}:{session}:{r["node"]}:L{r["_line"]}',
                label='PROBE_'+r['kind'].upper(),label_cn={'tx':'探测发送','drop_tx':'探测丢弃','deliver':'探测接收'}[r['kind']],
                run_id=run_id,event_id=eid,session_id=session,node=r['node'],clock_id=clock(r),path=r.get('path'),
                sequence=r.get('seq'),raw_ns_text=ns(r['t_ns']),
                relative_ms=(r['t_ns']-t0['t_ns'])/1e6 if t0 and r['node']==device and r.get('boot_id')==t0.get('boot_id') else None,
                gap_same_stream_ms=(r['t_ns']-prev)/1e6 if prev is not None else None,
                source_file=reference(path),source_line=r['_line'],source_field='t_ns')

def aggregation_records(dataset,run_id):
    dataset=Path(dataset);sender=data_sender_folder(dataset);config=read(sender/'config.json',{})
    device=sender_id(config)
    summary=read(dataset/'analysis_recovered/summary.json',None) or read(dataset/'analysis/summary.json',{})
    summary_rows={r['mode']:r for r in summary.get('rows',[])}
    for mode in config.get('modes',['A','B','C']):
        folder=sender/mode;sp=folder/'sender_result.json';rp=folder/'receiver_result.json'
        s=read(sp,{});r=read(rp,{});w=r.get('window',{});session=s.get('session_id') or r.get('session_id')
        complete=bool(r.get('complete_window'));sr=summary_rows.get(mode,{})
        before=read(folder/'before.json',{})
        base=dict(run_id=run_id,mode=mode,session_id=session,waypoint_id=config.get('waypoint'),
                  measured_height_m=config.get('actual_agl_m'),profile=config.get('profile'),
                  run_status=summary.get('status'),status=s.get('status','NOT_RUN'),
                  receiver_clock_id='cloud:'+str(r.get('receiver_boot_id','unknown')),
                  sender_clock_id=device+':'+str(before.get('boot_id','unknown')))
        yield 'aggregation_modes',dict(base,record_id=f'{run_id}:{mode}:MODE',label=mode,label_cn={'A':'单5G','B':'单电台经201','C':'双路聚合'}.get(mode,mode),
            duration_s=w.get('window_s') if complete else None,unique_bytes=w.get('unique_bytes') if complete else None,
            goodput_mbps=8*w['unique_bytes']/(1e6*w['window_s']) if complete else None,
            gain_vs_5g_pct=summary.get('gain_5g_pct') if mode=='C' else None,
            gain_vs_radio_pct=summary.get('gain_radio_pct') if mode=='C' else None,
            path_verified=sr.get('path_verified'),raw_replay=sr.get('cloud_raw_replay'),
            gateway_verified=summary.get('gateway_forwarding_verified'),missing_reason=s.get('error'),
                source_file=reference(sp if sp.is_file() else sender/'config.json'),source_pointer='/status' if sp.is_file() else '/modes')
        if not r:
            yield 'aggregation_windows',dict(base,record_id=f'{run_id}:{mode}:NO_WINDOW',label=f'{mode}_NO_WINDOW',
                label_cn='未建立接收窗口',status='NOT_MEASURED',missing_reason=s.get('error') or 'Receiver result missing',
                source_file=reference(sp),source_pointer='/error')
        start=w.get('window_start_ns');end=w.get('window_end_ns')
        frame_path=dataset/'receiver_cloud'/str(session)/'frames.jsonl'
        counts={};ranges={}
        if frame_path.is_file():
            for line,frame in lines(frame_path):
                if frame.get('kind')!='FRAME':continue
                time=frame['delivery_ns'];index=None;phase=frame.get('phase')
                if start is not None and end is not None and start<=time<end and phase!='duplicate':
                    index=min(w['n']-1,(time-start)*w['n']//(end-start));label=f'{mode}_W{index+1:02d}'
                    counts[index]=counts.get(index,0)+frame['payload_bytes']
                    ranges.setdefault(index,[line,line,0]);ranges[index][1]=line;ranges[index][2]+=1
                else:label=mode+'_'+str(phase).upper()
                yield 'aggregation_frames',dict(base,record_id=f'{run_id}:{session}:FRAME:L{line}',label=label,
                    label_cn='云端原始收包',node='cloud',window_index=index+1 if index is not None else None,
                    clock_id=base['receiver_clock_id'],
                    phase=phase,sequence=frame['sequence'],payload_bytes=frame['payload_bytes'],offset=frame['offset'],crc32=frame['crc32'],
                    relative_s=(time-start)/1e9 if start is not None else None,
                    raw_ns_text=ns(time),sender_ns_text=ns(frame.get('sender_ns')),
                    source_file=reference(frame_path),source_line=line,source_field='delivery_ns')
        if r:
            for index,sw in enumerate(w.get('subwindows',[])):
                observed=ranges.get(index);replayed=frame_path.is_file() and counts.get(index,0)==sw['unique_bytes']
                yield 'aggregation_windows',dict(base,record_id=f'{run_id}:{mode}:W{index+1:06d}',
                    label=f'{mode}_W{index+1:02d}',label_cn='正式接收子窗口',window_index=index+1,
                    start_s=(sw['start_ns']-start)/1e9,end_s=(sw['end_ns']-start)/1e9,
                    duration_s=(sw['end_ns']-sw['start_ns'])/1e9,midpoint_s=(sw['start_ns']+sw['end_ns']-2*start)/2e9,
                    unique_bytes=sw['unique_bytes'] if complete else None,
                    goodput_mbps=sw['unique_bytes']*8/(sw['end_ns']-sw['start_ns'])*1000 if complete else None,
                    status=('MEASURED_ZERO' if sw['unique_bytes']==0 else 'MEASURED') if complete else 'INCOMPLETE',
                    raw_ns_text=ns(sw['start_ns']),end_ns_text=ns(sw['end_ns']),raw_replay=replayed,
                    source_file=reference(rp),source_pointer=f'/window/subwindows/{index}',
                    frames_source_file=reference(frame_path),frames_first_line=observed[0] if observed else None,
                    frames_last_line=observed[1] if observed else None,frame_count=observed[2] if observed else 0)
            for label,field in [('WINDOW_START','window_start_ns'),('WINDOW_END','window_end_ns')]:
                if w.get(field) is not None:
                    yield 'aggregation_labels',dict(base,record_id=f'{run_id}:{mode}:{label}',label=mode+'_'+label,
                        label_cn='云端窗口开始' if label=='WINDOW_START' else '云端窗口结束',node='cloud',
                        clock_id=base['receiver_clock_id'],
                        raw_ns_text=ns(w[field]),relative_s=(w[field]-start)/1e9,
                        source_file=reference(rp),source_pointer='/window/'+field)
        proof=s.get('path_and_counter_evidence',{});first={}
        for index,obs in enumerate(proof.get('subwindow_interfaces',[])):
            iface=obs['interface'];first.setdefault(iface,obs['start_ns'])
            yield 'aggregation_interfaces',dict(base,record_id=f'{run_id}:{mode}:{iface}:W{obs["index"]+1:06d}',
                label=f'{mode}_{iface}_W{obs["index"]+1:02d}',label_cn=f'{device}接口子窗口观测',node=device,interface=iface,
                clock_id=base['sender_clock_id'],
                window_index=obs['index']+1,observed_start_s=(obs['start_ns']-first[iface])/1e9,
                observed_end_s=(obs['end_ns']-first[iface])/1e9,duration_s=obs.get('actual_s'),planned_cloud_bin_s=w.get('subwindow_s'),
                tx_bytes=obs.get('delta_tx_bytes'),tx_packets=obs.get('delta_tx_packets'),tx_mbps=obs.get('tx_mbps'),
                raw_ns_text=ns(obs['start_ns']),end_ns_text=ns(obs['end_ns']),time_method=f'{device}_marker_observed_interval',
                source_file=reference(sp),source_pointer=f'/path_and_counter_evidence/subwindow_interfaces/{index}')
