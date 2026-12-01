"""Four human-readable CSVs and verified raw copies in the same daily folder."""
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import uuid

from .sources import ROOT,read
from tc03_cloud_v1.sender_devices import data_sender_folder

FILES=('切换试验结果.csv','切换时间节点.csv','聚合吞吐记录.csv','206接口发送量.csv')
NODE_ORDER=('T0','T_DROP','T_SWITCH','T1','T_5TH','T_FAULT_END','T_RESET')
DIRECTIONS={'5g_to_radio':'5G切换到电台','radio_to_5g':'电台切换到5G'}
MODES={'A':'单5G','B':'单电台经201','C':'双路聚合'}
STATES={'PASS':'通过','FAIL_OVER_500MS':'超过500ms','UNCERTAIN_AT_500MS':'区间跨越500ms',
 'CLOCK_UNVERIFIED':'时间无法核验','ORDER_UNCERTAIN':'时序无法确定','INVALID_NEGATIVE_DELAY':'时间顺序异常',
 'FAIL_OR_INCOMPLETE':'失败或不完整','INCOMPLETE_OR_FAILED':'不完整或失败','NOT_EVALUABLE':'无法判定',
 'OBSERVED':'已观测','NOT_OBSERVED':'未观测','COMPLETE':'执行完成','FAILED':'执行失败','NOT_RUN':'未执行',
 'MEASURED':'已测','MEASURED_ZERO':'实测零值','NOT_MEASURED':'未测','INCOMPLETE':'窗口不完整',
 'NOT_VERIFIED':'尚未核验','NUMERIC_FAIL':'增益未达标','BENCH_GROUP_PASS':'本组台架通过',
 'FIELD_GROUP_PASS':'本组现场通过','SHORT_PRECHECK_ONLY':'仅短测','NO_EVENTS':'没有形成切换事件'}

def cn(value):return STATES.get(value,value)
PROBLEMS={'NETWORK_RESTORE_UNVERIFIED':'网络恢复一致性未核实','DUAL_CAPTURE_PACKET_MATCH_MISSING':'双端抓包匹配缺失',
 'RESET_INCOMPLETE':'复位未完成','RECOVERY_FIRST_FIVE_UNCONFIRMED':'连续五包未确认',
 'FAULT_SOURCE_UNVERIFIED':'故障源链路未核实','AUTONOMOUS_SWITCH_MISSING':'未观测自主切换决策',
 'TRIAL_CANCELLED':'试验取消','CLOCK_UNVERIFIED':'时间无法核验'}
def explain_problems(value):return '；'.join(PROBLEMS.get(x,STATES.get(x,x)) for x in str(value).split(';') if x) if value else None
def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
    return h.hexdigest()
def original_path(value):
    if not value:return None
    p=Path(value)
    return p.resolve() if p.is_absolute() else (ROOT/p).resolve()
def atomic_json(path,value):
    path=Path(path);tmp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(tmp,path)

