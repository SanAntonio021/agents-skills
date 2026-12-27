# 浏览器生命周期与任务隔离

先读 [CDP 文档入口](cdp-api.md)。本页处理浏览器启动、恢复、并行对话、登录交接与收尾；端点字段见 [协议参考](cdp-protocol.md)，页面动作见 [交互参考](cdp-interaction.md)。

## 启动与浏览器选择

CDP 路径需要 Node.js 22+。Windows 默认用 `existing` 连接已开启远程调试的日常 Edge，直接复用目标站点的已有登录状态。需要隔离时才选择 `managed`。连接失败或站点要求登录时，不自动切换模式。

以下示例使用已核实的技能目录；若宿主没有提供 `CLAUDE_SKILL_DIR`，将其替换为实际技能路径，不把变量名当作已展开路径。

```bash
# 默认连接日常 Edge 并检查后台控制能力
node "${CLAUDE_SKILL_DIR}/scripts/check-deps.mjs" --browser edge --json
# 只读查看默认模式状态，跳过创建后台标签的控制探针
node "${CLAUDE_SKILL_DIR}/scripts/check-deps.mjs" --browser edge --status-only --no-probe --json
# 需要独立的浏览器配置时选择 managed
node "${CLAUDE_SKILL_DIR}/scripts/check-deps.mjs" --browser edge --mode managed --json
```

- `exit 0`：使用返回的 `proxyUrl`，核对 `protocolVersion: 2` 和所需能力后继续。
- `exit 2`：生产配置或端口覆盖冲突，按输出处理，不以备用端口绕过。
- `exit 1`：按具体原因恢复。existing 模式保留 `cdp_unreachable`、`tab_create_failed`、`action_timeout`、`proxy_version_mismatch`、`control_probe_failed` 和 `task_capacity_reached` 等状态；不得报告成学校权限问题。

所有生产副本读取 `%LOCALAPPDATA%\web-access\config.env`，缺失时由普通启动路径原子创建；`--status-only` 不创建或迁移配置。命令行 `--mode` 优先于配置文件中的 `WEB_ACCESS_BROWSER_MODE`。两者都未指定时使用 `existing`。已有的 `WEB_ACCESS_BROWSER_MODE=managed` 会保留，单次改用日常 Edge 可传 `--mode existing`。

`existing` 使用日常 Edge 和 Broker `3456`，CDP 端口从 `DevToolsActivePort` 动态读取。`managed` 使用独立目录 `%LOCALAPPDATA%\web-access\managed-edge-profile`、CDP 端口 `9222` 和 Broker `3458`。Chrome Broker 使用 `3457`。每个任务默认在后台新建自己的标签页，不修改用户原有页面。只有用户明确要求使用已开的页面时，才按网站主机名或标题筛选并核对后认领；缺少这类线索时先询问。来源可证明为本 task 创建的页面和 popup 可在收尾时关闭；认领页面及其派生 popup 只能释放和断开 session。

在 Windows 生产环境中，`check-deps.mjs` 通过 `Win32_Process.Create` 独立启动 `existing` 和 `managed` 两种模式的 Broker，只有 `managed` 模式还会按需启动受管专用 Edge。终端退出时，Windows 不会随终端的进程树一起回收这些进程。Broker 工作目录设在日志目录（不指向技能安装目录），避免在 Windows 上锁住技能目录并妨碍后续技能更新；通过 `--log-file` 追加写入原有临时日志。受管 Edge 不继承父进程的日志句柄，启动后仍需验证调试端点。

独立启动失败时直接报告错误，不改用会随终端退出的普通子进程。若系统策略禁用了该接口，`existing` 模式可用宿主支持的常驻后台进程运行 `node "<web-access技能目录>/scripts/cdp-proxy.mjs" --browser edge --broker-profile-mode existing`，避免每次重建连接都触发授权提示。隔离测试模式（`WEB_ACCESS_TEST_MODE=1`）与非 Windows 环境仍使用普通子进程。

正常页面操作不加全局锁。同一模式下的对话共享浏览器连接和站点登录状态，各自创建独立的 task、token 和后台标签页。若用户明确要求复用已有页面，按网站主机名或标题筛选候选并核实；没有这类线索时先询问，不宽泛扫描。当前 task 的已创建页面无法可靠读取时，可按技能正文用可信完整网址新建后台 tab；新页核实成功后，只清理来源可证明为本 task 创建的旧页。认领页面及其派生 popup 在 `complete keep:false` 或任务删除时只释放，不关闭。

