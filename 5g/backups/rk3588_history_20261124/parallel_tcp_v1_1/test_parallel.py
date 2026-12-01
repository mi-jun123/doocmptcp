import json,os,socket,sys,tempfile,threading,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'tc03_v1_3'))
import parallel_tcp as p
from gateway_monitor import accept_marker
from common import envelope

class TestParallel(unittest.TestCase):
    def test_authenticated_markers_are_run_scoped_and_deduplicated(self):
        seen=set();key=b'local-test-only-key-123456'
        body=dict(run_id='RUN',flow='radio',kind='WINDOW_START',sender_ns=123)
        packet=json.dumps(envelope(body,key)).encode()
        self.assertEqual(accept_marker(packet,key,'RUN',seen),body)
        self.assertIsNone(accept_marker(packet,key,'RUN',seen))
        self.assertIsNone(accept_marker(packet,b'wrong-key','RUN',set()))
        self.assertIsNone(accept_marker(packet,key,'OTHER_RUN',set()))
        self.assertIsNone(accept_marker(b'bad-json',key,'RUN',set()))
    def test_common_window_boundaries_and_excluded_tail(self):
        a=p.Accounting(100,200,2)
        for seq,at in enumerate((99,100,149,150,199,200)):
            a.add({'sequence':seq,'payload_bytes':8},at)
        self.assertEqual(a.bins,[16,16]);self.assertEqual(a.warmup_bytes,8);self.assertEqual(a.tail_bytes,8)
        with self.assertRaises(ValueError):a.add({'sequence':9,'payload_bytes':8},201)
    @unittest.skipUnless(os.name=='posix','Linux TCP_INFO and TCP_CONGESTION required; run on board')
    def test_two_real_tcp_connections_share_epoch(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);ready=threading.Event();answer={};errors=[]
            c=dict(local_test=True,listen='127.0.0.1',server_ipv4='127.0.0.1',server_port=0,run_id='LOCAL_PARALLEL',
                   warmup_s=.3,window_s=1,n=5,payload_bytes=1024,congestion_control='cubic',interfaces={'5g':'lo','radio':'lo'})
            def server():
                try:answer['server']=p.receive(c,root/'receiver',ready)
                except BaseException as e:errors.append(e)
            t=threading.Thread(target=server);t.start();self.assertTrue(ready.wait(5))
            c['server_port']=json.loads((root/'receiver/listener.json').read_text())['address'][1]
            answer['sender']=p.send(c,root/'sender');t.join(10)
            self.assertFalse(t.is_alive());self.assertFalse(errors)
            self.assertEqual(answer['sender']['status'],'COMPLETE');self.assertEqual(answer['server']['status'],'COMPLETE')
            flows=answer['server']['flows'];self.assertEqual(flows['5g']['window']['start_ns'],flows['radio']['window']['start_ns'])
            for f,r in flows.items():
                self.assertGreater(r['window']['unique_bytes'],0)
                self.assertEqual(r['window']['unique_bytes'],sum(x['unique_bytes'] for x in r['window']['subwindows']))
                self.assertTrue(r['received_eof']);self.assertEqual(r['tcp_final']['protocol'],socket.IPPROTO_TCP)
            ports=[answer['sender']['flows'][f]['tcp_final']['local'][1] for f in ('5g','radio')]
            self.assertEqual(len(set(ports)),2)
            self.assertAlmostEqual(answer['server']['sum_mbps'],sum(r['window']['average_mbps'] for r in flows.values()))
if __name__=='__main__':unittest.main()
