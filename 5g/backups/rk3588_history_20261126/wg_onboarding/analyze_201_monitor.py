"""Summarize raw monitor samples and render an exportable chart without imputation."""
import argparse
import csv
import datetime
import hashlib
import json
from pathlib import Path
import statistics
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

p = argparse.ArgumentParser()
p.add_argument('run')
a = p.parse_args()
run = Path(a.run)
rows = [json.loads(line) for line in (run/'samples.jsonl').read_text(encoding='utf-8').splitlines()]
samples = [r for r in rows if r['type'] == 'sample']
start = next(r for r in rows if r['type'] == 'start')
end = next((r for r in rows if r['type'] == 'end'), None)
targets = ['47.102.118.202', '10.0.0.1', '10.0.0.4']
labels = ['5G → 云服务器公网', 'WG → 云服务器', 'WG → 206']
colors = ['#2563eb', '#059669', '#e08224']
summary = {'samples': len(samples), 'completed': end is not None,
           'duration_s': end['elapsed_s'] if end else None,
           'start_utc': start['utc'], 'end_utc': end['utc'] if end else None,
           'routes_unchanged': end['routes_unchanged'] if end else None,
           'dialer_active_samples': sum(s['dialer']['out'] == 'active' for s in samples),
           'wg_active_samples': sum(s['wg_service']['out'] == 'active' for s in samples),
           'wwan_addresses': sorted(set(s['wwan_address']['out'] for s in samples)),
           'targets': {}, 'rate_meaning': 'Observed wwan0 total traffic, including probes/background traffic; not link capacity or dedicated throughput.'}
times = np.array([s['elapsed_s']/60 for s in samples])
for target in targets:
    results = [next(x for x in s['pings'] if x['target'] == target) for s in samples]
    good = [x['rtt_ms'] for x in results if x['rc'] == 0 and x['rtt_ms'] is not None]
    summary['targets'][target] = {'sent': len(results), 'received': len(good),
        'loss_percent': 100*(len(results)-len(good))/len(results),
        'rtt_avg_ms': statistics.mean(good) if good else None,
        'rtt_p95_ms': float(np.percentile(good,95)) if good else None,
        'rtt_max_ms': max(good) if good else None}
stats = [s['wwan_stats'] for s in samples]
rates = {}
for direction in ('rx','tx'):
    key = direction+'_bytes'
    rates[direction] = [None]
    for i in range(1,len(samples)):
        now, before = stats[i][key],stats[i-1][key]
        dt = samples[i]['elapsed_s']-samples[i-1]['elapsed_s']
        rates[direction].append((now-before)*8/dt/1000 if now is not None and before is not None and now>=before and dt>0 else None)
    valid = [v for v in rates[direction] if v is not None]
    summary[direction+'_observed_peak_kbps'] = max(valid) if valid else None
    summary[direction+'_bytes_delta'] = stats[-1][key]-stats[0][key] if all(x is not None for x in [stats[-1][key],stats[0][key]]) else None
for key in ('rx_errors','tx_errors','rx_dropped','tx_dropped'):
    vals = [s[key] for s in stats]
    summary[key+'_delta'] = vals[-1]-vals[0] if vals[0] is not None and vals[-1] is not None else None
with (run/'summary.json').open('x',encoding='utf-8') as f:
    json.dump(summary,f,ensure_ascii=False,indent=2)
with (run/'samples.csv').open('x',newline='',encoding='utf-8-sig') as f:
    writer = csv.writer(f)
    writer.writerow(['utc','elapsed_s','dialer','wg_service',*['rtt_ms_'+t for t in targets],'rx_kbps_observed','tx_kbps_observed','rx_errors','tx_errors'])
    for i,s in enumerate(samples):
        writer.writerow([s['utc'],s['elapsed_s'],s['dialer']['out'],s['wg_service']['out'],*[next(x['rtt_ms'] for x in s['pings'] if x['target']==t) for t in targets],rates['rx'][i],rates['tx'][i],stats[i]['rx_errors'],stats[i]['tx_errors']])

plt.rcParams.update({'font.sans-serif':['Microsoft YaHei'],'axes.unicode_minus':False,'font.size':11,'axes.spines.top':False,'axes.spines.right':False})
fig,axes=plt.subplots(4,1,figsize=(13,12),sharex=True,gridspec_kw={'height_ratios':[2.3,1.25,1.6,1.1]})
fig.patch.set_facecolor('#f7f9fc')
for ax in axes:
    ax.set_facecolor('white');ax.grid(alpha=.18)
