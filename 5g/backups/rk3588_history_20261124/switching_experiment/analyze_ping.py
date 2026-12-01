"""Analyze fixed-identity ping and per-board ICMP header evidence."""
import argparse
import json
from pathlib import Path
from common import ROLES,write
from analyze_handover import advancing,gaps,window


def read(path):return json.loads(path.read_text(encoding='utf8'))


def analyze(run):
    cfg=read(run/'config.json');events=read(run/'orchestration.json')['events']
    ping=read(run/'client/ping/summary.json')
    choices={role:[] for role in ROLES};resets=[]
    for event in events:
        if event['exit']==0 and 'link_control.py select ' in event['command']:
            choice=json.loads(event['stdout']);choices[choice['role']].append(choice)
        if event['exit']==0 and 'link_control.py reset ' in event['command']:resets.append(json.loads(event['stdout']))
    expected=['5g']+['radio' if i%2 else '5g' for i in range(1,cfg['switches']+1)]
    all_records={role:[json.loads(line) for line in (run/role/'icmp_headers.jsonl').read_text(encoding='utf8').splitlines() if line.strip()] for role in ROLES}
    identity={role:{r['icmp_id'] for r in records if r.get('protocol')=='icmp' and r.get('direction')=='in' and r['icmp_type']==(0 if role=='client' else 8)} for role,records in all_records.items()}
    single_identity=len(identity['client'])==1 and identity['client']==identity['peer']
    identifier=next(iter(identity['client'])) if single_identity else None
    per_board={};transitions=[];phases=[];captures_complete=True
    for role in ROLES:
        records=all_records[role]
        start=next((r['t'] for r in records if r['kind']=='capture_start'),None)
        stop=next((r['t'] for r in records if r['kind']=='capture_stop'),None)
        captures_complete=captures_complete and start is not None and stop is not None
        incoming=[r for r in records if r.get('protocol')=='icmp' and r.get('direction')=='in'
                  and r['icmp_id']==identifier and r['icmp_type']==(0 if role=='client' else 8)]
        progress=advancing(incoming);intervals=gaps(progress)
        per_board[role]={'unique_sequences':len({r['seq'] for r in incoming}),
                         'progress_packets':len(progress),'max_progress_gap_ms':max(intervals,default=None),
                         'interfaces':{iface:sum(r['interface']==iface for r in incoming) for iface in ['eth1','wg0']},
                         'vpn_outer_headers':sum(r.get('protocol')=='vpn_udp' and r['interface']=='wwan0' for r in records)}
        for i,choice in enumerate(choices[role]):
            dev='eth1' if choice['mode']=='radio' else 'wg0'
            lo=choice['completed_monotonic']+.05
            hi=choices[role][i+1]['request_monotonic'] if i+1<len(choices[role]) else lo+2
            count=sum(r['interface']==dev and lo<=r['t']<hi for r in incoming)
            phases.append({'role':role,'mode':choice['mode'],'expected_interface':dev,'packets':count})
            if i:
                result=window(progress,choice,start,stop) if start is not None and stop is not None else {'evaluable':False,'passed':False}
                transitions.append(dict(result,role=role,to=choice['mode']))
    final={role:read(run/role/'final_state.json') for role in ROLES}
    checks={
        'single_bidirectional_icmp_identity':single_identity,
        'requested_sequence_complete_on_both_boards':all([r['mode'] for r in choices[role]]==expected for role in ROLES),
        'ping_summary_complete_and_no_loss':ping['has_summary'] and bool(ping['transmitted']) and ping['transmitted']==ping['reported_received'],
        'capture_processes_finished':captures_complete,
        'all_request_reply_sequences_captured':bool(ping['reported_received']) and all(p['unique_sequences']==ping['reported_received'] for p in per_board.values()),
        'all_phases_have_expected_interface_data':len(phases)==2*len(expected) and all(p['packets']>0 for p in phases),
        'both_cellular_underlays_captured':all(p['vpn_outer_headers']>0 for p in per_board.values()),
        'both_resets_verified':len(resets)==2 and all(r['owned_route_absent'] and r['management_route_unchanged'] and r['main_routes_restored'] for r in resets),
        'final_routes_and_processes_restored':all(f['main_routes_equal_to_pilot_start'] and not f['tagged_routes'] and not f['active_experiment_processes'] for f in final.values()),
        'all_control_commands_succeeded':all(e['exit']==0 for e in events),
    }
    complete=all(checks.values())
    whole_gap_ok=all(p['max_progress_gap_ms'] is not None and p['max_progress_gap_ms']<200 for p in per_board.values())
    windows_ok=len(transitions)==cfg['switches']*2 and all(t['passed'] for t in transitions)
    return {'run_id':run.name,'observed_icmp_id':identifier,'network_test_complete':complete,'icmp_gaps_below_200ms_this_run':complete and whole_gap_ok and windows_ok,
            'checks':checks,'per_board':per_board,'ping':ping,'transitions':transitions,'phases':phases,
            'limitations':['ICMP packet continuity only; no video code or video test in this delivery',
                           'Forced switch schedule excludes autonomous failure detection and recovery time',
                           'One short stationary test cannot establish a reliability guarantee',
                           'Packet inter-arrival gaps include pacing; no packet-period subtraction']}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('run',type=Path);a=p.parse_args()
    try:result=analyze(a.run)
    except (OSError,ValueError,KeyError,StopIteration) as exc:
        result={'run_id':a.run.name,'network_test_complete':False,'icmp_gaps_below_200ms_this_run':False,'error':str(exc)}
    write(a.run/'summary.json',result)
    print(json.dumps({k:v for k,v in result.items() if k not in ['phases','transitions']},ensure_ascii=False,indent=2))
    return 0 if result['icmp_gaps_below_200ms_this_run'] else 2


if __name__=='__main__':raise SystemExit(main())
