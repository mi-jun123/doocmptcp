"""Use TC03's native MPTCP send/receive sessions on the direct radio link."""

import argparse
from pathlib import Path
import signal
import socket
import threading
import time

from capture import HeaderObserver
from common import key_bytes, now, read_json, snapshot, write_json
from native import open_socket
from receiver import receive_session
from sender import run_case


SENDER = '192.168.2.206'
RECEIVER = '192.168.2.201'
INTERFACE = 'eth1'
PORT = 35953


def receive(output, stop, wait_for_release):
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / 'before.json', snapshot())
    capture = output / 'capture'
    capture.mkdir()
    with open_socket('mptcp') as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, (INTERFACE + '\0').encode())
        listener.bind((RECEIVER, PORT))
        observer = HeaderObserver(capture, PORT, capture_interface=INTERFACE).start()
        try:
            listener.listen(1)
            listener.settimeout(.2)
            write_json(output / 'listening.json', dict(host=RECEIVER, port=PORT, interface=INTERFACE, **now()))
            deadline = time.monotonic() + 30
            while not stop.is_set() and time.monotonic() < deadline:
                if wait_for_release and not (output / 'radio_control_released.json').is_file():
                    stop.wait(.05)
                    continue
                try:
                    conn, peer = listener.accept()
                except socket.timeout:
                    continue
                with conn:
                    if peer[0] != SENDER:
                        continue
                    result = receive_session(conn, output, key_bytes(), 'mptcp', stop, max_session_s=95,
                                             observer=observer)
                    return result['status'] == 'COMPLETE'
            return False
        finally:
            observer.close()
            write_json(output / 'capture_status.json', dict(packets=observer.packets, drops=observer.drops,
                                                           error=observer.error, interface=INTERFACE))
            write_json(output / 'after.json', snapshot())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('role', choices=('sender', 'receiver'))
    parser.add_argument('config', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--wait-for-release', action='store_true')
    args = parser.parse_args()
    conf = read_json(args.config)
    if (conf['server_ipv4'], conf['server_port'], conf['gateway_ipv4'], conf['modes']) != (RECEIVER, PORT, None, ['B']):
        raise ValueError('Unexpected direct radio endpoints or mode')
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    if args.role == 'receiver':
        return receive(args.output, stop, args.wait_for_release)
    case = run_case(conf, 'B', args.output, stop, set_default_cc=False)
    return case['status'] == 'COMPLETE'


if __name__ == '__main__':
    raise SystemExit(0 if main() else 2)
