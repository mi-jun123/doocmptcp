"""Synthetic numerical-range checks, never evidence of physical link capacity."""
import csv
import json
import math
from pathlib import Path
import tempfile
import unittest

from common import Frames, Window, csv_rows, frame, validate_config
from measurement import axis_upper, paired_gains, percentage_gain, reference_ranges, throughput_mbps
from monitor import delta
from report import analyze
from test_tc03 import config


class MeasurementTests(unittest.TestCase):
    def test_zero_to_ten_gigabit_and_above_without_clipping(self):
        for expected in (0, .001, 6.5, 12, 17, 100, 1000, 2000, 10000, 100000):
            count=round(expected*1e6*60/8)
            with self.subTest(expected=expected):
                self.assertAlmostEqual(throughput_mbps(count,60),expected,places=9)

    def test_invalid_or_unrepresentable_numbers_stay_unknown(self):
        for count,seconds in ((None,60),(-1,60),(True,60),(12.5,60),(10,0),
                              (10,-1),(10,float('nan')),(10,float('inf')),
                              (10,False),(10**400,1)):
            with self.subTest(count=str(count)[:20],seconds=seconds):
                self.assertIsNone(throughput_mbps(count,seconds))

    def test_large_window_accumulates_more_than_32_bit_bytes(self):
        # Account for 75,000 valid-size logical frames, without making network traffic.
        w=Window(0,60,10);size=1024*1024;count=75000
        for seq in range(count):
            w.accept({'sequence':seq,'payload_bytes':size,'sender_ns':seq},
                     1_000_000_000+seq*60_000_000_000//count)
        result=w.result()
        self.assertEqual(result['unique_bytes'],78_643_200_000)
        self.assertGreater(result['unique_bytes'],2**32)
        self.assertAlmostEqual(result['average_mbps'],10485.76)
        self.assertEqual(sum(r['unique_bytes'] for r in result['subwindows']),result['unique_bytes'])
        self.assertAlmostEqual(result['average_mbps'],result['subwindow_mean_mbps'])

    def test_wire_sequence_and_offset_beyond_32_bit(self):
        seq=2**32+7;payload=b'x'*16384
        parsed=list(Frames(len(payload)).feed(frame(seq,payload,123)))
        self.assertEqual(parsed[0]['sequence'],seq)
        self.assertEqual(parsed[0]['offset'],seq*16384)

    def test_large_interface_counter_deltas_do_not_wrap(self):
        a={'monotonic_ns':1_000_000_000,'interfaces':{'eth1':{'tx_bytes':2**63,'tx_packets':1}}}
        b={'monotonic_ns':61_000_000_000,'interfaces':{'eth1':{'tx_bytes':2**63+75_000_000_000,'tx_packets':2}}}
        result=delta(a,b,'eth1')
        self.assertEqual(result['delta_tx_bytes'],75_000_000_000)
        self.assertEqual(result['tx_mbps'],10000)

    def test_csv_keeps_large_byte_count_and_rate(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'synthetic.csv'
            csv_rows(p,[{'bytes':75_000_000_000,'mbps':10000.0}],['bytes','mbps'])
            with p.open(encoding='utf-8-sig',newline='') as f:row=next(csv.DictReader(f))
            self.assertEqual(int(row['bytes']),75_000_000_000)
            self.assertEqual(float(row['mbps']),10000)

    def test_zero_missing_and_nonfinite_gain_never_divide_by_zero(self):
        self.assertIsNone(percentage_gain(17,0))
        self.assertIsNone(percentage_gain(None,6.5))
        self.assertIsNone(percentage_gain(float('inf'),6.5))
        self.assertIsNone(percentage_gain(1e308,5e-324))
        self.assertEqual(percentage_gain(0,12),-100)
        self.assertAlmostEqual(percentage_gain(17000,12000),41.6666666667)

    def test_exact_thresholds_do_not_fail_from_float_rounding(self):
        # 12 MB/60 s and 16.2 MB/60 s previously rounded the gain below 35%.
        for scale in (1,1000,1000000):
            windows={mode:{'unique_bytes':count*scale,'window_s':60}
                     for mode,count in [('A',12_000_000),('B',6_480_000),('C',16_200_000)]}
            self.assertEqual(paired_gains(windows),(35.0,150.0,True))
            windows['C']['unique_bytes']-=1
            self.assertFalse(paired_gains(windows)[2])

    def test_references_are_optional_advisory_values_not_source_limits(self):
        c=config();refs=reference_ranges(c)
        self.assertEqual(refs,{'A':1000,'B':1000,'C':2000})
        c.update(max_mbps=None,measurement_reference_mbps={'A':5000,'B':5000,'C':10000})
        validate_config(c);self.assertIsNone(c['max_mbps'])
        for bad in ({'A':1}, {'A':True,'B':1,'C':1}, {'A':float('inf'),'B':1,'C':1}):
            c['measurement_reference_mbps']=bad
            with self.assertRaises(ValueError):validate_config(c)

    def test_auto_axis_handles_extreme_values_with_headroom(self):
        self.assertAlmostEqual(axis_upper([None,12,6.5,17]),18.7)
        self.assertGreater(axis_upper([10000]),10000)
        self.assertTrue(math.isfinite(axis_upper([1e308,float('nan'),float('inf')])))

    def make_report_inputs(self,root,rates):
        c=config();c.update(modes=['A','B','C'],profile='formal',warmup_s=10,window_s=60,n=10)
        (root/'config.json').write_text(json.dumps(c),encoding='utf-8')
        for mode,rate in rates.items():
            folder=root/mode;folder.mkdir()
            count=round(rate*7_500_000)
            window={'unique_bytes':count,'window_s':60,'average_mbps':rate,'bytes_conserved':True,
                    'subwindows':[{'index':i,'start_ns':i*6_000_000_000,'end_ns':(i+1)*6_000_000_000,
                                   'unique_bytes':count//10,'mbps':rate} for i in range(10)]}
            sr={'status':'COMPLETE','session_id':mode,'error':None,'warnings':[]}
            rr={'session_id':mode,'complete_window':True,'error':None,'window':window}
            (folder/'sender_result.json').write_text(json.dumps(sr),encoding='utf-8')
            (folder/'receiver_result.json').write_text(json.dumps(rr),encoding='utf-8')

    def test_report_preserves_above_reference_rates_gains_and_plot(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);rates={'A':12000,'B':6500,'C':17000};self.make_report_inputs(root,rates)
            result=analyze(root,root/'analysis')
            self.assertTrue(result['numeric_pass'])
            self.assertEqual(result['status'],'LOCAL_TEST_ONLY')
            for row in result['rows']:
                self.assertTrue(row['above_reference'])
                self.assertAlmostEqual(row['cloud_average_mbps'],rates[row['mode']])
            self.assertFalse(any(i['kind']=='error' for i in result['issues']))
            html=(root/'analysis/report.html').read_text(encoding='utf-8')
            self.assertIn('17000.000000',html)
            self.assertIn('18700.000000',html)

    def test_report_handles_corrupt_numeric_input_without_nan_coordinates(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);self.make_report_inputs(root,{'A':12,'B':6.5,'C':17})
            file=root/'C/receiver_result.json';rr=json.loads(file.read_text())
            rr['window']['unique_bytes']=-1;rr['window']['average_mbps']=float('nan')
            rr['window']['subwindows'][0]['mbps']=float('inf')
            file.write_text(json.dumps(rr),encoding='utf-8')
            result=analyze(root,root/'analysis')
            self.assertIsNone(result['numeric_pass'])
            self.assertIsNone(next(r for r in result['rows'] if r['mode']=='C')['cloud_average_mbps'])
            self.assertTrue(any(i['kind']=='error' for i in result['issues']))
            page=(root/'analysis/report.html').read_text(encoding='utf-8')
            self.assertNotIn('Infinity',page);self.assertNotIn('NaN',page)


if __name__=='__main__':unittest.main()
