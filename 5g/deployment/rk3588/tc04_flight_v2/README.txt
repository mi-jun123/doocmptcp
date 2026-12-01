TC04 切换候选新版 tc04_flight_v2 —— 入口、逻辑位置与跨对话移交
更新：2026-11-24。项目根目录：C:\Users\11547\Desktop\5g

一、当前状态
已完成本机代码、30项新检查、13项历史回归、原始90米日志的影子回放。
本机UDP两方向的软件断链、自主换路、原会话目标连续5包、复位均已跑通。
Windows monotonic时钟分辨率约15.625ms，使本机误差区间跨过500ms，原报告保留LOCAL_INTEGRATION_FAILED/UNCERTAIN_AT_500MS。
local_validation.json只确认functional_checks_passed=true，不宣称时延验收通过。
没有向206/201部署新版、没有实网测试。2026-11-26面板已支持选择经典版/进阶版（候选），新移植包包含本版；历史ZIP和旧轮次未改。
这是切换时延实验，不是吞吐率测速。聚合ABC吞吐仍使用现有整轮回传面板和TC03入口。

二、代码修改在哪里
全部新代码位于 deployment/rk3588/tc04_flight_v2/，原tc04_flight_v1、tc04_v3及冻结实验数据未改。

health_policy.py（新建，核心）
  PolicyConfig：候选参数、范围和参数关系校验。
  AckLedger.sent/prune/acknowledge：每次循环按时间过期，不再等pending超过2000才清理；
    保留有界历史元数据用于识别20秒内的迟到/重复回复，历史记录不能使链路变健康。
  RollingHealth.observe：只有匹配且RTT在门限内的ACK更新frontier，原发送时刻作为新鲜度依据。
  RollingHealth.snapshot：分别给出历史回复、近期可达、可切入、健康状态；
    以滚动窗口中的不同新探测确认计数和原发送跨度取代故障回退时固定连续500ms。
    短缺口不清空整个窗口；窗口老化或新鲜度失效后资格仍会消失，不会保留虚假的可用状态。
  SwitchPolicy.choose：源路确认超时且备用fast_ready时紧急回退，紧急回退绕过驻留；
    可选健康回切需500ms稳定及1500ms驻留，auto_return_preferred默认false（不新增主动抢回）。

endpoint.py（由v1复制后修改，板端真正运行的程序）
  run初始化、send、接收ACK分支、健康计算、选路及心跳周期已接入health_policy。
  原matched表示能否关联发送元数据；control_accepted才表示此ACK进入健康判据，不能混淆。
  新ACK字段：match_status、health_result、original_send_ns、rtt_ms、control_accepted。
  新health_state记录：state/alive/fresh/fast_ready/return_ready、frontier、age、确认数量与跨度。
  switch记录保存policy_version、policy_reason及两路健康快照。
  可选正常回切标记R001等及return_begin，按POLICY_RETURN分开，不冒充自然故障。
  原自然失联判定、软件断链生效边界、首包/连续5包、编号会话、双路业务套接字及管理链路保持原口径。

profiles/rolling_20ms.json、profiles/rolling_10ms.json（新建）
  修改候选参数只编辑配置；prepare后冻结到client_config.json/peer_config.json。
  已经prepare的轮次不能通过编辑配置改变参数，必须另建轮次。

air.py（由v1复制后修改）
  experiment_config冻结候选参数与policy_version；controller支持software和natural。
  新发布目录为 /home/firefly/5g-ddqn-lab/tc04_flight_v2/releases/<run_id>/。
  prepare会部署新版endpoint、health_policy、policy_analysis等并核对SHA-256，但不会开始发业务。
  arm仅设置有限看护，start才触发采集。管理仍PC→201→206，WG优先，电台备用。

run_trial.py + run_trial.ps1（新建，今后自动切换测试的总入口）
  自动prepare→arm→start→有限轮询status→回收→检查分析结果。
  部分arm失败也只取消本轮；不全局杀进程、不改路由、不重拨5G。
  software使用air.controller的原受控采集/日常CSV导出路径。
  natural使用flight_tools压缩回收；collection_completed.json指向完整数据目录。

