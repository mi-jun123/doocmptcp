# RK3588 双网络实验运行目录

本目录为板端运行副本，不是完整训练源码仓库。完整项目在控制主机 `C:\Users\11547\Desktop\5g`，部署说明与交接状态见该项目的 `docs/rk3588_deployment.md`、`AGENTS.md`、`agent.md`。

本机运行文件：`inference.py`、`network_lab.py`、`overlay_route.py`、`udp_probe.py`、`capture_headers.py`，在线模型位于 `models/`。输出位于 `runs/<run_id>/`。

拓扑与输入审计见 `docs/network_topology.md`、`docs/dqn_input_availability.md`；54维机器清单为 `docs/dqn_input_availability.json`。新增只读工具 `inspect_observability.py`、`query_modem.py` 已在双板执行；取证在 `runs/topology_20261021_01/`。17:39两端均驻留NR5G-SA/n41，GNSS未开启；宸芯6771的RF采集接口仍待确认。不要把读到的5G RSRP直接改名为旧RSS。

`pilot_20261021_05` 是已完成的受控切换试验；`watchdog_20261021_01` 是30秒租约独立到期回滚试验。旧54维/9动作DDQN仅完成CPU推理测试，没有控制本次网络切换。

结束后路由应恢复wg0，eth0管理网和默认路由保持原状。若需恢复，只清理本实验精确业务对端/32、proto186、metric35880的路由；优先运行对应run的 `overlay_route.py reset`，不要flush路由表。

没有设置开机自启或常驻服务，探测、回显和头部采集均有有限时长。最终检查确认无实验进程残留。本目录不保存SSH口令。
