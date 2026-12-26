# 页面制作、渲染与验证

本文件负责默认版式、文件存放、Deck JSON 接口及交付验收；所有脚本命令从技能根目录用 `python -B` 运行，避免在运行副本生成 `__pycache__`。

## 默认版式与排版密度规范

有用户已验收的本地模板（`template_spec`）时优先沿用；无指定时采用 `references/template-profile.json` 默认内置样式（16:9 白底、微软雅黑、深蓝分隔带、粉色总结条）：

- **首页总览**：标题 `今日工作总览`（36 pt 加粗）；正文编号 22 pt，每项“编号 + 短句 + 冒号”加粗、说明常规，同一段落，行距 1.15、段后间距 18 pt（末项 0），不插空行。放不下加 `今日工作总览（续）`（可传 `"overview_start_index": 4` 接续编号，默认 `1`），不缩字号、不压段距。不加总结条，不重复文件名日期。
- **展开页（内置版式限 4 种，不画灰底卡片）**：
  - **标题**：同行写 `真实项目名   本页主题`（3 个 ASCII 空格；项目名加粗，主题不加粗且按字号档降两级，单行总宽不超框且项目名 `≥ 24 pt`）。
  - **总结条中的总结句**：单行核心结论，按真实框宽自动拟合且最终字号 **`≥ 17.5 pt`**，超单行容量直接报错要求精简。
  - **4 种版式与字号下限**：
    1. `figure`（单图主导页）：`1` 张图 + `0–3` 条补充短句（`≥ 18 pt`）。`0` 条短句时图件占满内容区；带短句时按图片宽高比 `>= 1.75` 自动采用**上图下句**或**左图右句**。
    2. `dual-figure`（双图对比页）：`2` 张并排图 + 可选 `≤ 5 列` 简表（`≤ 4` 行数据，此时 `0` 条短句）**或** `0–2` 条短句（`≥ 18 pt`）；不同时放双图、表格和短句三项。
    3. `table`（表格主导页）：`1` 张自适应列宽表（`≤ 5 列`、`≤ 5` 行数据，`≥ 14 pt`）+ `0–2` 条前置条件短句（`≥ 18 pt`）。
    4. `two-column`（纯文字双方案对比页）：无图无表，左右双栏（栏标题 `18 pt` 深蓝加粗写方案原名，每栏 `1–4` 条无标签短句，最终字号 `≥ 16 pt`）。
  - **图题与自适应表格**：内置版式默认顶部深蓝加粗图题（`caption_position="top"`，`≥ 14 pt`，逐行累计显式换行与折行最多 `2` 行，从图框的可用高度中扣除图题高度）；表格按加粗表头 `1.12x` 等效宽度与数据列等效宽度（超 `28` 字符长说明按 `0.55` 的系数折算宽度）求初始列宽，并在两行预算内从单行列和两行列动态借宽以消除孤立单字或标点换行，以整数 EMU 写入列宽并保证各列宽度之和等于表格总宽度，支持细边框与 `highlight_rows`（0 基数据行索引）；若调整列宽与字号（`≥ 14 pt`）后仍存在孤立单字或标点换行，`--validate-only --daily-report` 直接以 `table_orphan_wrap` 报错拦截。
  - **禁止冒号前缀标签检查**：展开页补充短句与双栏要点禁止挂 `• 四字标签：说明`、`1. 标签：说明`、`ADC2板卡：说明`、`**模块**：说明` 等前缀标签（代码自动放行 `IF: -5 dBm`、`采用 A:B 功率比`、`14:30`、`上午11：30`、`IEEE 802.11:2020` 等合法专业表达）。
- **下一步页（可选）**：末页单标题 `下一步工作`，放一个编号原生文本框。

## 文件存放

