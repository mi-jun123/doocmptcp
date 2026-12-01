"""Actual TCP lifecycle regressions; synthetic transport is never claimed as MPTCP."""
import json
from pathlib import Path
import queue
import socket
import tempfile
import threading
import time
import unittest
from common import JsonStream,envelope,frame,key_bytes
from closing import SocketClosure,drain_eof
from receiver import serve
from sender import run_case
from test_tc03 import config


class ClosingTests(unittest.TestCase):
    def test_close_finishes_before_guard_exit_with_real_peer(self):
        with tempfile.TemporaryDirectory() as td:
            a,b=socket.socketpair()
            def peer():
                while b.recv(65536):pass
                b.sendall(b'last peer bytes');b.shutdown(socket.SHUT_WR);b.close()
            t=threading.Thread(target=peer);t.start()
            class Guard:
                def __enter__(self):return self
                def __exit__(self,*_):
                    self_test.assertEqual(a.fileno(),-1)
                    self_test.assertTrue(closure.result['peer_eof']['eof'])
            self_test=self
            with Guard(),SocketClosure(Path(td),1) as closure:
                closure.sock=a;closure.connected=True;a.sendall(b'queued payload')
            t.join(2);self.assertFalse(t.is_alive())
            self.assertEqual(closure.result['peer_eof']['drained_wire_bytes'],15)
    def test_nonclosing_peer_times_out_without_hiding_failure(self):
        with tempfile.TemporaryDirectory() as td:
            a,b=socket.socketpair();start=time.monotonic()
            try:
                with self.assertRaisesRegex(RuntimeError,'SESSION_CLOSE_TIMEOUT'):
                    with SocketClosure(Path(td),.05) as closure:
                        closure.sock=a;closure.connected=True
                self.assertEqual(a.fileno(),-1);self.assertLess(time.monotonic()-start,1)
            finally:b.close()
    def test_unlimited_abc_repeats_close_and_has_no_rejected_cloud_session(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);ports=queue.Queue();stop=threading.Event()
            t=threading.Thread(target=serve,args=('127.0.0.1',0,root/'cloud','tcp',12,key_bytes(True),stop,ports.put),daemon=True)
            t.start();port=ports.get(timeout=3)
            try:
                c=config(port);c.update(warmup_s=.1,window_s=.3,n=3,max_mbps=None,payload_bytes=16384,close_timeout_s=1)
                for mode in 'ABC':
                    r=run_case(c,mode,root/mode)
                    self.assertEqual(r['status'],'COMPLETE',r)
                    self.assertTrue(r['connection_close']['peer_eof']['eof'])
                    self.assertTrue(r['connection_close']['shutdown_write']['ok'])
                    rr=json.loads((root/mode/'receiver_result.json').read_text())
                    self.assertTrue(rr['close_drain']['eof'])
                    self.assertTrue(rr['complete_window']);self.assertTrue(rr['window']['bytes_conserved'])
            finally:stop.set();t.join(3)
            self.assertFalse(t.is_alive())
            events=[json.loads(s) for s in (root/'cloud/listener_events.jsonl').read_text().splitlines()]
            self.assertFalse([e for e in events if e['kind']=='REJECTED_OR_ERROR'])
            self.assertEqual(len([e for e in events if e['kind']=='ACCEPT']),3)
    def test_receiver_does_not_claim_success_without_sender_fin(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);ports=queue.Queue();stop=threading.Event()
            t=threading.Thread(target=serve,args=('127.0.0.1',0,root/'cloud','tcp',5,key_bytes(True),stop,ports.put),daemon=True)
            t.start();port=ports.get(timeout=3);s=socket.create_connection(('127.0.0.1',port),timeout=3);stream=JsonStream(s)
            try:
                challenge=stream.receive()
                hello=dict(nonce=challenge['nonce'],session_id='no_fin',run_id='no_fin',pair_id='no_fin',mode='A',local_test=True,
                           warmup_s=.1,window_s=.2,n=2,payload_bytes=256,profile='short',close_protocol='half_close_v1',close_timeout_s=1)
                stream.send(envelope(hello,key_bytes(True)));stream.receive();s.sendall(frame(0,b'x'*256))
                while True:
                    message=stream.receive()
                    if message['kind']=='RESULT':break
                r=message['result'];self.assertTrue(r['complete_window']);self.assertEqual(r['status'],'FAILED')
                self.assertEqual(r['error'],'CLOSE_DRAIN_TIMEOUT');self.assertEqual(r['close_drain']['status'],'TIMEOUT')
            finally:s.close();stop.set();t.join(3)
            self.assertFalse(t.is_alive())


if __name__=='__main__':unittest.main()
