# 通用文件执行工具

供智能体调用；支持 Windows PowerShell 5.1（`powershell.exe`）与 PowerShell 7（`pwsh`），不提供界面、提权、进程终止或通用强删开关。
沿用用户对具体范围和动作的授权，不要求用户抄写哈希或再次批准已明确的步骤。
工具只能检查清单一致性，不能自行证明用户授权，也不能判断材料的业务价值。

## 调用

```powershell
# PowerShell 7 用 pwsh -NoProfile -File；本机仅有 Windows PowerShell 5.1 时用 powershell -NoProfile -ExecutionPolicy Bypass -File
powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/scripts/Invoke-StorageCleanup.ps1 `
  -Mode Check -ManifestPath <absolute-manifest.json>

# 用户已批准清单后执行；状态位置由智能体按本机环境明确选择。
powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/scripts/Invoke-StorageCleanup.ps1 `
  -Mode Execute -ManifestPath <absolute-manifest.json> -StateDirectory <absolute-local-state>

# 中断后只读查看阶段；不重新计算内容哈希。
powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/scripts/Invoke-StorageCleanup.ps1 `
  -Mode Status -ManifestPath <absolute-manifest.json> -StateDirectory <absolute-local-state>
```

`Check` 为默认模式，只读。`Resume` 对账后继续，`Verify` 只读核验，二者使用原清单及原状态目录。`Status` 只读显示 `not_started`、`recycling`、`staged`、`purging`、`completed` 或 `attention`，不替代 `Check`/`Verify`。`recycleMetadataExists` 对应 `$I` 文件，`recyclePayloadExists` 对应 `$R` 载荷；受限进程无法读取时对应字段返回 `null`。阶段按持久 journal 与已知路径状态报告，不会把访问未知误报为“不存在”；回收完成仍要求元数据与载荷证据一致。
标准输出为 JSON，错误为结构化标准错误；退出码 0 表示本次模式检查或处理成功，2 表示有保留/待处理项，1 表示整批受阻。
不要仅根据退出码声称永久删除成功，须读取每项状态和对应处理方式。`Verify` 只复核本批各项源路径与本批 `$I`/`$R` 配对终态，不返回 `unrelatedRecycleChanges`；无关回收站条目审计仅在 `Execute`/`Resume` 输出中计算。执行时必须落盘保存 `Execute`/`Resume` 回执，先核对其退出码为 0、`outcome`、逐项 `completed` 及显式 `unrelatedRecycleChanges: []`，再运行独立 `Verify` 确认 `verified`；任一步未过或字段缺失时保留清单与状态目录。

临时清单与状态目录只有在上述回执检查、独立 `Verify` 和必要摘要均完成，且符合全局规则的小型独占 `TEMP` 子目录条件后才直接原生删除；`partial`、拒删或变化现场继续保留。
`Execute`/`Resume` 的清单超过 1,000 个成员时，每 5 秒向 stderr 输出一条聚合 JSON 进度；不包含文件路径，stdout 仍为单个最终 JSON。

仅含 `recycle` 的旧批次可用 `Resume`/`Verify -ItemIds <id1>,<id2>` 继续准确子集。仍使用原清单、原哈希绑定和原 journal；未选项报告 `deferred`，不操作、不补写其事件，整批结果保持 `partial`、退出码 2。空集、重复或不存在的 ID，以及含永久删除动作的清单均拒绝；不以修改冻结清单来跳过项目。

源路径或任一成员路径达到 248 字符时，仍以原始绝对路径作为批准对象；长路径逐段解析为 Shell 项目标识，不把 `\\?\` 前缀直接交给 Shell。Shell 能准确读回原路径时使用 `ITransferSource.RecycleItem` 明确指定回收站；若只能读回 8.3 短名，则改用原始路径和 `IFileOperation`，不以短名作为恢复路径。超过 32,766 个 UTF-16 字符时保留。必须由隔离集成测试验证长文件、目录和目录内长成员均能回收到正确卷，并核对 `$I` 中的原始恢复路径及 `$R` 全部内容哈希。Shell 未选择回收时逐项回调拒绝删除；显式回收接口必须返回回收站项目；这些保护不能替代恢复入口验收。回收或对账后发生异常立即停批并保留 journal 和现场；接口拒绝或恢复入口不匹配时源内容必须保留或立即停批，不能改走其他删除方法。

状态目录须位于明确确认不参与同步的本地普通目录；与清单源、保留副本和归档位置隔离。
不要使用网盘目录、待删目录或在两个位置之间自动切换状态。清单路径不应落在任何待处理子树内。
工具对已知同步位置作防护，但不能发现所有第三方同步软件；位置确认仍是调用者职责。

<a id="duplicate-scan"></a>
## 重复扫描

用户当次明确给出一个或多个绝对目录后，可跨目录查找内容完全一致的独立副本：

```powershell
# PowerShell 7 用 pwsh -NoProfile -File；Windows PowerShell 5.1 用 powershell -NoProfile -ExecutionPolicy Bypass -File
powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/scripts/Find-StorageCleanupDuplicates.ps1 `
  -Roots <absolute-dir-1>,<absolute-dir-2> `
  [-PreferredRoots <formal-dir>] -OutputPath <absolute-scan.json>
