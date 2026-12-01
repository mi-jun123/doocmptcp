"""206 congestion-control admission for TC03."""
import re
import socket
from common import command,now
from native import open_socket

TARGET='rmptcp_guard'
MODULE='rmptcp_guard'
CC_OPTION=getattr(socket,'TCP_CONGESTION',13)
NAME=re.compile(r'[A-Za-z0-9_-]+')


def configured_target(config):
    if config.get('reverse_fixed') or config.get('congestion_control')=='rmptcp':
        return 'rmptcp'
    return TARGET


def paused(reason,detail=None,*,target=TARGET):
    messages={
      'CURRENT_UNDETECTED':'无法检测当前拥塞控制算法，已暂停测试。',
      'AVAILABLE_UNDETECTED':'无法检测可用拥塞控制算法列表，已暂停测试。',
      'RMPTCP_GUARD_UNAVAILABLE':'未检测到可用rmptcp_guard，已暂停测试；请先确认模块部署。',
      'MODULE_LOAD_FAILED':'本次加载rmptcp_guard失败，已暂停测试。',
      'SWITCH_REQUIRED':'当前算法不是rmptcp_guard，需要本次临时切换后再使用。',
      'SWITCH_FAILED':'自动切换rmptcp_guard失败，已暂停测试。',
      'VERIFY_FAILED':'切换后未确认算法为rmptcp_guard，已暂停测试。',
      'SOCKET_UNDETECTED':'无法检测实际测试socket的算法，已暂停测试。',
      'SOCKET_SWITCH_FAILED':'实际测试socket切换rmptcp_guard失败，已暂停测试。',
      'SOCKET_VERIFY_FAILED':'实际测试socket未确认使用rmptcp_guard，已暂停测试。',
      'MPTCP_SOCKET_UNAVAILABLE':'无法创建原生MPTCP检查socket，已暂停测试。',
      'CONFIG_TARGET_MISMATCH':'本测试要求rmptcp_guard，配置算法不匹配，已暂停测试。'}
    return dict(ready=False,paused=True,reason=reason,message=messages[reason].replace(TARGET,target),detail=detail,target=target)


class CCGatePaused(RuntimeError):
    def __init__(self,result):
        self.result=result
        super().__init__('CC_GATE_PAUSED: '+result['reason']+'; '+result['message'])


def ensure_socket(sock,*,target=TARGET):
    if target not in (TARGET,'rmptcp'):raise ValueError('Unsupported TC03 congestion control')
    result=dict(**now(),scope='owned_test_socket',target=target,switched=False)
    try:
        before=sock.getsockopt(socket.IPPROTO_TCP,CC_OPTION,64).split(b'\0')[0].decode('ascii')
        if not NAME.fullmatch(before):raise ValueError('Invalid socket congestion-control name')
    except (OSError,ValueError,UnicodeError) as exc:return dict(result,**paused('SOCKET_UNDETECTED',str(exc),target=target))
    result['before']=before
    if before!=target:
        try:sock.setsockopt(socket.IPPROTO_TCP,CC_OPTION,target.encode());result['switched']=True
        except OSError as exc:return dict(result,**paused('SOCKET_SWITCH_FAILED',str(exc),target=target))
    try:after=sock.getsockopt(socket.IPPROTO_TCP,CC_OPTION,64).split(b'\0')[0].decode('ascii')
    except (OSError,UnicodeError) as exc:return dict(result,**paused('SOCKET_UNDETECTED',str(exc),target=target))
    result['after']=after
    if after!=target:return dict(result,**paused('SOCKET_VERIFY_FAILED',target=target))
    return dict(result,ready=True,paused=False,reason='READY',message=f'实际测试socket已确认使用{target}。')


def ensure_rmptcp():
    """Probe the native MPTCP socket without changing the system default."""
    try:
        with open_socket('mptcp') as sock:
            return ensure_socket(sock,target='rmptcp')
    except (OSError,RuntimeError) as exc:
        return paused('MPTCP_SOCKET_UNAVAILABLE',str(exc),target='rmptcp')


def ensure_system(apply=True,runner=command,socket_factory=open_socket,*,set_default=True):
    result=dict(**now(),scope='206_sender_system_default',target=TARGET,switched=False,
                persistence=False,module_load_attempted=False,commands={})
    current=runner(['sysctl','-n','net.ipv4.tcp_congestion_control']);result['commands']['current']=current
    value=current.get('stdout','').strip()
    if current.get('exit')!=0 or not NAME.fullmatch(value):return dict(result,**paused('CURRENT_UNDETECTED'))
    result['before']=value
    available=runner(['sysctl','-n','net.ipv4.tcp_available_congestion_control']);result['commands']['available']=available
    names=available.get('stdout','').split()
    if available.get('exit')!=0 or not names or any(not NAME.fullmatch(x) for x in names):return dict(result,**paused('AVAILABLE_UNDETECTED'))
    result['available']=names
    if TARGET not in names:
        if not apply:return dict(result,**paused('RMPTCP_GUARD_UNAVAILABLE'))
        result['module_load_attempted']=True
        loaded=runner(['modprobe',MODULE]);result['commands']['module_load']=loaded
        if loaded.get('exit')!=0:return dict(result,**paused('MODULE_LOAD_FAILED',loaded.get('stderr')))
        available=runner(['sysctl','-n','net.ipv4.tcp_available_congestion_control'])
        result['commands']['available_after_load']=available;names=available.get('stdout','').split()
        if available.get('exit')!=0 or not names or any(not NAME.fullmatch(x) for x in names):
            return dict(result,**paused('AVAILABLE_UNDETECTED'))
        result['available']=names
        if TARGET not in names:return dict(result,**paused('RMPTCP_GUARD_UNAVAILABLE'))
    if value!=TARGET and set_default:
        if not apply:return dict(result,**paused('SWITCH_REQUIRED'))
        changed=runner(['sysctl','-w','net.ipv4.tcp_congestion_control='+TARGET]);result['commands']['switch']=changed
        if changed.get('exit')!=0:return dict(result,**paused('SWITCH_FAILED'))
        result['switched']=True
    verified=runner(['sysctl','-n','net.ipv4.tcp_congestion_control']);result['commands']['verify']=verified
    result['after']=verified.get('stdout','').strip()
    required = TARGET if set_default else value
    if verified.get('exit')!=0 or result['after']!=required:return dict(result,**paused('VERIFY_FAILED'))
    try:
        with socket_factory('mptcp') as sock:result['probe_socket']=ensure_socket(sock)
    except (OSError,RuntimeError) as exc:return dict(result,**paused('MPTCP_SOCKET_UNAVAILABLE',str(exc)))
    if not result['probe_socket']['ready']:
        failure=result['probe_socket'];return dict(result,**paused(failure['reason'],failure.get('detail')))
    if not set_default:
        return dict(result,ready=True,paused=False,reason='READY',
                    message='rmptcp_guard 测试套接字检查通过，系统默认算法保持原值。')
    return dict(result,ready=True,paused=False,reason='READY',message='rmptcp_guard检测通过'+('，已本次临时切换并复查。' if result['switched'] else '，无需切换。'))


def require(result):
    if not result['ready']:raise CCGatePaused(result)
    return result


if __name__=='__main__':
    import argparse,json
    from pathlib import Path
    from common import write_json
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-only',action='store_true',help='Do not load modules or change the system default')
    parser.add_argument('--output',type=Path,help='Optional new JSON evidence file')
    args=parser.parse_args()
    result=ensure_system(apply=not args.check_only)
    if args.output:write_json(args.output,result)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    raise SystemExit(0 if result['ready'] else 2)
