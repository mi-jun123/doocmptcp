"""One bounded .205 dialing trial, with an independent cleanup process."""
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import time

RUN=Path('/home/firefly/5g-ddqn-lab/runs/cellular205_dial_20261028_01')
FLAG=Path('/etc/rm520n205/activation-approved')
DROP=Path('/run/systemd/system/ec20.service.d/90-rm520n205-trial.conf')
DROP_BODY='[Service]\nRestart=no\nRuntimeMaxSec=110s\n'
TOKEN='cellular205_dial_20261028_01: bounded trial only\n'
SECRET=re.compile(r'IMSI|ICCID|QCCID|CIMI|password|passwd|private.?key|requestGetProfile|profile\[|pincode',re.I)

def scrub(text):
    return '\n'.join('[credential/identifier line withheld]' if SECRET.search(x) else x for x in text.splitlines())

def save(name,value):
    target=RUN/name
    with target.open('x',encoding='utf-8') as f:json.dump(value,f,ensure_ascii=False,indent=2)

def command(args,timeout=10):
    item=dict(args=args,monotonic=time.monotonic())
    try:
        p=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
        item.update(exit=p.returncode,out=scrub(p.stdout),err=scrub(p.stderr))
    except subprocess.TimeoutExpired as e:
        item.update(exit=None,error='timeout',out=scrub((e.stdout or b'').decode(errors='replace') if isinstance(e.stdout,bytes) else e.stdout or ''),err=scrub((e.stderr or b'').decode(errors='replace') if isinstance(e.stderr,bytes) else e.stderr or ''))
    with (RUN/'commands.jsonl').open('a',encoding='utf-8') as f:f.write(json.dumps(item,ensure_ascii=False)+'\n')
    return item

def addresses():
    return json.loads(subprocess.check_output(['ip','-j','addr'],text=True))

def routes(version=4):
    return json.loads(subprocess.check_output(['ip','-j','-'+str(version),'route','show','table','main'],text=True))

def snapshot():
    return dict(monotonic=time.monotonic(),addresses=addresses(),routes=routes(),routes6=routes(6),
      ssh_route=command(['ip','route','get','192.168.50.2']),
      state=command(['systemctl','show','ec20','-p','ActiveState','-p','SubState','-p','MainPID','-p','Result','-p','ExecMainStatus','-p','NRestarts']),
      dns=Path('/etc/resolv.conf').read_text(),raw_ip=Path('/sys/class/net/wwan1/qmi/raw_ip').read_text().strip())

def collect_logs(label):
    result={'journal':command(['journalctl','-u','ec20','-b','-n','500','--no-pager','-o','short-monotonic'])}
    root=Path('/var/log/rm520n205')
    result['cm_files']=[]
    for p in sorted([x for x in root.rglob('*') if x.is_file()],key=lambda x:x.stat().st_mtime,reverse=True)[:5]:
        with p.open('rb') as f:
            f.seek(max(0,p.stat().st_size-250000));data=f.read()
        result['cm_files'].append(dict(path=str(p),size=p.stat().st_size,text=scrub(data.decode(errors='replace'))))
    save(label,result)
    return result

