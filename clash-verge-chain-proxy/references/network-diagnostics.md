# 网络诊断

只执行当前故障相关的步骤；通用范围、授权和刷新规则见 [技能入口](../SKILL.md)。

## Windows 查询环境与实际用户状态

隔离工具进程与桌面应用可能使用不同的 Windows 用户或注册表视图。查询成功也不保证读到的是桌面用户设置；`HKCU` 的代理值应先确认所属用户。

1. 查询系统代理前，核对工具进程与目标桌面应用的运行身份，明确读取的是哪个用户的 `WinINET` 设置；不要把工具环境的 `HKCU` 结果直接当作本机用户状态。
2. 若结果与界面、已建立连接或已有证据不一致，使用获准的只读方式在实际用户环境复核，或读取已核实用户 SID 对应的设置；结合本地代理监听、应用连接与 Mihomo 运行态判断实际路径。仅为复核不修改代理、TUN、权限或服务状态。
3. 注册表、网卡、进程或命名管道查询返回“拒绝访问”，只说明该次查询权限不足；不能据此断言代理关闭、网卡不存在或核心故障。无法取得实际用户证据时，保留已确认的连接事实，将系统代理状态标为“未验证”，不要猜测开关值或反复执行同一条失败查询。

## 同一 Wi-Fi 下的 iPad 局域网代理

如果电脑和 iPad 已连接同一个可信 Wi-Fi，优先判断是否可让 iPad 直接连接电脑 Mihomo 的 LAN HTTP 代理；这与 Windows 移动热点、Internet Connection Sharing (ICS) 是不同路径，不要把启用热点或调整默认路由跃点当作前置步骤。

1. 只读核对当前生效的 Mihomo 配置及实际监听：`allow-lan` 是否为 `true`；`bind-address` 是否允许从 WLAN 地址访问而非仅绑定回环；HTTP 代理端口是 `port` 还是 `mixed-port`。不要把仅供 SOCKS、redir、TProxy 或控制器使用的端口误填为 HTTP 代理端口。
2. 通过当前活动的 WLAN 网卡读取电脑 IPv4 地址，不沿用旧地址；确认 iPad 连接同一 Wi-Fi，且路由器没有启用阻止设备互访的 AP/client isolation。若电脑同时连其他网卡，防火墙规则和监听绑定范围应只覆盖所需的可信 WLAN。
3. 检查 Windows Defender Firewall 的入站 TCP 规则是否允许该代理端口，并尽量限定为 Private 网络配置文件和本地子网。不要关闭防火墙，也不要为此开放 Public 配置文件或把代理端口暴露到互联网。若局域网并非完全可信，启用 Mihomo 支持的代理认证，并限制允许访问的来源网段；不要在回复或日志中暴露密码。
4. 在 iPad 打开“设置 > Wi-Fi > 当前网络详情 > 配置代理 > 手动”，填写电脑当前 WLAN IPv4 地址和 Mihomo 的 HTTP 或 mixed 代理端口；按需填写认证信息。iPad 菜单名称可能随 iPadOS 版本略有不同。
5. 用 iPad 上遵循系统 HTTP 代理设置的浏览器访问一个可验证目标，并同时检查 Mihomo 请求日志中的规则、代理组和节点。连通失败时依次核对 IP/端口、`allow-lan`/绑定、Windows 防火墙和 AP 隔离；不通过关闭防火墙、开放全网端口或重置路由来试错。

此方案只是 iPad 当前 Wi-Fi 的手动 HTTP 代理设置，不是设备级 VPN。它只能代理遵循系统 HTTP 代理的流量；部分 App 可能绕过代理，UDP 或其他协议、应用自有 DNS/DoH 与设备级网络策略也不保证经过同一路径。因此不能承诺 iPad 所有 App、所有协议或 DNS 行为都与电脑完全相同。若目标是整台 iPad 的全流量经 VPN，应在 iPad 上使用 VPN 客户端，或另行设计路由器级网关方案。

## Windows 双出口、手机共享与全站证书告警

Windows 同时保留有线网和临时手机 USB/Wi-Fi 共享时，浏览器直连、系统代理和 Mihomo TUN
可能走不同出口。用户说“正在用手机上网”不能证明电脑已停止使用有线网；先看实际网卡、路由和
Clash 运行态。