class RawCopies:
    """Plain copies, never hard links: editing a copy cannot alter the archive."""
    def __init__(self,daily,runs):
        self.daily=Path(daily).resolve();self.raw=self.daily/'原始数据';self.raw.mkdir(parents=True,exist_ok=True)
        self.path=self.raw/'文件索引.json';self.index=read(self.path,{'files':{}});self.mapping={};self.runs={}
        allowed={'.json','.jsonl','.pcap','.txt','.log'};plans={}
        for run in runs:
            source=Path(run['source']).resolve();kind=run['kind'];rid=run['run_id'];self.runs[rid]=(kind,source)
            valid=(source/'raw/client/events.jsonl').is_file() if kind=='switch' else (data_sender_folder(source)/'config.json').is_file()
            if not valid:continue
            for folder,dirs,names in os.walk(source):
                dirs[:]=[d for d in dirs if d not in ('generations','日常数据','__pycache__')]
                for name in names:
                    p=Path(folder)/name
                    if p.suffix.lower() not in allowed or name in ('csv_export.json','csv_export_error.json'):continue
                    plans[p]=(rid,kind,p.relative_to(source))
            # Field notes live beside the run, outside an air collection dataset.
            run_root=next((p for p in (source,*source.parents) if p.name==rid),None)
            if run_root:
                for name in ('manual_field_record.json','operator_confirmation.json','events_with_field_context.json'):
                    p=run_root/name
                    if p.is_file():plans[p]=(rid,kind,Path('现场补充')/name)
        missing_bytes=sum(p.stat().st_size for p,(rid,kind,rel) in plans.items()
                          if not (self.raw/('切换' if kind=='switch' else '聚合')/rid/rel).exists())
        if shutil.disk_usage(self.daily).free<missing_bytes+100*1024*1024:raise OSError('Insufficient disk space for verified raw copies')
        for p,(rid,kind,rel) in plans.items():self.copy(p,rid,kind,rel)
        self.index['source_roots']=[dict(r) for r in runs]
        atomic_json(self.path,self.index)
    def copy(self,source,run_id,kind,relative):
        source=Path(source).resolve();stat=source.stat();prefix=Path('原始数据')/('切换' if kind=='switch' else '聚合')/run_id
        previous=next((v for v in reversed(list(self.index['files'].values())) if v['original']==str(source)),None)
        if previous:
            target=self.daily/previous['copy']
            if target.is_file() and stat.st_size==previous['bytes'] and stat.st_mtime_ns==previous['source_mtime_ns']:
                ts=target.stat()
                if ts.st_size==previous['bytes'] and ts.st_mtime_ns==previous['copy_mtime_ns']:
                    self.mapping[str(source)]=previous;return
        sha=digest(source);target=self.daily/prefix/relative
        if not target.resolve().is_relative_to(self.daily):raise ValueError('Raw copy escaped daily directory')
        if target.exists() and digest(target)!=sha:
            target=target.with_name(target.stem+'__'+sha[:12]+target.suffix)
            if target.exists() and digest(target)!=sha:target=target.with_name(target.stem+'_'+uuid.uuid4().hex[:6]+target.suffix)
        target.parent.mkdir(parents=True,exist_ok=True)
        if not target.exists():
            temp=target.with_name(target.name+'.'+uuid.uuid4().hex+'.tmp');shutil.copy2(source,temp)
            if digest(temp)!=sha:raise RuntimeError('Raw-copy SHA mismatch: '+str(source))
            os.replace(temp,target)
        item={'original':str(source),'copy':target.relative_to(self.daily).as_posix(),'sha256':sha,'bytes':stat.st_size,
              'source_mtime_ns':stat.st_mtime_ns,'copy_mtime_ns':target.stat().st_mtime_ns}
        self.index['files'][str(source)+'|'+sha]=item;self.mapping[str(source)]=item
    def locate(self,value):
        p=original_path(value)
        if p is None:return None
        return self.mapping.get(str(p))
    def trace(self,row,prefix='source'):
        item=self.locate(row.get(prefix+'_file'))
        return {'原始文件':item['copy'] if item else None,'原始行号':row.get(prefix+'_line'),
                '原始字段位置':row.get(prefix+'_pointer') or row.get(prefix+'_field'),
                '原始文件完整路径':str(self.daily/item['copy']) if item else None,
                '原始档案位置':row.get(prefix+'_file'),
                '原始文件状态':'已复制并校验' if item else '未提供或未产生文件'}
    def folder(self,run_id):
        info=self.runs.get(run_id)
        return str(Path('原始数据')/('切换' if info and info[0]=='switch' else '聚合')/run_id).replace('\\','/')

def cache_valid(daily):
    daily=Path(daily);index=read(daily/'原始数据/文件索引.json')
    if not index:return False
    for r in index.get('files',{}).values():
        p=daily/r['copy']
        if not p.is_file():return False
        s=p.stat()
        if s.st_size!=r['bytes'] or s.st_mtime_ns!=r['copy_mtime_ns']:return False
    return True

def number(value):
    return (format(value,'.9f').rstrip('0').rstrip('.') or '0') if isinstance(value,float) else value
def write_csv(path,rows,columns):
    with Path(path).open('x',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=columns,extrasaction='raise');writer.writeheader()
        for row in rows:writer.writerow({k:number(row.get(k)) for k in columns})

