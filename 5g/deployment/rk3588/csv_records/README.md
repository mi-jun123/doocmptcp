# 切换与聚合：4张中文CSV及同目录原始数据

完整操作入口：[切换、聚合与CSV脚本使用说明（2026-11-03）](../../../切换实验/24_切换聚合与CSV脚本使用说明_20261103.md)。日常新测试使用原TC03/TC04流程，collect后自动入表；organize仅重发当前索引，clear先备份再清空，scan仅用于主动恢复旧数据。

2026-11-02 19:01用户要求清空当前CSV，已将此前4表及完整累计索引归档至`experiments/csv_records/历史导出/clear_20261102_190149_058409_cf6886/`。当前4表各0条、保留完整中文表头，491个原始副本不动；后续collect从空索引累计。下方历史试验行数为清空前状态。清理及索引归档回归后CSV测试共23项通过。

再次清空当前累计记录可在Windows项目根目录执行`powershell -NoProfile -File deployment/rk3588/csv_records/run_local.ps1 -Action clear`：先关闭4张CSV，程序备份CSV及SQLite后清空，并保留原始数据。`organize`只重发当前索引（清空后仍为空）；`scan`会显式重新导入旧轮次，不用于空表准备。

后续聚合实机核验：2026-11-02原TC03三模式collect完成，新增33聚合/72接口/118原始副本，现4表10/70/89/194条、原始副本491个。内容相同的固定CSV按SHA跳过替换，读者打开不影响无变化文件；需要更新且被占用的文件仍提示关闭后organize。CSV本地测试现21项通过，详情见[聚合实测](../../../experiments/new_runs/rk3588/tc03_effect_check_20261102_184539/RESULTS.md)。

最新实机核验：2026-11-02已通过原TC04 air入口执行双向软件切换并由collect自动导出，新增2事件/14节点/23原始文件；固定表被占用时保留完整快照，用户关闭后organize恢复成功。当前5轮切换、2轮聚合，日常表共10/70/56/122条、原始副本373个。详情见[短测记录](../../../experiments/new_runs/rk3588/switch_csv_check_20261102_183447/RESULTS.md)。下方“本轮验证”及350文件描述保留初次离线整理时点口径。

日常入口：`experiments/csv_records/日常数据/`。UTF-8 BOM中文表头，多轮同标签集中排列，保留实验编号/事件编号，不混算不同试验。

| 日常文件 | 内容 |
|---|---|
| 切换试验结果.csv | 每次切换时延、上下界、500ms判定、断链/首包时间戳及整轮状态 |
| 切换时间节点.csv | 相同节点跨轮集中，原始时间戳、距断链时间、上下界、上一同设备节点名称及间隔 |
| 聚合吞吐记录.csv | 整窗统计与子窗口统计分层；有效字节、吞吐、增益、窗口起止与执行状态 |
| 206接口发送量.csv | 5G/wwan0和电台/eth1分别记录字节、包数、实际时长及速率 |

## 原始数据就在旁边

```text
experiments/csv_records/
├─ 日常数据/
│  ├─ 切换试验结果.csv
│  ├─ 切换时间节点.csv
│  ├─ 聚合吞吐记录.csv
│  ├─ 206接口发送量.csv
│  ├─ 说明.md
│  └─ 原始数据/
│     ├─ 切换/<实验编号>/raw、capture、现场补充等
│     ├─ 聚合/<实验编号>/sender206、gateway201、receiver_cloud等
│     └─ 文件索引.json
├─ 历史导出/          原英文CSV和标签副本保留，不再更新
├─ generations/       历次一致快照
├─ records.sqlite3    去重、历史及全部结构化明细
└─ LATEST.json、PUBLICATION.json
```

先筛选实验编号，再按CSV“原始文件”相对路径打开；“原始文件完整路径”可直接复制到资源管理器。原始行号从1开始，原始字段位置是JSON路径，如`/window`。切换结果另列断链/首包原始文件及行号；聚合另有原始收包文件、首末行和帧数。

