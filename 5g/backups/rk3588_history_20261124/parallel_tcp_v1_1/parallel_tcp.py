"""Two independent, device-bound TCP flows; a common receiver-clock window."""
import argparse,contextlib,hashlib,json,os,secrets,signal,socket,struct,threading,time
from pathlib import Path
from common import Frames,JsonStream,Log,command,envelope,frame,ipv4_addresses,key_bytes,read_json,snapshot,unwrap,write_json
from guard import Guard
from monitor import sample
from native import tcpinfo
CANCEL=threading.Event()

def notify_gateway(config,key,flow,kind):
    packet=json.dumps(envelope(dict(run_id=config['run_id'],flow=flow,kind=kind,sender_ns=time.monotonic_ns()),key),separators=(',',':')).encode()
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b'eth1\0')
        s.bind(('192.168.1.206',0))
        for _ in range(3):s.sendto(packet,(config['gateway_ipv4'],config['gateway_observer_port']))

def tcp_diag(sock):
    raw=sock.getsockopt(socket.IPPROTO_TCP,socket.TCP_INFO,256)
    result=tcpinfo(raw)
    for name,offset,fmt in [('pacing_Bps',104,'Q'),('notsent_bytes',144,'I'),('delivery_Bps',160,'Q'),
                            ('busy_us',168,'Q'),('rwnd_limited_us',176,'Q'),('sndbuf_limited_us',184,'Q'),('snd_wnd',228,'I')]:
        result[name]=struct.unpack_from('='+fmt,raw,offset)[0] if len(raw)>=offset+struct.calcsize(fmt) else None
    try:peer=list(sock.getpeername())
    except OSError:peer=None
    result.update(local=list(sock.getsockname()),peer=peer,
                  cc=sock.getsockopt(socket.IPPROTO_TCP,13,64).split(b'\0')[0].decode(),
                  protocol=sock.getsockopt(socket.SOL_SOCKET,socket.SO_PROTOCOL),
                  sndbuf=sock.getsockopt(socket.SOL_SOCKET,socket.SO_SNDBUF))
    return result

