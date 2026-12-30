# 链路配置与专项验收

按本次已确认的架构选择相应方案；通用范围、授权和刷新规则见 [技能入口](../SKILL.md)。

## 推荐配置形态

如果用户要“AI 走一个前置，普通流量走另一个前置，落地同一个节点”，用两条落地代理，不共用同一个 `dialer-proxy`：

```yaml
proxies:
  - name: <Nov via Flower>
    type: socks5
    server: <landing-host>
    port: <landing-port>
    username: <landing-user>
    password: <landing-password>
    dialer-proxy: <Flower front group>

  - name: <Nov via normal front>
    type: socks5
    server: <landing-host>
    port: <landing-port>
    username: <landing-user>
    password: <landing-password>
    dialer-proxy: <normal front group>
```

再建两个前置组；需要手动控制时用 `select`，需要自动健康选择时用 `fallback`：

- `<Flower front group>`：放 Flower 订阅里可用的前置节点。
- `<normal front group>`：放当前普通订阅里可用的前置节点。

`select` 组适合在 UI 里临时换前置；`fallback` 组适合按候选顺序自动跳过故障节点。

## 手动 NOV 链与动态全订阅前置池

当用户要求“所有实际代理流量最终都经同一个 NOV 落地，AI 可手动选择 Flower 或普通订阅作为
前置，普通国外流量只使用普通订阅前置”时，使用共享前置组，不为 AI 和普通流量复制两份普通
前置选择：

```text
AI 规则 -> <AI group: select>
           |- <Nov via Flower> -> <Flower front: select> -> Flower 节点
           `- <Nov via normal> -> <normal front: select> -> 普通订阅节点

普通国外规则 -> <normal group: select> -> <Nov via normal>
                                      `-> 复用同一 <normal front>
```

- `<AI group>` 的候选只能是两条完整 NOV 链；不要放裸前置、`DIRECT`、`自动选择`或`故障转移`。
- `<normal group>` 只引用 `<Nov via normal>`。用户在共享的 `<normal front>` 换一次节点，AI 的
  普通订阅分支和普通国外流量应同时读取该选择。
- 两条 NOV 代理的 `dialer-proxy` 分别指向 Flower 前置组和共享普通前置组。AI 规则仍须位于
  宽泛国外规则之前；国内、局域网、`DIRECT` 和 `REJECT` 规则保持原语义。
- 首次部署不顺手删除旧的 `自动选择`、`故障转移`等组。先证明没有规则或活动组再引用它们；删除
  按本次准确清理授权处理；未获授权的旧组保持原位。

普通前置池必须从**当前目标订阅自身**动态重建：

1. 解析刚更新的目标订阅原始 YAML 或其未注入增强项的 provider 输出，按原顺序读取全部
   `proxies[].name`。不要从已混合多订阅和注入代理的最终 `clash-verge.yaml` 反推来源。
2. 只排除能够由来源或条目语义确认的非真实前置：流量/到期/续费等信息条目、注入的 NOV 落地
   代理、旧链条，以及不属于目标订阅的 Flower 或其他辅助节点。不要按上一次的 7 个、9 个或任意
   固定白名单做包含过滤，也不要把某次订阅的节点总数写成长期常量。
3. 将过滤后的有序唯一列表完整写入 `<normal front>`。每次官网更新或重新导入后都从新订阅重新
   计算，不能在旧白名单上增删修补。
4. 计算 `expected = source_names - excluded_names`，再比较最终前置组：`expected - actual` 和
   `actual - expected` 都必须为空。另查重并确认顺序稳定；仅比较数量不能发现漏节点或串入 Flower。

如果要生成独立 profile，先记录当前激活 profile、备份原 YAML 并保存 SHA-256；导入为新名称，
不覆盖原 profile。任一静态或运行态检查失败时，停用新 profile 并重新激活原 profile，保留备份。

## 完整链路自动故障转移

本节只用于用户明确需要跨供应商自动切换、并允许普通流量降级到裸前置的方案。用户要求手动选择
供应商或禁止出口变化时，使用 [手动多出口架构](manual-multi-exit.md)，不要套用本节外层 fallback。

当“前置节点本身能上网，但该节点到 NOV 超时”也必须触发切换时，不要只对裸前置节点做
`generate_204`。为每个前置节点各生成一条独立的“前置 -> NOV”代理，再让 `fallback` 探测这些
完整链路。每条链使用相同的 NOV 参数，只改变 `dialer-proxy`：

```yaml
proxies:
  - name: <NOV via Flower node 1>
    type: socks5
    server: <landing-host>
    port: <landing-port>
    username: <landing-user>
    password: <landing-password>
    dialer-proxy: <Flower node 1>
```