当开启系统代理后多个 HTTPS 网站出现 `ERR_CERT_COMMON_NAME_INVALID`，关闭代理后恢复：

1. 不跳过证书告警，不导入网页提供的证书，也不先重置整套网络。
2. 先做最小 A/B：确认手机本机访问是否正常、告警域名是否随目标网站变化、电脑关闭系统代理后
   是否恢复。代理关闭后恢复只能把嫌疑收窄到电脑代理路径，不能单独证明代理节点恶意或失效。
3. 只读检查系统时间、WinINET/WinHTTP 代理、Clash 本地监听端口、活动网卡的地址/网关/DNS、
   IPv4 默认路由、`AutomaticMetric`/`InterfaceMetric`、hosts、Mihomo 配置与服务日志。
4. `Mihomo` TUN 可能创建优先级最高的虚拟默认路由；排查外层出口时仍要单独比较物理网卡路由，
   必要时按 Mihomo 已建立连接的本地地址判断外层连接实际绑定哪张网卡。
5. 证书名称不匹配只证明请求到达了错误 TLS 端点。没有证书 Subject/Issuer、DNS 对照和同一时段
   日志时，不把根因断言为 DNS 劫持、运营商拦截、校园认证页或某个代理节点。

### 本地认证门户与 Mihomo TUN

HTTP 代理、Fake-IP DNS、接口绑定与 TUN 路由分别检查；绕过 HTTP 代理或命中 DIRECT 不能证明绕过 TUN。
门户配置、PktMon 双向观察点、任务权限及冷启动分级统一按 [本地认证门户](local-auth-portal.md) 执行，仅在门户任务中读取。

### 临时手机共享的接口跃点

Windows 先选最长前缀，再在同样精确的路由中选择“路由跃点 + 接口跃点”更小者。界面中的
“接口跃点”是路由成本，不是实际经过的路由器数量。

用户只在少量时间接入手机，但要求手机接入时承担公网出口，可以只把手机共享网卡的 IPv4 接口跃点
固定为低于有线网当前值的数；有线网保持自动跃点和连接状态。手机断开后，其默认路由消失，有线网
自然接管。不要为此默认拔网线、禁用有线网卡或删除有线网默认网关。

执行前记录基线，核对已有授权是否覆盖本次网络改动和短时连接切换；范围已明确则直接继续：

1. 按活动网卡描述和 `InterfaceGuid` 定位手机共享设备，并断言只有一个目标；不要复用上次记录的
   `ifIndex`，USB 网卡重连后索引可能变化。
2. 只改已验证需要调整的地址族。当前仅有 IPv4 默认路由时，不顺手修改 IPv6。
3. `Set-NetIPInterface` 需要管理员权限。普通调用返回“拒绝访问”后，不原样重试；说明 UAC 的
   精确改动范围，再用一次性提权执行：

```powershell
Set-NetIPInterface -InterfaceIndex <phone-ifindex> -AddressFamily IPv4 `
  -AutomaticMetric Disabled -InterfaceMetric <lower-metric>
