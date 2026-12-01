# 整理验证记录

验证日期：2026-10-21。验证范围为目录、原文件完整性、路径适配及辅助脚本的有限运行检查。

本页记录目录整理阶段；后续RK3588双机部署与网络试验验证见 [部署方案](rk3588_deployment.md)、[最新结果](../experiments/new_runs/rk3588/pilot_20261021_05/RESULTS.md) 和 [Agent交接](../agent.md)。

## 原文件完整性

| 检查 | 结果 |
|---|---|
| 整理前快照 | 包含277个项目文件和42个Git元数据文件；ZIP CRC和包内逐文件SHA-256在创建时全部通过 |
| 快照文件自身 | 与原始清单中的压缩包SHA-256一致 |
| 原文件去向 | 319个原文件全部可追踪；39项移动均有旧路径到新路径映射 |
| 原文件改动数 | 9份：README及8个迁移后脚本；其余310份按哈希保持一致 |
| 主链 | 六个文件字节不变：main、use、DQN、r_env4、ParameterGenerator、utils |
| 模型 | 231个文件的路径、原名、大小和哈希保持一致；索引逐项核对通过 |
| 表格、图片与架构源码 | 原始CSV、XLS、PNG、GV、PDF字节不变，包含原始演示CSV |
| 残留Git与空目录 | 42个Git元数据文件及两个原空目录保留 |

八个脚本为Python指标图、架构图、演示数据生成器、演示查看器及四份MATLAB绘图脚本。对Python改动进行AST级路径适配还原比对，对MATLAB改动进行输入输出包装还原比对；还原后与原脚本逻辑一致。明细见 [path_changes.patch](../experiments/historical/manifest/path_changes.patch)。

## 语法与路径

- 全部18个原有Python文件均通过AST语法解析。没有运行已知不完整的旧环境或硬编码草稿。
- 四份MATLAB脚本的默认历史输入文件均存在，5个图片输出调用和备用模拟表输出均指向各自独立的新目录。
- README与docs中的Markdown文件链接已检查；各模型索引路径和哈希已逐项核对。
- 主链import与相对路径保持原样，仍要求从项目根目录启动；没有因整理替换默认模型或规避原缺陷。

## 从项目之外运行的检查

实际使用 `C:\ProgramData\anaconda3\python.exe`，工作目录设为本次会话附件目录，Matplotlib采用Agg后端，没有创建交互GUI窗口。

| 检查 | 结果 |
|---|---|
| 两份AHP脚本 | 执行通过，一致性检验通过，权重与整理前分析一致 |
| Python指标图 | 默认找到归档后的10行输入，生成1000×600 PNG至new_runs；图已目视检查，标题、坐标和10个数据点可见 |
| 演示数据生成 | 写入独立generated目录，实际1000行、9列，原CSV保持不变 |
| 演示数据读取 | 默认原始文件及指定新生成文件各读取1000行，无需创建Tk根窗口 |
| 演示命令行帮助 | `--help`正常退出，包含`--data`参数 |

验证生成的新文件是 `experiments/new_runs/plots/python_metrics/qos_trend.png` 和 `demos/dual_channel/generated/network_data.csv`，均为路径验证产物，不是重新训练的实验成绩。

生成器沿用了原有计数问题：实际写入1000行，但趋势模式末尾可能打印2000条。问题已补充到 [known_issues.md](known_issues.md)，本次未改动其数据生成公式。

## 尚未执行

当前检查到的环境缺少torch、gymnasium、gym、tensorboard、graphviz、PyQt6；PATH中未发现matlab、octave、dot。本次未安装依赖。

未执行PyTorch模型加载、推理或训练；未执行MATLAB重绘、Graphviz渲染及交互GUI操作。MATLAB路径检查为静态检查，Python语法与路径验证不能替代完整实验复现。

完整机器可读记录见 [organization_validation.json](../experiments/historical/manifest/organization_validation.json) 和 [runtime_checks.json](../experiments/historical/manifest/runtime_checks.json)。
