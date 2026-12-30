# 页面制作、渲染与验证

本文件负责默认版式、文件存放、Deck JSON 接口及交付验收；所有脚本命令从技能根目录用 `python -B` 运行，避免在运行副本生成 `__pycache__`。

## 默认版式与排版密度规范

有用户已验收的本地模板（`template_spec`）时优先沿用；无指定时采用 `references/template-profile.json` 默认内置样式（16:9 白底、微软雅黑、深蓝分隔带、粉色总结条）：

- **首页总览**用 `今日工作总览`（36 pt 加粗），不加总结条、日期或页码。按入选工作选择版式。
  - 两类及以上或共 4 项及以上，默认用 `overview_groups`。两栏间加浅灰细线，每组顶部用同栏宽带浅底色和细边框的圆角矩形框放组标题（18 pt 加粗，下距 6 pt），下方放该组条目的可编辑文本框，同栏相邻组间隔 12 pt。编号和条目标题独占一行，16 pt 加粗，段后 2 pt。说明另起一段，左缩进 0.28 英寸，组内条目间距 10 pt，组末 0 pt。条目行距 1.05 倍。
  - 保持组序，只在组间选择两栏估算高度最接近的位置分栏。先用 16 pt 说明，任一栏超过 6.22 英寸时两栏说明统一改为 14 pt，重新分栏。仍超高就按提示拆组或另列续页，脚本不自动分页。
  - 单类 1–3 项或用户指定单栏，用 `overview_items`。每项一个 22 pt 段落，编号、短句和冒号加粗，说明常规，行距 1.15 倍，段后 18 pt，末项 0 pt。放不下加续页，字号与段距不变。
- **展开页（内置版式限 4 种，不画灰底卡片）**：
  - **标题**：同行写 `真实项目名   本页主题`（3 个 ASCII 空格；项目名加粗，主题不加粗且按字号档降两级，单行总宽不超框且项目名 `≥ 24 pt`）。
  - **总结条中的总结句**：单行核心结论，按真实框宽自动拟合且最终字号 **`≥ 17.5 pt`**，超单行容量直接报错要求精简。
  - **4 种版式与字号下限**：
    1. `figure`（单图主导页）：`1` 张图 + `0–3` 条补充短句（`≥ 18 pt`）。`0` 条短句时图件占满内容区；带短句时按图片宽高比 `>= 1.75` 自动采用**上图下句**或**左图右句**。
    2. `dual-figure`（双图对比页）：`2` 张并排图 + 可选 `≤ 5 列` 简表（`≤ 4` 行数据，此时 `0` 条短句）**或** `0–2` 条短句（`≥ 18 pt`）；不同时放双图、表格和短句三项。
    3. `table`（表格主导页）：`1` 张自适应列宽表（`≤ 5 列`、`≤ 5` 行数据，`≥ 14 pt`）。默认无导语，确需补关键条件时写 1 句（≥ 18 pt），脚本兼容最多 2 句。
    4. `two-column`（纯文字双方案对比页）：无图无表，左右双栏（栏标题 `18 pt` 深蓝加粗写方案原名，每栏 `1–4` 条无标签短句，最终字号 `≥ 16 pt`）。
  - **展开页补充句**在日报或显式 `strict_density: true` 的内置版式中按 `display_width` 计宽，汉字通常计 2，半角字母计 1。单条不超过 110（含双栏对比的每条要点），整页合计单图不超过 200、双图不超过 150、单表不超过 100。脚本先检查物理尺寸，正文放不下报 `body_overflow`，放得下但超过上述限制报 `body_length`。删重复分句或移入 `speaker_notes`，禁止缩写标准专业术语。是否重复总结句、图表或表头须在展示前自行检查。
  - **图题与自适应表格**：内置版式默认顶部深蓝加粗图题（`caption_position="top"`，`≥ 14 pt`，逐行累计显式换行与折行最多 `2` 行，从图框的可用高度中扣除图题高度）；表格按加粗表头 `1.12x` 等效宽度与数据列等效宽度（超 `28` 字符长说明按 `0.55` 的系数折算宽度）求初始列宽，并在两行预算内从单行列和两行列动态借宽以消除孤立单字或标点换行，以整数 EMU 写入列宽并保证各列宽度之和等于表格总宽度，支持细边框与 `highlight_rows`（0 基数据行索引）；若调整列宽与字号（`≥ 14 pt`）后仍存在孤立单字或标点换行，`--validate-only --daily-report` 直接以 `table_orphan_wrap` 报错拦截。
  - **禁止冒号前缀标签检查**：展开页补充短句与双栏要点禁止挂 `• 四字标签：说明`、`1. 标签：说明`、`ADC2板卡：说明`、`**模块**：说明` 等前缀标签（代码自动放行 `IF: -5 dBm`、`采用 A:B 功率比`、`14:30`、`上午11：30`、`IEEE 802.11:2020` 等合法专业表达）。
