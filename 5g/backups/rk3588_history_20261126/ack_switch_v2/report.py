"""Render a period comparison without promoting failed/invalid trials to PASS."""
import argparse
import json
from pathlib import Path
import statistics


def summarize(run):
    suite = json.loads((run / 'suite.json').read_text(encoding='utf-8'))
    groups = []
    for period in (10, 20):
        trials = [t for t in suite['trials'] if not t['baseline'] and t['period_ms'] == period]
        measured_trials = [t for t in trials if t['logs_and_paths_valid']]
        directions = [d for t in measured_trials for d in t['directions'].values()]
        faults = [r for d in directions for r in d['recoveries']]
        observed = [r['fault_to_business_ack_ms'] for r in faults if r['fault_hit_active'] and r['fault_to_business_ack_ms'] is not None]
        generated = sum(d['generated'] for d in directions)
        delivered = sum(d['delivered'] for d in directions)
        hb_rates = [sum(d['heartbeat_udp_kbps'] or 0 for d in t['directions'].values()) for t in measured_trials]
        busy_main = sum(d['heartbeat_phase_counts'].get('busy_main', 0) for d in directions)
        suppressed = sum(d['heartbeat_suppressed'] for d in directions)
        item = dict(period_ms=period, trials=len(trials),
                    timeout_ms=sorted(set(t['timeout_ms'] for t in trials)),
                    valid_trials=len(measured_trials),
                    fault_direction_counts={str(path):sum(r['fault_hit_active'] and r['path']==path for r in faults) for path in (0,1)},
                    conservative_pass_trials=sum(t['conservative_200ms_status'] == 'PASS' for t in trials),
                    active_faults=sum(r['fault_hit_active'] for r in faults), scheduled_faults=len(faults),
                    recovered_faults=len(observed),
                    recovered_under_200=sum(r['under_200ms'] and r['fault_hit_active'] for r in faults),
                    recovery_max_ms=max(observed) if observed else None,
                    recovery_median_ms=statistics.median(observed) if observed else None,
                    aggregate_business_loss_fraction=(generated-delivered)/generated if generated else None,
                    mean_per_direction_goodput_mbps=statistics.mean(d['delivered_payload_mbps'] for d in directions) if directions else None,
                    max_receiver_gap_ms=max((d['max_active_receive_progress_gap_ms'] or 0 for d in directions), default=None),
                    mean_both_boards_heartbeat_udp_kbps=statistics.mean(hb_rates) if hb_rates else None,
                    busy_main_heartbeat_requests=busy_main, suppressed_main_heartbeat_slots=suppressed,
                    suppression_fraction=suppressed/(suppressed+busy_main) if suppressed+busy_main else None)
        groups.append(item)
    eligible = [g for g in groups if g['trials'] >= 3 and g['conservative_pass_trials'] == g['trials']
                and g['active_faults'] == 2*g['trials'] and g['recovered_under_200'] == g['active_faults']
                and all(g['fault_direction_counts'].values())]
    selected = min(eligible, key=lambda g:g['mean_both_boards_heartbeat_udp_kbps'])['period_ms'] if eligible else None
    result = dict(groups=groups, selected_200ms_period_ms=selected,
                  selection_rule='At least three paired-profile trials; all valid, all scheduled faults hit active path, all conservative 200ms criteria pass; then lower heartbeat overhead.',
                  restoration=suite['restoration'],
                  conclusion='No period qualifies for a validated 200ms configuration.' if selected is None else 'Period qualifies only for the tested synthetic workload and application fault profile.')
    (run / 'comparison.json').write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n',encoding='utf-8')
    def fmt(v, digits=2):
        return '未取得' if v is None else f'{v:.{digits}f}'
    lines = ['# V2主路业务ACK / 备用心跳周期对照结果', '',
             '本轮是真实双板合成UDP实验；故障为206实验进程内指定通道收发丢弃，不是硬件或射频故障。', '',
             '| 指标 | 10 ms | 20 ms |', '|---|---:|---:|']
    rows = [
        ('故障组轮数', 'trials', lambda x: str(x)),
        ('完整保守200 ms通过轮数', 'conservative_pass_trials', lambda x:str(x)),
        ('实际命中主路的故障数', 'active_faults', lambda x:str(x)),
        ('故障→备用业务ACK最大时间 ms', 'recovery_max_ms', fmt),
        ('平均单向业务goodput Mbit/s', 'mean_per_direction_goodput_mbps', lambda x:fmt(x,3)),
        ('双向业务总丢包率 %', 'aggregate_business_loss_fraction', lambda x:fmt(x*100 if x is not None else None,3)),
        ('最大有效业务进展间隔 ms', 'max_receiver_gap_ms', fmt),
        ('双板心跳及其ACK的UDP平均流量 kbit/s', 'mean_both_boards_heartbeat_udp_kbps', fmt),
        ('忙时主路心跳抑制槽位比例 %', 'suppression_fraction', lambda x:fmt(x*100 if x is not None else None)),
    ]
    for title, key, formatter in rows:
        lines.append('| ' + title + ' | ' + ' | '.join(formatter(g[key]) for g in groups) + ' |')
    lines += ['', '故障组确认截止H：' + ', '.join(str(g['timeout_ms']) for g in groups) + ' ms。固定路径基线采用500 ms准入且不自动切换，不纳入故障组汇总。', '',
              '**参数选择：** ' + ('当前没有配置通过全部200 ms条件，不能选出已验证达标的周期。' if selected is None else f'在本轮条件下选择{selected} ms。'), '',
              'UDP流量包括实验协议头，不包括IP/VPN/无线开销；数值为预热、业务/空闲与收尾全程平均。业务goodput只按配置的非空闲业务时段计算，是指定负载下的实际交付速率，不是链路容量。', '',
              '故障恢复时间在206本机时钟上测量，包含回程ACK，是单向交付的保守上界。该时间超200 ms只说明保守闭环未达标，不单独证明单向交付也超200 ms。业务进展间隔在各接收板本地计算，不跨板相减。', '',
              '所有固定基线、故障组、失败/无效轮次都保留在suite.json及各子目录，不只挑选成功事件。吞吐/开销汇总只使用双端完成且路径证据完整的轮次，故障恢复统计只使用实际命中当时主路的事件；无效轮次不能算通过。恢复核验见restoration.json；逐包证据见各角色events.jsonl及packets.log。', '',
              '| 试验 | 判定 |', '|---|---|']
    lines += [f"| {t['label']} | {t['conservative_200ms_status']} |" for t in suite['trials']]
    (run / 'RESULTS.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    return result


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run',type=Path)
    args=parser.parse_args()
    print(json.dumps(summarize(args.run),ensure_ascii=False,indent=2))
