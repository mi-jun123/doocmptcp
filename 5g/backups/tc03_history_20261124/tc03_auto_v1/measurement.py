"""Wide numerical measurement range, separate from targets and traffic shaping."""
import math
from fractions import Fraction

DEFAULT_REFERENCES = {'A': 1000.0, 'B': 1000.0, 'C': 2000.0}


def finite_rate(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = float(value)
    except (ValueError, OverflowError):
        return None
    return result if math.isfinite(result) and result >= 0 else None


def throughput_mbps(byte_count, seconds):
    """No nominal-rate ceiling. Invalid observations remain unknown, never zero."""
    if type(byte_count) is not int or byte_count < 0:
        return None
    duration = finite_rate(seconds)
    if duration is None or duration <= 0:
        return None
    try:
        return finite_rate((byte_count / duration) * (8 / 1e6))
    except (ValueError, OverflowError, ZeroDivisionError):
        return None


def reference_ranges(config):
    values = config.get('measurement_reference_mbps', DEFAULT_REFERENCES)
    if not isinstance(values, dict) or set(values) != set(DEFAULT_REFERENCES):
        raise ValueError('measurement_reference_mbps must define A, B and C')
    result = {}
    for mode, value in values.items():
        rate = finite_rate(value)
        if rate is None or rate <= 0:
            raise ValueError('Measurement reference must be finite and positive: ' + mode)
        result[mode] = rate
    return result


def reference_check(mode, value, references):
    rate = finite_rate(value)
    return dict(reference_max_mbps=references[mode],
                above_reference=None if rate is None else rate > references[mode],
                policy='advisory only; measured values are not clipped or used to change traffic limits')


def percentage_gain(aggregate, baseline):
    aggregate, baseline = finite_rate(aggregate), finite_rate(baseline)
    if aggregate is None or baseline is None or baseline <= 0:
        return None
    result = 100 * (aggregate / baseline - 1)
    return result if math.isfinite(result) else None


def paired_gains(windows):
    """Compare the 35/150% thresholds exactly, before rounding rates to floats."""
    def fraction(mode):
        aggregate, baseline = windows.get('C'), windows.get(mode)
        if not aggregate or not baseline:
            return None
        for window in (aggregate, baseline):
            if throughput_mbps(window.get('unique_bytes'), window.get('window_s')) is None:
                return None
        if baseline['unique_bytes'] <= 0:
            return None
        c = Fraction(aggregate['unique_bytes']) / Fraction(str(aggregate['window_s']))
        b = Fraction(baseline['unique_bytes']) / Fraction(str(baseline['window_s']))
        return 100 * (c / b - 1)
    first, second = fraction('A'), fraction('B')
    def display(value):
        if value is None:return None
        try:result=float(value)
        except OverflowError:return None
        return result if math.isfinite(result) else None
    g5, radio = display(first), display(second)
    passed = None if g5 is None or radio is None else first >= 35 and second >= 150
    return g5, radio, passed


def axis_upper(values):
    """Fit actual values with headroom; reference ranges do not flatten the plot."""
    values = [rate for value in values if (rate := finite_rate(value)) is not None]
    observed = max(values + [1.0])
    proposed = observed * 1.1
    return proposed if math.isfinite(proposed) else observed