run_local.ps1（由v1复制后修改）
  分步控制入口，增加software模式及PolicyConfig参数。
  自然模式用 -ObserveSeconds，范围8–1200秒。软件中断用 -SoftwareSeconds，范围23–1200秒，默认26秒。两个参数也适用于run_trial.ps1。
flight_tools.py/ps1（复制，Python元数据和版本门控修改）
  自然飞行的watch/monitor/collect/flush，保留单板压缩包及逐文件SHA校验。
report.py + policy_analysis.py（前者小改、后者新建）
  原t0、t1、因果测时区间、目标连续5包和500ms判据不变，额外写analysis/policy_analysis.json。
  使用prepare时冻结的policy_analysis.py，不随本机后续编辑漂移。
access.py、board_agent.py、capture.py、natural.py、wire.py
  来源为v1，historical_sources.json保留复制前SHA-256。board_agent.py按冻结时长加5秒安排抓包。
  抓包仍不含ARP，未在本次实现网络队列、ARP或蜂窝底层修复。

三、与历史版本的区别
历史：health_v2.py的Health按450ms年龄算alive，恢复备用需连续500ms；短失效重置good_since。
新版：450ms主路故障判定基线保留，新增RTT合格门限和业务新鲜度，备用用滚动资格。
历史：pending条目过多后才批量清理，迟到ACK原因不够明确。
新版：控制匹配过期后不接纳，另保留诊断元数据；过期/重复/未知/容量淘汰分别记录。
历史：同一ready用于回退，未单独实现可选健康回切策略。
新版：fast_ready服务紧急回退，return_ready及驻留服务可选正常回切，后者默认关闭。
注意：新版150ms RTT门限比历史450ms资格约束更严格，可能拒绝原本能切入但高时延的路径。
  因此这是候选策略，不应当只看缩短了多少资格等待；需要同时统计不切入、抖动和误判。
  原90米N006在这个候选门限下依然不合格，未把它伪造成更快恢复。

四、候选默认值（未实网调参）
failure_timeout_ms=450：主路故障判定基线保留；不是已实现200ms总恢复。
rtt_limit_ms=150：进入健康/资格样本的最大ACK RTT。
service_fresh_ms=180：业务切入时最新有效确认的原发送时间年龄上限。
confirmation_window_ms=150：滚动窗口按有效ACK接收时刻筛选。
min_confirmations=3：至少3个不同(kind,seq)的有效确认。
min_send_span_ms=20：这些报文原发送时刻跨度至少20ms，避免同一批瞬时发送计满资格。
return_stable_ms=500、min_dwell_ms=1500：仅用于可选健康回切，不阻止主路硬故障回退。
heartbeat_period_ms=20或10；auto_return_preferred=false；preferred_path=0（5G）。
健康状态为historical_reply不代表当前可用；alive也不等于fast_ready。
如按正常RTT调参，仍须保持配置校验及业务上限，不能放宽到数秒掩盖故障。

五、今后在电脑PowerShell运行什么
先进入项目根目录。凭据继续使用已有环境变量或本机凭据机制，勿把口令写进代码/命令说明。

1. 自动软件中断短测（真正部署并启动206→201、双向故障回退）
  Set-Location 'C:\Users\11547\Desktop\5g'
  $env:RK3588_SSH_ENTRY='201'
  & .\deployment\rk3588\tc04_flight_v2\run_trial.ps1 -Mode software

默认自动生成tc04_roll_yyyyMMdd_HHmmss编号；无需手工填日期。端点最多26秒，加部署/采集/回收时间。
双路必须就绪才注入故障；首次从5G→电台，复位后电台→5G。只屏蔽当时206业务通道，不动网卡或拨号。

2. 同样短测10ms心跳，与20ms分别建新轮次
  & .\deployment\rk3588\tc04_flight_v2\run_trial.ps1 -Mode software -PolicyConfig .\deployment\rk3588\tc04_flight_v2\profiles\rolling_10ms.json

