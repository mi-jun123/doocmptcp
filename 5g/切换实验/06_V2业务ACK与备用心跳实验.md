# V2：主路业务ACK辅助、备用路独立心跳

2026-10-24，用户已明确要求构建并执行新版实验，本轮范围已由仅设计转为实现和板端测试。

源码入口：[ack_switch_v2/README.md](../deployment/rk3588/ack_switch_v2/README.md)。V2位于新的独立目录，未覆盖旧路由实验和历史模型。本目录原`代码/`仍是旧手动切换副本，不包含V2，不能与新版本混用。

## 已实现内容

| 文件 | 用途 |
|---|---|
| [protocol.py](../deployment/rk3588/ack_switch_v2/protocol.py) | 独立会话、路径/序号校验、确认新鲜度及主路心跳抑制 |
| [endpoint.py](../deployment/rk3588/ack_switch_v2/endpoint.py) | 双通道业务收发、业务ACK、备用心跳、自动回退、空闲补探测、接口重枚举后socket重建 |
| [capture_v2.py](../deployment/rk3588/ack_switch_v2/capture_v2.py) | 双端IPv4/UDP头部入站与出站取证 |
| [compare.py](../deployment/rk3588/ack_switch_v2/compare.py) | 独立release部署、固定路径基线与10/20 ms对照、有限时长进程及清理 |
| [analyze.py](../deployment/rk3588/ack_switch_v2/analyze.py) | 序号匹配、业务吞吐/丢包、闭环恢复与数据进展验收 |
| [report.py](../deployment/rk3588/ack_switch_v2/report.py) | 按周期汇总，区分无效轮次，不把未命中主路的故障当成功切换 |
| [diagnose.py](../deployment/rk3588/ack_switch_v2/diagnose.py) | 只读接口/USB日志与有限次数双向探测 |
| [test_v2.py](../deployment/rk3588/ack_switch_v2/test_v2.py) | 协议、迟到ACK、恢复资格、接口重建及真实本地UDP对照测试 |

主路只有在近期持续发业务且业务ACK对应请求年龄<0.7H时才减少心跳；备用路一直按周期探测。业务ACK停止但心跳仍可达时，业务超时也能触发回退。主路恢复后不抢占当前链路。

链路固定为wg0上的10.0.0.4↔10.0.0.2，以及eth1上的192.168.1.206↔192.168.1.204。程序只选择自身UDP通道，不改系统路由、默认网关、eth0或现有WireGuard配置。

## 本轮证据入口

| run | 范围与状态 |
|---|---|
| [ack_v2_preflight_20261024_01](../experiments/new_runs/rk3588/ack_v2_preflight_20261024_01/) | 两端SSH身份、sudo、独立路由只读预检通过 |
| [ack_v2_compare_20261024_01](../experiments/new_runs/rk3588/ack_v2_compare_20261024_01/) | H=120 ms未通过就绪门槛，无业务数据；保留旧抓包仅入站的问题证据 |
| [ack_v2_compare_20261024_02](../experiments/new_runs/rk3588/ack_v2_compare_20261024_02/RESULTS.md) | 目标1 Mbit/s/方向，4组基线与3轮10/20 ms配对；保守200 ms均未完整通过，有无效轮次及未命中主路的预定故障，均保留 |
| [ack_v2_compare_20261024_03](../experiments/new_runs/rk3588/ack_v2_compare_20261024_03/) | 250 kbit/s复测，第二组基线因电台不可用而停止，未进入该run的故障组 |
| [ack_v2_diagnostic_20261024_01](../experiments/new_runs/rk3588/ack_v2_diagnostic_20261024_01/) | 发现204的电台USB/RNDIS断开与重枚举记录；稍后两路各5次ping恢复，不证明间歇故障已消除 |
| [ack_v2_compare_20261024_04](../experiments/new_runs/rk3588/ack_v2_compare_20261024_04/RESULTS.md) | 修订后250 kbit/s复测：4组基线PASS、10 ms故障组FAIL；20 ms组回收时SSH断连，数据及最终状态待补采 |

本轮完整移交见[工作移交说明](07_工作移交说明_20261024.md)。最新run不能用较早的restoration.json代替最终核验。

1 Mbit/s对照中，按双端完成且路径证据完整的故障组计算，双板心跳及其ACK的UDP平均流量：10 ms约207.82 kbit/s，20 ms约112.54 kbit/s。忙时主路心跳抑制槽位比例约91.56%和88.18%。这些是实测实验协议UDP流量，包含预热/空闲/收尾，不包含IP、VPN和无线层开销。

该轮有效样本的平均单向业务goodput约0.891和0.902 Mbit/s；业务丢包分别约1.059%和2.463%。环境波动、无效轮次和有限样本影响比较，不能把差异单独归因于探测周期。20 ms降低开销这一观察不等于其已满足200 ms恢复。

## 运行与分析

以下命令是后续复现入口，使用新编号：

```powershell
python -B -m unittest discover -s deployment/rk3588/ack_switch_v2 -p test_v2.py -v
powershell -NoProfile -File deployment/rk3588/ack_switch_v2/run_local.ps1 -RunId ack_v2_check_YYYYMMDD_unique -Mode inspect
powershell -NoProfile -File deployment/rk3588/ack_switch_v2/run_local.ps1 -RunId ack_v2_compare_YYYYMMDD_unique -Repeats 3 -TimeoutMs 180 -Bitrate 250000
python -B deployment/rk3588/ack_switch_v2/report.py experiments/new_runs/rk3588/ack_v2_compare_YYYYMMDD_unique
```

180 ms是本轮保留的对照阈值，不是200 ms达标参数。若链路未就绪或USB仍断开，先保留失败证据并处理稳定性，不能反复挑选通过片段。探测周期、确认截止、业务速率是不同参数，不能把10 ms探测直接说成10 ms恢复。

## 判读与恢复

业务ACK在本实验接收器接收并记录业务后生成，未连接真实视频或飞控。吞吐是合成业务在指定负载下的交付速率，不是无线链路容量。

故障由206实验程序只丢弃自身通道的收发实现，保留注入实际时刻；不停止拨号/VPN或操作全局防火墙。故障恢复取“本地注入→故障后备用路业务ACK”，包含回程，是单向业务交付的保守上界。接收端进展间隔单独按各板自己的时钟计算。

所有进程有有限时长和独立timeout监督。退出释放socket；没有新路由需要reset。最终状态见每个run的restoration.json，核对管理地址/原路由和无实验进程。接口重枚举处理只重建本进程socket，不能修复USB供电/连接/设备本身，当前不判断其物理根因。