class Accounting:
    def __init__(self,start,end,n):
        self.start=start;self.end=end;self.n=n;self.bins=[0]*n
        self.last=-1;self.warmup_bytes=0;self.tail_bytes=0;self.frames=0
    def add(self,record,at):
        if record['sequence']!=self.last+1:raise ValueError('NON_CONTIGUOUS_FLOW_SEQUENCE')
        self.last=record['sequence'];size=record['payload_bytes']
        phase='warmup' if at<self.start else 'window' if at<self.end else 'tail'
        if phase=='warmup':self.warmup_bytes+=size
        elif phase=='tail':self.tail_bytes+=size
        else:
            self.bins[min(self.n-1,(at-self.start)*self.n//(self.end-self.start))]+=size;self.frames+=1
        return phase
    def result(self):
        seconds=(self.end-self.start)/1e9;total=sum(self.bins)
        return dict(start_ns=self.start,end_ns=self.end,window_s=seconds,unique_bytes=total,
                    average_mbps=8*total/seconds/1e6,unique_frames=self.frames,warmup_bytes=self.warmup_bytes,
                    excluded_tail_bytes=self.tail_bytes,subwindows=[dict(index=i,unique_bytes=b,mbps=8*b/(seconds/self.n)/1e6) for i,b in enumerate(self.bins)])

def receive(config,output,ready_event=None):
    out=Path(output);out.mkdir(parents=True,exist_ok=False);key=key_bytes(config.get('local_test',False))
    listener=socket.socket(socket.AF_INET,socket.SOCK_STREAM,socket.IPPROTO_TCP)
    listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
    listener.bind((config.get('listen','0.0.0.0'),config['server_port']));listener.listen(2);listener.settimeout(15)
    write_json(out/'listener.json',dict(address=listener.getsockname(),protocol='two_independent_tcp',pid=os.getpid()))
    if ready_event:ready_event.set()
    connections={};results={};workers=[];fatal=[]
    try:
        for _ in range(2):
            sock,peer=listener.accept();sock.settimeout(8);stream=JsonStream(sock);nonce=secrets.token_hex(24)
            stream.send({'kind':'CHALLENGE','nonce':nonce})
            hello=unwrap(stream.receive(),key)
            if hello.get('nonce')!=nonce or hello.get('run_id')!=config['run_id']:raise ValueError('BAD_HELLO')
            flow=hello.get('flow')
            if flow not in ('5g','radio') or flow in connections:raise ValueError('DUPLICATE_OR_UNKNOWN_FLOW')
            connections[flow]=(sock,stream,peer,hello)
        start=time.monotonic_ns()+round(config['warmup_s']*1e9);end=start+round(config['window_s']*1e9)
        write_json(out/'epoch.json',dict(start_ns=start,end_ns=end,window_s=config['window_s'],warmup_s=config['warmup_s'],clock='cloud_monotonic'))
        def worker(flow,conn):
            sock,stream,peer,hello=conn;folder=out/flow;folder.mkdir();log=Log(folder/'frames.jsonl')
            account=Accounting(start,end,config['n']);parser=Frames(config['payload_bytes']);error=None;eof=False;started=False;ended=False
            write_json(folder/'session.json',dict(flow=flow,peer=peer,local=sock.getsockname(),hello={k:v for k,v in hello.items() if k!='nonce'},tcp=tcp_diag(sock)))
            stream.send(envelope(dict(kind='READY',flow=flow,start_ns=start,end_ns=end),key));sock.settimeout(.2)
            try:
                deadline=end+12_000_000_000
                while time.monotonic_ns()<deadline and not CANCEL.is_set():
                    now=time.monotonic_ns()
                    if now>=start and not started:
                        stream.send(envelope(dict(kind='WINDOW_START',flow=flow,boundary_ns=start),key));started=True
                    if now>=end and not ended:
                        stream.send(envelope(dict(kind='WINDOW_END',flow=flow,boundary_ns=end),key));ended=True
                    try:block=sock.recv(65536)
                    except socket.timeout:continue
                    if not block:eof=True;break
                    for record in parser.feed(block):
                        at=time.monotonic_ns();phase=account.add(record,at)
                        log.add('FRAME',flow=flow,delivery_ns=at,phase=phase,**record)
                if not eof:raise TimeoutError('RECEIVER_DRAIN_DEADLINE')
                if time.monotonic_ns()<end:raise RuntimeError('PREMATURE_EOF')
                if not account.warmup_bytes:raise RuntimeError('NO_WARMUP_DATA')
            except BaseException as exc:error=type(exc).__name__+': '+str(exc)
            finally:
                result=dict(flow=flow,status='COMPLETE' if not error else 'FAILED',error=error,window=account.result(),
                            received_eof=eof,partial_tail_bytes=len(parser.buffer),tcp_final=tcp_diag(sock))
                write_json(folder/'result.json',result);results[flow]=result
                try:stream.send(envelope(dict(kind='RESULT',result=result),key));sock.shutdown(socket.SHUT_WR)
                except OSError:pass
                log.close();sock.close()
        for flow,conn in connections.items():
            t=threading.Thread(target=worker,args=(flow,conn));t.start();workers.append(t)
        for t in workers:t.join(timeout=config['warmup_s']+config['window_s']+20)
        if any(t.is_alive() for t in workers):raise TimeoutError('WORKER_STILL_RUNNING')
        if set(results)!=set(('5g','radio')):raise RuntimeError('MISSING_RECEIVER_FLOW')
        summary=dict(run_id=config['run_id'],protocol='two_independent_tcp',same_window=True,
                     status='COMPLETE' if all(r['status']=='COMPLETE' for r in results.values()) else 'FAILED',flows=results,
                     sum_mbps=sum(r['window']['average_mbps'] for r in results.values()))
        write_json(out/'result.json',summary);return summary
    finally:
        listener.close()
        for conn in connections.values():
            with contextlib.suppress(OSError):conn[0].close()

def send(config,output):
    out=Path(output);out.mkdir(parents=True,exist_ok=False);key=key_bytes(config.get('local_test',False))
    local=config.get('local_test',False);addresses=ipv4_addresses() if not local else {'lo':['127.0.0.1']}
    allowed=[(config['interfaces'][f],addresses[config['interfaces'][f]][0]) for f in ('5g','radio')]
    sockets={};lock=threading.Lock();results={};errors=[];stop_monitor=threading.Event()
    log=Log(out/'samples.jsonl');workers=[]
    def take(label):
        with lock:
            d={}
            for f,s in sockets.items():
                try:d[f]=tcp_diag(s)
                except OSError as e:d[f]={'error':str(e)}
            row=dict(sample=sample([x[0] for x in allowed]),sockets=d,label=label);log.add('SAMPLE',**row)
            return row
    def monitor():
        while not stop_monitor.wait(.5):take('periodic')
    def worker(flow,iface,ip):
        folder=out/flow;folder.mkdir();sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM,socket.IPPROTO_TCP)
        sock.settimeout(8);sock.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_SNDBUF,512*1024)
        sock.setsockopt(socket.IPPROTO_TCP,13,config['congestion_control'].encode())
        if not local:sock.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,(iface+'\0').encode())
        done=threading.Event();reader=None;source=None;wire=0;sequence=0;rr=None;reader_errors=[];error=None;markers=[]
        try:
            sock.bind((ip,0));sock.connect((config['server_ipv4'],config['server_port']))
            if tcp_diag(sock)['cc']!=config['congestion_control']:raise RuntimeError('WRONG_SOCKET_CC')
            if not local and sock.getsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,32).rstrip(b'\0').decode()!=iface:raise RuntimeError('WRONG_BOUND_DEVICE')
            with lock:sockets[flow]=sock
            stream=JsonStream(sock);challenge=stream.receive()
            path=config.get('source_path');source=Path(path).open('rb') if path else None
            if not source and not local:raise RuntimeError('REAL_SOURCE_FILE_REQUIRED')
            sha=hashlib.sha256(Path(path).read_bytes()).hexdigest() if path else None
            hello=dict(kind='HELLO',nonce=challenge['nonce'],run_id=config['run_id'],flow=flow,source_sha256=sha)
            stream.send(envelope(hello,key));ready=unwrap(stream.receive(),key)
            if ready['kind']!='READY':raise RuntimeError('NOT_READY')
            write_json(folder/'connected.json',dict(tcp=tcp_diag(sock),interface=iface,source_sha256=sha,ready=ready))
            sock.settimeout(.2)
            def control():
                nonlocal rr
                try:
                    while True:
                        try:msg=unwrap(stream.receive(),key)
                        except socket.timeout:continue
                        kind=msg['kind']
                        if kind in ('WINDOW_START','WINDOW_END'):
                            markers.append(dict(message=msg,observed=take(flow+'_'+kind)))
                            if not local:notify_gateway(config,key,flow,kind)
                        if kind=='WINDOW_END':done.set()
                        if kind=='RESULT':rr=msg['result'];done.set();break
                except BaseException as e:reader_errors.append(str(e));done.set()
            reader=threading.Thread(target=control,daemon=True);reader.start()
            deadline=time.monotonic()+config['warmup_s']+config['window_s']+18
            while not done.is_set() and not CANCEL.is_set():
                if time.monotonic()>deadline:raise TimeoutError('SENDER_DEADLINE')
                if source:
                    payload=source.read(config['payload_bytes'])
                    if len(payload)<config['payload_bytes']:
                        source.seek(0);payload+=source.read(config['payload_bytes']-len(payload))
                    if len(payload)!=config['payload_bytes']:raise ValueError('SOURCE_TOO_SMALL')
                else:payload=bytes(i%251 for i in range(config['payload_bytes']))
                data=frame(sequence,payload);offset=0
                while offset<len(data) and not done.is_set() and not CANCEL.is_set():
                    try:n=sock.send(memoryview(data)[offset:])
                    except socket.timeout:
                        if time.monotonic()>deadline:raise TimeoutError('SEND_BACKPRESSURE_DEADLINE')
                        continue
                    if not n:raise EOFError('SEND_ZERO')
                    offset+=n;wire+=n
                if offset==len(data):sequence+=1
            sock.shutdown(socket.SHUT_WR)
            reader.join(timeout=14)
            if reader.is_alive():raise TimeoutError('RESULT_TIMEOUT')
            if reader_errors:raise RuntimeError('CONTROL_ERROR: '+str(reader_errors))
            if not rr or rr['status']!='COMPLETE':raise RuntimeError('RECEIVER_NOT_COMPLETE')
        except BaseException as exc:error=type(exc).__name__+': '+str(exc);errors.append(flow+': '+error)
        finally:
            final=None
            with lock:
                with contextlib.suppress(OSError):final=tcp_diag(sock)
                sockets.pop(flow,None)
            sock.close()
            if source:source.close()
            result=dict(flow=flow,status='COMPLETE' if not error else 'FAILED',error=error,wire_bytes=wire,
                        complete_sent_frames=sequence,receiver=rr,tcp_final=final,markers=markers)
            write_json(folder/'result.json',result);results[flow]=result
    take('before');monitor_thread=threading.Thread(target=monitor);monitor_thread.start()
    guard=contextlib.nullcontext() if local else Guard(out,config['server_ipv4'],config['server_port'],allowed,ttl_s=120)
    try:
        with guard:
            for flow,(iface,ip) in zip(('5g','radio'),allowed):
                t=threading.Thread(target=worker,args=(flow,iface,ip));t.start();workers.append(t)
            for t in workers:t.join(timeout=config['warmup_s']+config['window_s']+35)
            if any(t.is_alive() for t in workers):raise TimeoutError('SENDER_WORKER_TIMEOUT')
    finally:
        stop_monitor.set();monitor_thread.join(timeout=3);take('after');log.close()
    summary=dict(run_id=config['run_id'],protocol='two_independent_tcp',status='COMPLETE' if not errors else 'FAILED',errors=errors,flows=results)
    write_json(out/'result.json',summary);return summary

def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['receive','send']);p.add_argument('--config',required=True);p.add_argument('--output',required=True)
    a=p.parse_args();c=read_json(a.config)
    signal.signal(signal.SIGTERM,lambda *_:CANCEL.set())
    r=receive(c,a.output) if a.action=='receive' else send(c,a.output)
    print(json.dumps({'status':r['status'],'sum_mbps':r.get('sum_mbps')}),flush=True)
    raise SystemExit(0 if r['status']=='COMPLETE' else 2)
if __name__=='__main__':main()
