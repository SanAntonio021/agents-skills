---
name: windows-storage-cleanup
description: >
  Safely inspect and reclaim Windows disk space using WizTree or native tools, with risk classification,
  active-process protection, duplicate and backup verification, Recycle Bin staging, and post-cleanup checks.
  Use whenever the user says a Windows drive is full, asks what can be deleted, wants C/D drive cleanup,
  mentions WizTree or large files, asks whether local/cloud duplicates are safe to remove, or needs pagefile
  space advice. Also use for adding an SSD, migrating a Windows data drive, swapping drive letters,
  or expanding C after migration, and for cleaning task-generated temporary or test artifacts beyond small, exclusively created TEMP subdirectories handled by the global rule.
  Trigger even when the user only asks to review or assess feasibility.
---

# Windows 存储空间清理

默认先充分扫描和核验，再汇总一份清单、一次批量确认，按准确授权连续完成清理并核对实际释放量。内部扫描与执行可以分批，不把内部批次变成多轮用户确认。下列流程按任务使用；执行专项操作前读取对应参考章节，不为普通占用查询加载全部资料。

加装 SSD、迁移数据盘、换盘符或迁移后扩容 C 盘时，先读 [SSD 数据盘迁移](references/ssd-migration.md)，按检查、复制、补拷、切换和重启验收推进。普通清理继续使用下方流程；文件清理执行器不用于分区迁移。

## 范围与授权

先读取当前任务、文件和相关应用状态，复用已确定的目标盘、保护范围和清单。“清理某盘”先形成候选，不等于批准删除一切；准确授权覆盖同批处理及必要验证，仅新增范围、改变处理方式或无法自行查明的实质问题需要用户决定。

只读扫描只读取容量、目录大小、文件元数据和已有材料；不调用应用 `cleanup prepare`、`purge`、`vacuum` 或 `history-prune`，不移动文件、卸载软件或修改设置。明确要求应用历史审查时，按下方专项入口处理。

