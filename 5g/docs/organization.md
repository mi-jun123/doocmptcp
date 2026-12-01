# 目录整理与辅助脚本运行说明

执行日期：2026-10-21。范围为用户确认的第一阶段：目录归档、说明、索引和必要路径适配。算法修复与 1.4 GHz 重训不在本次执行范围。

## 保留与归档

- 根目录保留 `main.py`、`use.py`、`DQN.py`、`r_env4.py`、`ParameterGenerator.py`、`utils.py`，模型保留在 `model/`。
- AHP 和独立场景工具分入 `tools/`。没有将备用 `ddqn.py` 合并到主算法。
- 旧环境与备用智能体放入 `legacy/`，保留原内容和已知缺陷。
- 7 份 metrics CSV、2 份 XLS 放入 `experiments/historical/tables/`，7 张性能/指标图片放入 `experiments/historical/figures/`。
- 3 份 GV、2 张架构 PNG、1 份架构 PDF 放入 `assets/architecture/`。
- 双通道模拟与 GUI 放入 `demos/dual_channel/`，原始 `network_data.csv` 与性能实验分开。
- 两个原空目录 ` (1)`、` (2)` 保留。没有删除模型、旧代码、空目录或 Git 元数据。

完整的 39 项移动记录见 [path_mapping.json](../experiments/historical/manifest/path_mapping.json)。原名保留在分析文档和清单中，已改名文件包括：

| 原名 | 新路径 |
|---|---|
| `zhitu.py` | `plotting/python/plot_metrics.py` |
| `huatuhandoverv.py` | `plotting/python/plot_handover_height_draft.py` |
| `zhitu.m` | `plotting/matlab/plot_qos_vs_speed.m` |
| `Copy_of_zhitu.m` | `plotting/matlab/plot_handover_vs_speed.m` |
| `Copy_2_of_zhitu.m` | `plotting/matlab/plot_height_metric_draft.m` |
| `Copy_3_of_zhitu.m` | `plotting/matlab/plot_handover_vs_height.m` |
| `data'.py` | `demos/dual_channel/generate_data.py` |
| `3sbei.py` | `demos/dual_channel/viewer.py` |

## 输入输出路径

只有下列 8 个迁移后的脚本做了路径适配，其他原有代码按哈希保留：

1. `plot_metrics.py` 默认从历史表格目录读取 `metrics_datarss.csv`，图片写入 `experiments/new_runs/plots/python_metrics/`。
2. 四份 MATLAB 脚本默认从历史表格目录读取各自原 CSV，输出到 `experiments/new_runs/plots/matlab/<脚本名>/`。备用模拟表也写入对应输出目录，避免覆盖历史表。
3. `draw_ddqn.py` 生成的 GV/PNG 写入 `experiments/new_runs/plots/architecture/`。
4. `generate_data.py` 默认写入 `demos/dual_channel/generated/network_data.csv`，保留原始演示 CSV。
5. `viewer.py` 默认读取与脚本同目录的原始演示 CSV，可用 `--data` 指定新生成文件。

`plot_metrics.py` 和 MATLAB 的显式文件路径参数仍可使用；默认路径不依赖当前工作目录。新目录只划分原始来源与后续输出，不会自动把生成的模拟数据认定为训练成绩。

## 辅助脚本命令

以下从项目根目录执行，`python` 应指向已安装对应依赖的解释器。完整依赖环境尚未锁定。

```powershell
python tools/ahp/ahp_calculation.py
python tools/ahp/ahp_calculation2.py
python plotting/python/plot_metrics.py
python tools/visualization/walker.py
python tools/visualization/coordinateBS.py
python tools/visualization/draw_ddqn.py
python demos/dual_channel/generate_data.py
python demos/dual_channel/viewer.py
python demos/dual_channel/viewer.py --data demos/dual_channel/generated/network_data.csv
```

轨迹、拓扑和 GUI 命令会打开交互窗口，架构图命令还需要 Python graphviz 包与 Graphviz 可执行程序。整理验证没有启动这些交互窗口。

MATLAB 可从项目根目录执行：

```matlab
run('plotting/matlab/plot_qos_vs_speed.m')
run('plotting/matlab/plot_handover_vs_speed.m')
run('plotting/matlab/plot_handover_vs_height.m')
run('plotting/matlab/plot_height_metric_draft.m')
```

高度指标草稿仍将 bitrate 列标作 QoS，硬编码高度切换率 Python 草稿仍存在数据长度不匹配；本次未修复这两类问题。原分析文档中的行为、输出名和行号以整理前快照为基准，路径适配后的输出位置以本文为准。

## 清单与索引

`experiments/historical/manifest/` 中包含：

- `original_manifest.json`：整理前全部文件的大小和 SHA-256，包含残留 Git 元数据。
- `path_mapping.json`：39 个原路径到现路径的明确映射。
- `model_index.json`：231 个模型文件名时间、round、step、后缀、首层形状和哈希。未知配置与评价成绩为 null。
- `experiment_index.json`：实验表格、图与脚本的对应关系，区分已核对的匹配和推测来源。
- `organization_validation.json`：整理后的逐文件完整性和检查结果。
- `path_changes.patch`：8 个脚本仅路径相关改动的文本差异。

## 快照与恢复

整理前先保存 `backups/pre_organization_20261021/original_project.zip`，包含 277 个项目文件、42 个 Git 元数据文件以及原始目录项。压缩包 CRC 和每个文件的 SHA-256 已逐项校验，原始清单也保存在快照同目录。

恢复时先将压缩包解压到项目中的一个新空目录，如 `backups/restore_review/`，按 `original_manifest.json` 核对哈希，再决定是否替换现目录。不要直接向当前目录混合解压，否则新旧路径会同时存在。ZIP 包含 `.git`，应保留解压工具的隐藏文件支持。

本次没有重建、初始化、拉取或修复 Git。残留 Git 日志仅用于历史说明，不作为完整回退能力的保证。
