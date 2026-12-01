"""Observe confirmation loss without injecting a fault or changing path selection."""
import csv
import json


class NaturalEvents:
    def __init__(self, record):
        self.record = record
        self.pending = [{}, {}]
        self.confirmed = [None, None]
        self.number = 0
        self.event_id = None
        self.first_source_seq = 0

    def sent(self, path, seq, sent_ns):
        pending = self.pending[path]
        pending[seq] = sent_ns
        cutoff = sent_ns - 2_000_000_000
        while pending and next(iter(pending.values())) < cutoff:
            del pending[next(iter(pending))]

    def ack(self, path, seq, recv_ns):
        sent_ns = self.pending[path].pop(seq, None)
        if sent_ns is None:
            return False
        previous = self.confirmed[path]
        if previous is None or seq > previous['seq']:
            self.confirmed[path] = dict(seq=seq, tx_ns=sent_ns, ack_ns=recv_ns)
        return True

    def update(self, now_ns, active, alive, ready, stale, frontier, data_frontier, timeout_ms):
        if alive[active] and not stale:
            if self.event_id:
                self.record('natural_source_resumed', t_ns=now_ns, event_id=self.event_id, path=active)
                self.event_id = None
            return
        if self.event_id:
            return
        self.number += 1
        self.event_id = f'N{self.number:03d}'
        confirmed = self.confirmed[active]
        if confirmed and confirmed['seq'] < self.first_source_seq:
            confirmed = None
        after_seq = confirmed['seq'] + 1 if confirmed else self.first_source_seq
        first_missing = next(((seq, sent) for seq, sent in self.pending[active].items() if seq >= after_seq), None)
        self.record('natural_detect', t_ns=now_ns, event_id=self.event_id, source_path=active, target_path=1-active,
                    first_source_seq=self.first_source_seq, target_ready=ready[1-active], alive=alive,
                    reason='business_confirmation_expired' if stale and alive[active] else 'confirmation_expired',
                    timeout_ms=timeout_ms, last_health_confirmed_tx_ns=round(frontier*1e9) if frontier is not None else None,
                    last_data_confirmed_tx_ns=round(data_frontier*1e9) if data_frontier is not None else None,
                    last_confirmed_probe=confirmed,
                    first_unconfirmed_probe=dict(seq=first_missing[0], tx_ns=first_missing[1]) if first_missing else None)

    def switched(self, next_probe_seq):
        event_id = self.event_id
        self.event_id = None
        self.first_source_seq = next_probe_seq
        return event_id


EVENT_FIELDS = ('事件编号', '方向', '结果', '判定时备路就绪', '触发原因', '失联判定_ns', '切换决策_ns', '目标首包_ns',
                '判定到决策_ms', '判定到首包下界_ms', '判定到首包上界_ms', '接收端跨路收包间隔_ms', '连续五包', '双端抓包匹配',
                '首个未确认探测序号', '201是否观测该探测', '首包跨板计时状态')
NODE_FIELDS = ('事件编号', '节点', '设备', '原始时间戳_ns', '原始日志', '原始行号', '字段')


