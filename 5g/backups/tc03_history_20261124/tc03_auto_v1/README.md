# TC03 AUTO v1：先测A，再自动限制B/C路径

2026-11-04：用户已确认“是，按A自动计算路径限额”。本版本独立于P1，按A→B→C固定顺序执行，A完成后才创建测试限速。已部署并进行真实能力检查；当前受内核整形能力缺失阻断，尚未启动正式ABC。

## 2026-11-04板端部署结果

三端部署/SHA验证及206、云端原生MPTCP回环已通过。206实测内核6.1.118未启用CONFIG_NET_SCH_HTB、CONFIG_NET_CLS_FLOWER、CONFIG_NET_SCH_FQ_CODEL，匹配模块亦不存在；真实tc应用返回“Specified qdisc kind is unknown”。该次应用未成功，前后默认队列/地址/路由/防火墙/CC核验一致，未启动正式ABC。

已兼容板端iproute2-5.15在空class/filter时返回空文本的行为；空qdisc仍拒绝当作安全默认。新增只读内核能力门控，在已确认缺失所需功能/模块时于A之前暂停并记录kernel_tc_capability.json，避免测完A后才发现限速不可用。模块已加载/已安装可供尝试时允许后续实际读回核验；配置不可读不直接假称缺失。

当前需补齐匹配正在运行内核的HTB/flower/fq_codel能力后，才可运行这套自动限速实验。本轮未编译/加载未知模块、更新内核或重启，不以应用总限速或丢包规则代替MPTCP分路径整形。部署证据见[本轮记录](../../../experiments/new_runs/rk3588/auto_deploy_check_20261104_162657/RESULTS.md)。

## 自动执行顺序

1. 只读检查206的wwan0/eth1队列。仅接受无现有class/filter、只有handle 0:的已知内核默认根队列（noqueue/pfifo_fast/fq_codel）。自定义队列、mq或无法确认能力时暂停，不清空/替换未知配置。
2. A使用原5G路径，不安装本轮限速；10秒预热+60秒云端唯一有效载荷计量，保存完整原结果及原始证据。A失败、未测、0吞吐、身份/窗口或路径证据不符时停止，不执行B/C。
3. 从同组A结果生成并保存auto_plan.json，冻结B/C路径预算，随后启动300秒独立租约看护，再应用测试流限定HTB及有界叶队列。
4. B仅使用电台路径。C同时使用两路，并沿用B的同一电台额度，另使用从A冻结的5G额度。两个模式共用同一个限速租约，B测完不重算或放宽额度；C没有单独总吞吐上限。
5. 记录B/C前后的实际qdisc/class/filter、rate/ceil回读及class字节进展；C结束先恢复内核原默认队列，再回收报告。限速应用、回读、分类进展、租约或恢复无法验证时暂停，不退回不限速继续B/C。

## 从A推导的默认公式

令a为云端实际测得的A有效吞吐（Mbps）：

| 项目 | 默认计算 |
|---|---|
| B电台有效吞吐目标 | 0.54 × a |
| C的5G有效吞吐参考目标 | a |
| 206 wwan0测试类rate=ceil | 1.05 × a Mbps |
| 206 eth1测试类rate=ceil | 1.05 × 0.54 × a Mbps |
| C总吞吐限额 | 无单独总限额 |

1.05是可配置的协议开销余量设计估计，**没有伪称来自实测校准**。tc计量与云端有效载荷不是同一层，B实际吞吐不保证恰好0.54a；需要实测校准。整数bit/s向上量化到整字节/s，实际参数和回读保留。

例：若a=20Mbps，B目标10.8Mbps，tc的5G/电台额度分别21/11.34Mbps。规划C至少27Mbps，这是设计计算，非实测或承诺。最终门限继续以**实际同组A/B/C**按C≥1.35A、C≥2.50B检查，不使用目标替代实收数据。

默认B目标条件为实测落在0.54a的±10%内；偏离会记录条件未满足，仍保存C诊断数据，不自动修改B分母或预算来制造通过。报告另列controlled_conditions_verified；完整原始/转发/双路/恢复证据及两门限仍全部需要。

配置auto_shaping可调整radio_ratio（0.50—0.5625）、wire_factor_5g/radio（1—1.25）、radio_target_tolerance与lease_s（240—360秒）。max_mbps保持null。ABC测量参考范围仍A/B各0—1000、C 0—2000Mbps，超参考值照实保存并自动扩图；软件测量范围与tc支持范围分开，超出本版本tc参数范围时保存A并暂停，不截断观测。

