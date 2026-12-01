"""Offline verification of the 201-only wwan0 uplink measurement."""
import csv,hashlib,json,math,statistics
from pathlib import Path
ROOT=Path(__file__).resolve().parents[3];OUT=ROOT/'experiments/new_runs/rk3588/uplink201_20261103_172227'
def read(p):return json.loads(Path(p).read_text(encoding='utf-8'))
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
c=read(OUT/'config.json');s=read(OUT/'sender201/result.json');r=read(OUT/'receiver_cloud/result.json')
assert s['status']==r['status']=='COMPLETE' and set(s['flows'])==set(r['flows'])=={'5g'}
assert c['sender_board']=='201' and c['flows']==['5g'] and c['interfaces']=={'5g':'wwan0'}
assert read(OUT/'network_validation.json')['all_checks_pass']
assert read(OUT/'sender201/guard_cleanup.json')['errors']==[]
assert all('error' not in x and not x['status'].get('alive') for x in read(OUT/'cleanup.json'))
assert read(OUT/'board_tests.json')['exit']==0
assert sha(OUT/'receiver.tar.gz')==read(OUT/'cloud_archive_metadata.json')['sha256']
conn=read(OUT/'sender201/5g/connected.json');media=read(OUT/'media.json');result=r['flows']['5g'];w=result['window'];epoch=read(OUT/'receiver_cloud/epoch.json')
assert conn['tcp']['protocol']==6 and conn['tcp']['cc']=='rmptcp' and conn['interface']=='wwan0'
assert media['sha256']==conn['source_sha256'] and media['bytes']==44496573
addresses=json.loads(read(OUT/'nodes_before.json')['peer']['commands']['addresses']['stdout'])
assert conn['tcp']['local'][0] in [a['local'] for i in addresses if i['ifname']=='wwan0' for a in i['addr_info'] if a['family']=='inet']
assert result['received_eof'] and w['warmup_bytes']>0 and w['window_s']==60
assert w['start_ns']==epoch['start_ns'] and w['end_ns']==epoch['end_ns']
bins=[0]*10;total=0;seq=-1;warm=0;tail=0;framefile=OUT/'receiver_cloud/5g/frames.jsonl'
for line in framefile.read_text().splitlines():
    x=json.loads(line);assert x['sequence']==seq+1;seq=x['sequence'];assert x['offset']==seq*c['payload_bytes']
    at=x['delivery_ns'];phase='warmup' if at<w['start_ns'] else 'window' if at<w['end_ns'] else 'tail';assert phase==x['phase']
    if phase=='window':total+=x['payload_bytes'];bins[(at-w['start_ns'])*10//(w['end_ns']-w['start_ns'])]+=x['payload_bytes']
    elif phase=='warmup':warm+=x['payload_bytes']
    else:tail+=x['payload_bytes']
assert total==w['unique_bytes'] and bins==[x['unique_bytes'] for x in w['subwindows']]
assert warm==w['warmup_bytes'] and tail==w['excluded_tail_bytes']
assert math.isclose(8*total/60/1e6,w['average_mbps'],abs_tol=1e-10)
markers=s['flows']['5g']['markers'];a=next(x['observed'] for x in markers if x['message']['kind']=='WINDOW_START');z=next(x['observed'] for x in markers if x['message']['kind']=='WINDOW_END')
dt=(z['sample']['monotonic_ns']-a['sample']['monotonic_ns'])/1e9;assert 55<dt<65
first,last=a['sockets']['5g'],z['sockets']['5g'];ia,iz=a['sample']['interfaces']['wwan0'],z['sample']['interfaces']['wwan0']
samples=[json.loads(x) for x in (OUT/'sender201/samples.jsonl').read_text().splitlines()]
inside=[x for x in samples if a['sample']['monotonic_ns']<=x['sample']['monotonic_ns']<=z['sample']['monotonic_ns']]
for field in ('tx_bytes','tx_packets'):
    values=[x['sample']['interfaces']['wwan0'][field] for x in inside]
    assert all(x is not None for x in values) and all(b>=a for a,b in zip(values,values[1:]))
t=[x['sockets']['5g'] for x in inside if '5g' in x['sockets'] and 'rtt_us' in x['sockets']['5g']]
v=dict(status='VERIFIED_DIAGNOSTIC',path='201 local TCP via wwan0 to 49.235.168.27:35943; no radio or 206 business',
       cloud_mbps=w['average_mbps'],cloud_unique_bytes=total,cloud_window_s=60,source_ip=conn['tcp']['local'][0],source_port=conn['tcp']['local'][1],
       protocol=6,cc=conn['tcp']['cc'],source_sha256=media['sha256'],actual_sndbuf=conn['tcp']['sndbuf'],
       local_marker_interval_s=dt,wwan0_tx_bytes=iz['tx_bytes']-ia['tx_bytes'],wwan0_tx_packets=iz['tx_packets']-ia['tx_packets'],
       wwan0_tx_mbps=8*(iz['tx_bytes']-ia['tx_bytes'])/dt/1e6,
       wwan0_tx_errors=iz['tx_errors']-ia['tx_errors'],wwan0_tx_dropped=iz['tx_dropped']-ia['tx_dropped'],
       rtt_median_ms=statistics.median(x['rtt_us'] for x in t)/1000,rtt_max_ms=max(x['rtt_us'] for x in t)/1000,
       cwnd_median_packets=statistics.median(x['snd_cwnd'] for x in t),
       retrans_segments=last['total_retrans']-first['total_retrans'],retrans_bytes=last['bytes_retrans']-first['bytes_retrans'],
       sndbuf_limited_s=(last['sndbuf_limited_us']-first['sndbuf_limited_us'])/1e6,rwnd_limited_s=(last['rwnd_limited_us']-first['rwnd_limited_us'])/1e6,
       frames_replay_verified=True,cloud_archive_sha_verified=True,network_restored=True,frame_log_sha256=sha(framefile),
       caveat='One isolated-time sample. Interface counters include protocol/background/retransmissions and use local marker observation interval.')
with (OUT/'uplink201_result.csv').open('w',encoding='utf-8-sig',newline='') as f:
    writer=csv.DictWriter(f,fieldnames=list(v));writer.writeheader();writer.writerow(v)
(OUT/'validation.json').write_text(json.dumps(v,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
print(json.dumps(v,ensure_ascii=False,indent=2))
