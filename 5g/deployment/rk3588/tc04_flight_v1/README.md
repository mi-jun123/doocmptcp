# TC04 单次起降自然切换观测

206发送、201接收。该独立版本复用TC04 V3协议、ACK和备用心跳判定及观测阶段选路规则，扩大自然观测的有限运行时长。原版本保留。主入口仅允许natural模式，不注入业务故障，不改变接口、WireGuard、路由或拨号服务。

2026年11月24日90米轮增加启动路径适应：预热阶段优先使用设定路径；其未就绪而另一路已满足原500毫秒就绪条件时，从另一路进入观测。启动路径选择单独记startup_path_selected，不当作自然换路。启动等待上限60秒。持续观测阶段沿用原450毫秒确认超时及备用资格逻辑。当前支持最长1200秒端点、1205秒对端、1210秒抓包。

本轮 `tc04_flight_20261124_104829` 端点上限600秒，201多留5秒，双端抓包各多留5秒。开始前冻结配置、代码和SHA-256，板端有限看护独立于SSH。降落后可用cancel结束本轮工作进程，按操作者结束观测记录，已采集事件仍保留。

所有命令在Windows项目根目录输入，例中的编号使用同一个新编号。

```powershell
$env:RK3588_SSH_ENTRY='201'
$run='tc04_flight_' + (Get-Date -Format 'yyyyMMdd_HHmmss')
& deployment/rk3588/tc04_flight_v1/run_local.ps1 -Action prepare -RunId $run -Preferred 5g -Mode natural -ObserveSeconds 600 -InitialPath radio
& deployment/rk3588/tc04_flight_v1/run_local.ps1 -Action arm -RunId $run -Preferred 5g
& deployment/rk3588/tc04_flight_v1/run_local.ps1 -Action start -RunId $run -Preferred 5g

# 运行中增量读取事件摘要；不回传完整日志或抓包
& deployment/rk3588/tc04_flight_v1/flight_tools.ps1 -Action watch -RunId $run

# 降落后提前结束，或等有限时长自然结束；cancel后查到两端终态才能回收
& deployment/rk3588/tc04_flight_v1/run_local.ps1 -Action cancel -RunId $run -Preferred 5g
& deployment/rk3588/tc04_flight_v1/run_local.ps1 -Action status -RunId $run -Preferred 5g
& deployment/rk3588/tc04_flight_v1/flight_tools.ps1 -Action collect -RunId $run
```

watch和collect优先经电脑→201管理网→WireGuard 10.0.0.4访问206，不可达时使用已验证的电台192.168.2.206，仅用于TC04管理；每次记录实际入口与尝试。临时SSH不可达不影响板端原有运行时限。完整日志留板端，collect在双端结束后压缩回传，校验压缩包及每个原始文件的SHA-256。节点重启后可在确认当前测试进程及端口均空闲时回收旧任务，保留原始尾部截断，不擅自修补。自然事件CSV和原始日志由collection_completed.json定位；解析失败时保留analysis_error.json。

本机持续增量监视可用flight_tools.ps1 -Action monitor -RunId $run -Seconds 1300。它按30秒间隔保存live_monitor/samples.jsonl，检测本轮monitor_stop_requested文件后停止本机监视，不停止板端采集。

操作者报告的高度、距离及去返航标记单独保存到本轮operator_marks.jsonl；记录接收到消息的时间，观察时间未知时留空。飞行中不修改已冻结的配置，不将人工标记当作定位传感器数据。

每次自然确认超时独立编号；备用未就绪时保留等待或源路自行恢复，不计为成功换路。成功恢复由201目标链路首包、连续五包及双端抓包核验。自然物理断链起点未知，不沿用受控软件t0和500毫秒判据直接宣称飞行验收通过。
