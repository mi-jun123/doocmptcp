"""Offline integration/regressions. Synthetic inputs only; never board access."""
import csv
import json
from pathlib import Path
import sqlite3
import sys
import subprocess
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from contextlib import closing

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from csv_records.store import Store,csv_value,TABLES
from csv_records.export_csv import export_archive,resolve_source
from csv_records.integration import record_collection

def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(value),encoding='utf-8')
def jsonl(path,rows):
    path.parent.mkdir(parents=True,exist_ok=True);path.write_text(''.join(json.dumps(r)+'\n' for r in rows),encoding='utf-8')
def csv_read(path):
    if path.is_file():
        with path.open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))
    # Test registry semantics directly; the user-facing export intentionally no
    # longer creates English detail CSVs.
    if path.stem in TABLES:
        with closing(sqlite3.connect(path.parent/'records.sqlite3')) as db:
            rows=[json.loads(p) for (p,) in db.execute('SELECT payload FROM observations WHERE table_name=? ORDER BY sort_key,record_id',(path.stem,))]
        keys=set(TABLES[path.stem])|{k for r in rows for k in r}
        return [{k:'' if r.get(k) is None else str(csv_value(r[k])) for k in keys} for r in rows]
    raise FileNotFoundError(path)
def observation(run,value=1):
    return 'switch_labels',dict(record_id=run+':E01:T1',label='T1',run_id=run,event_id='E01',direction='5g_to_radio',relative_ms=value,raw_ns_text='ns:20800313332051531')

