# TC03 V1 聚合吞吐量测试代码

2026-11-03最新接线：用户明确电脑网线接201，当前默认管理入口为PC→192.168.50.201→206（电台192.168.1.206/WG10.0.0.4）。业务角色保持206发送、201接收或转发。若以后明确改接206，可在PC当前PowerShell设`$env:RK3588_SSH_ENTRY="206"`；接201设为`"201"`或用当前默认值。凭据只在PC，脚本仍验证既有主机指纹；入口选择只影响SSH控制，不改设备网卡或业务路由。下方较早PC→206→201描述保留为历史接线。


2026-11-03补充：Guard在原检查前提下新增每模式`endpoint_guard_check.json`，保留ss退出码/原文/状态；遇已有连接附加仅该目标的进程详情。保护条件未变，25项本地检查通过。本轮实际捕获到上一B模式子流仍ESTAB，端点检查因而拒绝C；原始证据见aggregation_guard_check_20261103_121523。用户已要求暂停，未实施计数作用域或模式等待修正。


2026-11-03用户变更：PC仅直连206（192.168.50.206），经206的direct-tcpip访问201电台192.168.1.201/WG10.0.0.5。管理凭据仅在PC临时环境；206发送、201转发、云端接收角色不变。

2026-11-02：PC控制器collect已接入[多轮同标签CSV总表](../csv_records/README.md)。原一键/分步命令不变，回收后自动累计到`experiments/csv_records/`；有独立离线scan/ingest入口，可在不连接设备时补录旧数据。新模块只在PC回收结束后运行，不改板端测试逻辑。

对应[实验方案20](../../../切换实验/20_TC03聚合吞吐量测试实验方案与操作方法_20261029.md)。板端和云端只需Python标准库；控制机沿用现有Paramiko、板端DPAPI凭据和OpenSSH密钥。程序不改原切换代码、默认路由、WG、拨号、全局MPTCP endpoints或全局拥塞控制。

## 最新入口：35943开放后的三节点实测

后续实测及每一步在哪个终端输入见[说明22](../../../切换实验/22_TC03三节点实测与逐步操作_20261029.md)。最新三节点冻结代码位于`releases/tc03_formal_bench_20261029_01/`，原版本08及失败结果保留。21项本地回归通过；35943已实际传输，三模式短测均完成并核验路径，完整10+60s台架测试结果以说明22和原始报告为准。

新增可选`path-prepare`/`path-release`：专用于49.235.168.27:35943，206精确/32双出口路由、201该源地址/目的/端口的MASQUERADE，先拒绝既有精确路由或已有云端连接，独立proto/metric/规则标记、540s看护和显式释放。B测试socket绑定eth1，C保持可形成双路。不会自动改默认路由、WG或全局MPTCP配置。日志回收包含两板租约前后与清理记录；云端先压缩归档，核对SHA256后安全解压。

在**Windows PC PowerShell**、本项目根目录，推荐有finally收尾的一键入口：

```powershell
$rid = 'tc03_' + (Get-Date -Format 'yyyyMMdd_HHmmss')
powershell -NoProfile -File deployment/rk3588/tc03_v1/run_trial.ps1 -RunId $rid -ConfigPath deployment/rk3588/tc03_v1/config.example.json
```

PC管理依赖本仓库已有`tc04_air_v1/access.py`及其依赖；复制整个项目运行PC入口。板端运行时仍仅需本目录标准库程序。下节版本08状态是此前一轮的历史记录。

## 上一轮交付状态（版本08，历史）

2026-10-29已部署并核对冻结代码至206、201和云端，最新完整代码发布为`tc03_release_20261029_08`。本地19项检查通过，206/Linux6.1和云端/Linux5.15的原生MPTCP回环通过，206独立看护的异常退出清理通过。回环验证不代表5G/电台聚合实测。

