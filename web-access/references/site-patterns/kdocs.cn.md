---
domain: kdocs.cn
aliases: [金山文档, WPS云文档, WPS 云文档, WPS表格]
updated: 2026-12-28
---

## 平台特征

金山文档电子表格（`www.kdocs.cn/l/<id>`）的正文网格由 Canvas 渲染，工具栏与弹层为 Vue 组件；以下均为 2026-12 在 Windows Edge 后台标签页中验证。

- `document.body.innerText` 和 AX snapshot 只能读到顶栏菜单，读不到表格单元格内容。
- 后台标签页首次加载后 Canvas 与菜单可能未完成渲染，先调用一次 `/screenshot` 触发渲染，再读取表格或操作菜单。
- `window.fileInfo` 记录 `version`、修改时间和权限（`user_acl`）；`window.APP.userid` 为 `fake_` 开头时表示未登录访客。

## 有效模式

### 读写单元格与核对登录态

通过页面内 `window.WPSOpenApi.EtApplication()` 读取和写入单元格，不依赖 Canvas 坐标或模拟键盘盲填：

```js
// 核对是否已登录（fake_ 前缀为访客）
const isGuest = String(window.APP?.userid || '').startsWith('fake_');

// 读取工作表内容与版本号
const app = await window.WPSOpenApi.EtApplication();
const sheet = await app.ActiveSheet;
const values = await (await sheet.UsedRange).Value2; // 二维数组
const cellText = await (await sheet.Range('A1')).Text;

// 写入单元格
(await sheet.Range('B5')).Value2 = '待写入内容';
```

- 写入前先读取 `UsedRange.Value2` 动态定位当前空行并去重，不要假设固定行号。
- 写入后等待自动保存（`window.APP._isSaved === true`），并另开新标签重开同一链接回读 `window.fileInfo.version` 与对应单元格，确认已真正落盘。
- 批注、形状与数据验证通过 `ActiveSheet.Comments`、`ActiveSheet.Shapes`、`Range(addr).Validation` 读取；不要对内部对象 `sheetData.private` 直接 `JSON.stringify`（存在循环引用）。

### 单元格内嵌图片（`=DISPIMG(...)`）

金山表格单元格嵌图存为 `=DISPIMG("ID_...",1)` 公式，`Shapes.Count` 保持为 0。在后台标签页中嵌入本地图片按以下顺序执行：

1. 先按[后台弹层处理](../cdp-interaction.md#后台标签页的弹层与菜单)在当前页面安装 `requestAnimationFrame` 补丁。
2. 选中目标单元格并确认当前为空：`await (await sheet.Range('E5')).Select()`。
3. 切到 `Insert`（插入）选项卡，点击 `Picture`（图片）打开下拉菜单（每步后按需调用 `/screenshot` 带动刷新）。
4. 对菜单中的 `Place in Cell`（嵌入单元格，右侧带 `>` 箭头）取 `getBoundingClientRect()` 中心坐标，用 `/click-at` 点击展开二级子菜单（出现 `Local` / `Cloud Space`）。
5. 此时 DOM 中会挂载属于该二级菜单的本地图片 `<input type="file">`：筛选条件为 `accept` 包含 `.png`、不包含 `.pptx`，且其父容器文字不是 `Place over Cells`（浮动图片）。给该 `<input>` 加上临时属性标记后，直接通过 Broker 的 `POST /v2/tabs/{targetId}/set-files` 传入本地图片路径。
6. 轮询目标单元格 `Value2` 直至出现 `=DISPIMG(...)` 且 `window.APP._isSaved === true`；全部完成后重开新标签回读各列值并截图目检渲染效果。

## 已知陷阱

- **访客态“伪可编辑”**：公开协作链接在未登录时 `user_acl.isLinkWrite` 与 `checkCanEdit()` 仍可能返回 `true`，但真正写入单元格时会触发登录拦截或页面跳转，导致 `/eval` 报 `Inspected target navigated or closed` 且内容未保存。写入前先检查 `window.APP.userid`（非 `fake_`）且无“立即登录 / Sign in Now”提示；需要登录时再走账号登录或用户接管流程（2026-12-01）。
- **微信扫码后可能停在多账号选择页**：WPS 微信扫码通过后，页面常会先进入多账号选择页，此时尚未真正完成登录，重新打开目标文档仍会停在 `fake_` 访客态。首次将登录页交给用户时，一次性提醒用户完成全部步骤：扫码后如出现账号选择页，先选定具备编辑和下载权限的账号并点击 `Sign In`（登录），等页面跳回金山文档表格后再回复，避免因为只停在扫码完成而反复交接登录（2026-12-28）。
- **三个易混淆的文件上传入口**：`Insert` 工具栏右侧的 `Local Files` 是插入本地附件（`<input>` 的 `accept` 含 `.pptx/.xls`）；`Picture` 下拉里的 `Place over Cells` 是浮动图片（不是单元格嵌图）；只有展开 `Place in Cell >` 二级菜单里的 `Local` 才是嵌入单元格图片。务必校验目标 `<input>` 的 `accept` 与父级文案，避免误传（2026-12-01）。
- **合成鼠标事件不展开 `Place in Cell >` 二级菜单**：对菜单项派发合成 `mouseover`/`mouseenter` 或查 React 属性无效（菜单为 Vue 组件），且 AX snapshot 对该项调用 `hover` 可能报 `STALE_REF (detached)`；直接对菜单项实时坐标执行 `/click-at` 可稳定展开二级菜单（2026-12-01）。
- **连续截图可能触发 `CDP_TIMEOUT`**：表格内嵌多张大图后，在刚切换选区或刚完成首帧截图后立刻再截 PNG 可能超时返回 504；验证截图留出 2–3 秒间隔，必要时改用 `format=jpeg`（2026-12-01）。
