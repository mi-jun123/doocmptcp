"""206-only RMPTCP admission gate: detect, switch, read back, otherwise pause."""
import re
import socket
from common import command,now
from native import open_socket

TARGET='rmptcp'
CC_OPTION=getattr(socket,'TCP_CONGESTION',13)
NAME=re.compile(r'[A-Za-z0-9_-]+')


def paused(reason,detail=None):
    messages={
      'CURRENT_UNDETECTED':'无法检测当前拥塞控制算法，已暂停测试。',
      'AVAILABLE_UNDETECTED':'无法检测可用拥塞控制算法列表，已暂停测试。',
      'RMPTCP_UNAVAILABLE':'未检测到可用rmptcp，已暂停测试；请先确认内核/模块部署。',
      'SWITCH_REQUIRED':'当前算法不是rmptcp，需要自动切换后再测试。',
      'SWITCH_FAILED':'自动切换rmptcp失败，已暂停测试。',
      'VERIFY_FAILED':'切换后未确认算法为rmptcp，已暂停测试。',
      'SOCKET_UNDETECTED':'无法检测实际测试socket的算法，已暂停测试。',
      'SOCKET_SWITCH_FAILED':'实际测试socket切换rmptcp失败，已暂停测试。',
      'SOCKET_VERIFY_FAILED':'实际测试socket未确认使用rmptcp，已暂停测试。',
      'MPTCP_SOCKET_UNAVAILABLE':'无法创建原生MPTCP检查socket，已暂停测试。',
      'CONFIG_TARGET_MISMATCH':'本测试要求rmptcp，配置算法不匹配，已暂停测试。'}
    return dict(ready=False,paused=True,reason=reason,message=messages[reason],detail=detail,target=TARGET)


class CCGatePaused(RuntimeError):
    def __init__(self,result):
        self.result=result
        super().__init__('CC_GATE_PAUSED: '+result['reason']+'; '+result['message'])


def ensure_socket(sock):
    result=dict(**now(),scope='owned_test_socket',target=TARGET,switched=False)
    try:
        before=sock.getsockopt(socket.IPPROTO_TCP,CC_OPTION,64).split(b'\0')[0].decode('ascii')
        if not NAME.fullmatch(before):raise ValueError('Invalid socket congestion-control name')
    except (OSError,ValueError,UnicodeError) as exc:return dict(result,**paused('SOCKET_UNDETECTED',str(exc)))
    result['before']=before
    if before!=TARGET:
        try:sock.setsockopt(socket.IPPROTO_TCP,CC_OPTION,TARGET.encode());result['switched']=True
        except OSError as exc:return dict(result,**paused('SOCKET_SWITCH_FAILED',str(exc)))
    try:after=sock.getsockopt(socket.IPPROTO_TCP,CC_OPTION,64).split(b'\0')[0].decode('ascii')
    except (OSError,UnicodeError) as exc:return dict(result,**paused('SOCKET_UNDETECTED',str(exc)))
    result['after']=after
    if after!=TARGET:return dict(result,**paused('SOCKET_VERIFY_FAILED'))
    return dict(result,ready=True,paused=False,reason='READY',message='实际测试socket已确认使用rmptcp。')


def ensure_system(apply=True,runner=command,socket_factory=open_socket):
    result=dict(**now(),scope='206_sender_system_default',target=TARGET,switched=False,commands={})
    current=runner(['sysctl','-n','net.ipv4.tcp_congestion_control']);result['commands']['current']=current
    value=current.get('stdout','').strip()
    if current.get('exit')!=0 or not NAME.fullmatch(value):return dict(result,**paused('CURRENT_UNDETECTED'))
    result['before']=value
    available=runner(['sysctl','-n','net.ipv4.tcp_available_congestion_control']);result['commands']['available']=available
    names=available.get('stdout','').split()
    if available.get('exit')!=0 or not names or any(not NAME.fullmatch(x) for x in names):return dict(result,**paused('AVAILABLE_UNDETECTED'))
    result['available']=names
    if TARGET not in names:return dict(result,**paused('RMPTCP_UNAVAILABLE'))
    if value!=TARGET:
        if not apply:return dict(result,**paused('SWITCH_REQUIRED'))
        changed=runner(['sysctl','-w','net.ipv4.tcp_congestion_control='+TARGET]);result['commands']['switch']=changed
        if changed.get('exit')!=0:return dict(result,**paused('SWITCH_FAILED'))
        result['switched']=True
    verified=runner(['sysctl','-n','net.ipv4.tcp_congestion_control']);result['commands']['verify']=verified
    result['after']=verified.get('stdout','').strip()
    if verified.get('exit')!=0 or result['after']!=TARGET:return dict(result,**paused('VERIFY_FAILED'))
    try:
        with socket_factory('mptcp') as sock:result['probe_socket']=ensure_socket(sock)
    except (OSError,RuntimeError) as exc:return dict(result,**paused('MPTCP_SOCKET_UNAVAILABLE',str(exc)))
    if not result['probe_socket']['ready']:
        failure=result['probe_socket'];return dict(result,**paused(failure['reason'],failure.get('detail')))
    return dict(result,ready=True,paused=False,reason='READY',message='RMPTCP检测通过'+('，已自动切换并复查。' if result['switched'] else '，无需切换。'))


def require(result):
    if not result['ready']:raise CCGatePaused(result)
    return result