一次实际206→云端单5G开发联调在连接TCP35943时超时，未建立业务会话，结果记失败/N/A而非零吞吐。云端当时已监听但未见入包；206经自身5G连接同一云端443、8080、8081、5201成功。以上四端口都有现有服务，不占用或停止它们。主机UFW未启用、iptables默认ACCEPT，未找到35943主机拒绝规则；云平台安全组尚未查询，外层放行仍待核查。

另一前置缺口是206电台公网路由仍经192.168.1.1，方案要求经192.168.1.201。程序预检阻止B/C模式，提示`RADIO_GATEWAY_MISMATCH`，不会自行改路由。两板内核的策略路由查询返回不支持；不提供假定有效的ip rule/fwmark自动修复。

201已开启IPv4转发，实际公网出口为wwan0；现有MASQUERADE只覆盖WiFi网段，未观察到覆盖192.168.1.206电台源地址的SNAT/MASQUERADE候选规则。仍须验证电台流的地址转换或上游有效回程，不能用WiFi规则证明电台公网回传已具备。观察器会报告此缺口，不自动修改NAT。

## 节点与程序

| 节点 | 入口 | 作用 |
|---|---|---|
| 206 | `tc03.py pair`或`send` | 三模式发送、分接口采集、子流证据、云端结果回收 |
| 201 | `tc03.py gateway` | 只读监测电台入口/实际公网出口，按会话关联转发包 |
| 云端 | `tc03.py receive` | MPTCP重组后校验载荷、接收时刻划窗、子窗及完整结果 |
| 控制机 | `run_local.ps1`和`manage.py` | 先连接206，再经206部署/管理201，云端使用ubuntu和SSH443，回收与报告 |

当前发布位置：

- 206和201：`/home/firefly/5g-ddqn-lab/tc03_v1/releases/tc03_release_20261029_08/`。
- 云端：`/home/ubuntu/5g-ddqn-lab/tc03_v1/releases/tc03_release_20261029_08/`。
- 云端账号：`ubuntu@49.235.168.27`，SSH端口443；业务端口配置独立，默认35943。
- 三模式：A为206自身5G直达云端，B为206电台→201→云端，C为同一MPTCP连接双路共同承载。

## 配置

复制`config.example.json`到新文件后设置本轮信息。`run_id`、`pair_id`、结果目录必须唯一。航点和实际AGL高度在台架阶段保留null；正式现场据实填写。

| 参数 | 默认或要求 |
|---|---|
| `profile` | `formal`要求10s预热、60s正式窗口、N=5或10；`short`只做开发预检 |
| `n` | 默认10，可配置；同组三模式一致，子窗长度由window_s/N计算 |
| `interfaces` | 5G为wwan0，电台为eth1；每模式两者都记录 |
| `gateway_ipv4` | 192.168.1.201；须与实际电台业务路由相符 |
| `server_port` | 独立且空闲、外层已放行的业务TCP端口；默认35943 |
| `gateway_observer_port` | 201上的UDP35944，用于日志标记，不是业务带宽测速流 |
| `congestion_control` | 默认rmptcp，按本测试socket设置并核对，不改全局sysctl |
| `source` | 默认循环读取已存在的MP4；也可显式改为`{"kind":"synthetic"}`，结果注明合成编号载荷 |
| `payload_bytes` | 默认16384有效字节，所有模式一致 |
| `max_mbps` | 默认null表示持续饱和发送；开发短测可限速，报告提示不能据此推断容量 |
| `sample_s` | 默认0.5s，记录实际采样间隔，不假定精准定时 |

N不写死。扩展研究可在short配置使用其他正整数N；正式大纲只接受5或10。不会使用原EDR的500ms过期丢弃策略，也不按发送计划时刻回填接收窗口。

## 控制机推荐操作

从本项目根目录执行。下面命令展示入口，不表示默认网络前置条件已经满足。不要重复使用已有run_id，`deploy`只部署和校验，不启动业务。

