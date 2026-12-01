# 5G / 1.4 GHz 切换实验

本目录新建于2026-10-21。本轮提供通信链路构建、切换与ping测试代码；视频代码按用户最新指示暂不提供。

**206和204分别手动运行的完整命令，以及切换核心函数说明，见[BOARD_COMMANDS.md](BOARD_COMMANDS.md)。**

## 文件入口

| 文件 | 在哪里运行 | 用途 |
|---|---|---|
| `link_control.py` | RK3588 | 检查接口、创建双链路路由租约、选择5G或电台、恢复原路由 |
| `ping_test.py` | RK3588 | 单个持续ping进程，记录逐包RTT、回包间隔和丢包；抓包识别实际ICMP标识 |
| `capture_ping.py` | 双端RK3588 | 只采集ICMP和既有VPN头部，核验eth1、wg0、wwan0实际流量 |
| `run_on_206.py` | **206板** | 在206一键启动整个实验，经管理网SSH协调204；无需Windows或Paramiko |
| `run_switch_test.py` | Windows控制机 | 部署双板、同步发出双端切换命令、运行ping、清理并下载结果 |
| `analyze_ping.py` | Windows控制机 | 逐端/逐阶段核对抓包、原路由恢复和本轮ICMP包间隔 |
| `run_local.ps1` | 本机Windows | 读取本机已有DPAPI凭据，启动上述双板自动测试 |
| `common.py` | 共用 | 固定拓扑、路径与证据工具 |

本目录位于已有项目内，复用上层`network_lab.py`、`overlay_route.py`、`collect_final_state.py`及`analyze_handover.py`。保留目录关系；自动部署会将所需文件一并上传。控制机需要Python3与Paramiko，板端使用现有Python3、iproute2、iputils-ping和sudo，不需要安装训练框架或视频软件。

## 通信链路怎样构建

| 角色 | 管理地址eth0 | 1.4 GHz电台eth1 | 固定业务IP |
|---|---|---|---|
| client | 192.168.50.206 | 192.168.1.206 | 10.0.0.4 |
| peer | 192.168.50.204 | 192.168.1.204 | 10.0.0.2 |

5G路径复用已有wg0，经wwan0和现有WireGuard服务器到达同一业务对端。运行前要求两端5G已拨号、现有WireGuard已互通；本代码不创建新VPN、不重新拨号、不改eth0或默认路由。已有管理IP和电台IP必须与上表一致，不会自动重设地址。

选择电台时只构建这两条对等业务路由：

```text
client: 10.0.0.2/32 via 192.168.1.204 dev eth1 src 10.0.0.4 proto 186 metric 35880
peer:   10.0.0.4/32 via 192.168.1.206 dev eth1 src 10.0.0.2 proto 186 metric 35880
```

切回5G只删除属于本实验的两条路由，业务地址与ping进程不变。路由创建前拒绝覆盖既存精确/32，使用180秒有限租约、独立看护和finally清理。内核不支持ip rule，不使用fwmark/策略路由。电台1.4 GHz频率来自用户确认，脚本不配置其RF参数。

## 在206上直接运行（当前用户入口）

登录206后，以普通`firefly`用户执行以下命令；主入口不加sudo，内部需要权限的命令已使用`sudo -n`：

```bash
cd /home/firefly/5g-ddqn-lab
python3 switching_experiment/run_on_206.py
```

脚本检查本机确为206，然后经eth0管理网连接204。首次连接会提示`firefly@192.168.50.204's password:`，在终端输入204的SSH口令一次；若已有可用SSH密钥则不提示。口令输入不显示，也不保存。脚本核对已确认的SSH主机公钥，只建立本次实验的临时SSH连接。

随后自动同步/核验204代码、两端建立180秒租约、持续ping、执行4次切换、回滚、检查并把两端结果集中到206。默认run-id自动按北京时间生成，例如`board206_20261021_190000`，不需要手填模板日期。

只检查和同步代码，不切换、不ping：

```bash
python3 switching_experiment/run_on_206.py --check-only
```

自定义20次切换，每2秒一次：

```bash
python3 switching_experiment/run_on_206.py --switches 20 --dwell 2 --hz 100
```

结果保存在206的`/home/firefly/5g-ddqn-lab/runs/<实际run-id>/`，终端会打印完整路径。其中`client/`、`peer/`分别为双端原始记录，`summary.json`为汇总。204也保留自己的`runs/<实际run-id>/`。脚本退出码2表示本轮数据/完整性/200 ms检查未全部通过；应查看实际结果，不能当作代码没有运行。

运行不依赖Windows在线，也不在板上安装Paramiko。按Ctrl+C会执行清理；206意外掉电或SSH中断时，由双端独立租约看护到期清理。脚本仍是预设时序切换，没有加入链路故障自动决策或视频代码。

## Windows控制机入口（可选）

在本项目根目录`C:\Users\11547\Desktop\5g`打开PowerShell。每轮换新run-id，不覆盖已有记录。

```powershell
# 4次切换，标称100 Hz，约17秒ping，自动回滚和下载
powershell -NoProfile -File deployment/rk3588/switching_experiment/run_local.ps1 -RunId ping_switch_YYYYMMDD_01

# 20次切换，每2秒一次，标称100 Hz
powershell -NoProfile -File deployment/rk3588/switching_experiment/run_local.ps1 -RunId ping_switch_YYYYMMDD_02 -Switches 20 -Dwell 2 -Hz 100
```

包装器读取项目`.local/rk3588_credentials.md`内已有Windows DPAPI密文，临时传给子进程。换电脑或无该文件时，直接用Python入口交互输入口令：

```powershell
python -B deployment/rk3588/switching_experiment/run_switch_test.py --run-id ping_switch_YYYYMMDD_03 --switches 4 --dwell 3 --hz 100
```

