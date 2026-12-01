"""Candidate rolling qualification. Pure Python, integer monotonic timestamps.

Historical replies never establish current availability. Failure detection and
service admission are separate. These defaults are experimental, not a 200 ms SLA.
"""
from collections import OrderedDict, deque
from dataclasses import asdict, dataclass
import math

VERSION = 'tc04-rolling-v1'
DATA_ACK, HEARTBEAT_ACK = 2, 4


@dataclass(frozen=True)
class PolicyConfig:
    failure_timeout_ms: int = 450
    rtt_limit_ms: int = 150
    service_fresh_ms: int = 180
    confirmation_window_ms: int = 150
    min_confirmations: int = 3
    min_send_span_ms: int = 20
    return_stable_ms: int = 500
    min_dwell_ms: int = 1500
    heartbeat_period_ms: int = 20
    auto_return_preferred: bool = False
    preferred_path: int = 0
    diagnostic_retention_ms: int = 20000
    max_pending: int = 2048
    max_diagnostics: int = 4096

    def __post_init__(self):
        for name, value in asdict(self).items():
            if name == 'auto_return_preferred':
                if type(value) is not bool: raise ValueError(name + ' must be bool')
            elif type(value) is not int or not math.isfinite(value):
                raise ValueError(name + ' must be a finite integer')
        if self.preferred_path not in (0, 1): raise ValueError('preferred_path')
        if self.heartbeat_period_ms not in (10, 20): raise ValueError('heartbeat period must be 10 or 20 ms')
        if not 10 <= self.rtt_limit_ms <= self.service_fresh_ms <= self.failure_timeout_ms <= 2000:
            raise ValueError('Require 10 <= RTT limit <= service freshness <= failure timeout <= 2000 ms')
        if not 20 <= self.confirmation_window_ms <= 1000: raise ValueError('confirmation window')
        if not 2 <= self.min_confirmations <= 32: raise ValueError('confirmation count')
        if not 1 <= self.min_send_span_ms <= self.confirmation_window_ms: raise ValueError('send span')
        if not 100 <= self.return_stable_ms <= 10000 or not 0 <= self.min_dwell_ms <= 30000:
            raise ValueError('return stability/dwell')
        if not self.rtt_limit_ms < self.diagnostic_retention_ms <= 60000: raise ValueError('diagnostic retention')
        if not 32 <= self.max_pending <= 8192 or not 32 <= self.max_diagnostics <= 16384:
            raise ValueError('bounded ledger capacity')

    @classmethod
    def from_mapping(cls, value):
        return cls(**value)


class AckLedger:
    """Expire control matching by time, retaining bounded diagnostic witnesses.

    All expired/capacity/duplicate ACKs remain ineligible even if an origin can be
    found for diagnostic RTT. Pruning happens independently of a count threshold.
    """
    def __init__(self, cfg):
        self.cfg = cfg
        self.pending = OrderedDict()
        self.history = OrderedDict()

    def _archive(self, key, sent_ns, now_ns, reason):
        self.history[key] = (sent_ns, now_ns, reason)
        self.history.move_to_end(key)
        while len(self.history) > self.cfg.max_diagnostics: self.history.popitem(last=False)

    def prune(self, now_ns):
        cutoff = now_ns - self.cfg.rtt_limit_ms * 1_000_000
        expired = 0
        while self.pending and next(iter(self.pending.values())) < cutoff:
            key, sent = self.pending.popitem(last=False)
            self._archive(key, sent, now_ns, 'expired'); expired += 1
        cutoff = now_ns - self.cfg.diagnostic_retention_ms * 1_000_000
        while self.history and next(iter(self.history.values()))[1] < cutoff:
            self.history.popitem(last=False)
        return expired

    def sent(self, key, sent_ns):
        self.prune(sent_ns)
        if key in self.pending or key in self.history: raise ValueError('Transmit identity reused')
        self.pending[key] = sent_ns
        while len(self.pending) > self.cfg.max_pending:
            k, t = self.pending.popitem(last=False)
            self._archive(k, t, sent_ns, 'capacity_evicted')

    def acknowledge(self, key, now_ns):
        self.prune(now_ns)
        if key in self.pending:
            sent = self.pending.pop(key)
            self._archive(key, sent, now_ns, 'already_acknowledged')
            return {'status': 'matched', 'sent_ns': sent, 'control_eligible': True}
        if key in self.history:
            sent, _, reason = self.history[key]
            return {'status': reason, 'sent_ns': sent, 'control_eligible': False}
        return {'status': 'unknown', 'sent_ns': None, 'control_eligible': False}


