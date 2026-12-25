# 调用方法

所有命令路径以实际安装的技能目录为准。请求、raw 快照、临时结果放在系统临时目录并在回读验收后删除，不在项目内建 `过程文件/`，也不要存入公开技能源码。
需要 Python 3、已认证的 `lark-cli`，浏览器编辑还需要 `web-access` 前检返回的 protocol v2 Proxy。

## 读取与创建

先运行 `lark-cli whiteboard +export --help` 和 `lark-cli whiteboard +update --help` 核对当前 CLI。CLI 输入和输出路径受当前 cwd、账户默认临时目录或账户 `files` 目录限制；若宿主把系统 `TEMP` 重定向到隔离路径并被 `lark-cli` 文件访问白名单拒绝（Windows 上常见于非用户默认 `AppData\Local\Temp` 的临时目录），改在账户默认系统临时目录下建立任务独立子目录读写中转文件，任务验收完成后删除并读回确认。

```text
lark-cli whiteboard +export --whiteboard-token <board> --output-type raw --output before.json --as user
lark-cli whiteboard +export --whiteboard-token <board> --output-type preview --output preview.jpg --as user
```

### CLI 导出与写入边界

RAW 需要作为后续输入时，使用 `--output <file>` 保存。直接输出到终端的 JSON 带有 `{ok, identity, data}` 包装，不能直接作为 `+update --source` 的内容。预览文件扩展名由接口实际返回的 `Content-Type` 决定，后续查看以返回的实际路径为准。

两个命令的 `--overwrite` 含义不同：`+export --overwrite` 只覆盖已有本地导出文件；`+update --overwrite` 会先删除画板全部现有内容再写入，需要用户明确授权整板覆盖。`+update` 省略该参数时是追加，不是按已有对象 ID 更新；局部编辑仍使用下方原生编辑入口。

每次 CLI `+update` 写入在首次提交前生成并保存一个至少 10 字符的 `--idempotent-token`。结果不明时先回读核实，不自动重试；确认需要重试同一次逻辑写入时复用原 token，不能重新生成。幂等 token 不替代写后回读和预览验收。

新画板由 `lark-doc` 插入 `<whiteboard type="blank"></whiteboard>`，从返回结果取得文档 URL/token、画板 token 和 block ID。一张语义完整的系统图使用一个独立画板。

### 图内容清单

写入前先建立图内容清单。它是普通的 JSON，不是另一种画板格式；保存模块、文字、端口、连线、标签和分组，既是写入输入，也是回读验收依据。临时放在系统临时目录，回读验收完成后删除（用户要求保留本地源时放入项目正式位置）。

```json
{
  "diagram": {"title": "发射中频滤波与标定换接"},
  "nodes": [
    {"id": "src", "type": "shape", "shape": "ellipse", "x": 40, "y": 60, "width": 150, "height": 78,
     "text": "IF 信号源\n2.4 GHz", "ports": [{"id": "out", "side": "right", "offset": 0.5}]},
    {"id": "bpf", "type": "shape", "shape": "parallelogram", "x": 350, "y": 60, "width": 155, "height": 78,
     "text": "BPF 2.3–2.5 GHz"},
    {"id": "analyzer", "type": "shape", "shape": "rect", "x": 350, "y": 205, "width": 155, "height": 78,
     "text": "频谱仪"}
  ],
  "groups": [{"id": "tx", "label": "发射中频", "members": ["src", "bpf"]}],
  "connections": [
    {"id": "c1", "start_id": "src", "end_id": "bpf", "start_anchor": {"side": "right"},
     "end_anchor": {"side": "left"}, "label": "正常：2.4 GHz", "shape": "straight",
     "start_arrow": "none", "end_arrow": "line_arrow"},
    {"id": "c2", "start_id": "src", "end_id": "analyzer", "start_anchor": {"side": "bottom"},
     "end_anchor": {"side": "left"}, "label": "断开滤波器后换接", "shape": "straight",
     "border_style": "dash", "start_arrow": "none", "end_arrow": "line_arrow"}
  ]
}
```

编译：

```text
python <skill>/scripts/native_nodes.py --input diagram.json --output native.json
```

支持的原生对象：

| 对象 | `shape` / `type` | 说明 |
|---|---|---|
| 矩形 | `rect` | 设备、处理模块 |
| 圆角矩形 | `round_rect` | 关键设备或外部单元 |
| 椭圆 | `ellipse` | 信号源、本振、测量源 |
| 菱形 | `diamond` | 判断、选择或条件 |
| 平行四边形 | `parallelogram` | 滤波器、参数或数据 |
| 独立文本 | `type: "text"` | 参考面、备注、图例 |
| 绑定连线 | `connections` | 必须有 `start_id`、`end_id`，可选锚点、线型、粗细、箭头和标签 |

