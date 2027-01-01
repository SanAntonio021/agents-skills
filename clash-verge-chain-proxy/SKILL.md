---
name: clash-verge-chain-proxy
description: >
  在 Windows 上自动处理 Clash Verge Rev / Mihomo 的代理配置、链式代理、TUN、系统网络共享和局域网接入。遇到
  Clash Verge、Mihomo、dialer-proxy、前置节点、良心云/Flower/Nov 这类多订阅链式代理、AI
  站点分流、fallback 健康探测、url-test 延迟优先、tolerance 防抖、定时测速仍提前重测或切换、
  自动故障转移、订阅重导入后配置丢失、节点或分组在 UI 不显示、Shadowrocket/小火箭完整配置
  导入与配置 URL/二维码分享、
  增强文件没有生效、生成脚本覆盖增强组、需要确认日志里真实走哪条链、Edge/Google 搜索位置来源与
  代理出口联合验收，Edge/Chrome 扩展修复后很快又
  显示损坏、扩展商店更新异常、Windows 双网卡或临时手机共享、iPhone/iPad 与电脑同 Wi-Fi 并通过 Mihomo
  HTTP 代理上网、`allow-lan` / `mixed-port` / 监听端口或防火墙排查、热点与 ICS 的路径选择、
  切网后全站证书告警、接口跃点、
  Clash 核心受控重启、`external-controller-pipe` 命名管道查询、临时切换 selector、GitHub TLS/
  推送线路归因时，优先使用本技能。
---

# Clash Verge 链式代理

处理当前 Clash Verge / Mihomo 配置、链式代理、分流和相关网络故障。复用任务中已明确的架构、节点范围及授权。
仅在问题涉及 Clash Verge / Mihomo 或其 TUN、局域网代理、Windows 共享网络链路时自动接管；普通 VPN、其他代理软件和无关的通用网络共享不在本技能范围内。

## 按问题读取

