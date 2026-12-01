"""Meaningful offline/loopback checks. No external traffic or global network edits."""
import copy
import json
from pathlib import Path
import queue
import socket
import struct
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from common import Frames,Window,JsonStream,envelope,frame,validate_config,key_bytes
from guard import plan,Guard,inspect_endpoint
from monitor import bracket_volume,delta
from native import decode_array,unpack_info,diagnostic
from receiver import serve
from sender import preflight,run_case
from report import gain,analyze,replay_frames
from capture import decode_tcp,key_token,HeaderObserver,ForwardProof
from gateway import nat_candidate
from path_lease import acquire, build_plan, check_windows_prerequisites, cleanup as cleanup_path

def config(port=12345):
    return dict(run_id='loopback_test',pair_id='local_pair',profile='short',stage='bench',local_test=True,
                server_ipv4='127.0.0.1',server_port=port,transport='tcp',modes=['A'],interfaces={'5g':'lo','radio':'lo'},
                source={'kind':'synthetic'},warmup_s=.15,window_s=.6,n=3,payload_bytes=1024,max_mbps=2,sample_s=.05)

class Accounting(unittest.TestCase):
    def test_leased_path_scope_and_no_default_mutation(self):
        routes=build_plan('air','test_scope','10.43.252.82')
        self.assertEqual(len(routes),2)
        for r in routes:
            self.assertEqual(r[:4],['ip','route','add','49.235.168.27/32'])
            self.assertIn('186',r);self.assertNotIn('default',r)
        nat=build_plan('gateway','test_scope')[0]
        self.assertIn('192.168.2.206/32',nat);self.assertIn('35943',nat)
        self.assertEqual(nat[nat.index('--comment')+1],'TC03PATH_test_scope')

    def test_windows_plan_is_scoped_and_cleanup_removes_its_own_objects(self):
        route,nat=build_plan('gateway','test_windows',gateway_uplink='eth0')
        self.assertEqual(route[:10],['ip','route','add','49.235.168.27/32','via','192.168.50.1','dev','eth0','proto','186'])
        self.assertNotEqual(route[-1],build_plan('gateway','other',gateway_uplink='eth0')[0][-1])
        self.assertEqual(nat[-4:],['-j','SNAT','--to-source','192.168.50.201'])
        self.assertEqual(nat[nat.index('--dport')+1],'35943')
        with mock.patch('path_lease.command',return_value={'exit':0}) as command:
            result=cleanup_path({'role':'gateway','run_id':'test_windows','gateway_uplink':'eth0'})
        self.assertEqual(result['errors'],[])
        self.assertEqual([c.args[0] for c in command.call_args_list],
                         [nat[:5]+['-C']+nat[6:],nat[:5]+['-D']+nat[6:],route[:2]+['del']+route[3:]])

    def test_windows_preflight_preserves_wireguard_cloud_endpoint_and_allows_old_timewait(self):
        addresses={'eth0':['192.168.50.201']}
        checks=[{'exit':0,'stdout':out} for out in ('[{"dev":"eth0"}]','[]','TIME-WAIT 0 0 old peer','','peer 49.235.168.27:51820')]
        with mock.patch('path_lease.command',side_effect=checks) as command:
            with self.assertRaisesRegex(RuntimeError,'WIREGUARD_ENDPOINT'):
                check_windows_prerequisites(addresses)
        self.assertEqual(command.call_count,5)

    def test_windows_probe_failure_rolls_back_the_route_and_signals_lease_release(self):
        with tempfile.TemporaryDirectory() as td:
            folder=Path(td)/'path_lease'
            args=SimpleNamespace(output=folder,role='gateway',run_id='test_windows',seconds=540,gateway_uplink='eth0')
            def watcher(*_,**__):
                (folder/'watcher.json').touch()
                return mock.Mock()
            route={'exit':0,'stdout':'[{"dev":"eth0","gateway":"192.168.50.1"}]'}
            with (mock.patch('path_lease.os.geteuid',return_value=0,create=True),
                  mock.patch('path_lease.ipv4_addresses',return_value={'eth1':['192.168.2.201']}),
                  mock.patch('path_lease.snapshot',return_value={}),
                  mock.patch('path_lease.Path.read_text',return_value='1'),
                  mock.patch('path_lease.subprocess.Popen',side_effect=watcher),
                  mock.patch('path_lease.check_windows_prerequisites'),
                  mock.patch('path_lease.forwarded_route',return_value=route),
                  mock.patch('path_lease.probe_windows_forwarding',side_effect=TimeoutError),
                  mock.patch('path_lease.command',return_value={'exit':0}) as command):
                with self.assertRaises(TimeoutError):
                    acquire(args)
            self.assertTrue((folder/'release').exists())
            requested=[c.args[0] for c in command.call_args_list]
            planned_route,planned_nat=build_plan('gateway','test_windows',gateway_uplink='eth0')
            self.assertIn(planned_route,requested)
            self.assertIn(planned_route[:2]+['del']+planned_route[3:],requested)
            self.assertIn(planned_nat[:5]+['-D']+planned_nat[6:],requested)
    def test_report_keeps_causal_bound_method(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);(p/'A').mkdir();c=config();(p/'config.json').write_text(json.dumps(c))
            sr=dict(status='FAILED',session_id='s',warnings=[],error='development fixture',path_and_counter_evidence={
                'path_evidence':None,'causal_window_tx_bounds':[dict(interface='wwan0',basis='causal witness',tx_bytes_min=1,tx_bytes_max=2)]})
            (p/'A/sender_result.json').write_text(json.dumps(sr));analyze(p,p/'report')
            rows=(p/'report/sender_interfaces.csv').read_text()
            self.assertIn('cloud_window_causal_bounds',rows);self.assertIn('causal witness',rows)
    def test_fragment_crc_and_offsets(self):
        raw=frame(0,b'x'*256,100)+frame(1,b'y'*256,200);p=Frames(256);rows=[]
        for start in range(0,len(raw),17):rows.extend(p.feed(raw[start:start+17]))
        self.assertEqual([r['sequence'] for r in rows],[0,1]);self.assertEqual(rows[1]['offset'],256)
        bad=bytearray(frame(0,b'x'*256));bad[-1]^=1
        with self.assertRaises(ValueError):list(Frames(256).feed(bad))
    def test_actual_receive_time_half_open_and_duplicate(self):
        w=Window(10,60,10)
        def put(seq,ns):return w.accept(dict(sequence=seq,payload_bytes=100,sender_ns=1),ns)
        self.assertEqual(put(0,0),'warmup');self.assertEqual(put(1,10_000_000_000),'window')
        self.assertEqual(put(2,16_000_000_000),'window');self.assertEqual(put(2,17_000_000_000),'duplicate')
        self.assertEqual(put(3,70_000_000_000),'tail');r=w.result()
        self.assertEqual(r['unique_bytes'],200);self.assertEqual(r['subwindows'][0]['unique_bytes'],100)
        self.assertEqual(r['subwindows'][1]['unique_bytes'],100);self.assertEqual(r['subwindows'][-1]['unique_bytes'],0)
        self.assertAlmostEqual(r['average_mbps'],r['subwindow_mean_mbps'])
    def test_n_configurable_and_formal_guard(self):
        c=config();c.update(profile='formal',warmup_s=10,window_s=60,n=5)
        validate_config(c);c['n']=10;validate_config(c)
        c['n']=7
        with self.assertRaises(ValueError):validate_config(c)
        c['profile']='short';validate_config(c)
    def test_unexecuted_and_zero_baseline_are_not_infinite_gain(self):
        self.assertIsNone(gain(None,10));self.assertIsNone(gain(10,0))
        self.assertEqual(gain(30,20),50);self.assertEqual(gain(30,10),200)
    def test_sequence_gap_is_corruption(self):
        w=Window(1,2,2)
        with self.assertRaises(ValueError):w.accept(dict(sequence=1,payload_bytes=100,sender_ns=1),2)
    def test_raw_frame_replay_detects_result_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'frames.jsonl'
            p.write_text(json.dumps(dict(kind='FRAME',session_id='s',sequence=0,offset=0,payload_bytes=100,delivery_ns=15,phase='window'))+'\n')
            r=dict(session_id='s',complete_window=True,window=dict(n=1,window_start_ns=10,window_end_ns=20,unique_bytes=100,subwindows=[{'unique_bytes':100}]))
            self.assertTrue(replay_frames(r,p)['verified'])
            r['window']['unique_bytes']=200
            self.assertFalse(replay_frames(r,p)['verified'])

