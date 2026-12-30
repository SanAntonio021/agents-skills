---
name: latex-paper
description: 论文初稿试排、分区计词和图表统计，Markdown 或 Word 转 LaTeX 投稿工程，IEEEtran 等期刊模板迁移、公式图表、BibTeX、交叉引用、浮动体、编译排错和投稿打包。文字修改结合 ieee-manuscript-edit，Word 排版用 docx。
---

# Markdown 转 LaTeX 投稿工程

## 本地文稿版本保护

实际写入本地 `.md` 或 `.tex` 前，读取并执行 [../writing-router/references/document-version-protection.md](../writing-router/references/document-version-protection.md)，核对当前文件、项目目录和已有改动。已有 Git 按项目约定使用；Git 不适用时通过新副本或已有备份继续，不默认提交或增加 baseline、WIP 确认。只读排错和方案说明保持只读。

如果输入是已经投稿、已经打包或明确冻结的稿件，先读取并执行
[references/journal-template-migration.md](references/journal-template-migration.md)。已提交或冻结的那一份保持不动，在工作工程中适配模板、制作图件版本并实施已授权的文字修改；新发现的科学内容疑问单独讨论。

## 定位

这份 skill 管"从现有稿子到能编译、能投稿的 LaTeX 工程"这一段。纯转换保留科学内容；用户同时授权改文时，结合 `ieee-manuscript-edit` 一并完成，复用已确认的修改要求。新出现且无法自行查明的科学含义歧义单独讨论，只暂停依赖该问题的修改。

它只在当前期刊指南或当前投稿页面明确要求时生成并验证 source 包。页面只要求 PDF 或 Word 时，不额外生成 ZIP。投稿系统的文件类型、表单和提交事务交给 `journal-submission`。

## 工作流

### 1. 确认目标模板

先读取当前任务、已有工程和项目约定，复用已确定的目标期刊与模板；仅影响模板选择的信息缺失、冲突且无法自行查明时询问。以该期刊当前官方模板为准。明确 IEEE 时，优先使用本仓已有缓存：

- IEEE Transactions / Letters（IEEEtran.cls + bare_jrnl 样例）：`../ieee-manuscript-edit/assets/ieee-official-templates/transactions-journals-letters/latex-extracted/`
- IEEE Access：`../ieee-manuscript-edit/assets/ieee-official-templates/ieee-access/latex-extracted/`
- IEEE Journal of Microwaves（IEEEjmw.cls）：`../ieee-manuscript-edit/assets/ieee-official-templates/ieee-journal-of-microwaves/latex-extracted/`

缓存里没有的期刊，先到期刊官方作者页取最新模板，核对 cls 版本和年份，再开工。运行时找不到缓存路径时（同步目录下相对路径可能不同），退回官方下载。

### 初稿试排

目标期刊已定、全文初稿写完时，先测篇幅，再交作者细读。只限词数和图表数时直接统计，不必建工程。限页又限词时两项都查。

