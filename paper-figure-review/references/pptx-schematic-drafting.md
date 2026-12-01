# 论文示意图 PPTX 原生起草与纯格式修补

本参考用于“**AI 快速起草 0→80% 原生 `.pptx` → 人工在 PowerPoint 中微调像素（80%→100%）→ 可选 AI 纯格式统一**”的科研论文示意图工作流。面向系统框图、实验装置示意图和照片标注组合图；数据曲线仍走 Origin（`editaplot`）或 Matplotlib（`ieee_plot_style.py`），普通演示汇报稿仍走 `pptx`。

## 1. 运行时与防缓存约定

`scripts/pptx_paper_schematic.py` 依赖 `lxml` 与 `python-pptx`，**不要使用** `scripts/invoke_paper_figure_python.ps1`（该固定运行时只含 Matplotlib/SciencePlots，不含 `lxml` 与 `python-pptx`）。

动手前先复用 `pptx` 的预检脚本选定解释器，并将预检 JSON 写入当前任务的系统临时目录（`<task-temp>`）：

```powershell
python -B <pptx-skill-dir>/scripts/python_runtime_preflight.py --json-out <task-temp>/pptx-runtime.json
```

后续使用预检返回的 `selected_executable` 调用本脚本，并在调用已安装运行副本中的 Python 脚本时始终带 **`-B`**（或设 `PYTHONDONTWRITEBYTECODE=1`），避免在安装目录生成 `__pycache__` 影响发布核验：

```powershell
& <selected-python> -B <paper-figure-review-dir>/scripts/pptx_paper_schematic.py <build|inspect|format> ...
```

## 2. 协作分工与保护边界

1. **0→80% 起草（`build`）**：
   - 仅依据用户资料或已核实证据建立节点与连接，不补写未确认的模块、端口、频率或指标。
   - 首次为一类新图确立版式/风格前，仍遵循 `SKILL.md`「RF/THz 系统示意图」的参考图要求；若用户已明确风格、沿用同篇论文既有图或已给自绘草图，可直接起草，不必重复检索参考图。
   - 默认以 **1:1 最终印刷物理宽度** 建画布（IEEE 单栏 `3.5 in` / `88.9 mm`，双栏 `7.16 in` / `182 mm`，或自定义宽/高），让画布字号直接等于印刷字号（默认 `8–10 pt`、`Times New Roman`）。只有用户明确需要放大画布编辑时，才设较大宽/高并显式传入 `canvas.publication_width_mm` 换算字号。
2. **80%→100% 微调（人工 PowerPoint）**：
   - 将原生 `.pptx` 草稿交付用户，由用户在 PowerPoint 中完成精细拖动、避让和视觉微调；不强行用多轮 AI 像素指令替代手工微调。
3. **可选纯格式统一（`format`）**：
   - 始终读取用户最新保存的 `.pptx`，**写入新版本文件，绝不覆盖原稿**，也不为改格式重画整页。
   - 必须显式指定对象筛选条件（`selector`）与待改格式字段（`text` / `stroke` / `fill` / `arrow` 各自独立）；未列出的字段与对象保持不变。
   - 逐 run 保留粗斜体、下划线、上下标（`baseline`）及预缩小上下标的相对比例（若正文采用版式/主题继承字号而无法推算比例，则默认保留上下标原 `sz` 并给出警告，除非显式传 `preserve_script_ratio: false`）；同时同步段尾 `a:endParaRPr`（含空段落），确保后续在 PowerPoint 续打文字继承新格式。
   - 默认不给无边框对象（含文本框）补描边，不给无填充对象补底色（渐变填充/描边按全部色标判断可见性，仅所有色标均透明时视为不可见）；不修改母版/主题/全局 `lstStyle`。
   - 脚本在落盘前逐对象校验全部形状、连接符、图片和组合组的 `(x, y, cx, cy, rot, flipH, flipV)` 完全不变，并核验未修改的包内文件内容字节不变（ZIP 容器重新封装，被修改的 slide XML part 会由 `lxml` 重新序列化，回执中明确列出）。

## 3. 子命令与 JSON 规格

### 3.1 `build`：生成原生可编辑草稿

```powershell
& <selected-python> -B <skill-dir>/scripts/pptx_paper_schematic.py build `
  --spec <task-temp>/figure_spec.json `
  --output <formal-or-temp-dir>/fig_system_v01.pptx
```

