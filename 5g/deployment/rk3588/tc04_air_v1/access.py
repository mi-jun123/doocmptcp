"""Pinned board SSH via the explicitly selected wired entry; business roles stay fixed."""
import json
from pathlib import Path
import os
import sys
import paramiko

sys.path.append(str(Path(__file__).resolve().parent.parent/'event_trace_201_v1'))
from remote201 import Boards, Verify
sys.path.append(str(Path(__file__).resolve().parent.parent))
from tc03_cloud_v1.sender_devices import SENDERS

LAYOUTS={
 '201':dict(ground='192.168.50.201',direct_role='peer',jump_role='client',paths={'radio':'192.168.2.206','5g':'10.0.0.4'}),
 '206':dict(ground='192.168.50.206',direct_role='client',jump_role='peer',paths={'radio':'192.168.2.201','5g':'10.0.0.5'})}
ENTRY=os.environ.get('RK3588_SSH_ENTRY','201')
if ENTRY not in LAYOUTS:raise ValueError('RK3588_SSH_ENTRY must be 201 or 206')
GROUND=LAYOUTS[ENTRY]['ground'];AIR=LAYOUTS[ENTRY]['paths']
DIRECT_ROLE=LAYOUTS[ENTRY]['direct_role'];JUMP_ROLE=LAYOUTS[ENTRY]['jump_role']
TOPOLOGY='PC_TO_'+ENTRY+'_TO_'+('206' if ENTRY=='201' else '201')

def board_layout(entry, sender_device):
    sender=SENDERS[sender_device]
    if entry=='201':
        return dict(ground='192.168.50.201',direct_role='peer',jump_role='client',
                    paths={'radio':sender['radio'],'5g':sender['wg']})
    if entry==sender_device:
        return dict(LAYOUTS['206'],ground=sender['lan'])
    raise ValueError('Management entry does not match the selected sender')


class JumpBoards(Boards):
    def __init__(self,password,preferred='radio',only=None,entry=None,sender_device='206'):
        self.entry=entry or ('201' if ENTRY=='201' else sender_device)
        self.sender_device=sender_device
        self.sender_wg=SENDERS[sender_device]['wg'];self.sender_radio=SENDERS[sender_device]['radio']
        layout=board_layout(self.entry,sender_device);self.direct_role=layout['direct_role'];self.jump_role=layout['jump_role']
        self.clients={};self.events=[];self.access_attempts=[];self.air_path=None
        try:
            self.clients[self.direct_role]=Boards.connect(layout['ground'],password)
            if sender_device=='213' and self.direct_role=='client':
                self.verify_sender('lan')
            choices=[only] if only else [preferred,next(x for x in layout['paths'] if x!=preferred)]
            for path in choices:
                channel=None;client=None;target=layout['paths'][path]
                try:
                    channel=self.clients[self.direct_role].get_transport().open_channel('direct-tcpip',(target,22),('127.0.0.1',0),timeout=6)
                    client=paramiko.SSHClient();client.set_missing_host_key_policy(Verify())
                    client.connect(target,username='firefly',password=password,sock=channel,timeout=6,
                                   banner_timeout=6,auth_timeout=6,allow_agent=False,look_for_keys=False)
                    client.get_transport().set_keepalive(15)
                    self.clients[self.jump_role]=client
                    if sender_device=='213' and self.jump_role=='client':
                        self.verify_sender('wg' if path=='5g' else 'radio')
                    self.air_path=path
                    self.access_attempts.append(dict(path=path,target=target,status='CONNECTED_VIA_'+self.entry))
                    break
                except Exception as exc:
                    self.clients.pop(self.jump_role,None)
                    if client:client.close()
                    if channel:channel.close()
                    self.access_attempts.append(dict(path=path,target=target,status='FAILED',error=str(exc)))
        except BaseException:
            self.close();raise

    def verify_sender(self, path):
        records=json.loads(self.execute('client','ip -j -4 addr')['stdout'])
        addresses={row['ifname']:{a['local'] for a in row.get('addr_info',[])} for row in records}
        interface={'lan':'eth0','radio':'eth1','wg':'wg0'}[path]
        if SENDERS[self.sender_device][path] not in addresses.get(interface,set()):
            raise RuntimeError('Selected sender address identity mismatch')

    def require_air(self):
        if not {'client','peer'}<=self.clients.keys():raise RuntimeError(self.entry+' reachable but the other board has no SSH path; no paired action performed')