任务自产临时样本指本任务在系统临时目录等项目之外的位置自己造的试验样本，清场按 [临时测试清场](references/execution-tool.md#temporary-test-cleanup) 执行；先保存必要证据，再自动处理本轮准确范围，测试失败也要清场。项目目录里的 `checks/` 自检批次和历史遗留的旧 `过程文件/` 不属于这一类，按用户授权范围或显式收尾时由 `chat-notes` 处理。已有测试程序使用自身清场入口，额外样本复用通用执行工具（兼容 Windows PowerShell 5.1 `powershell.exe` 与 PowerShell 7 `pwsh`），不临时拼接递归强删命令。待回收的已批准旧沙箱或构建目录若内部含有指向外部运行环境的目录联接／符号链接（如 `node_modules` 联接或测试符号链接），必须在核实后使用清单项的 `unlinkChildReparsePoints: true` 先对子级重解析点本身安全解除链接、再回收外层目录，严禁递归进入外部目标或对根目录本身为重解析点的路径直接删除。清场被拒绝或文件变化时保留现场并报告，不能把测试通过写成清场成功。

日常任务的直接删除例外仅适用于系统 `TEMP` 下本轮独占自建的小型普通脚本、缓存、预览或中间副本子目录，且本任务写入已结束、无历史资料、保留项、外来变化或进程占用，交付内容、待汇报结论和必要核验依据已在正式文件或待发送答复中齐备，后续不再依赖该目录。将 `%TEMP%` 和目标规范化为绝对路径，用带尾部分隔符的路径确认目标严格位于 `%TEMP%\` 下；用 PowerShell 原生属性单次核查 `%TEMP%` 下目标各级子路径及全部成员均无 `ReparsePoint` 且 `LinkType` 为空（零重解析点、零硬链接，无需调用 Win32 API 枚举别名，也不上溯 `%TEMP%` 以上祖先路径）。仅对准确目录执行一次 PowerShell 原生删除并读回确认目标已消失。含任何链接、多用例测试区、混有保留项或历史目录及大型载荷仍使用受控清单；删除前发现占用或文件变化，或执行时遇策略拒绝，立即停手保留现场，不得转调执行工具绕过拒绝。

## 工作流程

### 1. 查明占用

记录目标盘当前容量、可用空间和时间；先做目标盘的占用总览，有 WizTree 时优先用它发现热点，再用范围受限的原生命令调查主要热点及缓存、安装包、旧版本、重复文件和实验结果候选。整盘先查元数据，只对候选深入检查和计算哈希，避免无边界递归或海量输出。

提交清单前，主要热点须已有可清理、需保留或暂时无法判断的结论；未查清项写明具体原因，独立的可查项继续调查。不要每找到几个文件就停下来询问；扫描期间只报进度，不设凑数量、凑容量的指标。用户缩小范围、已有准确清单或要求停止时，沿用该边界，不为满足扫描流程扩大任务。

- 容量读取见 [容量快照](references/windows-and-wiztree.md#read-only-capacity-snapshot)。
- 使用 WizTree 前读 [导出核验](references/windows-and-wiztree.md#wiztree-export-validation)，核验 CSV 实际内容而非只看退出码。大表使用现有 [流式汇总脚本](scripts/Summarize-WizTreeCsv.ps1)，保留 `-Roots`、`-Top` 接口。
- 用户一次指定多个目录并怀疑存在重复资料时，使用 [重复扫描](references/execution-tool.md#duplicate-scan) 跨目录比较。只扫描明确给出的绝对目录，不自动扩展父目录、聊天数据、系统目录或整盘；先按大小筛选，只对候选计算 SHA-256。

### 2. 判断候选

处理具体候选前读 [风险分类](references/risk-classification.md)，保留四类名称：`official-cleanup-only`、`low-risk-after-preapproval`、`confirm-as-a-group`、`protected`。分类本身不增加批准轮次；软件残留需核对安装归属、共享依赖及用户数据，不能凭名称或没有活动进程认定。

以保留副本为删除依据，或涉及个人、科研文件时，先读 [副本与云端核验](references/backup-verification.md)。重复项先核对卷与文件标识、硬链接关系，再验证内容并计算物理可释放空间；同一文件对象的多个路径不算独立副本，不能重复计量。核对大小、SHA-256、必要成员、保留副本可读性、项目版本及备份／同步／占位符语义；同名、同大小或云端列表不足以认定可删。重复扫描按“正式目录／正式文件名、较新修改时间、较浅路径和更完整文件名”给出保留项及理由；扫描只生成冻结清单，不删除。

提交清单前完成适用的归属、活动进程、文件占用及副本核验，把锁定或证据不足项排除或单列；执行前仍须复核。唯一资料和原始实验数据默认保留，不能仅凭“旧”“预实验”等名称判断无用。

普通清理优先处理占用大且确定无用的内容。明确要求稳定释放或解决反复占满时，按 [稳定释放与增长治理](references/risk-classification.md#stable-reclaim-and-recurring-growth) 判断；一次清理不自动扩展为长期配置调整。

### 3. 展示清单

集中展示一份按来源、用途和处理方式分组的可决策清单，每组写明 **位置、数量、逻辑大小、删除依据、处理方式、恢复限制及预计物理释放量**，按盘汇总。展示推荐删除、仅回收及保留／待判断项，避免逐文件堆砌；准确路径和核验依据保存在清单中。副本给出核验结果，可重建缓存说明重建依据，无需额外备份。

- 按内容推荐处置：已核实可重建的缓存、确认无用且不在使用的安装包及有完整独立副本的重复项，可推荐明确范围的永久删除；应用缓存和系统组件仍使用适用的官方清理接口。推荐不等于授权。
- 仍有恢复价值的候选可推荐仅回收；价值不明的唯一资料、原始实验数据保留并单列。仅回收通常不释放原盘空间，预计物理释放量记为零。
- 用户可一次批准全部推荐项或指定保留某些组；同时确认准确范围和处理方式。已明确批准的本批回收条目永久删除包含在同一次授权内，无需先回收后再问；只批准回收时保留，整个回收站仍需授权覆盖全部内容。
- 准确清单获批后，先写只含 `batchId`、`approvedRoots`、`source`、`action` 及适用副本/归档路径的 selection JSON，再用 [清单生成器](references/execution-tool.md#manifest-generation)补齐成员、空目录、时间和哈希。生成器只生成清单，不执行删除，也不能替代批准。重复扫描结果获批后，可一次选择全部推荐组或指定组，由 [重复项转换](references/execution-tool.md#duplicate-selection)生成带 `retainedCopy` 的 selection；待删副本继续走同一生成器与执行器。

### 4. 执行与保护

整份清单获批后连续完成已授权项，不按内部执行批次逐组索取确认；只有新增范围、改变处理方式或无法自行查明的实质问题才需要用户决定。

普通文件或目录的回收、精确永久删除、跨盘归档，优先使用 [通用执行工具](references/execution-tool.md)，不为每批重新拼写删除脚本。默认 `Check` 只读；批准清单固定后使用 `Execute`，中断后先用 `Status` 查看持久阶段，再使用同一清单和状态目录 `Resume`，以 `Verify` 核对实际结果。`Status` 只是阶段诊断，不能替代内容复核或完成验收。单目录体积达数十 GB 时，执行前按 [回收操作](references/windows-and-wiztree.md#recycle-bin-staging) 核对目标盘回收站剩余配额；接近或超限时先将内部超大单文件拆为前一批 `recycle_then_purge`，待前一批执行与核验全部通过后再生成外层目录的后一批冻结清单（提前冻结会因删除子项改变成员数与目录时间而被拒绝）。应用缓存、会话历史、系统组件和卸载仍走对应官方接口，不套用通用文件工具。

超过 1,000 个成员的 `Execute`/`Resume` 会每 5 秒向 stderr 输出一条不含文件路径的 JSON 进度；stdout 仍只保留最终结果。永久删除时，工具只对已重新核验的本批回收站载荷清除 ReadOnly 属性；仍需为被进程锁定、内容变化或归属不明项保留现场。同一物理文件的硬链接只有在全部别名都明确列在同批时才允许处理；别名路径随主项消失后记录 `completionMode=alias` 和 `coveredBy`，旧 journal 保持原样、不迁移或补写。

保护正在进行的工作、源码、用户历史、原始实验数据、唯一归档及活动应用数据；从本地规则和文件系统确认科研根目录。每次操作前复核绝对路径及批准根目录、类型、大小、修改时间、适用的哈希、文件数量、项目与依赖状态、必要副本及恢复方式。

优先安全的后台及官方接口，保留用户窗口和运行任务，不为清理强停应用、重启服务或抢占焦点。文件锁定、归属不明、路径穿越、重解析点异常或内容变化时保留该项，继续独立的已授权项。专项操作前读取：

- **应用历史**：[在线审查与清理](references/windows-and-wiztree.md#application-history-cleanup)，区分扫描、prepare 与 purge，处理忙碌状态及候选刷新。
- **系统组件与软件卸载**：[官方处理方式](references/windows-and-wiztree.md#windows-cleanup-order)；已安装软件使用注册卸载程序，残留按风险参考核验。
- **回收与永久删除**：[回收操作](references/windows-and-wiztree.md#recycle-bin-staging)，使用 Windows 回收接口；按目标盘精确匹配条目并保护其他条目，不能用清空整个回收站替代本批删除。
- **页面文件**：[页面文件检查](references/windows-and-wiztree.md#pagefile-inspection)，作为系统配置处理，保留实时配置、内存提交及崩溃转储判断。

执行状态、清单与执行回执放在系统临时目录中互不嵌套的独立子目录（非同步本地路径）。`Verify` 只复核本批源路径和本批回收条目的完成态，不返回无关回收站条目检查；必须先落盘核对 `Execute`/`Resume` 输出的退出码、`outcome`、逐项状态及 `unrelatedRecycleChanges` 为空，再通过独立 `Verify`，两项均通过并保存必要结果摘要后才清理临时目录，避免丢失 `partial` 异常现场，也不在项目内建 `过程文件/`。

临时清单与状态目录仅在上述回执检查、独立 `Verify` 和必要摘要均完成，且符合全局规则的小型独占 `TEMP` 子目录条件时才直接原生删除；出现 `partial`、拒删或变化现场时保留。

### 5. 核验与交付

核对批准动作的实际结果：回收条目存在、准确永久删除完成或官方清理成功；涉及回收站时按目标盘核对，确认非目标条目未受影响。重新读取可用空间，区分处理字节数与实际释放量，回收暂存不计作释放；后台应用造成的空间差异如实说明。

交还时按全局规范的“交还结果”简短说明：实际释放了多少空间，有没有没做成或跳过的项及原因，仍需的重启或用户操作。清理前后空间及时间、逐项处理量、回收站状态与副本核验记入本次清单，不贴进回复，用户追问哪部分再给哪部分。只读任务交付调查和候选，不报清理成功。

批准批次完成并核验后结束，不等待最终签字，不为凑释放量、弥补失败或追逐零散小文件扩大清理；用户要求停止时停止。
