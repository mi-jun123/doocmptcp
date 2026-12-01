#!/usr/bin/python3
"""Revert this exact staged repair only while ec20 is inactive."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

RUN=Path('/home/firefly/5g-ddqn-lab/runs/cellular205_repair_20261028_01')
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def main():
    active=subprocess.run(['systemctl','is-active','ec20'],capture_output=True,text=True,check=False).stdout.strip()
    if active not in ('inactive','failed'):
        raise RuntimeError('Refusing rollback of an active service; obtain approval to stop it first')
    if Path('/etc/rm520n205/activation-approved').exists():
        raise RuntimeError('Activation gate exists; review activated state before rollback')
    installed=json.loads((RUN/'installed.json').read_text())
    originals=json.loads((RUN/'originals.json').read_text())
    for name,digest in installed.items():
        if sha(Path(name))!=digest:
            raise RuntimeError('File changed after staging; preserve and merge: '+name)
    for name in installed:
        f=Path(name)
        if name in originals:
            backup=Path(originals[name]['backup'])
            if sha(backup)!=originals[name]['sha256']:raise RuntimeError('Backup hash mismatch')
    for name in installed:
        f=Path(name)
        if name in originals:shutil.copy2(originals[name]['backup'],f)
        else:f.unlink()
    subprocess.run(['systemctl','daemon-reload'],check=True)
    subprocess.run(['udevadm','control','--reload-rules'],check=True)
    print('Staged repair reverted; logs and backups retained. No service started or stopped.')

if __name__=='__main__':main()
