"""Offline ingest and backfill, also called after TC03/TC04 collection."""
import argparse
import json
from pathlib import Path
import re
import sys

if __package__ in (None,''):
    sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from csv_records.sources import ROOT,read,reference,switch_records,aggregation_records
from csv_records.store import Store
from tc03_cloud_v1.sender_devices import data_sender_folder

DEFAULT_OUTPUT=ROOT/'experiments/csv_records'

def resolve_source(path,kind='auto'):
    path=Path(path).resolve()
    if kind in ('auto','switch'):
        if (path/'raw/client/events.jsonl').is_file() and (path/'analysis/events.json').is_file() and (path/'analysis/summary.json').is_file():
            if str(read(path/'metadata.json',{}).get('environment','')).startswith('LOCAL'):raise ValueError('LOCAL integration dataset excluded from measured records')
            return 'switch',path
        completed=read(path/'collection_completed.json')
        if completed:
            dataset=(path/Path(completed['dataset'].replace('\\','/'))).resolve()
            if not dataset.is_relative_to(path):raise ValueError('Dataset escaped run directory')
            if (dataset/'analysis/events.json').is_file():return resolve_source(dataset,'switch')
    if kind in ('auto','aggregation'):
        config=data_sender_folder(path)/'config.json'
        if config.is_file():
            receipt=read(path/'collection.json',{})
            if isinstance(receipt,dict) and receipt.get('flight'):
                raise ValueError('TC03 flight attempts are consolidated in the round report')
            if read(config,{}).get('local_test'):raise ValueError('LOCAL integration dataset excluded from measured records')
            return 'aggregation',path
        candidates=[p for p in path.glob('collect_*') if (data_sender_folder(p)/'config.json').is_file()]
        if candidates:
            def score(p):
                status=read(p/'collection_recovered.json',None) or read(p/'collection.json',{})
                return (bool(status and status.get('partial') is False),bool((p/'analysis_recovered/summary.json').is_file()),p.name)
            return resolve_source(max(candidates,key=score),'aggregation')
    raise ValueError('No supported collected TC03/TC04 dataset: '+str(path))

def infer_run_id(source,kind):
    if kind=='aggregation':return read(data_sender_folder(source)/'config.json')['run_id']
    meta=read(source/'metadata.json',{})
    if meta.get('run_id'):return meta['run_id']
    for parent in (source,*source.parents):
        if parent.parent==ROOT/'experiments/new_runs/rk3588':return parent.name
    raise ValueError('Supply --run-id for this switching dataset')

def export_archive(path,kind='auto',run_id=None,output=DEFAULT_OUTPUT):
    kind,source=resolve_source(path,kind);run_id=run_id or infer_run_id(source,kind)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',run_id):raise ValueError('Invalid run id')
    actual=(read(data_sender_folder(source)/'config.json',{}) if kind=='aggregation' else read(source/'metadata.json',{})).get('run_id')
    if actual and actual!=run_id:raise ValueError('Run ID differs from archived configuration; refusing to relabel observations')
    status=read(source/'collection_recovered.json',None) or read(source/'collection.json',None)
    quality=0 if (isinstance(status,dict) and status.get('partial')) or (isinstance(status,list) and status) else 1
    if isinstance(status,dict) and any(v.get('alive') for v in status.get('live_states',{}).values()):
        raise ValueError('Tasks still alive; defer CSV ingestion until final collection')
    records=switch_records(source,run_id) if kind=='switch' else aggregation_records(source,run_id)
    result=Store(output).ingest(kind,run_id,source,records,quality)
    return dict(result,kind=kind,source=reference(source),output=str(Path(output).resolve()))

def after_collect(path,kind,run_id):
    """Failure is visible, but cannot change experiment timing or raw results."""
    result=export_archive(path,kind,run_id)
    print('CSV records: '+result['status']+' -> '+result['output'],flush=True)
    if result.get('daily_output'):print('Daily CSV folder: '+result['daily_output'],flush=True)
    if result.get('mirror_warnings'):
        print('CSV publication incomplete (file locked or access denied); original data and complete snapshot retained: '+result['generation'],flush=True)
        print('Close the affected CSV, then retry offline: powershell -NoProfile -File deployment/rk3588/csv_records/run_local.ps1 -Action organize',flush=True)
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
    ingest=sub.add_parser('ingest');ingest.add_argument('--input',type=Path,required=True);ingest.add_argument('--run-id')
    scan=sub.add_parser('scan');scan.add_argument('--source-root',type=Path,default=ROOT/'experiments/new_runs/rk3588')
    organize=sub.add_parser('organize');organize.add_argument('--output',type=Path,default=DEFAULT_OUTPUT)
    clear=sub.add_parser('clear');clear.add_argument('--output',type=Path,default=DEFAULT_OUTPUT)
    for parser in (ingest,scan):
        parser.add_argument('--kind',choices=('auto','switch','aggregation'),default='auto');parser.add_argument('--output',type=Path,default=DEFAULT_OUTPUT)
    args=p.parse_args()
    if args.action=='clear':
        result=Store(args.output).clear_daily()
        print(json.dumps({k:result.get(k) for k in ('status','daily_output','daily_counts','raw_copy_count','clear_archive','generation','mirror_warnings')},ensure_ascii=False,indent=2))
        if result['mirror_warnings']:raise SystemExit(2)
        return
    if args.action=='organize':
        result=Store(args.output).rebuild()
        print(json.dumps({k:result.get(k) for k in ('status','daily_output','daily_counts','raw_copy_count','generation','mirror_warnings')},ensure_ascii=False,indent=2));return
    if args.action=='ingest':
        result=export_archive(args.input,args.kind,args.run_id,args.output)
        print(json.dumps({k:result.get(k) for k in ('status','run_id','kind','output','counts','generation','mirror_warnings')},ensure_ascii=False,indent=2));return
    done=[];skipped=[];errors=[]
    for run in sorted(args.source_root.iterdir()):
        if not run.is_dir():continue
        try:kind,source=resolve_source(run,args.kind)
        except ValueError:skipped.append(run.name);continue
        try:
            result=export_archive(source,kind,run.name,args.output)
            done.append({'run_id':run.name,'status':result['status']});print(run.name,result['status'],flush=True)
        except Exception as e:errors.append({'run_id':run.name,'error':str(e)})
    report={'imported':done,'skipped_unsupported':skipped,'errors':errors}
    out=Path(args.output);out.mkdir(parents=True,exist_ok=True)
    from csv_records.store import atomic_text
    atomic_text(out/'BACKFILL.json',json.dumps(report,ensure_ascii=False,indent=2))
    print(json.dumps({'imported':len(done),'skipped':len(skipped),'errors':errors},ensure_ascii=False))
    if errors:raise SystemExit(2)

if __name__=='__main__':main()