1. **正式目录优先级**：用户本轮指定 → 当前项目约定目录 → 本机主目录 `.agent-rules/local.md` 默认汇报目录 → 当前项目目录（若当前工作区明显不属于汇报目标，如在 `.agents` 中启动且无默认目录，写入前先问保存位置）。
2. **临时文件**：`brief.json`、`deck.json`、临时裁图和 PowerPoint 导出 PNG 一律放系统临时目录（`<task-temp>`），不在项目建 `过程文件/`，交付核验后当场删除。
3. **同日日报单文件原位维护**：固定维护 `YYYYMMDD.pptx`，不因同日多轮修改堆 `_v2`、`_v3`（用户明确要留对比版或周组会留档除外）。写回前确认正式 `YYYYMMDD.pptx` 未被 PowerPoint 打开占用；若已有旧版，先送入系统回收站再写入新稿，并复核非空与 SHA-256 一致。文件被占用时停止覆盖，提示用户关闭后再写回。
4. 日报默认只交付 `.pptx`。组会与长篇汇报需要[纯内容稿](group-meeting.md#1-范围与推进顺序)时一并提供。仅在用户明确要求时才生成或交付 PDF / HTML。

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
      "font_sizes": {"body": 22},
      "overview_start_index": 1,
      "overview_items": [
        {"lead": "项目与事项", "text": "具体起因与今天的核心动作及结果数据。"}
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

- **字段与模式要点**：
  - CLI `--daily-report` 下（含 `--validate-only` 与正式生成），所有内置版式展开页（非 `overview` / 非 `next_steps`）必须显式声明 `archetype`；无需补字时省略 `text` 块即可。
  - `two-column` 页计入整稿有效结构化内容，即使整份文稿无图无表也无需设置测试专用的 `allow_text_only`。
  - `template_spec` 本地模板模式支持 `--validate-only`：自动沿 OOXML 继承链（形状 → 占位符 → 版式 → 母版 `txStyles` → 默认样式）解析真实槽位字号与 `bounds_emu` 并执行严格密度检查；`archetype`、`columns` 与 `table` 仅限内置版式，混入 `template_spec` 会明确报错。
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

3. **PowerPoint 打开并导出全页 PNG**（单次调用，`<candidate.pptx>` 取上一步最新返回的 `files.pptx`）：

```powershell
python -B <pptx-skill-root>\scripts\office_native_gate.py check "<candidate.pptx>" `
  --format pptx --json --allow-office-com --require-render `
  --render-output-dir "<task-temp>\native-pages"
```

### 可选兼容渲染与恢复速查

- 组会仅产 PPTX 接 PowerPoint 检查：加 `--no-pdf-render`。
- 用户明确要 PDF 或需兼容备份：加 `--pdf-render`（经 `libreoffice-runner` 产出 PDF 与 1600 px 宽 PNG，不代表 PowerPoint 真实换行版式）。
- 显式 HTML 预览：加 `--html-preview`。
- 兼容渲染阶段失败后按原 PPTX 续跑：`python -B scripts/render_deck.py --resume-manifest "<失败manifest绝对路径>"`（非默认环境附 `--config`）。

## 验证

- **日报检查**：
  1. 确认 PPTX 非空、压缩包结构正常、页数及独立图片/原生表格数与预期一致。
  2. 运行一次上述 PowerPoint 导出检查脚本，逐页查看导出的 PNG，只检查**内容遗漏、错图、字迹不清、裁切和严重遮挡**；修复后只复查受影响页。
  3. 若 PowerPoint 正被用户打开占用（返回 `powerpoint_already_running`）或当前环境无法调用 PowerPoint，**严禁关闭或接管用户 PowerPoint**；完成文件结构检查后可交付文件，并明确注明“未用 PowerPoint 实际打开检查版面”。
- **组会完整验收**：除 PowerPoint 全页导出与逐页查看外，结合 [组会流程](group-meeting.md) 完成版式、字号、页码引用和内容通读验收；若原文件被用户手改，修改时保留既有改动，更新后只复查受影响页。
