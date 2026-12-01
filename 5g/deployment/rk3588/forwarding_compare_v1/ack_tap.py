"""Capture both directions of a single TC03 test port for a bounded window."""

import argparse
from pathlib import Path
import signal
from threading import Event
import time

from capture import HeaderObserver
from cellular_lease import SERVER, cellular
from common import Log, write_json


def capture(folder, gateway):
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    folder.mkdir(exist_ok=False)
    observer = HeaderObserver(folder, 35943, gateway_server=SERVER, gateway_uplink='wwan0') if gateway else (
        HeaderObserver(folder, 35943, capture_interface='eth0'))
    monitor = Log(folder / 'cellular.jsonl') if gateway else None
    observer.start()
    write_json(folder / 'ready.json', {'ready_ns': time.monotonic_ns()})
    deadline = time.monotonic() + 110
    try:
        while not stop.is_set() and time.monotonic() < deadline and not observer.error:
            if monitor:
                try:
                    monitor.add('CELLULAR', state=cellular())
                except Exception as error:
                    monitor.add('ERROR', error=str(error))
            stop.wait(1)
    finally:
        observer.stop.set()
        observer.thread.join(timeout=2)
        record = observer.forward_result()
        observer.close()
        if monitor:
            monitor.close()
        write_json(folder / 'result.json', record)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--gateway', action='store_true')
    args = parser.parse_args()
    capture(args.folder, args.gateway)
