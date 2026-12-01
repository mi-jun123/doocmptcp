"""Export direct-radio one-second intervals alongside the archived TC03 B and C."""

import argparse
import csv
from hashlib import file_digest
import json
from pathlib import Path
from statistics import median


SECOND = 1_000_000_000
FIELDS = ('direct_run_id', 'tc03_run_id', 'second', 'elapsed_start_s', 'elapsed_end_s',
          'direct_unique_frames', 'direct_unique_payload_bytes', 'direct_goodput_mbps',
          'direct_radio_tcp_observed_payload_bytes', 'direct_radio_tcp_observed_mbps', 'direct_tcp_capture_complete',
          'tc03_b_goodput_mbps', 'tc03_b_radio_tcp_payload_bytes', 'tc03_b_radio_tcp_mbps',
          'tc03_c_radio_tcp_payload_bytes', 'tc03_c_radio_tcp_mbps')


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def check_hash(root, path, manifest):
    expected = manifest[path.relative_to(root).as_posix()]
    with path.open('rb') as stream:
        assert file_digest(stream, 'sha256').hexdigest() == expected['sha256'], path
    assert path.stat().st_size == expected['bytes']


def records(path):
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            yield json.loads(line)


def frame_bins(receipt, frames_path):
    win = receipt['window']
    start, end = win['window_start_ns'], win['window_end_ns']
    assert end - start == 60 * SECOND and receipt['complete_window'] and win['bytes_conserved']
    result_bytes, result_frames = [0] * 60, [0] * 60
    seen = -1
    for row in records(frames_path):
        if row['kind'] != 'FRAME':
            continue
        assert row['session_id'] == receipt['session_id']
        seq, size = row['sequence'], row['payload_bytes']
        if row['phase'] == 'duplicate':
            assert seq <= seen
            continue
        assert seq == seen + 1 and row['offset'] == seq * size
        seen = seq
        arrival = row['delivery_ns']
        if start <= arrival < end:
            i = (arrival - start) // SECOND
            result_bytes[i] += size
            result_frames[i] += 1
    assert sum(result_bytes) == win['unique_bytes'] and sum(result_frames) == win['unique_frames']
    assert [sum(result_bytes[i:i+6]) for i in range(0, 60, 6)] == [r['unique_bytes'] for r in win['subwindows']]
    return result_bytes, result_frames


