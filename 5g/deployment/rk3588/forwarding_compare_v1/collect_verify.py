"""Collect cloud originals after the controlled forwarding comparison and replay frames."""

import argparse
import hashlib
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
import tarfile
from tempfile import NamedTemporaryFile


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.with_name('tc03_cloud_v1')))
from common import digest, identifier, read_json
from manage import CLOUD, CLOUD_PORT, SCP, cloud


def replay(path, window):
    counts = [0] * 10
    last = -1
    frames = 0
    start, end = window['start_ns'], window['end_ns']
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            row = json.loads(line)
            if row['kind'] != 'FRAME':
                continue
            assert row['sequence'] == last + 1 and row['offset'] == row['sequence'] * row['payload_bytes']
            last += 1
            stamp = row['delivery_ns']
            if start <= stamp < end:
                assert row['phase'] == 'window'
                counts[(stamp - start) * len(counts) // (end - start)] += row['payload_bytes']
                frames += 1
            else:
                assert row['phase'] != 'window'
    assert sum(counts) == window['unique_bytes'] and frames == window['unique_frames']
    assert counts == [row['unique_bytes'] for row in window['subwindows']]
    return counts


def update_index(path, value):
    stream = NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False)
    staged = Path(stream.name)
    try:
        with stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def collect(folder):
    summary = read_json(folder / 'summary.json')
    run_id = identifier(summary['run_id'])
    names = list(summary['completed_mbps'])
    recovery = read_json(folder / 'recovery.json')
    assert names and all(recovery['cloud_' + name].get('alive') is False for name in names)
    remote_root = '/home/ubuntu/5g-ddqn-lab/runs/' + run_id
    remote_archive = remote_root + '/evidence.tar.gz'
    pack = f'ROOT={remote_root!r}\nARCHIVE={remote_archive!r}\nNAMES={names!r}\n' + '''
import hashlib,json,tarfile
from pathlib import Path
archive=Path(ARCHIVE)
if not archive.exists():
    with tarfile.open(archive,'x:gz',compresslevel=1) as bundle:
        for name in NAMES:
            root=Path(ROOT)/name
            for part in ('receive','control'):
                bundle.add(root/part,arcname=name+'/'+part)
h=hashlib.sha256()
with archive.open('rb') as f:
    for block in iter(lambda:f.read(1048576),b''):h.update(block)
print(json.dumps(dict(bytes=archive.stat().st_size,sha256=h.hexdigest())))
'''
    shell = ('import subprocess,sys\np=subprocess.run(["sudo","-n","python3","-c",' + repr(pack)
             + '],capture_output=True,text=True);print(p.stdout,end="");print(p.stderr,end="",file=sys.stderr);raise SystemExit(p.returncode)')
    remote_meta = json.loads(cloud(shell, timeout=45))
    archive = folder / 'cloud_evidence.tar.gz'
    command = [str(SCP), '-P', str(CLOUD_PORT), '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
               '-o', 'ProxyJump=none', '-o', 'ProxyCommand=none', '-o', 'ControlPath=none', CLOUD + ':' + remote_archive,
               str(archive)]
    subprocess.run(command, check=True, capture_output=True, text=True, timeout=90)
    validate(folder, remote_meta)


def radio_subflow(window_log):
    samples = [json.loads(line) for line in window_log.read_text(encoding='utf-8').splitlines()]
    start = next(i for i, row in enumerate(samples) if row.get('label') == 'radio_WINDOW_START')
    end = next(i for i, row in enumerate(samples) if row.get('label') == 'radio_WINDOW_END')
    sockets = [row['sockets']['radio'] for row in samples[start:end + 1]]
    assert len(sockets) >= 2
    source = '192.168.2.206'
    radio = []
    by_address = {}
    for sock in sockets:
        active = []
        for flow in sock['diagnostic']['subflows']:
            address = flow['local']['address']
            if address == source:
                active.append(flow)
            else:
                assert flow['tcp']['bytes_sent'] == 0
                by_address[address] = 0
        assert len(active) == 1
        radio.append(active[0])
    assert all(flow['key'] == radio[0]['key'] for flow in radio)
    by_address[source] = radio[-1]['tcp']['bytes_sent'] - radio[0]['tcp']['bytes_sent']
    assert by_address[source] > 0
    return dict(subflow_window_tx_bytes=by_address,
                radio_rtt_median_ms=median(flow['tcp']['rtt_us'] for flow in radio) / 1000,
                window_start_sndbuf_bytes=sockets[0]['sndbuf'],
                window_end_sndbuf_bytes=sockets[-1]['sndbuf'])