```

4. 修改后同时验证活动值、持久值和路由优先级：

```powershell
Get-NetIPInterface -InterfaceIndex <phone-ifindex> -AddressFamily IPv4
netsh interface ipv4 show interface interface="<phone-alias>" store=persistent
Get-NetRoute -AddressFamily IPv4 -DestinationPrefix 0.0.0.0/0
```

验收应证明手机物理默认路由成本低于有线网、有线网设置未被改动，且持久存储显示自动跃点已关闭。
若校园资源跨越有线网直连子网，还要单独核实其具体路由；不要假定提高有线网跃点仍能覆盖全部校内网段。

### 受控重启 Clash 核心

切换物理出口后，只有旧连接、Fake-IP/DNS 状态或实际错误仍存在，或用户明确要求时才重启核心，
不把重启当作每次接入手机的固定步骤。重启前告知用户代理会中断数秒，并记录
`clash_verge_service` 状态和 `verge-mihomo` PID。

优先通过 Windows 服务管理器做一次受控重启，不直接 `Stop-Process` 核心，也不退出 Clash Verge GUI：

```powershell
Restart-Service -Name clash_verge_service -Force
```

该命令通常需要 UAC。完成后确认服务回到 `Running`、核心 PID 已变化，并通过命名管道
`GET /version` 得到 `200`。同时检查系统代理开关没有被意外改变，只查看新核心启动后的日志。
手机网络或 TUN 下单独出现 ICMP echo timeout 不等于 HTTPS 失败；最终仍用目标 HTTPS 访问和同一
时段服务日志验收。

## 只开放命名管道时的运行态控制

`config.yaml` 可能配置 `external-controller-pipe: \\.\pipe\verge-mihomo`，而最终生成配置
不暴露 TCP controller。此时 `9097` 没监听不代表 Mihomo API 不可用。生成文件或 `config.yaml`
里写的管道名也可能与当前实例实际监听的管道不同（例如服务模式下的 `\\.\pipe\verge-mihomo-production-<id>`
或非服务模式下的 `\\.\pipe\verge-mihomo-sidecar-<flavor>-<id>`），按配置里的旧名字直连可能报系统错误 2（找不到文件）。
请求前按以下顺序核实管道归属：先枚举当前活动的 `verge-mihomo*` 候选管道，再打开目标管道取得句柄（优先用现有 `pywin32`
的 `win32file.CreateFile`，无该依赖时用 .NET `NamedPipeClientStream`），用该句柄核实服务端进程（如 `GetNamedPipeServerProcessId`）
属于当前运行中的 Mihomo 核心进程（例如稳定版 `verge-mihomo.exe` 或 Alpha 核心 `verge-mihomo-alpha.exe`）；只有确认服务端身份后，
才按 HTTP/1.1 发送携带 `Authorization: Bearer ...`（从 `config.yaml` 内存读取 `secret`）的请求，无法确认身份时立即停止且不发送凭据，也不打印 secret。

常用接口（区分只读查询与主动操作）：

- `GET /version`（只读）：确认管道 API 可用。注意返回 `200` 只证明管道在线，不能单独证明刚刚完成的重新激活或重载已生效；重载验收须联合对照日志时间戳、生成配置、激活前选择记录，以及 `/proxies` 中的目标候选与各组 `now`。
- `GET /proxies`（只读）：读取 selector 的 `now`、候选 `all`，以及节点 `alive` / `history`。
- `GET /connections`（只读）：读取当前活动连接快照与命中链（已结束的历史连接不会保留）。核实新节点未被误用时，统计命中新节点及相关完整链的活动连接数，结论限定为“查询时未发现业务连接命中”。通过 Windows 命名管道查询运行态接口时应串行发起请求，避免并发读取触发管道报错；无活动连接时 `/connections` 的连接列表字段可能返回空值（`null`），解析代码须兼容空列表。短连接在 TLS 握手阶段瞬间重置时，请求结束后 `/connections` 已看不到该连接，多路径对照期间应同步只读订阅 `/logs` 并按源端口关联实时核心告警，仅把取得完整路由证据的样本计入有效统计；无法确认路由的样本标为无效并单独说明，避免因失败样本全部落入无效集而对剩余子集得出虚高的 100% 稳定结论。
- `GET /proxies/<URL-encoded-proxy>/delay?url=...&timeout=...`（主动探测）：该请求会真实经目标节点发起探测并更新节点健康状态与历史记录（Mihomo 内存仅保留最近 10 条历史），不属于纯只读查询。验收或故障排查时，必须先完成只读查询并完整保存 `/proxies` 中的全部历史记录（避免多次探测覆写故障时段的原始记录），再对照激活前记录核对各组 `now` 与 `/connections` 活动连接；故障排查期间不要在线上核心上探测 `url-test` 自动测速组内的节点，以免影响自动组选路；对已获准的非自动组手动候选执行 `/delay` 探测后，再次只读复核各组 `now` 未变。另注意 `history` 中 `delay=0` 只代表该次测速失败（可能是超时或其他连接错误），不能直接等同于超时。
- `PUT /proxies/<URL-encoded-group>`，body 为 `{"name":"<candidate>"}`（主动切换）：切换运行态 selector。

只为一次诊断或推送临时换线路时，不改 YAML：

1. 先从失败请求对应的服务日志确认 GitHub 实际命中的 selector；无法确认时不要猜组。
2. `GET /proxies` 保存该 selector 的原值。
3. 从该组候选中选 `alive = true` 且近期 delay 有效的节点，不凭名称猜可用性。
4. `PUT` 临时节点后立即再次 `GET /proxies`，确认该组 `now == candidate`；不一致就停止目标请求。
5. 执行真实目标请求。
6. 在 `finally` 中先 `GET /proxies`：`now` 仍等于临时候选时才 `PUT` 原值并再次 `GET` 确认；
   已等于原值则无需写入；若已变成第三个值，说明测试期间发生并发切换，不要覆盖，明确报告。

运行态切换会立即影响使用该组的流量。切换前告知用户，持续时间只覆盖必要测试，不修改订阅、
增强文件或默认选择。

### GitHub 与 Git 推送验证

一次 `curl https://github.com` 返回 200 不能证明 Git 多连接稳定。按顺序验证：

