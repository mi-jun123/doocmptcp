"""Compare RX201 default, cellular, and management egress without changing routes."""
import argparse
import getpass
import json
import os
import re
import shlex

from remote201 import Boards, HOSTS, ROOT, save, stamp


def main(run_id):
    output=ROOT/'experiments/new_runs/rk3588'/run_id
    output.mkdir(parents=True,exist_ok=False)
    password=os.environ.get('RK3588_SSH_PASSWORD') or getpass.getpass('SSH password: ')
    boards=Boards.__new__(Boards)
    boards.clients,boards.events={},[]
    results={}
    try:
        boards.clients['peer']=Boards.connect(HOSTS['peer'],password)
        before=boards.snapshot('peer')
        save(output/'before.json',before)
        addresses=json.loads(before['commands']['addresses']['stdout'])
        wan=next(a['local'] for x in addresses if x['ifname']=='wwan0' for a in x['addr_info'] if a['family']=='inet')
        commands={
            'default_ping':'ping -n -c 3 -i 0.2 -W 2 47.102.118.202',
            'wwan_ping':'ping -n -I wwan0 -c 3 -i 0.2 -W 2 47.102.118.202',
            'source_ping':'ping -n -I '+shlex.quote(wan)+' -c 3 -i 0.2 -W 2 47.102.118.202',
            'management_ping':'ping -n -I eth0 -c 3 -i 0.2 -W 2 47.102.118.202',
            'radio_iface_ping':'ping -n -I eth1 -c 3 -i 0.2 -W 2 47.102.118.202',
            'route_default':'ip -j -4 route get 47.102.118.202',
            'route_source':'ip -j -4 route get 47.102.118.202 from '+shlex.quote(wan),
            'route_uid0':'ip -j -4 route get 47.102.118.202 uid 0',
            'rules':'ip -4 rule show',
            'rp_filter':'sysctl net.ipv4.conf.all.rp_filter net.ipv4.conf.default.rp_filter net.ipv4.conf.wwan0.rp_filter net.ipv4.conf.eth0.rp_filter net.ipv4.conf.eth1.rp_filter',
            'filter':'sudo -n timeout 5 iptables -S',
            'wg':'sudo -n wg show wg0',
        }
        for key,cmd in commands.items():
            result=boards.execute('peer',cmd,check=False,timeout=12)
            save(output/(key+'.json'),result)
            results[key]=dict(exit=result['exit'],stdout=result['stdout'],stderr=result['stderr'])
        after=boards.snapshot('peer')
        save(output/'after.json',after)
        save(output/'summary.json',dict(at=stamp(),host=HOSTS['peer'],modifies_network=False,results=results,
                                       routes_unchanged=json.loads(before['commands']['routes']['stdout'])==json.loads(after['commands']['routes']['stdout'])))
        print(json.dumps(results,ensure_ascii=False),flush=True)
    finally:
        save(output/'orchestration.json',boards.events)
        boards.close()
        password=None


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-id',required=True)
    a=p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',a.run_id):p.error('Invalid run ID')
    main(a.run_id)
