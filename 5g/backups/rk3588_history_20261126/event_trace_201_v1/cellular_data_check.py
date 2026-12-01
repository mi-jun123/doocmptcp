"""Read-only modem/session/host comparison and finite DNS/TCP probes on both boards."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import getpass
import hashlib
import json
import os
import re
import shlex

from remote201 import Boards, HOSTS, ROOT, save, stamp


def main(run_id):
    output=ROOT/'experiments/new_runs/rk3588'/run_id
    output.mkdir(parents=True,exist_ok=False)
    origin=ROOT/'experiments/new_runs/rk3588/wg201_20261026_01/27_final_connectivity.sh'
    text=origin.read_text(encoding='utf-8')
    at=text.split("python3 - <<'PY'\n",1)[1].split('\nPY\n',1)[0]
    at=at.replace("'AT+CGATT?','AT+QNWINFO'", "'AT+CGATT?','AT+CGACT?','AT+CGPADDR','AT+CGDCONT?','AT+CGCONTRDP','AT+QCFG=\"usbnet\"','AT+QNWINFO'")
    (output/'at_queries_source.py').write_text(at+'\n',encoding='utf-8')
    host=r'''import pathlib,subprocess,json,re,time
result={'monotonic_s':time.monotonic(),'sysfs':{}}
for name in ('qmi/raw_ip','address','flags','type','operstate','carrier','mtu'):
 p=pathlib.Path('/sys/class/net/wwan0')/name
 try:result['sysfs'][name]=p.read_text().strip()
 except OSError as exc:result['sysfs'][name]={'error':str(exc)}
commands={'neighbors':['ip','-j','neigh','show','dev','wwan0'],
 'services':['systemctl','show','ec20.service','wg-quick@wg0','-p','ActiveState','-p','SubState','-p','MainPID','--no-pager'],
 'counters':['ip','-s','-j','link','show','dev','wwan0']}
for key,cmd in commands.items():
 p=subprocess.run(cmd,capture_output=True,text=True,timeout=6)
 result[key]={'exit':p.returncode,'stdout':p.stdout,'stderr':p.stderr}
p=subprocess.run(['journalctl','-u','ec20.service','-b','--no-pager','-n','400','-o','short-monotonic'],capture_output=True,text=True,timeout=10)
allowed=re.compile(r'SIMStatus|RegistrationState|PSAttached|requestSetupDataCall|QMI.*Error|failed|failure|ERROR|requestSetEthMode|udhcpc|not.*attached|Disconnected|timed out|IPv4Address|IPv4Gateway|IPv4SubnetMask|IPv4PrimaryDNS|IPv4SecondaryDNS',re.I)
private=re.compile(r'password|passwd|secret|privatekey|IMSI|ICCID|QCCID|CIMI|auth|profile|APN',re.I)
result['dialer_journal']={'exit':p.returncode,'filtered_status_lines':[s for s in p.stdout.splitlines() if allowed.search(s) and not private.search(s)][-80:]}
print(json.dumps(result))'''
    probes=r'''import socket,struct,json,time,errno
results=[]
for target in ('112.4.12.200','112.4.1.36','223.5.5.5'):
 sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
 item={'test':'dns_udp','interface':'wwan0','target':target,'port':53,'question':'example.com A'}
 try:
  sock.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b'wwan0\0');sock.settimeout(2)
  packet=struct.pack('!HHHHHH',2027,0x0100,1,0,0,0)+b'\x07example\x03com\0'+struct.pack('!HH',1,1)
  t=time.monotonic();sock.sendto(packet,(target,53));data,peer=sock.recvfrom(2048)
  item.update(elapsed_ms=(time.monotonic()-t)*1000,source=list(peer),response_bytes=len(data),transaction_matches=len(data)>=12 and struct.unpack('!H',data[:2])[0]==2027)
  if len(data)>=12:item.update(rcode=struct.unpack('!H',data[2:4])[0]&15,answer_count=struct.unpack('!H',data[6:8])[0])
 except OSError as exc:item.update(error=type(exc).__name__+': '+str(exc))
 finally:sock.close()
 results.append(item)
sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
item={'test':'tcp_connect_only','interface':'wwan0','target':'223.5.5.5','port':443,'sends_http_or_ssh_commands':False}
try:
 sock.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b'wwan0\0');sock.settimeout(2)
 t=time.monotonic();sock.connect(('223.5.5.5',443));item.update(connected=True,elapsed_ms=(time.monotonic()-t)*1000)
except OSError as exc:item.update(connected=False,error=type(exc).__name__+': '+str(exc),errno=exc.errno)
finally:sock.close()
results.append(item)
print(json.dumps(results))'''
    # Raw Python sources are sent as argv with shell quoting, never via interpolation.
    (output/'host_source.py').write_text(host+'\n',encoding='utf-8')
    (output/'probes_source.py').write_text(probes+'\n',encoding='utf-8')
    password=os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('SSH password: ')
    boards=Boards(password)
    def inspect(role):
        before=boards.snapshot(role)
        save(output/(role+'_before.json'),before)
        results={}
        for key,source,timeout in (('host',host,20),('at',at,55),('data_probes',probes,15)):
            value=boards.execute(role,'sudo -n python3 -c '+shlex.quote(source),check=False,timeout=timeout)
            save(output/(role+'_'+key+'.json'),value)
            results[key]=dict(exit=value['exit'],stdout=value['stdout'],stderr=value['stderr'])
        after=boards.snapshot(role)
        save(output/(role+'_after.json'),after)
        results['routes_unchanged']=json.loads(before['commands']['routes']['stdout'])==json.loads(after['commands']['routes']['stdout'])
        return results
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs={r:pool.submit(inspect,r) for r in HOSTS}
            results={r:j.result() for r,j in jobs.items()}
        save(output/'summary.json',dict(at=stamp(),roles=results,network_configuration_changed=False,modem_configuration_changed=False))
        print(json.dumps(results,ensure_ascii=False),flush=True)
    finally:
        save(output/'orchestration.json',boards.events)
        boards.close()
        password=None


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-id',required=True)
    a=p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',a.run_id):p.error('Invalid run ID')
    main(a.run_id)
