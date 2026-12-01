"""Offline main-failure evidence, with local clock intervals and sequence matching."""
import argparse
import csv
import hashlib
import json
from pathlib import Path

from extract_events import extract, read


def first(rows, predicate):
    return next((r for r in rows if predicate(r)), None)


def analyze(logs):
    a, b = logs['client'], logs['peer']
    faults = [r for r in a if r['kind'] == 'fault_start']
    fault = faults[0] if faults else None
    issues, timeline = [], []
    if len(faults) != 1:
        issues.append('Expected exactly one applied fault')
    starts = [first(rows, lambda r: r['kind'] == 'start') for rows in (a, b)]
    if not all(starts) or starts[0]['config']['session'] != starts[1]['config']['session']:
        issues.append('Missing start or different session identities')
    if fault and (fault['path'] != 0 or fault['active'] != 0):
        issues.append('Fault did not hit the active 5G channel')
    if fault and any(r['kind'] == 'switch' and r['t'] < fault['t'] for r in a):
        issues.append('Client switched before the planned fault')

    def node(label, role, row, note=''):
        timeline.append(dict(label=label, board='206' if role == 'client' else '201',
                             monotonic_s=row['t'] if row else None,
                             since_fault_ms=(row['t'] - fault['t']) * 1000 if row and fault and role == 'client' else None,
                             path=row.get('path') if row else None, seq=row.get('seq') if row else None,
                             source_line=row.get('source_line') if row else None,
                             status='OBSERVED' if row else 'NOT_OBSERVED', note=note))

    node('T1_FAULT_APPLIED', 'client', fault, '本实验5G通道本地TX/RX丢弃；不是物理断网')
    switch = first(a, lambda r: fault and r['kind'] == 'switch' and r['t'] >= fault['t']
                   and r['old_path'] == 0 and r['new_path'] == 1)
    drop = first(a, lambda r: fault and r['kind'] in ('drop_tx', 'drop_rx')
                 and r.get('path') == 0 and r['t'] >= fault['t'])
    node('T1b_FIRST_ACTUAL_DROP', 'client', drop)
    previous = None
    window = None
    for row in a:
        if row['kind'] != 'health':
            continue
        if fault and row['t'] >= fault['t'] and previous and previous['alive'][0] and not row['alive'][0]:
            window = dict(earliest_s=previous['t'], latest_s=row['t'], source_line=row.get('source_line'))
            node('T2_MAIN_ALIVE_FALSE_OBSERVED', 'client', row,
                 '约20 ms采样的观察上界，不是精确检测时刻')
            break
        previous = row
    if window is None:
        node('T2_MAIN_ALIVE_FALSE_OBSERVED', 'client', None, '没有捕获到主路alive由真变假的采样窗口')
    node('T3_SWITCH_EVENT', 'client', switch, '原程序合并记录；不拆分精确检测/决策/执行')
    requests = [r for r in a if switch and r['kind'] == 'tx' and r.get('message') == 'data'
                and r.get('path') == 1 and r['t'] >= switch['t'] and r['seq'] >= fault['next_data_seq']]
    first_tx = requests[0] if requests else None
    node('T4_FIRST_RADIO_DATA_TX_RECORDED', 'client', first_tx, '原日志发送调用前的时间，不是网卡出站时刻')
    request_by_seq = {r['seq']: r for r in requests}
    ack = first(a, lambda r: r['kind'] == 'ack' and r.get('message') == 'data_ack'
                and r.get('path') == 1 and r.get('seq') in request_by_seq
                and r['t'] >= request_by_seq[r['seq']]['t']
                and abs(r['sent_at'] - request_by_seq[r['seq']]['t']) < 1e-8)
    confirmed_tx = request_by_seq[ack['seq']] if ack else None
    node('T4c_FIRST_CONFIRMED_RADIO_DATA_TX_RECORDED', 'client', confirmed_tx,
         '与T5/T6使用同一业务序号；首发包未确认时可能不同于T4')
    seq = ack['seq'] if ack else None
    rx = first(b, lambda r: seq is not None and r['kind'] == 'rx' and r.get('message') == 'data'
               and r.get('path') == 1 and r.get('seq') == seq)
    delivery = first(b, lambda r: seq is not None and r['kind'] == 'deliver'
                     and r.get('path') == 1 and r.get('seq') == seq)
    ack_tx = first(b, lambda r: seq is not None and r['kind'] == 'tx' and r.get('message') == 'data_ack'
                   and r.get('path') == 1 and r.get('seq') == seq)
    node('T5_PEER_RADIO_DATA_RX', 'peer', rx, '201独立时钟；按session/path/seq关联，不与206相减')
    node('T5b_PEER_RADIO_DATA_DELIVER', 'peer', delivery)
    node('T5c_PEER_RADIO_ACK_TX_RECORDED', 'peer', ack_tx)
    node('T6_RADIO_DATA_ACK_RX', 'client', ack, '206确认新链路业务闭环恢复')
    if not all((fault, drop, switch, first_tx, ack, rx, delivery, ack_tx)):
        issues.append('Incomplete fault/switch/radio data/peer delivery/ACK evidence')
    run_issues = []
    for role, rows in logs.items():
        stop = first(rows, lambda r: r['kind'] == 'stop')
        if not stop or stop['reason'] != 'duration_complete' or stop.get('errors'):
            run_issues.append(role + ': did not complete normally')
        if any(r['kind'] in ('exception', 'preflight_failed', 'interface_disappeared', 'socket_rebound') for r in rows):
            run_issues.append(role + ': endpoint/interface exception')
    last_main_ack = None
    if fault:
        prior = [r for r in a if r['kind'] == 'ack' and r.get('message') == 'data_ack'
                 and r.get('path') == 0 and r['t'] < fault['t']]
        last_main_ack = prior[-1] if prior else None
        if last_main_ack is None:
            issues.append('No 5G business ACK before the fault')
    metrics = dict(fault_to_switch_ms=(switch['t']-fault['t'])*1000 if fault and switch else None,
                   fault_to_first_radio_tx_ms=(first_tx['t']-fault['t'])*1000 if fault and first_tx else None,
                   fault_to_radio_ack_ms=(ack['t']-fault['t'])*1000 if fault and ack else None,
                   last_main_ack_to_radio_ack_ms=(ack['t']-last_main_ack['t'])*1000 if ack and last_main_ack else None,
                   first_confirmed_radio_rtt_ms=ack['rtt_ms'] if ack else None)
    return dict(issues=issues+run_issues, failover_evidence_valid=not issues,
                metrics=metrics, timeline=timeline, main_alive_false_window=window,
                matched_business_seq=seq, cross_board_time_subtraction=False,
                timing_unit='milliseconds derived from original monotonic float seconds',
                internal_detection_decision_execution='NOT_INSTRUMENTED',
                performance_verdict=None)