原始数据为普通副本，复制时核对SHA256，不使用硬链接。索引记录原档案位置、复制位置和哈希。日志、配置、分析JSON及PCAP放在此处；已有压缩归档、旧CSV和HTML不重复复制，原实验档案保留不动。当前6轮共350个文件，约0.80GB。

## 时间与统计口径

- 切换以本事件断链实际生效为零点。“距断链时间估计_ms”及上下界属于本次测量可验证区间，不是多轮最大/最小。206与201时钟独立，不可直接相减两板时间戳。
- “与上一同设备节点间隔_ms”只在同事件、同设备、同boot内计算，前一节点名称单列，不是CSV上下行差。原始纳秒用`ns:整数`文本，防止Excel长整数精度损失。
- 聚合筛选“统计层级=整窗统计”看A单5G、B单电台经201、C双路聚合平均吞吐；子窗口统计看窗口内变化，不能和整窗相加。
- 接口分整次尝试、正式窗口标记区间、子窗口观测三个层级，不重复加总。发送量包含协议头、重传和背景流量，与云端唯一有效载荷分别记录。
- 0是实测零值，未测/未观测留空并标状态。时延通过不代表整轮证据通过；人工高度与独立实测高度分列。

## 现有脚本自动对接

导出在Windows控制机回收后运行，不改板端决策、故障注入、发包周期、统计窗口或网络配置，不需要重新部署206/201/云端。继续使用原命令，RunId用本次已有编号：

```powershell
# Windows PowerShell，项目根目录
powershell -NoProfile -File deployment/rk3588/tc03_v1/run_local.ps1 -Action collect -RunId $aggId
powershell -NoProfile -File deployment/rk3588/tc04_air_v1/run_local.ps1 -Action collect -RunId $swId
```

TC04 V3实网整轮结束也调用同一导出。部分回收仍在运行时标DEFERRED_LIVE_TASKS，LOCAL仿真不进实测表；完整回收再更新。重复回收按记录ID去重，部分记录不能覆盖完整记录。原试验操作见[操作总表23](../../../切换实验/23_聚合与切换操作总表及实验编号说明_20261029.md)。

## 离线整理与补录，不连接设备

在项目根目录Windows PowerShell输入，按现有索引重发4张表：

```powershell
powershell -NoProfile -File deployment/rk3588/csv_records/run_local.ps1 -Action organize
```

补录某一已有轮次或扫描本机记录：

```powershell
powershell -NoProfile -File deployment/rk3588/csv_records/run_local.ps1 -Action ingest -Kind switch -RunId tc04_air_test2_h20m_20261030_091416
powershell -NoProfile -File deployment/rk3588/csv_records/run_local.ps1 -Action ingest -Kind aggregation -RunId tc03_trial_20261030_093756
powershell -NoProfile -File deployment/rk3588/csv_records/run_local.ps1 -Action scan
```

RunId使用已有编号，不重新生成日期。这些命令不启动试验或SSH；准备目录、旧版不兼容记录及LOCAL默认跳过，识别错误写BACKFILL并非零退出。

SQLite事务及跨进程锁保护去重和发布，变化记录保存历史。新发布只生成4张CSV，旧8张英文总表和7张标签副本移到历史导出保留，不再生成。完整快照及SHA在LATEST指向的generation中；Excel占用时PUBLICATION和控制台提示，关闭后离线organize重发。导出失败保留原始日志及原报告，collect记录csv_export_error，原判定不变。

## 本轮验证

20项本地CSV测试通过。4轮切换、2轮聚合整理为8条切换结果、56条节点、56条聚合和122条接口记录。350个复制文件与原档案核对SHA，原档案未变；时间节点原始行、吞吐换算及实测0/未测区别已核验。本轮没有SSH、板端部署、新实网试验或绘图。

旧字段详细解释见[字段中文说明](字段中文说明与文件精简建议.md)，其中初期建议已按本说明实施。
