"""Archive existing V2 logs without running endpoints or changing any configuration."""
import argparse
import json
from pathlib import Path

from logbook import Logbook,load_rows


PATHS={0:'5g',1:'radio'}


def timestamp(node,boot,seconds):
    return dict(node_id=node,clock_id='monotonic',boot_id=boot,t_ns=round(seconds*1e9),
                uncertainty_ns=None,original_unit='float_seconds',original_value=seconds,
                precision_note='Scaled for storage only; not measured nanosecond precision')


def import_v2(raw,folder,metadata,tx_node,rx_node,data_role,seal=False):
    meta=json.loads(metadata.read_text(encoding='utf-8'))
    if not meta.get('run_id'):meta['run_id']=folder.name
    meta['nodes']={'tx':tx_node,'rx':rx_node}
    meta['legacy_import']=dict(source=str(raw.resolve()),data_role=data_role,no_runtime_changes=True)
    book=Logbook.create(folder,meta)
    logs={};origins={};boots={};configs={}
    for role,node in (('client',tx_node),('peer',rx_node)):
        path=raw/role/'events.jsonl'
        origins[role]=book.attach(path,'endpoint_log',node)
        logs[role]=load_rows(path)
        start=next(r for r in logs[role] if r['kind']=='start')
        configs[role]=start['config']
        clock=raw/role/'clock_identity.json'
        boots[role]=json.loads(clock.read_text(encoding='utf-8')).get('boot_id') if clock.exists() else None
        for name,kind in (('config.json','configuration'),('clock_identity.json','clock_identity'),('before.json','route_snapshot'),('launcher_final.json','route_snapshot')):
            if (raw/role/name).exists():book.attach(raw/role/name,kind,node)
        for row in logs[role]:
            if row['kind']=='generated':
                book.append('packets',dict(node_id=node,session_id=start['config']['session'],flow_id=tx_node+'_to_'+rx_node if role=='client' else rx_node+'_to_'+tx_node,
                                          observation='tx_attempt',traffic_role=data_role,valid=True,seq=row['seq'],path=PATHS[row['path']],
                                          timestamp=timestamp(node,boots[role],row['t']),evidence_id=origins[role],source_line=row['_line'],
                                          measurement_point='application_generate_before_send',on_wire_observed=False))
            if row['kind'] in ('tx','rx') and row.get('message')=='data':
                book.append('packets',dict(node_id=node,session_id=start['config']['session'],flow_id=tx_node+'_to_'+rx_node if role=='client' and row['kind']=='tx' or role=='peer' and row['kind']=='rx' else rx_node+'_to_'+tx_node,
                                          observation=row['kind'],traffic_role=data_role,valid=True,seq=row['seq'],path=PATHS[row['path']],
                                          timestamp=timestamp(node,boots[role],row['t']),evidence_id=origins[role],source_line=row['_line'],
                                          validity_scope='Original endpoint accepted matching session/source/protocol; no new capture added'))
            if row['kind'] in ('drop_tx','drop_rx','fault_start','fault_end','switch','preflight_failed','exception','stop'):
                book.append('events',dict(kind='legacy_'+row['kind'],node_id=node,timestamp=timestamp(node,boots[role],row['t']),
                                         original_record={k:v for k,v in row.items() if k!='_line'},evidence_id=origins[role],source_line=row['_line']))
    source=logs['client'];faults=[r for r in source if r['kind']=='fault_start']
    maximum=max((r['seq'] for r in source if r['kind']=='tx' and r.get('message')=='data'),default=None)
    end=next((r for r in reversed(source) if r['kind']=='stop'),None)
    for i,fault in enumerate(faults):
        event_id='legacy_fault_'+str(fault['fault_id'])+'_'+str(i)
        source_path=PATHS[fault['active']];target_path=PATHS[1-fault['active']]
        first_switch=next((r for r in source if r['kind']=='switch' and r['t']>=fault['t'] and (i+1==len(faults) or r['t']<faults[i+1]['t']) and r['old_path']==fault['active'] and r['new_path']==1-fault['active']),None)
        for row in source:
            if row['kind']=='switch' and row['t']>=fault['t'] and (i+1==len(faults) or row['t']<faults[i+1]['t']):
                book.append('paths',dict(event_id=event_id,old_path=PATHS[row['old_path']],new_path=PATHS[row['new_path']],
                                        timestamp=timestamp(tx_node,boots['client'],row['t']),autonomous=True,
                                        mode='application_socket',kernel_route_changed=False,evidence_id=origins['client'],source_line=row['_line']))
        book.append('events',dict(kind='switch_trial',event_id=event_id,trajectory_id=meta.get('trajectory_id'),waypoint_id=None,
                                 planned_altitude_m=None,actual_altitude_m=None,altitude_reference=None,
                                 tx_node_id=tx_node,rx_node_id=rx_node,source_path=source_path,target_path=target_path,
                                 session_id=configs['client']['session'],flow_id=tx_node+'_to_'+rx_node,event_class='CONTROLLED',
                                 event_category='local_application_channel_gate',t0_basis='controlled_effective',
                                 t0=timestamp(tx_node,boots['client'],fault['t']),source_path_was_active=fault['path']==fault['active'],
                                 probe_seq_min=fault['next_data_seq'],probe_seq_max=faults[i+1]['next_data_seq']-1 if i+1<len(faults) else maximum,
                                 closed=end is not None,observation_end=timestamp(tx_node,boots['client'],end['t']) if end else None,
                                 evidence_ids=[origins['client'],origins['peer']],review={},
                                 first_switch_source_line=first_switch['_line'] if first_switch else None,
                                 note='Historical log import only: no flight heights, signed sync, stable5 rule, reset or captures manufactured'))
    if seal:book.seal()
    return len(faults)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--raw',type=Path,required=True,help='Existing folder with client/peer events.jsonl')
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--metadata',type=Path,required=True)
    p.add_argument('--tx-node',required=True);p.add_argument('--rx-node',required=True)
    p.add_argument('--data-role',choices=('business','probe'),default='business',help='Declaration only; never changes real packet timing')
    p.add_argument('--seal',action='store_true',help='Seal immediately; otherwise leave open for captures/sync/annotations')
    a=p.parse_args();count=import_v2(a.raw,a.output,a.metadata,a.tx_node,a.rx_node,a.data_role,a.seal)
    print(json.dumps(dict(imported_controlled_events=count,output=str(a.output),network_operations=False)))
