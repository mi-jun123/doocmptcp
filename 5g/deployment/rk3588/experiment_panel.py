"""Windows console for the TC04 and TC03 control scripts."""
import argparse
import csv
from datetime import datetime
from functools import lru_cache, partial
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RUNS = ROOT/'experiments/new_runs/rk3588'
BOARD_CREDENTIAL = ROOT/'.local/rk3588_credentials.md'
ACCOUNT_BOARD_CREDENTIAL = (Path(os.environ['LOCALAPPDATA'])/'RK3588-Lab/board_credentials.md'
                            if os.environ.get('LOCALAPPDATA') else BOARD_CREDENTIAL)
MODES = ('A', 'B', 'C')
UPLINK_LABELS = {'wwan0':'201 自身 5G（wwan0）', 'eth0':'经 Windows 上云（eth0）'}
ROUND_LABELS = {'switch':'切换 TC04','flight':'聚合 TC03'}
SWITCH_METHODS = {'classic':'经典版', 'advanced':'进阶版（候选）'}
SWITCH_SCRIPTS = {'classic':HERE/'tc04_air_v1/run_local.ps1',
                  'advanced':HERE/'tc04_flight_v2/run_local.ps1',
                  'flight_legacy':HERE/'tc04_flight_v1/run_local.ps1'}
TERMINAL = {'COMPLETED', 'WAIT_EXPIRED', 'CANCELLED_BEFORE_START', 'STOPPED_BEFORE_START',
            'INTERRUPTED_AFTER_START', 'EXECUTION_TIMEOUT', 'WORKER_FAILED', 'AGENT_ERROR', 'ERROR'}
SCRIPTS = {'switch': HERE/'tc04_air_v1/run_local.ps1', 'flight': HERE/'tc03_cloud_v1/run_local.ps1'}


def load(path):
    try:
        result = json.loads(path.read_text(encoding='utf-8-sig'))
        return result if isinstance(result,dict) else {}
    except (OSError, ValueError):
        return {}


def inside(root, relative):
    if not relative:
        return None
    path = (root/relative).resolve()
    return path if path.is_relative_to(root.resolve()) and path.is_dir() else None


def plan_switch_method(plan):
    release = plan.get('release','')
    if not isinstance(release,str):
        return None
    location = release.split('/')[-3:-1]
    if location == ['tc04_flight_v2','releases']:
        return 'advanced' if plan.get('policy_version') == 'tc04-rolling-v1' else None
    if plan.get('policy_version'):
        return None
    return {('tc04_air_v1','releases'):'classic',
            ('tc04_flight_v1','releases'):'flight_legacy'}.get(tuple(location))


def switch_label(group):
    method = plan_switch_method(load(group/'plan.json'))
    return '切换 TC04 · '+('进阶版' if method=='advanced' else '经典版·历史飞行' if method=='flight_legacy' else '经典版')


def round_kind(group, flight_marker):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',group.name):
        return None
    marker = load(group/flight_marker)
    if len(group.name)<=45 and marker.get('run_id')==group.name and (group/'config.json').is_file():
        return 'flight'
    plan = load(group/'plan.json')
    if plan.get('run_id')==group.name and plan.get('session') and plan_switch_method(plan):
        return 'switch'
    return None


def round_time(group, kind, flight_marker):
    stamp = re.search(r'(?:^|_)(\d{8}_\d{6})(?=_|$)',group.name)
    if stamp:
        try:
            return datetime.strptime(stamp[1],'%Y%m%d_%H%M%S')
        except ValueError:
            pass
    marker = group/('plan.json' if kind=='switch' else flight_marker)
    recorded = load(marker).get('prepared_at')
    if isinstance(recorded,str):
        try:
            created = datetime.fromisoformat(recorded.replace('Z','+00:00'))
            return created.astimezone().replace(tzinfo=None) if created.tzinfo else created
        except ValueError:
            pass
    return datetime.fromtimestamp(marker.stat().st_mtime)


def latest_switch_status(group):
    files = sorted(group.glob('control/action_*_status/result.json'))
    return load(files[-1]) if files else {}


def flight_state(group):
    completed = {}
    for mode in MODES:
        receipt = load(group/f'completed_{mode}.json')
        if receipt.get('mode') != mode:
            break
        completed[mode] = receipt
    attempts = [path for path in (group/'attempts').glob('*') if path.is_dir()]
    pending = any(not (path/'settled.json').is_file() for path in attempts)
    retried = {load(path/'attempt.json').get('mode') for path in attempts
               if load(path/'settled.json').get('state') in ('INCOMPLETE','DEPLOYMENT_INCOMPLETE')}
    return completed, pending, MODES[len(completed)] if len(completed) < len(MODES) else None, retried


@lru_cache(maxsize=12)
def switch_result(dataset):
    if not dataset:
        return ''
    analysis = dataset/'analysis'
    summary = load(analysis/'summary.json')
    if summary.get('simulation'):
        return '已生成离线演练报告。'
    if summary.get('event_mode') == 'natural':
        elapsed = natural_duration(dataset/'raw/client/events.jsonl')
        duration = f'{elapsed:.3f} 秒' if elapsed is not None else '—'
        return (f'自然观测 {summary.get("observation_status", "—")}   ·   有效时长 {duration}   ·   '
                f'失联事件 {summary.get("natural_events", "—")}   ·   切换 {summary.get("switches", "—")}')
    rows = []
    try:
        with (analysis/'events.csv').open(encoding='utf-8-sig', newline='') as source:
            for row in csv.DictReader(source):
                direction = {'5g_to_radio':'5G→电台','radio_to_5g':'电台→5G'}.get(row['direction'],row['direction'])
                rows.append(f'{direction} [{row["delay_lower_ms"] or "—"}, {row["delay_upper_ms"] or "—"}] ms'
                            f'  五包 {row["stable_five"]}  复位 {row["reset_complete"]}')
    except (OSError, KeyError):
        pass
    return '   ·   '.join([summary.get('communication_status',''), *rows]).strip(' ·')


