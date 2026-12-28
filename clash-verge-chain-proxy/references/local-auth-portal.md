# 本地认证门户独立访问

## 何时读取

排查校园网、企业网等私网门户的访问或自动登录故障时使用。双网卡表现不一致时，即使 TUN 已关闭，
也先核对物理网络。门户访问应不依赖代理核心是否先启动。

## 先区分四个控制面

- HTTP/WinINET 代理绕过只控制显式代理；它不阻止 TUN 接管。
- `DOMAIN,<portal-host>,DIRECT` 是 Mihomo 内部规则；流量仍可能先经过 Fake-IP DNS 和 TUN。
- `fake-ip-filter` 决定门户是否得到真实地址，而不是 Fake-IP 地址。
- `route-exclude-address` 决定真实门户地址是否绕过 TUN，直接交给物理网卡路由。

因此只加 `DIRECT` 或只加一个门户 IP 的 `/32` 都可能不完整。配置范围必须来自当前域名解析、门户部署
和用户确认；不要把一次观察到的地址或网段写成通用常量。

## 配置前检查

### 有线和 Wi-Fi 表现不一致时

1. **按网卡查租约。** 按当前接口索引核对 `Get-NetIPAddress`、`Get-CimInstance Win32_NetworkAdapterConfiguration`、
   `Get-NetNeighbor` 和 `Get-NetRoute` 的结果，比较地址来源、前缀、DHCP 服务器、网关及其 MAC、DNS 和路由状态。
   两张卡上相同的网关 IP 可能对应不同设备。用该网口正常时的租约或管理员确认的地址池作对照，不能仅凭私网地址判错。
2. **分开测 DNS 和门户。** 先确认门户域名。分别绑定每张网卡的出接口和源 IP（Windows IPv4 可用
   `IP_UNICAST_IF` 和 `bind`），向该卡的 DNS 查询同一域名，记录返回地址、
   `REFUSED` 或超时。只用 `Resolve-DnsName -Server` 不能证明从哪张卡发出。再用已核实的门户 IP 保留原域名
   和证书校验，在同一接口直连 HTTPS（如 `curl.exe --noproxy "*" --interface <源IP> --resolve <域名>:443:<门户IP> https://<域名>/`）。
   绑定源 IP 后仍须核对实际选路，无法确认出口时不作接口归因。固定 IP 仍超时，改 DNS 不足以解决问题。
   登录页可达也不代表认证成功。
3. **核对 DHCP 应答。** 地址池异常时，先查已有租约、事件和本机报文。只比较同一网卡、同一客户端和同一事务 ID
   的应答，核对各 `OFFER` 的服务器标识、拟分配地址、网关和 DNS，以及 `REQUEST` 选择、`ACK` 或 `NAK` 和最终租约。
   多个应答也可能来自冗余服务。若电脑实际采用了不符合该网口配置的租约，且换回正确租约后恢复，才能把故障归因于错误分配。
   网关 MAC、报文源 MAC 和 DHCP 服务器标识要分开记录，经过中继时尤其不能据此直接认定故障设备。

续租可能沿用旧地址。只有获准短时中断且有恢复办法时，才对目标网卡释放租约，并在 `finally` 中重新申请。
不要猜填静态 IP。重新核对租约、门户选路、认证状态和该卡外网访问。物理网络已恢复且没有代理异常时，无需修改 Clash。

### 需要修改 Clash 时

1. 读取当前 `%APPDATA%\io.github.clash-verge-rev.clash-verge-rev\profiles.yaml`，确认 `current`、当前
   profile UID，以及它绑定的 `merge`、`rules` 和 `script`。
2. 读取自动登录程序当前配置，取得真实门户域名；用当前校内网络确认其地址、所需 CIDR、校内 DNS
   和物理接口名称。
3. 备份 `profiles.yaml`、三个目标增强文件和现有生成 YAML（`clash-verge-check.yaml` 存在时一并备份），逐文件记录 SHA-256。备份和正式修改都
   不得输出订阅 URL、代理凭据或 controller secret。
