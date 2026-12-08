---
name: lark-doc
description: "飞书云文档（Docx / Wiki）内容操作：读取、创建、编辑文档，插入或下载图片附件，以及操作思维笔记。用户提供文档 URL/token（包括 doubao.com 的 /docx/、/wiki/）时使用；按 URL 路径/token 而非域名路由；`/page/<token>` 是妙搭应用，非飞书云文档。文档内嵌资源按读取参考中的统一规则分流。独立评论操作走 lark-drive；随正文读取评论使用 docs +fetch。表格或 Base 内部数据操作不在本 skill。"
metadata:
  requires:
    skills: ["lark-shared", "lark-whiteboard"]
    bins: ["lark-cli"]
  cliHelp: "lark-cli docs --help;lark-cli mindnotes --help"
---

# docs

## 场景与 Shortcut 路由

**CRITICAL：先判断场景，再读取该场景的参考文件；不要在任务开始时一次性读取全部参考文件。每个文件只在首次进入对应阶段时读取一次。**

**身份：文档操作推荐显式指定 `--as user`。**

**本地文件引用统一遵循文件访问权限：CWD 内优先使用 `@./相对路径`，其他目录使用 `@绝对路径`。XML 内的相对资源路径先查 CWD；仅文件不存在时再查源 XML 文件所在目录，同名文件以 CWD 为准。内联内容、stdin、在线文档没有源文件目录，不执行回退。若宿主把系统临时目录重定向到隔离路径并被 `lark-cli` 文件访问白名单拒绝（Windows 上常见于非用户默认 `AppData\Local\Temp` 的临时目录），可将待上传的 XML、图片或 PDF 暂存至用户默认临时目录下的独立子目录再引用，上传核验后立即删除。**

### 文档内容

- **读取 / 摘要 — [`+fetch`](references/lark-doc-fetch.md)**：先读参考再获取文档。
- **从零创作 — [`创建工作流`](references/lark-doc-create-workflow.md)**：先完整执行创建工作流，**简单任务不是跳过的理由**；`init-draft` 草稿目录优先在用户默认系统临时目录的独立子目录中运行，文档创建并回读完成后清理，不把过时草稿留在项目仓库。
- **导入 / 空文档 — [`+create`](references/lark-doc-create.md)**：仅创建空文档或原样导入用户提供的完整内容时，跳过创建工作流。
- **编辑 / block 直达链接 — [`+update`](references/lark-doc-update.md)**：语义改写、润色、重组、补写或排版均按 update 参考完成。替换标题后旧 block id 失效，下一步重新 fetch，或只用本次返回里确实是该标题的新 id。连续替换若返回 Document engine internal error（5000000），隔几秒重试同一条命令，不要改内容再发。
- **重排已有内容 — [`重排参考`](references/lark-doc-restructure.md)**：段落、列表与表格互换，或调整图文块顺序时，在 update 参考之外再读此参考。保留图片、附件、画板、实验数据和现场备注；纯操作步骤表在内容完整转移并回读核对后可单独删除。重排时带评论或文内链接的块不替换、不删除。具体正文版式由任务所属技能决定，实验步骤按 `lab-notebook`。

### 辅助能力

- **草稿初始化、解析与统计 — [`+script`](references/lark-doc-script.md)**：支持解析文档 URL / token 与本地 XML，统计字数并返回字符诊断；不支持 Markdown 输入。
- **历史版本 — [`+history-list` / `+history-revert` / `+history-revert-status`](references/lark-doc-history.md)**：查询、回滚文档历史版本或检查回滚任务状态。

### 资源、画板与思维笔记

- **插入本地素材 — [`+media-insert`](references/lark-doc-media-insert.md)**：在文末插入本地图片或文件。
- **预览素材 — [`+media-preview`](references/lark-doc-media-preview.md)**：预览文档或评论中的图片、附件或素材。
- **下载素材 — [`+media-download`](references/lark-doc-media-download.md)**：下载文档中的图片、附件、素材或画板缩略图。
- **Docx 封面 — [`+resource-download` / `+resource-update` / `+resource-delete`](references/lark-doc-resource-cover.md)**：下载、更新或删除 Docx 封面。
- **画板 — [`画板交接`](references/lark-doc-whiteboard.md)**：本技能只负责文档位置、空白画板块、文档 token、画板 token 和 block ID，并回读插图结果；画图一律交给 `lark-whiteboard`。系统架构、信号链、接线和模块拓扑使用原生对象；更新已有画板必须复用现有 token。
- **思维笔记 — `mindnotes`**：已有思维笔记走 [`思维笔记链路`](references/lark-doc-mindnote.md)；新建思维笔记走 [`lark-doc-whiteboard`](references/lark-doc-whiteboard.md)。

### 认证与 Scope

执行 Shortcut 时，不预读 [`lark-shared`](../lark-shared/SKILL.md) 或预跑 `auth status --verify`；仅遇到未认证、token / 身份或 scope 错误时读取该 Skill，修复后重试。认证、身份或 scope 管理请求则直接使用该 Skill。

Windows 上从 Python 等脚本以子进程调用时，`lark-cli` 是 npm 的 `.cmd` 包装，不经 shell 直接执行会报找不到文件。改为调用 `node <npm root -g>/@larksuite/cli/scripts/run.js`，参数按列表原样传入，避免含引号和 XML 的内容再经 `cmd` 解析。

Windows PowerShell 5.1 的管道默认按 ASCII 编码：经 stdin 传入（`--content -`、`--presentation-decision -`）的中文会变成问号，命令和草稿检查仍显示成功。含中文的内容不经管道传入：正文写成 UTF-8 文件后用 `@./相对路径`，决策按创建工作流内联；确需管道时先执行 `$OutputEncoding = [Text.UTF8Encoding]::new($false)`。内联 JSON 的值含双引号时参数会被拆散并报错，此时把决策写成 UTF-8 文件，用 `@./相对路径` 传入。

PowerShell 5.1 用 `>` 或 `Out-File` 保存标准输出时写成 UTF-16，文件以 `FF FE` 开头，按 UTF-8 解析 JSON 会失败。保存 `docs +fetch` 等输出时，用上面的 `node .../run.js` 或 `lark-cli.cmd` 作子进程，`subprocess.run(..., capture_output=True)` 取 `stdout` 再按字节写入，不用 PowerShell 重定向。

## 不在本 Skill 范围

- **Drive 文件级操作**：找文档、导入导出、云空间文件上传 / 下载 / 权限管理 → [`lark-drive`](../lark-drive/SKILL.md)。复制文档、创建副本或另存为副本时，按其指引使用 `lark-cli drive files copy`；不要用 `docs +fetch` + `docs +create` 重建正文。
- **独立评论操作**：添加、分页查看、回复评论或增删 reaction → [`lark-drive`](../lark-drive/SKILL.md)；只需紧凑评论上下文时，直接使用默认 JSON 响应的 `docs +fetch`。

