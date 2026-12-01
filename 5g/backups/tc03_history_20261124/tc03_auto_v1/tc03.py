"""TC03 CLI. Board/runtime code uses only the Python standard library."""
import argparse
from pathlib import Path
import signal
import threading
import time
from common import digest,read_json,validate_config,write_json

def parser():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
    f=sub.add_parser('preflight');f.add_argument('--config',type=Path,required=True);f.add_argument('--output',type=Path,required=True)
    for action in ('send','pair'):
        f=sub.add_parser(action);f.add_argument('--config',type=Path,required=True);f.add_argument('--output',type=Path,required=True)
        if action=='send':f.add_argument('--mode',choices=['A','B','C'],required=True)
    f=sub.add_parser('receive');f.add_argument('--host',default='0.0.0.0');f.add_argument('--port',type=int,default=35943)
    f.add_argument('--output',type=Path,required=True);f.add_argument('--seconds',type=float,default=600)
    f.add_argument('--transport',choices=['mptcp','tcp'],default='mptcp')
    f=sub.add_parser('gateway');f.add_argument('--run-id',required=True);f.add_argument('--bind',default='192.168.1.201')
    f.add_argument('--port',type=int,default=35944);f.add_argument('--server',default='49.235.168.27')
    f.add_argument('--data-port',type=int,default=35943)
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
    from sender import preflight,run_case
    if a.action=='preflight':
        a.output.mkdir(parents=True,exist_ok=False)
        if not c.get('local_test'):
            from cc_gate import ensure_system,paused
            cc_check=ensure_system() if c.get('congestion_control','rmptcp')=='rmptcp' else paused('CONFIG_TARGET_MISMATCH')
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
        from auto_flow import execute
        results,cc_pause,auto_pause,auto_result=execute(c,a.output,stop,run_case)
    for mode in ([] if auto_enabled else c.get('modes',['A','B','C'])):
        if mode not in ('A','B','C'):raise ValueError('Invalid mode')
        if stop.is_set() or time.monotonic()-began>420:break
        result=run_case(c,mode,a.output/mode,stop,previous_endpoints=owned)
        results.append(result)
        if result.get('pause_requested'):
            cc_pause=result['pause_reason'];write_json(a.output/'pause.json',cc_pause)
            print('已暂停测试：'+cc_pause['message'],flush=True);break
        for item in result.get('owned_endpoint_tuples',[]):
            if item not in owned:owned.append(item)
        stop.wait(1)
    write_json(a.output/'pair_result.json',dict(results=results,cancelled=stop.is_set(),paused=bool(cc_pause or auto_pause),
        pause_reason=cc_pause or auto_pause,auto_shaping=auto_result,elapsed_s=time.monotonic()-began))
    from report import analyze
    report=analyze(a.output,a.output/'analysis')
    print('Report:',a.output/'analysis/report.html','status:',report['status'])
    raise SystemExit(0 if not (cc_pause or auto_pause) and len(results)==len(c.get('modes',['A','B','C'])) and all(r['status']=='COMPLETE' for r in results) else 2)

if __name__=='__main__':main()
