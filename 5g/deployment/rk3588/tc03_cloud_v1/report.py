"""Offline TC03 CSV/HTML summaries, preserving failures and evidence gaps."""
import html
import json
from pathlib import Path
import time
from common import GATEWAY_UPLINKS,csv_rows,digest,identifier,read_json,split_warmup_matches,write_json
from sender_devices import SENDERS,sender_id
from measurement import axis_upper,finite_rate,paired_gains,percentage_gain,reference_check,reference_ranges,throughput_mbps

def gain(aggregate,baseline):
    return percentage_gain(aggregate,baseline)

def replay_frames(result,path):
    w=result['window'];n=w['n'];counts=[0]*n;last=-1
    try:
        if not result['complete_window']:return dict(verified=False,reason='incomplete window')
        with Path(path).open(encoding='utf-8') as f:
            for line in f:
                row=json.loads(line)
                if row.get('kind')!='FRAME':continue
                if row.get('session_id')!=result['session_id']:raise ValueError('frame session mismatch')
                seq=row['sequence']
                if row.get('phase')=='duplicate':
                    if seq>last:raise ValueError('unseen sequence marked duplicate')
                    continue
                if seq!=last+1:raise ValueError('missing/reordered frame log sequence')
                last=seq;size=row['payload_bytes'];t=row['delivery_ns']
                if row['offset']!=seq*size:raise ValueError('frame byte offset mismatch')
                if w['window_start_ns']<=t<w['window_end_ns']:
                    j=(t-w['window_start_ns'])*n//(w['window_end_ns']-w['window_start_ns']);counts[j]+=size
        expected=[r['unique_bytes'] for r in w['subwindows']]
        good=counts==expected and sum(counts)==w['unique_bytes']
        return dict(verified=good,unique_bytes=sum(counts),subwindow_bytes=counts,
                    reason=None if good else 'raw frame bytes differ from saved receiver result',
                    scope='independent log-byte/time replay; payload CRC was checked at runtime, not recomputed from truncated PCAP')
    except (OSError,ValueError,KeyError,TypeError,ZeroDivisionError) as e:return dict(verified=False,reason=str(e))

def completed_attempt(config,mode,folder):
    if read_json(folder.parent/'config.json')!=config:
        raise ValueError('attempt does not use the frozen group configuration')
    sender=read_json(folder/'sender_result.json')
    receiver=read_json(folder/'receiver_result.json')
    if not isinstance(sender,dict) or not isinstance(receiver,dict):
        raise ValueError('invalid sender or receiver result')
    sid=identifier(sender.get('session_id'))
    expected=(config['run_id'],config['pair_id'],mode,sid)
    for result in (sender,receiver):
        actual=tuple(result.get(k) for k in ('run_id','pair_id','mode','session_id'))
        if actual!=expected or result.get('status')!='COMPLETE' or result.get('error'):
            raise ValueError('attempt identity or completion does not match the group')
    frozen=receiver['configuration']
    if not isinstance(frozen,dict):raise ValueError('invalid receiver configuration')
    for key in ('profile','warmup_s','window_s','n','payload_bytes','congestion_control','max_mbps','sender_device'):
        if frozen.get(key)!=config.get(key):raise ValueError(f'attempt measurement field does not match: {key}')
    window=receiver['window']
    if not isinstance(window,dict):raise ValueError('invalid receiver window')
    start,end=window['window_start_ns'],window['window_end_ns']
    if (receiver.get('complete_window') is not True or window.get('window_s')!=config['window_s']
        or window.get('n')!=config['n'] or type(start) is not int or type(end) is not int
        or end-start!=round(config['window_s']*1e9)):
        raise ValueError('attempt has no complete matching measurement window')
    if config.get('profile')=='split' and not split_warmup_matches(window,config['warmup_s']):
        raise ValueError('attempt has no matching path-qualified warmup')
    return sender,receiver


def forwarding_verified(gateway,group_id,expected):
    proof=gateway.get('forwarding_proof') or {}
    sessions=proof.get('sessions',{})
    return bool(gateway.get('run_id')==group_id and gateway.get('actual_uplink') and proof.get('capture_drops')==0
                and not proof.get('capture_error') and proof.get('signature_cache_overflow')==0 and expected
                and all(sessions.get(session,{}).get('matched_tcp_payload_bytes',0)>0 for session in expected))


