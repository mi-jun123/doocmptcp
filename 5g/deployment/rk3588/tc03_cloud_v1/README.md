# TC03 CLOUD：B电台限速，C双路不加测试限速

206 的正式控制固定走 `电脑 → 201 192.168.50.201:22 → WireGuard → 206 10.0.0.4:22`。部署、启动、状态查询、停止、路径释放和回收都使用该入口。WireGuard 不通时，状态与收尾记录将 206 标为不可达。201 和云端仍可独立查询、停止和回收。

## 同轮只部署一次，C 完成后统一回传

通过 [整轮回传入口](../open_experiment_panel_batch_live.cmd) 打开标题带「整轮回传」的实测窗口，为下一次 ABC 建新编号。每轮首次 A 向三端部署一份冻结版本，各次启动保留独立测量目录并核对三端版本。每模式固定预热 10 秒并连续测量 60 秒。整轮回传版已本地验证，尚未部署到实测设备。

阶段结束后先停止三端并释放临时路径。A/B 只取回板端结果和云端逐帧复算的小回执，原始日志及抓包留在三端。B 绑定同轮已验 A，C 另外要求 B 的限速撤销。中断窗口留档，原编号重新测当前模式。

C 验证完成后自动回收整轮的三端原始日志和抓包，包括中途停止的尝试。每次归档保留独立校验记录，完整归档后的 `latest_report.json` 指向合并报告。回传中断时用原编号点「补回收」，已经校验归档的尝试直接复用。阶段小回执在轮次 `attempts/<attempt>/receipt_*`，完整回收路径在对应的 `archive.json`。通过原实测窗口创建的轮次继续使用原入口。

## 同轮跨起降暂停与续测

在电脑上打开 PowerShell。首次启动用新 `RunId`，同轮后续操作沿用这个值。每次只启动 A、B 或 C 中的一个模式，完成或暂停后收回这一段的原始资料。A 只用 5G，B 只用电台并采用已完成 A 算出的限额，C 使用双路并核验 B 的云端整形已撤销。

```powershell
Set-Location 'C:\Users\11547\Desktop\5g'
$ctl = '.\deployment\rk3588\tc03_cloud_v1\run_local.ps1'
$id = 'tc03_flight_' + (Get-Date -Format yyyyMMdd_HHmmss)
Write-Host $id
powershell -NoProfile -File $ctl -Action flight-start -RunId $id -Mode A
```

新轮默认使用 `profiles/05_flight.json`。云端从首帧起最多用 10 秒确认路径，就绪后固定预热 10 秒，再复核路径并连续测量 60 秒。预就绪、预热及正式窗的帧分别记录。若需指定航点或高度，用 `-ConfigPath` 在首次启动时传入保持 10/60 秒的本轮配置。启动后冻结配置和运行文件，同轮各次飞行使用同一份配置。当前默认在测试套接字上选择并核验 `rmptcp`，206 的系统默认拥塞算法保持原值。

这一节记录旧的逐阶段回传流程。日常使用见上方的[整轮回传入口](../open_experiment_panel_batch_live.cmd)。若需恢复旧面板启动方式，按[历史清单](../../../backups/rk3588_history_20261124/manifest.json)恢复原快捷入口。

| 操作 | 具体操作步骤 | 核验结果 |
|---|---|---|
| 查看当前轮次 | 在 PowerShell 执行 `powershell -NoProfile -File $ctl -Action flight-status -RunId $id`。 | `completed` 列出已完成模式，`current_attempt` 显示待收尾的尝试，`next_mode` 显示下一次应测的模式。 |
| 正常结束当前模式 | 保持控制窗口打开，等待测量和回收结束。 | 终端显示如 `A COMPLETE` 和原始记录路径，轮次目录出现 `completed_A.json`。下一模式须手动启动。 |
| 测到一半需落地 | 在另一个 PowerShell 窗口重新设置上面的 `$ctl` 和同一个 `$id`，执行 `powershell -NoProfile -File $ctl -Action flight-pause -RunId $id`。 | 三端停止、临时路径释放、日志回收后显示如 `A INCOMPLETE` 和原始记录路径。当前未满的测量窗口留档。 |
| 落地后重连续测 | 控制链路恢复后，执行 `powershell -NoProfile -File $ctl -Action flight-resume -RunId $id`。 | 已完成 A 则启动 B，已完成 A、B 则启动 C。中断模式重跑一个完整窗口，每次尝试使用新目录。 |
| 补回收 | 显示回收不完整时，恢复三端连接，执行 `powershell -NoProfile -File $ctl -Action flight-collect -RunId $id`。 | 分次回收目录均保留。补回收成功后，用 `flight-status` 核对 `next_mode`，再按需要续测。 |

主动暂停时，尽量在 206 仍可经 WireGuard 控制时执行，并等收尾回执后再断电。若设备先断电，重连后同编号执行 `flight-status`、`flight-collect`、`flight-resume`。确认旧尝试结束并完成回收后，入口才启动下一次测量。续测依赖前序节点留存的本轮文件，落地或重启后须保留 206 和云端的原目录。

