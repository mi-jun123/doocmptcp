"""Raw interface sampling and socket diagnostics with actual local timestamps."""
from pathlib import Path
import os
import threading
import time
from common import Log, now
from native import diagnostic

COUNTERS=('tx_bytes','tx_packets','tx_errors','tx_dropped','rx_bytes','rx_packets','rx_errors','rx_dropped')

def resources():
    result={}
    try:result['cpu_ticks']=[int(v) for v in Path('/proc/stat').read_text().splitlines()[0].split()[1:]]
    except (OSError,ValueError,IndexError):result['cpu_ticks']=None
    try:
        memory={r.split(':')[0]:r.split(':')[1].strip() for r in Path('/proc/meminfo').read_text().splitlines()}
        result['memory']={k:memory.get(k) for k in ('MemTotal','MemAvailable')}
    except OSError:result['memory']=None
    try:
        parts=Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()
        result['process_user_ticks']=int(parts[11]);result['process_system_ticks']=int(parts[12]);result['clock_ticks_per_second']=os.sysconf('SC_CLK_TCK')
    except (OSError,ValueError,IndexError,AttributeError):result['process_user_ticks']=None
    return result

def sample(interfaces):
    result=dict(**now(),interfaces={},resources=resources())
    for iface in interfaces:
        values={}
        for field in COUNTERS:
            try:values[field]=int((Path('/sys/class/net')/iface/'statistics'/field).read_text())
            except (OSError,ValueError):values[field]=None
        result['interfaces'][iface]=values
    return result

class Monitor:
    def __init__(self,folder,interfaces,interval=.5,sock=None):
        self.interfaces=list(dict.fromkeys(interfaces));self.interval=interval;self.sock=sock
        self.log=Log(Path(folder)/'interfaces.jsonl');self.paths=Log(Path(folder)/'socket_samples.jsonl')
        self.rows=[];self.socket_rows=[];self.stop=threading.Event();self.lock=threading.Lock();self.error=None
        self.thread=threading.Thread(target=self.loop,daemon=True)
    def take(self,label='periodic'):
        with self.lock:
            row=sample(self.interfaces);row['label']=label;self.rows.append(row)
            self.log.add('INTERFACE_SAMPLE',sample=row)
            if self.sock:
                d=diagnostic(self.sock);sr=dict(**now(),label=label,diagnostic=d);self.socket_rows.append(sr)
                self.paths.add('SOCKET_SAMPLE',sample=sr)
            return row
    def loop(self):
        try:
            while not self.stop.wait(self.interval):self.take()
        except BaseException as e:self.error=str(e)
    def start(self):self.take('start');self.thread.start();return self
    def close(self):
        self.stop.set();self.thread.join(timeout=3)
        try:self.take('stop')
        finally:self.log.close();self.paths.close()

def delta(before,after,iface):
    a=before['interfaces'].get(iface,{});b=after['interfaces'].get(iface,{})
    dt=(after['monotonic_ns']-before['monotonic_ns'])/1e9
    out=dict(interface=iface,start_ns=before['monotonic_ns'],end_ns=after['monotonic_ns'],actual_s=dt)
    for field in COUNTERS:
        x,y=a.get(field),b.get(field)
        out['delta_'+field]=y-x if x is not None and y is not None and y>=x else None
    out['tx_mbps']=None if out['delta_tx_bytes'] is None or dt<=0 else 8*out['delta_tx_bytes']/(1e6*dt)
    out['rx_mbps']=None if out['delta_rx_bytes'] is None or dt<=0 else 8*out['delta_rx_bytes']/(1e6*dt)
    out['counters_continuous']=all(out['delta_'+field] is not None for field in ('tx_bytes','tx_packets'))
    return out

def bracket_volume(rows,start_range,end_range,iface):
    def around(bounds):
        lower=[r for r in rows if r['monotonic_ns']<=bounds[0]]
        upper=[r for r in rows if r['monotonic_ns']>=bounds[1]]
        return (lower[-1],upper[0]) if lower and upper else None
    s,e=around(start_range),around(end_range)
    if not s or not e:return dict(interface=iface,tx_bytes_min=None,tx_bytes_max=None,reason='counter samples do not bracket both causal ranges')
    vals=[r['interfaces'].get(iface,{}).get('tx_bytes') for r in (s[0],s[1],e[0],e[1])]
    series=[r['interfaces'].get(iface,{}).get('tx_bytes') for r in rows if s[0]['monotonic_ns']<=r['monotonic_ns']<=e[1]['monotonic_ns']]
    if any(v is None for v in vals+series) or any(y<x for x,y in zip(series,series[1:])):
        return dict(interface=iface,tx_bytes_min=None,tx_bytes_max=None,reason='missing/reset counter')
    return dict(interface=iface,tx_bytes_min=max(0,vals[2]-vals[1]),tx_bytes_max=vals[3]-vals[0],
                sender_start_range_ns=start_range,sender_end_range_ns=end_range,
                basis='causal frame-delivery witness lower bound and control-receive upper bound; sample bracketing')
