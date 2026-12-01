"""Read-only TC03 capability inventory through 201 and the pinned WireGuard SSH jump."""
import argparse
import json
from pathlib import Path

from manage import connect_control_boards

SOURCE = r'''
import json, pathlib, platform, socket, subprocess
result={'kernel':platform.release(),'python':platform.python_version(),'node':socket.gethostname(),'commands':{},'socket_probe':{}}
commands={
'addresses':['ip','-j','-4','addr'], 'routes':['ip','-j','-4','route'],
'rules':['ip','rule','show'], 'endpoints':['ip','mptcp','endpoint','show'],
'limits':['ip','mptcp','limits','show'], 'cloud_route':['ip','route','get','49.235.168.27'],
'radio_cloud_route':['ip','route','get','49.235.168.27','from','192.168.2.206','oif','eth1'],
'iptables':['sudo','-n','iptables','--version'], 'sudo':['sudo','-n','true'],
'listeners':['ss','-lnt'], 'disk':['df','-Pk','/home/firefly']}
commands.update({
 'buffers':['sysctl','net.core.wmem_max','net.core.rmem_max','net.ipv4.tcp_wmem','net.ipv4.tcp_rmem'],
 'cc':['sysctl','net.ipv4.tcp_available_congestion_control','net.ipv4.tcp_congestion_control'],
 'qdisc':['tc','-s','-d','qdisc','show'],
 'classes5g':['tc','-s','class','show','dev','wwan0'],
 'filters5g':['tc','-s','filter','show','dev','wwan0'],
 'classesradio':['tc','-s','class','show','dev','eth1'],
 'filtersradio':['tc','-s','filter','show','dev','eth1'],
 'module':['modinfo','rmptcp_guard'], 'kernel':['uname','-a']})
result['kernel_build_paths']={}
for name in ('build','source'):
 p=pathlib.Path('/lib/modules')/platform.release()/name
 result['kernel_build_paths'][name]={'exists':p.exists(),'target':str(p.resolve())}
for name,argv in commands.items():
 try:
  p=subprocess.run(argv,capture_output=True,text=True,timeout=5)
  result['commands'][name]={'exit':p.returncode,'stdout':p.stdout,'stderr':p.stderr}
 except Exception as e:result['commands'][name]={'error':str(e)}
for name in ('net/mptcp/enabled','net/mptcp/pm_type','net/ipv4/tcp_available_congestion_control','net/ipv4/ip_forward'):
 try:result[name]=(pathlib.Path('/proc/sys')/name).read_text().strip()
 except OSError as e:result[name]={'missing':str(e)}
try:
 s=socket.socket(socket.AF_INET,socket.SOCK_STREAM,262)
 result['socket_probe']['native_mptcp_created']=True
 try:s.setsockopt(socket.IPPROTO_TCP,13,b'rmptcp_guard');result['socket_probe']['rmptcp_guard_set_per_socket']=True
 except OSError as e:result['socket_probe']['rmptcp_guard_set_per_socket']={'error':str(e)}
 s.close()
except OSError as e:result['socket_probe']['native_mptcp_created']={'error':str(e)}
print(json.dumps(result))
'''

def main():
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=False)
    boards=None
    try:
        boards=connect_control_boards()
        boards.require_air()
        for role,name in [('peer','gateway201'),('client','sender206')]:
            data=json.loads(boards.python(role,SOURCE)['stdout'])
            (a.output/(name+'.json')).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
            print(name+': saved read-only inventory',flush=True)
    except Exception as exc:
        (a.output/'failure.json').write_text(json.dumps({'error':type(exc).__name__+': '+str(exc),
              'inventory_complete':False,'remote_writes':False},ensure_ascii=False,indent=2),encoding='utf-8')
        raise
    finally:
        scope={'ssh_entry':'192.168.50.201','management_topology':'PC_TO_201_TO_206',
               'sender_ssh':'10.0.0.4:22','sender_ssh_transport':'wireguard',
               'remote_writes':False,'network_changed':False,'application_traffic_started':False}
        (a.output/'scope.json').write_text(json.dumps(scope,indent=2),encoding='utf-8')
        if boards:boards.close()

if __name__=='__main__':main()
