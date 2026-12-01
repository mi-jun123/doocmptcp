# 现存实验与衍生材料逐项说明

整理日期：2026-10-21。此文档记录原始项目分析；源文件链接已更新到整理后的路径。原始输出名以快照为基准，整理后的输出位置见 [organization.md](organization.md)。结构化的批次与来源记录见 [experiment_index.json](../experiments/historical/manifest/experiment_index.json)，模型日期与宽度汇总见 [model_index.md](model_index.md)。完整路径映射见 [path_mapping.json](C:/Users/11547/Desktop/5g/experiments/historical/manifest/path_mapping.json)。


### 4.1 指标口径

`use.py` 中的切换率为“动作编号变化次数 / 决策步数”，同时统计跨网络切换与 5G 基站间切换。它不是仅跨频段切换率，也不是每秒切换次数；第一步的初始接入比较还受 `prev_action` 初始化顺序影响。

`abc` 在所选节点可用速率低于 2 Mbps 时置 1，因此 `u_abc/N` 应称为**速率不达标时间比例**。当前代码没有执行切换请求、接入失败或切换超时仿真，不能将其直接称作真实切换失败率。

综合评价写为：

```text
QoS = 0.44799115 × mean(U_B)
    + 0.05535414 × mean(U_D)
    + 0.12378938 × mean(U_C)
    + 0.21044181 × (1 − 切换率)
    + 0.16242352 × (1 − 速率不达标比例)
```

这里使用原始效用，结果可以大于 1；其后绘图中的“归一化 QoS”取决于另设的区间，与训练状态归一化不是同一过程。成本效用为负值。较少切换不必然代表更好的质量，需要同时报告速率、时延和不达标比例。

### 4.2 CSV：8 份文件分别是什么

| 文件 | 内容、对应关系与限制 |
|---|---|
| [metrics_datahandh.csv](C:/Users/11547/Desktop/5g/experiments/historical/tables/metrics_datahandh.csv) | 6 行×3 列切换率，MATLAB 高度脚本映射至 55–130 m，列标签 RSS/RSS-H/DQN。数据完整，且与 `H.xls` 的 A3:C8 对应。缺模型、seed、速度、重复次数等元数据。 |
| [metrics_datahandh1.csv](C:/Users/11547/Desktop/5g/experiments/historical/tables/metrics_datahandh1.csv) | 9 行另一批切换率。第一列从 0.066 到 0.594，当前没有读取它的绘图主入口，也没有横坐标说明。不能直接套用 6 点高度实验。 |
| [metrics_datahandv.csv](C:/Users/11547/Desktop/5g/experiments/historical/tables/metrics_datahandv.csv) | 9 行速度相关切换率，第三列末两行缺失。当前脚本仅取前 7 行，映射 10–40 m/s，这部分完整。末两行对应何种场景未知。 |
| [metrics_datahandv1.csv](C:/Users/11547/Desktop/5g/experiments/historical/tables/metrics_datahandv1.csv) | 10 行×5 列混合工作表，含重复列名、空列名和缺失值；前三列与后面附加列的关系不清。前 9 行前三列与 `qos_trend_0_0.2.png` 的趋势吻合，是该图的可能来源，尚不能证明生成关系。 |
| [metrics_datahrss.csv](C:/Users/11547/Desktop/5g/experiments/historical/tables/metrics_datahrss.csv) | 6 行，列名为 bitrate/bitrate2/bitrate3，却被高度脚本当作 QoS 绘制。数值约 1.68–5.10，单位未知；不能认定为 bps 或 Mbps。其 DDQN 列与 `H.xls` 的对应高度质量表明显不同。 |
| [metrics_datarss.csv](C:/Users/11547/Desktop/5g/experiments/historical/tables/metrics_datarss.csv) | 10 行三算法 QoS。当前 MATLAB 速度图只用前 9 行；最后一行 QOS3 为真实存储的 0，是否为占位未知。首行 QOS=1.6272143，而 `qos_v.xls` 相似数据块首值为 6.607214，版本不一致。 |
| [metrics_datarss1.csv](C:/Users/11547/Desktop/5g/experiments/historical/tables/metrics_datarss1.csv) | 10 行，QOS3 最后一行为空。前 9 行对应另一组 0–40 m/s 数据，与 `qos_v.xls` B2:D10 数值近似一致，并与 `qos_trend_multi_target.png`、`qosv.png` 的曲线吻合。 |
| [network_data.csv](C:/Users/11547/Desktop/5g/demos/dual_channel/network_data.csv) | 1000 行双通道演示数据，9 列含 SNR、ping、score、real 和时间戳。与 `data'.py` 模拟生成模式相符；日期字段不是实测来源证明，不应放入 DDQN 性能结果表。 |

