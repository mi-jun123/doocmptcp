"""Read-only bounded settling of this pair's known socket tuples."""
import ipaddress
import threading
import time
from guard import inspect_endpoint
from common import write_json


def socket_tuples(sock, socket_rows, server, port):
    found=set()
    def add(local,remote):
        if remote.get('address')!=server or remote.get('port')!=port:return
        address=local.get('address');number=local.get('port')
        try:ipaddress.IPv4Address(address)
        except (ValueError,TypeError):return
        if isinstance(number,int) and 0<number<65536:found.add((address,number,server,port))
    if sock:
        try:
            a,b=sock.getsockname(),sock.getpeername()
            add({'address':a[0],'port':a[1]},{'address':b[0],'port':b[1]})
        except OSError:pass
    for row in socket_rows:
        for flow in row.get('diagnostic',{}).get('subflows',[]):add(flow.get('local',{}),flow.get('remote',{}))
    return [dict(local_address=a,local_port=b,remote_address=c,remote_port=d) for a,b,c,d in sorted(found)]


def wait_for_previous(folder,server,port,owned,seconds=20,stop=None,probe=None):
    if not 0<seconds<=30:raise ValueError('Settle bound must be >0 and <=30s')
    stop=stop or threading.Event();probe=probe or inspect_endpoint
    known={(f"{x['local_address']}:{x['local_port']}",f"{x['remote_address']}:{x['remote_port']}")
           for x in owned if x['remote_address']==server and x['remote_port']==port}
    started=time.monotonic();deadline=started+seconds
    result={'server':server,'port':port,'bound_s':seconds,'owned':owned,'polls':[],'status':'UNKNOWN'}
    try:
        while True:
            if stop.is_set():result['status']='CANCELLED';break
            item=probe(server,port);result['polls'].append(item)
            if item['reason']=='ss_unavailable':result['status']='SS_UNAVAILABLE';break
            if item['reason']=='clear':result['status']='CLEAR';break
            rows=[line.split() for line in item['check'].get('stdout','').splitlines() if line.strip()]
            # Unparseable or foreign connections are never treated as ours.
            if any(len(row)<5 or (row[3],row[4]) not in known for row in rows) or not rows:
                result['status']='UNOWNED_CONNECTION';break
            remaining=deadline-time.monotonic()
            if remaining<=0:result['status']='OWNED_CONNECTION_TIMEOUT';break
            stop.wait(min(.5,remaining))
    except Exception as exc:
        result['status']='PROBE_ERROR';result['error']=str(exc)
    finally:
        result['elapsed_s']=time.monotonic()-started
        write_json(folder/'endpoint_settle.json',result)
    if result['status']!='CLEAR':raise RuntimeError('ENDPOINT_SETTLE_'+result['status'])
    return result
