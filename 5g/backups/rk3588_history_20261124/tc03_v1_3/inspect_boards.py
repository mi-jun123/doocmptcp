"""Read-only TC03 capability inventory through the selected pinned SSH jump."""
import argparse
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'tc04_air_v1'))
from access import JumpBoards, GROUND, TOPOLOGY

SOURCE = r'''
import json, pathlib, platform, socket, subprocess
result={'kernel':platform.release(),'python':platform.python_version(),'node':socket.gethostname(),'commands':{},'socket_probe':{}}
commands={
'addresses':['ip','-j','-4','addr'], 'routes':['ip','-j','-4','route'],
'rules':['ip','rule','show'], 'endpoints':['ip','mptcp','endpoint','show'],
'limits':['ip','mptcp','limits','show'], 'cloud_route':['ip','route','get','49.235.168.27'],
'radio_cloud_route':['ip','route','get','49.235.168.27','from','192.168.1.206','oif','eth1'],
'iptables':['sudo','-n','iptables','--version'], 'sudo':['sudo','-n','true'],
'listeners':['ss','-lnt'], 'disk':['df','-Pk','/home/firefly']}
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
 try:s.setsockopt(socket.IPPROTO_TCP,13,b'rmptcp');result['socket_probe']['rmptcp_set_per_socket']=True
 except OSError as e:result['socket_probe']['rmptcp_set_per_socket']={'error':str(e)}
 s.close()
except OSError as e:result['socket_probe']['native_mptcp_created']={'error':str(e)}
print(json.dumps(result))
'''

def main():
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=False)
    boards=JumpBoards(os.environ['RK3588_SSH_PASSWORD'])
    try:
        boards.require_air()
        for role,name in [('peer','gateway201'),('client','sender206')]:
            data=json.loads(boards.python(role,SOURCE)['stdout'])
            (a.output/(name+'.json')).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
            print(name+': saved read-only inventory',flush=True)
    finally:
        (a.output/'scope.json').write_text(json.dumps({'ssh_entry':GROUND,'management_topology':TOPOLOGY,'remote_writes':False,'network_changed':False,'application_traffic_started':False},indent=2),encoding='utf-8')
        boards.close()

if __name__=='__main__':main()