### 4.3 XLS：保存了额外工作表与另一批结果

两份 `.xls` 已只读解析 BIFF8 数据，包括数值与公式缓存；没有通过 Excel 重新计算，也没有验证嵌入图表或其公式行为。

- [H.xls](C:/Users/11547/Desktop/5g/experiments/historical/tables/H.xls)：Sheet1 的 A2:C8 为高度切换率，E3:E8 给出 55、70、85、100、115、130 m。A13:D18 是另一块四列质量数值，前三列中第一/第二列接近 `metrics_datahrss.csv`，第三列约 7.06–7.56，明显不同于 CSV 的约 5.0。A21:D26 等区域有缩放后的缓存值。第四列算法没有明确表头，不能凭数值猜成 Q-learning。Sheet2/3 为空。
- [qos_v.xls](C:/Users/11547/Desktop/5g/experiments/historical/tables/qos_v.xls)：Sheet1 的 A2:D10 保存 0–40 m/s 的一批 QoS；A13:D21 保存另一批，另有未标明算法的第五列和多块归一化/缩放工作区。A13:D21 首个 RSS 值为 6.607214，与当前 `metrics_datarss.csv` 首值 1.6272143 冲突。Sheet2/3 为空。

工作簿中同时出现除以 8 的缩放结果、其他归一化区域，而 MATLAB 现有脚本使用固定上下界变换。后续应将它们记作独立处理版本，不能随意替换。

### 4.4 可以描述的数值趋势及其限度

以下是对现存表格的描述统计，没有重跑训练，也没有多随机种子置信区间。算法名称沿用绘图标签“DQN”，无法仅凭列名证明该列一定来自当前 Dueling DDQN 版本。

| 数据组 | 描述统计 | 可作出的解释 |
|---|---|---|
| 6 个高度点切换率 | RSS 平均 0.06617；RSS-H 为 0.001；DQN 平均 0.02417，较 RSS 低约 63.5% | 这组记录中学习策略切换更少；RSS-H 切换最少，是否长期停留在低质量网络需要其他指标判断 |
| 10–40 m/s 前 7 行切换率 | RSS 平均 0.12857；RSS-H 为 0.001；DQN 平均 0.01943，较 RSS 低约 84.9% | 只能用于这 7 个现存点；DQN 曲线并非随速度单调变化 |
| 速度 QoS 的另一批前 9 行 | RSS 平均 3.60208；RSS-H 平均 3.70467；DQN 平均 10.39158 | 表面上学习策略质量更稳定；40 m/s 时三者为 1.49666/1.55087/10.26653；缺原始逐步日志和评估配置，不能给出可复现实验结论 |
| 高度相关 bitrate 命名表 | 首末两行依次为 5.04138/1.93526/5.09703 与 3.37808/1.67963/5.07832 | 第三列较稳定，但指标到底是速率还是 QoS 未明确，暂不解释物理单位或收益 |

此外，目录中没有找到可运行的 RSS、RSS-H 和 Q-learning 基线决策实验实现，也没有现存 `runs/`、逐回合训练曲线日志或自动扫描速度/高度并导出这些汇总表的脚本。曲线标签不足以替代基线实现与实验过程证据。

### 4.5 9 张 PNG 和 1 张 PDF 的用途与来源核对

