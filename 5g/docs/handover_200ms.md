# 5G / 1.4 GHz 切换小于200 ms的验收

更新：2026-10-21。用户明确先验证链路切换，后续补充无人机业务类型与码率。本阶段采用固定socket的小UDP流，不把通过链路测试写成视频回传验收通过。

## 目标和实现

沿用已验证的双RK3588拓扑：两端业务IP保持10.0.0.4与10.0.0.2，5G路径为现有wg0/wwan0，经既有WireGuard服务器；1.4 GHz电台路径为eth1上的双端对等VIP /32临时路由。详细地址见[rk3588_deployment.md](rk3588_deployment.md)。

两路提前保持连接，切换只选择已可用的数据路径。5G注册、拨号、VPN重新建链、电台USB重新枚举都不能作为200 ms内必然能完成的步骤。当前没有修改默认路由、管理eth0、现有wg0配置或系统服务；内核不支持策略路由，因此不使用未生效的fwmark/ip rule。

控制序列通过管理网SSH同时向两端发出路由选择指令，双端执行不原子。本模式验证受控路径切换，不含故障检测、自动策略决策的时间。后续自动故障切换须在板端实现独立双路健康观测和快速回退，再计入“故障发生→检测→决策→执行→有效数据恢复”的全过程。当前租约看护负责最终清理，不是200 ms快速故障检测器。

## 指标口径

- 严格小于200 ms，等于200 ms也不达标。按全部切换中的最大值判断，平均值不能替代最大值。
- 接收端：peer进程收到的有效UDP包，要求序号推进；客户端：同socket收到有效回包并推进序号。重复包、落后的乱序包不用于掩盖中断。
- 使用每块板自己的monotonic时钟计算数据间隔和该板切换窗口，禁止将两板monotonic值相减。原始墙钟时间用于同一台板的接口抓包阶段证据。
- 切换窗口覆盖本板选择函数进入前0.5秒到验证完成后0.5秒；保留跨窗口边界的完整包间隔，并检查全流最大间隔。这个保守指标包含发包周期与抖动，不减去标称10 ms周期。
- 探测配置100 Hz，实测发包速率要求至少80 Hz、最大实测发送间隔小于50 ms；不满足则不能通过精度门槛。Windows本地回环的计时粒度不用于代替板上采样精度。
- 20次交替切换，即5G→电台10次、电台→5G10次，间隔2秒，持续46秒；两端共40个切换观测窗口。每个选路阶段还须有预期eth1或wg0上的入站业务头部，双端须有wwan0封装证据。
- 记录必须完整并覆盖切换前后，全流首末包需收到。尾部断流保留缺失/下界，不能因后面没有回包而从max统计中消失。
- 任意实测间隔达到200 ms判FAIL；证据不完整或精度不够判NOT_VALIDATED；全部门槛通过才判PASS。FAIL/NOT_VALIDATED均返回退出码2。

这是小包链路连续性验证，不是单向网络时延、视频解码/显示冻结时长、吞吐容量或可靠性保证。后续需明确无人机回传方向、协议、码率、包长、队列及编码缓冲，在真实业务负载下再验收。射频频率仍是用户确认；旧54维/9动作DDQN不驱动本测试。

## 运行和恢复

从项目根目录运行，run-id必须使用新编号：

```powershell
python -B -m unittest discover -s deployment/rk3588/tests -v
python -B deployment/rk3588/run_experiment.py --run-id handover_YYYYMMDD_unique --handover-200ms
python -B deployment/rk3588/analyze_handover.py experiments/new_runs/rk3588/handover_YYYYMMDD_unique
python -B deployment/rk3588/analyze_run.py experiments/new_runs/rk3588/handover_YYYYMMDD_unique
```

SSH口令可交互输入或由临时环境变量`RK3588_SSH_PASSWORD`提供。用户授权在MD记住凭据后，已在本机`.local/rk3588_credentials.md`保存Windows DPAPI密文；用户名firefly。`.local/`已排除版本跟踪，部署清单不会上传该文件。当前Windows账号可使用下列包装器读取，其他机器需重新交互输入口令：

```powershell
powershell -NoProfile -File deployment/rk3588/run_with_local_credentials.ps1 -RunId handover_YYYYMMDD_unique -Handover200ms
```

每次实验使用150秒独立路由租约和finally清理。出错后保留已经产生的日志；有限时长的服务端/采集可能仍在结束过程中，60秒后可仅补采集，不改变路由：

```powershell
python -B deployment/rk3588/run_experiment.py --run-id handover_YYYYMMDD_unique --collect-only
```

详细手工reset命令见部署方案。只能删除本实验proto186/metric35880的业务对端/32路由，禁止flush或重建整个路由表。`after_reset.json`为回滚当时快照，`final_state.json`为程序全部结束后的检查；电台掉线会暂时撤走其原有连接路由，两个时刻必须分别记录，不能改写原快照。

## 证据入口

新run位于`experiments/new_runs/rk3588/`，远端为`/home/firefly/5g-ddqn-lab/runs/<run_id>/`。保存代码和模型哈希、部署运行时源码副本、配置、接口/路由前后快照、客户端逐包日志、接收端逐包日志、双端IP/UDP头部、控制事件及`handover_acceptance.json`。分析器更新时另存分析源码与哈希，不替换当时部署快照。

- `handover_20261021_01`：首轮高频试验，因peer电台USB断开中止，不达标。故障记录及恢复状态必须保留。
- `stability_20261021_01`：不改路由的双端连续ping，各200/200收到，约20秒，期间无新增内核记录；说明该观察窗口内恢复可用，不能排除间歇故障。
- 后续完整试验结果及最新结论见根目录`agent.md`，失败试验不能从验收集合中移除。
