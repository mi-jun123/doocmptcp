"""v1.1 local regressions: no board login, external traffic or firewall mutation."""
import json
import os
from pathlib import Path
import queue
import socket
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock,Mock,patch

import manage
from common import key_bytes
from receiver import serve
from report import analyze
from sender import run_case
from transition import wait_for_previous


OWNED=[dict(local_address='10.1.1.1',local_port=40001,remote_address='49.235.168.27',remote_port=35943)]
def probe_result(state=None,address='10.1.1.1:40001'):
    return dict(reason='existing_connection' if state else 'clear',check={'exit':0,'stdout':f'{state} 0 0 {address} 49.235.168.27:35943\n' if state else ''})


class SettleTests(unittest.TestCase):
    def test_known_subflow_is_waited_for_then_final_guard_still_required(self):
        with tempfile.TemporaryDirectory() as td:
            probe=Mock(side_effect=[probe_result('ESTAB'),probe_result()]);stop=Mock();stop.is_set.return_value=False
            result=wait_for_previous(Path(td),'49.235.168.27',35943,OWNED,1,stop,probe)
            self.assertEqual(result['status'],'CLEAR');self.assertEqual(len(result['polls']),2)
            stop.wait.assert_called_once();self.assertTrue((Path(td)/'endpoint_settle.json').exists())
    def test_foreign_connection_is_not_waited_for_or_killed(self):
        with tempfile.TemporaryDirectory() as td:
            stop=Mock();stop.is_set.return_value=False
            with self.assertRaisesRegex(RuntimeError,'UNOWNED_CONNECTION'):
                wait_for_previous(Path(td),'49.235.168.27',35943,OWNED,1,stop,lambda *_:probe_result('ESTAB','10.1.1.2:40002'))
            stop.wait.assert_not_called()
    def test_owned_connection_timeout_is_bounded_and_still_blocks(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(RuntimeError,'OWNED_CONNECTION_TIMEOUT'):
                wait_for_previous(Path(td),'49.235.168.27',35943,OWNED,.03,probe=lambda *_:probe_result('ESTAB'))
            result=json.loads((Path(td)/'endpoint_settle.json').read_text());self.assertLess(result['elapsed_s'],1)
    def test_ss_failure_and_cancellation_fail_closed(self):
        for status,probe,stop in [('SS_UNAVAILABLE',lambda *_:{'reason':'ss_unavailable','check':{'exit':1}},None),('CANCELLED',None,threading.Event())]:
            if stop:stop.set()
            with tempfile.TemporaryDirectory() as td,self.assertRaisesRegex(RuntimeError,status):
                wait_for_previous(Path(td),'49.235.168.27',35943,OWNED,1,stop,probe)


class CaptureEpochTests(unittest.TestCase):
    def exercise(self,current_drops=0,two=False):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);ready=queue.Queue();stop=threading.Event();instances=[]
            class Observer:
                def __init__(self,folder,port):
                    self.folder=folder;self.drops=current_drops;self.error=None;self.calls=0;instances.append(self)
                def start(self):return self
                def snapshot_for(self,sock):
                    self.calls+=1
                    return dict(capable_confirmed=True,capture_error=None,capture_drops=self.drops,
                                flows=[dict(key=['fixture_flow'],incoming_payload_bytes=self.calls*1024,capable_confirmed=True,join_confirmed=False)])
                def close(self):self.drops=11 # old epoch history must not contaminate the next one
            def tcp_socket(_):return socket.socket(socket.AF_INET,socket.SOCK_STREAM)
            unsupported={'mptcp_error':'fixture EOPNOTSUPP','subflows_error':'fixture EOPNOTSUPP'}
            with patch('receiver.open_socket',side_effect=tcp_socket),patch('receiver.HeaderObserver',Observer),patch('receiver.diagnostic',side_effect=lambda *_:dict(unsupported)):
                worker=threading.Thread(target=serve,args=('127.0.0.1',0,root/'cloud','mptcp',5,key_bytes(True),stop,ready.put),daemon=True)
                worker.start();port=ready.get(timeout=3);results=[]
                try:
                    for mode in (['A','B'] if two else ['A']):
                        c=dict(run_id='fixture',pair_id='fixture',profile='short',stage='bench',local_test=True,
                               server_ipv4='127.0.0.1',server_port=port,transport='tcp',modes=[mode],interfaces={'5g':'lo','radio':'lo'},
                               source={'kind':'BACKUP_TEST_CREDENTIAL'},warmup_s=.1,window_s=.2,n=2,payload_bytes=1024,max_mbps=2,sample_s=.05)
                        results.append(run_case(c,mode,root/mode))
                    if current_drops:
                        result=results[0];self.assertEqual(result['status'],'FAILED');self.assertIsNone(result['sender_error'])
                        self.assertIn('PATH_NOT_READY',result['receiver_error']);self.assertEqual(result['error'],result['receiver_error'])
                        rr=json.loads((root/'A/receiver_result.json').read_text());self.assertGreater(rr['window']['warmup_bytes'],0)
                        (root/'config.json').write_text(json.dumps(c));summary=analyze(root,root/'report',cloud_root=root/'cloud')
                        self.assertEqual(summary['rows'][0]['error'],result['receiver_error'])
                    else:
                        self.assertTrue(all(x['status']=='COMPLETE' for x in results),results)
                        if two:
                            a=json.loads((root/'A/receiver_result.json').read_text());b=json.loads((root/'B/receiver_result.json').read_text())
                            self.assertNotEqual(a['capture_epoch']['folder'],b['capture_epoch']['folder'])
                            self.assertEqual(b['path_readiness']['diagnostic']['packet_evidence']['capture_drops'],0)
                            self.assertEqual(instances[0].drops,11)
                finally:stop.set();worker.join(timeout=3)
                self.assertFalse(worker.is_alive())
    def test_each_mode_rearms_before_accept_and_does_not_inherit_drops(self):self.exercise(two=True)
    def test_current_epoch_drops_still_block_and_cloud_error_is_propagated(self):self.exercise(current_drops=1)