1. 先用失败日志确认 `git-remote-https.exe` 实际命中的 selector。
2. `git ls-remote --heads origin`。
3. 只有当前任务已明确授权推送且确有待推提交时，才执行真实 `git push`。纯 TLS 诊断不创建提交、
   不推送，停在 `ls-remote` 并注明只验证了读路径。
4. 核对服务日志里对应 `git-remote-https.exe` 是否命中预期组和节点。

Git 报 Schannel 握手失败时，先按同一进程、目标和时间窗口关联服务日志。若同一请求对应远端节点
`connect error: context deadline exceeded`，代理路径是优先嫌疑，但仍不能单凭这一条排除本机
TLS/证书问题。在任务授权范围内改用另一个存活节点；目标允许直连时也可用 DIRECT 做 A/B。
只有替代路径成功而原节点稳定失败时，才把故障归到原代理路径。可用一次性
`git -c http.proxy=... -c http.version=HTTP/1.1` 测试；需要对照 TLS 后端时也只用单次
`-c http.sslBackend=openssl -c http.sslCAInfo=<Git CA bundle>`，不要先写全局 Git 配置。
测试或推送结束后按上面的并发保护规则恢复原 selector。


## 单域名下载与连接诊断

只检查当前失败的进程、入口及重定向域名。区分 DNS、连接、TLS 握手、HTTP 状态和正文传输阶段，记录耗时及实际代理路径；收到重定向或响应头不能证明压缩包已下载完整。

- 用同一时段日志核对当前请求命中的规则、组和节点。HTTP 代理、环境变量和 TUN 分开判断；所谓直连需要说明绕过了哪一层。
- 按当前故障选择必要对照；查看 GitHub 网页不自动触发 Git 推送测试，下载失败不自动检查全部节点、AI 服务或故障转移。
- 只读请求保持只读，不修改系统代理、分组或节点。已有修复授权只覆盖相关目标；临时切换沿用上面的并发检查和恢复步骤。
- 可重复读取的临时错误按 web-access 的当前重试流程处理；同错持续出现先诊断，恢复后继续原任务。

## 多出口同时变慢或自行恢复

先保存同一时间窗口的当前 profile、核心与 GUI 版本、TUN 状态、selector 选择、目标规则与实际
链路、错误阶段和耗时；保护凭据与真实出口 IP。尽量在切换、保存脚本、重载或重启前取证。
用户保存了一段未命中目标域名的规则，也可能触发配置重新生成或重载；没有时间关联和对照，
不能认定规则修复了网络。更新提示、下载失败不等于已安装新版本，需版本与日志证据。

在授权范围内固定前置节点，比较“裸前置、前置 + 出口 A、前置 + 出口 B”，再换另一供应商
重复必要对照。保持核心、目标、超时和请求方式一致，记录重复请求的成功数和耗时，不只看一次
UI 延迟。裸前置正常而完整链失败，只能把问题收窄到新增链路相关因素，不能直接归罪出口服务商。
多个出口和前置组合都失败时，要检查共用的本机核心、DNS、TUN、物理网络和路由状态。

- 隔离核心即使关闭自身 TUN，也可能被主实例 TUN 接管。若隔离裸前置对照也失败，该测试环境
  不足以定位出口故障；先核实真实路径，再决定是否改用同一核心内的受控测试入口。