def analyse_observation(out, meta, sender, peer, source_capture, peer_capture, causal_bounds, five_packets):
    sender_start = next((row for row in sender if row['kind'] == 'start'), {})
    peer_start = next((row for row in peer if row['kind'] == 'start'), {})
    sync = [row for row in sender if row['kind'] == 'sync_sample']
    probes = [row for row in peer if row['kind'] == 'deliver' and row.get('message') == 'probe' and row.get('unique')]
    clocks_ok = bool(sender_start and peer_start and len({row['boot_id'] for row in sender}) == len({row['boot_id'] for row in peer}) == 1)
    sent_probes = {(row['path'], row['seq']): row for row in sender if row['kind'] == 'tx' and row.get('message') == 'probe'}
    probe_acks = {(row['path'], row['ack_seq']): row for row in sender
                  if row['kind'] == 'ack' and row.get('ack_kind') == 'probe' and row.get('matched')}
    peer_probes = {(row['path'], row['seq']): row for row in probes}
    def capture_keys(records, start, direction):
        channels = start.get('config', {}).get('channels', [])
        return {(row.get('event_id'), row['path'], row.get('seq')) for row in records
                if row['kind'] == 'probe' and row.get('session') == meta['session'] and row.get('direction') == direction
                and row.get('path') in (0, 1) and len(channels) > row['path']
                and row.get('interface') == channels[row['path']].get('interface')}

    sent_keys = capture_keys(source_capture, sender_start, 'out')
    received_keys = capture_keys(peer_capture, peer_start, 'in')
    matched_keys = sent_keys & received_keys
    events, event_rows, node_rows = [], [], []

    def add_node(event_id, name, row, field='t_ns', value=None):
        if row is None:
            return
        timestamp = row.get(field) if value is None else value
        if timestamp is not None:
            role = 'client' if row['node'] == meta.get('sender_device','206') else 'peer'
            node_rows.append((event_id, name, row['node'], f'ns:{timestamp}', f'raw/{role}/events.jsonl', row['source_line'], field))

    for detect in (row for row in sender if row['kind'] == 'natural_detect'):
        event_id, source, target = (detect[key] for key in ('event_id', 'source_path', 'target_path'))
        decision = next((row for row in sender if row['kind'] == 'switch' and row.get('event_id') == event_id), None)
        resumed = next((row for row in sender if row['kind'] == 'natural_source_resumed' and row.get('event_id') == event_id), None)
        chain, stable = five_packets([row for row in probes if row.get('event_id') == event_id and row['path'] == target])
        first = chain[0] if chain else None
        last_source = None
        bounds = None
        first_tx = first_ack = None
        if first and clocks_ok:
            last_source = max((row for row in probes if row['path'] == source
                               and detect['first_source_seq'] <= row['seq'] < first['seq'] and row['t_ns'] <= first['t_ns']),
                              key=lambda row: row['t_ns'], default=None)
            resolution = sender_start['resolution_ns']
            sync_bounds = causal_bounds(first['t_ns'], sync, first['boot_id'], peer_start['resolution_ns'], resolution)
            first_tx = sent_probes.get((target, first['seq']))
            first_ack = probe_acks.get((target, first['seq']))
            lower_witnesses = [detect['t_ns']-resolution]
            upper_witnesses = []
            if first_tx:
                lower_witnesses.append(first_tx['send_call_before_ns']-resolution)
            if first_ack:
                upper_witnesses.append(first_ack['t_ns']+resolution)
            if sync_bounds:
                lower_witnesses.append(sync_bounds['lower_ns'])
                upper_witnesses.append(sync_bounds['upper_ns'])
            if upper_witnesses and max(lower_witnesses) <= min(upper_witnesses):
                bounds = dict(lower_ns=max(lower_witnesses), upper_ns=min(upper_witnesses),
                              sync_bounds=sync_bounds, probe_tx_line=first_tx['source_line'] if first_tx else None,
                              probe_ack_line=first_ack['source_line'] if first_ack else None)
        capture_ok = bool(chain and all((event_id, target, row['seq']) in matched_keys for row in chain))
        if decision:
            outcome = '连续五包确认' if stable else '目标首包已收，五包未确认' if first else '已切换，未收到目标首包'
        else:
            outcome = '源路自行恢复' if resumed else '观察结束时未切换'
        gap = (first['t_ns'] - last_source['t_ns']) / 1e6 if last_source else None
        decision_delay = (decision['t_ns'] - detect['t_ns']) / 1e6 if decision else None
        lower = (bounds['lower_ns'] - detect['t_ns'] - sender_start['resolution_ns']) / 1e6 if bounds else None
        upper = (bounds['upper_ns'] - detect['t_ns'] + sender_start['resolution_ns']) / 1e6 if bounds else None
        confirmed = detect.get('last_confirmed_probe')
        unconfirmed = detect.get('first_unconfirmed_probe')
        unconfirmed_rx = peer_probes.get((source, unconfirmed['seq'])) if unconfirmed else None
        events.append(dict(event_id=event_id, detect=detect, switch=decision, source_resumed=resumed, first_target=first,
                           target_first_five=chain, last_source=last_source, mapped_first_target=bounds, outcome=outcome,
                           gap_ms=gap, detection_to_switch_ms=decision_delay, detection_to_target_lower_ms=lower,
                           detection_to_target_upper_ms=upper, capture_match=capture_ok, unconfirmed_probe_at_peer=unconfirmed_rx))
        event_rows.append((event_id, '5G→电台' if source == 0 else '电台→5G', outcome, detect['target_ready'], detect['reason'],
                           f"ns:{detect['t_ns']}", f"ns:{decision['t_ns']}" if decision else None,
                           f"ns:{first['t_ns']}" if first else None, decision_delay, lower, upper, gap, stable, capture_ok,
                           unconfirmed['seq'] if unconfirmed else None,
                           ('已观测' if unconfirmed_rx else '未观测') if unconfirmed else None,
                           '有区间' if bounds else '计时证据不足' if first else '未收到目标首包'))
        if confirmed:
            add_node(event_id, '最后已确认探测发送', detect, 'last_confirmed_probe.tx_ns', confirmed['tx_ns'])
            add_node(event_id, '最后已确认探测ACK接收', detect, 'last_confirmed_probe.ack_ns', confirmed['ack_ns'])
        if unconfirmed:
            add_node(event_id, '判定时最早未确认探测发送', detect, 'first_unconfirmed_probe.tx_ns', unconfirmed['tx_ns'])
        add_node(event_id, '该未确认探测在201接收', unconfirmed_rx)
        add_node(event_id, '失联判定', detect)
        add_node(event_id, '切换决策', decision)
        add_node(event_id, '源路自行恢复', resumed)
        add_node(event_id, '源路末次探测接收', last_source)
        add_node(event_id, '目标首包', first)
        add_node(event_id, '目标首包发送调用前', first_tx, 'send_call_before_ns')
        add_node(event_id, '目标首包ACK接收', first_ack)
        add_node(event_id, '目标第五包确认', chain[-1] if stable else None)

    stop = next((row for row in reversed(sender) if row['kind'] == 'stop'), {})
    started = any(row['kind'] == 'observation_begin' for row in sender)
    summary = dict(event_mode='natural', natural_events=len(events), switches=sum(bool(row['switch']) for row in events),
                   observation_started=started, observation_status='OBSERVED' if events else 'NOT_OBSERVED' if started else 'NOT_STARTED',
                   stop_reason=stop.get('reason'), clock_paths=['radio', '5g'])
    for name, value in (('summary.json', summary), ('natural_events.json', events)):
        with (out/name).open('x', encoding='utf-8') as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
    for name, fields, rows in (('natural_events.csv', EVENT_FIELDS, event_rows), ('natural_nodes.csv', NODE_FIELDS, node_rows)):
        with (out/name).open('x', encoding='utf-8-sig', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(fields)
            writer.writerows(rows)
    return summary
