# web-access

统一的联网与本地浏览器技能。普通搜索和静态读取优先使用现有工具；登录态、动态页面和交互流程默认通过 Broker 控制当前运行的 Edge。Windows 默认使用 `managed` 模式，Edge CDP 端口为 `9222`，Broker Proxy 为 `3458`；明确选择 `existing` 时复用日常 Edge，CDP 端口从 `DevToolsActivePort` 发现，Broker Proxy 为 `3456`。Chrome Broker Proxy 为 `3457`。

技能入口是 [SKILL.md](SKILL.md)。完整 CDP 细节按任务拆分在 [浏览器参考](references/cdp-api.md)，不需要每次全部读取。

## 快速开始

要求 Node.js 22 或更新版本。

通过 CC Switch 添加公开仓库 `SanAntonio021/agents-skills`，启用 `web-access` 即可。需要机构论文下载时，同时安装同仓库的 `paper-download`。

检查默认 managed Edge 并确保 Broker 可用：

```powershell
node scripts/check-deps.mjs --browser edge --json
```

正常结果需要 `ready:true`，并且本轮控制探针通过。任务明确要求复用日常 Edge 时，可用 `--mode existing` 或配置项 `WEB_ACCESS_BROWSER_MODE=existing` 显式选择。只查看状态、不启动或修复：

```powershell
node scripts/check-deps.mjs --browser edge --status-only --no-probe --json
```

该命令跳过后台标签控制探针，适合发布后的只读核验。`brokerVersion` 是当前前检脚本对应的版本，`runningBrokerVersion` 是运行版本。日常前检复用符合协议的在用连接。维护测试和版本切换见[生命周期参考](references/cdp-lifecycle.md#维护和版本切换)。

2026-12-03 在本机 Codex 命令环境中，使用 `spawn(..., { detached: true, stdio: 'ignore', windowsHide: true })` 并调用 `unref()` 启动的 Node 子进程，在启动命令退出后仍由下一条独立命令确认存活；该环境继续使用普通 detached `spawn` 启动 Broker。

需要后台登录、而 Edge 对该站点保存了多个账号时，先由用户本人录入一次本机凭据（密码在系统凭据窗口里输入，不进命令行）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/login-credential.ps1 -Action Add -Origin https://<登录页主机> -Account <账号>
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/login-credential.ps1 -Action Check -Origin https://<登录页主机>
```

条件与返回状态见[本机凭据助手](references/cdp-lifecycle.md#本机凭据助手)。

## 浏览器模式与并发

| 项目 | 默认值 |
|---|---|
| 默认模式 | `managed` |
| CDP 端口 | managed 使用 `9222`；existing 从 `DevToolsActivePort` 发现 |
| Edge Broker Proxy | `existing` 为 `127.0.0.1:3456`；`managed` 为 `127.0.0.1:3458` |
| Chrome Broker Proxy | `127.0.0.1:3457` |

- 默认任务在后台新建标签页，不切换或修改无关页面。用户明确要求使用已打开页面时，先用网站主机名或标题限定候选；没有给出这类线索时先询问，不宽泛扫描。确认候选后才认领，URL 返回值会移除 query 和 hash。`claimed` 页面及其 popup 始终只释放、不关闭；`release` 可断开 session 并保留页面。
- 默认使用独立 managed Profile，不读取日常 Edge 的登录态；明确选择 existing 时才使用当前 Edge。任何模式均不复制或导出浏览器 Profile、密码库、Cookie 或认证令牌。本机凭据只存在 Windows 凭据管理器，Broker 读出后只写入核实过的 HTTPS 同源登录表单，对外只返回脱敏状态。
- `existing` 可通过 `--mode existing` 或 `WEB_ACCESS_BROWSER_MODE=existing` 显式选择，不作为 managed 的故障回退。
- 任务结束调用 `complete keep:false` 时，只关闭来源可证明为本 task 创建的页面和 popup；认领页面及其派生 popup 只释放、不关闭。不停止 Broker、不关闭 Edge 或其他任务页面。
- CDP 恢复先重读 `DevToolsActivePort`、核验监听进程并尝试 WebSocket。`/json/version` 的 HTTP 404 不等于 CDP 失败。

## 主要能力

- 搜索、网页读取、正文受阻后的浏览器切换。
- 多对话 task/token/tab 隔离，默认共享 managed Edge 与长期 Proxy；显式 existing 模式共享当前 Edge。
- AX snapshot/ref、结构化 click/fill/type/press/check/select/hover、wait 和 dialog。
- 用户登录/接管、表单写入保护、敏感操作授权和完整结果回读。
- 后台登录：Edge 已自动填充时直接提交；同站点存了多个账号、Edge 只弹原生下拉框时，改用 Windows 凭据管理器里用户录入的本机凭据，在任务后台标签写入并提交，不用 Computer Use。“验证码登录”等切换入口不当作验证要求。
- 机构联合登录：SAML/Shibboleth/CARSI 属性释放同意页或使用条款声明页只涉及身份类别、所属机构或匿名标识，且服务方在[名单](references/federated-providers.json)里时，后台自动同意并只记住本服务；服务方按 SAML 请求里的 entityID 等证据核实，请求个人属性时停下交给用户。`/access` 带 `maxSteps` 一次走完声明页、同意页和密码页；2026-11-23 已在 IEEE → 电子科技大学的真实链路上走通，见[机构联合登录](references/federated-login.md)。
- 浏览器扩展弹窗或完全透明的遮挡层挡住页面元素时，在本任务标签里关闭或隐藏后重试一次，不禁用扩展。
- 书签/历史定位、服务器文件字节取回、图片像素导出、截图和 iframe 内容/交互。
- 本地站点经验与旧 Proxy 迁移说明。

## 文档入口

- [技能正文](SKILL.md)：联网工具选择、失败处理、授权与完成条件。
- [CDP 入口](references/cdp-api.md)：按任务选择下一篇参考。
- [生命周期与任务隔离](references/cdp-lifecycle.md)：启动、恢复、并发、登录交接和收尾。
- [协议参考](references/cdp-protocol.md)：健康、能力、task/tab、错误码和隔离边界。
- [交互参考](references/cdp-interaction.md)：页面观察、动作、等待、dialog 和本地历史。
- [内容提取](references/cdp-content.md)：PDF/二进制、图片、截图和 iframe 内容与受限交互。
- [机构联合登录](references/federated-login.md)：属性释放同意页的授权边界、名单和 `maxSteps` 链路。
- [旧 Proxy 迁移](references/migration-dual-proxy.2.md)。

## 边界

- 只复用用户合法拥有的浏览器会话和机构权限，不绕过出版社访问控制。
- task token 只用于减少多个对话之间的误操作，不是本机安全边界。
- 受管启动和修复只使用全局锁；正常页面操作通过独立 task/token 并发。
- 端口或 Profile 被其他程序占用时报告具体状态，不结束用户进程、不创建备用端口。
- 浏览器控制优先操作本 task 页面；无法确认旧目标页时按技能正文恢复，未经授权、接口拒绝或无法唯一定位时不关闭已有页面。

## 来源与许可

MIT。上游项目：[eze-is/web-access](https://github.com/eze-is/web-access)。本地维护版通过 [SanAntonio021/agents-skills](https://github.com/SanAntonio021/agents-skills) 分发；来源与历史记录集中维护在 [upstream-sources.md](references/upstream-sources.md)。
