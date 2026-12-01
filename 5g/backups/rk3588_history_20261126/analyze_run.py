"""Summarize actual UDP samples and route/capture evidence for one pilot."""
import argparse
from collections import Counter
import datetime
import json
from pathlib import Path
import statistics

def epoch(text):return datetime.datetime.fromisoformat(text).timestamp()
def read(path):return json.loads(path.read_text(encoding='utf8'))

def analyze(run,plot=True):
    orchestration=read(run/'orchestration.json');rows=[json.loads(line) for line in (run/'client/udp.jsonl').read_text().splitlines()]
    start=next(r for r in rows if r['kind']=='start');start_epoch=epoch(start['at'])
    sent={r['seq']:r for r in rows if r['kind']=='sent'};received={r['seq']:r for r in rows if r['kind']=='received'}
    route_events=[];resets=[];reset_mode_events=[]
    for e in orchestration['events']:
        if e['exit']!=0:continue
        if 'overlay_route.py select' in e['command']:
            v=json.loads(e['stdout']);route_events.append(dict(v,host=e['host']))
        if 'overlay_route.py reset' in e['command']:
            value=json.loads(e['stdout']);resets.append(value)
            if value['role']=='client' and value['owned_route_absent']:reset_mode_events.append({'at':e['at'],'mode':'5g'})
    client_events=sorted([e for e in route_events if e['role']=='client'],key=lambda e:e['at'])
    mode_events=sorted(client_events+reset_mode_events,key=lambda e:e['at'])
    def mode_at(t):
        mode='5g'
        for e in mode_events:
            if epoch(e['at'])<=t:mode=e['mode']
        return mode
    groups={m:[seq for seq,r in sent.items() if mode_at(epoch(r['at']))==m] for m in ['5g','radio']}
    stats={}
    for m,sequences in groups.items():
        good=[received[n] for n in sequences if n in received];rtts=[r['rtt_ms'] for r in good]
        stats[m]={'sent':len(sequences),'received':len(good),'loss_fraction':1-len(good)/len(sequences) if sequences else None,
                  'rtt_mean_ms':statistics.mean(rtts) if rtts else None,'rtt_max_ms':max(rtts) if rtts else None}
    arrivals=sorted(received.values(),key=lambda x:x['t']);gaps=[(b['t']-a['t'])*1000 for a,b in zip(arrivals,arrivals[1:])]
    capture={}
    for role in ['client','peer']:
        lines=(run/role/'packets.log').read_text(errors='replace').splitlines()
        capture[role]={'radio_vip_udp_lines':sum('eth1' in s and '35888' in s and '10.0.0.2.' in s and '10.0.0.4.' in s for s in lines),
                       'vpn_vip_udp_lines':sum('wg0' in s and '35888' in s and '10.0.0.2.' in s and '10.0.0.4.' in s for s in lines),
                       'cellular_tunnel_udp_lines':sum('wwan0' in s and '47.102.118.202.' in s and '51820' in s for s in lines)}
    expected=['5g']+['radio' if i%2 else '5g' for i in range(1,21)] if orchestration.get('profile')=='handover_200ms' else ['5g','radio','5g','radio','5g']
    complete=[e['mode'] for e in client_events]==expected
    routes_restored=len(resets)==2 and all(x['owned_route_absent'] and x['main_routes_restored'] and x['management_route_unchanged'] for x in resets)
    data_plane=all(all(v>0 for v in x.values()) for x in capture.values())
    success=complete and routes_restored and data_plane and all(stats[m]['received']>0 for m in stats)
    transitions=[]
    for e in client_events[1:]:
        t=epoch(e['at']);prev=[r for r in arrivals if epoch(r['at'])<t];after=[r for r in arrivals if epoch(r['at'])>=t]
        transitions.append({'mode':e['mode'],'at':e['at'],'control_change_ms':e['change_ms'],
                            'bracketing_successful_receive_gap_ms':(after[0]['t']-prev[-1]['t'])*1000 if prev and after else None})
    inference=read(run/'client/inference.json')
    result={'run_id':run.name,'network_pilot_success':success,'controller':'forced schedule, not DDQN',
            'same_udp_socket':True,'stable_vips':['10.0.0.4','10.0.0.2'],'duration_s':start['seconds'],'packet_rate_hz':start['hz'],
            'sent':len(sent),'received':len(received),'loss_fraction':1-len(received)/len(sent),
            'max_successful_receive_gap_ms':max(gaps) if gaps else None,'per_mode':stats,'transitions':transitions,
            'complete_route_sequence':complete,'routes_restored':routes_restored,'capture_evidence':capture,'capture_verified':data_plane,
            'inference':inference,'learned_policy_live_control_validated':False,
            'limitations':['Single short pilot, not multi-seed statistical validation','UDP echo only; no TCP/video or capacity test',
                           '5G label means the user-identified cellular module and route; NR serving RAT/band not queried',
                           'Radio frequency is user-confirmed, not read from a radio control API',
                           'Decision event timestamps follow client route verification; in-flight packets can straddle phase boundaries',
                           f'Receive gaps include the nominal {1000/start["hz"]:.2f} ms packet interval; not an exact outage duration',
                           'Legacy 54-state/9-action model inference used synthetic input and did not drive route selection']}
    (run/'summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    text=['# RK3588 双链路切换试验结果','',f'运行编号：{run.name}。网络试验通过：{success}。控制器为受控切换序列，未使用DDQN实测策略决策。','',
          f'固定UDP socket，10.0.0.4 → 10.0.0.2，{start["hz"]}包/秒，持续{start["seconds"]}秒。',
          f'发送{len(sent)}包，收到{len(received)}包，丢包率{result["loss_fraction"]:.2%}，成功回包最大间隔{result["max_successful_receive_gap_ms"]:.2f} ms。','',
          '| 路径 | 发送 | 收到 | 丢包率 | 平均RTT ms |','|---|---:|---:|---:|---:|']
    for mode,s in stats.items():text.append(f'| {mode} | {s["sent"]} | {s["received"]} | {s["loss_fraction"]:.2%} | {s["rtt_mean_ms"]:.2f} |')
    text+=['',f'完整切换序列：{complete}；两端原路由恢复：{routes_restored}；两端数据面抓包证据：{data_plane}。','',
           '路径按发送时刻相对客户端路由事件划分，边界可能包含在途包；上述成功回包间隔不是精确切换中断时长。','',
           f'旧DDQN在线网络CPU推理平均{inference["latency_ms"]["mean"]:.4f} ms，P95 {inference["latency_ms"]["p95"]:.4f} ms，共{inference["iterations"]}次合成输入测试。','',
           '完整原始记录：orchestration.json、client/udp.jsonl、双方packets.log、overlay_lease.json、after_reset.json。','',
           '限制：这是短时受控切换基线，不是DDQN自动选择收益验证，不代表TCP/视频连续性、最大吞吐或多轮统计结论。']
    (run/'RESULTS.md').write_text('\n'.join(text)+'\n',encoding='utf8')
    if plot:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        fig,(a,b)=plt.subplots(2,1,figsize=(10,5),sharex=True,gridspec_kw={'height_ratios':[3,1]})
        for mode,color in [('5g','#1967a3'),('radio','#cf6819')]:
            series=[r for seq,r in received.items() if seq in sent and mode_at(epoch(sent[seq]['at']))==mode]
            a.scatter([epoch(r['at'])-start_epoch for r in series],[r['rtt_ms'] for r in series],s=9,label=mode,color=color)
        a.set_ylabel('UDP echo RTT (ms)');a.legend();a.grid(alpha=.25)
        for event in client_events:
            x=epoch(event['at'])-start_epoch;a.axvline(x,color='gray',alpha=.25)
        times=[0]+[epoch(e['at'])-start_epoch for e in client_events]+[start['seconds']]
        modes=[0]+[int(e['mode']=='radio') for e in client_events]+[int(client_events[-1]['mode']=='radio')]
        b.step(times,modes,where='post',color='#444444');b.set_yticks([0,1],['5G/VPN','1.4 GHz']);b.set_xlabel('Elapsed client time (s)');b.grid(alpha=.25)
        fig.tight_layout();fig.savefig(run/'pilot_rtt.png',dpi=180);plt.close(fig)
    return result

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('run',type=Path);p.add_argument('--no-plot',action='store_true');a=p.parse_args()
    print(json.dumps(analyze(a.run,not a.no_plot),ensure_ascii=False,indent=2))
