# 206发送 / 201接收：独立部署和短测版本

用户2026-10-27明确指定201为接收端。本目录独立于原206/204版本；只改主机/地址映射、发布与报告工具，原endpoint.py/protocol.py逐字节保留。

| 角色 | 管理SSH | WG / path0 | 电台 / path1 |
|---|---|---|---|
| client发送 | firefly@192.168.50.206 | 10.0.0.4:35924，wg0 | 192.168.1.206:35924，eth1 |
| peer接收/ACK | firefly@192.168.50.201 | 10.0.0.5:35924，wg0 | 192.168.1.201:35924，eth1 |

管理路径、系统默认路由、现有WG和拨号配置均不修改。接收端仍发心跳、心跳ACK及业务ACK。201首次安装不要求存在206的旧原V2远端release；上传原样核心后回读SHA核对，206额外检查原release未改。

从项目根目录运行，凭据临时取自本机既有DPAPI文件，也可由环境提供，脚本不保存口令：

```powershell
# 独立路径预检；会各发3个ICMP探测包
powershell -NoProfile -File deployment/rk3588/event_trace_201_v1/run_local.ps1 -Mode Preflight -RunId tx206_rx201_preflight_YYYYMMDD_unique

# 部署双端并尝试12秒主路故障短测：20ms/H180/资格500ms，业务+0.2s中断path0五秒
powershell -NoProfile -File deployment/rk3588/event_trace_201_v1/run_local.ps1 -RunId tx206_rx201_short_YYYYMMDD_unique

# 单独5秒电台UDP收发验证；不切换，用独立端口35925
powershell -NoProfile -File deployment/rk3588/event_trace_201_v1/run_local.ps1 -Mode RadioSmoke -RunId tx206_rx201_radio_YYYYMMDD_unique

# 对已有自动换路run仅复查状态，不发业务/故障
powershell -NoProfile -File deployment/rk3588/event_trace_201_v1/run_local.ps1 -Mode VerifyOnly -RunId tx206_rx201_short_YYYYMMDD_unique
```

`-Mode Diagnose`做有限公网/WG探测及只读板端状态采集；`-Mode ModemReadOnly`复用既有验证的201只读AT查询并恢复串口设置，不重新附着或重启模块/服务。每次使用新run-id，VerifyOnly每次另存晚期快照。

`-Mode CompareExit`对比201默认/指定接口的公网ICMP；`-Mode CellularDataReadOnly`对照两板的注册/数据上下文/模块地址与主机地址、raw_ip、过滤后的拨号日志及绑定wwan0的有限DNS/TCP探测；`-Mode DialerLogsReadOnly`只读201服务与日志、DHCP处理范围。以上模式均不重连/重启或写网络配置。2026-10-27新增数据诊断显示201注册和IP分配正常，但DNS/UDP、TCP全部超时，206对照正常，具体根因未定；见[诊断结果](../../../experiments/new_runs/rk3588/cellular201_compare_20261027_01/RESULTS.md)。

主路故障测试两路均就绪才开始业务及故障；只有电台可用时，端点在额外等待到期后报`both_channels_not_ready`退出。此时业务/故障/换路数均为0，不能报告成功切换。`RadioSmoke`是另一个协议的小UDP回显功能验证，不能代替V2双路验收、吞吐或200ms验收。

2026-10-27实测：201已部署；电台双向Ping各3/3；电台业务短测148发送/148对端收到/148回包、平均RTT26.938ms。5G主备测试因201公网/WG通道不通未就绪，未发生故障切换。201SIM READY、NR5G-SA/n41注册附着成功，也不能据此把公网数据路径判为正常。完整记录见[部署与联合短测13](../../../切换实验/13_206发送201接收部署与联合短测_20261027.md)。