轮次记录在 `experiments/new_runs/rk3588/<RunId>/`。`attempts/` 保存各次启动和操作日志，`completed_A.json` 等记录完整模式所在的回收目录，`latest_report.json` 指向合并报告及 CSV。每次的 `collect_*` 目录保留已能回收的三端原始文件、抓包、回收缺项和 SHA-256 清单。突然断电时，仅能回收已写入存储的内容。未满的窗口单独归档，续测只使用完整窗口计算增益。

## 同一轮分三次启动

用同一个 `RunId`，依次单独执行 `-Mode A`、`-Mode B`、`-Mode C`。A 部署并启动本轮进程。A 的预检只检查 5G 发送路径，B 启动时再检查电台端点并申请有时限的测试路由和 NAT。B 使用本轮 A 的实测吞吐计算限额，C 须核对 B 已完成并清除了云端整形。

```powershell
Set-Location 'C:\Users\11547\Desktop\5g'
$env:RK3588_SSH_ENTRY = '201'
$trial = '.\deployment\rk3588\tc03_cloud_v1\run_trial.ps1'
$ctl = '.\deployment\rk3588\tc03_cloud_v1\run_local.ps1'
$id = 'tc03_split_' + (Get-Date -Format yyyyMMdd_HHmmss)
Write-Host $id
powershell -NoProfile -File $trial -RunId $id -Mode A
powershell -NoProfile -File $ctl -Action status -RunId $id
# B 显示 READY 且电台接入就绪后执行
powershell -NoProfile -File $trial -RunId $id -Mode B
powershell -NoProfile -File $ctl -Action status -RunId $id
# C 显示 READY 后执行。C 结束后，入口停止三端进程、释放路径并回收
powershell -NoProfile -File $trial -RunId $id -Mode C
```

此入口默认使用 `profiles/04_split.json`，固定预热 0 秒。云端从第一帧开始最多用 10 秒确认真实路径，证据满足即开始 60 秒测量，路径确认阶段的帧保留为 `pre_ready`。每阶段有独立启动记录。B 最多等待 600 秒，C 最多等待 300 秒，C 启动前须有至少 100 秒的有效路径租约。报告状态带 `SPLIT_` 前缀。原 10 秒预热的一键入口继续通过省略 `-Mode` 使用。

收到 `QUEUED` 或 `ACCEPTED` 后，该模式由板端独立运行。入口等到下一阶段就绪后返回，或在确认发送进程已退出时收尾并回收。PC 重连后先执行 `status`。若控制窗口已退出，且确认试验已结束或需要主动终止，用原 `RunId` 依次执行 `stop`、`path-release`、`collect`。如果某节点暂时无法回收，恢复连接后再次执行 `collect`，每次生成独立回收目录。已获得的文件和失败记录均保留。回收目录包含 206/201/云端原始日志、抓包、阶段标记、接收帧、接口计数、进程日志和 `evidence_manifest.json` 的文件大小及 SHA-256。验收看同目录 `analysis/summary.json`，下载缺项在 `collection.json` 和 `recovery.json` 中逐项记录。

2026-11-05按用户要求修改本地政策：A自然基线，B保留电台限额，C的5G与1.4 GHz电台都不加本轮测试限速，也不设C总吞吐上限。包目录沿用tc03_cloud_v1，新计划design标记A_unshaped_B_radio_C_unshaped_v3；历史版本、冻结release和原始数据不覆盖。

本轮仅分析历史日志、修改本地代码并做本地验证，没有SSH、部署或新实网测试。设备最后部署的tc03_guard_formal_20261104_192948仍是C只放开电台、5G限速的旧版，新政策尚未生效。[算法分析及修改记录](../../../experiments/new_runs/rk3588/guard_switch_analysis_20261105_102637/RESULTS.md)。

## 模式与计量

| 模式 | 5G路径 | 电台路径 |
|---|---|---|
| A | 不加本轮限速 | 不使用 |
| B | 不使用 | 云端入口HTB rate=ceil为1.20×0.54A |
| C | 不加本轮限速 | 不加本轮限速 |

示例及4个profile显式设置c_radio_unlimited=true、c_5g_unlimited=true，max_mbps=null。C继续采用rmptcp_guard正常拥塞控制，取消的是实验速率上限。A/B1000Mbps、C2000Mbps仅为报告参考，超出保留真实值，不截断。

A完成后核对云端有效载荷，冻结B电台预算；B有效参考目标仍0.54A。1.20为线速余量设置，不是实测效率，不保证链路达到目标。保留的paths.5g额度仅供历史计划兼容，新政策下不用于C；实际case_path_limits(C)为{"5g":null,"radio":null}。

吞吐仍按云端唯一有效载荷/60秒窗计量，10秒预热、N10、原视频、CRC及35%/150%门限保持。B/C条件不同，matched_BC_radio_limits=false，不解释为同资源收益。B目标/原始及转发/双路/恢复条件全部满足后才可能标B_CAPPED_C_UNSHAPED_GROUP_PASS，仍非完整现场验收。

## B整形完整撤销后才开始C