def natural_duration(path):
    start = None
    try:
        with path.open(encoding='utf-8-sig') as source:
            for line in source:
                if 'observation_begin' not in line and '"stop"' not in line:
                    continue
                event = json.loads(line)
                if event['kind'] == 'observation_begin':
                    start = event
                elif event['kind'] == 'stop' and start and event['boot_id'] == start['boot_id']:
                    delta = event['t_ns']-start['t_ns']
                    return delta/1e9 if delta >= 0 else None
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def powershell_prefix(script):
    shell = Path(os.environ.get('SystemRoot', 'C:/Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'
    # Use a process-only policy for the bundled scripts. Managed group policies retain precedence.
    return [str(shell), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(script)]


def powershell_environment():
    env = dict(os.environ)
    # Let Windows PowerShell find its own built-in modules when launched from PowerShell 7.
    env.pop('PSMODULEPATH', None)
    return env


def board_credential_file():
    return ACCOUNT_BOARD_CREDENTIAL if ACCOUNT_BOARD_CREDENTIAL.is_file() else BOARD_CREDENTIAL


def run_credential_command(password=None, *, replace=False, import_from=None):
    command = powershell_prefix(HERE/'init_board_credential.ps1')
    command.append('-Check' if password is None else '-FromStdin')
    if import_from is not None:
        command.extend(('-CredentialPath',str(import_from)))
    result = subprocess.run(command, cwd=ROOT, env=powershell_environment(),
                            input=None if password is None else (password+'\n').encode('utf-8'),
                            stdout=subprocess.DEVNULL if password is None else subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=10,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode or (password is None and import_from is None):
        return result.returncode
    if import_from is not None:
        lines = import_from.read_text(encoding='utf-8-sig').splitlines()
        encrypted = next((line.encode('ascii') for line in lines if line.startswith('DPAPI: ')),b'')
    else:
        encrypted = result.stdout.strip()
    if not re.fullmatch(rb'DPAPI: [0-9a-fA-F]+', encrypted):
        return 1
    ACCOUNT_BOARD_CREDENTIAL.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=ACCOUNT_BOARD_CREDENTIAL.parent, prefix='.credential-', suffix='.tmp', delete=False)
    candidate = Path(stream.name)
    try:
        with stream:
            stream.write(encrypted+b'\r\n')
        if replace:
            candidate.replace(ACCOUNT_BOARD_CREDENTIAL)
        else:
            candidate.rename(ACCOUNT_BOARD_CREDENTIAL)
    finally:
        candidate.unlink(missing_ok=True)
    return 0


def live_command(kind, action, run_id, options, *, batch=False):
    limit = 45 if kind=='flight' else 60
    if not re.fullmatch(r'[A-Za-z0-9_-]+',run_id) or len(run_id)>limit:
        raise ValueError('实验编号无效')
    options = list(options)
    method = None
    if kind=='switch':
        if options.count('-SwitchMethod')>1:
            raise ValueError('切换版本参数重复')
        if '-SwitchMethod' in options:
            pos=options.index('-SwitchMethod')
            if pos+1>=len(options):raise ValueError('切换版本缺失')
            method=options.pop(pos+1);options.pop(pos)
            if method not in SWITCH_SCRIPTS:raise ValueError('未知切换版本')
        frozen_path=RUNS/run_id/'plan.json'
        if frozen_path.is_file():
            plan=load(frozen_path);frozen=plan_switch_method(plan)
            if not frozen or plan.get('run_id')!=run_id:
                raise ValueError('轮次版本未识别，禁止猜测控制入口')
            if method and method!=frozen:
                raise ValueError('切换版本与本轮冻结配置不一致')
            method=frozen
        method=method or 'classic'
        script=SWITCH_SCRIPTS[method]
        if action=='collect' and method in ('advanced','flight_legacy'):
            if load(frozen_path).get('event_mode')=='natural':
                script=script.with_name('flight_tools.ps1')
    else:
        script = HERE/'run_flight_batch.ps1' if batch else SCRIPTS[kind]
    return [*powershell_prefix(script), '-Action', action,
            '-RunId', run_id, *(['-Preferred', 'radio'] if kind=='switch' and script.name=='run_local.ps1' else []), *options]


def live_run(kind, action, run_id, options, emit, *, batch=False):
    env = powershell_environment()
    env.update(RK3588_SSH_ENTRY='201', RK3588_PYTHON=sys.executable)
    env['PATH']=str(Path(sys.executable).parent)+os.pathsep+env.get('PATH','')
    policy_rejected = False
    with subprocess.Popen(live_command(kind, action, run_id, options, batch=batch), cwd=ROOT, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
        for raw in process.stdout:
            try:
                line = raw.decode('utf-8')
            except UnicodeDecodeError:
                line = raw.decode('oem', errors='replace')
            if 'PSSecurityException' in line or 'about_Execution_Policies' in line:
                policy_rejected = True
            emit(line.rstrip())
        code = process.wait()
    if code and policy_rejected:
        emit('Windows 拦截了控制脚本。请检查 PowerShell 执行策略或联系设备管理员。')
    return code


class Panel:
    def __init__(self, root, runs, backend, live=False, *, batch=False):
        self.root, self.runs, self.backend, self.live = root, runs, backend, live
        self.batch = batch
        self.flight_marker = 'batch_flight_group.json' if batch else 'flight_group.json'
        self.jobs = set()
        self.events = queue.Queue()
        self.sw_id = tk.StringVar()
        self.agg_id = tk.StringVar()
        self.sw_sender = tk.StringVar(value='206')
        self.agg_sender = tk.StringVar(value='206')
        self.report_id = tk.StringVar()
        self.report_info = tk.StringVar(value='请选择切换或聚合轮次。')
        self.report_selection = None
        self.sw_mode = tk.StringVar(value='natural')
        self.sw_method = tk.StringVar(value=SWITCH_METHODS['classic'])
        self.sw_heartbeat = tk.StringVar(value='20 ms')
        self.sw_method_info = tk.StringVar()
        self.initial = tk.StringVar(value='5g')
        self.stage = tk.StringVar(value='A')
        self.agg_uplink = tk.StringVar(value=UPLINK_LABELS['wwan0'])
        self.observation = tk.StringVar(value='80')
        self.software_duration = tk.StringVar(value='26')
        self.sw_info = tk.StringVar()
        self.sw_result = tk.StringVar()
        self.agg_info = tk.StringVar()
        self.baseline = tk.StringVar()
        self.timing = tk.StringVar()
        self.sw_watch = False
        self.next_poll = 0
        self.build()
        self.refresh()
        self.tick_id = self.root.after(100, self.tick)

    def build(self):
        mode = '实测 · 整轮回传' if self.batch else '实测' if self.live else '离线演练'
        self.root.title('双链路试验控制台 - ' + mode)
        self.root.geometry('970x700')
        self.root.minsize(760, 620)
        self.root.configure(bg='#edf2f7')
        style = ttk.Style()
        style.theme_use('clam')
        style.configure('.', font=('Microsoft YaHei UI', 10))
        style.configure('TFrame', background='#edf2f7')
        style.configure('TLabel', background='#edf2f7', foreground='#182b40')
        style.configure('TRadiobutton', background='#edf2f7')
        style.configure('Title.TLabel', font=('Microsoft YaHei UI', 20, 'bold'))
        style.configure('Status.TLabel', padding=(10, 8), background='#dceaf4')
        style.configure('TButton', padding=(12, 7))
        style.configure('TNotebook.Tab', padding=(20, 8))
        shell = ttk.Frame(self.root, padding=18)
        shell.pack(fill='both', expand=True)
        ttk.Label(shell, text='双链路试验控制台', style='Title.TLabel').pack(anchor='w')
        ttk.Label(shell, text='设备控制 · 按钮会调用现场脚本' if self.live
                  else '本地演练 · 模拟回执与独立临时目录').pack(anchor='w', pady=(3, 12))
        self.tabs = ttk.Notebook(shell)
        self.tabs.pack(fill='x')
        sw, agg = ttk.Frame(self.tabs, padding=14), ttk.Frame(self.tabs, padding=14)
        self.tab_pages = {'switch':sw,'flight':agg}
        self.tabs.add(sw, text='切换实验  TC04')
        self.tabs.add(agg, text='聚合实验  TC03')
        self.report_tab = ttk.Frame(self.tabs,padding=14)
        self.tabs.add(self.report_tab,text='报告与回收')
        self.sw_load = self.run_header(sw, self.sw_id)
        versions = self.row(sw)
        ttk.Label(versions,text='测试方法').pack(side='left',padx=(0,6))
        self.sw_method_choice = ttk.Combobox(versions,textvariable=self.sw_method,
                                             values=list(SWITCH_METHODS.values()),width=17,state='readonly')
        self.sw_method_choice.pack(side='left',padx=(0,12))
        self.sw_method_choice.bind('<<ComboboxSelected>>',lambda _:self.change_switch_method())
        ttk.Label(versions,text='进阶版心跳').pack(side='left',padx=(0,6))
        self.sw_hb_choice = ttk.Combobox(versions,textvariable=self.sw_heartbeat,values=('20 ms','10 ms'),width=7,state='disabled')
        self.sw_hb_choice.pack(side='left',padx=(0,12))
        self.sw_new = self.button(versions,'新建轮次',self.new_switch_round)
        ttk.Label(versions,text='发送端').pack(side='left',padx=(8,6))
        self.sw_sender_choice=ttk.Combobox(versions,textvariable=self.sw_sender,values=('206','213'),width=5)
        self.sw_sender_choice.pack(side='left')
        ttk.Label(sw,textvariable=self.sw_method_info,wraplength=840).pack(anchor='w',pady=(0,3))
        modes = self.row(sw)
        self.sw_choices = []
        for value, text in [('natural','自然衰变'),('software','软件中断（双向）')]:
            choice = ttk.Radiobutton(modes, text=text, value=value, variable=self.sw_mode, command=self.refresh)
            choice.pack(side='left', padx=(0, 16))
            self.sw_choices.append(choice)
        params = self.row(sw)
        ttk.Label(params, text='自然衰变初始主路').pack(side='left', padx=(0, 6))
        self.initial_choice = ttk.Combobox(params, textvariable=self.initial, values=('5g','radio'), width=7)
        self.initial_choice.pack(side='left', padx=(0, 18))
        ttk.Label(params, text='运行上限（秒，含预热）').pack(side='left', padx=(0, 6))
        self.obs_choice = ttk.Combobox(params, textvariable=self.observation, width=7)
        self.obs_choice.pack(side='left')
        self.duration_range = ttk.Label(params)
        self.duration_range.pack(side='left', padx=8)
        ttk.Label(sw, textvariable=self.sw_info, style='Status.TLabel').pack(fill='x', pady=5)
        ttk.Label(sw, textvariable=self.sw_result, wraplength=720).pack(anchor='w')
        controls = self.row(sw)
        self.sw_arm = self.button(controls, '准备并待命', self.arm_switch)
        self.sw_start = self.button(controls, '开始切换', lambda:self.switch_run('start', 'status'))
        self.sw_stop = self.button(controls, '停止', lambda:self.switch_run('cancel', 'status'))
        self.sw_status = self.button(controls, '查询状态', lambda:self.switch_run('status'))
        self.sw_report = self.button(controls, '本轮报告与回收', lambda:self.select_report(self.group('switch'),'switch'))

        self.agg_load = self.run_header(agg, self.agg_id)
        if self.batch:
            uplink = self.row(agg)
            ttk.Label(uplink,text='201 上云出口（B、C）').pack(side='left',padx=(0,10))
            self.uplink_choice = ttk.Combobox(uplink,textvariable=self.agg_uplink,
                                             values=list(UPLINK_LABELS.values()),width=27,state='disabled')
            self.uplink_choice.pack(side='left')
            ttk.Label(uplink,text='发送端').pack(side='left',padx=(16,6))
            self.agg_sender_choice=ttk.Combobox(uplink,textvariable=self.agg_sender,values=('206','213'),width=5)
            self.agg_sender_choice.pack(side='left')
        selectors = self.row(agg)
        self.choices = {}
        for mode, label in zip(MODES, ('单 5G', '单电台', '双路聚合')):
            choice = ttk.Radiobutton(selectors, text=f'{mode}  {label}', value=mode, variable=self.stage)
            choice.pack(side='left', padx=(0, 16))
            self.choices[mode] = choice
        ttk.Label(agg, textvariable=self.timing).pack(anchor='w', pady=2)
        ttk.Label(agg, textvariable=self.agg_info, style='Status.TLabel').pack(fill='x', pady=5)
        ttk.Label(agg, textvariable=self.baseline, wraplength=840).pack(anchor='w')
        controls = self.row(agg)
        self.agg_new = self.button(controls, '新建轮次', lambda:self.set_id('flight'))
        self.agg_start = self.button(controls, '开始所选模式', self.start_flight)
        self.agg_pause = self.button(controls, '暂停并回收', lambda:self.flight_run('pause'))
        self.agg_resume = self.button(controls, '续测', lambda:self.flight_run('resume'))
        controls = self.row(agg)
        self.agg_status = self.button(controls, '查询状态', lambda:self.flight_run('status'))
        self.agg_report = self.button(controls, '本轮报告与回收', lambda:self.select_report(self.group('flight'),'flight'))

        row = self.row(self.report_tab)
        ttk.Label(row,text='报告轮次').pack(side='left',padx=(0,8))
        ttk.Entry(row,textvariable=self.report_id,width=44,state='readonly').pack(side='left',padx=(0,10))
        self.report_load = self.button(row,'选择轮次',lambda:self.choose_group(for_report=True))
        ttk.Label(self.report_tab,textvariable=self.report_info,style='Status.TLabel').pack(fill='x',pady=5)
        controls = self.row(self.report_tab)
        self.report_generate = self.button(controls,'回收并生成报告',self.generate_report)
        self.report_open = self.button(controls,'打开报告',self.open_report)
        if self.batch:
            self.report_full = self.button(controls,'下载完整云端日志',lambda:self.generate_report(full=True))

        if self.live:
            self.build_credentials()

        ttk.Label(shell, text='操作回执').pack(anchor='w', pady=(12, 4))
        logbox = ttk.Frame(shell)
        logbox.pack(fill='both', expand=True)
        self.log = tk.Text(logbox, state='disabled', height=9, wrap='word', borderwidth=0, padx=12, pady=8,
                           background='#182b40', foreground='#edf6fc', font=('Microsoft YaHei UI', 10))
        bar = ttk.Scrollbar(logbox, orient='vertical', command=self.log.yview)
        self.log.configure(yscrollcommand=bar.set)
        self.log.pack(side='left', fill='both', expand=True)
        bar.pack(side='right', fill='y')
        self.root.protocol('WM_DELETE_WINDOW', self.close)

    def build_credentials(self):
        self.credential_tab = ttk.Frame(self.tabs, padding=14)
        self.tabs.add(self.credential_tab, text='SSH 凭据')
        ttk.Label(self.credential_tab, text='板卡 SSH 账号  firefly（201、206、213）').pack(anchor='w')
        ttk.Label(self.credential_tab, text='密码保存在当前 Windows 账号下，供聚合和切换共同使用。').pack(anchor='w', pady=(2, 4))
        self.credential_info = tk.StringVar(value='本地凭据已保存，可点击检查。' if board_credential_file().is_file()
                                           else '本地凭据尚未录入。')
        ttk.Label(self.credential_tab, textvariable=self.credential_info, style='Status.TLabel').pack(fill='x', pady=5)
        if os.environ.get('RK3588_SSH_PASSWORD'):
            ttk.Label(self.credential_tab, text='当前面板优先使用启动环境中设置的 SSH 密码。').pack(anchor='w')
        self.credential_entries = []
        for label in ('SSH 密码', '确认密码'):
            row = self.row(self.credential_tab)
            ttk.Label(row, text=label, width=12).pack(side='left')
            entry = ttk.Entry(row, width=32, show='*')
            entry.pack(side='left')
            self.credential_entries.append(entry)
        controls = self.row(self.credential_tab)
        self.credential_save = self.button(controls, '保存到本机', lambda:self.manage_credential(save=True))
        self.credential_check = self.button(controls, '检查本机凭据', self.manage_credential)
        self.credential_import = self.button(controls, '从旧安装导入', lambda:self.manage_credential(import_old=True))
        ttk.Label(self.credential_tab, text='缺少 SSH 组件时，请退出控制台并双击 setup_experiment_panel.cmd。').pack(anchor='w', pady=(2, 0))

    def manage_credential(self, *, save=False, import_old=False):
        if self.jobs:
            return
        password = None
        replace = False
        source = None
        if import_old:
            previous = filedialog.askdirectory(title='选择原控制台的解压根目录', parent=self.root)
            if not previous:
                return
            source = Path(previous)/'.local/rk3588_credentials.md'
        if save:
            password, confirmed = (entry.get() for entry in self.credential_entries)
            if not password or password != confirmed or any(char in password for char in '\r\n\0'):
                self.credential_info.set('请在两栏输入相同的非空 SSH 密码。')
                return
        if save or import_old:
            replace = ACCOUNT_BOARD_CREDENTIAL.is_file()
            if board_credential_file().is_file() and not messagebox.askyesno(
                    '更新本机凭据', '用本次提交的凭据更新当前 Windows 账号的记录？', parent=self.root):
                return
        if save:
            for entry in self.credential_entries:
                entry.delete(0, 'end')
        self.jobs.add('credential')
        self.credential_info.set('正在保存本机凭据…' if save or import_old else '正在检查本机凭据…')
        self.refresh()

        def worker():
            try:
                options = {'import_from':source} if import_old else {}
                code = run_credential_command(password, replace=replace, **options)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                code = 1
            self.events.put(('credential', ('save' if save or import_old else 'check', code)))
            self.events.put(('credential', None))

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def row(parent):
        row = ttk.Frame(parent)
        row.pack(fill='x', pady=4)
        return row

    @staticmethod
    def button(parent, label, command):
        button = ttk.Button(parent, text=label, command=command)
        button.pack(side='left', padx=(0, 6))
        return button

    def run_header(self, parent, variable):
        row = self.row(parent)
        ttk.Label(row, text='当前轮次').pack(side='left', padx=(0, 8))
        entry = ttk.Entry(row, textvariable=variable, width=38, state='readonly')
        entry.pack(side='left', padx=(0, 10))
        return self.button(row, '打开已有轮次', self.choose_group)

    def group(self, kind):
        run_id = (self.sw_id if kind == 'switch' else self.agg_id).get()
        return self.runs/run_id if run_id else None

    def choose_group(self, *, for_report=False):
        root = self.runs.resolve()
        directories = [path for path in root.iterdir() if path.is_dir() and path.resolve().parent==root] if root.is_dir() else []
        choices = {path.name:(path,kind) for path in directories if (kind:=round_kind(path,self.flight_marker))}
        if not choices:
            messagebox.showinfo('没有可打开的轮次',f'当前数据目录还没有可由本面板打开的轮次。\n\n{root}',parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title('打开已有轮次')
        dialog.transient(self.root)
        panel = ttk.Frame(dialog,padding=14)
        panel.pack(fill='both',expand=True)
        records = ttk.Treeview(panel,columns=('id','kind'),show='headings',height=10,selectmode='browse')
        records.heading('id',text='轮次编号')
        records.heading('kind',text='实验类型')
        records.column('id',width=420)
        records.column('kind',width=170)
        bar = ttk.Scrollbar(panel,orient='vertical',command=records.yview)
        records.configure(yscrollcommand=bar.set)
        records.grid(row=0,column=0,sticky='nsew')
        bar.grid(row=0,column=1,sticky='ns')
        panel.columnconfigure(0,weight=1)
        panel.rowconfigure(0,weight=1)
        def sort_key(item):
            name,(path,kind) = item
            return round_time(path,kind,self.flight_marker),name

        for name,(path,kind) in sorted(choices.items(),key=sort_key,reverse=True):
            records.insert('','end',iid=name,values=(name,switch_label(path) if kind=='switch' else ROUND_LABELS[kind]))

        def open_selected():
            selection = records.selection()
            if selection and self.load_group(choices[selection[0]][0],for_report=for_report,parent=dialog):
                dialog.destroy()

        def browse():
            selected = filedialog.askdirectory(initialdir=root,parent=dialog)
            if selected and self.load_group(selected,for_report=for_report,parent=dialog):
                dialog.destroy()

        buttons = ttk.Frame(panel)
        buttons.grid(row=1,column=0,columnspan=2,sticky='w',pady=(10,0))
        self.button(buttons,'打开所选轮次',open_selected)
        self.button(buttons,'浏览文件夹…',browse)
        records.bind('<Double-1>',lambda _:open_selected())
        records.bind('<Return>',lambda _:open_selected())
        dialog.bind('<Escape>',lambda _:dialog.destroy())
        first = records.get_children()[0]
        records.selection_set(first)
        records.focus(first)
        records.focus_set()
        dialog.grab_set()

    def load_group(self, selected, *, parent=None, for_report=False):
        root = self.runs.resolve()
        selected = Path(selected).resolve()
        parent = parent or self.root
        if selected==root or not selected.is_relative_to(root):
            messagebox.showerror('无法打开轮次',f'请从列表选择轮次，或在本机数据目录下浏览。\n\n{root}',parent=parent)
            return False
        path = root/selected.relative_to(root).parts[0]
        kind = round_kind(path,self.flight_marker)
        if not kind:
            if (path/'flight_group.json').is_file() and self.batch:
                reason = '这是旧版聚合轮次。可用原版 TC03 控制脚本续测或查看已保存的报告。'
            elif load(path/'plan.json').get('policy_version'):
                reason = '这是进阶版（候选）轮次，请使用“切换测试_进阶版.ps1”或 tc04_flight_v2 的独立入口。'
            else:
                reason = '该目录没有本面板支持的轮次记录，请从列表选择有效的轮次。'
            messagebox.showerror('无法打开轮次',reason,parent=parent)
            return False
        if for_report:
            self.select_report(path,kind)
            return True
        variable = self.sw_id if kind=='switch' else self.agg_id
        load_button = self.sw_load if kind=='switch' else self.agg_load
        self.tabs.select(self.tab_pages[kind])
        if variable.get()==path.name:
            return True
        if load_button.instate(('disabled',)):
            messagebox.showinfo('当前轮次正在处理','请先结束同类实验的当前操作，再打开另一轮。',parent=parent)
            return False
        variable.set(path.name)
        if kind == 'switch':
            self.sw_watch = False
            plan=load(path/'plan.json')
            method=plan_switch_method(plan)
            self.sw_method.set(SWITCH_METHODS['advanced' if method=='advanced' else 'classic'])
            self.sw_mode.set(plan.get('event_mode', 'software'))
            self.observation.set(str(plan.get('observe_seconds') or 80))
            cfg=load(path/'client_config.json')
            if self.sw_mode.get()=='software':
                self.software_duration.set(str(plan.get('software_seconds') or cfg.get('max_duration_s') or 26))
            elif cfg.get('initial_path') in (0, 1):
                self.initial.set(('5g','radio')[cfg['initial_path']])
            self.sw_heartbeat.set(str(cfg.get('health_policy',{}).get('heartbeat_period_ms',20))+' ms')
            self.switch_run('status')
        self.refresh()
        return True

    def set_id(self, kind):
        prefix = 'tc03_flight' if kind == 'flight' else 'tc04'
        variable = self.agg_id if kind == 'flight' else self.sw_id
        variable.set(f'{prefix}_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:4]}')
        if kind=='flight' and self.batch:
            self.agg_uplink.set(UPLINK_LABELS['wwan0'])
        self.refresh()

    def change_switch_method(self):
        if self.sw_method.get()==SWITCH_METHODS['classic']:
            self.sw_heartbeat.set('20 ms')
        self.refresh()

    def new_switch_round(self):
        if self.sw_new.instate(('disabled',)):
            return
        self.sw_watch=False
        self.set_id('switch')

    def submit(self, key, kind, commands, *, group=None):
        if key in self.jobs:
            return
        if self.live and commands[0][0] in ('prepare', 'flight-start', 'flight-resume'):
            setup_needed = None
            if importlib.util.find_spec('paramiko') is None:
                setup_needed = '当前 Python 缺少 Paramiko。请退出控制台并双击 setup_experiment_panel.cmd。'
            elif not board_credential_file().is_file() and not os.environ.get('RK3588_SSH_PASSWORD'):
                setup_needed = '请先保存板卡 SSH 密码，再回原页面重试。'
            if setup_needed:
                if kind=='switch':
                    self.sw_watch = False
                self.credential_info.set(setup_needed)
                self.tabs.select(self.credential_tab)
                self.credential_entries[0].focus_set()
                self.refresh()
                return
        run_id = (group or self.group(kind)).name
        if kind=='switch':
            selected_group=group or self.group(kind)
            frozen=load(selected_group/'plan.json')
            method=plan_switch_method(frozen) if frozen else next(k for k,v in SWITCH_METHODS.items() if v==self.sw_method.get())
            if method is None:
                messagebox.showerror('版本不匹配','本轮切换方法无法识别，未调用控制脚本。',parent=self.root)
                return
            commands=[(action,[*options,*(['-SwitchMethod',method] if method!='classic' else [])]) for action,options in commands]
        self.jobs.add(key)
        self.refresh()

        def worker():
            try:
                for action, options in commands:
                    self.events.put((key, f'[{run_id}] {action}'))
                    code = self.backend(kind, action, run_id, options, lambda line:self.events.put((key, line)))
                    self.events.put((key, f'{action} 退出码 {code}'))
                    self.events.put((key, (action, code)))
                    if code:
                        break
            except Exception as error:
                self.events.put((key, f'操作失败 · {error}'))
                self.events.put((key, (action, 1)))
            finally:
                self.events.put((key, None))
        threading.Thread(target=worker, daemon=True).start()

    def arm_switch(self):
        natural = self.sw_mode.get() == 'natural'
        advanced=self.sw_method.get()==SWITCH_METHODS['advanced']
        minimum, maximum = (8 if natural else 23), 1200
        duration = (self.observation if natural else self.software_duration).get().strip()
        if not re.fullmatch(r'[0-9]{1,4}', duration) or not minimum <= int(duration) <= maximum:
            messagebox.showerror('参数范围', f'运行上限须为 {minimum} 到 {maximum} 秒的整数。', parent=self.root)
            return
        if not self.sw_id.get():
            self.set_id('switch')
        options = ['-Mode', self.sw_mode.get(), '-WaitSeconds', '600']
        if self.sw_sender.get()=='213':
            options.extend(['-SenderDevice','213'])
        if natural:
            options.extend(['-ObserveSeconds', str(int(duration)), '-InitialPath', self.initial.get()])
        else:
            options.extend(['-SoftwareSeconds', str(int(duration))])
        if advanced:
            period=10 if self.sw_heartbeat.get()=='10 ms' else 20
            options.extend(['-PolicyConfig',str(HERE/f'tc04_flight_v2/profiles/rolling_{period}ms.json')])
        self.sw_watch = True
        self.next_poll = time.monotonic()+6
        self.submit('switch', 'switch', [('prepare', options), ('arm', []), ('status', [])])

    def switch_run(self, *actions):
        self.submit('switch', 'switch', [(action, []) for action in actions])

    def start_flight(self):
        group = self.group('flight')
        if not group:
            return
        action = 'resume' if (group/self.flight_marker).is_file() else 'start'
        self.flight_run(action, self.stage.get())

    def flight_run(self, action, mode=None):
        key = 'flight-run' if action in ('start','resume') else 'flight-recovery'
        options = ['-Mode',mode] if mode else []
        if self.batch and action=='start':
            selected = next(device for device,label in UPLINK_LABELS.items() if label==self.agg_uplink.get())
            options.extend(['-GatewayUplink',selected])
            if self.agg_sender.get()=='213':
                options.extend(['-SenderDevice','213'])
        if self.batch and action in ('start','resume'):
            options.append('-DeferReport')
        self.submit(key, 'flight', [('flight-'+action, options)])

    def select_report(self, group, kind):
        if self.report_selection != (group,kind) and 'report' in self.jobs:
            self.tabs.select(self.report_tab)
            return
        self.report_selection = group,kind
        self.report_id.set(group.name)
        self.tabs.select(self.report_tab)
        self.refresh()

    @staticmethod
    def report_path(group, kind):
        if kind == 'switch':
            dataset = inside(group, load(group/'collection_completed.json').get('dataset'))
            return dataset/'analysis' if dataset and (dataset/'analysis').is_dir() else dataset
        return inside(group, load(group/'latest_report.json').get('report'))

    def generate_report(self, *, full=False):
        button = self.report_full if full else self.report_generate
        if button.instate(('disabled',)):
            return
        group,kind = self.report_selection
        action = 'collect' if kind=='switch' else 'flight-collect'
        light = kind=='flight' and self.batch and load(group/self.flight_marker).get('version')==4 and not full
        self.submit('report',kind,[(action,['-ReportOnly'] if light else [])],group=group)

    def open_report(self):
        if not self.report_selection:
            return
        group,kind = self.report_selection
        report = self.report_path(group,kind)
        if report:
            page = report/('RESULTS.md' if kind == 'switch' else 'report.html')
            os.startfile(str(page if page.is_file() else report))

    @staticmethod
    def enable(widget, yes):
        widget.state(['!disabled' if yes else 'disabled'])

    def refresh(self):
        group = self.group('switch')
        sw_plan=load(group/'plan.json') if group else {}
        frozen_method=plan_switch_method(sw_plan)
        if frozen_method:
            self.sw_method.set(SWITCH_METHODS['advanced' if frozen_method=='advanced' else 'classic'])
            self.sw_sender.set(sw_plan.get('sender_device','206'))
        advanced=self.sw_method.get()==SWITCH_METHODS['advanced']
        self.sw_method_info.set(('进阶版（候选） · 滚动确认，待实网验证。' if advanced else '经典版 · 连续确认方案。')
                                + (' 本轮方法已锁定；更换方法请先新建轮次。' if sw_plan else ' 准备时锁定本轮方法及参数。'))
        status = latest_switch_status(group) if group else {}
        roles = [status.get(role,{}) for role in ('client','peer')]
        states = [(role.get('last') or {}).get('state') for role in roles]
        finished = all(state in TERMINAL for state in states)
        watch = any(state and state not in TERMINAL for state in states)
        started = any(role.get('start_requested') or role.get('cancel_requested') for role in roles)
        dataset = group and (group/'collection_completed.json').is_file()
        sw_dataset = inside(group, load(group/'collection_completed.json').get('dataset')) if dataset else None
        self.sw_result.set(switch_result(sw_dataset))
        if group and not sw_plan:
            self.sw_info.set('本轮待准备。请选择测试方法、模式和运行时长。')
        else:
            self.sw_info.set(f'{self.sw_sender.get()}  {states[0] or "待查询"}     201  {states[1] or "待查询"}'
                             + ('     已回收' if dataset else ''))
        if finished:
            self.sw_watch = False
        elif watch:
            self.sw_watch = True
        agg = self.group('flight')
        exists = bool(agg and (agg/self.flight_marker).is_file())
        complete, pending, next_mode, retried = flight_state(agg) if exists else ({},False,'A',set())
        if next_mode:
            self.stage.set(next_mode)
        flight_busy = 'flight-run' in self.jobs
        recovery_busy = 'flight-recovery' in self.jobs
        sw_busy = 'switch' in self.jobs
        report_busy = 'report' in self.jobs
        cfg = load(agg/'config.json') if exists else load(SCRIPTS['flight'].parent/'profiles/05_flight.json')
        if self.batch:
            if exists:
                device=cfg.get('gateway_uplink','wwan0')
                self.agg_uplink.set(UPLINK_LABELS.get(device,device))
                self.agg_sender.set(cfg.get('sender_device','206'))
            editable=agg and not exists and not flight_busy and not recovery_busy and not sw_busy and not watch and not self.sw_watch
            self.uplink_choice.configure(state='readonly' if editable else 'disabled')
            self.agg_sender_choice.configure(state='readonly' if editable else 'disabled')
        self.timing.set(f'每模式预热 {cfg.get("warmup_s", "—")} 秒   ·   正式测量 {cfg.get("window_s", "—")} 秒'
                        f'   ·   拥塞控制 {cfg.get("congestion_control", "—")}')
        self.agg_info.set('   ·   '.join(f'{mode}  '+('已完成' if mode in complete else
                          '进行中／待收尾' if pending and mode==next_mode else
                          '待续测' if mode in retried else '待测') for mode in MODES))
        receipt = complete.get('A', {})
        rate = receipt.get('unique_bytes',0)*8/receipt['window_s']/1e6 if receipt.get('window_s') else None
        baseline = (f'同轮 A 基线 {rate:.3f} Mbps   ·   B 目标 {rate*cfg.get("auto_shaping",{}).get("radio_ratio",.54):.3f} Mbps'
                    f'   ·   会话 {receipt.get("session_id")}' if rate is not None else 'B 等待本轮 A 完成并回收')
        observed = [f'{mode} {r["gateway_uplink"]["actual"]}' for mode,r in complete.items() if r.get('gateway_uplink')]
        if self.batch and observed:
            baseline += '\n201 实际出接口   ·   '+'   ·   '.join(observed)
        report = inside(agg, load(agg/'latest_report.json').get('report')) if exists else None
        if self.batch and len(complete)==len(MODES) and not report:
            baseline += '\nABC 已结束。可在「报告与回收」回传原始日志并生成报告。'
        if 'C' in complete and report:
            result = load(report/'summary.json')
            if result.get('gain_5g_pct') is not None and result.get('gain_radio_pct') is not None:
                baseline += f'\nC 相对 A {result["gain_5g_pct"]:+.2f}%，相对 B {result["gain_radio_pct"]:+.2f}%'
        self.baseline.set(baseline)
        for button, yes in [
            (self.sw_new,not report_busy and not sw_busy and not watch and not self.sw_watch and not flight_busy and not pending and not recovery_busy),
            (self.sw_load, not sw_busy and not watch and not self.sw_watch),
            (self.sw_arm, not sw_plan and not report_busy and not sw_busy and not watch and not self.sw_watch and not flight_busy and not pending and not recovery_busy),
            (self.sw_start, not report_busy and not sw_busy and not flight_busy and not recovery_busy and not pending
             and states == ['ARMED','ARMED'] and not started),
            (self.sw_stop, not sw_busy and group and (watch or self.sw_watch)),
            (self.sw_status, not sw_busy and sw_plan),
            (self.sw_report, sw_plan),
            (self.agg_new, not flight_busy and not recovery_busy and not pending and not sw_busy and not watch and not self.sw_watch),
            (self.agg_load, not flight_busy and not recovery_busy and not pending),
            (self.agg_start, not report_busy and agg and next_mode and not pending and not flight_busy and not recovery_busy and not sw_busy and not watch and not self.sw_watch),
            (self.agg_resume, not report_busy and exists and next_mode and not pending and not flight_busy and not recovery_busy and not sw_busy and not watch and not self.sw_watch),
            (self.agg_pause, pending and not recovery_busy),
            (self.agg_status, exists and not recovery_busy),
            (self.agg_report, exists),
        ]:
            self.enable(button, yes)
        for mode, choice in self.choices.items():
            self.enable(choice, bool(agg and next_mode==mode and not pending and not flight_busy and not recovery_busy))
        editable = not sw_plan and not watch and not sw_busy and not self.sw_watch and not report_busy
        for choice in self.sw_choices:
            self.enable(choice, editable)
        self.sw_method_choice.configure(state='readonly' if editable else 'disabled')
        self.sw_sender_choice.configure(state='readonly' if editable else 'disabled')
        self.sw_hb_choice.configure(state='readonly' if editable and advanced else 'disabled')
        natural = self.sw_mode.get()=='natural'
        self.initial_choice.configure(state='readonly' if editable and natural else 'disabled')
        if natural:
            durations = (30, 60, 80, 120, 300, 600, 1200)
            duration_range = '8–1200 秒'
        else:
            durations = (23, 26, 60, 120, 300, 600, 1200)
            duration_range = '23–1200 秒'
        if self.duration_range.cget('text') != duration_range:
            self.obs_choice.configure(textvariable=self.observation if natural else self.software_duration, values=durations)
            self.duration_range.configure(text=duration_range)
        self.enable(self.obs_choice, editable)
        self.refresh_report(report_busy, flight_busy or recovery_busy or sw_busy or pending or watch or self.sw_watch)
        if self.live:
            self.enable(self.credential_save, not self.jobs)
            self.enable(self.credential_check, not self.jobs)
            self.enable(self.credential_import, not self.jobs)

    def refresh_report(self, busy, experiment_active):
        self.enable(self.report_load,not busy)
        if self.batch:
            self.enable(self.report_full,False)
        if self.report_selection is None:
            self.enable(self.report_generate,False)
            self.enable(self.report_open,False)
            return
        group,kind = self.report_selection
        existing = self.report_path(group,kind)
        if kind=='flight':
            complete,pending,_,_ = flight_state(group)
            ready = len(complete)==len(MODES) and not pending
            waiting = '等待 ABC 三阶段完成并收尾。'
        else:
            status = latest_switch_status(group)
            ready = all((status.get(role,{}).get('last') or {}).get('state') in TERMINAL for role in ('client','peer'))
            waiting = '等待切换观测结束并查询双端状态。'
        finished = '报告已生成'
        if kind=='flight' and self.batch and load(group/self.flight_marker).get('version')==4:
            full_ready = ((group/'full_archive.json').is_file()
                          or bool(existing and load(group/'latest_report.json').get('archive_scope')!='report'))
            self.enable(self.report_full,ready and not full_ready and not busy and not experiment_active)
            finished += ' · 完整日志已下载' if full_ready else ' · 完整云端日志可另行下载'
        self.report_info.set((switch_label(group) if kind=='switch' else ROUND_LABELS[kind])+' · '+('正在回收日志…' if busy else
            finished if existing else '可回收并生成报告' if ready and not experiment_active else
            '请等待当前实验操作结束。' if ready else waiting))
        self.enable(self.report_generate,ready and not existing and not busy and not experiment_active)
        self.enable(self.report_open,bool(existing) and not busy)

    def tick(self):
        while not self.events.empty():
            key, line = self.events.get_nowait()
            if line is None:
                self.jobs.discard(key)
            elif isinstance(line, tuple):
                action, code = line
                if key=='credential':
                    messages = {0: '密码已加密保存，可以重试实验。' if action=='save' else '当前 Windows 账号可以读取本地凭据。',
                                10: '本地凭据尚未录入。',
                                11: '当前账号无法读取此凭据。请重新输入板卡 SSH 密码并保存。'}
                    self.credential_info.set(messages.get(code, '操作失败。请检查目录写入权限或 PowerShell 执行策略。'))
                if key=='switch' and action=='prepare' and code:
                    self.sw_watch = False
                if key=='switch' and action=='status' and not latest_switch_status(self.group('switch')):
                    self.sw_watch = False
            else:
                self.log.configure(state='normal')
                self.log.insert('end', line+'\n')
                self.log.see('end')
                self.log.configure(state='disabled')
        self.refresh()
        if self.sw_watch and 'switch' not in self.jobs and time.monotonic() >= self.next_poll:
            self.next_poll = time.monotonic()+6
            self.switch_run('status')
        self.tick_id = self.root.after(350, self.tick)

    def close(self):
        if self.jobs:
            messagebox.showinfo('操作进行中', '当前命令结束后可以关闭窗口。', parent=self.root)
        else:
            self.root.after_cancel(self.tick_id)
            self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='Use real board control when a button is clicked')
    parser.add_argument('--batch', action='store_true', help='Use the once-deployed flight controller')
    args = parser.parse_args()
    if args.batch and not args.live:
        parser.error('--batch applies to the real-device console')
    root = tk.Tk()
    if args.live:
        if ACCOUNT_BOARD_CREDENTIAL != BOARD_CREDENTIAL and not ACCOUNT_BOARD_CREDENTIAL.is_file() and BOARD_CREDENTIAL.is_file():
            try:
                run_credential_command(import_from=BOARD_CREDENTIAL)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
        Panel(root, RUNS, partial(live_run,batch=args.batch), live=True,batch=args.batch)
        root.mainloop()
    else:
        from experiment_panel_demo import Demo
        with tempfile.TemporaryDirectory(prefix='rk3588-panel-') as folder:
            runs = Path(folder)
            Panel(root, runs, Demo(runs))
            root.mainloop()


if __name__ == '__main__':
    main()
