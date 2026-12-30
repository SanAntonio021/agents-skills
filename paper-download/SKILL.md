---
name: paper-download
license: MIT
description: 获取、复用或导入论文 PDF 到 Zotero，先查已有条目、附件和任务本地资料，只补请求的缺项；归档保留已有阅读内容与外部新增附件，超时先核实原操作。Use when 用户给出题名、DOI、论文 URL、作者主页、论文列表、本地 PDF 或 paper-search 结果，要求下载、保存到 Zotero、整理已有论文或继续机构授权下载。研究问题检索与引用元数据核验用 paper-search；原文技术核对用 paper-review。联网由 web-access 路由；Windows 版机构模块通过 web-access HTTP Broker 复用当前 Edge 会话，负责出版物核验，不自行执行浏览器登录或验证码。
---

# 论文 PDF 获取与入库

## 范围与交付

获取或复用用户请求的论文版本，核验后保存为 Zotero 管理的附件。已知论文下载和本地 PDF 入库使用本技能；筛选论文或寻找论断证据先用 `paper-search`，技术核对用 `paper-review`。只问访问状态时保持只读。

沿用检索交接的题名、稳定标识、已核实来源、资料库、工作区集合、父条目及版本要求；交接 key 及交接或子智能体报告的条目、附件和路径状态，均需用统一命令回读后才能据此下载或新建。已有父条目只补附件，未建条目则查重后建立一次。助手给错 key 且请求论文和同库正确目标均能唯一确认时直接纠正并说明；用户明确指定的 key 或资料库与论文冲突，或候选仍有歧义时先询问。不重复确认已授权的入库和归类。

- Zotero 是默认文献库；未指定资料库时用个人库，不猜当前选中分类。论文沿用 [`zotero-workspace-library`](../zotero-workspace-library/SKILL.md) 确定的工作区集合；同一资料复用条目和附件，不按文章或检索任务复制分类。
- 用户明确只要本地文件时按指定位置交付；要求项目副本时从 Zotero 导出。索引仅在用户要求或有效项目约定需要时维护，不默认创建 `paper_index.md`、引用账本或另一套 PDF 库。
- 阅读复用已有笔记。文献本身的方法、结果、局限及原文位置留在 Zotero；当前文章的引用用途和待核问题留在工作区已有材料，不默认批量重做精读。
- Windows 机构访问只复用用户已有合法权限；浏览器操作统一交给 `web-access`。默认用 `existing` 复用日常 Edge 的登录状态，需要隔离时才选择 `managed`。常规登录、验证和下载由 `web-access` 按任务授权处理，不复制 Profile，不读取或导出学校密码、浏览器密码库、Cookie 或认证令牌；普通登录自动尝试后仍失败、表单不支持，或需要短信、动态口令、刷脸和系统级验证时，保留实际登录页并交给用户，等待回复后续做。

## 目标版本

开始时沿用用户的版本要求。纯本地整理、归类或导入已有文件时，核对身份并如实记录文件版本，不自动扩大为下载或升级任务；只有请求获取或补齐版本时，未指定且论文已正式发表才默认出版社当前正式版。明确只要作者稿、预印本或某个历史版本时，以该版本验收。确认仅有预印本、无正式发表记录时，按预印本任务处理；发表状态未知时继续核实，不推定正式版存在或不存在。

`publication_status` 描述论文是否发表；`version` 描述实际文件，两者不能混用。库内已有作者稿或旧 Early Access，不能满足当前卷期正式版请求。默认目标为正式版时，可保存合法作者稿供阅读，但仍报告“作者稿已保存，正式版待补”；用户明确指定非正式版本时，按请求完成，不强制补另一版本。

## 执行流程

