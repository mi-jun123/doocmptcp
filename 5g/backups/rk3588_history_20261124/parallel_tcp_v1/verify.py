"""Offline replay of common-window independent-flow results and cleanup."""
import csv,hashlib,json,math,statistics
from pathlib import Path
ROOT=Path(__file__).resolve().parents[3];OUT=ROOT/'experiments/new_runs/rk3588/parallel_tcp_20261103_170355'
def read(p):return json.loads(Path(p).read_text(encoding='utf-8'))
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
c=read(OUT/'config.json');r=read(OUT/'receiver_cloud/result.json');s=read(OUT/'sender206/result.json');epoch=read(OUT/'receiver_cloud/epoch.json')
assert r['status']==s['status']=='COMPLETE' and set(r['flows'])=={'5g','radio'}
assert read(OUT/'network_validation.json')['all_checks_pass']
assert all('error' not in x and not x.get('status',{}).get('alive') for x in read(OUT/'cleanup.json'))
assert read(OUT/'sender206/guard_cleanup.json')['errors']==[]
assert all(read(OUT/name/'cleanup.json')['errors']==[] for name in ('path_lease206','path_lease201'))
assert sha(OUT/'receiver.tar.gz')==read(OUT/'cloud_archive_metadata.json')['sha256']
samples=[json.loads(x) for x in (OUT/'sender206/samples.jsonl').read_text().splitlines()]
rows=[];proof={};sources={};hashes={}
for flow in ('5g','radio'):
 f=OUT/'receiver_cloud'/flow/'frames.jsonl';hashes[str(f.relative_to(OUT))]=sha(f)
 result=r['flows'][flow];w=result['window'];conn=read(OUT/'sender206'/flow/'connected.json');sr=s['flows'][flow]
 assert w['start_ns']==epoch['start_ns'] and w['end_ns']==epoch['end_ns'] and w['window_s']==60
 assert conn['tcp']['protocol']==6 and conn['tcp']['cc']=='rmptcp'
 assert conn['interface']==c['interfaces'][flow]
 assert result['received_eof'] and result['status']=='COMPLETE' and result['window']['warmup_bytes']>0
 bins=[0]*c['n'];total=0;last=-1;count=0;warmup=0;tail=0
 for line in f.read_text().splitlines():
  x=json.loads(line);assert x['sequence']==last+1;last=x['sequence'];count+=1
  assert x['offset']==x['sequence']*c['payload_bytes'] and x['payload_bytes']==c['payload_bytes']
  t=x['delivery_ns'];phase='warmup' if t<w['start_ns'] else 'window' if t<w['end_ns'] else 'tail'
  assert x['phase']==phase
  if phase=='window':
   total+=x['payload_bytes'];bins[(t-w['start_ns'])*c['n']//(w['end_ns']-w['start_ns'])]+=x['payload_bytes']
  elif phase=='warmup':warmup+=x['payload_bytes']
  else:tail+=x['payload_bytes']
 assert total==w['unique_bytes'] and bins==[x['unique_bytes'] for x in w['subwindows']]
 assert warmup==w['warmup_bytes'] and tail==w['excluded_tail_bytes']
 assert math.isclose(8*total/60/1e6,w['average_mbps'],abs_tol=1e-10)
 markers=sr['markers'];a=next(x['observed'] for x in markers if x['message']['kind']=='WINDOW_START');z=next(x['observed'] for x in markers if x['message']['kind']=='WINDOW_END')
 first,last=a['sockets'][flow],z['sockets'][flow];dt=(z['sample']['monotonic_ns']-a['sample']['monotonic_ns'])/1e9
 inside=[x['sockets'][flow] for x in samples if a['sample']['monotonic_ns']<=x['sample']['monotonic_ns']<=z['sample']['monotonic_ns'] and flow in x['sockets'] and 'rtt_us' in x['sockets'][flow]]
 iface=c['interfaces'][flow];ia,iz=a['sample']['interfaces'][iface],z['sample']['interfaces'][iface]
 p={'cloud_mbps':w['average_mbps'],'unique_bytes':total,'receiver_window_s':60,'source_ipv4':conn['tcp']['local'][0],
    'source_port':conn['tcp']['local'][1],'destination':conn['tcp']['peer'],'protocol':6,'cc':conn['tcp']['cc'],
    'requested_sndbuf_bytes':512*1024,'actual_sndbuf_bytes':conn['tcp']['sndbuf'],'local_marker_interval_s':dt,
    'interface_tx_mbps':8*(iz['tx_bytes']-ia['tx_bytes'])/dt/1e6,'interface_tx_bytes':iz['tx_bytes']-ia['tx_bytes'],
    'rtt_median_ms':statistics.median(x['rtt_us'] for x in inside)/1000,
    'sndbuf_limited_s':(last['sndbuf_limited_us']-first['sndbuf_limited_us'])/1e6,
    'rwnd_limited_s':(last['rwnd_limited_us']-first['rwnd_limited_us'])/1e6,
    'tcp_retrans_segments':last['total_retrans']-first['total_retrans'],
    'tcp_retrans_bytes':last['bytes_retrans']-first['bytes_retrans'],
    'frames_logged':count,'frame_replay_verified':True,'source_sha256':conn['source_sha256'],
    'interface_tx_errors':iz['tx_errors']-ia['tx_errors'],'interface_tx_dropped':iz['tx_dropped']-ia['tx_dropped']}
 proof[flow]=p;rows.append(dict(flow=flow,**{k:v for k,v in p.items() if not isinstance(v,(list,dict))}))
 sources[flow]=conn['source_sha256']
assert sources['5g']==sources['radio']
assert len({p['source_port'] for p in proof.values()})==2
assert math.isclose(r['sum_mbps'],sum(p['cloud_mbps'] for p in proof.values()),abs_tol=1e-10)
with (OUT/'flow_results.csv').open('w',encoding='utf-8-sig',newline='') as f:
 writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
v={'status':'VERIFIED_DIAGNOSTIC','single_session_aggregation':False,'common_cloud_window':epoch,'flows':proof,
   'sum_mbps':r['sum_mbps'],'source_hash_matches':True,'frame_log_sha256':hashes,'network_restored':True,
   'notes':['Independent plain TCP flows with explicit rmptcp; no MPTCP split/reassembly.',
            'No simultaneous single-session MPTCP control was run; historical ratios do not isolate root cause.',
            'Interface counters include background/protocol bytes; cloud records count unique payload.']}
(OUT/'validation.json').write_text(json.dumps(v,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
print(json.dumps(v,ensure_ascii=False,indent=2))
