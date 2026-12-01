"""NAT-safe MPTCP identification and cloud shaping protocol checks, no RF traffic."""
import copy
import json
from pathlib import Path
import socket
import struct
import tempfile
import threading
import unittest
from unittest.mock import Mock,patch

from auto_plan import AutoPaused,make_plan,settings
from capture import decode_tcp
from cloud_paths import endpoint_ids,mappings,validate_ids
from cloud_coordinator import Coordinator,Session,check_plan,signature
from cloud_flow import execute
from cloud_tc import CloudLease,burst_bytes,commands_for,flow_key,owned_link,parse_classes,parse_filters,query
from common import write_json
from test_auto import cfg,observed


def hello(c,mode,plan):
    return dict(run_id=c['run_id'],pair_id=c['pair_id'],session_id='synthetic_'+mode,mode=mode,
        local_test=False,profile='formal',warmup_s=10,window_s=60,n=10,payload_bytes=16384,
        congestion_control='rmptcp_guard',source_kind='file',source_sha256='f'*64,max_mbps=None,
        io={'batch_frames':1},cloud_shaping={'settings':settings(c),'plan':plan,'path_ids':{'2':'radio','3':'5g'}})


def evidence(primary,join=True,token=100):
    flows=[dict(key=list(primary),token=token,capable_confirmed=True,join_confirmed=False,incoming_interface='eth0',incoming_payload_bytes=1000)]
    if join:flows.append(dict(key=[primary[0],primary[1]+1,primary[2],primary[3]],token=token,
        sender_address_id=2,join_confirmed=True,incoming_interface='eth0',incoming_payload_bytes=500))
    return dict(token=token,capable_confirmed=True,capture_drops=0,capture_error=None,flows=flows)


class PathTests(unittest.TestCase):
    def test_endpoint_ids_exclude_management_and_use_live_physical_addresses(self):
        c=cfg();addresses={'wwan0':['10.179.42.203'],'eth1':['192.168.1.206','192.168.2.206'],'wlan0':['192.168.150.1']}
        text=('192.168.150.1 id 1 subflow dev wlan0\n192.168.2.206 id 2 subflow dev eth1\n'
              '10.179.42.203 id 3 subflow dev wwan0\n192.168.1.206 id 4 subflow dev eth1\n')
        self.assertEqual(endpoint_ids(c,addresses,text),{'2':'radio','3':'5g'})
    def test_missing_endpoint_is_not_guessed(self):
        with self.assertRaisesRegex(AutoPaused,'IDS_MISSING'):endpoint_ids(cfg(),{'wwan0':['10.1.1.1']},'10.1.1.1 id 3 dev wwan0')
    def test_same_public_nat_ip_different_ports_are_distinguished_by_join_id(self):
        key=('203.0.113.1',40000,'10.0.0.10',35943)
        result=mappings('C',key,evidence(key),{'2':'radio','3':'5g'})
        self.assertEqual(result[key],'5g');self.assertEqual(result[(key[0],40001,key[2],35943)],'radio')
    def test_unknown_id_token_interface_or_capture_loss_blocks_mapping(self):
        key=('203.0.113.1',40000,'10.0.0.10',35943)
        variants=[]
        d=evidence(key);d['flows'][1]['sender_address_id']=99;variants.append(d)
        d=evidence(key);d['flows'][1]['token']=101;variants.append(d)
        d=evidence(key);d['flows'][1]['incoming_interface']='docker0';variants.append(d)
        d=evidence(key);d['capture_drops']=1;variants.append(d)
        for d in variants:
            with self.subTest(d=d),self.assertRaises(AutoPaused):mappings('C',key,d,{'2':'radio','3':'5g'})
    def test_mp_join_wire_address_id_is_decoded(self):
        data=bytearray(52);data[0]=0x45;data[9]=6;struct.pack_into('!H',data,2,52)
        data[12:16]=socket.inet_aton('192.0.2.1');data[16:20]=socket.inet_aton('192.0.2.2')
        struct.pack_into('!HH',data,20,40000,35943);data[32]=0x80;data[33]=2
        data[40:52]=bytes([30,12,0x10,2])+struct.pack('!II',100,200)
        row=decode_tcp(data)
        self.assertEqual(row['options'][0]['sender_address_id'],2)
        self.assertEqual(row['options'][0]['receiver_token'],100)
    def test_scope_cannot_target_management_service(self):
        with self.assertRaises(AutoPaused):flow_key(('203.0.113.1',40000,'10.0.0.10',443))
        with self.assertRaises(AutoPaused):flow_key(('203.0.113.1',40000,'192.168.50.201',35943))


