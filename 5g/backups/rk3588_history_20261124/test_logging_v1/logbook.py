"""Append-only test evidence logbook. No SSH, network or switching control."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import uuid

STREAMS=('events','packets','paths','sync','positions','resets','evidence')
SECRET_KEYS={'password','passwd','private_key','privatekey','access_token','secret','ssh_password'}


def utc():return datetime.datetime.now(datetime.timezone.utc).isoformat()
def save_new(path,value):
    with path.open('x',encoding='utf-8') as f:json.dump(value,f,ensure_ascii=False,indent=2);f.write('\n')
def check_secrets(value):
    if isinstance(value,dict):
        for key,item in value.items():
            if key.lower() in SECRET_KEYS and item not in (None,'','(hidden)','[REDACTED]'):
                raise ValueError('Credential field is not allowed: '+key)
            check_secrets(item)
    elif isinstance(value,list):
        for item in value:check_secrets(item)
def load_rows(path):
    rows=[]
    with path.open(encoding='utf-8') as f:
        for number,line in enumerate(f,1):
            if line.strip():rows.append(dict(json.loads(line),_line=number))
    return rows
def hash_file(path):
    digest=hashlib.sha256()
    with path.open('rb') as f:
        for data in iter(lambda:f.read(1024*1024),b''):digest.update(data)
    return digest.hexdigest()


class Logbook:
    def __init__(self,folder):
        self.folder=Path(folder)
        self.metadata=json.loads((self.folder/'metadata.json').read_text(encoding='utf-8'))

    @classmethod
    def create(cls,folder,metadata):
        folder=Path(folder);check_secrets(metadata)
        if metadata.get('threshold_ms',500)!=500:raise ValueError('This test outline uses inclusive500ms')
        folder.mkdir(parents=True,exist_ok=False)
        value=dict(metadata,schema_version=1,threshold_ms=500,stable_packet_count=5,
                   planned_probe_interval_ms=10,created_at_utc=utc(),log_only=True)
        save_new(folder/'metadata.json',value)
        (folder/'raw').mkdir()
        for stream in STREAMS:(folder/(stream+'.jsonl')).touch(exist_ok=False)
        return cls(folder)

    def writable(self):
        if (self.folder/'seal.json').exists():raise PermissionError('Sealed logbook is immutable')

    def append(self,stream,record):
        self.writable()
        if stream not in STREAMS:raise ValueError('Unknown stream')
        if not isinstance(record,dict):raise ValueError('Record must be an object')
        check_secrets(record)
        value=dict(record)
        value.setdefault('record_id',uuid.uuid4().hex)
        value['saved_at_utc']=utc()  # This is archive time, never a replacement for measurement time.
        data=(json.dumps(value,ensure_ascii=False,allow_nan=False)+'\n').encode('utf-8')
        fd=os.open(self.folder/(stream+'.jsonl'),os.O_WRONLY|os.O_APPEND)
        try:
            written=os.write(fd,data)
            if written!=len(data):raise OSError('Incomplete record write')
            if stream in ('events','paths','sync','resets'):os.fsync(fd)
        finally:os.close(fd)
        return value['record_id']

    def attach(self,source,kind,node_id=None):
        self.writable();source=Path(source).resolve()
        if '.local' in source.parts or source.name.lower() in ('wg0.conf','.env') or source.suffix.lower() in ('.pem','.key') or 'credentials' in source.name.lower():
            raise ValueError('Credential/configuration secret file cannot be archived')
        original=source.stat()
        digest=hash_file(source);evidence_id='ev_'+uuid.uuid4().hex
        name=evidence_id+'_'+source.name
        target=self.folder/'raw'/name
        with source.open('rb') as src,target.open('xb') as dst:shutil.copyfileobj(src,dst)
        final=source.stat()
        if (original.st_size,original.st_mtime_ns)!=(final.st_size,final.st_mtime_ns) or hash_file(target)!=digest:
            raise RuntimeError('Source changed during archiving; leave partial evidence, do not certify it')
        self.append('evidence',dict(record_id=evidence_id,kind=kind,node_id=node_id,
                                   relative_path='raw/'+name,original_path=str(source),bytes=original.st_size,sha256=digest))
        return evidence_id

    def seal(self):
        self.writable()
        files={p.relative_to(self.folder).as_posix():hash_file(p) for p in sorted(self.folder.rglob('*')) if p.is_file()}
        save_new(self.folder/'seal.json',dict(sealed_at_utc=utc(),files=files))


def verify(folder):
    folder=Path(folder)
    seal=json.loads((folder/'seal.json').read_text(encoding='utf-8'))
    problems=[]
    actual={p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file() and p!=folder/'seal.json'}
    if actual!=set(seal['files']):problems.append('Sealed file set changed')
    for name,expected in seal['files'].items():
        path=(folder/name).resolve()
        if not path.is_relative_to(folder.resolve()):problems.append('Unsafe manifest path: '+name);continue
        if not path.is_file() or hash_file(path)!=expected:problems.append('Hash mismatch/missing: '+name)
    for item in load_rows(folder/'evidence.jsonl'):
        path=(folder/item['relative_path']).resolve()
        if not path.is_relative_to(folder.resolve()) or not path.is_file() or hash_file(path)!=item['sha256']:
            problems.append('Raw evidence mismatch: '+item['record_id'])
    return problems


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='action',required=True)
    p=sub.add_parser('init');p.add_argument('--folder',type=Path,required=True);p.add_argument('--metadata',type=Path,required=True)
    p=sub.add_parser('append');p.add_argument('--folder',type=Path,required=True);p.add_argument('--stream',choices=STREAMS,required=True);p.add_argument('--input',type=Path,required=True)
    p=sub.add_parser('attach');p.add_argument('--folder',type=Path,required=True);p.add_argument('--source',type=Path,required=True);p.add_argument('--kind',required=True);p.add_argument('--node')
    for command in ('seal','verify'):
        p=sub.add_parser(command);p.add_argument('--folder',type=Path,required=True)
    args=parser.parse_args()
    if args.action=='init':Logbook.create(args.folder,json.loads(args.metadata.read_text(encoding='utf-8')))
    elif args.action=='append':
        book=Logbook(args.folder)
        for row in load_rows(args.input):row.pop('_line',None);book.append(args.stream,row)
    elif args.action=='attach':print(Logbook(args.folder).attach(args.source,args.kind,args.node))
    elif args.action=='seal':Logbook(args.folder).seal()
    else:
        errors=verify(args.folder);print(json.dumps(dict(errors=errors,verified=not errors),ensure_ascii=False));raise SystemExit(2 if errors else 0)
