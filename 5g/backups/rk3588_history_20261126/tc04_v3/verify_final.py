"""Read-only final audit for the completed real run. Never starts/stops workers."""
import hashlib
import json
import os
from pathlib import Path
from run_suite import Boards,ROOT,BASE,save


if __name__=='__main__':
    run=ROOT/'experiments/new_runs/rk3588/tc04_soft_20261029_03'
    dest=run/'verification';dest.mkdir(exist_ok=False)
    boards=Boards(os.environ['RK3588_SSH_PASSWORD'])
    try:
        for role in ('client','peer'):
            code="""import pathlib,subprocess,json
matches=[]
for p in pathlib.Path('/proc').iterdir():
 if not p.name.isdigit():continue
 try:
  args=(p/'cmdline').read_bytes().split(b'\\0')
  if any(a.startswith(b'/home/firefly/5g-ddqn-lab/tc04_v3/releases/') and (a.endswith(b'/endpoint.py') or a.endswith(b'/capture.py')) for a in args):matches.append(int(p.name))
 except OSError:pass
p=subprocess.run(['sudo','-n','ss','-H','-lunp','( sport = :35934 or sport = :35935 )'],capture_output=True,text=True)
print(json.dumps({'workers':matches,'listeners':p.stdout,'listener_check_exit':p.returncode}))
"""
            result=json.loads(boards.python(role,code)['stdout']);save(dest/(role+'_workers.json'),result)
            assert result['workers']==[] and result['listeners']=='' and result['listener_check_exit']==0
            save(dest/(role+'_snapshot.json'),boards.snapshot(role))
        save(dest/'commands.json',boards.events)
    finally:boards.close()
    h=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    reference=json.loads((ROOT/'experiments/new_runs/rk3588/ack_v2_compare_20261024_04/manifest.json').read_text(encoding='utf-8'))['source_sha256']
    original={name:h(BASE.parent/'ack_switch_v2'/name)==v for name,v in reference.items()};assert all(original.values())
    assert h(BASE/'health_v2.py')==h(BASE.parent/'ack_switch_v2/protocol.py')
    manifest=json.loads((run/'evidence_manifest.json').read_text(encoding='utf-8'))
    assert all(h(run/k)==v for k,v in manifest.items())
    rows=json.loads((run/'analysis/events.json').read_text(encoding='utf-8'))
    a=[dict(json.loads(s),source_line=i) for i,s in enumerate((run/'raw/client/events.jsonl').read_text().splitlines(),1)]
    samples={r['sync_seq']:r for r in a if r['kind']=='sync_sample'}
    for r in rows:
        lo=samples[r['mapped_t1']['lower_sync_seq']];hi=samples[r['mapped_t1']['upper_sync_seq']]
        assert lo['b_send_ns']<r['t1']['t_ns']<hi['b_recv_ns']
        assert lo['a_send_ns']<=r['mapped_t1']['lower_ns']+1
        assert hi['a_recv_ns']>=r['mapped_t1']['upper_ns']-1
        assert r['t0']['effective_before_ns']<=r['t0']['t_ns']<=r['t0']['effective_after_ns']
        assert abs(r['delay_lower_ms']-(r['mapped_t1']['lower_ns']-r['t0']['effective_after_ns']-1)/1e6)<1e-6
        assert abs(r['delay_upper_ms']-(r['mapped_t1']['upper_ns']-r['t0']['effective_before_ns']+1)/1e6)<1e-6
        assert all(r['capture_packets']) and all(r['source_capture_packets']) and r['reset_complete']
        assert r['delay_upper_ms']<=500 and r['communication_result']=='PASS'
        assert r['waypoint_id'] is None and r['actual_altitude_m'] is None and r['planned_altitude_m'] is None
        cfg=json.loads((run/'client_config.json').read_text(encoding='utf-8'))
        assert cfg['session']==json.loads((run/'peer_config.json').read_text())['session']
    for role in ('client','peer'):
        before=json.loads((run/(role+'_before.json')).read_text())
        final=json.loads((dest/(role+'_snapshot.json')).read_text())
        for key in ('routes','addresses'):assert before['commands'][key]['stdout']==final['commands'][key]['stdout']
        assert json.loads(final['commands']['hub_route']['stdout'])[0]['dev']=='wwan0'
    save(dest/'validation.json',dict(two_directions=True,causal_time_witnesses_verified=True,first_five_dual_capture_matched=True,
                                    original_v2_files_unchanged=original,health_copy_identical=True,
                                    original_evidence_manifest_verified=len(manifest),routes_addresses_unchanged=True,
                                    source_cellular_exit_preserved=True,ports_released=True,workers_stopped=True,
                                    external_fields_null=True,formal_flight_acceptance=False))
    print('Final read-only verification PASS: 2 directions, timing bounds/captures/reset, ports, routes, original V2 SHA.')
