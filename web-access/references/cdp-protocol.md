# CDP Proxy v2 协议参考

先读 [CDP 文档入口](cdp-api.md)。本页定义连接、task、tab、健康检查、错误码和隔离边界；启动恢复见 [生命周期参考](cdp-lifecycle.md)，页面动作见 [交互参考](cdp-interaction.md)。

## 连接与通用规则

- Windows 默认用 `existing` 连接日常 Edge，HTTP Broker 为 `http://127.0.0.1:3456`，CDP 端口从 `DevToolsActivePort` 动态读取。
- 显式选择 `managed` 时使用独立的受管专用 Edge，HTTP Broker 为 `http://127.0.0.1:3458`，CDP 端口为 `9222`。两种模式不自动互换。Chrome Broker 使用 `http://127.0.0.1:3457`。
- `web-access` 是唯一浏览器执行层；`paper-download` 通过 HTTP Broker 创建后台任务、探测访问及下载，不自行启动或修复浏览器。
- Proxy 只绑定 `127.0.0.1`，只接受匹配端口的 `127.0.0.1`/`localhost` Host。
- 带 `Origin` 的请求被拒绝；Proxy 不返回 CORS 许可头。
- `/health`、`/capabilities` 和创建 task 之外的 `/v2` 请求都要发送 `Authorization: Bearer <taskToken>`。
- 所有 POST/DELETE 都要发送 `Content-Type: application/json` 和 `Idempotency-Key`。
- token 不能进入 URL、日志、错误信息或交付文本。

同一个 `Idempotency-Key` 与完全相同的 method、path、query、body 组合只执行一次。相同 key 配不同请求返回 `409 IDEMPOTENCY_CONFLICT`。mutation 的 CDP 命令开始后超时返回 `504 UNKNOWN_RESULT`；同 key 可重放该结果，但不得换 key 原样重试。

## 协议探测

### `GET /health`

读取 Broker 进程及其已知连接状态，本身不证明目标站点可访问。下面是默认 `existing` 模式的字段形状示例，不是本机验收记录；探针未执行时 `passed` 可为 `null`：

```json
{
  "service": "web-access-cdp-proxy",
  "status": "ok",
  "protocolVersion": 2,
  "connected": true,
  "browser": {"id": "edge", "label": "Microsoft Edge"},
  "profileMode": "existing",
  "managedProfile": false,
  "managedInstanceId": null,
  "brokerVersion": "<current-broker-version>",
  "cdp": {"connected": true, "connecting": false, "port": 0, "wsPathAvailable": true},
  "httpDiscovery": {"required": false},
  "controlProbe": {"passed": true, "checkedAt": "<probe-time>", "background": true},
  "activeTasks": 1,
  "managedTabs": 2,
  "claimedTabs": 1
}
```

示例中 `cdp.port` 的 `0` 仅为占位，`existing` 模式实际使用运行时发现的端口。默认前检为 `check-deps.mjs --browser edge --json`，需要隔离时添加 `--mode managed`。确认 `ready:true`、Edge 身份、实际模式与控制探针结果后再继续。`status:"ok"` 只表示 Broker 存活。HTTP `/json/version` 返回 404 仅表示 HTTP 发现接口不可用；继续用 WebSocket 执行 `Browser.getVersion` 和后台建 tab 探针，不能据此单独判定 CDP 失效或重启 Edge。

### `GET /capabilities`

返回协议版本、snapshot/action/wait、`screenshot`、`download`、`access`、iframe 能力、任务上限、Broker 版本、Profile 模式和明确不支持项。`userTabsVisible` 保持为 `false`。`tabClaim.enabled` 在 `existing` 模式为 `true`，在 `managed` 模式为 `false`。iframe 能力包含 `/frames`、只读 `/frame-text`、带可选 `frameId` 的 `/eval`、坐标 `/click-at` 及最大嵌套层数。调用方必须确认 `protocolVersion === 2`、浏览器身份为请求目标且 `profileMode` 与请求模式一致，默认是 `existing`。`brokerVersion` 表示运行中的 Broker 版本。版本与安装文件不同时，`existing` 模式按运行版本实际声明的能力工作。`managed` 模式仍要求使用该模式预期的 Broker 版本。新增接口须先核对能力声明。接口缺失时报告环境或版本缺口。

