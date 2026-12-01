"""Bounded header-only capture with ETH_P_ALL for both ingress and egress."""
import argparse
import socket
import struct
import time


def capture(seconds, port):
    # ETH_P_IP packet sockets on this board expose ingress only; subscribe to
    # ETH_P_ALL and filter IPv4/UDP in user space to retain PACKET_OUTGOING.
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(0x0003))
    sock.settimeout(.2)
    deadline = time.monotonic() + seconds
    count = 0
    print('capture_backend=linux_af_packet_all headers_only=true', flush=True)
    try:
        while time.monotonic() < deadline:
            try:
                data, address = sock.recvfrom(4096)
            except socket.timeout:
                continue
            if len(data) < 28 or data[0] >> 4 != 4 or data[9] != 17:
                continue
            ihl = (data[0] & 15) * 4
            if ihl < 20 or len(data) < ihl + 8 or struct.unpack('!H', data[6:8])[0] & 0x1fff:
                continue
            source, dest = socket.inet_ntoa(data[12:16]), socket.inet_ntoa(data[16:20])
            sport, dport, length, _ = struct.unpack_from('!HHHH', data, ihl)
            if port not in (sport, dport) and not ('47.102.118.202' in (source, dest) and 51820 in (sport, dport)):
                continue
            direction = 'Out' if address[2] == 4 else 'In'
            print(f'{time.time():.6f} {address[0]} {direction} IP {source}.{sport} > {dest}.{dport}: UDP, length {length-8}', flush=True)
            count += 1
    finally:
        sock.close()
    print(f'captured_headers={count}', flush=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--seconds', type=float, required=True)
    p.add_argument('--port', type=int, default=35924)
    a = p.parse_args()
    if not 1 <= a.seconds <= 120 or not 1024 <= a.port <= 65535:
        p.error('Finite capture bounds')
    capture(a.seconds, a.port)
