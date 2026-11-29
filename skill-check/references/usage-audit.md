# 历史使用审计

## 目的与边界

这项审计回答三个不同问题：

1. 哪些技能存在可核验的实际使用证据；
2. 哪些技能在所扫描历史内没有看到使用证据；
3. 哪些用户请求与技能 `name` / `description` 相符，但该条记录没有对应调用证据。

它不是实时监控器，也不证明 Codex 的全部隐式路由是否发生。扫描结果只能描述当前可访问的历史范围；历史被
删除、轮转、未落盘或来自其他客户端时，`历史内未见使用` 不能外推成“从未使用”。

周检统计上次成功截止时刻（含）到本轮实际采集时刻（不含），默认时区为
`Asia/Shanghai`。计数单位固定为用户请求；去重键为 `(host, request_id, skill)`，因此同一请求内
重复点名、重复调用或同时存在多种证据都只计一次。

## 数据源

仅在用户要求历史使用、漏用或频率统计，以及既有周检触发时读取这些数据源。单技能同步、名称或引用问题直接检查对应文件与记录，不默认扫描会话历史；限定时间或目录时使用现有参数，不新增接口或改变周检窗口。

默认历史根：

| 根代号 | 默认位置 | 用途 |
| --- | --- | --- |
| `codex-sessions` | `~/.codex/sessions` | 当前 Codex 会话历史 |
| `codex-archived` | `~/.codex/archived_sessions` | 已归档 Codex 会话历史 |
| `claude-projects` | `~/.claude/projects` | Claude Code 项目会话历史 |
| `claude-telemetry` | `~/.claude/telemetry` | Claude 首方事件上送失败时保留的动态 spool；可选 |
| `agy-brain` | `~/.gemini/antigravity/brain` | 独立 Antigravity 会话历史；已启用 `agy-runtime` 时与 `agy-t3` 至少存在其一 |
| `agy-t3` | `~/.t3/userdata/providers/antigravity` | T3 Code 内置 Antigravity 会话历史；已启用 `agy-runtime` 时与 `agy-brain` 至少存在其一 |

默认技能根包括源码、Codex 运行时、Claude 运行时、Antigravity 运行时（`agy-runtime`，`~/.gemini/config/skills`）、lark 实体层和 Codex 插件缓存。报告按规范化
`name:` 合并同一技能的多个位置，同时保留每个位置的根代号、相对路径和适用宿主。

每类根都可用对应参数重复指定。指定某一类自定义根后，该类默认根被覆盖，便于在脱敏 fixture 或限定
历史上复现：

```powershell
python scripts/audit_skill_usage.py `
  --reports-root D:\AuditReports `
  --date 2026-08-15 `
  --window-start 2026-08-08T10:00:00+08:00 `
  --window-end 2026-08-15T10:00:00+08:00 `
  --timezone Asia/Shanghai `
  --skills-root D:\BaiduSyncdisk\.agents\skills `
  --codex-sessions-root C:\Users\SanAn\.codex\sessions `
  --codex-sessions-root C:\Users\SanAn\.codex\archived_sessions `
  --claude-projects-root C:\Users\SanAn\.claude\projects `
  --claude-telemetry-root C:\Users\SanAn\.claude\telemetry `
  --agy-sessions-root C:\Users\SanAn\.gemini\antigravity\brain `
  --agy-sessions-root C:\Users\SanAn\.t3\userdata\providers\antigravity
```

默认 `~/.claude/telemetry` 是失败事件 spool，正常上送时可以不创建。目录不存在只在
`warnings.missing_optional_roots` 记录，不使本次扫描不完整；只有显式传入的
`--claude-telemetry-root` 或必需历史根缺失，才进入 `warnings.missing_roots`。
若本机未配置 `agy-runtime`（无活跃技能），Antigravity 默认历史根保持可选；若本机已启用 `agy-runtime`，则至少需存在一个默认 Antigravity 历史根，全部缺失时进入 `warnings.missing_roots` 并阻断完整周次。

## 证据判定

### Claude 实际调用

只有同时满足以下条件才计为 `已用`：

- 顶层记录 `type == "assistant"`；
- `message.content[]` 元素 `type == "tool_use"`；
- `name == "Skill"`；
- `input.skill` 是非空字符串。

工具调用通过 `parentUuid` 向上关联最近一条含用户编写文本的用户记录；中间的 `tool_result` 虽然也以
`type=user` 保存，但只是传输记录，不会被当成新请求。这样可以避免把已经正确调用的同一请求标成疑似漏用。
关联失败时进入 `warnings.unmapped_requests`，不计为使用，也不据此压制其他请求的候选。相同用户祖先
下对同一技能的多次 Skill 工具调用合并为一次请求触发。