样式字段可在清单里直接声明：形状与独立文本支持 `font_size`、`text_color`、`font_weight`（`regular`/`bold`）、`horizontal_align`（`left`/`center`/`right`）、`vertical_align`（`top`/`mid`/`bottom`）及 `italic`/`underline`/`line_through`；形状支持 `fill_color`、`border_color`、`border_style`、`border_width`（`extra_narrow`/`narrow`/`medium`/`bold`）以及 0–100 的 `fill_opacity`/`border_opacity`；连线支持 `border_color`、`border_style`、`border_width` 和 0–100 的 `border_opacity`。注意 `whiteboard.py --append-raw` 追加新对象时仍要求不透明（`100`）；另外，粗线（`bold`）配 `triangle_arrow` 会渲染出偏大的实心箭头，标尺类双箭头优先用 `medium` 配 `line_arrow` 或 `narrow` 配 `triangle_arrow`。

`ports` 和 `groups` 是清单语义，不是 RAW 对象。`ports` 可在清单中记录模块端口；RAW 中仍是连线两端的 `start_object` / `end_object`。`groups` 表示预期分区或编辑组合，真正形成原生组合必须通过已验证的 `group` 编辑操作。不要伪造 `type: "group"` 的 RAW 节点。

旧的 `shapes` / `connectors` 输入仍可编译，以兼容已有调用；新增图优先使用上面的 `nodes` / `connections` 清单。普通模块的文字写在形状节点的顶层 `text`，不要用独立文本框覆盖已有文字。每次新图使用未占用的 ID，不能把示例 ID 复制到已有画板。

两种输入的 `z_index` 均表示层序优先级，须为非负整数。形状和独立文本默认 `1`，连线默认 `2`。编译器按优先级升序排列，同层保留各列表的输入顺序，节点列表在连线列表之前，再为全部对象生成互不重复的连续层号 `0..N-1`。背景框可设为 `0`，多层背景按外框、内框的顺序提高优先级。不要绕过编译器把重复层号直接写入 RAW，服务端可能把背景框重排到最顶层并遮住模块。追加到已有画板时，`whiteboard.py` 仍按旧根节点的最大层号，把整批新对象依次排在其后。

### 高度受限的圆角标签

圆角矩形的上下内边距会挤占单行文字的空间。布局允许时优先加高标签，保留形状内的文字。只有高度固定且预览或同规格样例显示会裁字时，才将底框和文字分开。

- **新建标签。** 将 `round_rect` 的 `text` 留空，在更高的 `z_index` 放一个原生 `type: "text"` 节点。文本框与底框共用中心，宽高要能放下完整一行。设 `horizontal_align: "center"` 和 `vertical_align: "mid"`，保留原字号、字色和强调样式。移动时同时移动两者。
- **修复已有标签。** 先核对文字归属。已有独立文本时直接调整它，不重复追加。若文字仍在形状内，保留底框 ID、位置和样式，先按原文和样式编译好独立文本，再用 `{"kind":"text","id":"<底框 ID>","text":""}` 只清空该形状的文字。确认已保存且仍缺少该文本后，另用 `operations: []` 的请求执行 `whiteboard.py --append-raw`，只追加缺少的文本。不得清空独立文本或覆盖整板。连线标签仍用原连线的 `caption` 修改。
- **验收。** 从 RAW 核对每个标签只有一份文字，文字位于底框上层且居中。用 `+export --output-type preview` 打开最新预览，逐个检查字顶和字底完整、单行显示、没有重叠。预览仍是旧图时只重取预览。

### 新画板写入

```text
python <skill>/scripts/native_nodes.py --input diagram.json --output native.json
lark-cli whiteboard +update --whiteboard-token <board> --input_format raw --source @native.json --idempotent-token <10+字符唯一串> --as user
```

写入成功后导出 RAW 和预览：

```text
lark-cli whiteboard +export --whiteboard-token <board> --output-type raw --output after.json --as user
lark-cli whiteboard +export --whiteboard-token <board> --output-type preview --output preview.jpg --as user
```

刚执行完 `+update`（尤其是 `--overwrite` 整板覆盖）就立即导出 RAW 或预览时，飞书服务端可能暂时返回错误码 `2890007`（画板尚未就绪）。此时保留写入回执，等几秒后只读重试 `+export`，禁止据此重发 `+update` 或重新覆盖。持续无法导出时保留当前结果并报告尚未完成验收。

预览导出成功也可能仍是上一版缓存图。若预览内容或字节数与覆盖前相同，或与最新 RAW 不符，先等待几秒再只读导出。字节数仅作缓存线索，最终须核对实际图像与最新 RAW 一致，不能把旧预览当成终稿。

