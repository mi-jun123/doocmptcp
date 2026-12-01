"""201 read-only observer. It records forwarding; it does not configure NAT/routes."""
import json
import ipaddress
import shlex
from pathlib import Path
import signal
import socket
import threading
import time
from common import Log,command,envelope,identifier,key_bytes,now,snapshot,unwrap,write_json
from common import RADIO_GATEWAY_IPV4
from sender_devices import SENDERS
from monitor import Monitor
from capture import HeaderObserver
from path_lease import checked_route, forwarded_route

def nat_candidate(text,source,uplink,destination):
    """Only identifies a covering rule candidate; never claims verified forwarding."""
    for line in text.splitlines():
        args=shlex.split(line)
        if len(args)<4 or args[:2]!=['-A','POSTROUTING'] or '-j' not in args:continue
        if args[args.index('-j')+1] not in ('SNAT','MASQUERADE'):continue
        ok=True
        for opt,address in (('-s',source),('-d',destination)):
            if opt in args:
                index=args.index(opt)
                try:matches=ipaddress.ip_address(address) in ipaddress.ip_network(args[index+1],strict=False)
                except ValueError:ok=False;continue
                if index and args[index-1]=='!':matches=not matches
                ok=ok and matches
        if '-o' in args:
            index=args.index('-o');matches=args[index+1]==uplink
            if index and args[index-1]=='!':matches=not matches
            ok=ok and matches
        if ok:return True
    return False

def observe(args):
    identifier(args.run_id)
    sender_device=getattr(args,'sender_device','206')
    radio=SENDERS[sender_device]['radio']
    out=Path(args.output);out.mkdir(parents=True,exist_ok=False)
    key=key_bytes();log=Log(out/'gateway_events.jsonl');stop=threading.Event()
    for sig in (signal.SIGINT,signal.SIGTERM):signal.signal(sig,lambda *_:stop.set())
    write_json(out/'before.json',snapshot())
    expected=getattr(args,'expected_uplink',None)
    def route_from_sender():
        return forwarded_route(args.server,sender_device) if sender_device!='206' else forwarded_route(args.server)
    route=route_from_sender() if expected else command(['ip','-j','route','get',args.server])
    uplink=None
    if route['exit']==0:
        try:uplink=json.loads(route['stdout'])[0]['dev']
        except (ValueError,KeyError,IndexError):pass
    metadata=dict(run_id=args.run_id,actual_uplink=uplink,route=route,
                  forwarding=command(['cat','/proc/sys/net/ipv4/ip_forward']),
                  nat_rules=command(['iptables','-t','nat','-S']))
    if expected:metadata['expected_uplink']=expected
    warnings=[]
    if metadata['forwarding'].get('stdout','').strip()!='1':warnings.append('IP_FORWARD_NOT_ENABLED_OR_UNREADABLE')
    metadata['sender_device']=sender_device
    metadata['radio_nat_candidate_observed']=metadata['nat_rules']['exit']==0 and nat_candidate(metadata['nat_rules']['stdout'],radio,uplink,args.server)
    if not metadata['radio_nat_candidate_observed']:warnings.append(f'RADIO_SNAT_NOT_OBSERVED: verify SNAT/MASQUERADE for {radio} or a valid upstream return route')
    metadata['warnings']=warnings
    for warning in warnings:log.add('WARNING',code=warning)
    write_json(out/'gateway.json',metadata)
    if expected and uplink!=expected:
        log.close()
        raise RuntimeError(f'201 route mismatch: expected {expected}, observed {uplink}')
    monitor=Monitor(out,list(dict.fromkeys(['eth1']+([uplink] if uplink else []))),interval=1).start()
    sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);sock.bind((args.bind,args.port));sock.settimeout(.2)
    capture=None
    try:capture=HeaderObserver(out,args.data_port,gateway_server=args.server,gateway_uplink=uplink,gateway_source=radio).start()
    except OSError as e:log.add('WARNING',code='GATEWAY_CAPTURE_UNAVAILABLE',detail=str(e))
    end=time.monotonic()+args.seconds
    window_routes={}
    try:
        while time.monotonic()<end and not stop.is_set():
            try:raw,peer=sock.recvfrom(32768)
            except socket.timeout:continue
            try:
                msg=unwrap(json.loads(raw),key)
                if msg.get('run_id')!=args.run_id:raise ValueError('Wrong run id')
                if capture:capture.set_context(msg)
                log.add('SENDER_MARKER',peer=peer,message=msg)
                if expected and msg['kind'] in ('WINDOW_START','WINDOW_END'):
                    checkpoint=route_from_sender()
                    try:observed_uplink=checked_route(checkpoint)['dev']
                    except (RuntimeError,ValueError,KeyError,IndexError):observed_uplink=None
                    window_routes[msg['kind']]={'actual_uplink':observed_uplink,'route':checkpoint}
                response=dict(kind='GATEWAY_OBSERVED',run_id=args.run_id,nonce=msg.get('nonce'),actual_uplink=uplink,
                              marker_kind=msg.get('kind'),receiver=now(),warnings=warnings)
                if msg.get('reply_requested',True):sock.sendto(json.dumps(envelope(response,key),separators=(',',':')).encode(),peer)
            except (ValueError,KeyError) as e:log.add('REJECT',peer=peer,error=str(e))
    finally:
        sock.close();monitor.close();write_json(out/'after.json',snapshot())
        forwarding_proof=capture.forward_result() if capture else None
        if capture:capture.close()
        result=dict(run_id=args.run_id,actual_uplink=uplink,monitor_error=monitor.error,
                    forwarding_proof=forwarding_proof,forwarding_configured_by_this_program=False,network_changed=False)
        result['sender_device']=sender_device
        if expected:result['window_routes']=window_routes
        write_json(out/'result.json',result)
        log.add('STOP');log.close()

def notify(config,key,kind,session=None,mode=None,marker=None,wait=False):
    target=config.get('gateway_ipv4',RADIO_GATEWAY_IPV4);port=config.get('gateway_observer_port',35944)
    import secrets
    body=dict(kind=kind,run_id=config['run_id'],pair_id=config['pair_id'],session_id=session,mode=mode,
              marker=marker,nonce=secrets.token_hex(12),sender=now(),reply_requested=wait)
    sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);sock.settimeout(.6)
    try:
        sock.sendto(json.dumps(envelope(body,key),separators=(',',':')).encode(),(target,port))
        if wait:
            response,_=sock.recvfrom(32768);reply=unwrap(json.loads(response),key)
            if reply.get('nonce')!=body['nonce']:raise ValueError('Wrong gateway nonce')
            return reply
        return dict(sent=True,encoded_bytes=len(json.dumps(envelope(body,key),separators=(',',':')).encode()))
    except (OSError,ValueError) as e:return dict(missing=True,error=str(e))
    finally:sock.close()
