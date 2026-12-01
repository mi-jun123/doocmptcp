"""One immutable cloud receiver archive per cross-flight TC03 round."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile
import time

import manage
from common import digest, identifier, read_json
from flight_control import publish
from tc03_cloud_report_pack import PROJECT, REPORT_ROOT


ARCHIVE = 'receiver_cloud.tar.gz'
ROOTS = ('receiver_cloud','cloud_control')
PACK_TIMEOUT_S = 300
DOWNLOAD_STALL_S = 120
DOWNLOAD_POLL_S = 15
REPORT_PACK = Path(__file__).with_name('tc03_cloud_report_pack.py')

PACK = r'''
import hashlib,json,os,sys,tarfile,tempfile
from pathlib import Path

request=json.load(sys.stdin)
folder=Path(request['destination'])
folder.parent.mkdir(parents=True,exist_ok=True)
if not folder.is_dir():
    with tempfile.TemporaryDirectory(prefix='.packing_',dir=folder.parent) as directory:
        staged=Path(directory)/'ready'
        staged.mkdir()
        archive=staged/'receiver_cloud.tar.gz'
        missing={}
        with tarfile.open(archive,'x:gz',compresslevel=1) as bundle:
            for attempt, row in request['attempts'].items():
                run=Path(row['run'])
                session=row['session']
                if session and not all((run/'receiver_cloud'/session/name).is_file()
                                       for name in ('result.json','frames.jsonl')):
                    raise RuntimeError('Accepted receiver files are missing: '+attempt)
                sources={'receiver_cloud':run/'receiver_cloud',
                         'cloud_control/receiver.json':run/'control/receiver.json',
                         'cloud_control/receiver.log':run/'control/receiver.log'}
                missing[attempt]=[]
                for name,path in sources.items():
                    if path.exists():bundle.add(path,arcname=attempt+'/'+name)
                    else:missing[attempt].append(name)
        h=hashlib.sha256()
        with archive.open('rb') as stream:
            for block in iter(lambda:stream.read(1048576),b''):h.update(block)
        metadata=dict(request=request,bytes=archive.stat().st_size,sha256=h.hexdigest(),missing=missing)
        (staged/'bundle.json').write_text(json.dumps(metadata),encoding='utf-8')
        try:staged.rename(folder)
        except OSError:
            if not (folder/'bundle.json').is_file():raise
metadata=json.loads((folder/'bundle.json').read_text(encoding='utf-8'))
if metadata['request']!=request or (folder/'receiver_cloud.tar.gz').stat().st_size!=metadata['bytes']:
    raise RuntimeError('Published cloud bundle does not match this round')
print(json.dumps(metadata))
'''


def prepare_on_cloud(request):
    wrapper = ("import subprocess,sys; p=subprocess.run(['sudo','-n','python3','-c',"
               +repr(PACK)+"],input=sys.stdin.read(),capture_output=True,text=True,timeout="
               +str(PACK_TIMEOUT_S)+"); print(p.stdout,end=''); print(p.stderr,end='',file=sys.stderr);"
               "raise SystemExit(p.returncode)")
    try:
        return json.loads(manage.cloud(wrapper,json.dumps(request),timeout=PACK_TIMEOUT_S+15))
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('Cloud archive preparation timed out; retry round collection') from exc


def report_helper_path():
    return (PROJECT/'tc03_cloud_v1/report_tools_v1'/('pack_'+digest(REPORT_PACK)+'.py')).as_posix()


def prepare_report_on_cloud(request):
    source = (
        "import hashlib; from pathlib import Path; p=Path("+repr(report_helper_path())+"); "
        "data=p.read_bytes(); "
        "assert hashlib.sha256(data).hexdigest()=="+repr(digest(REPORT_PACK))+", 'Report helper version mismatch'; "
        "exec(compile(data,str(p),'exec'),{'__name__':'__main__'})"
    )
    return json.loads(manage.cloud(source,json.dumps(request),timeout=PACK_TIMEOUT_S))


def download_sftp(argv, commands, partial, offset, size):
    last_size = offset
    last_change = time.monotonic()
    with tempfile.TemporaryFile(mode='w+t',encoding='utf-8',errors='replace') as errors:
        with subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=errors,
                              cwd=partial.parent,text=True,encoding='utf-8') as process:
            try:
                process.stdin.write(commands)
                process.stdin.close()
                while True:
                    try:
                        code = process.wait(timeout=DOWNLOAD_POLL_S)
                    except subprocess.TimeoutExpired:
                        current = partial.stat().st_size if partial.is_file() else 0
                        if current>last_size:
                            last_size = current
                            last_change = time.monotonic()
                            print(f'云端回传 {current/1e6:.1f}/{size/1e6:.1f} MB ({100*current/size:.1f}%)',flush=True)
                        elif time.monotonic()-last_change>=DOWNLOAD_STALL_S:
                            raise RuntimeError('Cloud SFTP made no progress for 120 seconds; retry to resume')
                        continue
                    if code:
                        errors.seek(0)
                        raise RuntimeError('Cloud SFTP interrupted; retry round collection: '+errors.read().strip())
                    return
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()


def transfer_archive(remote, folder, metadata):
    """OpenSSH SFTP appends to a partial file named for the remote SHA-256."""
    expected = metadata['sha256']
    size = metadata['bytes']
    partial = folder/f'{expected}.part'
    if partial.exists() and partial.stat().st_size>size:
        partial.rename(folder/f'{expected}.bad_{time.time_ns()}')
    offset = partial.stat().st_size if partial.exists() else 0
    start = time.monotonic()
    if offset<size:
        argv = [str(manage.openssh('sftp')),'-b','-','-P',str(manage.CLOUD_PORT),
                '-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ProxyJump=none',
                '-o','ProxyCommand=none','-o','ControlPath=none','-o','ConnectTimeout=7',
                '-o','ServerAliveInterval=15','-o','ServerAliveCountMax=3',manage.CLOUD]
        print(f'Cloud round download: {offset}/{size} bytes already local',flush=True)
        download_sftp(argv,f'get -a "{remote}" "{partial.name}"\n',partial,offset,size)
    if not partial.is_file() or partial.stat().st_size!=size:
        raise RuntimeError('Cloud bundle download incomplete; retry round collection')
    if digest(partial)!=expected:
        partial.rename(folder/f'{expected}.bad_{time.time_ns()}')
        raise RuntimeError('Cloud bundle SHA-256 mismatch; retry will download a fresh copy')
    partial.rename(folder/ARCHIVE)
    return {'via':'direct OpenSSH SFTP','resumed_from_bytes':offset,'elapsed_s':time.monotonic()-start}


def attempt_folder(attempt):
    # Avoid repeating the long round prefix in Windows extraction paths.
    return '_'.join(attempt.rsplit('_',2)[-2:])


def unpack(archive, folder, attempts):
    # Read the compressed stream once. Publish only after all members pass validation.
    names = {attempt:attempt_folder(attempt) for attempt in attempts}
    if len(set(names.values())) != len(names):
        raise ValueError('Cloud bundle attempt directories overlap')
    with tempfile.TemporaryDirectory(prefix='.unpack_',dir=folder.parent) as directory:
        staged = Path(directory)/'ready'
        staged.mkdir()
        with tarfile.open(archive,'r|gz') as bundle:
            for member in bundle:
                relative = PurePosixPath(member.name)
                parts = relative.parts
                if (len(parts)<2 or parts[0] not in attempts or parts[1] not in ROOTS
                        or relative.as_posix()!=member.name or '..' in parts
                        or any('\\' in part or ':' in part for part in parts)
                        or not (member.isfile() or member.isdir())):
                    raise ValueError('Unsafe cloud bundle member: '+member.name)
                target = staged.joinpath(names[parts[0]],*parts[1:])
                if not target.resolve().is_relative_to(staged.resolve()):
                    raise ValueError('Cloud bundle member escapes the extraction directory: '+member.name)
                if member.isdir():
                    target.mkdir(parents=True,exist_ok=True)
                else:
                    target.parent.mkdir(parents=True,exist_ok=True)
                    with bundle.extractfile(member) as source, target.open('xb') as output:
                        shutil.copyfileobj(source,output,1024*1024)
        staged.rename(folder)


def fetch(group, attempts, *, report_only=False):
    sources = {identifier(name):{'run':manage.remote_layout(name)['cloud']['run'],
                                'session':identifier(session) if session else None}
               for name,session in sorted(attempts.items())}
    key = hashlib.sha256(json.dumps(sources,sort_keys=True).encode()).hexdigest()
    remote_folder = manage.remote_layout(group.name)['cloud']['run']+'/control/cloud_batch_'+key
    request = {'destination':remote_folder,'attempts':sources}
    folder = group/'cloud_archive'
    if report_only:
        remote_folder = (REPORT_ROOT/group.name/key).as_posix()
        request.update(destination=remote_folder,group=group.name,scope='report')
        folder = group/'cloud_report'
    folder.mkdir(exist_ok=True)
    archive = folder/ARCHIVE
    receipt = folder/'bundle.json'
    metadata = read_json(receipt) if receipt.is_file() else {}
    valid = (metadata.get('request')==request and archive.is_file()
             and archive.stat().st_size==metadata.get('bytes') and digest(archive)==metadata.get('sha256'))
    if not valid:
        metadata = (prepare_report_on_cloud if report_only else prepare_on_cloud)(request)
        if (metadata['request']!=request or type(metadata['bytes']) is not int or metadata['bytes']<=0
                or not re.fullmatch(r'[a-f0-9]{64}',metadata['sha256']) or set(metadata['missing'])!=set(attempts)):
            raise ValueError('Cloud bundle receipt is inconsistent')
        if archive.is_file():
            if archive.stat().st_size==metadata['bytes'] and digest(archive)==metadata['sha256']:
                metadata['transfer']={'via':'previously verified local copy'}
            else:
                archive.rename(folder/f'bad_{time.time_ns()}.tar.gz')
        if not archive.is_file():
            metadata['transfer'] = transfer_archive(remote_folder+'/'+ARCHIVE,folder,metadata)
        publish(receipt,metadata)
    extracted = folder/('unpacked_'+metadata['sha256'][:16])
    if not extracted.is_dir():
        try:
            unpack(archive,extracted,attempts)
        except tarfile.TarError as exc:
            raise ValueError('Cloud bundle could not be extracted: '+str(exc)) from exc
    return extracted,metadata


def link_or_copy(source, destination):
    target = Path(destination)
    if target.is_file():
        if not target.samefile(source) and digest(target)!=digest(source):
            raise ValueError('Local cloud file conflicts with the verified archive: '+str(target))
        return destination
    try:
        os.link(source,destination)
    except OSError:
        with tempfile.TemporaryDirectory(prefix='.copy_',dir=target.parent) as directory:
            staged = Path(directory)/'file'
            shutil.copyfile(source,staged)
            staged.rename(target)
    return destination


def attach(extracted, attempt, collection):
    for name in ROOTS:
        source = extracted/attempt_folder(attempt)/name
        if source.is_dir():
            shutil.copytree(source,collection/name,dirs_exist_ok=True,copy_function=link_or_copy)
