"""Authenticate endpoint-ID mapping; correlate NAT tuples with one MPTCP token."""
import ipaddress
import re

from auto_plan import AutoPaused
from sender_devices import SENDERS, sender_id


def endpoint_ids(config,addresses,endpoint_text):
    radio=SENDERS[sender_id(config)]['radio']
    result={}
    for path,iface in config.get('interfaces',{'5g':'wwan0','radio':'eth1'}).items():
        live_addresses=addresses.get(iface,[])
        if path=='radio' and iface=='eth1' and not config.get('local_test'):
            live_addresses=[radio] if radio in live_addresses else []
        for line in endpoint_text.splitlines():
            tokens=line.split()
            if not tokens or tokens[0] not in live_addresses:continue
            if 'dev' not in tokens or tokens[tokens.index('dev')+1]!=iface or 'id' not in tokens:continue
            ident=int(tokens[tokens.index('id')+1])
            if not 1<=ident<=255:raise AutoPaused('MPTCP_ADDRESS_ID_INVALID')
            if str(ident) in result and result[str(ident)]!=path:raise AutoPaused('MPTCP_ADDRESS_ID_AMBIGUOUS')
            result[str(ident)]=path
    if set(result.values())!={'5g','radio'}:raise AutoPaused('MPTCP_PATH_IDS_MISSING')
    return result


def validate_ids(value):
    if not isinstance(value,dict) or not 2<=len(value)<=16:raise AutoPaused('MPTCP_PATH_IDS_INVALID')
    for key,path in value.items():
        if not isinstance(key,str) or not re.fullmatch(r'[1-9][0-9]{0,2}',key) or not 1<=int(key)<=255 or path not in ('5g','radio'):
            raise AutoPaused('MPTCP_PATH_IDS_INVALID')
    if set(value.values())!={'5g','radio'}:raise AutoPaused('MPTCP_PATH_IDS_MISSING')
    return value


def mappings(mode,primary,packet_evidence,ids):
    ids=validate_ids(ids)
    if packet_evidence.get('capture_error') or packet_evidence.get('capture_drops')!=0:
        raise AutoPaused('CLOUD_PATH_CAPTURE_NOT_COMPLETE')
    token=packet_evidence.get('token')
    if token is None or not packet_evidence.get('capable_confirmed'):
        raise AutoPaused('CLOUD_PRIMARY_MPTCP_NOT_CONFIRMED')
    result={tuple(primary):'radio' if mode=='B' else '5g'}
    for row in packet_evidence.get('flows',[]):
        if row.get('token')!=token:raise AutoPaused('CLOUD_MPTCP_TOKEN_MISMATCH')
        key=tuple(row['key'])
        if row.get('incoming_interface')!='eth0':raise AutoPaused('CLOUD_INGRESS_INTERFACE_UNEXPECTED')
        if key==tuple(primary):continue
        if not row.get('join_confirmed'):
            if row.get('incoming_payload_bytes',0)>0:raise AutoPaused('UNCONFIRMED_JOIN_WITH_PAYLOAD')
            continue
        ident=str(row.get('sender_address_id'))
        if ident not in ids:raise AutoPaused('CLOUD_JOIN_ADDRESS_ID_UNKNOWN',ident)
        result[key]=ids[ident]
    for key,path in result.items():
        if len(key)!=4 or key[3]!=35943:raise AutoPaused('CLOUD_FLOW_SCOPE_INVALID')
        ipaddress.IPv4Address(key[0]);ipaddress.IPv4Address(key[2])
        if not 1<=key[1]<=65535:raise AutoPaused('CLOUD_FLOW_SOURCE_PORT_INVALID')
        if mode=='B' and path!='radio':raise AutoPaused('NON_RADIO_SUBFLOW_IN_B')
    return result
