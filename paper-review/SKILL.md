---
name: paper-review
description: >-
  核对论文原文中的具体技术疑问及笔记表述，也负责全文技术内容、论证、结果与结论的一致性审查（项目书、技术方案等其他成稿同样适用）、明确要求的模拟审稿，以及受邀审稿人的外部同行评审。用户问“这段总结准确吗”“这个指标对应哪里”“图表或公式是什么意思”时，按 source_check 只核对相关内容；普通论文总结沿用 Zotero 里的阅读工作流，查 Zotero 笔记和批注用 zotero-workspace-library，写入 Zotero 笔记目前没有技能支持。全文审查、预判审稿意见或填写 EDAS/审稿表进入对应模式。投稿格式和材料合规检查转 journal-submission；准备投稿或最终 Submit 不自动触发全文审查，终稿文字审校用 ieee-manuscript-edit。
---

# 论文审查

## 作用

根据当前请求选择局部原文核对、全文审查、投稿前把关或外部同行评审。

## 流程

1. 先读取请求和已有材料，确定是论文局部疑问还是完整文稿审查。
2. 判断用户角色和模式，不能把真实外部审稿当成普通原文核对或作者侧模拟审稿：
   - 原文核对（`source_check`）：用户要解释或核实论文中的技术关系、图表、公式、数值，或校正已有阅读笔记时，读取 [references/source-check.md](references/source-check.md)。直接回答相关问题，不做全文审查和投稿前把关。需要查 Zotero 笔记、批注或读库内 PDF 时用 `zotero-workspace-library`；写入 Zotero 笔记目前没有技能支持，给出可粘贴的文字，由用户在 Zotero 里保存。
   - 全文审查：用户要审查全文技术内容、论证、结果与结论是否一致时，读取 [references/full-review-checklist.md](references/full-review-checklist.md)，只报告实质问题。项目书、技术方案等其他成稿也用这一模式。
   - 投稿前把关：用户明确要求预判审稿意见、模拟审稿人或做完整的投稿前把关时，走 [references/submission-gauntlet.md](references/submission-gauntlet.md)（先 9 维预检后模拟审稿），目标刊的要求参考 `journal-submission` 的期刊画像及当前官方说明。仅要求投稿格式或材料检查时转 `journal-submission`；普通全文内容审查使用全文审查，不自动增加模拟审稿。
   - 外部同行评审：用户是受邀审稿人，要评价他人投稿、填写 EDAS/评审表或生成作者可见与 TPC 意见时，读取 [references/external-peer-review.md](references/external-peer-review.md)，按会务表单和评分说明完成真实审稿草稿。

当用户要求“无上下文读者测试”、稿件面向陌生读者，或文稿依赖大量前文背景时，可选读取
[references/reader-test.md](references/reader-test.md)。这是审查方法，不是自动阻断项；不把
用户材料发送到外部服务，也不把读者测试结果伪装成事实核查或投稿通过。

投稿前把关需要与投稿记录衔接时，可使用现有可选 `pre_submission_review` 记录：存在阻断项或必要维度无法核验时为 `blocked`；只有全部阻断项关闭后才为 `pass`。`pass` 必须同时给出 `checked_at` 和能定位到稿件、报告或官方要求的非空 `evidence`。保留已有记录及未解决问题；该记录不是所有投稿必须取得的通行证，未做审查不记为通过。

复用当前稿件已有审查：整稿已审且版本和适用要求未变时沿用；小改检查受影响部分，方法、数据、主要结论或结构实质变化时评估整稿重审。只有局部检查时不宣称整稿已审；用户要求全文审查时完成全文范围。结合请求和上下文选择范围，只有无法区分且会明显改变工作量时才询问。

外部同行评审不输出作者侧 `pre_submission_review`。先核对审稿授权、会务的 AI/保密政策、实际评分说明和可用材料；政策不允许 AI 辅助或尚未确认时，在读取或分析未公开稿件前停止。默认只在本地处理稿件，不把未公开内容、公式或可识别片段发送到搜索引擎或其他外部服务。

