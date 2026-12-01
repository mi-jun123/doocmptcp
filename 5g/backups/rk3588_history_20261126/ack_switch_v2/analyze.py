"""Analyze matched generated/delivered business sequences and same-clock ACK recovery."""
from collections import Counter
import json
from pathlib import Path


def load_events(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def analyze_direction(sender, receiver):
    start = dict(next(r for r in sender if r['kind'] == 'start'))
    begin = next((r for r in sender if r['kind'] == 'business_begin'), None)
    if begin and 'business_start' in begin:
        start.update(business_start=begin['business_start'], business_end=begin['business_end'])
    cfg = start['config']
    generated = {r['seq']: r for r in sender if r['kind'] == 'generated'}
    delivered = {r['seq']: r for r in receiver if r['kind'] == 'deliver' and r['seq'] in generated}
    acks = [r for r in sender if r['kind'] == 'ack' and r['message'] == 'data_ack' and r['seq'] in generated]
    active_s = cfg['duration_s'] - sum(b - a for a, b in cfg['idle_windows'])
    rows = sorted(delivered.values(), key=lambda r: r['t'])
    progress, high = [], -1
    for row in rows:
        if row['seq'] > high:
            progress.append(row)
            high = row['seq']
    gaps, send_gaps = [], []
    excluded_idle = 0

    def crosses_idle(a, b):
        left = a - start['business_start']
        right = b - start['business_start']
        return any(left < end and right >= begin for begin, end in cfg['idle_windows'])

    for a, b in zip(progress, progress[1:]):
        if crosses_idle(generated[a['seq']]['t'], generated[b['seq']]['t']):
            excluded_idle += 1
        else:
            gaps.append((b['t'] - a['t']) * 1000)
    gen_rows = sorted(generated.values(), key=lambda r: r['t'])
    for a, b in zip(gen_rows, gen_rows[1:]):
        if not crosses_idle(a['t'], b['t']):
            send_gaps.append((b['t'] - a['t']) * 1000)
    recoveries = []
    for f in (r for r in sender if r['kind'] == 'fault_start'):
        eligible = [r for r in acks if r['path'] != f['path'] and r['sent_at'] >= f['t']
                    and r['seq'] >= f['next_data_seq']]
        first = min(eligible, key=lambda r: r['t']) if eligible else None
        switches = [r for r in sender if r['kind'] == 'switch' and r['t'] >= f['t'] and r['old_path'] == f['path']]
        transition = min(switches, key=lambda r: r['t']) if switches else None
        recoveries.append(dict(fault_id=f['fault_id'], path=f['path'], active_at_fault=f['active'],
                               fault_hit_active=f['active'] == f['path'],
                               detection_to_select_ms=(transition['t'] - f['t']) * 1000 if transition else None,
                               fault_to_business_ack_ms=(first['t'] - f['t']) * 1000 if first else None,
                               confirmed_seq=first['seq'] if first else None,
                               under_200ms=bool(first and (first['t'] - f['t']) * 1000 < 200)))
    tx = [r for r in sender if r['kind'] == 'tx']
    request_txs = [r for r in tx if r['message'] == 'heartbeat']
    phase_counts = Counter()
    active = cfg['initial_path']
    for row in sender:
        if row['kind'] == 'switch':
            active = row['new_path']
        if row['kind'] == 'tx' and row['message'] == 'heartbeat':
            elapsed = row['t'] - start['business_start']
            if 0 <= elapsed < cfg['duration_s']:
                phase = 'idle' if any(a <= elapsed < b for a, b in cfg['idle_windows']) else 'busy'
                phase_counts[f'{phase}_{"main" if row["path"] == active else "standby"}'] += 1
    stop = next((r for r in reversed(sender) if r['kind'] == 'stop'), None)
    measured_s = stop['t'] - start['t'] if stop else None
    control_bytes = sum(r['bytes'] for r in tx if r['message'] in ('heartbeat', 'heartbeat_ack'))
    data_ack_bytes = sum(r['bytes'] for r in tx if r['message'] == 'data_ack')
    traffic = {name: dict(packets=sum(r['message'] == name for r in tx),
                         udp_bytes=sum(r['bytes'] for r in tx if r['message'] == name))
               for name in ('data', 'data_ack', 'heartbeat', 'heartbeat_ack')}
    return dict(generated=len(generated), delivered=len(delivered),
                loss_fraction=(len(generated) - len(delivered)) / len(generated) if generated else None,
                offered_payload_mbps=sum(r['payload_bytes'] for r in generated.values()) * 8 / active_s / 1e6,
                delivered_payload_mbps=sum(r['payload_bytes'] for r in delivered.values()) * 8 / active_s / 1e6,
                business_active_s=active_s,
                max_active_receive_progress_gap_ms=max(gaps) if gaps else None,
                max_active_send_gap_ms=max(send_gaps) if send_gaps else None,
                configured_idle_gaps_excluded=excluded_idle,
                endpoints_received=bool(generated and min(generated) in delivered and max(generated) in delivered),
                complete=bool(stop and stop['reason'] == 'duration_complete'),
                loop_max_ms=stop.get('loop_max_ms') if stop else None,
                heartbeat_requests=len(request_txs), heartbeat_phase_counts=dict(phase_counts),
                heartbeat_suppressed=sum(v for k, v in (stop or {}).get('counters', {}).items() if k.startswith('hb_suppressed')),
                heartbeat_udp_kbps=control_bytes * 8 / measured_s / 1000 if measured_s else None,
                business_ack_udp_kbps=data_ack_bytes * 8 / measured_s / 1000 if measured_s else None,
                traffic=traffic, switches=sum(r['kind'] == 'switch' for r in sender),
                business_rx_paths=dict(Counter(str(r['path']) for r in delivered.values())),
                recoveries=recoveries)


def capture_evidence(path):
    if not path.exists():
        return dict(complete=False, counts={})
    lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    counts = {f'{interface}_{direction}': sum(f' {interface} {direction} IP ' in line for line in lines)
              for interface in ('wg0', 'eth1', 'wwan0') for direction in ('In', 'Out')}
    return dict(complete=any(line.startswith('captured_headers=') for line in lines), counts=counts)


def analyze_trial(folder, require_capture=True):
    events = {role: load_events(folder / role / 'events.jsonl') for role in ('client', 'peer')}
    directions = {role: analyze_direction(events[role], events['peer' if role == 'client' else 'client'])
                  for role in events}
    evidence = {role: capture_evidence(folder / role / 'packets.log') for role in events}
    all_complete = all(r['complete'] for r in directions.values())
    capture_ok = all(r['complete'] and all(r['counts'].values()) for r in evidence.values())
    valid = all_complete and (capture_ok or not require_capture)
    recoveries = [r for d in directions.values() for r in d['recoveries']]
    gaps_ok = all(d['max_active_receive_progress_gap_ms'] is not None
                  and d['max_active_receive_progress_gap_ms'] < 200 and d['endpoints_received']
                  for d in directions.values())
    pacing_ok = all(d['max_active_send_gap_ms'] is not None and d['max_active_send_gap_ms'] < 50
                    for d in directions.values())
    faults_ok = all(r['under_200ms'] and r['fault_hit_active'] for r in recoveries)
    cfg = next(r['config'] for r in events['client'] if r['kind'] == 'start')
    fault_coverage_ok = len(recoveries) == len(cfg['faults'])
    target = ('PASS' if valid and pacing_ok and gaps_ok and faults_ok and fault_coverage_ok
              else 'FAIL' if valid and (not gaps_ok or not faults_ok)
              else 'NOT_VALIDATED')
    result = dict(profile=cfg['label'], period_ms=cfg['period_ms'], timeout_ms=cfg['timeout_ms'],
                  directions=directions, path_evidence=evidence, logs_and_paths_valid=valid,
                  pacing_valid=pacing_ok, fault_coverage_valid=fault_coverage_ok,
                  conservative_200ms_status=target,
                  metric='same-sender fault onset to post-fault alternate-path DATA_ACK; receiver gaps exclude configured idle only',
                  limitations=['Synthetic UDP sink, not video or maximum link capacity.',
                               'Fault injection affects this endpoint process channel, not hardware/radio.',
                               'UDP byte counts exclude IP/VPN/radio overhead; capture hub traffic may include background VPN traffic.',
                               'Cross-board monotonic clocks are never subtracted.'])
    (folder / 'analysis.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return result


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    print(json.dumps(analyze_trial(args.folder), ensure_ascii=False, indent=2))
