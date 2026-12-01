# 206 / 204 手动切换指令与代码逻辑

所有命令在RK3588的Linux终端运行。206是client，204是peer。两端项目目录均为`/home/firefly/5g-ddqn-lab`。两端需要分别执行选路命令，业务源/目的始终为10.0.0.4和10.0.0.2。

本例实验编号为`manual_switch_20261021_10`，两端必须一致。每轮使用新的编号；如果已经用过，把全部命令中的末尾10一起改成11等新编号。不要把YYYYMMDD模板原样当作已经存在的实验。

## 1. 两端分别启动租约

在206的终端A：

```bash
cd /home/firefly/5g-ddqn-lab
sudo -n python3 switching_experiment/link_control.py start --role client --run-id manual_switch_20261021_10 --seconds 300
```

在204的终端A：

```bash
cd /home/firefly/5g-ddqn-lab
sudo -n python3 switching_experiment/link_control.py start --role peer --run-id manual_switch_20261021_10 --seconds 300
```

start只建立租约、保存原始路由并启动独立回滚看护，初始业务沿原有5G/wg0路径。两端start都返回成功后再继续。租约最多300秒，超时会自动清理；若已过期，使用新编号重新开始。

## 2. 206另开终端B，启动持续ping

```bash
cd /home/firefly/5g-ddqn-lab
sudo -n python3 switching_experiment/ping_test.py --role client --target business --seconds 120 --hz 20 --output "runs/manual_ping_$(date +%Y%m%d_%H%M%S)"
```

它持续ping同一业务目标10.0.0.2，源IP为10.0.0.4。输出目录自动带时间，不覆盖旧记录。结束后在终端打印汇总；目录中的`ping.log`、`replies.jsonl`、`summary.json`分别保存原始输出、逐包和汇总。每秒20包是方便手动观察的示例配置，标称间隔50 ms，不代表200 ms精细验收完成。

如果只需要先在屏幕实时观察，可使用系统ping作为另一种方式；不要与上述脚本同时运行，以免自动抓包分析遇到多个ICMP身份：

```bash
sudo -n ping -n -I 10.0.0.4 -i 0.1 10.0.0.2
```

实时ping用Ctrl+C结束；它不会自动保存本项目的完整实验记录。需要保存原始数据时使用上面的ping_test.py。

## 3. 保持ping运行，两端切到1.4 GHz电台

回到206终端A：

```bash
sudo -n python3 switching_experiment/link_control.py select --role client --run-id manual_switch_20261021_10 --mode radio
ip route get 10.0.0.2
```

204终端A：

```bash
sudo -n python3 switching_experiment/link_control.py select --role peer --run-id manual_switch_20261021_10 --mode radio
ip route get 10.0.0.4
```

路由应显示`dev eth1`，且源地址仍为各自业务VIP。两端命令之间存在手动操作时间差，其间丢包不能直接当作自动切换时延。不要在只执行了一端时就认定完成双向切换。

## 4. 两端切回5G

206终端A：

```bash
sudo -n python3 switching_experiment/link_control.py select --role client --run-id manual_switch_20261021_10 --mode 5g
ip route get 10.0.0.2
```

204终端A：

```bash
sudo -n python3 switching_experiment/link_control.py select --role peer --run-id manual_switch_20261021_10 --mode 5g
ip route get 10.0.0.4
```

两端业务路由应恢复显示`dev wg0`。可在租约仍有效期间重复步骤3和4。

## 5. 实验结束，两端恢复和检查

206终端A：

```bash
sudo -n python3 switching_experiment/link_control.py reset --role client --run-id manual_switch_20261021_10
ip route get 10.0.0.2
ip -j route show proto 186 metric 35880
```

204终端A：

```bash
sudo -n python3 switching_experiment/link_control.py reset --role peer --run-id manual_switch_20261021_10
ip route get 10.0.0.4
ip -j route show proto 186 metric 35880
```

业务路由应为wg0，最后一条命令应输出`[]`。reset输出检查`owned_route_absent`、`main_routes_restored`、`management_route_unchanged`。没有对应start租约时，不应直接对不存在编号执行reset。禁止flush路由表或停止管理网、VPN及拨号服务。

## 核心逻辑在哪里

项目根目录下：

| 文件 / 函数 | 职责 |
|---|---|
| `switching_experiment/link_control.py`的`execute()` | 解析start/select/reset并调用真正的路由执行层 |
| `overlay_route.py`的`ROLES` | 两端管理地址、固定业务VIP、电台对端地址 |
| `overlay_route.py`的`verify_role()` | 确认板卡角色及接口地址，防止在错误设备执行 |
| `overlay_route.py`的`start()` | 拒绝覆盖既存精确/32，保存原路由，建立有限租约与独立看护 |
| `overlay_route.py`的`select()` | 核心切换：radio添加带标记对端/32；5g仅删除本实验路由；随后核验实际出口 |
| `overlay_route.py`的`reset()`、`watchdog()` | 主动恢复和租约到期恢复，并保存检查结果 |
| `network_lab.py`的`owned_routes()`、`cleanup()` | 按proto186/metric35880识别和删除本实验路由 |
| `switching_experiment/ping_test.py`的`build_command()`、`run()` | 构造并保持一个ping进程，记录原始回包、RTT和结果 |

在206或204查看源码：

```bash
cd /home/firefly/5g-ddqn-lab
less switching_experiment/link_control.py
less overlay_route.py
less switching_experiment/ping_test.py
```

less按q退出。也可直接用`cat`替换less。

radio实际增加：

```text
206: 10.0.0.2/32 via 192.168.1.204 dev eth1 src 10.0.0.4 proto 186 metric 35880
204: 10.0.0.4/32 via 192.168.1.206 dev eth1 src 10.0.0.2 proto 186 metric 35880
```

5g删除这两条实验路由，恢复既有wg0路径。代码不重新拨号，不切换管理eth0，不变更默认路由或wg0配置。本层为手动/预设时序路由执行，不是DDQN决策，也不是链路故障自动检测策略。
