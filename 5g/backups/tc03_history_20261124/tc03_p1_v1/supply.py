"""Bounded P1 application supply. Framing and receiver accounting stay unchanged."""
import hashlib
from pathlib import Path
import socket
import time
import zlib

from common import HEADER, MAGIC, VERSION, digest


def io_settings(config):
    value = config.get('io', {})
    if not isinstance(value, dict):
        raise ValueError('io must be an object')
    defaults = dict(send_buffer_bytes=524288, receive_buffer_bytes=None,
                    preload_file=False, preload_limit_bytes=64*1024*1024,
                    batch_frames=1)
    if set(value)-set(defaults):
        raise ValueError('Unknown io option: '+str(sorted(set(value)-set(defaults))))
    result = dict(defaults, **value)
    for name in ('send_buffer_bytes', 'receive_buffer_bytes'):
        size = result[name]
        if size is not None and (type(size) is not int or not 4096 <= size <= 16*1024*1024):
            raise ValueError(name+' must be null (system managed) or 4096..16777216')
    if type(result['preload_file']) is not bool:
        raise ValueError('preload_file must be boolean')
    limit = result['preload_limit_bytes']
    if type(limit) is not int or not 1 <= limit <= 64*1024*1024:
        raise ValueError('preload_limit_bytes must be 1..67108864')
    batch = result['batch_frames']
    if type(batch) is not int or not 1 <= batch <= 128:
        raise ValueError('batch_frames must be 1..128')
    if batch*(config.get('payload_bytes', 16384)+HEADER.size) > 8*1024*1024:
        raise ValueError('One batch must fit within 8 MiB')
    if batch != 1 and config.get('max_mbps') is not None:
        raise ValueError('Batched capacity supply requires max_mbps=null')
    return result


def socket_buffers(sock, settings, side, apply=True):
    name = 'send_buffer_bytes' if side == 'sender' else 'receive_buffer_bytes'
    option = socket.SO_SNDBUF if side == 'sender' else socket.SO_RCVBUF
    requested = settings[name]
    if apply and requested is not None:
        sock.setsockopt(socket.SOL_SOCKET, option, requested)
    limits = {}
    for key in ('net/core/wmem_max', 'net/core/rmem_max', 'net/ipv4/tcp_wmem', 'net/ipv4/tcp_rmem'):
        try:
            limits[key] = (Path('/proc/sys')/key).read_text().strip()
        except OSError:
            limits[key] = None
    return dict(requested_bytes=requested, setsockopt_applied=bool(apply and requested is not None),
                actual_sndbuf_bytes=sock.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF),
                actual_rcvbuf_bytes=sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF),
                system_limits=limits,
                interpretation='OS readback includes OS accounting; not payload capacity; null request leaves system management enabled')


class Source:
    def __init__(self, settings, size, io=None):
        self.settings=settings; self.size=size; self.file=None; self.cache=None; self.offset=0
        self.io=io or io_settings({}); self.hash=None; self.source_bytes=None
        try:
            if settings['kind']=='file':
                path=Path(settings['path']); self.file=path.open('rb')
                if self.io['preload_file']:
                    # Bounded read also rejects a file growing after a stat check.
                    self.cache=self.file.read(self.io['preload_limit_bytes']+1)
                    if not self.cache or len(self.cache)>self.io['preload_limit_bytes']:
                        raise ValueError('Input empty or exceeds preload limit; no silent fallback')
                    self.hash=hashlib.sha256(self.cache).hexdigest(); self.source_bytes=len(self.cache)
                    self.file.close(); self.file=None
                else:
                    if not self.file.read(1):raise ValueError('Input file is empty')
                    self.file.seek(0); self.hash=digest(path); self.source_bytes=path.stat().st_size
            elif settings['kind']=='synthetic':
                self.pattern=bytes(i%251 for i in range(size))
            else:raise ValueError('Unknown source kind')
        except BaseException:
            self.close(); raise

    def payload(self):
        if self.cache is not None:
            length=len(self.cache); start=self.offset; self.offset=(start+self.size)%length
            if start+self.size<=length:return memoryview(self.cache)[start:start+self.size]
            out=bytearray(); remaining=self.size
            while remaining:
                count=min(remaining,length-start); out.extend(memoryview(self.cache)[start:start+count])
                remaining-=count; start=0
            return out
        if self.file:
            out=bytearray()
            while len(out)<self.size:
                block=self.file.read(self.size-len(out))
                if not block:
                    self.file.seek(0);block=self.file.read(self.size-len(out))
                    if not block:raise ValueError('Input file became empty during streaming')
                out.extend(block)
            return out
        return self.pattern

    def metadata(self):
        return dict(kind=self.settings['kind'],sha256=self.hash,payload_bytes=self.size,
                    source_bytes=self.source_bytes,preloaded=self.cache is not None,
                    preload_limit_bytes=self.io['preload_limit_bytes'])

    def close(self):
        if self.file:self.file.close(); self.file=None


