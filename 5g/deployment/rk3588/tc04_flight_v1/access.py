"""Pinned board SSH via the explicitly selected wired entry; business roles stay fixed."""
from pathlib import Path
import os
import sys
import paramiko

sys.path.append(str(Path(__file__).resolve().parent.parent/'event_trace_201_v1'))
from remote201 import Boards, Verify

LAYOUTS={
 '201':dict(ground='192.168.50.201',direct_role='peer',jump_role='client',paths={'radio':'192.168.2.206','5g':'10.0.0.4'}),
 '206':dict(ground='192.168.50.206',direct_role='client',jump_role='peer',paths={'radio':'192.168.2.201','5g':'10.0.0.5'})}
ENTRY=os.environ.get('RK3588_SSH_ENTRY','201')
if ENTRY not in LAYOUTS:raise ValueError('RK3588_SSH_ENTRY must be 201 or 206')
GROUND=LAYOUTS[ENTRY]['ground'];AIR=LAYOUTS[ENTRY]['paths']
DIRECT_ROLE=LAYOUTS[ENTRY]['direct_role'];JUMP_ROLE=LAYOUTS[ENTRY]['jump_role']
TOPOLOGY='PC_TO_'+ENTRY+'_TO_'+('206' if ENTRY=='201' else '201')

class JumpBoards(Boards):
    def __init__(self,password,preferred='radio',only=None,entry=None):
        self.entry=entry or ENTRY
        if self.entry not in LAYOUTS:raise ValueError('Unknown SSH entry')
        layout=LAYOUTS[self.entry];self.direct_role=layout['direct_role'];self.jump_role=layout['jump_role']
        self.clients={};self.events=[];self.access_attempts=[];self.air_path=None
        try:
            self.clients[self.direct_role]=Boards.connect(layout['ground'],password)
            choices=[only] if only else [preferred,next(x for x in layout['paths'] if x!=preferred)]
            for path in choices:
                channel=None;client=None;target=layout['paths'][path]
                try:
                    channel=self.clients[self.direct_role].get_transport().open_channel('direct-tcpip',(target,22),('127.0.0.1',0),timeout=6)
                    client=paramiko.SSHClient();client.set_missing_host_key_policy(Verify())
                    client.connect(target,username='firefly',password=password,sock=channel,timeout=6,
                                   banner_timeout=6,auth_timeout=6,allow_agent=False,look_for_keys=False)
                    client.get_transport().set_keepalive(15)
                    self.clients[self.jump_role]=client;self.air_path=path
                    self.access_attempts.append(dict(path=path,target=target,status='CONNECTED_VIA_'+self.entry))
                    break
                except Exception as exc:
                    if client:client.close()
                    if channel:channel.close()
                    self.access_attempts.append(dict(path=path,target=target,status='FAILED',error=str(exc)))
        except BaseException:
            self.close();raise

    def require_air(self):
        if not {'client','peer'}<=self.clients.keys():raise RuntimeError(self.entry+' reachable but the other board has no SSH path; no paired action performed')