## Task

### `POST /v2/tasks`

请求 body 为 `{}` 或调用方自用的元数据对象。Proxy 当前不持久化元数据。返回：

```json
{
  "taskId": "task_...",
  "taskToken": "256-bit-base64url-token",
  "state": "active"
}
```

单个 Proxy 最多同时保留 32 个非终态 task。

### `GET /v2/tasks/{taskId}`

返回 task 的 `state`、`tabCount` 和 `lastActivity`。只能使用同一 task 的 token。

### `POST /v2/tasks/{taskId}/handoff`

```json
{"targetId":"TARGET_ID"}
```

Proxy 先阻止新操作、取消 wait、等待在途 target 操作结束，再激活准确 tab；激活成功后，若浏览器窗口已最小化会先恢复，并在 Windows 上尽量把目标浏览器窗口提到前台，响应附带 `windowFocused`（`true` 已前置、`false` 未能前置、`null` 当前环境未尝试）。恢复或前置窗口失败不会令 `handoff` 失败，也不会撤回 `handoff` 状态；返回 `windowFocused: false` 时仍应提醒用户手动切换到浏览器窗口。状态变为 `handoff` 后，所有页面读取和修改都返回 `409 TASK_IN_HANDOFF`。Agent 在 handoff 期间不得读取页面。

