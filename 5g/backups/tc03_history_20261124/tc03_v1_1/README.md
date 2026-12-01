# TC03聚合测试脚本修订版v1.1

本版修正测试流程，继续使用原RMPTCP拥塞控制；不是RMPTCP V2，不编译/加载新内核模块。旧`deployment/rk3588/tc03_v1`及旧release/runs完整保留。

电脑网线接201：默认PC→192.168.50.201→206（首选电台192.168.1.206，备用WG10.0.0.4）。206固定发送；201将电台流经自身5G转发；49.235.168.27:35943云端接收。若明确改接206，PC设置`$env:RK3588_SSH_ENTRY="206"`；接201设置`"201"`。仅影响SSH控制，不改设备地址/默认路由/WG。账号口令和会话密钥只用PC临时环境及既有凭据，不写入配置或日志。

## 本版改变

1. 云端每个被接受的连接使用独立HeaderObserver，采集器在accept之前布置。原始头部记录/PCAP在`receiver_cloud/captures/epoch_001/`等目录；每会话result.json记录capture_epoch。旧epoch的累计丢弃不再传入下一epoch；本epoch仍必须满足原来的握手、同token子流/载荷进展、capture_error为空及capture_drops=0。若重布置期间错过必要握手，不会假造证据或当成通过。
2. `mode_settle_s`默认20秒，配置允许1—30秒。下一模式仅等待本轮已确认上一MPTCP socket的四元组自然消失；探测每0.5秒、保存endpoint_settle.json。未知连接、ss异常、取消或超时仍拒绝，之后Guard再独立复核。保留最小1秒间隔，不强杀socket、不清conntrack。owned_endpoint_tuples来自本轮真实socket/原生数组，不猜造。
3. status/stop/path-release/collect先分节点恢复，不要求两板同时可达。直接入口失联时仍能独立处理云端。每节点错误保存在recovery.json；部分回收标partial=true、退出码2，不冒充完整。有限租约看护继续兜底；不可达节点恢复后用同一RunId重试收尾。新进程同时核对boot/PID/start_ticks/argv，旧元数据仍核对PID/start_ticks/argv；不会按PID单独杀进程。
4. sender_result及报告同时保留sender_error和receiver_error，有效error优先发送端错误、再接收端错误。FAILED且云端NOT_READY不再只显示null；旧档案不改写。

## Windows PC操作

在项目根目录`C:/Users/11547/Desktop/5g`输入，先确认设备稳定、没有其他试验。

```powershell
$env:RK3588_SSH_ENTRY="201"
$run="tc03_"+(Get-Date -Format "yyyyMMdd_HHmmss")
# 一键正式ABC：各10秒预热+60秒窗口，N10，0.5秒采样
powershell -NoProfile -File deployment/rk3588/tc03_v1_1/run_trial.ps1 -RunId $run -ConfigPath deployment/rk3588/tc03_v1_1/config.example.json
```

配置`pair_id`若含REPLACE会自动以本RunId生成分组；高度/航点未提供保持null。每次新测试必须新RunId；不复用已START编号。正式窗口/N、16384B载荷、文件循环、RMPTCP及原增益35%/150%门限不变。接口统计不等于云端有效吞吐；null不等于0；单独C测试不计算ABC增益。

只部署和验证版本（不启动业务）：

```powershell
powershell -NoProfile -File deployment/rk3588/tc03_v1_1/run_local.ps1 -Action deploy -RunId $run -ConfigPath deployment/rk3588/tc03_v1_1/config.example.json
powershell -NoProfile -File deployment/rk3588/tc03_v1_1/run_local.ps1 -Action status -RunId $run
```

中断/恢复时，对同一实际RunId依次执行；单节点出错仍会处理其它可达节点，检查每次动作的recovery.json，不删除历史文件：

```powershell
powershell -NoProfile -File deployment/rk3588/tc03_v1_1/run_local.ps1 -Action stop -RunId $run
powershell -NoProfile -File deployment/rk3588/tc03_v1_1/run_local.ps1 -Action path-release -RunId $run
powershell -NoProfile -File deployment/rk3588/tc03_v1_1/run_local.ps1 -Action collect -RunId $run
```

原脚本部署的旧轮次用旧v1入口/冻结release恢复，不把v1.1配置写回旧run。部分collect保留，可恢复后再collect到新目录；完整数据质量高于部分数据。云归档始终核对主机公钥和SHA，板端不可达时可走PC原生OpenSSH回收云数据。

## 验证与数据

本地：`python -B -m unittest discover -s deployment/rk3588/tc03_v1_1 -p "test*.py" -v`。包含合成MPTCP诊断后端＋真实本地TCP传输的采集重布置/门控验证，不能把它称为真实MPTCP或板端业务验证。

隔离验证：`-Action native-smoke`在206和云端测试原生MPTCP回环；`-Action watchdog-check`只在206测试随机本机端口的独立看护清理，不跑公网ABC。均须先deploy，再用本部署RunId调用；不与正式测试同时进行。

本地`experiments/new_runs/rk3588/<RunId>/`；206/201 `/home/firefly/5g-ddqn-lab/tc03_v1_1/releases/<RunId>/`，云端对应`/home/ubuntu/5g-ddqn-lab/tc03_v1_1/releases/<RunId>/`，远端数据仍在项目`runs/<RunId>/`。prepared.json保存三端SHA、README和配置；板端只部署标准库runtime，不安装PC的paramiko或测试依赖。

collect自动更新4张中文CSV及原始副本：`experiments/csv_records/日常数据/`。文件占用时先关闭Excel/WPS，再离线执行原CSV脚本`-Action organize`，不为同步CSV重跑试验。

仍有限制：单模式高负载采集仍可能丢弃，严格证据检查可能拒绝该模式；本版不把采集丢弃改称业务丢包，也不放宽验收。未知MPTCP子流若超过自然退出时限仍失败，须保留状态另行定位。
