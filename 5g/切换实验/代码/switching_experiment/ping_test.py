"""One bounded iputils ping process; keeps ICMP identity across route changes."""
import argparse
import json
import math
from pathlib import Path
import re
import signal
import subprocess
import time
from common import ROLES,now,snapshot,write,evidence_file


def build_command(role,target,seconds,hz):
    if role not in ROLES or target not in ['business','radio']:raise ValueError('Invalid role/target')
    if not 1<=seconds<=120 or not 1<=hz<=100:raise ValueError('seconds=1..120, hz=1..100')
    cfg=ROLES[role]
    source=cfg['vip'] if target=='business' else 'eth1'
    peer=cfg['peer_vip'] if target=='business' else cfg['radio_peer']
    return ['ping','-4','-n','-D','-O','-I',source,'-i',str(1/hz),'-c',str(math.ceil(seconds*hz)),
            '-W','1','-w',str(math.ceil(seconds)+2),peer]


def parse_reply(line):
    match=re.search(r'icmp_seq=(\d+).*?time([=<])([0-9.]+)\s*ms',line)
    if not match:return None
    return {'seq':int(match[1]),'rtt_ms':float(match[3]),'rtt_is_upper_bound':match[2]=='<','duplicate':'DUP!' in line}


def summarize(rows,raw,code,command,seconds,hz):
    good=[];seen=set()
    for row in rows:
        if row['seq'] not in seen and not row['duplicate']:
            seen.add(row['seq']);good.append(row)
    values=[round((b['t']-a['t'])*1000,6) for a,b in zip(good,good[1:])]
    count=re.search(r'(\d+) packets transmitted, (\d+) (?:packets )?received',raw)
    transmitted=int(count[1]) if count else None
    reported_received=int(count[2]) if count else None
    return {'at':now(),'command':command,'exit':code,'duration_requested_s':seconds,'rate_requested_hz':hz,
            'transmitted':transmitted,'reported_received':reported_received,'unique_reply_rows':len(good),
            'loss_fraction':1-reported_received/transmitted if transmitted and reported_received is not None else None,
            'max_observed_reply_gap_ms':max(values,default=None),
            'rtt_mean_ms':sum(r['rtt_ms'] for r in good)/len(good) if good else None,
            'has_summary':count is not None,'single_ping_process':True,
            'note':'ICMP diagnostics, not a <200 ms acceptance verdict. Reply gaps include pacing and stdout scheduling; silent tails and missing requests also require packet logs.'}


def run(role,target,seconds,hz,output):
    command=build_command(role,target,seconds,hz)
    output.mkdir(parents=True,exist_ok=False)
    write(output/'before.json',snapshot())
    write(output/'config.json',{'at':now(),'role':role,'target':target,'command':command,'source_sha256':evidence_file(__file__)})
    samples=[];raw=[];process=None
    previous={}
    try:
        with (output/'ping.log').open('x',encoding='utf8',buffering=1) as log,(output/'replies.jsonl').open('x',encoding='utf8',buffering=1) as data:
            process=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1)
            write(output/'process.json',{'at':now(),'pid':process.pid,'note':'Legacy iputils chooses ICMP identity; verify the actual ID from both header captures.'})
            def stop(signum,frame):
                if process.poll() is None:process.terminate()
            for sig in [signal.SIGINT,signal.SIGTERM]:previous[sig]=signal.signal(sig,stop)
            for line in process.stdout:
                t=time.monotonic();raw.append(line);log.write(line)
                reply=parse_reply(line)
                if reply:
                    reply.update(t=t,at=now());samples.append(reply);data.write(json.dumps(reply)+'\n')
            code=process.wait(timeout=3)
        report=summarize(samples,''.join(raw),code,command,seconds,hz)
        write(output/'summary.json',report);print(json.dumps(report,ensure_ascii=False))
        return 0 if code==0 and report['has_summary'] and report['reported_received'] else 2
    finally:
        if process and process.poll() is None:
            process.terminate()
            try:process.wait(timeout=3)
            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=3)
        for sig,handler in previous.items():signal.signal(sig,handler)
        write(output/'after.json',snapshot())


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--role',choices=ROLES,required=True);p.add_argument('--target',choices=['business','radio'],default='business')
    p.add_argument('--seconds',type=float,default=30);p.add_argument('--hz',type=float,default=100)
    p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    try:return run(a.role,a.target,a.seconds,a.hz,a.output)
    except ValueError as exc:p.error(str(exc))


if __name__=='__main__':raise SystemExit(main())
