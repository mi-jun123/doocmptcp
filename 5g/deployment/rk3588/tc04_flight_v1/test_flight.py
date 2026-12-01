"""Offline checks of the flight extension and unchanged selection implementation."""
import ast
from pathlib import Path
import unittest

import air
from endpoint import initial_ready_path

BASE=Path(__file__).resolve().parent
OLD=BASE.parent/'tc04_v3'

class FlightTests(unittest.TestCase):
    def test_observation_is_bounded_and_fault_cases_are_empty(self):
        sender=air.experiment_config('client','0'*32,'natural',1200,'radio')
        receiver=air.experiment_config('peer','0'*32,'natural',1200,'radio')
        self.assertEqual(sender['max_duration_s'],1200)
        self.assertEqual(receiver['max_duration_s'],1205)
        for cfg in (sender,receiver):
            self.assertEqual(cfg['event_mode'],'natural')
            self.assertEqual(cfg['cases'],[])
            self.assertEqual(len(cfg['channels']),4)
            self.assertEqual(cfg['timeout_ms'],450)
            self.assertLessEqual(cfg['max_duration_s']+5,1210)

    def test_steady_observation_and_capture_functions_are_unchanged(self):
        for filename,function in (('endpoint.py','run'),('capture.py','capture')):
            def body(path):
                tree=ast.parse(path.read_text('utf-8'))
                node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==function)
                if function=='run':
                    for item in ast.walk(node):
                        if isinstance(item,ast.If) and ast.unparse(item.test)=="phase == 'warmup'":
                            item.body=[ast.Pass()]
                return ast.dump(node)
            self.assertEqual(body(OLD/filename),body(BASE/filename))

    def test_initial_source_is_selected_only_when_qualified(self):
        self.assertEqual(initial_ready_path(0,[True,True]),0)
        self.assertEqual(initial_ready_path(1,[True,True]),1)
        self.assertEqual(initial_ready_path(0,[False,True]),1)
        self.assertEqual(initial_ready_path(1,[True,False]),0)
        self.assertEqual(initial_ready_path(0,[False,False]),0)
        self.assertEqual(initial_ready_path(1,[False,False]),1)

    def test_health_wire_and_natural_analysis_are_unchanged(self):
        for name in ('health_v2.py','wire.py','natural.py','report.py'):
            self.assertEqual((OLD/name).read_text('utf-8'),(BASE/name).read_text('utf-8'))

    def test_flight_controller_refuses_software_mode_before_any_io(self):
        with self.assertRaisesRegex(ValueError,'natural observation'):
            air.controller('prepare','no_remote_test','5g',120,'software',600,'radio')

if __name__=='__main__':unittest.main()
