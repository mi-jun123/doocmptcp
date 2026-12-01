# TC04待命入口 v1 与可选SSH跳板

2026-11-12 电台升级后，206 的 `eth1` 使用 `192.168.2.206`，201 使用 `192.168.2.201`。当前默认从电脑连接 `192.168.50.201`，经 `192.168.2.206` 跳转到 206。自然观测和软件中断均使用新电台地址。用新编号执行 `prepare` 生成本轮配置。

## 自然断联观测（2026-11-06）

每轮在 `prepare` 时选择 `-Mode natural` 或 `-Mode software`。默认 `software` 按原计划屏蔽测试业务，完成受控双向切换。`natural` 持续发送测试探测及业务流，按原业务 ACK 和心跳确认超时判定失联，备链合格后自主切换。一轮可记录多个自然事件。

在 Windows PowerShell 进入项目根目录并按阶段执行。

```powershell
Set-Location 'C:\Users\11547\Desktop\5g'
$env:RK3588_SSH_ENTRY = '201'
$swCtl = 'deployment/rk3588/tc04_air_v1/run_local.ps1'
$swId = 'tc04_natural_' + (Get-Date -Format 'yyyyMMdd_HHmmss')
powershell -NoProfile -File $swCtl -Action prepare -RunId $swId -Mode natural -ObserveSeconds 60 -InitialPath 5g
powershell -NoProfile -File $swCtl -Action arm -RunId $swId
powershell -NoProfile -File $swCtl -Action status -RunId $swId
```

可用 `-InitialPath radio` 从电台起跑。自然模式的 `-ObserveSeconds` 是 206 端点运行上限，取 8–1200 秒，包含预热。201 端点多留 5 秒，抓包再多留 5 秒。测时消息分别走电台和 WG 的 UDP35935，周期 20 ms，共享两路带宽。初始链路合格后进入观测。软件中断模式用 `-SoftwareSeconds` 设双端运行上限，取 23–1200 秒，默认 26 秒，抓包多留 5 秒。

双方为 `ARMED` 后执行 `start`。60 秒配置约 75 秒后查看 `status`，双方终态后执行 `collect`。如需终止，用同一编号执行 `cancel` 再查 `status`。

```powershell
powershell -NoProfile -File $swCtl -Action start -RunId $swId
# 约 75 秒后查询状态
powershell -NoProfile -File $swCtl -Action status -RunId $swId
# 双方终态后回收
powershell -NoProfile -File $swCtl -Action collect -RunId $swId
```

`collection_completed.json` 指向本轮回收目录。其 `analysis/natural_nodes.csv` 记录设备、本机单调时间戳、原始日志和行号。`analysis/natural_events.csv` 汇总方向、备链状态、切换和接收情况。`natural_events.json` 保存原始序号和计时证据。软件模式继续写入日常受控切换表，自然事件单独保存在本轮目录。

| 节点 | 记录口径 |
|---|---|
| 最后已确认探测 | 206 当前主路最后一个有匹配 ACK 的探测发送时间及其 ACK 接收时间 |
| 最早未确认探测 | 失联判定时，晚于最后已确认序号、最早尚无匹配 ACK 的探测发送时间。回收时补查 201 是否记录该序号 |
| 失联判定 | 206 实际采到原确认超时条件的时刻，默认 450 ms。备链暂不可用时也生成事件 |
| 切换决策 | 206 满足备链资格并改变业务发送路径的时刻 |
| 源路末包和目标首包 | 201 日志中的实际探测接收时刻，按会话、探测序号和路径关联 |

自然事件以探测和确认观测为依据，物理失联起点留空。健康观测期内没有失联时，摘要记 `NOT_OBSERVED`。源路自行恢复、观测结束时未切换、已切换但未收到目标首包均单列。

