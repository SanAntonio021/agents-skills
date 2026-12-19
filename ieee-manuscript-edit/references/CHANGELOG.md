# Changelog

## 2.1.1 - 2026-12-18

- 严格缩写审计支持用编号范围一次定义同一术语下的多个成员，逐项核对登记情况，并检查括号前的中文或英文全称。
- 术语表中文列可用 `【型号】` 或 `【专有名称】` 标明无需首次定义的条目。未标记的条目沿用原规则。

## 2.1.0 - 2026-12-18

- 中英文论文规则新增“章节交叉引用”检查：区分 Nature 系列（正文不用编号章节引用，引言不写逐节导读，引言末段概括主要结果和结论）与 IEEE Transactions（结构安排最多一段，正文章节引用通常不超过 2 处）；草稿不留节编号占位。终稿审校第 4 步引用该检查。依据为 28 篇工程类论文全文抽样及 Communications Engineering、IEEE 编辑手册的官方说明。

## 1.0.0 - 2026-08-16

- 新增英文 Markdown 和单文件 LaTeX 的“终稿规范化”模式。
- 新增只读 `audit_manuscript_conventions.py`，输出稳定 JSON 或 Markdown 报告。
- 将 Abstract、正文、每个图注和每个表注作为独立缩写作用域。
- 区分安全修复、人工复核、受保护科学限定和未解析结构。
- 增加图注自解释、防御性元话语和重复内容的保守检查。
- 增加否定链和间接否定的 review-only 审计，覆盖配对结构、固定短语、原子否定及编号屏蔽。
- 明确 `fail...to` 的长距离匹配、嵌套 `neither...nor`、小数点和面板 caption 的分句边界，并屏蔽 Setext/原始 HTML Markdown 结构、扩展 LaTeX 表格和行内代码。
- 否定链仍只生成人工复核候选；科学限定（包括 `cannot be ruled out` 和 `cannot be excluded`）不自动改写。
- 明确 `paper-review`、`latex-paper` 和 `style-vocab` 的职责边界。