| 文件 | 说明 |
|---|---|
| `qos_trend.png` | 单条 QoS 对样本序号的图，标题称“时间点”，现存图约有四十余点，与当前 10 行输入不符，不能由当前默认数据直接重现。 |
| `qos_trend_multi_target.png` | 未归一化的速度—QoS 三算法图，9 点，曲线与 `metrics_datarss1.csv` 前 9 行及 XLS 第一批数据吻合；当前目录没有以此文件名输出的活动脚本。 |
| `qosv.png` | 同类速度图的归一化版本，数值与 `(QoS+2)/16` 变换相符；与上一行可归为同一数据批次的不同展示形式。 |
| `qos_trend_multi_target_normalized.png` | 另一批速度—QoS，曲线与当前 `metrics_datarss.csv` 前 9 行及 `zhitu.m` 的固定区间变换吻合。它不同于 `qosv.png` 的批次。 |
| `qos_trend_0_0.2.png` | **实际绘的是切换率**，横轴 0–40 m/s，不是 QoS。趋势与 `metrics_datahandv1.csv` 前 9 行前三列吻合，图例还残留 data1/data2/data3。 |
| `handover_rate_trend_0_0.2.png` | 当前文件实际为 10–40 m/s 的切换率，纵轴上限 0.3；与 `metrics_datahandv.csv` 前 7 行及 `Copy_of_zhitu.m` 对应。名称里的 0.2 已过时。 |
| `handover_rate_trend_v.png` | 同样为速度—切换率，但 RSS 约恒定为 0.13，与当前 CSV 的上升曲线不同。DQN 7 点相近，需保留为另一版结果，不能覆盖前一图。 |
| `ddqn_full_arch.gv.png` | 中文 DDQN 架构示意图，非实验曲线。 |
| `ddqn_full_arch_en.gv.png` | 英文架构示意图，由 `draw_ddqn.py` 当前活动代码生成，非实验曲线。 |
| `ddqn_arch.gv.pdf` | `ddqn_arch.gv` 的简图文档，不是论文或实验报告。 |

图形核对是基于坐标、曲线和表中数值的一致性；没有生成记录的文件不能宣称已恢复精确的作者执行命令。现存 PNG 已逐张查看全部 7 张性能/指标图；架构 PNG 的角色结合 GV 源码判断。

### 4.6 231 个模型文件应怎样解释

- 总计 112,893,902 字节，约 107.7 MiB。文件名时间范围为 2025-05-26 14:14:14 至 2025-07-04 12:24:26（北京时间）。
- `round11/12/13/14` 分别有 29/14/7/181 份。当前保存函数把 round 传为硬编码 14，因此不能把 round14 自动理解为第 14 次独立重复试验。
- 195 份无 `_05510` 后缀，36 份有该后缀。当前代码只是把 `_05510` 硬编码进文件名；其是否表示高度/速度组合不能仅靠猜测确定。
- 当前保存调用传入 `total_steps/1000`，所以代码语义下 `step1000` 是 100 万环境步，`step12000` 是 1200 万步。由于这些历史文件未绑定各自源码版本，解释时应注明这是当前命名规则。1200 万步文件也说明历史训练预算或续训方式与当前默认 600 万步存在差异。
- 对所有文件的 checkpoint 元数据作静态检查，首层权重形状有 **175 份 `(200,54)`、56 份 `(256,54)`**。不能统一按当前 256 宽网络加载全部历史模型。
- checkpoint 保存在线和目标网络权重，可用于匹配结构的推理或以权重初始化新训练；不具备恢复优化器、经验回放、训练进度和随机状态的完整续训条件。
- 当前 `main.py`、`use.py` 写死的 `DuelDDQN_N_step6000_round14_1751574309_05510.pth` **不存在**。不能通过直接点击当前入口证明原实验可运行。
- 全项目文件哈希检查未发现字节完全相同的重复文件，因此本次没有建议按重复内容直接删除模型。没有验证成绩时，也不能按时间、step 或文件名选出“最佳模型”。