class ReadbackTests(unittest.TestCase):
    def test_burst_budget_has_explicit_headroom_but_does_not_change_rate(self):
        self.assertEqual(burst_bytes(4_563_120),32768)
        self.assertEqual(burst_bytes(100_000_000),125000)
        with self.assertRaises(AutoPaused):burst_bytes(100_000_000_000)
    def test_tc_515_plain_class_readback_keeps_64_bit_counts(self):
        raw='class htb 1:10 root leaf 10: prio 0 rate 20Mbit ceil 20Mbit\n Sent 75000000000 bytes 12 pkt\n'
        with patch('cloud_tc.command',return_value={'exit':0,'stdout':raw}):rows=query(['tc','-j','class','show'])
        self.assertEqual(rows[0]['bytes'],75_000_000_000)
    def test_tc_515_plain_flower_readback_is_scoped(self):
        raw='filter protocol ip pref 49321 flower chain 0 handle 0x1\n classid 1:20\n ip_proto tcp\n src_ip 203.0.113.1\n dst_ip 10.0.0.10\n src_port 40000\n dst_port 35943\n action order 1: mirred (Egress Redirect to device tcc12345678) stolen\n'
        rows=parse_filters(raw);self.assertEqual(rows[0]['options']['classid'],'1:20')
        self.assertEqual(rows[0]['options']['actions'][0]['to_dev'],'tcc12345678')
    def test_redirect_and_classification_match_only_exact_test_tuple(self):
        data={'ifb':'tcc12345678'};flow={'tuple':['203.0.113.1',40000,'10.0.0.10',35943],'path':'radio','id':1}
        commands=commands_for(data,flow)
        self.assertIn('1:20',commands[0]);self.assertIn('mirred',commands[1]);self.assertIn('src_port',commands[1])
        self.assertNotIn('root',' '.join(commands[1]));self.assertNotIn('443',' '.join(commands[1]))
    def test_interface_alias_and_index_must_match_before_deletion(self):
        data={'ifb':'tcc12345678','alias':'TC03CLOUD_'+'f'*32,'ifindex':32,'creation_confirmed':True}
        with patch('cloud_tc.link',return_value={'ifname':data['ifb'],'ifindex':33,'ifalias':data['alias']}):
            with self.assertRaisesRegex(AutoPaused,'FOREIGN_OWNER'):owned_link(data,cleanup_partial=True)
        with patch('cloud_tc.link',return_value={'ifname':data['ifb'],'ifindex':32,'linkinfo':{'info_kind':'ifb'}}):
            self.assertIsNotNone(owned_link(data,cleanup_partial=True))
            with self.assertRaises(AutoPaused):owned_link(data)


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.c=cfg();self.a=observed(self.c);self.plan=make_plan(self.c,self.a)
    def test_receiver_rejects_fabricated_A_or_changed_limits(self):
        h=hello(self.c,'B',self.plan);self.assertEqual(check_plan(h,self.a['receiver_result']),self.plan)
        h=copy.deepcopy(h);h['cloud_shaping']['plan']['baseline_A']['unique_bytes']+=1
        with self.assertRaisesRegex(AutoPaused,'A_BASELINE_MISMATCH'):check_plan(h,self.a['receiver_result'])
        h=hello(self.c,'B',copy.deepcopy(self.plan));h['cloud_shaping']['plan']['paths']['radio']['rate_bps']+=8
        with self.assertRaisesRegex(AutoPaused,'RATE_MISMATCH'):check_plan(h,self.a['receiver_result'])
    def test_settings_are_frozen_as_well_as_media_and_io(self):
        a=hello(self.c,'A',None);b=hello(self.c,'B',self.plan)
        self.assertEqual(signature(a),signature(b))
        b['cloud_shaping']['settings']['wire_factor_5g']=1.1
        self.assertNotEqual(signature(a),signature(b))
    def test_one_cloud_lease_covers_BC_and_new_formal_flow_aborts(self):
        instances=[]
        class Lease:
            def __init__(self,folder,plan):self.plan=plan;self.counts={'5g':0,'radio':0};self.flows={};instances.append(self)
            def __enter__(self):return self
            def add_flow(self,key,path,session):self.flows[key]=path
            def snapshot(self,label):return {'class_bytes':dict(self.counts),'label':label}
            def remove_session(self,session):self.flows={}
            def __exit__(self,*_):self.result={'restored':True}
        class Sock:
            def getpeername(self):return ('203.0.113.1',40000)
            def getsockname(self):return ('10.0.0.10',35943)
        with tempfile.TemporaryDirectory() as td:
            co=Coordinator(td,lease_factory=Lease);a=hello(self.c,'A',None)
            co.prepare(a,Sock(),object());co.record(a,self.a['receiver_result'])
            b=co.prepare(hello(self.c,'B',self.plan),Sock(),object());b.window_start(evidence(b.primary,join=False))
            instances[0].counts['radio']+=1000;b.window_end();self.assertTrue(b.finish(True)['lease_held_for_C'])
            c=co.prepare(hello(self.c,'C',self.plan),Sock(),object());d=evidence(c.primary);c.sync(d);c.window_start(d)
            changed=copy.deepcopy(d);changed['flows'][1]['key'][1]+=2
            with self.assertRaisesRegex(AutoPaused,'NEW_SUBFLOW'):c.sync(changed)
            instances[0].counts['radio']+=500;instances[0].counts['5g']+=1000;c.window_end()
            self.assertTrue(c.finish(True)['cleanup_verified']);self.assertEqual(len(instances),1)
    def test_board_uses_cloud_receipts_and_never_calls_board_tc(self):
        c=self.c;c['shaping_backend']='cloud_ingress';stop=threading.Event();seen=[]
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            def runner(config,mode,folder,*args,**kwargs):
                seen.append((mode,copy.deepcopy(config.get('_cloud_plan'))));folder.mkdir()
                value=observed(c,mode,{'A':20,'B':10.8,'C':29}[mode]);rr=value.pop('receiver_result')
                rr['cloud_shaping']={'verified':True,'cleanup_verified':mode=='C'}
                write_json(folder/'receiver_result.json',rr);return value
            result=execute(c,root,stop,runner)
            self.assertIsNone(result[2]);self.assertEqual([r[0] for r in seen],['A','B','C'])
            self.assertIsNone(seen[0][1]);self.assertEqual(seen[1][1],seen[2][1])
            self.assertTrue(result[3]['cleanup_verified'])