```

扫描只读取元数据和可能重复的候选内容，不删除、不移动。根目录、系统目录、重叠根、重解析点与批外扩展不自动加入；默认忽略空文件，可用 `-MinBytes` 调整大小门槛。先按文件大小分组，只对同大小候选计算 SHA-256；同一物理文件对象的多个硬链接只算一个对象，不算可释放副本。若该对象的任一硬链接别名落在本次扫描目录之外，就把整个对象列为 skipped 并从可释放量中排除，避免把共享数据误报成独立副本。

输出按 `reclaimBytes` 从大到小给出每组 `keepPath`、`keepReason`、`deleteItems`、`sha256`、物理大小、跳过原因及精确 `totalReclaimBytes`。保留优先级为正式目录／正式文件名、较新修改时间、较浅路径和更完整文件名。正式位置可在扫描时用 `-PreferredRoots` 指明。路径清单是冻结报告，确认前可重新扫描，不应手工猜改。

<a id="duplicate-selection"></a>
## 重复项转换

用户看过报告并批准全部推荐组或指定组后，从冻结报告生成 selection：

```powershell
# PowerShell 7 用 pwsh -NoProfile -File；Windows PowerShell 5.1 用 powershell -NoProfile -ExecutionPolicy Bypass -File
powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/scripts/New-StorageCleanupDuplicateSelection.ps1 `
  -ScanPath <absolute-scan.json> -OutputPath <absolute-selection.json> `
  [-GroupIds duplicate-001,duplicate-002]
```

不传 `GroupIds` 表示选择报告中的全部推荐组。生成器为每个待删副本填写 `action: "recycle_then_purge"` 和已验证的 `retainedCopy`；随后仍须经过 [清单生成器](#manifest-generation) 冻结哈希、时间、成员和根目录，并走 `Check → Execute → Resume → Verify`。扫描与 selection 都只准备证据，不能替代用户批准或执行核验。

<a id="manifest-generation"></a>
## 清单生成

用户批准准确候选后，先写一个小型 selection JSON，再生成含哈希的 manifest：

```powershell
# PowerShell 7 用 pwsh -NoProfile -File；Windows PowerShell 5.1 用 powershell -NoProfile -ExecutionPolicy Bypass -File
powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/scripts/New-StorageCleanupManifest.ps1 `
  -SelectionPath <absolute-selection.json> -OutputPath <absolute-manifest.json>
```

```json
{
  "schemaVersion": 1,
  "batchId": "example-batch",
  "approvedRoots": ["C:\\ExampleSource"],
  "items": [
    {"source": "C:\\ExampleSource\\old-export.bin", "action": "recycle_then_purge"},
    {"source": "C:\\ExampleSource\\sandbox-with-junction", "action": "recycle",
     "unlinkChildReparsePoints": true},
    {"source": "C:\\ExampleSource\\cache", "action": "archive_then_purge",
     "archiveDestination": "D:\\ExampleArchive\\cache"},
    {"source": "C:\\ExampleSource\\covered.bin", "action": "recycle",
     "retainedCopy": "D:\\VerifiedCopy\\covered.bin"}
  ]
}
```