- **下一步页（可选）**：末页单标题 `下一步工作`，放一个编号原生文本框。

## 文件存放

1. **正式目录优先级**：用户本轮指定 → 当前项目约定目录 → 本机主目录 `.agent-rules/local.md` 默认汇报目录 → 当前项目目录（若当前工作区明显不属于汇报目标，如在 `.agents` 中启动且无默认目录，写入前先问保存位置）。
2. **临时文件**：`brief.json`、`deck.json`、临时裁图和 PowerPoint 导出 PNG 一律放系统临时目录（`<task-temp>`），不在项目建 `过程文件/`，交付核验后当场删除。
3. **同日日报单文件原位维护**：固定维护 `YYYYMMDD.pptx`（按汇报目录说明或用户要求同步导出 PDF 时，一并维护同名 `YYYYMMDD.pdf`），不因同日多轮修改堆 `_v2`、`_v3`（用户明确要留对比版或周组会留档除外）。写回前确认正式文件未被占用；若已有旧版，先送入系统回收站再写入新稿，并复核非空与 SHA-256 一致。文件被占用时停止覆盖，提示用户关闭后再写回。
4. 日报默认交付可编辑 `.pptx`；若汇报目录说明或用户要求日报同步导出 PDF，则在定稿 PowerPoint 检查中经 `office_native_gate.py --pdf-output` 原生导出同名 `.pdf` 并一并交付，确保 PDF 与 PowerPoint 目视核对版面一致。组会与长篇汇报维持默认交付 `.pptx`（需要[纯内容稿](group-meeting.md#1-范围与推进顺序)时一并提供），仅在用户明确要求时才额外导出 PDF / HTML。

## Deck JSON 与标准模板生成

**日常日报统一使用 `scripts/render_deck.py --daily-report` 生成可编辑 PPTX，不另写临时 `python-pptx` 脚本绕过上述版式规范。**

`render_deck.py` 接受的日报 Deck JSON 结构示例：

```json
{
  "title": "今日工作汇报",
  "date": "20260518",
  "footer": "2026-05-18",
  "slides": [
    {
      "type": "overview",
      "title": "今日工作总览",
      "overview_start_index": 1,
      "overview_groups": [
        {"title": "一、方案设计", "items": [
          {"lead": "宽带无线传输变频方案", "text": "比较了两种变频方案，零中频方案可省去中频滤波级，适合紧凑布局。"}
        ]},
        {"title": "二、实验验证", "items": [
          {"lead": "宽带无线传输功放测试", "text": "开启数字预失真后，上、下邻道抑制均优于 46 dBc。"},
          {"lead": "宽带无线传输双通道解调", "text": "等输入功率下，两通道实测 EVM 均优于设计门限。"}
        ]}
      ]
    },
    {
      "project": "宽带无线传输",
      "title": "数字预失真邻道泄漏比实测",
      "summary": "开启五阶记忆多项式预失真后，上、下邻道抑制均优于 46 dBc。",
      "type": "result",
      "archetype": "figure",
      "speaker_notes": "可选：首组预热样本剔除明细、通道线缆插损补偿说明或原始批次溯源（写入备注与 manifest，不写进页面正文）。",
      "blocks": [
        {"type": "image", "path": "<IMAGE_PATH>", "caption": "功放输出归一化功率谱密度对比", "role": "result", "period": "current", "source": "<REF>"}
      ]
    },
    {
      "project": "宽带无线传输",
      "title": "两套射频变频架构选型对比",
      "summary": "零中频直接正交方案省去中频滤波级，适合紧凑板级集成。",
      "type": "comparison",
      "archetype": "two-column",
      "columns": [
        {"heading": "零中频直接正交架构", "points": ["省去中频声表滤波与第二本振链路", "需在数字域补偿发射与接收两端 I/Q 镜像"]},
        {"heading": "二次变频超外差架构", "points": ["本振杂散与镜像更易靠腔体滤波器抑制", "板级器件数量与整机功耗明显增加"]}
      ]
    },
    {
      "project": "宽带无线传输",
      "title": "双通道解调指标汇总",
      "summary": "两通道连续十万帧零误包，EVM 均优于 3.5% 设计门限。",
      "type": "result",
      "archetype": "table",
      "blocks": [
        {"type": "text", "text": "测试在等输入功率与相同均衡抽头数下完成。"},
        {"type": "table", "headers": ["接收通道", "信号带宽", "实测 EVM (%)", "累计误包数"], "rows": [["通道 1", "100 MHz", "3.1", "0"], ["通道 2", "100 MHz", "3.3", "0"]], "highlight_rows": [0], "source": "<CSV>"}
      ]
    }
  ]
}
```

- **总览字段**
  - `type: "overview"` 下，单栏传 `"overview_items": [{"lead": "项目与事项", "text": "进展说明。"}]`。双栏传上例的 `overview_groups`，与 `overview_items`、`blocks`、`body`、`columns`、`archetype` 互斥。不要传 `project`、`summary`、`subtitle` 或与页标题不同的 `section`、`kicker`，避免总结条遮挡正文。分组不指定 `column`。
  - 首页至少两组，每组至少一项。组名和带编号的条目标题各占一行，说明为一段，三者均非空、无手动换行。结构或标题不合要求报 `overview_groups`。日报或严格模式下，单项说明宽度超过 120 报 `overview_item_length`。这些限制不套用于单栏。
  - 两种总览的 `overview_start_index` 都是正整数，默认 1，不能传布尔值。先左栏后右栏，自上而下跨组连续编号。超高报 `overview_overflow` 时按提示的栏和组调整，过大的组可按子主题拆成两组。另起 `今日工作总览（续）` 时显式传下一项编号，大于 1 时允许单组排在左栏。
  - 总览不计作实验图表。首轮只验总览时，临时 JSON 根节点加 `allow_text_only: true`，按下方命令预检，正式稿删除该字段。正文和表格中数字与常用单位之间保留空格，如 `100 MHz带宽`。生成时转为不换行空格，单字母 `s` 除外。

- **字段与模式要点**：
  - CLI `--daily-report` 下（含 `--validate-only` 与正式生成），所有内置版式展开页（非 `overview` / 非 `next_steps`）必须显式声明 `archetype`；无需补字时省略 `text` 块即可。
  - `two-column` 页计入整稿有效结构化内容，即使整份文稿无图无表也无需设置测试专用的 `allow_text_only`。
  - `template_spec` 本地模板模式支持 `--validate-only`：自动沿 OOXML 继承链（形状 → 占位符 → 版式 → 母版 `txStyles` → 默认样式）解析真实槽位字号与 `bounds_emu` 并执行严格密度检查；`overview_groups` 仅限内置版式，混用报 `template_unsupported_field`。`archetype`、`columns` 与 `table` 也仅限内置版式，混入 `template_spec` 会明确报错。
  - 容量估算采用 `0.9` 保守安全系数拦截溢出边界，但仍属离线几何估算，最终版面以 PowerPoint 打开并导出的 PNG 检查为准。
  - 周组会与长篇汇报不传 `--daily-report` 时，继续支持 `layout`（`wide-strip` / `stacked-left` / 默认网格，最多 6 图）与 `body_fraction`。

### 预检、日报生成与 PowerPoint 打开检查命令

1. **生成前格式预检**（无需 `--output-dir` 与 `--base-name`，返回 `{"ok": bool, "slide_count": int, "daily_report": bool, "errors": [...]}`；退出码非 `0` 时必须先修 `deck.json` 重跑）：

```powershell
python -B scripts/render_deck.py --deck "<task-temp>/deck.json" --validate-only --daily-report
```

2. **日报生成**（只产 `.pptx` 和 `.manifest.json`，跳过 LibreOffice 和 PDF）：

```powershell
python -B scripts/render_deck.py --deck "<task-temp>/deck.json" --output-dir "<task-temp>" --base-name <YYYYMMDD> --daily-report
```

> 注意：`render_deck.py` 不会覆盖同一输出目录中已有的同名文件。修复版面后在同一 `<task-temp>` 重跑时，脚本会自动递增另存为 `<YYYYMMDD>_v2.pptx`（及后续版本）。随后的 PowerPoint 检查和最终原位交付，必须读取该次运行 JSON 输出中的实际 `files.pptx` 路径并核对 `pptx_sha256`（或在重跑前先删除临时目录中的旧候选 `.pptx` / `.manifest.json`），防止误把首轮旧稿当成新稿检查或交付。

3. **PowerPoint 打开、导出全页 PNG 及按需导出原生 PDF**（单次调用，`<candidate.pptx>` 取上一步最新返回的 `files.pptx`；若汇报目录说明或用户要求日报同步导出 PDF，追加 `--pdf-output "<task-temp>\<YYYYMMDD>.pdf"`，修订版面后须在最终定稿复查时导出最新 PDF）：

```powershell
python -B <pptx-skill-root>\scripts\office_native_gate.py check "<candidate.pptx>" `
  --format pptx --json --allow-office-com --require-render `
  --render-output-dir "<task-temp>\native-pages" `
  --pdf-output "<task-temp>\<YYYYMMDD>.pdf"
```

（不需要同步导出 PDF 时去掉 `--pdf-output` 一行；若本机默认 `PowerPoint.Application` 被第三方办公软件接管，按 `pptx` 技能说明追加 `--powerpoint-exe` 指向已核验的 Microsoft `POWERPNT.EXE`。）

### 可选兼容渲染与恢复速查

- 组会仅产 PPTX 接 PowerPoint 检查：加 `--no-pdf-render`。
- 需交付与 PowerPoint 版面一致的 PDF：优先使用上一步 `office_native_gate.py --pdf-output`；仅在需要 LibreOffice 兼容对比或备份时加 `--pdf-render`（经 `libreoffice-runner` 产出 PDF 与 1600 px 宽 PNG，不代表 PowerPoint 真实换行版式）。
- 显式 HTML 预览：加 `--html-preview`。
- 兼容渲染阶段失败后按原 PPTX 续跑：`python -B scripts/render_deck.py --resume-manifest "<失败manifest绝对路径>"`（非默认环境附 `--config`）。

## 验证

- **日报检查**：
  1. 确认 PPTX 非空、压缩包结构正常、页数及独立图片/原生表格数与预期一致。
  2. 运行一次上述 PowerPoint 导出检查脚本，逐页查看导出的 PNG，只检查**内容遗漏、错图、字迹不清、裁切和严重遮挡**；修复后只复查受影响页。
  3. 若 PowerPoint 正被用户打开占用（返回 `powerpoint_already_running`）或当前环境无法调用 PowerPoint，**严禁关闭或接管用户 PowerPoint**；完成文件结构检查后可交付 `.pptx`，并明确注明“未用 PowerPoint 实际打开检查版面”（按约定需同步导出 PDF 时一并注明“未导出原生 PDF”，不用 LibreOffice 冒充）。
- **组会完整验收**：除 PowerPoint 全页导出与逐页查看外，结合 [组会流程](group-meeting.md) 完成版式、字号、页码引用和内容通读验收；若原文件被用户手改，修改时保留既有改动，更新后只复查受影响页。
