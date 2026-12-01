"""Controller configuration and partial-arm cleanup, with no network access."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

import air
import run_trial


class EntryTests(unittest.TestCase):
    def test_natural_config_freezes_policy_and_uses_new_addresses(self):
        c=air.experiment_config('client','0'*32,'natural',60,'5g')
        self.assertEqual(c['channels'][1]['remote'][0],'192.168.2.201')
        self.assertEqual(c['health_policy']['heartbeat_period_ms'],20)
        self.assertEqual(c['timeout_ms'],450);self.assertEqual(c['cases'],[])
        self.assertEqual(len(c['channels']),4)
        self.assertEqual(c['policy_version'],'tc04-rolling-v1')

    def test_software_is_two_direction_and_supports_10ms_profile(self):
        c=air.experiment_config('client','0'*32,'software',60,'5g',
                                Path(__file__).parent/'profiles/rolling_10ms.json',software_seconds=1200)
        self.assertEqual(c['cases'],[0,1]);self.assertEqual(len(c['channels']),3)
        self.assertEqual(c['health_policy']['heartbeat_period_ms'],10)
        self.assertEqual(c['max_duration_s'],1200)

    def test_no_cancel_when_prepare_fails_before_any_arm(self):
        with patch.object(air,'controller',side_effect=ValueError('prepare failed')) as call:
            with self.assertRaises(ValueError):run_trial.run('never_created_offline_test')
            self.assertEqual([c.args[0] for c in call.call_args_list],['prepare'])

    def test_partial_arm_is_cancelled_and_never_started_or_collected(self):
        def fake(action,*args,**kwargs):
            if action=='arm':raise ValueError('partial arm')
        with patch.object(air,'controller',side_effect=fake) as call, patch.object(run_trial.flight_tools,'collect') as collect:
            with self.assertRaises(ValueError):run_trial.run('never_created_offline_test')
            self.assertEqual([c.args[0] for c in call.call_args_list],['prepare','arm','cancel'])
            collect.assert_not_called()

    def simulate_completed_run(self,root,mode,passed=True):
        root=Path(root);run_id='offline_workflow';output=root/'experiments/new_runs/rk3588'/run_id
        calls=[]
        def collect(*_):
            calls.append('collect_'+mode)
            (output/'dataset/analysis').mkdir(parents=True)
            summary={'communication_status':'PASS' if passed else 'INCOMPLETE_OR_FAILED'} if mode=='software' else {'observation_started':passed}
            (output/'dataset/analysis/summary.json').write_text(json.dumps(summary),encoding='utf-8')
            (output/'collection_completed.json').write_text(json.dumps({'dataset':'dataset'}),encoding='utf-8')
        def controller(action,*_,**options):
            calls.append(action)
            if action=='prepare':
                self.assertEqual(options['software_seconds'],1200)
                output.mkdir(parents=True)
                (output/'client_config.json').write_text(json.dumps({'max_duration_s':1}),encoding='utf-8')
            if action=='collect':collect()
        with patch.object(air,'ROOT',root),patch.object(air,'controller',side_effect=controller),\
             patch.object(run_trial,'current_states',return_value={'client':'COMPLETED','peer':'COMPLETED'}),\
             patch.object(run_trial.flight_tools,'collect',side_effect=collect) as compressed:
            if passed:run_trial.run(run_id,mode,software_seconds=1200)
            else:
                with self.assertRaisesRegex(RuntimeError,'Trial failed'):run_trial.run(run_id,mode,software_seconds=1200)
            self.assertNotIn('cancel',calls)
            if mode=='software':compressed.assert_not_called()
            else:compressed.assert_called_once_with(run_id)
        return calls

    def test_software_automatic_run_uses_controlled_collector(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(self.simulate_completed_run(temp,'software'),
                             ['prepare','arm','start','status','collect','collect_software'])

    def test_natural_automatic_run_uses_compressed_collector(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(self.simulate_completed_run(temp,'natural'),
                             ['prepare','arm','start','status','collect_natural'])

    def test_failed_analysis_is_not_reported_as_a_successful_trial(self):
        with tempfile.TemporaryDirectory() as temp:
            self.simulate_completed_run(temp,'software',False)


if __name__=='__main__':unittest.main()