def cleanup(actor):
    lock=open(RUN/'cleanup.lock','a')
    fcntl.flock(lock,fcntl.LOCK_EX)
    if (RUN/'cleanup.json').exists():return
    before=json.loads((RUN/'before.json').read_text())
    steps=[]
    owns_flag=FLAG.exists() and FLAG.read_text()==TOKEN
    if FLAG.exists() and not owns_flag:raise RuntimeError('Activation flag changed externally; refusing cleanup')
    if owns_flag:FLAG.unlink()
    if (RUN/'scope-established').exists():
        steps.append(command(['systemctl','stop','ec20'],timeout=30))
    # Only remove default routes newly created on this trial's otherwise idle interface.
    for version,key in ((4,'routes'),(6,'routes6')):
        for route in routes(version):
            if route.get('dev')!='wwan1' or route.get('dst')!='default' or route in before[key]:continue
            args=['ip','-'+str(version),'route','del','default']
            if route.get('gateway'):args+=['via',route['gateway']]
            args+=['dev','wwan1']
            if 'metric' in route:args+=['metric',str(route['metric'])]
            steps.append(command(args))
    original=next(x for x in before['addresses'] if x['ifname']=='wwan1')
    current=next(x for x in addresses() if x['ifname']=='wwan1')
    for address in current['addr_info']:
        if address in original['addr_info']:continue
        args=['ip','-4' if address['family']=='inet' else '-6','addr','del',str(address['local'])+'/'+str(address['prefixlen']),'dev','wwan1']
        steps.append(command(args))
    if 'UP' not in original['flags']:steps.append(command(['ip','link','set','dev','wwan1','down']))
    raw=Path('/sys/class/net/wwan1/qmi/raw_ip')
    if raw.read_text().strip()!=before['raw_ip']:
        try:raw.write_text(before['raw_ip']+'\n');steps.append({'raw_ip_restored':True})
        except OSError as e:steps.append({'raw_ip_restore_error':str(e)})
    resolver=Path('/etc/resolv.conf')
    dns_now=resolver.read_text()
    if dns_now!=before['dns']:
        known=set(before['dns'].splitlines())
        added=[line for line in dns_now.splitlines() if line not in known and line.strip()]
        if all('wwan1' in line for line in added):
            resolver.write_bytes((RUN/'resolv.conf.before').read_bytes());steps.append({'dns_restored':True})
        else:steps.append({'dns_not_overwritten_unknown_concurrent_lines':added})
    if DROP.exists():
        if DROP.read_text()!=DROP_BODY:raise RuntimeError('Trial drop-in changed externally')
        DROP.unlink()
        steps.append(command(['systemctl','daemon-reload']))
    after=snapshot()
    checks=dict(routes_restored=after['routes']==before['routes'],routes6_restored=after['routes6']==before['routes6'],
      dns_restored=after['dns']==before['dns'],raw_ip_restored=after['raw_ip']==before['raw_ip'],
      management_route_restored=after['ssh_route']['out']==before['ssh_route']['out'],
      other_interfaces_unchanged=[x for x in after['addresses'] if x['ifname']!='wwan1']==[x for x in before['addresses'] if x['ifname']!='wwan1'],
      activation_flag_absent=not FLAG.exists(),temporary_dropin_absent=not DROP.exists())
    save('cleanup.json',dict(actor=actor,steps=steps,after=after,checks=checks))

def watch():
    deadline=time.monotonic()+150
    while time.monotonic()<deadline:
        if (RUN/'cleanup.json').exists():return
        time.sleep(1)
    cleanup('independent_watchdog')

def data_probes():
    r={}
    for key,target,interface in (('public_dns_ip','223.5.5.5','wwan1'),('public_vps','47.102.118.202','wwan1'),('wg_server','10.0.0.1','wg0')):
        r[key]=command(['ping','-n','-I',interface,'-c','3','-W','2',target],timeout=9)
    s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);d=dict(target='223.5.5.5',interface='wwan1')
    try:
        s.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b'wwan1\0');s.settimeout(3)
        packet=struct.pack('!HHHHHH',20528,0x100,1,0,0,0)+b'\x07example\x03com\0'+struct.pack('!HH',1,1)
        t=time.monotonic();s.sendto(packet,('223.5.5.5',53));answer,peer=s.recvfrom(4096)
        header=struct.unpack('!HHHHHH',answer[:12]);d.update(transaction_matches=header[0]==20528,rcode=header[1]&15,answers=header[3],elapsed_ms=(time.monotonic()-t)*1000,source=list(peer))
    except OSError as e:d['error']=str(e)
    finally:s.close()
    r['dns_udp']=d
    s=socket.socket();d=dict(target='223.5.5.5',port=443,interface='wwan1')
    try:
        s.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b'wwan1\0');s.settimeout(3);t=time.monotonic()
        s.connect(('223.5.5.5',443));d.update(connected=True,elapsed_ms=(time.monotonic()-t)*1000)
    except OSError as e:d.update(connected=False,error=str(e))
    finally:s.close()
    r['tcp']=d
    r['https']=command(['curl','-4','-sS','--interface','wwan1','--connect-timeout','4','--max-time','8','-o','/dev/null','-w','HTTP=%{http_code} remote=%{remote_ip} local=%{local_ip} time=%{time_total}\n','https://www.baidu.com'],timeout=10)
    r['at']=command(['python3',str(RUN/'at_readonly.py')],timeout=60)
    r['wg_handshakes']=command(['wg','show','wg0','latest-handshakes'])
    save('probes.json',r)
    return r