### Claude 启动候选

`event_data.event_name == "tengu_skill_loaded"` 只表示 Claude 在启动时加载了候选技能信息。该信号单独
计数，绝不进入 `已用`。这样可以避免“每次启动都加载”被误读为“每次都调用”。

### Codex 显式点名与观察到的技能读取

Codex 历史中的真实用户消息按以下优先级读取：

- 优先 `event_msg` + `payload.type == "item_completed"` + `item.type == "UserMessage"`；
- 其次 `event_msg` + `payload.type == "user_message"`；
- `response_item` + `payload.type == "message"` + `role == "user"` 只作回退；
- 同一 session + `turn_id` 的重复用户记录只保留优先级最高者。

只把 `$skill-name`、独立 `/skill-name` 或指向 `skills/<name>/SKILL.md` 的链接计为显式点名。普通文本
提到某个主题不算实际调用。此外，`item_completed` 中执行成功、明确读取已登记技能 `SKILL.md` 且能
关联到 `turn_id` 的 `CommandExecution`，计为观察到的技能读取。失败命令和无法关联请求的读取不计数。
同一请求的显式点名与读取合并为一个触发，同时在 `evidence_kinds` 保留证据构成。Codex 目前仍没有
覆盖全部隐式 Skill 路由的稳定事件，因此报告固定保留 `codex_implicit_usage_not_captured=true`。
同一 `turn_id` 的成功 `SKILL.md` 读取会先用于压制同请求的漏用候选，即使读取记录排在用户消息之后。

### Antigravity 显式点名、观察到的技能读取与预算风险估算

Antigravity 历史扫描同一对话日志目录（`.system_generated/logs/`）时，优先读取完整版
`transcript_full.jsonl`；仅在其缺失时回退读短版 `transcript.jsonl`，并对 `tool_calls[].args` 中被
二次 JSON 字符串化的路径或命令值做安全解码还原。若回退读短版且窗口内 `USER_INPUT` 的
`truncated_fields` 含 `"content"`，记入 `warnings.truncated_user_record_count` 并阻断完整周次。

对 `status == "DONE"` 的 `USER_INPUT`，优先提取 `<user_request>...</user_request>` 内部正文，否则剥离
`<t3_code_instructions>`、`<ADDITIONAL_METADATA>`、`<USER_SETTINGS_CHANGE>` 等宿主包装。不含
`source == "USER_EXPLICIT"` 的子代理会话（及 T3 代理间委派提示）不生成漏用候选，但仍保留实际成功读取
`SKILL.md` 的使用证据。工具调用仅处理 `status == "DONE"` 的 `PLANNER_RESPONSE`，按顺序与紧随其后的连续
`GENERIC` 回执配对；要求对应 `GENERIC` 状态为 `"DONE"`、内容不以 `Encountered error in tool execution:`
开头、`run_command` 不含非零退出码（`Command exited with code [1-9]`），彻底排除 `RUNNING`、`ERROR`、
`INVALID` 记录。匹配已知技能 `SKILL.md` 的 `read_file`、`view_file` 与 `run_command` 记为
`observed_skill_read`（`host="agy"`），并与同请求显式点名按 `(host, request_id, skill)` 去重合并。

默认本机扫描（或显式传入 `--agy-budget-root`）时，纯函数 `estimate_agy_context_budget()` 先读取对应
`config/skills.json`（含 T3 隔离 profile 与 `~/.gemini/config`）的顶层 `exclude` 过滤已主动隐藏的目录，
并将 `antigravity-acp/builtin/skills` 限定为实际挂载的 ACP 内置技能集（依据同级 `config.json` 中 `swarm` 插件状态），
再对照 `agy 1.5.20` 在 T3 多 MCP 工具挂载下的保守水线经验预算（`34060` 字节）按单条格式化字节由短到长累加，
输出脱敏的 `agy_context_budget` 估算摘要（含 `config_excluded_count` 与 `is_estimate=true`，明确区别于宿主实时输出）。

## 分类

- `已用`：至少一个去重后的用户请求存在 Claude Skill 工具调用，或 Codex/Antigravity 的用户显式点名或观察到的技能读取证据。
- `历史内未见使用`：扫描范围内没有上述证据；不等于实际从未使用。
- `疑似漏用`：用户文本命中技能名或 `description` 的低频确定性词组，但该条记录未见对应调用证据。
- `可能冗余`：仅当传入 `--hygiene-summary` 时，历史内未见使用的技能又出现在 duplicate/overlap
  finding 中。该标签只要求人工复核。

