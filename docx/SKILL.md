---
name: docx
description: "Use this skill whenever the user wants to create, read, edit, repair, or format Microsoft Word documents or templates (.docx, .dotx, .dotm). Triggers include project annual progress reports (项目年度报告、课题年度进展), Word documents, reports, memos, letters, tracked changes, comments, equations, captions, style inheritance, Normal.dotm, reusing a reference document's Chinese styles, applying a Word template or preset, and exporting Markdown or text into a polished Word deliverable. For existing-document content edits, preserve the document's original style identities; use the template workflow only for new documents or an explicitly requested whole-document template replacement. Do NOT use for PDFs, spreadsheets, Google Docs, or coding tasks unrelated to Word deliverables."
---

# DOCX creation, editing, and analysis

A `.docx` is a ZIP archive of XML files. Choose your approach by task:
Use `$docx` as the sole explicit Word skill entrypoint.

**展示模板格式**：用户问“给我看看模板是什么格式”时，最终答复按模板实际用途逐条展示：总标题单列，每个章、节等标题层级单列，页面、正文、图片、图题、表题、表格和公式也各列一项。简短答复可以缩短每项文字，但不能合并行。已有分行的模板格式表时直接沿用它的行名。

新项目编写年度进展报告时，先查项目指定的格式；没有指定时，按用途在[共用 Word 模板目录](references/template/template-presets.md)查找年度进展模板。模板随技能提供，可从任意工作区调用，无需用户提供名称、路径或往年稿。个人述职、企业财务年报等按各自用途查找。仅讨论文稿时可以参考模板，导出时沿用下方的 Word 流程。

同类文档需要反复制作、保留底稿或建立可复用模板时，采用[格式规则与模板复用](references/layout-profiles.md)：复用完整布局骨架，并按该系列规则运行只读 `scripts/layout_audit.py`。保留不同用途段落的行距，静态结果与原生分页验收分别报告。要求沿用底稿排版时，运行 `python -B scripts/layout_audit.py 导出稿.docx --baseline 底稿.docx`，逐表核对原横向表格的页面方向。匹配不唯一或方向改变时，定位表题和表头并在 Word 检查后交付。

## 文件存放与交付

- 文件归属、正式位置、未知目录主动询问和临时文件即用即删统一遵循共享全局规则；项目内不建立 `过程文件/`。
- 沿用项目命名习惯；没有约定时用 `内容主题_v01.扩展名`，同名递增版本。必要编辑源和资源依赖从创建起保留在正式位置；导出候选、预览和临时核验记录统一放在系统临时目录（`<task-temp>`），检查通过并交付到正式位置、核对哈希与可打开性后当场删除系统临时目录。需要用户挑选时，选定归位后立即删除临时目录。
- 使用工具的显式输出参数或将工作目录设到系统临时目录，技能脚本及输入路径使用绝对路径；不修改上游插件缓存。

## OfficeCLI route

For ordinary paragraph inspection and edits, use the fast paragraph workflow below. Its strict
paragraph stage needs neither OfficeCLI nor Office; field finalization is separate. For other text
extraction, element queries, validation and small structural edits, this skill's bridge gives Codex
and Claude the same pinned OfficeCLI:

```powershell
python -B <skill-root>\scripts\officecli_bridge.py view input.docx text
python -B <skill-root>\scripts\officecli_bridge.py query input.docx 'paragraph' --compact
python -B <skill-root>\scripts\officecli_bridge.py validate input.docx
python -B <skill-root>\scripts\officecli_bridge.py mutate input.docx draft.docx batch --input commands.json
```

The bridge pins OfficeCLI `1.0.166` and verifies its existence, SHA-256, and reported version before
every invocation. Normal document work never downloads or repairs it. To repair the default local
binary, run the following only when current authorization covers repair or an upgrade:
`python -B <skill-root>\scripts\repair_officecli.py --repair`.
An `OFFICECLI_EXE` override is subject to the same checks and must be fixed or unset directly; the
repair script only repairs the default path.

The bridge creates a new `draft.docx` copy before mutation. It is not a fidelity renderer.
OfficeCLI `--render native --allow-native` is retained only as an explicit diagnostic probe; its
success or failure is never release evidence, and its generic native error must not be interpreted
as "Word is not installed". Use the independent native gate below for Word acceptance.
`--render html --non-fidelity-preview` is diagnostics only. HTML/SVG previews must not be used for
final images, layout PDF, print/page QA, or publication graphics. OfficeCLI PDF export is disabled
because the pinned installation has no exporter plugin; the bridge never attaches to, quits, or
terminates an existing Word process.