如果只想部署代码，不切换、不运行ping：

```powershell
python -B deployment/rk3588/switching_experiment/run_switch_test.py --run-id deploy_switch_YYYYMMDD_01 --deploy-only
```

远端代码位置为两板`/home/firefly/5g-ddqn-lab/switching_experiment/`。租约/原始结果为项目`runs/<run-id>/`；下载到本机`experiments/new_runs/rk3588/<run-id>/`。原始记录包含配置、代码SHA-256、代码副本、双方路由快照与抓包、逐包ping日志及汇总。原模型不参与此实验。

自动测试顺序：只读核对原wg0路由→部署及哈希比对→双端180秒租约→双端头部采集→client持续ping业务VIP→交替选择radio/5g→finally删除临时路由→等待有限探测结束→检查最终原路由和进程→下载分析。

## 手动运行通信链路代码

先通过上述方式部署。以下都是板端Linux终端命令，不能在Windows终端直接执行。先在两块板分别创建同一run-id的租约。

脚本的完整路径是`/home/firefly/5g-ddqn-lab/switching_experiment/link_control.py`。终端显示`~$`时当前位置是`/home/firefly`，必须先执行下方`cd`，或直接使用脚本完整路径。`manual_switch_YYYYMMDD_01`是模板编号，需要换成实际启动时使用的编号；只有对应`start`创建了租约后才能按该编号`select/reset`。没有临时实验路由时不必为模板编号执行reset。

client（.206）：

```bash
cd /home/firefly/5g-ddqn-lab
python3 switching_experiment/link_control.py status --role client --run-id manual_switch_YYYYMMDD_01
sudo -n python3 switching_experiment/link_control.py start --role client --run-id manual_switch_YYYYMMDD_01 --seconds 180
```

peer（.204）：

```bash
cd /home/firefly/5g-ddqn-lab
python3 switching_experiment/link_control.py status --role peer --run-id manual_switch_YYYYMMDD_01
sudo -n python3 switching_experiment/link_control.py start --role peer --run-id manual_switch_YYYYMMDD_01 --seconds 180
```

切到电台，必须在两端都执行：

```bash
# 在client执行
sudo -n python3 switching_experiment/link_control.py select --role client --run-id manual_switch_YYYYMMDD_01 --mode radio
# 在peer执行
sudo -n python3 switching_experiment/link_control.py select --role peer --run-id manual_switch_YYYYMMDD_01 --mode radio
```

切回5G，两端分别执行相同命令并将`--mode radio`改为`--mode 5g`。手动双端执行有时间差；需要同步受控时序和完整抓包时使用控制机自动入口。

## 单独运行ping包测试

在client另开终端，在60秒持续ping期间从其他终端切换两端路由：

```bash
cd /home/firefly/5g-ddqn-lab
sudo -n python3 switching_experiment/ping_test.py --role client --target business --seconds 60 --hz 100 --output runs/manual_ping_YYYYMMDD_01
```

`business`目标是10.0.0.2、源地址10.0.0.4，ping随上述路由切换，始终为同一进程。板上旧版iputils不支持`-e`指定标识，分析器从双端抓包核验唯一且相同的实际ICMP标识；如果存在多个并发VIP ping流，标记身份不明确并拒绝通过。反向测试用peer角色，目标自动变为10.0.0.4。

只检查电台直连可用性，不切换业务路由：

```bash
sudo -n python3 switching_experiment/ping_test.py --role client --target radio --seconds 20 --hz 10 --output runs/radio_ping_YYYYMMDD_01
```

`radio`目标为192.168.1.204并绑定eth1，只代表电台当前可达，不能当作两路切换完成的证据。输出目录必须是新目录。

## 结果怎么看

```powershell
python -B deployment/rk3588/switching_experiment/analyze_ping.py experiments/new_runs/rk3588/ping_switch_YYYYMMDD_01
```

- `client/ping/ping.log`：原始ping输出，包括超时与汇总。
- `client/ping/replies.jsonl`：逐包序号、RTT和观察时间。
- 双端`icmp_headers.jsonl`：同一ICMP标识的接口、方向、序号与本板单调时间；只记录头部。
- `orchestration.json`、`overlay_lease.json`、`after_reset.json`、`final_state.json`：选路过程、租约和恢复取证。
- `summary.json`：完整性检查、双端包间隔、逐阶段实际接口；`icmp_gaps_below_200ms_this_run`只判定本次受控ICMP观察。

200 ms以双端有效序号进展的最大间隔判断，不减去发包周期。抓包、请求/回包数量、所有切换阶段和回滚检查均须完整；没有证据不记通过。单独ping日志因stdout调度和无回包尾部，不能单凭最大回包间隔下结论。原始间隔计算分别使用每块板自己的单调时钟，不将两板时钟相减。

脚本不包含故障自动检测/主动回退策略，租约看护只负责清理。一次短测通过不能证明USB掉线时、移动环境或其他负载下持续小于200 ms。既往已有电台USB/RNDIS间歇掉线记录，失败试验同样保留。

## 结束和恢复

手动实验结束时，即使ping失败也应在两端执行：

```bash
# client终端
sudo -n python3 switching_experiment/link_control.py reset --role client --run-id manual_switch_YYYYMMDD_01
# peer终端
sudo -n python3 switching_experiment/link_control.py reset --role peer --run-id manual_switch_YYYYMMDD_01
```

确认业务VIP恢复wg0，proto186/metric35880实验路由消失，管理eth0可用。不得flush路由表或停止WireGuard、拨号/NetworkManager。自动入口异常后仍执行finally；控制机失联则由各板独立租约看护到期清理。不要在租约仍活动时启动另一轮。