对 Flower 和普通订阅的每个真实节点重复生成该条目，再按下面的边界聚合：

```yaml
proxy-groups:
  - name: <Flower to NOV auto>
    type: fallback
    url: https://www.gstatic.com/generate_204
    interval: 30
    timeout: 5000
    max-failed-times: 2
    lazy: false
    proxies: [<NOV via Flower node 1>, <NOV via Flower node 2>]

  - name: <normal to NOV auto>
    type: fallback
    url: https://www.gstatic.com/generate_204
    interval: 30
    timeout: 5000
    max-failed-times: 2
    lazy: false
    proxies: [<NOV via normal node 1>, <NOV via normal node 2>]

  - name: <normal plain auto>
    type: fallback
    url: https://www.gstatic.com/generate_204
    interval: 30
    timeout: 5000
    max-failed-times: 2
    lazy: false
    proxies: [<normal node 1>, <normal node 2>]

  - name: <AI group>
    type: fallback
    url: https://www.gstatic.com/generate_204
    interval: 30
    timeout: 5000
    max-failed-times: 2
    lazy: false
    proxies: [<Flower to NOV auto>, <normal to NOV auto>]

  - name: <normal group>
    type: fallback
    url: https://www.gstatic.com/generate_204
    interval: 30
    timeout: 5000
    max-failed-times: 2
    lazy: false
    proxies: [<normal to NOV auto>, <normal plain auto>]
```

- AI 流量只引用 `<AI group>`：Flower/NOV 优先，普通订阅/NOV 备用；两边都失败就保持失败，候选中
  不得加入裸节点、`DIRECT` 或 `<normal plain auto>`，因此最终出口不会降级。
- 普通境外流量引用 `<normal group>`：平时优先走普通订阅/NOV，NOV 链全部失效后才降级到普通订阅
  裸节点；普通节点的最终出口 IP 可以随故障转移变化，Flower 不得进入该组。
- `<normal to NOV auto>` 可以同时作为 AI 的第二条固定出口路径和普通流量的首选路径；
  `<normal plain auto>` 只能被普通流量的外层组引用。
- `fallback` 按候选顺序选第一个健康项，不是测速选最快；`lazy: false` 让备用路径持续探测，恢复后会
  自动回到更靠前的候选。
- `generate_204` 只验证通用 HTTPS 链路，不等价于 ChatGPT 或 Anthropic 专项可用；最终仍需用目标
  域名请求和同一时段日志验收。

增强文件改完后，必须检查当前 profile 绑定的 `script`。后处理脚本可能用 `upsertGroup` 重建同名组，
把 `fallback` 覆盖回 `select`。最终生成的 `clash-verge.yaml`（`clash-verge-check.yaml` 存在时一并核对）才是验收对象，
不直接编辑它们作为长期修复。

### 延迟优先且减少切换

低延迟选择、tolerance、store-selected、嵌套组健康判断和自然周期验证统一按 [延迟优先参考](url-test-latency-priority.md) 执行。
只在任务涉及自动切换策略、周期或持续连接时启用对应验证；局部域名修复不自动进入长时间观察。

## AI 分流

AI 域名和本地 App 进程要放在规则前面，先于普通国外规则和 `MATCH`：

```yaml
rules:
  - PROCESS-NAME,claude.exe,<AI group>
  - PROCESS-NAME,claude,<AI group>
  - DOMAIN-SUFFIX,openai.com,<AI group>
  - DOMAIN-SUFFIX,chatgpt.com,<AI group>
  - DOMAIN-SUFFIX,oaistatic.com,<AI group>
  - DOMAIN-SUFFIX,oaiusercontent.com,<AI group>
  - DOMAIN-SUFFIX,anthropic.com,<AI group>
  - DOMAIN-SUFFIX,claude.ai,<AI group>
  - DOMAIN-SUFFIX,claude.com,<AI group>
  - DOMAIN-SUFFIX,gemini.google.com,<AI group>
  - DOMAIN,generativelanguage.googleapis.com,<AI group>
  - DOMAIN,aistudio.google.com,<AI group>
  - DOMAIN-SUFFIX,perplexity.ai,<AI group>
  - DOMAIN-SUFFIX,poe.com,<AI group>
  - DOMAIN-SUFFIX,openrouter.ai,<AI group>
  - DOMAIN-SUFFIX,x.ai,<AI group>
  - DOMAIN-SUFFIX,grok.com,<AI group>
  - DOMAIN,copilot.microsoft.com,<AI group>
```

Windows 上如果用户说“所有 Claude App 都算 AI”，可用 `PROCESS-NAME,claude.exe` 粗匹配。若用户只要桌面 Claude App，不要 Claude Code 或 VS Code 插件，改用 `PROCESS-PATH`，避免误伤。

