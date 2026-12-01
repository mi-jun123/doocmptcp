# TC03 P1：收发程序优化第一步

2026-11-04：独立于tc03_v1_3的新候选程序。用户已明确跳过第一阶段RMPTCP优化，按步骤推进；本步只实现应用程序参数化、预读和批量供数。尚未部署或进行实网吞吐测试，201未开机。

## 测量范围与目标分开（2026-11-04补充）

12/6.5/17 Mbps是受控实验设计示例，程序按实际字节/时长计量，不把它们作为测量上限。当前`measurement_reference_mbps`配置给出更宽的报告参考范围：

| 模式 | 报告参考范围 |
|---|---|
| A 单5G | 0—1000 Mbps |
| B 电台经201上云 | 0—1000 Mbps |
| C 双路聚合 | 0—2000 Mbps |

这些范围仅用于报告复核提示，不控制发送速率、限速器或验收门限。超出时保存实际值、增加提示，图轴按实际最大值再留约10%空间；不截断、不自动失败、不自动改整形档位。所有候选配置的`max_mbps`仍为null。参考范围可配置且必须是有限正数，测得零吞吐仍正常保存为0。

字节累计采用Python整数，帧序号与逻辑偏移沿用64位字段；完整帧不会按2GiB/4GiB回绕。缺测或异常计数/零时长/NaN/Infinity输出为未知或错误并保留原始输入，避免零除及无效图坐标。35%/150%以整数有效字节和精确十进制窗口时长比较，避免恰好门限时的浮点舍入误判；显示小数不参与判定。

本次12项新增范围检查覆盖0—100000 Mbps（100 Gbps）数值计算、78,643,200,000字节窗口、32位以上序号/偏移与接口累计、CSV/HTML超参考值、异常数值和两门限等值/差1字节边界；连同原65项共77项通过。只是数值与软件检查，不证明真实链路速率或板端持续处理能力。

抓包丢弃/签名缓存溢出、磁盘/CPU等资源限制仍须板端负载实测；扩大数值范围不会把证据缺失变成成功。当前不扩大抓包内存、不关闭逐帧日志，也不改变既有严格证据检查。

## 本步内容

- 发送缓冲由硬编码512 KiB改为可配置。`null`表示不调用SO_SNDBUF、保留系统自动管理；正整数表示请求值，受系统限制。记录建连前及建连后的两端实际缓冲和可读系统上限，不改全局sysctl。
- 视频可以在建连前预读，最多64 MiB；超限或空文件直接失败。实际缓存字节计算SHA，循环偏移与原文件读取一致，A/B/C仍使用同一原视频。
- 单一写入者将多个16 KiB逻辑帧合并写入，序号、40字节帧头、偏移、CRC、云端逐帧有效字节和窗口规则保留。每批最多8 MiB，处理部分写、超时、取消及有限截止时间。
- 保存生成耗时、send调用次数/耗时、超时、部分写、生成/实际接受/未写字节和完整帧数。`send_call_ns`是调用墙钟耗时，不能直接当内核阻塞时长；发送接受字节不当作云端有效吞吐。
- 云端校验并回送同一IO配置，发送端收到确认后才供数；接收缓冲默认保留自动调节，可读回实际值。当前不改解析器、逐帧记录或采集逻辑。

RMPTCP模块/源码、已有CC准入逻辑、MPTCP调度、路由/NAT/Guard及半关闭收尾沿用v1.3。本地65项检查通过，包括实际TCP回环ABC、批量帧兼容/CRC/循环偏移、部分写/超时/真实背压截止、云端逐窗重算及原有53项回归。回环不是板端MPTCP或性能验收。

## 按步骤比较

配置位于`profiles/`，各自按同组A/B/C、10秒预热+60秒/N10、同视频/端点运行。表中只是候选参数，未测出最优值。

| 顺序 | 配置 | 发送缓冲请求 | 预读 | 每批逻辑帧 |
|---|---|---|---|---|
| 0 | 00_reference.json | 512 KiB | 否 | 1 |
| 1 | 01_auto_buffer.json | null/自动管理 | 否 | 1 |
| 2 | 02_preload.json | null/自动管理 | 是 | 1 |
| 3 | 03_batch4.json | null/自动管理 | 是 | 4（约64 KiB载荷） |

每次只推进一个配置；先完成本组的原始证据、收尾及分析，再决定下一步。参考组是P1程序的参考设置，不完全等于旧v1.3：新路径减少了复制并增加供数统计。若要评价完整程序升级的收益，另以冻结v1.3原版作邻近时段对照，不把P1参考组称为旧程序。

本步没有实现/应用链路整形、提高全局缓冲上限、算法窗口或pacing修改，也没有启动多配置自动测试。后续先实测本步，再根据证据推进测试流限定整形和固定条件下聚合对照；受控组与自然网络组分别报告。

## 验证及后续命令

Windows项目根目录本地回归（无外部流量）：

```powershell
python -X utf8 -B -m unittest discover -s deployment/rk3588/tc03_p1_v1 -p 'test_*.py' -v
```

201开机且地址/主机身份核验后，先只读检查，使用新编号：

```powershell
$env:RK3588_SSH_ENTRY='201'
$inspect='p1_inventory_'+(Get-Date -Format 'yyyyMMdd_HHmmss')
powershell -NoProfile -File deployment/rk3588/tc03_p1_v1/run_local.ps1 -Action inspect -RunId $inspect
```

本次201未开机时该地址返回了不匹配的SSH主机密钥，未通过身份校验、未认证执行远端命令。不要据此更新固定公钥或认定201重刷；先核对真实设备和地址占用。

预检完成后，第一组只选00参考配置；使用独立release，不覆盖v1.3。下面是后续实测入口，本轮没有执行：

```powershell
$run='tc03_p1_reference_'+(Get-Date -Format 'yyyyMMdd_HHmmss')
powershell -NoProfile -File deployment/rk3588/tc03_p1_v1/run_trial.ps1 -RunId $run -ConfigPath deployment/rk3588/tc03_p1_v1/profiles/00_reference.json
```

原一键deploy→cc-check→带租约path-prepare→preflight→start→stop/path-release/collect流程保留。每组目录拒绝覆盖；代码SHA、配置、前后网络快照、子流/帧/接口/201转发证据及原有CSV自动导出沿用。新增`supply_metrics.json`、`socket_buffers_before.json`、`socket_buffers_connected.json`在各模式发送目录，云端各session保存`socket_buffers.json`。本步不改变4张日常CSV结构。

手工恢复使用该组同版本入口、对应RunId的控制记录：

```powershell
powershell -NoProfile -File deployment/rk3588/tc03_p1_v1/run_local.ps1 -Action stop -RunId $run
powershell -NoProfile -File deployment/rk3588/tc03_p1_v1/run_local.ps1 -Action path-release -RunId $run
powershell -NoProfile -File deployment/rk3588/tc03_p1_v1/run_local.ps1 -Action collect -RunId $run
```

沿用现有有限路由/Guard租约和独立看护；管理eth0、WG、默认路由、拨号保持。当前未启动远端业务或网络变更，无恢复待办。

验收仍是同一组`C >= max(1.35*A, 2.5*B)`及原有双路/同会话/原始证据检查。局部程序验证和受控增益均不能代替指定航点、真实30/60/90 m AGL等完整大纲现场证据。
