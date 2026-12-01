"""Read-only interface/kernel snapshot and five bounded pings per path."""
import argparse
import json
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from remote import Boards, HOSTS, save


def collect(boards, role):
    radio = '192.168.1.204' if role == 'client' else '192.168.1.206'
    vip = '10.0.0.2' if role == 'client' else '10.0.0.4'
    commands = {'links':['ip','-j','link'], 'neighbors':['ip','-j','neigh','show','dev','eth1'],
                'radio_ping':['ping','-n','-I','eth1','-c','5','-i','.2','-W','1',radio],
                'vpn_ping':['ping','-n','-I','wg0','-c','5','-i','.2','-W','1',vip],
                'kernel':['sudo','-n','dmesg','--ctime']}
    source="""import json,subprocess,time
result={'at_unix':time.time(),'commands':{}}
for name,args in COMMANDS.items():
 p=subprocess.run(args,capture_output=True,text=True,timeout=10)
 text=p.stdout
 if name=='kernel':
  text='\\n'.join(line for line in text.splitlines() if any(word in line.lower() for word in ('usb','rndis','eth1','wwan','disconnect','error -'))) 
  text='\\n'.join(text.splitlines()[-100:])
 result['commands'][name]={'exit':p.returncode,'stdout':text,'stderr':p.stderr}
print(json.dumps(result))
""".replace('COMMANDS',repr(commands))
    return json.loads(boards.python(role,source)['stdout'])


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=False)
    boards=Boards(os.environ['RK3588_SSH_PASSWORD'])
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            work={role:pool.submit(collect,boards,role) for role in HOSTS}
            for role,future in work.items():
                result=future.result()
                save(a.output/(role+'.json'),result)
                print(role, {k:v['stdout'] for k,v in result['commands'].items() if k.endswith('_ping')},flush=True)
        save(a.output/'orchestration.json',boards.events)
    finally:
        boards.close()