3. 自然观察60秒（不主动中断链路）
  & .\deployment\rk3588\tc04_flight_v2\run_trial.ps1 -Mode natural -ObserveSeconds 60 -InitialPath 5g

自动入口会立即部署并开始，不适合需要等待起飞指令的场景。飞行时按下面分步prepare/arm/start。

4. 起飞前分步准备/开始/降落回收
  $run='tc04_roll_flight_'+(Get-Date -Format 'yyyyMMdd_HHmmss')
  & .\deployment\rk3588\tc04_flight_v2\run_local.ps1 -Action prepare -RunId $run -Mode natural -ObserveSeconds 600
  & .\deployment\rk3588\tc04_flight_v2\run_local.ps1 -Action arm -RunId $run
  # 确认起飞时再执行start
  & .\deployment\rk3588\tc04_flight_v2\run_local.ps1 -Action start -RunId $run
  # 降落后提前结束；如已自然结束则先status
  & .\deployment\rk3588\tc04_flight_v2\run_local.ps1 -Action cancel -RunId $run
  & .\deployment\rk3588\tc04_flight_v2\run_local.ps1 -Action status -RunId $run
  # 两端已终止后回收
  & .\deployment\rk3588\tc04_flight_v2\flight_tools.ps1 -Action collect -RunId $run

software若需补回收：run_local.ps1 -Action collect -RunId <同一编号>。
natural若需补回收：flight_tools.ps1 -Action collect -RunId <同一编号>。
同一编号勿重启试验；重新测试用新编号。2026-11-26起面板已接入v2：切换页先新建轮次，再选进阶版（候选），准备后锁定。经典版轮次继续走原入口，不能通过更改下拉选择升级已准备轮次。

六、数据保存到哪里
  本机 experiments/new_runs/rk3588/<run_id>/。
  plan.json：发布位置、payload哈希、模式和版本。
  client_config.json/peer_config.json：本轮实际冻结参数。
  payload/：本轮冻结代码。
  collection_completed.json：回收数据的dataset相对位置。
  dataset/raw/client/events.jsonl、raw/peer/events.jsonl：双端原始节点及ACK。
  dataset/capture/client和peer：双端抓包。
  dataset/analysis/events.csv、timeline.csv：软件断链生效到首包等原口径结果。
  dataset/analysis/natural_events.csv、natural_nodes.csv：自然判定到首包等原口径结果。
  dataset/analysis/policy_analysis.json：新版判据状态、ACK过期原因、紧急回退及可选回切。
  软件自动入口继续调用既有csv_records集成，日常CSV保存机制不改。
  206/201板端原始数据仍在 /home/firefly/5g-ddqn-lab/runs/<run_id>/。

七、离线检查和回放（不会部署）
  python -X utf8 -B -m unittest discover -s deployment/rk3588/tc04_flight_v2 -p 'test_*.py'
  python -X utf8 -B deployment/rk3588/tc04_flight_v2/local_check.py
  python -X utf8 -B deployment/rk3588/tc04_flight_v2/replay_policy.py --sender-log <206原始events.jsonl> --events-file <processed_events.json> --output <新结果目录>
replay当前针对90米既有事件结构；是固定历史发送路径下的影子资格采样，不执行反事实换路。
影子候选时刻不是实际新策略动作、目标首包或改善后的切换时延。

八、可直接转交其他对话的说明
请从deployment/rk3588/tc04_flight_v2/README.txt和agent.md最新条目继续。
本次只新建独立v2：核心判据在health_policy.py，真正板端调用在endpoint.py；
配置在profiles/rolling_20ms.json和rolling_10ms.json；自动实网入口为run_trial.ps1。
历史tc04_flight_v1、tc04_v3、原报告和飞行原始记录没有改；本机新版面板可选择v2，新移植包rk3588_windows_20261126_switch_methods.zip包含两种方法。
v2尚未部署，首次真实运行要用新编号，验证150ms RTT候选门限是否合适，并同时检查误判/抖动。
450ms检测基线尚未缩短，不能宣称实现实际断链后200ms恢复；ARP、无线、WG底层问题未修复。
验证证据位于experiments/new_runs/rk3588/rolling_health_v2_20261124/。
