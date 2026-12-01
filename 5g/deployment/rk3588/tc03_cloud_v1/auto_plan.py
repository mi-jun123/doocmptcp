"""Derive and freeze path budgets after the unrestricted A observation."""
from fractions import Fraction
import math

from measurement import finite_rate, throughput_mbps


class AutoPaused(RuntimeError):
    def __init__(self, reason, detail=''):
        self.result=dict(ready=False, reason=reason,
            message='已暂停A基线驱动限速：'+reason+('；'+str(detail) if detail else ''))
        super().__init__(self.result['message'])


def settings(config):
    value=config.get('auto_shaping', {'enabled':False})
    if not isinstance(value,dict) or type(value.get('enabled',False)) is not bool:
        raise ValueError('auto_shaping.enabled must be boolean')
    defaults=dict(enabled=False, radio_ratio=.54, wire_factor_5g=1.05,
                  wire_factor_radio=1.20, radio_target_tolerance=.10, lease_s=300,
                  c_radio_unlimited=False,c_5g_unlimited=False)
    if set(value)-set(defaults):raise ValueError('Unknown auto_shaping option')
    result=dict(defaults,**value)
    for key in ('c_radio_unlimited','c_5g_unlimited'):
        if type(result[key]) is not bool:raise ValueError('auto_shaping.'+key+' must be boolean')
    if not result['enabled']:return result
    if (result['c_radio_unlimited'] or result['c_5g_unlimited']) and config.get('shaping_backend')!='cloud_ingress':
        raise ValueError('C unlimited paths require the cloud_ingress backend')
    if result['c_5g_unlimited'] and not result['c_radio_unlimited']:
        raise ValueError('C 5G unlimited requires C radio unlimited as well')
    if config.get('modes',['A','B','C'])!=['A','B','C']:
        raise ValueError('A-driven shaping requires fixed A -> B -> C order')
    if config.get('max_mbps') is not None:
        raise ValueError('A-driven shaping requires max_mbps=null')
    for key in ('radio_ratio','wire_factor_5g','wire_factor_radio','radio_target_tolerance'):
        number=finite_rate(result[key])
        if number is None or number<=0:raise ValueError('Invalid auto_shaping.'+key)
    if not .50<=result['radio_ratio']<=.5625:
        raise ValueError('radio_ratio must be 0.50..0.5625 for the 90% reference-efficiency design')
    if any(not 1<=result[k]<=1.25 for k in ('wire_factor_5g','wire_factor_radio')):
        raise ValueError('wire factors must be 1..1.25; design estimates, not measured efficiencies')
    if not 0<result['radio_target_tolerance']<=.25:raise ValueError('Invalid radio target tolerance')
    if type(result['lease_s']) is not int or not 240<=result['lease_s']<=360:
        raise ValueError('Auto shaping lease must be 240..360s')
    if config.get('interfaces',{'5g':'wwan0','radio':'eth1'})!={'5g':'wwan0','radio':'eth1'} and not config.get('local_test'):
        raise ValueError('A-driven shaping is scoped to 206 wwan0/eth1')
    return result