class IsolationAndDiagnostics(unittest.TestCase):
    def test_endpoint_closing_connection_keeps_original_conflict_rule(self):
        primary={'exit':0,'stdout':'FIN-WAIT-1 0 123 10.1.1.1:44001 49.235.168.27:35943\n','stderr':''}
        detail={'exit':0,'stdout':primary['stdout']+' timer:(on,200ms,0)','stderr':''}
        with mock.patch('guard.command',side_effect=[primary,detail]) as command:
            d=inspect_endpoint('49.235.168.27',35943)
        self.assertEqual(d['reason'],'existing_connection');self.assertEqual(d['states'],['FIN-WAIT-1'])
        self.assertEqual(d['check'],primary);self.assertEqual(d['process_details'],detail)
        self.assertEqual(command.call_args_list[0].args[0],['ss','-Hnt','dst','49.235.168.27:35943'])
    def test_endpoint_ss_failure_is_distinguished_from_connection(self):
        with mock.patch('guard.command',return_value={'exit':1,'stdout':'','stderr':'fixture failure'}) as command:
            d=inspect_endpoint('49.235.168.27',35943)
        self.assertEqual(d['reason'],'ss_unavailable');self.assertEqual(d['states'],[])
        self.assertNotIn('process_details',d);command.assert_called_once()
    def test_endpoint_clear_does_not_probe_unrelated_processes(self):
        with mock.patch('guard.command',return_value={'exit':0,'stdout':'','stderr':''}) as command:
            d=inspect_endpoint('49.235.168.27',35943)
        self.assertEqual(d['reason'],'clear');command.assert_called_once()
    def test_endpoint_conflict_saves_diagnostic_and_blocks_before_filter(self):
        with tempfile.TemporaryDirectory() as td:
            g=Guard(Path(td),'49.235.168.27',35943,[('wwan0','10.1.1.1')]);lock=mock.Mock()
            conflict={'reason':'existing_connection','states':['FIN-WAIT-1']}
            with mock.patch('guard.fcntl',mock.Mock(LOCK_EX=2,LOCK_NB=4)),mock.patch('guard.os.geteuid',return_value=0,create=True),mock.patch('builtins.open',return_value=lock),mock.patch('guard.inspect_endpoint',return_value=conflict),mock.patch('guard.write_json') as save,mock.patch('guard.command') as mutate:
                with self.assertRaisesRegex(RuntimeError,'existing_connection states=FIN-WAIT-1'):g.__enter__()
            save.assert_called_once_with(Path(td)/'endpoint_guard_check.json',conflict)
            mutate.assert_not_called();lock.close.assert_called_once();self.assertIsNone(g.lock)
    def test_filter_scope_and_no_global_flush(self):
        p=plan('49.235.168.27',35943,[('wwan0','10.1.1.1')],'TC03_'+'a'*16)
        self.assertEqual(p['jump'][:7],['OUTPUT','-p','tcp','-d','49.235.168.27/32','--dport','35943'])
        self.assertFalse(any('-F' in a or 'route' in a or 'sysctl' in a for a in p['add']))
        with self.assertRaises(ValueError):plan('1.2.3.4',22,[('eth1','1.2.3.4')],'TC03_'+'a'*16)
    def test_cleanup_precedes_log_write_failure(self):
        with tempfile.TemporaryDirectory() as td:
            g=Guard(Path(td),'49.235.168.27',35943,[('wwan0','10.1.1.1')]);lock=mock.Mock();g.lock=lock
            with mock.patch('guard.command',return_value={'exit':1}),mock.patch('guard.cleanup',return_value=[]) as clean,mock.patch('guard.write_json',side_effect=OSError('disk full')):
                with self.assertRaises(RuntimeError):g.__exit__(None,None,None)
            clean.assert_called_once();lock.close.assert_called_once();self.assertFalse(g.active)
    def test_wrong_radio_gateway_blocks_before_mutation(self):
        c=config();c.update(local_test=False,transport='mptcp',interfaces={'5g':'wwan0','radio':'eth1'},server_ipv4='49.235.168.27')
        with mock.patch('sender.ipv4_addresses',return_value={'wwan0':['10.1.1.1'],'eth1':['192.168.2.206']}),mock.patch('sender.command',return_value={'exit':0,'stdout':'[{"dev":"eth1","gateway":"192.168.2.1"}]'}):
            r=preflight(c,'B')
        self.assertTrue(any('RADIO_GATEWAY_MISMATCH' in s for s in r['problems']))
    def test_radio_preflight_requires_new_source_even_if_legacy_alias_is_first(self):
        c=config()
        c.update(local_test=False,transport='mptcp',server_ipv4='49.235.168.27',gateway_ipv4='192.168.2.201',
                 interfaces={'5g':'wwan0','radio':'eth1'})
        addresses={'wwan0':['10.1.1.1'],'eth1':['192.168.1.206','192.168.2.206']}
        route={'exit':0,'stdout':'[{"dev":"eth1","gateway":"192.168.2.201"}]'}
        with mock.patch('sender.ipv4_addresses',return_value=addresses),mock.patch('sender.command',return_value=route) as command:
            result=preflight(c,'B')
            self.assertEqual(result['problems'],[])
            self.assertEqual(result['allowed'],[('eth1','192.168.2.206')])
            command.assert_any_call(['ip','-j','route','get','49.235.168.27','from','192.168.2.206','oif','eth1'])
            addresses['eth1']=['192.168.1.206']
            self.assertEqual(preflight(c,'B')['problems'],['RADIO_SOURCE_ADDRESS_MISSING: 192.168.2.206'])
    def test_native_arrays_truncation_and_flags(self):
        raw=struct.pack('=IIII',16,2,8,8)+b'a'*8+b'b'*8
        self.assertEqual(decode_array(raw),[b'a'*8,b'b'*8])
        with self.assertRaises(ValueError):decode_array(raw[:-2])
        info=bytearray(48);struct.pack_into('=II',info,8,3,42)
        self.assertTrue(unpack_info(info)['fallback']);self.assertTrue(unpack_info(info)['remote_key_received'])
    def test_real_diagnostic_shape_is_json_serializable(self):
        a=bytearray(256);struct.pack_into('=H',a,0,2);a[4:8]=socket.inet_aton('127.0.0.1')
        struct.pack_into('=H',a,128,2);a[132:136]=socket.inet_aton('127.0.0.1')
        ti=bytearray(232);ti[0]=1;struct.pack_into('=Q',ti,200,777)
        info=bytearray(48);struct.pack_into('=II',info,8,2,42)
        sock=mock.Mock();sock.getsockopt.side_effect=lambda level,opt,size:bytes(info) if level==284 else b'rmptcp\0'
        with mock.patch('native.array_option',side_effect=[[bytes(a)],[bytes(ti)],[bytes(a)]]):d=diagnostic(sock)
        self.assertEqual(d['subflows'][0]['tcp']['bytes_sent'],777)
        json.dumps(d)
    def test_causal_counter_bounds_and_reset(self):
        def r(t,b):return dict(monotonic_ns=t,interfaces={'eth1':{'tx_bytes':b,'tx_packets':b}})
        rows=[r(0,0),r(10,100),r(20,200),r(30,300),r(40,400)]
        b=bracket_volume(rows,[8,12],[28,32],'eth1')
        self.assertEqual((b['tx_bytes_min'],b['tx_bytes_max']),(0,400))
        rows[2]['interfaces']['eth1']['tx_bytes']=50
        self.assertIsNone(bracket_volume(rows,[8,12],[28,32],'eth1')['tx_bytes_min'])
    def test_capture_token_cannot_mix_connections(self):
        o=HeaderObserver.__new__(HeaderObserver);o.events={};o.lock=threading.Lock()
        key='0001020304050607';token=key_token(key,1)
        base=dict(source='10.0.0.1',destination='20.0.0.1',sport=35943,dport=30000,flags=18,payload_bytes=0,
                  options=[{'subtype':0,'version':1,'sender_key':key}])
        o.ingest(base,False)
        reply=dict(source='20.0.0.1',destination='10.0.0.1',sport=30000,dport=35943,flags=16,payload_bytes=10,
                   options=[{'subtype':0,'version':1,'receiver_key':key}])
        o.ingest(reply,True)
        self.assertEqual(len(o.events),1);state=list(o.events.values())[0]
        self.assertEqual(state['token'],token);self.assertTrue(state['capable_confirmed'])
    def test_gateway_forward_match_survives_nat_without_inventing_other_packets(self):
        p=ForwardProof('192.168.2.206','eth1','wwan0');p.set_context(dict(session_id='s1',mode='B'))
        packet=dict(source='192.168.2.206',destination='49.235.168.27',sport=10000,dport=35943,seq=100,ack=55,flags=24,payload_bytes=1400,options=[])
        p.add(packet,'eth1','in')
        nat=dict(packet,source='10.2.2.2',sport=20000)
        p.add(nat,'wwan0','out')
        self.assertEqual(p.results['s1']['matched_tcp_payload_bytes'],1400)
        p.add(dict(nat,seq=5000),'wwan0','out')
        self.assertEqual(p.results['s1']['matched_upload_packets'],1)
    def test_wifi_nat_does_not_count_as_radio_nat(self):
        wifi='-A POSTROUTING -s 192.168.150.0/24 ! -d 192.168.150.0/24 -j MASQUERADE'
        self.assertFalse(nat_candidate(wifi,'192.168.2.206','wwan0','49.235.168.27'))
    def test_radio_nat_candidate_matches_source_and_egress(self):
        rule='-A POSTROUTING -s 192.168.2.0/24 -o wwan0 -j MASQUERADE'
        self.assertTrue(nat_candidate(rule,'192.168.2.206','wwan0','49.235.168.27'))
        self.assertFalse(nat_candidate(rule,'192.168.2.206','eth0','49.235.168.27'))