def validate(folder, remote_meta):
    summary = read_json(folder / 'summary.json')
    names = list(summary['completed_mbps'])
    assert names
    archive = folder / 'cloud_evidence.tar.gz'
    assert digest(archive) == remote_meta['sha256'] and archive.stat().st_size == remote_meta['bytes']
    cloud_folder = folder / 'cloud_evidence'
    cloud_folder.mkdir(exist_ok=True)
    with tarfile.open(archive, 'r:gz') as bundle:
        for member in bundle:
            destination = cloud_folder / member.name
            assert destination.resolve().is_relative_to(cloud_folder.resolve())
            assert member.isfile() or member.isdir()
            if member.isfile() and destination.exists():
                with bundle.extractfile(member) as source:
                    archived = hashlib.sha256()
                    for block in iter(lambda: source.read(1024 * 1024), b''):
                        archived.update(block)
                assert archived.hexdigest() == digest(destination)
            elif not destination.exists():
                bundle.extract(member, cloud_folder, filter='data')

    verified = {}
    for name in names:
        receiver = cloud_folder / name / 'receive'
        record = read_json(receiver / 'result.json')
        assert record == read_json(folder / name / 'receiver_receipt.json')
        assert record['status'] == 'COMPLETE'
        config = read_json(folder / (name + '.json'))
        flow = config['flows'][0]
        expected_cc = config['congestion_control']
        data = record['flows'][flow]
        window = data['window']
        assert window['window_s'] == 20 and data['received_eof']
        assert window['average_mbps'] == summary['completed_mbps'][name]
        units = replay(receiver / flow / 'frames.jsonl', window)
        origin = folder / name / 'send' / flow
        connected = read_json(origin / 'connected.json')
        assert connected['source_sha256'] == read_json(receiver / flow / 'session.json')['hello']['source_sha256']
        tcp = connected['tcp']
        subflow = {}
        assert tcp['protocol'] == (262 if config['transport'] == 'mptcp' else 6)
        assert tcp['cc'] == expected_cc
        if flow == '5g':
            assert connected['interface'] == 'wwan0'
        else:
            assert connected['interface'] == 'eth1' and tcp['local'][0] == '192.168.2.206'
            release = read_json(folder / name / 'radio_release.json')
            assert release['monotonic_ns'] < window['start_ns']
            if tcp['protocol'] == 262:
                info = tcp['diagnostic']['mptcp']
                assert not info['fallback'] and info['remote_key_received']
                subflow = radio_subflow(origin.parent / 'samples.jsonl')
        start = read_json(folder / name / '201_before.json')
        end = read_json(folder / name / '201_after.json')
        verified[name] = dict(mbps=window['average_mbps'], window_s=window['window_s'],
                              unique_bytes=sum(units), unique_frames=window['unique_frames'], protocol=tcp['protocol'],
                              congestion_control=tcp['cc'], connected_sndbuf_bytes=tcp['sndbuf'],
                              cloud_peer=read_json(receiver / flow / 'session.json')['peer'][0],
                              gateway_poll_interval_s=(end['monotonic_ns'] - start['monotonic_ns'])/1e9,
                              gateway_eth1_rx_bytes=end['eth1']['rx_bytes'] - start['eth1']['rx_bytes'],
                              gateway_wwan0_tx_bytes=end['wwan0']['tx_bytes'] - start['wwan0']['tx_bytes'],
                              **subflow)
    update_index(folder / 'verification.json', dict(verified=verified, cloud_archive=remote_meta))
    summary.update(archive_complete=summary['error'] is None, measurement_validated=True)
    update_index(folder / 'summary.json', summary)
    update_index(folder / 'evidence_manifest.json', {file.relative_to(folder).as_posix(): {'bytes': file.stat().st_size,
                'sha256': digest(file)} for file in sorted(folder.rglob('*'))
                if file.is_file() and file != folder / 'evidence_manifest.json'})
    print(json.dumps(verified, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--verify-local', action='store_true')
    args = parser.parse_args()
    if args.verify_local:
        validate(args.folder, read_json(args.folder / 'verification.json')['cloud_archive'])
    else:
        collect(args.folder)
