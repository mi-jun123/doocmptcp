"""New display revision only; existing raw data, summary and images are preserved."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from analyze_joint import direction,plots,read


def main(folder,output_name='visuals_v2'):
    if not output_name.replace('_','').isalnum():raise ValueError('Invalid output directory name')
    target=folder/output_name;target.mkdir(exist_ok=False)
    result=json.loads((folder/'summary.json').read_text(encoding='utf-8'))
    logs={r:read(folder/'raw'/r/'radio_events.jsonl') for r in ('client','peer')}
    stats={r:read(folder/'raw'/r/'radio_stats.jsonl') for r in logs}
    series={label:direction(logs[r],logs[o])[2] for r,o,label in [('client','peer','206_to_201'),('peer','client','201_to_206')]}
    with (folder/'cellular_samples.csv').open(encoding='utf-8-sig') as f:
        cell=[]
        for row in csv.DictReader(f):
            for key in ('elapsed_s','vps_rtt_ms','public223_rtt_ms','wg_rtt_ms'):
                row[key]=float(row[key]) if row[key] else None
            cell.append(row)
    errors={}
    for role,rows in stats.items():
        before=json.loads((folder/(role+'_before.json')).read_text(encoding='utf-8'))['interface_counters']['wwan0']
        errors[role]=[dict(elapsed_s=r['elapsed_s'],rx_errors=(r['interface_counters']['wwan0']['rx_errors']-before['rx_errors']) if r['interface_counters']['wwan0']['rx_errors'] is not None else None) for r in rows]
    plots(target,result,series,cell,stats,errors,result['cellular']['rf_rows'],[])
    for name in ('analyze_joint.py','regenerate_visuals.py'):(target/name).write_bytes(Path(__file__).with_name(name).read_bytes())
    (target/'README.md').write_text('Display revision only: font-safe title, per-bin maximum RTT, zero-based loss axes, RF scales and secondary axis. Raw observations and numerical summary unchanged.\n',encoding='utf-8')
    records={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in target.iterdir() if p.is_file()}
    (target/'evidence_manifest.json').write_text(json.dumps(records,indent=2)+'\n',encoding='utf-8')
    print(str(target))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('folder',type=Path);p.add_argument('--output-name',default='visuals_v2');a=p.parse_args();main(a.folder,a.output_name)