生成器只生成清单，不执行 Check、回收、归档或删除。它生成稳定 ID、完整成员、空目录、大小、UTC 时间和 SHA-256；默认拒绝未知字段、通配符、范围外或系统路径、重解析点、父子重叠目标和已存在的输出文件。当目录候选仅用于 `recycle` 或 `recycle_then_purge`，且已确认内部含有需要安全解绑的子级目录联接／符号链接（如旧构建沙箱内的 `node_modules` 联接或测试符号链接）时，可在该条目显式设置 `"unlinkChildReparsePoints": true`：生成器不进入子级重解析点，只将其相对路径与类型冻结到 `reparseMembers`；`Execute`/`Resume` 先逐个解除这些子级链接本身（保护外部真实目标不被进入或修改）并写入日志，再回收外层目录；源目录本身或其祖先为重解析点时仍一律拒绝。硬链接只有在同一物理对象的全部别名都明确列在同批时才允许生成；发现批外别名就拒绝整批，不静默扩大删除范围。`archive_then_purge` 必须且只能提供 `archiveDestination`；它不能同时声明 `retainedCopy`。单目录候选超出目标卷回收站剩余配额、需先拆出内部超大单文件作为前一批 `recycle_then_purge` 时，后一批外层目录的 selection 与冻结 manifest 须待前一批执行与核验全部通过后再生成，避免删除子项改变父目录成员数与时间戳而触发 `Assert-SCContent` 拒绝；含保留项的共享父目录不得整体放入 `approvedRoots`，应将具体待删子项路径逐一列为 `approvedRoots`。

## 清单 v1

UTF-8 JSON，`schemaVersion: 1`，稳定 `batchId`，`approvedRoots` 为获准处理的绝对根目录，`items` 为准确条目。
以下仅为结构示例，路径、时间和哈希须由实际只读盘点产生，不能直接执行示例：

```json
{
  "schemaVersion": 1,
  "batchId": "example-batch",
  "approvedRoots": ["C:\\ExampleSource"],
  "items": [{
    "id": "export-01",
    "source": "C:\\ExampleSource\\old-export.bin",
    "kind": "file",
    "action": "archive_then_purge",
    "bytes": 1024,
    "lastWriteTimeUtc": "2026-01-01T00:00:00.0000000Z",
    "sha256": "<64 hexadecimal characters from the source>",
    "archiveDestination": "D:\\ExampleArchive\\old-export.bin"
  }]
}
```

动作：

- `recycle`：移入系统回收站并核验，保留条目，不把处理字节当作已释放空间。
- `recycle_then_purge`：同一授权覆盖回收和永久删除本批准确条目。
- `archive_then_purge`：归档完整核验后，回收源并永久删除本批对应条目；归档目的地必须明确。

每个文件必须记录大小、UTC 修改时间、SHA-256。删除依据是独立副本时，还需 `retainedCopy`；工具对照源清单验证副本可读、内容一致并独立于源。
目录使用 `kind: "directory"`，`bytes` 为所有成员文件大小之和；`members` 必须列出每个后代，包括空目录：

```json
[
  {"relativePath":"data", "kind":"directory", "bytes":0,
   "lastWriteTimeUtc":"2026-01-01T00:00:00.0000000Z"},
  {"relativePath":"data\\result.bin", "kind":"file", "bytes":1024,
   "lastWriteTimeUtc":"2026-01-01T00:00:00.0000000Z", "sha256":"<SHA-256>"}
]
```

清单不得包含通配符、替代数据流、重复或父子重叠目标。目录盘点和哈希计算时不跟随链接、不下载占位文件。
使用完整盘符路径；首版保守拒绝短文件名别名、网络路径、系统维护目录和安装目录。硬链接的全部别名须在本批明确成员中，否则拒绝生成或保留该项。
只读 `Check` 通过不表示批准：将准确范围、方式、恢复限制和物理释放估计展示给用户；批准后冻结清单原始字节。
SHA-256 绑定的是清单原始字节，重排 JSON 或改空白也会改变批次；不得为了通过续作而修改旧状态哈希。

## 续作与结果解释

状态保存动作前意图和动作完成后的核验结果。回收站配对、归档归属和已清除项均从同一批次证据恢复，不能仅凭源文件消失判成功。
归档冲突不覆盖；仅属于本批且核验一致的中间产物允许继续。日志持久化失败停止后续破坏动作；日志损坏或证据不足保留现场并报告，不手工补写“已完成”。

`Resume` 不重新扫描扩大范围，不重写清单，不重跑整批临时脚本。变化、占用、权限不足或未知重解析点只保留相关项；无法可靠记账或清单不匹配则整批停止。
永久删除时，工具仅对本批已经重新核验的回收站载荷清除 ReadOnly 属性；源文件、普通执行前文件和被进程锁定的文件不受影响。锁定、权限或内容变化仍保留现场。
永久删除前必须准确识别当前卷、SID 下本批产生的回收记录与负载，歧义不能按“最近一条”猜测。
部分永久删除必须对账，不能清空全站作为补救。其他用户或任务的回收站变化与本批变化分开报告。

