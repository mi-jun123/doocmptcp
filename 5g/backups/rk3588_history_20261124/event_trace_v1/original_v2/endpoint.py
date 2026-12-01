"""Bounded dual-path synthetic business sink/source; no network configuration writes.

Application fault injection drops this process's selected channel only.
DATA_ACK is emitted after delivery into this experiment's in-memory sink.
"""
import argparse
from collections import Counter
import datetime
import json
from pathlib import Path
import select
import signal
import socket
import time

from protocol import (DATA, DATA_ACK, HEARTBEAT, HEARTBEAT_ACK, NAMES, PATHS,
                      Health, encode, decode)


def wall():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat()


def open_channel(channel):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
        if channel.get('interface'):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, channel['interface'].encode() + b'\0')
        sock.bind(tuple(channel['local']))
        sock.setblocking(False)
        return sock
    except Exception:
        sock.close()
        raise


def refresh_channels(sockets, indices, channels, health, pending, record):
    """Rebind this process's socket after interface recreation, without OS reconfiguration."""
    for path, channel in enumerate(channels):
        if not channel.get('interface'):
            continue
        try:
            index = socket.if_nametoindex(channel['interface'])
        except OSError:
            index = None
        if index == indices[path] and ((index is None) == (sockets[path] is None)):
            continue
        old_index = indices[path]
        if sockets[path] is not None:
            sockets[path].close()
        sockets[path] = None
        indices[path] = None
        health[path] = Health(health[path].timeout, health[path].qualify)
        for key in list(pending):
            if key[0] == path:
                pending.pop(key)
        if index is None:
            record('interface_disappeared', path=path, old_ifindex=old_index)
            continue
        try:
            sockets[path] = open_channel(channel)
            indices[path] = index
            record('socket_rebound', path=path, old_ifindex=old_index, new_ifindex=index)
        except OSError as exc:
            record('socket_rebind_pending', path=path, error=str(exc))


