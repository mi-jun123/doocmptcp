"""Read RX201 dialer logs and recovery prerequisites, excluding credentials."""
import argparse
import getpass
import json
import os
import re
import shlex

from remote201 import Boards, HOSTS, ROOT, save, stamp


def main(run_id):
    out=ROOT/'experiments/new_runs/rk3588'/run_id
    out.mkdir(parents=True,exist_ok=False)
    source=r'''import pathlib,subprocess,json,re,hashlib
result={}
p=subprocess.run(['systemctl','show','ec20.service','-p','MainPID','-p','Type','-p','KillMode','-p','TimeoutStopUSec','-p','Restart','-p','FragmentPath','--no-pager'],capture_output=True,text=True,timeout=5)
result['service_properties']={'exit':p.returncode,'stdout':p.stdout}
fields=dict(s.split('=',1) for s in p.stdout.splitlines() if '=' in s)
unit=pathlib.Path(fields['FragmentPath'])
result['unit_sha256']=hashlib.sha256(unit.read_bytes()).hexdigest()
pid=int(fields['MainPID']);args=(pathlib.Path('/proc')/str(pid)/'cmdline').read_bytes().split(b'\0')
result['dialer_executable']=args[0].decode(errors='replace')
log_root=pathlib.Path('/tmp/quectel-CM_log')
if b'-f' in args:
 candidate=pathlib.Path(args[args.index(b'-f')+1].decode())
 if candidate.is_absolute() and str(candidate).startswith('/tmp/'):log_root=candidate
result['log_root']=str(log_root)
files=[log_root] if log_root.is_file() else sorted([p for p in log_root.glob('*') if p.is_file()],key=lambda p:p.stat().st_mtime,reverse=True)[:2]
allowed=re.compile(r'SIMStatus|RegistrationState|PSAttached|SetupDataCall|QueryDataCall|ConnectionStatus|Error|failed|failure|Disconnected|Connected|IPv4|WDS|DataCap|DataCall|DHCP|udhcpc',re.I)
private=re.compile(r'password|passwd|secret|private.?key|IMSI|ICCID|QCCID|CIMI|auth|profile|APN',re.I)
result['logs']=[]
for path in files:
 with path.open('rb') as f:
  f.seek(max(0,path.stat().st_size-131072));data=f.read()
 lines=[s for s in data.decode(errors='replace').splitlines() if allowed.search(s) and not private.search(s)]
 result['logs'].append({'path':str(path),'size_bytes':path.stat().st_size,'status_lines':lines[-100:]})
helper=pathlib.Path('/usr/share/udhcpc/default_quectel-CM.script')
body=helper.read_text()
result['dhcp_helper']={'sha256':hashlib.sha256(helper.read_bytes()).hexdigest(),
 'network_lines':[s for s in body.splitlines() if re.search(r'ifconfig|route (?:del|add)|RESOLV_CONF|HOOK_DIR',s)],
 'hooks':[{'path':str(x),'sha256':hashlib.sha256(x.read_bytes()).hexdigest()} for x in pathlib.Path(str(helper)+'.d').glob('*') if x.is_file()]}
print(json.dumps(result))'''
    (out/'source.py').write_text(source+'\n',encoding='utf-8')
    pw=os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('SSH password: ')
    b=Boards.__new__(Boards);b.clients,b.events={},[]
    try:
        b.clients['peer']=Boards.connect(HOSTS['peer'],pw)
        result=b.execute('peer','sudo -n python3 -c '+shlex.quote(source),check=False,timeout=20)
        save(out/'result.json',result)
        print(result['stdout'],flush=True)
        if result['stderr']:print(result['stderr'],flush=True)
        return result['exit']
    finally:
        b.close();pw=None
        save(out/'scope.json',dict(at=stamp(),read_only=True,credentials_filtered=True))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-id',required=True);a=p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',a.run_id):p.error('Invalid run ID')
    raise SystemExit(main(a.run_id))
