# Research Exchange / Atypon 租户边界

最后核对：`2026-07-25`。官方入口见 [../official-source-index.md](../official-source-index.md)。

## 先识别租户

Research Exchange 页面可能由不同出版组织使用。先记录主机名、出版组织、目标期刊和当前页面。

- `rex-docs.atypon.com/wiley-rex/` 文档直接描述 Wiley 租户。
- T-MTT 官方作者页指向 `ieee.atyponrex.com`，证明 IEEE 使用 Atypon Research Exchange 租户。
- 同属 Atypon 平台族不表示字段、页序、Reviewer PDF、Cover Letter 或最终按钮完全一致。

Wiley 文档只能作为 Wiley 租户规则，或作为 IEEE 当前页面的比较线索；不跨租户推断字段、页序、proof 或按钮，也不能替代 IEEE 当前页面和期刊指南。

## Wiley 文档已确认事项

- Match Organizations 使用规范机构匹配；找不到时允许 `Organization is not listed` 路径。
- Reviewer PDF 对多数 Wiley 期刊可能不可用，官方明确不要求生成或查看。
- Final Review 的最终动作名可为 `Complete my submission`。

这些按钮和要求不能直接推广到 IEEE 租户。

## IEEE Atypon 租户

- 逐页读取当前页面标题、字段、帮助文字、错误和按钮。
- T-MTT 已观察到的页序和动态问题只放在 [../journals/tmtt.md](../journals/tmtt.md)。
- 当前页面缺少某字段时记录 `not_present`，不推断所有 IEEE 期刊都没有该字段。
- Reviewer PDF、Cover Letter、source 和 graphical abstract 都是条件项，以当前页面为准。

## 统一操作

1. 记录当前租户和页面证据。
2. 对照目标期刊当日指南。
3. 填写后回读值，并更新 `operation_history`。
4. 机构状态记录为 `matched`、`manually_entered` 或 `not_listed`。
5. 核对页面要求的 proof/preview。换稿后可选预览的处理见下文。
6. 清除阻断错误后，按当前稿件准确提交授权执行并读取平台回执。


## IEEE 历史实例补充

曾出现 Article Type / Qualifications、Upload Manuscript、Title / Abstract、Authors / Affiliations、Match Organizations、Additional Information、Cover Letter 和 Final Review；这是单次观察，不是固定页序。

平台联络人与论文通信作者分开记录；某次系统仅允许一个平台联络人，不限制论文正文通信作者数量。CRediT、推荐审稿人及 Qualifications 由期刊动态启用；没有字段时记为 `not_present`，不向 Cover Letter 强塞名单。Qualifications 曾询问相关 T-MTT 论文，不能扩大成固定引用数量。

编辑部退回未作决定时保留 Resume Submission 原意，不伪造返修决定；Accepted, Updates Requested 按当前补件页处理。

### TTST 初投换稿示例

以下为 IEEE Transactions on Terahertz Science and Technology（TTST）一次初投的操作经验，以当前页面接受的文件类型和提示为准。

1. **替换主稿。** 页面要求 LaTeX 源文件且接受 ZIP 时，多文件工程优先用完整源码包，包含主文件、子文件、文献库、图件和必要的模板依赖。用解压后的工程编译核对。若页面要求选择主文件，选包内实际编译入口。另有 PDF 栏时上传同版 PDF。保存后确认源码包与 PDF 各一份，未重复上传独立的主文件，其他附件保持原样。
2. **重查进度。** 换稿后返回进度页。若 Additional Information 被标记为需重确认，逐项对照已确认的回答及关联附件，包括投稿信、前期论文与差异说明、代码和数据共享选项。原意未变就沿用已有授权并确认，新增或变化的实质选择另行核实。保存后重查进度。
3. **核对审稿人版本。** 正文、引用或图件有变动，旧 Reviewer PDF 的检查结果即失效。用最终上传件重新生成并打开预览，核对修改处、图表、匿名要求和送审附件的顺序、遗漏与重复。按页面区分送审文件和仅编辑可见的文件。若预览可选且暂不可用，说明未核对的部分，不自行增加提交条件。`Build Reviewer PDF` 只生成预览，`Complete my submission` 才是本例的正式提交操作。
