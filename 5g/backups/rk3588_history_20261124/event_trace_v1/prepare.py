"""Prepare JSON plans only. Does not import endpoints, open sockets, or start experiments."""
import argparse
import hashlib
import json
from pathlib import Path
import uuid


def save_new(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def build(output, repeats=1):
    output.mkdir(parents=True, exist_ok=False)
    cases = []
    for scenario in ('AUX_BREAK', 'MAIN_BREAK'):
        for main in (0, 1):
            for period in (10, 20):
                for repeat in range(1, repeats + 1):
                    name = f'{scenario.lower()}_main_{("5g", "radio")[main]}_p{period}_r{repeat}'
                    target = 1 - main if scenario == 'AUX_BREAK' else main
                    seed = uuid.uuid4().hex
                    for role, identity in (('client', 0), ('peer', 1)):
                        local = ['10.0.0.4', '192.168.1.206'] if identity == 0 else ['10.0.0.2', '192.168.1.204']
                        remote = ['10.0.0.2', '192.168.1.204'] if identity == 0 else ['10.0.0.4', '192.168.1.206']
                        config = dict(
                            label=name, session=seed, role_id=identity,
                            channels=[dict(local=[a, 35924], remote=[b, 35924], interface=iface)
                                      for a, b, iface in zip(local, remote, ('wg0', 'eth1'))],
                            period_ms=period, timeout_ms=180, qualify_ms=500,
                            warmup_s=3, startup_grace_s=7, duration_s=18, drain_s=2,
                            initial_path=main, bitrate_bps=250000, payload_bytes=1000,
                            fixed_path=False, adaptive_heartbeat=True,
                            fault_targets_current_active=False,
                            idle_windows=[] if identity == 0 else [[0, 18]],
                            faults=[dict(at_s=8, path=target, duration_s=5)] if identity == 0 else [],
                            trace_scenario=scenario, trace_role=role, trace_case=name,
                            trace_main_path=main, trace_target_path=target,
                            trace_session_seed=seed,
                        )
                        save_new(output / name / (role + '.json'), config)
                    cases.append(dict(case=name, scenario=scenario, main_path=main,
                                      target_path=target, period_ms=period, repeat=repeat))
    save_new(output / 'index.json', dict(schema=1, kind='configuration_only_not_executed', cases=cases))
    return cases


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=1)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 3:
        parser.error('repeats must be 1..3')
    created = build(args.output, args.repeats)
    print(json.dumps(dict(configurations_prepared=len(created) * 2, cases=len(created),
                          experiments_started=0), ensure_ascii=False))
