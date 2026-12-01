"""Exercise actual Tk widgets with synthetic receipts and no external processes."""
from pathlib import Path
import gc
import os
import tempfile
import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

from experiment_panel import Panel, UPLINK_LABELS, SWITCH_METHODS, live_command, load, round_kind
from experiment_panel_demo import Demo, save


def powershell_script(command):
    return Path(command[command.index('-File')+1])


def setUpModule():
    # Tk variables must be collected on the GUI thread, never by a demo worker.
    global _gc_was_enabled
    _gc_was_enabled=gc.isenabled()
    gc.collect()
    gc.disable()


def tearDownModule():
    gc.collect()
    if _gc_was_enabled:gc.enable()


class PanelFixture(unittest.TestCase):
    batch = False
    live = False

    def setUp(self):
        self.runs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = tk.Tk()
        self.root.withdraw()
        self.demo = Demo(self.runs,duration=.9,batch=self.batch)
        self.actions = []
        def backend(kind,action,rid,options,emit):
            self.actions.append((kind,action,rid,options))
            return self.demo(kind,action,rid,options,emit)
        self.panel = Panel(self.root,self.runs,backend,live=self.live,batch=self.batch)
        def destroy():
            self.root.update_idletasks()
            self.root.after_cancel(self.panel.tick_id)
            self.root.destroy()
        self.addCleanup(destroy)

    def until(self, check):
        until = time.monotonic()+7
        while time.monotonic()<until:
            self.root.update()
            if check():
                return
            time.sleep(.015)
        self.fail('Timed out waiting for the simulated UI: '+str(self.actions))


class PanelTests(PanelFixture):
    def test_natural_and_software_modes_arm_start_and_collect(self):
        panel = self.panel
        for mode in ('natural','software'):
            panel.sw_new.invoke()
            rid = panel.sw_id.get()
            self.assertRegex(rid, r'^tc04_\d{8}_\d{6}_[0-9a-f]{4}$')
            self.assertFalse((self.runs/rid).exists())
            self.assertTrue(panel.sw_status.instate(('disabled',)))
            self.assertIn('待准备',panel.sw_info.get())
            panel.sw_mode.set(mode)
            panel.refresh()
            panel.initial.set('radio')
            if mode=='software':
                self.assertTrue(panel.obs_choice.instate(('!disabled',)))
                self.assertEqual(panel.obs_choice.get(),'26')
                panel.obs_choice.set('1200')
            else:
                self.assertEqual(panel.obs_choice.get(),'80')
                panel.obs_choice.set('1200')
            panel.sw_arm.invoke()
            self.until(lambda:'disabled' not in panel.sw_start.state())
            self.assertEqual(panel.sw_id.get(),rid)
            prepare = next(item for item in self.actions if item[1:3]==('prepare',rid))
            self.assertEqual(prepare[3][:2],['-Mode',mode])
            if mode=='natural':
                self.assertEqual(prepare[3][-4:],['-ObserveSeconds','1200','-InitialPath','radio'])
            else:
                self.assertNotIn('-InitialPath',prepare[3])
                self.assertEqual(prepare[3][-2:],['-SoftwareSeconds','1200'])
                self.assertTrue(panel.obs_choice.instate(('disabled',)))
            panel.sw_start.invoke()
            self.until(lambda:not panel.jobs)
            self.until(lambda:self.demo.switch_states[rid]=='COMPLETED')
            panel.sw_status.invoke()
            self.until(lambda:not panel.jobs)
            panel.sw_report.invoke()
            self.assertEqual(panel.tabs.select(),str(panel.report_tab))
            self.until(lambda:'disabled' not in panel.report_generate.state())
            panel.report_generate.invoke()
            self.until(lambda:'disabled' not in panel.report_open.state())

    def test_flight_pause_resume_and_b_binds_to_the_selected_round(self):
        panel = self.panel
        panel.agg_new.invoke()
        rid = panel.agg_id.get()
        self.assertIn('disabled',panel.choices['B'].state())
        panel.agg_start.invoke()
        self.until(lambda:'disabled' not in panel.agg_pause.state())
        panel.agg_pause.invoke()
        self.until(lambda:not panel.jobs)
        self.assertIn('待续测',panel.agg_info.get())
        folder = self.runs/rid
        self.assertTrue(list(folder.glob('attempts/A_*/local_demo.log')))
        self.assertTrue(panel.load_group(folder))
        panel.agg_resume.invoke()
        self.until(lambda:'disabled' not in panel.choices['B'].state())
        self.assertIn(f'demo_{rid}_A',panel.baseline.get())
        self.assertIn('10.800 Mbps',panel.baseline.get())
        panel.agg_start.invoke()
        self.until(lambda:'disabled' not in panel.choices['C'].state())
        self.assertIn(('flight','flight-resume',rid,['-Mode','B']),self.actions)
        panel.agg_start.invoke()
        self.until(lambda:(folder/'completed_C.json').is_file() and not panel.jobs)
        self.assertIn('相对 A',panel.baseline.get())
        panel.agg_new.invoke()
        self.assertIn('disabled',panel.choices['B'].state())
        self.assertNotIn(rid,panel.baseline.get())

    def test_live_command_routes_to_existing_powershell_entry_points(self):
        self.assertIn('tc04_air_v1', ' '.join(live_command('switch','prepare','a',['-Mode','natural'])))
        command = live_command('flight','flight-resume','same_round',['-Mode','B'])
        self.assertIn('tc03_cloud_v1',' '.join(command))
        self.assertEqual(command[-6:],['-Action','flight-resume','-RunId','same_round','-Mode','B'])
        batch = live_command('flight','flight-resume','same_round',['-Mode','B'],batch=True)
        self.assertEqual(powershell_script(batch).name,'run_flight_batch.ps1')
        self.assertEqual(batch[-6:],command[-6:])
        switch = live_command('switch','status','s',[],batch=True)
        self.assertEqual(switch,live_command('switch','status','s',[]))
        for args in (command,batch,switch):
            self.assertEqual(args[args.index('-ExecutionPolicy')+1],'Bypass')
            self.assertLess(args.index('-ExecutionPolicy'),args.index('-File'))