206的6.1.118缺少HTB/flower/fq_codel，本包只在云端既有内核对B测试四元组入口整形，不换板端内核。B使用独立IFB及精确TCP35943过滤器，eth0原根队列不替换；SSH443、管理/WG及其他流不进入测试类。

B完成后移除会话过滤器，清理IFB及本轮入口队列，核验cleanup和独立watcher恢复。失败则禁止C。C回复READY前及窗口两端再确认B的IFB不存在、eth0拓扑等于B前基线。C不新建IFB，不安装路径限速或重定向过滤器。

C仍识别同token MPTCP主子流及MP_JOIN地址ID，关联NAT后四元组，检查两物理路径，见[RFC8684第3.2节](https://www.rfc-editor.org/rfc/rfc8684.html#section-3.2)。正式窗出现未知新子流、映射改变、采集缺失或任一路无进展即失败；放开限速不等于路径证明自动通过。

C保存test_shaper_absent快照，applied=false、unlimited_paths=["5g","radio"]、path_limits两路null，class_byte_deltas为空，不伪造C类计数。两路capture_tcp_payload_deltas仅用于进展，包含控制/帧开销和重传，不等于goodput；吞吐继续使用原始有效帧。

租约/操作锁、归属核验、有限期限及watcher只处理本轮B对象。外来拓扑变化时暂停，不删除外来队列/过滤器，不清空系统规则或重启管理网络。历史配置缺省两个开关false保持旧口径；c_5g_unlimited=true要求c_radio_unlimited=true和cloud_ingress后端，不静默降级旧策略。

## B 固定 5 Mbps 反推 A

独立配置 `profiles/06_reverse_fixed_rmptcp.json` 使用原生 MPTCP，业务发送套接字选择 `rmptcp`。B 的云端入口上限为 5,000,000 bit/s，以原比例 0.54 反推 A，按 HTB 的整字节速率向下取整得到 9,259,256 bit/s。A 和 B 各在自己的会话内按确切 TCP 四元组整形，均验证分类、窗口计数和回收。C 复核前两段整形已清理，再跑双路不限速。实际云端应用吞吐由收帧统计，协议开销计入整形上限。

用新编号一次启动 A、B、C，固定 WireGuard 管理。每段 10 秒预热、60 秒测量。

```powershell
$env:RK3588_SSH_ENTRY = '201'
$run = 'tc03_reverse5m_rmptcp_' + (Get-Date -Format yyyyMMdd_HHmmss)
powershell -NoProfile -File deployment/rk3588/tc03_cloud_v1/run_trial.ps1 -RunId $run -ConfigPath deployment/rk3588/tc03_cloud_v1/profiles/06_reverse_fixed_rmptcp.json
```

## rmptcp_guard按次检查

门控作用于 206。每次 `cc-check`、`preflight`、`start` 及每模式发送前查询 current/available。需要时按次执行 `modprobe rmptcp_guard`，复查后临时切换 sysctl，并核对原生 MPTCP 检查 socket 和实际业务 socket 的 `TCP_CONGESTION`。失败时暂停。

不写/etc/modules-load.d、/etc/sysctl.d或systemd开机项，不执行sysctl --system，不编译/换内核。只读查询available不会选择算法。206新发布目录可用sudo python3 cc_gate.py检查并临时选择；--check-only不加载/不改系统默认；--output保存新JSON证据。不要将新含义套到旧rmptcp release。

11月4日真实检查从cubic切到guard；正式ABC socket及153/151/148条可读持续样本均报告guard，未观察到MPTCP fallback。确认算法选择成功，但未采集每子流CA名称/guard内部状态，不据此断言全部内部规则或独立性能收益。

## Windows入口

当前未部署双路不限速政策。获准继续后，新编号先短测再正式ABC，不覆盖旧编号：

```powershell
$env:RK3588_SSH_ENTRY='201'
$run='tc03_cloud_'+(Get-Date -Format 'yyyyMMdd_HHmmss')
powershell -NoProfile -File deployment/rk3588/tc03_cloud_v1/run_trial.ps1 -RunId $run -ConfigPath deployment/rk3588/tc03_cloud_v1/profiles/01_auto_buffer.json
```

同版run_local.ps1恢复依次stop→path-release→collect，均传RunId。collect保存原始/PCAP/配置/接口/恢复及有效帧，自动更新日常4表；失败和null保留。

历史[guard正式ABC](../../../experiments/new_runs/rk3588/guard_aggregation_20261104_192355/RESULTS.md)：A/B/C=25.244467/9.236207/32.942763Mbps，增益30.494981%/256.669820%，第一项未达；201采集丢弃6430包，完整转发证据false。该轮C的5G仍限额，程序219.090秒，见[时长记录](../../../experiments/new_runs/rk3588/guard_aggregation_20261104_192355/TEST_DURATION.md)。更早[首次云端测试](../../../experiments/new_runs/rk3588/cloud_limit_implementation_20261104_1704/RESULTS.md)及[burst复测](../../../experiments/new_runs/rk3588/cloud_limit_burst_20261104_1726/RESULTS.md)保留，不作新政策结果。
