"""206 transmitter with RMPTCP system/socket admission; no route or PM changes."""
import contextlib
import json
import os
from pathlib import Path
import socket
import threading
import time
import uuid

from common import JsonStream,Log,command,digest,envelope,frame,identifier,ipv4_addresses,key_bytes,now,read_json,snapshot,unwrap,validate_config,write_json
from common import RADIO_GATEWAY_IPV4
from sender_devices import SENDERS, sender_id
from monitor import Monitor,bracket_volume,delta
from native import diagnostic,open_socket,payload_progress
from gateway import notify
from closing import SocketClosure
from cc_gate import TARGET,configured_target,ensure_rmptcp,ensure_system,ensure_socket,require,CCGatePaused,paused
from supply import Source,io_settings,socket_buffers,send_data

def preflight(c,mode):
    radio=SENDERS[sender_id(c)]['radio']
    c=validate_config(c);problems=[];warnings=[];local=c.get('local_test',False)
    interfaces=c.get('interfaces',{'5g':'wwan0','radio':'eth1'})
    if local:
        addresses={'lo':['127.0.0.1']};interfaces={'5g':'lo','radio':'lo'}
    else:addresses=ipv4_addresses()
    needed=['5g'] if mode=='A' else ['radio'] if mode=='B' else ['5g','radio']
    allowed=[];routes={}
    for path in needed:
        iface=interfaces[path]
        if not local and iface in ('eth0','wlan0','wg0'):problems.append('MANAGEMENT_INTERFACE_NOT_ALLOWED: '+iface)
        if iface not in addresses:problems.append('MISSING_INTERFACE: '+iface);continue
        src=addresses[iface][0]
        if path=='radio' and iface=='eth1' and not local:
            if radio not in addresses[iface]:
                problems.append('RADIO_SOURCE_ADDRESS_MISSING: '+radio)
                continue
            src=radio
        allowed.append((iface,src))
        if not local:
            r=command(['ip','-j','route','get',c['server_ipv4'],'from',src,'oif',iface]);routes[path]=r
            try:
                route=json.loads(r['stdout'])[0]
                if r['exit']!=0 or route.get('dev')!=iface:raise ValueError('route/interface mismatch')
                if path=='radio' and route.get('gateway')!=c.get('gateway_ipv4',RADIO_GATEWAY_IPV4):
                    problems.append('RADIO_GATEWAY_MISMATCH: actual %s expected %s; no route changed'%(route.get('gateway'),c.get('gateway_ipv4',RADIO_GATEWAY_IPV4)))
            except (ValueError,KeyError,IndexError):problems.append('PATH_ROUTE_UNAVAILABLE: '+path)
    source=c.get('source',{'kind':'synthetic'})
    if source['kind']=='file' and not Path(source.get('path','')).is_file():problems.append('MISSING_INPUT_FILE: '+str(source.get('path')))
    if source['kind'] not in ('file','synthetic'):problems.append('UNKNOWN_SOURCE_KIND')
    if c.get('max_mbps'):warnings.append('SOURCE_RATE_LIMIT_ENABLED: capacity may be hidden; same limit required in all modes')
    if not local:
        for iface in interfaces.values():
            if iface not in addresses:warnings.append('MISSING_COUNTER_INTERFACE: '+iface)
        ep=command(['ip','mptcp','endpoint','show'])
        warnings.append('RF_PARAMETERS_NOT_COLLECTED: board/vendor radio API not configured')
        if 'eth0' in ep.get('stdout','') or 'wlan0' in ep.get('stdout',''):
            warnings.append('EXTRA_GLOBAL_ENDPOINTS_PRESENT: this test filters its own endpoint only; global PM unchanged')
        if mode=='C':
            for _,src in allowed:
                if src not in ep.get('stdout',''):problems.append('MISSING_EXISTING_MPTCP_ENDPOINT: '+src)
    return dict(mode=mode,problems=problems,warnings=warnings,allowed=allowed,addresses=addresses,routes=routes,interfaces=interfaces)

