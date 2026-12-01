"""CC admission branches are simulated locally; no host sysctl is modified."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from cc_gate import ensure_system,ensure_socket,paused,require,CCGatePaused
import manage
import tc03
from test_tc03 import config


class Socket:
    def __init__(self,current='rmptcp_guard',switch_error=False,sticky=False):self.current=current;self.switch_error=switch_error;self.sticky=sticky;self.switches=[]
    def __enter__(self):return self
    def __exit__(self,*_):pass
    def getsockopt(self,*_):return self.current.encode()+b'\0'
    def setsockopt(self,level,opt,value):
        self.switches.append(value)
        if self.switch_error:raise OSError('fixture denied')
        if not self.sticky:self.current=value.decode()


class Kernel:
    def __init__(self,current='rmptcp_guard',available='reno cubic rmptcp_guard',write_error=False,sticky=False,module_names=None):
        self.current=current;self.available=available;self.write_error=write_error;self.sticky=sticky;self.calls=[];self.module_names=module_names
    def __call__(self,argv):
        self.calls.append(argv)
        if argv[0]=='modprobe':
            if self.module_names is None:return {'exit':1,'stdout':'','stderr':'fixture module missing'}
            self.available=self.module_names;return {'exit':0,'stdout':'','stderr':''}
        if argv[1]=='-w':
            if self.write_error:return {'exit':1,'stdout':'','stderr':'fixture denied'}
            if not self.sticky:self.current='rmptcp_guard'
            return {'exit':0,'stdout':'net.ipv4.tcp_congestion_control = rmptcp_guard','stderr':''}
        return {'exit':0,'stdout':self.available if 'available' in argv[2] else self.current,'stderr':''}


class GateTests(unittest.TestCase):
    def test_already_rmptcp_guard_does_not_write_system_default(self):
        kernel=Kernel();r=ensure_system(runner=kernel,socket_factory=lambda _:Socket())
        self.assertTrue(r['ready']);self.assertFalse(r['switched']);self.assertFalse(any(x[1]=='-w' for x in kernel.calls))
    def test_other_default_is_switched_and_read_back(self):
        kernel=Kernel(current='cubic');r=ensure_system(runner=kernel,socket_factory=lambda _:Socket())
        self.assertTrue(r['ready']);self.assertTrue(r['switched']);self.assertEqual(r['before'],'cubic');self.assertEqual(r['after'],'rmptcp_guard')
        self.assertEqual([x for x in kernel.calls if x[1]=='-w'],[['sysctl','-w','net.ipv4.tcp_congestion_control=rmptcp_guard']])
    def test_flight_changes_probe_socket_without_writing_the_default(self):
        kernel=Kernel(current='cubic');sock=Socket('cubic')
        result=ensure_system(runner=kernel,socket_factory=lambda _:sock,set_default=False)
        self.assertTrue(result['ready']);self.assertEqual(result['before'], 'cubic')
        self.assertEqual(result['after'], 'cubic');self.assertEqual(sock.switches, [b'rmptcp_guard'])
        self.assertFalse(any(call[1]=='-w' for call in kernel.calls))
    def test_missing_algorithm_or_unreadable_values_pause_without_write(self):
        for kernel,reason in [(Kernel(available='reno cubic'),'MODULE_LOAD_FAILED'),(Kernel(current=''),'CURRENT_UNDETECTED'),(Kernel(available=''),'AVAILABLE_UNDETECTED')]:
            factory=Mock();r=ensure_system(runner=kernel,socket_factory=factory)
            self.assertFalse(r['ready']);self.assertTrue(r['paused']);self.assertEqual(r['reason'],reason);factory.assert_not_called()
            self.assertFalse(any(x[1]=='-w' for x in kernel.calls))
    def test_read_only_missing_module_never_loads_or_changes_default(self):
        kernel=Kernel(available='reno cubic');r=ensure_system(apply=False,runner=kernel,socket_factory=Mock())
        self.assertEqual(r['reason'],'RMPTCP_GUARD_UNAVAILABLE')
        self.assertTrue(all(x[0]=='sysctl' and x[1]=='-n' for x in kernel.calls))
    def test_on_demand_load_requeries_algorithm_and_checks_actual_socket(self):
        kernel=Kernel(current='cubic',available='reno cubic',module_names='reno cubic rmptcp_guard')
        r=ensure_system(runner=kernel,socket_factory=lambda _:Socket())
        self.assertTrue(r['ready']);self.assertTrue(r['module_load_attempted']);self.assertFalse(r['persistence'])
        self.assertEqual(kernel.calls.count(['modprobe','rmptcp_guard']),1)
        self.assertTrue(r['probe_socket']['ready'])
    def test_module_success_without_algorithm_registration_still_pauses(self):
        kernel=Kernel(current='cubic',available='reno cubic',module_names='reno cubic')
        factory=Mock();r=ensure_system(runner=kernel,socket_factory=factory)
        self.assertEqual(r['reason'],'RMPTCP_GUARD_UNAVAILABLE');factory.assert_not_called()
        self.assertFalse(any(x[1]=='-w' for x in kernel.calls))
    def test_sysctl_failure_is_not_treated_as_an_empty_success(self):
        r=ensure_system(runner=lambda _:dict(exit=1,stdout='',stderr='fixture sysctl failed'),socket_factory=Mock())
        self.assertEqual(r['reason'],'CURRENT_UNDETECTED')
    def test_switch_failure_and_failed_readback_pause(self):
        for kernel,reason in [(Kernel(current='cubic',write_error=True),'SWITCH_FAILED'),(Kernel(current='cubic',sticky=True),'VERIFY_FAILED')]:
            factory=Mock();r=ensure_system(runner=kernel,socket_factory=factory);self.assertEqual(r['reason'],reason);factory.assert_not_called()
    def test_read_only_mismatch_requests_switch_without_writing(self):
        k=Kernel(current='cubic');r=ensure_system(apply=False,runner=k,socket_factory=Mock())
        self.assertEqual(r['reason'],'SWITCH_REQUIRED');self.assertFalse(any(x[1]=='-w' for x in k.calls))
    def test_actual_socket_algorithm_is_detected_switched_and_verified(self):
        s=Socket('cubic');r=ensure_socket(s);self.assertTrue(r['ready']);self.assertEqual(s.switches,[b'rmptcp_guard']);self.assertTrue(r['switched'])
    def test_socket_detection_switch_or_verify_errors_pause(self):
        bad=Mock();bad.getsockopt.side_effect=OSError('fixture undetected')
        for sock,reason in [(bad,'SOCKET_UNDETECTED'),(Socket('cubic',switch_error=True),'SOCKET_SWITCH_FAILED'),(Socket('cubic',sticky=True),'SOCKET_VERIFY_FAILED')]:
            r=ensure_socket(sock);self.assertEqual(r['reason'],reason)
            with self.assertRaises(CCGatePaused):require(r)
    def test_missing_native_socket_pauses(self):
        factory=Mock(side_effect=OSError('fixture protocol unavailable'))
        self.assertEqual(ensure_system(runner=Kernel(),socket_factory=factory)['reason'],'MPTCP_SOCKET_UNAVAILABLE')
    def test_start_gate_failure_does_not_boot_observers_or_business(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);rid='cc_pause';local=root/'experiments/new_runs/rk3588'/rid;local.mkdir(parents=True)
            (local/'prepared.json').write_text(json.dumps({'layout':{'client':{'release':'/fixture','run':'/fixture/run'}},'manifest':{}}))
            (local/'config.json').write_text(json.dumps({'congestion_control':'rmptcp_guard'}));boards=Mock()
            with patch.object(manage,'ROOT',root),patch.object(manage,'JumpBoards',return_value=boards) as connect,patch.dict(manage.os.environ,{'RK3588_SSH_PASSWORD':'BACKUP_TEST_CREDENTIAL'}),patch.object(manage,'board_source',side_effect=[json.dumps({'hashes':{}}),json.dumps(paused('RMPTCP_GUARD_UNAVAILABLE'))]),patch.object(manage,'boot') as boot,patch.object(manage,'cloud') as cloud:
                with self.assertRaises(SystemExit) as error:manage.controller(SimpleNamespace(action='start',run_id=rid))
                self.assertEqual(error.exception.code,2);boot.assert_not_called();cloud.assert_not_called()
            connect.assert_called_once_with('BACKUP_TEST_CREDENTIAL',entry='201',only='5g')
            self.assertFalse((local/'started.json').exists());self.assertTrue(list(local.glob('start_*/cc_check.json')))
    def test_runtime_cc_pause_stops_remaining_modes(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);c=config();c['modes']=['A','B','C'];p=root/'config.json';p.write_text(json.dumps(c));out=root/'pair'
            failure={'status':'FAILED','pause_requested':True,'pause_reason':paused('RMPTCP_GUARD_UNAVAILABLE')}
            with patch('sys.argv',['tc03.py','pair','--config',str(p),'--output',str(out)]),patch('sender.run_case',return_value=failure) as run,patch('report.analyze',return_value={'status':'NOT_VERIFIED'}):
                with self.assertRaises(SystemExit) as error:tc03.main()
                self.assertEqual(error.exception.code,2);self.assertEqual(run.call_count,1)
            self.assertTrue(json.loads((out/'pair_result.json').read_text())['paused']);self.assertFalse((out/'B').exists())


if __name__=='__main__':unittest.main()
