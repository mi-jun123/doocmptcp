"""V2 experimental UDP protocol and locally timed acknowledgement state."""
import struct

MAGIC = b'AKSWV2\0\0'
HEADER = struct.Struct('!8sBBBB16sQ')
DATA, DATA_ACK, HEARTBEAT, HEARTBEAT_ACK = 1, 2, 3, 4
NAMES = {DATA: 'data', DATA_ACK: 'data_ack', HEARTBEAT: 'heartbeat', HEARTBEAT_ACK: 'heartbeat_ack'}
PATHS = ('5g', 'radio')


def encode(kind, path, role, session, seq, payload_bytes=0):
    if kind not in NAMES or path not in (0, 1) or role not in (0, 1):
        raise ValueError('Invalid packet metadata')
    size = HEADER.size + payload_bytes if kind == DATA else 64
    if not HEADER.size <= size <= 1200:
        raise ValueError('UDP packet must fit the experiment size bound')
    return HEADER.pack(MAGIC, 2, kind, path, role, session, seq) + bytes(size - HEADER.size)


def decode(packet, session, path, remote_role):
    if not HEADER.size <= len(packet) <= 1200:
        raise ValueError('Packet size')
    magic, version, kind, actual_path, role, actual_session, seq = HEADER.unpack_from(packet)
    if (magic, version, actual_path, role, actual_session) != (MAGIC, 2, path, remote_role, session):
        raise ValueError('Session/path/role mismatch')
    if kind not in NAMES or (kind != DATA and len(packet) != 64):
        raise ValueError('Message type/length')
    return kind, seq, len(packet) - HEADER.size if kind == DATA else 0


class Health:
    def __init__(self, timeout, qualify):
        self.timeout, self.qualify = timeout, qualify
        self.frontier = None
        self.data_frontier = None
        self.good_since = None

    def ack(self, sent_at, kind):
        self.frontier = max(self.frontier if self.frontier is not None else -float('inf'), sent_at)
        if kind == DATA_ACK:
            self.data_frontier = max(self.data_frontier if self.data_frontier is not None else -float('inf'), sent_at)

    def age(self, now):
        return now - self.frontier if self.frontier is not None else None

    def tick(self, now):
        age = self.age(now)
        alive = age is not None and 0 <= age < self.timeout
        if not alive:
            self.good_since = None
        elif self.good_since is None:
            self.good_since = now
        return alive

    def ready(self, now):
        return self.tick(now) and now - self.good_since >= self.qualify

    def suppress_heartbeat(self, now, last_data_send, period):
        return (last_data_send is not None and now - last_data_send < 2 * period
                and self.data_frontier is not None
                and 0 <= now - self.data_frontier < .7 * self.timeout)