def run(cfg, output):
    output.mkdir(parents=True, exist_ok=True)
    stop = [False]
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.__setitem__(0, True))
    sockets, stats = [], Counter()
    health = [Health(cfg['timeout_ms'] / 1000, cfg['qualify_ms'] / 1000) for _ in PATHS]
    session = bytes.fromhex(cfg['session'])
    pending, delivered = {}, set()
    active = cfg['initial_path']
    sequence = 0
    hb_sequence = 0
    log = (output / 'events.jsonl').open('x', encoding='utf-8', buffering=65536)
    start = time.monotonic()
    business_start = start + cfg['warmup_s']
    business_end = business_start + cfg['duration_s']
    startup_limit = business_start + cfg.get('startup_grace_s', 0)
    deadline = business_end + cfg['drain_s'] + cfg.get('startup_grace_s', 0)
    next_data = business_start
    next_hb = [start, start]
    last_data = [None, None]
    next_sample = start
    next_flush = start
    next_interface_check = start
    indices = []
    previous_tick = start
    loop_max = 0.0
    fault_states = [False] * len(cfg['faults'])
    no_path = False
    first_business = True
    exit_reason = 'duration_complete'
    recv_high = -1
    errors = []
    episode_start = None

    def record(kind, t=None, **fields):
        row = dict(kind=kind, t=time.monotonic() if t is None else t, **fields)
        log.write(json.dumps(row, separators=(',', ':')) + '\n')

    def blocked(path, now):
        # The switch is applied and timestamped at the top of the event loop.
        return any(enabled and f['path'] == path for enabled, f in zip(fault_states, cfg['faults']))

    def transmit(kind, path, seq, now, payload=0):
        packet = encode(kind, path, cfg['role_id'], session, seq, payload)
        stats[f'attempt_{NAMES[kind]}_{path}'] += 1
        if blocked(path, now):
            record('drop_tx', t=now, message=NAMES[kind], path=path, seq=seq, bytes=len(packet))
            return False
        try:
            if sockets[path] is None:
                raise OSError('Experiment socket waiting for interface recovery')
            sockets[path].sendto(packet, tuple(cfg['channels'][path]['remote']))
        except OSError as exc:
            record('send_error', t=now, path=path, seq=seq, message=NAMES[kind], error=str(exc))
            stats['send_errors'] += 1
            return False
        stats[f'tx_{NAMES[kind]}_{path}'] += 1
        stats[f'tx_udp_bytes_{NAMES[kind]}_{path}'] += len(packet)
        record('tx', t=now, path=path, seq=seq, message=NAMES[kind], bytes=len(packet))
        if kind in (DATA, HEARTBEAT):
            pending[(path, kind, seq)] = now
        return True

    try:
        for channel in cfg['channels']:
            sockets.append(open_channel(channel))
            indices.append(socket.if_nametoindex(channel['interface']) if channel.get('interface') else None)
        record('start', t=start, wall_time=wall(), config=cfg, business_start=business_start,
               business_end=business_end, active=active)
        while not stop[0] and time.monotonic() < deadline:
            now = time.monotonic()
            loop_gap = now - previous_tick
            loop_max = max(loop_max, loop_gap)
            if loop_gap > .02:
                record('local_stall', t=now, gap_ms=loop_gap * 1000)
            previous_tick = now
            if now >= next_interface_check:
                refresh_channels(sockets, indices, cfg['channels'], health, pending, record)
                next_interface_check = now + .2
            elapsed = now - business_start
            for i, fault in enumerate(cfg['faults']):
                enabled = not first_business and fault['at_s'] <= elapsed < fault['at_s'] + fault['duration_s']
                if enabled != fault_states[i]:
                    if enabled and cfg.get('fault_targets_current_active', False):
                        fault['path'] = active
                    fault_states[i] = enabled
                    record('fault_start' if enabled else 'fault_end', t=now, fault_id=i,
                           path=fault['path'], active=active, next_data_seq=sequence,
                           scope='local_application_channel_tx_and_rx')
            # Bound each receive batch, so high packet rate cannot starve timers.
            available = [s for s in sockets if s is not None]
            readable = select.select(available, [], [], 0)[0] if available else []
            for sock in readable:
                path = sockets.index(sock)
                for _ in range(128):
                    try:
                        packet, source = sock.recvfrom(2048)
                    except BlockingIOError:
                        break
                    except OSError as exc:
                        record('receive_error', path=path, error=str(exc))
                        stats['receive_errors'] += 1
                        break
                    received = time.monotonic()
                    if source != tuple(cfg['channels'][path]['remote']):
                        stats['wrong_source'] += 1
                        continue
                    if blocked(path, received):
                        record('drop_rx', t=received, path=path, bytes=len(packet))
                        continue
                    try:
                        kind, seq, payload = decode(packet, session, path, 1 - cfg['role_id'])
                    except ValueError:
                        stats['invalid_packet'] += 1
                        continue
                    stats[f'rx_{NAMES[kind]}_{path}'] += 1
                    record('rx', t=received, path=path, seq=seq, message=NAMES[kind], bytes=len(packet))
                    if kind == DATA:
                        if seq not in delivered:
                            delivered.add(seq)
                            progress = seq > recv_high
                            recv_high = max(recv_high, seq)
                            record('deliver', path=path, seq=seq, payload_bytes=payload, progress=progress)
                            stats['delivered_bytes'] += payload
                        transmit(DATA_ACK, path, seq, time.monotonic())
                    elif kind == HEARTBEAT:
                        transmit(HEARTBEAT_ACK, path, seq, time.monotonic())
                    else:
                        request_kind = DATA if kind == DATA_ACK else HEARTBEAT
                        sent_at = pending.pop((path, request_kind, seq), None)
                        if sent_at is not None:
                            health[path].ack(sent_at, kind)
                            record('ack', t=received, path=path, seq=seq, message=NAMES[kind],
                                   sent_at=sent_at, rtt_ms=(received - sent_at) * 1000)
                        else:
                            stats['unmatched_ack'] += 1
            now = time.monotonic()
            alive = [h.tick(now) for h in health]
            ready = [h.ready(now) for h in health]
            if now >= business_start and first_business:
                if all(ready):
                    first_business = False
                    business_start = now
                    business_end = now + cfg['duration_s']
                    deadline = business_end + cfg['drain_s']
                    next_data = now
                    record('business_begin', t=now, active=active, business_start=business_start,
                           business_end=business_end, startup_wait_s=now-start)
                elif now >= startup_limit:
                    record('preflight_failed', t=now, ready=ready)
                    exit_reason = 'both_channels_not_ready'
                    break
            business_on = (not first_business and business_start <= now < business_end
                           and not any(a <= now - business_start < b for a, b in cfg['idle_windows']))
            if business_on and episode_start is None:
                episode_start = now
            elif not business_on:
                episode_start = None
            business_frontier = health[active].data_frontier
            business_stale = (episode_start is not None
                              and now - max(episode_start, business_frontier or episode_start) >= health[active].timeout)
            if not first_business and business_start <= now < business_end and not cfg['fixed_path']:
                if (not alive[active] or business_stale) and ready[1 - active]:
                    old = active
                    active = 1 - active
                    record('switch', t=now, old_path=old, new_path=active,
                           reason='business_confirmation_expired' if business_stale and alive[old] else 'confirmation_expired',
                           ages=[h.age(now) for h in health])
                    # Allow a new-path business ACK to arrive before declaring a service stall.
                    episode_start = now
                unavailable = not any(alive)
                if unavailable != no_path:
                    record('no_path' if unavailable else 'path_available', t=now)
                    no_path = unavailable
            if business_on and now >= next_data:
                record('generated', t=now, seq=sequence, path=active, payload_bytes=cfg['payload_bytes'])
                if transmit(DATA, active, sequence, now, cfg['payload_bytes']):
                    last_data[active] = now
                sequence += 1
                interval = cfg['payload_bytes'] * 8 / cfg['bitrate_bps']
                next_data = now + interval  # No catch-up burst after a scheduler stall.
            for path in (0, 1):
                if now >= next_hb[path]:
                    suppressed = (path == active and business_on and cfg['adaptive_heartbeat']
                                  and health[path].suppress_heartbeat(now, last_data[path], cfg['period_ms'] / 1000))
                    if suppressed:
                        stats[f'hb_suppressed_{path}'] += 1
                    else:
                        transmit(HEARTBEAT, path, hb_sequence, now)
                        hb_sequence += 1
                    next_hb[path] = now + cfg['period_ms'] / 1000
            for key, sent_at in list(pending.items()):
                if now - sent_at > 2:
                    pending.pop(key)
                    record('request_expired', t=now, path=key[0], message=NAMES[key[1]], seq=key[2], sent_at=sent_at)
            if now >= next_sample:
                record('health', t=now, active=active, ages=[h.age(now) for h in health],
                       data_ages=[now - h.data_frontier if h.data_frontier is not None else None for h in health],
                       alive=alive, ready=ready, business_on=business_on)
                next_sample = now + .02
            if now >= next_flush:
                log.flush()
                next_flush = now + .2
            time.sleep(.0005)
        if stop[0]:
            exit_reason = 'signal_stopped'
    except Exception as exc:
        errors.append(repr(exc))
        exit_reason = 'exception'
        record('exception', error=repr(exc))
    finally:
        for sock in sockets:
            if sock is not None:
                sock.close()
        record('stop', reason=exit_reason, wall_time=wall(), counters=dict(stats),
               generated=sequence, unique_delivered=len(delivered), loop_max_ms=loop_max * 1000, errors=errors)
        log.close()
        (output / 'endpoint_summary.json').write_text(json.dumps(dict(
            reason=exit_reason, counters=dict(stats), generated=sequence,
            unique_delivered=len(delivered), loop_max_ms=loop_max * 1000, errors=errors), indent=2) + '\n')
    return 0 if exit_reason == 'duration_complete' else 2


