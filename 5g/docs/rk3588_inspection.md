# RK3588 开发板检查记录

检查日期：2026-10-21（北京时间）。目标：`192.168.50.206`，登录用户：`firefly`。

本文保留最初只读检查时的状态。后续用户已授权双机部署与切换测试，最新拓扑及执行情况见 [部署方案](rk3588_deployment.md) 和根目录 [agent.md](../agent.md)。

通过 SSH 实际读取系统、设备树、sysfs、网络状态和软件包元数据。未安装软件、上传项目、修改路由、调整频率、更换驱动或重启设备；未向串口发送 AT 命令。SSH 登录口令没有写入本文件或检查脚本。

## 结论

该板具备部署本项目纯推理程序的硬件条件。建议先完成独立 CPU 推理与实机数据适配，再决定是否使用 NPU。当前板端尚缺 Python 推理依赖，不能直接运行现有 `use.py`。

NPU 的设备绑定、驱动版本、运行库和三核负载接口已确认存在。尚未加载模型执行推理，因此本记录不代表 NPU 模型转换或推理测试已通过。

## 硬件与系统

| 项目 | 实际读取结果 |
|---|---|
| 开发板 | Firefly AIO-3588Q |
| SoC | 设备树兼容项 `rockchip,rk3588` |
| CPU | 8核，4个 Cortex-A55 与4个 Cortex-A76；全部在线 |
| 系统可见CPU频率上限 | A55 1704 MHz，A76 2016 MHz；这是当前配置值，不据此推断故障或热降频 |
| 架构 | aarch64，64位Linux |
| 操作系统 | Ubuntu 22.04.5 LTS |
| 内核 | 6.1.118，构建时间为2026-07-13 |
| 内存 | 总计7.7 GiB，检查时可用约7.5 GiB |
| Swap | 未启用 |
| 存储 | mmcblk0 59.6 GiB；根文件系统显示约45 GiB可用 |
| 根文件系统 | overlayroot；只读底层 `/root-ro`，可写层位于 `/userdata/rootfs_overlay` |
| 温度 | 检查时SoC/CPU约45.3℃，NPU/GPU约44.4℃ |
| 当前CPU governor | interactive |

`/boot` 约104 MiB，剩余约384 KiB，显示100%使用。普通项目文件可放在有空闲空间的用户目录；若后续涉及内核、驱动或启动文件更新，应先单独检查该分区，本次未清理。

## NPU

| 项目 | 结果 |
|---|---|
| 设备 | `fdab0000.npu`，已绑定平台驱动 `RKNPU` |
| 驱动 | v0.9.8，sysfs与debugfs读取一致 |
| 用户态运行库 | `/lib/librknnrt.so`，ARM64 ELF |
| 运行库版本 | 2.3.0，构建标识 `c949ad889d@2024-11-07T11:35:33` |
| devfreq governor | rknpu_ondemand |
| 可用频率 | 300、400、500、600、700、800、950 MHz |
| 初次读取当前频率 | 950 MHz；不代表持续满载 |
| 三核负载 | 检查时Core0/Core1/Core2均为0% |
| 设备节点 | `/dev/dri/card0`、`/dev/dri/renderD128` 链接到该NPU设备 |
| 板端模型 | 存在 `/usr/share/model/RK3588/mobilenet_v1.rknn` 等示例文件，未执行 |

若采用 NPU，转换工具、RKNN Lite2/C Runtime及驱动版本要进行兼容性验证。可先围绕现有Runtime 2.3.0准备匹配环境，避免在尚无模型验证结果时直接替换现有驱动。仅发现示例模型文件不等于已完成NPU推理验证。

## Python 与工具链

默认解释器为 `/usr/bin/python3`，版本3.10.12，GCC构建版本11.4.0。