class CredentialPanelTests(PanelFixture):
    live = True
    batch = True

    def setUp(self):
        self.credential_path = Path(self.enterContext(tempfile.TemporaryDirectory()))/'credential'
        self.enterContext(patch('experiment_panel.BOARD_CREDENTIAL',self.credential_path))
        self.enterContext(patch('experiment_panel.ACCOUNT_BOARD_CREDENTIAL',self.credential_path))
        self.enterContext(patch.dict(os.environ,{'RK3588_SSH_PASSWORD':''}))
        super().setUp()

    def test_missing_credentials_open_the_tab_and_preserve_the_round_for_retry(self):
        panel = self.panel
        self.enterContext(patch('experiment_panel.importlib.util.find_spec',return_value=True))
        panel.agg_new.invoke()
        run_id = panel.agg_id.get()
        panel.agg_start.invoke()
        self.assertEqual(panel.tabs.select(),str(panel.credential_tab))
        self.assertEqual(self.actions,[])
        panel.sw_new.invoke()
        switch_id = panel.sw_id.get()
        panel.sw_arm.invoke()
        self.assertFalse(panel.sw_watch)
        self.assertEqual(panel.sw_id.get(),switch_id)
        self.assertEqual(self.actions,[])

        def save_test_record(password, *, replace):
            self.assertEqual(password,'offline-fixture')
            self.assertFalse(replace)
            self.credential_path.touch()
            return 0

        with patch('experiment_panel.run_credential_command',side_effect=save_test_record):
            for entry in panel.credential_entries:
                self.assertEqual(entry.cget('show'),'*')
                entry.insert(0,'offline-fixture')
            panel.credential_save.invoke()
            self.until(lambda:not panel.jobs)
        self.assertTrue(all(not entry.get() for entry in panel.credential_entries))
        self.assertIn('已加密保存',panel.credential_info.get())
        self.assertNotIn('offline-fixture',panel.log.get('1.0','end'))
        panel.agg_start.invoke()
        self.until(lambda:not panel.jobs)
        self.assertIn(('flight','flight-start',run_id,['-Mode','A','-GatewayUplink','wwan0','-DeferReport']),self.actions)

    def test_missing_paramiko_preserves_the_round_and_points_to_setup(self):
        panel = self.panel
        self.credential_path.touch()
        panel.agg_new.invoke()
        run_id = panel.agg_id.get()
        with patch('experiment_panel.importlib.util.find_spec',return_value=None):
            panel.agg_start.invoke()
        self.assertEqual(panel.tabs.select(),str(panel.credential_tab))
        self.assertIn('setup_experiment_panel.cmd',panel.credential_info.get())
        self.assertEqual(panel.agg_id.get(),run_id)
        self.assertEqual(self.actions,[])