4. 记录 Clash 服务状态、核心 PID、系统代理开关、目标任务状态和当前门户诊断结果，作为前后对照。

## 持久配置

在当前 profile 的持久化增强源中建立以下组合；不要直接编辑订阅原始 YAML 或生成 YAML：

1. 在 `script` 生成的 `dns.fake-ip-filter` 中让 `<portal-host>` 精确出现一次。若增强模式不是
   `fake-ip`，不要机械加入此项。
2. 在 `dns.nameserver-policy` 中为 `<portal-host>` 设置校内 DNS，并用 Mihomo 支持的接口后缀绑定
   当前物理接口，例如 `udp://<campus-dns>:53#<physical-interface>`。发现已有冲突 policy 时失败关闭，
   不静默覆盖。
3. 在 `rules` 增强文件的高优先级位置让 `DOMAIN,<portal-host>,DIRECT` 精确出现一次。
4. 在 `merge` 的 `tun.route-exclude-address` 中写入已经确认的 `<portal-cidr>`。不要为了方便扩大网段，
   也不要改系统默认路由、禁用网卡或删除网关。

重新生成后验证：

- 生成的 `clash-verge.yaml`（`clash-verge-check.yaml` 存在时一并核对）包含同一组门户声明，目标条目唯一；
- 除获批声明外没有结构漂移；
- 对存在的生成配置运行 `verge-mihomo.exe -t` 均通过；
- 当前核心 `/configs` 中能看到的 TUN 排除项正确。该接口可能省略完整 DNS 段，缺少 `dns` 键时回到
  最终 YAML 和真实抓包，不把缺失字段当成未加载，也不直接索引空值。

### 生成配置缺少门户 DNS 项时

