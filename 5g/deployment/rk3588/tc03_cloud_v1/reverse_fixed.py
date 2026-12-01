"""Independent B-first rate calculation for an A/B/C cloud ingress comparison."""

from fractions import Fraction

from auto_plan import AutoPaused

ENDPOINT = ('49.235.168.27', 35943)
ALGORITHM = 'rmptcp'


def plan(options):
    if (not isinstance(options, dict) or set(options) != {'b_mbps', 'radio_ratio'}
            or any(type(options[key]) not in (int, float) for key in options)):
        raise ValueError('reverse_fixed requires finite b_mbps and radio_ratio')
    if not .001024 <= options['b_mbps'] <= 10_000 or not .5 <= options['radio_ratio'] <= .5625:
        raise ValueError('Reverse fixed B rate or radio ratio is outside the TC03 design range')
    radio = Fraction(str(options['b_mbps'])) * 1_000_000
    rates = {'5g': radio / Fraction(str(options['radio_ratio'])), 'radio': radio}
    paths = {}
    for key, rate in rates.items():
        # HTB stores byte/s. Round down to stay within the configured limit.
        bps = int(rate // 8) * 8
        paths[key] = dict(rate_bps=bps, ceil_bps=bps)
    return dict(design='fixed_B_inverse_A', options=options, paths=paths, lease_s=150,
                units='cloud_ingress_bits_per_second', c_5g_unlimited=True, c_radio_unlimited=True)


def validate_config(config):
    options = config.get('reverse_fixed')
    if options is None:
        return
    plan(options)
    if (config.get('profile') != 'formal' or config.get('modes') != ['A', 'B', 'C']
            or config.get('congestion_control') != ALGORITHM or config.get('local_test')
            or config.get('max_mbps') is not None or config.get('auto_shaping', {}).get('enabled')
            or config.get('shaping_backend') != 'cloud_ingress'
            or (config['server_ipv4'], config['server_port']) != ENDPOINT
            or config.get('interfaces', {'5g':'wwan0', 'radio':'eth1'}) != {'5g':'wwan0', 'radio':'eth1'}):
        raise ValueError('Reverse fixed scheme requires a standalone cloud ABC run with scoped rmptcp')


class FixedSession:
    def __init__(self, lease, hello, sock):
        self.lease = lease
        self.mode = hello['mode']
        self.path = {'A': '5g', 'B': 'radio'}[self.mode]
        peer, local = sock.getpeername(), sock.getsockname()
        self.primary = (*peer, *local)
        self.start = self.end = None
        self.finished = False
        self.lease.add_flow(self.primary, self.path, hello['session_id'])

    def sync(self, evidence):
        if self.finished or not self.start:
            return
        self.verify_capture(evidence)

    def verify_capture(self, evidence):
        if (not evidence.get('capable_confirmed') or evidence.get('capture_error')
                or evidence.get('capture_drops') != 0):
            raise AutoPaused('REVERSE_FIXED_PRIMARY_CAPTURE_INCOMPLETE')
        for row in evidence['flows']:
            if row.get('incoming_payload_bytes', 0) and tuple(row['key']) != self.primary:
                raise AutoPaused('REVERSE_FIXED_UNSHAPED_SUBFLOW')

    def window_start(self, evidence):
        self.verify_capture(evidence)
        self.start = self.lease.snapshot(self.mode + '_window_start')

    def window_end(self):
        self.end = self.lease.snapshot(self.mode + '_window_end')

    def finish(self, success):
        self.finished = True
        self.lease.__exit__(None, None, None)
        restored = bool(self.lease.result.get('restored'))
        if not (success and self.start and self.end and restored):
            raise AutoPaused('REVERSE_FIXED_WINDOW_OR_CLEANUP_UNVERIFIED')
        deltas = {path: self.end['class_bytes'][path] - self.start['class_bytes'][path]
                  for path in ('5g', 'radio')}
        if deltas[self.path] <= 0 or any(value for path, value in deltas.items() if path != self.path):
            raise AutoPaused('REVERSE_FIXED_CLASS_MISMATCH')
        return dict(enabled=True, verified=True, cleanup_verified=True, mode=self.mode,
                    location='cloud_eth0_ingress_owned_IFB', path=self.path,
                    cap_bps=self.lease.plan['paths'][self.path]['rate_bps'],
                    class_byte_deltas=deltas, class_bytes_are_goodput=False,
                    window_start_checkpoint=self.start, window_end_checkpoint=self.end)
