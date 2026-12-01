"""Synthetic A-derived budgets and mocked TC lifecycle; no external traffic."""
import copy
import contextlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock,patch

from auto_plan import AutoPaused,make_plan,radio_condition,settings
from auto_flow import execute
import auto_tc
from common import validate_config,write_json
from test_tc03 import config


def cfg():
    c=config();c.update(run_id='auto_synthetic',pair_id='auto_pair',modes=['A','B','C'],max_mbps=None,
        local_test=False,transport='mptcp',server_ipv4='49.235.168.27',
        server_port=35943,interfaces={'5g':'wwan0','radio':'eth1'},warmup_s=10,window_s=60,n=10,
        profile='formal',auto_shaping={'enabled':True})
    return c


def observed(c,mode='A',mbps=20,status='COMPLETE'):
    session='synthetic_'+mode
    rr=dict(run_id=c['run_id'],pair_id=c['pair_id'],session_id=session,mode=mode,status=status,error=None,
        complete_window=status=='COMPLETE',window=dict(unique_bytes=round(mbps*7_500_000),window_s=60,n=10))
    return dict(status=status,error=None,session_id=session,receiver_result=rr,
        owned_endpoint_tuples=[{'fixture_mode':mode}],path_and_counter_evidence={'path_evidence':{'verified':True}})


def defaults():
    return dict(qdiscs=[dict(kind='noqueue',handle='0:',root=True,options={})],classes=[],filters=[],
                class_text={'exit':0,'stdout':''})


class PlannerTests(unittest.TestCase):
    def test_A_controls_both_frozen_quotas_and_C_has_no_total_cap(self):
        c=cfg();p=make_plan(c,observed(c))
        self.assertEqual(p['baseline_A']['mbps'],20)
        self.assertAlmostEqual(p['paths']['radio']['effective_target_mbps'],10.8)
        self.assertEqual(p['paths']['5g']['rate_bps'],21_000_000)
        self.assertEqual(p['paths']['radio']['rate_bps'],11_340_000)
        self.assertEqual(p['target_c_mbps'],27)
        self.assertIsNone(p['c_total_cap_bps']);self.assertFalse(p['retune_after_B'])
    def test_next_A_recomputes_instead_of_reusing_old_targets(self):
        c=cfg();p=make_plan(c,observed(c,mbps=40))
        self.assertEqual(p['paths']['5g']['rate_bps'],42_000_000)
        self.assertAlmostEqual(p['paths']['radio']['effective_target_mbps'],21.6)
    def test_invalid_failed_zero_or_wrong_A_is_not_a_baseline(self):
        c=cfg();valid=observed(c)
        variants=[]
        a=copy.deepcopy(valid);a['status']='FAILED';variants.append(a)
        a=copy.deepcopy(valid);a['receiver_result']['complete_window']=False;variants.append(a)
        a=copy.deepcopy(valid);a['receiver_result']['window']['unique_bytes']=0;variants.append(a)
        a=copy.deepcopy(valid);a['receiver_result']['window']['unique_bytes']=None;variants.append(a)
        a=copy.deepcopy(valid);a['receiver_result']['pair_id']='other';variants.append(a)
        a=copy.deepcopy(valid);a['receiver_result']['mode']='B';variants.append(a)
        a=copy.deepcopy(valid);a['receiver_result']['session_id']='other';variants.append(a)
        a=copy.deepcopy(valid);a['path_and_counter_evidence']={};variants.append(a)
        a=copy.deepcopy(valid);a['receiver_result']['window']['window_s']=59;variants.append(a)
        for value in variants:
            with self.subTest(value=value),self.assertRaises(AutoPaused):make_plan(c,value)
    def test_invalid_order_rate_ratio_and_interface_are_rejected(self):
        changes=[{'modes':['B','A','C']},{'max_mbps':30},
                 {'auto_shaping':{'enabled':True,'radio_ratio':.3}},
                 {'auto_shaping':{'enabled':True,'wire_factor_5g':float('nan')}},
                 {'auto_shaping':{'enabled':True,'lease_s':999}},
                 {'interfaces':{'5g':'eth0','radio':'eth1'}}]
        for change in changes:
            c=cfg();c.update(change)
            with self.subTest(change=change),self.assertRaises(ValueError):validate_config(c)
    def test_high_A_is_recorded_but_unsupported_tc_rate_pauses_without_clipping(self):
        c=cfg()
        with self.assertRaisesRegex(AutoPaused,'PATH_RATE_OUTSIDE_IMPLEMENTED_TC_RANGE'):
            make_plan(c,observed(c,mbps=200000))
    def test_B_target_miss_is_observed_without_budget_changes(self):
        c=cfg();p=make_plan(c,observed(c));frozen=copy.deepcopy(p)
        condition=radio_condition(p,2)
        self.assertFalse(condition['within_frozen_target_band']);self.assertFalse(condition['limits_changed'])
        self.assertEqual(p,frozen)


