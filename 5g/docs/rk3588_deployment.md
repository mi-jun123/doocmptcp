# RK3588 双网络部署与切换实验方案

2026-11-12 电台升级后，两板 `eth1` 地址为 206 `192.168.2.206`、201 `192.168.2.201`。当前 TC04 及两套 TC03 入口使用此地址。新一轮使用新编号准备或部署。

## 聚合测试的两个入口

两套 TC03 入口都从电脑连接 `201 192.168.50.201:22`，再经 WireGuard 管理 `206 10.0.0.4:22`。WireGuard 不通时，206 操作报告不可达。201 和云端仍按各自连接状态执行收尾。

TC03 方案 1 已提供[同一轮分三次启动入口](../deployment/rk3588/tc03_cloud_v1/README.md#同一轮分三次启动)。用同一编号依次执行 `run_trial.ps1 -Mode A`、`-Mode B`、`-Mode C`。固定预热 0 秒，路径证据就绪后开始每模式 60 秒测量。B/C 在上一阶段完成后等待显式启动。

两套入口使用同一份 `01_auto_buffer.json` 配置运行 TC03 的 A、B、C。A 和 C 的 206 直连 5G 子流走 206 自己的 5G。下面按 B 和 C 的电台子流在 201 上使用的公网出口选择命令。每组使用新编号，等上一组完成路径释放后再运行下一组。

2026-11-05 已按 `eth0 → wwan0` 顺序各实测一组。两轮出口与预期一致，C 实收分别为 17.963 和 31.431 Mbps。[双出口实测](../experiments/new_runs/rk3588/uplink_switch_20261105_170008/RESULTS.md)

**201 的 5G 模组出口**。电台流从 `201 eth1` 进入，经 `201 wwan0` 上云。用普通 PowerShell 从项目根目录运行。

```powershell
$env:RK3588_SSH_ENTRY = '201'
$run = 'wwan201_abc_' + (Get-Date -Format yyyyMMdd_HHmmss)
powershell -NoProfile -File deployment/rk3588/tc03_cloud_v1/run_trial.ps1 -RunId $run
```

这条路径已完成一组实网 ABC，聚合实收 31.523 Mbps，完整转发证据状态为 `NOT_VERIFIED`。[实测结果](../experiments/new_runs/rk3588/c_unshaped_test_20261105_105231/RESULTS.md)

**Windows 公网出口**。电台流从 `201 eth1` 进入，经 `201 eth0` 到 `192.168.50.1`，由 Windows WinNAT 转发上云。用管理员 PowerShell 从项目根目录运行，检查和实测各用一个编号。

```powershell
$inspect = 'win201_inspect_' + (Get-Date -Format yyyyMMdd_HHmmss)
powershell -NoProfile -File deployment/rk3588/uplink201_win_v1/run_local.ps1 -Action Inspect -RunId $inspect

# Inspect 报告 windows_ready=true 且 gateway_error=null 后执行。
$run = 'win201_abc_' + (Get-Date -Format yyyyMMdd_HHmmss)
powershell -NoProfile -File deployment/rk3588/uplink201_win_v1/run_local.ps1 -Action Run -RunId $run -ConfigPath deployment/rk3588/tc03_cloud_v1/profiles/01_auto_buffer.json
```

如果 Windows 已配置公网转发，可在普通 PowerShell 的 `Run` 命令中加 `-UseExistingWindowsForwarding`。此方式先从 201 绑定 `eth0` 探测云端，随后核对 B、C 的电台转发载荷。临时 WinNAT 方式额外保存 WinNAT 会话。异常中断时，用原编号和 `-Action Restore` 恢复。[Windows 入口说明](../deployment/rk3588/uplink201_win_v1/README.md)

2026-11-05最新[算法切换分析与C两路放开](../experiments/new_runs/rk3588/guard_switch_analysis_20261105_102637/RESULTS.md)：实际系统/MPTCP socket及452条可读样本确认guard，无观测fallback，性能收益尚不能单独归因。当前本地政策只限B电台，B结束完整撤销整形后C两路不限速；141项本地检查通过，未部署或实网重测，远端旧冻结版本保留。

2026-11-05已核验[11月4日guard/C电台放开的脚本与正式测试](../experiments/new_runs/rk3588/guard_aggregation_20261104_192355/RESULTS.md)：130项本地检查/三端SHA/实际socket通过。A/B/C=25.244467/9.236207/32.942763Mbps，增益30.494981%/256.669820%，第一项未达；201采集丢弃6430包。程序时长219.090秒，有效测量180秒/预热30秒，[逐模式时间记录](../experiments/new_runs/rk3588/guard_aggregation_20261104_192355/TEST_DURATION.md)。原始/CSV及收尾恢复已核验，今天仅离线整理；下文未部署/未测试为历史状态。

2026-11-04最新[rmptcp_guard按次检查方案](../experiments/new_runs/rk3588/rmptcp_guard_boot_20261104_185612/RESULTS.md)：不配置开机自动加载/持久sysctl，本地脚本每次使用前检查、必要时临时加载/切换并核对socket。已核对PC→201→206链路，206可用guard、当前仍cubic，201无guard模块；本地修改未测试/部署，后续固定201跳板。

2026-11-04最新[C电台放开政策](../experiments/new_runs/rk3588/c_radio_unlimited_20261104_183324/CHANGES.md)仅修改本地：B电台1.20×0.54A，C电台绕过本轮限速，C5G仍1.05A，无C总上限。示例/4个profile显式c_radio_unlimited=true，旧配置缺省维持旧语义；未测试、未部署，远端旧编号仍共享电台额度。

2026-11-04后续[电台系数1.20版已部署206/201/云端](../experiments/new_runs/rk3588/radio_quota_deploy_20261104_182725/RESULTS.md)：编号tc03_cloud_radio120_20261104_182725，01_auto_buffer，三端26文件SHA一致及语法OK。仅部署、未运行测试/应用限速，网络前后一致，无恢复待办；下文未部署状态为此前阶段。

2026-11-04后续用户要求调高B限速、暂不测试：[本地变更](../experiments/new_runs/rk3588/radio_quota_raise_20261104_182537/CHANGES.md)将tc03_cloud_v1电台线速系数从1.05调至1.20，B/C共享额度提高约14.29%，5G与有效目标保持。没有运行测试或部署，以下检查/实测为调整前记录。

2026-11-04已按“不更换内核”完成[云端入口限速部署与实测](../experiments/new_runs/rk3588/auto_deploy_check_20261104_162657/RESULTS.md)。206缺少HTB等能力，当前入口为[tc03_cloud_v1](../deployment/rk3588/tc03_cloud_v1/README.md)，A不限速后自动冻结B/C路径额度，C无独立总限额。最新正式A/B/C=20.322714/7.368431/26.528973Mbps，增益30.538536%/260.035577%，NUMERIC_FAIL；201捕获丢弃2134包，完整证据亦有缺口。124项本地检查、限速/恢复/CSV核验完成，三端原内核和网络状态保持，无恢复待办。[最新完整报告](../experiments/new_runs/rk3588/cloud_limit_burst_20261104_1726/RESULTS.md)。下列尚未部署等表述属于此前历史阶段。

2026-11-04新增[A基线驱动B/C限速候选AUTO](../deployment/rk3588/tc03_auto_v1/README.md)：按用户确认先A不限速，再从A自动计算并冻结B/C路径额度，独立版本、本地104项验证通过。尚未部署或实测，201未开机；真实tc/默认队列/回滚及校准仍待验证，不能沿用本地mock结论作验收。

2026-11-03[最新版v1.3正式聚合一轮完成](../experiments/new_runs/rk3588/aggregation_v13_formal_check_20261103_162319/RESULTS.md)：ABC各60秒全部完成，24.316041/1.007070/21.109146Mbps；增益-13.188393%/1996.095445%，第一门限未达，NUMERIC_FAIL。RMPTCP、ABC交接、同连接双路进展、完整201转发证据、原始/CSV及收尾核验通过，仅START一次。

2026-11-03已部署[RMPTCP自主检测与暂停模块v1.3](../experiments/new_runs/rk3588/aggregation_cc_gate_20261103_155131/RESULTS.md)：206默认cubic自动切为rmptcp，实际MPTCP socket切换及缺失算法只读暂停分支通过；53项检查、三端SHA及网络核验通过，未启动正式业务。当前入口tc03_v1_3，见[说明27](../切换实验/27_RMPTCP自主检测切换与暂停模块_20261103.md)。

2026-11-03已完成[ABC连接交接v1.2修正及实测](../experiments/new_runs/rk3588/aggregation_cycle_fix_20261103_151008/RESULTS.md)：显式半关闭/EOF交接，socket关闭后才释放Guard；42项本地检查、实际网络短测及正式10+60秒ABC均完成，旧20秒保护保留。正式A/B/C16.248559/13.817173/20.888508Mbps，增益28.556063%/51.177866%未达性能门限。原始归档补回收/SHA、CSV及收尾通过；最新入口tc03_v1_2，操作见[说明26](../切换实验/26_聚合ABC循环收尾修正与操作说明_20261103.md)。

2026-11-03已完成[旧聚合实测记录清理及两轮新测试](../experiments/new_runs/rk3588/aggregation_reset_20261103_141519/RESULTS.md)：A/B分别20.538982/8.434483和23.492471/8.233506Mbps；两轮C均因上一电台会话持续ESTAB而等待超时，聚合与增益未测、NOT_VERIFIED。三端旧实测日志已删除，新数据与切换记录保留，最终收尾及CSV核验通过。

2026-11-03按用户要求删除旧聚合实验记录；原有聚合数值不再作为可追溯结果使用。切换原始记录及脚本/部署版本/操作说明保留。最新清理及两轮新测见 `experiments/new_runs/rk3588/aggregation_reset_20261103_141519/RESULTS.md`。


更新日期：2026-10-21。实机：两台Firefly AIO-3588Q。最新执行状态和结果入口见根目录 `agent.md`；本方案说明可复用的方法与验证边界。

2026-11-03已完成[TC03测试脚本v1.1修正、三端部署与说明同步](../experiments/new_runs/rk3588/script_update_20261103_131748/RESULTS.md)：独立采集、有界本轮会话收尾、分节点恢复及云端错误传播；61项本地检查及原生回环/看护/身份验证通过，网络恢复核验通过，未启动正式ABC。旧版与历史数据保留；[最新操作说明25](../切换实验/25_聚合脚本v1.1修正部署与使用说明_20261103.md)，正式聚合入口改为`deployment/rk3588/tc03_v1_1/run_trial.ps1`。

2026-11-03日常操作入口：[切换、聚合与CSV脚本使用说明24](../切换实验/24_切换聚合与CSV脚本使用说明_20261103.md)，按现有脚本核对Windows PC输入、聚合一键/切换待命及回收、CSV自动保存/恢复/清空。仅文档和静态语法核对，不部署、不测试、不编译RMPTCP V2。

2026-11-02完成[切换及4表自动保存实机短测](../experiments/new_runs/rk3588/switch_csv_check_20261102_183447/RESULTS.md)：经201控制206，双向软件中断上界398.489/465.197ms、六项通信检查通过；collect自动导出2事件/14节点及23原始副本。首次固定表占用关闭后离线重发成功，4表最终核验通过；PC控制台编码与临时文件残留已修复，板端无需再部署。当前无残留测试进程/端口，地址/路由一致。

2026-11-02日常输出已整理为[4张中文CSV](../experiments/csv_records/日常数据/说明.md)：切换结果/节点、聚合整窗及子窗吞吐、206双接口发送量。原始日志、配置和PCAP普通副本在同一文件夹的“原始数据”，按实验编号及设备分类，CSV列出文件和行号/字段位置。现有collect在PC端自动更新；板端程序及网络配置不变。旧英文表保留到历史导出，不再重复生成；[离线organize操作](../deployment/rk3588/csv_records/README.md)。

2026-11-02新增[控制机多轮CSV记录接入](../deployment/rk3588/csv_records/README.md)：聚合和切换仍按原步骤运行，collect之后自动更新同标签跨轮总表；无需在206/201/云端安装或部署新采集模块。已用历史数据及本地测试验证，不启动新的板端试验。

当前聚合与切换操作总表：[说明23](../切换实验/23_聚合与切换操作总表及实验编号说明_20261029.md)。标明Windows PC输入位置、两套入口及角色、时间编号、待命START、停止/回滚/回收。2026-10-30已完成[air入口首次六项通信台架实测](../experiments/new_runs/rk3588/tc04_air_first_20261030_090721/FINAL_REPORT.md)：双板部署/待命/触发/回收通过，双向软件中断上界415.294/457.728ms，六项PASS；地址/路由未变、进程退出及端口释放。未核实206管理线物理断开，未飞行。

2026-10-29后续实测见[说明22及逐步命令](../切换实验/22_TC03三节点实测与逐步操作_20261029.md)：35943已通，206/201/云端运行代码哈希一致，三模式10+60s完成，平均28.22/16.61/32.49Mbps；本组增益未达标，201捕获丢弃使完整转发证据不通过。有限/32双出口及端口限定NAT已回滚，原默认/WG/全局配置恢复核验通过。下述说明21的端口/路径缺口为此前时点状态。

2026-10-29后续完成独立[TC03代码与操作入口](../deployment/rk3588/tc03_v1/README.md)，当前[部署和实测边界见说明21](../切换实验/21_TC03测试代码部署与验证_20261029.md)：版本08已部署206/201/云端，本地19项及原生回环/清理通过；正式公网三模式尚未跑通。35943不可达、电台实际网关不符及201电台公网回程为前置缺口，未自动修改路由/NAT或接管既有服务。以下方案阶段“尚待实施”为历史状态。

2026-10-29新增[5.3 TC03聚合吞吐量测试规程](../切换实验/20_TC03聚合吞吐量测试实验方案与操作方法_20261029.md)：206发送、5G直达云端，电台经201公网转发至同一云端重组计量。201为聚合试验的转发网关，下述206/201应用收发是历史切换测试角色。新规程仅完成文档，模式隔离、接收窗口和新采集代码尚待实施验证，不能直接使用旧切换命令运行TC03。

2026-10-27当前组合改为206发送、201接收，已独立部署并联合短测：[当前部署与结果13](../切换实验/13_206发送201接收部署与联合短测_20261027.md)。电台148/148通过，201公网/WG不通导致双路未就绪，未完成真实主备切换。下述206/204地址和VIP路由为历史基线，不直接套用于201。

2026-10-24新增独立[V2业务ACK/备用心跳执行版本](../切换实验/06_V2业务ACK与备用心跳实验.md)。该版本在固定双UDP通道上选择路径，不修改系统路由；本文件下述VIP /32机制保留为历史受控基线，两者不可混跑。

2026-10-27整理[发送端与接收端设备部署方案](../切换实验/12_发送端与接收端设备部署方案_20261027.md)，作为当前V2的双板部署操作入口。206负责发送业务，204接收并返回ACK；含仅部署与实际测试两类命令，以及201独立WG部署的适用边界。本次只整理文档，未远端操作。

独立的通信链路构建与ping测试代码已整理至[`deployment/rk3588/switching_experiment/`](../deployment/rk3588/switching_experiment/README.md)，提供双板自动入口和板端手工命令。按用户最新要求，本轮暂不提供视频代码。

## 最新完整试验

用户最新目标为无人机业务回传中切换小于200 ms，并确认先只验链路切换、随后补业务参数。新增[200 ms验收规范](handover_200ms.md)。`handover_20261021_02`在100 Hz配置（实测95.50 Hz）、46秒内完成20次交替切换，4393包全部收到；接收端最大数据进展间隔70.12 ms、回包端114.34 ms，40个双端观测窗口与42个选路阶段数据面检查全部通过，最终路由恢复。见[详细验收](../experiments/new_runs/rk3588/handover_20261021_02/HANDOVER_RESULTS.md)。这是受控小包路径切换通过，不能外推自动故障检测/回退、视频业务、多场景可靠性或DDQN策略收益。

首轮`handover_20261021_01`因peer电台USB/RNDIS断开中止，接收端最大进展间隔985.96 ms，不达标；保留失败和恢复证据。两端随后约20秒连续ping各200/200，恢复可用后第二轮才通过，不能删去失败只保留成功。

先前`pilot_20261021_05`为10 Hz、4次切换、440/440回包的基线，158.57 ms回包间隔不再作为本目标的精细验收依据。原[RESULTS.md](../experiments/new_runs/rk3588/pilot_20261021_05/RESULTS.md)和[RTT图](../experiments/new_runs/rk3588/pilot_20261021_05/pilot_rtt.png)保留原时点语义。

## 1. 部署目标与当前范围

本阶段交付：旧Dueling DDQN模型的独立板端CPU推理、双板5G/1.4 GHz数据路径、同一个UDP socket的受控切换试验、原始日志、路由回滚和Agent交接。

受控切换是网络执行层基线。旧模型为54维/9动作，未直接用于实机两接口控制；不能将本阶段结果称作“DDQN自动接入收益验证”。后续应依据真实双链路测量重新定义状态、动作和奖励，训练独立版本。

## 2. 已确认拓扑

| 角色 | 管理接口 | 自组网接口 | 业务VIP | 5G设备 |
|---|---|---|---|---|
| client | eth0，192.168.50.206 | eth1，192.168.1.206 | wg0，10.0.0.4 | wwan0，Quectel RM520N-CN |
| peer | eth0，192.168.50.204 | eth1，192.168.1.204 | wg0，10.0.0.2 | wwan0，移动网络接口 |

两板原有WireGuard均连接既有服务器 `47.102.118.202:51820`。实际路由查询确认两端到服务器走各自wwan0，10.0.0.4与10.0.0.2双向互通。该服务器属于既有配置，本次未登录或修改服务器。

用户确认eth1接1.4 GHz宸芯6771电台；射频频点尚未从电台API读取。2026-10-21 17:39已补充AT查询，两端均驻留NR5G-SA/TDD、n41、ARFCN505230；client/peer RSRP为−81/−82 dBm，SINR为16/17 dB。原pilot进行时尚未查询RF，不能回溯断言其所有时段的驻留状态。详细地址、证据与解释见[网络拓扑](network_topology.md)和[DQN输入可获取性](dqn_input_availability.md)。

```mermaid
flowchart LR
    C[client 10.0.0.4] -->|5G路径: wg0| CW[wwan0]
    CW --> V[既有WireGuard服务器]
    V --> PW[peer wwan0]
    PW --> P[peer 10.0.0.2]
    C -->|电台路径: eth1| R[1.4 GHz自组网]
    R --> P
```

原先提供的192.168.1.205已被用户修正为192.168.1.204。旧地址失败不能用来推断当前电台链路故障。

## 3. 为什么采用CPU最小部署

板上已有Python3.10.12与NumPy1.21.5，但没有pip、PyTorch、ONNX Runtime或Python RKNN Lite2。旧网络很小，因此先以NumPy复现在线Q网络前向计算，避免安装训练依赖及初始化约445 MB训练回放。

部署代码位于 `deployment/rk3588/`：

| 文件 | 用途 |
|---|---|
| `board.json` | 两链路、对端、VIP、实验路由标记，不含凭据 |
| `export_checkpoint.py` | 白名单限制的tensor-only checkpoint读取与NPZ导出，原文件不变 |
| `inference.py` | NumPy在线Dueling Q网络、单状态推理和有限次基准测试 |
| `network_lab.py` | 绑定接口的ICMP测量、路径快照和独立目标路由工具 |
| `overlay_route.py` | 两端VIP临时/32路由、角色检查、租约、回滚看护 |
| `udp_probe.py` | 有限时长UDP回显端与固定socket客户端，JSONL原始日志 |
| `capture_headers.py` | 标准库AF_PACKET采集IPv4/UDP头部，无需tcpdump/libpcap，不记录业务载荷 |
| `run_experiment.py` | 控制主机通过两路管理SSH部署、切换、取证、回滚和下载 |
| `analyze_run.py` | 从原始日志生成汇总、结果说明和RTT图 |
| `analyze_handover.py` | 200 ms严格验收，接收/回包序号进展、逐阶段接口证据、完整性门槛 |
| `observe_radio.py` | 不改路由的双端各200次直接电台ping及同期内核日志 |
| `run_with_local_credentials.ps1` | 本机DPAPI凭据包装器，临时子进程环境传入口令 |
| `tests/test_runtime.py` | 数值参考、导出一致性、输入校验、反序列化限制和路由/热拔插回归检查 |
| `inspect_observability.py` | 只读保存接口/路由、工具、USB串口归属与接口计数，不能将计数当容量 |
| `query_modem.py` | 校验RM520N接口02与空闲端口，固定只读AT查询，保留原始回包并恢复串口设置 |

本次兼容性模型取文件名时间最新的 `DuelDDQN_N_step1200_round14_1751603066_05510.pth`，不是按成绩选出的最佳模型。NPZ只含在线网络，输入54、输出9、隐藏层宽256。

导出器拒绝除OrderedDict、FloatStorage和tensor rebuild外的pickle全局对象。NumPy实现已与独立标量前向参考和批量计算核对；本环境没有PyTorch，尚未执行PyTorch输出逐元素对齐。合成输入推理测试不代表真实观测策略验证。

## 4. 双向切换方法

5G阶段不新增VIP主机路由，业务沿原有wg0路径，经两端移动网络和WireGuard服务器传输。

电台阶段仅新增：

```text
client: 10.0.0.2/32 via 192.168.1.204 dev eth1 src 10.0.0.4 proto 186 metric 35880
peer:   10.0.0.4/32 via 192.168.1.206 dev eth1 src 10.0.0.2 proto 186 metric 35880
```

两端同时调整，使UDP业务源/目的IP不变，回复也经电台返回。切回5G只删除这两条带标记的主机路由。wg0接口、密钥、VPN服务端、默认路由、eth0地址和NetworkManager均不改动。

这个内核的 `ip rule show` 返回Operation not supported，本方案不依赖fwmark/策略路由。Linux可能把协议186显示成`bgp`，所以路由归属通过`ip route show ... proto 186 metric 35880`数值过滤，不能直接比较JSON协议字符串。

路由作用域仅限已授权的两个业务VIP，所有实验前拒绝覆盖既存精确/32路由。每端建立150秒租约，独立会话看护进程在到期后恢复路径；协调器的finally也清理并核对默认/管理路由。回退与清理不依赖eth1仍存在。

`watchdog_20261021_01` 已用30秒短租约实测双端独立到期恢复，不由协调器主动reset；双方结果均为`watchdog_expired=true`、临时路由消失、主/管理路由恢复。

## 5. 复现命令

控制主机需要Python、NumPy、Paramiko；分析图需要Matplotlib。板端只需现有Python3、NumPy、iproute2、ping、sudo。头部采集采用标准库AF_PACKET，不依赖客户端未安装的tcpdump。本次未安装或更新系统包。

从项目根目录进行本地校验：

```powershell
python -B -m unittest discover -s deployment/rk3588/tests -v
python deployment/rk3588/export_checkpoint.py model/DuelDDQN_N_step1200_round14_1751603066_05510.pth deployment/rk3588/models/legacy_online.npz
```

双机原10 Hz基线试验（使用新的run-id，按提示输入用户提供的SSH口令；200 ms测试需额外加`--handover-200ms`，见新规范）：

```powershell
python deployment/rk3588/run_experiment.py --run-id pilot_YYYYMMDD_unique
python deployment/rk3588/analyze_run.py experiments/new_runs/rk3588/pilot_YYYYMMDD_unique
```

两板程序目录均为 `/home/firefly/5g-ddqn-lab`，原始输出为 `runs/<run_id>/`。协调器将结果下载到本地 `experiments/new_runs/rk3588/<run_id>/`。不要把共享口令写入命令行参数、配置、环境锁文件或交接文档。

原机独立推理：

```bash
cd /home/firefly/5g-ddqn-lab
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python3 inference.py --model models/legacy_online.npz --benchmark 1000 --output runs/manual_inference.json
```

## 6. 测量与判定

标准短时序列为5G→电台→5G→电台→5G，客户端UDP socket及源/目的VIP不变，44秒、10包/秒。两端同步采集只含IP/UDP头部的AF_PACKET日志，确认：

- 电台阶段eth1上确有10.0.0.4与10.0.0.2之间的实验UDP流量。
- 5G阶段wg0上有同一业务VIP流量，wwan0上有到VPN服务器的封装UDP流量。
- 两条路径均收到业务回包，而非仅路由命令返回成功。
- 试验后双方临时路由消失，默认/管理路由恢复。

统计包括发送/收到数、2秒截止内丢包率、往返RTT、成功回包最大间隔、切换事件和控制命令耗时。回包间隔包含正常100 ms发包周期，不等于精确业务中断时间；双端控制不是原子操作，在途包和切换过渡都计入原始记录。

新增`--handover-200ms`模式改为100 Hz配置、20次切换，peer保存`receiver.jsonl`，事件同时保存本板单调时钟请求/完成时间；用独立`analyze_handover.py`严格判定。`summary.json`的`network_pilot_success`只是网络实验完成检查，不等价于200 ms达标；后者以`handover_acceptance.json`为准。双端同一时钟域内分别计算，不把两板单调时钟相减。

同一run的`deployment_manifest.json`记录代码和模型哈希；`orchestration.json`记录各端命令、时间、退出状态；`udp.jsonl`保存逐包数据；双方`packets.log`为数据面证据；`overlay_lease.json`和`after_reset.json`保存回退记录。失败run也保留，不能只挑成功图表。

## 7. 当前发现与后续DDQN工作

实机调试曾观察到peer电台USB/RNDIS约12秒断开重连。应检查电台供电、USB线缆和设备日志；不根据一次现象擅自改autosuspend、驱动或全局网络配置。

`/boot`剩余空间很小，但用户目录有足够空间。本阶段不涉及内核/NPU驱动升级。

下一阶段的DDQN实网闭环需要：明确两动作映射；采集真实双链路可用性、RTT、丢包及可测速率/RSS；状态包含当前链路与缺失标记；奖励定义切换成本和业务不达标口径；以多个独立实测场景训练和留出测试，保留配置/seed/源码/模型。不能把8个未测基站填成假数据来套用旧54维模型。

输入审计及建议15维双链路规范见[DQN输入说明](dqn_input_availability.md)。5G RSRP已能读取，电台RSS仍待宸芯6771网管/SDK。两板已有iperf3但未测容量，GNSS均未开启；需要先完成不被业务VIP /32切换覆盖的持续双路探测，不能把分阶段pilot当成同步双候选状态。

NPU是可选优化：板上驱动0.9.8、Runtime2.3.0，后续可导出ONNX再用匹配RKNN工具转换，核对Q值误差和argmax一致性。当前CPU结果足够小型网络试验，不把库存在称作NPU模型测试完成。

参考：[Linux ip-route](https://man7.org/linux/man-pages/man8/ip-route.8.html)、[ping接口绑定](https://man7.org/linux/man-pages/man8/ping.8.html)、[WireGuard路由集成](https://www.wireguard.com/netns/)、[RKNN官方工具链](https://github.com/airockchip/rknn-toolkit2)。
