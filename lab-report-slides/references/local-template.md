# 使用本地 PPT 模板或已有汇报

仅在用户提供本地 `.pptx` / 带样页 `.potx` 模板或更换模板时读取；日常沿用默认样式或已有有效验收记录的模板时无需重读。

## 1. 适配与验收命令

原模板始终只读保留；在项目正式模板目录保存可复用映射，一次性样例渲染放系统临时目录并在验收后删除：

```powershell
# 1. 检查原模板样页与对象编号
python -B scripts/template_deck.py inspect --template "<原模板绝对路径>" --out "<task-temp>/template-inspection.json"

# 2. 准备标题字号明确的模板副本与新映射（不改原稿）
python -B scripts/template_deck.py prepare --spec "<template-spec.json>" `
  --output-template "<template-adapted.pptx>" --output-spec "<template-adapted.json>"

# 3. 用覆盖全部版式的合成样例生成测试稿并逐页查看版面
python -B scripts/render_deck.py --deck "<template-test-deck.json>" `
  --output-dir "<task-temp>/template-test" --base-name template-test --template-test

# 4. 实际逐页查看通过后写入验收记录（默认同目录 <映射名>.adaptation.json）
python -B scripts/template_deck.py accept --spec "<template-adapted.json>" `
  --manifest "<样例实际manifest路径>" --visual-inspected
```

- 组会与长篇汇报在适配前须先展示参考样页确认样式；简单日报首次选模板可展示样例，已有有效验收记录时直接复用。
- 若标题字号无法从样页或母版解析，`prepare` 会报错定位版式与对象编号；仅在有明确依据时传 `--title-size-pt <实际值>` 补充该缺失标题，不猜字号、不重设已有字号。

## 2. 映射文件（`template-spec.json`）契约

```json
{
  "template_path": "<原模板路径或相对本JSON路径>",
  "layouts": {
    "result": {
      "slide": 1,
      "keep_shape_ids": [],
      "slots": {
        "title": 2,
        "date": 3,
        "summary": 4,
        "body": 5,
        "images": [6, 7],
        "captions": [8, 9]
      }
    }
  }
}
```

- 对象编号以 `inspect` 实际输出为准，`slide` 从 1 开始。母版/版式固定元素自动继承；未列在 `keep_shape_ids` 或 `slots` 的本页旧对象会被清理，避免残留旧成果。
- 图片占位框按顺序等比填入独立图片，不继承旧裁切；多余图片占位框自动移除，图多时拆页不硬塞。如需微调局部位置，在对应版式加 `shape_overrides`（`box_emu: [x, y, w, h]`），不用于更换全稿母版。
- 原生模板自动替换不含复杂表格、图表、SmartArt、OLE 或动画；出现此类复杂页时单独用适配工具制作，不静默回退到内置模板。

## 3. 日报接入与验收校验

- Deck JSON 中写 `"template_spec": "<prepare 输出的新映射绝对路径>"`（与 `profile_path` 二选一），各页指定 `"template_layout"`；有末页下一步时，`body` 对应的正文框须能容纳末页文字（`next_steps` 版式）。
- 正式生成前会自动校验验收记录（版本、全版式覆盖及原稿/副本/映射/样例 SHA-256 绑定）。原模板或映射变动、证据缺失或验收无效时必须重新 `prepare → --template-test → accept`，禁止跳过验收或静默回退。
- 验收须确认：原稿 SHA-256 未变、原模板与适配后模板的幻灯片宽度和高度一致、无旧业务文字/旧图/旧备注残留、文字原生可编辑、图片独立嵌入；PowerPoint 打开检查独立记录，未执行不记通过。
