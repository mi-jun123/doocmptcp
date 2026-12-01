"""TC03 CLI. Board/runtime code uses only the Python standard library."""
import argparse
from pathlib import Path
import signal
import threading
import time
from common import RADIO_GATEWAY_IPV4,digest,read_json,validate_config,write_json
from sender_devices import SENDERS

def parser():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
    f=sub.add_parser('preflight');f.add_argument('--config',type=Path,required=True);f.add_argument('--output',type=Path,required=True)
    for action in ('send','pair'):
        f=sub.add_parser(action);f.add_argument('--config',type=Path,required=True);f.add_argument('--output',type=Path,required=True)
        if action=='send':f.add_argument('--mode',choices=['A','B','C'],required=True)
        else:
            f.add_argument('--stage',choices=['A','B','C'])
            f.add_argument('--resume-from',type=Path,action='append',default=[])
    f=sub.add_parser('receive');f.add_argument('--host',default='0.0.0.0');f.add_argument('--port',type=int,default=35943)
    f.add_argument('--output',type=Path,required=True);f.add_argument('--seconds',type=float,default=600)
    f.add_argument('--transport',choices=['mptcp','tcp'],default='mptcp')
    f.add_argument('--stage',choices=['A','B','C'])
    f.add_argument('--resume-from',type=Path,action='append',default=[])
    f=sub.add_parser('gateway');f.add_argument('--run-id',required=True);f.add_argument('--bind',default=RADIO_GATEWAY_IPV4)
    f.add_argument('--port',type=int,default=35944);f.add_argument('--server',default='49.235.168.27')
    f.add_argument('--data-port',type=int,default=35943)
    f.add_argument('--expected-uplink',choices=['wwan0','eth0'])
    f.add_argument('--sender-device',choices=SENDERS,default='206')
    f.add_argument('--output',type=Path,required=True);f.add_argument('--seconds',type=float,default=600)
    f=sub.add_parser('report');f.add_argument('--input',type=Path,required=True);f.add_argument('--output',type=Path,required=True)
    f.add_argument('--gateway',type=Path);f.add_argument('--cloud',type=Path)
    return p

def main():
    a=parser().parse_args()
    if a.action=='receive':
        from receiver import main as receive
        return receive(a)
    if a.action=='gateway':
        if not 1<=a.seconds<=3600:raise ValueError('Gateway observation bound is 1..3600s')
        from gateway import observe
        return observe(a)
    if a.action=='report':
        from report import analyze
        r=analyze(a.input,a.output,a.gateway,a.cloud);print(r['status']);return
    c=validate_config(read_json(a.config))
    from auto_plan import settings as auto_settings
    auto_enabled=auto_settings(c)['enabled']
    split=c.get('profile')=='split'
    stage=getattr(a,'stage',None)
    resume_from=getattr(a,'resume_from',[])
    if (stage and not split) or (resume_from and not stage):
        raise ValueError('Stage and resume history require a split pair and an explicit stage')
    if c.get('reverse_fixed') and a.action=='send':
        raise ValueError('Reverse fixed shaping requires the complete pair entry')
    if split and (a.action=='send' or not auto_enabled or c.get('shaping_backend')!='cloud_ingress'
                  or not c['auto_shaping'].get('c_5g_unlimited')):
        raise ValueError('Split profile requires a cloud ABC pair with B-only shaping')
    from sender import preflight,run_case
    if a.action=='preflight':
        a.output.mkdir(parents=True,exist_ok=False)
        if not c.get('local_test'):
            from cc_gate import TARGET,configured_target,ensure_rmptcp,ensure_system,paused
            target=configured_target(c)
            if c.get('congestion_control',TARGET)!=target:cc_check=paused('CONFIG_TARGET_MISMATCH',target=target)
            else:cc_check=ensure_rmptcp() if target=='rmptcp' else ensure_system()
            write_json(a.output/'cc_check.json',cc_check);print(cc_check['message'],flush=True)
            if not cc_check['ready']:raise SystemExit(2)
        checks={m:preflight(c,m) for m in c.get('modes',['A','B','C'])};write_json(a.output/'preflight.json',checks)
        for m,r in checks.items():print(m,':',r['problems'] or 'path prerequisites available',r['warnings'])
        raise SystemExit(2 if any(r['problems'] for r in checks.values()) else 0)
    stop=threading.Event()
    for sig in (signal.SIGINT,signal.SIGTERM):signal.signal(sig,lambda *_:stop.set())
    if a.action=='send':
        if auto_enabled:raise ValueError('A-driven shaping requires the complete pair entry; isolated send is refused')
        r=run_case(c,a.mode,a.output,stop);raise SystemExit(0 if r['status']=='COMPLETE' else 2)
    a.output.mkdir(parents=True,exist_ok=False);write_json(a.output/'config.json',c)
    write_json(a.output/'source_sha256.json',{p.name:digest(p) for p in Path(__file__).parent.glob('*.py')})
    results=[];began=time.monotonic();owned=[];cc_pause=None;auto_pause=None;auto_result=None
    if auto_enabled:
        if split:
            from cloud_flow import execute
            if stage:
                from functools import partial
                case=partial(run_case,set_default_cc=False)
                results,cc_pause,auto_pause,auto_result=execute(c,a.output,stop,case,stage=stage,resume_from=resume_from)
            else:
                from stage_control import StageControl
                results,cc_pause,auto_pause,auto_result=execute(c,a.output,stop,run_case,admit=StageControl(a.output,stop))
        else:
            if c.get('shaping_backend')=='cloud_ingress':from cloud_flow import execute
            else:from auto_flow import execute
            results,cc_pause,auto_pause,auto_result=execute(c,a.output,stop,run_case)
    for mode in ([] if auto_enabled else c.get('modes',['A','B','C'])):
        if mode not in ('A','B','C'):raise ValueError('Invalid mode')
        if stop.is_set() or time.monotonic()-began>420:break
        result=run_case(c,mode,a.output/mode,stop,previous_endpoints=owned)
        results.append(result)
        if result.get('pause_requested'):
            cc_pause=result['pause_reason'];write_json(a.output/'pause.json',cc_pause)
            print('已暂停测试：'+cc_pause['message'],flush=True);break
        if c.get('reverse_fixed') and result['status']!='COMPLETE':break
        for item in result.get('owned_endpoint_tuples',[]):
            if item not in owned:owned.append(item)
        stop.wait(1)
    pair=dict(results=results,cancelled=stop.is_set(),paused=bool(cc_pause or auto_pause),
              pause_reason=cc_pause or auto_pause,auto_shaping=auto_result,elapsed_s=time.monotonic()-began)
    if stage is not None:pair['stage']=stage
    write_json(a.output/'pair_result.json',pair)
    from report import analyze
    report=analyze(a.output,a.output/'analysis')
    print('Report:',a.output/'analysis/report.html','status:',report['status'])
    expected=[stage] if stage is not None else c.get('modes',['A','B','C'])
    complete=(not (cc_pause or auto_pause) and len(results)==len(expected)
              and all(r['status']=='COMPLETE' for r in results))
    raise SystemExit(0 if complete and (stage is None or not pair['cancelled']) else 2)

if __name__=='__main__':main()
