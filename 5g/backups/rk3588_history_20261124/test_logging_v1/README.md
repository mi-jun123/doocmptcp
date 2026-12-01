# 切换测试日志 v1

本目录只保存、关联和离线核验测试日志，适配“多模链路自主切换时延”大纲的**≤500 ms**口径。现有切换代码、心跳/ACK、探测、业务、网络和板端配置均不改动。这里没有联网、抓包启动、故障注入、校时、服务控制或部署入口。历史200 ms报告维持原口径。

## 文件与目录

| 文件 | 用途 |
|---|---|
| `logbook.py` | 新建归档、追加JSONL、复制已结束的证据文件、SHA-256封存与校验 |
| `import_v2.py` | 只读取已有client/peer日志并转换；不运行原endpoint |
| `evaluate.py` | 封存后离线关联首包、稳定5包、时间误差、逐事件/分组表和时间点表 |
| `metadata_template.json` | 用例、航迹/航点、30/60/90 m、签认规则空白模板 |
| `event_template.json` / `sync_template.json` | 单事件与跨板时间校验空白模板 |
| `test_logging.py` | 仅本地合成记录测试；不属于实测数据 |

新归档放`experiments/new_runs/rk3588/<新run_id>/logbook/`，远端已保存的材料先复制回本地。归档结构：

```text
logbook/
  metadata.json    # 冻结的用例/计划及签认口径
  events.jsonl     # 一次事件的switch_trial、阶段时间点、补注trial_annotation
  packets.jsonl    # 编号包发送尝试/实际发送/目标接收，逐包保存
  paths.jsonl      # 应用路径或内核路由操作及观察，不互相冒充
  sync.jsonl       # 带boot_id/有效区间/误差界的时钟映射
  positions.jsonl  # 航迹、航点、实际高度和参考面
  resets.jsonl    # 复位开始/完成与双路就绪
  evidence.jsonl  # 原始文件、节点、字节数、SHA-256索引
  raw/            # 追加复制的原始日志、既有双端抓包等
  seal.json       # 最后封存；封存后本工具拒绝追加
evaluation/       # 离线产物，独立新建，不能写入封存目录
```

归档工具用于单写入者、离线整理；本轮没有测量其实时10 ms落盘开销。`saved_at_utc`仅为入库时间，不能替代测量时间。SHA用于文件一致性核查，不是数字签名。原始文件仍留在原位置。封存后需要修订时另建新版本，记录前版路径/哈希，不覆盖前版。

## 时间点和关联字段

全部记录用`run_id → event_id → session_id/flow_id/seq`关联，路径名为`5g`和`radio`。切换方向与数据流方向分开保存：`5g_to_radio`表示换路，不表示206/201收发角色互换。

时间戳统一结构：`node_id, clock_id, boot_id, t_ns, uncertainty_ns`。`t_ns`为该钟原始整数时间；单位转换不会增加测量精度。原始浮点秒同时保留。每节点重新启动后必须使用新boot_id；未知填null。误差界单位ns，0也必须有实际依据。

| 标签 | 保存位置/含义 |
|---|---|
| `TRIGGER_REQUEST` | events：发出中断请求，不能替代断链生效 |
| `T0_EFFECTIVE` | switch_trial.t0：受控业务断链真实生效时刻，带作用路径/类别/原始证据 |
| `T0_NATURAL_FIRST_BREACH` | 自然事件t0：符合持续判据的越限段起点 |
| `NATURAL_CRITERION_CONFIRMED` | natural_confirmed_at：持续条件最终成立的时刻，与t0分开 |
| `FAULT_DETECTED` / `SWITCH_DECIDED` | events：原系统若已记录则保存；没有则缺失 |
| `PATH_APPLY_BEGIN` / `PATH_APPLY_COMMIT` | paths：实际已有的应用路径或路由执行日志 |
| `PATH_OBSERVED` | paths：路径观察/快照，带mode、old_path、new_path、接口及证据 |
| `T1_FIRST_VALID_TARGET_RX` | 从packets目标链路首个有效接收记录提取 |
| 第5包候选时间 | 与t1分开，输出是否真正确认STABLE |
| `RESET_BEGIN` / `reset_complete` | resets：复位时间、restored_path、ready及原始证据 |

可用`kind/label/timestamp/event_id`向events追加原系统已有阶段。paths带`autonomous`、`mode`、`old_path/new_path`；`mode=application_socket`不表示内核路由变化。原程序只有一次switch日志时只保存该点，不补造开始/提交点。`event_timeline.csv/json`同时保留节点原时间、标签、记录ID和相对t0的可比偏移；表中行顺序不代表跨板先后顺序。

packets逐包至少保存：`node_id, observation, session_id, flow_id, seq, path, traffic_role, valid, timestamp, evidence_id/source_line`。`observation`区分`tx_attempt`（生成/发送前）、`tx`（发送）、`rx`（接收）；`traffic_role`区分`probe`与`business`。有效包需核对原会话、源、协议、载荷/序号和实际入路径。主路业务ACK及备用心跳保留原日志，不能自动替代接收端编号探测包。

位置记录保存计划高度、实际高度、参考面（如相对起飞点AGL）、定位时间和证据文件，不能将30/60/90的计划值填作实测。事件中保存核对后的对应值。没有实际航迹/高度的台架数据不进入飞行合格结论。

## 离线核验规则