def build(db,generation,daily,runs):
    """Build a coherent four-file snapshot; publish only after DB commit."""
    raw=RawCopies(daily,runs);out=Path(generation)/'daily';out.mkdir(exist_ok=False)
    def records(table):return [json.loads(p) for (p,) in db.execute('SELECT payload FROM observations WHERE table_name=? ORDER BY sort_key,record_id',(table,))]
    nodes=records('switch_labels');events=records('switch_events');modes=records('aggregation_modes');windows=records('aggregation_windows')
    node_map={(r['run_id'],r.get('session_id'),r.get('event_id'),r['label']):r for r in nodes}
    previous={};prev_names={}
    for r in sorted(nodes,key=lambda r:(r['run_id'],str(r.get('event_id')),NODE_ORDER.index(r['label']))):
        if r.get('status')!='OBSERVED' or not r.get('clock_id'):continue
        k=(r['run_id'],r.get('event_id'),r['clock_id']);prev_names[r['record_id']]=previous.get(k);previous[k]=r.get('label_cn')
    node_rows=[]
    for r in nodes:
        sync=raw.locate(r.get('sync_source_file'))
        node_rows.append({'节点名称':r.get('label_cn'),'实验编号':r['run_id'],'事件编号':r.get('event_id'),
            '切换方向':DIRECTIONS.get(r.get('direction'),r.get('direction')),'设备':r.get('node'),
            '距断链时间估计_ms':r.get('relative_ms'),'距断链时间下界_ms':r.get('lower_ms'),'距断链时间上界_ms':r.get('upper_ms'),
            '上一同设备节点名称':prev_names.get(r['record_id']),'与上一同设备节点间隔_ms':r.get('gap_prev_same_clock_ms'),
            '原始时间戳_ns':r.get('raw_ns_text'),'断链时间戳_ns':r.get('t0_ns_text'),'序号':r.get('sequence'),
            '记录状态':cn(r.get('status')),'测时方法':{'same_206_clock':'206同设备时钟','same_213_clock':'213同设备时钟','causal_interval':'跨板因果时间区间','CLOCK_UNVERIFIED':'时间无法核验'}.get(r.get('time_method'),r.get('time_method')),
            '时钟标识':r.get('clock_id'),**raw.trace(r),
            '同步依据文件':sync['copy'] if sync else None,'下界同步原始行':r.get('sync_lower_line'),'上界同步原始行':r.get('sync_upper_line'),
            '节点代码':r['label'],'记录ID':r['record_id']})
    event_runs={r['run_id'] for r in events if r['label']=='EVENT'};event_rows=[]
    for r in events:
        if r['label']=='RUN_SUMMARY' and r['run_id'] in event_runs:continue
        lookup=lambda tag:node_map.get((r['run_id'],r.get('session_id'),r.get('event_id'),tag),{})
        fault=lookup('T0');first=lookup('T1');fifth=lookup('T_5TH');decision=lookup('T_SWITCH');reset=lookup('T_RESET')
        fraw=raw.locate(fault.get('source_file'));rr=raw.locate(first.get('source_file'))
        event_rows.append({'实验编号':r['run_id'],'事件编号':r.get('event_id'),'切换方向':DIRECTIONS.get(r.get('direction'),r.get('direction')),
            '恢复时延估计_ms':r.get('recovery_ms'),'恢复时延下界_ms':r.get('lower_ms'),'恢复时延上界_ms':r.get('upper_ms'),
            '误差半宽_ms':r.get('uncertainty_ms'),'500ms时延判定':cn(r.get('timing_status')),
            '本事件完整性':cn(r.get('communication_status')),'整轮完整性':cn(r.get('run_status')),
            '断链时间戳_ns':fault.get('raw_ns_text'),'首包接收时间戳_ns':first.get('raw_ns_text'),
            '断链设备':fault.get('node'),'首包接收设备':first.get('node'),'首包序号':r.get('first_sequence'),
            '连续5包确认':'是' if r.get('stable_five') is True else '否' if r.get('stable_five') is False else None,
            '自主决策距断链_ms':decision.get('relative_ms'),'首包到第五包间隔_ms':fifth.get('gap_prev_same_clock_ms'),
            '复位距断链_ms':reset.get('relative_ms'),'人工报告高度_m':r.get('user_reported_height_m'),'实测高度_m':r.get('measured_height_m'),
            '问题说明':explain_problems(r.get('problems')) or ('未形成切换事件' if r['label']=='RUN_SUMMARY' else None),
            '断链原始文件':fraw['copy'] if fraw else None,'断链原始行':fault.get('source_line'),
            '首包原始文件':rr['copy'] if rr else None,'首包原始行':first.get('source_line'),**raw.trace(r),'记录ID':r['record_id']})
    aggregate_rows=[];window_labels={(r['run_id'],r['mode'],r['label']):r for r in records('aggregation_labels')}
    for r in modes+windows:
        whole=r in modes
        if not whole and r.get('window_index') is None:continue  # Mode row already retains the unmeasured failure.
        measured=r.get('goodput_mbps') is not None;mode=r['mode'];rid=r['run_id']
        start_label=window_labels.get((rid,mode,mode+'_WINDOW_START'),{});end_label=window_labels.get((rid,mode,mode+'_WINDOW_END'),{})
        value_state='未测' if not measured else '实测零值' if r['goodput_mbps']==0 else '已测'
        basis=dict(r)
        if whole and measured:
            p=original_path(r.get('source_file'));rp=p.with_name('receiver_result.json') if p else None
            if rp and raw.locate(str(rp)):basis.update(source_file=str(rp),source_pointer='/window')
        matching=[x for x in windows if x['run_id']==rid and x['mode']==mode and x.get('window_index') is not None]
        frame_item=raw.locate(r.get('frames_source_file'))
        if whole:
            info=raw.runs.get(rid)
            if info:frame_item=raw.locate(str(info[1]/'receiver_cloud'/str(r.get('session_id'))/'frames.jsonl'))
        first_lines=[x['frames_first_line'] for x in matching if x.get('frames_first_line') is not None]
        last_lines=[x['frames_last_line'] for x in matching if x.get('frames_last_line') is not None]
        aggregate_rows.append({'实验编号':rid,'发送端':str(r.get('sender_clock_id') or '206').split(':',1)[0],'模式':MODES.get(mode,mode),'模式代码':mode,
            '统计层级':'整窗统计' if whole else '子窗口统计','子窗口编号':None if whole else r.get('window_index'),
            '窗口开始_s':0 if whole and measured else r.get('start_s'),
            '窗口结束_s':r.get('duration_s') if whole and measured else r.get('end_s'),
            '窗口时长_s':r.get('duration_s'),'时间中心_s':r['duration_s']/2 if whole and measured else r.get('midpoint_s'),
            '有效载荷字节':r.get('unique_bytes'),'有效吞吐_Mbps':r.get('goodput_mbps'),
            '相对单5G增益_pct':r.get('gain_vs_5g_pct') if whole else None,'相对单电台增益_pct':r.get('gain_vs_radio_pct') if whole else None,
            '数据状态':value_state if whole or measured else cn(r.get('status')),'执行状态':cn(r.get('status')),'整轮判定':cn(r.get('run_status')),
            '路径核验':r.get('path_verified'),'原始帧复核':r.get('raw_replay'),'转发证据核验':r.get('gateway_verified'),
            '开始时间戳_ns':start_label.get('raw_ns_text') if whole else r.get('raw_ns_text'),
            '结束时间戳_ns':end_label.get('raw_ns_text') if whole else r.get('end_ns_text'),
            '时钟标识':r.get('receiver_clock_id'),'缺失失败原因':r.get('missing_reason'),
            '本轮原始目录':raw.folder(rid),**raw.trace(basis),
            '原始收包文件':(frame_item or {}).get('copy'),
            '收包首行':min(first_lines) if whole and first_lines else r.get('frames_first_line'),
            '收包末行':max(last_lines) if whole and last_lines else r.get('frames_last_line'),
            '窗口有效帧数':sum(x.get('frame_count') or 0 for x in matching) if whole and frame_item else r.get('frame_count'),
            '记录ID':r['record_id']})
    aggregate_rows.sort(key=lambda r:(r['模式代码'],0 if r['统计层级']=='整窗统计' else 1,r['子窗口编号'] or 0,r['实验编号']))
    interface_rows=[]
    def interface_row(r,obs,level,index,pointer):
        source=dict(r,source_pointer=pointer)
        return {'实验编号':r['run_id'],'模式':MODES.get(r['mode'],r['mode']),'模式代码':r['mode'],
            '链路':'5G' if obs['interface']=='wwan0' else '电台' if obs['interface']=='eth1' else obs['interface'],
            '网络接口':obs['interface'],'统计层级':level,'子窗口编号':index,'实际观测时长_s':obs.get('actual_s'),
            '发送字节':obs.get('delta_tx_bytes'),'发送包数':obs.get('delta_tx_packets'),'接口发送速率_Mbps':obs.get('tx_mbps'),
            '开始时间戳_ns':'ns:'+str(obs['start_ns']) if obs.get('start_ns') is not None else None,
            '结束时间戳_ns':'ns:'+str(obs['end_ns']) if obs.get('end_ns') is not None else None,
            '相对本模式标记起点_s':None,'区间结束_s':None,'云端计划子窗_s':None,
            '时间依据':str(r.get('sender_clock_id') or '206').split(':',1)[0]+'本机计数观测区间，包含背景流量和协议开销','执行状态':cn(r.get('status')),
            '本轮原始目录':raw.folder(r['run_id']),**raw.trace(source),'记录ID':f'{r["run_id"]}:{r["mode"]}:{level}:{obs["interface"]}:{index}'}
    for r in modes:
        p=original_path(r.get('source_file'));s=read(p,{}) if p else {}
        for i,obs in enumerate(s.get('whole_case_interfaces',[])):
            interface_rows.append(interface_row(r,obs,'整次尝试',None,f'/whole_case_interfaces/{i}'))
        for i,obs in enumerate(s.get('path_and_counter_evidence',{}).get('marker_observed_interfaces',[])):
            interface_rows.append(interface_row(r,obs,'正式窗口标记区间',None,f'/path_and_counter_evidence/marker_observed_interfaces/{i}'))
    for r in records('aggregation_interfaces'):
        obs={'interface':r['interface'],'actual_s':r.get('duration_s'),'delta_tx_bytes':r.get('tx_bytes'),
             'delta_tx_packets':r.get('tx_packets'),'tx_mbps':r.get('tx_mbps'),
             'start_ns':int(r['raw_ns_text'][3:]) if r.get('raw_ns_text') else None,
             'end_ns':int(r['end_ns_text'][3:]) if r.get('end_ns_text') else None}
        row=interface_row(r,obs,'子窗口观测',r.get('window_index'),r.get('source_pointer'))
        row.update({'相对本模式标记起点_s':r.get('observed_start_s'),'区间结束_s':r.get('observed_end_s'),'云端计划子窗_s':r.get('planned_cloud_bin_s'),'记录ID':r['record_id']})
        interface_rows.append(row)
    interface_rows.sort(key=lambda r:(r['模式代码'],r['网络接口'],r['统计层级'],r['子窗口编号'] or 0,r['实验编号']))
    outputs=(event_rows,node_rows,aggregate_rows,interface_rows);counts={};hashes={}
    for name,rows in zip(FILES,outputs):
        columns=list(rows[0]) if rows else {'切换试验结果.csv':['实验编号','事件编号','恢复时延估计_ms'],
             '切换时间节点.csv':['节点名称','实验编号','距断链时间估计_ms'],
             '聚合吞吐记录.csv':['实验编号','模式','统计层级','有效吞吐_Mbps'],
             '206接口发送量.csv':['实验编号','网络接口','发送字节']}[name]
        if not rows and (Path(daily)/name).is_file():
            with (Path(daily)/name).open(encoding='utf-8-sig',newline='') as f:columns=next(csv.reader(f),columns)
        write_csv(out/name,rows,columns);counts[name]=len(rows);hashes[name]=digest(out/name)
    return {'daily_counts':counts,'daily_hashes':hashes,'daily_output':str(Path(daily).resolve()),
            'raw_copy_count':len({r['copy'] for r in raw.index['files'].values()})}