不要只看 Clash Verge 的全局 DNS 覆写开关。按当前 profile UID 核对该 profile 的覆写状态、
`dns_config.yaml`、订阅原始 `dns`、绑定 `script` 的实际输入和最终生成 YAML（`clash-verge-check.yaml` 存在时一并核对）。技能已核实的 Clash Verge
Rev `v2.5.8` 会先加载订阅并应用 DNS 设置页提供的非空字段，再执行全局与 profile merge/script，最后恢复
这些受管字段；同一 DNS 键最终以设置页为准。门户项缺失时应沿实际生成顺序追到缺项层，不能从全局偏好
或脚本片段推断。其他版本按对应源码确认。
订阅 DNS 保护也可能使当前 profile 的覆写未生效，详见[DNS 持久源与覆盖顺序](chain-configuration.md#dns-持久源与覆盖顺序)
及[订阅 DNS、脚本异常与应用受管字段](chain-configuration.md#订阅-dns脚本异常与应用受管字段)。

若确认应由 DNS 设置页提供门户例外，先核实 `dns_config.yaml` 的现有内容及当前 profile 的生效范围，
再通过该受支持入口修改；不要编辑订阅原文或生成 YAML。必要时只对目标 profile 启用覆写；若应用提示
将覆盖订阅 DNS，先说明受影响策略并按本次授权处理，不绕过保护提示。在现有 `fake-ip-filter` 中精确
加入 `<portal-host>`，并在现有 `nameserver-policy` 中加入按上文格式绑定物理接口的校内 DNS 策略。
保留这两个键的全部既有条目；设置页按 DNS 键覆写，不会自动把列表或策略逐项合并。遇到同域名冲突时
先核实并失败关闭，不静默覆盖。重新生成后按上文检查最终生成 YAML（`clash-verge-check.yaml` 存在时一并检查）、条目唯一性和 Mihomo 语法。
生成配置存在或解析通过都不能证明 DNS 请求实际走到指定上游；没有符合下文要求的抓包证据时，不报告
上游已验证。

## 不再次重启核心的 DNS 取证

核心已经稳定加载目标配置后，不要仅为制造一次 DNS 查询再次重启服务。按以下顺序验证：

1. 确认 `pktmon` 没有活动会话或他人过滤器；用当前 `pktmon list --json` 按物理接口及其 binding stack
   重新定位候选 component，不沿用旧 ID。component ID 会在重启或 PktMon 驱动重载后变化。
2. 只为获批的校内 DNS 添加 UDP/53 过滤器并开始抓包。抓包启动、停止和过滤器清理必须由同一个
   脚本管理，并在 `finally` 中执行 `pktmon stop` 和过滤器移除。
3. 运行 `Clear-DnsClientCache` 清 Windows DNS Client 缓存，再通过现有命名管道 controller 调用
   `POST /cache/dns/flush` 清 Mihomo 的运行态 DNS 缓存。只接受成功状态；不得删除或修改 `cache.db`，
   也不得打印 controller secret。
4. 立即对 `<portal-host>` 发起一次 A 记录查询，等待应答后停止抓包并转换 ETL。
5. 在同一次捕获中同时确认：
   - 查询名精确为 `<portal-host>`，不是其他域名；
   - 至少有一个发往获批校内 DNS 的请求和对应应答；
   - 门户请求与应答的 component ID 都属于目标物理接口；
   - 系统答案是预期的真实门户地址，不落入当前配置的 Fake-IP 地址段。

不要把物理网卡 miniport 的 component ID 自动等同于双向观察点。miniport 通常只有上边缘，可能只看到
一个方向；同一网卡 binding stack 内的 filter driver 才可能同时提供上、下边缘。正式判定前结合
`pktmon list --json` 的绑定关系和捕获期间 `pktmon counters --json` 的 Tx/Rx 计数确认观察能力，不按
component 名称猜，也不写死某个 ID。若候选 component 只看到应答或只看到请求，先换到同一物理接口
绑定栈内已验证能观察双向流量的 component 后重抓。DNS 验收仍要求同次捕获中的请求与应答；找不到
合格观察点时报告“接口绑定证据不足”，不能把缺失方向写成网络失败，也不能用单向包降级通过。

只抓到其他域名访问校内 DNS，只能证明校内 DNS 可达，不能证明门户 `nameserver-policy` 生效。门户查询
仍完全命中缓存、没有目标上游包或没有应答时，报告“接口绑定证据不足”，不把配置存在或一次解析成功
写成运行态通过。是否回滚按本次已批准方案执行，不为补证据擅自清理持久缓存或破坏在线服务。

## 路由与自动登录验收

1. 对真实门户地址运行 `Find-NetRoute -RemoteIPAddress <portal-ip>`。该命令可为一个目标返回源地址对象
   和路由对象等多条结果；检查相关对象都指向预期物理接口，不要求“返回对象数等于目标地址数”。
2. 查询自动登录状态与健康检查，至少确认在线状态、门户错误、状态 API 和 challenge API。
3. 对 SYSTEM 开机任务使用提升权限的 `Get-ScheduledTask` 核对任务存在、状态和 Action。普通权限的
   `schtasks` 看不到任务，或工具返回 `Windows PowerShell task operation was rejected`，都不能单独
   证明任务被删除。
4. 复核核心 PID 和系统代理前后未变化；确认 PktMon 已停止且测试过滤器为空。临时抓包和结果文件按
   本次清场授权处理，不能因为测试完成就自动删除。

## 完成状态

- **持久配置通过**：增强源、最终生成 YAML（`clash-verge-check.yaml` 存在时一并核对）和 Mihomo 语法检查一致。
- **当前运行态通过**：门户 DNS 请求与应答、真实地址、物理路由、自动登录状态和任务状态均通过。
- **真实冷启动通过**：实际重启后没有手动启动客户端或任务，以上运行态证据仍成立。

真实重启暂时不方便时，可以结束本轮实施并明确写“冷启动验收延期”，不能把它升级成冷启动通过。
