---
domain: google.com
aliases: [Google, Google 搜索, policies.google.com]
updated: 2026-12-18
---

## 平台特征

Google 搜索结果页的底部位置提示通常在 `#footcnt`。该提示可能写明“根据您的活动记录”、
“根据您的地点（住址）”或 IP 推断来源；它是 Google 本轮采用的位置来源信号，不是对用户物理位置的独立证明。

## 有效模式

1. 在当前 task 自建的 Google 搜索 tab 等待页面加载；不接管用户已有 tab。
2. 用 `/scroll` 的 `{"direction":"bottom"}` 到页面底部，然后以受 task 鉴权的 `/eval` 读取
   `document.querySelector('#footcnt')?.innerText`。同时保留完整页脚原文和读取时间。
3. 位置验收要把同一时段的浏览器出口回显、Google 页脚和代理日志并列。IP 城市数据库不一致时，只报告
   它们不支持页脚城市结论，不能用节点名称替代出口证据。

## 已知陷阱

- Cookie 同意页、未加载的搜索结果或很短的页面可能没有 `#footcnt`；先确认页面实际是结果页，不把缺失页脚解释成定位已刷新。
- 页脚明确写“根据您的活动记录”或“根据您的地点（住址）”时，不要仅凭浏览器定位权限、Windows 定位或
  IP 反向库宣称已经修复。除非用户另行授权，不能由此修改 Google 账号、活动记录或住址。
- 若用户仅授权 Edge 本机改动，删除 Cookie 也只能针对已识别的位置 Cookie；无法识别且只能清整站 Google 数据时停止并说明可能退出登录的影响。

## Google 关联地区申请

在 `policies.google.com` 的 `country-association-form` 上，按页面显示的登录账号核对申请人。`/u/数字/` 仅表示当前会话里的账号顺序。目标地区和理由以用户提供的信息为准，不从网络出口或其他账号推断。

按[自定义下拉框](../cdp-interaction.md#自定义下拉框)选国家。英语页面选美国后会出现 `Select a subregion`，按州名选择。提交前核对 `Select a region` 和 `Select a subregion` 两个控件各自的值、勾选的理由及说明。字段滚出视口后若读到空文本，重新查看快照里的控件值，必要时滚回该字段确认。

按[提交回执](../cdp-interaction.md#提交回执)逐个核对。页面显示 `Your request has been submitted` 或同义提示时，核对回执中的国家、州和通知邮箱。匹配后只报告申请已提交，等待 Google 审核。地区生效和具体产品能否使用需要另行验证。
