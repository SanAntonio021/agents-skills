# 机构联合登录（SAML / Shibboleth / CARSI）

先读 [生命周期参考](cdp-lifecycle.md#登录与用户接管)。本页说明出版商机构登录链路上的属性释放同意页怎样在后台处理，以及名单怎样维护。

## 授权来源与边界

学校认证页可能列出要发给出版商的信息。Broker 在提交前逐项检查，提交后核对是否回到目标文章。该授权不包括其他数据共享或新增法律承诺。

1. 认证站必须是名单中已核实的学校图书馆 IdP 主机，页面与当前标签的 HTTPS 来源一致。只使用本标签紧邻进入发现服务或学校认证前的 HTTPS 来源。回到外部站点即开始新一段记录，不沿用上次的 SAML 请求或父标签的来源。
2. 优先核对当前 SAML 请求的服务标识。标识和来源同属名单内出版商时用 `saml_request_issuer`，出版商换用自己域名下的新标识时用 `publisher_host_and_history`。未观察到标识时才按页面服务名和来源，或直接按来源匹配。名单内允许身份类别、所属机构和匿名标识，已核实的使用条款声明页按明示类别处理。
3. 名单外服务只允许结构明确的属性释放页。请求只能含 `affiliation` 和/或 `organization`，本标签紧邻的 HTTPS 来源与 HTTPS 标识必须有相同的注册主域名，按[公开后缀表](public_suffix_list.dat)计算，包含私有后缀。满足时记录 `https_same_registrable_domain`。缺少来源、已知标识与来源不符、匿名标识、权限声明、个人信息和未知属性均不适用。
4. 属性释放表单必须唯一，目标为同源 HTTPS POST，只有一个同意按钮。只选记住本服务。没有该项时切回不记住或取消预选的全局记住。不能确认全局选项已取消时停止。提交前复查页面和属性，变化时不提交。

陌生服务的标识与来源跨域时停止提交。可核实标识时返回 `handoffRequired:false`，保留当前任务供助手核实。助手用脱敏 `spEntityId` 查公开 MDQ 或 eduGAIN，核实服务、完整标识与实际出版商域名的对应关系后，才将准确条目写入本机名单，并在原标签重试一次 `/access`。不得依据跳转地址猜测或把共享托管域名加入 `hosts`。无法核实时交用户决定。

以下情况停止提交，除可先核实的跨域标识外，交给用户，返回 `state:"attribute_consent_required"`、`handoffRequired:true` 及原因：

| `reason` | 含义 |
|---|---|
| `personal_attributes` | 请求了姓名、邮箱、学号或工号、手机号等个人属性，`blockedCategories` 给出类别 |
| `attributes_not_allowed` | 请求了权限声明（entitlement）或认不出的属性 |
| `sp_unverified` | 服务提供商不在名单中，或本标签不是从该服务提供商来的；`spEvidence` 给出原因（如 `saml_issuer_unlisted`、`came_from_unlisted_host`、`no_evidence`） |
| `idp_unverified` | 页面来源与标签不一致，或认证站未核实 |
| `attributes_unparsed` | 页面结构解析不出可靠的属性清单 |
| `ambiguous_form`、`ambiguous_accept`、`insecure_form` | 表单不唯一、找不到唯一的“同意”按钮，或不是同源 HTTPS POST |
| `unsafe_remember`、`form_changed` | 无法安全选择记住范围，或表单在提交前变化 |
| `already_attempted` | 本任务已在这一页同意过一次，不重放 |

脱敏结果可含 `consentType`（`attribute_release` 或 `terms_of_use`）、属性类别、服务提供商 ID、`spEvidence` 和去除查询参数等敏感信息的服务标识，不含属性值；停下时也给出这些字段，便于判断原因。同一路径上的不同 Shibboleth 步骤（URL 的 `execution` 不同）各算一页，各自只尝试一次。

## 从文章页进入学校认证

1. 在日常 Edge 后台打开原文，先查机构授权提示和正文访问权限。需登录时从文章页选择 Institutional Sign In、Access through your institution 等机构入口，避开个人登录。IEEE 的入口见下方实测记录。
2. 在出版商面板或发现服务中优先按本机 `defaultIdentityProvider` 对应的已确认校名检索，匹配时统一 `&` 与 `and`、`Tech` 与 `Technology`，核对完整校名和认证域名。多项有歧义时停下，不默认选择第一项。
3. 到学校认证页后调用本标签的 `/access`，传 `maxSteps:6`。遇可见验证码或人机挑战交用户完成。返回后核对原文和机构权限，再由同一浏览器里的 `paper-download` 执行 `resume` 或 `acquire`。若已通过通用浏览器下载，核对 PDF 后用 `zotero_archive.py` 归档，不对未完成的会话执行 `finalize`。

## 链路与 `maxSteps`

`POST /v2/tabs/{targetId}/access` 带 `maxSteps`（1–6，默认 1）时，Broker 在一次请求里依次处理：同意页 → 等页面跳转（含 SAML 自动提交页）→ 密码页（浏览器自动填充或[本机凭据助手](cdp-lifecycle.md#本机凭据助手)）→ 等页面跳转 → 回到服务提供商。每一步之后重新判断页面，所以同意页出现在密码页之前或之后都能处理。步数用完时只观察、不再动作。结果附 `steps`，列出每步的 `state` 和 `loginMethod`。

UESTC 的实际顺序（2026-11-23 真实页面核实）：IEEE 文章页 → Institutional Sign In → “Access Through University of Electronic Science & Technology of China”（IEEE 自己的机构面板，不经过独立的 CARSI 发现服务页）→ `idp-lib.uestc.edu.cn` 的使用条款声明页（首次出现，接受后 IdP 会记住）→ 同一主机的“信息发布”属性释放页（只释放 `eduPersonScopedAffiliation`，提供“信息变化时再提示”的本服务记住选项）→ 回到 IEEE，页面显示 “Access provided by: University of Electronic Science and Tech of China”。两次实测都没有出现 `idas.uestc.edu.cn` 密码页，推测浏览器里已有统一身份认证会话；会话过期时密码页会插在中间，这条路径只用合成页面测过。IEEE 的 SAML 请求通过重定向发出，到达 IdP 时 URL 只剩 `execution` 参数、referrer 为空，所以服务方只能从重定向链上的 `SAMLRequest` 取证。

## 名单维护

名单在 [federated-providers.json](federated-providers.json)，分为 `serviceProviders`、`discoveryServices` 和 `identityProviders`，每项写 `id`、`names`（页面上显示的服务名）、`hosts`（主机，含子域），SP 可再写 `entityIds`。本机补充写在 `%LOCALAPPDATA%\web-access\federated-providers.local.json`。同一 `id` 的名称、主机、登录主机和服务标识合并去重。本机可用 `defaultIdentityProvider` 指定 `identityProviders` 中的一项 `id`，未指定或无匹配时不设默认值。`autoConsentCategories` 只能缩小允许范围。

IEEE、Elsevier、Springer、ACM 的标识已通过 InCommon 核实。Wiley Online Library 使用 OpenAthens / SeamlessAccess 元数据中的 `https://onlinelibrary.wiley.com/shibboleth`，带 `sp.` 前缀的另一条属于 Cochrane。Optica、CNKI、IOP、Taylor & Francis、APS、ACS、RSC 和 SAGE 采用 eduGAIN 记录。AIP 与 INFORMS 暂只列域名，不猜标识。

Clarivate 的服务标识为 `https://sp.tshhosting.com/shibboleth`，访问来源可为 `webofknowledge.com`，不得把共享托管域名 `tshhosting.com` 当成出版商来源。学校的 Web of Science 登录尚未跑通。同一会话已同意并回到出版商仍报机构登录错误时，记录 `access_unavailable`，停止重跳学校认证页。