按清单核对对象身份和数量、形状文字、连线两端 ID、锚点、箭头、标签和层序；再实际查看预览中的模块文字、端口、频率、标签遮挡和支路含义。不能用“编译成功”或“CLI 返回成功”代替这两步。

已有画板追加时，CLI 不能在同一批次里引用旧形状。先追加新形状，再在重新加载的原生编辑器中用 `connect` 添加绑定线，或用 `reconnect` 改接已有连线。已有画板覆盖必须明确授权，不能作为局部写入失败后的替代方案。

### 已有画板整图重画

用户明确同意整板覆盖后才用（例如一次需要批量改写或调宽几十个以上对象、逐块局部编辑耗时过长，且无须保留旧对象 ID、评论或分组的场景；不得用作局部编辑失败的兜底）。覆盖会让旧对象的 ID 全部作废，按下面的顺序做：

1. **留底。** 导出当前 RAW 和预览并保存；与上次已知状态不一致时先停下核对，不覆盖别人刚改过的图。
2. **写清单。** 保留不变的文字由程序从刚导出的 RAW 里读取后写入清单，不重新打字，以免 `−`、`→` 等字符被换成外形相近的另一个。新写的文字在汇报时单独列出。
3. **选连线。** 写入载荷里折线的拐点为空，走向由服务端决定。只用[兼容性记录](compatibility.md)里已记录走向的端点组合，并在写入前按该走向算出每条线的路径，检查它不穿过其他模块、线上文字不压住模块或拐点。需要未记录的组合时，改用直线、调整模块位置或锚点，或先在隔离画板上试出走向。
4. **预演后只写一次。** 先加 `--dry-run` 运行同一条命令，确认只有一次写入、对象数与编译结果一致，再导出确认画板未变。幂等标识在正式提交前存盘，正式写入只提交一次：

   ```text
   lark-cli whiteboard +update --whiteboard-token <board> --input_format raw --source @native.json --overwrite --idempotent-token <10+字符唯一串> --as user
   ```

5. **读回和看图。** 按新画板写入后的各项要求核对 RAW 和预览，遇到 `2890007` 或旧预览缓存时等待后只读重试。还要把读回的折线拐点与第 3 步算出的路径比较，再实际查看预览。

走向与预期不符时，用当前编辑器版本已放行的局部操作（如 `move`、`anchors`，`path` 以白名单为准）修正，不为此再次整板覆盖。要退回上一版时依据留底的 RAW 重建，并以当时画板的最新状态为准。

## 后台编辑请求

```json
{
  "document_url":"https://<tenant>.feishu.cn/docx/<document>",
  "whiteboard_token":"<board>",
  "operations":[
    {"kind":"text","id":"<shape-id>","text":"本振信号源\n10 GHz"},
    {"kind":"font","id":"<shape-id>","font_size":24},
    {"kind":"move","ids":["<shape-id>"],"dx":0,"dy":80}
  ]
}
```

```text
python -B <skill>/scripts/whiteboard.py --request request.json --output-dir <new-evidence-directory> --proxy-url <proxyUrl>
```

`--output-dir` 必须是尚不存在的新目录，不要预先创建；目录已存在时脚本在写入前报 `FileExistsError`，结果为 `not_written`，换一个新名字重跑即可。

从已安装运行副本调用脚本时使用 `python -B`（避免生成 `__pycache__` 影响运行副本核验）。在单条命令结束即回收子进程树的宿主终端中，将 `web-access` 的 `check-deps.mjs` 前检与 `whiteboard.py` 放在同一脚本或命令进程内连续执行（或按 `web-access` 生命周期说明通过常驻后台进程保活 Proxy），避免前检命令退出后 Proxy 断开导致连接失败。

`operations: []` 用于只读检查。每次运行创建独立后台标签，任务凭据只在内存中，正常完成后关闭自有标签。
请求明确指定文档和画板，不支持模糊搜索目标或自动迁移独立文本框。`document_url` 支持同源的 `/docx/` 与 `/wiki/`；可选 `docx_token` 用于追加已知文档身份约束，不能替代 CLI fetch 核验。runner 每次打开或重开页面都读取请求和实际路由，核对两者对应同一 Docx、唯一目标画板及准确 `block_id`；结果的 `document_routes` 保留这些核验。
打开画板前静态预检整批操作名称、参数、有限数值、对象列表和删除撤销顺序。末步不合法时，前面各步也不提交。每步提交前再次执行 `inspect`，核对文档身份、对象类型、绑定、锁定成员和实际原生选择。先加标签再改格式等依赖关系按当时状态检查。仅调用当前指纹对应的已验证版本与操作。白名单不符时在写前拒绝，不自动接受新指纹或放宽白名单。新版锚点操作须先完成正式写入、保存、回读与重开验收，才可加入该版本白名单。