## 流量作用域与恢复

只在206 wwan0/eth1上匹配IPv4/TCP目的49.235.168.27/32、35943端口的测试流。每条路径所有子流共用一个HTB类，rate=ceil；未分类流不进入测试限速类。HTB default 0，软件flower分类、fq_codel叶队列limit 256，不限制反向ACK。管理eth0、原路由/WG/拨号及内核算法源码保持。原CC准入、Guard、路由/NAT租约与半关闭收尾继承P1/v1.3。

限速使用唯一handle、独立看护、owner PID/start ticks/boot及有限期限、操作锁和finally清理。只删除本轮HTB根及其已确认的对象；外来根/子类/filter不自动删除。清理后比较原默认队列拓扑；恢复不符记录错误。全局tc结构不同、HTB/flower/fq_codel缺失或回读格式未知时暂停，先分析库存，不绕过。

iproute2 6.1的HTB JSON不包含rate/ceil，程序保存JSON及文本，按文本显示精度验证速率（显示可能四舍五入）；原始命令精确bit/s同时保存。[iproute2 6.1 HTB源码](https://github.com/iproute2/iproute2/blob/v6.1.0/tc/q_htb.c)说明rate/ceil配置和回读格式。本地模拟内核检查不能代替实际内核验证。

## Windows入口

当前先等201开机通知并核对真实地址/主机身份。之后只读库存：

```powershell
$env:RK3588_SSH_ENTRY='201'
$inspect='auto_inventory_'+(Get-Date -Format 'yyyyMMdd_HHmmss')
powershell -NoProfile -File deployment/rk3588/tc03_auto_v1/run_local.ps1 -Action inspect -RunId $inspect
```

完成板端能力/原生及程序回环核验后，第一轮只选参考IO配置；一键流程在A结束后自动限制B/C，无需人工填写速率：

```powershell
$run='tc03_auto_'+(Get-Date -Format 'yyyyMMdd_HHmmss')
powershell -NoProfile -File deployment/rk3588/tc03_auto_v1/run_trial.ps1 -RunId $run -ConfigPath deployment/rk3588/tc03_auto_v1/profiles/00_reference.json
```

其他IO配置仍逐个验证，不自动连续测试。每次新RunId及独立release；原P1、v1.3和历史实验不覆盖。AUTO配置拒绝单独send及非ABC顺序，防止绕过A基线流程。

常规停止/路由恢复/回收：

```powershell
powershell -NoProfile -File deployment/rk3588/tc03_auto_v1/run_local.ps1 -Action stop -RunId $run
powershell -NoProfile -File deployment/rk3588/tc03_auto_v1/run_local.ps1 -Action path-release -RunId $run
powershell -NoProfile -File deployment/rk3588/tc03_auto_v1/run_local.ps1 -Action collect -RunId $run
```

stop让发送端退出并清理；发送端异常退出也由独立看护恢复。必要时先停止发送端，再在**已核实的206终端**按原RunId手工释放本轮限速（下例RUN必须替换）：

```bash
sudo -n python3 /home/firefly/5g-ddqn-lab/tc03_auto_v1/releases/RUN/auto_tc.py release /home/firefly/5g-ddqn-lab/runs/RUN/sender206/auto_shaping
```

手工释放检查boot，先阻止owner继续添加对象再清理，仅使用本轮租约；旧boot租约拒绝应用。不要清空tc/路由/防火墙。

## 数据及验证边界

新增qdisc_before_A.json、auto_plan.json、after_B_decision.json、auto_result.json/auto_pause.json，以及auto_shaping内的lease、应用命令/失败、前后checkpoint、cleanup和watcher结果。原云端帧、201转发、接口/子流、源视频/代码SHA、10子窗及4张日常CSV格式保留。

这是“A自然基线、B/C按A冻结额度”的受控组，报告成功状态单独为CONTROLLED_A_BASELINE_GROUP_PASS；不能混称自然网络ABC性能提升，亦不自动等于完整大纲/现场验收。

本地104项检查通过（原77+新增27），含实际TCP回环及模拟tc的自动顺序、基线失败/零值、固定额度、读回/分类进展、部分应用回滚、独立看护到期、恢复归属保护、手工恢复boot校验及受控报告判定。最后补充失败命令审计后27项专项复查通过。没有Linux真实HTB/flower/队列/业务验证；上板仍需校准和真实恢复检查，无实测限速成功或聚合增益结论。
