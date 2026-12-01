"""Transactional deduplication and sorted CSV publication across experiments."""
import csv
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import time
import uuid
import threading
from contextlib import contextmanager

TABLES={
 'switch_events':['label','label_cn','run_id','event_id','direction','recovery_ms','lower_ms','upper_ms','timing_status','communication_status','run_status'],
 'switch_labels':['label','label_cn','run_id','event_id','direction','node','relative_ms','lower_ms','upper_ms','gap_prev_same_clock_ms','raw_ns_text','status'],
 'switch_packets':['label','label_cn','run_id','event_id','node','path','sequence','relative_ms','gap_same_stream_ms','raw_ns_text'],
 'aggregation_modes':['label','label_cn','run_id','mode','goodput_mbps','unique_bytes','duration_s','status','run_status','gain_vs_5g_pct','gain_vs_radio_pct'],
 'aggregation_windows':['label','label_cn','run_id','mode','window_index','start_s','end_s','duration_s','midpoint_s','unique_bytes','goodput_mbps','status'],
 'aggregation_labels':['label','label_cn','run_id','mode','node','relative_s','raw_ns_text','status'],
 'aggregation_interfaces':['label','label_cn','run_id','mode','interface','window_index','observed_start_s','observed_end_s','duration_s','planned_cloud_bin_s','tx_bytes','tx_packets','tx_mbps'],
 'aggregation_frames':['label','label_cn','run_id','mode','window_index','relative_s','sequence','payload_bytes','phase','raw_ns_text']}
ORDER={x:i for i,x in enumerate(('T0','T_DROP','T_SWITCH','T1','T_5TH','T_FAULT_END','T_RESET'))}
CSV_FORMAT_VERSION=4
_THREAD_LOCKS={}
_LOCK_GUARD=threading.Lock()

def ensure_replaceable(path):
    """Check Windows sharing constraints without changing the user's open file."""
    if os.name!='nt':return
    import ctypes
    from ctypes import wintypes
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateFileW.argtypes=(wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE)
    kernel.CreateFileW.restype=wintypes.HANDLE
    kernel.CloseHandle.argtypes=(wintypes.HANDLE,);kernel.CloseHandle.restype=wintypes.BOOL
    handle=kernel.CreateFileW(str(Path(path).resolve()),0x40000000|0x10000,7,None,3,0x80,None)
    if handle==wintypes.HANDLE(-1).value:raise PermissionError('Close the CSV before clearing: '+str(path)+' (Windows error '+str(ctypes.get_last_error())+')')
    kernel.CloseHandle(handle)

class WriterLockTimeout(TimeoutError):
    pass


@contextmanager
def writer_lock(root, *, timeout_s=45):
    with _LOCK_GUARD:local=_THREAD_LOCKS.setdefault(str(root),threading.Lock())
    deadline=time.monotonic()+timeout_s
    if not local.acquire(timeout=timeout_s):
        raise WriterLockTimeout('Writer lock is already held')
    try:
        with (root/'.writer.lock').open('a+b') as handle:
            if handle.tell()==0:handle.write(b'0');handle.flush()
            while True:
                try:
                    handle.seek(0)
                    if os.name=='nt':
                        import msvcrt
                        msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
                    else:
                        import fcntl
                        fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic()>=deadline:raise WriterLockTimeout('Writer lock is already held')
                    time.sleep(min(.05,max(0,deadline-time.monotonic())))
            try:yield
            finally:
                handle.seek(0)
                if os.name=='nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
                else:
                    import fcntl
                    fcntl.flock(handle,fcntl.LOCK_UN)
    finally:
        local.release()

def canonical(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)

def csv_value(value):
    # Avoid binary-float tails in plotting columns. Raw integer nanoseconds stay
    # exact in separate ns: text columns; seconds retain nanosecond resolution.
    if isinstance(value,float):return format(value,'.9f').rstrip('0').rstrip('.') or '0'
    return value

def atomic_text(path,text):
    path=Path(path);tmp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    with tmp.open('x',encoding='utf-8') as f:f.write(text);f.flush();os.fsync(f.fileno())
    os.replace(tmp,path)