分别查看 206 判定到决策的时长、判定到 201 目标首包的区间，以及 201 源路末包到目标首包的间隔。首包区间由对应探测的发送前及 ACK 接收时刻夹定，并使用跨板测时消息，证据不足时留空。接收间隔在 201 同一时钟上计算。原受控 500 ms 判据对应软件断链生效到首包的口径。

本地 UDP 中继已复现两个方向，并验证备链不合格时的等待、探测 ACK 和 CSV 生成。板端实测待安排。

电脑网线接 201 时，默认管理入口为 PC → `192.168.50.201` → 206，跳转地址为电台 `192.168.2.206` 或 WG `10.0.0.4`。电脑接 206 时，可在当前 PowerShell 设 `$env:RK3588_SSH_ENTRY="206"`，经电台 `192.168.2.201` 或 WG `10.0.0.5` 跳转到 201。业务角色为 206 发送、201 接收。


2026-11-02：PC端collect已接入[多轮同标签CSV自动累计](../csv_records/README.md)，操作顺序不变。该入口已于10月30日完成实际双板待命/触发/回收，详见根agent.md及当日实验；下文“本轮尚未部署”保留为10月29日初版状态。CSV功能本轮只做本地实现及历史回放，不触发新的试验。

电脑接 206 时的跳板拓扑如下。受控故障由 206 的测试业务通道规则执行。

**最新状态（2026-10-30）：首次双板部署、ARMED待命、START及完整回收已实测，六项通信检查PASS，5G→电台/电台→5G时延上界415.294/457.728 ms。** 仅台架软件中断，未核实物理拔除206管理线、未飞行。见[首轮六项报告](../../../experiments/new_runs/rk3588/tc04_air_first_20261030_090721/FINAL_REPORT.md)。原V3与历史[只读入口验证](../../../experiments/new_runs/rk3588/tc04_air_access_20261029_01/RESULTS.md)保留。

## 地址与连接

```text
控制机 → SSH 192.168.50.206（206）
                   ├─ direct-tcpip → SSH 192.168.2.201（首选）
                   └─ direct-tcpip → SSH 10.0.0.5（备用）
```

两层SSH均验证既有板端主机指纹，凭据只由环境或本机既有DPAPI临时提供，不复制到201/206。此处是SSH TCP转发，管理SSH不启用额外IP转发/NAT，不改WG/业务路由。连接建立时按首选、备用尝试；现有SSH会话断开后不保证无缝迁移，下一次控制命令可重连另一入口。`status`可在201暂不可达时仍返回206状态。

## 与V3的区别

- `prepare`时把已验证V3的endpoint/wire/Health/capture/report冻结到本run的payload，增加独立board_agent，不修改V3控制代码。
- 代理`arm`后只待命，不启动业务、抓包或故障；等待地面明确`start`，避免原V3预热后立即故障、尚未到航点就跑完的问题。
- `start`后在本机运行V3有界流程，最大26 s端点、31 s抓包，试验不依赖SSH保持；软件屏蔽按V3本地时限自动解除。代理在任务结束收尾，等待加执行总时长另有独立timeout上限。
- 同一run只能arm一次；任务不自动重启，不在设备重启后重放故障。失败/取消后用新run，不复用旧编号。
- 收集使用本run预部署冻结的report版本，不使用以后可能改动的V3；每次回收独立目录，部分回收可保留并重试。

## 操作顺序

以下为已完成首轮台架验证的操作入口。在项目根目录执行，全新run-id例如`tc04_air_YYYYMMDD_unique`，各阶段使用同一个编号；不复用已完成的实验编号。