正常任务需同时确认 `ready:true`、浏览器身份和 `controlProbe.passed:true`。只读诊断跳过控制探针，单凭 `ready:true` 不能确认后台标签页可用。新建标签页默认使用 `background:true`，不抢占用户当前页面。截图超时时先按[截图排查](cdp-content.md#screenshot)核对可见性。

## 状态恢复与实例身份

CDP 恢复按固定顺序执行：重新读取 `DevToolsActivePort`；校验其端口监听进程与 Edge 身份；尝试 WebSocket 握手和 `Browser.getVersion`；必要时先记录用户原有页面，再正常关闭并重启 Edge，恢复原有页面与任务页并重新验证。常驻 `existing` Broker 因单次断连重试未果停在 `connected:false` 且无活动任务时，常规 `check-deps` 主动唤醒一次握手并保留原 Broker PID，`--status-only` 仍保持只读不触发连接。HTTP `/json/version` 或 `/json` 返回 404 仅表示 HTTP 发现接口不可用，不能单独判定 CDP 失败。

Proxy 或 Edge 重启会清空 task、token、归属、session 和 ref；浏览器 tab 不会因 Proxy 重启而自动关闭，遗留页面降为用户 tab，不能由新 task 重新接管。CDP 恢复仍失败时，只有在可用且获准的情况下才切 Browser Use 扩展；最后才使用 Computer Use，并在完成后恢复原窗口。

`managed` 模式返回 `managed_profile_busy`（`The managed Edge profile is open without the expected debugging endpoint.`）时，先通过进程命令行核查占用 `%LOCALAPPDATA%\web-access\managed-edge-profile` 的进程来源（如手工启动的无调试参数窗口，或误装在该专用目录中的 Edge 网页应用／PWA 及其开机自启快捷方式与系统应用包），不要直接强杀进程，避免误关用户正在使用的应用窗口。排查与恢复顺序：先让用户把正在使用的网页应用迁移或改在日常浏览器打开并关闭旧窗口，再移除误绑到专用目录的开机自启项及旧应用包（保留日常浏览器里的应用包与自启项），最后重新运行 `check-deps.mjs --browser edge --mode managed --json` 拉起带 `9222` 调试端口的受管 Edge 并复核 `ready:true`。不要指导用户不带 `--remote-debugging-port=9222` 手动启动专用目录的 Edge，也不要把 `managed_profile_busy` 作为自动回退到 `existing` 模式的依据。

## 维护和版本切换

常规前检复用浏览器身份、端口和协议能力均通过检查的在用 Broker，空闲时也保留连接。`check-deps` 的 `brokerVersion` 是当前前检脚本对应的版本，`runningBrokerVersion` 是健康接口返回的运行版本。两者不同时，以运行版本实际声明的能力为准。任务需要的能力缺失时，报告版本差异及缺少的能力。

修改和回归测试使用 `tests/run-integration.mjs` 的隔离进程与模拟 CDP。发布更新安装文件。验收用 `--status-only --no-probe` 和 `/health` 读回在用 Broker 的 PID 与 `lastHandshakeAt`，确认连接继续复用。新版本在 Broker 下次启动时加载。用户明确要求立即切换时，核对 PID、Broker 归属和任务状态，待活动任务与 Broker 自有标签全部清理后，切换一次到正式安装副本。Edge 可能要求授权这条新连接。旧协议按[迁移指南](migration-dual-proxy.2.md#旧-proxy-处理)处理。

## 并行 task 与收尾

多个目标独立且分工有益时可交给子 Agent，说明所需结果、材料和约束，并要求加载 `web-access`；不为简单单页任务强行分工。每个对话或子 Agent 创建独立 task，只使用其 token、自有 tab 和 popup；同一模式下的任务通过常驻 Broker 复用同一条 CDP 连接，任务之间不共享 token，跨浏览器 token 不通用。单个 Proxy 最多同时保留 32 个非终态 task。

任务完成或终止前，先记录并核实用户可重新打开的结果与验收链接，再调用 [complete](cdp-protocol.md#post-v2taskstaskidcomplete)。`keep:false` 关闭来源可证明为本 task 创建的 tab 和 popup，并释放认领页及其派生 popup；认领页始终保留在浏览器。仅用户明确要求保留全部自建页面时用 `keep:true`。核对关闭与释放回执，超时或未知结果按协议如实报告，不能把 task 已终结当作全部页面已关闭。

handoff 状态先按用户接管流程恢复，不能用 complete 绕开屏障。`resume` 会继续同一 task 下仍存在的自建或认领页面；恢复后先重新观察页面。active task 30 分钟无操作、handoff 30 分钟未恢复都会过期并把尚存 tab 释放给用户。保留长期 Proxy、所用的 Edge 和用户原有页面，不把停止 Proxy 或关闭用户浏览器作为收尾步骤。

## 登录与用户接管

复用浏览器已有会话，先判断目标内容是否已可读取。确需登录时核对站点和预期账号，浏览器已自动填充或显示匹配保存账号时可选用并提交。提交前核对常规登录的必选阅读/同意复选框：未选中则在宿主允许的已有授权内勾选，已选中则保持，回读选中状态后提交并验证目标页面。非必选的订阅、记住新凭据、额外权限及新增法律承诺按各自授权处理。

沿正常的机构入口进入真正的学校或站点登录页，再判断自动登录能力；文章页提示登录不等于已尝试学校认证。没有可用的自动填充或本机凭据时，先按下节安全录入一次；自动登录走不通或用户取消录入时保留登录页并交接。按前检返回的 `browserMode` 说明情况。`existing` 模式直接说明日常 Edge 尚未登录该站点，无需再询问是否改用日常 Edge。只有明确选用 `managed` 时才报告“受管专用 Edge 未登录”。只读任务仍保持只读。

机构下载按 [paper-download 的公开机构访问模块](../../paper-download/references/publisher-download-playbook.md#公开机构访问模块) 执行；登录由 Broker `/access` 完成，不向模型返回字段值。浏览器原生账号下拉框不在 DOM 中、CDP 也碰不到，这时由下面的本机凭据助手接手，不改用 Computer Use；模型和通用网页脚本不读取密码框值、密码管理器内容或导出凭据。

任何自动登录路径在提交前都核对 HTTPS origin、路径、字段归属、同源表单目标与唯一可见登录控件；未知执行结果先查原任务状态，不清提交标记、不盲重填或重复提交。安全录入后仍不能自动登录、普通机构登录失败、需要系统解锁、MFA、扫码、短信/动态口令、账号歧义或变化的 SSO 发布范围时交接；邮箱验证码在已有且获授权的邮箱页面或邮件连接器可访问时由 web-access 读取并提交一次。

终端调用方没有常驻进程或 REPL 内存，且需要跨命令或跨轮完成 `handoff -> resume` 时，可将 `{taskId, taskToken, targetId}` 暂存在系统 `TEMP` 下本任务独立、仅当前用户可读写的临时 JSON 文件中。后续调用从该文件读取状态。令牌不得写入仓库或共享目录，也不得出现在 stdout、stderr、URL、日志、错误信息或交付文字中。确认任务完成、取消或过期且旧状态不再需要后删除该文件，并确认已消失；等待用户或子任务本轮结束时保留。

### 本机凭据助手

同一站点在 Edge 里保存了多个账号时，Edge 只弹原生下拉框、不自动填密码，`/access` 返回 `autofillStatus:"password_not_filled"`。这时 Broker 改用用户自己录入的本机凭据，全程在本任务后台标签里完成，不激活窗口、不抢焦点。浏览器已自动填充时仍优先用浏览器的，凭据助手只作后备。

- **存放**：Windows 凭据管理器的普通凭据，只存本机当前用户、不漫游；键是登录页 origin 加账号（目标名 `web-access/login|<origin>|<account>`）。不读取、不导出 Edge 的密码库、Profile 或 Cookie。
- **首次录入**：先用 `Check` 核实本机是否已有凭据，缺失或已确认失效才请用户输入。普通 Windows 宿主由助手运行 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File "<web-access技能目录>\scripts\login-credential.ps1" -Action Prompt -Origin https://<登录页主机>`，打开本机原生安全窗口，账号可由用户在窗口中输入；已知账号可加 `-Account`。不让用户自己开终端。T3 使用 `request_secret`，`delivery:"file"`，账号与密码分为 `account`、`password` 两项，得到文件路径后直接运行同一脚本 `-Action Import -Origin <origin> -AccountFile <账号文件> -PasswordFile <密码文件>`；模型不打开文件，不把值插入命令。脚本保存后删除这两个一次性文件，只输出脱敏结果。私密输入不可用时把登录页交给用户，不请用户在聊天里发密码。
- **管理与边界**：origin 从实际登录页核实，只写 `https://主机[:端口]`。`Add -Account` 保留给用户手动使用；`Check` 只报告是否已录入，`List` 只显示打码账号，`Remove` 删除，`SelfTest` 用合成条目验证存取。账号歧义先让用户选定，不反复索要密码。只在本机当前用户凭据管理器保存长期登录凭据，不保存一次性验证码、网站登录会话或恢复码。模型不调用 `BrokerRead`（Broker 内部读取通道）。
- **填写条件**：页面 origin 必须与 Broker 从标签读到的 HTTPS origin 一致；唯一可见的密码框和账号框在同一个表单里；表单的提交目标是同源 HTTPS，且只有一个可用的登录按钮。原生提交按钮须是同源 POST。没有原生提交按钮、由页面脚本提交（如 `<a href="javascript:…">登录</a>`）时，只认唯一的“登录/Sign in”按钮，并在提交窗口内打开网络防护：同源请求放行；跨源请求只放行不带密码的 GET/HEAD；任何 URL 里带密码的请求一律拦截。防护在首个顶层导航或 5 秒后结束，不影响之后的 SSO 跳转。
- **一次提交**：密码由 Broker 作为函数参数传给页面，写入后提交一次；同一 task、标签和登录路径不重放。同一 origin 存了多个账号时，调用方须在请求里给 `account`，否则返回 `account_ambiguous`。
- **可选项不动**：“7天免登录”“记住我”这类可选复选框不属于常规登录必需项，默认不勾选；必选的同意项未勾选时返回 `consent_required`。
- **对外结果**：只返回 `loginMethod`、`credentialStatus`、`submitMode`、`networkGuard` 等脱敏状态，不返回密码或账号。`not_configured` 等状态表示需要用户先录入，不等于学校无权限；提交后仍须回读目标页面。

### 机构联合登录与属性释放

出版商机构登录常经过 SAML/Shibboleth/CARSI：服务提供商 → 发现服务 → 学校 IdP → 统一身份认证密码页 → IdP 属性释放同意页 → 回到服务提供商。用户已授权把“只释放身份类别、所属机构、匿名标识给名单内学术服务商”作为常规登录步骤：Broker 在本任务后台标签里同意（使用条款声明页则勾选同意框）、只记住本服务并提交，回读确认已离开同意页。服务方优先按 SAML 请求里的 SP entityID 核实，页面上不显示服务名也能判断。请求个人属性、服务商不在名单或解析不出属性时停下，返回 `attribute_consent_required`。调用 `/access` 时带 `maxSteps`（如 4）可一次走完整条链路，同意页在密码页之前或之后都能处理。判断条件、名单和状态见[机构联合登录](federated-login.md)。

页面上的“验证码登录”“短信登录”“扫码登录”是切换到其他登录方式的入口，不算当前表单的验证要求。只有激活的表单出现可见验证码输入框，或页面明确要求“请输入……验证码”时，才按验证码或强认证处理。

页面上的普通图形验证码和交互验证可在当前 task 内尝试一次并回读；拒绝后不反复尝试、不切换工具绕过反爬限制。邮箱验证码只有在已授权的邮箱页面或邮件连接器可用时才由 web-access 自动读取最新匹配邮件并提交一次；普通登录自动尝试后仍失败、表单能力不足、短信/动态口令、刷脸、系统安全弹窗、账号歧义或邮箱不可访问时保留当前 task 并交接。完成后恢复原 task 并重新取得页面状态。

1. 调用 [handoff](cdp-protocol.md#post-v2taskstaskidhandoff)，指定准确 `targetId`。Proxy 阻止新操作、取消 wait、等待在途操作结束，再激活该 tab。
2. 告知用户需要完成的实际动作。handoff 期间不读取、截图或修改页面。
3. 用户完成后调用 [resume](cdp-protocol.md#post-v2taskstaskidresume)，重新 snapshot，验证目标内容是否可用。

“需要登录时停下”按上述等待流程执行，不主动结束业务或清理页面；明确禁止登录、用户取消、宿主审批拒绝或站点拒绝时遵守限制。激活结果不明先查 task 是否已为 `handoff`，不能声称页面已到前台。显式 `managed` 模式不会把登录态转到日常 Edge，按原模式和用户要求处理，不自动切换。

### 超过 30 分钟再继续

不延长时限，不轮询页面保活。等待过期后 Proxy 释放归属、保留尚存页面。用户回复后先查原 task；仍为 `handoff` 时 `resume`，已为 `active` 时重新观察。`expired`、`TASK_EXPIRED`、`TASK_TERMINAL`，或 401 `UNAUTHORIZED` 已核实由 Broker 重启或过期记录回收引起时，新建同一 Edge 模式的 task 和后台页，打开已核实的目标业务链接，复用已有登录态和进度；不重新接管留给用户的旧页，不重做检索、查重、已验证元数据或未知结果的写入。令牌失效先核实 Broker 是否重启。学校登录又过期时再进入登录页交接，不能把用户回复当作认证成功。终态已确认后删除旧的临时令牌文件，新的凭据仍按原安全方式保存。只需读取时，不因登录提示发起无关登录。

### 作为子任务等待

交接成功后先向主对话报告“等待用户登录”，说明网站、需要的动作、原目标、已完成步骤，以及非秘密的会话名或私有状态文件路径，保留安全续做状态。不得传 task token、密码或带认证参数的网址。结束当前一轮不等于完成业务，不运行 `complete` 或删除续做所需材料。主对话把动作通知用户并等待回复，不以定时器或工具超时替代用户答复。用户回复后，主对话给原子任务续发消息并提供这次回复，只做未完成部分；T3 对已结束的可写子对话用 `t3_thread_send` 启动续做，对 `readOnly` 原生子对话由其父对话恢复或接续。原对话不能续用时，主对话带上原目标、已核实进度及私有状态位置接续，仍按上面的 task 状态恢复，不从头下载。
