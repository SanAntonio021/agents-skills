# Markdown → LaTeX 映射规则

pandoc 能做结构转换，但论文投稿级别的 tex 需要在它的输出上逐类修正。没有 pandoc 时直接按本表手工转。

## 结构映射

| Markdown | LaTeX（IEEEtran） | 注意 |
|---|---|---|
| `# 标题` | 论文题目进 `\title{}`，不是 `\section` | md 首个 H1 通常是题目 |
| `## 一级节` | `\section{}` | IEEE 节名用 Title Case 或全大写按模板样例 |
| `### 二级节` | `\subsection{}` | |
| `**粗体**` | 视语义定：术语首次定义用正体+缩写 `(THz)`，强调慎用 `\emph{}` | 论文里大部分 md 粗体应该删格式保留文字 |
| `- 列表` | `\begin{itemize}` | IEEE 正文少用列表，考虑改成行文 |
| 脚注 `[^1]` | `\footnote{}` | |
| 超链接 | 正文引用改 `\cite`；纯 URL 用 `\url{}` 且尽量移入参考文献 | |

## 公式

| Markdown | LaTeX | 注意 |
|---|---|---|
| `$...$` 行内 | 保持 `$...$` | |
| `$$...$$` 独立 | `\begin{equation}\label{eq:xxx}...\end{equation}` | 全部编号加 label；确实不需编号才用 `equation*` |
| 多行推导 | `align` 环境 | 对齐符 `&` 放关系符前 |
| 正体单位/缩写混进斜体 | `\mathrm{}` 或 siunitx | SNR、BER 这类缩写在数学环境里用 `\mathrm{SNR}` |

## 补实验前的预览

**第一次试排。** 临时粗译稿去掉首尾模拟说明和 `<mark>` 标签，保留数值、表格和 `_sim` 图。

**正式英文工程。** 中文确认后就建好工程。调用 Pandoc 前，把 `<mark>`、`</mark>` 换成纯字母串 `SIMVALOPEN`、`SIMVALCLOSE`，把标记内的 Unicode 负号转成数学负号，例如将 `−29.8` 写成 `$-29.8$`。转换后还原为 `\simval{...}`，如 `\simval{$-29.8$}`、`\simval{0.02\%}`、`\simval{$2\times10^{-4}$}`。首尾说明逐行转为 `% SIM-DATA-NOTE: ...` 注释。

在导言区定义零边距的健壮宏，正文、表格和 `\caption` 共用。核对转换前后的标记数量和 PDF 黄底。用 `siunitx` 排表时，`S` 列写 `{\simval{130.51}}`，也可用普通右对齐列。

```latex
\usepackage{xcolor}
\DeclareRobustCommand{\simval}[1]{{\setlength{\fboxsep}{0pt}\colorbox{yellow!35}{\strut #1}}}
```

**图表。** 正式图和 `_sim` 图都按投稿尺寸排。临时试排缺图或正式工程待补照片时，留同比例空框、图号、正式图题和标签。没有尺寸时单栏单图用 5.5 cm，单栏上下两幅子图用 8.5 cm，跨双栏 `figure*` 用 7.5 cm。下例放在图环境的 `\caption` 前，图号换成当前编号。表格按实际内容排，试排时结构未定就按预计行数留高。

```latex
\centering
\fbox{\rule{0pt}{5.5cm}\makebox[.85\linewidth]{TEMP-FIG 1}}
```

**文末留白。** 只排正文实际引用且已核实的文献。未核实条目归入缺数，临时稿去掉对应的 `\cite`。每缺一篇，在文献末尾另放一个高约 2.5–3 行的短段，让相邻段之间能换栏或分页。有三篇以上真文献时用实际平均高度校准。作者简介按人数和模板样例留高，致谢按预计行数留高，较长的拆成几段。期刊不计入的部分不扣正文空间，另核对正文结束位置。

下面的 pdfLaTeX 示例用于临时稿。导言区定义一次，正文开始后记录版心，末尾按需重复带注释的行。`\pdfsavepos` 在日志中记录空白段底部，便于测量末页。单栏模板把记录末尾的 `2` 改为 `1`。其他引擎没有该命令时去掉位置记录，手工核对末尾留白。