后台页资源未就绪时，用一次后台截图推动首帧渲染，再继续等待，不激活窗口。嵌入预览的 `canEdit=false` 不能代替最终权限核验。资源就绪后，待唯一可见的 `docs-mode-switch` 按钮完成水合（非 SSR 占位）且文字（或窄窗口下的 `textContent`）为中文“编辑”或英文“Editing”时，后台点击并选择唯一可见、文字为“编辑 可编辑文档”或“Editing Edit document directly”的菜单项。按钮仍在占位水合，或菜单尚未渲染／位于视口外时，最多各补一次后台截图后继续读取。菜单点击传输超时，在剩余期限内只读核查一次当前状态，不重放点击。按钮缺失或歧义时保留一次原生进入及权限核验，无权限或状态无法确认时停止写入。原生进入只调用一次，随后可在剩余时间内短暂轮询确认实际模式与权限。加载、截图、模式切换与原生进入共用 `--timeout` 配置的同一截止时间。

编辑入口失败时，结果中的 `editor_entry` 按顺序记录文档模式控件识别、菜单选择和原生编辑器权限状态，便于区分入口未切换与实际权限拒绝。日志也记录各观察节点的累计耗时及相邻节点间隔。

| kind | 参数 |
|---|---|
| text | id, text（形状自身文字或独立文本框；独立文本框仅接受非空字符串，原生清空会删除节点，入口写前拒绝） |
| font | id 或 ids 二选一，加 font_size；一次把多个对象改成同一字号。编辑器版本 `73a62bde` 下仅接受 4～999 的整数字号（非整数字号写前拒绝） |
| resize | id, width, height |
| move | ids, dx, dy |
| arrow | id, start/end；取值见下方箭头列表 |
| caption | id, text；无标签时新增，单标签时改写；空字符串清空并移除标签。支持多行，改写保留位置与格式 |
| caption_position | id；position 为 0～1 沿线比例；placement 为 on_line / above_line / below_line；至少提供一个，另一个保持原值 |
| caption_format | id；font_size 为 4～999；width 为不小于 10 的文字框宽度，自动换行；auto_width:true 恢复自动宽度。至少指定一项，width 与 auto_width 互斥，未指定的格式保持 |
| line_type | id, shape 为 straight / polyline / curve / right_angled_polyline |
| path | id, points；画布绝对坐标的中间点数组。折线为拐点，曲线须两端已绑定且恰好两个控制点；直线无拐点，正交线各段须水平或垂直 |
| curve_point | id, point 为画布 `{x,y}`；mode 可选 segment / turning，index 为从 0 开始的手柄下标。segment 拖动曲线段中点新增经过点，turning 移动已有经过点；默认有经过点则移动，否则新增，index 默认为 0 |
| style | id, style；border_color / fill_color / text_color 为 #RRGGBB，border_style 为 solid / dash / dot，border_width 为 extra_narrow / narrow / medium / bold；只更改提供的字段 |
| anchors | id 为双端绑定的直线；start/end 可分别指定 `{snap_to:"bottom",position:{x:0.5,y:1}}`。锚点与对应端点几何在同一事务更新；未指定端点及绑定 ID 保持不变。折线、曲线和已有端点几何不匹配的线写前拒绝 |
| reconnect | id 为连线，start_id / end_id 可单独或同时指定；已有绑定保留原端锚点，首次绑定采用起点右侧中点、终点左侧中点 |
| connect | start_id/end_id 为两端形状；template_id 可选。省略时使用默认实线箭头，新 ID 由保存回读取得 |
| group | ids；返回新增 group ID，再据其发起后续操作 |
| ungroup | id 为 group |
| align_left / align_right / align_horizontal_center | ids，至少两个形状；左边缘、右边缘、水平中线对齐 |
| align_top / align_bottom / align_vertical_center | ids，至少两个形状；上边缘、下边缘、垂直中线对齐 |
| distribute_horizontal / distribute_vertical | ids，至少三个形状；水平或垂直等距 |
| bring_to_front / send_to_back | ids；置顶或置底，可指定多个对象 |
| bring_forward / send_backward | ids；上移一层或下移一层，可指定多个对象 |
| delete | ids 为选择对象；delete_ids 为预期消失的全部 ID，包含子对象及关联线 |
| undo | 仅放在同一次请求中的 delete 后一步；撤销该删除。编辑器版本 `73a62bde` 下仅当该删除恰好移除一个形状或一条连线时可用；移除多个对象（含级联绑定线）或独立文本的删除后紧接撤销，在选择和写入前拒绝 |