- 单域名下载、TLS、双网卡、TUN、命名管道、临时切换、WireGuard 隔离排障与多端离线快照扩容、测速历史保护或链路故障自行恢复：[网络诊断](references/network-diagnostics.md)。
- 同一 Wi-Fi 下让 iPhone/iPad 使用电脑 Mihomo 代理，或判断 LAN 代理与热点/ICS：[网络诊断](references/network-diagnostics.md#同一-wi-fi-下的-ipad-局域网代理)。
- 多上游、多出口，手动控制出口与供应商、供应商内部自动选节点：[手动多出口架构](references/manual-multi-exit.md)。
- 前置与落地链、AI 分流、订阅重导入、增强 YAML 缺键静默丢弃与多文件写入顺序、原生重新激活与冷启动风险、DNS 覆写未生效、全局 DNS 页面覆盖脚本、共享 `dns_config.yaml` 跨订阅缺组核查、未开嗅探时放开多级子域 Fake-IP 过滤、长连接隧道固定 TCP 与纯 TCP `fallback` 分流、脚本生成报错、TUN 受管字段冲突及 select / fallback 验收：[链路配置](references/chain-configuration.md)。
- 浏览器 DNS 泄露、普通检测站与 AI 出口不同、Fake-IP 与真实解析路径判断：[DNS 隐私验收](references/chain-configuration.md#浏览器-dns-隐私验收)。
- 扩展提示损坏、更新失败或重启后复发：[浏览器扩展恢复](references/browser-extension-recovery.md)。
- 门户 DNS、路由排除、PktMon 或自动登录：[本地认证门户](references/local-auth-portal.md)。有线和 Wi-Fi 表现不一致时，先按网卡核对 DNS 和 DHCP 租约。只读排查不释放租约、不切换网卡。
- 将带链的 Clash YAML 交给 Shadowrocket、配置 URL、一键深链接或二维码：[Shadowrocket 配置分享](references/shadowrocket-sharing.md)。
- url-test、延迟容差、目标站探活与 `expected-status` 边界、提前测速、自然周期与持续连接：[延迟优先](references/url-test-latency-priority.md)。
- Google 搜索位置与实际出口不符：[搜索位置](references/google-search-location.md)。
- 来源与历史依据：[来源登记](references/upstream-sources.md)，仅维护来源时读取。

只加载当前问题所需的参考。模板中的节点、组名、参数和验收范围由当前任务确定，不把历史方案当作所有任务的默认架构。

## 工作顺序

1. 先明确用户要查询、诊断、修改还是完整验收。只读请求交付问题和建议；已授权修复则完成相关修改及验证，不重复确认同一范围。
2. 读取启动环境已展开的 `APPDATA` 下 `io.github.clash-verge-rev.clash-verge-rev/profiles.yaml`，核对 `current`、目标 `uid / name / file / option`。
3. 按问题读取当前 profile 绑定的 `merge / proxies / groups / rules / script`。节点看 proxies、组结构看 groups、分流看 rules/script；保留订阅更新后仍需存在的改动应写入对应持久增强源。
4. 对照 `clash-verge.yaml`（`clash-verge-check.yaml` 仍存在时一并核对）与 `logs/service/service_latest.log` 或命名管道运行态，核对本次目标的实际运行路径。只读诊断不连接写入接口、不改节点、文件或系统配置。
5. 涉及 DNS 未生效或主动修改 DNS 时，先按[链路配置](references/chain-configuration.md#dns-持久源与覆盖顺序)确认覆盖来源：读取 `verge.yaml`（`enable_dns_settings` 与 `profile_dns_settings`）、当前 profile 及其绑定 script 的输入与输出、`dns_config.yaml`、最终生成配置（`clash-verge-check.yaml` 存在时一并核对）和运行态。未确认来源前不得只改 script；全局 DNS 开关按 profile 保存，关闭也不排除 merge、全局脚本、profile 绑定或实际生成顺序中的其他覆盖源。准备向共享的 `dns_config.yaml` 写入引用新分组（`#<分组名>`）的 `nameserver-policy` 时，必须先核查其他同样开启 DNS 覆写的订阅是否缺少该分组；若有缺失，不得直接写入后忽略其他订阅，须先与用户确定：为这些订阅补齐兼容别名组，或本次只改当前订阅分流规则、保持 `dns_config.yaml` 不动。
6. 写前重新读取相关文件并保存必要备份，保留用户新修改、当前选择和无关订阅。修改 `proxies` / `groups` / `rules` 增强 YAML 时，必须保留 `prepend`、`append`、`delete` 三个键（空列表写成 `[]`）和既有同步注释标记，并检查无重复键及重名节点或组；同时修改增强 YAML 与后处理脚本时，按“先写脚本、后写 YAML，回滚反序”操作，写前离线核对原状态、中间态和新状态，避免新节点被旧脚本归入自动测速池。能从当前文件和日志查明的差异自行处理；无法查明且会改变网络范围或出口要求时才询问。
7. 按下面规则刷新并验证受影响部分，交付实际结果和必要文件位置。仅阻塞依赖缺失权限、接口或未决事项的步骤，继续独立工作。

## 刷新与重启

- 配置未生效时，先区分增强源、profile 绑定、后处理 script、生成文件和当前运行态的问题，不把“仍是旧内容”直接等同于需要重启。
- 优先使用当前版本经核实可用的后台生成或重载方式，并核对返回结果。只有核心重载能力时，不能冒充已重新生成 Verge 的增强配置。修改持久增强源后，生效优先使用应用原生的“重新激活订阅”（先校验再写入生效），不以强杀重启 GUI 代替刷新；冷启动在配置校验失败时可能退回缺少订阅节点和分流规则的基础配置导致断网，详见[链路配置](references/chain-configuration.md#增强文件与安全刷新)。
- 确实需要重启 GUI、核心或浏览器时，说明准确对象、原因和连接/窗口影响，核对已有授权并保护正在使用的窗口。范围已有准确授权则继续；不强行关闭未保护的用户工作。
- 重启并非每次修改的固定步骤。故障涉及重启后复发，或任务要求冷启动、重启后稳定性时，对应验证仍需完成；当前不适合执行则明确该项未验证，不宣称稳定性已通过。
- 重启后按目标核对服务、配置和实际请求。后台能力不足、权限不够或重启受阻时，不反复硬停进程，不把未完成步骤标为通过。

## 验证与完成

- 查询或局部诊断：回答当前问题，给出相应文件、日志和事实范围即可结束，不等待最终签字。
- 配置修改：核对受影响的持久源与最终生成配置（`clash-verge-check.yaml` 属于激活前校验临时文件，原生激活成功后可能已被自动清理，核对脚本须先判断其是否存在）；适用时运行 `verge-mihomo.exe -t -f <generated-config>`，再检查目标请求和同一时段 `using <group>[<proxy>]` 日志；若 `logs/service/service_latest.log` 停留在旧日期未随本次请求更新，改在目标请求保持连接期间经 PID 核验后的命名管道查询 `/connections`（或只读订阅 `/logs`）确认实际命中规则与完整链路，不误判未生效。通过命名管道核对运行态时，先枚举活动管道、打开目标管道句柄并核实该句柄的服务端属于当前运行的核心进程，确认后再发送带认证的请求（实际管道名可能与生成文件里的 `external-controller-pipe` 不同）；需要确认新节点未被当前业务误用时，先记录激活前选择并只读查询 `/proxies` 与 `/connections`（核对查询时无活动业务连接命中新节点及相关链），再执行获准的主动 `/delay` 探测并复核各组选择未变。发起任何线上 `/delay` 探测前，先完整保存 `/proxies` 内存中的测速历史（Mihomo 仅保留最近 10 条，主动探测会覆写旧记录，可能抹掉故障时段的原始证据）；故障排查期间不在运行中的核心上直接探测 `url-test` 自动测速组内节点，避免影响自动选路。
- 单域名下载：区分入口、重定向、TLS、HTTP 和正文传输，验证所需文件完整性。不自动扫描全部节点、测试 AI 服务或执行故障转移。
- 完整链路、出口一致性、自动故障转移、自然周期和持续连接测试，只在对应任务中执行。周期和协议结果不能由一次手动测速代替，也不从单次成功推广为所有应用稳定。
- 分开报告持久配置、当前运行态和任务要求的重启/冷启动验证；已完成的部分照常交付，未验证项明确说明。

## 操作保护

- 真实订阅 URL、节点密码、UUID、落地账号、私钥和 controller secret 不进入回复、命令行或日志；查看含节点凭据的增强脚本、增强 YAML、订阅原文或生成配置时，用脚本在进程内解析并只输出脱敏摘要，禁用直接读取或回显全文的命令，以免原始凭据写入工具返回日志；含凭据的恢复材料保留在受保护位置，不提交公开仓库。
- 出口回显仅在内存中比较，不输出或持久化真实公网 IP；不以节点名称代替实际出口。
- 不直接编辑生成 YAML 作为长期修复，不手工修改 CC Switch 数据库或技能运行副本；技能发布沿用 agent-rules 的定向流程。
- 临时切换先保存原选择；结束前重读，仍为本次临时值才恢复，用户已改成第三个值则保留。具体命名管道步骤见网络诊断参考。
- 绕过 HTTP 代理或命中 DIRECT 不能证明绕过 TUN。隔离测试使用独立回环端口与 TCP 控制口、显式清除或置空 `external-controller-pipe`（防被后台按管道名扫描的网卡故障转移脚本误连），关闭自有 TUN 并绑定当前健康物理网卡核对真实出口；不破坏线上节点来制造故障。
- 排查 WireGuard 节点时，若该客户端配置了定时保活（`persistent-keepalive`）或线上核心仍在承载该节点的流量，严禁用同一密钥并发启动隔离核心测试：WireGuard 服务端的漫游机制会按最近认证数据包切换回包端口，造成线上连接受扰并制造假超时；动手前先核查是否存在线上保活或并发流量，存在争用时暂停同密钥并发隔离测试，或改用获准的独立测试客户端身份。若线上出口组正使用该 WireGuard 节点且只需与非 WireGuard 备用链做只读对照，可直接经线上系统代理与显式禁用 HTTP 代理的线上 TUN 路径测试当前 WireGuard 出口，同时只在隔离核心中加载不含 WireGuard 私钥的固定非 WireGuard 前置及完整链；隔离核心若无法双向核实未被主 TUN 接管，立即停止对照测试，不得临时切换线上选择组补测。多路径对照统计成功率时，每次探测都须取得实时路由证据（短连接瞬间重置、`/connections` 来不及抓到时，串行查命名管道并按源端口关联实时 `/logs`），未确认路由的样本标为无效、不混入有效成功率，并明确剔除失败样本带来的选择偏差；在线上 TUN 开启时，从本机直连 WireGuard 服务端执行 SSH 排查或监测须通过物理网卡绑定（如 `IP_UNICAST_IF`）绕过 TUN，认证前按统一锁定的主机密钥算法（如 `ssh-ed25519`）核验指纹，服务端只读采样改用 `wg show <iface> latest-handshakes` 与 `transfer`，禁止用 `wg show <iface> dump` 把服务端私钥传回本机（详见[网络诊断](references/network-diagnostics.md#wireguard-隔离测试与测速历史保护)）。
- 向手机或其他设备导出含 WireGuard 节点的离线快照时，同样严禁直接复制电脑私钥：必须排除该节点及其派生链，或先在服务端为新设备新增独立客户端身份（不同私钥与独立 `/32` 内网地址）并优先热加载（`wg addconf` / `wg syncconf`，不直接重启整个接口以免打断电脑连接）；服务端重建或扩容前须核查原有 NAT/防火墙规则是否只覆盖了首个 `/32` 地址（只覆盖首个 `/32` 时同步补齐新地址规则与持久化），同时核对服务端 WireGuard 接口 MTU 与客户端一致（避免默认 `1420` 高于客户端 `1380`）并在防火墙配置幂等双向 `TCPMSS --clamp-mss-to-pmtu`（防止小包测速正常、大包/网页在 5G 或宽带下静默丢包卡死），导出后在内存中核验密钥与地址隔离，并移除 `interface-name` 等桌面字段和进程规则；目标设备同时配对 `*.ts.net` 私网域名时同步配齐 `+.ts.net` 的假 IP 过滤、`#DIRECT` 直连 `nameserver-policy` 与直连规则，移动端热切换更换了 WireGuard 密钥的新配置后重启一次 VPN 核心以清理旧对端后台握手重试（详见[网络诊断](references/network-diagnostics.md#wireguard-多端离线快照与服务端扩容)）。
- 未开启流量嗅探（`sniffer`）且采用 Fake-IP 黑名单模式时，为多级子域放开 `fake-ip-filter` 须用 `+.` 前缀（`*.` 只匹配一级子域），同步配置指向目标组的加密 `nameserver-policy`，并用进程加目标端口的 `AND` 规则匹配直连真实 IP 的流量（避免纯域名规则漏匹配或整进程规则误伤其他高风控业务）；承载隧道或 WebSocket 长连接时，客户端应固定 TCP/HTTP/2（必要时在前置规则阻断其同端口 UDP 以防回退 QUIC 空闲超时），并分流到筛除 `hysteria2`/`tuic` 等 UDP 跳端口节点的纯 TCP `fallback` 故障转移组，避免混用 `url-test` 因延迟波动切线并在开启 `auto_close_connection` 时主动断开活动连接（详见[链路配置](references/chain-configuration.md#未开嗅探时放开多级子域-fake-ip-过滤)）。
- `current`、接口索引和运行态可能变化，按本轮实际状态定位。PowerShell 读写中文按共享规则使用 UTF-8。