```latex
% 导言区
\newcommand{\reserve}[1]{\par\noindent\rule{0pt}{#1\baselineskip}%
  \pdfsavepos\write16{RESERVE:\thepage,\the\pdflastxpos,\the\pdflastypos}\par}
% 在 \begin{document} 后
\typeout{LAYOUT:\the\dimexpr1in+\voffset+\topmargin+\headheight+\headsep\relax,\the\textheight,2}
% 分别放在对应位置
\reserve{3}% TEMP-REF-RESERVE
\reserve{5}% TEMP-BIO-RESERVE
```

## 图

```latex
\begin{figure}[!t]
\centering
\includegraphics[width=\columnwidth]{figures/fig-setup.pdf}
\caption{Experimental setup of the 300-GHz link.}
\label{fig:setup}
\end{figure}
```

- 单栏 `\columnwidth`，通栏用 `figure*` + `\textwidth`。
- 图源优先 PDF/EPS 矢量；位图最低 600 dpi（曲线图）/ 300 dpi（照片），与 paper-figure-review 的导出约定一致。
- md 的 `![caption](path)` 转为图注时保留已确认内容；已授权补写图注则结合 `ieee-manuscript-edit` 对照正文完成。纯转换中发现图注不完整时列出问题。

## 表

### 默认格式

下列设置用于新建或需要重新排版的论文表格。目标期刊的明确要求和用户当次要求优先；已有表格清楚、统一且经确认时保留，不自动重排。

| 项目 | 默认设置 |
|---|---|
| 线条 | 三线表：`\toprule/\midrule/\bottomrule`，不设竖线；分组需要时加少量辅助横线。 |
| 单元格 | 文字、符号、单位及混合内容列左对齐；纯数值列右对齐。同列一致；需要时用 `siunitx` 的 `S` 列按小数点对齐，保持原数值精度和缺失值含义。 |
| 表头 | 跟随对应列；长表头按完整词组分行，单位优先列在表头。 |
| 宽度与位置 | 按内容安排列宽和适度间距，整表在单栏或双栏区域内居中，不强行撑满；避免第一列独占剩余宽度。 |
| 表题 | 放在表上方，样式沿用目标模板。 |
| 字号与行距 | 沿用模板设置并在全文保持一致；先调整列宽、表头分行和单双栏布局，再考虑允许范围内的缩放。 |

### 空白与换行诊断

读取现用源码并查看 PDF，分别检查整表位置、单元格对齐、列宽、列间距与总宽度，调整实际造成问题的设置。

- `tabularx{\linewidth}{X r ...}` 可能把剩余宽度都分给第一列。内容较少时可用自然宽度的 `tabular`；整表可以窄于所在栏宽。
- 长表头撑宽数值列时，可按完整词组分行后收窄该列；多组平行配置可采用等宽列与相同分行逻辑。表头分行由 LaTeX 排版实现，Markdown 保持内容和既定对齐标记。
- 核对单元格内容、数值精度、表头换行及整页显示。再次同步时的格式保留按 [内容同步与排版保留](../SKILL.md#5-内容同步与排版保留)执行。

## 常见残留清单（转换后必查）

逐项 grep 检查，这些是 pandoc 和手工转换都容易漏的：

| 残留 | 修正 |
|---|---|
| `×` `·` | `\times` `\cdot`（数学环境内） |
| `–` `—` | `--`（数字范围）`---`（破折号） |
| `℃` `°` | `\SI{25}{\celsius}`、`\ang{45}` 或 `$^\circ$` |
| `μ` `π` 等裸希腊字母 | `$\mu$`、`$\pi$`，注意 µ(U+00B5) 和 μ(U+03BC) 两种编码都要查 |
| 中文标点 `，。（）：、"”` | 全文不应残留任何全角字符，`rg "[^\x00-\x7F]"` 扫一遍 |
| `%` `&` `_` `#` 未转义 | `\%` `\&` `\_` `\#`（正文中） |
| `"straight quotes"` | `` `` ... '' `` |
| 裸编号引用 `[12]` | `\cite{key}` |
| `Fig. 3` 手写编号 | `Fig.~\ref{fig:xxx}`；注意 `~` 防断行 |
| md 代码块 | 论文一般不保留；确需算法用 `algorithmic` 环境 |