```powershell
# 1 起飞前：冻结代码/配置、经206上传双方并核对SHA；不执行任务
powershell -NoProfile -File deployment/rk3588/tc04_air_v1/run_local.ps1 -Action prepare -RunId tc04_air_YYYYMMDD_unique -WaitSeconds 600

# 2 起飞前：双方代理待命；600秒内未收到START则结束，不触发故障
powershell -NoProfile -File deployment/rk3588/tc04_air_v1/run_local.ps1 -Action arm -RunId tc04_air_YYYYMMDD_unique

# 3 查询双方代理状态，预期ARMED
powershell -NoProfile -File deployment/rk3588/tc04_air_v1/run_local.ps1 -Action status -RunId tc04_air_YYYYMMDD_unique

# 4 到达测试条件、操作者确认后：先201、再206发出一次START请求
powershell -NoProfile -File deployment/rk3588/tc04_air_v1/run_local.ps1 -Action start -RunId tc04_air_YYYYMMDD_unique

# 5 任务结束后：回收双端原始日志/抓包，按冻结版本分析并校验SHA
powershell -NoProfile -File deployment/rk3588/tc04_air_v1/run_local.ps1 -Action collect -RunId tc04_air_YYYYMMDD_unique
```

`-WaitSeconds`只在prepare写入计划，范围30—3600 s；arm使用冻结值。待命期间也在消耗该等待时间，需要按地面准备、起飞和到位时间安排。控制机给201和206的START请求不是跨板原子动作；若只一端收到、另一端失联，保存不完整状态，不能当成成对试验成功。相同run启动标志已存在时不会触发第二次执行。

需要取消或改管理入口：

```powershell
powershell -NoProfile -File deployment/rk3588/tc04_air_v1/run_local.ps1 -Action cancel -RunId tc04_air_YYYYMMDD_unique
powershell -NoProfile -File deployment/rk3588/tc04_air_v1/run_local.ps1 -Action status -RunId tc04_air_YYYYMMDD_unique -Preferred 5g
```

取消是请求，须通过状态确认是否已处理；只能向当时可达节点提交，另一节点仍有本地等待/执行上限。等待期取消不产生故障。运行期取消终止自己的工作进程，过程内软件屏蔽随进程结束消失，不涉及系统接口/路由；该次记录为中断，不能记作正常完成。不能用该机制推断物理接口中断后一定可远程恢复，本版只测试软件门控。

## 状态和证据

状态为PREPARED（文件就绪）→ARMED（待命）→RUNNING→COMPLETED/WORKER_FAILED等终态；WAIT_EXPIRED/CANCELLED_BEFORE_START不启动业务。启动、配置SHA、boot、子进程及收尾保存在各板本地`agent_events.jsonl`。START目录是run专属原子标志，重复命令不重复注入；配置或payload在等待期间变化时拒绝执行。精确事件时延仍使用V3真实采集点和因果区间，不把地面START请求时间当t₀。

`arm`前检查旧任务/端口，任一已有运行代理或endpoint/capture则拒绝叠加。代理由独立进程会话和timeout启动，等待终端与SSH不是它的生命周期保障。没有安装systemd服务、修改开机自启或启停拨号。代理故障或上电重启不会自动恢复旧任务，应重新核对并另建run。

记录放本地`experiments/new_runs/rk3588/<run_id>/`，远端`/home/firefly/5g-ddqn-lab/runs/<run_id>/`，代码在独立`tc04_air_v1/releases/<run_id>/`。原始数据完整留板端；不要在测量中传输大PCAP。回收时每次建立`control/action_.../downloaded/`，只拿到206或文件缺失则标PARTIAL，恢复201连接后可重试，前次部分数据保留。完整回收路径见`collection_completed.json`；已完整收集时不覆盖原数据。

航点/坐标/计划与实际高度保持null。首次地面部署、待命/触发、双向软件中断切换及回收已于2026-10-30验证；未核实206有线管理网物理断开，不作为飞行成功。待命超时/启动前取消没有endpoint/PCAP是预期状态，保留代理记录，不补造通信日志。

## 本地验证

```powershell
python -B -m unittest discover -s deployment/rk3588/tc04_air_v1 -p test_air.py -v
```

测试只用临时合成标志和无网络的短时子进程，不触发实际业务中断。入口只读复核可另用新编号运行`-Action verify`；它分别强制两条路径，经206验证201身份/地址及相同boot，不部署或执行代理。
