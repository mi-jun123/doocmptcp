# TC03聚合测试v1.2：ABC连接收尾修正

206发送、201电台流转发、49.235.168.27:35943云端接收。电脑默认接201，经201管理206。继续使用既有内核MPTCP和rmptcp，无DDQN接入或内核编译。

正式每模式10秒预热+60秒测量/N10，0.5秒采样、16384B载荷、原MP4循环字节流、不限应用速率。ABC分别建立连接，两路同时进展才验证C；计量与35%/150%门限保持。

v1.2只修正模式交接：WINDOW_END后206停止写入并shutdown(SHUT_WR)；云端在正式窗及0.3秒尾部观察结束后，有界读到发送端EOF，额外drained_wire_bytes不计入吞吐。云端发送RESULT后shutdown(SHUT_WR)，206读到EOF再close。SocketClosure在Guard内部，保持本模式接口隔离直到关闭socket。错误模式先发送STOP_SENDING，再尝试同样的关闭流程。close_timeout_s默认10秒，允许1—15秒；没有EOF则记录失败，不当作完成。

原有mode_settle_s20秒/最大30秒、已知四元组检查、未知连接/ss错误/超时拒绝和Guard再复核保留。不会杀系统连接、清conntrack或改变wg0/默认路由/拨号服务。网络断开或内核故障时不能保证三模式成功；保证有界失败并记录原因。

Windows项目根目录运行：
```powershell
$env:RK3588_SSH_ENTRY="201"
$run="tc03_"+(Get-Date -Format "yyyyMMdd_HHmmss")
powershell -NoProfile -File deployment/rk3588/tc03_v1_2/run_trial.ps1 -RunId $run -ConfigPath deployment/rk3588/tc03_v1_2/config.example.json
```

一键部署→path-prepare→preflight→start→status→finally stop/path-release/collect。恢复同一编号用run_local.ps1 -Action stop、path-release、collect；不要重用已经START的编号。CSV固定文件被占用时关闭Excel/WPS后离线organize，不重跑实验。

原始runs/<run_id>/：sender206/A|B|C/connection_close.json，云端每会话result.json中的close_drain及connection_shutdown.json。每模式独立capture epoch。现存数据均回收并SHA核验，collect自动更新本机四张中文CSV。代码版本和旧测试实际状态分别保留，不把TCP回环测试称作MPTCP实测。
