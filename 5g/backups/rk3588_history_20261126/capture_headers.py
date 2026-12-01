"""Linux AF_PACKET SOCK_DGRAM IPv4/UDP header-only bounded capture.

Uses stdlib, no libpcap or packet payload logging. Filters the experiment UDP
port and existing WireGuard hub traffic. Root/CAP_NET_RAW is required.
"""
import argparse
import os
from pathlib import Path
import socket
import struct
import time

def capture(seconds,port,hub):
    if os.geteuid()!=0:raise PermissionError('Header capture requires sudo')
    sock=socket.socket(socket.AF_PACKET,socket.SOCK_DGRAM,socket.htons(0x0800));sock.settimeout(.5)
    deadline=time.monotonic()+seconds;count=0
    print('capture_backend=linux_af_packet_l3 headers_only=true',flush=True)
    while time.monotonic()<deadline:
        try:data,address=sock.recvfrom(4096)
        except socket.timeout:continue
        if len(data)<28 or data[0]>>4!=4 or data[9]!=17:continue
        ihl=(data[0]&15)*4
        if ihl<20 or len(data)<ihl+8:continue
        # Noninitial fragments do not contain a UDP header.
        if struct.unpack('!H',data[6:8])[0]&0x1fff:continue
        source=socket.inet_ntoa(data[12:16]);dest=socket.inet_ntoa(data[16:20])
        sport,dport,length,_=struct.unpack('!HHHH',data[ihl:ihl+8])
        if port not in (sport,dport) and not (hub in (source,dest) and 51820 in (sport,dport)):continue
        interface=address[0];direction='Out' if address[2]==4 else 'In'
        print(f'{time.time():.6f} {interface} {direction} IP {source}.{sport} > {dest}.{dport}: UDP, length {length-8}',flush=True);count+=1
    sock.close();print(f'captured_headers={count}',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--seconds',type=float,default=52);p.add_argument('--port',type=int,default=35888);p.add_argument('--hub',default='47.102.118.202');a=p.parse_args()
    if not 1<=a.seconds<=300 or not 1024<=a.port<=65535:p.error('Bounds exceeded')
    socket.inet_aton(a.hub);capture(a.seconds,a.port,a.hub)
