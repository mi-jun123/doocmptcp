import json,os,sys
from pathlib import Path
from types import SimpleNamespace
HERE=Path(__file__).resolve().parent;ROOT=HERE.parents[2]
sys.path.insert(0,str(HERE.parent/'tc03_v1_3'))
from manage import board_source
sys.path.insert(0,str(HERE.parent/'event_trace_201_v1'))
from remote201 import Boards
b=SimpleNamespace(clients={'peer':Boards.connect('192.168.50.201',os.environ['RK3588_SSH_PASSWORD'])})
code='import pathlib,json,subprocess;f=pathlib.Path("/home/firefly/rmptcp_deploy/media/uav_dji_agriculture_aigei_42mb.mp4");print(json.dumps({"media_exists":f.is_file(),"media_bytes":f.stat().st_size if f.is_file() else None,"route":subprocess.check_output(["ip","-j","route","get","49.235.168.27","oif","wwan0"]).decode(),"available_cc":subprocess.check_output(["sysctl","-n","net.ipv4.tcp_available_congestion_control"]).decode()}))'
try:print(board_source(b,'peer',code))
finally:b.clients['peer'].close()
