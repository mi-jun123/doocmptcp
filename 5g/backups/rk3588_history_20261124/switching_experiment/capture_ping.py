"""Bounded Linux ICMP/VPN header capture; stores no application payload."""
import argparse
import json
import socket
import struct
import time
from common import now


def decode(data,address):
    if len(data)<28 or data[0]>>4!=4:return None
    ihl=(data[0]&15)*4
    if ihl<20 or len(data)<ihl+8 or struct.unpack('!H',data[6:8])[0]&0x1fff:return None
    source=socket.inet_ntoa(data[12:16]);dest=socket.inet_ntoa(data[16:20])
    row={'interface':address[0],'direction':'out' if address[2]==4 else 'in','source':source,'destination':dest}
    if data[9]==1 and {source,dest}=={'10.0.0.4','10.0.0.2'}:
        kind,code,_,ident,seq=struct.unpack('!BBHHH',data[ihl:ihl+8])
        if kind not in [0,8]:return None
        row.update(protocol='icmp',icmp_type=kind,icmp_id=ident,seq=seq)
    elif data[9]==17 and '47.102.118.202' in [source,dest]:
        sport,dport,_,_=struct.unpack('!HHHH',data[ihl:ihl+8])
        if 51820 not in [sport,dport]:return None
        row.update(protocol='vpn_udp',source_port=sport,destination_port=dport)
    else:return None
    return row


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--seconds',type=float,default=40);a=p.parse_args()
    if not 1<=a.seconds<=130:p.error('seconds=1..130')
    sock=socket.socket(socket.AF_PACKET,socket.SOCK_DGRAM,socket.htons(0x0800));sock.settimeout(.2)
    deadline=time.monotonic()+a.seconds
    print(json.dumps({'kind':'capture_start','at':now(),'t':time.monotonic()}),flush=True)
    try:
        while time.monotonic()<deadline:
            try:data,address=sock.recvfrom(4096)
            except socket.timeout:continue
            t=time.monotonic();row=decode(data,address)
            if row:print(json.dumps(dict(row,kind='packet',t=t,at=now())),flush=True)
    finally:
        sock.close();print(json.dumps({'kind':'capture_stop','at':now(),'t':time.monotonic()}),flush=True)


if __name__=='__main__':main()