1. t0使用生效时间；自然事件单列，保存原判据及持续时长，不能从切换时刻反推。导入的应用通道屏蔽只代表该软件事件，不能冒充物理断链。
2. t1取事件序号窗口内、原会话/同一流/目标路径/正确接收节点的首个有效包。紧接的前5个唯一接收包必须序号连续、同一接收钟，接收间隔满足签认规则。重复不计数。首包后不稳定则单列，保留首包，不静默改选更晚的一组；第5包时间不用于t1−t0。
3. 记录发送端事件窗口内实际间隔；至少5包才核验。优先用包含故障丢弃的`tx_attempt`记录，并标明这是发送尝试观测；没有时使用tx。10 ms只是大纲要求，实际偏差与签认容差分别保存。旧业务约32 ms不会因导入或心跳20 ms而变成10 ms探测。
4. 相同节点/钟/boot可直接求差；不同钟须有归档的`sync_validation`证据、每节点唯一有效映射、共同参考钟及签认。映射为`reference_ns = local_ns + offset_ns`，仅在有效区间使用。仅NTP服务active、只有壁钟或两板monotonic不能作为同步证明。
5. 输出点估计d及总误差界u：`d+u≤500`为时间核验PASS，`d−u>500`为明确超限，误差跨500为UNCERTAIN；误差界或同步缺失为未核验。该误差区间规则需在metadata中按大纲要求签认，模板默认未签认，不自动替用户填入。
6. `timing_status`与`case_verdict`分开。即使观测时间通过，缺少实际高度、位置、双端抓包、会话/触发生效核对、复位等仍为`NOT_EVALUABLE`。未恢复/会话失败单列，未测得的t1和时延为空/null，不填0。

metadata.timing_rules中的发送间隔容差、稳定接收最大间隔、高度容差、自然事件持续条件仅用于检查日志，不写回控制程序。`approved/reviewer/signed_at`记录项目的既有测试签认，不是运行工具的权限申请。缺少签认仍可保存原始证据和查看缺项。

`event_table`保存逐次结果；`group_summary`按航迹/航点/高度/方向/事件类别/流分组，受控与自然分别统计；平均和最大仅使用稳定、时钟可比且非负的观测值，失败与未核验仍保留计数。`controlled_coverage.csv`列出各航点30/60/90 m双方向的6格，空格为NOT_RUN；未指定的事件类别/重复次数覆盖不能自动判合格。`replay_index.json`定位最大观测时延及全部异常的原始证据。

## 使用命令（仅本地）

在项目根目录执行，所有输出名使用新编号。先复制空白metadata并按真实记录填写，不改模板本身。

```powershell
python -B deployment/rk3588/test_logging_v1/logbook.py init --folder experiments/new_runs/rk3588/<新run_id>/logbook --metadata <已填写的metadata.json>
python -B deployment/rk3588/test_logging_v1/logbook.py append --folder <logbook目录> --stream packets --input <真实逐包记录.jsonl>
python -B deployment/rk3588/test_logging_v1/logbook.py append --folder <logbook目录> --stream events --input <真实事件记录.jsonl>
python -B deployment/rk3588/test_logging_v1/logbook.py attach --folder <logbook目录> --source <已结束的发送端抓包.pcap> --kind capture --node 206
python -B deployment/rk3588/test_logging_v1/logbook.py attach --folder <logbook目录> --source <已结束的接收端抓包.pcap> --kind capture --node 201
python -B deployment/rk3588/test_logging_v1/logbook.py seal --folder <logbook目录>
python -B deployment/rk3588/test_logging_v1/logbook.py verify --folder <logbook目录>
python -B deployment/rk3588/test_logging_v1/evaluate.py --input <logbook目录> --output <新的evaluation目录>
```

其他stream同样append，输入是**逐行JSON对象**，不是JSON数组。attach打印的证据ID需写入事件`evidence_ids`，跨板校验记录用`evidence_id`。归档前去除账号口令/密钥；不要附带凭据配置。工具拒收常见凭据字段和私钥文件名，但不能替代原文件内容检查。

已存在V2原始日志可只做离线导入：

```powershell
python -B deployment/rk3588/test_logging_v1/import_v2.py --raw <已有raw目录> --output <新的logbook目录> --metadata <已填写metadata.json> --tx-node 206 --rx-node 201
```

`--data-role`默认business。仅当真实发送数据流已明确作为编号探测流时才声明probe；该参数不改变包间隔。导入默认不封存，便于追加既有抓包、同步、位置和复位证据；`--seal`立即封存。历史206/204日志必须用`--rx-node 204`，不能重标为201。

导入后的单事件补注采用一条`kind=trial_annotation,event_id=...`记录，仅允许补位置、review、evidence_ids或t0误差界，不允许篡改原始t0值/源目标/序号。每事件只接受一条补注；需再修订则新建归档版本。不能补造缺失的抓包、发送时间或同步。

导入器将原events文件按`endpoint_log`归档，保留其中触发、路径和业务记录；单事件核验所需的`trigger_log/packet_log/path_log/configuration`等证据类型仍需attach并关联相应证据ID。`EVIDENCE_*_MISSING`表示该事件未关联所需类型，不表示原目录完全不存在相关内容。可以将同一已结束的原始文件按其实际包含的证据类型分别归档；不要为消除缺项而制造文件。

本地验证：

```powershell
python -B -m unittest discover -s deployment/rk3588/test_logging_v1 -p test_logging.py -v
```

测试目录`_test_work`仅含临时合成材料，自动清理。旧日志兼容性验证见[本轮离线验证](../../../experiments/new_runs/rk3588/logging_validation_20261028_01/RESULTS.md)，与实网试验分开保存。