def gateway_sender_matches(config, metadata, result):
    sender = sender_id(config)
    if metadata.get('sender_device','206') != sender:
        return False
    recorded = result.get('sender_device','206')
    if recorded == sender:
        return True
    # Some frozen releases wrote the route's output interface over the sender
    # identity at WINDOW_START. Confirm the sender from both original routes.
    if recorded not in GATEWAY_UPLINKS or recorded != result.get('actual_uplink'):
        return False
    if metadata.get('sender_device') != sender:
        return False
    start = result.get('window_routes',{}).get('WINDOW_START',{})
    for snapshot in (metadata.get('route',{}),start.get('route',{})):
        try:
            route = json.loads(snapshot['stdout'])[0]
        except (KeyError, TypeError, ValueError, IndexError):
            return False
        if (snapshot.get('exit') != 0 or route.get('dst') != config['server_ipv4']
                or route.get('from') != SENDERS[sender]['radio'] or route.get('iif') != 'eth1'
                or route.get('dev') != recorded):
            return False
    return True


def uplink_evidence(config, mode, session_id, metadata, result):
    metadata = metadata or {}
    result = result or {}
    expected = config['gateway_uplink']
    actual = result.get('actual_uplink')
    sessions = (result.get('forwarding_proof') or {}).get('sessions') or {}
    session = sessions.get(session_id,{})
    matched_bytes = session.get('matched_tcp_payload_bytes',0)
    checkpoints = {marker:row.get('actual_uplink') for marker,row in result.get('window_routes',{}).items()}
    verified = (metadata.get('run_id')==result.get('run_id')==config['run_id']
                and gateway_sender_matches(config,metadata,result)
                and metadata.get('actual_uplink')==actual==expected
                and metadata.get('expected_uplink')==expected
                and session.get('mode')==mode and matched_bytes>0
                and all(device==expected for device in checkpoints.values()))
    return {'expected':expected,'actual':actual,'window_routes':checkpoints,
            'matched_tcp_payload_bytes':matched_bytes,'verified':verified}


