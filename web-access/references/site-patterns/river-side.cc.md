---
domain: river-side.cc
aliases: [River Side]
updated: 2026-12-29
---

## Discourse 编辑原帖

2026-12-29 在后台标签页编辑原帖时，`fill` 后输入框已是新稿，预览仍显示旧版下载链接。两次编辑中，一次在输入后稍等即同步，另一次还需处理后台渲染停顿。

- 在当前楼层打开的 `#reply-control.composer-action-edit` 内，读取 `.d-editor-input` 的值、`.d-editor-preview` 的正文和其中各目标链接的 `href`。按[论坛编辑器预览](../cdp-interaction.md#论坛编辑器预览)核对。
- 预览未刷新时，先让编辑器收到输入和变更事件（`input`、`change`），移出焦点后稍等再查。若标签页为 `hidden` 且渲染仍停滞，可按[后台标签页的弹层与菜单](../cdp-interaction.md#后台标签页的弹层与菜单)第一步处理动画帧，再通过编辑器输入原定稿件并复核。
