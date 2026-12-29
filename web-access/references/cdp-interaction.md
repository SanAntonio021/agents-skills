# 页面导航、观察与交互

先读 [CDP 文档入口](cdp-api.md)。本页说明页面状态、AX snapshot/ref、结构化动作、等待、dialog、兜底 API 与本地历史；登录交接见 [生命周期参考](cdp-lifecycle.md#登录与用户接管)，文件内容见 [内容提取参考](cdp-content.md)。

## 页面观察与导航

先用 [snapshot](#ax-snapshotref) 读取结构，再以最新 ref 调用 [action](#结构化-action)，动作后回读页面确认结果。导航、动态重绘、dialog 或 `resume` 后重新 snapshot；`STALE_REF` 不用旧 ref 反复重试。加载等待用 [wait](#wait-与-dialog) 的 selector、text、URL 或 load 条件。

结构化动作遵循固定的快速执行契约：页面状态先转换为可引用的交互元素，planner 只选择受限动作及其当前 ref，执行器再从当前 DOM/AX 状态重新定位目标并检查元素存在、可交互且未被遮挡，动作完成后回读 URL、文本或结构状态确认预期变化。planner 不直接输出 CSS、坐标、任意 JavaScript 或外部请求；ref 过期、动作不合规、页面发生未预期变化或校验失败时，丢弃该动作并回到最新 snapshot 的通用路径。

规划器仅输出 `click`、`fill`、`type`、`press`、`check`、`uncheck`、`select`、`hover`、`wait` 标准动作，由本地执行器处理；不得读取或填写密码，也不负责 MFA、短信/动态口令、SSO 信息发布核对、付款、删除、发布或用户接管步骤；邮箱验证码由 web-access 在已授权邮箱入口可用时处理一次。凭据步骤由浏览器原生自动填充或已有获准的本机安全助手负责，不把凭据传给规划器。

此契约吸收 jev-ultrafast 的设计，默认沿用现有通用模型或本地确定性逻辑，不依赖其专用模型服务。专用 planner 仅预留为可插拔、默认关闭的实现；不可用、输出不合规、页面复杂或动作校验失败时回退通用模型路径。

snapshot/ref 不足时使用 CSS `/click`，必要时才用 `/eval`。结构化交互可以执行页面脚本并保留会话上下文，但仍可能遇到站点检测、验证码或访问限制，不保证优于每一种直接读取方式。通过实际页面交互了解地址与参数，比猜测 URL 更可靠；保留观察到的完整 URL，不自行补造会话参数。

当结构化路径无法表达视觉关系、复杂拖拽、特殊控件或 Windows 原生窗口操作时，才切换到 `computer-use` 后备能力；切换前保留已取得的页面状态和授权边界，完成后重新回到可核验的页面状态。不要因为单次 ref 失效就直接切换后备能力。

连续浏览用 ref 点击；并行读取时，在同一 task 用 `POST /v2/tabs` 和完整 URL 新建自有 tab。Proxy 先创建空白页并初始化，再导航；popup 按 `openerId` 继承 task。带签名或会话参数的 URL 只在任务内部使用，不写入交付文本。

当前标签网址读取失败时，按[技能入口的失败处理](../SKILL.md#失败处理)判断是否可用可信完整网址重新开页；明确安全停止不能这样恢复。新页创建或导航回执只证明请求已接收，仍须等待并从页面回读实际 URL、标题和业务对象，再重新 snapshot。`about:blank`、登录页、意外 origin 或对象不符都不算到达目标；登录按既有流程处理，未知写入先核对实际结果。

## 复用已有标签页

只有用户明确要求复用当前 Edge 中已打开的页面时，才在 `existing` 模式使用 `GET /v2/tabs/candidates`。先以用户提供的网站主机名或页面标题构造具体筛选条件；未提供时先询问一项，不宽泛扫描全部页面。核对候选标题和已脱敏 URL 后，再用准确 `targetId` 与 `expectedOrigin` 调用 `/v2/tabs/claim`。claim 页面在 attach 后会再次核验 origin，身份变化时请求失败并释放 session。

已认领页面可正常 `handoff -> resume -> complete`。完成时只释放 task 归属并 detach，不关闭页面；`POST /v2/tabs/{targetId}/release` 可提前松手，同样不关闭页面。其派生 popup 继承认领根，收尾时也只释放。

折叠内容可能已在 DOM 中，也可能尚未加载，按实际状态判断。懒加载时按需滚动再读取。snapshot/ref 不支持跨域 OOPIF；iframe 内容与受限交互按 [内容提取参考](cdp-content.md#iframe-内容与受限交互) 在隔离上下文或页面坐标路由中处理。同源 Shadow DOM/iframe 必要时可用 CSS 或带 `frameId` 的 `/eval`，不宣称可穿越所有 frame。

## AX snapshot/ref

### `GET /v2/tabs/{targetId}/snapshot`

Query：

- `mode=interactive|all`，默认 `interactive`
- `depth=1..50`，默认 12
- `maxNodes=1..1000`，默认 300
- `refresh=true` 强制重新取得 AX tree

AX tree 最多缓存 60 秒，但每次 snapshot 请求都会签发新的 generation/ref。示例：

```json
{
  "targetId": "TARGET_ID",
  "generation": 7,
  "mode": "interactive",
  "depth": 12,
  "maxNodes": 300,
  "truncated": false,
  "nodes": [
    {"role":"textbox","name":"Name","value":"","ref":"r7_1_ab12cd34"},
    {"role":"button","name":"Submit","ref":"r7_2_ef56ab78"}
  ]
}
```

ref 在 Proxy 内绑定 `taskId + targetId + generation + backendDOMNodeId`，只对最近 snapshot 有效。动作前重新解析节点并检查 attached、visible、enabled 和未遮挡。失败返回 `409 STALE_REF`，随后必须重新 snapshot。

目标只是被浏览器扩展注入的弹窗挡住时（如 easyScholar），Broker 在同一次动作里处理一次：依次点弹窗自己的关闭按钮、发送 Esc、仍挡住时只在本任务标签里把该弹窗设为隐藏且不响应点击，然后对同一元素重新检查；成功时结果带 `overlayHandled`。判断扩展弹窗靠以下任一特征：其中的扩展资源地址（`chrome-extension://` 等）；标识或开头文字里的已知扩展名（如 easyScholar、有道 `yd-*`）；页面自身没有加载、却出现在 DOM 里的 UI 库弹窗（如 SweetAlert2 的 `.swal2-container`，而页面主环境没有 `Swal`）；页面自己未注册的带 shadow root 的自定义元素。不禁用扩展、不改浏览器或扩展设置，也不点“一日内不再弹出”这类会改扩展设置的按钮。

完全透明的遮挡层（各层不透明度相乘 ≤ 0.05）用户看不见，直接在本任务标签里设为不响应点击后复核，不发 Esc、不点按钮。2026-11-23 实测 easyScholar 的提示就是这种情况：SweetAlert2 提示框在后台标签里卡在关闭动画（`swal2-hide`、不透明度 0），仍挡住 IEEE 的 “Institutional Sign In”。网站自己的、看得见的弹层不自动关闭，返回 `STALE_REF`（`details.reason:"obscured"`，`details.obscuredBy` 带 `extension`、`ghost`），由调用方重新 snapshot 后按页面内容决定。

若 `STALE_REF` 返回 `details.reason:"obscured"` 且 `details.obscuredBy:null`，说明该节点的几何中心落在当前视口外（`document.elementFromPoint(x, y)` 返回空），而非被弹层挡住。先看 `details.x` / `details.y` 区分两类情况：若只是页面滚动后不在当前视口内，先滚到可见区域再重新 snapshot 操作；若坐标为远超视口的大负值（如 `x < -1000`，常见于自定义样式的复选框、标签式输入框等传统表单，把原生 `<input>` 移到屏幕外但仍保留在 AX tree 中），不要反复重试该隐藏 `<input>`，改操作关联的可见 `<label>`、可见外层容器或可见输入/文本区域（必要时先点击可见容器再输入），动作后回读原生控件或页面状态确认生效。

后台标签里的弹窗和模态框常放在较深的 DOM 层级，默认 `depth` 的 snapshot 可能看不到，如 IEEE 的机构登录面板。找不到预期控件时用 `depth=40` 重新 snapshot，控件已加载但位置异常时检查[后台标签页的弹层与菜单](#后台标签页的弹层与菜单)。

首版不支持跨域 OOPIF ref。

## 结构化 action

### `POST /v2/tabs/{targetId}/action`

统一 body 字段名是 `action`：

```json
{"action":"click","ref":"REF"}
{"action":"fill","ref":"REF","value":"replacement"}
{"action":"type","ref":"REF","value":"append one key at a time"}
{"action":"press","ref":"REF","key":"Control+A"}
{"action":"press","key":"Enter"}
{"action":"check","ref":"REF"}
{"action":"uncheck","ref":"REF"}
{"action":"select","ref":"REF","value":"one"}
{"action":"select","ref":"REF","values":["one","two"]}
{"action":"hover","ref":"REF"}
```

- `fill`：focus、全选、`Input.insertText`，再回读验证。
- `type`：逐键派发输入事件。
- `press`：有 ref 时先 focus；没有 ref 时作用于当前焦点。
- `check`/`uncheck`：只支持原生 checkbox/radio，并验证最终状态。
- `select`：只支持原生 `<select>`；`values` 支持 multi-select。自定义下拉框按[表单与外部写入](#表单与外部写入)操作。

同一 target 同时只能有一个读写操作；冲突返回 `409 TARGET_BUSY`。

## Wait 与 dialog

### `POST /v2/tabs/{targetId}/wait`

四类条件只能选一个：

```json
{"selector":"#ready","timeoutMs":15000}
{"text":"Saved","timeoutMs":15000}
{"url":"/success","timeoutMs":15000}
{"state":"domcontentloaded","timeoutMs":15000}
{"state":"load","timeoutMs":15000}
```

默认 15 秒，最长 30 秒，250 ms 轮询。URL 条件按当前完整 URL 是否包含给定字符串判断。不支持 JS wait 或 `networkidle`。handoff、complete 和 task 过期会取消 wait；即使取消发生在首次 attach 前或条件查询结果晚到，取消仍优先并返回 `409 WAIT_CANCELLED`。

target 操作结束时刷新 task 与 tab 的最后活动时间；空闲过期和 15 分钟 tab 清理从操作完成时重新计时，不从长操作开始时计时。已经进入 task 终态转换的操作仍按该转换完成。

### `POST /v2/tabs/{targetId}/dialog`

JavaScript dialog 默认保持待处理，不自动接受：

```json
{"action":"dismiss"}
{"action":"accept","promptText":"Alice"}
```

不存在 dialog 时返回 `409 NO_DIALOG`。处理后当前 ref 全部失效。

## 表单与外部写入

已有准确授权时，核对目标、账号、动作及内容后执行并回读，不因进入表单或最终提交而再次确认。没有授权外发时，仅将用户提供的非敏感内容、且不存在 autosave、live chat 或输入即外发的填写作为普通草稿操作。敏感内容或即时外发按相应写入授权处理，缺失授权或实际要素变化时询问。

JavaScript dialog 的处理按上文执行；接口要求确认参数时依据真实请求填写，不伪造用户答复。处理后重新 snapshot。

### 自定义下拉框

1. **定位菜单。** 展开目标控件，重新获取快照。快照缺少选项时，核对当前控件关联的列表（如 `aria-controls` 指向的 `listbox`）及其显示状态。只在该列表内按完整名称定位，排除隐藏副本和其他菜单的同名项。无法唯一定位时先查清，不猜序号。
2. **滚动并点击。** 选项在菜单可视区域外时，滚动列表使它可见。按[接口调用顺序](#鉴权兜底-api)需要用 `/eval` 时，可对目标调用 `scrollIntoView({block:'center', behavior:'instant'})`。滚动或动画结束后重新定位，优先用新快照的 ref。用坐标点击前，重新测量位置并用 `document.elementFromPoint(x,y)` 确认命中目标或其子元素。定位异常时再查[后台标签页的弹层与菜单](#后台标签页的弹层与菜单)。
3. **核对选择。** 按控件支持的方式确认选择并收起菜单，从新快照读取对应 `combobox` 的 `value`，或核对页面显示的已选值。高亮、焦点或单独的 `aria-selected=true` 都不足以确认。检查新出现或被重置的关联字段，提交前再次核对全部目标值及校验提示。值为空、相互矛盾或仍有必填项未确认时，先解决该项。

### 论坛编辑器预览

1. 核对账号、主题和楼层，读取当前编辑器的稿件。若有实时预览，等它刷新后，在同一编辑器的预览区核对改动的文字、链接的实际地址（`href`）和要保留的图片等内容。链接文字已经更新时，地址仍可能指向旧版。不要把楼里的原文或隐藏副本当成预览。
2. 预览滞后时，按编辑器支持的方式重新输入或移出焦点，稍等后再核对稿件与预览。不要直接改预览，也不要留下多余字符。仍不一致时保留草稿，说明差异，不提交。后台标签页的处理示例见 [River Side](site-patterns/river-side.cc.md)。
3. 没有实时预览的编辑器直接核对稿件。提交后重新打开目标帖，核对对应楼层的正文、链接和应保留的内容。结果不明时按[提交回执](#提交回执)处理。

### 提交回执

点击后读取回执或业务状态，核对当前账号、操作对象和结果。点击成功、页面跳转或没有报错都不足以证明提交成功。明确被表单校验拦下时，只修正未通过的字段并重新核对。超时、没有回执或回执与目标不符时，按[写操作或结果未知](../SKILL.md#失败处理)查证。多账号逐一记录结果，不重做已确认的提交。具体示例见 [Google 关联地区申请](site-patterns/google.com.md#google-关联地区申请)。

## 鉴权兜底 API

调用顺序固定为 snapshot/ref、CSS click、最后 `/eval`：

| Method | Path | JSON body |
|---|---|---|
| POST | `/v2/tabs/{id}/navigate` | `{"url":"https://example.com"}` |
| POST | `/v2/tabs/{id}/back` | `{}` |
| POST | `/v2/tabs/{id}/click` | `{"selector":"button.submit"}` |
| POST | `/v2/tabs/{id}/eval` | `{"expression":"document.title"}`，可选 `frameId` |
| POST | `/v2/tabs/{id}/click-at` | `{"x":100,"y":200}`，主页面视口坐标，最多路由 5 层 iframe |
| POST | `/v2/tabs/{id}/scroll` | `{"direction":"bottom"}` 或 `{"y":3000}` |
| POST | `/v2/tabs/{id}/set-files` | `{"selector":"input[type=file]","files":["C:\\\\path\\\\file.png"]}` |

文件上传属于外部写操作，调用前按 [技能入口](../SKILL.md) 核对准确授权、目标和文件；已有授权且范围一致时继续，缺少授权或实际范围变化时才询问。

## 后台标签页的弹层与菜单

任务页在后台时 `document.visibilityState` 为 `hidden`：`requestAnimationFrame` 基本暂停（2026-11-19 实测 3 秒内 0 次），`setTimeout` 被限流到约每秒一次。单帧回调偶尔会在两次调用之间推进，但需要连续多帧定位或播放展开动画的下拉菜单、弹层和子菜单会卡住：元素已在 DOM 中，坐标却在屏幕外（如 -9999），悬停不展开子菜单，`elementFromPoint` 命中下层面板，`/click-at` 落空，截图也可能停在旧画面。遇到这些现象先用 `/eval` 读 `document.visibilityState` 和目标弹层坐标确认原因，不要当作站点故障、权限问题或坐标算错。

处理按以下顺序，不为此激活标签页或抢焦点：

1. 在本 task 自有页面内用 `/eval` 装一次补丁，把 `requestAnimationFrame` 换成基于 `setTimeout` 的实现；导航或刷新后重装。装好后先关闭再重新打开弹层，再读坐标操作。补丁只改当前页面的脚本环境。页面首次渲染完成后再装：后台的 `setTimeout` 同样被限流，过早装会让首屏渲染更慢。首屏迟迟不出现时，用 `/wait` 等待目标元素再读 DOM。后台截图偶尔能推动一帧渲染，也可能超时，不用它等待首屏。截图返回 `504` 时按[截图排查](cdp-content.md#screenshot)处理。

   ```js
   (()=>{if(window.__rafPatched)return 'already';window.__rafPatched=true;let id=0;const m=new Map();
   window.requestAnimationFrame=cb=>{const i=++id;m.set(i,setTimeout(()=>{m.delete(i);cb(performance.now())},16));return i};
   window.cancelAnimationFrame=i=>{clearTimeout(m.get(i));m.delete(i)};return 'patched'})()
   ```

2. 仍不响应时，对目标选项依次派发 `pointerover`、`mouseover`、`pointerdown`、`mousedown`、`pointerup`、`mouseup`、`click`；确认是 React 组件时，可调用元素上的事件处理函数（React 16 的属性键以 `__reactEventHandlers$` 开头，较新版本为 `__reactProps$`），例如对子菜单标题调用 `onMouseEnter`、对选项调用 `onClick`。
3. 每步操作后回读页面或业务结果确认生效，不以调用返回为准。一次 `/eval` 只做一步并尽快返回，需要等待的事件放进 `setTimeout` 异步派发，避免整段等待触发 504 `UNKNOWN_RESULT`；结果未知的写操作先回读，不直接重放。

## 本地历史与站点参考

用户要找本人访问过的页面或公网不可检索的内部入口时，按目标关键词查询本地书签或历史；不为普通联网查询扫描无关浏览记录。

```bash
node "${CLAUDE_SKILL_DIR}/scripts/find-url.mjs" [关键词...] [--only bookmarks|history] [--browser chrome|edge] [--limit N] [--since 1d|7h|YYYY-MM-DD] [--sort recent|visits]
```

多词按 AND 匹配 title 与 URL，默认查询已安装 Chromium 系浏览器；`--browser` 限定来源。`--since` 与 `--sort` 只作用于历史，默认按最近访问倒序。历史检索优先使用 Node 内置 `node:sqlite`，不可用时自动回退到 `sqlite3` 命令或 Python `sqlite3`，Windows 无需单独安装 `sqlite3` CLI。

目标站点存在 `site-patterns/{domain}.md` 时按需读取；前检也会列出已有站点参考。记录中的发现日期和条件保留，经验失效时重新判断。业务任务不自动回写站点经验；仅在用户要求维护时记录已验证事实。