def analyze(root,output,gateway_root=None,cloud_root=None,mode_sources=None):
    """Read a legacy run or assemble accepted modes from separate archived attempts.

    For each accepted mode, mode_sources provides sender, gateway and cloud roots
    for that attempt. Missing modes stay unresolved in partial group reports.
    """
    root=Path(root);output=Path(output);output.mkdir(parents=True,exist_ok=False)
    c=read_json(root/'config.json');rows=[];subwindows=[];interface_rows=[];sender_subwindows=[];issues=[]
    split=c.get('profile')=='split'
    references=reference_ranges(c)
    modes=c.get('modes',['A','B','C'])
    grouped=mode_sources is not None
    if grouped and set(mode_sources)-set(modes):raise ValueError('attempts contain an unknown group mode')
    used_files={root/'config.json'}
    receiver_results={};source_rows={}
    for mode in modes:
        mode_cloud=cloud_root;source_error=None
        if grouped:
            source=mode_sources.get(mode)
            sr=rr=None
            if source:
                try:
                    folder=Path(source['sender'])/mode
                    used_files.update((folder.parent/'config.json',folder/'sender_result.json',folder/'receiver_result.json'))
                    sr,rr=completed_attempt(c,mode,folder)
                    if any(earlier['session_id']==sr['session_id'] for earlier in receiver_results.values()):
                        raise ValueError('duplicate session across accepted modes')
                    mode_cloud=source.get('cloud')
                    source_rows[mode]={key:str(Path(source[key])) for key in ('sender','gateway','cloud') if source.get(key) is not None}
                except (OSError,ValueError,KeyError,TypeError) as exc:
                    sr=rr=None
                    source_error=str(exc)
                    issues.append(dict(mode=mode,kind='error',reason='invalid accepted attempt: '+source_error))
        else:
            folder=root/mode;sr=read_json(folder/'sender_result.json') if (folder/'sender_result.json').exists() else None
            rr=read_json(folder/'receiver_result.json') if (folder/'receiver_result.json').exists() else None
        if rr:receiver_results[mode]=rr
        rate=throughput_mbps(rr['window']['unique_bytes'],rr['window']['window_s']) if rr and rr['complete_window'] else None
        if rr and rr['complete_window'] and rate is None:
            issues.append(dict(mode=mode,kind='error',reason='invalid receiver byte count/duration; throughput remains unknown'))
        row=dict(run_id=c['run_id'],pair_id=c['pair_id'],mode=mode,waypoint=c.get('waypoint'),actual_agl_m=c.get('actual_agl_m'),
                direction=f'{sender_id(c)}_to_cloud_upload',n=c.get('n',10),cloud_unique_bytes=rr['window']['unique_bytes'] if rr and rr['complete_window'] else None,
                 cloud_average_mbps=rate,status=sr['status'] if sr else 'NOT_RUN',session_id=sr['session_id'] if sr else None,
                 window_complete=rr['complete_window'] if rr else False,
                 error=(sr.get('error') or (rr.get('error') if rr else None)) if sr else source_error or 'missing sender result',
                 sender_error=sr.get('sender_error',sr.get('error')) if sr else source_error or 'missing sender result',receiver_error=rr.get('error') if rr else None)
        row.update(reference_check(mode,rate,references))
        if row['above_reference']:
            issues.append(dict(mode=mode,kind='warning',reason='throughput exceeds advisory reference; actual value retained without clipping'))
        if sr:
            for r in sr.get('whole_case_interfaces',[]):interface_rows.append(dict(mode=mode,basis='whole_case_local_interval',**r))
            for w in sr['warnings']:issues.append(dict(mode=mode,kind='warning',reason=w))
            proof=sr.get('path_and_counter_evidence',{})
            row['path_verified']=bool((proof.get('path_evidence') or {}).get('verified'))
            for r in proof.get('marker_observed_interfaces',[]):interface_rows.append(dict(mode=mode,basis='marker_observed_local_interval',**r))
            for r in proof.get('causal_window_tx_bounds',[]):
                item=dict(r);item['bound_method']=item.pop('basis',None)
                interface_rows.append(dict(mode=mode,basis='cloud_window_causal_bounds',**item))
            for r in proof.get('subwindow_interfaces',[]):sender_subwindows.append(dict(mode=mode,**r))
        else:row['path_verified']=False
        if rr:
            row['cloud_raw_replay']=None
            if mode_cloud:
                cloud_session=Path(mode_cloud)/rr['session_id']
                replay=replay_frames(rr,cloud_session/'frames.jsonl')
                if grouped:
                    archived_result=cloud_session/'result.json'
                    used_files.update((cloud_session/'frames.jsonl',archived_result))
                    try:
                        if read_json(archived_result)!=rr:raise ValueError('archive result differs from sender receipt')
                    except (OSError,ValueError,TypeError) as exc:
                        replay=dict(verified=False,reason=str(exc))
                row['cloud_raw_replay']=replay['verified']
                if not replay['verified']:issues.append(dict(mode=mode,kind='missing_evidence',reason='cloud frame replay failed: '+str(replay.get('reason'))))
            saved_rate=finite_rate(rr['window']['average_mbps'])
            if rate is not None and (saved_rate is None or abs(rate-saved_rate)>max(1e-9,abs(rate)*1e-12)):
                issues.append(dict(mode=mode,kind='error',reason='receiver saved rate differs from byte/time recomputation'))
            for sw in rr['window']['subwindows']:
                safe_sw=dict(sw)
                if finite_rate(sw.get('mbps')) is None and sw.get('mbps') is not None:
                    safe_sw['mbps']=None
                    issues.append(dict(mode=mode,kind='error',reason='invalid subwindow rate; raw receiver result retained'))
                subwindows.append(dict(mode=mode,session_id=rr['session_id'],**safe_sw))
            if rr['complete_window'] and not rr['window']['bytes_conserved']:issues.append(dict(mode=mode,kind='error',reason='byte conservation failed'))
            if rr.get('resource_monitor_error'):issues.append(dict(mode=mode,kind='missing_evidence',reason='cloud resource monitor: '+rr['resource_monitor_error']))
        else:row['cloud_raw_replay']=None
        if row['status']!='COMPLETE':issues.append(dict(mode=mode,kind='case_status',reason=row['error'] or row['status']))
        rows.append(row)
    rates={r['mode']:r['cloud_average_mbps'] for r in rows}
    g5,gr,numeric_pass=paired_gains({mode:rr['window'] for mode,rr in receiver_results.items() if rr['complete_window']})
    gateway_collected=bool(gateway_root and (Path(gateway_root)/'gateway.json').exists())
    cloud_collected=bool(cloud_root and rows and all(r['session_id'] and (Path(cloud_root)/r['session_id']/'frames.jsonl').exists() for r in rows))
    forward_verified=False
    uplinks={}
    if grouped:
        cloud_collected=bool(rows and all(r['session_id'] and source_rows.get(r['mode'],{}).get('cloud')
            and (Path(source_rows[r['mode']]['cloud'])/r['session_id']/'frames.jsonl').is_file() for r in rows))
        gateway_collected=forward_verified=True
        for mode in ('B','C'):
            row=next((r for r in rows if r['mode']==mode),None)
            source=source_rows.get(mode,{}).get('gateway')
            if not (source and row and row['session_id']):
                gateway_collected=forward_verified=False
                continue
            root201=Path(source);result201=root201/'result.json';gateway201=root201/'gateway.json'
            used_files.update((result201,gateway201))
            if not (gateway201.is_file() and result201.is_file()):
                gateway_collected=forward_verified=False
                continue
            try:
                gw=read_json(result201)
                session=((gw.get('forwarding_proof') or {}).get('sessions') or {}).get(row['session_id'],{})
                verified=session.get('mode')==mode and forwarding_verified(gw,c['run_id'],[row['session_id']])
                if 'gateway_uplink' in c:
                    evidence=uplink_evidence(c,mode,row['session_id'],read_json(gateway201),gw)
                    uplinks[mode]=evidence
                    verified=verified and evidence['verified']
            except (OSError,ValueError,TypeError,AttributeError):verified=False
            if not verified:issues.append(dict(mode=mode,kind='missing_evidence',reason='201 forwarding proof failed for accepted attempt'))
            forward_verified=forward_verified and verified
    elif gateway_collected and (Path(gateway_root)/'result.json').exists():
        gw=read_json(Path(gateway_root)/'result.json')
        expected=[r['session_id'] for r in rows if r['mode'] in ('B','C')]
        forward_verified=forwarding_verified(gw,c['run_id'],expected)
    if not gateway_collected:issues.append(dict(mode=None,kind='missing_evidence',reason='201 raw forwarding observer logs not collected'))
    if not cloud_collected:issues.append(dict(mode=None,kind='missing_evidence',reason='cloud raw frame logs not collected; inline result alone is insufficient for full audit'))
    if not forward_verified:issues.append(dict(mode=None,kind='missing_evidence',reason='201 ingress/egress forwarding packet match not verified for B/C sessions'))
    complete=set(rates)=={'A','B','C'} and all(r['status']=='COMPLETE' and r['window_complete'] for r in rows)
    paths=all(r['path_verified'] for r in rows)
    counters=all(r.get('delta_tx_bytes') is not None and r.get('delta_tx_packets') is not None for r in interface_rows if r['basis']=='marker_observed_local_interval') and len([r for r in interface_rows if r['basis']=='marker_observed_local_interval'])>=2*len(rows)
    field_metadata=bool(c.get('waypoint') is not None and isinstance(c.get('actual_agl_m'),(int,float)))
    if c.get('stage')=='field' and not field_metadata:issues.append(dict(mode=None,kind='missing_evidence',reason='field waypoint/actual height missing'))
    if c.get('local_test'):status='LOCAL_TEST_ONLY'
    elif c.get('profile','formal') not in ('formal','split'):status='SHORT_PRECHECK_ONLY'
    elif not complete or numeric_pass is None:status='NOT_VERIFIED'
    elif not numeric_pass:status='NUMERIC_FAIL'
    elif not (paths and counters and gateway_collected and cloud_collected and forward_verified and all(r['cloud_raw_replay'] for r in rows)) or any(i['kind']=='error' for i in issues) or c.get('stage')=='field' and not field_metadata:status='NOT_VERIFIED'
    else:status='BENCH_GROUP_PASS' if c.get('stage','bench')=='bench' else 'FIELD_GROUP_PASS'
    summary=dict(run_id=c['run_id'],pair_id=c['pair_id'],rows=rows,gain_5g_pct=g5,gain_radio_pct=gr,
                 numeric_pass=numeric_pass,status=status,all_modes_complete=complete,paths_verified=paths,
                 sender_counters_available=counters,gateway_raw_logs_collected=gateway_collected,cloud_raw_logs_collected=cloud_collected,gateway_forwarding_verified=forward_verified,
                 formal_flight_acceptance=False,issues=issues,
                 measurement_reference_mbps=references,measurement_reference_policy='advisory only; no clipping, no acceptance ceiling',
                 gain_comparison_basis='exact integer byte counts and decimal window durations; thresholds unchanged at 35% and 150%',
                 note='Per-group result only; all designated points/heights/directions must be covered for outline acceptance')
    if c.get('auto_shaping',{}).get('enabled'):
        auto_path=root/'auto_result.json'
        if grouped:
            candidate=next((source_rows[m]['sender'] for m in ('C','B','A') if m in source_rows),None)
            auto_path=Path(candidate)/'auto_result.json' if candidate else None
        auto=read_json(auto_path) if auto_path and auto_path.is_file() else None
        if auto is not None:used_files.add(auto_path)
        unlimited=bool(c.get('auto_shaping',{}).get('c_radio_unlimited',False))
        both=bool(c.get('auto_shaping',{}).get('c_5g_unlimited',False))
        controlled=bool(auto and auto.get('status')=='COMPLETE' and auto.get('classification_verified') and auto.get('cleanup_verified')
            and (auto.get('radio_target_condition') or {}).get('within_frozen_target_band'))
        summary.update(auto_shaping=auto,controlled_conditions_verified=controlled,
            matched_BC_radio_limits=not unlimited,c_radio_unlimited=unlimited,c_5g_unlimited=both,
            experiment_design=('A natural baseline; only B radio capped from A; B shaper released before C; C both paths unshaped'
                if both else 'A natural baseline; B radio capped from A; C radio unlimited and C 5G capped from A; asymmetric path limits'
                if unlimited else 'A natural baseline; B/C use budgets frozen from A; separate from matched fixed-cap and natural ABC groups'))
        if status in ('BENCH_GROUP_PASS','FIELD_GROUP_PASS'):
            status=('B_CAPPED_C_UNSHAPED_GROUP_PASS' if both else 'ASYMMETRIC_A_BASELINE_GROUP_PASS' if unlimited else 'CONTROLLED_A_BASELINE_GROUP_PASS') if controlled else 'NOT_VERIFIED'
        summary['status']=status
    if c.get('reverse_fixed'):
        from reverse_fixed import plan
        expected=plan(c['reverse_fixed'])['paths']
        caps={'A':expected['5g']['rate_bps'],'B':expected['radio']['rate_bps'],'C':None}
        shaping={}
        for mode in ('A','B','C'):
            received=receiver_results.get(mode)
            proof=(received or {}).get('cloud_shaping')
            if not received or not received.get('complete_window'):
                shaping[mode]=False
            elif mode=='C':
                shaping[mode]=proof is None
            else:
                shaping[mode]=bool(proof and proof.get('verified') and proof.get('cleanup_verified')
                                   and proof.get('cap_bps')==caps[mode])
        summary.update(reverse_fixed=dict(cap_bps=caps,receiver_shaping_verified=shaping,
                                         congestion_control=c['congestion_control']))
    if split:
        status='SPLIT_'+status
        warmup=c['warmup_s']
        summary.update(status=status,profile='split',fixed_warmup_s=warmup,
                       measurement_start='60-second window starts after path qualification'
                       + (f' and {warmup} s of warmup' if warmup else ''))
    if grouped:summary['mode_sources']=source_rows
    if grouped and 'gateway_uplink' in c:
        summary['gateway_uplink']={'expected':c['gateway_uplink'],'modes':uplinks}
    write_json(output/'summary.json',summary)
    csv_rows(output/'modes.csv',rows,list(rows[0]) if rows else ['mode'])
    csv_rows(output/'subwindows.csv',subwindows,['mode','session_id','index','start_ns','end_ns','unique_bytes','mbps'])
    csv_rows(output/'sender_interfaces.csv',interface_rows,['mode','interface','basis','bound_method','start_ns','end_ns','actual_s','delta_tx_bytes','delta_tx_packets','tx_mbps','tx_bytes_min','tx_bytes_max','reason'])
    csv_rows(output/'sender_subwindows.csv',sender_subwindows,['mode','index','interface','start_ns','end_ns','actual_s','delta_tx_bytes','delta_tx_packets','tx_mbps'])
    csv_rows(output/'issues.csv',issues,['mode','kind','reason'])
    def fmt(v):return 'N/A' if v is None else '%.6f'%v if isinstance(v,float) else str(v)
    body='<h1>TC03 aggregation test</h1><p>'+html.escape(status)+'</p><p>Gain vs 5G: '+fmt(g5)+'%; gain vs radio: '+fmt(gr)+'%</p>'
    if 'gateway_uplink' in summary:
        observed=', '.join(mode+' '+fmt(uplinks.get(mode,{}).get('actual')) for mode in ('B','C'))
        body+='<p>201 uplink: '+html.escape(c['gateway_uplink'])+'; observed: '+html.escape(observed)+'</p>'
    body+='<table><tr><th>Mode</th><th>Cloud unique bytes</th><th>Mbps</th><th>State</th><th>Path proof</th></tr>'
    for r in rows:body+='<tr>'+''.join('<td>'+html.escape(fmt(r[k]))+'</td>' for k in ('mode','cloud_unique_bytes','cloud_average_mbps','status','path_verified'))+'</tr>'
    body+='</table><h2>Receiver subwindows</h2>'
    colors={'A':'#2366b1','B':'#bd6526','C':'#25864b'}
    maxrate=axis_upper([r.get('mbps') for r in subwindows])
    body+='<svg viewBox="0 0 800 250" role="img" aria-label="Receiver subwindow throughput">'
    for mode in ('A','B','C'):
        points=[r for r in subwindows if r['mode']==mode];segment=[]
        for r in points+[{'mbps':None}]:
            if not isinstance(r['mbps'],(int,float)):
                if segment:body+='<polyline fill="none" stroke="'+colors[mode]+'" stroke-width="3" points="'+' '.join(segment)+'"/>';segment=[]
                continue
            segment.append('%.2f,%.2f'%(40+720*(r['index']+.5)/max(1,len(points)),210-180*(r['mbps']/maxrate)))
    body+='</svg><p>A blue / B orange / C green; horizontal: equal subwindows; vertical: 0 to '+fmt(maxrate)+' Mbps.</p>'
    body+='<h2>Missing data and anomalies</h2><ul>'+''.join('<li>'+html.escape(str(i['mode'])+': '+i['reason'])+'</li>' for i in issues)+'</ul>'
    body+='<p>Sender NIC bytes include framing, retransmissions and background traffic. They are not receiver goodput. This report is not three-height flight acceptance.</p>'
    page='<!doctype html><meta charset="utf-8"><title>TC03 report</title><style>body{font-family:system-ui;max-width:1100px;margin:32px auto;padding:16px}table{border-collapse:collapse;width:100%}td,th{padding:10px;border:1px solid #ccc;text-align:left}svg{width:100%;max-width:900px}</style>'+body
    (output/'report.html').write_text(page,encoding='utf-8')
    files=sorted(p for p in used_files if p.is_file()) if grouped else [p for p in root.rglob('*') if p.is_file() and output not in p.parents]
    write_json(output/'source_manifest.json',[dict(path=str(p),sha256=digest(p)) for p in files])
    return summary