JSON 规格要点：

- `canvas`：
  - `preset`：`"ieee-single"`（默认宽 `3.5 in`）、`"ieee-double"`（宽 `7.16 in`）或 `"custom"`；
  - `width_in` / `width_mm`、`height_in` / `height_mm`（显式覆盖预设，同一维度只写一种单位）；
  - `units`：节点坐标单位，支持 `"in"`（默认）、`"mm"`、`"pt"`、`"emu"`；
  - `publication_width_mm`：可选；省略时等于画布实际宽度（1:1 印刷尺度）；
  - `default_font`（默认 `"Times New Roman"`）、`default_east_asian_font`（含中文时默认回退 `"SimSun"`）、`default_font_pt`（默认 `8.5`）、`default_stroke_pt`（默认 `0.75`）、`default_color`（默认 `"#111111"`）、`background`（默认 `"#FFFFFF"`）。
- `nodes`（按绘出先后即底到顶 z-order 排列，每项须有唯一 `id`）：
  - 支持的 `kind`：
    - 形状：`"box"`/`"rect"`、`"round_rect"`（可选 `corner_radius`）、`"dashed_box"`/`"zone"`（默认无填充+虚线框，适合功能分区）、`"ellipse"`/`"circle"`（适合混频器 `×`、加法节点等单形状符号）、`"diamond"`（耦合/分支节点）、`"triangle"`；
    - 文本：`"textbox"`/`"label"`（默认无边框无填充，适合频率/功率/子图编号标注）；
    - 独立图片：`"image"`（指定 `path`、`x`、`y`，可选 `w`/`h`，以独立 `p:pic` 嵌入，绝不拍扁全图）。
  - 文本支持 `text`（`\n` 分段）、`runs`（单段富文本，支持 `bold`、`italic`、`underline`、`subscript`、`superscript`、`font_pt`、`color`、`font_family`）或 `paragraphs`（多段富文本）。上下标默认采用 PowerPoint 标准 `baseline`（`-25000` / `30000`）而保持正文 `sz`，避免预缩小导致二次变小。
- `connectors`（原生粘连连接符 `p:cxnSp` + `a:stCxn` / `a:endCxn`）：
  - **已实测验证的粘连范围**：仅支持连接**未旋转、未翻转的顶层单形状 `p:sp`**，预设限定为 `rect`、`roundRect`、`ellipse`、`diamond`（四边 `from_side` / `to_side` 取 `top` / `left` / `bottom` / `right`；脚本已按 ECMA-376 / Microsoft PowerPoint 实测修正 `ellipse` 的 8 锚点编号：`top=0, left=2, bottom=4, right=6`）。
  - **不支持直接粘连到 `p:grpSp` 组合组、旋转形状、文本框或图片**；脚本会在构建阶段显式拒绝，不静默输出易脱落锚点。
  - `style`：`"straight"`（`straightConnector1`，默认）、`"elbow"`（`bentConnector3`，水平-竖直-水平三段折线，适合 `right↔left` 连接）、`"bent2"` 等；支持 `color`、`stroke_pt`、`dash`、`head_arrow`、`tail_arrow`（`type` 取 `none|triangle|stealth|arrow|oval|diamond`，可选 `w`/`len` 取 `sm|med|lg`）。

示例（IEEE 单栏草稿）：

```json
{
  "canvas": {
    "preset": "ieee-single",
    "height_in": 2.0,
    "units": "in",
    "default_font": "Times New Roman",
    "default_font_pt": 8.5,
    "default_stroke_pt": 0.75
  },
  "nodes": [
    {
      "id": "dac",
      "kind": "round_rect",
      "corner_radius": 0.12,
      "x": 0.20, "y": 0.55, "w": 0.75, "h": 0.42,
      "fill": "#E4EEF7", "stroke": "#436D91",
      "runs": [{"text": "DAC", "bold": true}, {"text": " (IF)"}]
    },
    {
      "id": "mixer",
      "kind": "ellipse",
      "x": 1.25, "y": 0.56, "w": 0.40, "h": 0.40,
      "fill": "#FFFFFF", "stroke": "#111111",
      "text": "×", "bold": true, "font_pt": 10.5
    },
    {
      "id": "lo",
      "kind": "box",
      "x": 1.12, "y": 1.30, "w": 0.66, "h": 0.38,
      "fill": "#FAECD7", "stroke": "#A36E26",
      "runs": [{"text": "f", "italic": true}, {"text": "LO", "subscript": true}, {"text": " Source"}]
    }
  ],
  "connectors": [
    {"id": "c_dac_mix", "from": "dac", "from_side": "right", "to": "mixer", "to_side": "left"},
    {"id": "c_lo_mix", "from": "lo", "from_side": "top", "to": "mixer", "to_side": "bottom"}
  ]
}
```

