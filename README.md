# agents-skills

这是我个人维护的 Claude Code 和 Codex CLI 技能库，通过 [cc-switch](https://github.com/farion1231/cc-switch) 分发到本地环境。

## 这是什么

这个仓库按“一个顶层目录对应一个技能”的方式组织。每个技能目录里都有 `SKILL.md`，也可能包含 `references/`、`scripts/`、`assets/` 或 `agents/` 等辅助材料。

当前目录结构采用 `cc-switch` 需要的扁平根目录形式。

## 适用范围

这个仓库主要用于我自己的多设备技能同步。

仓库公开，是因为当前 `cc-switch` 可以直接消费公开 GitHub 技能仓库；同一流程下私有仓库鉴权还不够方便。

其他人可以浏览或 fork，但这里的技能首先按我的个人工作流维护，不承诺通用兼容性或支持。

`paper-download` 内置的 IEEE/Optica 机构访问模块按 MIT 许可证公开发布，许可证见该技能目录。它采用尽力维护模式：Windows 第一版提供安装、诊断、登录交接和失败回退，使用时需同时安装 `web-access`，并准备 Python 3.10+ 与 Node.js 22+；但不承诺所有学校、出版社或浏览器版本长期兼容。

## 使用方式

1. 安装 `cc-switch`。
2. 在仓库管理里添加 `SanAntonio021/agents-skills`，分支选择 `main`。
3. 由 `cc-switch` 将技能安装到 `%USERPROFILE%\.claude\skills\` 和/或 `%USERPROFILE%\.codex\skills\`。

## 维护约定

- 公开文档里使用 `%USERPROFILE%`、`<agents-root>`、`<projects-root>` 这类占位符，不写死本机私有路径。
- 技能之间的引用使用技能名或仓库内相对链接，不再引用旧的私有目录结构。
- 部分 Word 格式化技能只保留样式配置文件，原始示例 `.docx` 文件不会放进公开仓库。
- 新测试与试跑临时材料统一放入系统临时目录并在核验后删除，不再新建 `过程文件/`。正式技能保留在仓库根目录，原始报告保持不变。
- `lark-base` 本地接管飞书官方 Base 技能完整包（与 `larksuite/cli` 仓库内容一致），保留 MIT 许可和官方内容，并补充套餐不含行列权限时的角色配置说明、已有 BaseApp 页面改造检查；后续官方更新先比较整体差异再合并，不直接覆盖本地版本。
- `lark-doc` 与 `lark-whiteboard` 采用分工维护：`lark-doc` 本地接管官方完整包（创建和导入统一使用 `docs +create`），只负责文档位置、空白画板块、文档/画板 token 与 block ID；`lark-whiteboard` 是单个画板内图示能力的唯一 owner，负责图型判断、图内容清单、原生对象创建与局部编辑、回读和看图。系统架构、信号链、接线和模块拓扑使用可编辑原生对象；Mermaid、PlantUML、SVG 仅在用户确认后作为非原生路径使用。官方 `lark-doc` 更新先比较整体差异再合并，不直接覆盖本地版本。
- 技能发布由 [agent-rules](agent-rules/SKILL.md) 统一执行；运行时生效、管理界面显示与云端分发分别核验，具体流程集中维护在[发布说明](agent-rules/references/skill-publication.md#技能定向发布)。

## 实验方案与记录

[lab-notebook](lab-notebook/SKILL.md#讨论实验方案) 从要回答的问题、对照组和判断指标开始设计实验。模拟通道试跑通过。讨论时主稿和数据均未改动，确认后复用三次同条件记录，只补测缺少的一次，旧数据和操作者备注均保留。

## Edge 浏览器连接

2026-11-22，`web-access` 排查确认 Edge 反复弹出「允许控制」时仍是同一浏览器进程，Broker 重启后建立了新的调试连接。`b99bf6f` 修复版本差异触发的空闲 Broker 替换，健康且协议兼容的连接继续复用。`db195be` 修复只读前检会创建或迁移配置的问题。

当次发布已通过 CC Switch 在维护电脑安装 `existing-edge.7`。发布前后，在用的 `existing-edge.6` Broker 进程和握手时间一致。52 项模拟集成测试及 126 项单元测试通过，覆盖忙碌和空闲 Broker 的连接复用，以及缺失配置和旧配置的只读检查。真实 Edge 仅核验了连接连续性。新 Broker 代码在下次启动时加载，重新建立浏览器连接时 Edge 仍可能要求授权。排错和验收方法见 [浏览器生命周期](web-access/references/cdp-lifecycle.md#维护和版本切换)。

## 组会与长篇汇报流程

组会流程由 [lab-report-slides](lab-report-slides/SKILL.md) 维护，模板实样确认、双对话分工和双稿交接由 [pptx 协作流程](pptx/references/presentation-workflow.md) 维护。简单日报继续轻量制作与验收。

2026-11-28 原始素材核对改进验收。用户确认的两项改进已写入技能及素材参考。讨论页面前主动盘点原始资料及整批覆盖，确认页面时展示素材预览、整批概况和选取依据。

现有自动化测试通过（113 passed、34 subtests passed）。离线合成数据分析和独立行为试跑均通过，主动查出计划 6 份、实际 5 份、可读 4 份、损坏 1 份、缺失 1 份，核对了 16 条文件级 S 参数曲线及 A/B 分组，并识别出两份完全重复文件。试跑展示了全量四参数与 S21 重点预览，说明 2.0 dB 组间差值、10.2 GHz 单点下降及选取依据。图像目视检查、输入文件清单、字节数和 SHA-256 保护均通过，并停在素材与页面确认阶段。该验收使用合成样本，真实台架测试及最终 PPT 制作未在本次验证范围内。

旧 `quick_validate.py` 对既有 `compatibility` 字段和 description 长度报错，正式源码未通过该旧校验器。临时兼容副本通过，原字段保持原状。

提交 `e322519730b0fdb47c23e0a47ee00a7d86e16a7b` 已完成定向发布，执行轮发布及同参数 `-VerifyOnly` 均返回 `runtime_active`，CC Switch、Codex、Claude 副本 verified，`non_target_unchanged=true`。

本轮收尾复核曾因桌面版本变化（`app_identity_changed`）及通道占用（`operation_busy`）受阻。CC Switch 4.0.44.0 后台通道恢复后，以同一提交及完整参数再次执行 `-VerifyOnly`，退出码 0、状态 `runtime_active`，来源回执及 CC Switch、Antigravity、Claude、Codex 四层副本均 verified。

2026-11-23 日报验收。首轮展示首页草稿和候选取舍，询问补充后等待回复。展示已定稿的长文档时，采用终稿 PDF 的完整逐页总览并附全文。隔离试跑验证了首轮停点、修改首页后的重新确认、10 页 PDF 总览和实测展开页的写法。定向发布提交 `341f1bef56429f2de03605c2c9dd2fc54a9d3742`，CC Switch、Codex 和 Claude 的运行版本通过同参数只读复核。自动触发待单独试跑。

2026-11-17：日报在素材确认后增加“讨论并确认下一步工作”，再进入制作；组会末页同样先讨论。已确认安排直接沿用，未确认建议不写入PPT。两次独立文本行为试跑分别验证主动讨论和复用已有确认，均通过；本次仅修改流程文字，未重跑PPT渲染。提交 `1bd1f00a` 已发布，CC Switch、Claude、Codex 副本及同参数只读复核均通过。收尾已回收本轮试跑记录及5个已无正式内容的旧回执、缓存或空目录，恢复入口已核实；其余20个过程目录因近期其他任务、含测试工程或材料用途尚未确定而保留。

2026-11-16 验收：源码提交 `dd4cccbd` 已发布，CC Switch、Claude、Codex 副本及同参数只读复核通过。独立文本行为试跑覆盖模板先行、用户修改与删页保留、占用时暂停替换及日报分流；实际 PPT 对象合并、文件锁和原生渲染未在该试跑中验证，也未开发自动合并工具。

## 过程文件清理

2026-11-28，已分两批完成项目根目录全部 23 个历史过程目录的核查与清退：首轮回收 12 个仅含可重建样本或回执的目录；随后经逐项核实剩余 11 个目录均无唯一正式成果或外部引用依赖，已全部送入 D 盘系统回收站并逐一核实 `$I`/`$R` 恢复入口，空的 `过程文件/` 目录已删除。
