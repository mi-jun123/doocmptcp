"""Bounded TC04 sender/receiver for controlled faults and passive observation."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import select
import signal
import socket
import time

from health_policy import PolicyConfig, RollingHealth, AckLedger, SwitchPolicy, VERSION
from wire import PATHS, encode, decode


def initial_ready_path(active, ready):
    """Start a natural observation on a qualified path, preserving the preferred one when ready."""
    return active if ready[active] or not ready[1-active] else 1-active


def run(cfg, folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    (folder/'config.json').write_text(json.dumps(cfg, indent=2))
    log = (folder/'events.jsonl').open('x', buffering=131072)
    stopping = [False]
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopping.__setitem__(0, True))
    node, other = cfg['node'], cfg['remote_node']
    boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip() if Path('/proc/sys/kernel/random/boot_id').exists() else 'local-windows-boot'
    resolution = math.ceil(time.get_clock_info('monotonic').resolution*1e9)
    counters = Counter()

    def record(kind, t_ns=None, **fields):
        log.write(json.dumps(dict(kind=kind, node=node, clock='monotonic_ns', boot_id=boot,
                                  t_ns=time.monotonic_ns() if t_ns is None else t_ns, **fields), separators=(',', ':'))+'\n')

    sockets = []
    policy_cfg = PolicyConfig.from_mapping(cfg['health_policy'])
    if cfg['timeout_ms'] != policy_cfg.failure_timeout_ms:
        raise ValueError('Frozen timeout disagrees with policy')
    health = [RollingHealth(policy_cfg) for _ in PATHS]
    pending = AckLedger(policy_cfg)
    selector = SwitchPolicy(policy_cfg)
    health_signatures = [None, None]
    return_number = 0
    unique = set()
    active = cfg['initial_path']
    blocked = [False, False]
    start = time.monotonic()
    deadline = start + cfg['max_duration_s']
    next_hb = [start, start]
    next_data = next_probe = next_sync = start
    last_data = [None, None]
    seqs = Counter()
    phase = 'warmup'
    case = 0
    current_event = None
    phase_since = start
    business_since = None
    stop_reason = 'not_started'
    first_drop = set()
    natural_mode = cfg.get('event_mode') == 'natural'
    observer = None
    if natural_mode and cfg['role'] == 'sender':
        from natural import NaturalEvents
        observer = NaturalEvents(record)

    def send(kind, path, event=None, **fields):
        seq = seqs[kind]
        seqs[kind] += 1
        m = dict(kind=kind, session=cfg['session'], node=node, path=path, seq=seq,
                 event_id=event, **fields)
        now_ns = time.monotonic_ns()
        record('tx_attempt', t_ns=now_ns, message=kind, path=path, seq=seq, event_id=event)
        if path < 2 and blocked[path]:
            counters['drop_tx'] += 1
            record('drop_tx', message=kind, path=path, seq=seq, event_id=event)
            if event not in first_drop:
                first_drop.add(event)
                record('first_actual_drop', message=kind, path=path, seq=seq, event_id=event)
            return None
        if kind == 'sync':
            m['a_send_ns'] = time.monotonic_ns()
        if kind == 'sync_ack':
            m['b_send_ns'] = time.monotonic_ns()
        try:
            data = encode(m)
            sockets[path].sendto(data, tuple(cfg['channels'][path]['remote']))
            sent_ns = time.monotonic_ns()
            record('tx', t_ns=sent_ns, message=kind, path=path, seq=seq, event_id=event, bytes=len(data),
                   send_call_before_ns=now_ns, a_send_ns=m.get('a_send_ns'), b_send_ns=m.get('b_send_ns'))
            if kind in ('data', 'heartbeat'):
                pending.sent((path, kind, seq), now_ns)
            if observer is not None and kind == 'probe':
                observer.sent(path, seq, sent_ns)
            counters['tx_'+kind] += 1
            return m
        except OSError as exc:
            record('send_error', message=kind, path=path, seq=seq, event_id=event, error=str(exc))
            return None

    def mark_fault(value):
        nonlocal phase_since
        path = cfg['cases'][case]
        before_ns = time.monotonic_ns()
        blocked[path] = value
        after_ns = time.monotonic_ns()
        record('fault_start' if value else 'fault_end', t_ns=(before_ns+after_ns)//2,
               event_id=current_event, path=path, active=active, effective_before_ns=before_ns,
               effective_after_ns=after_ns, uncertainty_ns=(after_ns-before_ns+1)//2+resolution,
               event_class='CONTROLLED', event_category='software_channel_tx_rx', source_path=path,
               target_path=1-path, next_probe_seq=seqs['probe'])
        phase_since = time.monotonic()

    try:
        for channel in cfg['channels']:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1048576)
            if channel.get('interface'):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, channel['interface'].encode()+b'\0')
            sock.bind(tuple(channel['local']))
            sock.setblocking(False)
            sockets.append(sock)
        record('start', config=cfg, resolution_ns=resolution, wall_ns=time.time_ns(), policy_version=VERSION)
        while not stopping[0] and time.monotonic() < deadline:
            for sock in select.select(sockets, [], [], .0003)[0]:
                path = sockets.index(sock)
                for _ in range(64):
                    try:
                        data, address = sock.recvfrom(4096)
                    except BlockingIOError:
                        break
                    except (ConnectionResetError, ConnectionRefusedError) as exc:
                        # Windows can deliver UDP ICMP from a peer not yet listening.
                        record('udp_unreachable', path=path, error=str(exc))
                        break
                    recv_ns = time.monotonic_ns()
                    if address != tuple(cfg['channels'][path]['remote']):
                        counters['wrong_source'] += 1
                        continue
                    if path < 2 and blocked[path]:
                        record('drop_rx', t_ns=recv_ns, path=path, event_id=current_event, bytes=len(data))
                        if current_event not in first_drop:
                            first_drop.add(current_event)
                            record('first_actual_drop', t_ns=recv_ns, path=path, event_id=current_event, message='rx')
                        continue
                    try:
                        m = decode(data, cfg['session'], other, path)
                    except (ValueError, TypeError, KeyError):
                        counters['invalid_packet'] += 1
                        continue
                    kind, seq, event = m['kind'], m['seq'], m.get('event_id')
                    record('rx', t_ns=recv_ns, message=kind, path=path, seq=seq, event_id=event,
                           bytes=len(data), resolution_ns=resolution)
                    counters['rx_'+kind] += 1
                    if kind in ('data', 'probe'):
                        key = (kind, seq)
                        duplicate = key in unique
                        unique.add(key)
                        record('deliver', t_ns=recv_ns, message=kind, path=path, seq=seq, event_id=event,
                               unique=not duplicate, payload_bytes=1000 if kind=='data' else 0)
                        send('ack', path, event, ack_kind=kind, ack_seq=seq)
                    elif kind == 'heartbeat':
                        send('ack', path, event, ack_kind=kind, ack_seq=seq)
                    elif kind == 'ack':
                        key = (path, m['ack_kind'], m['ack_seq'])
                        witness = pending.acknowledge(key, recv_ns) if m['ack_kind'] in ('data','heartbeat') else None
                        health_result = None
                        if witness is not None and path < 2:
                            health_result = health[path].observe(witness['sent_ns'], recv_ns, m['ack_kind'],
                                                                 m['ack_seq'], witness['control_eligible'])
                        probe_matched = (observer is not None and m['ack_kind']=='probe' and path < 2
                                         and observer.ack(path, m['ack_seq'], recv_ns))
                        record('ack', t_ns=recv_ns, path=path, event_id=event,
                               ack_kind=m['ack_kind'], ack_seq=m['ack_seq'],
                               matched=bool(witness and witness['sent_ns'] is not None) or bool(probe_matched),
                               control_accepted=health_result=='accepted', health_result=health_result,
                               match_status=witness['status'] if witness else None,
                               original_send_ns=witness['sent_ns'] if witness else None,
                               rtt_ms=(recv_ns-witness['sent_ns'])/1e6 if witness and witness['sent_ns'] is not None else None)
                    elif kind == 'sync':
                        send('sync_ack', path, a_seq=seq, a_send_ns=m['a_send_ns'], b_recv_ns=recv_ns, b_boot_id=boot)
                    elif kind == 'sync_ack':
                        record('sync_sample', t_ns=recv_ns, a_send_ns=m['a_send_ns'], a_recv_ns=recv_ns,
                               b_recv_ns=m['b_recv_ns'], b_send_ns=m['b_send_ns'], sync_seq=m['a_seq'], b_boot_id=m['b_boot_id'], path=path)

            now_ns = time.monotonic_ns()
            now = now_ns/1e9
            pending.prune(now_ns)
            health_states = [h.snapshot(now_ns) for h in health]
            alive = [s['alive'] for s in health_states]
            ready = [s['fast_ready'] for s in health_states]
            for health_path, snapshot in enumerate(health_states):
                signature = tuple(snapshot[k] for k in ('state','alive','fresh','fast_ready','return_ready'))
                if signature != health_signatures[health_path]:
                    record('health_state', t_ns=now_ns, path=health_path, event_id=current_event,
                           policy_version=VERSION, **snapshot)
                    health_signatures[health_path] = signature
            if cfg['role'] == 'sender':
                if now >= next_sync:
                    for sync_path in range(2, len(sockets)):
                        send('sync', sync_path)
                    next_sync = now + cfg['clock_period_ms']/1000
                if phase == 'warmup':
                    if natural_mode and cfg.get('adaptive_initial_path'):
                        selected = initial_ready_path(active, ready)
                        if selected != active:
                            old = active
                            active = selected
                            record('startup_path_selected', old_path=old, new_path=active,
                                   ready=ready, reason='preferred_source_not_qualified',
                                   note='Startup source selection before observation; not a natural handover event')
                    qualified = ready[active] if natural_mode else all(ready)
                    if qualified and now-start >= cfg['warmup_s']:
                        phase, phase_since = ('observe' if natural_mode else 'baseline'), now
                        business_since = now
                        record('observation_begin' if natural_mode else 'baseline_begin', active=active, ready=ready)
                    elif now-start > cfg['startup_timeout_s']:
                        stop_reason = 'source_not_ready' if natural_mode else 'both_channels_not_ready'
                        record('preflight_failed', ready=ready, alive=alive)
                        break
                if phase in ('baseline', 'fault', 'reset', 'observe'):
                    frontier = health[active].data_frontier
                    stale = now-max(business_since or now, frontier or business_since or now) >= cfg['timeout_ms']/1000
                    selected, policy_reason = selector.choose(active, health_states, stale, now_ns,
                                                             allow_return=natural_mode and phase=='observe')
                    if observer is not None:
                        observer.update(time.monotonic_ns(), active, alive, ready, stale,
                                        health[active].frontier, frontier, cfg['timeout_ms'])
                    if selected != active:
                        old = active
                        active = selected
                        if observer is not None:
                            current_event = observer.switched(seqs['probe'])
                            if policy_reason == 'preferred_return':
                                return_number += 1
                                current_event = f'R{return_number:03d}'
                                record('return_begin', event_id=current_event, source_path=old, target_path=active,
                                       event_class='POLICY_RETURN', reason=policy_reason,
                                       note='Healthy preferred return; not a fault or natural_detect event')
                        selector.switched(now_ns)
                        record('switch', event_id=current_event, old_path=old, new_path=active,
                               reason='preferred_return' if policy_reason=='preferred_return' else 'business_confirmation_expired' if stale and alive[old] else 'confirmation_expired',
                               autonomous=True, phase=phase, ready=ready, alive=alive,
                               policy_reason=policy_reason, policy_version=VERSION, health_states=health_states)
                        if phase not in ('fault', 'observe'):
                            record('natural_event', phase=phase, old_path=old, new_path=active,
                                   criterion=VERSION+' confirmation expiration', threshold_ms=cfg['timeout_ms'],
                                   first_breach_ns=None, confirmation_ns=time.monotonic_ns(),
                                   note='Sustained-segment onset not measured; not a controlled event')
                        business_since = now
                    if now >= next_data:
                        if send('data', active, current_event, payload='x'*1000):
                            last_data[active] = now
                        next_data = now + .032
                    if now >= next_probe:
                        send('probe', active, current_event)
                        next_probe = now + .01
                if phase == 'baseline' and now-phase_since >= cfg['baseline_s']:
                    source = cfg['cases'][case]
                    current_event = f'E{case+1:02d}'
                    record('trial_begin', event_id=current_event, source_path=source, target_path=1-source,
                           active=active, ready=ready, trajectory_id=None, waypoint_id=None,
                           actual_altitude_m=None, planned_altitude_m=None, direction=PATHS[source]+'_to_'+PATHS[1-source])
                    if active != source or not all(ready):
                        record('trial_cancelled', event_id=current_event, reason='source_changed_or_target_not_ready')
                        stop_reason = 'trial_precondition_changed'
                        break
                    mark_fault(True)
                    phase = 'fault'
                elif phase == 'fault' and now-phase_since >= cfg['fault_s']:
                    mark_fault(False)
                    record('reset_begin', event_id=current_event, restored_fault_path=cfg['cases'][case])
                    phase = 'reset'
                elif phase == 'reset':
                    next_source = cfg['cases'][case+1] if case+1<len(cfg['cases']) else active
                    if all(ready) and active == next_source and now-phase_since >= cfg['qualify_ms']/1000:
                        record('reset_complete', event_id=current_event, ready=ready, active=active,
                               next_source_path=next_source, restored_fault_path=cfg['cases'][case])
                        record('trial_end', event_id=current_event)
                        case += 1
                        current_event = None
                        if case == len(cfg['cases']):
                            stop_reason = 'cases_completed'
                            break
                        phase, phase_since = 'baseline', now
                    elif now-phase_since > cfg['reset_timeout_s']:
                        record('reset_failed', event_id=current_event, active=active, ready=ready,
                               next_source_path=next_source)
                        stop_reason = 'reset_failed'
                        break
            for path in (0, 1):
                if now >= next_hb[path]:
                    suppressed = cfg['role']=='sender' and phase!='warmup' and path==active and health[path].suppress_heartbeat(now, last_data[path], policy_cfg.heartbeat_period_ms/1000)
                    if not suppressed:
                        send('heartbeat', path, current_event)
                    next_hb[path] = now + policy_cfg.heartbeat_period_ms/1000
            log.flush()
        else:
            stop_reason = 'signal' if stopping[0] else 'deadline'
    except Exception as exc:
        stop_reason = 'exception'
        record('exception', error=repr(exc))
    finally:
        record('stop', reason=stop_reason, completed_cases=case, counters=dict(counters),
               naturally_observed=None, wall_ns=time.time_ns())
        log.flush()
        log.close()
        for sock in sockets:
            sock.close()
    completed = stop_reason=='cases_completed' or (stop_reason=='deadline' and (cfg['role']=='receiver' or phase=='observe'))
    return 0 if completed else 2


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    cfg = json.loads(a.config.read_text())
    if cfg.get('event_mode') == 'natural':
        if not 8 <= cfg['max_duration_s'] <= 1205 or len(cfg['channels']) != 4 or cfg['initial_path'] not in (0, 1) or cfg['cases']:
            raise ValueError('Bounded natural observation with dual clock channels required')
    elif not 8 <= cfg['max_duration_s'] <= 1200 or len(cfg['channels']) != 3 or cfg['cases'] not in ([0,1], [1,0]):
        raise ValueError('Bounded two-direction configuration required')
    raise SystemExit(run(cfg, a.output))
