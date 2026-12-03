# 页面制作、渲染与验证

本文件负责默认版式、文件存放、Deck JSON 接口及交付验收；所有脚本命令从技能根目录用 `python -B` 运行，避免在运行副本生成 `__pycache__`。

## 默认版式与字号

有用户本地模板或项目既有日报样板时优先沿用；无指定时采用 `references/template-profile.json` 默认样式（16:9 白底、微软雅黑、深蓝分隔带、粉色总结条）：

- **首页总览**：标题 `今日工作总览`（36 pt 加粗）；正文编号 22 pt，每项“编号 + 短句 + 冒号”加粗、说明常规，同一段落，行距 1.15、段后间距 18 pt（末项 0），不插空行。放不下加 `今日工作总览（续）`，不缩字号、不压段距。不加红条，不重复文件名日期。
- **展开页**：标题同行写 `真实项目名   本页主题`（3 个 ASCII 空格；项目名加粗，主题不加粗且按字号档降两级，如 36 → 28 pt）。红条居中写单句核心判断（约 19–20 pt）。正文、图注保持可读，不单设页底灰字免责区；放不下拆页，不靠缩字硬塞。
- **下一步页（可选）**：末页单标题 `下一步工作`，放一个编号原生文本框。

## 文件存放

1. **正式目录优先级**：用户本轮指定 → 当前项目约定目录 → 本机主目录 `.agent-rules/local.md` 默认汇报目录 → 当前项目目录（若当前工作区明显不属于汇报目标，如在 `.agents` 中启动且无默认目录，写入前先问保存位置）。
2. **临时文件**：`brief.json`、`deck.json`、临时裁图和原生导出 PNG 一律放系统临时目录（`<task-temp>`），不在项目建 `过程文件/`，交付核验后当场删除。
3. **同日日报单文件原位维护**：固定维护 `YYYYMMDD.pptx`，不因同日多轮修改堆 `_v2`、`_v3`（用户明确要留对比版或周组会留档除外）。写回前确认正式 `YYYYMMDD.pptx` 未被 PowerPoint 打开占用；若已有旧版，先送入系统回收站再写入新稿，并复核非空与 SHA-256 一致。文件被占用时停止覆盖，提示用户关闭后再写回。
4. **交付物范围**：默认只交付 `.pptx`；仅在用户明确要求时才生成或交付 PDF / HTML。

## Deck JSON 与渲染

简单日报可直接使用随附生成器 `scripts/render_deck.py`；需要复杂多卡片/多表格排版时可直接用 `python-pptx` 按同一视觉规格制作，但必须保证**正文与表格原生可编辑、图片独立嵌入、不放整页截图**。

`render_deck.py` 接受的 Deck JSON 核心结构：

```json
{
  "title": "今日工作汇报",
  "date": "20261202",
  "footer": "2026-12-02",
  "slides": [
    {
      "type": "overview",
      "title": "今日工作总览",
      "font_sizes": {"body": 22},
      "overview_items": [
        {"lead": "项目与事项", "text": "起因与今天的核心动作及结果数据。"}
      ]
    },
    {
      "project": "多子带通信",
      "title": "47DR 四路中频回环实测",
      "summary": "单句正向核心判断。",
      "type": "result",
      "speaker_notes": "可选：坏点剔除明细、双端对称端口说明或原始批次溯源（写入演讲者备注与 manifest，不上牌面）。",
      "blocks": [
        {"type": "text", "heading": "关键结论", "text": "..."},
        {"type": "image", "path": "<IMAGE_PATH>", "caption": "图题", "role": "result", "period": "current", "source": "<REF>"},
        {"type": "table", "headers": ["支路", "MER (dB)"], "rows": [["C 路", "19.92"]], "source": "<CSV>"}
      ]
    }
  ]
}
```

- **字段要点**：
  - `overview_items` 不与 `blocks`/`body` 混用；放不下拆第二张 `title="今日工作总览（续）"`。
  - `speaker_notes`（可选字符串）：追加写入 PowerPoint 演讲者备注并记入 `manifest["speaker_notes"]`，为核查溯源和端口说明提供合法出口，避免污染牌面；未传时保持原有日期/状态备注行为不变。
  - `source` 与图片 `path` 只进 `manifest.json`（v3），不上牌面也不自动塞进备注。
  - 末页下一步用 `type="next_steps"` 与 `next_steps=["行动一", "行动二"]`，不可放中间页。
  - `type=result/setup/comparison` 须有真实图片或表格；仅用户明确要求纯文字稿时才设 `allow_text_only=true`。
  - 布局支持 `layout`（`wide-strip` / `stacked-left` / 默认网格）、`body_fraction`（0.1–0.6）、`font_sizes`、`layout_overrides` 和 `profile_path`。

### 日报生成与原生快检命令

日报调用渲染器必加 `--daily-report`（只产 `.pptx` 和 `.manifest.json`，跳过 LibreOffice 和 PDF）：

```powershell
python -B scripts/render_deck.py --deck "<task-temp>/deck.json" --output-dir "<task-temp>" --base-name <YYYYMMDD> --daily-report
```

随后对隔离副本执行**一次** PowerPoint 原生打开并导出全页 PNG（不拆成两次调用）：

```powershell
python -B <pptx-skill-root>\scripts\office_native_gate.py check "<candidate.pptx>" `
  --format pptx --json --allow-office-com --require-render `
  --render-output-dir "<task-temp>\native-pages"
```

### 可选兼容渲染与恢复速查

- 组会仅产 PPTX 接原生检查：加 `--no-pdf-render`。
- 用户明确要 PDF 或需兼容备份：加 `--pdf-render`（经 `libreoffice-runner` 产出 PDF 与 1600 px 宽 PNG，不代表 PowerPoint 真实换行版式）。
- 显式 HTML 预览：加 `--html-preview`。
- 兼容渲染阶段失败后按原 PPTX 续跑：`python -B scripts/render_deck.py --resume-manifest "<失败manifest绝对路径>"`（非默认环境附 `--config`）。

## 验证

- **日报快检**：
  1. 确认 PPTX 非空、ZIP/Office 包可读、页数及独立图片/原生表格数与预期一致。
  2. 运行一次上述 PowerPoint 原生 gate，逐页视觉查看导出的 PNG，仅检查**内容遗漏、错图、不可读文字、裁切和严重遮挡**；修复后只复查受影响页。
  3. 若 PowerPoint 正被用户打开占用（返回 `powerpoint_already_running`）或原生环境不可用，**严禁关闭或接管用户 PowerPoint**；完成包结构检查后可交付候选并明确标明“PowerPoint 原生打开与导出未验证”。
- **组会完整验收**：除原生全页导出与逐页视觉核对外，结合 [组会流程](group-meeting.md) 完成版式、字号、页码引用和内容通读验收；若原文件被用户手改，修改时保留既有改动，更新后只复查受影响页。
