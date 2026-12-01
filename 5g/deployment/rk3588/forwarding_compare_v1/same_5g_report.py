"""Replay the receiver's 60 exact seconds and the TCP/ACK capture for each case."""
import argparse
from bisect import bisect_left
from collections import Counter
import csv
import json
from pathlib import Path
from statistics import median


CASES = ('local_tcp', 'forward_tcp', 'original_b_guard')
COUNTS = ('frames', 'payload_bytes', 'cloud_forward_tcp_bytes', 'cloud_forward_ack_flag_packets',
          'cloud_reverse_ack_packets', 'cloud_reverse_pure_ack_packets', 'cloud_reverse_advancing_ack_packets',
          'cloud_reverse_ack_advanced_tcp_bytes', 'cloud_reverse_mptcp_data_ack_packets',
          'cloud_reverse_mptcp_data_ack_advanced_bytes')
SECOND = 1_000_000_000
MASK = 0xffffffff


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def lines(path):
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            yield json.loads(line)


def distribution(values):
    values = sorted(values)
    if not values:
        return None
    return {'samples': len(values), 'median_ms': median(values),
            'p95_ms': values[(len(values) - 1) * 95 // 100]}


def frame_bins(path, window, start, end):
    bins = [dict.fromkeys(COUNTS, 0) for _ in range(60)]
    last = -1
    for row in lines(path):
        if row['kind'] != 'FRAME':
            continue
        sequence = row['sequence']
        if row['phase'] == 'duplicate':
            assert sequence <= last
            continue
        size = row['payload_bytes']
        assert sequence == last + 1 and row['offset'] == sequence * size
        last = sequence
        t = row['delivery_ns']
        if start <= t < end:
            item = bins[(t - start) // SECOND]
            item['frames'] += 1
            item['payload_bytes'] += size
    assert sum(row['frames'] for row in bins) == window['unique_frames']
    assert sum(row['payload_bytes'] for row in bins) == window['unique_bytes']
    assert [sum(row['payload_bytes'] for row in bins[i:i + 6]) for i in range(0, 60, 6)] == [
        item['unique_bytes'] for item in window['subwindows']]
    return bins


def cloud_packets(path, session, bins, start, end):
    address, port = session['peer']
    last_ack = last_time = last_data_ack = None
    gaps = []
    for row in lines(path):
        p = row['packet']
        reverse = row['direction'] == 'out' and [p['destination'], p['dport']] == [address, port]
        forward = row['direction'] == 'in' and [p['source'], p['sport']] == [address, port]
        if not (reverse or forward):
            continue
        t = row['monotonic_ns']
        if t >= end:
            continue
        item = bins[(t - start) // SECOND] if t >= start else None
        if forward and item is not None:
            item['cloud_forward_tcp_bytes'] += p['payload_bytes']
            item['cloud_forward_ack_flag_packets'] += bool(p['flags'] & 16)
        if not reverse or not p['flags'] & 16:
            continue
        for option in p['options']:
            if option['subtype'] != 2:
                continue
            dss = bytes.fromhex(option['raw_hex'])
            if not dss[3] & 1:
                continue
            width = 8 if dss[3] & 2 else 4
            if len(dss) < 4 + width:
                continue
            data_ack = int.from_bytes(dss[4:4 + width], 'big') & MASK
            advance = (data_ack - last_data_ack) & MASK if last_data_ack is not None else 0
            if item is not None:
                item['cloud_reverse_mptcp_data_ack_packets'] += 1
                if 0 < advance < 0x80000000:
                    item['cloud_reverse_mptcp_data_ack_advanced_bytes'] += advance
            if last_data_ack is None or 0 < advance < 0x80000000:
                last_data_ack = data_ack
        delta = (p['ack'] - last_ack) & MASK if last_ack is not None else 0
        advancing = 0 < delta < 0x80000000
        if item is not None:
            item['cloud_reverse_ack_packets'] += 1
            item['cloud_reverse_pure_ack_packets'] += p['payload_bytes'] == 0
            if advancing:
                item['cloud_reverse_advancing_ack_packets'] += 1
                item['cloud_reverse_ack_advanced_tcp_bytes'] += delta
                if last_time is not None and last_time >= start:
                    gaps.append((t - last_time) / 1e6)
        if last_ack is None or advancing:
            last_ack, last_time = p['ack'], t
    return distribution(gaps)


def gateway_packets(path, source, original_port, cellular_source, forwarded):
    server_port = 35943
    data_eth = {}
    data_cell = {}
    ack_eth = {}
    ack_cell = {}
    cell_syn = {}
    source_seq = None
    ack_progress = {}
    data_total, ack_total = Counter(), Counter()
    for row in lines(path):
        p = row['packet']
        interface = row['interface'], row['direction']
        t = row['monotonic_ns']
        if p['dport'] == server_port and p['flags'] & 2 and not p['flags'] & 16:
            if p['source'] == source and p['sport'] == original_port:
                source_seq = p['seq']
            if interface == ('wwan0', 'out') and p['source'] == cellular_source:
                cell_syn[p['seq']] = p['sport']
        wwan_port = cell_syn.get(source_seq)
        key = p['seq'], p['ack'], p['flags'], p['payload_bytes']
        if p['payload_bytes'] and p['dport'] == server_port:
            if interface == ('eth1', 'in') and p['source'] == source and p['sport'] == original_port:
                data_eth.setdefault(key, t)
                data_total['eth1_ingress_tcp_bytes'] += p['payload_bytes']
            if interface == ('wwan0', 'out') and p['sport'] == wwan_port and p['source'] == cellular_source:
                data_cell.setdefault(key, t)
                data_total['wwan0_egress_tcp_bytes'] += p['payload_bytes']
        if p['sport'] == server_port and p['flags'] & 16:
            if interface == ('eth1', 'out') and p['destination'] == source and p['dport'] == original_port:
                ack_eth.setdefault(key, t)
                ack_total['eth1_egress_ack_packets'] += 1
            if interface == ('wwan0', 'in') and p['dport'] == wwan_port and p['destination'] == cellular_source:
                ack_cell.setdefault(key, t)
                ack_total['wwan0_ingress_ack_packets'] += 1
                ack_progress.setdefault((p['ack'] - source_seq) & MASK, t)
    assert source_seq is not None and source_seq in cell_syn
    assert data_cell and ack_cell
    if forwarded:
        assert data_eth and ack_eth
    data_matched = data_eth.keys() & data_cell.keys()
    ack_matched = ack_eth.keys() & ack_cell.keys()
    bounds = sorted(ack_progress)
    rtt = []
    for row, t in data_cell.items():
        finish = ((row[0] - source_seq) + row[3]) & MASK
        index = bisect_left(bounds, finish)
        if index < len(bounds) and ack_progress[bounds[index]] >= t:
            rtt.append((ack_progress[bounds[index]] - t) / 1e6)
    return {**data_total, **ack_total, 'wwan_source_port': cell_syn[source_seq],
            'matched_forward_signatures': len(data_matched), 'matched_return_ack_signatures': len(ack_matched),
            'board_forward_interval': distribution((data_cell[key] - data_eth[key]) / 1e6 for key in data_matched),
            'board_return_interval': distribution((ack_eth[key] - ack_cell[key]) / 1e6 for key in ack_matched),
            'wwan_data_to_covering_ack_interval': distribution(rtt)}


def analyze(root):
    records = {}
    csv_rows = []
    original = read(root / 'lease_ready.json')['cellular']
    cell_source = original['source']
    for name in CASES:
        receipt_path = root / name / 'receipt.json'
        if not receipt_path.is_file():
            continue
        receipt = read(receipt_path)
        assert receipt['status'] == 'COMPLETE'
        receive = root / 'cloud' / name / 'receive'
        peer_tap = root / 'peer' / name / 'tap'
        gateway_capture = read(peer_tap / 'result.json')
        assert not gateway_capture['capture_error']
        states = list(lines(peer_tap / 'cellular.jsonl'))
        assert states and all(row.get('state') == original for row in states), name
        if name == 'original_b_guard':
            session_path = receive / receipt['session_id']
            assert read(session_path / 'result.json') == receipt
            window = receipt['window']
            start, end = window['window_start_ns'], window['window_end_ns']
            epoch = receipt['capture_epoch']['index']
            tap_file = receive / 'captures' / f'epoch_{epoch:03d}' / 'mptcp_packets.jsonl'
            cap = receipt['diagnostic_final']['packet_evidence']
            folder = root / 'client' / name / 'send' / 'B'
            sr = read(folder / 'sender_result.json')
            path = sr['path_and_counter_evidence']['path_evidence']
            assert path['verified'] and path['observed_interfaces'] == ['eth1']
            assert read(folder / 'socket_cc_connected.json')['after'] == 'rmptcp_guard'
            radio = [row for row in path['source_subflow_tcp_payload_progress']
                     if row.get('interface') == 'eth1' and (row.get('delta') or 0) > 0]
            assert len(radio) == 1
            source, port = radio[0]['local']['address'], radio[0]['local']['port']
        else:
            flow = '5g' if name == 'local_tcp' else 'radio'
            assert read(receive / 'result.json') == receipt
            session_path = receive / flow
            window = receipt['flows'][flow]['window']
            start, end = window['start_ns'], window['end_ns']
            tap = root / 'cloud' / name / 'tap'
            tap_file = tap / 'mptcp_packets.jsonl'
            cap = read(tap / 'result.json')
            role = 'peer' if name == 'local_tcp' else 'client'
            connected = read(root / role / name / 'send' / flow / 'connected.json')
            assert connected['tcp']['protocol'] == 6 and connected['tcp']['cc'] == 'rmptcp'
            source, port = connected['tcp']['local']
        assert end - start == 60 * SECOND
        assert not cap.get('capture_error')
        session = read(session_path / 'session.json')
        assert session['hello']['source_sha256'] == 'd91989c4a9af810f667df0029fa2035fda8e1a1427754c5d9d51bf8824ba6fb7'
        bins = frame_bins(session_path / 'frames.jsonl', window, start, end)
        ack_gaps = cloud_packets(tap_file, session, bins, start, end)
        assert ack_gaps and sum(row['cloud_forward_tcp_bytes'] for row in bins)
        forward = gateway_packets(peer_tap / 'mptcp_packets.jsonl', source, port, cell_source, name != 'local_tcp')
        seconds = [row['payload_bytes'] * 8 / 1e6 for row in bins]
        records[name] = dict(mbps=window['unique_bytes'] * 8 / 60e6, min_mbps=min(seconds), max_mbps=max(seconds),
                             unique_bytes=window['unique_bytes'], cloud_public_source=session['peer'][0],
                             capture_drops_201=gateway_capture['capture_drops'], capture_drops_cloud=cap['capture_drops'],
                             cloud_advancing_ack_gap=ack_gaps, cloud_packet_counts={key: sum(item[key] for item in bins)
                               for key in COUNTS if key.startswith('cloud_')}, gateway_trace=forward,
                             wwan_identity_samples=len(states))
        for i, row in enumerate(bins):
            csv_rows.append({'case': name, 'second': i+1, 'elapsed_start_s': i, 'elapsed_end_s': i+1,
                             **row, 'cloud_goodput_mbps': f'{seconds[i]:.6f}',
                             'cloud_capture_drops_entire_case': cap['capture_drops']})
    assert records
    output = root / 'per_second.csv'
    if not output.exists():
        with output.open('x', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(csv_rows[0]))
            writer.writeheader()
            writer.writerows(csv_rows)
    with output.open(encoding='utf-8-sig', newline='') as stream:
        assert list(csv.DictReader(stream)) == [{key: str(val) for key, val in row.items()} for row in csv_rows]
    report = dict(wwan=original, cases=records, csv_rows=len(csv_rows),
                  same_cloud_public_source=len({row['cloud_public_source'] for row in records.values()}) == 1,
                  cloud_packet_window='cloud monotonic, same 60-second window as application data',
                  gateway_packet_window='entire matched TCP flow, including handshake and tail')
    with (root / 'comparison.json').open('x', encoding='utf-8') as stream:
        json.dump(report, stream, indent=2)
        stream.write('\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    analyze(parser.parse_args().root)