def build_batch(source, sequence, count):
    data=bytearray()
    for index in range(sequence, sequence+count):
        payload=source.payload()
        data.extend(HEADER.pack(MAGIC,VERSION,index,index*source.size,time.monotonic_ns(),
                                source.size,zlib.crc32(payload)&0xffffffff))
        data.extend(payload)
    return data


def send_data(sock, source, config, stop, cancel, deadline, progress=None):
    """Single writer, bounded queue, partial writes, finite backpressure deadline."""
    settings=io_settings(config); began=time.monotonic(); last=began
    stats=dict(complete_frames=0,complete_payload_bytes=0,socket_accepted_wire_bytes=0,
               generated_frames=0,generated_wire_bytes=0,generation_ns=0,
               send_calls=0,send_call_ns=0,send_timeouts=0,partial_writes=0,
               unsent_batch_bytes=0,batch_frames=settings['batch_frames'])
    # Caller keeps the mutable stats even if a write/deadline fails.
    if progress:progress(stats, False)
    while not stop.is_set() and not cancel.is_set():
        if time.monotonic()>=deadline:raise TimeoutError('Sender hard case deadline')
        before=time.monotonic_ns(); data=build_batch(source,stats['complete_frames'],settings['batch_frames'])
        stats['generation_ns']+=time.monotonic_ns()-before
        stats['generated_frames']+=settings['batch_frames']; stats['generated_wire_bytes']+=len(data)
        stats['unsent_batch_bytes']=len(data)
        offset=0; completed=0; wire_frame=source.size+HEADER.size
        while offset<len(data) and not stop.is_set() and not cancel.is_set():
            before=time.monotonic_ns(); stats['send_calls']+=1
            try:
                n=sock.send(memoryview(data)[offset:])
            except socket.timeout:
                stats['send_timeouts']+=1
                if time.monotonic()>=deadline:raise TimeoutError('Sender backpressure deadline')
                continue
            finally:stats['send_call_ns']+=time.monotonic_ns()-before
            if not n:raise EOFError('send returned zero')
            if n<len(data)-offset:stats['partial_writes']+=1
            offset+=n; stats['socket_accepted_wire_bytes']+=n
            frames=offset//wire_frame; newly_completed=frames-completed; completed=frames
            stats['complete_frames']+=newly_completed
            stats['complete_payload_bytes']+=newly_completed*source.size
            stats['unsent_batch_bytes']=len(data)-offset
            if time.monotonic()>=deadline and offset<len(data):raise TimeoutError('Sender backpressure deadline')
        if config.get('max_mbps'):
            due=began+stats['complete_payload_bytes']*8/(config['max_mbps']*1e6)
            stop.wait(max(0,due-time.monotonic()))
        if time.monotonic()-last>=.5:
            if progress:progress(stats, True)
            last=time.monotonic()
    stats['elapsed_s']=time.monotonic()-began
    return stats