## Content and layout checks

For new prose or substantive content changes, use [writing-router](../writing-router/SKILL.md).
Follow its [content editing and backfill workflow](../writing-router/references/collaborative-writing.md#主稿与交付):
edit text in Markdown by default, then backfill reviewed changes into the latest existing Word file.
Use the paragraph or table-cell edit route to preserve original styles, structure and unaffected content;
creating a new output version does not mean rebuilding the document. Small corrections keep their direct
handling and do not add approval steps. Formatting-only work stays in Word without creating Markdown.
For file execution, read [Markdown to Word handoff](../writing-router/references/markdown-docx-contract.md).
Use the current source, specified template and requested output. Do not rewrite reviewed prose or
repeat a general writing pass. Existing `loaded_refs` records describe only references actually read.
整稿导出以本轮正文和具体格式已确认作为前提；复用已有准确授权，格式阶段不自行改写正文。
Reuse rules, templates and scripts already read in this task when they have no relevant changes;
do not reload the entire workflow for each accepted paragraph.

### Word/DOCX 导出前的格式确认

首次从 Markdown 导出整稿或更换模板前，按[导出前的格式说明与确认](references/layout-profiles.md#导出前的格式说明与确认)核对正文确认状态，读取候选模板，并在一个回答中说明实际字体、字号、段落、页面、图题和图片等设置，集中核实不确定项，用户确认后再导出。不能把模板名称已选定视为具体格式已确认，也不能静默采用默认模板；同任务已确认且未变的格式直接沿用。
已有 Word 的局部文字回填沿用最新原件的样式与结构，不重新选模板；用户要求调整格式时只修改相应范围。模板只控制排版，不擅自增加版本、日期或说明文字。按指定模板回填确认正文时，读取[模板回填与原稿对照](references/layout-profiles.md#模板回填与原稿对照)，按栏目锚点映射内容，区分继承问题和新增问题。

Check the OOXML/package, styles, affected content and unchanged source. Read
[Numbering and cross-references](references/numbering-references.md) for the common finalizer:
whole generation establishes `SEQ`/`REF` for intended numbered figures, tables and equations;
local edits refresh all existing relevant internal fields without converting unrelated literal refs.
Do not number unnumbered objects. That reference defines the approved source CLI, not runtime publication.
Ordinary paragraph updates use the strict paragraph stage followed by field finalization, without
rendering or PDF/PNG by default. No relevant fields means no Office launch. Record content/style,
reference and native-refresh results separately, with "layout not checked". Render for initial
full-document creation, template or layout changes (including figure/table layout), or an explicit
layout-check request. Inspect the affected pages and their pagination boundaries; inspect the whole
document for a new full document or changes with document-wide impact. Keep table headers attached to at least one data row (never orphaned at a page bottom) and verify rendered data-row completeness against the source table. When the affected scope
cannot be established, expand inspection to the complete relevant content. Use one renderer suited
to the target application and the [Word checklist](references/word-acceptance-checklist.md).
No mandatory second renderer, approved raster baseline, fixed confirmation phrase, delivery state
machine or user per-page signature is required.

When rendering is required and Word is the target, prefer the guarded Word gate:

```powershell
$previousPythonIoEncoding = $env:PYTHONIOENCODING
try {
  $env:PYTHONIOENCODING = 'utf-8'
  python -B <skill-root>\scripts\document_versions.py run-check input.docx `
    --record input.docx.check.json --kind word-native -- `
    python -B <skill-root>\scripts\office_native_gate.py check input.docx `
    --format docx --json --allow-office-com --require-render
} finally {
  if ($null -eq $previousPythonIoEncoding) {
    Remove-Item Env:PYTHONIOENCODING -ErrorAction SilentlyContinue
  } else {
    $env:PYTHONIOENCODING = $previousPythonIoEncoding
  }
}
```

On Windows PowerShell, keep `PYTHONIOENCODING` set to `utf-8` for this invocation and restore its previous value afterward. Under a legacy console encoding, Chinese paths or Word metadata in the checker's JSON can otherwise raise `UnicodeEncodeError` while writing stdout; `run-check` may then report an invalid check result even when the isolated Word operation completed successfully.

Use [document version checks](references/document-version-checks.md) before resuming a Word delivery
or reusing a previous check. The export wrapper records the actual source, template/profile, images
and generated Word; `run-check` binds the existing checker's JSON result to those versions. Only a
successful result for unchanged files and the same check command is reused. Source changes require
an updated output; hand-edited Word is checked as it is, never silently regenerated. Without a valid
record, check the current document again using the applicable fast or layout path. Version equality
is not a new content or visual inspection. Maintain the document's check record and any necessary
current-version pointer; do not automatically create full snapshots, page images or multiple reports
for a small update.

Pass `--allow-office-com` for the Word operation covered by the current user request, only when the
existing guard proves isolation. It refuses existing `WINWORD.EXE`, uses `DispatchEx`, opens an isolated read-only
copy, checks the source hash, and quits only its own empty instance. Keep all these protections.
The native gate must also record the actual application identity (`Path`, version, process image and
owned PID). `Word.Application` alone is not proof of Microsoft Word: WPS may register the same COM
class and may report a Word-like caption. The gate verifies the Microsoft Word registration, then
matches the application's path and window PID to the unique new Word process and its executable path.
For a COM-created instance without a window, it briefly creates and closes an invisible blank document
to obtain Word.Window.Hwnd; it refuses this bootstrap when the document collection is not empty.
If identity or ownership cannot be proven, it stops without opening the user's document or quitting the instance;
report any process whose ownership or exit remains unconfirmed.
WPS processes are
observed as environment evidence and are never closed by the gate. A result is reported as Word
native only when the owned executable path is Microsoft Word; WPS or LibreOffice results are
compatibility/layout evidence and cannot satisfy a Word-native field-refresh requirement.
When the registration appears correct but activation launches WPS, uses a different command line,
or still times out after registration repair, follow
[Activation and registry-view mismatch](references/office-security-boundary.md#activation-and-registry-view-mismatch).
This conditional diagnostic compares the client's view with the actual Windows user configuration;
an in-client readback alone does not establish a system repair or a need to reboot.
If the normal COM entry returns WPS or times out, the explicit background fallback is
`python -B scripts/word_nativeom.py input.docx --allow-office-com --report check.json`
(add `--require-render` when layout verification is needed). Its worker and Word run on a
private, non-input Windows desktop; it never switches the user's desktop. It connects through
the documented `_WwG` document-window native model and retains the
same executable/PID/source/cleanup checks. For field evaluation, pass one
`word_nativeom.NativeWordConnector` as `dispatch_ex` and its `prepare` method as
`prepare_owned_application` to `reference_word.evaluate_copy`, inside a Python worker launched
with `word_nativeom.run_on_private_desktop`. The connector refuses the input desktop. The generated blank bootstrap
is closed only after identity and ownership pass. This fallback does not prove that the
system-wide `Word.Application` registration problem has been eliminated.
When rendering, Word, PDF and PNG page counts must match. Missing PID, exit or cleanup evidence is `UNVERIFIED`.
Never attach to or end a user's instance. The common reference finalizer has a narrowly scoped
writable temporary-copy exception described in [Office security](references/office-security-boundary.md).
If isolation is unavailable, continue file-level checks or suitable `libreoffice-runner` layout work;
LibreOffice cannot substitute for native field refresh, which remains unfinished. For documents with
TOC, caption, sequence or cross-reference fields, attempt the native refresh after content edits and
report each failed or unsupported field. A successful compatibility render does not imply that fields
were refreshed.

Record actual evidence: static validation does not establish rendering; LibreOffice rendering does
not establish Word-native behavior. A failed OfficeCLI native diagnostic does not establish that
Word is absent. If the user specifically requires native validation, report any unfinished item
as unverified while delivering the completed work.

Default to a new output and protect the current source and prior deliverables. If the user explicitly
asks to continue editing the current deliverable and it has not been sent externally, first create and
check the result at a new path in a task-specific directory under the system `TEMP` directory. Before
writing it back to the current path, keep a `.bak` copy beside the current file according to the global
backup rule. Small edits in the same task round keep the current version number. After external
delivery, increment the version according to the project naming rules. Use only the user's statement
or project records to determine whether a file was sent externally. Never infer it from the filename
or modification time. Paragraph-editing tools must still write their output to this temporary new
path. Figure-heavy documents use [figure reference checks](references/figure-integration-gate.md) and,
when a project manifest already exists, `scripts/validate_figure_references.py`.

For explicitly requested Office MCP trials only, see [Office MCP trial](references/office-mcp-trial.md).
Trials do not change production dependencies or substitute for actual document checks.

Existing OOXML/template and guarded Word-COM tools still handle tracked changes, comments,
style identity, equations and template application. A failed pinned OfficeCLI check disables that
tool; use a trustworthy available file library or existing tool instead of blocking document work.

| Task | Approach |
|---|---|
| **Create** a new document | Write a `docx` (npm) script — see gotchas below |
| **Edit** ordinary paragraphs | Use `scripts/edit_paragraphs.py` (`inspect`, `finalize`); `apply`/`check` are strict lower-level stages; no render by default |
| **Edit** labelled form/table cells | Use `scripts/edit_cells.py` (`inspect`, `apply`, `check`) to replace a section cell's paragraphs or one phrase; see [Paragraph editing](references/paragraph-editing.md#table-cells) |
| **Edit** complex existing content | Freeze style identities and use the existing specialized OOXML tool |
| **Repair** parallel or renamed styles | Audit and explicitly remap with `scripts/style_guard.py` |
| **Apply** a template to a new or whole document | Use `scripts/template/word_template_formatter.py` with both safety gates |
| **Read** content | `pandoc --track-changes=all -t markdown file.docx`, plus package check for `word/comments.xml` and non-equation `word/embeddings/*` — see **Reading incoming DOCX files** below |

> Script paths below are relative to this skill's directory. Run these Python scripts with
> `python -B` (or `PYTHONDONTWRITEBYTECODE=1`): from an installed skill copy, a plain run writes
> `__pycache__` into that copy and the next publication check then reports it as modified.

## Reading incoming DOCX files

Plain `pandoc -t markdown file.docx` and `officecli_bridge.py view` extract body prose only: default `pandoc` accepts tracked changes and drops comments, and both ignore embedded files under `word/embeddings/`. When reading an external, review, assessment, or collaborator `.docx`:

- **Comments and tracked changes:** pass `--track-changes=all` to `pandoc` or inspect `word/comments.xml` (mapping `<w:commentRangeStart>`/`<w:commentReference>` anchors in `word/document.xml`) and `<w:ins>`/`<w:del>` runs so reviewer feedback is not silently skipped.
- **Embedded file attachments (`word/embeddings/`):** list `word/embeddings/*` in the ZIP archive and check `<o:OLEObject ProgID="...">` / `package` relationships in `word/document.xml` and `word/_rels/document.xml.rels`. Skip classic equation objects (`Equation.3`, `Equation.DSMT4`), which belong to equation workflows; treat `Package`, `AcroExch.Document*`, `Excel.Sheet*`, and direct `word/embeddings/*.xlsx`/`*.pdf`/`*.docx` entries as attached files. For OLE `Package` binaries (`oleObject*.bin`), read the `\x01Ole10Native` stream (`olefile` or OLE header) to recover the original filename and exact payload bytes into `<task-temp>` for inspection, and surface or read those attachments alongside the main text rather than relying on the body summary alone.

## Creating with docx-js — gotchas

`docx` is preinstalled — do not run `npm install` first; write the script and `require('docx')` directly. If a script running outside the project (for example in a system temp directory) fails to resolve the global `docx` package, set `NODE_PATH` to `npm root -g` first; only run `npm install docx` if the package is genuinely absent. The model knows the API; these are the footguns:

- **Page size defaults to A4.** For US Letter set `page: { size: { width: 12240, height: 15840 } }` (DXA; 1440 = 1″).
- **Landscape:** pass portrait dimensions and `orientation: PageOrientation.LANDSCAPE` — docx-js swaps width/height internally.
- **Tables need dual widths:** set `columnWidths` on the table AND `width` on every cell, both in `WidthType.DXA` (PERCENTAGE breaks in Google Docs). Column widths must sum to the table width.
- **Table shading:** use `ShadingType.CLEAR`, never `SOLID` (renders black).
- **Lists:** never insert `•` literally; use a `numbering` config with `LevelFormat.BULLET`.
- **`ImageRun` requires `type:`** (`"png"`, `"jpg"`, …).
- **`PageBreak` must be inside a `Paragraph`.**
- **Never use `\n`** — use separate `Paragraph` elements.
- **TOC:** headings must use built-in `HeadingLevel.*`; custom heading styles need `outlineLevel` set or they won't appear.
- **Don't use a table as a horizontal rule** — use a paragraph bottom border instead.
- **Dot-leader / right-aligned-on-same-line:** use `PositionalTab` (`alignment: PositionalTabAlignment.RIGHT`, `leader: PositionalTabLeader.DOT`) inside a `TextRun`, not literal `.` or space padding.

## Verify the output

For ordinary paragraph updates, complete the paragraph and reference finalization checks below. When rendering
is required by the content and layout rules above, render and inspect the affected scope:

```powershell
python -B scripts/office/soffice.py --headless --convert-to pdf output.docx
pdftoppm -r 150 -png -aa yes -aaVector yes output.pdf page
Get-ChildItem page-*.png   # inspect affected pages; all pages for a new full document
```

On Windows, `scripts/office/soffice.py` is a thin compatibility adapter. It accepts the limited
conversion command above (plus optional `--work-root <short local temp dir>`) and delegates all
LibreOffice launch, queue, profile, and process management to the public `libreoffice-runner`; do
not call `soffice` directly. When the default `TEMP` path exceeds 63 UTF-16 code units (for example
a nested harness temp directory), `libreoffice-runner` fails closed with `work_root_too_long` —
pass `--work-root <short local temp dir>` (or invoke `libreoffice-runner` directly with
`--work-root`) pointing to a shallow local temp directory outside project folders.

For comparable evidence, Word and LibreOffice renders use the existing Poppler
command (`pdftoppm -r 150 -png -aa yes -aaVector yes`) and PNG output. Do not
switch to JPEG, a different DPI, or default anti-aliasing for release evidence.
`pdftoppm` zero-pads page numbers to the width of the page count (`page-01.png`…`page-12.png`).

## Optional delivery QA

When repurposing another person's `.docx` as a template for a new external deliverable (e.g., memos,
statements, or forms), clean or normalize inherited `docProps/core.xml` author (`dc:creator`,
`cp:lastModifiedBy`) and stale dates before exporting PDF so unrelated emails or prior timestamps do
not leak. For broader accessibility, privacy/redaction, or metadata requests, read
[references/delivery-qa-checklist.md](references/delivery-qa-checklist.md) as a supplement to style,
OOXML, and required visual validation.

## Reusing Word templates and presets

Content editing and template replacement are separate modes. Keep an existing document's style table
frozen during ordinary edits. Enter the template workflow only when creating a new Word document or
when the user explicitly requests a whole-document template replacement. Read
[Word template workflow](references/template/workflow.md) before running it; preset identities and
governance are documented in [Template presets](references/template/template-presets.md) and
[Template governance](references/template/template-governance.md).

When no formatting source is specified, recommend a preset by purpose and audience (`tongyong-moren` is the
general-report candidate), explain its actual formatting and export only after the user confirms, as required in
"Word/DOCX 导出前的格式确认" above; do not adopt it silently. Otherwise use the selected template:
a native template from the catalog, one of the bundled style profiles, a supplied template/reference `.docx`,
or the user's `Normal.dotm` when explicitly requested. The complete names and uses are in
[Template presets](references/template/template-presets.md); legacy aliases remain accepted.
Bundled templates store reusable styles and page settings; original sample documents are omitted.
`qiye-shenbao` provides general proposal formatting, without claiming a particular enterprise's requirements.
The ten bundled profiles use explicit black font colors. Apply future or user-supplied templates' own
colors faithfully; do not force them to black. Check the resulting styles and rendered pages.

Template commands are relative to this skill directory:

```powershell
# Inspect or extract a template/profile for the current request with proven isolation.
python -B scripts/template/word_template_formatter.py extract `
  --template C:\path\template.docx `
  --profile C:\path\template.style-profile.json `
  --report C:\path\template.style-profile.md `
  --allow-office-com

# Apply an explicitly selected preset only for a new document or explicit whole-document replacement.
python -B scripts/template/word_template_formatter.py apply `
  --preset qiye-shenbao `
  --input C:\path\draft.docx `
  --output C:\path\draft.formatted.docx `
  --allow-template-style-import `
  --allow-office-com

# Convert Markdown using the previously confirmed tongyong-moren preset.
powershell -ExecutionPolicy Bypass -File scripts/template/export_markdown_to_word.ps1 `
  C:\path\draft.md `
  -Preset tongyong-moren `
  -AllowOfficeCom

# Use Normal.dotm only when the user explicitly requests their Word defaults.
powershell -ExecutionPolicy Bypass -File scripts/template/export_markdown_to_word.ps1 `
  C:\path\draft.md `
  -TemplatePath "$env:APPDATA\Microsoft\Templates\Normal.dotm" `
  -AllowOfficeCom
```

Always pass `-OutputPath` and `-CheckRecordPath` inside a task-specific subdirectory under the system temporary directory (`<task-temp>`) to the export wrapper; its intermediate DOCX and adjacent check records stay isolated from the project tree. After checks pass, copy the selected DOCX to the designated formal location and verify the delivered bytes, record any necessary check conclusion in the project's existing formal record, and delete the temporary task directory. Perform any new path-bound check against the delivered path with its temporary check output also placed in `<task-temp>` and cleaned after verification; do not rewrite old evidence to pretend it checked another path.

The export wrapper creates `<output>.check.json`, or uses an explicit `-CheckRecordPath`. This is
the corresponding document's check record, not an approval workflow. The approved export integration
runs the common reference finalizer after formatting and before final generation/hash recording;
see [Numbering and cross-references](references/numbering-references.md) for completion evidence.
Generation alone is `UNCHECKED`.
Default output-name collisions select a new numbered file; an existing explicit `-OutputPath` is
refused unless `-OverwriteExisting` was explicitly authorized. Inputs and templates are protected
even with that switch.

`--allow-template-style-import` is required for `apply` and `apply-native-template`; without it,
the command must fail before starting Word. `--allow-office-com` and `-AllowOfficeCom` record only
the user's explicit permission for the current operation. Even with permission, the guard must stop
when `WINWORD.EXE` already exists, must never attach to that process, and may quit only the empty Word
instance created by the current task.

Treat a reference document as a formatting source, never as a content source. Preserve the user's
input and write a new output file by default. If an existing document already contains unwanted
parallel styles, use the exact-identity `style_guard.py remap` path below instead of importing an
entire template style table. Do not substitute similar names: `正文`, `00正文`, `公式`, and `00公式`
remain distinct identities.

## Editing existing documents

Before writing back to an existing `.docx` on Windows, do not rely solely on checking `~$<full-filename>`: Microsoft Word replaces the first two characters of longer filenames with `~$` (for example, `report_draft_v01.docx` creates `~$port_draft_v01.docx`), and WPS uses its own lock conventions. Check matching `~$*` lock files in the same directory or perform an exclusive non-destructive write-open probe before modifying; if the file is open, stop and ask the user to close it instead of overwriting or failing mid-write.

### Fast paragraph updates

Use the fixed `scripts/edit_paragraphs.py` tool for whole-paragraph replacement, insertion before or
after an existing paragraph, and deletion. `inspect` lists complete text and stable source paragraph
indices. The high-level `finalize source edits output --allow-office-com` retains a strict paragraph
output/record, then creates a separately refreshed deliverable/record. Lower-level `apply` accepts
the original DOCX, a UTF-8 JSON edit list and a new output path; `check` verifies that strict stage
against the original and the same edit list, not the later field-refreshed output. See
[Paragraph editing](references/paragraph-editing.md) for the exact commands and JSON format.

Match complete original text uniquely. If it occurs more than once, use the paragraph index returned
by `inspect` and validate the original text again; never choose the first match silently. Retain the
target's paragraph style and run formatting. Insertions inherit the specified adjacent paragraph's
formatting. Formula, field, hyperlink, revision and mixed-character-formatting targets require an
existing specialized tool; do not flatten them into plain text.

The tool validates the entire batch before publishing a new output, then reuses `style_guard.py`
and `document_versions.py` to check text, unchanged parts and source preservation. Match failures,
unsupported targets and conflicting edits produce no partial deliverable. The check record explicitly
distinguishes passed content/style checks from layout not checked. Existing fields require the
separate common finalization stage before final passed delivery. Do not write a project-specific
script, regenerate the full document or create a snapshot/report collection for these small edits.
Only guarded native field finalization needs Word; accepted text is inserted exactly as approved.

### Preserve style identity by default

Content editing and template replacement are different operations. For an existing DOCX content
edit, freeze `word/styles.xml`: reuse style IDs already present in the document, including for newly
inserted or rewritten paragraphs. Do not create a second body, heading, caption, equation, or
reference style just to reproduce formatting. If formatting itself must change, update the existing
style definition and authorize that exact style ID in the audit.

Retain the original and capture its hash before editing. The fast paragraph tool includes the strict
style audit; other editing paths run it after the edit:

```powershell
python -B scripts/style_guard.py audit `
  --baseline before.docx `
  --candidate after.docx
```

The command exits nonzero for new or removed styles, unauthorized style-definition changes,
paragraph style swaps, direct-formatting drift, newly orphaned styles, or new missing style
references. An explicitly approved formatting change remains style-driven:

```powershell
python -B scripts/style_guard.py audit `
  --baseline before.docx `
  --candidate after.docx `
  --allow-style-change ExistingBodyStyleId
```

When a document already contains parallel styles and the user wants the original/template style
names back, use `style_guard.py remap`. It moves the old style's layout onto an existing template
identity, rewrites references, sets explicit next-paragraph styles, and deletes the old definition
only after no references remain. Read [Style identity audit and remap](references/style-identity.md)
before using it. This is an explicit repair path, not permission to import a complete template style
table during ordinary content edits.

For package-level repair and remap, all writes to `word/styles.xml` go through
`scripts/styles_normalizer.py`; generic OOXML repair paths deliberately skip that part. The boundary
validates package-wide style references, preserves the root declaration/outer bytes and
markup-compatibility structure, and rejects unsafe style remaps whose source or template definition
is nested below `w:styles`. Check for unregistered direct writers before a release with
`python -B scripts/styles_normalizer.py`.

The default remap keeps input formatting. If the user wants the template's visible typography and
accepts resulting pagination changes, pass `--format-source template`; this preserves the selected
template styles' paragraph and run properties instead of writing the input styles' layout onto them.
Inspect direct formatting first because it can still override either style definition. Template
mode drops style-level numbering references, which are package-local and can otherwise resolve to an
unrelated list in the input document; paragraph numbering and `numbering.xml` remain unchanged.

Select remap targets by exact style identity, not by similar wording or formatting. `正文` and
`00正文` are different styles, as are `公式` and `00公式`. When the user names a style as displayed
in Word, inventory every candidate's style ID, OOXML `w:name`, and usage first. Built-in localized
styles can store an English OOXML name, such as Chinese Word's `正文` using `w:name="Normal"`.
Use guarded Word COM to confirm `NameLocal` only when the user has approved COM for the current task.

Legacy `.doc` files must be converted first: `python -B scripts/office/soffice.py --headless --convert-to docx file.doc`.

```powershell
# Unpack, stripping symlink entries — docx from external parties is untrusted
$skillRoot = "<skill-root>"
$site = "$skillRoot\scripts"
python -B -c "import zipfile,pathlib,sys; sys.path.insert(0,r'$site'); from office.helpers import safe_extract; safe_extract(zipfile.ZipFile('doc.docx'),pathlib.Path('unpacked'))"
python -B $skillRoot\scripts\merge_runs.py unpacked\   # coalesce fragmented runs so text is findable
# edit unpacked\word\document.xml in place — do NOT reformat or pretty-print
python -B -c "import pathlib,sys; sys.path.insert(0,r'$site'); from office.helpers import rezip; rezip(pathlib.Path('unpacked'),pathlib.Path('out.docx'))"
python -B $skillRoot\scripts\office\validate.py out.docx --original doc.docx   # XSD checks; --auto-repair fixes common issues
# redlining? add --author "<the name you redlined under>" to check every edit is tracked
```

Word splits text across many `<w:r>` runs (revision ids, spell-check markers), so a phrase you can see in the document often doesn't exist as a contiguous string in the XML. `merge_runs.py` merges adjacent identically-formatted runs in `word/document.xml` without changing content or rendering; it also accepts a `.docx` directly (`python -B scripts/merge_runs.py doc.docx -o merged.docx`).

### MathType equations and numbering

When the user requests MathType conversion, MathType typography, or equation numbering matching a
MathType template, read [MathType background workflow](references/mathtype-background.md). It covers
classic editable OLE objects, background SDK conversion, template preferences, preview dimensions,
MathType numbering fields and saved-object verification. A Word add-in alone does not establish a
usable background API. Use this route for MathType output; OMML and formula images are different
formats. Respect a background-only request throughout, including when native Word refresh is unavailable.

The common reference refresh supports ordinary `SEQ`/`REF` fields alongside non-nested embedded
MathType OLE objects. It verifies their implicit `EMBED` fields without updating or rewriting the
objects, previews or embedded files. Classic `MACROBUTTON MTPlaceRef` numbering with nested
`SEQ MTEqn` remains unsupported by that helper. See the [numbering contract](references/numbering-references.md).

### Word-native equations (OMML)

When creating or typesetting paragraphs containing OMML equations, converting LaTeX or plain-text formulas into editable Word equations, or diagnosing unexplained boxes or suspicious spacing characters in existing Word equations, read
[Native Word equations](references/native-equations.md) before editing. It covers structured OMML
conversion, Unicode spacing diagnosis, known Pandoc schema repairs, equation line-spacing rules (display equations use `auto`; ordinary body paragraphs inheriting fixed `exact` line height locally switch to same-point `atLeast` when inline math needs clipping protection),
semantic equivalence checks, and rendered-page inspection. Do not represent a structured fraction,
matrix, piecewise function, or equation array as one plain `m:t` run.

### Numbering and reference finalization

For full generation, local edits or explicit reference repair, use
[Numbering and cross-references](references/numbering-references.md). It defines construction,
all-story native refresh, protected writeback, CLI and saved-output evidence. Manual `Ctrl+A` + `F9`
is fallback advice when native refresh is unfinished, never proof of completion. For caption identity,
image selection and wording checks also read [Figure integration](references/figure-integration-gate.md).

**Tracked changes:** when redlining, validate with `--author "<the name you redlined under>"` (needs `--original`) — it reports any text you changed without a `<w:ins>`/`<w:del>` around it, which is easy to do by accident and invisible in the accepted view. Wrap runs in `<w:ins>`/`<w:del>` with `w:id`, `w:author`, `w:date` attributes. Inside `<w:del>`, the text element is `<w:delText>`, not `<w:t>`. A deleted paragraph mark (`<w:pPr><w:rPr><w:del w:id=".." w:author=".." w:date=".."/></w:rPr></w:pPr>`) means "merge this paragraph into the next" — so deleting a paragraph outright is that plus a `<w:del>` around every run. The `<w:del/>` must come before the rPr's other children; their order is schema-enforced.

When redlining an external or collaborator `.docx` that already contains comments or bookmarks (such as `_GoBack`), keep existing `<w:commentRangeStart>`/`<w:commentRangeEnd>`/`<w:commentReference>` markers and bookmarks at their original anchor positions outside new `<w:ins>`/`<w:del>` wrappers. Beyond `validate.py --author`, verify that simulating "Reject All Changes" restores the original paragraph text, original comments, and original anchor positions verbatim (`validate.py --author` checks untracked text edits, not shifted anchors or altered existing comments).

To produce a clean copy with all tracked changes accepted: `python -B scripts/accept_changes.py in.docx out.docx`.

Accepting a deleted paragraph mark should join that paragraph to the one below it, so a paragraph whose runs are *all* deleted vanishes. Word does this; `accept_changes.py` and `pandoc --track-changes=accept` don't always. Both fail the same way — they strip the deleted text but leave the emptied paragraph behind, which reads as a stray empty bullet when it was auto-numbered:

- `pandoc --track-changes=accept` never joins the paragraphs.
- `accept_changes.py` (LibreOffice) joins them correctly, except when the deleted paragraph is followed by an empty spacer paragraph.

An empty bullet in either view is an artifact of that view, not a defect in the document. Check paragraph deletions in the XML.

## Comments

Comments require six cross-linked files. Use the helper — directory mode when you'll also be editing `document.xml` (saves an unzip/rezip cycle), `.docx`-direct mode otherwise:

```powershell
# Against an already-unpacked directory (preferred when also placing markers)
python -B scripts/comment.py unpacked/ "Fees & expenses cap is too low"
python -B scripts/comment.py unpacked/ "Agreed" --parent 0

# Against a .docx directly
python -B scripts/comment.py contract.docx "This cap is too low" -o annotated.docx
```

The script writes `comments.xml`, `commentsExtended.xml`, `commentsIds.xml`, `commentsExtensible.xml`, the relationships, and the content-type overrides. Comment IDs are auto-assigned. It then prints the `<w:commentRangeStart>`/`<w:commentRangeEnd>`/`<w:commentReference>` snippet to add to `word/document.xml` so the comment anchors to specific text — until you place those markers, the comment exists but is not visible.

Place threaded reply markers (`--parent`) strictly inside the parent comment's anchor range so Word attaches the reply to that thread. When editing an existing `<w:comment>` in `word/comments.xml` changes its `<w:p>` count, update the corresponding `w15:paraId` in `word/commentsExtended.xml` to match that comment's last `<w:p>`'s `w14:paraId`.

## Dependencies

`docx` (npm, preinstalled — install only if `require('docx')` fails) · `pandoc` · LibreOffice (`soffice`) · `pdftoppm` (Poppler)
