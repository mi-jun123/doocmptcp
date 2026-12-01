"""Analyze immutable packet/probe evidence and create scientific PNG/PDF/HTML plots."""
import argparse
from collections import Counter
import csv
import datetime
import hashlib
import json
import math
from pathlib import Path
import re

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.font_manager import FontProperties
import plotly.graph_objects as go
from plotly.subplots import make_subplots


def read(path):return [json.loads(s) for s in path.read_text(encoding='utf-8').splitlines() if s.strip()]
def summary(values):
    return {k:float(v) for k,v in zip(('count','mean','median','p95','p99','max'),
            (len(values),np.mean(values),np.median(values),np.percentile(values,95),np.percentile(values,99),max(values)))} if values else None
def csv_save(path,rows):
    if not rows:return
    with path.open('x',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
def longest_missing(seqs,confirmed):
    best=current=0
    for seq in sorted(seqs):
        current=current+1 if seq not in confirmed else 0;best=max(best,current)
    return best
def pct(a,b):return 100*a/b if b else None


def direction(sender,receiver):
    start=next(r for r in sender if r['kind']=='start')['business_start']
    tx={r['seq']:r for r in sender if r['kind']=='tx_data'}
    rx={r['seq']:r for r in receiver if r['kind']=='rx_data' and not r['duplicate']}
    ack={r['seq']:r for r in sender if r['kind']=='rx_ack'}
    for r in ack.values():
        if abs((r['received_at']-r['sent_at'])*1000-r['rtt_ms'])>1e-7:raise ValueError('RTT raw timestamp mismatch')
    sent=set(tx);delivered=sent&set(rx);confirmed=sent&set(ack)
    values=[r['rtt_ms'] for r in sorted(ack.values(),key=lambda r:r['received_at']) if r['seq'] in sent]
    result=dict(sent=len(sent),peer_delivered=len(delivered),confirmed=len(confirmed),
                forward_loss=len(sent-delivered),forward_loss_percent=pct(len(sent-delivered),len(sent)),
                ack_unconfirmed=len(sent-confirmed),ack_unconfirmed_percent=pct(len(sent-confirmed),len(sent)),
                orphan_peer_sequences=len(set(rx)-sent),rtt_ms=summary(values),
                jitter_mean_abs_successive_rtt_ms=float(np.mean(np.abs(np.diff(values)))) if len(values)>1 else None,
                maximum_consecutive_unconfirmed=longest_missing(sent,confirmed),
                duplicate_received=sum(r['kind']=='rx_data' and r.get('duplicate',False) for r in receiver),
                reordered_received=sum(r['kind']=='rx_data' and r.get('reordered',False) for r in receiver))
    times=[r['received_at'] for r in sorted(ack.values(),key=lambda r:r['received_at'])]
    result['maximum_ack_gap_ms']=max(np.diff(times))*1000 if len(times)>1 else None
    stages=[]
    for phase,(a,b,rate) in enumerate(((0,150,100000),(150,300,250000),(300,450,1000000),(450,600,250000))):
        selected={s for s,r in tx.items() if r['phase']==phase};ok=selected&delivered;confirmed_phase=selected&confirmed
        rtts=[ack[s]['rtt_ms'] for s in confirmed_phase]
        stages.append(dict(phase=phase+1,start_s=a,end_s=b,target_kbps=rate/1000,sent=len(selected),delivered=len(ok),
                           confirmed=len(confirmed_phase),forward_loss_percent=pct(len(selected-ok),len(selected)),
                           ack_unconfirmed_percent=pct(len(selected-confirmed_phase),len(selected)),
                           tx_payload_kbps=sum(tx[s]['payload_bytes'] for s in selected)*8/(b-a)/1000,
                           delivered_payload_kbps=sum(tx[s]['payload_bytes'] for s in ok)*8/(b-a)/1000,
                           rtt_mean_ms=float(np.mean(rtts)) if rtts else None,rtt_p95_ms=float(np.percentile(rtts,95)) if rtts else None,
                           rtt_max_ms=max(rtts) if rtts else None))
    bins=[]
    for i in range(120):
        selected={s for s,r in tx.items() if i*5<=r['sent_at']-start<(i+1)*5}
        ok=selected&delivered;confirmed_bin=selected&confirmed;rtts=[ack[s]['rtt_ms'] for s in confirmed_bin]
        bins.append(dict(elapsed_s=i*5+2.5,sent=len(selected),delivered=len(ok),confirmed=len(confirmed_bin),
                         forward_loss_percent=pct(len(selected-ok),len(selected)),ack_unconfirmed_percent=pct(len(selected-confirmed_bin),len(selected)),
                         delivered_payload_kbps=sum(tx[s]['payload_bytes'] for s in ok)*8/5/1000,
                         tx_payload_kbps=sum(tx[s]['payload_bytes'] for s in selected)*8/5/1000,
                         rtt_median_ms=float(np.median(rtts)) if rtts else None,rtt_p95_ms=float(np.percentile(rtts,95)) if rtts else None,
                         rtt_max_ms=max(rtts) if rtts else None))
    return result,stages,bins


def analyze(folder):
    plan=json.loads((folder/'run_plan.json').read_text(encoding='utf-8'))
    logs={r:read(folder/'raw'/r/'radio_events.jsonl') for r in ('client','peer')}
    stats={r:read(folder/'raw'/r/'radio_stats.jsonl') for r in logs}
    stops={r:json.loads((folder/'raw'/r/'radio_summary.json').read_text(encoding='utf-8')) for r in logs}
    cell=read(folder/'raw/peer/cellular.jsonl');samples=[r for r in cell if r['kind']=='sample']
    cellstop=next(r for r in cell if r['kind']=='stop')
    final=json.loads((folder/'final_state.json').read_text(encoding='utf-8'))
    issues=list(final['issues']);result=dict(run_id=plan['run_id'],radio={},cellular={},phase_comparison=[],network_configuration_changed=False,switching_test=False)
    for role in logs:
        if stops[role]['status']!='DURATION_COMPLETE' or stops[role]['business_duration_s']<599.9:issues.append(role+': radio duration incomplete')
        if not all(final['roles'].get(role,{}).get(k) for k in ('routes_unchanged','eth0_unchanged','radio_port_released','no_workers')):issues.append(role+': final verification incomplete')
    if cellstop['status']!='DURATION_COMPLETE' or cellstop['elapsed_s']<599.9:issues.append('Cellular observation incomplete')
    series={}
    for role,other,label in (('client','peer','206_to_201'),('peer','client','201_to_206')):
        totals,stages,bins=direction(logs[role],logs[other]);result['radio'][label]=totals
        result['phase_comparison'] += [dict(direction=label,**s) for s in stages]
        series[label]=bins;csv_save(folder/(label+'_5s.csv'),bins)
        if totals['orphan_peer_sequences']:issues.append(label+': peer sequences absent from sender log')
    csv_save(folder/'radio_phases.csv',result['phase_comparison'])
    for role in logs:
        result['radio'][role+'_runtime']=dict(status=stops[role]['status'],business_duration_s=stops[role]['business_duration_s'],
            counters=stops[role]['counters'],socket_bindings=sum(r['kind']=='socket_bound' for r in logs[role]),
            interface_disappearances=sum(r['kind']=='interface_disappeared' for r in logs[role]))
    protocols={}
    for index,label in enumerate(('public_vps','public_223','wg_server')):
        rows=[r['pings'][index] for r in samples];rtts=[r['rtt_ms'] for r in rows if r['success'] and r['rtt_ms'] is not None]
        protocols[label]=dict(tests=len(rows),success=sum(r['success'] for r in rows),rtt_ms=summary(rtts))
    for target in ('112.4.12.200','112.4.1.36','223.5.5.5'):
        rows=[x for r in samples for x in r['dns'] if x['target']==target]
        protocols['dns_'+target]=dict(tests=len(rows),success=sum(x['success'] for x in rows),elapsed_ms=summary([x['elapsed_ms'] for x in rows if x['success']]))
    tcps=[r['tcp'] for r in samples if r['tcp'] is not None]
    protocols['tcp_223_443']=dict(tests=len(tcps),success=sum(r['success'] for r in tcps),elapsed_ms=summary([r['elapsed_ms'] for r in tcps if r['success']]))
    https=[]
    for r in samples:
        if 'https_default_resolver' not in r:continue
        raw=r['https_default_resolver'];codes=re.findall(r'HTTP/[\d.]+\s+(\d{3})',raw['stdout'])
        code=int(codes[-1]) if codes else None
        https.append(dict(elapsed_s=r['elapsed_s'],exit=raw['exit'],http_status=code,success=raw['exit']==0 and code is not None and 200<=code<400))
    protocols['https_default_resolver']=dict(tests=len(https),success=sum(r['success'] for r in https),http_statuses=[r['http_status'] for r in https])
    supplement=[];supplement_coverage=None
    supplemental=folder/'https_supplement/samples.jsonl'
    if supplemental.exists():
        rows=read(supplemental)
        initial=next((r for r in rows if r['kind']=='start'),None)
        stop=next((r for r in rows if r['kind']=='stop'),None)
        origin=next(r for r in cell if r['kind']=='start')['business_start']
        for row in rows:
            if row['kind']!='probe':continue
            raw=row['https'];codes=re.findall(r'HTTP/[\d.]+\s+(\d{3})',raw['stdout']) if raw else []
            code=int(codes[-1]) if codes else None
            supplement.append(dict(elapsed_s=row['t']-origin,http_status=code,success=bool(raw and raw['exit']==0 and code is not None and 200<=code<400)))
        supplement_coverage=dict(start_offset_s=initial['t']-origin if initial else None,duration_s=stop['duration_s'] if stop else None,full_600_seconds=False)
        protocols['https_explicit_dns_supplement']=dict(tests=len(supplement),success=sum(r['success'] for r in supplement),http_statuses=[r['http_status'] for r in supplement],coverage=supplement_coverage)
    addresses=[];routes=[];service_bad=[];handshake_age=[]
    for r in samples:
        try:
            address=json.loads(r['wwan_address']['stdout']);addresses += [a['local'] for i in address for a in i.get('addr_info',[]) if a['family']=='inet']
            routes += [x.get('dev') for x in json.loads(r['endpoint_route']['stdout'])]
        except (ValueError,KeyError):pass
        if r['services']['exit']!=0 or r['services']['stdout'].splitlines()!=['active','active']:service_bad.append(r['elapsed_s'])
        try:
            ts=int(r['handshakes']['stdout'].split()[1]);wall=datetime.datetime.fromisoformat(r['utc']).timestamp()
            handshake_age.append(dict(elapsed_s=r['elapsed_s'],age_s=max(0,wall-ts) if ts else None))
        except (ValueError,IndexError):handshake_age.append(dict(elapsed_s=r['elapsed_s'],age_s=None))
    rfrows=[]
    for r in read(folder/'raw/peer/radio_frequency.jsonl'):
        values=dict(elapsed_s=r['elapsed_s'],rsrp_dbm=None,rsrq_db=None,sinr_db=None,registered=None,attached=None,modem_ipv4=None,tty_restored='TTY_RESTORED True' in r['raw']['stdout'])
        for line in r['raw']['stdout'].splitlines():
            try:q=json.loads(line)
            except ValueError:continue
            raw=q.get('raw','')
            if q.get('command')=='AT+QENG="servingcell"':
                match=re.search(r'\+QENG:\s*([^\r\n]+)',raw)
                if match:
                    fields=next(csv.reader([match.group(1)],skipinitialspace=True))
                    if len(fields)>14 and fields[2]=='NR5G-SA':
                        try:values.update(rsrp_dbm=float(fields[12]),rsrq_db=float(fields[13]),sinr_db=float(fields[14]))
                        except ValueError:pass
            if q.get('command')=='AT+C5GREG?':
                m=re.search(r'\+C5GREG:\s*\d+,\s*(\d+)',raw);values['registered']=int(m.group(1)) if m else None
            if q.get('command')=='AT+CGATT?':
                m=re.search(r'\+CGATT:\s*(\d+)',raw);values['attached']=int(m.group(1)) if m else None
            if q.get('command')=='AT+CGPADDR':
                m=re.search(r'\+CGPADDR:\s*1,\s*"([^"]+)"',raw);values['modem_ipv4']=m.group(1) if m else None
        rfrows.append(values)
    csv_save(folder/'cellular_rf.csv',rfrows)
    interface_delta={};error_series={}
    for role in logs:
        before=json.loads((folder/(role+'_before.json')).read_text(encoding='utf-8'))['interface_counters']
        after=json.loads((folder/(role+'_after.json')).read_text(encoding='utf-8'))['interface_counters']
        interface_delta[role]={}
        for iface in ('eth0','eth1','wwan0','wg0'):
            interface_delta[role][iface]={}
            for key in before[iface]:
                a,b=before[iface][key],after[iface][key]
                interface_delta[role][iface][key]=b-a if a is not None and b is not None and b>=a else None
        error_series[role]=[dict(elapsed_s=r['elapsed_s'],**{key:(r['interface_counters']['wwan0'].get(key)-before['wwan0'][key]) if r['interface_counters']['wwan0'].get(key) is not None and before['wwan0'].get(key) is not None and r['interface_counters']['wwan0'][key]>=before['wwan0'][key] else None for key in ('rx_errors','tx_errors','rx_dropped','tx_dropped')}) for r in stats[role]]
    result['interface_counter_delta']=interface_delta
    result['cellular']=dict(duration_s=cellstop['elapsed_s'],samples=len(samples),protocols=protocols,wwan_addresses=sorted(set(addresses)),
                            endpoint_route_devices=sorted(set(routes),key=str),nonactive_service_samples=service_bad,rf_samples=len(rfrows),
                            rf_tty_all_restored=all(r['tty_restored'] for r in rfrows),rf_rows=rfrows)
    result['host_observation']={}
    host_rows=[]
    for role,rows in stats.items():
        cpu=[r['host_cpu_percent'] for r in rows if r['host_cpu_percent'] is not None]
        memory=[r['memory_available_kb'] for r in rows if r.get('memory_available_kb') is not None]
        result['host_observation'][role]=dict(cpu_percent=summary(cpu),minimum_mem_available_mib=min(memory)/1024 if memory else None,
                                             samples=len(rows),scope='whole host, not process-exclusive')
        host_rows += [dict(role=role,elapsed_s=r['elapsed_s'],cpu_percent=r['host_cpu_percent'],memory_available_mib=r.get('memory_available_kb')/1024 if r.get('memory_available_kb') is not None else None,load1=r['loadavg'][0],radio_ifindex=r['ifindex']) for r in rows]
    csv_save(folder/'host_samples.csv',host_rows)
    result['issues']=issues;result['status']='COMPLETE_OBSERVATION' if not issues else 'INCOMPLETE_OR_VERIFICATION_ISSUE'
    flat=[]
    for r,h in zip(samples,handshake_age):
        flat.append(dict(elapsed_s=r['elapsed_s'],utc=r['utc'],vps_ok=r['pings'][0]['success'],vps_rtt_ms=r['pings'][0]['rtt_ms'],
                         public223_ok=r['pings'][1]['success'],public223_rtt_ms=r['pings'][1]['rtt_ms'],wg_ok=r['pings'][2]['success'],wg_rtt_ms=r['pings'][2]['rtt_ms'],
                         handshake_age_s=h['age_s'],dns_successes=sum(d['success'] for d in r['dns']) if r['dns'] else None,
                         tcp_ok=r['tcp']['success'] if r['tcp'] else None))
    csv_save(folder/'cellular_samples.csv',flat)
    (folder/'summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    plots(folder,result,series,flat,stats,error_series,rfrows,https)
    report(folder,result,stops,cell)
    return result


def plots(folder,result,series,cell,stats,errors,rf,https):
    font=FontProperties(fname='C:/Windows/Fonts/msyh.ttc')
    plt.rcParams.update({'font.family':font.get_name(),'axes.unicode_minus':False,'font.size':10,'figure.dpi':130})
    colors=['#2066a8','#db7433']
    fig,axes=plt.subplots(2,2,figsize=(14,8),layout='constrained')
    titles=['往返RTT：每5秒P95与最大值','端到端交付丢失率：按发送时间归组','有效载荷交付速率','未在2秒内收到ACK的比例']
    fields=['rtt_p95_ms','forward_loss_percent','delivered_payload_kbps','ack_unconfirmed_percent'];units=['ms','%','kbit/s','%']
    interactive=make_subplots(rows=2,cols=2,subplot_titles=titles,vertical_spacing=.13,horizontal_spacing=.1)
    for j,(ax,title,field,unit) in enumerate(zip(axes.flat,titles,fields,units)):
        for i,(key,label) in enumerate((('206_to_201','206→201'),('201_to_206','201→206'))):
            rows=series[key];x=[r['elapsed_s'] for r in rows];y=[r[field] if r[field] is not None else np.nan for r in rows]
            ax.plot(x,y,color=colors[i],label=label+(' P95' if j==0 else ''),lw=1.5)
            interactive.add_trace(go.Scatter(x=x,y=[r[field] for r in rows],name=label,legendgroup=key,showlegend=j==0,line=dict(color=colors[i]),connectgaps=False),j//2+1,j%2+1)
            if j==0:
                maxima=[r['rtt_max_ms'] for r in rows]
                ax.plot(x,maxima,color=colors[i],ls='--',alpha=.5,lw=1,label=label+' 最大')
                interactive.add_trace(go.Scatter(x=x,y=maxima,name=label+' 最大RTT',legendgroup=key,line=dict(color=colors[i],dash='dash',width=1),connectgaps=False),1,1)
        if j in (1,3):
            maximum=max((r[field] or 0) for rows in series.values() for r in rows)
            ax.set_ylim(0,max(1,maximum*1.1))
            if maximum==0:ax.text(.5,.85,'两方向均为0%',ha='center',transform=ax.transAxes)
            interactive.update_yaxes(range=[0,max(1,maximum*1.1)],row=j//2+1,col=j%2+1)
        if j==2:
            ax.plot([0,150,150,300,300,450,450,600],[100,100,250,250,1000,1000,250,250],color='#777777',ls='--',lw=1,label='每方向目标')
        for a,b,rate in ((0,150,100),(150,300,250),(300,450,1000),(450,600,250)):
            ax.axvspan(a,b,color='#888888',alpha=.035 if a in (0,300) else 0)
            if a:ax.axvline(a,color='#bbbbbb',lw=.7,ls=':')
        ax.set(title=title,xlabel='各发送端业务开始后 / s',ylabel=unit,xlim=(0,600));ax.grid(alpha=.2);ax.legend()
        interactive.update_xaxes(title_text='业务开始后 / s',range=[0,600],row=j//2+1,col=j%2+1)
        interactive.update_yaxes(title_text=unit,row=j//2+1,col=j%2+1)
    fig.suptitle('206与201 电台双向业务：10分钟分段负载（每方向100 / 250 / 1000 / 250 kbit/s）',fontsize=15)
    fig.savefig(folder/'radio_10min.png');fig.savefig(folder/'radio_10min.pdf');plt.close(fig)
    interactive.update_layout(height=850,title='电台双向业务｜各阶段150秒；时延为本板RTT',hovermode='x unified',template='plotly_white',margin=dict(t=95))
    radio_html=interactive.to_html(full_html=False,include_plotlyjs=True)
    fig,axes=plt.subplots(2,2,figsize=(14,8),layout='constrained')
    cfig=make_subplots(rows=2,cols=2,specs=[[{},{}],[{'secondary_y':True},{}]],subplot_titles=['201公网/WG往返RTT','201wwan0累计接收错误','NR5G-SA射频采样','DNS/TCP/HTTPS测试结果'],vertical_spacing=.14,horizontal_spacing=.12)
    ax=axes[0,0]
    for field,label,color in [('vps_rtt_ms','公网VPS','#2066a8'),('public223_rtt_ms','223.5.5.5','#479267'),('wg_rtt_ms','WG服务器','#9262a9')]:
        x=[r['elapsed_s'] for r in cell];y=[r[field] for r in cell]
        ax.plot(x,[v if v is not None else np.nan for v in y],label=label,color=color,lw=1.2)
        cfig.add_trace(go.Scatter(x=x,y=y,name=label,connectgaps=False,line=dict(color=color)),1,1)
    ax.set(title='201公网/WG往返RTT（丢失处留空）',ylabel='ms');ax.legend()
    e=errors['peer'];x=[r['elapsed_s'] for r in e];y=[r['rx_errors'] for r in e]
    axes[0,1].plot(x,[v if v is not None else np.nan for v in y],color='#c84742',label='rx_errors增量')
    axes[0,1].set(title='201 wwan0累计接收错误',ylabel='计数增量');axes[0,1].legend()
    cfig.add_trace(go.Scatter(x=x,y=y,name='wwan0 rx_errors增量',line=dict(color='#c84742')),1,2)
    x=[r['elapsed_s'] for r in rf]
    axes[1,0].plot(x,[r['rsrp_dbm'] if r['rsrp_dbm'] is not None else np.nan for r in rf],marker='o',label='RSRP / dBm',color='#2066a8')
    second=axes[1,0].twinx();second.plot(x,[r['sinr_db'] if r['sinr_db'] is not None else np.nan for r in rf],marker='s',ls='--',color='#db7433',label='SINR / dB')
    axes[1,0].set(title='NR5G-SA射频采样（每60秒）',ylabel='RSRP / dBm');second.set_ylabel('SINR / dB')
    axes[1,0].set_ylim(-100,-60);second.set_ylim(0,35)
    axes[1,0].legend(loc='upper left');second.legend(loc='upper right')
    cfig.add_trace(go.Scatter(x=x,y=[r['rsrp_dbm'] for r in rf],name='RSRP / dBm',mode='lines+markers',line=dict(color='#2066a8')),2,1,secondary_y=False)
    cfig.add_trace(go.Scatter(x=x,y=[r['sinr_db'] for r in rf],name='SINR / dB',mode='lines+markers',line=dict(color='#db7433',dash='dash')),2,1,secondary_y=True)
    keys=[k for k in result['cellular']['protocols'] if k.startswith('dns_')]+['tcp_223_443','https_default_resolver']
    labels=['DNS移动1','DNS移动2','DNS223','TCP443','HTTPS默认解析']
    if 'https_explicit_dns_supplement' in result['cellular']['protocols']:
        keys+=['https_explicit_dns_supplement'];labels+=['HTTPS显式DNS*']
    rates=[100*result['cellular']['protocols'][k]['success']/result['cellular']['protocols'][k]['tests'] if result['cellular']['protocols'][k]['tests'] else np.nan for k in keys]
    bars=axes[1,1].bar(labels,rates,color='#479267',width=.6)
    for bar,key,value in zip(bars,keys,rates):
        d=result['cellular']['protocols'][key];axes[1,1].text(bar.get_x()+bar.get_width()/2,0 if math.isnan(value) else value+2,f"{d['success']}/{d['tests']}",ha='center',fontsize=9)
    axes[1,1].set(title='数据探测成功率（分母为实际次数）',ylabel='%',ylim=(0,115));axes[1,1].tick_params(axis='x',rotation=12)
    cfig.add_trace(go.Bar(x=labels,y=[None if math.isnan(x) else x for x in rates],text=[f"{result['cellular']['protocols'][k]['success']}/{result['cellular']['protocols'][k]['tests']}" if rate else '' for k,rate in zip(keys,rates)],textposition='outside',cliponaxis=False,marker_color='#479267',name='探测成功率'),2,2)
    for label,key,rate in zip(labels,keys,rates):
        if rate==0:
            d=result['cellular']['protocols'][key]
            cfig.add_annotation(x=label,y=2,text=f"{d['success']}/{d['tests']}",showarrow=False,row=2,col=2)
    for ax in axes.flat:ax.grid(alpha=.2,axis='y')
    for ax in (axes[0,0],axes[0,1],axes[1,0]):ax.set_xlabel('201观察开始后 / s');ax.set_xlim(0,600)
    fig.suptitle('201独立5G数据通路：10分钟观测（与电台业务同时进行）',fontsize=15)
    fig.savefig(folder/'cellular_10min.png');fig.savefig(folder/'cellular_10min.pdf');plt.close(fig)
    cfig.update_layout(height=850,title='201蜂窝网络｜ICMP / DNS / TCP / HTTPS / 网卡错误 / RF',hovermode='closest',template='plotly_white',margin=dict(t=95))
    cfig.update_yaxes(title_text='ms',row=1,col=1);cfig.update_yaxes(title_text='rx_errors增量',row=1,col=2);cfig.update_yaxes(title_text='RSRP / dBm',row=2,col=1);cfig.update_yaxes(title_text='%',range=[0,110],row=2,col=2)
    cfig.update_yaxes(range=[-100,-60],row=2,col=1,secondary_y=False);cfig.update_yaxes(title_text='SINR / dB',range=[0,35],row=2,col=1,secondary_y=True)
    cfig.update_xaxes(tickangle=-20,row=2,col=2)
    fig,axes=plt.subplots(1,2,figsize=(14,4),layout='constrained')
    hostfig=make_subplots(rows=1,cols=2,subplot_titles=['整机CPU采样','可用内存'])
    for i,(role,label) in enumerate((('client','206'),('peer','201'))):
        rows=stats[role];x=[r['elapsed_s'] for r in rows]
        cpu=[r['host_cpu_percent'] for r in rows];memory=[r.get('memory_available_kb')/1024 if r.get('memory_available_kb') is not None else None for r in rows]
        axes[0].plot(x,[v if v is not None else np.nan for v in cpu],color=colors[i],label=label)
        axes[1].plot(x,[v if v is not None else np.nan for v in memory],color=colors[i],label=label)
        hostfig.add_trace(go.Scatter(x=x,y=cpu,name=label,legendgroup=role,line=dict(color=colors[i])),1,1)
        hostfig.add_trace(go.Scatter(x=x,y=memory,name=label,legendgroup=role,showlegend=False,line=dict(color=colors[i])),1,2)
    for ax in axes:ax.grid(alpha=.2);ax.set_xlabel('本板业务开始后 / s');ax.set_xlim(0,600);ax.legend()
    axes[0].set(title='整机CPU利用率（包含其他系统任务）',ylabel='%');axes[1].set(title='整机可用内存',ylabel='MiB')
    fig.savefig(folder/'host_10min.png');fig.savefig(folder/'host_10min.pdf');plt.close(fig)
    hostfig.update_layout(height=420,title='两板运行状态｜非单进程独占统计',template='plotly_white')
    html='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>10分钟联合通信测试</title><body style="font-family:system-ui,sans-serif;margin:20px"><h1>10分钟联合通信测试</h1><p>合成电台业务与201蜂窝网络独立观测；可缩放、悬停查看。无换路操作，不报告跨板单向时延；接口流量不等于链路容量。HTTPS显式DNS*仅为后半程补充样本，不覆盖完整600秒。</p>'+radio_html+cfig.to_html(full_html=False,include_plotlyjs=False)+hostfig.to_html(full_html=False,include_plotlyjs=False)+'</body></html>'
    (folder/'dashboard.html').write_text(html,encoding='utf-8')


def report(folder,result,stops,cell):
    lines=['# 206↔201电台通信与201独立5G：10分钟联合观测','',f"执行完整性：`{result['status']}`。",'',
           '按用户要求，电台通信不依赖5G/WG；201另做独立蜂窝探测。没有切换、断链注入、服务启停或网络配置写入。完整执行只表示测量及收尾完整，不等于零丢包、无错误或长期可靠性。','',
           '| 电台方向 | 成功发送 | 对端唯一交付 | 有效ACK | 前向丢失 | RTT均值 / P95 / 最大 ms |', '|---|---:|---:|---:|---:|---|']
    for label,title in [('206_to_201','206→201'),('201_to_206','201→206')]:
        d=result['radio'][label];r=d['rtt_ms']
        fmt=f"{r['mean']:.3f} / {r['p95']:.3f} / {r['max']:.3f}" if r else '无有效回包'
        loss=f"{d['forward_loss']}（{d['forward_loss_percent']:.4f}%）" if d['forward_loss_percent'] is not None else '无成功发送'
        lines.append(f"| {title} | {d['sent']} | {d['peer_delivered']} | {d['confirmed']} | {loss} | {fmt} |")
    lines+=['','四阶段各150秒，每方向目标载荷码率依次100、250、1000、250 kbit/s，载荷1000 B。调度不补发追赶突发，实际发送速率见radio_phases.csv，不能把目标码率当作实测吞吐或链路容量。双向同时发送，ACK和协议头另外占用带宽。','',
            '| 阶段 | 方向 | 实际发送载荷 kbit/s | 交付载荷 kbit/s | 前向丢失 % | RTT P95 ms |','|---|---|---:|---:|---:|---:|']
    for s in result['phase_comparison']:
        loss=f"{s['forward_loss_percent']:.4f}" if s['forward_loss_percent'] is not None else 'null'
        rtt=f"{s['rtt_p95_ms']:.3f}" if s['rtt_p95_ms'] is not None else 'null'
        lines.append(f"| {s['phase']} | {s['direction']} | {s['tx_payload_kbps']:.3f} | {s['delivered_payload_kbps']:.3f} | {loss} | {rtt} |")
    lines+=['','前向丢失由本端成功发送序号与对端唯一接收序号求差；ACK未确认比例另算，截止为本端2秒。两者不混用。时延均为各发送端本板往返RTT；抖动定义为按回包到达顺序相邻RTT差的绝对值均值。5秒时序按发送阶段/发送时间归组，跨板只按session/seq关联，不减两板monotonic时间。回包间隔含正常发包周期。','',
            '| 201独立5G检查 | 成功 / 实测次数 | RTT或连接均值 ms |','|---|---:|---:|']
    for key,d in result['cellular']['protocols'].items():
        stat=d.get('rtt_ms') or d.get('elapsed_ms');mean=f"{stat['mean']:.3f}" if stat else '—'
        lines.append(f"| {key} | {d['success']} / {d['tests']} | {mean} |")
    cellular=result['cellular']
    errors=result['interface_counter_delta']['peer']['wwan0']
    lines+=['',f"201实际观察{cellular['duration_s']:.3f}秒，采得{cellular['samples']}组；地址{cellular['wwan_addresses']}，Endpoint路由设备{cellular['endpoint_route_devices']}；服务非active样本{len(cellular['nonactive_service_samples'])}组。",'',
            '201 wwan0接口累计增量：'+json.dumps(errors,ensure_ascii=False)+'。这些计数包含探测及后台流量，不是容量；rx_errors不等于本实验ICMP丢包，负向/重置计数记null而不填零。','',
            f"RF采集{cellular['rf_samples']}次，串口全部恢复={cellular['rf_tty_all_restored']}。只解析明确NR5G-SA格式的RSRP/RSRQ/SINR；其他格式或采集失败留空。HTTPS使用系统默认解析，DNS排序问题可能使HTTPS单项失败，不能据此否定已成功的独立DNS/TCP。",'',
            'HTTPS显式移动DNS解析的补充样本只覆盖后半程，次数和时段独立列出，不冒充完整600秒连续成功。整机CPU及可用内存另见host_10min.png和host_samples.csv，包含后台系统任务。','',
            '采样间隙的短故障不能完全排除；本轮为合成UDP分段负载与独立探测并行观测，不是射频容量、视频/TCP业务连续性、DDQN或200 ms切换验收。','',
            '图表：radio_10min.png / cellular_10min.png及同名PDF；dashboard.html可离线交互缩放。原始逐包日志、RF回包、前后快照、收尾、实际命令与源代码均留在本run。']
    if result['issues']:lines+=['','执行/证据限制：']+['- '+x for x in result['issues']]
    (folder/'RESULTS.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('folder',type=Path);a=p.parse_args()
    if (a.folder/'summary.json').exists():raise FileExistsError('Existing analysis; preserve evidence and use a new output version')
    result=analyze(a.folder)
    (a.folder/'analysis_source.py').write_bytes(Path(__file__).read_bytes())
    manifest={f.relative_to(a.folder).as_posix():hashlib.sha256(f.read_bytes()).hexdigest() for f in a.folder.rglob('*') if f.is_file() and f.name!='evidence_manifest.json'}
    (a.folder/'evidence_manifest.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(status=result['status'],radio=result['radio'],cellular=result['cellular']['protocols'],issues=result['issues']),ensure_ascii=False))