- SOCKS5 认证与 CONNECT 成功只证明相应握手完成；HTTP 401/405 证明收到目标响应，不等于
  已认证的 AI 请求成功。分别报告连接、TLS、HTTP 与业务请求结果。
- 排查干预一次只改一个因素。独立网络能增加证据，但不作为第一步强制条件，也不因两个出口
  都失败就建议购买第三个出口。
- 若在干预前已恢复，应写“已恢复，根因未知”；保存故障与恢复阶段证据，不能写成“已修复”，
  不能把恢复归功于随后关闭 TUN、重启或修改规则。下次复发先取证再干预。

### WireGuard 隔离测试与测速历史保护

1. **禁止同密钥并发争用 WireGuard 客户端身份**：WireGuard 服务端默认按最近通过认证的数据包自动更新客户端回包地址与端口（漫游机制）。只要线上核心正在经该 WireGuard 节点承载业务，或因配置了 `persistent-keepalive` 仍在周期发送保活包（即使当前活动业务连接数为 0），此时再用同一私钥启动隔离 Mihomo 实例，两个核心会争抢同一个服务端客户端身份，导致回包端口反复切换，既会打断线上流量，也会给隔离测试制造假超时。
2. **排查与核查顺序**：
   - 先只读完整保存线上 `/proxies`（全部最多 10 条测速历史）与 `/connections` 快照，防止后续主动探测覆写故障时段的原始记录；
   - 具备服务端只读权限时，先查看服务端对应客户端状态（如间隔约 30 秒观察两次 `wg show` 的最近握手时间与收发字节变化），在保留故障前服务端基线的同时，确认线上核心是否仍在持续发包；
   - 确认线上核心既无活动连接、也无持续保活发包后，才可用该身份启动隔离核心；隔离配置须显式清除或置空 `external-controller-pipe`（防止后台按管道名扫描 `verge-mihomo` 的网卡故障转移守护脚本误连测试核心），仅开放独立回环 TCP 控制端口、绑定当前健康物理网卡，并优先经控制接口（`PUT /configs`）在内存中下发，避免将私钥和节点凭据写入临时文件或命令行。
3. **存在争用时的替代边界**：
   - 无法排除线上核心正在使用或持续保活同一 WireGuard 身份时，暂停同密钥并发隔离测试（包括隔离配置重载复现），明确记为未验证项；
   - 如服务端已有获准使用的独立测试客户端身份，可改用该身份验证同一服务器路径，并在报告中说明与原节点的差异；
   - **线上 WireGuard 与非 WireGuard 备用链的无冲突并行对照**：当线上出口组正使用该 WireGuard 节点且只需与非 WireGuard 备用链比较时，不必复制 WireGuard 私钥，可直接将线上系统代理（如 `127.0.0.1:<mixed-port>`）和显式禁用 HTTP 代理的线上 TUN 路径作为当前 WireGuard 出口的被测路径，同时在隔离核心中仅加载**不含 WireGuard 私钥**的固定非 WireGuard 前置节点及其派生完整链（绑定物理网卡、关闭自身 TUN 与自动测速、凭据经 `PUT /configs` 内存下发）。实测前须通过隔离核心连接表、物理网卡外层本地出口地址及线上 `/connections` 双向核验未被主 TUN 接管；若无法确认隔离成功，立即停止对照核心测试，严禁临时切换线上选择组来补测。未认证 HTTPS 探针优先对目标主机发轻量 `GET` 并附带同路由的非目标小站点对照，同时注明代理路径下 DNS 和远端建连由核心代做、客户端无法独立拆分耗时，且未认证 HTTP 4xx/204 只证明到达 HTTP 层，不代表账号权限或业务可用；
   - 若仅需核实当前通道能否连通，可在保留完本机测速历史快照后，仅经线上核心对不在 `url-test` 自动测速组内的该手动节点做少量轻载 `/delay` 探测并复核各组选择未变，绝不在线上探测自动测速组内节点，也不切换任何分组。
