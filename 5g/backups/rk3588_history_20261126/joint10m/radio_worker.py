"""Bounded duplex radio source/sink; no route/interface/service writes."""
import argparse
from collections import Counter
import datetime
import json
import os
from pathlib import Path
import signal
import socket
import struct
import time

HEADER=struct.Struct('!8s16sBBQdI')
MAGIC=b'RAD10MV1'
PHASES=[(0,150,100000),(150,300,250000),(300,450,1000000),(450,600,250000)]


def utc():return datetime.datetime.now(datetime.timezone.utc).isoformat()


def counters():
    values={}
    for iface in ('eth0','eth1','wwan0','wg0'):
        values[iface]={}
        for key in ('rx_bytes','tx_bytes','rx_packets','tx_packets','rx_errors','tx_errors','rx_dropped','tx_dropped'):
            try:values[iface][key]=int((Path('/sys/class/net')/iface/'statistics'/key).read_text())
            except OSError:values[iface][key]=None
    return values


def run(config,output):
    cfg=json.loads(config.read_text())
    output.mkdir(parents=True,exist_ok=True)
    session=bytes.fromhex(cfg['session'])
    duration=cfg.get('duration_s',600)
    assert len(session)==16 and 1<=duration<=600
    phases=cfg.get('phases',PHASES)
    stop=[False]
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:stop.__setitem__(0,True))
    events=(output/'radio_events.jsonl').open('x',buffering=131072)
    statslog=(output/'radio_stats.jsonl').open('x',buffering=1)
    def log(kind,**fields):events.write(json.dumps(dict(kind=kind,t=time.monotonic(),**fields))+'\n')
    (output/'radio_pid.json').write_text(json.dumps(dict(pid=os.getpid(),config=str(config),utc=utc())))
    launched=time.monotonic();sock=None;index=None;pending={};delivered=set();rx_high=-1;seq=0;stats=Counter()
    business=None;last_phase=None;next_data=next_sample=next_flush=next_interface=0
    cpu_previous=None
    status='NOT_STARTED'
    try:
        while not stop[0] and time.monotonic()-launched<20:
            if (output/'go.json').exists():business=time.monotonic()+1;break
            time.sleep(.05)
        if business is None:raise RuntimeError('No controller go marker within20seconds')
        deadline=business+duration+3
        log('start',utc=utc(),config=cfg,business_start=business,business_end=business+duration,
            boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),counters=counters())
        next_data=business
        while not stop[0] and time.monotonic()<deadline:
            now=time.monotonic();elapsed=now-business
            if now>=next_interface:
                try:newindex=socket.if_nametoindex('eth1')
                except OSError:newindex=None
                if newindex!=index or sock is None:
                    if sock:sock.close();sock=None
                    if newindex is None:
                        if index is not None:log('interface_disappeared',old_ifindex=index)
                        index=None
                    else:
                        try:
                            candidate=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
                            candidate.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b'eth1\0')
                            candidate.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,2*1024*1024)
                            candidate.bind((cfg['local'],cfg['port']));candidate.setblocking(False)
                            sock=candidate;log('socket_bound',old_ifindex=index,new_ifindex=newindex);index=newindex
                        except OSError as exc:
                            try:candidate.close()
                            except Exception:pass
                            log('socket_error',error=str(exc));stats['socket_errors']+=1
                next_interface=now+.2
            if sock:
                for _ in range(256):
                    try:data,source=sock.recvfrom(2048)
                    except BlockingIOError:break
                    except OSError as exc:log('receive_error',error=str(exc));stats['receive_errors']+=1;break
                    received=time.monotonic()
                    try:
                        if source!=(cfg['remote'],cfg['port']) or len(data)<HEADER.size:raise ValueError('source/size')
                        magic,sid,kind,phase,number,sent_at,payload=HEADER.unpack_from(data)
                        if magic!=MAGIC or sid!=session or kind not in (1,2) or phase>3:raise ValueError('identity/type')
                        if len(data)!=HEADER.size+(payload if kind==1 else 0):raise ValueError('length')
                    except (ValueError,struct.error):stats['invalid_packets']+=1;continue
                    if kind==1:
                        duplicate=number in delivered;reordered=number<rx_high and not duplicate
                        if not duplicate:delivered.add(number);stats['unique_delivered']+=1;stats['delivered_payload_bytes']+=payload
                        if duplicate:stats['duplicates']+=1
                        if reordered:stats['reordered']+=1
                        rx_high=max(rx_high,number)
                        log('rx_data',received_at=received,seq=number,phase=phase,payload_bytes=payload,
                            bytes=len(data),duplicate=duplicate,reordered=reordered)
                        try:
                            sock.sendto(HEADER.pack(MAGIC,session,2,phase,number,sent_at,0),source)
                            stats['acks_sent']+=1
                        except OSError as exc:log('ack_send_error',seq=number,error=str(exc));stats['ack_send_errors']+=1
                    else:
                        saved=pending.pop(number,None)
                        if saved is not None and saved[0]==sent_at:
                            stats['confirmed']+=1
                            log('rx_ack',received_at=received,seq=number,phase=phase,sent_at=sent_at,rtt_ms=(received-sent_at)*1000)
                        else:stats['unmatched_acks']+=1;log('unmatched_ack',seq=number,phase=phase)
            now=time.monotonic();elapsed=now-business
            if 0<=elapsed<duration and now>=next_data:
                phase=next(i for i,(start,end,rate) in enumerate(phases) if start<=elapsed<end)
                rate=phases[phase][2]
                if phase!=last_phase:log('phase',phase=phase,target_bps=rate,elapsed_s=elapsed);last_phase=phase
                payload=cfg.get('payload_bytes',1000)
                packet=HEADER.pack(MAGIC,session,1,phase,seq,now,payload)+bytes(payload)
                stats['generated']+=1
                try:
                    if sock is None:raise OSError('eth1 socket unavailable')
                    sock.sendto(packet,(cfg['remote'],cfg['port']))
                    pending[seq]=(now,phase);stats['sent']+=1;stats['sent_payload_bytes']+=payload
                    log('tx_data',sent_at=now,seq=seq,phase=phase,payload_bytes=payload,bytes=len(packet))
                except OSError as exc:stats['data_send_errors']+=1;log('data_send_error',seq=seq,phase=phase,error=str(exc))
                seq+=1;next_data=now+payload*8/rate
            for number,(sent_at,phase) in list(pending.items()):
                if now-sent_at>2:pending.pop(number);stats['confirmation_timeout']+=1;log('ack_timeout',seq=number,phase=phase,sent_at=sent_at)
            if elapsed>=0 and now>=next_sample:
                cpu=[int(x) for x in Path('/proc/stat').read_text().splitlines()[0].split()[1:]]
                total=sum(cpu);idle=cpu[3]+cpu[4];load=None
                if cpu_previous and total>cpu_previous[0]:load=100*(1-(idle-cpu_previous[1])/(total-cpu_previous[0]))
                cpu_previous=(total,idle)
                mem=re_mem=next((int(s.split()[1]) for s in Path('/proc/meminfo').read_text().splitlines() if s.startswith('MemAvailable:')),None)
                row=dict(kind='sample',utc=utc(),t=now,elapsed_s=elapsed,ifindex=index,counters=dict(stats),
                         interface_counters=counters(),host_cpu_percent=load,loadavg=list(os.getloadavg()),memory_available_kb=mem)
                statslog.write(json.dumps(row)+'\n')
                (output/'radio_status.json').write_text(json.dumps(row))
                next_sample=now+5
            if now>=next_flush:events.flush();next_flush=now+1
            time.sleep(.0005)
        status='SIGNAL_STOPPED' if stop[0] else 'DURATION_COMPLETE'
    except Exception as exc:status='ERROR';log('exception',error=repr(exc))
    finally:
        if sock:sock.close()
        final=dict(status=status,utc=utc(),counters=dict(stats),
                   business_duration_s=min(duration,max(0,time.monotonic()-business)) if business else None,
                   business_start=business,finished_monotonic=time.monotonic(),interface_counters=counters())
        log('stop',**final);events.close();statslog.close()
        (output/'radio_summary.json').write_text(json.dumps(final,indent=2)+'\n')
    return 0 if status=='DURATION_COMPLETE' else 2


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();raise SystemExit(run(a.config,a.output))
