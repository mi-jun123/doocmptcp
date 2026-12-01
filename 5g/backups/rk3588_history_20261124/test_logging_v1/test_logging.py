"""Synthetic log-only checks. No network, device or flight experiment is started."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from logbook import Logbook,verify
from evaluate import assess,elapsed,evaluate,timing_verdict


def ts(ms,node='201',boot='boot201',uncertainty=0):
    return dict(node_id=node,clock_id='monotonic',boot_id=boot,t_ns=round(ms*1e6),uncertainty_ns=uncertainty)


def fixture(delay=500):
    meta=dict(run_id='SYNTHETIC_ONLY',threshold_ms=500,trajectory_id='synthetic_track',planned_waypoints=['WP1'],
              timing_rules=dict(approved=True,reviewer='synthetic_reviewer',signed_at='synthetic',tx_interval_tolerance_ms=1,max_stable_rx_gap_ms=15,altitude_tolerance_m=.5))
    evidence={}
    for i,(kind,node) in enumerate([('trigger_log',None),('packet_log',None),('path_log',None),('position_log',None),('configuration',None),('capture','206'),('capture','201')]):
        evidence[str(i)]=dict(record_id=str(i),kind=kind,node_id=node)
    event=dict(kind='switch_trial',event_id='E1',trajectory_id='synthetic_track',waypoint_id='WP1',planned_altitude_m=30,actual_altitude_m=30,
               altitude_reference='synthetic_AGL',tx_node_id='206',rx_node_id='201',source_path='5g',target_path='radio',source_path_was_active=True,
               event_class='CONTROLLED',event_category='synthetic_gate',t0_basis='controlled_effective',t0=ts(1000),
               probe_seq_min=100,probe_seq_max=104,session_id='synthetic_session',flow_id='206_to_201',closed=True,evidence_ids=list(evidence),
               review=dict(approved=True,reviewer='synthetic_reviewer',position_checked=True,t0_effective_checked=True,session_checked=True,captures_checked=True,evidence_consistent=True))
    packets=[]
    for i in range(5):
        for observation,node,path,time in [('tx','206','radio',ts(1000+delay-25+i*10,'206','boot206')),('rx','201','radio',ts(1000+delay+i*10))]:
            packets.append(dict(record_id=observation+str(i),node_id=node,observation=observation,session_id=event['session_id'],flow_id=event['flow_id'],
                                traffic_role='probe',valid=True,seq=100+i,path=path,timestamp=time))
    paths=[dict(record_id='PATH1',event_id='E1',old_path='5g',new_path='radio',autonomous=True,mode='application_socket')]
    resets=[dict(record_id='RESET1',event_id='E1',kind='reset_complete',restored_path='5g',ready=True,timestamp=ts(2000))]
    return event,packets,paths,[],evidence,meta,resets


class TimingTests(unittest.TestCase):
    def test_500_is_inclusive_and_fifth_packet_is_not_t1(self):
        result=assess(*fixture())
        self.assertEqual(result['observed_delay_ms'],500)
        self.assertEqual(result['t1_seq'],100)
        self.assertEqual(result['stable5_confirmation_time']['t_ns'],1540_000_000)
        self.assertEqual(result['case_verdict'],'PASS')

    def test_over_limit_and_uncertainty_boundary(self):
        self.assertEqual(timing_verdict(500.001,0),'FAIL_OVER_500MS')
        self.assertEqual(timing_verdict(500,1),'UNCERTAIN_AT_500MS')
        self.assertEqual(timing_verdict(499,1),'PASS')
        self.assertEqual(timing_verdict(10,None),'ERROR_BOUND_MISSING')

    def test_independent_clocks_not_subtracted_without_signed_sync(self):
        f=list(fixture());f[0]['t0']=ts(1000,'206','boot206')
        result=assess(*f)
        self.assertIsNone(result['observed_delay_ms'])
        self.assertEqual(result['timing_status'],'CLOCK_UNVERIFIED')
        self.assertEqual(result['case_verdict'],'NOT_EVALUABLE')

    def test_signed_offsets_boot_and_validity(self):
        a,b=ts(1000,'206','boot206'),ts(8000)
        rows=[dict(node_id=t['node_id'],clock_id='monotonic',boot_id=t['boot_id'],approved=True,reviewer='synthetic',evidence_id='sync',
                   reference_clock_id='REF',valid_from_ns=0,valid_to_ns=10_000_000_000,offset_ns=offset,max_error_ns=1000)
              for t,offset in ((a,0),(b,-6500_000_000))]
        delay,error,status=elapsed(a,b,rows)
        self.assertEqual(delay,500);self.assertEqual(error,.002);self.assertEqual(status,'SIGNED_COMMON_REFERENCE')
        b['boot_id']='rebooted'
        self.assertIsNone(elapsed(a,b,rows)[0])

    def test_first_unstable_packet_is_not_replaced_by_later_good_run(self):
        f=list(fixture());first_rx=next(p for p in f[1] if p['observation']=='rx')
        first_rx['timestamp']=ts(1450)
        result=assess(*f)
        self.assertEqual(result['t1_seq'],100)
        self.assertEqual(result['observed_delay_ms'],450)
        self.assertEqual(result['recovery_status'],'UNSTABLE_OR_UNVERIFIED')
        self.assertEqual(result['case_verdict'],'FAIL_RECOVERY')

    def test_wrong_session_does_not_confirm_recovery(self):
        f=list(fixture())
        for p in f[1]:
            if p['observation']=='rx':p['session_id']='other'
        result=assess(*f)
        self.assertIsNone(result['t1']);self.assertIsNone(result['observed_delay_ms'])
        self.assertEqual(result['recovery_status'],'NOT_RECOVERED')

    def test_32ms_source_is_logged_as_noncompliant_without_changing_it(self):
        f=list(fixture())
        for i,p in enumerate(p for p in f[1] if p['observation']=='tx'):p['timestamp']=ts(1475+i*32,'206','boot206')
        result=assess(*f)
        self.assertEqual(result['probe_cadence_status'],'NOT_10MS')
        self.assertEqual(result['case_verdict'],'NOT_EVALUABLE')

    def test_duplicate_does_not_count_as_stable_five(self):
        f=list(fixture());rx=[p for p in f[1] if p['observation']=='rx']
        rx[-1]['seq']=rx[-2]['seq']
        result=assess(*f)
        self.assertEqual(len(result['stable5_seq']),4)
        self.assertEqual(result['stability_reason'],'FEWER_THAN_FIVE_PACKETS')

    def test_missing_actual_height_never_inherits_planned_height(self):
        f=list(fixture());f[0]['actual_altitude_m']=None
        result=assess(*f)
        self.assertIsNone(result['actual_altitude_m'])
        self.assertEqual(result['case_verdict'],'NOT_EVALUABLE')

    def test_missing_bounds_and_null_sequence_are_safe(self):
        f=list(fixture());f[0]['probe_seq_min']=None;f[0]['t0']['uncertainty_ns']=None
        result=assess(*f)
        self.assertEqual(result['timing_status'],'ERROR_BOUND_MISSING')
        self.assertEqual(result['case_verdict'],'NOT_EVALUABLE')

    def test_reverse_path_uses_same_receiving_flow(self):
        f=list(fixture());f[0].update(source_path='radio',target_path='5g')
        for p in f[1]:p['path']='5g'
        f[2][0].update(old_path='radio',new_path='5g');f[6][0]['restored_path']='radio'
        result=assess(*f)
        self.assertEqual(result['direction'],'radio_to_5g');self.assertEqual(result['case_verdict'],'PASS')

    def test_no_recovery_and_session_failure_are_not_zero(self):
        f=list(fixture());f[1]=[p for p in f[1] if p['observation']=='tx']
        result=assess(*f)
        self.assertIsNone(result['observed_delay_ms']);self.assertEqual(result['case_verdict'],'FAIL_RECOVERY')
        f[0]['session_failed']=True
        self.assertEqual(assess(*f)['recovery_status'],'SESSION_FAILED')

    def test_missing_capture_blocks_case_pass(self):
        f=list(fixture());f[0]['evidence_ids']=f[0]['evidence_ids'][:-1]
        result=assess(*f)
        self.assertEqual(result['timing_status'],'PASS');self.assertEqual(result['case_verdict'],'NOT_EVALUABLE')

    def test_cadence_checks_later_packets_too(self):
        f=list(fixture());f[0]['probe_seq_max']=105
        extra=copy.deepcopy(next(p for p in f[1] if p['observation']=='tx'))
        extra.update(seq=105,timestamp=ts(1600,'206','boot206'));f[1].append(extra)
        self.assertEqual(assess(*f)['probe_cadence_status'],'NOT_10MS')

    def test_natural_t0_remains_first_breach_not_confirmation(self):
        f=list(fixture());criterion=dict(metric='synthetic_quality',operator='<',value=1,duration_ms=100)
        f[5]['timing_rules']['natural_criterion']=criterion
        f[0].update(event_class='NATURAL',t0_basis='natural_first_breach',criterion_snapshot=criterion,natural_confirmed_at=ts(1100))
        self.assertEqual(assess(*f)['observed_delay_ms'],500)
        self.assertEqual(assess(*f)['case_verdict'],'PASS')
        f[0]['natural_confirmed_at']=ts(1099)
        self.assertEqual(assess(*f)['case_verdict'],'NOT_EVALUABLE')


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.base=Path(__file__).resolve().parent/'_test_work';self.base.mkdir(exist_ok=True)
        self.tmp=tempfile.TemporaryDirectory(prefix='synthetic-',dir=self.base)
        self.root=Path(self.tmp.name).resolve()
        self.assertTrue(self.root.is_relative_to(self.base.resolve()))
        self.addCleanup(self.tmp.cleanup)

    def test_seal_and_raw_integrity(self):
        book=Logbook.create(self.root/'book',dict(run_id='SYNTHETIC_ONLY'))
        source=self.root/'fixture.txt';source.write_text('synthetic packet evidence\n')
        book.attach(source,'packet_log','201');book.seal()
        self.assertEqual(verify(book.folder),[])
        with self.assertRaises(PermissionError):book.append('events',{})
        source_in_book=next((book.folder/'raw').iterdir());source_in_book.write_text('tampered synthetic fixture')
        self.assertTrue(verify(book.folder))

    def test_secret_fields_rejected(self):
        with self.assertRaises(ValueError):Logbook.create(self.root/'bad',dict(password='BACKUP_TEST_CREDENTIAL'))

    def test_blank_matrix_is_not_run_not_zero(self):
        book=Logbook.create(self.root/'book',dict(run_id='SYNTHETIC_ONLY',planned_waypoints=['WP1']))
        book.seal();rows=evaluate(book.folder,self.root/'evaluation')
        self.assertEqual(rows,[])
        with (self.root/'evaluation/controlled_coverage.csv').open(encoding='utf-8-sig') as f:
            text=f.read();self.assertEqual(text.count('NOT_RUN'),6)

    def test_new_file_after_seal_is_detected(self):
        book=Logbook.create(self.root/'book',dict(run_id='SYNTHETIC_ONLY'));book.seal()
        (book.folder/'unsealed.txt').write_text('synthetic')
        self.assertIn('Sealed file set changed',verify(book.folder))

    def test_full_archive_and_group_output(self):
        event,packets,paths,sync,evidence,meta,resets=fixture()
        book=Logbook.create(self.root/'book',meta)
        source=self.root/'synthetic_only.txt';source.write_text('SYNTHETIC EVIDENCE ONLY\n')
        event['evidence_ids']=[book.attach(source,r['kind'],r.get('node_id')) for r in evidence.values()]
        book.append('events',event)
        for stream,items in (('packets',packets),('paths',paths),('resets',resets)):
            for item in items:book.append(stream,item)
        book.seal();rows=evaluate(book.folder,self.root/'evaluation')
        self.assertEqual(rows[0]['case_verdict'],'PASS')
        report=json.loads((self.root/'evaluation/group_summary.json').read_text(encoding='utf-8'))
        self.assertEqual(report[0]['maximum_observed_ms'],500);self.assertEqual(report[0]['formal_pass'],1)


if __name__=='__main__':unittest.main()
