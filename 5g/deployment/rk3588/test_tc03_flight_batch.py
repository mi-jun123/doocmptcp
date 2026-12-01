"""Local fixtures for the new TC03 controller. Network and board actions are mocked."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import tc03_flight_batch as batch
from tc03_flight_batch import flight
from common import Window, digest, read_json, write_json
from report import replay_frames
from sender_devices import sender_folder


class BatchFlightTests(unittest.TestCase):
    def setUp(self):
        self.runs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.group = self.runs/'batch_test'
        self.enterContext(patch.object(flight,'RUNS',self.runs))
        batch.create_group(self.group,flight.DEFAULT_CONFIG)
        self.config = read_json(self.group/'config.json')
        self.manifest = read_json(self.group/'manifest.json')
        self.calls = []
        self.receipts = {}
        self.partial_attempt = None
        self.failed_download = None
        self.corrupt_download = None
        self.actual_uplink = None
        self.cloud_interrupted = False
        self.enterContext(patch.object(flight,'invoke',side_effect=self.invoke))
        self.enterContext(patch.object(batch.cloud_bundle,'fetch',side_effect=self.fetch_cloud))
        self.enterContext(patch.object(batch,'get_small_sender',side_effect=self.small_sender))
        self.enterContext(patch.object(batch,'get_small_board',side_effect=self.small_gateway))
        self.enterContext(patch.object(batch,'get_cloud_receipt',side_effect=self.cloud_receipt))

    def invoke(self, action, attempt, *options):
        self.calls.append((action,attempt.name,options))
        run = flight.physical_run(attempt)
        if action == 'deploy':
            run.mkdir(parents=True)
            write_json(run/'config.json',self.config)
            write_json(run/'prepared.json', {'layout':batch.manage.remote_layout(attempt.name,batch.sender_id(self.config)),
                       'manifest':self.manifest,'flight':{'stage':'A','group':self.group.name,'previous':[]}})
            return 0
        mode = read_json(attempt/'attempt.json')['mode']
        if action == 'start':
            self.assertEqual(digest(run/'config.json'),self.manifest['config.json'])
            self.receipts[attempt.name] = self.make_result(attempt,mode)
            return 0
        output = run/f'{action}_{len(self.calls):05d}'
        output.mkdir()
        states = {role:{'alive':False} for role in ('client','peer','cloud')}
        if action == 'status':
            write_json(output/'status.json',states)
        elif action in ('stop','path-release'):
            write_json(output/'recovery.json',{'states':states,'complete':True,
                                              'results':{'cloud':{'state':'RESTORED'}}})
        elif action == 'collect':
            boards_only = '--boards-only' in options
            receipt = 'boards_collection.json' if boards_only else 'collection.json'
            if attempt.name == self.failed_download:
                write_json(output/receipt,{'partial':True})
                return 2
            self.full_download(output,attempt,mode,boards_only=boards_only)
            write_json(output/receipt,{'partial':False,'live_states':{k:v for k,v in states.items()
                                                                     if not boards_only or k!='cloud'}})
            write_json(output/'recovery.json',{'complete':True})
        return 0

    def make_result(self, attempt, mode):
        window = Window(10,60,10,defer_start=True)
        window.first = 1
        window.qualify_at(2)
        session = 's_'+attempt.name
        count = {'A':2,'B':1,'C':3}[mode]
        lines = []
        for seq in range(count):
            frame = dict(sequence=seq,offset=seq*16384,payload_bytes=16384,sender_ns=seq+1)
            t = window.start+seq
            phase = window.accept(frame,t)
            lines.append(json.dumps(dict(frame,kind='FRAME',phase=phase,session_id=session,delivery_ns=t)))
        base = dict(run_id=self.group.name,pair_id=self.config['pair_id'],mode=mode,session_id=session,
                    status='COMPLETE',error=None,profile='split')
        sender = dict(base,warnings=[],path_and_counter_evidence={
            'path_evidence':{'verified':True},'marker_observed_interfaces':[
                {'interface':iface,'delta_tx_bytes':10,'delta_tx_packets':1} for iface in ('eth1','wwan0')]})
        receiver = dict(base,configuration=self.config,window=window.result(),complete_window=True,
                        path_readiness={'ready':True})
        if mode!='A':
            accepted_a = read_json(self.group/'completed_A.json')
            receiver['cloud_shaping'] = {'verified':True,'cleanup_verified':True,'B_shaper_released_before_C':True,
                  'applied':False,'radio_unlimited':True,'radio_bypass_verified':True,'fiveg_bypass_verified':True,
                  'unlimited_paths':['5g','radio'],'path_limits':{'5g':None,'radio':None},
                  'plan':{'c_5g_unlimited':True,'c_radio_unlimited':True,'baseline_A':{key:accepted_a[key]
                          for key in ('session_id','unique_bytes','window_s')}}}
        return ({'config.json':self.config,'pair_result.json':{'stage':mode,'results':[sender]},
                 mode+'/sender_result.json':sender,mode+'/receiver_result.json':receiver},
                receiver,'\n'.join(lines)+'\n')

    def small_sender(self, layout, mode):
        attempt = Path(layout['run']).name
        self.calls.append(('small_sender',attempt,()))
        if attempt==self.partial_attempt:
            return {'pair_result.json':None}
        return self.receipts[attempt][0]

    def cloud_receipt(self, layout, session):
        attempt = Path(layout['run']).name
        self.calls.append(('cloud_replay',attempt,()))
        _, result, lines = self.receipts[attempt]
        frames = self.runs/'cloud_fixture.jsonl'
        frames.write_text(lines,encoding='utf-8')
        return {'result':result,'frames_sha256':digest(frames),'replay':replay_frames(result,frames)}

    def small_gateway(self, layout, role, folder, names):
        self.assertEqual((role,folder,names),('peer','gateway201',('gateway.json','result.json')))
        attempt = Path(layout['run']).name
        _, receiver, _ = self.receipts[attempt]
        return self.gateway_files(receiver)

    def gateway_files(self, receiver):
        expected = self.config.get('gateway_uplink','wwan0')
        actual = self.actual_uplink or expected
        return {'gateway.json':{'run_id':self.group.name,'expected_uplink':expected,'actual_uplink':actual,
                                'sender_device':batch.sender_id(self.config)},
                'result.json':{'run_id':self.group.name,'actual_uplink':actual,
                    'sender_device':batch.sender_id(self.config),
                    'window_routes':{marker:{'actual_uplink':actual} for marker in ('WINDOW_START','WINDOW_END')},
                    'forwarding_proof':{'capture_drops':0,'signature_cache_overflow':0,'sessions':{
                        receiver['session_id']:{'mode':receiver['mode'],'matched_tcp_payload_bytes':1}}}}}

    def write_receiver(self, output, attempt):
        _, result, lines = self.receipts[attempt]
        cloud = output/'receiver_cloud'/result['session_id']
        cloud.mkdir(parents=True)
        write_json(cloud/'result.json',result)
        (cloud/'frames.jsonl').write_text(lines+('\n' if attempt==self.corrupt_download else ''),encoding='utf-8')
        (cloud/'tcp_headers.pcap').write_bytes(b'capture fixture')

    def fetch_cloud(self, group, plan, *, report_only=False):
        self.calls.append(('cloud_bundle',group.name,tuple(plan)))
        if self.cloud_interrupted:
            raise RuntimeError('Interrupted cloud fixture')
        folder = group/('light_fixture' if report_only else 'cloud_fixture')
        for name in plan:
            if name in self.receipts:
                destination = folder/batch.cloud_bundle.attempt_folder(name)
                if not destination.is_dir():
                    self.write_receiver(destination,name)
                    if report_only:
                        (destination/'receiver_cloud'/plan[name]/'tcp_headers.pcap').unlink()
        return folder,{'sha256':'fixture','missing':{name:[] for name in plan}}

    def full_download(self, output, attempt, mode, *, boards_only=False):
        if attempt.name==self.partial_attempt:
            write_json(output/'fixture_partially_measured.json',{'retained':True})
            return
        sender, result, _ = self.receipts[attempt.name]
        for name,value in sender.items():
            file = output/sender_folder(self.config)/name
            file.parent.mkdir(parents=True,exist_ok=True)
            write_json(file,value)
        if not boards_only:
            self.write_receiver(output,attempt.name)
        if mode in ('B','C'):
            gateway = output/'gateway201'
            gateway.mkdir()
            for name,value in self.gateway_files(result).items():
                write_json(gateway/name,value)
        if mode=='C':
            write_json(output/sender_folder(self.config)/'auto_result.json',{'status':'COMPLETE','classification_verified':True,
                     'cleanup_verified':True,'radio_target_condition':{'within_frozen_target_band':True}})

    def modes(self):
        attempts = []
        for mode in 'ABC':
            attempt = batch.launch(self.group,mode)
            batch.settle(self.group,attempt)
            attempts.append(attempt)
        return attempts

    def test_single_upload_stage_receipts_and_final_replay(self):
        self.assertFalse((self.group/'flight_group.json').exists())
        a,b,c = self.modes()
        self.assertEqual([call[1] for call in self.calls if call[0]=='deploy'],[a.name])
        before_archive = [call[0] for call in self.calls]
        self.assertNotIn('collect',before_archive)
        self.assertEqual(before_archive.count('cloud_replay'),3)
        layouts = [read_json(flight.physical_run(attempt)/'prepared.json') for attempt in (a,b,c)]
        for role in ('client','peer','cloud'):
            self.assertEqual(len({item['layout'][role]['release'] for item in layouts}),1)
            self.assertEqual(len({item['layout'][role]['run'] for item in layouts}),3)
        self.assertEqual(layouts[-1]['flight']['previous'],[a.name,b.name])
        batch.archive_round(self.group)
        self.assertEqual([call[1] for call in self.calls if call[0]=='collect'],[a.name,b.name,c.name])
        self.assertTrue(all(call[2]==('--boards-only',) for call in self.calls if call[0]=='collect'))
        self.assertEqual([call[2] for call in self.calls if call[0]=='cloud_bundle'],[(a.name,b.name,c.name)])
        report = read_json(self.group/'latest_report.json')
        summary = read_json(self.group/report['report']/'summary.json')
        self.assertEqual(summary['status'],'SPLIT_B_CAPPED_C_UNSHAPED_GROUP_PASS')
        self.assertEqual(summary['gateway_uplink']['expected'],'wwan0')
        for mode, attempt in zip('ABC',(a,b,c)):
            self.assertFalse((self.runs/attempt.name).exists())
            index = read_json(attempt/'archive.json')
            self.assertEqual((self.runs/index['collection']).parents[1],self.group/mode)
            self.assertEqual(Path(summary['mode_sources'][mode]['cloud']).parents[2],self.group/mode)

    def test_paused_attempt_does_not_unlock_b_and_is_archived_at_end(self):
        attempt = batch.launch(self.group,'A')
        self.partial_attempt = attempt.name
        batch.settle(self.group,attempt,pause=True)
        batch.archive_round(self.group)
        self.assertFalse((self.group/'completed_A.json').exists())
        self.assertFalse([call for call in self.calls if call[0]=='collect'])
        with self.assertRaisesRegex(ValueError,'next stage .* is A'):
            batch.launch(self.group,'B')
        self.modes()
        batch.archive_round(self.group)
        index = read_json(attempt/'archive.json')
        self.assertTrue((self.runs/index['collection']/'fixture_partially_measured.json').is_file())
        self.assertEqual(sum(a=='deploy' for a,_,_ in self.calls),1)

    def test_213_pause_resume_and_collect_keep_the_frozen_sender(self):
        self.group = self.runs/'batch_213'
        batch.create_group(self.group,flight.DEFAULT_CONFIG,sender_device='213')
        self.config = read_json(self.group/'config.json')
        self.manifest = read_json(self.group/'manifest.json')
        paused = batch.launch(self.group,'A')
        self.partial_attempt = paused.name
        batch.settle(self.group,paused,pause=True)
        with patch.object(sys,'argv',['flight','resume','--run-id',self.group.name,'--sender-device','206']):
            with self.assertRaises(SystemExit) as rejected:
                batch.main()
            self.assertEqual(rejected.exception.code,2)
        attempts = self.modes()
        self.assertEqual(sum(action=='deploy' for action,*_ in self.calls),1)
        for attempt in attempts:
            prepared = read_json(flight.physical_run(attempt)/'prepared.json')
            self.assertEqual(prepared['layout']['client']['sender_device'],'213')
        batch.archive_round(self.group)
        latest = read_json(self.group/'latest_report.json')
        summary = read_json(self.group/latest['report']/'summary.json')
        self.assertEqual(summary['status'],'SPLIT_B_CAPPED_C_UNSHAPED_GROUP_PASS')
        for mode, attempt in zip('ABC',attempts):
            self.assertEqual(read_json(self.group/f'completed_{mode}.json')['sender_device'],'213')
            index = read_json(attempt/'archive.json')
            self.assertTrue((self.runs/index['collection']/'sender213').is_dir())
            self.assertFalse((self.runs/index['collection']/'sender206').exists())

    def test_final_retry_reuses_completed_downloads_and_rejects_changed_frames(self):
        flight.publish(self.group/batch.MARKER,{'run_id':self.group.name,'version':3})
        a,b,c = self.modes()
        self.failed_download = c.name
        self.corrupt_download = b.name
        with self.assertRaisesRegex(RuntimeError,'archive is incomplete'):
            batch.archive_round(self.group)
        self.assertTrue((a/'archive.json').exists())
        self.assertFalse((b/'archive.json').exists())
        self.assertFalse((self.group/'latest_report.json').exists())
        self.failed_download = self.corrupt_download = None
        batch.archive_round(self.group)
        self.assertEqual([call[1] for call in self.calls if call[0]=='collect'],
                         [a.name,b.name,c.name,b.name,c.name])
        self.assertTrue((self.group/'latest_report.json').exists())
        self.assertFalse([call for call in self.calls if call[0]=='cloud_bundle'])

    def test_combined_download_retry_reuses_board_collection(self):
        attempts = self.modes()
        self.cloud_interrupted = True
        with self.assertRaisesRegex(RuntimeError,'archive is incomplete'):
            batch.archive_round(self.group)
        self.assertTrue(all((attempt/'boards_archive.json').is_file() for attempt in attempts))
        self.assertFalse((self.group/'latest_report.json').is_file())
        self.cloud_interrupted = False
        batch.archive_round(self.group)
        self.assertEqual(sum(action=='collect' for action,_,_ in self.calls),3)
        for attempt in attempts:
            index = read_json(attempt/'archive.json')
            folder = self.runs/index['collection']
            self.assertEqual(len(list((folder/'receiver_cloud').rglob('tcp_headers.pcap'))),1)
            self.assertIn('cloud_archive',read_json(folder/'collection.json'))
            self.assertTrue((folder/'evidence_manifest.json').is_file())
            self.assertTrue((folder/'analysis/summary.json').is_file())

    def test_report_first_then_full_archive_without_redownloading_boards(self):
        paused = batch.launch(self.group,'A')
        self.partial_attempt = paused.name
        batch.settle(self.group,paused,pause=True)
        attempts = self.modes()
        batch.archive_round(self.group,report_only=True)
        latest = read_json(self.group/'latest_report.json')
        self.assertEqual(latest['archive_scope'],'report')
        self.assertFalse(batch.full_archive_complete(self.group))
        self.assertFalse(any((attempt/'archive.json').exists() for attempt in [paused,*attempts]))
        self.assertEqual([row[1] for row in self.calls if row[0]=='collect'],[a.name for a in attempts])
        self.assertFalse(list(self.group.glob('[ABC]/**/tcp_headers.pcap')))
        batch.archive_round(self.group)
        self.assertTrue(batch.full_archive_complete(self.group))
        self.assertEqual(read_json(self.group/'latest_report.json'),latest)
        self.assertTrue(all((attempt/'archive.json').is_file() for attempt in [paused,*attempts]))
        self.assertEqual(sum(row[0]=='collect' for row in self.calls),4)
        self.assertEqual(len(list(self.group.glob('[ABC]/**/tcp_headers.pcap'))),4)

    def test_deferred_c_returns_without_any_bulk_collection(self):
        for mode in 'ABC':
            attempt = batch.launch(self.group,mode,defer_report=True)
            self.assertTrue(batch.wait_for_stage(self.group,attempt,defer_report=True))
        self.assertEqual(set(flight.accepted_modes(self.group)),set('ABC'))
        self.assertIsNone(batch.launch(self.group,None,defer_report=True))
        self.assertFalse((self.group/'latest_report.json').exists())
        self.assertFalse(any(action in ('collect','cloud_bundle') for action,_,_ in self.calls))
        self.assertEqual([opts for action,_,opts in self.calls if action=='status'],[('--sender-only',)]*3)
        batch.archive_round(self.group)
        self.assertTrue((self.group/'latest_report.json').exists())

    def test_sender_polling_speeds_up_near_the_end_of_the_measurement(self):
        attempt = batch.launch(self.group,'A',defer_report=True)
        now = 0
        polls = []

        def sender_state(*_,**__):
            polls.append(now)
            return now<70

        def advance(seconds):
            nonlocal now
            now += seconds

        with (patch.object(batch.time,'monotonic',side_effect=lambda:now),
              patch.object(batch.time,'sleep',side_effect=advance),
              patch.object(flight,'sender_state',side_effect=sender_state)):
            self.assertTrue(batch.wait_for_stage(self.group,attempt,defer_report=True))
        self.assertEqual(polls,[0,8,16,24,32,40,48,56,62,64,66,68,70])

    def test_reuses_deployed_release_when_local_group_index_was_not_published(self):
        a = batch.launch(self.group,'A')
        (self.group/'deployment.json').unlink()
        batch.settle(self.group,a)
        batch.launch(self.group,'B')
        self.assertEqual(sum(action=='deploy' for action,_,_ in self.calls),1)

    def test_prepare_only_reuses_the_release_without_creating_a_measurement_attempt(self):
        batch.prepare_only(self.group)
        batch.prepare_only(self.group)
        self.assertEqual([action for action,_,_ in self.calls],['deploy'])
        self.assertEqual(list((self.group/'attempts').iterdir()),[])
        initial = read_json(self.group/'deployment.json')
        a = batch.launch(self.group,'A')
        self.assertEqual([action for action,_,_ in self.calls],['deploy','start'])
        prepared = read_json(flight.physical_run(a)/'prepared.json')
        self.assertEqual({role:paths['release'] for role,paths in prepared['layout'].items()},initial['release'])
        release = self.group/'deployment'/('release_'+initial['attempt'].rsplit('_',1)[1])
        self.assertTrue((release/'prepared.json').exists())

    def test_legacy_batch_resumes_and_archives_existing_flat_attempts(self):
        flight.publish(self.group/batch.MARKER, {'run_id':self.group.name,'version':2})
        del self.config['gateway_uplink']
        flight.publish(self.group/'config.json',self.config)
        self.manifest['config.json'] = digest(self.group/'config.json')
        flight.publish(self.group/'manifest.json',self.manifest)
        a,b,c = self.modes()
        self.assertEqual(flight.physical_run(a),self.runs/a.name)
        batch.archive_round(self.group)
        self.assertTrue((self.group/'latest_report.json').exists())
        for attempt in (a,b,c):
            self.assertTrue((self.runs/read_json(attempt/'archive.json')['collection']).is_dir())
        self.assertNotIn('gateway_uplink',read_json(self.group/'completed_B.json'))

    def test_cli_rejects_changing_uplink_on_an_existing_round(self):
        args = ['tc03_flight_batch.py','resume','--run-id',self.group.name,'--gateway-uplink','eth0']
        with patch.object(sys,'argv',args):
            with self.assertRaises(SystemExit) as refused:
                batch.main()
        self.assertEqual(refused.exception.code,2)
        self.assertEqual(read_json(self.group/'config.json')['gateway_uplink'],'wwan0')
        self.assertFalse(self.calls)

    def test_duplicate_collect_returns_without_another_transfer(self):
        output = io.StringIO()
        args = ['tc03_flight_batch.py','collect','--run-id',self.group.name]
        with (flight.writer_lock(self.group),patch.object(sys,'argv',args),
              redirect_stdout(output),patch.object(batch,'archive_round') as archive):
            batch.main()
        self.assertIn('本轮已有操作正在运行',output.getvalue())
        archive.assert_not_called()

    def test_windows_choice_is_frozen_across_pause_and_checked_against_archive(self):
        self.group = self.runs/'batch_windows'
        batch.create_group(self.group,flight.DEFAULT_CONFIG,'eth0')
        self.config = read_json(self.group/'config.json')
        self.manifest = read_json(self.group/'manifest.json')
        self.assertEqual((self.config['gateway_uplink'],self.config['warmup_s'],self.config['window_s']),('eth0',10,60))
        a = batch.launch(self.group,'A')
        batch.settle(self.group,a)
        wrong = batch.launch(self.group,'B')
        self.actual_uplink = 'wwan0'
        batch.settle(self.group,wrong,pause=True)
        self.assertEqual(read_json(wrong/'settled.json')['state'],'INCOMPLETE')
        self.assertFalse((self.group/'completed_B.json').exists())
        self.actual_uplink = 'eth0'
        b = batch.launch(self.group,'B')
        batch.settle(self.group,b)
        c = batch.launch(self.group,'C')
        batch.settle(self.group,c)
        for mode in 'BC':
            receipt = read_json(self.group/f'completed_{mode}.json')['gateway_uplink']
            self.assertEqual((receipt['expected'],receipt['actual'],receipt['verified']),('eth0','eth0',True))
        self.actual_uplink = 'wwan0'
        with self.assertRaisesRegex(RuntimeError,'archive is incomplete'):
            batch.archive_round(self.group)
        self.assertFalse((c/'archive.json').exists())
        self.actual_uplink = 'eth0'
        batch.archive_round(self.group)
        report = read_json(self.group/'latest_report.json')['report']
        summary = read_json(self.group/report/'summary.json')
        self.assertEqual(summary['gateway_uplink']['expected'],'eth0')
        self.assertEqual({entry['actual'] for entry in summary['gateway_uplink']['modes'].values()},{'eth0'})

    def test_manage_recovery_uses_nested_local_path_and_original_run_id(self):
        a = batch.launch(self.group,'A')
        args = SimpleNamespace(action='collect',run_id=a.name,batch_group=self.group.name)
        with patch.object(batch.manage,'ROOT',self.runs), patch.object(batch.manage,'recover_controller') as recover:
            # The controller's root includes the standard experiments subpath.
            runs = self.runs/'experiments/new_runs/rk3588'
            group = runs/self.group.name
            (group/'attempts'/a.name).mkdir(parents=True)
            write_json(group/batch.MARKER,read_json(self.group/batch.MARKER))
            for name in ('config.json','manifest.json'):
                (group/name).write_bytes((self.group/name).read_bytes())
            batch.manage.controller(args)
            recover.assert_called_once_with(args,a.name,group/'A'/a.name.rsplit('_',1)[1])

    def test_b_rejects_another_a_session_from_same_round(self):
        a = batch.launch(self.group,'A')
        batch.settle(self.group,a)
        b = batch.launch(self.group,'B')
        self.receipts[b.name][1]['cloud_shaping']['plan']['baseline_A']['session_id'] = 'wrong_session'
        batch.settle(self.group,b)
        self.assertFalse((self.group/'completed_B.json').exists())
        self.assertEqual(read_json(b/'settled.json')['state'],'INCOMPLETE')


class CloudBundleTests(unittest.TestCase):
    def test_one_immutable_archive_resumes_and_is_reused(self):
        bundle = batch.cloud_bundle
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        group = root/'local'
        group.mkdir()
        names = {f'round_{mode}_fixture':'session_'+mode for mode in 'ABC'}
        names['round_C_paused'] = None
        remote = root/'remote'
        sent_offsets = []
        for name,session in names.items():
            run = remote/name
            (run/'control').mkdir(parents=True)
            (run/'control/receiver.log').write_text(name,encoding='utf-8')
            if session:
                folder = run/'receiver_cloud'/session
                folder.mkdir(parents=True)
                write_json(folder/'result.json',{'session_id':session})
                (folder/'frames.jsonl').write_bytes(b'frame')
                (folder/'tcp_headers.pcap').write_bytes(b'pcap'+name.encode())

        def pack(request):
            output = io.StringIO()
            with patch('sys.stdin',io.StringIO(json.dumps(request))), redirect_stdout(output):
                exec(bundle.PACK,{})
            return json.loads(output.getvalue())

        def get(argv, commands, local, offset, size):
            self.assertIn('ProxyJump=none',argv)
            action,option,source,destination = shlex.split(commands)
            self.assertEqual((action,option),('get','-a'))
            self.assertEqual(destination,local.name)
            self.assertEqual(offset,local.stat().st_size if local.exists() else 0)
            sent_offsets.append(offset)
            data = Path(source).read_bytes()
            self.assertEqual(size,len(data))
            with local.open('ab') as out:
                out.write(data[offset:] if offset else data[:123])
            if not offset:
                raise RuntimeError('Cloud SFTP interrupted: fixture disconnect')

        with (patch.object(bundle.manage,'remote_layout',side_effect=lambda name:{'cloud':{'run':(remote/name).as_posix()}}),
              patch.object(bundle,'prepare_on_cloud',side_effect=pack) as prepare,
              patch.object(bundle,'download_sftp',side_effect=get)):
            with self.assertRaisesRegex(RuntimeError,'interrupted'):
                bundle.fetch(group,names)
            extracted,manifest = bundle.fetch(group,names)
            self.assertEqual(bundle.fetch(group,names),(extracted,manifest))
        self.assertEqual(sent_offsets,[0,123])
        self.assertEqual(prepare.call_count,2)
        self.assertEqual(len(list(remote.rglob(bundle.ARCHIVE))),1)
        self.assertEqual(manifest['transfer']['resumed_from_bytes'],123)
        self.assertEqual(manifest['sha256'],digest(group/'cloud_archive'/bundle.ARCHIVE))
        for name,session in names.items():
            dest = root/name
            dest.mkdir()
            bundle.attach(extracted,name,dest)
            bundle.attach(extracted,name,dest)
            self.assertEqual((dest/'cloud_control/receiver.log').read_text(encoding='utf-8'),name)
            if session:
                self.assertEqual((dest/'receiver_cloud'/session/'tcp_headers.pcap').read_bytes(),b'pcap'+name.encode())
            else:
                self.assertIn('receiver_cloud',manifest['missing'][name])

    def test_mismatched_partial_is_preserved_and_restarted_cleanly(self):
        bundle = batch.cloud_bundle
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            original = folder/'source'
            original.write_bytes(b'abcdef')
            metadata = {'bytes':6,'sha256':digest(original)}
            partial = folder/f"{metadata['sha256']}.part"
            partial.write_bytes(b'ABCDEF')
            with patch.object(bundle,'download_sftp') as run:
                with self.assertRaisesRegex(RuntimeError,'SHA-256 mismatch'):
                    bundle.transfer_archive('/fixture',folder,metadata)
                run.assert_not_called()
            self.assertFalse(partial.exists())
            self.assertEqual(len(list(folder.glob('*.bad_*'))),1)
            self.assertFalse((folder/bundle.ARCHIVE).exists())

    def test_sftp_keeps_a_slow_download_running_while_bytes_arrive(self):
        bundle = batch.cloud_bundle
        with tempfile.TemporaryDirectory() as td:
            partial = Path(td)/'archive.part'
            partial.write_bytes(b'a')
            process = MagicMock()
            process.__enter__.return_value = process
            process.poll.return_value = 0
            checks = 0

            def wait(timeout=None):
                nonlocal checks
                checks += 1
                if checks==1:
                    partial.write_bytes(b'ab')
                    raise subprocess.TimeoutExpired('sftp',timeout)
                return 0

            process.wait.side_effect = wait
            with (patch.object(bundle.subprocess,'Popen',return_value=process),
                  patch.object(bundle.time,'monotonic',side_effect=[0,700]),redirect_stdout(io.StringIO()) as output):
                bundle.download_sftp(['sftp'],'get -a',partial,1,2)
            self.assertIn('100.0%',output.getvalue())
            process.kill.assert_not_called()

    def test_sftp_stall_leaves_the_partial_file(self):
        bundle = batch.cloud_bundle
        with tempfile.TemporaryDirectory() as td:
            partial = Path(td)/'archive.part'
            partial.write_bytes(b'a')
            process = MagicMock()
            process.__enter__.return_value = process
            process.poll.return_value = None
            process.wait.side_effect = [subprocess.TimeoutExpired('sftp',15),1]
            with (patch.object(bundle.subprocess,'Popen',return_value=process),
                  patch.object(bundle.time,'monotonic',side_effect=[0,bundle.DOWNLOAD_STALL_S])):
                with self.assertRaisesRegex(RuntimeError,'no progress'):
                    bundle.download_sftp(['sftp'],'get -a',partial,1,2)
            self.assertEqual(partial.read_bytes(),b'a')
            process.kill.assert_called_once()

    def test_extract_rejects_unexpected_paths_and_links(self):
        bundle = batch.cloud_bundle
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            for name,kind in (('round_A_test/receiver_cloud/../escape',tarfile.REGTYPE),
                              ('round_A_test/receiver_cloud/link',tarfile.SYMTYPE)):
                archive = folder/'bad.tar.gz'
                with tarfile.open(archive,'w:gz') as data:
                    entry = tarfile.TarInfo(name)
                    entry.type = kind
                    data.addfile(entry)
                output = folder/'extracted'
                with self.assertRaisesRegex(ValueError,'Unsafe cloud bundle member'):
                    bundle.unpack(archive,output,{'round_A_test':None})
                self.assertFalse(output.exists())