| 软件 | 默认Python环境状态 |
|---|---|
| NumPy | 已安装，1.21.5 |
| pandas | 未发现 |
| PyTorch | 未发现 |
| ONNX / ONNX Runtime | 未发现 |
| RKNN Toolkit2 / RKNN Lite2 | 未发现Python模块 |
| Gym / Gymnasium | 未发现 |
| TensorBoard / tqdm | 未发现 |
| pip | `python3 -m pip --version` 返回“No module named pip”；未发现pip/pip3命令 |
| venv | 帮助命令正常返回；未实际创建虚拟环境，尚未验证ensurepip是否可用 |
| gcc / cmake | 存在 |
| g++ | PATH中未发现 |

以上是SSH非交互会话的系统Python检查，不能排除用户手动激活的其他虚拟环境。Python模块探测与版本读取未安装或更新任何包。

纯推理部署可以剥离训练回放、优化器、Gym环境、TensorBoard和无关GUI依赖，按最终选定的推理后端安装最小依赖。不得仅因板上有 `librknnrt.so` 就认定Python RKNN Lite2已安装。

## 网络与外设

| 接口或设备 | 实际状态与含义 |
|---|---|
| eth0 | 板载以太网，`rk_gmac-dwmac`；地址192.168.50.206/24，为当前SSH管理链路 |
| wwan0 | `qmi_wwan` 驱动，对应USB Quectel RM520N-CN；地址10.123.29.234/30 |
| 当前路由选择 | `ip route get 1.1.1.1` 选择wwan0，经10.123.29.233；未据此认定互联网端到端连通已测试 |
| 5G拨号进程 | `quectel-CM` 正在运行；ModemManager未运行，NetworkManager运行中 |
| eth1 | USB RNDIS设备，驱动`rndis_host`；地址192.168.1.206/24；USB描述为Google Android；实际外接设备用途待确认 |
| wlan0 | RTL8723DS SDIO Wi-Fi，地址192.168.150.1/24 |
| wg0 | 已存在的隧道接口，地址10.0.0.4/24，本次未改动 |
| ttyUSB0 | FT232 USB串口适配器 |
| ttyUSB1…4 | 对应Quectel模块的4个USB串口，本次没有辨认或占用AT口 |
| cdc-wdm0 | 存在，权限root独占；普通firefly用户不能直接按当前权限打开该QMI控制节点 |

有多个默认路由，当前路由查询选择5G出口。检查没有调整任何路由或网络管理服务，以保留现有管理与拨号连接。

尚不能仅凭 `eth1` 或FT232的存在，证明它连接了1.4 GHz电台。需要确认实际接线、设备型号及其读取RSS、速率、时延或执行网络选择的接口。

## 与本项目的适配事项

1. 硬件与可用内存足以尝试现有小型Q网络推理；实际延迟尚未测量。
2. 抽取独立推理模块，仅加载在线网络。现有 `DQN_agent` 会分配训练回放，不适合作为最小部署入口。
3. 从231个模型中选择存在且结构、观测语义匹配的checkpoint。当前`use.py`硬编码模型文件缺失。
4. 用真实5G/电台数据替换 `ParameterGenerator.py` 的仿真数据。当前九候选点、54维状态能否在实机获取，需要单独设计。
5. 确认1.4 GHz电台的接口与动作执行方式；网络接口选择与5G基站选择的硬件能力应分别核实。
6. 保留研究目标与已有配置的区别：当前项目代码为1.6/3.5 GHz，尚未形成经过验证的1.4 GHz实机策略。

## 本次验证边界

已验证SSH可达与认证、设备型号、系统资源、NPU驱动/运行库存在及版本、Python依赖情况、网络设备映射和本地路由选择。

未进行模型上传、NPU初始化/推理、CPU推理性能测试、5G空口制式/驻留小区查询、互联网连通测试、电台识别、网络切换、依赖安装或系统更新。

SSH主机公钥指纹：`SHA256:YGej878YoTOys8JiIjWoY1BlI4UeWVoPvzXsbjuObUc`，类型ssh-ed25519；两次检查一致。
