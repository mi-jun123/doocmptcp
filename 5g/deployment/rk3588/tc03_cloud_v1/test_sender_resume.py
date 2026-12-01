"""Local tests for replaying completed ABC stages across sender processes."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from common import read_json, write_json
import tc03


class SenderResumeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = read_json(Path(__file__).parent/'profiles/05_flight.json')
        self.config.update(run_id='resume_test',pair_id='resume_test_g01')
        self.config_path = self.root/'config.json'
        write_json(self.config_path,self.config)
        self.modes = []
        self.incomplete_modes = set()

    def run_case(self, config, mode, folder, stop, previous_endpoints, *, set_default_cc):
        self.assertFalse(set_default_cc)
        self.modes.append(mode)
        folder.mkdir()
        base = dict(run_id=config['run_id'],pair_id=config['pair_id'],mode=mode,session_id='session_'+mode,
                    status='COMPLETE',error=None)
        sender = dict(base,path_and_counter_evidence={'path_evidence':{'verified':True}})
        receiver = dict(base,complete_window=mode not in self.incomplete_modes,
                        window={'window_s':60,'n':10,'first_frame_ns':10_000,'path_ready_ns':12_000,
                                'window_start_ns':10_000_012_000,'window_end_ns':70_000_012_000,
                                'unique_bytes':{'A':150_000_000,'B':81_000_000,'C':225_000_000}[mode]})
        if mode != 'A':
            self.assertEqual(config['_cloud_plan']['baseline_A']['session_id'],'session_A')
            receiver['cloud_shaping'] = dict(verified=True,cleanup_verified=True,B_shaper_released_before_C=True,
                                             plan=config['_cloud_plan'])
        if mode == 'C':
            receiver['cloud_shaping'].update(applied=False,radio_unlimited=True,radio_bypass_verified=True,
                fiveg_bypass_verified=True,unlimited_paths=['5g','radio'],path_limits={'5g':None,'radio':None})
        write_json(folder/'sender_result.json',sender)
        write_json(folder/'receiver_result.json',receiver)
        return sender

    def invoke(self, stage, attempt, previous, exit_code=0):
        argv = ['tc03.py','pair','--stage',stage,'--config',str(self.config_path),'--output',str(attempt)]
        for folder in previous:
            argv.extend(['--resume-from',str(folder)])
        with patch('sys.argv',argv), patch('tc03.signal.signal'), patch('sender.run_case',side_effect=self.run_case), \
                patch('report.analyze',return_value={'status':'fixture'}):
            with self.assertRaises(SystemExit) as result:
                tc03.main()
        self.assertEqual(result.exception.code,exit_code)
        return read_json(attempt/'pair_result.json')

    def test_modes_can_start_in_new_processes_with_same_verified_baseline(self):
        a,b,c = (self.root/mode/'sender206' for mode in 'ABC')
        for stage, folder, history in [('A',a,[]),('B',b,[a]),('C',c,[a,b])]:
            result = self.invoke(stage,folder,history)
            self.assertEqual(result['stage'],stage)
            self.assertEqual([item['mode'] for item in result['results']],[stage])
        self.assertEqual(self.modes,['A','B','C'])
        self.assertEqual(read_json(a/'auto_plan.json'),read_json(c/'auto_plan.json'))
        shaping = read_json(c/'auto_result.json')
        self.assertTrue(shaping['classification_verified'])
        self.assertTrue(shaping['cleanup_verified'])
        self.assertAlmostEqual(shaping['radio_target_condition']['actual_mbps'],10.8)

    def test_incomplete_b_is_preserved_and_not_usable_for_c(self):
        a,b,b_retry,c = (self.root/name/'sender206' for name in ('A','B','B_retry','C'))
        self.invoke('A',a,[])
        self.incomplete_modes.add('B')
        result = self.invoke('B',b,[a],exit_code=2)
        self.assertEqual(result['pause_reason']['reason'],'STAGE_WINDOW_INCOMPLETE')
        original = (b/'B/receiver_result.json').read_bytes()
        rejected = self.invoke('C',c,[a,b],exit_code=2)
        self.assertEqual(rejected['pause_reason']['reason'],'STAGE_COMPLETION_NOT_CONFIRMED')
        self.assertEqual(self.modes,['A','B'])
        self.incomplete_modes.clear()
        self.invoke('B',b_retry,[a])
        self.assertEqual((b/'B/receiver_result.json').read_bytes(),original)

    def test_out_of_order_history_cannot_start_a_new_mode(self):
        result = self.invoke('B',self.root/'B'/'sender206',[],exit_code=2)
        self.assertEqual(result['pause_reason']['reason'],'STAGE_HISTORY_REQUIRED')
        self.assertEqual(self.modes,[])


if __name__=='__main__':
    unittest.main()