def evidence(c,mode,monitor,markers):
    starts=[r for r in markers if r['message']['kind']=='WINDOW_START']
    ends=[r for r in markers if r['message']['kind']=='WINDOW_END']
    missing=[];out=dict(marker_observed_interfaces=[],causal_window_tx_bounds=[],subwindow_interfaces=[],path_evidence=None)
    if not starts or not ends:return dict(**out,missing=['MISSING_WINDOW_MARKERS'])
    s,e=starts[0],ends[-1]
    def bounds(m):
        witness=m['message'].get('lower_witness')
        return [witness['sender_ns'],m['received_ns']] if witness else None
    sb,eb=bounds(s),bounds(e)
    interfaces=list(dict.fromkeys(c.get('interfaces',{'5g':'wwan0','radio':'eth1'}).values())) if not c.get('local_test') else ['lo']
    for iface in interfaces:
        out['marker_observed_interfaces'].append(delta(s['counter_sample'],e['counter_sample'],iface))
        if sb and eb:out['causal_window_tx_bounds'].append(bracket_volume(monitor.rows,sb,eb,iface))
    ordered=[r for r in markers if r['message']['kind'] in ('WINDOW_START','SUBWINDOW_END','WINDOW_END')]
    for a,b in zip(ordered,ordered[1:]):
        for iface in interfaces:
            out['subwindow_interfaces'].append(dict(index=a['message']['index'],**delta(a['counter_sample'],b['counter_sample'],iface)))
    if not sb or not eb:missing.append('MISSING_CAUSAL_BOUNDARY_WITNESS')
    source_map={ip:iface for iface,ips in c.get('_resolved_addresses',{}).items() for ip in ips}
    progress=payload_progress(s['diagnostic'],e['diagnostic'],'bytes_sent')
    for r in progress:r['interface']=source_map.get(r['local']['address'])
    expected=set(c.get('interfaces',{'5g':'wwan0','radio':'eth1'})[p] for p in (['5g'] if mode=='A' else ['radio'] if mode=='B' else ['5g','radio']))
    active={r['interface'] for r in progress if r['delta'] is not None and r['delta']>0}
    overlaps=[]
    if sb and eb:
        rows=[r for r in monitor.socket_rows if sb[1]<=r['monotonic_ns']<=eb[0]]
        for a,b in zip(rows,rows[1:]):
            p=payload_progress(a['diagnostic'],b['diagnostic'],'bytes_sent')
            used={source_map.get(r['local']['address']) for r in p if r['delta'] is not None and r['delta']>0}
            if expected<=used:overlaps.append(dict(start_ns=a['monotonic_ns'],end_ns=b['monotonic_ns'],interfaces=sorted(expected)))
    native_ok=all(not r['diagnostic'].get('mptcp',{}).get('fallback',True) and r['diagnostic'].get('mptcp',{}).get('remote_key_received',False)
                  for r in (s,e))
    ok=native_ok and expected<=active and active<=expected and (mode!='C' or bool(overlaps))
    out['path_evidence']=dict(verified=ok,source_subflow_tcp_payload_progress=progress,
                              expected_interfaces=sorted(expected),observed_interfaces=sorted(str(i) for i in active),
                              overlap_intervals_definitely_inside_cloud_window=overlaps,
                              basis='same native MPTCP socket arrays; only numbered DATA sent after HELLO; TCP payload includes framing/retransmissions')
    if not ok:missing.append('PATH_CONTRIBUTION_OR_OVERLAP_NOT_PROVEN')
    out['missing']=missing;return out