def sort_key(row):
    label=row['label'];order=f'{ORDER[label]:02d}' if label in ORDER else label
    return '\t'.join((order,str(row.get('direction') or ''),row['run_id'],str(row.get('event_id') or ''),
                      str(row.get('node') or ''),f"{row.get('window_index') or 0:08d}",f"{row.get('sequence') or 0:020d}"))

class Store:
    def __init__(self,root):self.root=Path(root).resolve();self.root.mkdir(parents=True,exist_ok=True)
    def rebuild(self):
        """Organize already indexed experiments without starting any trial."""
        with writer_lock(self.root):return self._rebuild()
    def _rebuild(self):
        path=self.root/'records.sqlite3'
        if not path.is_file():raise ValueError('No indexed data yet; run offline scan first')
        db=sqlite3.connect(path,timeout=45)
        try:
            run=db.execute("SELECT kind,run_id,source,quality FROM runs ORDER BY (kind!='switch'),run_id LIMIT 1").fetchone()
            setting=db.execute("SELECT value FROM settings WHERE key='latest'").fetchone()
            records=[(t,json.loads(p)) for t,p in db.execute('SELECT table_name,payload FROM observations WHERE kind=? AND run_id=?',run[:2])] if run else []
        finally:db.close()
        if not run:
            if not setting:raise ValueError('No archived runs in registry')
            result=json.loads(setting[0]);result['status']='UNCHANGED'
            result['mirror_warnings']=self.publish(result);return result
        return self._ingest(run[0],run[1],run[2],records,run[3])
    def clear_daily(self):
        """Archive current CSVs/registry, then start empty; raw evidence stays put."""
        from .daily import FILES,digest,write_csv
        with writer_lock(self.root):
            daily=self.root/'日常数据';headers={}
            for name in FILES:
                path=daily/name;ensure_replaceable(path)
                with path.open(encoding='utf-8-sig',newline='') as f:headers[name]=next(csv.reader(f))
            db=sqlite3.connect(self.root/'records.sqlite3',timeout=45)
            try:
                setting=db.execute("SELECT value FROM settings WHERE key='latest'").fetchone()
                if not setting:raise ValueError('No published CSVs to clear')
                previous=json.loads(setting[0])
                revision='clear_'+datetime.now().astimezone().strftime('%Y%m%d_%H%M%S_%f')+'_'+uuid.uuid4().hex[:6]
                archive=self.root/'历史导出'/revision;archive.mkdir(parents=True,exist_ok=False)
                sha={}
                for name in FILES:
                    source=daily/name;target=archive/name;shutil.copy2(source,target)
                    sha[name]=digest(source)
                    if digest(target)!=sha[name]:raise RuntimeError('Clear backup hash mismatch: '+name)
                for name in ('LATEST.json','PUBLICATION.json'):
                    if (self.root/name).exists():shutil.copy2(self.root/name,archive/name)
                backup=sqlite3.connect(archive/'records.sqlite3')
                try:
                    db.backup(backup)
                    if backup.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise RuntimeError('Registry backup integrity check failed')
                    old_count=db.execute('SELECT COUNT(*) FROM observations').fetchone()[0]
                    if backup.execute('SELECT COUNT(*) FROM observations').fetchone()[0]!=old_count:raise RuntimeError('Registry backup count mismatch')
                finally:backup.close()
                atomic_text(archive/'archive_manifest.json',json.dumps({'previous':previous,'csv_sha256':sha,'registry_sha256':digest(archive/'records.sqlite3'),
                    'raw_data_retained_at':str(daily/'原始数据'),'cleared_observations':old_count},ensure_ascii=False,indent=2))
                atomic_text(archive/'说明.md','本目录保存清空前4张CSV、完整累计索引及发布信息。原始数据保留在 '+str(daily/'原始数据')+'；归档CSV的“原始文件完整路径”仍可直接定位原始文件。新试验从空索引累计，显式scan可重新导入旧轮次。\n')
                generation=self.root/'generations'/revision;out=generation/'daily';out.mkdir(parents=True,exist_ok=False)
                for name in FILES:write_csv(out/name,[],headers[name])
                hashes={name:digest(out/name) for name in FILES}
                result=dict(status='CLEARED',generation=str(generation),counts={t:0 for t in TABLES},runs=[],schema_version=1,csv_format_version=CSV_FORMAT_VERSION,
                            daily_counts={name:0 for name in FILES},daily_hashes=hashes,hashes={'daily/'+name:sha for name,sha in hashes.items()},
                            daily_output=str(daily),raw_copy_count=previous.get('raw_copy_count',0),clear_archive=str(archive),cleared_observations=old_count)
                atomic_text(generation/'manifest.json',json.dumps(result,ensure_ascii=False,indent=2))
                db.execute('BEGIN IMMEDIATE')
                for table in ('observations','runs','history','settings'):db.execute('DELETE FROM '+table)
                db.execute("INSERT INTO settings VALUES('latest',?)",(canonical(result),));db.commit()
                result['mirror_warnings']=self.publish(result)
                return result
            except BaseException:db.rollback();raise
            finally:db.close()
    def ingest(self,kind,run_id,source,records,quality=1):
        # Serialize the DB transaction and fixed-name publication as one operation.
        with writer_lock(self.root):return self._ingest(kind,run_id,source,records,quality)
    def _ingest(self,kind,run_id,source,records,quality):
        db=sqlite3.connect(self.root/'records.sqlite3',timeout=45)
        db.executescript('''
CREATE TABLE IF NOT EXISTS observations (table_name TEXT,record_id TEXT,kind TEXT,run_id TEXT,sort_key TEXT,payload TEXT,PRIMARY KEY(table_name,record_id));
CREATE INDEX IF NOT EXISTS observation_group ON observations(table_name,sort_key);
CREATE TABLE IF NOT EXISTS runs (kind TEXT,run_id TEXT,source TEXT,quality INTEGER,updated_at TEXT,PRIMARY KEY(kind,run_id));
CREATE TABLE IF NOT EXISTS history (revision TEXT,table_name TEXT,record_id TEXT,previous_payload TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY,value TEXT);
''')
        db.execute('BEGIN IMMEDIATE')
        try:
            prior=db.execute('SELECT quality FROM runs WHERE kind=? AND run_id=?',(kind,run_id)).fetchone()
            if prior and prior[0]>quality:
                db.rollback();return {'status':'KEPT_COMPLETE_EXPORT','run_id':run_id,'reason':'Partial recollection cannot replace complete records'}
            db.execute('CREATE TEMP TABLE incoming (table_name TEXT,record_id TEXT,sort_key TEXT,payload TEXT,PRIMARY KEY(table_name,record_id))')
            incoming=0
            for table,row in records:
                if table not in TABLES or row['run_id']!=run_id or not row.get('record_id') or not row.get('label'):raise ValueError('Invalid observation identity')
                payload=canonical(row)
                db.execute('INSERT INTO incoming VALUES(?,?,?,?)',(table,row['record_id'],sort_key(row),payload));incoming+=1
            if not incoming:raise ValueError('No recognized observations; no existing data replaced')
            changed=db.execute('''SELECT COUNT(*) FROM incoming i LEFT JOIN observations o
 ON i.table_name=o.table_name AND i.record_id=o.record_id WHERE o.payload IS NULL OR i.payload!=o.payload''').fetchone()[0]
            removed=db.execute('''SELECT COUNT(*) FROM observations o LEFT JOIN incoming i
 ON i.table_name=o.table_name AND i.record_id=o.record_id WHERE o.kind=? AND o.run_id=? AND i.record_id IS NULL''',(kind,run_id)).fetchone()[0]
            setting=db.execute("SELECT value FROM settings WHERE key='latest'").fetchone()
            from .daily import cache_valid
            same_format=bool(setting and json.loads(setting[0]).get('csv_format_version')==CSV_FORMAT_VERSION
                             and cache_valid(self.root/'日常数据'))
            if changed==0 and removed==0 and (not prior or prior[0]==quality) and same_format:
                db.rollback()
                if not setting:raise RuntimeError('Registry has no published snapshot')
                result=json.loads(setting[0]);result.update(status='UNCHANGED',changed_records=0)
                result['mirror_warnings']=self.publish(result)
                return result
            revision=datetime.now().astimezone().strftime('%Y%m%d_%H%M%S_%f')+'_'+uuid.uuid4().hex[:6]
            db.execute('''INSERT INTO history SELECT ?,o.table_name,o.record_id,o.payload FROM observations o
 LEFT JOIN incoming i ON i.table_name=o.table_name AND i.record_id=o.record_id
 WHERE o.kind=? AND o.run_id=? AND (i.payload IS NULL OR i.payload!=o.payload)''',(revision,kind,run_id))
            db.execute('DELETE FROM observations WHERE kind=? AND run_id=?',(kind,run_id))
            db.execute('INSERT INTO observations SELECT table_name,record_id,?,?,sort_key,payload FROM incoming',(kind,run_id))
            db.execute('INSERT OR REPLACE INTO runs VALUES(?,?,?,?,?)',(kind,run_id,str(Path(source).resolve()),quality,datetime.now().astimezone().isoformat()))
            generation=self.root/'generations'/revision;generation.mkdir(parents=True,exist_ok=False)
            # The registry keeps detailed records; raw JSONL/PCAP copies provide
            # the evidence. Do not duplicate all details into eight more CSVs.
            observed=dict(db.execute('SELECT table_name,COUNT(*) FROM observations GROUP BY table_name'))
            counts={table:observed.get(table,0) for table in TABLES}
            runs=[dict(zip(('kind','run_id','source','quality','updated_at'),r)) for r in db.execute('SELECT * FROM runs ORDER BY kind,run_id')]
            from .daily import build
            daily=build(db,generation,self.root/'日常数据',runs)
            hashes={'daily/'+name:sha for name,sha in daily['daily_hashes'].items()}
            result=dict(status='UPDATED',run_id=run_id,changed_records=changed,removed_records=removed,
                        generation=str(generation),counts=counts,hashes=hashes,runs=runs,schema_version=1,csv_format_version=CSV_FORMAT_VERSION,**daily)
            atomic_text(generation/'manifest.json',json.dumps(result,ensure_ascii=False,indent=2))
            db.execute("INSERT OR REPLACE INTO settings VALUES('latest',?)",(canonical(result),));db.commit()
            result['mirror_warnings']=self.publish(result)
            return result
        except BaseException:db.rollback();raise
        finally:db.close()
    def publish(self,result):
        generation=Path(result['generation']);warnings=[]
        atomic_text(self.root/'LATEST.json',json.dumps(result,ensure_ascii=False,indent=2))
        # Old convenience exports are archived, not deleted or regenerated.
        legacy=[self.root/(table+'.csv') for table in TABLES if (self.root/(table+'.csv')).exists()]
        if (self.root/'switch_by_label').exists():legacy.append(self.root/'switch_by_label')
        if legacy:
            archive=self.root/'历史导出'/('旧版英文表_'+datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:6]);archive.mkdir(parents=True,exist_ok=False)
            for source in legacy:
                target=archive/source.name
                if not source.resolve().is_relative_to(self.root) or not target.resolve().is_relative_to(self.root):raise ValueError('Legacy move escaped records directory')
                try:os.rename(source,target)
                except OSError as e:warnings.append({'file':str(source),'error':str(e),'kind':'legacy_file_in_use'})
        daily=Path(result.get('daily_output',self.root/'日常数据'));daily.mkdir(parents=True,exist_ok=True)
        # Only these four files are published for everyday use. Internal English
        # snapshots remain under generations for audit/recovery, not the front page.
        files=list((generation/'daily').glob('*.csv'))
        for source in files:
            target=daily/source.name;target.parent.mkdir(parents=True,exist_ok=True)
            temp=target.with_name(target.name+'.'+uuid.uuid4().hex+'.tmp')
            try:
                # A reader may hold an unchanged CSV open. It already contains
                # the requested snapshot, so replacing it would only create a
                # misleading publication warning (e.g. switch CSV on an agg run).
                if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest()==result['daily_hashes'][source.name]:continue
                shutil.copyfile(source,temp);os.replace(temp,target)
            except OSError as e:warnings.append({'file':str(target),'error':str(e),'use_generation':str(source)})
            finally:
                if temp.exists():temp.unlink()
        note=('\n当前日常表已清空，保留原中文表头；下一次测试collect后从空索引累计。清空前CSV及完整索引归档：'+result['clear_archive']+'。原始数据保留在本目录原始数据中。\n') if result.get('clear_archive') and not result.get('runs') else ''
        atomic_text(daily/'说明.md',DAILY_README+note)
        atomic_text(self.root/'README.md',ROOT_README)
        atomic_text(self.root/'PUBLICATION.json',json.dumps({'generation':str(generation),'mirror_warnings':warnings},ensure_ascii=False,indent=2))
        return warnings

