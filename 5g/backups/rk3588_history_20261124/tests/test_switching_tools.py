from pathlib import Path
import base64
import hashlib
import json
import socket
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'switching_experiment'))
from common import run_id
from ping_test import build_command,parse_reply,summarize
from capture_ping import decode
from run_switch_test import parameters
from analyze_ping import analyze
from common import write
from run_on_206 import verified_keyscan,copy_local_evidence,PEER


class SwitchingToolsTests(unittest.TestCase):
    def test_board_entry_imports_without_site_packages(self):
        folder=Path(__file__).resolve().parents[1]/'switching_experiment'
        source='import sys;sys.path.insert(0,'+repr(str(folder))+');import run_on_206;import run_switch_test;print(run_switch_test.paramiko)'
        result=subprocess.run([sys.executable,'-S','-c',source],capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(result.stdout.strip(),'None')

    def test_peer_keyscan_requires_pinned_fingerprint(self):
        key=b'unit-test-public-key';encoded=base64.b64encode(key).decode()
        fingerprint='SHA256:'+base64.b64encode(hashlib.sha256(key).digest()).decode().rstrip('=')
        line=PEER+' ssh-ed25519 '+encoded
        self.assertEqual(verified_keyscan('# comment\n'+line,expected=fingerprint),line+'\n')
        with self.assertRaises(RuntimeError):verified_keyscan(line,expected='SHA256:unexpected')
        with self.assertRaises(RuntimeError):verified_keyscan(line.replace(PEER,'192.168.50.205'),expected=fingerprint)

    def test_local_collection_does_not_copy_its_destination_recursively(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);write(root/'overlay_lease.json',{'finished':True});write(root/'ping/summary.json',{'received':1})
            write(root/'source_snapshot/do_not_copy.json',{})
            copy_local_evidence(root,root/'client')
            self.assertTrue((root/'client/ping/summary.json').exists())
            self.assertFalse((root/'client/client').exists())
            self.assertFalse((root/'client/source_snapshot').exists())

    def test_analysis_requires_one_flow_and_both_route_sequences(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);events=[]
            write(root/'config.json',{'switches':2})
            write(root/'client/ping/summary.json',{'has_summary':True,'transmitted':900,'reported_received':900})
            for role,base in [('client',10.),('peer',1010.)]:
                records=[{'kind':'capture_start','t':base-1}]
                for seq in range(1,901):
                    t=seq*.01;dev='eth1' if 2<=t<4 else 'wg0'
                    records.append({'kind':'packet','t':base+t,'protocol':'icmp','direction':'in','icmp_id':31,
                                    'icmp_type':0 if role=='client' else 8,'seq':seq,'interface':dev})
                records.extend([{'kind':'packet','t':base,'protocol':'vpn_udp','interface':'wwan0'},
                                {'kind':'capture_stop','t':base+11}])
                (root/role).mkdir(exist_ok=True)
                (root/role/'icmp_headers.jsonl').write_text('\n'.join(json.dumps(r) for r in records))
                for i,mode in enumerate(['5g','radio','5g']):
                    value={'role':role,'mode':mode,'request_monotonic':base+i*2,'completed_monotonic':base+i*2+.01}
                    events.append({'role':role,'command':'link_control.py select --mode '+mode,'exit':0,'stdout':json.dumps(value)})
                value={'owned_route_absent':True,'management_route_unchanged':True,'main_routes_restored':True}
                events.append({'role':role,'command':'link_control.py reset --role '+role,'exit':0,'stdout':json.dumps(value)})
                write(root/role/'final_state.json',{'main_routes_equal_to_pilot_start':True,'tagged_routes':[],'active_experiment_processes':[]})
            write(root/'orchestration.json',{'events':events})
            self.assertTrue(analyze(root)['icmp_gaps_below_200ms_this_run'])
            # Concurrent traffic with another identifier must not be attributed to this run.
            with (root/'peer/icmp_headers.jsonl').open('a') as f:
                f.write('\n'+json.dumps({'kind':'packet','t':1011.,'protocol':'icmp','direction':'in','icmp_id':99,'icmp_type':8,'seq':1,'interface':'wg0'}))
            result=analyze(root)
            self.assertFalse(result['checks']['single_bidirectional_icmp_identity'])
            self.assertFalse(result['icmp_gaps_below_200ms_this_run'])

    def test_business_ping_preserves_vips_and_identity(self):
        args=build_command('client','business',10,100)
        self.assertEqual(args[-1],'10.0.0.2')
        self.assertEqual(args[args.index('-I')+1],'10.0.0.4')
        self.assertNotIn('-e',args)  # The board's legacy iputils does not support it.
        radio=build_command('peer','radio',10,10)
        self.assertEqual(radio[-1],'192.168.1.206')
        self.assertEqual(radio[radio.index('-I')+1],'eth1')

    def test_reply_parser_rejects_errors_and_keeps_duplicate_marker(self):
        self.assertEqual(parse_reply('[123.0] 64 bytes from 10.0.0.2: icmp_seq=12 ttl=64 time=35.7 ms')['seq'],12)
        self.assertTrue(parse_reply('64 bytes: icmp_seq=2 ttl=64 time<1 ms (DUP!)')['duplicate'])
        self.assertIsNone(parse_reply('no answer yet for icmp_seq=4'))
        self.assertIsNone(parse_reply('From 10.0.0.4 icmp_seq=4 Destination Host Unreachable'))

    def test_missing_summary_does_not_invent_transmit_count(self):
        value=summarize([],'ping: bind: Cannot assign requested address',2,[],10,100)
        self.assertIsNone(value['transmitted']);self.assertIsNone(value['loss_fraction'])
        self.assertFalse(value['has_summary'])

    def test_icmp_header_identity_and_fragment_filter(self):
        packet=bytearray(28);packet[0]=0x45;packet[9]=1
        packet[12:16]=socket.inet_aton('10.0.0.4');packet[16:20]=socket.inet_aton('10.0.0.2')
        packet[20:]=struct.pack('!BBHHH',8,0,0,12345,19)
        row=decode(packet,('eth1',0,0))
        self.assertEqual(row['seq'],19);self.assertEqual(row['icmp_id'],12345);self.assertEqual(row['direction'],'in')
        packet[7]=1
        self.assertIsNone(decode(packet,('eth1',0,0)))
        self.assertIsNone(decode(b'\x45',('eth1',0,0)))

    def test_bounded_schedule_and_run_ids(self):
        self.assertEqual(parameters(20,2,100),45)
        for args in [(21,2,100),(20,10,100),(4,.1,100),(4,3,1000)]:
            with self.assertRaises(ValueError):parameters(*args)
        for value in ['../another','x;reboot','a/b','', 'x'*71]:
            with self.assertRaises(ValueError):run_id(value)


if __name__=='__main__':unittest.main()
