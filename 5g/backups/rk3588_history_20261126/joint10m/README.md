# 206↔201电台双向业务＋201独立5G：10分钟观测

此工具按2026-10-28用户要求设计：电台测试不依赖5G，不切换系统路由或应用路径；201蜂窝探测独立运行。没有故障注入、服务启停或网络配置写入。

## 执行

在项目根目录运行，使用新的run-id：

```powershell
powershell -NoProfile -File deployment/rk3588/joint10m/run_local.ps1 -RunId joint10m_YYYYMMDD_unique
python -B deployment/rk3588/joint10m/analyze_joint.py experiments/new_runs/rk3588/joint10m_YYYYMMDD_unique
```

既有DPAPI凭据只临时进入子进程环境，不保存明文。控制机通过固定SSH指纹连接206和201，在各板项目内创建独立版本和run目录，回读校验源码SHA，检查radio对端实际走eth1、35926端口空闲，启动有界worker。两端准备后写go标记，各用本板monotonic独立运行600秒业务，另收尾3秒。外部timeout为645秒，清理仅匹配本轮PID/代码路径/配置路径，不全局kill。

测试期间可另开终端只读查看计数：

```powershell
powershell -NoProfile -File deployment/rk3588/joint10m/run_local.ps1 -RunId joint10m_YYYYMMDD_unique -StatusOnly
```

## 电台测量

- 206：192.168.1.206；201：192.168.1.201；均显式绑定eth1/UDP35926。
- 双端同时生成和接收DATA；对端回ACK。独立session、全程业务序号及发送阶段，接收去重、记录乱序；ACK匹配本端原发送时间，2秒确认截止。每包载荷1000 B，另有46 B测试协议头及UDP/IP等开销。
- 四阶段各150秒，每方向目标载荷码率100、250、1000、250 kbit/s。不补发追赶突发，实际发送/交付速率由日志计算，目标码率不等于实测吞吐或链路容量。
- 每包记录本地时间和序号；每5秒记录接口收发/错误/丢弃、eth1 ifindex、CPU和可用内存。接口重建时只重建自身socket，不配置接口或系统路由。
- 前向丢失由成功发送序号减去对端唯一收到序号；ACK未确认另算。RTT仅在同一发送端时钟计算，跨板只关联序号，不计算未经同步的单向时延。

## 201蜂窝测量

- 每5秒：wwan0到公网VPS47.102.118.202、223.5.5.5以及wg0到WG服务器10.0.0.1的有限Ping；拨号/WG服务、握手、地址、Endpoint实际选路。
- 每10秒：显式绑定wwan0，三个DNS查询和TCP223.5.5.5:443连接。
- 每30秒：绑定wwan0、采用系统默认解析器的HTTPS请求。
- 每60秒：经过设备身份/空闲端口校验的只读AT采集，保存注册/附着/地址/射频原始回包，并检查TTY恢复。读失败保存错误，不补造RF值。
- 可选补充`-HttpsSupplement`：在当前run目录内另采6次显式移动DNS解析的HTTPS，30秒间隔。此为后半程补充，不冒充完整600秒覆盖，也不修改系统DNS。

206的5G/WG不是本次通信测试前提，工具不会因为206的WG互通失败而停止电台观测。201单项失败仍继续记录其余指标，结束按实测报告，不依赖服务active推断数据正常。

## 输出及判据

结果目录`experiments/new_runs/rk3588/<run-id>/`含原始逐包JSONL、5G/RF记录、双方配置、源码、代码哈希、前后网络快照、实际命令、收尾与缺失记录。分析生成summary.json、5秒CSV、分阶段CSV、RF/主机CSV、两组主图及主机图的PNG/PDF，以及离线可缩放dashboard.html。

分析完整性与业务质量分开：`COMPLETE_OBSERVATION`表示时长/数据/清理核验完整，并不代表零丢包、零网卡错误或长期可靠性。丢失Ping不填零RTT；缺失/重置计数记null。网卡总流量含探测及后台流量；rx_errors不等于本实验Ping丢包。HTTPS默认解析失败与显式DNS补充结果分开显示。

本次不验证DDQN、视频/TCP业务连续性、射频容量或200 ms换路目标。分析脚本已有4项本地语义校验，覆盖前向交付与ACK区别、重复/乱序计数、独立时钟/阶段关联、RTT一致性；合成数据不进入实测结果。