def main():
    assert not FLAG.exists() and not DROP.exists()
    status=command(['systemctl','is-active','ec20'])['out'].strip()
    assert status=='inactive'
    check=command(['python3','/usr/local/libexec/rm520n205-dial.py','--check'])
    assert check['exit']==0
    mapping=json.loads(check['out'])['mapping']
    assert mapping['net']=='wwan1' and mapping['qmi']=='cdc-wdm0' and mapping['at']=='ttyUSB7'
    before=snapshot();save('before.json',before)
    assert 'dev eth0' in before['ssh_route']['out']
    assert not any(x.get('dev')=='wwan1' for x in before['routes'])
    assert not next(x['addr_info'] for x in before['addresses'] if x['ifname']=='wwan1')
    (RUN/'resolv.conf.before').write_bytes(Path('/etc/resolv.conf').read_bytes())
    with (RUN/'watchdog.log').open('x') as output:
        p=subprocess.Popen(['/usr/bin/python3',str(RUN/'trial_remote.py'),'watch'],stdout=output,stderr=subprocess.STDOUT,start_new_session=True,close_fds=True)
    save('watchdog.json',dict(pid=p.pid,deadline_seconds=150))
    try:
        DROP.parent.mkdir(parents=True,exist_ok=True)
        with DROP.open('x') as f:f.write(DROP_BODY)
        assert command(['systemctl','daemon-reload'])['exit']==0
        (RUN/'scope-established').touch(exist_ok=False)
        assert command(['udevadm','control','--reload-rules'])['exit']==0
        for node in ('/sys/class/tty/ttyUSB7','/sys/class/usbmisc/cdc-wdm0'):
            assert command(['udevadm','trigger','--action=add',node])['exit']==0
        assert command(['udevadm','settle','--timeout=10'],timeout=12)['exit']==0
        alias=command(['systemctl','show',r'dev-rm520n\x2dqmi.device','-p','ActiveState','-p','SubState'])
        assert 'ActiveState=active' in alias['out'],'QMI device alias not active'
        with FLAG.open('x') as f:f.write(TOKEN)
        start=command(['systemctl','start','--no-block','ec20']);save('start.json',start)
        assert start['exit']==0
        began=time.monotonic();probed=False
        while time.monotonic()-began<60:
            item=snapshot();item['elapsed_s']=time.monotonic()-began
            with (RUN/'samples.jsonl').open('a') as f:f.write(json.dumps(item,ensure_ascii=False)+'\n')
            ips=[a['local'] for x in item['addresses'] if x['ifname']=='wwan1' for a in x['addr_info'] if a['family']=='inet']
            print(json.dumps(dict(elapsed_s=item['elapsed_s'],state=item['state']['out'],wwan1_ipv4=ips)),flush=True)
            if ips and not probed:
                data_probes();probed=True
            if 'ActiveState=failed' in item['state']['out']:break
            time.sleep(4)
        collect_logs('during_logs.json')
        save('trial_result.json',dict(probes_performed=probed,elapsed_s=time.monotonic()-began,final_during=snapshot()))
    except BaseException as e:
        save('trial_error.json',dict(type=type(e).__name__,message=str(e)))
        collect_logs('failure_logs.json')
        raise
    finally:
        cleanup('controller_finally')
        collect_logs('after_logs.json')

if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='watch':watch()
    else:main()