## 订阅重导入恢复

普通“更新订阅”一般不会丢增强配置，因为增强文件绑定在 profile 上。

官网重新导入通常会生成新 UID。旧增强文件可能仍在磁盘，但新 profile 不会自动绑定它们。遇到这种情况，不要只找旧文件；要重新定位新 profile。

沿用已有恢复工具或按以下步骤处理；不为一次恢复默认新建脚本：

1. 读取 `profiles.yaml`。
2. 按 profile 名称或订阅特征找到当前目标订阅，例如 `<normal subscription name>`。
3. 找到辅助订阅，例如 `<Flower subscription name>`。
4. 读取新目标订阅的 `option.proxies / option.groups / option.script / option.rules`。
5. 备份这些增强文件和 `profiles.yaml`。
6. 重新写入：
   - 两条落地链：`<Nov via Flower>`、`<Nov via normal front>`。
   - 两个前置组：`<Flower front group>`、`<normal front group>`。
   - AI 组和 AI 规则。
   - 普通主组默认使用 `<Nov via normal front>`。
7. 按 [入口的刷新与重启规则](../SKILL.md#刷新与重启) 检查并重新生成配置；不直接把 `clash-verge.yaml` 当长期源文件。

恢复脚本如果包含真实订阅地址、节点密码、用户名或落地节点凭据，必须加入 `.gitignore`，不要提交到公开仓库。

## 验证

先看受影响文件，再看对应运行日志。下面的完整 fallback、出口一致性和 select 流程，仅用于相应设计或验收任务；局部修复选取相关检查，不自动遍历全部组。

```powershell
$base = Join-Path $env:APPDATA 'io.github.clash-verge-rev.clash-verge-rev'
$files = @('clash-verge.yaml', 'clash-verge-check.yaml') |
  ForEach-Object { Join-Path $base $_ } |
  Where-Object { Test-Path -LiteralPath $_ }
rg -n -S "Nov|Flower前置|良心云前置|AI网站|PROCESS-NAME,claude" $files
```

`clash-verge-check.yaml` 是原生重新激活时的校验临时文件，激活成功后可能已被 Clash Verge 自动清理，脚本读取前先判存在即可，不把缺该文件当成激活失败。

用 Mihomo 检查最终配置：

```powershell
& '<Clash Verge install dir>\verge-mihomo.exe' -t -f "$env:APPDATA\io.github.clash-verge-rev.clash-verge-rev\clash-verge.yaml"
```

看日志是否命中预期（若 `service_latest.log` 停留在旧日期未随本次请求滚动，改在目标连接保持期间通过 PID 核验后的命名管道查询 `/connections` 或订阅 `/logs`，核实 `rule`、`rulePayload` 与 `chains`）：

```powershell
$base = Join-Path $env:APPDATA 'io.github.clash-verge-rev.clash-verge-rev'
rg -n -S "claude\.exe.*AI网站|using .*Nov|using DIRECT" `
  (Join-Path $base 'logs\service\service_latest.log')
```

### 自动 `fallback` 验收

1. 用 YAML 解析器确认 Flower/NOV、普通订阅/NOV、普通裸节点、AI 和普通外层组各出现一次；确认每个
   NOV 内层组的候选都是逐节点生成的完整链，AI 组没有 `DIRECT` 或普通裸节点。
2. 确认每条 NOV 代理的 `dialer-proxy` 指向对应的单个前置节点；普通外层组的候选顺序只能是
   “普通订阅/NOV 自动、普通裸节点自动”，Flower 不得进入普通外层组。确认所有自动组的 `url`、
   `interval`、`timeout`、`max-failed-times`、`lazy` 均在最终生成配置中。
3. 通过 `external-controller-pipe` 查询 `/version` 和 `/proxies`，只汇总目标组的 `now`、候选 `all`、`alive`、`history`，不打印 `secret`、密码、UUID 或完整代理对象。
4. 受控测试优先使用运行态已经标记 `alive: false` 的候选。不要为了制造故障去破坏线上节点；没有
   安全失败候选时，复制最小配置到临时目录，关闭该配置的 TUN，并使用独立的监听端口、controller
   和 DNS 端口。
5. 主实例 TUN 仍开启时，隔离进程的出站也可能被再次接管。临时配置要用 `interface-name` 绑定当前
   物理出口，并使用已验证可从该物理接口访问的 DNS；再根据隔离 Mihomo PID 的本地地址、
   `Find-NetRoute` 和隔离日志确认没有绕回主 TUN。做不到这些时，隔离测试出现 `EOF`、`SERVFAIL`
   或超时只能记为“测试环境不确定”，不能据此判定 NOV 或前置节点失效。
6. 在隔离配置中分别让 Flower/NOV 和普通订阅/NOV 失效：AI 只能在两条 NOV 路径间切换，全部 NOV
   失效时保持失败；普通外层组应降级到普通裸节点，恢复 NOV 后回到首选 NOV 路径。
7. 测试结束后确认运行态 selector 没有被临时 PUT 覆盖；隔离进程、临时配置和日志清理前先展示清场预览。

合格信号：

- AI 域名或 `claude.exe`：`using <AI group>[<Nov via Flower>]`
- 普通国外流量正常态：`using <normal group>[<normal to NOV auto>]`
- 普通国外流量 NOV 故障态：`using <normal group>[<normal plain auto>]`
- 国内或原本直连流量：`using DIRECT`

### 出口 IP 一致性与隐私验收

1. 对 AI 的 Flower/NOV、AI 的普通订阅/NOV，以及普通流量当前的 NOV 首选路径，分别通过同一个出口
   回显服务发起请求。把返回值保存在进程内变量中，规范化后只比较是否相等，不把原始 IP 输出到
   终端、日志、报告或验收文件。
2. 报告只写布尔结果和路径状态，例如 `AI_NOV_PATHS_SAME_EXIT=true`、
   `ORDINARY_USES_NOV=true`；不得写实际 IPv4/IPv6 地址，也不得用节点名称代替出口回显证据。
3. 正常态下三条 NOV 路径应得到同一最终出口。普通流量降级到 `<normal plain auto>` 后出口可以变化，
   但必须同时确认 AI 仍停留在 NOV 组，不能因普通流量的降级而暴露 AI 到普通节点。
4. 若请求工具、异常堆栈或调试日志会自动打印响应正文，先改为只在内存中解析并输出比较结果；无法
   避免原始 IP 落盘时停止该验收，不以泄露敏感网络信息换取结论。

### 浏览器 DNS 隐私验收

仅在 DNS 隐私诊断或验收任务中执行，按实际浏览器和分流取证。

1. **核对设置。** 读取当前 profile、生成配置、系统代理、TUN、物理接口/地址族、浏览器安全 DNS，
   以及 Fake-IP 过滤、nameserver、fallback、nameserver-policy、proxy-server-nameserver、
   fallback-filter 和 respect-rules。普通检测站的随机域名可能走另一组，结果只代表其自身路径；
   递归解析器使用 IPv6 也不等于本机 IPv6 泄露。
2. **关联请求与路由。** 保持日常设置，在同一窗口关联实际浏览器的页面、认证及资源请求、目标域名、
   连接元数据、命中规则/完整链和 DNS 事件，排除其他后台流量及节点引导解析。后台匿名 HEAD、opaque
   或未认证响应只作辅助。HTTP CONNECT/SOCKS5 可交给代理端解析，须结合元数据和版本实现判断；
   业务链正确不证明 DNS 同路，respect-rules 也可能按解析器目的地址选路。核对有效策略及日志，确认
   查询进入哪些解析器、连接走 DIRECT/前置/完整出口；main/fallback 可并发，海外答案不排除国内查询。
   DoH/DoT 的加密与出口分别判断；可用经核实的只读 debug 订阅，不改全局 log-level。
3. **区分解析方式。** Fake-IP 是本机占位地址，按当前版本核对 A、AAAA、HTTPS/SVCB 和过滤例外。
   诊断备用真实解析时使用已核实接口，标明是否绕过 Fake-IP；随机子域虽可避开部分缓存，却不代表
   真实业务域名。人工解析、普通检测站及改变设置的对照单列，不能当作日常浏览器泄露证据。
4. **限定结论。** 无目标 DNS 日志或无 53 包可能来自缓存、代理端解析、独立 DoH 或观察不足。
   进一步排除外发时，验证物理出口抓包能力、覆盖 UDP/TCP 53，并以解析事件和端点路由核对 DoH/DoT；
   抓包不可用时交付有限结论。目标查询已在预期代理之外外发即为该次暴露，无需收到应答。
   分别报告“已观察到外发”“本轮未观察到”“证据不足”，注明窗口与缓存/DoH 限制；Fake-IP、正确
   业务链或短时日志不支持全时段零泄露及防风控保证。只读诊断保持设置；有确认缺口再按现有授权
   提出或实施最小修改，不因检测站结果全面改 DNS、换指纹浏览器或遍历无关节点。

Mihomo `v1.19.32` 的相关实现：[Fake-IP 查询处理](https://github.com/MetaCubeX/mihomo/blob/v1.19.32/dns/middleware.go)、
[主 DNS 与 fallback](https://github.com/MetaCubeX/mihomo/blob/v1.19.32/dns/resolver.go)、
[SOCKS5 目标地址](https://github.com/MetaCubeX/mihomo/blob/v1.19.32/adapter/outbound/socks5.go)。
其他版本核对对应实现，不套用本机节点或上游结论。

### 手动 `select` NOV 链验收

1. 用 YAML 解析器确认目标组各只定义一次；普通前置组与当前目标订阅过滤后的完整节点集合严格
   相等，且不含元信息、Flower、注入 NOV 或旧链条。
2. 确认 AI 组候选恰好是两条 NOV 链、普通主组候选恰好是普通订阅 NOV 链，两条代理的
   `dialer-proxy` 正确。扫描全部规则和活动组引用，确保没有流量仍指向旧的 `自动选择`、
   `故障转移`或裸前置；旧组可以保留为未引用定义。
3. 通过 controller 查询 `/proxies`，确认所有目标手动组均为 selector，且 `all` 与静态 YAML 一致。
   对每个待测候选执行 `PUT` 后重新 `GET`，只有 `now` 精确等于所选项才继续请求。
4. AI 组分别选择 Flower 链和普通订阅链，向 OpenAI/ChatGPT 与 Anthropic/Claude 发起真实请求；
   普通国外站点必须命中普通订阅 NOV 链，国内站点仍命中 `DIRECT`。用同一时段服务日志确认
   `using <group>[<chain>]`，不能只凭 selector 显示或通用 204 探测宣称完成。
5. 共享性验证至少选两个不同的普通前置节点 A、B；每次分别测试普通国外流量和 AI 的普通订阅
   分支，确认两者都随同一个 `<normal front>.now` 变化。结束前读回选择，仍为本次临时值才恢复原值并复查；用户已另行改选则保留，按[网络诊断](network-diagnostics.md)的并发恢复规则收尾。

如果生成配置仍是旧内容，先核对当前 profile 绑定、生成错误和后处理脚本，再使用经核实可用的后台刷新方式。按入口的刷新与重启规则处理，不由文件未刷新直接推出需要重启 GUI。


## DNS 持久源与覆盖顺序

以下顺序已在 Clash Verge Rev `v2.5.8` 核对源码（`v2.6.0` 也已观察到同名字段覆盖脚本输出的相同行为）；其他版本先核对实际生成顺序与对应源码，不直接套用本节结论。

1. **先核来源，不先改脚本。** DNS 未生效或需要主动修改 DNS 时，依次读取 `verge.yaml`（`enable_dns_settings` 与 `profile_dns_settings`）、当前 profile、其绑定的 `script` 输入与输出、应用目录下的 `dns_config.yaml`、最终 `clash-verge.yaml` 和当前运行态。先确认目标字段实际由哪一层提供；未确认覆盖来源前不得只改 `config.dns`。
2. **理解 2.5.8 的顺序与覆盖边界。** 先加载订阅并应用全局 DNS 页面字段，记录 `dns_config.yaml` 实际提供的非空 DNS 字段；再执行全局与 profile 的 merge/script，最后恢复这些受管字段。因此同名字段以 DNS 页面为准，页面未提供的字段仍可来自订阅或脚本。不要把“脚本已执行”当作字段已生效，也不要把“全局 DNS 开关关闭”当作排除其他覆盖源。
3. **按 profile 判断 DNS 页面开关。** 该开关按 profile UID 保存在 `verge.yaml` 的 `profile_dns_settings` 中，不能只读全局总开关或另一个 profile 的状态。开关关闭时，继续核对 merge、全局 script、profile 绑定和实际生成顺序；仍有差异时追到真实来源，不能把关闭状态直接判为根因。
4. **修改共享 `dns_config.yaml` 前核查跨订阅缺组风险。** `dns_config.yaml` 由所有开启 DNS 覆写的订阅共用。为当前订阅新增专用分组（如独立地区池或站点分组）并准备在 `nameserver-policy` 中写成 `https://.../dns-query#<新分组名>` 时，修改前先按 `verge.yaml` 的 `profile_dns_settings` 列出全部开启 DNS 覆写的其他订阅，再经 `profiles.yaml` 核查这些订阅及其增强源是否定义了该分组；若其他订阅缺少该分组，直接写入共享 `dns_config.yaml` 会导致切换到那些订阅时配置校验失败或解析异常。同时也不要只在当前订阅脚本里修改 `config.dns.nameserver-policy` 就假定会生效——当 `dns_config.yaml` 已提供非空 `nameserver-policy` 时，原生重新激活后会用共享文件把脚本里的新增项盖掉。发现跨订阅缺组时，停在写入前并向用户给出两种明确选择：
   - **兼容写入共享 DNS**：更新 `dns_config.yaml` 的同时，为其他开启 DNS 覆写的订阅补齐同名的隐藏别名组（如 `type: select`、`hidden: true`，指向该订阅已有可用组），并分别核对这些订阅的生成配置或离线预演结果；
   - **只改当前订阅分流、不动共享 DNS**：若目标流量经本机 HTTP/SOCKS5 代理转发（域名由远端代理节点解析）或用户不愿联动改动其他订阅，则保持 `dns_config.yaml` 原样不变，只在当前订阅增强源修改分流规则，并在验收与记录中注明未新增独立 DNS 策略及其边界。
5. **修改持久源。** 确认无跨订阅缺组或已选定兼容方案后，需要长期保留的 DNS 修改写入 `dns_config.yaml`，保留其现有非空字段、无关配置和其他 DNS 服务器；同一 DNS 键由页面提供时按整键替换，不自动逐项合并列表或策略，修改前须显式保留仍需的条目。不要直接编辑 `clash-verge.yaml` 作为长期修复，也不要用生成文件反向覆盖持久源。订阅自带的 DNS 保护和脚本兼容规则仍按下一节执行。
6. **核对最终行为。** `respect-rules`、`nameserver-policy` 和 fake-IP 例外以合并后的最终 DNS 配置为准，不能只看源文件或脚本片段判断实际路由。重新生成后核对最终配置（`clash-verge-check.yaml` 存在时一并核对）中目标字段的来源、值和引用，再按需运行 Mihomo 语法检查；涉及实际解析路径时，另按浏览器 DNS 隐私验收取证。

版本依据：[2.5.8 增强顺序与 DNS 合并](https://github.com/clash-verge-rev/clash-verge-rev/blob/v2.5.8/src-tauri/src/enhance/mod.rs)、
[2.5.8 DNS 覆写状态](https://github.com/clash-verge-rev/clash-verge-rev/blob/v2.5.8/src-tauri/src/config/dns.rs)。

### 未开嗅探时放开多级子域 Fake-IP 过滤

部分长连接或中继客户端依赖 DNS 返回多个真实边缘 IP 做故障切换；在 Fake-IP 黑名单模式下，Mihomo 默认只为每个主机名返回一个占位假 IP，链路波动时容易触发边缘地址耗尽。需要放开此类域名的假 IP 过滤并单独分流时，按以下五点配套配置：

1. **多级子域必须使用 `+.` 前缀**：在 `fake-ip-filter` 中写成 `+.example.com` 才能匹配 `a.b.example.com` 等多级子域；`*.example.com` 在 Mihomo 中只匹配一级子域，会导致多级子域继续返回假 IP。
2. **同步配置目标分组的加密 DNS 策略**：在 `nameserver-policy` 中为该域名及关联中继域名显式指定海外加密 DNS 与目标代理组（如 `https://.../dns-query#<目标组>`），避免放开假 IP 后落回默认或国内解析器，也避免与 AI 专属 `#<出口组>` 策略互相覆盖。若多订阅共用 `dns_config.yaml` 且其他开启 DNS 覆写的订阅未定义本次新建的专用分流组，保持共享 `dns_config.yaml` 中的 `#<分组>` 指向各订阅共有的既有前置组（或按上节补齐兼容别名组），仅把数据连接分流规则指向新专用组。
3. **未开启流量嗅探（`sniffer`）时必须补进程加目标端口规则**：配置未开启 `sniffer` 且进程识别可用时，客户端拿到真实 IP 后直接按 IP 建连，Mihomo 看不到域名，纯 `DOMAIN-SUFFIX` 规则会漏匹配。应在本地回环/私网直连规则和 AI 专属规则之后、普通订阅规则与 `MATCH` 之前，使用 `AND,((PROCESS-NAME,<proc>),(DST-PORT,<port>))` 精确匹配该客户端及附带边缘探测进程的目标端口，再保留 `DOMAIN-SUFFIX` 作为兜底；不要把同时访问其他高风控接口的整进程直接划入新分组。
4. **隧道与 WebSocket 长连接固定 TCP 传输并改走纯 TCP `fallback` 组**：`cloudflared` 等隧道客户端在 `auto` 协议模式下默认优先连接 `QUIC`（UDP），经代理节点转发时易因 UDP NAT 空闲回收周期性断流（如 `timeout: no recent network activity`），低频超时未必达到客户端短窗口自动降级阈值，且临时降级到 `HTTP/2` 后通常会在固定有效期（如 24 小时）届满时重新切回 `QUIC`。同时，普通订阅的 `url-test` 自动测速池若混入 `hysteria2`、`tuic` 等 UDP 跳端口节点，单次轻量 `generate_204` 探测往往测得低延迟而抢占首选，但长连接流在跳端口或无线网络下易抖动超时，且 `url-test` 因小幅延迟差切换节点时，若客户端开启了切换自动断连（如 Clash Verge 的 `auto_close_connection: true`），核心会主动关闭活动长连接。处理此类长连接中继时：
   - 在隧道客户端配置中显式固定 TCP/HTTP/2 传输（如 `TUNNEL_TRANSPORT_PROTOCOL=http2`），并在上述 TCP 转发规则前增加 `AND,((PROCESS-NAME,<proc>),(NETWORK,UDP),(DST-PORT,<port>)),REJECT` 双重阻断同端口 UDP 回退；
   - 从当前订阅节点中动态筛除 `hysteria2`、`tuic`、`wireguard` 等 UDP 协议节点，仅保留纯 TCP 传输节点（如 `vless`、`trojan`、`vmess`、`ss`），按稳定低延迟地区（如 BGP 专线）优先的确定顺序组成独立的 `fallback` 故障转移组（可设 `hidden: true` 保持界面原有手动分组整洁；同步导出移动端离线快照时保留该组与对应域名规则，移除桌面进程规则），使当前节点正常时不因延迟微调无故切线，节点真正失联时再自动顺延切换。
5. **核对多版本持久源差异与进程内存缓存**：不同版本 Clash Verge Rev 的 DNS 覆写细节可能存在差异（例如 `dns_config.yaml` 与生成配置的过滤项和解析策略一致，但 `respect-rules` 等单项值不同），须按上节同步更新有效持久源（如绑定脚本与 `dns_config.yaml`，保留原有列表项不整段覆盖），原生重新激活后核对最终生成配置（`clash-verge-check.yaml` 存在时一并核对）并通过 `verge-mihomo -t` 校验。运行中的长连接客户端可能在进程内存中缓存旧假 IP，单次平滑重连未必立即刷新其内存地址池；验收时应分开说明“连接已改走新分组”“域名可解析出多个真实地址”和“客户端是否实际已用真实地址完成注册”，不把旧缓存重连写成真实地址已生效。

## 订阅 DNS、脚本异常与应用受管字段

以下机制已在 Clash Verge Rev `v2.5.6` 核实；其他版本先核对实际行为与对应源码。

1. **核对当前订阅的有效 DNS 覆写。** 全局开关开启不代表本次生成会覆写 DNS：订阅带有自定义
   DNS 时，保护机制可能阻止未经本次会话确认的覆写。检查目标订阅选项、原始 DNS 和脚本实际输入，
   不从全局偏好推断脚本已经收到默认字段。脚本需要兼容缺省值时，只在字段缺失或为 null 时补入
   适用默认值；例如依赖 blacklist 语义的脚本可补 `fake-ip-filter-mode: blacklist` 与空
   `fake-ip-filter`。保留显式模式、已有过滤项和 DNS 服务器，不把显式不兼容值改成默认值；
   不为消除报错关闭订阅 DNS 保护。验证缺省输入、已有设置和明确不兼容输入三种情况。
2. **追查 JSON 表象下的脚本原始异常。** `expected value at line 1 column 1` 可能是脚本抛错后，
   错误包装再被当作 JSON 解析的结果。结合绑定脚本、生成日志及隔离复现查原始异常，不能仅凭该
   提示认定 YAML 损坏。脚本中断可能使前置组未生成、旧链条未清除，继而报缺组或无效
   `dialer-proxy`。修复后重跑生成过程并核对引用完整性，不能只向生成文件补一个同名组。
   复现只用必要输入，凭据留在内存或受保护的本地测试文件，不输出完整配置。
3. **按应用设置归属维护 TUN 字段。** 出现“应用设置接管、值已丢弃”提示时，核对该版本的受管
   字段、应用保存值与最终生成值。`tun.route-exclude-address` 等字段会被应用设置恢复，保存的空
   列表也可能覆盖增强值。沿用准确授权，通过应用 TUN 设置或已核实的受支持接口迁入所需值，保留
   其他 TUN 参数；核对保存值、生成值及运行态后，移除订阅 merge/script 中重复定义。应用级设置
   作用于所有订阅，迁移前说明范围；如与原来的单订阅要求不符，先明确取舍。前台操作或可能重载
   网络前先告知动作及连接影响，不直接编辑生成 YAML 作为修复。

版本依据：[DNS 保护与有效覆写](https://github.com/clash-verge-rev/clash-verge-rev/blob/v2.5.6/src-tauri/src/config/dns.rs)、
[脚本异常处理](https://github.com/clash-verge-rev/clash-verge-rev/blob/v2.5.6/src-tauri/src/enhance/script.rs)、
[增强与受管字段恢复](https://github.com/clash-verge-rev/clash-verge-rev/blob/v2.5.6/src-tauri/src/enhance/mod.rs)、
[受管 TUN 字段](https://github.com/clash-verge-rev/clash-verge-rev/blob/v2.5.6/src-tauri/src/constants.rs)。

## 增强文件与安全刷新

以下机制已在 Clash Verge Rev `v2.5.10` 核实；其他版本先核对实际行为与对应源码。

1. **序列型增强 YAML 必须保留三键并查重。** `proxies`、`groups`、`rules` 增强文件按固定 `SeqMap` 结构解析，要求 `prepend`、`append`、`delete` 三个键全部存在（无默认值）。漏写任意一键时，该增强文件解析失败并被静默丢弃（后续按空的 `SeqMap` 处理），不会提示清晰的 YAML 语法错误，可能导致依赖这些条目的后处理脚本报错中断或生成错误配置。修改前保留无关条目及既有同步注释标记（如起止注释块），无条目的键显式写成 `[]`。写入前用严格 YAML 解析器拒绝重复键，检查代理名、组名及两者之间无重名，并确认新增条目恰好出现一次、来源与类型正确，不依赖脚本内去重掩盖重名。
2. **增强 YAML 与后处理脚本联动修改时固定顺序。** 后处理脚本按排除法归类订阅节点时，先改增强 YAML 会产生中间态：旧脚本会把新增节点误归入已有供应商的自动测速池。同时改两个文件时，先原子替换脚本，再原子替换增强 YAML；回滚顺序相反，先恢复 YAML，再恢复脚本。每次替换前核对目标文件与预演时的原内容一致，防止覆盖并发修改。
3. **写前离线核对三种状态与精确数量。** 正式写入前在内存中按实际增强顺序预演（注意 `v2.5.10` 的 `use_seq` 会把新增代理插到首个 `select` 组候选前部，预演应覆盖该步骤以防遗漏手动组候选顺序变化）：① 原脚本 + 原 YAML 完整复现当前生成配置；② 新脚本 + 原 YAML 不引入非预期变化（仅做新节点兼容时与原配置一致，含预期脚本修复时只出现预期差异）；③ 新脚本 + 新 YAML 的代理总数、组数、规则数、新增条目和原有自动组候选与预期逐项精确相等。不用模糊下限（如 `>= 400`）替代精确核对，订阅节点变化时按当前订阅重新计算预期值。
4. **生效优先用原生“重新激活订阅”，避免用冷启动代替刷新。** 原生“重新激活订阅”（`enhance_profiles`）先校验检查配置，通过后再写入并应用运行配置（重载失败时仍可能触发核心重启）；而退出重开或冷启动会先写入运行配置再校验，校验失败时可能改用缺少订阅节点和分流规则的应用基础配置，导致代理失效与断网。修改持久增强源后，优先使用经核实可用的原生重新激活方式；未确认有可用后台调用入口时，请用户在界面点一次“重新激活订阅”，不自行假定外部接口，也不默认强杀 GUI。确需重启时，先完成上述离线预演并保留完整回滚备份，再按正常退出和启动流程执行。

版本依据：[SeqMap 三键与自动插入](https://github.com/clash-verge-rev/clash-verge-rev/blob/v2.5.10/src-tauri/src/enhance/seq.rs)、
[增强文件读取与丢弃](https://github.com/clash-verge-rev/clash-verge-rev/blob/v2.5.10/src-tauri/src/enhance/chain.rs)、
[缺失项退回空 SeqMap](https://github.com/clash-verge-rev/clash-verge-rev/blob/v2.5.10/src-tauri/src/enhance/mod.rs)、
[原生重新激活与基础配置回退](https://github.com/clash-verge-rev/clash-verge-rev/blob/v2.5.10/src-tauri/src/core/manager/config.rs)、
[冷启动校验与回退调用](https://github.com/clash-verge-rev/clash-verge-rev/blob/v2.5.10/src-tauri/src/config/config.rs)。

## 常见坑

- 同名旧增强文件还在，但新导入 profile 没绑定它。
- `script` 环境不一定能读本地文件。需要跨订阅复制节点时，更稳的是把选中节点写进 `proxies` 增强文件。
- 一个落地节点如果要走两个不同前置，应该创建两个同参数、不同 `dialer-proxy` 的代理条目。
- 进程匹配可能误伤。`PROCESS-NAME,claude.exe` 会覆盖桌面 Claude、Claude Code、VS Code 插件里的 Claude。
- 命名管道临时切换在 `finally` 中先读回，仅恢复仍为本次临时值的选择并复查；用户已改选则保留，不能只假定 PUT 已成功。