class RadioBypassTests(unittest.TestCase):
    def test_receiver_requires_the_same_explicit_policy_as_the_plan(self):
        c=cfg();c['shaping_backend']='cloud_ingress';c['auto_shaping']['c_radio_unlimited']=True
        a=observed(c);plan=make_plan(c,a)
        self.assertTrue(check_plan(hello(c,'C',plan),a['receiver_result'])['c_radio_unlimited'])
        h=hello(c,'C',copy.deepcopy(plan));h['cloud_shaping']['plan']['c_radio_unlimited']=False
        with self.assertRaisesRegex(AutoPaused,'POLICY_MISMATCH'):check_plan(h,a['receiver_result'])
    def test_bypass_rejects_a_shaped_tuple_or_foreign_filter(self):
        key=('203.0.113.1',40000,'10.0.0.10',35943)
        lease=CloudLease(Path('unused'),{'c_radio_unlimited':True})
        lease.data={'ifb':'tcc12345678','flows':[{'tuple':list(key)}]}
        with self.assertRaisesRegex(AutoPaused,'TUPLE_IS_SHAPED'):lease.verify_bypass_flow(key)
        lease.data['flows']=[]
        with patch('cloud_tc.filters',return_value=[{'options':{'keys':{}}}]):
            with self.assertRaisesRegex(AutoPaused,'FOREIGN_FILTER'):lease.verify_bypass_flow(key)
        with patch('cloud_tc.filters',return_value=[]),patch('cloud_tc.run') as mutate:
            lease.verify_bypass_flow(key);mutate.assert_not_called()
    def test_C_radio_needs_capture_progress_and_no_radio_class_growth(self):
        c=cfg();c['shaping_backend']='cloud_ingress';c['auto_shaping']['c_radio_unlimited']=True
        a=observed(c);plan=make_plan(c,a);leases=[]
        class Lease:
            def __init__(self,folder,plan):
                self.plan=plan;self.counts={'5g':0,'radio':0};self.flows=[];self.bypass=[];leases.append(self)
            def __enter__(self):return self
            def add_flow(self,key,path,session):self.flows.append({'tuple':list(key),'path':path,'session':session})
            def add_bypass_flow(self,key,path,session):self.bypass.append({'tuple':list(key),'path':path,'session':session})
            def snapshot(self,label):return copy.deepcopy({'class_bytes':self.counts,'flows':self.flows,'bypass_flows':self.bypass})
            def remove_session(self,session):self.flows=[r for r in self.flows if r['session']!=session]
            def __exit__(self,*_):self.result={'restored':True}
        class Sock:
            def getpeername(self):return ('203.0.113.1',40000)
            def getsockname(self):return ('10.0.0.10',35943)
        class Observer:
            def __init__(self):self.current=None
            def snapshot_for(self,sock):return self.current
        with tempfile.TemporaryDirectory() as td:
            co=Coordinator(td,lease_factory=Lease);observer=Observer()
            h=hello(c,'A',None);co.prepare(h,Sock(),observer);co.record(h,a['receiver_result'])
            b=co.prepare(hello(c,'B',plan),Sock(),observer);b.window_start(evidence(b.primary,join=False))
            leases[0].counts['radio']=1000;b.window_end();b.finish(True)
            session=co.prepare(hello(c,'C',plan),Sock(),observer)
            observer.current=evidence(session.primary);session.window_start(observer.current)
            self.assertEqual([r['path'] for r in leases[0].flows],['5g'])
            self.assertEqual([r['path'] for r in leases[0].bypass],['radio'])
            observer.current=copy.deepcopy(observer.current);observer.current['flows'][1]['incoming_payload_bytes']+=700
            leases[0].counts['5g']+=1000;session.window_end();result=session.finish(True)
            self.assertTrue(result['verified']);self.assertTrue(result['radio_bypass_verified'])
            self.assertIsNone(result['path_limits']['radio'])
            self.assertEqual(result['class_byte_deltas']['radio'],0)
            self.assertEqual(result['radio_capture_tcp_payload_delta'],700)


if __name__=='__main__':unittest.main()
