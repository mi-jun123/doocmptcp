# 时间节点实验工具 event_trace_v1：零改动兼容版

部署日期：2026-10-24。最初按用户“仅部署、不测试”要求准备，部署脚本本身仍只做SFTP传输/哈希核对。用户后续已明确授权短测及主链路换路测试，最新实测与自动化入口如下；下方原部署阶段说明保留其历史语义。

2026-10-27设备侧操作说明：[发送端206与接收端204部署方案12](../../../切换实验/12_发送端与接收端设备部署方案_20261027.md)。含双端地址、角色配置、版本目录、仅发布/测试启动、原始日志及清理；201尚未接入本套固定端点映射。

## 主链路换路一键测试（已运行）

```powershell
powershell -NoProfile -File deployment/rk3588/event_trace_v1/run_handover_local.ps1
```

自动新编号，5G主/电台备用，20 ms周期、180 ms确认阈值、500 ms备用资格，250 kbit/s单向业务12秒；至少3秒预热并双路就绪，业务开始后0.2秒中断本进程5G通道5秒，2秒收尾。默认故障偏移提前是因为既有2秒偏移在故障前已自然换路；单次短测不代表长期稳定性。

run_handover.py部署独立有界启动器/原样核心、执行预检和双端启动、故障前角色改变则取消、精确清理/独立回收、生成RESULTS.md及CSV/JSON节点表。按相同会话和业务序号验证206发送→204交付→206业务ACK；只减同板时钟。异常返回非零，首段接管有效与整轮异常分开记录；原收尾记录保留，异常时另做只读状态复查。不会自动重跑直到通过。

`-RunId <新编号>`、`-FaultAtSeconds 0.2`可显式指定。`-RunId <已有编号> -VerifyOnly`仅复查状态，不发业务或注入故障。完整过程、证据路径、参数与退出码见[说明11](../../../切换实验/11_主链路换路实测与自动化_20261024.md)。

最新有效首段`trace_main_20261024_02`：故障到切换109.559 ms，电台首包发送124.558 ms，业务ACK149.120 ms；后半段204电台接口消失，不能记为整轮无异常通过。后续只读复查已确认路由/管理地址恢复且无端点残留。原V2切换核心未改。

## 文件与兼容范围

- `original_v2/endpoint.py`与`protocol.py`：原V2的字节一致副本；`reference.json`记录原部署版本和SHA-256。原目录不修改。
- `prepare.py`：只生成JSON方案，包含AUX_BREAK/MAIN_BREAK、5G/电台分别为主、10/20 ms周期的8个场景，每场景双板配置。
- `board_run.py`：以后由用户明确调用`start`时才运行原V2副本；保存独立配置、时钟身份和前后只读网络快照，有限timeout，前台运行。不自动执行整套实验。
- `extract_events.py`：以后从已收集的原日志提取事件表，不进行200 ms、吞吐或丢包率判定，不修改原始记录。
- `deploy_only.py`及`deploy_local.ps1`：仅部署；不导入或调用实验启动器。

方案来源：本地`切换实验/08_链路中断时间节点记录方案_v1.md`第10节。本版本不要求变更原切换决策/执行逻辑。

## 已准备的配置

`plans/index.json`列出8个case。示例：

- `aux_break_main_5g_p10_r1`：5G主、电台备用；10 ms心跳；中断备用。
- `aux_break_main_5g_p20_r1`：同上，20 ms心跳。
- `main_break_main_5g_p10_r1`：5G主、电台备用；中断主路。

电台为主的场景名称使用`main_radio`。配置H=180 ms、备用资格500 ms，预热3 s并最多额外等待7 s；业务窗口18 s，业务第8 s中断指定通道5 s，收尾2 s。A/206产生目标250 kbit/s、1000 B业务载荷，B/204保持全业务窗口空闲，不主动生成业务，但正常回复业务ACK并独立探测。

故障目标固定，`fault_targets_current_active=false`。若原程序因环境变化提前换路，提取器标ROLE_CHANGED，不自动篡改目标，也不声称已有精确的注入前取消接口。

## 本次部署

控制机只需运行下面部署入口；它不会运行实验：

```powershell
powershell -NoProfile -File deployment/rk3588/event_trace_v1/deploy_local.ps1 -DeploymentId trace_deploy_YYYYMMDD_unique
```

部署目录为两板`/home/firefly/5g-ddqn-lab/event_trace_v1/releases/<deployment-id>/`。部署包自带原V2副本；部署时还会只读核对原release `32fec453a914f0ba`中的endpoint/protocol前后哈希。凭据只从既有DPAPI或交互输入读取，不包含在包中。

本地部署记录位于`experiments/new_runs/rk3588/<deployment-id>/`，其中`deployment_summary.json`是部署状态，**不是网络测试或性能结果**。压缩包可供交接，包含代码和计划，不包含凭据。

## 原部署阶段预留的手动入口

先按原移交说明补核验V2旧run最终状态，排除旧实验进程/路由残留。下列命令只有在以后需要运行时才手动执行。将路径中的`<deployment-id>`换成本次真实目录，双板使用相同case和新的run-id。

204先运行：

```bash
sudo -n python3 /home/firefly/5g-ddqn-lab/event_trace_v1/releases/<deployment-id>/board_run.py start --case aux_break_main_5g_p10_r1 --role peer --run-id trace_YYYYMMDD_unique
```

随后立即在206运行：

```bash
sudo -n python3 /home/firefly/5g-ddqn-lab/event_trace_v1/releases/<deployment-id>/board_run.py start --case aux_break_main_5g_p10_r1 --role client --run-id trace_YYYYMMDD_unique
```

两个终端应及时启动，端点有限预热/额外等待仍可能因对端未就绪而结束。每轮仅使用一个case；不要并行运行多个case共享35924端口。原日志按板端`runs/<run-id>/<case>/<role>/`保存，配置/结果已存在则拒绝覆盖。session按同一run-id/case派生，避免不同轮次混入旧报文。

完成并收集到本地、使某目录下包含client/peer两个日志后，才执行离线提取：

```bash
python3 extract_events.py --input <包含client和peer的目录> --output <新的事件表目录>
```

## 时间标签的真实含义

使用原始`monotonic`浮点秒及各板时钟域；不把秒改写为伪称更精确的纳秒实测，也不跨板相减。fault_start/end为程序开关的记录时刻，tx为原发送前取得的应用时间，不是空口发送时刻。

提取中断/恢复、首个丢弃、匹配业务接收/交付/ACK、恢复后新心跳及ACK、换路事件。health是约20 ms周期采样，状态变化只标相邻采样观察区间。检测、决策、执行内部没有独立打点，明确标NOT_INSTRUMENTED，不复制一个switch值冒充三个测量。

不同阶段的“首个”报文可能具有不同seq，表中保留实际seq；要关联同一报文需按session/seq核对，不能将不同报文事件直接拼成单包处理时延。只有最终输出为节点表，原V2的逐包日志照常保留。

最初仅部署阶段的状态为代码已准备、未运行实验；后续授权运行的实际结果以上方“一键测试”和说明11为准，不能把部署记录本身当作实测结果。