4. **线上 TUN 绕行直连、统一主机密钥指纹与脱敏采样**：
   - **TUN 开启时绕行直连服务端**：本机线上 Mihomo TUN 开启时，普通 TCP/SSH 套接字连接 WireGuard 服务端会被 TUN 截获进代理链，甚至在切回该节点后套入 `wg0` 自身隧道（导致链路抖动、商用落地拦截高位端口或服务异常时管理通道一同失联）。从本机直连服务端排查或监测须通过物理网卡直连（如 Windows 对套接字设置 `IP_UNICAST_IF` 即 `setsockopt(IPPROTO_IP, 31, ...)` 并绑定当前健康物理网卡 IPv4）绕过 TUN，连接前核对未命中主核心 `/connections`。
   - **统一锁定主机密钥算法并先核验指纹**：只读登录 WireGuard 服务端前，必须在认证前核对既有 SSH 主机指纹，且全流程（探针、受限本地配置与监测脚本）应统一锁定同一种主机密钥算法（优先 `ssh-ed25519`，并在客户端握手前显式限定算法列表，避免不同客户端默认首选算法不一致造成指纹误报）；仅在服务端尚未提供 Ed25519 或明确沿用既有 RSA 时按对应算法核对，补齐并核实新 Ed25519 主机密钥后再统一锁定。若 Windows OpenSSH（如 `9.5p2`）的 `ssh-keyscan.exe` 连接较新服务端（如 OpenSSH `9.6+`）时因后量子密钥交换算法报错（`choose_kex: unsupported KEX method sntrup761x25519-sha512@openssh.com`），不要跳过指纹校验，应先调用 `ssh.exe` 在禁用全部认证的前提下按锁定算法抓取服务端公钥到临时 `known_hosts`（`-o BatchMode=yes -o PubkeyAuthentication=no -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=<tmp_kh> -o HostKeyAlgorithms=ssh-ed25519 -o KexAlgorithms=curve25519-sha256,curve25519-sha256@libssh.org,ecdh-sha2-nistp256`；服务端仅提供 RSA 时改传 `rsa-sha2-512,rsa-sha2-256,ssh-rsa`），再用 `ssh-keygen.exe -lf <tmp_kh>` 核对指纹与预期完全一致，核验通过后才以 `StrictHostKeyChecking=yes` 配合专属私钥或安全凭据方式（绝不将密码写入命令行、临时明文文件或聊天）执行只读采样。
   - **禁止 `dump` 回传私钥并独立检查服务状态**：服务端只读采样应先单独执行 `systemctl is-active wg-quick@<iface>` 核实服务运行（避免用 `;` 串联导致停服错误被后续命令覆盖），再带超时分别执行 `wg show <iface> latest-handshakes` 与 `wg show <iface> transfer` 并按对端公钥关联汇总，**禁止使用会返回服务端私钥与预共享密钥的 `wg show <iface> dump`**。检查报告只保留按设备标签汇总的握手新鲜度、收发增量、接口计数变化、资源摘要和脱敏错误类别，不保存或输出原始密钥、公钥、内网/公网地址或未脱敏系统日志；结束后立即关闭 SSH 会话并删净临时目录。

### WireGuard 多端离线快照与服务端扩容

向手机（如 Android Clash Meta、iPhone Shadowrocket）或其他设备导出含单身份 WireGuard 节点（尤指开启 `persistent-keepalive`）的电脑配置快照时，共用私钥会触发服务端漫游互踢。按以下顺序处理：

1. **明确隔离路线**：
   - 不在服务端新增客户端时，从导出快照中彻底移除该 WireGuard 节点、所有以它为 `dialer-proxy` 的派生链以及分组引用，或基于尚未纳入该节点的旧受保护移动端快照做增量更新。
   - 需要多设备共用同一 WireGuard 服务端并自由切线时，须在服务端为新设备新增独立客户端身份（全新密钥对与同子网独立 `/32` 地址）。
