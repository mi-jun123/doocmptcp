"""Prepare a hash-guarded, backup-first configuration staging script for .205."""
import base64
import json
from pathlib import Path

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
RUN=ROOT/'experiments/new_runs/rk3588/cellular205_repair_20261028_01'
payload={
 '/etc/systemd/system/ec20.service':(HERE/'ec20.service').read_bytes(),
 '/etc/udev/rules.d/78-rm520n205.rules':(HERE/'78-rm520n205.rules').read_bytes(),
 '/usr/local/libexec/rm520n205-dial.py':(HERE/'rm520n205-dial.py').read_bytes(),
}
prefix='PAYLOAD = '+repr({k:base64.b64encode(v).decode() for k,v in payload.items()})+'\n'
body=r'''import base64,datetime,difflib,hashlib,json,os,pathlib,shutil,subprocess
P=pathlib.Path
RUN=P('/home/firefly/5g-ddqn-lab/runs/cellular205_repair_20261028_01')
BACKUP=RUN/'backup'
RULE=P('/etc/udev/rules.d/77-dongle.rules')
VENDOR=P('/lib/systemd/system/ec20.service')
EXPECTED_RULE='b748e8c0f57a9b5c399b09284ee3db457869d0868547934665368037bbdeda7a'
EXPECTED_UNIT='3d62a22cf14d5aab9fbe868297ebfa1c0d4ea85365eae70296508d92a39ddc46'
def sha(b):return hashlib.sha256(b).hexdigest()
def command(args):
 p=subprocess.run(args,capture_output=True,text=True,timeout=20)
 return dict(exit=p.returncode,out=p.stdout,err=p.stderr)
def save(name,data):
 with (RUN/name).open('x',encoding='utf-8') as f:json.dump(data,f,ensure_ascii=False,indent=2)
assert os.geteuid()==0
assert sha(RULE.read_bytes())==EXPECTED_RULE,'Rule changed since inspection; stop and merge manually'
assert sha(VENDOR.read_bytes())==EXPECTED_UNIT,'Vendor service changed since inspection'
assert not RUN.exists(),'Refusing existing backup/run'
assert not P('/etc/rm520n205/activation-approved').exists(),'Approval gate already exists'
assert command(['systemctl','is-active','ec20'])['out'].strip()=='inactive','Service state changed'
for name in PAYLOAD:
 assert not os.path.lexists(name),'Existing repair file must be reviewed, never overwritten: '+name
before={k:command(args) for k,args in {
 'routes':['ip','-j','-4','route','show','table','main'],
 'addresses':['ip','-j','addr'],
 'ssh_route':['ip','route','get','192.168.50.2'],
 'enabled':['systemctl','is-enabled','ec20'],
}.items()}
assert 'dev eth0' in before['ssh_route']['out'],'Management route is not eth0'
RUN.mkdir(parents=True,mode=0o700);BACKUP.mkdir(mode=0o700)
save('before.json',before)
originals={}
for f in (RULE,VENDOR,P('/usr/share/udhcpc/default_quectel-CM.script')):
 dest=BACKUP/str(f).lstrip('/')
 dest.parent.mkdir(parents=True,exist_ok=True)
 shutil.copy2(f,dest)
 st=f.stat()
 originals[str(f)]=dict(backup=str(dest),sha256=sha(f.read_bytes()),mode=st.st_mode&0o777,uid=st.st_uid,gid=st.st_gid)
save('originals.json',originals)
old=RULE.read_text()
needle='ENV{ID_VENDOR_ID}=="2c7c", ENV{ID_MODEL_ID}=="0801", KERNEL=="ttyUSB2", GOTO="quectel_simdet_start"'
assert old.count(needle)==1
new=old.replace(needle,'# RM520N-CN 2c7c:0801 handled by 78-rm520n205.rules; keep other modem rules unchanged.')
changed={str(RULE):new.encode()}
changed.update({name:base64.b64decode(data) for name,data in PAYLOAD.items()})
diffs={}
try:
 for name,body in changed.items():
    f=P(name);previous=f.read_bytes() if f.exists() else b''
    diffs[name]=''.join(difflib.unified_diff(previous.decode().splitlines(keepends=True),body.decode().splitlines(keepends=True),fromfile=name+' (before)',tofile=name+' (staged)'))
    f.parent.mkdir(parents=True,exist_ok=True)
    temporary=f.with_name(f.name+'.rm520n205-stage')
    assert not temporary.exists()
    with temporary.open('xb') as out:out.write(body)
    os.chmod(temporary,0o755 if name.endswith('.py') else 0o644)
    os.replace(temporary,f)
    assert sha(f.read_bytes())==sha(body)
 P('/etc/rm520n205').mkdir(mode=0o755,exist_ok=True)
 compile(P('/usr/local/libexec/rm520n205-dial.py').read_text(),'/usr/local/libexec/rm520n205-dial.py','exec')
 check=command(['systemd-analyze','verify','/etc/systemd/system/ec20.service'])
 save('systemd_verify.json',check)
 assert check['exit']==0,'systemd verification failed'
 result=command(['systemctl','daemon-reload']);save('daemon_reload.json',result)
 assert result['exit']==0
except BaseException:
 for name in changed:
    f=P(name)
    if name==str(RULE):shutil.copy2(originals[name]['backup'],f)
    elif f.exists() and sha(f.read_bytes())==sha(changed[name]):f.unlink()
 command(['systemctl','daemon-reload'])
 raise
save('diffs.json',diffs)
save('installed.json',{name:sha(data) for name,data in changed.items()})
after={k:command(args) for k,args in {
 'routes':['ip','-j','-4','route','show','table','main'],
 'addresses':['ip','-j','addr'],
 'ssh_route':['ip','route','get','192.168.50.2'],
 'status':['systemctl','show','ec20','-p','ActiveState','-p','MainPID','-p','FragmentPath','-p','UnitFileState','-p','BindsTo','-p','After','-p','ConditionResult'],
 'unit':['systemctl','cat','ec20'],
 'launcher_check':['python3','/usr/local/libexec/rm520n205-dial.py','--check'],
}.items()}
save('after_stage.json',after)
summary=dict(staged=True,approval_gate_present=False,activation_performed=False,
 files={name:sha(data) for name,data in changed.items()},backup=str(BACKUP),
 routes_unchanged=before['routes']['out']==after['routes']['out'],
 addresses_unchanged=before['addresses']['out']==after['addresses']['out'],
 management_route_unchanged=before['ssh_route']['out']==after['ssh_route']['out'],
 systemd_verify=check,launcher_check=after['launcher_check'],diffs=diffs,status=after['status'])
save('stage_summary.json',summary)
print(json.dumps(summary,ensure_ascii=False))
assert summary['routes_unchanged'] and summary['addresses_unchanged'] and summary['management_route_unchanged']
assert after['launcher_check']['exit']==0
'''
target=RUN/'04_stage.py'
with target.open('x',encoding='utf-8') as f:f.write(prefix+body)
print(target)
