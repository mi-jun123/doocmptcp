"""Linux native MPTCP loopback and leased-filter cleanup verification, never RF/LTE."""
import argparse
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import threading
import time

from common import command,digest,key_bytes,snapshot,write_json
from receiver import serve
from sender import run_case
from cc_gate import TARGET

def run(output,cc=TARGET,use_filter=True):
    out=Path(output);out.mkdir(parents=True,exist_ok=False);before=snapshot();write_json(out/'before.json',before)
    ports=queue.Queue();stop=threading.Event()
    thread=threading.Thread(target=serve,args=('127.0.0.1',0,out/'cloud','mptcp',8,key_bytes(True),stop,ports.put),daemon=True)
    thread.start();port=ports.get(timeout=4)
    c=dict(run_id='native_loopback',pair_id='native_pair',profile='short',stage='bench',local_test=True,
           loopback_filter=use_filter,server_ipv4='127.0.0.1',server_port=port,transport='mptcp',modes=['A'],
           interfaces={'5g':'lo','radio':'lo'},source={'kind':'synthetic'},warmup_s=.5,window_s=1.5,n=5,
           payload_bytes=4096,max_mbps=2,sample_s=.1,congestion_control=cc,loopback_socket_options=use_filter)
    try:status=run_case(c,'A',out/'sender')
    finally:stop.set();thread.join(timeout=4)
    rr=None
    if (out/'sender/receiver_result.json').exists():rr=json.loads((out/'sender/receiver_result.json').read_text())
    cleanup=None
    if use_filter:
        cleanup=json.loads((out/'sender/guard_cleanup.json').read_text()) if (out/'sender/guard_cleanup.json').exists() else {'clean':False}
    after=snapshot();write_json(out/'after.json',after)
    stable=all(before['commands'][k]==after['commands'][k] for k in ('addresses','routes','endpoints','limits'))
    result=dict(test='native_mptcp_loopback_only',status=status['status'],receiver=rr,
                interface_bytes=status.get('path_and_counter_evidence',{}).get('marker_observed_interfaces'),
                cleanup=cleanup,network_configuration_unchanged=stable,thread_stopped=not thread.is_alive(),
                code_sha256={p.name:digest(p) for p in Path(__file__).parent.glob('*.py')},
                passed=bool(status['status']=='COMPLETE' and rr and rr['complete_window'] and rr['window']['unique_bytes']>0
                            and rr['window']['bytes_conserved'] and stable and not thread.is_alive() and (not use_filter or cleanup['clean'])),
                physical_radio_or_cellular_business_test=False)
    write_json(out/'verification.json',result)
    print(json.dumps({k:result[k] for k in ('test','passed','network_configuration_unchanged','physical_radio_or_cellular_business_test')}))
    return result

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);p.add_argument('--cc',default=TARGET);p.add_argument('--no-filter',action='store_true');a=p.parse_args()
    raise SystemExit(0 if run(a.output,a.cc,not a.no_filter)['passed'] else 2)