class Loopback(unittest.TestCase):
    def test_failed_preflight_keeps_interface_logs_and_does_not_apply_guard(self):
        c=config();c.update(local_test=False,transport='mptcp',server_ipv4='49.235.168.27',interfaces={'5g':'wwan0','radio':'eth1'})
        with tempfile.TemporaryDirectory() as td, mock.patch('sender.ensure_system',return_value={'ready':True,'paused':False}), mock.patch('sender.ipv4_addresses',return_value={'wwan0':['10.1.1.1'],'eth1':['192.168.2.206']}), mock.patch('sender.command',return_value={'exit':0,'stdout':'[{"dev":"eth1","gateway":"192.168.2.1"}]'}):
            out=Path(td)/'failed';r=run_case(c,'B',out)
            self.assertEqual(r['status'],'FAILED');self.assertIn('RADIO_GATEWAY_MISMATCH',r['error'])
            self.assertTrue((out/'interfaces.jsonl').is_file());self.assertFalse((out/'guard_lease.json').exists())
            self.assertEqual(len(r['whole_case_interfaces']),2)
    def test_incomplete_window_is_null_not_zero(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);ports=queue.Queue();stop=threading.Event()
            worker=threading.Thread(target=serve,args=('127.0.0.1',0,root/'cloud','tcp',5,key_bytes(True),stop,ports.put),daemon=True)
            worker.start();port=ports.get(timeout=3);sock=socket.create_connection(('127.0.0.1',port));sock.settimeout(3)
            stream=JsonStream(sock);challenge=stream.receive()
            hello=dict(run_id='bad',pair_id='bad',session_id='closed_early',mode='A',nonce=challenge['nonce'],
                       local_test=True,profile='short',warmup_s=1,window_s=1,n=10,payload_bytes=256)
            try:
                stream.send(envelope(hello,key_bytes(True)));stream.receive();sock.sendall(frame(0,b'x'*256));sock.shutdown(socket.SHUT_WR)
                result=stream.receive()['result']
                self.assertFalse(result['complete_window']);self.assertIsNone(result['window']['average_mbps'])
                self.assertIsNone(result['window']['unique_bytes']);self.assertTrue(all(r['mbps'] is None for r in result['window']['subwindows']))
            finally:sock.close();stop.set();worker.join(timeout=3)
    def test_real_socket_transport_and_immutable_report(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);ports=queue.Queue();stop=threading.Event()
            thread=threading.Thread(target=serve,args=('127.0.0.1',0,root/'cloud','tcp',6,key_bytes(True),stop,ports.put),daemon=True)
            thread.start();port=ports.get(timeout=3);c=config(port)
            pair=root/'sender';pair.mkdir();(pair/'config.json').write_text(json.dumps(c))
            try:r=run_case(c,'A',pair/'A')
            finally:stop.set();thread.join(timeout=4)
            self.assertEqual(r['status'],'COMPLETE',r)
            receiver=json.loads((pair/'A/receiver_result.json').read_text())
            self.assertTrue(receiver['complete_window']);self.assertGreater(receiver['window']['unique_bytes'],0)
            self.assertTrue(receiver['window']['bytes_conserved'])
            self.assertTrue((pair/'A/interfaces.jsonl').exists())
            summary=analyze(pair,root/'analysis',cloud_root=root/'cloud')
            self.assertEqual(summary['status'],'LOCAL_TEST_ONLY')
            self.assertIsNone(summary['gain_5g_pct'])
            self.assertTrue(summary['rows'][0]['cloud_raw_replay'])
            with self.assertRaises(FileExistsError):analyze(pair,root/'analysis')
            self.assertFalse(thread.is_alive())

if __name__=='__main__':unittest.main(verbosity=2)