class RecoveryTests(unittest.TestCase):
    def setup_run(self,root):
        layout={role:{'release':'/fixture/'+role,'run':'/fixture/run/'+role} for role in ['client','peer','cloud']}
        (root/'prepared.json').write_text(json.dumps({'layout':layout}));return layout
    def test_cloud_stop_runs_when_board_entry_is_down(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);self.setup_run(root)
            with patch.dict(os.environ,{'RK3588_SSH_PASSWORD':'BACKUP_TEST_CREDENTIAL'}),patch('manage.JumpBoards',side_effect=OSError('fixture entry down')) as connect,patch('manage.node_state',return_value={'alive':False,'reachable':True}) as state:
                with self.assertRaises(SystemExit) as exc:manage.recover_controller(SimpleNamespace(action='stop'),'fixture',root)
            connect.assert_called_once_with('BACKUP_TEST_CREDENTIAL',entry='201',only='5g')
            self.assertEqual(exc.exception.code,2);self.assertEqual([c.args[1] for c in state.call_args_list],['cloud'])
            result=json.loads(next(root.glob('stop_*/recovery.json')).read_text());self.assertFalse(result['complete'])
    def test_cloud_recovery_does_not_require_a_board_password(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);self.setup_run(root)
            with patch.dict(os.environ,{},clear=True),patch('manage.JumpBoards') as boards,patch('manage.node_state',return_value={'alive':False,'reachable':True}) as state:
                with self.assertRaises(SystemExit):manage.recover_controller(SimpleNamespace(action='stop'),'fixture',root)
            boards.assert_not_called();self.assertEqual([c.args[1] for c in state.call_args_list],['cloud'])
    def test_reachable_board_and_cloud_are_stopped_without_pair_requirement(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);self.setup_run(root);boards=Mock();boards.clients={'peer':Mock()}
            with patch.dict(os.environ,{'RK3588_SSH_PASSWORD':'BACKUP_TEST_CREDENTIAL'}),patch('manage.JumpBoards',return_value=boards),patch('manage.node_state',return_value={'alive':False,'reachable':True}) as state:
                with self.assertRaises(SystemExit):manage.recover_controller(SimpleNamespace(action='stop'),'fixture',root)
            self.assertEqual([c.args[1] for c in state.call_args_list],['peer','cloud']);boards.require_air.assert_not_called();boards.close.assert_called_once()
    def test_release_reachable_board_despite_missing_peer(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);self.setup_run(root);boards=Mock();boards.clients={'client':Mock()}
            with patch.dict(os.environ,{'RK3588_SSH_PASSWORD':'BACKUP_TEST_CREDENTIAL'}),patch('manage.JumpBoards',return_value=boards),patch('manage.node_state',return_value={'alive':False,'reachable':True}),patch('manage.release_owned_path',return_value={'errors':[]}) as release:
                with self.assertRaises(SystemExit):manage.recover_controller(SimpleNamespace(action='path-release'),'fixture',root)
            self.assertEqual([c.args[1] for c in release.call_args_list],['client'])
    def test_partial_collect_is_recorded_without_boards(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);self.setup_run(root)
            with patch.dict(os.environ,{'RK3588_SSH_PASSWORD':'BACKUP_TEST_CREDENTIAL'}),patch('manage.JumpBoards',side_effect=OSError('fixture down')),patch('manage.node_state',return_value={'alive':False,'reachable':True}),patch('manage.collect_available') as collect:
                with self.assertRaises(SystemExit):manage.recover_controller(SimpleNamespace(action='collect'),'fixture',root)
            collect.assert_called_once();self.assertIsNone(collect.call_args.args[0])
            result=json.loads(next(root.glob('collect_*/collection.json')).read_text());self.assertTrue(result['partial'])
    def test_board_only_collection_uses_sftp_without_cloud_status_or_download(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);layout=self.setup_run(root)
            (root/'prepared.json').write_text(json.dumps({'layout':layout,'flight':{'stage':'C'}}))
            boards=Mock();boards.clients={role:MagicMock() for role in ('client','peer')}
            with (patch('manage.connect_control_boards',return_value=boards),
                  patch('manage.node_state',return_value={'alive':False,'reachable':True}) as state,
                  patch('manage.download') as download,patch('manage.cloud') as cloud):
                manage.recover_controller(SimpleNamespace(action='collect',boards_only=True),'fixture',root)
            self.assertEqual([c.args[1] for c in state.call_args_list],['client','peer'])
            self.assertEqual({c.args[2].name for c in download.call_args_list},
                             {'sender206','gateway201','control206','control201','path_lease206','path_lease201'})
            cloud.assert_not_called()
            receipt=next(root.glob('collect_*/boards_collection.json'))
            self.assertFalse(json.loads(receipt.read_text())['partial'])
            self.assertFalse((receipt.parent/'collection.json').exists())
    def test_automatic_flight_status_checks_only_the_sender(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);layout=self.setup_run(root)
            (root/'prepared.json').write_text(json.dumps({'layout':layout,'flight':{'stage':'C'}}))
            boards=Mock();boards.clients={'client':Mock(),'peer':Mock()}
            with (patch('manage.connect_control_boards',return_value=boards),
                  patch('manage.node_state',return_value={'alive':False,'reachable':True}) as state):
                manage.recover_controller(SimpleNamespace(action='status',sender_only=True),'fixture',root)
            state.assert_called_once_with(boards,'client',layout['client'],stop=False)
            saved=json.loads(next(root.glob('status_*/status.json')).read_text())
            self.assertEqual(set(saved),{'client'})
    def test_archive_copy_disables_ssh_proxy_and_connection_reuse(self):
        with patch('manage.subprocess.run',return_value=SimpleNamespace(returncode=0,stderr='')) as run:
            result=manage.download_cloud_archive('/fixture/a.tar.gz',Path('fixture.tar.gz'))
        run.assert_called_once()
        argv=run.call_args.args[0]
        self.assertEqual(result['via'],'native OpenSSH')
        self.assertEqual(argv[-2],manage.CLOUD+':/fixture/a.tar.gz')
        for option in ('StrictHostKeyChecking=yes','ProxyJump=none','ProxyCommand=none','ControlPath=none'):
            self.assertIn(option,argv)
    def test_generated_remote_status_code_compiles(self):
        compile(manage.status_code({'run':'/fixture'},'sender',stop=True),'status_fixture','exec')

    def test_control_has_no_radio_fallback_if_wireguard_is_down(self):
        peer=Mock()
        transport=peer.get_transport.return_value
        transport.open_channel.side_effect=OSError('fixture WireGuard path down')
        with patch.dict(os.environ,{'RK3588_SSH_PASSWORD':'BACKUP_TEST_CREDENTIAL'}),patch('access.ENTRY','206'),patch('access.Boards.connect',return_value=peer) as direct:
            boards=manage.connect_control_boards()
        try:
            direct.assert_called_once_with('192.168.50.201','BACKUP_TEST_CREDENTIAL')
            transport.open_channel.assert_called_once_with('direct-tcpip',('10.0.0.4',22),('127.0.0.1',0),timeout=6)
            self.assertEqual(set(boards.clients),{'peer'})
        finally:
            boards.close()


if __name__=='__main__':unittest.main(verbosity=2)
