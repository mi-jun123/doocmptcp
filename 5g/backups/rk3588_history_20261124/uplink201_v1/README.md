# 201自身5G到同云端诊断

当前冻结run uplink201_20261103_172227：201本机一条普通TCP、显式rmptcp、绑定wwan0，到49.235.168.27:35943，原视频/缓冲请求/16384字节载荷/不限速/10秒预热＋60秒正式窗口。原双独立连接工具保留，新框架显式flows=['5g']，兼容测试覆盖单/双连接。

实测[报告](../../../experiments/new_runs/rk3588/uplink201_20261103_172227/RESULTS.md)：云端14.968422Mbps，201 TX15.620682Mbps，RTT中位124.742ms，TCP重传0。原始帧/接口、代码媒体SHA、两端恢复核验通过，无运行任务。

正式业务不经过电台；准备阶段从206只读复制同源视频到201本轮独立runs目录并双端校验SHA。没有改路由/NAT/默认CC或编译内核，201默认cubic保持，rmptcp只用于测试socket。Guard仅限制本次目的/32及端口，有120秒看护及finally清理。

run_local.ps1支持run/progress/preflight，verify.py离线复核；入口当前冻结本轮编号，目录存在拒绝重跑，后续须新编号及配置。不写日常MPTCP/切换CSV，独立uplink201_result.csv保留诊断结果。PC的节点盘点STATE复用parallel_tcp_v1，只读，不触发旧控制器main。
