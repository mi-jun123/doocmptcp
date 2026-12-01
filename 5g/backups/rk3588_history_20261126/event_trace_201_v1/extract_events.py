"""Extract node labels from original V2 logs; no traffic generation or performance verdict."""
import argparse
import csv
import json
from pathlib import Path


def read(path):
    rows = []
    with path.open(encoding='utf-8') as stream:
        for line_number, line in enumerate(stream, 1):
            if line.strip():
                rows.append(dict(json.loads(line), source_line=line_number))
    return rows


def extract(folder, output):
    output.mkdir(parents=True, exist_ok=False)
    logs = {role: read(folder / role / 'events.jsonl') for role in ('client', 'peer')}
    events = []
    markers = [row for row in logs['client'] if row['kind'] == 'fault_start']
    restores = [row for row in logs['client'] if row['kind'] == 'fault_end']

    def emit(role, label, row=None, status='OBSERVED', **extra):
        event = dict(node_id='A/206' if role == 'client' else 'B/201', board_role=role,
                     label=label, event_time_s=row.get('t') if row else None,
                     clock_domain=role + '/original_monotonic', time_unit='seconds_float',
                     status=status, source_line=row.get('source_line') if row else None,
                     path_id=row.get('path') if row else None, seq=row.get('seq') if row else None)
        event.update(extra)
        events.append(event)

    for role, rows in logs.items():
        start = next(row for row in rows if row['kind'] == 'start')
        cfg = start['config']
        main, target = cfg['trace_main_path'], cfg['trace_target_path']
        scenario = cfg['trace_scenario']
        last_ack, previous_health, last_false = {}, None, {}
        first_drop, matching_first = set(), set()
        emit(role, 'RUN_START', start, scenario=scenario, case=cfg['trace_case'], session_id=cfg['session'])
        for label in ('DETECTION_INTERNAL', 'DECISION_INTERNAL', 'EXECUTION_COMPLETE_INTERNAL'):
            emit(role, label, status='NOT_INSTRUMENTED', reason='Original core has no separate internal timestamp')
        for row in rows:
            kind, path = row['kind'], row.get('path')
            if kind == 'business_begin':
                emit(role, 'BASELINE_READY', row)
            elif kind == 'ack':
                last_ack[path] = row
            elif kind == 'fault_start':
                emit(role, 'FAULT_APPLIED_RECORD', row, fault_id=row['fault_id'],
                     active_at_fault=row['active'], next_data_seq=row['next_data_seq'])
                role_valid = row['active'] != path if scenario == 'AUX_BREAK' else row['active'] == path
                if not role_valid:
                    emit(role, 'ROLE_CHANGED', row, status='SCENARIO_MISMATCH')
                if path in last_ack:
                    ack = last_ack[path]
                    emit(role, 'LAST_VALID_ACK_SNAPSHOT', ack, fault_id=row['fault_id'],
                         request_sent_s=ack['sent_at'], snapshot_record_time_s=row['t'])
            elif kind == 'fault_end':
                emit(role, 'RESTORE_APPLIED_RECORD', row, fault_id=row['fault_id'])
            elif kind in ('drop_tx', 'drop_rx') and path not in first_drop:
                first_drop.add(path)
                emit(role, 'FIRST_ACTUAL_DROP', row, direction='TX' if kind == 'drop_tx' else 'RX')
            elif kind == 'switch':
                emit(role, 'SWITCH_EVENT', row, old_path=row['old_path'], new_path=row['new_path'],
                     reason=row['reason'], unexpected=scenario == 'AUX_BREAK')
            elif kind == 'health':
                if previous_health is not None:
                    for p in (0, 1):
                        for field in ('alive', 'ready'):
                            if previous_health[field][p] != row[field][p]:
                                label = f'PATH_{field.upper()}_{"TRUE" if row[field][p] else "FALSE"}_OBSERVED'
                                emit(role, label, row, path_id=p, status='OBSERVATION_WINDOW',
                                     earliest_s=previous_health['t'], latest_s=row['t'])
                        if previous_health['ready'][p] and not row['ready'][p]:
                            last_false[p] = row['t']
                            if p in last_ack:
                                ack = last_ack[p]
                                emit(role, 'LAST_ACK_BEFORE_LOCAL_UNAVAILABLE_SNAPSHOT', ack,
                                     request_sent_s=ack['sent_at'], snapshot_record_time_s=row['t'])
                        elif not previous_health['ready'][p] and row['ready'][p] and p in last_false:
                            emit(role, 'PATH_READY_AGAIN_OBSERVED', row, path_id=p,
                                 status='OBSERVATION_WINDOW', earliest_s=previous_health['t'], latest_s=row['t'])
                previous_health = row
            elif kind in ('tx', 'rx', 'deliver', 'ack'):
                pass
            if kind in ('tx', 'rx', 'deliver', 'ack'):
                for fault in markers:
                    if row.get('seq', -1) < fault['next_data_seq']:
                        continue
                    business = kind == 'deliver' or row.get('message') in ('data', 'data_ack')
                    if not business:
                        continue
                    new_path = main if scenario == 'AUX_BREAK' else 1 - fault['path']
                    if path != new_path:
                        continue
                    if kind == 'tx' and row.get('message') == 'data':
                        label = 'MAIN_DATA_TX_RECORDED' if scenario == 'AUX_BREAK' else 'NEW_PATH_DATA_TX_RECORDED'
                    elif kind == 'rx' and row.get('message') == 'data':
                        label = 'MAIN_DATA_RX' if scenario == 'AUX_BREAK' else 'NEW_PATH_DATA_RX'
                    elif kind == 'deliver':
                        label = 'MAIN_DATA_DELIVER' if scenario == 'AUX_BREAK' else 'NEW_PATH_DATA_DELIVER'
                    elif kind == 'tx' and row.get('message') == 'data_ack':
                        label = 'MAIN_ACK_TX_RECORDED' if scenario == 'AUX_BREAK' else 'NEW_PATH_ACK_TX_RECORDED'
                    elif kind == 'ack' and row.get('message') == 'data_ack':
                        label = 'MAIN_ACK_RX' if scenario == 'AUX_BREAK' else 'NEW_PATH_ACK_RX'
                    else:
                        continue
                    key = (fault['fault_id'], label)
                    if key not in matching_first:
                        matching_first.add(key)
                        emit(role, label, row, fault_id=fault['fault_id'])
            if kind == 'stop':
                emit(role, 'RUN_END', row, reason=row['reason'])
            if kind in ('interface_disappeared', 'socket_rebound', 'exception', 'preflight_failed', 'local_stall'):
                emit(role, kind.upper(), row, details={k: v for k, v in row.items() if k not in ('kind', 't')})
        if not any(row['kind'] == 'stop' for row in rows):
            emit(role, 'RUN_END', status='NOT_OBSERVED', reason='Missing endpoint stop record')
        if not any(row['kind'] == 'switch' for row in rows):
            emit(role, 'SWITCH_EVENT', status='NOT_APPLICABLE' if scenario == 'AUX_BREAK' else 'NOT_OBSERVED')
    # Restore association follows an A-originated new probe sequence, never a
    # cross-board comparison between A's and B's monotonic timestamps.
    for restore in restores:
        requests = [r for r in logs['client'] if r['kind'] == 'tx' and r.get('message') == 'heartbeat'
                    and r['path'] == restore['path'] and r['t'] >= restore['t']]
        request = min(requests, key=lambda r: r['t']) if requests else None
        emit('client', 'RESTORED_PATH_FIRST_HB_TX_RECORDED', request,
             status='OBSERVED' if request else 'NOT_OBSERVED', fault_id=restore['fault_id'])
        request_by_seq = {r['seq']: r for r in requests}
        confirmed = [r for r in logs['client'] if r['kind'] == 'ack'
                     and r.get('message') == 'heartbeat_ack' and r.get('path') == restore['path']
                     and r.get('seq') in request_by_seq]
        first_confirmation = min(confirmed, key=lambda r: r['t']) if confirmed else None
        confirmed_request = request_by_seq[first_confirmation['seq']] if first_confirmation else None
        emit('client', 'RESTORED_PATH_FIRST_CONFIRMED_HB_TX_RECORDED', confirmed_request,
             status='OBSERVED' if confirmed_request else 'NOT_OBSERVED', fault_id=restore['fault_id'])
        for role, kind, message, label in (
                ('peer', 'rx', 'heartbeat', 'RESTORED_PATH_FIRST_HB_RX'),
                ('peer', 'tx', 'heartbeat_ack', 'RESTORED_PATH_FIRST_ACK_TX_RECORDED'),
                ('client', 'ack', 'heartbeat_ack', 'RESTORED_PATH_FIRST_ACK_RX')):
            found = next((r for r in logs[role] if confirmed_request and r['kind'] == kind
                          and r.get('message') == message and r.get('path') == confirmed_request['path']
                          and r.get('seq') == confirmed_request['seq']), None)
            emit(role, label, found, status='OBSERVED' if found else 'NOT_OBSERVED',
                 fault_id=restore['fault_id'], request_origin='client')
    with (output / 'event_table.jsonl').open('x', encoding='utf-8') as stream:
        for number, event in enumerate(events, 1):
            stream.write(json.dumps(dict(event_id=number, **event), ensure_ascii=False) + '\n')
    keys = ['event_id', 'node_id', 'board_role', 'label', 'event_time_s', 'clock_domain',
            'status', 'path_id', 'seq', 'source_line', 'details_json']
    with (output / 'event_table.csv').open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=keys)
        writer.writeheader()
        for number, event in enumerate(events, 1):
            base = {key: event.get(key) for key in keys if key != 'details_json'}
            base['event_id'] = number
            base['details_json'] = json.dumps({k: v for k, v in event.items() if k not in keys}, ensure_ascii=False)
            writer.writerow(base)
    print(json.dumps(dict(event_records=len(events), performance_verdict=None,
                          cross_board_time_subtraction=False), ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True, help='Folder containing client/ and peer/events.jsonl')
    parser.add_argument('--output', type=Path, required=True, help='New output folder; existing evidence is never overwritten')
    args = parser.parse_args()
    extract(args.input, args.output)