### 3.2 `inspect`：只读体检与印刷字号核查

```powershell
& <selected-python> -B <skill-dir>/scripts/pptx_paper_schematic.py inspect <input.pptx> `
  [--pub-width-mm 88.9] [--min-body-pt 7.5] [--min-script-pt 5.0]
```

检查每页对象清单与坐标、重复形状 ID、悬空连接符、连接到组合组的告警、越界元素，以及按目标印刷宽度折算的字号（覆盖显式 run `a:rPr`、段落 `a:defRPr` 与形状 `a:lstStyle`，含 `a:fld` 字段；对仍依赖版式/母版/主题继承字号的非空文本显式计数并发出告警，提醒在 PowerPoint 渲染中核对可读性）。

### 3.3 `format`：人工微调后的保守纯格式统一

```powershell
& <selected-python> -B <skill-dir>/scripts/pptx_paper_schematic.py format <edited.pptx> <formatted_v02.pptx> `
  --plan <task-temp>/format_plan.json
```

Plan JSON 示例：

```json
{
  "expected_source_sha256": "<可选：防读到旧版本>",
  "rules": [
    {
      "slides": [1],
      "selector": {"kinds": ["shape", "textbox"]},
      "text": {"font_family": "Times New Roman", "font_pt": 8.5, "color": "#111111"}
    },
    {
      "slides": [1],
      "selector": {"kinds": ["shape", "connector"]},
      "stroke": {"width_pt": 0.75}
    },
    {
      "slides": [1],
      "selector": {"kinds": ["connector"]},
      "arrow": {"tail": {"type": "stealth", "w": "sm", "len": "sm"}}
    }
  ]
}
```

- `selector` 必须显式给出至少一项筛选条件：`ids`、`names`、`name_prefix`、`name_regex`、`kinds`（`shape` / `textbox` / `connector`）或 `all_on_slide: true`；默认 `include_grouped: false`（不碰组合组内部对象，需要时显式设为 `true`）。
- `text` 支持 `font_family`、`east_asian_font`、`font_pt`（或互斥的 `font_scale`）、`color`、`preserve_script_ratio`（默认 `true`）。
- `stroke` 支持 `width_pt`、`color`、`dash`、`none: true`；对原本无可见边框的形状（如文本框），默认跳过，除非显式传 `add_if_missing: true`。
- `fill` 仅作用于形状（不作用于连接符），支持 `color`、`alpha_pct`、`none: true`；对原本无可见填充的形状（如虚线分区框、文本框），默认跳过，除非显式传 `add_if_missing: true`。
- `arrow` 仅作用于连接符（`p:cxnSp`），支持 `head`、`tail`。

## 4. 交付校验（复用 `pptx` 现有闸门）

本脚本不重复实现 OOXML XSD 校验或 PowerPoint 进程守护。无论是 `build` 还是 `format` 产出，交付前均复用 `pptx` 技能：

1. **静态结构/XSD 校验**：
   ```powershell
   & <selected-python> -B <pptx-skill-dir>/scripts/office/validate.py <output.pptx>
   ```
2. **PowerPoint 原生打开与 PNG 导出检查**（尤其在 `format` 改动字体或字号后，必须目检是否出现文字换行、溢出或遮挡）：
   ```powershell
   & <selected-python> -B <pptx-skill-dir>/scripts/office_native_gate.py check <output.pptx> `
     --format pptx --json --allow-office-com --require-render --render-output-dir <task-temp>/png
   ```
3. 查看实际导出的 PNG，核对技术链路、字号可读性与边界留白；确认无误后将正式 `.pptx`（及按需导出的 PDF/PNG）交付至约定正式目录，并当场删除 `<task-temp>`。
