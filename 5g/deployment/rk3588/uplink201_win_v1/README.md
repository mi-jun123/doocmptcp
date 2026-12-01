# 201 eth0 经 Windows 公网上传

这个独立入口运行现有 TC03 配置。B 和 C 的电台流走 `206 → 1.4 GHz → 201 eth1 → 201 eth0 → Windows 192.168.50.1 → Windows 公网出口 → 49.235.168.27:35943`。A 和 C 的 206 直连 5G 流继续使用 206 自己的公网出口。

201 为云端添加带运行编号标记的临时 `/32` 路由，下一跳为 `192.168.50.1`。201 的 SNAT 仅匹配 `192.168.2.206 → 49.235.168.27:35943/TCP` 的 eth0 出流。Windows 对 `192.168.50.201/32` 配置临时 WinNAT，外部地址取 Windows 到云端的实际选路结果。路由和 NAT 处理 IP 包，TCP/MPTCP 的连接端点为 206 和云端。[New-NetNat](https://learn.microsoft.com/en-us/powershell/module/netnat/new-netnat)

以同一 Windows 用户打开**管理员 PowerShell**，从项目根目录执行。先用独立编号保存只读检查，正式测试另用新编号。

```powershell
$inspectId = 'win201_inspect_' + (Get-Date -Format yyyyMMdd_HHmmss)
powershell -NoProfile -File deployment/rk3588/uplink201_win_v1/run_local.ps1 -Action Inspect -RunId $inspectId

$runId = 'win201_abc_' + (Get-Date -Format yyyyMMdd_HHmmss)
powershell -NoProfile -File deployment/rk3588/uplink201_win_v1/run_local.ps1 -Action Run -RunId $runId
```

`Run` 使用 `tc03_cloud_v1/profiles/01_auto_buffer.json` 执行一组 ABC。可用 `-ConfigPath` 指定包含电台模式的兼容 TC03 配置。检查要求 Windows 具备独立公网出口、有线口使用 `192.168.50.1/24`，且 WinNAT 与 ICS 可供本次独占。201 上如有到云端的既有精确路由、套接字或同址 WireGuard 端点，脚本会停止。Windows 以接口为单位临时启用 IPv4 转发，结束时还原记录中的原值。[Windows NAT 网络](https://learn.microsoft.com/virtualization/hyper-v-on-windows/user-guide/setup-nat-network) · [Set-NetIPInterface](https://learn.microsoft.com/en-us/powershell/module/nettcpip/set-netipinterface)

Windows 已配置可用的公网转发时，可在普通 PowerShell 中使用 `-UseExistingWindowsForwarding`。脚本借用现有转发，先在 201 绑定 `eth0` 连接同一云端的 TCP 443 并读取 SSH 握手，再运行 ABC。探测失败会释放板端路径并退出。运行后分别核对 B、C 在 201 的电台入流与 `eth0` 出流的匹配载荷。

```powershell
$runId = 'win201_shared_abc_' + (Get-Date -Format yyyyMMdd_HHmmss)
powershell -NoProfile -File deployment/rk3588/uplink201_win_v1/run_local.ps1 -Action Run -RunId $runId -UseExistingWindowsForwarding
```

每组结果保存到 `experiments/new_runs/rk3588/<RunId>/`。`windows_uplink/` 记录 Windows NAT 会话或现有转发探测、201 出接口及回滚结果。`collect_*/analysis/summary.json` 提供云端吞吐和转发核验状态。201、206 和临时 WinNAT 各有 540 秒租约，正常结束时立即释放。异常结束或 Windows 重启后，用同一实验编号执行恢复。临时 WinNAT 的恢复需要管理员窗口。

```powershell
powershell -NoProfile -File deployment/rk3588/uplink201_win_v1/run_local.ps1 -Action Restore -RunId $runId
```

2026-11-05 管理员预检发现 Windows 连接共享处于运行状态。使用现有转发完成了 `eth0` 的 ABC 实测，随后切回 201 蜂窝出口复测。两种出口的 B、C 载荷均有抓包证据。独立 WinNAT 分支停在预检。[双出口实测](../../../experiments/new_runs/rk3588/uplink_switch_20261105_170008/RESULTS.md)