对齐按原生 `getBounds()` 外框执行，高度不同的模块用垂直居中才会让中线对齐；顶对齐只对齐上边缘。等距按整个选择范围与原生实际顺序计算间距。
层序命令按服务端规则重排 `z_index`；未请求对象之间的相对层序保持不变，几何、文字、样式和绑定都不改。

批量改字号只改字号，不改框的尺寸。字号调大后，框太小的模块文字会被裁掉；需要更大字号时先改尺寸再改字号，并查看预览确认文字完整。

独立旋转模块的排列使用原生 `getBounds()` 外框，顶对齐核对可见顶部，水平等距按整个选择范围、各外框宽度与原生实际选择顺序核对。坐标可以不相同，外框必须满足排列要求。`arrangement_bounds` 是内部读数，不替换组合的 `object_bounds`；步骤中的 `arrangement_evidence` 和 `arrangement_reopened_bounds` 保存前后与重开核验依据。缺少边界或边界在提交前改变时拒绝写入。

组合 ID 由编辑器分配，禁止预猜。需要组合后移动时，先完成组合调用并读取新 ID，再发下一次请求。
新建组合明确选择的连线，其所有已绑定端点也必须在同一步选择集合内；单端绑定检查其已绑定一端，双游离线仍可组合。原生Group会排除跨选择边界的线，写前检查据实拦截，不能以服务端创建了部分成员组合当作原请求完成。
独立文字保留文本框身份，可以改字、字号、字色、移动和尺寸；不自动迁入形状。连线不支持填充色；没有标签时须先添加标签才能改标签字色。
已有一层组合的成员可以沿用 text / font / style / caption / caption_format / caption_position / arrow / line_type / path / curve_point / move / resize，直接提供成员 ID。未改成员的世界位置、属性及成员关系保持；父组只有经过成员几何核验的包围框变化可放行。移动组合时逐个核对成员的世界坐标位移。新增、改接、锚点调整及移动、尺寸或排列影响到的绑定线，独立计算实际附着点，在保存和重开后逐一核对。同一步不能把组合及成员同时加入 ids，不能在组内增加或删除成员；旋转组或含旋转成员的组、复杂嵌套先拒绝写入。锚点刷新仍限两端均绑定的线，并在任何事务前核对实际需要临时移动的端点和关联锁定对象。
独立文字改字或字号时，原生编辑器可能按内容调整高度；验收仅对此放行目标文本框高度，仍保护原点、宽度、其他格式和无关对象。尺寸操作使用固定尺寸并核对指定宽高。

箭头取值：`none`、`line_arrow`、`triangle_arrow`、`empty_triangle_arrow`、`circle_arrow`、`empty_circle_arrow`、`diamond_arrow`、`empty_diamond_arrow`、`single_arrow`、`multi_arrow`、`exact_single_arrow`、`zero_or_single_arrow`、`single_or_multi_arrow`、`zero_or_multi_arrow`、`x_arrow`。

箭头文字属于连线。读出目标连线当前标签后，用 `caption` 改写，不能另加独立文本框盖住旧字。
需要避让时先按沿线比例移动，如 `{"kind":"caption_position","id":"<line-id>","position":0.75}`；改字与移位分别验收。
需上下避让时加 `"placement":"above_line"` 或 `"placement":"below_line"`。这对应原生线上、上方、下方三种模式；人工拖动将鼠标落点投到线上，再按距离与方向选模式，不把文字固定在鼠标的任意线外坐标。绝对标签坐标入口因此拒绝。
文字和位置编辑限单标签，一个标签内可写多行或多个段落。多标签指多个独立文字块：raw 可导入这种数据，但当前原生加载器只暴露首项；遇这种画板只读 raw，拒绝写入，避免隐含文字被删除。
清空会按原生编辑器语义移除标签；之后重新添加采用编辑器默认样式和中间位置，不承诺保留被删标签的格式。

需要调整长标签时，例如 `{"kind":"caption_format","id":"<line-id>","font_size":20,"width":180}`。固定宽度自动换行，显式换行仍保留；恢复自动宽度用 `"auto_width":true`。自动宽度也受原生测量上限影响，不保证长文字全部放在一行。字号和宽度操作保持标签内容、位置、连线和端点；改字及移位保留现有格式。

