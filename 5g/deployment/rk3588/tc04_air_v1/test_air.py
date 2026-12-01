"""Local synthetic lifecycle tests; no SSH or business fault execution."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock,patch

from board_agent import wait_for_start,verify_files
from access import JumpBoards

BASE=Path(__file__).resolve().parent


class AirTests(unittest.TestCase):
    def setUp(self):
        self.work=BASE/'_test_work';self.work.mkdir(exist_ok=True)
        self.tmp=tempfile.TemporaryDirectory(prefix='synthetic-',dir=self.work)
        self.root=Path(self.tmp.name).resolve()
        self.assertTrue(self.root.is_relative_to(self.work.resolve()))
        self.addCleanup(self.tmp.cleanup)

    def test_no_start_marker_expires_without_running(self):
        self.assertEqual(wait_for_start(self.root,time.monotonic()+.06,[False],lambda *_:None),'WAIT_EXPIRED')

    def test_cancel_before_start_wins_over_start(self):
        (self.root/'cancel_requested').mkdir();(self.root/'start_requested').mkdir()
        self.assertEqual(wait_for_start(self.root,time.monotonic()+1,[False],lambda *_:None),'CANCELLED_BEFORE_START')

    def test_start_accepted_only_for_directory_marker(self):
        (self.root/'start_requested').write_text('not a valid marker')
        self.assertEqual(wait_for_start(self.root,time.monotonic()+.06,[False],lambda *_:None),'WAIT_EXPIRED')

    def test_stop_while_waiting_has_no_fault_action(self):
        self.assertEqual(wait_for_start(self.root,time.monotonic()+1,[True],lambda *_:None),'STOPPED_BEFORE_START')

    def test_payload_hash_and_path_boundaries(self):
        p=self.root/'payload.py';p.write_text('# synthetic fixture')
        good=hashlib.sha256(p.read_bytes()).hexdigest()
        verify_files(self.root,{'payload.py':good})
        p.write_text('changed')
        with self.assertRaises(ValueError):verify_files(self.root,{'payload.py':good})
        with self.assertRaises(ValueError):verify_files(self.root,{'../outside.py':good})

    def test_delayed_start_marker(self):
        t=threading.Thread(target=lambda:(time.sleep(.06),(self.root/'start_requested').mkdir()))
        t.start()
        try:self.assertEqual(wait_for_start(self.root,time.monotonic()+1,[False],lambda *_:None),'STARTED')
        finally:t.join()

    def test_radio_connection_failure_falls_back_through_same_206(self):
        ground=Mock();ch1,ch2=Mock(),Mock()
        ground.get_transport.return_value.open_channel.side_effect=[ch1,ch2]
        first,second=Mock(),Mock();first.connect.side_effect=OSError('synthetic radio failure')
        with patch('access.Boards.connect',return_value=ground) as direct,patch('access.paramiko.SSHClient',side_effect=[first,second]):
            boards=JumpBoards('synthetic_test_credential',entry='206')
            try:
                direct.assert_called_once_with('192.168.50.206','synthetic_test_credential')
                self.assertEqual(boards.air_path,'5g')
                self.assertEqual(second.connect.call_args.args[0],'10.0.0.5')
                self.assertIs(second.connect.call_args.kwargs['sock'],ch2)
                ch1.close.assert_called_once()
            finally:boards.close()

    def test_air_unreachable_keeps_ground_status_connection(self):
        ground=Mock();failed=Mock();failed.connect.side_effect=OSError('synthetic air failure')
        with patch('access.Boards.connect',return_value=ground),patch('access.paramiko.SSHClient',return_value=failed):
            boards=JumpBoards('synthetic_test_credential',only='radio',entry='206')
            try:
                self.assertIs(boards.clients['client'],ground)
                self.assertNotIn('peer',boards.clients)
                with self.assertRaises(RuntimeError):boards.require_air()
            finally:boards.close()

    def test_201_entry_preserves_sender_receiver_roles(self):
        ground=Mock();jump=Mock();channel=Mock()
        ground.get_transport.return_value.open_channel.return_value=channel
        with patch('access.Boards.connect',return_value=ground) as direct,patch('access.paramiko.SSHClient',return_value=jump):
            boards=JumpBoards('synthetic_test_credential',entry='201')
            try:
                direct.assert_called_once_with('192.168.50.201','synthetic_test_credential')
                self.assertIs(boards.clients['peer'],ground);self.assertIs(boards.clients['client'],jump)
                self.assertEqual(jump.connect.call_args.args[0],'192.168.2.206')
                self.assertIs(jump.connect.call_args.kwargs['sock'],channel)
                self.assertEqual(boards.access_attempts[0]['status'],'CONNECTED_VIA_201')
                boards.require_air()
            finally:boards.close()

    def test_one_shot_agent_with_stub_workers(self):
        release=self.root/'release';release.mkdir()
        folder=self.root/'run';folder.mkdir()
        # Harmless stubs exercise process lifecycle only, not data traffic/physical flight.
        (release/'endpoint.py').write_text('import time\ntime.sleep(.7)\n')
        (release/'capture.py').write_text('import sys,time\nprint(sys.argv[-1])\ntime.sleep(.7)\n')
        cfg=folder/'config.json';cfg.write_text('{"max_duration_s": 1200}')
        (folder/'config.sha256').write_text(hashlib.sha256(cfg.read_bytes()).hexdigest())
        (folder/'payload_sha.json').write_text(json.dumps({p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in release.iterdir()}))
        # Run through the public run function; test fixture supplies harmless worker scripts.
        source="import sys;sys.path.insert(0,"+repr(str(BASE))+");from board_agent import run;raise SystemExit(run("+repr(str(release))+","+repr(str(folder))+",3))"
        proc=subprocess.Popen([sys.executable,'-B','-c',source],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        try:
            deadline=time.monotonic()+2
            while time.monotonic()<deadline:
                if (folder/'agent_events.jsonl').exists() and 'ARMED' in (folder/'agent_events.jsonl').read_text():break
                time.sleep(.03)
            self.assertNotIn('RUNNING',(folder/'agent_events.jsonl').read_text())
            (folder/'start_requested').mkdir()
            out,err=proc.communicate(timeout=5)
            self.assertEqual(proc.returncode,0,(out,err))
            self.assertEqual((folder/'capture_stdout.txt').read_text().strip(),'1205')
            rows=[json.loads(s) for s in (folder/'agent_events.jsonl').read_text().splitlines()]
            self.assertEqual(rows[-1]['state'],'COMPLETED')
            self.assertEqual(sum(r['state']=='RUNNING' for r in rows),1)
            again=subprocess.run([sys.executable,'-B','-c',source],capture_output=True,timeout=3)
            self.assertNotEqual(again.returncode,0)
            self.assertEqual(rows,[json.loads(s) for s in (folder/'agent_events.jsonl').read_text().splitlines()])
        finally:
            if proc.poll() is None:proc.terminate();proc.wait(timeout=3)


if __name__=='__main__':unittest.main()