class Registry(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)/'out';self.store=Store(self.root)
    def tearDown(self):self.tmp.cleanup()
    def ingest(self,run,value=1,quality=1):return self.store.ingest('switch',run,self.root,[observation(run,value)],quality)
    def test_same_label_multiple_runs_and_long_integer(self):
        for r in ('run3','run1','run2'):self.ingest(r)
        rows=[r for r in csv_read(self.root/'switch_labels.csv') if r['label']=='T1']
        self.assertEqual([r['run_id'] for r in rows],['run1','run2','run3'])
        self.assertEqual({r['raw_ns_text'] for r in rows},{'ns:20800313332051531'})
    def test_recollect_is_idempotent(self):
        one=self.ingest('r');before=(self.root/'日常数据/切换时间节点.csv').read_bytes();two=self.ingest('r')
        self.assertEqual(two['status'],'UNCHANGED');self.assertEqual(one['generation'],two['generation'])
        self.assertEqual(before,(self.root/'日常数据/切换时间节点.csv').read_bytes())
    def test_changed_record_preserves_history_and_no_duplicate(self):
        self.ingest('r',1);self.ingest('r',2)
        self.assertEqual(len(csv_read(self.root/'switch_labels.csv')),1)
        with closing(sqlite3.connect(self.root/'records.sqlite3')) as db:
            previous=json.loads(db.execute('SELECT previous_payload FROM history').fetchone()[0]);self.assertEqual(previous['relative_ms'],1)
    def test_generator_error_rolls_back(self):
        self.ingest('r');before=(self.root/'LATEST.json').read_bytes()
        def broken():
            yield observation('new');raise ValueError('truncated source')
        with self.assertRaisesRegex(ValueError,'truncated'):self.store.ingest('switch','new',self.root,broken())
        self.assertEqual(before,(self.root/'LATEST.json').read_bytes())
        self.assertEqual(len(csv_read(self.root/'switch_labels.csv')),1)
    def test_partial_cannot_replace_complete(self):
        self.ingest('r',1,1);r=self.ingest('r',100,0)
        self.assertEqual(r['status'],'KEPT_COMPLETE_EXPORT');self.assertEqual(csv_read(self.root/'switch_labels.csv')[0]['relative_ms'],'1')
    def test_completion_quality_upgrade(self):
        self.ingest('r',1,0);self.ingest('r',1,1)
        self.assertEqual(self.ingest('r',99,0)['status'],'KEPT_COMPLETE_EXPORT')
    def test_concurrent_publication_keeps_both_runs(self):
        with ThreadPoolExecutor(2) as pool:list(pool.map(self.ingest,('r1','r2')))
        self.assertEqual({r['run_id'] for r in csv_read(self.root/'switch_labels.csv')},{'r1','r2'})
    def test_separate_process_writers_keep_both_runs(self):
        code="import sys,time;sys.path.insert(0,sys.argv[1]);from csv_records.store import Store\ndef rows():\n yield 'switch_labels',{'record_id':sys.argv[3],'label':'T1','run_id':sys.argv[3]}\n time.sleep(.15)\nStore(sys.argv[2]).ingest('switch',sys.argv[3],sys.argv[2],rows())"
        procs=[subprocess.Popen([sys.executable,'-B','-c',code,str(Path(__file__).resolve().parent.parent),str(self.root),r],stdout=subprocess.PIPE,stderr=subprocess.PIPE) for r in ('r1','r2')]
        for p in procs:
            _,err=p.communicate(timeout=15);self.assertEqual(p.returncode,0,err.decode(errors='replace'))
        self.assertEqual({r['run_id'] for r in csv_read(self.root/'switch_labels.csv')},{'r1','r2'})
    def test_csv_lock_keeps_coherent_generation(self):
        import csv_records.store as module
        self.ingest('r',1)
        original=module.os.replace
        def locked(src,dst):
            if Path(dst).resolve()==(self.root/'日常数据/切换时间节点.csv').resolve():raise PermissionError('Excel open')
            return original(src,dst)
        with patch.object(module.os,'replace',side_effect=locked):r=self.ingest('r',2)
        self.assertTrue(r['mirror_warnings']);self.assertEqual(len(csv_read(Path(r['generation'])/'daily/切换时间节点.csv')),1)
        self.assertFalse(list((self.root/'日常数据').glob('*.tmp')))
        recovered=self.ingest('r',2)
        self.assertEqual(recovered['status'],'UNCHANGED');self.assertFalse(recovered['mirror_warnings'])
        self.assertEqual(len(csv_read(self.root/'日常数据/切换时间节点.csv')),1)
    def test_identical_locked_csv_is_not_replaced(self):
        import csv_records.store as module
        self.ingest('r');target=self.root/'日常数据/切换时间节点.csv'
        before=target.stat().st_mtime_ns;original=module.os.replace
        def locked(src,dst):
            if Path(dst).resolve()==target.resolve():raise AssertionError('Identical open CSV must not be replaced')
            return original(src,dst)
        with patch.object(module.os,'replace',side_effect=locked):result=self.ingest('r')
        self.assertEqual(result['status'],'UNCHANGED');self.assertFalse(result['mirror_warnings'])
        self.assertEqual(target.stat().st_mtime_ns,before)
    def test_four_daily_csvs_and_legacy_preserved(self):
        self.ingest('r');legacy=self.root/'switch_labels.csv';legacy.write_text('legacy original',encoding='utf-8')
        self.ingest('r')
        expected={'切换试验结果.csv','切换时间节点.csv','聚合吞吐记录.csv','206接口发送量.csv'}
        self.assertEqual({p.name for p in (self.root/'日常数据').glob('*.csv')},expected)
        self.assertFalse(legacy.exists());copies=list((self.root/'历史导出').rglob('switch_labels.csv'))
        self.assertEqual(copies[0].read_text(encoding='utf-8'),'legacy original')
        self.assertFalse((self.root/'switch_by_label').exists())
        latest=json.loads((self.root/'LATEST.json').read_text(encoding='utf-8'))
        self.assertEqual(len(list(Path(latest['generation']).rglob('*.csv'))),4)
    def test_clear_archives_rows_and_does_not_resurrect_them(self):
        self.ingest('old');daily=self.root/'日常数据'
        headers={p.name:next(csv.reader(p.open(encoding='utf-8-sig'))) for p in daily.glob('*.csv')}
        marker=daily/'原始数据/keep.json';marker.write_text('original evidence')
        result=self.store.clear_daily();archive=Path(result['clear_archive'])
        self.assertEqual(result['status'],'CLEARED');self.assertFalse(result['mirror_warnings'])
        self.assertEqual(len(csv_read(archive/'切换时间节点.csv')),1)
        with closing(sqlite3.connect(archive/'records.sqlite3')) as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM observations').fetchone()[0],1)
        self.assertTrue(all(n==0 for n in result['daily_counts'].values()))
        self.assertEqual(marker.read_text(),'original evidence')
        self.assertEqual(self.store.rebuild()['status'],'UNCHANGED')
        self.assertEqual(csv_read(daily/'切换时间节点.csv'),[])
        self.ingest('new')
        self.assertEqual({r['run_id'] for r in csv_read(self.root/'switch_labels.csv')},{'new'})
        for name,expected in headers.items():
            with (daily/name).open(encoding='utf-8-sig') as f:self.assertEqual(next(csv.reader(f)),expected)
    def test_blocked_clear_changes_neither_registry_nor_csv(self):
        self.ingest('old');path=self.root/'日常数据/切换时间节点.csv';before=path.read_bytes()
        with patch('csv_records.store.ensure_replaceable',side_effect=PermissionError('File open')):
            with self.assertRaises(PermissionError):self.store.clear_daily()
        self.assertEqual(path.read_bytes(),before)
        self.assertEqual({r['run_id'] for r in csv_read(self.root/'switch_labels.csv')},{'old'})

