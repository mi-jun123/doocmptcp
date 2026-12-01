"""Bounded half-close of the owned socket; no system-wide socket operations."""
import contextlib
import select
import socket
import time
from common import write_json


def shutdown_write(sock):
    try:
        sock.shutdown(socket.SHUT_WR)
        return {'ok':True,'monotonic_ns':time.monotonic_ns()}
    except OSError as exc:
        return {'ok':False,'error':str(exc),'errno':exc.errno,'monotonic_ns':time.monotonic_ns()}


def drain_eof(sock,seconds=10,eof=False):
    started=time.monotonic();deadline=started+seconds
    result={'eof':eof,'drained_wire_bytes':0,'bound_s':seconds,'error':None}
    try:
        while not result['eof']:
            remaining=deadline-time.monotonic()
            if remaining<=0:break
            readable,_,_=select.select([sock],[],[],min(.2,remaining))
            if not readable:continue
            try:block=sock.recv(65536)
            except socket.timeout:continue
            if not block:result['eof']=True
            else:result['drained_wire_bytes']+=len(block)
    except OSError as exc:result['error']=str(exc)
    result['elapsed_s']=time.monotonic()-started
    result['status']='EOF' if result['eof'] else 'ERROR' if result['error'] else 'TIMEOUT'
    return result


class SocketClosure:
    """Enter AFTER Guard so closure completes BEFORE the scoped filter is removed."""
    def __init__(self,folder,seconds=10):
        self.folder=folder;self.seconds=seconds;self.sock=None;self.connected=False
        self.capture_owned=None;self.owned=[];self.shutdown=None;self.result=None
    def __enter__(self):return self
    def stop_writing(self):
        if self.sock is not None and self.shutdown is None:self.shutdown=shutdown_write(self.sock)
        return self.shutdown
    def __exit__(self,exc_type,exc,tb):
        if self.sock is None:return
        result={'started_ns':time.monotonic_ns(),'shutdown_write':None,'owned_endpoint_tuples':[]}
        try:
            if self.capture_owned:
                try:self.owned=self.capture_owned()
                except Exception as error:result['ownership_error']=str(error)
            result['owned_endpoint_tuples']=self.owned
            result['shutdown_write']=self.stop_writing()
            result['peer_eof']=drain_eof(self.sock,self.seconds) if self.connected else {'status':'NOT_CONNECTED','eof':False}
        finally:
            self.sock.close();result['socket_closed_ns']=time.monotonic_ns()
            self.result=result;write_json(self.folder/'connection_close.json',result)
        if exc_type is None and self.connected and not result['peer_eof']['eof']:
            raise RuntimeError('SESSION_CLOSE_'+result['peer_eof']['status'])
