# Nature 系列期刊图件规范

适用于投 Nature、Nature Communications 及其他 Nature 子刊的正文图和 Extended Data 图。硬性要求以 Nature 官方图件指南为准（2026-12-11 核对）：

- [Preparing figures – our specifications](https://research-figure-guide.nature.com/figures/preparing-figures-our-specifications/)
- [Building and exporting figure panels](https://research-figure-guide.nature.com/figures/building-and-exporting-figure-panels/)
- [Image integrity](https://research-figure-guide.nature.com/figures/image-integrity/)

具体期刊的投稿说明优先于通用值。[Nature Communications 投稿指南](https://www.nature.com/ncomms/submit/how-to-submit)（2026-12-23 核对）给出的单栏和双栏宽度为 88 和 180 mm。子图编号用粗体小写，与图内其他文字同字号。最细线条建议至少 1 pt，包括轴线、刻度和引线。以下通用值与本刊不同时按本段执行。

## Nature 通用要求：正文图和 Extended Data 共用

| 项目 | 要求 |
| --- | --- |
| 栏宽 | 单栏 89 mm，双栏 183 mm |
| 图高 | Nature 图最高 170 mm，留出图注空间 |
| 字体 | 标准无衬线字体，首选 Arial 或 Helvetica；氨基酸序列用 Courier 单字母码；希腊字母等特殊字符可用 Symbol |
| 字号 | 最终尺寸下文字 5–7 pt；子图编号例外，为 8 pt 粗体、正体、小写 a, b, c |
| 坐标轴 | 必须画轴线和刻度；轴名带单位，单位放括号里，如 `Power (dB)` |
| 网格 | 不画背景网格 |
| 配色 | 用色盲友好配色；避免红绿搭配和彩虹色标；官方示例为 Wong 配色 |
| 图例 | 用色块或线条图例配黑色文字，不用彩色文字代替图例 |
| 文字对比度 | 文字与背景对比度大于 4.5；深色图像上用白字等高对比写法 |
| 装饰 | 不用多余图标、阴影、填充花纹；文字不压在杂乱图像上，不互相重叠 |
| 比例尺 | 尺度用比例尺表示；比例尺及其文字放在独立、可编辑的图层 |
| 文字可编辑 | 文字不转曲；Matplotlib 设 `pdf.fonttype = 42` |
| 照片分辨率 | 照片段落写至少 300 dpi，同页导出清单写图像至少 450 dpi，线上校样最高 450 dpi。正文图中的照片按 450 dpi 以上准备；Extended Data 另受最高 300 dpi 限制（见下表） |

Nature 通用指南没有规定线宽数值，并写明编辑部可能调整文字和线宽，所以文件必须保持可编辑。

## 官方要求：按图件类型分开的导出格式

| 图件类型 | 格式与限制 |
| --- | --- |
| 正文图 | 带可编辑图层的矢量文件，首选 `.ai`、`.eps`、`.pdf`；也接受分层 PSD、纯 SVG（Inkscape 存为 plain svg）、由 PowerPoint 另存的 PDF、`.ps` 等。不接受 JPEG、TIFF、PNG。单文件尽量不超过 50 MB，所有元素嵌入不外链。推荐 RGB |
| Extended Data 图 | 每张图单独存为 `.jpeg`（首选）、`.tiff` 或 `.eps`，其他格式不收；必须 RGB；分辨率最高 300 dpi；单文件不超过 10 MB；文件名按 `通讯作者姓_EDfig1.jpg` 的格式 |

## 图像完整性

- 任何投稿图件都不得使用生成式 AI，包括 Photoshop 的内容识别工具和 Generative Fill，也包括 AI 生成的示意图底图。示意图改用 PPT、SVG 等可编辑矢量原生绘制。
- 以下各条针对照片、显微图、实验截图、凝胶等图像数据：
  - 不同时间或不同样品的图像不得合成一张；确需并排拼接时，在图中画出清楚分界、加标注，并在图注说明。
  - 插图、局部放大等后加元素要明确标出。
  - 对比度等调整作用于整幅图像，并对对照组同样处理；不得用修复、仿制、擦除工具遮盖或增减数据。
  - 交付前检查各图之间有没有重复面板；故意重复的必须标明。
  - 含凝胶图时，向期刊提供成稿所用全部凝胶的原始未裁剪数据，其对比度、曝光和尺寸尽量与成稿一致；竖向拼接的泳道用分隔或线条标明，单个凝胶面板内不做横向拼接；对比度调整不得去掉条带、丢失背景或单独改变个别条带。

## 本技能的默认做法（不是官方要求）

以下是在官方要求之外的统一默认值，用户或已有图源另有约定时从其约定：

- 去掉上框线和右框线，刻度朝外；通用轴线约 0.6 pt，Nature Communications 按上文调整。
- 子带、通道等无序类别沿用本篇论文已冻结的配色。新论文用 Wong 配色或 Paul Tol bright，并配合线型、marker 区分，转灰度仍能读；不用填充纹理。
- 对照组、参考线用灰度；阈值线黑色细虚线、贴线标注。
- 图例无边框，放在不挡数据的空白处；能直接在曲线旁标注的就不用图例。
- 正文多子图常见 4–8 个子图，按论证顺序排列；每个子图都要有独立证据，没有独立证据的合并或移到补充材料。

## Matplotlib 实现

Nature 模式不调用 `ieee_plot_style.py` 的单栏辅助函数（它会强制 Times New Roman、四边框、朝内刻度和网格）。运行时仍走 `scripts/invoke_paper_figure_python.ps1` 固定的科研绘图运行时；该适配器默认写入 `formal_style_source=ieee_plot_style.py`，Nature 图的 manifest 改为记录 `references/nature-figure-spec.md`。基础设置：

```python
import matplotlib as mpl
import matplotlib.pyplot as plt

MM = 1 / 25.4
ncomms = False  # 投 Nature Communications 时设为 True
width = 180 if ncomms else 183  # 单栏分别用 88 和 89 mm
panel_pt = 7 if ncomms else 8
small_pt = 7 if ncomms else 6.5
mpl.rcParams.update({
    "font.family": "Arial",
    "font.size": 7, "axes.labelsize": 7,
    "xtick.labelsize": small_pt, "ytick.labelsize": small_pt, "legend.fontsize": small_pt,
    "axes.linewidth": 1 if ncomms else 0.6,
    "xtick.direction": "out", "ytick.direction": "out",
    "xtick.major.size": 2.5, "ytick.major.size": 2.5,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": False,
    "legend.frameon": False,
    "mathtext.fontset": "custom", "mathtext.rm": "Arial", "mathtext.it": "Arial:italic",
    "pdf.fonttype": 42, "svg.fonttype": "none",
})
if ncomms:
    for axis in ("xtick", "ytick"):
        for tick in ("major", "minor"):
            mpl.rcParams[f"{axis}.{tick}.width"] = 1
    mpl.rcParams["patch.linewidth"] = 1
fig = plt.figure(figsize=(width * MM, 120 * MM))
```

- 子图编号用 `fig.text(..., fontsize=panel_pt, fontweight="bold")` 放在每个坐标框左上角外侧，同一列左对齐、同一行等高。
- 正文图导出 PDF 和 SVG，PNG 只作预览；Extended Data 图另导出 RGB 的 JPEG（300 dpi）。保存时 `bbox_inches=None`、`pad_inches=0`，保证实际尺寸等于设定尺寸。

## 交付前检查

导出后逐项核对实际文件，不只看绘图代码：

1. 按目标刊物核对页面。Nature Communications 单栏 88 mm、双栏 180 mm，核查最细线条。Nature 通用宽 89 或 183 mm，高不超过 170 mm。
2. 格式符合图件类型：正文图为可编辑矢量文件，文字可选中、未转曲；Extended Data 图为 JPEG/TIFF/EPS、RGB、不超过 300 dpi 和 10 MB，文件名合规。
3. 按文字用途核对字体：普通文字为 Arial 或 Helvetica 系列，序列和特殊符号可用 Courier、Symbol；没有 DejaVu 等回退字体。
4. 按文字用途核对字号：除子图编号外，每处文字都在 5–7 pt 内，不只看最小字号；子图编号粗体小写，Nature Communications 与图内文字同字号，Nature 通用 8 pt。
5. 每个坐标轴有轴线、刻度和带括号单位的轴名；没有背景网格。
6. 文字、图例、标注互不重叠，不压在数据或杂乱图像上；文字对比度足够。
7. 转灰度后各类别仍能区分；没有红绿对比、彩虹色标、彩色文字图例或填充花纹。
8. 每个子图在正文或图注里有对应的结论；样本数、误差棒含义和数据来源可追溯（见技能正文“数据溯源与图-表-文一致性”）。
9. 含照片、截图或凝胶时，按上面“图像完整性”逐条核对，并检查比例尺在独立可编辑图层、照片分辨率按图件类型达标（正文图 450 dpi 以上，Extended Data 不超过 300 dpi）。

检查结构参考了 `jing1312/nature-figure-skill`（MIT）的出图检查清单，但只保留与官方一致的条目；它把 600 dpi TIFF 作为常规输出，这与正文图不接受 TIFF 的官方要求不符，未采用。
