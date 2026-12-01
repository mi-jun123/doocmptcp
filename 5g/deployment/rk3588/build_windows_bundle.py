"""Package the current Windows controllers without credentials or run data."""
import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ENTRIES = (
    'experiment_panel.py','experiment_panel_demo.py','open_experiment_panel_batch_live.cmd','setup_experiment_panel.cmd',
    'run_flight_batch.ps1','tc03_flight_batch.py','tc03_cloud_bundle.py','tc03_cloud_report_pack.py',
    'init_board_credential.ps1','board_credential_path.ps1',
    'event_trace_201_v1/remote201.py','tc04_air_v1/access.py','tc04_air_v1/air.py',
    'tc04_air_v1/board_agent.py','tc04_air_v1/run_local.ps1',
    'tc04_v3/capture.py','tc04_v3/endpoint.py','tc04_v3/health_v2.py','tc04_v3/natural.py',
    'tc04_v3/report.py','tc04_v3/run_suite.py','tc04_v3/wire.py',
    'tc03_cloud_v1/README.md','tc03_cloud_v1/profiles/05_flight.json',
    'README.md','切换测试_经典版.ps1','切换测试_进阶版.ps1',
)


def build(output):
    files = [HERE/name for name in ENTRIES]
    for name in ('tc03_cloud_v1','csv_records'):
        files.extend(p for p in (HERE/name).glob('*.py') if not p.name.startswith('test_'))
    for name in ('tc04_flight_v2','tc04_flight_v1'):
        files.extend(p for p in (HERE/name).glob('*.py') if not p.name.startswith('test_'))
        files.extend((HERE/name).glob('*.ps1'))
    files.extend((HERE/'tc04_flight_v2/profiles').glob('*.json'))
    files.append(HERE/'tc04_flight_v2/README.txt')
    output.parent.mkdir(parents=True,exist_ok=True)
    with ZipFile(output,'x',compression=ZIP_DEFLATED) as archive:
        for path in sorted(files):
            archive.write(path,path.relative_to(ROOT).as_posix())
        archive.write(HERE/'windows_portable.md','README.md')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True,type=Path)
    build(parser.parse_args().output)