DAILY_README='''# 实验数据日常入口

本文件夹只保留4张中文CSV和旁边的“原始数据”目录。多轮相同节点集中在“切换时间节点.csv”；聚合“统计层级”区分整窗统计和子窗口统计，不能混算。

- 切换试验结果.csv：每次切换的恢复时延、误差界、判定及断链/首包时间戳。
- 切换时间节点.csv：每个节点的原始时间戳、距断链时间、上下界及上一同设备节点名称。
- 聚合吞吐记录.csv：每轮各模式的整窗均值、增益和各子窗的有效字节/吞吐。
- 206接口发送量.csv：整次尝试、正式窗口标记区间和子窗口观测分别记录，不相加混算。

## 怎样找原始数据

先按“实验编号”筛选，再复制CSV里的“原始文件”路径到本文件夹下打开。原始行号从1开始；原始字段位置使用JSON路径，/window等表示JSON内的字段。需要直接定位时使用“原始文件完整路径”。切换结果另列“断链原始文件/行”和“首包原始文件/行”。

“原始数据/切换或聚合/实验编号/”内保存普通文件副本，包括日志、配置和抓包，复制时校验SHA256。“原始数据/文件索引.json”记录原档案位置、备份路径和哈希。原始试验档案保留不动。已有压缩归档、旧CSV/HTML报告不重复复制。

切换目录内，raw/client是206发送端，raw/peer是201接收端，capture内为双端抓包。聚合目录内，sender206是206发送端，gateway201是201电台转发端，receiver_cloud是云端接收端。

## 时间与空值

原始纳秒用ns:整数文本保留长整数精度。206和201时钟独立，不应直接相减两板时间戳；查看距断链时间估计及上下界。与上一同设备节点间隔只在同事件/同设备/同boot内计算，前一节点名称已经单列。

0是实际测量零值；空白配合状态列表示未测、未观测或不可核验。500ms时延通过不代表其余证据/整轮一定通过。人工高度和独立实测高度分别保留。

旧英文CSV与按标签副本已移到上一级“历史导出”，不再作为日常文件更新。若文件被Excel占用，先关闭再执行离线organize；一致快照和占用提示在上一级LATEST.json/PUBLICATION.json中。
'''

ROOT_README='''# 实验数据入口

日常只看[日常数据](日常数据/说明.md)：

- [切换试验结果.csv](日常数据/切换试验结果.csv)
- [切换时间节点.csv](日常数据/切换时间节点.csv)
- [聚合吞吐记录.csv](日常数据/聚合吞吐记录.csv)
- [206接口发送量.csv](日常数据/206接口发送量.csv)

原始日志、配置和抓包就在日常数据/原始数据/。CSV中的原始文件、行号、字段位置可直接查证。

历史导出保存旧版英文表；generations保存历次发布快照；records.sqlite3保存去重索引和全部结构化明细。后台文件不必逐个打开。原始试验档案不变。
'''