外部同行评审默认先生成中文审阅稿。用户确认评分和技术意见后，才把已确认内容译成英文；翻译阶段保持评分、事实、意见数量和严重程度不变，不重新开启技术评审。需要网页提交时，在完整英文记录之外再生成无 LaTeX、无段内硬换行的粘贴版。多栏会议评审表可复制并按会务字段调整骨架，期刊自由文本审稿（如 ScholarOne）按 [references/external-peer-review.md](references/external-peer-review.md) 默认采用统一编号短条：

- [assets/external-review-zh-template.md](assets/external-review-zh-template.md)
- [assets/external-review-en-template.md](assets/external-review-en-template.md)
- [assets/external-review-paste-ready-template.md](assets/external-review-paste-ready-template.md)

如果 Submission Policy 要求确认登记页与论文 PDF 的题目、作者或摘要一致，按
[references/external-peer-review.md](references/external-peer-review.md) 的逐字段方法核对。
只消除网页复制和 PDF 排版产生的差异；不能凭整体观感回答 `yes`，也不能用宽松归一化掩盖真实文字差异。

## 输出

全文审查按下面结构输出；`source_check` 按问题给出简短结论、原文位置及必要的修订句：

```text
必须修改
1. 原文位置：问题
   怎么发生：……（依据标明“查过”或“推测”）

结论：还有 N 处必须修改 / 未发现必须修改的问题
```

没有必须修改的问题时直接写 `无`。同一原因引起的问题合成一条，列出所有受影响位置。只报告值得作者花时间处理的问题，不为显得细而堆低价值意见，不把措辞偏好写成必须修改。问题根源是事实未定、证据不足、章节缺失或任务要求没统一时，先指出根源，不继续做表层润色。

## 边界

- 不用于从零起草文稿。
- 原文核对说明论文实际写了什么及其适用条件；论文方法、结果与结论的科学判断在本技能按所请求范围完成，按需读取[工程科研检查](../technical-writing/references/engineering-validation.md)，不从局部问题自动扩展为全文审查。独立实验设计、比较方法与结果解释交给 `technical-writing`；合规或代理师审阅仍由相应专业流程承担。
- 用户如果只要求直接改稿，不强制先做长篇审查。
- 作者收到审稿意见后要写 rebuttal 或 response letter 时，转到 `ieee-manuscript-edit`；处理投稿页面、决定信或返修提交时转到对应投稿 skill。
- 外部审稿意见始终是供用户本人核验的草稿；不代替用户的独立专业判断，不代填独立性声明，也不代为提交审稿表。
- 日常论文解读沿用 Zotero 工作流，不自动开展完整审稿、生成本地总结或整篇付费重跑。局部核对完成即可交付。

## 相关技能

- 通用写作流程与编辑：[../writing-router/SKILL.md](../writing-router/SKILL.md)
- 工程申报写作：[../project-writing/SKILL.md](../project-writing/SKILL.md)
- SCI/IEEE 论文精修与初稿定稿：[../ieee-manuscript-edit/SKILL.md](../ieee-manuscript-edit/SKILL.md)
- 工程指标可行性：按需参考[指标可行性判断](../technical-writing/references/metric-feasibility.md)；申报指标由 `project-writing` 承接，技术方案指标由 `technical-writing` 承接。
- 选刊定位（投稿前把关的期刊要求参考）：[../journal-submission/references/journal-selection.md](../journal-submission/references/journal-selection.md)
- 投稿系统、决定信、返修提交和录用后事务（含 IEEE）：[../journal-submission/SKILL.md](../journal-submission/SKILL.md)

## 相关文件

- 论文原文与笔记核对：[references/source-check.md](references/source-check.md)
- 全文审查清单：[references/full-review-checklist.md](references/full-review-checklist.md)
- 投稿前把关（预检+模拟审稿）：[references/submission-gauntlet.md](references/submission-gauntlet.md)
- 外部同行评审：[references/external-peer-review.md](references/external-peer-review.md)
- 无上下文读者测试（可选）：[references/reader-test.md](references/reader-test.md)
- 触发边界测试：[references/trigger-evals.json](references/trigger-evals.json)
- 外部审稿行为回归：[evals/evals.json](evals/evals.json)

## 维护

- 这份 skill 只保存通用的审查方法，不保存单个项目的事实或一次性结论。
- 如果它和 `ieee-manuscript-edit`、`writing-router` 等 skill 的分工范围出现交叉，优先先改 `description` 和触发测试，再考虑扩正文。
