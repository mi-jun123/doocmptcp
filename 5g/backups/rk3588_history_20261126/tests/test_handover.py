import json
import datetime
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from analyze_handover import advancing,window,analyze
import udp_probe


class HandoverTests(unittest.TestCase):
    def test_full_acceptance_and_missing_tail_with_different_board_clocks(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            for role in ['client','peer']:(root/role).mkdir()
            client=[{'kind':'start','monotonic':10.,'local':['10.0.0.4',54321],'hz':100,'seconds':46}]
            receiver=[{'kind':'receiver_start','t':1009.}]
            for seq in range(4600):
                t=10.+seq*.01
                client.extend([{'kind':'sent','seq':seq,'t':t},{'kind':'received','seq':seq,'t':t+.06}])
                receiver.append({'kind':'data','seq':seq,'t':t+1000.02,'sender_t':t,'source':['10.0.0.4',54321]})
            receiver.append({'kind':'receiver_stop','t':1065.})
            events=[]
            for role,base in [('client',10.),('peer',1010.)]:
                headers=[]
                for i in range(21):
                    mode='radio' if i%2 else '5g';dev='eth1' if mode=='radio' else 'wg0'
                    at=1792578000+i*2
                    value={'role':role,'mode':mode,'request_monotonic':base+.2+i*2,'completed_monotonic':base+.22+i*2,
                           'at':datetime.datetime.fromtimestamp(at,datetime.timezone.utc).isoformat(),'change_ms':10.}
                    events.append({'role':role,'command':'overlay_route.py select','exit':0,'stdout':json.dumps(value)})
                    headers.append(f'{at+.2} {dev} In IP 10.0.0.4.54321 > 10.0.0.2.35888: UDP, length 28')
                headers.append('1792578000 wwan0 In IP 47.102.118.202.51820 > 10.1.1.1.12345: UDP, length 96')
                (root/role/'packets.log').write_text('\n'.join(headers))
                value={'role':role,'owned_route_absent':True,'main_routes_restored':True,'management_route_unchanged':True}
                events.append({'role':role,'command':'overlay_route.py reset','exit':0,'stdout':json.dumps(value)})
            (root/'orchestration.json').write_text(json.dumps({'profile':'handover_200ms','events':events}))
            (root/'client/udp.jsonl').write_text('\n'.join(json.dumps(r) for r in client))
            path=root/'peer/receiver.jsonl'
            path.write_text('\n'.join(json.dumps(r) for r in receiver))
            self.assertEqual(analyze(root)['verdict'],'PASS')
            # A tail after the last switch cannot be silently accepted.
            receiver=[r for r in receiver if r['kind']!='data' or r['seq']<4400]
            path.write_text('\n'.join(json.dumps(r) for r in receiver))
            self.assertNotEqual(analyze(root)['verdict'],'PASS')

    def test_exact_threshold_is_failure(self):
        data=[{'t':x,'seq':n} for n,x in enumerate([.4,.5,.6,.8,.9,1,1.1,1.3,1.4,1.5,1.6])]
        result=window(data,{'request_monotonic':1.,'completed_monotonic':1.01},0,3)
        self.assertTrue(result['evaluable'])
        self.assertEqual(result['max_progress_gap_ms'],200.)
        self.assertFalse(result['passed'])

    def test_silent_tail_is_not_discarded(self):
        data=[{'t':.49,'seq':0},{'t':.6,'seq':1}]
        result=window(data,{'request_monotonic':1.,'completed_monotonic':1.01},0,3)
        self.assertTrue(result['censored'])
        self.assertTrue(result['evaluable'])
        self.assertGreater(result['max_progress_gap_ms'],200)
        self.assertFalse(result['passed'])

    def test_duplicate_and_old_sequence_do_not_hide_gap(self):
        values=[{'t':.4,'seq':1},{'t':.5,'seq':2},{'t':.6,'seq':2},{'t':.7,'seq':1},
                {'t':.8,'seq':3},{'t':.9,'seq':4},{'t':1.,'seq':5},{'t':1.1,'seq':6},{'t':1.6,'seq':7}]
        clean=advancing(values)
        self.assertEqual(len(clean),7)
        self.assertFalse(window(clean,{'request_monotonic':1.,'completed_monotonic':1.01},0,3)['passed'])

    def test_missing_recording_coverage_never_passes(self):
        result=window([],{'request_monotonic':1.,'completed_monotonic':1.01},.9,1.2)
        self.assertFalse(result['evaluable'])
        self.assertFalse(result['passed'])

    def test_loopback_probe_logs_matching_packet_identity(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as s:
                s.bind(('127.0.0.1',0));port=s.getsockname()[1]
            errors=[]
            def serve():
                try:udp_probe.server('127.0.0.1',port,2,root/'server.json',root/'receiver.jsonl')
                except Exception as exc:errors.append(exc)
            worker=threading.Thread(target=serve);worker.start()
            limit=time.monotonic()+1
            while not (root/'receiver.jsonl').exists() and time.monotonic()<limit:time.sleep(.01)
            udp_probe.client('127.0.0.1','127.0.0.1',port,1,100,root/'udp.jsonl')
            worker.join(timeout=4)
            self.assertFalse(worker.is_alive());self.assertFalse(errors)
            received=[json.loads(s) for s in (root/'receiver.jsonl').read_text().splitlines()]
            client=[json.loads(s) for s in (root/'udp.jsonl').read_text().splitlines()]
            sent={r['seq']:r for r in client if r['kind']=='sent'}
            packets=[r for r in received if r['kind']=='data']
            self.assertGreater(len(packets),50)
            self.assertEqual(len(packets),len(sent))
            self.assertEqual(received[-1]['kind'],'receiver_stop')
            self.assertTrue(all(r['sender_t']==sent[r['seq']]['t'] for r in packets))


if __name__=='__main__':unittest.main()