2. **服务端热加载与 NAT 覆盖核查**：
   - 登录前核验服务器 SSH 主机密钥指纹，备份原 WireGuard 配置文件（保持 `0600` 权限）；只读检查接口名（如 `wg0`）、是否存在上层管理脚本或面板、子网与已有客户端 `AllowedIPs`、是否启用 `PresharedKey`。
   - **必须核查服务端 NAT、MTU 与 TCPMSS 钳制**：检查 `POSTROUTING`（如 `MASQUERADE`）及转发规则覆盖整个子网（如 `/24`）还是仅覆盖电脑单个 `/32`；若只覆盖单个 `/32`，须为新设备 `/32` 补充运行时 NAT 规则并同步写入持久化，不动原有客户端条目。重装或新建服务端时，一并核对服务端 WireGuard 接口的 `MTU` 与客户端配置对齐（例如客户端配 `1380` 时，服务端不要放任 `wg-quick` 默认 `1420`；可通过 `ip link set dev <iface> mtu <值>` 热生效并写入 `[Interface]` 的 `MTU = <值>` 持久化），在防火墙 `*mangle` 的 `FORWARD` 链为该接口配置幂等的双向 `TCPMSS --clamp-mss-to-pmtu`（如采用 UFW `before.rules`，须先清空自定义链或确认单用途主机显式 `-F FORWARD` 后连续执行两次 `ufw reload` 确认无重复规则且原有单条 NAT 不受影响），并视跨洋高延迟链路的吞吐需要适当调大内核 UDP 收发缓冲区（如 `net.core.rmem_max`/`wmem_max`），避免“小包延迟正常，但 5G/PPPoE 刷网页或大文件半截卡死、伴随分片重组失败”的 MTU 黑洞问题。
   - 在原配置末尾追加新 `[Peer]` 段后，优先使用 `wg addconf` 或 `wg syncconf` 热加载新客户端，**不要直接重启整个 `wg-quick@<iface>` 服务**，避免踢断电脑现有连接。注意热加载不会执行 `PostUp` / `PostDown`：运行时 NAT 规则需同步生效；若需回滚，恢复备份并热加载后还要单独撤销新增的运行时 NAT 规则。
3. **快照替换、裁剪与双端并发验收**：
   - 从已校验的电脑配置派生新设备离线快照时，将目标 WireGuard 节点的 `private-key`、`ip`（及如启用的 `preshared-key`）替换为新设备专属身份，核对依赖该节点的派生链 `dialer-proxy` 仍指向目标节点名。
   - 在内存中校验并只输出布尔结果（新快照私钥与内网地址均严格不同于电脑，且电脑私钥未出现在新快照文本中），严禁打印密钥、密码或真实公网 IP。
   - 移除仅适用于桌面的字段与规则（如 `interface-name`、`external-controller*`、`secret`、`tun`、`bind-address`、`find-process-mode`、`allow-lan`、`mixed-port`、`PROCESS-NAME`、`PROCESS-PATH-REGEX`、含进程的 `AND` 规则及仅面向桌面客户端的 `fake-ip-filter` 例外）；目标设备同时配对 Tailscale 私网域名（`*.ts.net`）时，须同时补齐 `+.ts.net` 的 `fake-ip-filter`、指向 `#DIRECT` 的直连 `nameserver-policy`（如 `https://223.5.5.5/dns-query#DIRECT`）与 `DOMAIN-SUFFIX,ts.net,DIRECT`，防止 Clash 启用期间后台私网探测缓存假 IP，也避免放开假 IP 后仍落入默认境外代理 DNS 并在默认出口异常时超时拖慢客户端回退云中继；保留移动端原有 VPN 管理与离线无自动更新属性，再用本机 Mihomo 做基础语法检查（实机兼容性以目标设备导入运行结果为准）。
   - 新设备导入启用并清理下载目录中的临时副本后，若目标移动端（如 Android Clash Meta）是在核心运行中从旧 WireGuard 密钥配置热切换到新密钥配置，应停止并重新启动一次移动端 VPN 核心，终止旧配置残留的 `wireguard-go` 对端握手重试协程（可通过客户端日志确认旧对端公钥不再每 5 秒重试）；随后在同一时间窗口内间隔数十秒对服务端做两次只读采样（`wg show <iface> latest-handshakes`、`transfer` 与对应 NAT 计数，不使用 `dump`），确认电脑与新设备各自独立更新握手、双向流量及 NAT 计数同步增长，且电脑原有连接未中断；未直接实测的移动端长期连续性、冷启动与切线表现如实列为待验证项。
