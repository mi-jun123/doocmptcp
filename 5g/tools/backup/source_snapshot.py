"""Build a source/plans-only snapshot. Never include experiment data or credentials.

This utility only copies into a new destination. It does not run Git, connect to
devices, edit original files, or rewrite existing snapshots.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import shutil
from zipfile import ZipFile

FOLDERS={'deployment','docs','切换实验','legacy','tools','plotting','assets','demos','backups','dist'}
TEXT_EXT={'.py','.md','.txt','.json','.ps1','.cmd','.bat','.m','.gv','.toml','.ini','.cfg','.service','.rules','.sh','.yml','.yaml'}
ASSET_EXT={'.png','.svg','.pdf','.docx'}
DENIED_PARTS={'.git','.local','.tmp','__pycache__','.venv','node_modules','generated','experiments','outputs','model'}
REPORT_PREFIXES=('03_实验记录','10_备用链路中断短测结果','11_主链路换路实测','14_206201十分钟通信')
SECRET_PATTERNS={
    'private_key':re.compile(rb'-----BEGIN (?:OPENSSH |RSA |EC |DSA )?PRIVATE KEY-----\s+[A-Za-z0-9+/=]{32,}'),
    'github_token':re.compile(rb'(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{50,})'),
    'wireguard_key':re.compile(rb'(?im)^\s*(?:PrivateKey|PresharedKey)\s*=\s*[A-Za-z0-9+/]{40,}={0,2}'),
    'dpapi_value':re.compile(rb'DPAPI:[ \t]*[A-Za-z0-9+/=]{40,}'),
}
PASSWORD=re.compile(rb'''(?i)(?:["']?)(?:password|passwd|passphrase|ssh_password)(?:["']?)\s*[:=]\s*(["'])([^"'\r\n]{3,})\1''')
SAFE_VALUES={b'password',b'passwd',b'test',b'example',b'dummy',b'placeholder',b'not-a-real-password',b'wrong',b'new_password',b'backup_test_credential'}


def secret_types(data):
    found={name for name,pattern in SECRET_PATTERNS.items() if pattern.search(data)}
    for match in PASSWORD.finditer(data):
        value=match[2].lower()
        if value in SAFE_VALUES or any(c in value for c in (b'${',b'%s',b'<',b'getenv',b'environ')):continue
        # Code referring to a mapping key is not a literal credential assignment.
        if value.startswith((b': ',b', ',b' in ',b' if ',b'=')):continue
        found.add('literal_password_candidate')
    return sorted(found)


def selected(path,root):
    rel=path.relative_to(root)
    if any(part in DENIED_PARTS for part in rel.parts):return False,'excluded_data_or_local_state'
    if len(rel.parts)==1:
        return (path.suffix in TEXT_EXT or path.name=='.gitignore'),'root_source_document'
    if rel.parts[0] not in FOLDERS:return False,'outside_source_scope'
    if path.name.startswith(REPORT_PREFIXES):return False,'historical_measurement_report'
    if path.suffix.lower() in ('.csv','.tsv','.pcap','.pcapng','.sqlite','.sqlite3','.db','.pth','.pt','.onnx','.rknn','.part','.pyc'):
        return False,'data_or_model_artifact'
    if path.name.lower() in ('.env','id_rsa','id_ed25519') or path.suffix.lower() in ('.key','.pem','.pfx'):
        return False,'credential_path'
    if path.suffix.lower()=='.zip':return rel.parts[0]=='dist','portable_code_package' if rel.parts[0]=='dist' else 'historical_binary_archive'
    if path.suffix.lower() in TEXT_EXT:return True,'source_or_document'
    if path.suffix.lower() in ASSET_EXT and rel.parts[0] in ('assets','切换实验'):
        return True,'architecture_or_plan_attachment'
    return False,'non_source_artifact'


def archive_secrets(path):
    findings=[]
    try:
        with ZipFile(path) as z:
            for member in z.infolist():
                if member.is_dir():continue
                name=member.filename
                if any(p in {'.local','.ssh'} for p in Path(name).parts):
                    findings.append({'member':name,'types':['credential_path']});continue
                if member.file_size<=8*1024*1024 and Path(name).suffix.lower() in TEXT_EXT:
                    types=secret_types(z.read(member))
                    if types:findings.append({'member':name,'types':types})
    except Exception as exc:
        findings.append({'types':['archive_check_failed'],'error_type':type(exc).__name__})
    return findings


def build(root,destination,audit_path,allow_candidates=False):
    root=Path(root).resolve();destination=Path(destination).resolve()
    if not destination.is_relative_to(root):raise ValueError('Snapshot must stay in workspace staging')
    if destination.exists():raise FileExistsError('Use a fresh snapshot destination')
    files=[];excluded=[];findings=[];sanitized={};sanitization=[]
    candidates=list(p for p in root.iterdir() if p.is_file())
    for folder in sorted(FOLDERS):
        base=root/folder
        if base.is_dir():candidates.extend(p for p in base.rglob('*') if p.is_file())
    for path in sorted(candidates):
        use,reason=selected(path,root);rel=path.relative_to(root).as_posix()
        if not use:
            excluded.append({'path':rel,'reason':reason});continue
        if path.stat().st_size>45*1024*1024:
            excluded.append({'path':rel,'reason':'source_file_unexpectedly_large'});continue
        data=path.read_bytes();original_hash=hashlib.sha256(data).hexdigest()
        types=secret_types(data) if path.suffix.lower() in TEXT_EXT else []
        archive=archive_secrets(path) if path.suffix.lower() in ('.zip','.docx') else []
        if path.name.startswith('test_') and types==['literal_password_candidate'] and not archive:
            # Keep test fixtures usable without publishing any password-like literal.
            for value in {m[2] for m in PASSWORD.finditer(data) if m[2].lower() not in SAFE_VALUES}:
                data=data.replace(value,b'BACKUP_TEST_CREDENTIAL')
            types=secret_types(data)
            sanitized[rel]=data
            sanitization.append({'path':rel,'reason':'test_fixture_credential_replaced_in_snapshot_only',
                                 'source_sha256':original_hash,'backup_sha256':hashlib.sha256(data).hexdigest()})
        if types or archive:
            findings.append({'path':rel,'types':types,'archive_findings':archive})
        files.append({'path':rel,'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()})
    audit={'scope':'source, experiment plans, deployment instructions; NO experiment datasets, measured-result reports, credentials or model weights',
           'destination':str(destination),'files':files,'excluded':excluded,'security_findings':findings,
           'sanitization':sanitization,
           'excluded_entire_trees':['experiments/','outputs/','model/','.git/','.local/','.tmp/'],
           'files_count':len(files),'bytes':sum(r['bytes'] for r in files)}
    audit_path=Path(audit_path);audit_path.parent.mkdir(parents=True,exist_ok=True)
    audit_path.write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding='utf-8')
    if findings and not allow_candidates:
        print(json.dumps({'files':len(files),'bytes':audit['bytes'],'security_findings':findings},ensure_ascii=False,indent=2))
        return 2
    destination.mkdir(parents=True)
    for r in files:
        source=root/r['path'];target=destination/r['path'];target.parent.mkdir(parents=True,exist_ok=True)
        if r['path'] in sanitized:target.write_bytes(sanitized[r['path']])
        else:shutil.copy2(source,target)
        assert hashlib.sha256(target.read_bytes()).hexdigest()==r['sha256']
    (destination/'BACKUP_MANIFEST.json').write_text(json.dumps({k:v for k,v in audit.items() if k not in ('security_findings','destination')},ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'copied_files':len(files),'bytes':audit['bytes'],'destination':str(destination)},ensure_ascii=False))
    return 0


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,required=True);p.add_argument('--destination',type=Path,required=True)
    p.add_argument('--audit',type=Path,required=True);a=p.parse_args()
    raise SystemExit(build(a.root,a.destination,a.audit))