def validate(cfg):
    if not 5 <= cfg['period_ms'] <= 100 or not 50 <= cfg['timeout_ms'] <= 500:
        raise ValueError('Timing bounds')
    if not 1 <= cfg['duration_s'] <= 90 or not 1 <= cfg['warmup_s'] <= 10 or not 0 <= cfg['drain_s'] <= 5:
        raise ValueError('Finite experiment bounds')
    if not 0 <= cfg.get('startup_grace_s', 0) <= 10:
        raise ValueError('Startup grace bound')
    if not 64 <= cfg['payload_bytes'] <= 1100 or not 1000 <= cfg['bitrate_bps'] <= 2_000_000:
        raise ValueError('Traffic bounds')
    if len(bytes.fromhex(cfg['session'])) != 16 or cfg['role_id'] not in (0, 1):
        raise ValueError('Session/role')
    if cfg['initial_path'] not in (0, 1) or len(cfg['channels']) != 2:
        raise ValueError('Channels')
    for f in cfg['faults']:
        if f['path'] not in (0, 1) or f['at_s'] < 0 or not 0 < f['duration_s'] <= 15:
            raise ValueError('Fault bounds')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    configuration = json.loads(args.config.read_text())
    validate(configuration)
    raise SystemExit(run(configuration, args.output))
