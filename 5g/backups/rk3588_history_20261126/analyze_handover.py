"""Conservative <200 ms acceptance of forced, fixed-socket link handovers.

Uses each board's own monotonic clock. Never subtracts the packet period,
compares monotonic values across boards, or treats absent evidence as a pass.
"""
import argparse
import datetime
import json
from pathlib import Path


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding='utf8').splitlines() if line.strip()]


def advancing(data):
    result=[]
    highest=-1
    for row in sorted(data,key=lambda r:r['t']):
        if row['seq']>highest:
            result.append(row);highest=row['seq']
    return result


def gaps(data):
    return [round((b['t']-a['t'])*1000,6) for a,b in zip(data,data[1:])]


def window(data,event,record_start,record_stop,threshold=200):
    lo=event['request_monotonic']-.5
    hi=event['completed_monotonic']+.5
    if not record_start<=lo<hi<=record_stop:
        return {'evaluable':False,'passed':False,'reason':'Recording does not cover switch window'}
    before=[r for r in data if r['t']<lo]
    inside=[r for r in data if lo<=r['t']<=hi]
    after=[r for r in data if r['t']>hi]
    selected=before[-1:]+inside+after[:1]
    complete=bool(before and after)
    # A silent tail must remain visible as a lower bound, not disappear from max().
    if not before:selected.insert(0,{'t':lo})
    if not after:selected.append({'t':hi})
    maximum=max(gaps(selected),default=None)
    failed=maximum is not None and maximum>=threshold
    return {'evaluable':complete or failed,'passed':complete and maximum is not None and maximum<threshold,
            'window_start_monotonic':lo,'window_end_monotonic':hi,
            'max_progress_gap_ms':maximum,'censored':not complete,
            'note':'Full inter-arrival gap; includes pacing and network jitter. Censored gaps are lower bounds.'}