1. **查重与定位**：使用 [zotero-workspace-library](../zotero-workspace-library/SKILL.md) 的 `find/get/collections` 查询条目、附件、阅读内容及集合，`find --request` 可按公共身份规则只读定位。命令内置连接检查，无需先猜地址或凭据。接手 token 或配置故障时先按其“故障交接”核实，不自行翻配置或推定历史原因。交接 key 先读取完整题名、DOI、作者、年份及来源；正确 key 可直接复用，不为重复核验扫描全库。无 key 或稳定标识未命中时用完整题名、作者找候选并读取实际 DOI，再核对本任务已知的本地 PDF。缺 DOI 不等于可以新建，多匹配或未决冲突不能任选。执行层缺失时报告 `dependency_missing_zotero_library`，不恢复独立旧实现。
2. **核实身份与目标**：复用可定位、未变化的已核实信息；缺口交 `paper-search`，未知字段不猜。需要获取或升级已发表论文时，读取出版社当前记录，核对 DOI、卷期页码或文章号和当前版本，再判断已有文件是否满足请求。已有可读目标版本优先复用；库内缺 PDF 而本地已有时，直接核验本地文件并入库，缺父条目不等于缺全文。纯本地整理不触发升级下载。已有附件的冗余检查按下文执行。
3. **发现全文入口**：尚缺目标文件时，按 [全文入口发现](references/publisher-download-playbook.md#全文入口发现) 查找，并执行下面的固定分流，不得在首个出版社链接失败后直接结束：
   - 第一层：核对 DOI/出版社文章页，尝试出版社公开 PDF 或当前已配置、获授权的机构渠道；页面超时、返回 HTML、空响应或 `401/403` 只能记录为该入口失败，不能当成“没有全文”。
   - 第二层：若正式版入口受阻，使用准确 DOI、完整题名和作者继续查 DOI 元数据、OpenAlex/Google Scholar 的所有版本、Unpaywall/CORE/BASE 等开放副本定位，再回到实际托管页面或 PDF；不能只看聚合站摘要。
   - 第三层：继续查作者主页、研究组主页、机构仓储、学科仓储和作者公开平台。取得可读且身份匹配的作者稿、排版稿或预印本时先保存并如实标记实际 `version`，同时保留 `official_status=pending`；只有用户明确只要出版社正式版时才停止非正式版本归档。
   - 每层至少检查一个独立入口；某一入口失败后继续下一个独立入口，直到获得已核验文件，或已记录所有可用渠道及具体阻塞原因。访问机构资源失败时，先核对实际登录态（页面是否显示机构名称或「Access provided by」字样），未登录或登录态已失效时按 `web-access` 重新完成机构登录再重试，不得在未确认登录态的情况下断言机构无订阅。未适配的助手、工具故障或页面访问检查不能当成学校无订阅。
   - 找到并核验目标版本即可停止扩渠道；若只找到其他版本，仍应按用户允许范围归档，并明确正式版是否待补，不能把“作者公开 PDF 已保存”写成“出版社正式版已取得”。
4. **取得并核验 PDF**：先加载 `web-access`，再由其选择和执行具体论文页面及 PDF 的访问与下载；不得在技能外自行使用 HTTP 脚本、curl 或其他下载器试抓出版社入口。Windows 默认在日常 Edge 中新建本任务的后台标签页。“后台”指浏览器后台任务，不等于脱离会话的直接 HTTP 请求。公开、稳定且已确认的静态 PDF 也由 `web-access` 决定是否使用普通下载，不要求所有公开文件启动浏览器。机构模块消费 HTTP Broker 的 `/access` 与 `/download`，不重写浏览器或认证逻辑。搜索与公开元数据按 `web-access` 选择工具。IEEE Xplore 或 Optica 文章需要机构访问时，优先使用本技能的 [公开机构访问模块](scripts/institutional_access/README.md)。下载到本次任务暂存目录，按下文核验文件身份、可读性及版本。
   - **验证页必须接续**：返回 `Please wait`、JavaScript 跳转、`checkjs.cfm`、登录页或 HTML 时，先记录实际响应，再通过 `web-access` 在同一任务浏览器页观察、等待脚本和跳转，并在工具允许范围内完成页面验证；核对页面变化和 PDF 入口后继续下载。不能只记录 `not_pdf` 就结束该入口，也不能反复直抓同一验证地址。真实用户接管、站点明确拒绝或工具限制按 `web-access` 处理，不能承诺所有验证都能自动通过。
   - **超时先查原状态**：工具超时、页面仍加载或出现 `.crdownload` 时，先检查同一任务页面、下载状态及输出文件，再按 `web-access` 的有界等待和重试规则接续。记录发生超时的层次；验证页未完成、传输超时、文件截断、浏览器控制失败及权限拒绝分别报告，不把它们统称超时或学校无订阅。当前入口确有阻塞后继续第 3 步的其他来源。
5. **原生入库与回读**：本地文件通过 [下载归档入口](scripts/zotero_archive.py) 的 `--request` 提交，机构下载使用 `finalize --session --request`；两者调用同一公共身份定位和归档实现。指定 `--required-version` 保留请求版本，`--parent-key-source` 默认 `user`；只有 key 确实来自助手交接时才传 `assistant`。业务入口复核 PDF 身份，助手错 key 仅在同库唯一目标时纠正；输出原 key、采用的 key 和依据，错误条目及其附件、集合、标签、笔记、批注保持原样。用户冲突或无唯一目标返回 `identity_review_required`，先说明差异再询问。原操作未知或仍在运行时查询原编号；只有明确终止且确认零内容写入才可提交纠正后的新请求。`finalize` 在归档与回读通过后才执行既有 `complete`；入库成功而收尾失败时再次运行同一命令，只续做收尾。请求超时保留 operation 编号及有效文件，先 `operation status`，确认原操作结束后才 `operation resume`；不重放或切换 Connector。
6. **版本去重与收尾**：目标版本入库或复用核验成功后，仅按下文核实冗余候选并调用公共 `prune --request` 移入回收站；再次核对保留文件、分类、标签和笔记。公共层复制导入，成功验收后才清理本次自有暂存；失败时保留有效文件和旧附件。按 `web-access` 收尾自有会话和页面，保留用户页面及长期服务。

准确机构登录授权、用户接管、网络重试和宿主拒绝边界统一遵循 [web-access](../web-access/SKILL.md)；站点操作见 [下载参考流程](references/publisher-download-playbook.md#公开机构访问模块)。不读取或导出密码、Cookie、令牌，不通过其他工具重放宿主明确拒绝的动作；独立获准的公开查找可继续。

## 机构访问模块

Windows 机构模块支持 Python 3.10+、Node.js 22+、IEEE Xplore 和 Optica Publishing Group，依赖同仓库的 `web-access`。Python 环境位于 `%LOCALAPPDATA%\PaperDownload\venv`；短生命周期 Broker task token 保存在 Windows 凭据管理器，不是出版社认证令牌。模块只保留出版物识别、身份/PDF/版本验证与既有 CLI，入库使用 `zotero-workspace-library`，请求格式见其接口契约。

机构模块默认调用 `check-deps.mjs --browser edge --mode existing --json`，经 `127.0.0.1:3456` 的 Broker 连接日常 Edge。需要隔离时设置 `PAPER_DOWNLOAD_BROWSER_MODE=managed`，模块会传 `--mode managed` 并使用 `127.0.0.1:3458` 的 Broker。以返回的 `browserMode` 核对实际模式，失败时不自动切换。

机构模块为每个任务新建后台标签页，不扫描或认领用户页面。用户明确要求使用已开页面时，先确认网站主机名或页面标题，再由 `web-access` 筛选并核实页面。收尾只关闭来源可证明为模块创建的页面，不关闭已认领页面；不停止 Broker 或 Edge。模块不自行启动、探测、修复或切换浏览器，不复制 Profile 或登录数据。HTTP `/json/version` 404 不等于 CDP 失败，控制判定和恢复交给 `web-access`。

同一 `--session` 一次只允许一个命令运行；并发调用返回会话占用，不并行操作同一页面。

活动会话先用 `status/resume` 接续取得 PDF。`finalize` 要求原会话已有下载完成阶段、输出路径及文件哈希；把别的本地 PDF 改名不能代替下载完成。本地文件使用 `scripts/zotero_archive.py --request`，不借用未完成的下载会话。只通过 CLI 读取脱敏状态，不打开凭据会话文件。

```powershell
$skillRoot = '<已解析的 paper-download 技能目录>'
$ia = Join-Path $skillRoot 'scripts/institutional_access/run.ps1'
& $ia acquire --session <唯一任务名> --url <文章页> --doi <DOI> --output <新PDF路径>
& $ia status --session <唯一任务名>
# 自动登录走不通且已核实实际登录页时，交给用户并等待回复
& $ia handoff --session <唯一任务名>
& $ia resume --session <唯一任务名> --doi <DOI> --output <新PDF路径>
& $ia finalize --session <唯一任务名> --request <已核实归档请求.json>
# 助手交接 key 时附 --parent-key-source assistant；版本明确时附 --required-version official 等
python -B (Join-Path $skillRoot 'scripts/zotero_archive.py') --request <已核实归档请求.json>
# complete 保留为取消下载等已授权分支的会话收尾接口
```

- `acquire` 返回 `downloaded_identity_verified` 时复用同一 PDF，不再启动第二条机构下载路径。
- 前检要求 `ready:true`、请求的模式与 Edge 身份一致、控制探针通过；`proxy_version_mismatch`、`control_probe_failed`、`task_capacity_reached` 等保留原状态，不改写成学校未登录或无订阅。
- 访问状态通过 `POST /v2/tabs/{targetId}/access` 取得脱敏 `state`、`failureCode`、`handoffRequired`、`interactionRequired`。先核对 Broker 能力；缺接口是环境/版本缺口，不在本模块重建登录、验证码或 CDP 执行路径。
- 常规登录由 Broker 完成：浏览器已自动填充时直接提交；同站点保存多个账号、只弹原生下拉框时，用用户录入的本机凭据在后台标签提交。`credentialStatus` 为 `not_configured`、`account_ambiguous` 时，请用户按 `web-access` 说明一次性录入或指定账号，不等于学校无订阅。机构模块调用 `/access` 时带 `maxSteps`，由 Broker 一次走完 CARSI/Shibboleth 使用条款声明页、属性释放同意页和密码页；同意页只请求身份类别、所属机构或匿名标识且服务方在名单内时后台同意，返回 `attribute_consent_required`（个人属性、名单外服务方或解析不出属性）时交给用户在页面上决定。图形/滑块验证由 `web-access` 页面动作、邮箱验证码由获授权邮件工具按实际能力处理。`interactionRequired` 或兼容状态 `user_login_required`、`publisher_verification` 不自动等于人工接管，也不保证脚本能解决所有验证。
- 先沿出版社正常机构入口进入真正登录页，由 `web-access` 复用 Edge 自动填充、本机凭据或安全录入完成登录。普通机构登录经自动尝试仍失败或需用户验证时，即使 `handoffRequired:false` 也按 `web-access` 主动交接准确登录页，保留在日常 Edge 并说明要做什么，等待回复。handoff 期间禁读、禁截图、禁修改、禁关闭；不调用 `complete` 或删除会话。用户完成后调用 `resume` 核实实际状态，不能把回复当作登录、权限或 PDF 成功证据。工具限制、账号歧义或能力不足单独报告，不冒充强验证；发送消息、申请权限或付款不属于常规登录授权。
- PDF 统一调用 `POST /v2/tabs/{targetId}/download`，提供准确 `url`、有限 `timeoutMs` 和 `maxBytes`，仅允许同源或已确认的出版社 PDF 主机。复核完整二进制、解码后的最终 URL、长度与 SHA-256，再进行身份/版本检查；不保留页内 fetch/Base64 分块或另一套 CDP 下载实现。
- `access_unavailable` 需结合实际页面判断；只有确认当前机构登录有效且存在相应权限拒绝证据，才报告订阅不足。401/403/429/418、挑战和控制失败分别记录，不靠重复登录、改代理、Cookie 或端点绕过。返回 `institutional_access` 但无 PDF 时保留同一任务，报告入口缺口。
- 下载成功仍需按本技能主流程核对文件、DOI、版本、Zotero 附件和回读。正常下载到归档使用 `finalize`，其内部在 Zotero 保存验收后调用 `complete`；会话处于 handoff 时不能直接关闭。
- “需要登录时停下”默认是保留登录页等待用户，不算取消或下载失败；只有明确禁止登录时不发起登录。超过 30 分钟按 `web-access` 新建任务页复用登录态，沿用原 DOI、文章地址、目标版本、输出位置和已核实进度，不重新检索或查重。机构 CLI 先用原会话 `status/resume`；确认过期或会话已回收后，用新会话名重新 `acquire` 同一文章，保留旧页，不打开凭据会话文件。子任务先报告“等待用户登录”及非秘密会话名，由主对话通知用户、收到回复后续做原子任务，不以本轮结束清理现场。
- 已确认本次不再重试的活动任务也应在用户结束该分支后调用 `complete`。handoff 中的任务不能绕过恢复屏障强制关闭；若用户明确取消，保留给用户关闭，或等待任务到期释放。

## PDF 身份与版本核验

- 文件头为 `%PDF-`，文件可读且是对应论文正文，不是登录页、HTML 包装、摘要、封面、补充材料或错误通知。真 PDF 也可能是整期文件，提取单篇时记录原页范围。
- 核对完整题名、作者及发表身份。有印刷 DOI 时核对一致；未印 DOI 不单独判失败，但须串联已核实出版社记录、实际全文入口、题名作者及出版标记。存在身份冲突时保留待核，不自动入库或删除有效旧文件。
- 正式版须与出版社当前排版、卷期页码或文章号及年份对应。当前仅提供已编辑正式 Early Access 时注明尚无卷期版；标有作者版、未完成编辑的文件仍按实际状态处理。双栏外观、DOI、仓储标签、网页 `Full Text` 或 `FULL ACCESS` 均不能单独证明正式 PDF 已取得。
- 作者或机构公开副本可以是正式版，但需同样核验；没有接收证据的发表前稿不能标 `accepted_manuscript`。接收稿、预印本、历史稿和身份已确认但版本未明的文件分别记录，不能一律称正式版。

## 版本选择与去重

仅处理本次触及的论文正文 PDF；补充材料、更正文件、独立笔记和其他附件不进入清理集合。阅读内容保护包括 Zotero 批注、PDF 内嵌批注、附件自身及关联笔记；读取失败按未知保留。

- **同一版本**：优先复用有批注的可读附件，其次有附件笔记的已有附件，再其次已有可读文件，不因下载时间较新替换。多份都有阅读内容或版本等价不明时暂留。无批注、无附件笔记的重复正文可原生移入回收站。
- **确有更新**：目标新版核验并保存后，无阅读内容的旧正文可移入回收站；带批注或笔记的旧版暂留，报告准确新版入口及旧版待迁移原因，不按页码或坐标搬批注。用户请求历史版本时，不据此清理不同版本的现有正文。
- **依据与提交**：同哈希可证明字节相同，不同哈希、同 DOI、文件名或时间不能证明版本更新。结合出版状态、修订说明、正文和图表判断；提交前复核归属、版本及阅读内容。新增批注或文件变化使原清理判断失效时重新检查。

具体候选记录、原生回收站调用和回读要求见 [版本去重执行](references/zotero-storage.md#版本去重执行)。不永久删除、不清空回收站、不直接修改数据库或 storage；入库失败不进入旧版清理。

## 命名与输出

Zotero 管理的文件沿用库内命名设置，不直接重命名 storage 文件。明确导出本地且无项目约定时，使用 `年份-期刊名-标题名.pdf`；年份按正式发表年，仅预印本则用其年份并标版本，期刊或会议名以核实信息为准。清理 Windows 非法文件名字符，长题名可截短，完整身份留在条目中。多版本用 `(official)`、`(accepted-manuscript)`、`(temporary-preprint)`、`(arXiv)` 等最小后缀。重命名仅更新任务引用和明确存在的索引，不修改登录授权记录。

交还时按全局规范的“交还结果”简短说明：目标是否完成、实际保留的版本、Zotero 条目或本地交付入口，以及必要的待补原因。仅元数据、可读网页或下载暂存不能当成 PDF 入库完成。批量结果只报已取得的目标版本、其他可读版本及待补的数量，不能用“每篇都有 PDF”代替版本验收；逐篇明细、工作区集合、去重状态、原生移入回收站数量和暂留理由不贴进回复，用户追问再给。

未取得目标版本时，用一两句说明卡在哪一步和下一步怎么补，已查渠道和各自访问结果的明细用户追问再给；不将“本轮未取得”扩大成“全文不存在”。记录复用的历史证据与本轮实际访问，不把旧错误当今天的实测。返回便于库内搜索的关键词，通常无需展示 storage 路径或让用户记住 key。

沿用以下状态值，不另建状态体系：

- `version`：`official`、`accepted_manuscript`、`preprint`、`temporary_preprint`、`unresolved`。
- `publication_status`：`published`、`preprint_only`、`unknown`。
- `access_status`：`open`、`institutional`、`request-only`、`unresolved`。
- `download_status`：`downloaded`、`pending`、`failed`、`skipped`，只表示相应文件状态。
- `official_status`：`obtained`、`pending`、`not_applicable`；用户指定非正式目标或确认仅有预印本时用 `not_applicable`，不把它解释为论文未正式发表。
- 既有 CLI 命令、业务状态与 `version` 等枚举保持兼容；新增 `failure_code` 保留 Broker 的控制/站点/文件分类，不覆盖旧状态。`not_pdf`、`incomplete`、`identity_mismatch`、`too_large`、`download_timeout` 均不能作为下载或入库成功。
- 受阻时附具体原因：`host_policy`、`environment`、`user_verification`、`institution_permission`、`transport`、`pdf_validation` 或 `zotero_write_unknown`。文件占用属于本地环境；未知写入与已确认失败分开，不把各类阻塞统称为学校登录失败。

技能维护按 `skill-creator`，发布按 `agent-rules`；普通下载不自动修改技能，也不把单机或单一机构验收推广为全部出版社均可用。