```powershell
powershell -NoProfile -File deployment/rk3588/tc03_v1/run_local.ps1 -Action inspect -RunId tc03_inventory_NEW
powershell -NoProfile -File deployment/rk3588/tc03_v1/run_local.ps1 -Action deploy -RunId tc03_NEW -ConfigPath path/to/config.json
powershell -NoProfile -File deployment/rk3588/tc03_v1/run_local.ps1 -Action path-prepare -RunId tc03_NEW
powershell -NoProfile -File deployment/rk3588/tc03_v1/run_local.ps1 -Action preflight -RunId tc03_NEW
powershell -NoProfile -File deployment/rk3588/tc03_v1/run_local.ps1 -Action start -RunId tc03_NEW
powershell -NoProfile -File deployment/rk3588/tc03_v1/run_local.ps1 -Action status -RunId tc03_NEW
powershell -NoProfile -File deployment/rk3588/tc03_v1/run_local.ps1 -Action stop -RunId tc03_NEW
powershell -NoProfile -File deployment/rk3588/tc03_v1/run_local.ps1 -Action path-release -RunId tc03_NEW
powershell -NoProfile -File deployment/rk3588/tc03_v1/run_local.ps1 -Action collect -RunId tc03_NEW
```

`start`先核对冻结哈希、206路由/接口/媒体文件和端口占用，再依次启动201观察器、云端接收器和206本地任务。前置不满足则不启动三节点任务。共享应用密钥在内存生成，通过加密SSH标准输入传递，不写JSON、日志、命令参数或发布包。也可由环境变量TC03_PSK提供至少16字符的共享密钥。

任务与SSH终端解耦。单模式有界运行，配对过程有总时长约束，云端/201观察器默认最多600s。`stop`仅向本次保存的PID及相同启动标识的进程发SIGTERM，不停止现有服务。`collect`不杀进程，每次写独立回收目录；仍运行或缺节点时明确标记partial，恢复后可再次回收。正式分析前应等待本轮任务停止、日志刷盘。

当前可对已部署的`tc03_release_20261029_08`执行`preflight`或`status`。由于现有B/C路由缺口和35943可达问题，本轮未启动正式三模式测试。

## 在206直接运行

先在云端和201启动同版本接收器/观察器，并安全提供同一TC03_PSK环境变量。直接运行需要sudo，以应用专属过滤和读取必要诊断；Python3.10不需要NumPy或mptcpize。

```bash
cd /home/firefly/5g-ddqn-lab/tc03_v1/releases/tc03_release_20261029_08
python3 tc03.py preflight --config config.json --output /home/firefly/5g-ddqn-lab/runs/tc03_check_NEW
sudo --preserve-env=TC03_PSK python3 tc03.py pair --config config.json --output /home/firefly/5g-ddqn-lab/runs/tc03_NEW/sender206
```

直接前台运行时，操作者应使用tmux等保留会话；机载优先使用控制机入口启动的脱离SSH有界任务。单模式入口为`send --mode A|B|C`，每次输出目录同样必须全新。云端和201入口如下，端口须与配置一致：

```bash
sudo --preserve-env=TC03_PSK python3 tc03.py receive --port 35943 --seconds 600 --output /home/ubuntu/5g-ddqn-lab/runs/tc03_NEW/receiver_cloud
sudo --preserve-env=TC03_PSK python3 tc03.py gateway --run-id tc03_NEW --server 49.235.168.27 --port 35944 --data-port 35943 --seconds 600 --output /home/firefly/5g-ddqn-lab/runs/tc03_NEW/gateway201
```

不在此README提供实际密钥值。原8080/8081接收器和5201 iperf服务保持原样。

## 日志与计量语义

206每个模式目录保存`config.json`、`before/after.json`、`preflight.json`、`source.json`、`events.jsonl`、`interfaces.jsonl`、`socket_samples.jsonl`、`sender_result.json`和`missing.json`。正常传输还保存`receiver_result.json`、过滤计划、规则计数与清理结果、独立看护记录。连接失败也保留接口采样及全次尝试发送量，正式窗口数据留空。