class RollingHealth:
    def __init__(self, cfg):
        self.cfg = cfg
        self.frontier_ns = self.data_frontier_ns = None
        self.last_reply_ns = self.last_rtt_ns = None
        self.good = deque(maxlen=128)
        self.return_good_since_ns = None
        self.rejected = 0

    @property
    def frontier(self):
        return None if self.frontier_ns is None else self.frontier_ns / 1e9

    @property
    def data_frontier(self):
        return None if self.data_frontier_ns is None else self.data_frontier_ns / 1e9

    def observe(self, sent_ns, recv_ns, kind, seq, eligible=True):
        self.last_reply_ns = recv_ns
        self.last_rtt_ns = None if sent_ns is None else recv_ns - sent_ns
        if not eligible or sent_ns is None:
            self.rejected += 1; return 'unmatched_or_expired'
        rtt = recv_ns - sent_ns
        if not 0 <= rtt <= self.cfg.rtt_limit_ms * 1_000_000:
            self.rejected += 1; return 'rtt_exceeded' if rtt >= 0 else 'invalid_time_order'
        identity = (kind, seq)
        if any(item[2] == identity for item in self.good):
            self.rejected += 1; return 'duplicate'
        self.frontier_ns = max(self.frontier_ns if self.frontier_ns is not None else sent_ns, sent_ns)
        if kind == 'data':
            self.data_frontier_ns = max(self.data_frontier_ns if self.data_frontier_ns is not None else sent_ns, sent_ns)
        self.good.append((recv_ns, sent_ns, identity))
        return 'accepted'

    def snapshot(self, now_ns):
        cutoff = now_ns - self.cfg.confirmation_window_ms * 1_000_000
        while self.good and self.good[0][0] < cutoff: self.good.popleft()
        age = None if self.frontier_ns is None else now_ns - self.frontier_ns
        alive = age is not None and 0 <= age < self.cfg.failure_timeout_ms * 1_000_000
        fresh = age is not None and 0 <= age <= self.cfg.service_fresh_ms * 1_000_000
        span = max((g[1] for g in self.good), default=0) - min((g[1] for g in self.good), default=0)
        fast_ready = (fresh and len(self.good) >= self.cfg.min_confirmations
                      and span >= self.cfg.min_send_span_ms * 1_000_000)
        if not fast_ready: self.return_good_since_ns = None
        elif self.return_good_since_ns is None: self.return_good_since_ns = now_ns
        return_ready = (fast_ready and now_ns - self.return_good_since_ns >= self.cfg.return_stable_ms * 1_000_000)
        state = 'service_ready' if fast_ready else 'reachable' if fresh else 'degraded' if alive else 'historical_reply' if self.last_reply_ns is not None else 'unobserved'
        return dict(state=state, alive=alive, fresh=fresh, fast_ready=fast_ready, return_ready=return_ready,
                    frontier_ns=self.frontier_ns, data_frontier_ns=self.data_frontier_ns,
                    age_ms=None if age is None else age / 1e6,
                    last_reply_ns=self.last_reply_ns,
                    last_rtt_ms=None if self.last_rtt_ns is None else self.last_rtt_ns / 1e6,
                    confirmations=len(self.good), send_span_ms=span / 1e6, rejected_acks=self.rejected,
                    return_good_since_ns=self.return_good_since_ns)

    def suppress_heartbeat(self, now, last_data_send, period):
        return (last_data_send is not None and now-last_data_send < 2*period
                and self.data_frontier is not None and 0 <= now-self.data_frontier < .7*self.cfg.service_fresh_ms/1000)


class SwitchPolicy:
    def __init__(self, cfg):
        self.cfg = cfg
        self.last_switch_ns = None

    def choose(self, active, states, business_stale, now_ns, allow_return=False):
        other = 1-active
        if not states[active]['alive'] or business_stale:
            if states[other]['fast_ready']:
                return other, 'emergency_failover'
            return active, 'waiting_target_service_ready'
        dwell_ok = self.last_switch_ns is None or now_ns-self.last_switch_ns >= self.cfg.min_dwell_ms*1_000_000
        if (allow_return and self.cfg.auto_return_preferred and active != self.cfg.preferred_path
                and states[self.cfg.preferred_path]['return_ready'] and dwell_ok):
            return self.cfg.preferred_path, 'preferred_return'
        return active, 'hold'

    def switched(self, now_ns):
        self.last_switch_ns = now_ns