class BatchPanelTests(PanelFixture):
    batch = True

    def test_windows_choice_persists_when_round_is_reopened(self):
        panel = self.panel
        panel.agg_new.invoke()
        rid = panel.agg_id.get()
        folder = self.runs/rid
        self.assertTrue(panel.uplink_choice.instate(('readonly',)))
        panel.uplink_choice.current(1)
        panel.agg_start.invoke()
        self.until(lambda:(folder/'completed_A.json').exists() and not panel.jobs)
        self.assertEqual(self.actions[0],('flight','flight-start',rid,['-Mode','A','-GatewayUplink','eth0','-DeferReport']))
        self.assertEqual(load(folder/'config.json')['gateway_uplink'],'eth0')
        self.assertTrue(panel.uplink_choice.instate(('disabled',)))
        panel.agg_new.invoke()
        self.assertEqual(panel.agg_uplink.get(),UPLINK_LABELS['wwan0'])
        self.assertTrue(panel.load_group(folder))
        self.assertEqual(panel.agg_uplink.get(),UPLINK_LABELS['eth0'])
        panel.agg_start.invoke()
        self.until(lambda:(folder/'completed_B.json').exists() and not panel.jobs)
        self.assertIn(('flight','flight-resume',rid,['-Mode','B','-DeferReport']),self.actions)
        self.assertIn('B eth0',panel.baseline.get())
        panel.agg_start.invoke()
        self.until(lambda:(folder/'completed_C.json').exists() and not panel.jobs)
        self.assertIn(('flight','flight-resume',rid,['-Mode','C','-DeferReport']),self.actions)
        self.assertIn('C eth0',panel.baseline.get())
        self.assertFalse((folder/'latest_report.json').exists())
        self.assertFalse(any(action=='flight-collect' for _,action,_,_ in self.actions))
        panel.agg_report.invoke()
        self.assertEqual(panel.tabs.select(),str(panel.report_tab))
        panel.report_generate.invoke()
        self.until(lambda:(folder/'latest_report.json').exists() and not panel.jobs)
        self.assertIn(('flight','flight-collect',rid,['-ReportOnly']),self.actions)
        self.assertFalse(panel.report_open.instate(('disabled',)))
        self.assertFalse(panel.report_full.instate(('disabled',)))
        panel.report_full.invoke()
        self.until(lambda:(folder/'full_archive.json').is_file() and not panel.jobs)
        self.assertIn(('flight','flight-collect',rid,[]),self.actions)
        self.assertTrue(panel.report_full.instate(('disabled',)))

    def test_report_selection_does_not_change_current_experiment(self):
        panel = self.panel
        panel.agg_new.invoke()
        running_id = panel.agg_id.get()
        folder = self.runs/'existing_tc03'
        save(folder/'batch_flight_group.json',{'run_id':folder.name,'version':4})
        save(folder/'config.json',{})
        self.assertTrue(panel.load_group(folder,for_report=True))
        self.assertEqual(panel.agg_id.get(),running_id)
        self.assertEqual(panel.report_id.get(),folder.name)
        self.assertEqual(self.actions,[])

    def test_switch_page_picker_opens_a_prepared_v4_round_on_aggregation_page(self):
        panel = self.panel
        folder = self.runs/'tc03_flight_v4_fixture'
        save(folder/'batch_flight_group.json',{'run_id':folder.name,'version':4})
        save(folder/'config.json',{'warmup_s':10,'window_s':60,'gateway_uplink':'eth0'})
        save(self.runs/'diagnostic'/'plan.json',{'design':'admission'})
        panel.tabs.select(panel.tab_pages['switch'])
        panel.sw_load.invoke()
        popup = next(widget for widget in self.root.winfo_children() if isinstance(widget,tk.Toplevel))
        frame = popup.winfo_children()[0]
        tree = next(widget for widget in frame.winfo_children() if isinstance(widget,ttk.Treeview))
        self.assertEqual(tree.get_children(),(folder.name,))
        buttons = next(widget for widget in frame.winfo_children() if isinstance(widget,ttk.Frame))
        buttons.winfo_children()[0].invoke()
        self.assertEqual(panel.agg_id.get(),folder.name)
        self.assertEqual(panel.tabs.select(),str(panel.tab_pages['flight']))
        self.assertNotIn('disabled',panel.agg_resume.state())
        self.assertEqual(self.actions,[])

    def test_nested_round_selection_and_active_round_protection(self):
        panel = self.panel
        first,second = (self.runs/name for name in ('active_flight','pending_flight'))
        for folder in (first,second):
            save(folder/'batch_flight_group.json',{'run_id':folder.name,'version':4})
            save(folder/'config.json',{'warmup_s':10,'window_s':60})
        leaf = first/'deployment'/'release_test'
        leaf.mkdir(parents=True)
        self.assertTrue(panel.load_group(leaf))
        (first/'attempts'/'test_A').mkdir(parents=True)
        panel.refresh()
        with patch('experiment_panel.messagebox.showinfo') as info:
            self.assertFalse(panel.load_group(second))
            info.assert_called_once()
        self.assertEqual(panel.agg_id.get(),first.name)

    def test_candidate_switch_round_is_rejected_without_a_remote_action(self):
        folder = self.runs/'candidate_switch'
        save(folder/'plan.json',{'run_id':folder.name,'session':'simulation','policy_version':'candidate',
                                 'release':'/demo/tc04_flight_v2/releases/'+folder.name})
        with patch('experiment_panel.messagebox.showerror') as error:
            self.assertFalse(self.panel.load_group(folder))
            self.assertIn('tc04_flight_v2',error.call_args.args[1])
        self.assertEqual(self.actions,[])

    def test_round_list_sorts_experiment_timestamps_across_types(self):
        latest = self.runs/'tc03_batch_20261124_145628'
        middle = self.runs/'custom_switch'
        older = self.runs/'tc04_soft_distance_20261124_104430'
        save(latest/'batch_flight_group.json',{'run_id':latest.name,'version':4})
        save(latest/'config.json',{})
        for group in (middle,older):
            save(group/'plan.json',{'run_id':group.name,'session':'fixture',
                                    'release':'/demo/tc04_air_v1/releases/'+group.name,
                                    'prepared_at':'2026-11-24T12:00:00'})
        os.utime(latest,(100,100))
        os.utime(older,None)
        self.panel.sw_load.invoke()
        popup = next(widget for widget in self.root.winfo_children() if isinstance(widget,tk.Toplevel))
        tree = next(widget for widget in popup.winfo_children()[0].winfo_children() if isinstance(widget,ttk.Treeview))
        self.assertEqual(tree.get_children(),(latest.name,middle.name,older.name))
        self.assertEqual(tree.selection(),(latest.name,))
        popup.destroy()