class FlowTests(unittest.TestCase):
    def flow(self,root,fail=None,stop_after=None,no_progress=False,apply_fail=False,b_rate=10.8):
        c=cfg();events=[];stop=threading.Event();counters={'5g':0,'radio':0};plans=[]
        def run_case(c,mode,folder,cancel,previous_endpoints):
            events.append(mode)
            value=observed(c,mode,mbps={'A':20,'B':b_rate,'C':29}[mode],status='FAILED' if mode==fail else 'COMPLETE')
            folder.mkdir();rr=value.pop('receiver_result');write_json(folder/'receiver_result.json',rr)
            if not no_progress:
                if mode in ('B','C'):counters['radio']+=1000
                if mode=='C':counters['5g']+=1000
            if stop_after==mode:cancel.set()
            return value
        class Shaper:
            def __init__(self,folder,plan,before):self.folder=folder;plans.append(copy.deepcopy(plan))
            def __enter__(self):
                events.append('apply');self.folder.mkdir()
                if apply_fail:raise AutoPaused('FIXTURE_APPLY_FAILED')
                return self
            def checkpoint(self,label):
                events.append(label)
                return {p:{'class_bytes':n} for p,n in counters.items()}
            def __exit__(self,*_):events.append('cleanup');write_json(self.folder/'cleanup.json',{'restored':True})
        def pre(c,folder):events.append('precheck');return {'wwan0':defaults(),'eth1':defaults()}
        result=execute(c,root,stop,run_case,precheck_fn=pre,lease_factory=Shaper)
        return result,events,plans
    def test_full_order_A_before_apply_and_BC_share_one_lease(self):
        with tempfile.TemporaryDirectory() as td:
            value,events,plans=self.flow(Path(td))
            self.assertEqual(events,['precheck','A','apply','before_B','B','after_B','before_C','C','after_C','cleanup'])
            self.assertEqual(len(plans),1);self.assertIsNone(value[2])
            self.assertTrue(value[3]['cleanup_verified']);self.assertTrue(value[3]['classification_verified'])
            decision=json.loads((Path(td)/'after_B_decision.json').read_text())
            self.assertFalse(decision['limits_changed']);self.assertIsNone(decision['c_total_cap_bps'])
    def test_failed_A_does_not_apply_or_run_BC(self):
        with tempfile.TemporaryDirectory() as td:
            value,events,plans=self.flow(Path(td),fail='A')
            self.assertEqual(events,['precheck','A']);self.assertEqual(plans,[])
            self.assertEqual(value[3]['status'],'PAUSED')
    def test_apply_failure_does_not_fall_back_to_unlimited_BC(self):
        with tempfile.TemporaryDirectory() as td:
            value,events,_=self.flow(Path(td),apply_fail=True)
            self.assertNotIn('B',events);self.assertNotIn('C',events)
            self.assertEqual(value[2]['reason'],'FIXTURE_APPLY_FAILED')
    def test_failed_B_skips_C_and_cleans(self):
        with tempfile.TemporaryDirectory() as td:
            value,events,_=self.flow(Path(td),fail='B')
            self.assertNotIn('C',events);self.assertEqual(events[-1],'cleanup')
            self.assertEqual(value[2]['reason'],'B_FAILED_STOP_BEFORE_C')
    def test_cancel_after_A_does_not_apply(self):
        with tempfile.TemporaryDirectory() as td:
            value,events,_=self.flow(Path(td),stop_after='A')
            self.assertNotIn('apply',events);self.assertEqual(value[2]['reason'],'CANCELLED_AFTER_A')
    def test_missing_class_progress_is_not_claimed_as_shaping(self):
        with tempfile.TemporaryDirectory() as td:
            value,events,_=self.flow(Path(td),no_progress=True)
            self.assertEqual(value[2]['reason'],'TEST_CLASS_COUNTER_PROGRESS_NOT_VERIFIED')
            self.assertTrue(value[3]['cleanup_verified'])
    def test_actual_B_does_not_trigger_replanning_before_C(self):
        with tempfile.TemporaryDirectory() as td:
            value,events,plans=self.flow(Path(td),b_rate=2)
            self.assertIn('C',events);self.assertEqual(len(plans),1)
            self.assertFalse(value[3]['radio_target_condition']['within_frozen_target_band'])


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.plan=make_plan(cfg(),observed(cfg()))
        self.handles={'5g':'1234','radio':'2345'}
        self.specs=auto_tc.spec_for(self.plan,self.handles)
    def active(self,spec):
        return dict(qdiscs=[{'kind':'htb','handle':spec['handle'],'root':True,'options':{'default':'0x0'}}],
            classes=[{'kind':'htb','handle':spec['classid'],'bytes':1234}],
            filters=[{'kind':'flower','protocol':'ip','pref':49151,'options':{'classid':spec['classid'],
                     'keys':{'ip_proto':'tcp','dst_ip':'49.235.168.27','dst_port':35943}}}],
            class_text={'exit':0,'stdout':'class htb '+spec['classid']+' root rate '+str(spec['rate_bps'])+'bit ceil '+str(spec['rate_bps'])+'bit burst 32Kb\n'})
    def test_board_empty_class_filter_dump_is_an_empty_collection(self):
        replies=[{'exit':0,'stdout':json.dumps(defaults()['qdiscs'])},
                 {'exit':0,'stdout':''},{'exit':0,'stdout':'\n'},{'exit':0,'stdout':''}]
        with patch('auto_tc.command',side_effect=replies):state=auto_tc.observe('eth1')
        self.assertEqual(state['classes'],[]);self.assertEqual(state['filters'],[])
        self.assertTrue(auto_tc.default_eligible(state))
    def test_empty_qdisc_dump_is_not_treated_as_a_safe_default(self):
        with patch('auto_tc.command',return_value={'exit':0,'stdout':''}):
            with self.assertRaisesRegex(AutoPaused,'TC_JSON_UNAVAILABLE'):auto_tc.observe('eth1')
    def test_known_disabled_kernel_pauses_before_A_or_qdisc_mutation(self):
        text='\n'.join('# '+k+' is not set' for k in ('CONFIG_NET_SCH_HTB','CONFIG_NET_CLS_FLOWER','CONFIG_NET_SCH_FQ_CODEL'))
        with tempfile.TemporaryDirectory() as td,patch('auto_tc.kernel_config_text',return_value=('/proc/config.gz',text)),patch('auto_tc.module_ready',return_value={'loaded':False,'installed':False,'query':{'exit':1}}),patch('auto_tc.observe') as observe:
            with self.assertRaisesRegex(AutoPaused,'KERNEL_TC_FEATURES_UNAVAILABLE'):auto_tc.precheck(cfg(),Path(td))
            observe.assert_not_called()
            self.assertEqual(len(json.loads((Path(td)/'kernel_tc_capability.json').read_text())['known_missing']),3)
    def test_missing_config_does_not_claim_modules_missing(self):
        with patch('auto_tc.kernel_config_text',return_value=(None,None)),patch('auto_tc.module_ready') as module:
            result=auto_tc.kernel_tc_capability()
        module.assert_not_called();self.assertEqual(result['known_missing'],[])
        self.assertIsNone(result['config_source'])
    def test_loaded_external_module_can_satisfy_a_disabled_config_gate(self):
        text='\n'.join('# '+k+' is not set' for k in ('CONFIG_NET_SCH_HTB','CONFIG_NET_CLS_FLOWER','CONFIG_NET_SCH_FQ_CODEL'))
        with patch('auto_tc.kernel_config_text',return_value=('fixture',text)),patch('auto_tc.module_ready',return_value={'loaded':True,'installed':False,'query':{'exit':1}}):
            self.assertEqual(auto_tc.kernel_tc_capability()['known_missing'],[])
    def test_scope_no_global_flush_and_unique_leaf_handle(self):
        for spec in self.specs:
            flat=' '.join(' '.join(v) for v in spec['commands'])
            self.assertIn('49.235.168.27/32',flat);self.assertIn('dst_port 35943',flat)
            self.assertIn('default 0',flat);self.assertIn('skip_hw',flat)
            self.assertNotIn('replace',flat);self.assertNotIn('eth0',flat)
            self.assertNotIn('iptables',flat);self.assertNotIn('route',flat)
            leaf=spec['commands'][2];self.assertNotEqual(leaf[leaf.index('handle')+1],spec['handle'])
    def test_custom_or_multiq_root_is_refused_before_mutation(self):
        for kind,handle in [('htb','1:'),('mq','0:'),('fq_codel','8001:')]:
            state=defaults();state['qdiscs'][0].update(kind=kind,handle=handle)
            self.assertFalse(auto_tc.default_eligible(state))
    def test_readback_requires_rate_endpoint_filter_and_counter(self):
        spec=self.specs[0];state=self.active(spec)
        self.assertEqual(auto_tc.verify_active(state,spec)['class_bytes'],1234)
        bad=copy.deepcopy(state);bad['class_text']['stdout']=bad['class_text']['stdout'].replace(str(spec['rate_bps'])+'bit','1bit')
        with self.assertRaisesRegex(AutoPaused,'RATE_READBACK_MISMATCH'):auto_tc.verify_active(bad,spec)
        bad=copy.deepcopy(state);bad['filters'][0]['options']['keys']['dst_port']=22
        with self.assertRaisesRegex(AutoPaused,'FLOWER_READBACK'):auto_tc.verify_active(bad,spec)
    def test_cleanup_deletes_only_uuid_owned_roots_and_verifies_default_return(self):
        data={'plan':self.plan,'handles':self.handles,'before':{s['interface']:defaults() for s in self.specs}}
        states={s['interface']:self.active(s) for s in self.specs};commands=[]
        def command(argv):commands.append(argv);states[argv[4]]=defaults();return {'exit':0,'stdout':''}
        with patch('auto_tc.observe',side_effect=lambda iface:copy.deepcopy(states[iface])),patch('auto_tc.command',side_effect=command):
            result=auto_tc.cleanup(data)
        self.assertTrue(result['restored']);self.assertEqual(len(commands),2)
        self.assertTrue(all(v[:3]==['tc','qdisc','del'] and 'handle' in v for v in commands))
    def test_foreign_replacement_is_never_deleted(self):
        data={'plan':self.plan,'handles':self.handles,'before':{s['interface']:defaults() for s in self.specs}}
        foreign=defaults();foreign['qdiscs'][0].update(kind='htb',handle='9999:')
        with patch('auto_tc.observe',return_value=foreign),patch('auto_tc.command') as command:
            result=auto_tc.cleanup(data)
        command.assert_not_called();self.assertFalse(result['restored'])
    def test_foreign_class_under_our_handle_is_not_deleted(self):
        data={'plan':self.plan,'handles':self.handles,'before':{s['interface']:defaults() for s in self.specs}}
        state=self.active(self.specs[0]);state['classes'].append({'kind':'htb','handle':'2345:20'})
        with patch('auto_tc.observe',return_value=state),patch('auto_tc.command') as command:
            result=auto_tc.cleanup(data)
        command.assert_not_called();self.assertFalse(result['restored'])
    def test_cleanup_occurs_before_evidence_save_failure(self):
        with tempfile.TemporaryDirectory() as td:
            lease=auto_tc.Lease(Path(td),self.plan,{})
            lease.data={};lease.child=None
            # Use a truthy fixture data object so __exit__ executes its cleanup.
            lease.data={'fixture':True};events=[]
            def cleaned(_):events.append('cleanup');return {'restored':True,'errors':[]}
            def failed(*_):events.append('write');raise OSError('fixture full disk')
            with patch('auto_tc.locked',return_value=contextlib.nullcontext()),patch('auto_tc.cleanup',side_effect=cleaned),patch('auto_tc.write_json',side_effect=failed):
                with self.assertRaises(OSError):lease.__exit__(None,None,None)
            self.assertEqual(events,['cleanup','write'])
    def test_expired_lease_blocks_further_apply(self):
        lease=auto_tc.Lease(Path('unused'),self.plan,{})
        lease.data={'expires_ns':0};lease.child=Mock();lease.child.poll.return_value=None
        with self.assertRaisesRegex(AutoPaused,'LEASE_NOT_LIVE'):lease.assert_live()

    def test_manual_release_marks_stop_before_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            folder=Path(td);write_json(folder/'lease.json',{'boot_id':'fixture'})
            def clean(data):
                self.assertTrue((folder/'release').exists());return {'errors':[],'restored':True}
            with patch('auto_tc.boot_id',return_value='fixture'),patch('auto_tc.locked',return_value=contextlib.nullcontext()),patch('auto_tc.cleanup',side_effect=clean):
                self.assertTrue(auto_tc.release(folder)['restored'])

    def test_manual_release_refuses_a_lease_from_another_boot(self):
        with tempfile.TemporaryDirectory() as td:
            folder=Path(td);write_json(folder/'lease.json',{'boot_id':'old'})
            with patch('auto_tc.boot_id',return_value='new'),patch('auto_tc.cleanup') as clean:
                with self.assertRaisesRegex(AutoPaused,'RECOVERY_BOOT_MISMATCH'):auto_tc.release(folder)
            clean.assert_not_called()

    def test_independent_watcher_expiry_calls_cleanup_without_parent_release(self):
        with tempfile.TemporaryDirectory() as td:
            folder=Path(td);data={'plan':self.plan,'handles':self.handles,'before':{},'created_ns':0,'expires_ns':1}
            write_json(folder/'lease.json',data)
            real_open=open
            def redirect(path,*args,**kwargs):
                return real_open(folder/'ownership.lock' if path=='/run/lock/tc03_auto_shape.lock' else path,*args,**kwargs)
            with patch('auto_tc.fcntl',Mock(LOCK_EX=2,LOCK_NB=4)),patch('builtins.open',side_effect=redirect),patch('auto_tc.locked',return_value=contextlib.nullcontext()),patch('auto_tc.time.monotonic_ns',return_value=2),patch('auto_tc.cleanup',return_value={'restored':True,'errors':[]}) as clean:
                result=auto_tc.watch(folder)
            clean.assert_called_once_with(data)
            self.assertEqual(result['reason'],'owner_exit_or_lease_expiry')
            self.assertTrue((folder/'watcher_result.json').exists())

    def lifecycle(self,folder,fail=False):
        data={'wwan0':defaults(),'eth1':defaults()};commands=[];child=Mock();child.poll.return_value=None
        def command(argv):
            commands.append(argv);iface=argv[4];state=data[iface]
            if argv[1:3]==['qdisc','del']:data[iface]=defaults()
            elif argv[1:3]==['qdisc','add'] and 'root' in argv:
                data[iface]={'qdiscs':[{'root':True,'kind':'htb','handle':argv[argv.index('handle')+1],'options':{'default':'0x0'}}],
                             'classes':[],'filters':[],'class_text':{'exit':0,'stdout':''}}
            elif argv[1:3]==['class','add']:
                classid=argv[argv.index('classid')+1];rate=argv[argv.index('rate')+1]
                state['classes']=[{'kind':'htb','handle':classid,'bytes':0}]
                state['class_text']={'exit':0,'stdout':'class htb '+classid+' root rate '+rate+' ceil '+rate+'\n'}
            elif argv[1:3]==['qdisc','add']:
                state['qdiscs'].append({'kind':'fq_codel','handle':argv[argv.index('handle')+1],'parent':argv[argv.index('parent')+1]})
            elif argv[1:3]==['filter','add']:
                if fail:return {'exit':2,'stderr':'fixture missing flower support'}
                classid=argv[argv.index('classid')+1]
                state['filters']=[{'kind':'flower','protocol':'ip','pref':49151,'options':{'classid':classid,
                    'keys':{'ip_proto':'tcp','dst_ip':'49.235.168.27','dst_port':35943}}}]
            return {'exit':0,'stdout':''}
        def spawn(*args,**kwargs):
            self.assertNotIn('TC03_PSK',kwargs['env'])
            write_json(folder/'watcher_ready.json',{'pid':123})
            return child
        def waited(timeout):
            lease=json.loads((folder/'lease.json').read_text());result=auto_tc.cleanup(lease)
            write_json(folder/'watcher_result.json',result);child.poll.return_value=0
        child.wait.side_effect=waited
        return data,commands,command,spawn

    def test_actual_lease_code_applies_readbacks_checkpoints_and_restores_with_mocked_kernel(self):
        with tempfile.TemporaryDirectory() as td:
            folder=Path(td)/'lease';data,commands,command,spawn=self.lifecycle(folder)
            with patch('auto_tc.fcntl',Mock()),patch('auto_tc.os.geteuid',return_value=0,create=True),patch('auto_tc.owner_record',return_value={'owner_pid':1,'owner_ticks':'1','boot_id':'fixture'}),patch('auto_tc.observe',side_effect=lambda iface:copy.deepcopy(data[iface])),patch('auto_tc.command',side_effect=command),patch('auto_tc.subprocess.Popen',side_effect=spawn),patch('auto_tc.locked',side_effect=lambda _:contextlib.nullcontext()):
                with auto_tc.Lease(folder,self.plan,{i:defaults() for i in data}) as lease:
                    checks=lease.checkpoint('fixture_checkpoint');self.assertEqual(set(checks),{'5g','radio'})
            self.assertTrue(all(s==defaults() for s in data.values()))
            self.assertEqual(len([v for v in commands if v[1:3]==['qdisc','del']]),2)
            self.assertTrue(json.loads((folder/'cleanup.json').read_text())['restored'])


    def test_partial_tc_apply_failure_is_rolled_back_before_any_B_flow(self):
        with tempfile.TemporaryDirectory() as td:
            folder=Path(td)/'lease';data,commands,command,spawn=self.lifecycle(folder,fail=True)
            with patch('auto_tc.fcntl',Mock()),patch('auto_tc.os.geteuid',return_value=0,create=True),patch('auto_tc.owner_record',return_value={'owner_pid':1,'owner_ticks':'1','boot_id':'fixture'}),patch('auto_tc.observe',side_effect=lambda iface:copy.deepcopy(data[iface])),patch('auto_tc.command',side_effect=command),patch('auto_tc.subprocess.Popen',side_effect=spawn),patch('auto_tc.locked',side_effect=lambda _:contextlib.nullcontext()):
                with self.assertRaisesRegex(AutoPaused,'TC_APPLY_FAILED'):
                    with auto_tc.Lease(folder,self.plan,{i:defaults() for i in data}):self.fail('Must not enter business phase')
            self.assertTrue(all(s==defaults() for s in data.values()))
            self.assertTrue(json.loads((folder/'cleanup.json').read_text())['restored'])
            self.assertEqual(json.loads((folder/'apply_failure.json').read_text())['commands'][-1]['exit'],2)

