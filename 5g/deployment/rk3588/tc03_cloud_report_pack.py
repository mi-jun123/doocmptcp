"""Publish a report-only TC03 archive from completed receiver sessions."""

import hashlib
import json
from pathlib import Path
import re
import sys
import tarfile
import tempfile


PROJECT = Path('/home/ubuntu/5g-ddqn-lab')
REPORT_ROOT = PROJECT/'tc03_cloud_v1/report_archives_v1'
ARCHIVE = 'receiver_cloud.tar.gz'
FILES = ('frames.jsonl', 'result.json')


def pack(request):
    folder = Path(request['destination'])
    folder.parent.mkdir(parents=True, exist_ok=True)
    if not folder.is_dir():
        with tempfile.TemporaryDirectory(prefix='.packing_', dir=folder.parent) as temp:
            staged = Path(temp)/'ready'
            staged.mkdir()
            archive = staged/ARCHIVE
            with tarfile.open(archive, 'x:gz', compresslevel=1) as bundle:
                for attempt, row in request['attempts'].items():
                    session = row['session']
                    for name in FILES:
                        source = Path(row['run'])/'receiver_cloud'/session/name
                        if not source.is_file():
                            raise FileNotFoundError(f'Missing report evidence: {attempt}/{session}/{name}')
                        bundle.add(source, arcname=f'{attempt}/receiver_cloud/{session}/{name}')
            with archive.open('rb') as stream:
                sha256 = hashlib.sha256()
                for block in iter(lambda: stream.read(1024*1024), b''):
                    sha256.update(block)
            metadata = {'request':request, 'bytes':archive.stat().st_size, 'sha256':sha256.hexdigest(),
                        'missing':{attempt:[] for attempt in request['attempts']}}
            (staged/'bundle.json').write_text(json.dumps(metadata), encoding='utf-8')
            try:
                staged.rename(folder)
            except OSError:
                if not (folder/'bundle.json').is_file():
                    raise
    metadata = json.loads((folder/'bundle.json').read_text(encoding='utf-8'))
    if metadata['request'] != request or (folder/ARCHIVE).stat().st_size != metadata['bytes']:
        raise ValueError('Published report archive does not match the request')
    return metadata


def validate(request):
    attempts = request['attempts']
    if request.get('scope') != 'report' or len(attempts) != 3:
        raise ValueError('Report archive requires three completed stages')
    group = request['group']
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,45}', group):
        raise ValueError('Invalid report round')
    stages = set()
    for attempt, row in attempts.items():
        match = re.fullmatch(re.escape(group)+r'_([ABC])_[a-f0-9]{10}', attempt)
        if not match or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', row['session']):
            raise ValueError('Invalid report session')
        stages.add(match[1])
        if Path(row['run']) != PROJECT/'runs'/attempt:
            raise ValueError('Invalid receiver directory')
    key = hashlib.sha256(json.dumps(attempts, sort_keys=True).encode()).hexdigest()
    expected = REPORT_ROOT/group/key
    if stages != {'A','B','C'} or Path(request['destination']) != expected:
        raise ValueError('Invalid report archive destination')


if __name__ == '__main__':
    request = json.load(sys.stdin)
    validate(request)
    print(json.dumps(pack(request)))
