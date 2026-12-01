# 每一个代码文件的用途

整理日期：2026-10-21。此文档记录原始项目分析；源文件链接已更新到整理后的路径。行为、输出名和行号以整理前快照为基准，整理后的输入输出位置见 [organization.md](organization.md)。完整路径映射见 [path_mapping.json](C:/Users/11547/Desktop/5g/experiments/historical/manifest/path_mapping.json)。


共 18 个原有 Python 文件、4 个 MATLAB 文件。表中名称为整理前文件名，可点击定位现路径；已改动脚本仅适配文件路径，详细记录见 organization.md。以下用途基于文件实际内容和导入关系。

| 文件 | 用途、输入输出与当前定位 |
|---|---|
| [main.py](C:/Users/11547/Desktop/5g/main.py:1) | 当前训练入口。创建训练/评估环境、外部参数生成器和智能体，调度课程场景、回放更新、评估、TensorBoard 与模型保存。默认加载的 checkpoint 缺失；速度候选虽然写了 10/20/30，但随机索引只可能选中 10 或 20。 |
| [DQN.py](C:/Users/11547/Desktop/5g/DQN.py:1) | **主链使用的算法实现**。包含普通 Q 网络、Dueling 网络、DQN/DDQN 切换、经验回放、软更新、权重保存与加载。`update_params(lr=...)` 未同步 Adam 的参数组；checkpoint 不含优化器、回放、随机状态和配置。 |
| [r_env4.py](C:/Users/11547/Desktop/5g/r_env4.py:1) | **主链使用的环境**。接收每时刻 9 个候选节点参数，计算速率、54 维观测、六项效用和带保持偏好的奖励。`reset()` 另建生成器得到初始状态。返回 9 元组，是项目自定义接口。 |
| [ParameterGenerator.py](C:/Users/11547/Desktop/5g/ParameterGenerator.py:1) | 拓扑、反射轨迹、距离、传播损耗、RSS、SNR、RTT 生成器。输出 `{'SNR','RSS','RTT'}`，供环境使用。不是实测数据读取器；目前为 1.6/3.5 GHz，故障注入概率为 0。 |
| [utils.py](C:/Users/11547/Desktop/5g/utils.py:1) | `evaluate_policy()` 在训练中执行确定性策略，返回平均奖励乘 10；`str2bool()` 解析参数。评估重置没有传入当前高度/速度，循环还会多执行一步；多轮返回分母也不正确。 |
| [use.py](C:/Users/11547/Desktop/5g/use.py:1) | 加载模型进行 1000 步推理，打印动作、奖励、平均速率、切换率、速率不达标比例和综合 QoS。没有将这些指标直接保存为 `metrics_*.csv` 的实现。存在无关 PyQt6 依赖、缺失模型路径和生成器 seed 参数传递问题。 |
| [ddqn.py](C:/Users/11547/Desktop/5g/legacy/agents/ddqn.py:1) | 另一套较完整封装，提供 `update()`、`store_experience()`、Huber 损失和默认 64 宽网络，**未被主链引用**。接口与 `DQN.py` 不兼容；`device='auto'` 的处理顺序和 `load()` 的 `self.dvc` 字段存在问题，不能按文件名认定它是实际训练版本。 |
| [r_env.py](C:/Users/11547/Desktop/5g/legacy/environments/r_env.py:1) | 早期两网络环境：13 维状态，4 动作分别切到自组网、切到5G、保持自组网、保持5G；基于固定基准参数扰动，四项效用。保留作历史版本，不应与当前 9 动作环境混用。 |
| [r_env3.py](C:/Users/11547/Desktop/5g/legacy/environments/r_env3.py:1) | 从两网络向多基站扩展的中间稿，混有旧字段与新拓扑。初始化引用未定义的 `num_of_eNBs`、`self.num_5g`、`self.total_bases`，`reset()` 也含未定义变量。应标注为不完整历史稿。 |
| [ahp_calculation.py](C:/Users/11547/Desktop/5g/tools/ahp/ahp_calculation.py:1) | 6 指标 AHP 权重计算和一致性检验，服务于环境奖励设计。运行会打印权重及 CR，不输出模型或实验成绩。 |
| [ahp_calculation2.py](C:/Users/11547/Desktop/5g/tools/ahp/ahp_calculation2.py:1) | 5 指标 AHP，服务于推理 QoS 评价。注释仍称 6×6，实际为 5×5。 |
| [walker.py](C:/Users/11547/Desktop/5g/tools/visualization/walker.py:1) | 独立轨迹动画工具：展示节点、轨迹、当前位置和最近节点，点击暂停。其边界为 ±320 m，训练生成器为 ±300 m，不能当成完全一致的训练场景截图。 |
| [coordinateBS.py](C:/Users/11547/Desktop/5g/tools/visualization/coordinateBS.py:1) | 静态基站示意图，使用 200 m 间隔；测量点数组全零，尚未生成真实轨迹。与训练 300 m 间隔有差异。 |
| [draw_ddqn.py](C:/Users/11547/Desktop/5g/tools/visualization/draw_ddqn.py:1) | 用 Graphviz 绘制 DDQN 架构，当前活动代码生成英文完整图；简图代码已注释。图中“周期复制目标网络”与主实现的软更新不符，且没有完整展示 Dueling 分支。 |
| [zhitu.py](C:/Users/11547/Desktop/5g/plotting/python/plot_metrics.py:1) | Python 指标绘图工具，默认读 `metrics_datarss.csv`，仅绘制 QOS 第一列并输出 `qos_trend.png`。其他散点、箱线、热图、效用函数存在，但默认数据缺少其所需列。 |
| [huatuhandoverv.py](C:/Users/11547/Desktop/5g/plotting/python/plot_handover_height_draft.py:1) | 硬编码模拟数据的高度切换率对比草稿，含 RSS、RSS-H、Q-learning、DQN 标签；横坐标 9 点，前三组各 8 点，DQN 7 点，当前直接运行会长度不匹配。不能当成 Q-learning 训练实现。 |
| [data'.py](C:/Users/11547/Desktop/5g/demos/dual_channel/generate_data.py:1) | 为双通道界面生成 `network_data.csv` 的独立模拟数据工具，含随机与正弦趋势模式。`score` 和所谓 `real` 都由人工公式生成，与 DDQN 权重推理无关；文件名含单引号，不利于命令行使用。 |
| [3sbei.py](C:/Users/11547/Desktop/5g/demos/dual_channel/viewer.py:1) | Tkinter+Matplotlib 双通道评分演示。读取 `network_data.csv`，直接比较两个 score 决策并展示“预测/真实”曲线；未加载神经网络，也没有控制真实网络设备。 |
| [zhitu.m](C:/Users/11547/Desktop/5g/plotting/matlab/plot_qos_vs_speed.m:1) | MATLAB 速度—QoS 绘图。默认读 `metrics_datarss.csv`，取前 9 行，横轴 0:5:40，三列映射 RSS/RSS-H/DQN；使用固定区间 −2…14 归一化，输出 `qos_trend_multi_target_normalized.png`。 |
| [Copy_of_zhitu.m](C:/Users/11547/Desktop/5g/plotting/matlab/plot_handover_vs_speed.m:1) | MATLAB 速度—切换率绘图。默认读 `metrics_datahandv.csv`，只取前 7 行对应 10:5:40；输出 `handover_rate_trend_0_0.2.png`，代码实际纵轴上限 0.3。 |
| [Copy_2_of_zhitu.m](C:/Users/11547/Desktop/5g/plotting/matlab/plot_height_metric_draft.m:1) | MATLAB 高度对比图，默认读 `metrics_datahrss.csv` 的 bitrate 三列，横轴 55/70/85/100/115/130，却标为“Normalized QoS”，固定区间 −2…7；与 `zhitu.m` 写入同一个图片名。指标语义需核实。 |
| [Copy_3_of_zhitu.m](C:/Users/11547/Desktop/5g/plotting/matlab/plot_handover_vs_height.m:1) | MATLAB 高度—切换率图。默认读 `metrics_datahandh.csv`，6 个高度点，输出名与速度切换率脚本相同，存在相互覆盖风险。 |

四个 MATLAB 文件都保留了通用辅助绘图函数及“读文件异常时生成模拟数据”的备用分支。该分支应明确标注，避免将备用数据误认为实验结果；其生成列与部分三算法绘图所需列也不一致，不能保证备用分支可完整运行。

另有 3 个 Graphviz 源文件：`ddqn_arch.gv` 为简图，`ddqn_full_arch.gv` 为中文完整图，`ddqn_full_arch_en.gv` 为英文完整图。它们属于文档图形源码，不参与训练。

`README.md` 只有 `# LEA`，尚未承担项目说明作用。` (1)` 与 ` (2)` 两个目录为空；无需在确认前删除。
