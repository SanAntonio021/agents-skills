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
- `GET /connections`（只读）：读取当前活动连接快照与命中链（已结束的历史连接不会保留）。核实新节点未被误用时，统计命中新节点及相关完整链的活动连接数，结论限定为“查询时未发现业务连接命中”。
- `GET /proxies/<URL-encoded-proxy>/delay?url=...&timeout=...`（主动探测）：该请求会真实经目标节点发起探测并更新节点健康历史，不属于纯只读查询。验收时先完成只读查询阶段（对照激活前记录核对 `/proxies` 各组 `now` 与 `/connections` 活动连接），确认无误后再执行获准的主动 `/delay` 探测，探测后再次只读复核各组 `now` 未变。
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