def analyze(run):
    orchestration=json.loads((run/'orchestration.json').read_text(encoding='utf8'))
    client=rows(run/'client/udp.jsonl');receiver=rows(run/'peer/receiver.jsonl')
    start=next(r for r in client if r['kind']=='start')
    stop=next((r for r in receiver if r['kind']=='receiver_stop'),None)
    rstart=next(r for r in receiver if r['kind']=='receiver_start')
    sent={r['seq']:r for r in client if r['kind']=='sent'}
    # Match source socket and the original sender timestamp to this run.
    data=[r for r in receiver if r['kind']=='data' and r['seq'] in sent
          and r['sender_t']==sent[r['seq']]['t'] and r['source']==start['local']]
    received=advancing(data)
    echo_rows=[r for r in client if r['kind']=='received' and r['seq'] in sent]
    echoed=advancing(echo_rows)
    events={role:[] for role in ['client','peer']};resets=[];errors=[]
    for e in orchestration['events']:
        if e['exit']!=0:errors.append({'role':e['role'],'command':e['command'],'exit':e['exit']})
        if e['exit']==0 and 'overlay_route.py select' in e['command']:
            value=json.loads(e['stdout']);events[value['role']].append(value)
        if e['exit']==0 and 'overlay_route.py reset' in e['command']:resets.append(json.loads(e['stdout']))
    expected=['5g']+['radio' if i%2 else '5g' for i in range(1,21)]
    sequence_ok=all([e['mode'] for e in events[role]]==expected for role in events)
    route_ok=len(resets)==2 and {r['role'] for r in resets}=={'client','peer'} and all(
        all(r[k] for k in ['owned_route_absent','main_routes_restored','management_route_unchanged']) for r in resets)
    capture={};phase_evidence=[]
    for role in events:
        lines=(run/role/'packets.log').read_text(encoding='utf8',errors='replace').splitlines()
        capture[role]={dev:sum(f' {dev} In IP ' in s and '10.0.0.2.' in s and '10.0.0.4.' in s and '35888' in s for s in lines) for dev in ['eth1','wg0']}
        capture[role]['wwan0']=sum(' wwan0 ' in s and '47.102.118.202.' in s and '51820' in s for s in lines)
        for event in events[role]:
            at=datetime.datetime.fromisoformat(event['at']).timestamp()
            dev='eth1' if event['mode']=='radio' else 'wg0'
            count=0
            for line in lines:
                if f' {dev} In IP ' in line and '10.0.0.2.' in line and '10.0.0.4.' in line and '35888' in line:
                    if at+.1<=float(line.split()[0])<=at+1.2:count+=1
            phase_evidence.append({'role':role,'mode':event['mode'],'at':event['at'],'expected_interface':dev,'inbound_packet_headers':count})
    transitions=[]
    cstop=max((r['t'] for r in client if 't' in r),default=start['monotonic'])
    for role in events:
        for e in events[role][1:]:
            if 'request_monotonic' not in e or 'completed_monotonic' not in e:
                evaluation={'evaluable':False,'passed':False,'reason':'Missing board-local event clock'}
            elif role=='peer':
                evaluation=window(received,e,rstart['t'],stop['t']) if stop else {'evaluable':False,'passed':False,'reason':'Receiver has no completed log'}
            else:evaluation=window(echoed,e,start['monotonic'],cstop)
            transitions.append(dict(evaluation,role=role,to=e['mode'],at=e['at'],route_command_ms=e['change_ms']))
    sender_gaps=gaps(sorted(sent.values(),key=lambda r:r['t']))
    observed_hz=(len(sent)-1)/(max(r['t'] for r in sent.values())-min(r['t'] for r in sent.values())) if len(sent)>1 else 0
    all_rx_gaps=gaps(received);all_echo_gaps=gaps(echoed)
    checks={
        'profile_100hz_20_switches':orchestration.get('profile')=='handover_200ms' and start['hz']>=100 and sequence_ok,
        'sender_resolution_valid':observed_hz>=80 and bool(sender_gaps) and max(sender_gaps)<50,
        'receiver_log_complete':stop is not None,
        'stream_endpoints_received':bool(sent) and all(n in {r['seq'] for r in data} and n in {r['seq'] for r in echo_rows} for n in [min(sent),max(sent)]),
        'both_paths_captured_on_both_boards':all(all(n>0 for n in v.values()) for v in capture.values()),
        'each_selected_phase_has_expected_path_data':len(phase_evidence)==42 and all(p['inbound_packet_headers']>0 for p in phase_evidence),
        'routes_restored':route_ok,
        'all_control_commands_succeeded':not errors,
        'all_40_board_windows_evaluable':len(transitions)==40 and all(t['evaluable'] for t in transitions),
        'all_switch_windows_below_200ms':len(transitions)==40 and all(t['passed'] for t in transitions),
        'whole_stream_progress_gaps_below_200ms':bool(all_rx_gaps and all_echo_gaps) and max(all_rx_gaps)<200 and max(all_echo_gaps)<200,
    }
    # A measured >=200 ms interruption fails even if another gate is missing.
    observed_failure=any(t.get('max_progress_gap_ms',0)>=200 for t in transitions) or any(g>=200 for g in all_rx_gaps+all_echo_gaps)
    verdict='PASS' if all(checks.values()) else ('FAIL' if observed_failure else 'NOT_VALIDATED')
    return {'run_id':run.name,'scope':'forced link switching; no autonomous failure detection or UAV workload validation',
            'verdict':verdict,'threshold_ms':200,'comparison':'strictly less than',
            'checks':checks,'sent':len(sent),'receiver_unique':len({r['seq'] for r in data}),
            'echo_unique':len({r['seq'] for r in echo_rows}),'echo_progress_packets':len(echoed),
            'receiver_loss_fraction':1-len({r['seq'] for r in data})/len(sent) if sent else None,
            'observed_sender_hz':observed_hz,'max_sender_gap_ms':max(sender_gaps,default=None),
            'max_receiver_progress_gap_ms':max(all_rx_gaps,default=None),
            'max_echo_progress_gap_ms':max(all_echo_gaps,default=None),
            'transitions':transitions,'capture':capture,'phase_evidence':phase_evidence,'control_errors':errors,
            'limitations':['100 Hz small UDP probe; not a throughput or video test',
                           'Packet sequence progress is not video decode progress or a one-way age bound',
                           'Forced switches exclude fault detection time; no automatic recovery SLA claim',
                           'Two seconds between switches; one stationary trial is not a reliability guarantee',
                           'Inter-arrival gaps include pacing and jitter; no nominal-period subtraction']}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('run',type=Path);a=parser.parse_args()
    try:result=analyze(a.run)
    except (OSError,ValueError,KeyError,StopIteration) as exc:
        result={'run_id':a.run.name,'verdict':'NOT_VALIDATED','error':type(exc).__name__+': '+str(exc)}
    output=a.run/'handover_acceptance.json'
    output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print(json.dumps({k:v for k,v in result.items() if k not in ['transitions','capture','phase_evidence']},ensure_ascii=False,indent=2))
    return 0 if result['verdict']=='PASS' else 2


if __name__=='__main__':raise SystemExit(main())
