"""Policy diagnostics; keep existing controlled/natural timing definitions."""
from collections import Counter


def summarise_policy(rows):
    start=next((r for r in rows if r['kind']=='start'),{})
    health_acks=[r for r in rows if r['kind']=='ack' and r.get('ack_kind') in ('data','heartbeat')]
    switches=[r for r in rows if r['kind']=='switch']
    return dict(policy_version=start.get('policy_version'),policy=start.get('config',{}).get('health_policy'),
                ack_results=dict(Counter(r.get('health_result','missing') for r in health_acks)),
                match_results=dict(Counter(r.get('match_status','missing') for r in health_acks)),
                health_transitions=[r for r in rows if r['kind']=='health_state'],
                emergency_switches=[r for r in switches if r.get('policy_reason')=='emergency_failover'],
                preferred_returns=[r for r in switches if r.get('policy_reason')=='preferred_return'],
                note='Preferred returns are POLICY_RETURN/R events, separate from fault recovery. No physical-fault onset is inferred.')