def report(folder, output=None):
    target = output or folder
    if output is not None:
        target.mkdir(parents=True, exist_ok=False)
    if any((target/name).exists() for name in ('handover_summary.json', 'RESULTS.md', 'key_timeline.csv', 'event_view')):
        raise FileExistsError('Use a fresh report directory; existing analysis is preserved')
    issues = []
    try:
        logs = {role: read(folder/'raw'/role/'events.jsonl') for role in ('client', 'peer')}
        result = analyze(logs)
        extract(folder/'raw', target/'event_view')
    except Exception as exc:
        result = dict(issues=['Analysis unavailable: ' + repr(exc)], metrics={}, timeline=[], performance_verdict=None)
    try:
        collection = json.loads((folder/'collection.json').read_text(encoding='utf-8'))
        state = json.loads((folder/'final_state.json').read_text(encoding='utf-8'))
        launches = json.loads((folder/'launch_results.json').read_text(encoding='utf-8'))
        if collection['missing']:
            issues.append('Raw collection has missing files')
        for role in ('client', 'peer'):
            checks = state['roles'].get(role, {})
            for key in ('routes_unchanged', 'eth0_unchanged', 'no_experiment_endpoint_processes',
                        'independent_routes_verified', 'core_unchanged'):
                if checks.get(key) is not True:
                    issues.append(role + ': final verification failed: ' + key)
            if launches.get(role, {}).get('exit') != 0:
                issues.append(role + ': board launcher failed')
    except Exception as exc:
        issues.append('Missing orchestration evidence: ' + repr(exc))
    if (folder/'error.json').exists():
        issues.append('Orchestration error; see error.json')
    result['issues'].extend(issues)
    result['status'] = ('COMPLETED_VALID_MAIN_FAILOVER' if not result['issues'] else
                        'FAILOVER_OBSERVED_WITH_RUN_ANOMALY' if result.get('failover_evidence_valid') else
                        'INVALID_OR_INCOMPLETE')
    result['source_run'] = str(folder.resolve())
    (target/'handover_summary.json').write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    columns = ['label', 'board', 'monotonic_s', 'since_fault_ms', 'path', 'seq', 'source_line', 'status', 'note']
    with (target/'key_timeline.csv').open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(result['timeline'])
    lines = ['# 5G主链路中断 → 电台接管实测', '', '状态：`'+result['status']+'`。', '',
             '故障为206上本实验5G应用通道双向丢弃5秒，未断开真实5G接口。使用原样V2核心，应用层选择电台socket，不修改系统路由。', '',
             '参数：主/备用心跳20 ms、确认年龄阈值180 ms、备用资格500 ms；业务250 kbit/s、1000 B，12秒业务窗口、2秒收尾。故障偏移及实际生效参数见run_plan.json和raw/*/config.json。', '',
             '| 指标（206本板时钟） | 实测 ms |', '|---|---:|']
    titles = {'fault_to_switch_ms':'T3−T1：中断到切换记录',
              'fault_to_first_radio_tx_ms':'T4−T1：中断到电台首包发送记录',
              'fault_to_radio_ack_ms':'T6−T1：中断到电台业务ACK（闭环）',
              'last_main_ack_to_radio_ack_ms':'最后5G业务ACK到首个电台业务ACK的间隔',
              'first_confirmed_radio_rtt_ms':'首个获确认电台业务包的RTT'}
    for key, title in titles.items():
        value = result['metrics'].get(key)
        lines.append('| '+title+' | '+(f'{value:.3f}' if value is not None else '未观察到')+' |')
    lines += ['', '本轮只报告一次故障的节点和时间；不作总体200 ms通过结论。T3不能拆成独立检测、决策、执行时刻。T2仅为health采样观察窗口；T4是发送调用前记录。', '',
              '| 标签 | 板端 | 原monotonic秒 | 距206中断 ms | seq |', '|---|---|---:|---:|---:|']
    for row in result['timeline']:
        t = '' if row['monotonic_s'] is None else f"{row['monotonic_s']:.9f}"
        delta = '' if row['since_fault_ms'] is None else f"{row['since_fault_ms']:.3f}"
        seq_text = '' if row['seq'] is None else str(row['seq'])
        lines.append(f"| {row['label']} | {row['board']} | {t} | {delta} | {seq_text} |")
    lines += ['', '201与206单调时钟起点不同，201行不计算距206中断的时差；通过相同session/path/seq关联。完整节点说明及源日志行号见key_timeline.csv。', '',
              '回收检查：collection.json、final_state.json、双端before/after和源文件哈希。原始逐包日志及实际运行命令保留，自动化不写入凭据。', '']
    if result['issues']:
        if result.get('failover_evidence_valid'):
            lines += ['首段5G故障→电台业务ACK证据完整；整轮存在下述异常，不能记为完整无异常通过。', '']
        lines += ['限制/异常：'] + ['- '+s for s in result['issues']] + ['']
    else:
        lines += ['两端正常完成，原始记录回收完整；原路由、管理地址和核心哈希保持一致，无实验端点残留。', '']
    (target/'RESULTS.md').write_text('\n'.join(lines), encoding='utf-8')
    return result


def manifest(folder):
    records = {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
               for p in sorted(folder.rglob('*')) if p.is_file() and p.name != 'evidence_manifest.json'}
    (folder/'evidence_manifest.json').write_text(json.dumps(records, indent=2)+'\n', encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--output', type=Path, help='Fresh directory for a new offline interpretation')
    args = parser.parse_args()
    result = report(args.folder, args.output)
    manifest(args.output or args.folder)
    print(json.dumps(dict(status=result['status'], metrics=result['metrics'], issues=result['issues']), ensure_ascii=False))
    raise SystemExit(0 if not result['issues'] else 2)
