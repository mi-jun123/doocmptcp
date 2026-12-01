"""Use the same framed workload for local TCP, forwarded TCP and MPTCP."""

import argparse
from pathlib import Path
import signal
import socket
import time

from common import read_json
from native import diagnostic, open_socket
import parallel_tcp as workload


def mptcp_sample(sock, sending):
    native = diagnostic(sock)
    local, peer = sock.getsockname(), sock.getpeername()
    primary = next((item for item in native.get('subflows', [])
                    if (item['local']['address'], item['local']['port']) == local
                    and (item['remote']['address'], item['remote']['port']) == peer), None)
    info = native.get('mptcp', {})
    if sending and (not primary or info.get('fallback', True) or not info.get('remote_key_received')):
        raise OSError('Native single-subflow MPTCP is not verified on the sender')
    sample = (primary or {}).get('tcp', {}).copy()
    sample.update(local=list(local), peer=list(peer), protocol=sock.getsockopt(socket.SOL_SOCKET, socket.SO_PROTOCOL),
                  cc=sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_CONGESTION, 64).split(b'\0')[0].decode(),
                  sndbuf=sock.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF), diagnostic=native)
    return sample


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('role', choices=('send', 'receive'))
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--release-file', type=Path)
    args = parser.parse_args()
    config = read_json(args.config)
    protocol = config['transport']
    if (config['server_ipv4'], config['server_port']) != ('49.235.168.27', 35943) or protocol not in ('tcp', 'mptcp'):
        raise ValueError('Unexpected experiment endpoint or transport')
    signal.signal(signal.SIGTERM, lambda *_: workload.CANCEL.set())

    def make_socket():
        return open_socket(protocol)

    def diagnose(sock):
        return workload.tcp_diag(sock) if protocol == 'tcp' else mptcp_sample(sock, args.role == 'send')

    def wait_for_release():
        deadline = time.monotonic() + 20
        while not workload.CANCEL.is_set() and time.monotonic() < deadline:
            if args.release_file.is_file():
                return
            workload.CANCEL.wait(.05)
        raise TimeoutError('Control connection release was not confirmed')

    if args.role == 'send':
        result = workload.send(config, args.output, make_socket=make_socket, diagnose=diagnose)
    else:
        result = workload.receive(config, args.output, make_socket=make_socket, diagnose=diagnose,
                                  before_accept=wait_for_release if args.release_file else None)
    print(result['status'], flush=True)
    return 0 if result['status'] == 'COMPLETE' else 2


if __name__ == '__main__':
    raise SystemExit(main())
