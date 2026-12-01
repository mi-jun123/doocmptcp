"""Flight recovery tests use only local journal fixtures and simulated workers."""
from pathlib import Path
import json
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from common import read_json, write_json
import flight_control as flight
import manage
import path_lease


class FlightControlTests(unittest.TestCase):
    def setUp(self):
        self.runs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(flight, 'RUNS', self.runs))
        self.group = self.runs/'flight_example'
        flight.create_group(self.group)
        self.calls = []
        self.client_alive = False
        self.stop_fails = False
        self.collect_fails = False
        self.enterContext(patch.object(flight, 'invoke', side_effect=self.action))

    def action(self, action, attempt, *options):
        self.calls.append((action, attempt.name, options))
        run = self.runs/attempt.name
        if action == 'deploy':
            run.mkdir()
            write_json(run/'prepared.json', {})
            return 0
        if action == 'start':
            return 0
        output = run/f'{action}_{len(self.calls):04d}'
        output.mkdir()
        states = {role: {'alive':False} for role in ('client','peer','cloud')}
        if action == 'status':
            states['client']['alive'] = self.client_alive
            write_json(output/'status.json', states)
        elif action == 'stop':
            if self.stop_fails:
                states['client']['alive'] = None
            write_json(output/'recovery.json', {'states':states})
            return 2 if self.stop_fails else 0
        elif action == 'path-release':
            write_json(output/'recovery.json', {'complete':True})
        elif action == 'collect':
            write_json(output/'collection.json', {'partial':self.collect_fails})
            (output/'original.log').write_text('immutable fixture', encoding='utf-8')
            return 2 if self.collect_fails else 0
        return 0

    def test_interrupted_a_is_kept_and_retried_then_b_uses_completed_a(self):
        original = flight.launch(self.group, 'A')
        flight.settle(self.group, original, request_stop=True)
        stopped = read_json(original/'settled.json')
        self.assertEqual(stopped['state'], 'INCOMPLETE')
        self.assertEqual(read_json(self.group/'latest_report.json')['completed_modes'], [])
        with self.assertRaisesRegex(ValueError, 'next stage .* is A'):
            flight.launch(self.group, 'B')
        second = flight.launch(self.group, None)
        self.assertNotEqual(original, second)
        self.assertEqual(read_json(second/'attempt.json')['mode'], 'A')
        with patch.object(flight, 'collection_success', side_effect=lambda _g, attempt, collection: {
            'attempt':attempt.name, 'session_id':'a_session', 'collection':collection.relative_to(self.runs).as_posix(),
        }):
            flight.settle(self.group, second, request_stop=False)
        third = flight.launch(self.group, None)
        self.assertEqual(read_json(third/'attempt.json')['mode'], 'B')
        self.assertEqual(self.calls[-2][2][-2:], ('--resume-run', second.name))
        self.assertTrue((self.runs/stopped['collection']/'original.log').is_file())

    def test_unknown_stop_keeps_attempt_and_collects_available_data(self):
        attempt = flight.launch(self.group, 'A')
        self.stop_fails = True
        with self.assertRaisesRegex(RuntimeError, 'could not be confirmed stopped'):
            flight.settle(self.group, attempt, request_stop=True)
        self.assertEqual([call[0] for call in self.calls[-2:]], ['stop','collect'])
        self.assertEqual(flight.open_attempt(self.group), attempt)
        self.assertFalse((attempt/'paths_released.json').exists())

    def test_partial_collection_retries_without_releasing_routes_twice(self):
        attempt = flight.launch(self.group, 'A')
        self.collect_fails = True
        with self.assertRaisesRegex(RuntimeError, 'log collection is incomplete'):
            flight.settle(self.group, attempt, request_stop=True)
        self.assertTrue((attempt/'paths_released.json').exists())
        self.collect_fails = False
        flight.settle(self.group, attempt, request_stop=False)
        self.assertEqual(sum(action == 'path-release' for action, *_ in self.calls), 1)
        self.assertEqual(len(list((self.runs/attempt.name).glob('collect_*/original.log'))), 2)
        self.assertIsNone(flight.open_attempt(self.group))

    def test_fresh_status_required_for_resume(self):
        attempt = flight.launch(self.group, 'A')
        self.assertIs(flight.sender_state(attempt), False)
        with patch.object(flight, 'invoke', return_value=2) as invoke:
            with self.assertRaisesRegex(RuntimeError, 'state is unknown'):
                flight.settle(self.group, attempt, request_stop=False)
            self.assertEqual([item.args[0] for item in invoke.call_args_list], ['status','collect'])

    def test_partial_deploy_without_start_can_retry(self):
        attempt = self.group/'attempts'/'interrupted_deploy'
        attempt.mkdir()
        flight.settle(self.group, attempt, request_stop=False)
        self.assertEqual(read_json(attempt/'settled.json')['state'], 'DEPLOYMENT_INCOMPLETE')
        self.assertEqual(self.calls, [])

    def test_rebooted_lease_does_not_touch_live_routes(self):
        with patch.object(path_lease, 'boot_id', return_value='next_boot'), patch.object(path_lease, 'cleanup') as cleanup:
            result = path_lease.release_flight(self.group, {'role':'air', 'boot_id':'last_boot'})
        self.assertEqual(result['state'], 'EXPIRED_ON_REBOOT')
        cleanup.assert_not_called()

    def test_never_started_attempt_is_collectable(self):
        attempt = flight.launch(self.group, 'A')
        states = {role:{'alive':False, 'reachable':True, 'state':'NOT_STARTED'} for role in ('client','peer','cloud')}
        layout = manage.remote_layout(attempt.name)
        with patch.object(manage, 'connect_control_boards') as connect, patch.object(manage, 'node_state', side_effect=states.values()), patch.object(manage, 'collect_available') as collect:
            connect.return_value.clients = {'peer':object(), 'client':object()}
            run = self.runs/attempt.name
            (run/'prepared.json').unlink()
            write_json(run/'prepared.json', {'flight':{'stage':'A'},'layout':layout})
            write_json(run/'config.json', read_json(self.group/'config.json'))
            manage.recover_controller(SimpleNamespace(action='collect'), attempt.name, run)
            collect.assert_called_once()
            self.assertTrue(collect.call_args.kwargs['flight'])
            record = next(run.glob('collect_*/collection.json'))
            self.assertFalse(read_json(record)['partial'])

    def test_reboot_evidence_can_replace_missing_remote_pid(self):
        attempt = flight.launch(self.group, 'A')
        run = self.runs/attempt.name
        prepared = run/'prepared.json'
        prepared.unlink()
        write_json(prepared, {'flight':{'stage':'A'}, 'layout':manage.remote_layout(attempt.name)})
        write_json(run/'started.json', {'processes':{'client':{'boot_id':'old_boot'}}})
        states = [dict(alive=False, reachable=True, state='NOT_STARTED', boot_id='new_boot'),
                  dict(alive=False, reachable=True), dict(alive=False, reachable=True)]
        with patch.object(manage, 'connect_control_boards') as connect, patch.object(manage, 'node_state', side_effect=states):
            connect.return_value.clients = {'peer':object(),'client':object()}
            manage.recover_controller(SimpleNamespace(action='status'), attempt.name, run)
        status = read_json(next(run.glob('status_*/status.json')))
        self.assertEqual(status['client']['state'], 'REBOOTED_SINCE_START')
        self.assertIs(status['client']['alive'], False)

    def test_c_starts_new_workers_with_the_accepted_a_and_b_paths(self):
        root = self.runs/'isolated_workspace'
        run_id = 'flight_example_C_attempt'
        local = root/'experiments/new_runs/rk3588'/run_id
        local.mkdir(parents=True)
        config = self.group/'config.json'
        write_json(local/'config.json',{**read_json(config),'gateway_uplink':'eth0'})
        layout = manage.remote_layout(run_id)
        manifest = {**read_json(self.group/'manifest.json'),'config.json':manage.digest(local/'config.json')}
        prior = ['flight_example_A_ok','flight_example_B_ok']
        write_json(local/'prepared.json', {'layout':layout, 'manifest':manifest,
                    'flight':{'stage':'C','group':self.group.name,'previous':prior}})
        checks = json.dumps({'hashes':manifest})
        listen = json.dumps({'tcp':'','udp':''})
        alive = json.dumps({'alive':True})
        board = Mock(side_effect=[checks,checks,listen,alive])
        cloud = Mock(side_effect=[checks,listen,alive])
        with (patch.object(manage, 'ROOT', root), patch.object(manage, 'connect_control_boards'),
              patch.object(manage, 'board_source', board), patch.object(manage, 'cloud', cloud),
              patch.object(manage, 'boot', return_value={'pid':1}) as boot, patch.object(manage.time, 'sleep'),
              patch.object(manage, 'path_preflight') as preflight, patch.object(manage, 'acquire_paths') as acquire,
              patch.object(manage, 'enforce_cc_gate') as cc):
            manage.controller(SimpleNamespace(action='start', run_id=run_id))
        self.assertFalse(cc.call_args.kwargs['set_default'])
        self.assertTrue(acquire.call_args.kwargs['flight'])
        self.assertEqual(acquire.call_args.kwargs['gateway_uplink'],'eth0')
        self.assertEqual(preflight.call_args.args[-1], 'C')
        gateway, receiver, sender = [call.args[-2] for call in boot.call_args_list]
        self.assertIn(self.group.name, gateway)
        self.assertEqual(gateway[-2:],['--expected-uplink','eth0'])
        self.assertEqual(receiver[-6:], ['--stage','C','--resume-from',
            manage.remote_layout(prior[0])['cloud']['run']+'/receiver_cloud', '--resume-from',
            manage.remote_layout(prior[1])['cloud']['run']+'/receiver_cloud'])
        self.assertEqual(sender[-6:], ['--stage','C','--resume-from',
            manage.remote_layout(prior[0])['client']['run']+'/sender206', '--resume-from',
            manage.remote_layout(prior[1])['client']['run']+'/sender206'])
