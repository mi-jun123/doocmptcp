# 独立双TCP并发容量诊断 v1

用于206自身5G与电台经201回传，同时到同一云端的两条普通TCP连接诊断。每socket显式rmptcp、绑定实际源接口；云端共同10秒预热后60秒计量，原视频与16384字节编号CRC帧，保持原发送缓冲请求。不是同会话MPTCP聚合测试，不写原4张日常聚合/切换CSV。

真实结果见[本轮报告](../../../experiments/new_runs/rk3588/parallel_tcp_20261103_170355/RESULTS.md)：14.857011＋2.311236＝17.168247Mbps，完整回收和网络恢复通过。初次回环失败单独封存，实网只运行一组。

control.py/run_local.ps1当前冻结本轮唯一编号；结果目录已存在时拒绝启动，不能原样重跑覆盖记录。后续运行需另建唯一编号，并同步control/progress/verify引用与配置，保留300秒租约、120秒Guard看护、前后快照和finally收尾。凭据只通过既有本机保护文件/环境载入，不记录明文。

verify.py只离线重算该轮原始帧及结果；progress.py只读该轮运行状态。test_parallel.py在Windows跳过Linux真实TCP接口测试，在206上已完成两项检查。原common/native/monitor/guard/path_lease依赖从tc03_v1_3冻结复制到三端新release，不覆盖旧部署。当前无运行任务或恢复待办。
