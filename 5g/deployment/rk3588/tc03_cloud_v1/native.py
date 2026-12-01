"""Native Linux 6.1 MPTCP getsockopt diagnostics; no global network mutations."""
import ctypes
import os
import socket
import struct

SOL_MPTCP=284
IPPROTO_MPTCP=262

def open_socket(transport='mptcp'):
    if transport=='tcp':return socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    if os.name!='posix':raise RuntimeError('Native MPTCP requires Linux; no automatic TCP fallback')
    return socket.socket(socket.AF_INET,socket.SOCK_STREAM,IPPROTO_MPTCP)

def unpack_info(raw):
    if len(raw)<16:raise ValueError('Short MPTCP_INFO')
    flags,token=struct.unpack_from('=II',raw,8)
    return dict(additional_subflows=raw[0],flags=flags,token=token,fallback=bool(flags&1),
                remote_key_received=bool(flags&2),raw_hex=raw.hex())

def array_option(sock,option,size=256,capacity=16):
    total=16+size*capacity
    buf=ctypes.create_string_buffer(total)
    struct.pack_into('=IIII',buf,0,16,0,0,size)
    length=ctypes.c_uint32(total)
    libc=ctypes.CDLL(None,use_errno=True)
    if libc.getsockopt(sock.fileno(),SOL_MPTCP,option,ctypes.byref(buf),ctypes.byref(length)):
        code=ctypes.get_errno();raise OSError(code,os.strerror(code))
    raw=buf.raw[:length.value]
    return decode_array(raw)

def decode_array(raw):
    if len(raw)<16:raise ValueError('Short MPTCP array header')
    hdr,count,kernel_size,user_size=struct.unpack_from('=IIII',raw)
    if hdr<16 or hdr>len(raw) or not 0<user_size<=4096:raise ValueError('Invalid MPTCP array ABI')
    stride=min(kernel_size,user_size)
    if not stride:raise ValueError('Zero MPTCP array element size')
    available=(len(raw)-hdr)//stride
    if count>available:raise ValueError('Truncated MPTCP subflow array')
    return [raw[hdr+i*stride:hdr+(i+1)*stride] for i in range(count)]

def sockaddr(raw):
    if len(raw)<8:raise ValueError('Short sockaddr')
    family=struct.unpack_from('=H',raw)[0]
    if family!=socket.AF_INET:return dict(family=family,address=None,port=None)
    return dict(family=family,address=socket.inet_ntoa(raw[4:8]),port=struct.unpack_from('!H',raw,2)[0])

def tcpinfo(raw):
    result={'state':raw[0] if raw else None,'raw_hex':raw.hex()}
    for name,offset,fmt in [('rtt_us',68,'I'),('snd_cwnd',80,'I'),('total_retrans',100,'I'),
                            ('bytes_acked',120,'Q'),('bytes_received',128,'Q'),
                            ('data_segs_out',156,'I'),('bytes_sent',200,'Q'),('bytes_retrans',208,'Q')]:
        result[name]=struct.unpack_from('='+fmt,raw,offset)[0] if len(raw)>=offset+struct.calcsize(fmt) else None
    return result

def diagnostic(sock):
    result={}
    try:result['mptcp']=unpack_info(sock.getsockopt(SOL_MPTCP,1,256))
    except (OSError,ValueError) as e:result['mptcp_error']=str(e)
    try:
        addresses=array_option(sock,3)
        infos=array_option(sock,2)
        addresses_after=array_option(sock,3)
        if addresses!=addresses_after or len(addresses)!=len(infos):raise ValueError('Subflow list changed during snapshot')
        result['subflows']=[]
        for a,t in zip(addresses,infos):
            if len(a)<256:raise ValueError('Short subflow address record')
            local,remote=sockaddr(a[:128]),sockaddr(a[128:256])
            result['subflows'].append(dict(local=local,remote=remote,tcp=tcpinfo(t),
                                           key='%s:%s-%s:%s'%(local['address'],local['port'],remote['address'],remote['port'])))
    except (OSError,ValueError) as e:result['subflows_error']=str(e)
    try:result['congestion_control']=sock.getsockopt(socket.IPPROTO_TCP,13,64).split(b'\0')[0].decode()
    except OSError as e:result['congestion_control_error']=str(e)
    return result

def payload_progress(before,after,field):
    old={r['key']:r for r in before.get('subflows',[])}
    rows=[]
    for row in after.get('subflows',[]):
        prev=old.get(row['key']);a=row['tcp'].get(field)
        b=prev['tcp'].get(field) if prev else 0
        delta=a-b if a is not None and b is not None and a>=b else None
        rows.append(dict(key=row['key'],local=row['local'],remote=row['remote'],state=row['tcp']['state'],
                         field=field,delta=delta,baseline='existing' if prev else 'new_subflow'))
    return rows
