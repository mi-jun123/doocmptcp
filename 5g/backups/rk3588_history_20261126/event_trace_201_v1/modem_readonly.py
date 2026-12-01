"""Reuse the validated read-only AT block on RX201; no modem or service reset."""
import argparse
import getpass
import hashlib
import os
from pathlib import Path
import re
import shlex

from remote201 import Boards, HOSTS, ROOT, save, stamp


def main(run_id):
    output=ROOT/'experiments/new_runs/rk3588'/run_id
    output.mkdir(parents=True,exist_ok=False)
    origin=ROOT/'experiments/new_runs/rk3588/wg201_20261026_01/27_final_connectivity.sh'
    text=origin.read_text(encoding='utf-8')
    source=text.split("python3 - <<'PY'\n",1)[1].split('\nPY\n',1)[0]
    (output/'at_readonly_source.py').write_text(source+'\n',encoding='utf-8')
    password=os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('SSH password: ')
    boards=Boards.__new__(Boards)
    boards.clients,boards.events={},[]
    try:
        boards.clients['peer']=Boards.connect(HOSTS['peer'],password)
        before=boards.snapshot('peer')
        save(output/'before.json',before)
        result=boards.execute('peer','sudo -n python3 -c '+shlex.quote(source),check=False,timeout=40)
        save(output/'at_queries.json',result)
        after=boards.snapshot('peer')
        save(output/'after.json',after)
        save(output/'scope.json',dict(at=stamp(),host=HOSTS['peer'],source=str(origin),source_sha256=hashlib.sha256(source.encode()).hexdigest(),queries_only=True,modem_configuration_changed=False))
        print(result['stdout'],flush=True)
        print('AT_EXIT='+str(result['exit']),flush=True)
        if result['stderr']:print(result['stderr'],flush=True)
        return result['exit']
    finally:
        boards.close()
        password=None


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-id',required=True)
    a=p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',a.run_id):p.error('Invalid run ID')
    raise SystemExit(main(a.run_id))
