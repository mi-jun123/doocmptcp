"""One-shot on-board gate. No business fault can start before the START marker.

Each prepared run is immutable and may be armed only once; no reboot replay.
This script configures no interfaces, services, routes or clocks.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def now():return time.monotonic_ns()


def verify_files(release,manifest):
    for name,digest in manifest.items():
        p=(release/name).resolve()
        if not p.is_relative_to(release.resolve()) or hashlib.sha256(p.read_bytes()).hexdigest()!=digest:
            raise ValueError('Prepared code changed: '+name)


def wait_for_start(folder,deadline,stop,record):
    while not stop[0] and time.monotonic()<deadline:
        if (folder/'cancel_requested').exists():return 'CANCELLED_BEFORE_START'
        if (folder/'start_requested').is_dir():return 'STARTED'
        time.sleep(.05)
    return 'STOPPED_BEFORE_START' if stop[0] else 'WAIT_EXPIRED'


def run(release,folder,wait_seconds):
    release,folder=Path(release).resolve(),Path(folder).resolve()
    log=(folder/'agent_events.jsonl').open('x',encoding='utf-8')
    stop=[False]
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:stop.__setitem__(0,True))
    config=folder/'config.json'
    config_hash=hashlib.sha256(config.read_bytes()).hexdigest()
    children=[];handles=[]
    def record(state,**extra):
        log.write(json.dumps(dict(state=state,monotonic_ns=now(),**extra),ensure_ascii=False)+'\n');log.flush();os.fsync(log.fileno())
    result='AGENT_ERROR'
    try:
        manifest=json.loads((folder/'payload_sha.json').read_text())
        verify_files(release,manifest)
        if (folder/'config.sha256').read_text().strip()!=config_hash:
            raise ValueError('Prepared configuration hash mismatch')
        if (folder/'start_requested').exists() or (folder/'cancel_requested').exists():
            raise ValueError('Old command marker before arming; use a fresh run')
        record('ARMED',wait_seconds=wait_seconds,config_sha256=config_hash,
               boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip() if os.name=='posix' else None)
        state=wait_for_start(folder,time.monotonic()+wait_seconds,stop,record)
        if state!='STARTED':result=state;return 2
        if hashlib.sha256(config.read_bytes()).hexdigest()!=config_hash:raise ValueError('Config changed while waiting')
        verify_files(release,manifest)
        record('RUNNING',command_id=folder.name)
        settings=json.loads(config.read_text(encoding='utf-8'))
        capture_seconds=settings.get('max_duration_s',26)+5
        if settings.get('event_mode')=='natural':
            if not 13<=capture_seconds<=1210:raise ValueError('Natural capture must have a finite duration')
        elif not 28<=capture_seconds<=1205:
            raise ValueError('Software capture must have a finite duration')
        jobs=[('capture',[str(release/'capture.py'),'--output',str(folder/'capture'),'--seconds',str(capture_seconds)]),
              ('endpoint',[str(release/'endpoint.py'),'--config',str(config),'--output',str(folder/'endpoint')])]
        for kind,args in jobs:
            output=(folder/(kind+'_stdout.txt')).open('xb');handles.append(output)
            proc=subprocess.Popen([sys.executable,'-B']+args,stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT)
            children.append((kind,proc));record('CHILD_STARTED',kind=kind,pid=proc.pid)
            if kind=='capture':
                time.sleep(.3)
                if proc.poll() is not None:raise RuntimeError('Capture failed; endpoint was not started')
        deadline=time.monotonic()+capture_seconds+4
        cancelled=False
        while any(p.poll() is None for _,p in children) and time.monotonic()<deadline and not stop[0]:
            if (folder/'cancel_requested').exists():cancelled=True;break
            time.sleep(.1)
        if cancelled or stop[0]:result='INTERRUPTED_AFTER_START'
        elif any(p.poll() is None for _,p in children):result='EXECUTION_TIMEOUT'
        elif any(p.returncode!=0 for _,p in children):result='WORKER_FAILED'
        else:result='COMPLETED'
        return 0 if result=='COMPLETED' else 2
    except Exception as exc:
        record('ERROR',error=repr(exc));return 2
    finally:
        # Children only, never global pkill. No restart of a partially executed trial.
        for kind,p in children:
            if p.poll() is None:
                p.terminate()
                try:p.wait(timeout=3)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            record('CHILD_STOPPED',kind=kind,pid=p.pid,exit=p.returncode)
        for h in handles:h.close()
        record(result)
        log.close()


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--release',type=Path,required=True);p.add_argument('--folder',type=Path,required=True)
    p.add_argument('--wait-seconds',type=int,default=600);a=p.parse_args()
    if not 30<=a.wait_seconds<=3600:raise ValueError('Wait must be bounded to 30..3600 seconds')
    raise SystemExit(run(a.release,a.folder,a.wait_seconds))
