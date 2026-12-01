"""Cloud receiver: authenticated native MPTCP, real delivery time, fixed windows."""
import argparse
import json
from pathlib import Path
import secrets
import select
import signal
import socket
import threading
import time

from common import Frames,JsonStream,Log,SPLIT_PATH_READY_TIMEOUT_S,boot_id,command,create_window,csv_rows,envelope,identifier,key_bytes,now,snapshot,unwrap,write_json
from native import diagnostic,open_socket,payload_progress
from capture import HeaderObserver
from monitor import Monitor
from closing import drain_eof,shutdown_write
from supply import io_settings,socket_buffers

def receive_session(sock,root,key,transport,stop=None,max_session_s=120,first_frame_timeout_s=15,observer=None,capture_epoch=None,coordinator=None):
    stop=stop or threading.Event();stream=JsonStream(sock);sock.settimeout(10)
    nonce=secrets.token_hex(24)
    stream.send(dict(kind='CHALLENGE',nonce=nonce,protocol=1))
    hello=unwrap(stream.receive(),key)
    if hello.get('nonce')!=nonce:raise ValueError('Wrong challenge')
    for k in ('session_id','run_id','pair_id'):identifier(hello[k])
    if hello.get('mode') not in ('A','B','C'):raise ValueError('Invalid mode')
    if hello.get('local_test') and not sock.getpeername()[0].startswith('127.'):raise ValueError('local_test is loopback-only')
    if transport!='mptcp' and not hello.get('local_test'):raise ValueError('TCP is loopback-test-only')
    close_protocol=hello.get('close_protocol');close_timeout=hello.get('close_timeout_s',10)
    if close_protocol not in (None,'half_close_v1') or not isinstance(close_timeout,(int,float)) or isinstance(close_timeout,bool) or not 1<=close_timeout<=15:
        raise ValueError('Invalid close protocol or timeout')
    window=create_window(hello.get('profile'),hello['warmup_s'],hello['window_s'],hello['n'])
    if not 256<=hello['payload_bytes']<=1024*1024:raise ValueError('Invalid payload length')
    io=io_settings(hello)
    buffer_check=socket_buffers(sock,io,'receiver')
    folder=Path(root)/hello['session_id'];folder.mkdir(parents=True,exist_ok=False)
    events=Log(folder/'events.jsonl');frames=Log(folder/'frames.jsonl');paths=Log(folder/'socket_samples.jsonl')
    # The authentication envelope is never persisted.
    safe_hello={k:v for k,v in hello.items() if k!='nonce'}
    write_json(folder/'session.json',dict(hello=safe_hello,peer=sock.getpeername(),local=sock.getsockname(),boot_id=boot_id(),transport=transport))
    write_json(folder/'before.json',snapshot())
    write_json(folder/'socket_buffers.json',buffer_check)
    resource_dir=folder/'resources';resource_dir.mkdir()
    route=command(['ip','-j','route','get',sock.getpeername()[0]])
    try:resource_interfaces=[json.loads(route['stdout'])[0]['dev']] if route['exit']==0 else []
    except (ValueError,KeyError,IndexError):resource_interfaces=[]
    resource_monitor=Monitor(resource_dir,resource_interfaces,interval=1)
    parser=Frames(hello['payload_bytes']);started=time.monotonic_ns();hard_end=started+round(max_session_s*1e9)
    shape_session=None
    def diag():
        d=diagnostic(sock) if transport=='mptcp' else {}
        if observer:
            try:d['packet_evidence']=observer.snapshot_for(sock)
            except OSError as e:d['packet_evidence_error']=str(e)
        if shape_session:shape_session.sync(d.get('packet_evidence',{}))
        return d
    try:
        if coordinator:shape_session=coordinator.prepare(hello,sock,observer)
        initial=diag()
        events.add('SESSION_READY',session_id=hello['session_id'],diagnostic=initial)
        stream.send(envelope(dict(kind='READY',nonce=nonce,session_id=hello['session_id'],receiver=now(),diagnostic=initial,io=io,
            cloud_shaping_ack={'backend':'cloud_ingress_v1','mode':hello['mode']} if shape_session else None),key))
    except Exception as exc:
        events.add('SESSION_PREPARATION_FAILED',error=type(exc).__name__+': '+str(exc))
        frames.close();paths.close();events.close()
        raise
    sock.settimeout(.2)
    emitted=0;start_sent=False;end_sent=False;eof=False;error=None;ready=False;readiness=None
    window_completed=False;path_samples=[];last_path_ns=0;boundaries=[];session_failed=False;control_error=None
    readiness_poll_ns=0;progress_baseline=initial
    readiness_timeout_ns=round(SPLIT_PATH_READY_TIMEOUT_S*1e9)
    def send_boundary(kind,target,index=None):
        nonlocal control_error
        witness=window.lower_witness
        # A witness must have been delivered no later than the exact boundary.
        if witness and witness['receiver_ns']>target:witness=None
        msg=dict(kind=kind,session_id=hello['session_id'],receiver_boundary_ns=target,
                 receiver_sent_ns=time.monotonic_ns(),index=index,lower_witness=witness)
        boundaries.append(msg);events.add(kind,marker=msg)
        try:stream.send(msg)
        except (OSError,EOFError) as e:control_error=str(e)
    def advance(current):
        nonlocal start_sent,end_sent,emitted,ready,readiness,window_completed,readiness_poll_ns,progress_baseline
        waiting_for_path=window.defer_start and window.start is None and window.first is not None
        if waiting_for_path:
            readiness_deadline=window.first+readiness_timeout_ns
            if current>=readiness_deadline:
                events.add('NOT_READY',readiness=readiness)
                raise RuntimeError('PATH_NOT_READY_BEFORE_DEADLINE')
            if current<readiness_poll_ns:return
            readiness_poll_ns=min(current+50_000_000,readiness_deadline)
        elif window.start is None:return
        if not start_sent and (waiting_for_path or current>=window.start):
            d=diag();progress=payload_progress(progress_baseline,d,'bytes_received')
            active=[r for r in progress if r['state']==1 and r['delta'] is not None and r['delta']>0]
            m=d.get('mptcp',{})
            native_ready=bool(m.get('remote_key_received')) and not m.get('fallback',True) and len(active)>=(2 if hello['mode']=='C' else 1)
            cap=d.get('packet_evidence',{});old={tuple(r['key']):r for r in progress_baseline.get('packet_evidence',{}).get('flows',[])}
            cap_progress=[]
            for row in cap.get('flows',[]):
                b=old.get(tuple(row['key']),{}).get('incoming_payload_bytes',0)
                cap_progress.append(dict(key=row['key'],delta=row['incoming_payload_bytes']-b,
                                         confirmed=bool(row['capable_confirmed'] or row['join_confirmed'])))
            capture_ready=(cap.get('capable_confirmed',False) and not cap.get('capture_error') and cap.get('capture_drops')==0
                           and len([r for r in cap_progress if r['confirmed'] and r['delta']>0])>=(2 if hello['mode']=='C' else 1))
            ready=(transport=='tcp' and hello.get('local_test')) or (native_ready or capture_ready)
            if m.get('fallback'):ready=False
            readiness=dict(ready=bool(ready),diagnostic=d,warmup_subflow_tcp_received_progress=progress,
                           capture_tcp_payload_progress=cap_progress,basis='native_socket_info' if native_ready else 'packet_handshake_and_same_token_flows' if capture_ready else 'loopback_tcp_only' if ready else 'unproven')
            if not ready:
                if waiting_for_path:return
                events.add('NOT_READY',readiness=readiness)
                raise RuntimeError('PATH_NOT_READY_AT_WARMUP_END')
            if waiting_for_path:
                qualified=time.monotonic_ns()
                if qualified>=readiness_deadline:
                    readiness['ready']=False
                    events.add('NOT_READY',readiness=readiness)
                    raise RuntimeError('PATH_NOT_READY_BEFORE_DEADLINE')
                window.qualify_at(qualified)
                events.add('PATH_READY',readiness=readiness,receiver_ns=qualified)
                if window.warmup_ns:
                    progress_baseline=d
                    events.add('WARMUP_START',receiver_ns=qualified,scheduled_end_ns=window.start)
                    return
            if shape_session:shape_session.window_start(d.get('packet_evidence',{}))
            if not window.defer_start:events.add('PATH_READY',readiness=readiness)
            if window.defer_start and window.warmup_ns:
                events.add('WARMUP_END',receiver_ns=window.start,readiness=readiness)
            start_sent=True;send_boundary('WINDOW_START',window.start,index=0)
        if start_sent:
            while emitted<window.n-1 and current>=window.start+(emitted+1)*window.duration_ns//window.n:
                emitted+=1;send_boundary('SUBWINDOW_END',window.start+emitted*window.duration_ns//window.n,index=emitted)
            if not end_sent and current>=window.end:
                if shape_session:shape_session.window_end()
                end_sent=True;window_completed=True;send_boundary('WINDOW_END',window.end,index=window.n)
    try:
        resource_monitor.start()
        while not stop.is_set():
            current=time.monotonic_ns()
            if current>=hard_end:raise TimeoutError('Receiver hard session bound')
            if current-last_path_ns>=250_000_000:
                d=diag()
                sr=dict(**now(),diagnostic=d);path_samples.append(sr);paths.add('SOCKET_SAMPLE',sample=sr);last_path_ns=current
            if window.first is None and current-started>=first_frame_timeout_s*1e9:raise TimeoutError('No valid first data frame')
            advance(current)
            if end_sent and current>=window.end+300_000_000:break
            if eof:
                if window.first is None or not ready and not start_sent:raise EOFError('Peer closed before a formal window')
                stop.wait(.02);continue
            next_time=min(hard_end,current+50_000_000)
            if window.defer_start and window.start is None and window.first is not None:
                pending=readiness_poll_ns or current
                next_time=min(next_time,pending)
            elif window.start is not None:
                pending=window.start if not start_sent else window.end if not end_sent else window.end+300_000_000
                if start_sent and not end_sent and emitted<window.n-1:pending=min(pending,window.start+(emitted+1)*window.duration_ns//window.n)
                next_time=min(next_time,pending)
            readable,_,_=select.select([sock],[],[],max(0,(next_time-time.monotonic_ns())/1e9))
            if not readable:continue
            block=sock.recv(65536)
            if not block:
                eof=True
                if not window_completed:session_failed=True
                events.add('PEER_EOF',after_window=window_completed);continue
            for record in parser.feed(block):
                delivered=time.monotonic_ns()
                advance(delivered)
                phase=window.accept(record,delivered)
                frames.add('FRAME',session_id=hello['session_id'],delivery_ns=delivered,phase=phase,**record)
                if window.first==delivered:
                    events.add('PRE_READY_START' if window.defer_start else 'WARMUP_START',receiver_ns=window.first)
    except BaseException as e:
        error=type(e).__name__+': '+str(e);events.add('ERROR',error=error)
    finally:
        if stop.is_set() and not window_completed:error=error or 'Receiver stop requested'
        close_drain=None
        if close_protocol=='half_close_v1':
            if not end_sent:
                try:stream.send(dict(kind='STOP_SENDING',session_id=hello['session_id']))
                except OSError as exc:events.add('STOP_SENDING_FAILED',error=str(exc))
            # Tail draining is outside the fixed accounting window and is not goodput.
            close_drain=drain_eof(sock,close_timeout,eof)
            events.add('CLOSE_DRAIN',**close_drain)
            if not close_drain['eof']:error=error or 'CLOSE_DRAIN_'+close_drain['status']
        shaping=None
        if shape_session:
            try:shaping=shape_session.finish(window_completed and not error and not session_failed)
            except Exception as exc:
                error=error or type(exc).__name__+': '+str(exc)
                events.add('CLOUD_SHAPING_ERROR',error=str(exc))
        result=dict(protocol=1,run_id=hello['run_id'],pair_id=hello['pair_id'],session_id=hello['session_id'],mode=hello['mode'],
                    profile=hello.get('profile'),local_test=bool(hello.get('local_test')),transport=transport,
                    configuration=safe_hello,receiver_boot_id=boot_id(),window=window.result(),capture_epoch=capture_epoch,
                    socket_buffers=buffer_check,
                    cloud_shaping=shaping,
                    complete_window=window_completed,session_failed=session_failed,error=error,close_drain=close_drain,
                    path_readiness=readiness,control_error=control_error,markers=boundaries,
                    resource_monitor_error=resource_monitor.error,
                    diagnostic_final=diag(),
                    frame_log='frames.jsonl',raw_socket_log='socket_samples.jsonl',
                    unread_partial_frame_bytes=len(parser.buffer),tail_observation_s=.3,
                    status='COMPLETE' if window_completed and not error and not session_failed else 'NOT_READY' if error and 'PATH_NOT_READY' in error else 'FAILED')
        # No first frame/window is an unknown/unexecuted rate, never zero throughput.
        if window.start is None or not window_completed:
            w=result['window'];w['partial_observed_unique_bytes']=w['unique_bytes'];w['partial_observed_unique_frames']=w['unique_frames']
            w['unique_bytes']=None;w['unique_frames']=None;w['average_mbps']=None;w['subwindow_mean_mbps']=None
            w['observed_bytes_conserved']=w['bytes_conserved'];w['bytes_conserved']=None
            for sw in w['subwindows']:
                sw['partial_observed_unique_bytes']=sw['unique_bytes'];sw['unique_bytes']=None;sw['mbps']=None
        write_json(folder/'result.json',result)
        csv_rows(folder/'receiver_subwindows.csv',result['window']['subwindows'],['index','start_ns','end_ns','unique_bytes','mbps'])
        write_json(folder/'after.json',snapshot())
        resource_monitor.close()
        try:stream.send(dict(kind='RESULT',result=result))
        except OSError as e:events.add('RESULT_DELIVERY_FAILED',error=str(e))
        if close_protocol=='half_close_v1':
            closed=shutdown_write(sock);write_json(folder/'connection_shutdown.json',closed);events.add('SHUTDOWN_WRITE',shutdown=closed)
        events.add('STOP',status=result['status']);frames.close();paths.close();events.close()
    return result

def serve(host,port,output,transport='mptcp',seconds=600,key=None,stop=None,ready_callback=None,*,stage=None,resume_from=()):
    if not 1024<=port<=65535 and port!=0:raise ValueError('Dedicated port must be >=1024')
    if not 1<=seconds<=3600:raise ValueError('Receiver lifetime bound is 1..3600s')
    if transport=='tcp' and host!='127.0.0.1':raise ValueError('TCP receiver is restricted to loopback tests')
    key=key or key_bytes(transport=='tcp');stop=stop or threading.Event()
    root=Path(output);root.mkdir(parents=True,exist_ok=False)
    from cloud_coordinator import Coordinator
    coordinator=Coordinator(root,stage=stage,resume_from=resume_from)
    log=Log(root/'listener_events.jsonl')
    listener=open_socket(transport);listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
    listener.bind((host,port));listener.listen(4);listener.settimeout(.2)
    port=listener.getsockname()[1];write_json(root/'listener.json',dict(host=host,port=port,transport=transport,**now()))
    observer=None;epoch=0;capture_epoch=None
    def arm_capture():
        nonlocal observer,epoch,capture_epoch
        if transport!='mptcp':return
        epoch+=1;folder=root/'captures'/('epoch_%03d'%epoch);folder.mkdir(parents=True,exist_ok=False)
        capture_epoch=dict(index=epoch,folder=str(folder),armed_ns=time.monotonic_ns(),scope='one accepted connection; armed before accept; includes handshake')
        try:
            observer=(HeaderObserver(folder,port,capture_interface='eth0') if port==35943 else HeaderObserver(folder,port)).start()
        except (OSError,AttributeError) as e:
            observer=None;capture_epoch['error']=str(e);log.add('WARNING',code='PACKET_OBSERVER_UNAVAILABLE',detail=str(e))
        write_json(folder/'epoch.json',capture_epoch);log.add('CAPTURE_ARMED',capture_epoch=capture_epoch)
    arm_capture()
    if ready_callback:ready_callback(port)
    end=time.monotonic()+seconds
    try:
        while time.monotonic()<end and not stop.is_set():
            try:sock,peer=listener.accept()
            except socket.timeout:continue
            log.add('ACCEPT',peer=peer)
            try:
                rr=receive_session(sock,root,key,transport,stop,max_session_s=min(120,max(1,end-time.monotonic())),observer=observer,capture_epoch=capture_epoch,coordinator=coordinator)
                session_data=__import__('json').loads((root/rr['session_id']/'session.json').read_text())['hello']
                coordinator.record(session_data,rr)
            except Exception as e:
                log.add('REJECTED_OR_ERROR',error=type(e).__name__+': '+str(e),peer=peer)
                coordinator.close()
            finally:
                sock.close()
                if observer:
                    observer.close();log.add('CAPTURE_CLOSED',capture_epoch=capture_epoch,capture_drops=observer.drops,capture_error=observer.error);observer=None
            if coordinator.attempt_started:break
            if not stop.is_set() and time.monotonic()<end:arm_capture()
    finally:
        listener.close()
        if observer:observer.close()
        coordinator.close()
        log.add('STOP');log.close()

def main(args):
    stop=threading.Event()
    for sig in (signal.SIGINT,signal.SIGTERM):signal.signal(sig,lambda *_:stop.set())
    serve(args.host,args.port,args.output,args.transport,args.seconds,stop=stop,
          stage=getattr(args,'stage',None),resume_from=getattr(args,'resume_from',()) or ())