def make_plan(config, observation):
    options=settings(config)
    rr=observation.get('receiver_result')
    if not rr or observation.get('status')!='COMPLETE' or observation.get('error') or not rr.get('complete_window') or rr.get('status')!='COMPLETE':
        raise AutoPaused('A_INCOMPLETE_OR_FAILED')
    if rr.get('mode')!='A' or rr.get('run_id')!=config['run_id'] or rr.get('pair_id')!=config['pair_id']:
        raise AutoPaused('A_IDENTITY_MISMATCH')
    if rr.get('session_id')!=observation.get('session_id'):
        raise AutoPaused('A_SESSION_MISMATCH')
    if not config.get('local_test') and not (observation.get('path_and_counter_evidence',{}).get('path_evidence') or {}).get('verified'):
        raise AutoPaused('A_PATH_EVIDENCE_MISSING')
    window=rr.get('window',{})
    rate=throughput_mbps(window.get('unique_bytes'),window.get('window_s'))
    if rate is None or rate<=0:raise AutoPaused('A_RATE_MISSING_ZERO_OR_INVALID')
    if window.get('window_s')!=config.get('window_s',60) or window.get('n')!=config.get('n',10):
        raise AutoPaused('A_WINDOW_MISMATCH')
    a_bps=Fraction(window['unique_bytes']*8)/Fraction(str(window['window_s']))
    ratio=Fraction(str(options['radio_ratio']))
    paths={}
    for name,share in [('5g',Fraction(1)),('radio',ratio)]:
        wire_factor=Fraction(str(options['wire_factor_'+name]))
        # Quantize upward to a whole byte/s because HTB stores rate in byte/s.
        bytes_per_s=math.ceil(a_bps*share*wire_factor/8)
        bps=bytes_per_s*8
        if not 1024<=bps<=100_000_000_000:
            raise AutoPaused('PATH_RATE_OUTSIDE_IMPLEMENTED_TC_RANGE',name+'='+str(bps)+' bit/s; measurement retained, no clipping')
        paths[name]=dict(interface=config.get('interfaces',{'5g':'wwan0','radio':'eth1'})[name],
            effective_target_mbps=float(a_bps*share/1_000_000), rate_bps=bps, ceil_bps=bps,
            wire_factor=float(wire_factor), factor_basis='design estimate; requires calibration; not a measured protocol efficiency')
    unlimited=options['c_radio_unlimited'];both=options['c_5g_unlimited']
    return dict(design='A_unshaped_B_radio_C_unshaped_v3' if both else 'A_unshaped_B_radio_C_5g_radio_unlimited_v2' if unlimited else 'A_unshaped_then_frozen_BC_paths_v1',run_id=config['run_id'],pair_id=config['pair_id'],
        baseline_A=dict(session_id=rr['session_id'],unique_bytes=window['unique_bytes'],window_s=window['window_s'],mbps=rate),
        paths=paths, radio_ratio=float(ratio), lease_s=options['lease_s'],
        radio_target_tolerance=options['radio_target_tolerance'],
        target_c_mbps=max(1.35*rate,2.5*paths['radio']['effective_target_mbps']),
        c_total_cap_bps=None, c_radio_unlimited=unlimited,c_5g_unlimited=both,
        frozen_after_A=True, retune_after_B=False,
        scope=dict(server=config['server_ipv4'],port=config['server_port'],protocol='IPv4/TCP'),
        note=('A and C have no test shaper; only B radio is capped. B shaper is fully released before C. Stored 5G rate is an unused legacy planning reference, not a C limit. '
              if both else 'A has no test shaper; B radio is capped; C radio bypasses the test shaper and C 5G uses the frozen A-derived quota. '
              if unlimited else 'A has no test shaper; B and C reuse identical radio quota. C also uses the frozen 5G quota. ')
              +'Gains use actual A/B/C, never these targets.')


def case_path_limits(plan, mode):
    if mode=='A':return {}
    if mode=='B':return {'radio':plan['paths']['radio']}
    if mode=='C':return {'5g':None if plan.get('c_5g_unlimited',False) else plan['paths']['5g'],
                         'radio':None if plan.get('c_radio_unlimited',False) else plan['paths']['radio']}
    raise ValueError('Invalid shaping mode')


def radio_condition(plan, actual_mbps):
    actual=finite_rate(actual_mbps);target=plan['paths']['radio']['effective_target_mbps']
    ratio=None if actual is None else actual/target
    return dict(actual_mbps=actual,target_mbps=target,actual_target_ratio=ratio,
                within_frozen_target_band=None if ratio is None else abs(ratio-1)<=plan['radio_target_tolerance'],
                tolerance=plan['radio_target_tolerance'],limits_changed=False)
