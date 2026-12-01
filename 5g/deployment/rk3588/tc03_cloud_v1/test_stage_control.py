import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from auto_plan import AutoPaused
from common import write_json
from stage_control import StageControl, issue_start, stage_state


class StageControlTests(unittest.TestCase):
    def test_a_launches_and_b_c_each_need_a_start(self):
        with tempfile.TemporaryDirectory() as folder:
            stop = Mock()
            stop.is_set.return_value = False
            control = StageControl(folder, stop)
            self.assertEqual(stage_state(folder, 'B')['state'], 'NOT_READY')
            with self.assertRaisesRegex(AutoPaused, 'STAGE_START_NOT_READY'):
                issue_start(folder, 'B')
            control('A')
            self.assertEqual(stage_state(folder, 'A')['state'], 'ACCEPTED')
            stop.wait.assert_not_called()

            for mode in ('B', 'C'):
                def start_pending(_):
                    self.assertEqual(stage_state(folder, mode)['state'], 'READY')
                    self.assertEqual(issue_start(folder, mode)['state'], 'QUEUED')
                    self.assertEqual(issue_start(folder, mode)['state'], 'QUEUED')

                stop.wait.side_effect = start_pending
                control(mode)
                self.assertEqual(issue_start(folder, mode)['state'], 'ACCEPTED')
                if os.name == 'posix':
                    marker = Path(folder) / 'stages' / f'{mode}.start.json'
                    self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o644)

    def test_expired_window_has_no_accepted_marker(self):
        with tempfile.TemporaryDirectory() as folder:
            stop = Mock()
            stop.is_set.return_value = False
            with patch('stage_control.time.monotonic_ns', side_effect=[0, 0, 2_000_000_000, 2_000_000_000]):
                control = StageControl(folder, stop, wait_seconds=1)
                with self.assertRaisesRegex(AutoPaused, 'STAGE_START_TIMEOUT'):
                    control('B')
                self.assertEqual(stage_state(folder, 'B')['state'], 'EXPIRED')
            self.assertFalse((Path(folder) / 'stages/B.accepted.json').exists())

    def test_wrong_mode_start_marker_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            stop = Mock()
            stop.is_set.return_value = False
            control = StageControl(folder, stop)
            stop.wait.side_effect = lambda _: write_json(Path(folder) / 'stages/B.start.json', {'mode': 'C'})
            with self.assertRaisesRegex(AutoPaused, 'STAGE_START_MARKER_INVALID'):
                control('B')

    def test_cancellation_stops_a_waiting_stage(self):
        with tempfile.TemporaryDirectory() as folder:
            stop = Mock()
            stop.is_set.return_value = False
            stop.wait.side_effect = lambda _: setattr(stop.is_set, 'return_value', True)
            control = StageControl(folder, stop)
            with self.assertRaisesRegex(AutoPaused, 'CLOUD_WORKFLOW_CANCELLED'):
                control('C')
            self.assertFalse((Path(folder) / 'stages/C.accepted.json').exists())