硬链接按实际文件对象去重；只删除其中部分别名通常不释放数据空间。同一批内全部别名明确列出时，主项完成后，随主项消失的别名项可记为 `status: "completed"`，并附 `completionMode: "alias"` 与按主项顺序排列的 `coveredBy` 数组。部分覆盖、覆盖主项失败或动作不同、别名原路径重新出现时仍为 `needs-attention`。该扩展只用于新执行；旧 journal 保持原字节、不补写也不迁移。
报告分别展示处理逻辑字节、预计可释放字节及每盘实际变化；后台活动会改变实测值。
预计释放量按源文件对象计算，不包含归档目的盘新增占用；跨盘净变化须同时查看源盘和目的盘。断点续作时，逻辑处理量只反映本次重新检查的源，最终完成范围以逐项结果为准。
首次使用新机器或回收站格式不支持时，先在隔离样本确认，不能拿用户资料试探。

<a id="temporary-test-cleanup"></a>
## 临时测试清场

清场沿用任务授权，只处理本轮产生且确认可丢弃的临时样本，不把父目录下的已有内容算入。创建样本时记录准确绝对路径和归属，使用独立随机子目录；验收摘要、必要输出、清单和状态放在待清场子树之外。保留证据不等于保留全部样本，也不扩大到用户资料、源码、运行副本或其他测试。

已有测试程序优先使用自身的清场入口并读取实际清场结果；不要在程序结束后再递归删除它的父目录。本节覆盖的额外隔离试验样本使用上面的 selection → manifest → `Check` → `Execute` → `Verify`（Windows PowerShell 5.1 与 PowerShell 7 均可直接运行），不为每次测试生成另一套删除实现。日常小型、独占自建的 `TEMP` 临时子目录按全局规则判断是否符合直接原生删除条件，不纳入本节的额外试验样本清场流程。下面关于保存摘要、分开调用、读回结果和被拒即停的要求始终适用。

1. **固定范围和动作。** 对照本轮创建记录，核对完整路径、成员及需要保留的证据。仅回收使用 `recycle`；明确可丢弃且授权涵盖永久清场的本轮样本使用 `recycle_then_purge`。普通用户清理的确认边界不变，也不为已有准确授权重复询问。
2. **分开检查和执行。** 先保存成功或失败摘要，再生成不可变清单并只读 `Check`。检查、清场和 Git／发布使用独立调用，便于定位哪一步执行过；不把临时目录遍历、递归强删和提交混在一条长命令中。根路径与成员防护继续适用，不能用关闭检查或扩大批准根来处理未获批重解析点、批外硬链接或内容变化。
3. **按实际结果收口。** 先保存并检查 `Execute`/`Resume` 回执（确认退出码为 0、各项 `completed` 且显式 `unrelatedRecycleChanges` 为空，确保其他回收条未受影响），再使用原清单和状态运行独立 `Verify` 核对源和本批回收条终态，确认旁边的保留文件完好。新增或修改的成员保留，不能为了清场重建清单把它们自动纳入；源消失、测试通过或退出码为零均不能单独证明永久清场完成。仅回收说明仍可恢复，不报对应空间已释放。
4. **拒绝时停止原动作。** 平台返回策略拒绝时，保存原始错误、准确剩余路径及已执行阶段；没有具体原因就写原因未知，不归因为某个关键词。不得把同一拒绝动作包装成调用本工具、另一个 Shell／API 或提权后重试，也不修改审批策略。继续独立的只读检查和交付，给出只针对残留样本的最短手动处理步骤，操作后读回结果。

新机器先用隔离小样本验证可用接口，不能以真实用户数据或刚被拒绝的对象试探策略。此流程减少临时清场的范围和记账歧义，不保证平台审批放行；清场完成、部分保留、策略拒绝分别报告。

## 验收

使用 `tests/Test-StorageCleanup.ps1` 创建的隔离样本运行测试；不调用真实业务清单做验收。
运行 `powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/tests/Test-StorageCleanup.ps1`（或 `pwsh -NoProfile -File ...`）；跨卷测试另传 `-CrossVolumeRoot <existing-local-directory-on-another-drive>`。
大日志性能基准另传 `-LargeBenchmark`；它使用 100,000 条模拟记录和 20,000 次查找，不写入状态或回收站。
测试自行在给定根下创建随机命名的样本子目录，不将根目录作为清理目标。测试结束时，无论通过还是失败，都会先输出必要摘要，再删除本轮 sandbox 和可精确配对的回收站条目；无法证明归属或已无配对载荷的条目保持不动，不清空系统回收站。清理失败或仍有残留时以非零退出码报告。
保持已有 WizTree 汇总和应用官方清理能力；本工具首版不替代系统维护、卸载、数据库整理或云端备份核验。