| 输出 | 含义 |
|---|---|
| `whole_case_interfaces` | 整次模式尝试的本机计数差值，包含建连、背景流量、预热和收尾 |
| `marker_observed_interfaces` | 收到云端开始/结束标记时的实际本机计数差值及实际间隔 |
| `causal_window_tx_bounds` | 用源帧生成、云端交付和返回标记的因果顺序给出云端窗口发送量范围，保留采样误差 |
| `subwindow_interfaces` | 对应云端子窗标记的本机观测发送量与实际速率，不伪称双端零偏差 |
| 云端`window.unique_bytes` | 固定接收窗口内重组后校验有效、按会话序号去重的载荷字节，用于吞吐和增益 |

云端保存每帧序号、字节偏移、CRC、实际交付时刻和阶段，以及窗口、子窗、原始MPTCP诊断/头部PCAP和资源记录。206/Linux6.1使用同一socket的MPTCP_INFO、MPTCP_TCPINFO、MPTCP_SUBFLOW_ADDRS关联子流；云端5.15缺少部分getsockopt时，用MP_CAPABLE/MP_JOIN及同token数据流的头部证据核对，并记录抓包丢弃。

201保存真实公网出口、转发/必要NAT的只读快照、接口/资源采样、带run/session的标记和限定测试流头部抓包。按TCP序号、ACK、长度和选项关联电台入口及公网出口，允许源地址/端口被NAT；无法匹配、GRO/GSO影响、抓包丢弃或缓存溢出均保留，不伪造转发证据。

接口总发送字节含帧头、协议头、重传、SSH及观察标记等，不能代替云端唯一有效字节；两接口不直接相加作为聚合吞吐。未执行或不完整的正式窗口字段为null，局部已观察字节另列；真实完整窗口断流仍计入60s分母。

## 报告与判定

`pair`自动生成本地分析；控制机`collect`进一步关联三节点原始日志。也可离线运行：

```bash
python3 tc03.py report --input /path/sender206 --gateway /path/gateway201 --cloud /path/receiver_cloud --output /path/analysis_NEW
```

生成`modes.csv`、`subwindows.csv`、`sender_interfaces.csv`、`sender_subwindows.csv`、`issues.csv`、`summary.json`、`report.html`及原始文件哈希清单。平均速率按云端60s唯一字节计算；两项增益按平均速率比核验35%/150%，零基线N/A。离线报告从云端原始帧日志重放接收时间、序号、偏移及各子窗字节，与汇总核对；CRC由接收时完整载荷校验，头部PCAP不用于复算载荷CRC。缺配对、路径、201转发、云端原始日志或重放核验时不判完整通过。

`LOCAL_TEST_ONLY`与`SHORT_PRECHECK_ONLY`仅为开发验证；`NOT_VERIFIED`、`NUMERIC_FAIL`明确缺项/未达标；单组通信结果不替代全部指定航点及30/60/90m飞行验收。RF接口尚未接入时明确写null和原因，不补造RSRP、频点或电台质量。缺失提醒同时打印到终端并写`missing.json`/`issues.csv`。

## 验证和恢复

```powershell
python -B -m unittest discover -s deployment/rk3588/tc03_v1 -p test_tc03.py -v
powershell -NoProfile -File deployment/rk3588/tc03_v1/run_local.ps1 -Action native-smoke -RunId tc03_release_20261029_08
powershell -NoProfile -File deployment/rk3588/tc03_v1/run_local.ps1 -Action watchdog-check -RunId tc03_release_20261029_08
```

后两项是原生回环和仅限127.0.0.1测试端点的清理验证，不是公网或电台性能测试。正常退出在finally中删除自己创建的精确目的IPv4/测试端口OUTPUT跳转和专用TC03链；异常退出由独立看护按PID/启动标识及有限租约清理。写日志失败也先清理网络，磁盘满不阻断清理。禁止清空系统iptables、路由或conntrack。

如清理未完成，查看本次`guard_plan.json`、`guard_lease.json`、`guard_cleanup.json`及看护记录，仅核对本次TC03链和精确跳转；不要执行全局flush。现有测试结束后，未留下运行的TC03业务或观察进程，既有服务和网络配置保持。