class AdvancedSwitchPanelTests(PanelFixture):
    def test_both_advanced_scenarios_prepare_start_and_report(self):
        panel=self.panel
        for mode in ('software','natural'):
            panel.sw_new.invoke()
            panel.sw_method.set(SWITCH_METHODS['advanced'])
            panel.change_switch_method()
            panel.sw_heartbeat.set('10 ms')
            panel.sw_mode.set(mode)
            panel.observation.set('600')
            panel.software_duration.set('1200')
            panel.sw_arm.invoke()
            self.until(lambda:not panel.jobs and panel.sw_start.instate(('!disabled',)))
            rid=panel.sw_id.get();group=self.runs/rid
            self.assertEqual(load(group/'plan.json')['policy_version'],'tc04-rolling-v1')
            self.assertTrue(panel.sw_method_choice.instate(('disabled',)))
            self.assertTrue(panel.sw_hb_choice.instate(('disabled',)))
            prepare=next(o for k,a,r,o in self.actions if a=='prepare' and r==rid)
            self.assertEqual(prepare[prepare.index('-SwitchMethod')+1],'advanced')
            self.assertTrue(prepare[prepare.index('-PolicyConfig')+1].endswith('rolling_10ms.json'))
            if mode=='natural':
                self.assertEqual(prepare[prepare.index('-ObserveSeconds')+1],'600')
            else:
                self.assertEqual(prepare[prepare.index('-SoftwareSeconds')+1],'1200')
                self.assertEqual(load(group/'plan.json')['software_seconds'],1200)
            panel.sw_start.invoke()
            self.until(lambda:not panel.jobs)
            self.until(lambda:self.demo.switch_states[rid]=='COMPLETED')
            panel.sw_status.invoke();self.until(lambda:not panel.jobs)
            panel.sw_report.invoke();panel.refresh()
            self.assertIn('进阶版',panel.report_info.get())
            panel.report_generate.invoke()
            self.until(lambda:panel.report_open.instate(('!disabled',)))
            collect=next(o for k,a,r,o in self.actions if a=='collect' and r==rid)
            self.assertEqual(collect,['-SwitchMethod','advanced'])

    def test_load_known_advanced_round_restores_frozen_method_and_profile(self):
        group=self.runs/'advanced_existing'
        save(group/'plan.json',{'run_id':group.name,'session':'S','policy_version':'tc04-rolling-v1',
             'release':'/demo/tc04_flight_v2/releases/'+group.name,'event_mode':'natural','observe_seconds':600})
        save(group/'client_config.json',{'health_policy':{'heartbeat_period_ms':10}})
        self.assertEqual(round_kind(group,self.panel.flight_marker),'switch')
        self.assertTrue(self.panel.load_group(group))
        self.until(lambda:not self.panel.jobs)
        self.assertEqual(self.panel.sw_method.get(),SWITCH_METHODS['advanced'])
        self.assertEqual(self.panel.sw_heartbeat.get(),'10 ms')
        self.assertEqual(self.panel.observation.get(),'600')
        self.assertTrue(self.panel.sw_method_choice.instate(('disabled',)))
        self.assertIn(('switch','status',group.name,['-SwitchMethod','advanced']),self.actions)
        self.panel.sw_new.invoke()
        self.assertNotEqual(self.panel.sw_id.get(),group.name)
        self.assertFalse((self.runs/self.panel.sw_id.get()).exists())
        self.assertTrue(self.panel.sw_method_choice.instate(('readonly',)))

    def test_report_routes_by_report_round_not_current_method(self):
        advanced=self.runs/'advanced_report'
        classic=self.runs/'classic_report'
        save(advanced/'plan.json',{'run_id':advanced.name,'session':'S','policy_version':'tc04-rolling-v1',
                                 'release':'/demo/tc04_flight_v2/releases/'+advanced.name})
        save(classic/'plan.json',{'run_id':classic.name,'session':'S','release':'/demo/tc04_air_v1/releases/'+classic.name})
        for group in (advanced,classic):
            save(group/'control/action_1_status/result.json',{'client':{'last':{'state':'COMPLETED'}},'peer':{'last':{'state':'COMPLETED'}}})
        self.panel.sw_method.set(SWITCH_METHODS['classic'])
        self.panel.select_report(advanced,'switch');self.panel.report_generate.invoke()
        self.until(lambda:not self.panel.jobs)
        self.assertIn(('switch','collect',advanced.name,['-SwitchMethod','advanced']),self.actions)
        self.panel.sw_method.set(SWITCH_METHODS['advanced'])
        self.panel.select_report(classic,'switch');self.panel.report_generate.invoke()
        self.until(lambda:not self.panel.jobs)
        self.assertIn(('switch','collect',classic.name,[]),self.actions)

    def test_version_controls_cannot_change_an_armed_round(self):
        panel=self.panel
        panel.sw_method.set(SWITCH_METHODS['advanced'])
        panel.sw_arm.invoke()
        self.until(lambda:not panel.jobs and panel.sw_start.instate(('!disabled',)))
        rid=panel.sw_id.get()
        self.assertTrue(panel.sw_method_choice.instate(('disabled',)))
        self.assertTrue(panel.sw_new.instate(('disabled',)))
        panel.sw_new.invoke()
        self.assertEqual(panel.sw_id.get(),rid)

    def test_command_routing_and_unknown_version_protection(self):
        with patch('experiment_panel.RUNS',self.runs):
            cmd=live_command('switch','prepare','new_advanced',['-SwitchMethod','advanced','-Mode','software'])
            self.assertEqual(powershell_script(cmd).parent.name,'tc04_flight_v2')
            self.assertNotIn('-SwitchMethod',cmd)
            group=self.runs/'advanced_frozen'
            save(group/'plan.json',{'run_id':group.name,'session':'S','policy_version':'tc04-rolling-v1',
                                   'release':'/demo/tc04_flight_v2/releases/'+group.name,'event_mode':'natural'})
            collect=live_command('switch','collect',group.name,[])
            self.assertEqual(powershell_script(collect).parts[-2:],('tc04_flight_v2','flight_tools.ps1'))
            self.assertNotIn('-Preferred',collect)
            self.assertEqual(powershell_script(live_command('switch','status',group.name,[])).parent.name,'tc04_flight_v2')
            with self.assertRaisesRegex(ValueError,'不一致'):
                live_command('switch','start',group.name,['-SwitchMethod','classic'])
            save(group/'plan.json',{'run_id':group.name,'policy_version':'future_unknown',
                                   'release':'/demo/tc04_flight_v2/releases/'+group.name})
            with self.assertRaisesRegex(ValueError,'未识别'):
                live_command('switch','start',group.name,[])

    def test_software_and_legacy_collection_choose_correct_controller(self):
        with patch('experiment_panel.RUNS',self.runs):
            for name,release,policy in (('software','tc04_flight_v2','tc04-rolling-v1'),('historical','tc04_flight_v1',None)):
                group=self.runs/name
                plan={'run_id':name,'session':'S','release':'/demo/'+release+'/releases/'+name,'event_mode':'software' if policy else 'natural'}
                if policy:plan['policy_version']=policy
                save(group/'plan.json',plan)
                cmd=live_command('switch','collect',name,[])
                script = powershell_script(cmd)
                self.assertEqual(script.parent.name,release)
                self.assertEqual(script.name,'run_local.ps1' if policy else 'flight_tools.ps1')

    def test_classic_and_advanced_share_the_same_natural_duration_range(self):
        self.panel.observation.set('1200')
        self.panel.sw_heartbeat.set('10 ms')
        self.panel.sw_method.set(SWITCH_METHODS['classic'])
        self.panel.change_switch_method()
        self.assertEqual(self.panel.observation.get(),'1200')
        self.assertEqual(self.panel.sw_heartbeat.get(),'20 ms')

    def test_software_duration_is_validated_and_restored_from_saved_round(self):
        panel = self.panel
        panel.sw_choices[1].invoke()
        panel.obs_choice.set('1201')
        with patch('experiment_panel.messagebox.showerror') as error:
            panel.sw_arm.invoke()
        error.assert_called_once()
        self.assertEqual(self.actions, [])

        group = self.runs/'software_saved'
        save(group/'plan.json',{'run_id':group.name,'session':'S','event_mode':'software','software_seconds':70,
                                 'release':'/demo/tc04_air_v1/releases/'+group.name})
        self.assertTrue(panel.load_group(group))
        self.until(lambda:not panel.jobs)
        self.assertEqual(panel.obs_choice.get(),'70')
        self.assertTrue(panel.obs_choice.instate(('disabled',)))