疑似漏用默认最多保留 50 条，且单个技能最多占 5 条，避免一个长技能名淹没其他候选；使用
`--max-candidates` 调整总上限。最终列表先为每个技能保留一条，再进入下一轮，优先覆盖不同技能。
description 规则要命中两个独立词组或一个六字高区分度词组，技能名完整出现则作为强候选。
已识别的附件和批注宿主包装会剥离，只匹配包装后的实际请求；`thread_source=subagent` 的生成任务提示不作为
漏用候选，但子代理中的真实技能读取仍计入使用证据。description 词组会排除跨技能名和少数过于通用的
英文词，且在当前分句内明确否定的名称/词组不会生成候选。筛选仍不调用语言模型，候选仍可能包含误报；
人工复核时应看原始记录上下文、技能边界和当时宿主能力，不能直接据此改触发条件。

## 保留价值复核

- `历史内未见使用` 始终只是当前扫描口径下的观测下界。即使连续四个完整周都为零，也只进入人工复核，
  不得直接据此停用、归档或删除。
- 作出保留、停用、归档或删除建议前，至少核对：用户当前及可预见的需求、低频高价值或高风险场景、
  能否被其他能力完整替代，以及该能力是否属于同一套 CLI、插件或集成包。
- CLI 或插件技能包先按整包评估。必须分开说明：宿主初始发现用的名称、描述和路径等元数据；选中后才读取的
  `SKILL.md` 正文；按需读取的 references、scripts 和 assets；以及 CLI 或运行时本身提供的能力。
  不得把整包所有文件的总字数直接当成初始上下文占用。
- 若建议为了节省上下文增加路由、停用或卸载技能，先核对当前宿主的官方加载规则（Codex 使用
  `openai-docs`）、当前实际可发现的技能清单，以及是否存在明确的技能省略警告或可复现的触发退化，
  再比较能够保留能力的可逆方案。没有警告或退化证据时，默认维持现状；不能仅因零调用或条目较多而新增路由。
- 用户已经作出整包决定后，应把决定和重开条件写入台账；同一批证据不得反复要求拍板。只有使用意图、
  宿主加载行为、技能省略警告或实测触发结果发生变化时，才重新复核。

## 容错与隐私

三种 JSONL 记录分别处理：

- JSON 解码失败：进入 `warnings.parse_errors`；
- 目标事件缺必需字段：进入 `warnings.missing_fields`；
- 技能调用或读取无法关联用户请求：进入 `warnings.unmapped_requests`，不计数；
- 纯图片或附件、没有可扫描文本的 Codex 用户消息：进入 `warnings.non_text_user_records`，单独计数，
  不作为文本字段缺失；
- 缺失 `transcript_full.jsonl` 且 `USER_INPUT.content` 被截断的 Antigravity 记录：进入
  `warnings.truncated_user_records`，使本周证据判为不完整；
- 合法但与目标事件无关：静默跳过。

必需历史根缺失会使本次证据不完整；可选 telemetry spool 缺失只说明没有可补扫的失败首方事件，
不等于 Claude 历史或技能调用缺失。

详细警告最多各保留 200 条，同时保留总数和是否截断。bridge 固定审查副本通过 cwd/path 标记排除，并
在 `bridge_copy_excluded_count` 中报告数量，避免审查提示词污染用户使用统计。

默认报告片段执行以下处理后截到 240 字符：折叠空白，替换 URL、邮箱、Windows 绝对路径、疑似密钥和
长十六进制标识。`--no-excerpt` 会完全省略片段字段。无论是否保留片段，证据源都只写根代号、根下
POSIX 相对路径和行号；结构化 `session_ref` 只保存不可逆短哈希。用于回到原始证据的相对文件名可能
沿用宿主自己的 session 命名，这是定位来源所必需的信息，不另行复制为 session ID 字段。

## 报告与复核顺序

读取：

1. `usage/manifests/<date>/summary.json` 的 `warnings`，先确认扫描缺口和解析错误；
2. `已用` 与 `历史内未见使用`，了解证据覆盖；
3. `疑似漏用`，回到对应相对路径和行号人工核验；
4. `可能冗余`，再结合技能目标、输入、输出和触发场景判断是否需要 `skill-creator`。

融合周检会把聚合结果写入 `usage/dashboard/data/<date>.json`，并生成稳定入口
`usage/dashboard/index.html`。页面只内嵌最近 12 周的技能名、宿主、聚合请求计数、连续零周数、状态、
证据类型、覆盖警告，以及周检状态的聚合计数（当前有效问题数与历史归档数）。当前有效问题只列标题、
技能名、状态、严重度和来源，不展开证据正文；不得包含提示词片段、session 来源或绝对路径。任何自动修改、
归档、删除、合并、降级点名、daemon、常驻页面服务或网络请求都超出本审计边界。
