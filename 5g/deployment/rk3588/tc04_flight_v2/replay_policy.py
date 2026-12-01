"""Shadow eligibility on fixed historical traffic, not counterfactual flight results."""
import argparse
import json
from pathlib import Path
from collections import Counter

from health_policy import AckLedger, PolicyConfig, RollingHealth, VERSION

BASE=Path(__file__).resolve().parent
ROOT=BASE.parents[2]


def replay(log, events_file, output, profile):
    output=Path(output);output.mkdir(parents=True,exist_ok=False)
    cfg=PolicyConfig.from_mapping(json.loads(Path(profile).read_text('utf-8')))
    cache=json.loads(Path(events_file).read_text('utf-8'))
    events=[e for e in cache['all_events']['90'] if e.get('switch')]
    ledger=AckLedger(cfg);health=[RollingHealth(cfg),RollingHealth(cfg)]
    first={};counts=Counter();original_window_rejections=Counter()
    with Path(log).open(encoding='utf-8') as f:
        for no,line in enumerate(f,1):
            r=json.loads(line);kind=r['kind'];path=r.get('path');now=r['t_ns']
            if kind=='tx' and r.get('message') in ('data','heartbeat'):
                ledger.sent((path,r['message'],r['seq']),r['send_call_before_ns'])
            elif kind=='ack' and r.get('ack_kind') in ('data','heartbeat'):
                w=ledger.acknowledge((path,r['ack_kind'],r['ack_seq']),now)
                result=health[path].observe(w['sent_ns'],now,r['ack_kind'],r['ack_seq'],w['control_eligible'])
                counts[w['status']]+=1
                for e in events:
                    if e['detect']['t_ns']<=now<=e['switch']['t_ns'] and path==e['detect']['target_path'] and result!='accepted':
                        original_window_rejections[e['event_id']]+=1
            elif kind not in ('natural_detect','switch'):continue
            states=[h.snapshot(now) for h in health]
            for e in events:
                d=e['detect'];eid=e['event_id']
                if (eid not in first and d['t_ns']<=now<=e['switch']['t_ns']
                        and states[d['target_path']]['fast_ready']):
                    first[eid]=dict(candidate_ns=now,line=no,after_original_detection_ms=(now-d['t_ns'])/1e6,
                                    state=states[d['target_path']])
    rows=[]
    for e in events:
        rows.append(dict(event_id=e['event_id'],target=e['detect']['target_path'],
                         original_wait_ms=e['detection_to_switch_ms'],
                         shadow_first_candidate=first.get(e['event_id']),
                         rejected_health_acks_during_original_wait=original_window_rejections[e['event_id']]))
    result=dict(policy_version=VERSION,policy=cfg.__dict__,events=rows,ack_match_results=dict(counts),
        scope='Fixed historical actual paths and send schedule. Original detection instants retained only as reference. Candidate timestamps are ACK/tx sampling instants, not real switches, target first packets or latency improvements.',
        physical_root_cause_fixed=False,actual_new_policy_network_test=False)
    (output/'shadow_eligibility.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(rows,ensure_ascii=False,indent=2))
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--sender-log',type=Path,required=True)
    p.add_argument('--events-file',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--profile',type=Path,default=BASE/'profiles/rolling_20ms.json');a=p.parse_args()
    replay(a.sender_log,a.events_file,a.output,a.profile)