def single_path_tcp_bins(receipt, tcp_path, interface, direct=False):
    start, end = (receipt['window'][key] for key in ('window_start_ns', 'window_end_ns'))
    assert end - start == 60 * SECOND and receipt['complete_window']
    result_tcp = [0] * 60
    evidence = receipt['diagnostic_final']['packet_evidence']
    assert not evidence['capture_error'] and (direct or evidence['capture_drops'] == 0)
    assert evidence['capable_confirmed'] and evidence['token'] is not None
    key = tuple(evidence['primary_key'])
    assert len(evidence['flows']) == 1 and tuple(evidence['flows'][0]['key']) == key
    if direct:
        assert key[0] == '192.168.2.206' and key[2:] == ('192.168.2.201', 35953)
    epoch_bytes = 0
    for row in records(tcp_path):
        if row['kind'] != 'TCP_HEADER' or row['direction'] != 'in':
            continue
        packet = row['packet']
        item = (packet['source'], packet['sport'], packet['destination'], packet['dport'])
        if item == key:
            assert row['interface'] == interface
            size, arrival = packet['payload_bytes'], row['monotonic_ns']
            epoch_bytes += size
            if start <= arrival < end:
                result_tcp[(arrival - start) // SECOND] += size
    assert epoch_bytes >= evidence['flows'][0]['incoming_payload_bytes'] >= sum(result_tcp)
    return result_tcp


def csv_records(path):
    with path.open(newline='', encoding='utf-8-sig') as stream:
        return list(csv.DictReader(stream))


def radio_reference(path):
    rows = csv_records(path)
    assert len(rows) == 180 and len({row['run_id'] for row in rows}) == 1
    result = {}
    for mode in ('B', 'C'):
        group = [row for row in rows if row['mode'] == mode]
        assert [int(row['second']) for row in group] == list(range(1, 61))
        result[mode] = [int(row['tcp_radio_payload_bytes']) for row in group]
    return rows[0]['run_id'], result


def stats(values):
    rates = [n * 8 / 1e6 for n in values]
    return dict(mean_mbps=sum(values) * 8 / (60 * 1e6), min_mbps=min(rates),
                median_mbps=median(rates), max_mbps=max(rates), bytes=sum(values))


def rate(bytes_in_second):
    return f'{bytes_in_second * 8 / 1e6:.6f}'


def export(run, baseline):
    main = load(run / 'summary.json')
    assert main['status'] == 'COMPLETE'
    manifest = load(run / 'evidence_manifest.json')
    sender_path = run / 'client/sender/sender_result.json'
    check_hash(run, sender_path, manifest)
    sender = load(sender_path)
    peer = run / 'peer/receiver' / sender['session_id']
    receipt_path = peer / 'result.json'
    frames_path = peer / 'frames.jsonl'
    capture_path = run / 'peer/receiver/capture/mptcp_packets.jsonl'
    for p in (receipt_path, frames_path, capture_path):
        check_hash(run, p, manifest)
    receipt = load(receipt_path)
    source_bytes, frame_counts = frame_bins(receipt, frames_path)
    radio_tcp = single_path_tcp_bins(receipt, capture_path, 'eth1', direct=True)
    drops = receipt['diagnostic_final']['packet_evidence']['capture_drops']
    baseline_run, reference = radio_reference(baseline)
    direct_source = load(run / 'client/sender/source.json')
    check = load(baseline.parent / 'c_mode_second_shares.json')
    assert reference['C'] == [row['tcp_payload_bytes']['radio'] for row in check['seconds']]
    source_dir = baseline.parent.parent / baseline_run
    primary_collection = load(baseline.parent / 'verification.json')['collection']
    original = source_dir / primary_collection
    same_fields = ('payload_bytes', 'profile', 'transport', 'io', 'warmup_s', 'window_s', 'n', 'congestion_control', 'max_mbps')
    configs = [load(p) for p in (run / 'config.json', source_dir / 'config.json')]
    assert all(configs[0][key] == configs[1][key] for key in same_fields)
    assert direct_source['sha256'] == load(original / 'sender206/C/source.json')['sha256']
    receipt_b = load(original / 'sender206/B/receiver_result.json')
    epoch_b = f"epoch_{receipt_b['capture_epoch']['index']:03d}"
    capture_b = original / 'receiver_cloud/captures' / epoch_b / 'mptcp_packets.jsonl'
    frames_b = original / 'receiver_cloud' / receipt_b['session_id'] / 'frames.jsonl'
    original_manifest = load(original / 'evidence_manifest.json')
    for p in (capture_b, frames_b):
        check_hash(original, p, original_manifest)
    assert reference['B'] == single_path_tcp_bins(receipt_b, capture_b, 'eth0')
    goodput_b, _ = frame_bins(receipt_b, frames_b)

    csv_path = run / 'radio_direct_vs_tc03_bc_per_second.csv'
    with csv_path.open('x', newline='', encoding='utf-8-sig') as stream:
        writer = csv.writer(stream)
        writer.writerow(FIELDS)
        for i in range(60):
            writer.writerow((receipt['run_id'], baseline_run, i + 1, i, i + 1, frame_counts[i], source_bytes[i],
                             rate(source_bytes[i]), radio_tcp[i], rate(radio_tcp[i]), int(drops == 0),
                             rate(goodput_b[i]), reference['B'][i],
                             rate(reference['B'][i]), reference['C'][i], rate(reference['C'][i])))
    result = dict(run_id=receipt['run_id'], tc03_run_id=baseline_run, window_s=60, source_sha256=direct_source['sha256'],
                  direct_goodput=stats(source_bytes), direct_radio_tcp_observed=stats(radio_tcp),
                  direct_tcp_capture_complete=drops == 0, direct_capture_drops=drops, tc03_b_goodput=stats(goodput_b),
                  tc03_b_radio_tcp=stats(reference['B']), tc03_c_radio_tcp=stats(reference['C']))
    with (run / 'radio_comparison.json').open('x', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2)
        stream.write('\n')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('baseline_csv', type=Path)
    args = parser.parse_args()
    export(args.run, args.baseline_csv)