for target,label,color in zip(targets,labels,colors):
    values=[next(x['rtt_ms'] for x in s['pings'] if x['target']==target) for s in samples]
    axes[0].plot(times,[np.nan if v is None else v for v in values],label=label,color=color,lw=1.5,marker='.',ms=3)
axes[0].set_ylabel('Ping RTT（ms）');axes[0].legend(loc='upper right',ncol=3,fontsize=9)
axes[0].set_title('延迟：无回包处留空，不补零',loc='left',fontsize=12)
for index,(target,label,color) in enumerate(zip(targets,labels,colors)):
    flags=np.array([next(x['rc']==0 and x['rtt_ms'] is not None for x in s['pings'] if x['target']==target) for s in samples])
    axes[1].scatter(times[flags],np.repeat(index,flags.sum()),c=color,s=14,marker='s')
    axes[1].scatter(times[~flags],np.repeat(index,(~flags).sum()),c='#dc3545',s=16,marker='x')
axes[1].set_yticks(range(3),labels);axes[1].set_ylim(-.6,2.6)
axes[1].set_title('逐次回包：彩色方块 = 收到，红叉 = 未收到',loc='left',fontsize=12)
axes[2].plot(times,rates['rx'],color='#2563eb',label='接收')
axes[2].plot(times,rates['tx'],color='#e08224',label='发送')
axes[2].set_ylabel('实际流量（kbit/s）');axes[2].legend(loc='upper right')
axes[2].set_title('wwan0 网卡计数差分：含探测与后台流量，不是带宽上限',loc='left',fontsize=12)
base=stats[0]['rx_errors']
axes[3].step(times,[s['rx_errors']-base if s['rx_errors'] is not None and base is not None else np.nan for s in stats],where='post',color='#dc3545')
axes[3].set_ylabel('累计接收错误增量');axes[3].set_xlabel('检测经过时间（分钟）')
local=datetime.datetime.fromisoformat(start['utc']).astimezone(datetime.timezone(datetime.timedelta(hours=8)))
fig.suptitle('.201 5G / WireGuard 连续10分钟检测\n'+local.strftime('%Y-%m-%d %H:%M:%S')+' 开始（北京时间）',fontsize=19,fontweight='bold',y=.99)
fig.tight_layout(rect=[0,.015,1,.95],h_pad=2)
fig.savefig(run/'monitor_chart.png',dpi=160)
fig.savefig(run/'monitor_chart.pdf')
plt.close(fig)
table='\n'.join('| '+label+' | '+str(summary['targets'][target]['received'])+'/'+str(summary['targets'][target]['sent'])+' | '+str(round(summary['targets'][target]['loss_percent'],2))+'% | '+str(round(summary['targets'][target]['rtt_avg_ms'],3) if summary['targets'][target]['rtt_avg_ms'] is not None else '无回包')+' |' for target,label in zip(targets,labels))
report=f'''# .201连续10分钟5G通道检测

开始：{local.isoformat()}。样本数：{len(samples)}；完整结束：{end is not None}；实际时长：{summary['duration_s']}秒。

| 路径 | 收到/发送 | 丢包率 | 平均RTT ms |
| --- | --- | --- | --- |
{table}

拨号active样本：{summary['dialer_active_samples']}/{len(samples)}；WG active样本：{summary['wg_active_samples']}/{len(samples)}。路由前后相同：{summary['routes_unchanged']}。

接收错误计数增量：{summary['rx_errors_delta']}；发送错误增量：{summary['tx_errors_delta']}。错误计数不等于本次Ping丢包率，也不能单凭该数唯一定位根因。

图中流量是wwan0全接口字节计数按实际采样间隔差分，含本次探测和其他后台流量。没有运行饱和带宽测试；不能据此判断链路最大带宽。以5秒间隔发送小包，不能排除采样间隙的短暂故障或代表长期可靠性。

![检测曲线](monitor_chart.png)

原始数据samples.jsonl、可读表格samples.csv、汇总summary.json、SSH状态transport.json及执行源码同时保存。未改路由/APN/WG配置，没有重启拨号、模块或整板，没有登录VPS或206。到206的结果只表示201发起的路径探测，不能唯一定位对端/转发故障。
'''
(run/'RESULTS.md').write_text(report,encoding='utf-8')
files=[p for p in run.iterdir() if p.is_file()]
manifest=[{'path':p.name,'sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for p in sorted(files)]
(run/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
print(json.dumps(summary,ensure_ascii=False,indent=2))
