# TC03 v1.3：RMPTCP自主检测、切换及暂停

当前206发送、201转发电台流、云端接收；PC默认接201并经201管理206。v1.2的显式半关闭/EOF交接保留，既有RMPTCP、测量窗口、路由租约和端点保护条件保持。

每次一键测试先deploy→cc-check→path-prepare→preflight→start；preflight/start入口也强制cc-check，直接板端send/pair每模式开始前再次检查。仅206发送端的系统默认算法和实际测试socket要求rmptcp；201和云端系统默认不修改。检测系统current/available，当前已是rmptcp则复查；当前为其它已检测算法且rmptcp可用，则临时sysctl -w net.ipv4.tcp_congestion_control=rmptcp并回读，再创建无外部连接的MPTCP检查socket验证TCP_CONGESTION。

算法缺失、列表/当前读取失败、切换失败、回读不符、原生MPTCP socket不可用或实际socket算法无法确认时：暂停并返回中文原因、退出码2，不启动聚合业务。不加载未知模块、不安装或编译内核。sysctl不写永久配置，重启后依据系统原配置；下次测试重新检测。系统默认影响之后新建连接，实际测试socket还会在建连前、建连后及握手后独立读取/必要时设置rmptcp并再次确认。

运行中某模式CC检测失败时，保存pause.json，停止后续ABC模式并按原流程收尾；不假称性能通过，不自动无限重试或自动恢复。问题修复后先用cc-check复查，再以新RunId启动。

Windows项目根目录：
```powershell
$env:RK3588_SSH_ENTRY="201"
$run="tc03_"+(Get-Date -Format "yyyyMMdd_HHmmss")
powershell -NoProfile -File deployment/rk3588/tc03_v1_3/run_trial.ps1 -RunId $run -ConfigPath deployment/rk3588/tc03_v1_3/config.example.json
```
只部署及算法检查，不发送测试业务：
```powershell
powershell -NoProfile -File deployment/rk3588/tc03_v1_3/run_local.ps1 -Action deploy -RunId $run
powershell -NoProfile -File deployment/rk3588/tc03_v1_3/run_local.ps1 -Action cc-check -RunId $run
```
cc_check.json保存current/available/切换/回读/MPTCP socket结果；各模式cc_check.json、socket_cc_check.json、socket_cc_connected.json、socket_cc_ready.json保存实际证据。PAUSED时查看对应pause.json及pair_result.json.paused。新一键入口会将运行中暂停提示带回PC；cc-check未通过时尚未准备测试路由或启动观察端。

每轮使用独立冻结release和RunId。既往v1.2/v1.1测试恢复用其原版本，不覆盖旧release。常规stop/path-release/collect及CSV自动保存方式不变，数据在runs/<RunId>/与本机experiments/new_runs/rk3588/<RunId>/。