查看画面时，在请求顶层加 `"capture_preview":true`，可与编辑一起使用，或搭配 `"operations":[]` 只读观察。`inspect-000.json` 保存完整初始检查；编辑结果及 `visual-feedback.json` 的 `label_geometry` 按连线ID给出原生标签占位及屏幕位置，坐标以该次实际视口为准。runner 在自有页面等待两帧一致并排除画板全白的过渡画面，成功写入 `preview.png`，结果 `visual_status` 为 `needs_review`。执行智能体必须实际查看这张图，才能判断文字可见、换行和遮挡；几何数据及截图稳定不等于排版合格。
若 `visual_status:unavailable`，保存回读结果仍单独记录，使用新的只读观察重取画面，不重放修改。需要挪标签时，先据当前占位和图像选沿线比例或上下模式，改完再取截图。删除与紧接撤销仍在同一请求、同一编辑器中完成，截图在恢复后获取，不打断撤销栈。
观察入口会以已验原生回调刷新自有画布尺寸，前后必须保持内容、保存序号及撤销栈；建立截图基线和每次取图前后均须确认原生发送队列已清空、保存完成，applied_version 与基线严格相同。版本推进或转为未保存立即停止，只允许视口变化在45秒上限内重新采样。被改标签在画面外或被裁切时不给可审截图状态。小数字号可用，CLI raw会将其截成整数，结果记录这一已观察差异；完整字号仍由原生保存和新页面严格核对。
默认先读取当前原生画布PNG，避免慢浏览器截图在超时后仍占用页面；原生图像明确不可用时再尝试浏览器合成截图，不重画图、不重放修改。`preview_source` 明示 browser_screenshot 或 native_canvas；后者不包含浏览器工具栏，几何屏幕坐标须扣除 `viewport.rect` 原点后对应到图像。两种图像都核对目标文字区域确有像素、两帧稳定，再交执行智能体查看。
整板仍至少需要24个白底可见深色像素，标签小区域只需1个；这仅判断截图非空，不证明文字可读或没有遮挡。透明或全白像素不算可见文字，最终仍须实际查看原图。
浏览器三次可见截图仍不稳定时也执行同一回退，`preview_fallback_reason` 记录原因；转换图像来源不延长原有总超时。
浏览器单张传输最多等待5秒且不超过本轮剩余预算，给原生回退留出时间；失败结果也保留 `preview_attempts`、回退原因及浏览器错误类型。
原生画布PNG保留透明背景；查看器显示黑底时应在白底查看器中打开原图，不能把显示背景误判为画板颜色或重新生成图像。

路径操作保持两端绑定和锚点，改变中间走线；自动直角线可先转换线型再读取生成的拐点。所有样式和路径编辑均须保存、服务端回读，不能仅凭页面显示验收。
`#RRGGBB` 按不透明主题色编码，独立 Opacity 属性不变。每步还核对原生渲染 alpha；颜色和新增线必须重开核对，并检查实际图像。RGB 字符串相同但对象透明不算完成。
曲线形状微调用 `curve_point`，既可处理绑定曲线，也可处理游离曲线。只读 inspect 的 `curve_handles` 按连线 ID 返回 `segment` 和 `turning` 的实际画布坐标；先据此选择手柄，再指定目标经过点，例如 `{"kind":"curve_point","id":"<curve-id>","point":{"x":410,"y":110}}`。再次调用默认移动已有的第一个经过点；需新增第二个点时明确指定 segment 和对应 index，不能把两个 Bezier 控制点当成经过点。
CLI raw 导出曲线经过点但省略 Bezier 控制向量；曲线控制点变化先由独立新页见证完整点列及首末点，确认保存后再关闭原写入页并执行普通重开验收。直接给游离四点曲线改两个控制向量会丢失 edited 状态，而人工拖动会写入可保存的经过点。`path` 保留原有两端绑定限制，游离曲线用 `curve_point`；一层组合内仍按成员 ID 调用并保护父组和其他成员。
短文档或目标画板位于文档前部、首屏即可加载时（哪怕文档中有多个画板），请求只传 `block_id`（画板文档块 ID）、不要传 `section_id`：只传 `block_id` 时 runner 直接等待准确画板块并滚动到视口中央，而飞书短文档默认折叠左侧目录栏，页面不存在 `a[href="#<section_id>"]` 目录链接，传 `section_id` 会在 `outline_link` 一直等到超时失败。
仅当长文档中目标画板位于首屏之外、需要借助目录跳转触发懒加载时（例如长文档后半章节，或在画板前插入大量正文后超出初始加载范围、只传 `block_id` 报 `board_block` 等待超时），才同时提供 `section_id`（已有目录标题块 ID）与 `block_id`。两者都缺少时 runner 只等待页面上第一个画板容器，多画板或长文档场景容易定位错画板或超时。
`block_id` 与 `section_id` 的取法：对目标文档运行 `lark-cli docs +fetch --doc <文档 URL 或 token> --detail with-ids`，在返回的 XML 里找到 `<whiteboard id="…" token="<board>">`，其 `id` 就是 `block_id`，`token` 就是 `whiteboard_token`；`section_id` 取该画板之前最近一个标题块（如 `<h2 id="…">`）的 `id`。文档里有多块画板时各取各的，按 `token` 对应，不凭相似文字或顺序猜。