class ControlledReportTests(unittest.TestCase):
    def test_controlled_pass_never_becomes_natural_pass_and_missing_targets_block_it(self):
        from report import analyze
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);c=cfg();write_json(root/'config.json',c)
            cloud=root/'cloud';cloud.mkdir();gateway=root/'gateway';gateway.mkdir()
            sessions={}
            for mode,rate in [('A',20),('B',10.8),('C',29)]:
                folder=root/mode;folder.mkdir();sr=observed(c,mode,rate);rr=sr.pop('receiver_result')
                sr.update(warnings=[],whole_case_interfaces=[])
                sr['path_and_counter_evidence']['marker_observed_interfaces']=[{'interface':iface,'delta_tx_bytes':1000,'delta_tx_packets':1} for iface in ('wwan0','eth1')]
                total=rr['window']['unique_bytes'];rr['window'].update(average_mbps=rate,bytes_conserved=True,
                    subwindows=[{'index':i,'start_ns':i*6_000_000_000,'end_ns':(i+1)*6_000_000_000,'unique_bytes':total//10,'mbps':rate} for i in range(10)])
                write_json(folder/'sender_result.json',sr);write_json(folder/'receiver_result.json',rr)
                (cloud/rr['session_id']).mkdir();(cloud/rr['session_id']/'frames.jsonl').touch()
                sessions[rr['session_id']]={'matched_tcp_payload_bytes':1000}
            write_json(gateway/'gateway.json',{'synthetic_test':True})
            write_json(gateway/'result.json',{'run_id':c['run_id'],'actual_uplink':'wwan0',
                'forwarding_proof':{'capture_drops':0,'signature_cache_overflow':0,'capture_error':None,'sessions':sessions}})
            for index,within in enumerate((True,False,None)):
                file=root/'auto_result.json'
                if file.exists():file.unlink()
                if within is not None:write_json(file,{'status':'COMPLETE','classification_verified':True,'cleanup_verified':True,
                    'radio_target_condition':{'within_frozen_target_band':within}})
                with patch('report.replay_frames',return_value={'verified':True}):
                    result=analyze(root,root/('report_'+str(index)),gateway,cloud)
                self.assertTrue(result['numeric_pass'])
                self.assertEqual(result['status'],'CONTROLLED_A_BASELINE_GROUP_PASS' if within else 'NOT_VERIFIED')
                self.assertFalse(result['formal_flight_acceptance'])



if __name__=='__main__':unittest.main()