class Extraction(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.base=Path(self.tmp.name);self.out=self.base/'out'
    def tearDown(self):self.tmp.cleanup()
    def aggregation(self):
        ds=self.base/'collection';write(ds/'sender206/config.json',{'run_id':'agg','modes':['A','B'],'profile':'formal'})
        for mode in ('A','B'):write(ds/f'sender206/{mode}/sender_result.json',{'status':'COMPLETE' if mode=='A' else 'FAILED','session_id':mode,'error':None if mode=='A' else 'connection refused'})
        write(ds/'sender206/A/receiver_result.json',{'complete_window':True,'window':{'window_start_ns':10_000_000_000,'window_end_ns':70_000_000_000,'window_s':60,'n':1,'unique_bytes':0,
            'subwindows':[{'start_ns':10_000_000_000,'end_ns':70_000_000_000,'unique_bytes':0}]}})
        jsonl(ds/'receiver_cloud/A/frames.jsonl',[{'kind':'FRAME','delivery_ns':1,'phase':'warmup','sequence':0,'payload_bytes':100,'offset':0,'crc32':1,'sender_ns':2}])
        return ds
    def test_zero_vs_unmeasured_and_all_frames(self):
        export_archive(self.aggregation(),'aggregation','agg',self.out)
        rows=csv_read(self.out/'aggregation_windows.csv');a=next(r for r in rows if r['mode']=='A');b=next(r for r in rows if r['mode']=='B')
        self.assertEqual(float(a['goodput_mbps']),0);self.assertEqual(a['status'],'MEASURED_ZERO')
        self.assertEqual(b['goodput_mbps'],'');self.assertEqual(b['status'],'NOT_MEASURED')
        self.assertEqual(csv_read(self.out/'aggregation_frames.csv')[0]['label'],'A_WARMUP')
        daily=csv_read(self.out/'日常数据/聚合吞吐记录.csv')
        self.assertEqual(len(daily),3)
        a=next(r for r in daily if r['模式代码']=='A' and r['统计层级']=='整窗统计')
        b=next(r for r in daily if r['模式代码']=='B')
        self.assertEqual(a['有效吞吐_Mbps'],'0');self.assertEqual(a['数据状态'],'实测零值')
        self.assertEqual(b['有效吞吐_Mbps'],'');self.assertEqual(b['数据状态'],'未测')
    def test_raw_copies_colocated_and_independent(self):
        import hashlib
        ds=self.aggregation();p=ds/'receiver_cloud/A/frames.jsonl';before=p.read_bytes()
        capture=ds/'gateway201/test.pcap';capture.parent.mkdir();capture.write_bytes(b'raw-pcap-synthetic')
        result=export_archive(ds,'aggregation','agg',self.out)
        r=csv_read(self.out/'日常数据/聚合吞吐记录.csv')[0]
        backup=self.out/'日常数据'/r['原始文件'];self.assertTrue(backup.is_file())
        self.assertEqual(Path(r['原始文件完整路径']),backup.resolve())
        index=json.loads((self.out/'日常数据/原始数据/文件索引.json').read_text(encoding='utf-8'))
        copied=next(v for v in index['files'].values() if Path(v['original'])==p.resolve())
        dest=self.out/'日常数据'/copied['copy']
        self.assertFalse(p.samefile(dest));self.assertEqual(dest.read_bytes(),before)
        dest.write_bytes(b'edited copy')
        self.assertEqual(p.read_bytes(),before)
        Store(self.out).rebuild()
        index=json.loads((self.out/'日常数据/原始数据/文件索引.json').read_text(encoding='utf-8'))
        restored=next(v for v in index['files'].values() if Path(v['original'])==p.resolve())
        self.assertEqual((self.out/'日常数据'/restored['copy']).read_bytes(),before)
        self.assertTrue(any(v['sha256']==hashlib.sha256(b'raw-pcap-synthetic').hexdigest() for v in index['files'].values()))
    def test_previous_node_name_is_explicit(self):
        ds=self.base/'switch';write(ds/'metadata.json',{'run_id':'sw','session':'s','environment':'BENCH'})
        t0={'t_ns':1_000_000_000,'effective_before_ns':999_999_999,'effective_after_ns':1_000_000_001,'node':'206','boot_id':'a'}
        a=[dict(t0,kind='fault_start',event_id='E01')]
        b=[dict(kind='deliver',node='201',boot_id='b',t_ns=900_000_000_000+i*10_000_000,event_id='E01',message='probe',path=1,seq=10+i,unique=True) for i in range(5)]
        jsonl(ds/'raw/client/events.jsonl',a);jsonl(ds/'raw/peer/events.jsonl',b)
        write(ds/'analysis/events.json',[{'event_id':'E01','direction':'5g_to_radio','t0':t0,'first_five_seq':list(range(10,15))}]);write(ds/'analysis/summary.json',{'communication_status':'INCOMPLETE'})
        export_archive(ds,'switch','sw',self.out)
        r=next(r for r in csv_read(self.out/'日常数据/切换时间节点.csv') if r['节点名称']=='第五包确认')
        self.assertEqual(r['上一同设备节点名称'],'目标链路首包');self.assertEqual(r['与上一同设备节点间隔_ms'],'40')
        self.assertEqual(r['距断链时间估计_ms'],'')
    def test_refuse_relabelling_source_run(self):
        with self.assertRaisesRegex(ValueError,'differs'):export_archive(self.aggregation(),'aggregation','wrong',self.out)
    def test_live_collection_deferred_without_export(self):
        ds=self.aggregation();write(ds/'collection.json',{'live_states':{'client':{'alive':True}},'partial':True})
        with patch('csv_records.integration.after_collect') as fn:
            r=record_collection(ds,'aggregation','agg');fn.assert_not_called();self.assertEqual(r['status'],'DEFERRED_LIVE_TASKS')
    def test_dataset_escape_rejected(self):
        write(self.base/'run/collection_completed.json',{'dataset':'../../elsewhere'})
        with self.assertRaisesRegex(ValueError,'escaped'):resolve_source(self.base/'run','switch')
    def test_local_data_excluded(self):
        ds=self.aggregation();write(ds/'sender206/config.json',{'run_id':'agg','local_test':True})
        with self.assertRaisesRegex(ValueError,'LOCAL'):resolve_source(ds,'aggregation')
    def test_distinct_boots_never_directly_subtracted(self):
        ds=self.base/'switch';write(ds/'metadata.json',{'run_id':'sw','session':'s','environment':'BENCH'})
        t0={'t_ns':1_000_000_000,'effective_before_ns':999_999_999,'effective_after_ns':1_000_000_001,'node':'206','boot_id':'a'}
        a=[dict(t0,kind='fault_start',event_id='E01')]
        b=[dict(kind='deliver',node='201',boot_id='other',t_ns=900_000_000_000,event_id='E01',message='probe',path=1,seq=10,unique=True)]
        jsonl(ds/'raw/client/events.jsonl',a);jsonl(ds/'raw/peer/events.jsonl',b)
        write(ds/'analysis/events.json',[{'event_id':'E01','direction':'5g_to_radio','t0':t0,'first_five_seq':[10]}]);write(ds/'analysis/summary.json',{'communication_status':'INCOMPLETE'})
        export_archive(ds,'switch','sw',self.out);r=next(r for r in csv_read(self.out/'switch_labels.csv') if r['label']=='T1')
        self.assertEqual(r['relative_ms'],'');self.assertEqual(r['time_method'],'CLOCK_UNVERIFIED')
        self.assertEqual(r['source_line'],'1');self.assertEqual(r['raw_ns_text'],'ns:900000000000')
    def test_no_events_still_retains_run_failure(self):
        ds=self.base/'switch';write(ds/'metadata.json',{'run_id':'sw'});jsonl(ds/'raw/client/events.jsonl',[])
        write(ds/'analysis/events.json',[]);write(ds/'analysis/summary.json',{'communication_status':'INCOMPLETE_OR_FAILED'})
        export_archive(ds,'switch','sw',self.out)
        r=csv_read(self.out/'switch_events.csv')[0];self.assertEqual(r['status'],'NO_EVENTS');self.assertEqual(r['run_status'],'INCOMPLETE_OR_FAILED')
    def test_cli_scan_offline_accumulates_two_runs(self):
        source=self.aggregation();runs=self.base/'runs';runs.mkdir()
        for run_id in ('agg_one','agg_two'):
            shutil.copytree(source,runs/run_id/'collect_01')
            write(runs/run_id/'collect_01/sender206/config.json',{'run_id':run_id,'modes':['A','B'],'profile':'formal'})
        script=Path(__file__).with_name('export_csv.py')
        p=subprocess.run([sys.executable,'-B',str(script),'scan','--source-root',str(runs),'--output',str(self.out)],capture_output=True,text=True,timeout=15)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertEqual({r['run_id'] for r in csv_read(self.out/'aggregation_modes.csv')},{'agg_one','agg_two'})
        self.assertEqual(len(json.loads((self.out/'BACKFILL.json').read_text(encoding='utf-8'))['imported']),2)

if __name__=='__main__':unittest.main()