1. 在系统 `TEMP` 新建本次子目录。已有工程只复制模板，按需取用图件和已核实条目，保留原工程，不提前创建正式目录。英文用现稿，中文在临时目录快速粗译成英文，保留章节、段落、公式、表格、图题、已核实引用、模拟数、`_sim` 图和科学限定。只在临时试排稿去掉首尾模拟说明和 `<mark>` 外壳。
2. 限页时按[预览与试排](references/md-to-latex-conversion.md#补实验前的预览)排入图表，给缺少的文献和计入页数的作者简介、致谢留位置。用目标模板按第 6 步编译。对漏转义 `%`、`_` 等小错误自动修正重编一两次，仍失败就统计文字和图表，说明没测到页数。
3. 运行[测量脚本](scripts/measure_paper_layout.py)。下例从技能目录调用，稿件路径指向临时文件。`text` 只用 Python 标准库，`pdf` 需要 PyMuPDF。

```text
python -B -X utf8 scripts/measure_paper_layout.py pdf --pdf <main.pdf> --tex <main.tex> --cn-md <中文稿.md> --target-pages 8 --columns 2 --pretty
python -B -X utf8 scripts/measure_paper_layout.py text --input <英文稿.md> --methods-sections "Methods,Experimental Setup" --include main,methods --max-words 4000 --max-combined 6 --pretty
```

默认输出 JSON，`--pretty` 显示简表。`text` 接受 Markdown 和 LaTeX，分别列摘要、主文、方法和图注。用 `--abstract-sections`、`--main-sections`、`--methods-sections`、`--captions-sections` 指定一级节名，多个用逗号分开。`--include` 默认只计 `main`，可按期刊规则加入 `abstract`、`methods`、`captions`。另有限额时分别传 `--max-figures`、`--max-tables`。`over_by` 正数表示超限。核对补充材料、特殊宏和自定义标题是否分对，临界值按期刊计词口径复核。

`pdf` 从同名辅助文件和页面文字核对起始页、图表落页及日志。`--tex` 可加上分节统计，`--cn-md` 用来推算增删汉字数。`remaining` 是末页各栏剩余比例的平均值，一页减去这个比例可估末页用量。图表独占页、跨栏留白要看 PDF 确认。无模板尺寸记录时版心按比例估计。各节页数按词数分摊，公式密集、图表只有宽度或文献不计页时，结合实际页面另核。增删建议以指定总页数为准，未指定时以当前页数为准，负数表示应删。

按 [论文初稿的改稿范围](../ieee-manuscript-edit/SKILL.md#起草与试排)决定是否精简和重排。核对后清理本次临时目录，需要用户查看 PDF 时留到看完或方案确定后。确需沿用目标页数才在已有审阅说明中记一句，不把临时图框假设写进项目记录。中文全文确认后不等实测，按下节建立或更新正式英文工程。

### 2. 搭工程骨架

文件归属与临时文件清理遵循共享全局规则。在论文目录下新建独立 LaTeX 工程，默认 `paper_<简称>/latex/`，项目已有工程位置时沿用；tex 文件不与 md 草稿平铺在同一层。图件及其他构建依赖取自正式位置，不能依赖系统临时目录或历史遗留的过程目录：

```
paper_<简称>/
├── figures/              # 图源和成品图，各提交版本共用
└── latex/
    ├── main.tex          # 主文件，从模板样例改
    ├── refs.bib
    ├── figures/          # 编译用副本，从上一级 figures/ 复制，使工程可单独打包上传
    ├── IEEEtran.cls      # 模板文件随工程走，保证可移植（Overleaf 直接可用）
    └── IEEEtran.bst
```

sections/ 拆分只在稿子超长或多人协作时用；单人单稿默认单文件，减少交叉引用维护成本。

### 3. md 转 tex

转换前按下方“内容同步与排版保留”核对审阅加粗，避免误转成 `\textbf{}`。

用 Pandoc 转换含[文献引用](../writing-router/references/markdown-writing.md#文献引用)的主稿时，保留引用键供 LaTeX 排版。BibTeX 工程可用 `pandoc draft.md -o body.tex --top-level-division=section --natbib`。IEEEtran 使用标准 `\cite` 时，将生成的普通 `\citep{key}`、`\citep{key1, key2}` 分别转为 `\cite{key}`、`\cite{key1,key2}`。使用 biblatex 的工程改用 `--biblatex`。导出可编辑的 LaTeX 源码时不用 `--citeproc`，以免把引用提前排成静态文本。

得到底稿后按 [references/md-to-latex-conversion.md](references/md-to-latex-conversion.md) 的映射表逐类修正；没有 pandoc 就直接按映射表手工转。无论哪种方式，转换后必须过一遍该文件末尾的"常见残留清单"——pandoc 处理不了的 Unicode 符号、中文标点、图表环境细节是返工的主要来源。

转换原则：

- 章节、公式、图、表全部加 `\label`，从一开始就用 `\ref`/`\eqref`/`\cite`，不留裸编号。
- 数值和单位统一用 siunitx（`\SI{300}{\GHz}`、`\SI{20}{Gbit/s}`）；模板与 siunitx 冲突时退回 `$300\,\mathrm{GHz}$` 风格并全文统一。
- [补实验前](../ieee-manuscript-edit/SKILL.md#先写论文后补实验)的正式工程按[转换说明](references/md-to-latex-conversion.md#补实验前的预览)把 `<mark>` 转为黄底 `\simval`，首尾说明转成注释。
- 按投稿尺寸排入 `_sim` 图，实物照片可暂留同比例 `TEMP-FIG` 空框。

### 4. 参考文献

- 将稿件引用和已核实的文献条目接入 `refs.bib`；缺失或可疑的元数据、DOI 及版本核实交给 `paper-search`，复用其结果。
- 保留已有 BibTeX key。从 Zotero 导出的新增条目用 `zotero-workspace-library` 导出的键，不改写；不经 Zotero、手工新增的条目沿用工程约定，无约定时使用 `firstauthor-year-keyword`。引用样式遵循目标模板，IEEEtran 工程使用 `IEEEtran.bst`。
- 检查正文引用与条目对应、样式及编译结果；需要取得原文时由 `paper-search` 协调 `paper-download`。

### 5. 内容同步与排版保留

同步时机与修改归属统一按[主稿与交付](../writing-router/references/collaborative-writing.md#主稿与交付)。默认在 Markdown 中审阅文字，本批内容确认后再集中同步到 LaTeX 并编译；既有项目明确以 LaTeX 等其他文件为主稿时沿用其约定。纯排版任务直接处理 LaTeX，确有需要时可提前编译预览。

- 读取当前 Markdown 和现用 LaTeX，核对用户新增内容及已确认的修改范围，确保本次同步范围内没有残留的审阅加粗。已有工程按对应章节、段落、公式或图注更新内容，保留表格列宽、表头换行、公式断行、图表位置及其他已确认排版。
- 使用转换或构建脚本时，让上述排版设置保留在现用模板、生成规则或工程中，并检查再次生成后的结果；更新正文不覆盖人工排版。没有生成器时沿用现有工程，不为同步另造工具。
- PDF 中的内容问题返回 Markdown 修订，确认后再同步；格式问题在 LaTeX 及必要构建设置中处理。无法核实的科学含义先讨论，只暂停相关修改。
- 交付前回读实际 PDF，核对其与已确认 Markdown 的术语、数值、公式、图表文字及结论一致，并检查受影响页面和引用。编译成功与内容同步分别核验。

### 6. 编译验证

- 默认 `latexmk -pdf main.tex`，模板指定其他引擎时按模板执行；没有 `latexmk` 或因缺少 `perl` 无法启动时，改用 `pdflatex → bibtex → pdflatex ×2`（无 `.bib` 时 `pdflatex ×2`）。
- 通过标准：零 error；warning 里 undefined references、multiply defined labels、citation undefined 必须清零；overfull hbox 超过 10 pt 的逐条处理。
- 常见报错对照和处理见 [references/compile-and-submission-checklist.md](references/compile-and-submission-checklist.md)。

正式英文稿编译后，用 `measure_paper_layout.py pdf --pdf <main.pdf> --tex <main.tex>` 第二次核对页数、分区词数和图表落页，调好英文篇幅和版面。换刊后同样核对。投稿前无论是否打包，都按[投稿前自查](references/compile-and-submission-checklist.md#投稿前自查)核对，补齐实测数值和正式图件后再提交。

### 7. 条件性投稿打包

只有目标期刊指南或当前页面明确要求 source 包时，才执行 [references/compile-and-submission-checklist.md](references/compile-and-submission-checklist.md) 的打包清单。页面只收 PDF 或 Word 时，本步骤记录为 `not_required`，不生成 ZIP。

## 边界

- 内容精修（术语、图注文字、结论强度、中改英）用 [ieee-manuscript-edit](../ieee-manuscript-edit/SKILL.md)，沿用上方“定位”与“内容同步与排版保留”的范围要求。
- 图件绘制与 IEEE 图规范用 [paper-figure-review](../paper-figure-review/SKILL.md)，Word 版式交付用 [docx](../docx/SKILL.md)。
- 文献检索与元数据核实用 [paper-search](../paper-search/SKILL.md)，PDF 获取与索引用 [paper-download](../paper-download/SKILL.md)，按上方“参考文献”衔接。
- 投稿页面、文件类型和生命周期记录用 [journal-submission](../journal-submission/SKILL.md)，source 包仍按“条件性投稿打包”判断。
