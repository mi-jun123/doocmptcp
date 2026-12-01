# 205 RM520N-CN 自动拨号修复 v1

仅用于此次实测的192.168.50.205。厂商程序及APN不改；部署记录见`experiments/new_runs/rk3588/cellular205_repair_20261028_01/`。

已部署配置目前由`/etc/rm520n205/activation-approved`不存在这一条件锁住，未启动拨号、未enable服务、未重启。udev模拟会建立别名，但不等于实际服务自动启动成功。

## 四处配置修复

- 77-dongle.rules仅注释原RM520N的ttyUSB2匹配一行，其余设备规则保留。这样RM520N不会再进入原脚本停止ModemManager的路径。
- 新78-rm520n205.rules按实际2c7c:0801、RM520N-CN产品名、02/04接口和qmi_wwan驱动匹配AT/QMI；QMI事件向systemd请求ec20。
- 新/etc/systemd/system/ec20.service覆盖厂商单元的错误依赖；BindsTo稳定QMI别名，RestartSec45秒、10分钟最多3次启动，KillMode=control-group。原/lib/systemd/system/ec20.service未改。
- 新rm520n205-dial.py每次启动重新通过sysfs确认AT/QMI/net的USB归属、唯一性及控制口空闲。传入真实接口给原quectel-CM的-i参数，不传-s，不强改APN或USB模式。若已存在拨号程序/ModemManager则拒绝竞争。

## 待用户批准的下一阶段

原quectel-CM和原DHCP脚本含添加默认路由及更新DNS的逻辑。这套修复目前没有隔离这些行为。启动可能新增wwan1默认路由并改变系统公网出口和解析器，不能将“SSH走eth0”当成这些影响不存在。

下一步应先向用户说明并取得明确许可。若用户要求继续严格保持默认路由和DNS，则先补充并验证隔离措施，再请求启动；不能直接创建许可标记或运行quectel-CM。用户允许启动后仍须先保存新的路由/DNS/地址和SSH回程快照；测试初次只启动一次，临时禁用自动重试、设置有限运行期并配置独立清理，不盲目多次重拨。只对本次RM520N节点重放udev事件，不触发全系统设备事件。

实际拨号的目标是确认profile1上下文、QMI数据会话、模块/主机IP及指定目标可达；APN未知不得猜改。专网卡必须由用户提供或已有配置明确实际目标，不能只据公网Ping判失败。永久自动启用、热拔插和重启验收与本次静态验证分开记账；设备重启须另获许可。

## 静态复核

```bash
sudo systemd-analyze verify /etc/systemd/system/ec20.service
sudo python3 /usr/local/libexec/rm520n205-dial.py --check
systemctl show ec20 -p ActiveState -p UnitFileState -p MainPID -p BindsTo
readlink -f /dev/rm520n-at /dev/rm520n-qmi
ip -br addr
ip -4 route
```

当前备份和部署SHA位于`/home/firefly/5g-ddqn-lab/runs/cellular205_repair_20261028_01/`。本地run目录也保存原配置副本、逐文件diff和SSH原始输出。

## 撤销尚未激活的配置

```bash
sudo python3 /home/firefly/5g-ddqn-lab/runs/cellular205_repair_20261028_01/rollback_staged.py
```

该脚本先拒绝活动服务或已创建的许可标记，并要求当前文件SHA仍等于本次部署值，再恢复77规则、移除三份新增配置并重载定义，不停止或启动服务。不会删除日志/备份。已激活后的撤销必须先检查现场及取得停止本服务的许可；不要用该入口硬撤活动拨号，不清空路由/防火墙或修改其他设备。

`build_stage.py`生成的是本轮一次性、哈希保护的部署脚本，不可原目录重跑。`run_step.ps1`临时解密既有本机DPAPI凭据给固定指纹SSH传输；不保存明文口令。复用远程传输文件名ssh_readonly.py不代表传入脚本只读，本轮04_stage.py包含已授权的配置写入，其他检查源见各步骤。