如果 `Target.activateTarget` 在 CDP 命令开始后超时，请求返回 `504 UNKNOWN_RESULT`，但 task 保持 `handoff`，不会退回 `active`。这是 fail-closed 行为：不得读取或修改页面；先查看 task 状态，由用户完成接管后再 `resume`。操作边界见 [登录与用户接管](cdp-lifecycle.md#登录与用户接管)。

### `POST /v2/tasks/{taskId}/resume`

Body 为 `{}`。只有 `handoff` task 可以恢复，且至少一个自建或已认领的 tab/popup 必须仍存在。响应含 `snapshotRequired: true` 和仍归属该 task 的 `targetIds`；所有旧 ref 都已失效。恢复后重新读取这些页面状态，再继续原任务。没有剩余的自建或已认领页面时，返回 `409 NO_OWNED_TABS`。

### `POST /v2/tasks/{taskId}/complete`

```json
{"keep":false}
```

- `keep:false`：关闭来源可证明为该 task 创建的 tab 和继承的 popup。已认领的页面及其派生 popup 只断开 session 并释放归属，页面继续打开。
- `keep:true`：从 Proxy 释放所有该 task 的 tab，保留给用户。
- `completed` 是终态；重复完成返回相同终态结果。

`complete` 只允许在 `active` 状态调用。处于 `handoff` 时必须先 `resume`；不能用 `complete` 绕过 handoff 的页面禁读屏障。

没有常驻进程或 REPL 内存的终端调用方跨命令或跨轮执行 `handoff -> resume` 时，可将 `{taskId, taskToken, targetId}` 暂存在系统 `TEMP` 下本任务独立、仅当前用户可读写的临时 JSON 文件中，并在后续调用时读取。该文件不得放入仓库或共享目录，令牌不得出现在 stdout、stderr、URL、日志、错误信息或交付文字中。任务确认 `complete`、取消或过期且旧状态不再需要后删除文件并确认文件已消失；等待用户或子任务本轮结束不算业务终止，详见[登录与用户接管](cdp-lifecycle.md#登录与用户接管)。

如果关闭或释放 tab 的 CDP 命令超时，task 仍进入终态 `completed`，请求返回 `504 UNKNOWN_RESULT`，同一幂等 key 重放仍返回同一结果。Proxy 会移除所有剩余归属；对应 tab 可能因晚到关闭结果而关闭，也可能作为用户 tab 保留，调用方不得假设其最终开关状态。

`DELETE /v2/tasks/{taskId}` 等价于 `complete` 的 `keep:false`。

状态机为 `active -> handoff -> active -> completed`，另有终态 `expired`。active 30 分钟无操作、handoff 30 分钟未恢复都会过期并把尚存 tab 释放给用户。终态幂等记录默认保留 5 分钟。30 分钟是控制权时限，页面不会因此关闭；稍后回复仍可用同一 Edge 的新任务页复用登录态。原 task 已过期或记录已回收时不反复 `resume`，按[登录与用户接管](cdp-lifecycle.md#登录与用户接管)恢复业务进度，不认领遗留用户页。

## Tab

### `POST /v2/tabs`

```json
{"url":"https://example.com","background":true}
```

每个任务默认用 `background:true` 新建自有 tab，不导航或激活用户原有页面。确需[可见截图](cdp-content.md#screenshot)且获准切到前台时，可用 `background:false` 新建任务页。已有任务页的 `handoff` 仅用于用户接管。

只允许 `http:`、`https:` 和 `about:` URL。Proxy 固定先以 `about:blank` 创建 target，归属当前 task 并完成 attach/session 初始化后，才用 `Page.navigate` 前往请求 URL；返回 `201` 时该显式导航命令已经被浏览器接收。调用方仍应按需要用 `/wait` 与页面回读确认加载结果。Popup 按 `openerId` 自动继承 opener 的 task。

`Target.createTarget` 超时后可能晚到。task 仍为 `active` 或 `handoff` 时，晚到 tab 继续归入原 task 并继续导航到原请求 URL；task 已按默认 `keep:false` 完成时，Proxy 关闭晚到 tab。`expired` 或 `keep:true` 的其他终态不再建立归属，但 Proxy 仍先尝试导航到原请求 URL，再释放给用户，不能遗留无意的空白页。首次返回 `UNKNOWN_RESULT` 后不得换 key 原样重试。

### `GET /v2/tabs`

只返回当前 task 创建或认领的 tab 和 popup。用户已有 tab、其他 task tab 完全隐藏。

### `GET /v2/tabs/candidates`

只在 `existing` 模式开放，并要求 active task 的 Bearer token。至少传入一个具体筛选条件：`host`、`urlPrefix`、`urlIncludes` 或 `titleIncludes`。空值、过短值和泛化的 `http`、`https`、`://`、`www.` 等条件返回 `400 FILTER_TOO_BROAD`。结果最多 20 条，只包含普通 HTTP(S) 页面；浏览器内部页、Broker/CDP 端口页、终态 opener 派生页及其他 task 的私有页面不会返回。URL 会移除 query 和 hash。每项包含 `claimable`、`busyReason` 和 `ownedByCurrentTask`。

```json
[
  {
    "targetId": "TARGET_ID",
    "type": "page",
    "title": "Publisher article",
    "url": "https://publisher.example/article/123",
    "claimable": true,
    "busyReason": null,
    "ownedByCurrentTask": false
  }
]
```

### `POST /v2/tabs/claim`

仅 `existing` 模式可用，且需要 `Content-Type: application/json`、Bearer task token 和唯一 `Idempotency-Key`。确认目标页面后提交完整 origin；`expectedTitleIncludes` 可选，`activate` 默认 `false`。

```json
{
  "targetId": "TARGET_ID",
  "expectedOrigin": "https://publisher.example",
  "expectedTitleIncludes": "Article",
  "activate": false
}
```

`expectedOrigin` 必填。Broker 在 attach 前及 attach 完成后都会校验目标身份，第二次校验不匹配会 detach 并返回 `409 TARGET_IDENTITY_CHANGED`。受保护页面返回 `403 TARGET_URL_FORBIDDEN`，已被另一 task 认领返回 `409 TARGET_ALREADY_CLAIMED`，其他 task 的私有页面统一返回 `404 TARGET_NOT_FOUND`。成功响应里的 URL 不含 query 或 hash。认领页和由它派生的 popup 的 `rootKind` 为 `claimed`，任何收尾流程都不得关闭它们。

### `POST /v2/tabs/{targetId}/release`

需要 task token、JSON body `{}` 和唯一 `Idempotency-Key`。可在页面有 dialog 或挂起 wait 时释放当前 task 归属；Proxy 取消 wait、detach session、保留页面并返回 `{ "targetId": "TARGET_ID", "released": true, "closed": false }`。

### `GET /v2/tabs/{targetId}/frames`

列出当前 task 自有页面主文档的直接 `iframe`/`frame`，返回每项的 `index`、`frameId`、`crossProcess`、URL 和可用的 `id`、`name`、`src`。`frameId` 为 `null` 表示 frame 尚未加载出文档；不会返回其他 task 或用户页面的 frame，也不遍历嵌套 frame 或 shadow root。该读取接口仍需当前 task token。

### `POST /v2/tabs/{targetId}/frame-text`

```json
{"frameId":"FRAME_ID"}
```

这是只读的 iframe 文本回退。`frameId` 必须是同一页面最近一次 `/frames` 返回的直接 iframe；Broker 在对应同进程或跨进程 session 的隔离 world 中读取标题、URL 和最多 100000 字符正文。请求不接受表达式、坐标或其他字段，仍须 JSON、task token 和幂等键。

### `POST /v2/tabs/{targetId}/eval`

```json
{"expression":"document.body.innerText","frameId":"FRAME_ID"}
```

`frameId` 可选。未提供时沿用页面主文档 `/eval`；提供时必须来自当前页面 `/frames`，表达式在该 iframe 的隔离执行环境中运行，并沿用主文档 `/eval` 的返回和错误边界。Broker 每次重新验证 frame 归属，不接受 caller 指定 session、target 或任意其他执行上下文。

### `POST /v2/tabs/{targetId}/click-at`

```json
{"x":100,"y":200}
```

`x`、`y` 是主页面视觉视口中的有限非负数。Broker 先确认坐标落在页面视口内，再沿同进程或跨进程 iframe 路由鼠标事件并换算到命中的 frame，最多进入 5 层嵌套 iframe；视口外或无效坐标返回错误且不点击。该操作属于页面写操作，仍受当前 task 的页面所有权、目标锁和幂等键保护。

### `GET /v2/tabs/{targetId}`

返回当前 task tab 的 `type`、`title`、`url`、`kind`、snapshot `generation` 和待处理 `dialog`（没有时为 `null`）。猜中其他 task 或用户 targetId 仍统一返回 `404 TARGET_NOT_FOUND`。

### `DELETE /v2/tabs/{targetId}`

关闭来源可证明为当前 task 创建的 tab。已认领页面及其 popup 返回 `403 CLAIMED_TAB_CLOSE_FORBIDDEN`，须使用 `/release` 松手，不关闭页面。DELETE 仍须携带 JSON content type、空 body `{}` 和 idempotency key。

### `POST /v2/tabs/{targetId}/access`

新增访问契约，仍须 Bearer task token、JSON body 和幂等键：

```json
{"allowAutofill":true, "allowCredentialHelper":true, "account":"<可选，本机凭据中的账号>", "maxSteps":6, "allowAttributeConsent":true}
```

`maxSteps`（1–6，默认 1）让 Broker 在一次请求里连续处理属性释放同意页和登录页，每步之后等页面跳转再重新判断，结果附 `steps`。同意页和使用条款声明页返回 `attribute_consent_submitted`（附 `consent.consentType`、`serviceProvider`、`spEvidence`、`attributeCategories`、`rememberMode`）或 `attribute_consent_required`（附 `reason`、`spEvidence`、`attributeCategories`、`blockedCategories`，陌生服务可附脱敏 `spEntityId`）；Broker 为此被动开启本标签的 Network 事件，只从顶层文档请求里读 SAML 请求的 SP entityID；`allowAttributeConsent:false` 时只观察。条件见[机构联合登录](federated-login.md)。

返回脱敏的 `state`、`failureCode`、`handoffRequired`、`interactionRequired`，可附 `reason`、`autofillStatus`、`loginMethod`、`credentialStatus`、`submitMode`、`networkGuard`；不返回密码、账号、Cookie、认证头或验证码值。`allowAutofill:false` 仅观察。`true` 时 Broker 先走浏览器自动填充：账号和密码框都已自动填充时提交一次（`loginMethod:"browser_autofill"`）。浏览器只给原生账号下拉框或没有填入（`autofillStatus` 为 `identity_not_filled`、`password_not_filled`）时，除非 `allowCredentialHelper:false`，Broker 改用本机凭据助手（`loginMethod:"credential_helper"`），细节见[登录与用户接管](cdp-lifecycle.md#本机凭据助手)。同一 task、tab、host 和路径只尝试一次，未知提交结果不能重放。`ready` 只表示访问探针未发现阻碍，`login_submitted` 只表示已尝试提交，均不证明机构订阅或 PDF 已取得。

`credentialStatus` 取值：`submitted`；`not_configured`、`account_not_configured`、`account_ambiguous`（需用户录入或在请求里给 `account`）；`store_unavailable`、`origin_unverified`、`origin_mismatch`；表单不合格时沿用 `insecure_form`、`ambiguous_form`、`ambiguous_identity`、`ambiguous_submit`、`consent_required`；`blocked_by_network_guard`（提交时出现跨源写请求或带密码的 URL，已拦截，状态不变）；`already_attempted`。`networkGuard` 给出 `navigated`、`blockedRequests`、`credentialRequestBlocked`。

`state` 的判定只看当前可见、激活的表单：“验证码登录”“短信登录”“扫码登录”“Sign in with a one-time code”这类切换入口、标签和链接文字先剔除，隐藏面板里的输入框不计；激活的密码表单旁出现可见验证码输入框或“请输入……验证码”这类明确提示，才返回 `verification_required` 或 `user_handoff_required`。

- 常规登录自动填充与提交归 Broker；业务客户端只消费状态，不另写登录脚本。
- 可见验证码（包括图形、滑块、邮箱）和明确人机挑战返回 `verification_required` 或 `challenge`，均为 `handoffRequired:true`，禁止自动解答或绕过。纯 429 返回 `rate_limited`，纯 403 返回 `access_denied`，脚本过渡页返回 `page_pending`，三者都不要求用户接管。仅过渡页可有界等待后复查。
- `handoffRequired` 是 Broker 对验证码、人机验证、短信、动态口令、刷脸或系统级验证等页面的判断，不是调用 `/handoff` 的唯一条件。常规登录经允许的自动尝试和安全录入仍失败时，调用方也应主动交接实际登录页并等待用户；保留原 failureCode，不伪报强验证。宿主明确拒绝或站点权限拒绝另行处理，不绕过。handoff 期间禁读、禁截图、禁修改，resume 后回读。
- 发送消息、提交申请、扩大权限或付款不是常规登录，须核对明确目标与授权。

此处规定接口行为；源码存在、能力声明、独立行为验收和真实站点验收应分别核对，不能互相替代。

### `POST /v2/tabs/{targetId}/download`

```json
{"url":"https://publisher.example/article.pdf","timeoutMs":120000,"maxBytes":50000000}
```

可选 `allowedHosts` 仅列已经确认属于该出版物的 PDF 主机；不是任意域名通配许可。同源按 scheme、host、port 一致判定，重定向和 wrapper 内层 URL 逐步按同一策略校验，不为发现主机先请求未确认地址。只取公开或当前已授权的资源，不读取/导出 Cookie，也不绕过付费或站点访问控制。

成功返回完整 PDF 二进制及 `X-Download-Final-Url`（URL 编码）、`X-Download-Bytes`、`X-Download-Sha256`、`X-Download-Is-Pdf` 响应头；客户端解码最终 URL 并复核 `%PDF-`、完整长度和 SHA-256，再做出版物身份/版本验证。响应体和已检查的 HTML wrapper 受大小与超时约束，重定向不重置预算；HTML 本身和半截文件不能成为成功响应。Broker 不写部分文件，调用方全部核验通过后才保存。当前上限取 `/capabilities.download`，不复制另一份页内 fetch/Base64 下载逻辑。

截图、下载细节及非 PDF 媒体取回见 [内容提取参考](cdp-content.md)。

## 主要错误码

| HTTP | Code | 处理 |
|---|---|---|
| 400 | `IDEMPOTENCY_KEY_REQUIRED` | 为 logical mutation 生成 key |
| 400 | `FILTER_TOO_BROAD` | 提供具体网站主机名或页面标题线索 |
| 401 | `UNAUTHORIZED` | token 无效、跨 Proxy 或 Proxy 已重启 |
| 403 | `INVALID_HOST` / `ORIGIN_FORBIDDEN` | 不从网页 origin 调用 Proxy |
| 403 | `CLAIM_DISABLED_IN_MANAGED_MODE` / `TARGET_URL_FORBIDDEN` / `CLAIMED_TAB_CLOSE_FORBIDDEN` | 仅在 existing 模式认领普通网站页面；已认领页面通过 `/release` 松手 |
| 404 | `TARGET_NOT_FOUND` | 不探测其他 task；检查当前 task 的页面 |
| 400 | `INVALID_FRAME` / `INVALID_FRAME_REQUEST` | 重新 `/frames`，只使用当前页面返回的 frameId |
| 400 | `INVALID_COORDINATES` / `COORDINATE_OUT_OF_VIEWPORT` | 检查主页面视口坐标；拒绝时没有发出点击 |
| 400 | `INVALID_FORMAT` / `INVALID_FULL_PAGE` | `format` 仅支持 `png`/`jpeg`，`fullPage` 仅支持 `true`/`false`/`1`/`0` |
| 408 | `WAIT_TIMEOUT` | 重新判断条件或流程 |
| 413 | `SCREENSHOT_TOO_LARGE` | 整页单边超过 `16384` CSS 像素上限，改为分段滚动截取 |
| 409 | `TARGET_BUSY` | 等当前 target 操作结束 |
| 409 | `TARGET_ALREADY_CLAIMED` / `TARGET_IDENTITY_CHANGED` | 重新筛选候选并核对页面身份 |
| 409 | `STALE_REF` | 重新 snapshot；`details.reason:"obscured"` 表示命中检查未过（`details.obscuredBy` 非空时为覆盖层挡住，含 `extension` 标记；为 `null` 时常为视口外或屏幕外隐藏原生控件，见交互参考） |
| 409 | `TASK_IN_HANDOFF` | 等用户完成并 resume |
| 409 | `TASK_TRANSITIONING` | 等当前 handoff/complete/expiry 屏障结束 |
| 409 | `INVALID_TASK_STATE` | 按状态机恢复；handoff 先 resume |
| 409 | `WAIT_CANCELLED` | task 已开始转换，不继续等待 |
| 409 | `IDEMPOTENCY_CONFLICT` | 不复用不同 logical request 的 key |
| 410 | `TASK_TERMINAL` / `TASK_EXPIRED` | 新建 task |
| 410 | `LEGACY_API_DISABLED` | 迁移到 `/v2` |
| 415 | `JSON_REQUIRED` | 使用 `application/json` |
| 429 | `TASK_LIMIT_REACHED` | 完成或等待旧 task 回收 |
| 504 | `CDP_TIMEOUT` | 读取超时，截图时先[检查页面可见性](cdp-content.md#screenshot) |
| 504 | `UNKNOWN_RESULT` | 先读取状态，不得换 key 原样重试 |

业务失败另附分类，不覆盖上述协议状态或既有 CLI 状态：

- 控制层：`cdp_unreachable`、`tab_create_failed`、`action_timeout`、`browser_restart_required`。
- 站点层：`auth_required`、`verification_required`、`rate_limited`、`page_pending`、`access_denied`、`challenge`、`user_handoff_required`、`attribute_consent_required`。
- 文件层：`not_pdf`、`incomplete`、`identity_mismatch`、`too_large`、`download_timeout`。

401/403/429/418、访问检查页和挑战不做无界重试；仅在控制证据失败时恢复控制层，仍受阻则保留站点原因。不能把它们直接写成学校无订阅，也不能把控制恢复当作下载成功。

## 隔离边界

task token 用于减少多个对话之间的误操作，不是本机安全边界。默认 `existing` 模式复用当前 Edge 的既有登录态；task/tab 隔离不等于账号、Cookie 或站点权限隔离。不复制 Profile，不读取或导出 Cookie、密码库或认证令牌。显式选择 `managed` 时使用独立的 Edge Profile，不读取或复制日常 Profile。

Proxy 重启或 CDP 断线时，task、token、归属、session 和 ref 全部清空；浏览器 tab 不关闭，遗留 tab 降为用户 tab 且不能被重新接管。这里的 PDF 下载接口不等于完整浏览器下载管理；网络抓包、HAR、trace 或跨域 OOPIF ref 以实际能力声明为准。控制恢复归 `web-access`：重读端口文件、核对监听进程、WebSocket 探测后才判断是否需要在保全并可恢复页面现场的前提下正常重启；不能恢复归属的遗留页不重新接管，业务任务用已保存元数据重建后台自有页，不自动重放未知动作。
