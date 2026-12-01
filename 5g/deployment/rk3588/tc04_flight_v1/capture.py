"""Full IPv4 packet capture + monotonic index, for experiment UDP ports only."""
import argparse
import json
from pathlib import Path
import socket
import struct
import time


def capture(folder, seconds, ports):
    folder.mkdir(parents=True, exist_ok=False)
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(3))
    sock.settimeout(.2)
    end = time.monotonic()+seconds
    with (folder/'packets.pcap').open('xb') as pcap, (folder/'index.jsonl').open('x') as index:
        pcap.write(struct.pack('<IHHIIII', 0xa1b2c3d4, 2, 4, 0, 0, 65535, 101))
        index.write(json.dumps(dict(kind='capture_start', monotonic_ns=time.monotonic_ns(),
                                     wall_ns=time.time_ns(), boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                                     linktype='RAW_IPV4', ports=ports))+'\n')
        try:
            number = 0
            while time.monotonic()<end:
                try:
                    data, address = sock.recvfrom(65535)
                except socket.timeout:
                    continue
                mono, wall = time.monotonic_ns(), time.time_ns()
                if len(data)<28 or data[0]>>4!=4 or data[9]!=17:
                    continue
                ihl=(data[0]&15)*4
                if ihl<20 or len(data)<ihl+8 or struct.unpack_from('!H',data,6)[0]&0x3fff:
                    continue
                sport,dport,length,_=struct.unpack_from('!HHHH',data,ihl)
                if sport not in ports and dport not in ports:
                    continue
                data=data[:struct.unpack_from('!H',data,2)[0]]
                number+=1
                pcap.write(struct.pack('<IIII',wall//10**9,(wall%10**9)//1000,len(data),len(data))+data)
                record=dict(packet_number=number,monotonic_ns=mono,wall_ns=wall,interface=address[0],
                            direction='out' if address[2]==4 else 'in',source=socket.inet_ntoa(data[12:16]),
                            destination=socket.inet_ntoa(data[16:20]),sport=sport,dport=dport,bytes=len(data))
                try:
                    m=json.loads(data[ihl+8:ihl+length])
                    record.update({k:m.get(k) for k in ('session','node','kind','path','seq','event_id','ack_kind','ack_seq')})
                except (ValueError,UnicodeError):
                    record['decode_error']=True
                index.write(json.dumps(record,separators=(',',':'))+'\n')
        finally:
            sock.close()
            index.write(json.dumps(dict(kind='capture_stop',packet_count=number,monotonic_ns=time.monotonic_ns()))+'\n')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);p.add_argument('--seconds',type=float,required=True)
    p.add_argument('--ports',nargs='+',type=int,default=[35934,35935]);a=p.parse_args()
    if not 1<=a.seconds<=1210:raise ValueError('Capture time bound')
    capture(a.output,a.seconds,a.ports)