传入 `section_id` 时 runner 点击页面真实存在的该目录链接触发懒加载，再滚动到准确画板块。二者不代替 `whiteboard_token`，进入后仍核对画板和文档身份；目录链接或目标块不存在时停止，不跳到相似章节、不改整板覆盖。
长文档在后台标签页中加载较慢，目录链接、画板块和画布容器可能几十秒后才出现。这三处等待按 15 秒分片，在 `--timeout` 的加载期限内继续等待；只在 Proxy 明确返回 `WAIT_TIMEOUT` 时重试，其他错误立即停止。文档模式切换前等待页面加载完成也沿用同一期限。遇到 `initial_load` 阶段等待超时失败时，先看 `pages[].load_waiting_for`（失败时写着正在等的那一环；没有这个字段说明三处等待都已通过，问题在之后的步骤）和 `pages[].load_wait_attempts` 落在哪一环：卡在 `outline_link` 且目标在短文档或目录栏折叠时，去掉 `section_id` 只留 `block_id` 重试；长文档卡在 `board_block` 且未传 `section_id` 时，补传对应章节的 `section_id`；定位参数无误仅页面加载偏慢时，再把 `--timeout` 调大（如 600～900 秒）重试，不改用整板覆盖。结果中 `pages[].load_wait_attempts` 记录重试过的环节和次数，`editor_entry` 的 `ready_wait_ms` 记录等待加载完成的耗时。Proxy 返回 HTTP 错误使运行结束时，结果另带 `http_status`、`proxy_error_code` 和 `proxy_endpoint`（仅接口名），用来区分等待超时、自有标签页已不存在（`TARGET_NOT_FOUND`）等原因；这类失败按 `save_status` 判断是否已写入，再从最新 raw 只补未完成的操作。

## 已有图的局部结构编辑

已有画板先在只读 inspect 中读取最新对象和实际 `z_index`，按准确对象 ID 建立修改计划。常用组合：

```json
{
  "operations": [
    {"kind": "connect", "start_id": "<existing-mmIQ>", "end_id": "<existing-source>"},
    {"kind": "caption", "id": "<existing-line>", "text": "TX I/Q\n基频 LO"},
    {"kind": "reconnect", "id": "<existing-line>", "end_id": "<same-existing-mmIQ>"}
  ]
}
```

- 新增连线可以引用已有模块；`connect` 会先追加一条游离线，再由原生编辑器绑定两端。`reconnect` 先将请求端点与保留端点合并核对，最终为自连接时在写前拒绝。正常改接先解除旧绑定，再绑定新目标并核对旧连接索引已清理。未指定端及已有锚点保持。
- 换标签用 `caption` 改写原连线的标签，不删除旧线、不新建独立文本框，因此中间态不会断链。
- 删除前读取对象关系并列全 `delete_ids`，包含将随模块级联删除的全部绑定线和子对象。实际级联范围与请求不符时停手。完整级联集合也不能移除保留组的成员，已明确授权的整组删除可以执行。换标签时不把旧线放入删除集合。
- 当前 CLI 没有直接改已有节点 `z_index` 的接口；原生编辑入口已支持 `bring_to_front` / `send_to_back`（置顶/置底）和 `bring_forward` / `send_backward`（上移/下移一层）。先核对当前接口兼容性，再按对象 ID 操作和回读层序；不能通过整板覆盖或重放已确认结果来规避接口失败。
- 数据层绑定正确不代表画面能看到连线。外框不透明填充、标签位置和遮挡必须用实际预览确认；必要时调整填充、尺寸、位置或已支持的结构属性，再重新回读和看图。
- 每次局部编辑完成后核对节点 ID、两端绑定、锚点和 `z_index`，再实际打开最新预览。不能把 inspect 的成功、RAW 的绑定 ID 或 `visual_status:needs_review` 单独当作完成。

## 失败后

