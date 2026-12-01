"""Self-describing TC04 packets. This is an independent experimental version."""
import json

VERSION = 'tc04-v3'
PATHS = ('5g', 'radio')


def encode(message):
    return json.dumps(dict(message, version=VERSION), separators=(',', ':')).encode('ascii')


def decode(data, session, remote_node, path):
    m = json.loads(data)
    if m.get('version') != VERSION or m.get('session') != session or m.get('node') != remote_node or m.get('path') != path:
        raise ValueError('Protocol/session/source/path mismatch')
    if m.get('kind') not in ('data', 'probe', 'heartbeat', 'ack', 'sync', 'sync_ack'):
        raise ValueError('Unknown kind')
    if not isinstance(m.get('seq'), int) or m['seq'] < 0:
        raise ValueError('Invalid sequence')
    if m['kind'] == 'data' and m.get('payload') != 'x' * 1000:
        raise ValueError('Business payload invalid')
    return m


def choose_path(active, alive, ready, business_stale):
    """Same V2 rule: confirmation expires AND other path qualified. No ranking/DDQN."""
    return 1-active if (not alive[active] or business_stale) and ready[1-active] else active