def run_case(c,mode,folder,cancel=None,previous_endpoints=None,*,set_default_cc=True):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=False);events=Log(folder/'events.jsonl')
    warnings=[];sock=None;monitor=None;source=None;markers=[];result=None;error=None;sent_wire=0;sent_payload=0;sequence=0
    reader_error=[];reader_done=threading.Event();stop_send=threading.Event();cancel=cancel or threading.Event()
    owned_endpoints=[];socket_closed_ns=None;closure=None;cc_pause=None
    io=None;send_stats={};buffer_checks={}
    fixed=c.get('reverse_fixed')
    target=configured_target(c)
    def check_socket(sock):
        return ensure_socket(sock,target=target) if target=='rmptcp' else ensure_socket(sock)
    write_json(folder/'config.json',c);write_json(folder/'before.json',snapshot())
    session=identifier(c['pair_id']+'_'+mode+'_'+uuid.uuid4().hex[:12]);reader=None
    guard=contextlib.nullcontext()
    try:
        validate_config(c)
        if not c.get('local_test'):
            if c.get('congestion_control',TARGET)!=target:raise CCGatePaused(paused('CONFIG_TARGET_MISMATCH',target=target))
            cc_check=ensure_rmptcp() if target=='rmptcp' else ensure_system(set_default=set_default_cc)
            write_json(folder/'cc_check.json',cc_check);require(cc_check)
        counter_interfaces=['lo'] if c.get('local_test') else list(c.get('interfaces',{'5g':'wwan0','radio':'eth1'}).values())
        monitor=Monitor(folder,counter_interfaces,interval=c.get('sample_s',.5)).start()
        check=preflight(c,mode);warnings.extend(check['warnings']);write_json(folder/'preflight.json',check)
        if check['problems']:raise RuntimeError('; '.join(check['problems']))
        if previous_endpoints and not c.get('local_test'):
            from transition import wait_for_previous
            wait_for_previous(folder,c['server_ipv4'],c['server_port'],previous_endpoints,c.get('mode_settle_s',20),cancel)
        key=key_bytes(c.get('local_test',False))
        observe_gateway=not c.get('local_test') and c.get('gateway_ipv4',RADIO_GATEWAY_IPV4) is not None
        if observe_gateway:
            gw=notify(c,key,'CASE_PREPARE',session,mode,wait=True);write_json(folder/'gateway_probe.json',gw)
            expected=c.get('gateway_uplink')
            if mode in ('B','C') and expected and gw.get('actual_uplink')!=expected:
                raise RuntimeError(f'201 uplink mismatch: expected {expected}, observed {gw.get("actual_uplink")}')
            if gw.get('missing'):warnings.append('GATEWAY_OBSERVER_MISSING: transfer can run, complete TC03 evidence cannot pass')
            warnings.extend('GATEWAY: '+w for w in gw.get('warnings',[]))
        if not c.get('local_test') or c.get('loopback_filter'):
            from guard import Guard
            guard=Guard(folder,c['server_ipv4'],c['server_port'],check['allowed'],ttl_s=round(c.get('warmup_s',10)+c.get('window_s',60)+50))
        io=io_settings(c)
        source=Source(c.get('source',{'kind':'synthetic'}),c.get('payload_bytes',16384),io)
        write_json(folder/'source.json',source.metadata())
        with guard, SocketClosure(folder,c.get('close_timeout_s',10)) as closure:
            sock=open_socket(c.get('transport','mptcp'));sock.settimeout(8)
            closure.sock=sock
            buffer_checks['before_connect']=socket_buffers(sock,io,'sender')
            write_json(folder/'socket_buffers_before.json',buffer_checks['before_connect'])
            from transition import socket_tuples
            closure.capture_owned=lambda:socket_tuples(sock,list(monitor.socket_rows),c['server_ipv4'],c['server_port'])
            if not c.get('local_test') or c.get('loopback_socket_options',False):
                sock.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
                if c.get('transport','mptcp')=='mptcp':
                    socket_cc=check_socket(sock);write_json(folder/'socket_cc_check.json',socket_cc);require(socket_cc)
            source_ip=check['allowed'][0][1]
            # B must select the radio's route even when a preferred 5G /32
            # coexists. C stays unbound so endpoint devices can form both paths.
            if mode=='B' and not c.get('local_test'):
                sock.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,(check['allowed'][0][0]+'\0').encode())
            sock.bind((source_ip,0));sock.connect((c['server_ipv4'],c['server_port']))
            closure.connected=True
            if not c.get('local_test'):
                socket_cc=check_socket(sock);write_json(folder/'socket_cc_connected.json',socket_cc);require(socket_cc)
            stream=JsonStream(sock);challenge=stream.receive()
            if challenge.get('kind')!='CHALLENGE':raise ValueError('Wrong receiver protocol')
            hello=dict(protocol=1,run_id=c['run_id'],pair_id=c['pair_id'],session_id=session,mode=mode,nonce=challenge['nonce'],
                       profile=c.get('profile','formal'),local_test=bool(c.get('local_test')),warmup_s=c.get('warmup_s',10),
                       window_s=c.get('window_s',60),n=c.get('n',10),payload_bytes=c.get('payload_bytes',16384),
                       congestion_control=c.get('congestion_control',TARGET),source_kind=c.get('source',{'kind':'synthetic'})['kind'],
                       source_sha256=source.hash,max_mbps=c.get('max_mbps'),
                       close_protocol='half_close_v1',close_timeout_s=c.get('close_timeout_s',10))
            hello['io']=io
            if 'sender_device' in c:
                hello['sender_device']=sender_id(c)
            if fixed:
                hello['reverse_fixed']=fixed
            if c.get('shaping_backend')=='cloud_ingress' and c.get('auto_shaping',{}).get('enabled'):
                from auto_plan import settings as auto_settings
                from cloud_paths import endpoint_ids
                ids=None
                if not (c.get('profile')=='split' and mode=='A'):
                    ep=command(['ip','mptcp','endpoint','show'])
                    if ep['exit']!=0:raise RuntimeError('MPTCP_ENDPOINT_ID_QUERY_FAILED')
                    ids=endpoint_ids(c,check['addresses'],ep['stdout'])
                hello['cloud_shaping']={'settings':auto_settings(c),'plan':c.get('_cloud_plan'),
                    'path_ids':ids}
            stream.send(envelope(hello,key));ready=unwrap(stream.receive(),key)
            if ready.get('nonce')!=challenge['nonce'] or ready.get('kind')!='READY':raise ValueError('Wrong authenticated READY')
            if ready.get('io')!=io:raise ValueError('P1_IO_CONFIGURATION_NOT_ACKNOWLEDGED')
            if hello.get('cloud_shaping') and ready.get('cloud_shaping_ack')!={'backend':'cloud_ingress_v1','mode':mode}:
                raise ValueError('CLOUD_SHAPING_NOT_ACKNOWLEDGED_BEFORE_DATA')
            if fixed and mode in ('A','B') and ready.get('cloud_shaping_ack')!={'backend':'cloud_ingress_v1','mode':mode}:
                raise ValueError('REVERSE_FIXED_SHAPING_NOT_ACKNOWLEDGED')
            if fixed and mode=='C' and ready.get('cloud_shaping_ack') is not None:
                raise ValueError('REVERSE_FIXED_C_MUST_BE_UNSHAPED')
            sock.settimeout(.2)
            buffer_checks['connected']=socket_buffers(sock,io,'sender',apply=False)
            write_json(folder/'socket_buffers_connected.json',buffer_checks['connected'])
            monitor.sock=sock if c.get('transport','mptcp')=='mptcp' else None
            monitor.take('SESSION_READY')
            if c.get('transport','mptcp')=='mptcp':
                d=diagnostic(sock)
                if d.get('mptcp',{}).get('fallback',False) or (not c.get('local_test') and not d.get('mptcp',{}).get('remote_key_received',False)):raise RuntimeError('MPTCP_NEGOTIATION_UNPROVEN_OR_FALLBACK')
            if not c.get('local_test'):
                socket_cc=check_socket(sock);write_json(folder/'socket_cc_ready.json',socket_cc);require(socket_cc)
            def read_control():
                nonlocal result
                try:
                    while not reader_done.is_set():
                        try:message=stream.receive()
                        except socket.timeout:continue
                        received=time.monotonic_ns();kind=message.get('kind')
                        if kind in ('WINDOW_START','SUBWINDOW_END','WINDOW_END'):
                            count=monitor.take(kind);diag=diagnostic(sock) if c.get('transport','mptcp')=='mptcp' else {}
                            row=dict(message=message,received_ns=received,counter_sample=count,diagnostic=diag)
                            markers.append(row);events.add(kind,marker=row)
                            if observe_gateway:notify(c,key,kind,session,mode,marker=message)
                            if kind=='WINDOW_END':stop_send.set()
                        elif kind=='STOP_SENDING':stop_send.set();events.add('STOP_SENDING',message=message)
                        elif kind=='RESULT':result=message['result'];stop_send.set();break
                        else:events.add('CONTROL',message=message)
                except BaseException as exc:reader_error.append(str(exc));stop_send.set()
                finally:reader_done.set()
            reader=threading.Thread(target=read_control,daemon=True);reader.start()
            def record_progress(stats,emit):
                nonlocal send_stats
                send_stats=stats
                if emit:events.add('SEND_PROGRESS',**stats)
            deadline=time.monotonic()+c.get('warmup_s',10)+c.get('window_s',60)+20
            send_stats=send_data(sock,source,c,stop_send,cancel,deadline,record_progress)
            # Deliver DATA_FIN after the last queued byte; keep reading the result.
            closure.stop_writing()
            if cancel.is_set():raise RuntimeError('Sender cancelled')
            reader_done.wait(c.get('close_timeout_s',10)+4)
            if result is None:raise RuntimeError('RECEIVER_RESULT_MISSING: '+str(reader_error))
            write_json(folder/'receiver_result.json',result)
            # A final sample after the boundary is needed for causal count bounds.
            monitor.take('after_result')
            buffer_checks['final']=socket_buffers(sock,io,'sender',apply=False)
            write_json(folder/'socket_buffers_final.json',buffer_checks['final'])
    except BaseException as exc:
        if isinstance(exc,CCGatePaused):
            cc_pause=exc.result;write_json(folder/'pause.json',cc_pause)
        error=type(exc).__name__+': '+str(exc);events.add('ERROR',error=error)
    finally:
        reader_done.set();stop_send.set()
        if reader:reader.join(timeout=1)
        if monitor:
            try:monitor.close()
            except BaseException as e:error=error or 'MONITOR_CLOSE: '+str(e)
            if monitor.error:warnings.append('INTERFACE_MONITOR_FAILED: '+monitor.error)
        if closure and closure.result:
            owned_endpoints=closure.owned;socket_closed_ns=closure.result['socket_closed_ns']
        elif sock:
            from transition import socket_tuples
            try:owned_endpoints=socket_tuples(sock,monitor.socket_rows if monitor else [],c['server_ipv4'],c['server_port'])
            except Exception as exc:warnings.append('SOCKET_OWNERSHIP_SNAPSHOT_FAILED: '+str(exc))
            finally:sock.close();socket_closed_ns=time.monotonic_ns()
        if source:source.close()
        sent_wire=send_stats.get('socket_accepted_wire_bytes',0)
        sent_payload=send_stats.get('complete_payload_bytes',0);sequence=send_stats.get('complete_frames',0)
        write_json(folder/'supply_metrics.json',send_stats)
        context=c.copy()
        if 'check' in locals():context['_resolved_addresses']=check['addresses']
        try:proof=evidence(context,mode,monitor,markers) if monitor else {'missing':['NO_TRANSFER_OR_MONITOR']}
        except BaseException as e:proof={'missing':['EVIDENCE_ANALYSIS_ERROR: '+str(e)]}
        warnings.extend(proof.get('missing',[]))
        receiver_error=result.get('error') if result else None
        effective_error=error or receiver_error or ('RECEIVER_STATUS_'+str(result.get('status')) if result and result.get('status')!='COMPLETE' else None)
        status=dict(run_id=c.get('run_id'),pair_id=c.get('pair_id'),mode=mode,session_id=session,
                    status='COMPLETE' if result and result['status']=='COMPLETE' and not error else 'FAILED',error=effective_error,
                    sender_error=error,receiver_error=receiver_error,owned_endpoint_tuples=owned_endpoints,socket_closed_ns=socket_closed_ns,
                    connection_close=closure.result if closure else None,
                    pause_requested=bool(cc_pause),pause_reason=cc_pause,
                    io=io,supply_metrics=send_stats,socket_buffers=buffer_checks,
                    warnings=warnings,socket_accepted_wire_bytes=sent_wire,complete_sender_payload_bytes=sent_payload,
                    complete_sender_frames=sequence,receiver_status=result.get('status') if result else None,
                    path_and_counter_evidence=proof,local_test=bool(c.get('local_test')),
                    whole_case_interfaces=[delta(monitor.rows[0],monitor.rows[-1],iface) for iface in monitor.interfaces] if monitor and monitor.rows else [],
                    rf_measurements=None,rf_missing_reason='Modem and radio vendor measurement API not configured')
        write_json(folder/'sender_result.json',status);write_json(folder/'after.json',snapshot())
        write_json(folder/'missing.json',dict(error=status['error'],sender_error=error,receiver_error=receiver_error,warnings=warnings))
        events.add('STOP',status=status['status']);events.close()
        print('%s %s%s'%(mode,status['status'],': '+status['error'] if status['error'] else ''),flush=True)
        for w in warnings:print('  MISSING/WARNING: '+w,flush=True)
    return status
