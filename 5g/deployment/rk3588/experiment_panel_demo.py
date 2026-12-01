"""Local simulation of the control receipts consumed by the panel."""
import json
from pathlib import Path
import threading
import time


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    temp.replace(path)


class Demo:
    def __init__(self, runs: Path, duration=2, *, batch=False):
        self.runs = runs
        self.duration = duration
        self.batch = batch
        self.lock = threading.Lock()
        self.switch_states = {}
        self.active = {}

    def __call__(self, kind, action, run_id, options, emit):
        group = self.runs/run_id
        if kind == 'switch':
            return self.switch(group, action, options, emit)
        if action in ('flight-start', 'flight-resume'):
            return self.fly(group, action, options, emit)
        with self.lock:
            active = self.active.get(run_id)
            if action == 'flight-pause' and active:
                attempt, stop = active
                stop.set()
                save(attempt/'settled.json', {'state':'INCOMPLETE'})
                emit('模拟：三端已停止，半段日志已回收。')
            elif action == 'flight-collect':
                if (group/'completed_C.json').is_file():
                    if not (group/'latest_report.json').is_file():
                        self.finish_report(group, report_only='-ReportOnly' in options)
                    if '-ReportOnly' not in options:
                        save(group/'full_archive.json',{'archive_scope':'full'})
                emit('模拟：已检查回收目录。')
            else:
                emit('模拟：已刷新本轮状态。')
        return 0

    def switch(self, group, action, options, emit):
        state = self.switch_states.get(group.name)
        if action == 'prepare':
            method=options[options.index('-SwitchMethod')+1] if '-SwitchMethod' in options else 'classic'
            advanced=method=='advanced'
            plan={'run_id':group.name,'session':'simulation',
                  'release':'/demo/'+('tc04_flight_v2' if advanced else 'tc04_air_v1')+'/releases/'+group.name,
                  'event_mode':options[options.index('-Mode')+1]}
            if '-ObserveSeconds' in options:plan['observe_seconds']=int(options[options.index('-ObserveSeconds')+1])
            if '-SoftwareSeconds' in options:plan['software_seconds']=int(options[options.index('-SoftwareSeconds')+1])
            if '-SenderDevice' in options:plan['sender_device']=options[options.index('-SenderDevice')+1]
            if advanced:plan['policy_version']='tc04-rolling-v1'
            save(group/'plan.json',plan)
            if advanced:
                profile=Path(options[options.index('-PolicyConfig')+1]).name
                save(group/'client_config.json',{'health_policy':{'heartbeat_period_ms':10 if '10ms' in profile else 20}})
        elif action == 'arm':
            self.switch_states[group.name] = 'ARMED'
        elif action == 'start':
            self.switch_states[group.name] = 'RUNNING'
            def finish():
                if self.switch_states.get(group.name) == 'RUNNING':
                    self.switch_states[group.name] = 'COMPLETED'
            timer = threading.Timer(self.duration, finish)
            timer.daemon = True
            timer.start()
        elif action == 'cancel':
            self.switch_states[group.name] = 'CANCELLED_BEFORE_START' if state=='ARMED' else 'INTERRUPTED_AFTER_START'
        elif action == 'status':
            save(group/'control'/f'action_{time.time_ns()}_status'/'result.json', {
                role: {'last':{'state':state}, 'start_requested':state in ('RUNNING','COMPLETED')}
                for role in ('client','peer')})
        elif action == 'collect':
            save(group/'demo_dataset'/'analysis'/'summary.json', {'simulation':True})
            save(group/'collection_completed.json', {'dataset':'demo_dataset'})
        emit(f'模拟切换 · {action} · {self.switch_states.get(group.name, "PREPARED_NOT_STARTED")}')
        return 0

    def fly(self, group, action, options, emit):
        with self.lock:
            if action == 'flight-start':
                marker = 'batch_flight_group.json' if self.batch else 'flight_group.json'
                save(group/marker, {'run_id':group.name, 'simulation':True, 'version':4 if self.batch else 1})
                config = {'warmup_s':10, 'window_s':60, 'auto_shaping':{'radio_ratio':.54}}
                if self.batch:
                    config['gateway_uplink'] = options[options.index('-GatewayUplink')+1]
                    if '-SenderDevice' in options:
                        config['sender_device']=options[options.index('-SenderDevice')+1]
                save(group/'config.json',config)
            mode = next((letter for letter in 'ABC' if not (group/f'completed_{letter}.json').exists()), None)
            if not mode or ('-Mode' in options and mode != options[options.index('-Mode')+1]):
                return 2
            attempt = group/'attempts'/f'{mode}_{time.time_ns()}'
            save(attempt/'attempt.json', {'mode':mode})
            stop = threading.Event()
            self.active[group.name] = (attempt, stop)
        emit(f'模拟 {mode} · 路径就绪 → 10 秒预热 → 60 秒正式窗（缩时演练）')
        with (attempt/'local_demo.log').open('w', encoding='utf-8') as log:
            log.write('SIMULATION\n')
        stop.wait(self.duration)
        with self.lock:
            self.active.pop(group.name, None)
            if stop.is_set():
                return 2
            receipt = {'mode':mode,'session_id':f'demo_{group.name}_{mode}',
                       'window_s':60,'unique_bytes':{'A':150_000_000,'B':81_000_000,'C':225_000_000}[mode]}
            if self.batch and mode in ('B','C'):
                selected=json.loads((group/'config.json').read_text(encoding='utf-8'))['gateway_uplink']
                receipt['gateway_uplink']={'actual':selected,'verified':True}
            save(group/f'completed_{mode}.json',receipt)
            save(attempt/'settled.json', {'state':'COMPLETE'})
            if mode=='C' and '-DeferReport' not in options:
                self.finish_report(group)
        emit(f'模拟 {mode} · COMPLETE')
        return 0

    @staticmethod
    def finish_report(group, *, report_only=False):
        save(group/'analysis'/'summary.json', {'simulation':True,'gain_5g_pct':50,'gain_radio_pct':177.7778})
        save(group/'latest_report.json', {'report':'analysis','archive_scope':'report' if report_only else 'full'})
