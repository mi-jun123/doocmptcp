import json,os,shlex,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'deployment/rk3588/tc03_v1_3'))
from manage import JumpBoards
folder='/home/firefly/5g-ddqn-lab/parallel_tcp_v1/releases/parallel_tcp_20261103_165650'
code='import subprocess,json;p=subprocess.run(["python3","test_parallel.py"],cwd='+repr(folder)+',capture_output=True,text=True,timeout=25);print(json.dumps({"exit":p.returncode,"stdout":p.stdout,"stderr":p.stderr}))'
b=JumpBoards(os.environ['RK3588_SSH_PASSWORD'],entry='201')
try:r=b.execute('client','python3 -c '+shlex.quote(code),check=False,timeout=35);print(r['stdout'])
finally:b.close()
(ROOT/'experiments/new_runs/rk3588/parallel_tcp_20261103_165650/board_test_failure.json').write_text(r['stdout'],encoding='utf-8')
