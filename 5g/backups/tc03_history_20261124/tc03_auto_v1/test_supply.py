"""P1 byte-stream compatibility, bounded memory and real socket lifecycle checks."""
import hashlib
import json
from pathlib import Path
import queue
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock

from common import Frames, HEADER, frame, key_bytes, validate_config
from receiver import serve
from report import replay_frames
from sender import run_case
from supply import Source, build_batch, io_settings, send_data, socket_buffers
from test_tc03 import config


class SupplyTests(unittest.TestCase):
    def test_cached_and_streaming_file_wrap_produce_identical_payloads(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'source'; path.write_bytes(b'abcdefg')
            a=Source(dict(kind='file',path=str(path)),256)
            b=Source(dict(kind='file',path=str(path)),256,io_settings({'io':{'preload_file':True}}))
            try:
                for _ in range(9):self.assertEqual(a.payload(),b.payload())
                self.assertEqual(a.hash,b.hash)
                self.assertEqual(b.hash,hashlib.sha256(b'abcdefg').hexdigest())
                self.assertTrue(b.metadata()['preloaded'])
            finally:a.close();b.close()

    def test_preload_rejects_empty_and_oversize_without_silent_streaming(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'source'
            for raw in (b'',b'12345'):
                path.write_bytes(raw)
                with self.assertRaisesRegex(ValueError,'preload limit'):
                    Source(dict(kind='file',path=str(path)),256,
                           io_settings({'io':{'preload_file':True,'preload_limit_bytes':4}}))
            # Failure closed its file handle (also checks Windows handle ownership).
            path.unlink()

    def test_streaming_truncated_file_fails_instead_of_spinning_at_eof(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'source';path.write_bytes(b'abcdefg')
            source=Source(dict(kind='file',path=str(path)),256)
            try:
                path.write_bytes(b'')
                with self.assertRaisesRegex(ValueError,'became empty'):source.payload()
            finally:source.close()

    def test_batch_wire_format_is_byte_identical_to_original_frames(self):
        source=Source({'kind':'synthetic'},256)
        with mock.patch('supply.time.monotonic_ns',return_value=123):
            data=build_batch(source,8,4)
        expected=b''.join(frame(i,source.payload(),123) for i in range(8,12))
        self.assertEqual(data,expected)
        parser=Frames(256); rows=[]
        for start in range(0,len(data),13):rows.extend(parser.feed(data[start:start+13]))
        self.assertEqual([r['sequence'] for r in rows],list(range(8,12)))
        self.assertEqual(len(parser.buffer),0)

    def test_invalid_io_options_and_oversize_batch_fail_config_validation(self):
        invalid=[None,{'send_buffer_bytes':True},{'send_buffer_bytes':0},
                 {'send_buffer_bytes':16*1024*1024+1},{'receive_buffer_bytes':-1},
                 {'preload_file':1},{'preload_limit_bytes':64*1024*1024+1},
                 {'batch_frames':True},{'batch_frames':0},{'batch_frames':129},{'typo':1}]
        for value in invalid:
            c=config(); c['io']=value
            with self.subTest(value=value),self.assertRaises(ValueError):validate_config(c)
        c=config();c.update(payload_bytes=1024*1024,max_mbps=None,io={'batch_frames':8})
        with self.assertRaisesRegex(ValueError,'8 MiB'):validate_config(c)

    def test_batch_and_application_pacing_cannot_hide_capacity(self):
        c=config();c['io']={'batch_frames':4}
        with self.assertRaisesRegex(ValueError,'max_mbps'):validate_config(c)

    def test_null_buffer_does_not_disable_os_management_or_change_socket_option(self):
        with socket.socket() as sock:
            before=(sock.getsockopt(socket.SOL_SOCKET,socket.SO_SNDBUF),sock.getsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF))
            for side in ('sender','receiver'):
                result=socket_buffers(sock,io_settings({'io':{'send_buffer_bytes':None}}),side)
                self.assertFalse(result['setsockopt_applied'])
            after=(sock.getsockopt(socket.SOL_SOCKET,socket.SO_SNDBUF),sock.getsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF))
            self.assertEqual(before,after)

    def test_partial_writes_timeout_and_stop_preserve_complete_frame_counts(self):
        c=dict(payload_bytes=256,max_mbps=None,io={'batch_frames':4})
        stop=threading.Event();raw=bytearray();unit=256+HEADER.size
        class Writer:
            calls=0
            def send(self,data):
                self.calls+=1
                if self.calls==2:raise socket.timeout()
                count=min(len(data),[7,0,unit-7,unit+17][self.calls-1])
                raw.extend(data[:count])
                if self.calls==4:stop.set()
                return count
        result=send_data(Writer(),Source({'kind':'synthetic'},256),c,stop,threading.Event(),time.monotonic()+1)
        parser=Frames(256);rows=list(parser.feed(raw))
        self.assertEqual([r['sequence'] for r in rows],[0,1]);self.assertEqual(len(parser.buffer),17)
        self.assertEqual(result['complete_frames'],2)
        self.assertEqual(result['complete_payload_bytes'],512)
        self.assertEqual(result['socket_accepted_wire_bytes'],len(raw))
        self.assertEqual(result['generated_wire_bytes'],len(raw)+result['unsent_batch_bytes'])
        self.assertEqual(result['send_timeouts'],1)

    def test_one_batch_uses_one_write_when_socket_accepts_it(self):
        stop=threading.Event()
        class Writer:
            def send(self,data):stop.set();return len(data)
        r=send_data(Writer(),Source({'kind':'synthetic'},16384),{'io':{'batch_frames':8}},
                    stop,threading.Event(),time.monotonic()+1)
        self.assertEqual(r['complete_frames'],8);self.assertEqual(r['send_calls'],1)
        self.assertEqual(r['unsent_batch_bytes'],0)

    def test_real_backpressure_hits_deadline_and_preserves_partial_metrics(self):
        a,b=socket.socketpair();a.settimeout(.01);a.setsockopt(socket.SOL_SOCKET,socket.SO_SNDBUF,4096)
        captured=[];started=time.monotonic()
        try:
            with self.assertRaisesRegex(TimeoutError,'deadline'):
                send_data(a,Source({'kind':'synthetic'},16384),{'io':{'batch_frames':8}},
                          threading.Event(),threading.Event(),started+.15,lambda row,emit:captured.append(row))
            self.assertLess(time.monotonic()-started,1)
            self.assertGreater(captured[0]['send_timeouts'],0)
            self.assertGreater(captured[0]['unsent_batch_bytes'],0)
        finally:a.close();b.close()

    def test_cancellation_before_send_generates_no_data(self):
        cancel=threading.Event();cancel.set()
        writer=mock.Mock()
        r=send_data(writer,Source({'kind':'synthetic'},256),{},threading.Event(),cancel,time.monotonic()+1)
        writer.send.assert_not_called();self.assertEqual(r['generated_frames'],0)

    def test_real_abc_cached_batches_replay_fixed_receiver_windows(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);file=root/'source';file.write_bytes(bytes(range(251))*37)
            ports=queue.Queue();stop=threading.Event()
            t=threading.Thread(target=serve,args=('127.0.0.1',0,root/'cloud','tcp',15,key_bytes(True),stop,ports.put),daemon=True)
            t.start();port=ports.get(timeout=3)
            try:
                c=config(port);c.update(warmup_s=.1,window_s=.3,n=3,max_mbps=None,payload_bytes=16384,
                    close_timeout_s=1,source={'kind':'file','path':str(file)},
                    io={'preload_file':True,'batch_frames':4,'send_buffer_bytes':None})
                for mode in 'ABC':
                    r=run_case(c,mode,root/mode)
                    self.assertEqual(r['status'],'COMPLETE',r)
                    self.assertTrue(r['connection_close']['peer_eof']['eof'])
                    self.assertEqual(r['io']['batch_frames'],4)
                    self.assertFalse(r['socket_buffers']['before_connect']['setsockopt_applied'])
                    rr=json.loads((root/mode/'receiver_result.json').read_text())
                    self.assertEqual(rr['configuration']['io'],r['io'])
                    self.assertTrue(replay_frames(rr,root/'cloud'/rr['session_id']/'frames.jsonl')['verified'])
                    self.assertTrue(rr['close_drain']['eof'])
                    self.assertEqual(rr['window']['window_s'],.3)
                    self.assertTrue(rr['window']['bytes_conserved'])
            finally:stop.set();t.join(3)
            self.assertFalse(t.is_alive())


if __name__=='__main__':unittest.main()
