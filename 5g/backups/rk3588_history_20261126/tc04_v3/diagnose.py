"""Read-only finite control-path diagnostics, no configuration writes."""
import json,os
from run_suite import Boards,ROOT,save,stamp


if __name__=='__main__':
    folder=ROOT/'experiments/new_runs/rk3588/tc04_control_diag_20261029_01'
    folder.mkdir(exist_ok=False)
    boards=Boards(os.environ['RK3588_SSH_PASSWORD'])
    try:
        for role,other in [('client','192.168.50.201'),('peer','192.168.50.206')]:
            for label,command in [('ping','ping -n -I eth0 -c 3 -i 0.2 -W 1 '+other),
                                  ('neighbor','ip neigh show dev eth0'),('routes','ip -4 route show')]:
                save(folder/(role+'_'+label+'.json'),boards.execute(role,command,check=False,timeout=8))
        save(folder/'commands.json',boards.events)
    finally:boards.close()
    print(str(folder))
