"""Shared paths and evidence helpers; runtime stays in the verified parent folder."""
import datetime
import hashlib
import json
from pathlib import Path
import re
import sys

HERE=Path(__file__).resolve().parent
RUNTIME=HERE.parent
sys.path.insert(0,str(RUNTIME))
from network_lab import snapshot

ROLES={
    'client':{'management':'192.168.50.206','vip':'10.0.0.4','peer_vip':'10.0.0.2','radio_peer':'192.168.1.204'},
    'peer':{'management':'192.168.50.204','vip':'10.0.0.2','peer_vip':'10.0.0.4','radio_peer':'192.168.1.206'},
}


def now():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat()


def run_id(value):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,70}',value):raise ValueError('Run ID must be 1..70 letters/digits/_/-')
    return value


def write(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf8')


def evidence_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