先看结果中的全部步骤和最后 raw 快照。每步在提交前建立，不因后续失败而消失；CLI/API 错误与页面未保存分开报告。
`save_status` 为 not_written / unknown / confirmed，`verification_status` 为 pending / passed / failed，`failure_phase` 指出失败环节。提交前拒绝是 not_written + failed；响应丢失或保存回读超时是 unknown + failed；保存已确认而保护或重开失败是 confirmed + failed；必要数据验收全部完成才是 confirmed + passed。删除等待紧接撤销重开验收期间暂为 pending。
`visual_status` 仍独立记录图像是否可审。`pages` 和 `cleanup_receipts` 记录每次自有页面与换页/关闭回执，凭据不落盘；关闭超时按未知关闭状态报告，不能把 task 终态当成页面必已关闭。
`save_evidence` 记录内容调用前的 `save_fence` 及保存时的 `native_save` 回执：本次有可见变化时原生 `applied_version` 须推进，所有本地及有序待发队列须清空，processing/offline 为 false，保存状态完成。多事务先后入队时也不能仅凭旧 seq/savedSeq 相等判定保存；无变化操作仍须等待已入队事务完成。
raw 缺省或截断的字段变化由 `native_persistence` 记录独立新页见证，包括 `caption_format` 的 `width` 与换行模式、小数字号、曲线控制点、透明度及实际端点等需要完整原生证据的属性。此时原写入页继续保留，保存状态先为 unknown，新页读到完整新值后才为 confirmed。新页仍是旧值时 `failure_phase:native_persistence`，不重放修改、不以组框缓存解释差异。只读见证页的关闭回执单列，关闭失败不能撤销已经取得的保存事实。
步骤也覆盖该步开始前的读取失败；删除已确认而紧接撤销读取失败时，删除保留 confirmed，延后验收改为 failed，撤销另有 not_written 失败记录。独立见证页的 `cleanup_errors` 和 `witness_cleanup_errors` 单列收尾及本地结果文件错误；保存事实保留。结果文件写入失败以 `report_write_status:failed` 报告，调用方标准输出含完整 `report`，不能因文件丢失掩盖已执行步骤。
初始化失败同样在调用输出的 `report` 中给出本次原因和 not_written；未生成本次结果文件时 `result:null`，不覆盖既有目录或引用旧报告。报告无法写入仍返回原失败，退出码为1。
保存稳定时间在未保存或服务端暂未就绪时重新计算，但总超时不延长。读取、分块传输和提交后轮询按本阶段剩余预算执行，返回后再次检查截止；新页见证沿用原保存截止。预览核对同一内容、保存序号、视口和实际像素比例；视口变化重新采样，内容变化停止观察。同RGB透明度修正也把目标标签纳入可见范围检查；PNG半透明像素按白底实际可见颜色判断，原图不加工。
一层组的 `group_cache_normalizations` 记录服务端父包围框与原生完整成员推导框的差异。仅在原生父矩形与同次完整成员可见包围框一致时接受缓存归一化，旧缓存可能仍未更新。成员 ID、成员关系和其他组字段继续严格保护。`raw_exceptions` 仅列已取得真实证据的具体序列化差异。
重开时服务端可能才更新这四个缓存字段；只有完整成员和其他组属性严格不变、最新值与原生完整成员范围相符时，才在 `server_group_cache_catchup` 记录延迟更新。其他变化仍视为冲突。
追加入口将新节点的相对层序映射到现有根对象的最高层之后，结果给出 `append_layer_assignment`，保存回读再核对实际层号；原对象层号仍须完全保持。
追加在写前检查完整原生构造，只提交一次，随后有界只读回查。重开后导出完整 raw 核对新旧对象，查验新增对象的实际透明度、实际端点和请求中的画面检查项。
`--append-raw` 写前检查当前构造的字段名称、类型、有限几何与角度、文字格式、形状与线型、单标签及边缘绑定。不支持未知字段、组成员构造、重复的绑定与绝对位置表示、自连接或新对象透明色；独立 `text_shape` 可不带 style。新增对象按真实ID映射比较所有请求raw字段，服务端补标签缺省不能改变显式格式；`appended_raw_exceptions` 仅记录已实证RGB大小写和合法标签缺省，`reopen_raw` 及其保护记录对应重开后的完整导出。画面入口失败单独给 visual unavailable，不改变已通过的数据验收。
新增形状必须取得 border/fill 透明度，有文字时另需 text；独立文字需 text；连线需 border，有非空标签时另需 text。要求分量完整且为1，其他返回分量仍须不透明；空标签不强求 text。缺失证据判验收失败，不重复追加，也不改已确认保存的事实。
未知写入结果不自动重试；重新读取确认真实状态后，只补尚未执行的修改。发现用户或协作者同时修改时停止冲突步骤，以最新回读为准。无法可靠探测其他标签或协作者，不能宣称独占，也不枚举或关闭用户页面。首次编辑可能规范化水平线高度，组合或删除可能重新编号图层。非目标差异只按已实证的具体规则逐项解释，其他差异继续按冲突处理。
无模板建线分两阶段。`connect-receipt-*.json` 保存幂等标识及 prepared / not_started / result_unknown 状态，区分本地准备或CLI未启动、已启动和未知结果；`connect-appended-*.json` 保存已回读的新线ID。若后续绑定失败，只对该ID补绑定，不能重建同一条线。已确认追加后的绑定写前拒绝仍保留该线的 confirmed 保存事实。
原始快照提供恢复依据，但恢复也应以最新状态逐对象处理，不能自动把旧快照整板覆盖回去。
若页面被保留以等待保存，不另开重复写入；保留标签不等于保存已成功。
