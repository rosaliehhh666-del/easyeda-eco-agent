# API 核实记录

> 纪律：每一项结论必须来自官方文档原文或真机实测，注明来源与核实日期。
> 核实完成后回填 `03-技术方案.md` 对应章节，并以 `docs: verify API #n` 提交。

---

## API-1 · `SCH_SourceDocument.waitForPersistReady()` 为 BETA

**核实日期**：2026-12-13
**来源**：`https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_sourcedocument.waitforpersistready.html`

**原文**：

> 此 API 当前处于 BETA 预览状态，希望得到开发者的反馈。它的任何功能都可能在接下来的开发进程中被修改，**请不要将它用于任何正式环境**。

**补充事实（同一文档）**：

- 完成判据：目标文档 `pendingDocs` 为空 **且** `pendingManifest` 为 false，缺一不可。
- 失败语义分三种：
  - `PERSIST_TIMEOUT` —— 窗口内没排空，列出未落盘文档，**可重试**（加大 timeoutMs）
  - `PERSIST_FAILED` —— 队列已排空但最近一次仍失败，**真故障**，重试通常无效
  - （第三种为内部错误）
- 与 `waitForAllDocsConsistent` 是两条独立链路：前者解决「磁盘文件是否最新」，后者解决「画布是否重建」。

**对本项目的影响**：不能把落盘屏障当作事务保证。回滚正确性必须由**文件哈希比对**独立证明，而不是「等屏障成功即认为写成了」。

---

## API-2 · `SCH_Document.waitForAllDocsConsistent()` 的可用性约束

**核实日期**：2026-12-13
**来源**：`https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_document.waitforalldocsconsistent.html`

**原文要点**：

> 仅在原理图编辑器激活时可用。原理图编辑器未加载（如当前激活的是 PCB 或面板编辑器）时该主题无响应方，本接口返回 `ok` 与 `timeout` 均为 false、耗时字段为 0 的结果；该组合表示接口不可用或调用失败，与「等待超时」区分。
> ADD since EDA v4.1.118

**失败语义**：超时返回 `ok=false, timeout=true` 并携带 details（`state` 非 initialized / `pendingTasks>0` / `lastStatus=failure`），**不抛错**。

**对本项目的影响**：

1. 版本门槛确认为 v4.1.118，与既有判断一致。
2. **闭环控制器必须有前置断言**：会话建立后先确认激活的是原理图编辑器，否则屏障恒返回「不可用」，会被误判为「数据未一致」。
3. 该文档未标注 BETA（与 `waitForPersistReady` 不同），但仍需按「不可完全信任」对待。

---

## API-3 · `SCH_SourcePin` 的几何与 no-connect 接口为 BETA

**核实日期**：2026-12-13
**来源**：`https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_sourcepin.html`

**原文要点**：

| 方法 | 修饰符 | 说明 |
|---|---|---|
| `getGeometry(options)` | **(BETA)** | 一次调用拿到全部引脚连接点、所在边、方向与本体包围盒 |
| `setNoConnect(options)` | **(BETA)** | 设置/取消引脚 No-Connect 属性 |

同时确认：本类接口为**强制异步落盘**——`ok` 只表示改动进入落盘队列，数据可能尚未写盘。

**对本项目的影响**：

- 几何兜底路径（自建连通图）依赖 `getGeometry`，属 BETA → 必须准备第二兜底：导出网表不可用 + 几何不可用时，**降级为「不做拓扑判定，只做基于器件属性的检查」**，并在报告中标明观测能力降级。
- SR5（悬空网络须标 no-connect）依赖 `setNoConnect` → 若不可用，规则降级为「只报告，不自动修复」。

---

## API-4 · `SCH_SourcePrimitiveComponent` 方法集（确认为稳定接口）

**核实日期**：2026-12-13
**来源**：`https://prodocs.lceda.cn/en/api/reference/pro-api.sch_sourceprimitivecomponent.html`

**方法清单**：`add` / `addNetFlag` / `get` / `remove` / `removeNetFlag` / `replace` / `update` / `updateAttribute`（均标注 `cli`，直接操作工程源数据，无需前端已打开对应图页）

**重要提示（原文）**：`add()` 放置器件前，应先用 `LIB_Symbol.getGeometry` 取外形与引脚相对位置。

**对本项目的影响**：

1. 补丁 DSL 的 10 种 op 与该方法集一一对应，无需调整。
2. 新增待办：`add_component` 前需调用 `LIB_Symbol.getGeometry` 计算占位与引脚落点，否则放置位置与引线端点会错位——这会直接导致导线接不上（Source 写入是字面量语义，端点必须精确重合）。

---

## 结论汇总

| 项 | 状态 | 设计动作 |
|---|---|---|
| 落盘屏障 BETA | 确认 | 回滚正确性改由文件哈希独立证明 |
| 画布屏障仅原理图激活可用 | 确认 | 闭环前置断言：先验激活编辑器 |
| `getGeometry` / `setNoConnect` BETA | 确认 | 观测与修复双降级路径 |
| 器件方法集 | 确认稳定 | 补丁 op 不变；新增 `LIB_Symbol.getGeometry` 前置调用 |

**总原则**：屏障是「性能优化」，不是「正确性保证」。**正确性只由三件事证明**：读回校验、文件哈希、独立网表导出比对。

---

## API-5 · 导出不是 CLI 命令，而是 invoke 调用的 API（2026-12-16 实测）

**核实环境**：客户端已升级到 `4.1.128.eafc08c8`（构建 2026-12-09），`resources/app/cli-node.js` 约 2.4 MB，CLI 正常可用。

**`lceda-pro --help` 实列命令**：`activate` / `open` / `stop` / `doctor` / `session list|close|abort` / `mode query|switch` / `invoke` / `functions` / `doc api|external|format` / `format validate`，全局标志 `--help` / `--search` / `--mcp stdio|http`。**没有 `export` / `netlist` / `bom` 独立命令**（`--search export|netlist|bom|gerber` 均无导出类命令）。

**导出能力在 API 层**（`doc api --search` 实测）：

| 类 | 方法 | 用途 |
|---|---|---|
| `SCH_ManufactureData` | `getNetlistFile` / `getSimulationNetlistFile` | 原理图网表 |
| `SCH_ManufactureData` | `getBomFile` / `getBomTemplates` / `getBomTemplateFile` / `uploadBomTemplateFile` | BOM |
| `SCH_Netlist` | `getNetlist` / `setNetlist` | 结构化网表读写 |
| `PCB_ManufactureData` | `getGerberFile` / `getBomFile` / `getInteractiveBomFile` | 制造文件 |
| `SYS_Tool` | `netlistComparison` | **内置网表对比**（可作三证之「独立网表比对」候选） |

**对本项目的影响**：

1. 观测主路径 = `invoke` 调 `eda.sch_ManufactureData.getNetlistFile(...)` 取网表文件，再自行解析；**不存在可直接 shell 的导出命令**，之前"导出命令名待探测"的答案就是"没有命令"。
2. `SYS_Tool.netlistComparison` 是官方内置的网表对比能力，须在 P1 判定：可用则三证的第三证走官方对比（可信度更高），不可用则自研 diff。
3. 仍需探测：`getNetlistFile` 的入参与返回形态（File/Blob/字符串）、是否支持直接落盘、以及返回文件用什么格式（推测为可解析文本或 JSON，待实测确认）。

---

## API-6 · 实跑 555 呼吸灯板得到的四条硬经验（2026-12-16）

已用 `open --headless true` 建无窗口会话，从零创建工程并放置 17 个器件、13 个网络，网表与 BOM 导出通过。

**① 搜索到的符号几何 ≠ 实际放置的器件（最坑的一条）**

- `LIB_Symbol.search('TYPE-C')` 返回的符号（uuid `f262…`）引脚为 `A4B9/B4A9/…`，坐标 ±45；
- 但 `sch_SourcePrimitiveComponent.add({ name: 'TYPE-C' })` 实际放置的是 `TYPE-C_C9900012652.1`（subPartName），引脚是 `B12/B9/B5/A5/A9/A12/EH`，坐标 x=±50。
- **结论**：`LIB_Symbol.getGeometry` 只能用于"估算占位"，**不能用来接线**。放置后必须用 `sch_SourcePrimitiveComponent.get({ designator }).pins`，那里给的是绝对坐标（`{pinNumber, pinName, x, y}`），据此画线才能接上。
- 影响：`03-技术方案.md` 第 2.1 节「add 前用 LIB_Symbol.getGeometry 取引脚落点」需改为「add 后读 get().pins 取绝对坐标」。

**② 导线的 `net` 字段可直接命名网络**

`sch_SourcePrimitiveWire.add({ ...identity, line: [[x1,y1],[x2,y2]], net: 'VBAT' })` 生效后，Protel2 网表中 U1-8 即归入 VBAT，无需再放 net label。47 段引线 + 17 段补线全部一次成功。

**③ 网表类型必须传枚举值，不传成员名**

`sch_Netlist.getNetlist('Protel2')` / `getNetlist('JLCEDA')` 正常；传 `'JLCEDA_PRO'` 会静默返回 `undefined`（`getNetlistFile` 同样）。可用值：`'Allegro' | 'PADS' | 'Protel2' | 'JLCEDA' | 'EasyEDA' | 'DISA' | 'DSNET'`。

**④ 写入属性的两个坑**

- `update` 必须传 `primitiveId`（`designator` 不够，报 `PARAM_REQUIRED`）。
- `updateAttribute` 只改「显示与位置」，不改属性值；改 `Value` 要走 `update` 的 `properties` 整表覆盖，且必须剔除保留键（`Symbol/Device/Footprint/Unique ID` 等 9 个）。
- 实测：12 个阻容件 Value 批量写入成功，回读 `R2=100k` 一致。

**其他观测**

- `createBoard()` 无参调用这一次产生了**两块**同名 `Board1`（各自带一套 Schematic/PCB），需 `deleteBoard('Board1')` 去重一次。
- `getBomFile('x','csv')` 返回 `File`，`text()` 可读：17 件 → 14 行 BOM（含 `Quantity` 合并）。
- `sch_Drc.check()` 返回 `false`（未深究，可能需先激活文档或传参）。
- `waitForPersistReady({ projectId })` 返回 ok，`waitedMs=0`。

---

## API-7 · 云工程（ONLINE）持久化与网表读取的两条硬经验（2026-12-19）

**① 云工程必须显式 `sch_Document.save()`，`waitForPersistReady` 对云工程返回 `notApplicable`**

- 12/16 在 headless 会话写完 64 段导线、`waitForPersistReady` 返回 `{ ok: true, value: { notApplicable: true, waitedMs: 0 } }`，随即 `session close --destroy`；12/17 回读时 **17 个器件在，导线全丢**。
- 12/19 重新补 51 段导线后调用 `eda.sch_Document.save()` → 返回 `true`；`getPersistState` 返回 `{ isFolder: false, pendingDocs: [], pendingManifest: false }`。
- **结论**：ONLINE 云工程不能以 `waitForPersistReady` 作为落盘确认；写完必须调 `SCH_Document.save()`（`doc api --search save` 可见 `SCH_Document.save` / `PCB_Document.save`）。
- 另：新建 headless 会话 `openProject` 同一云工程返回 `false`（已被用户窗口打开，不能双开），无法用第二会话冷读校验——只能在原会话 save 后回读。

**② `sch_Netlist.getNetlist` 要求原理图页处于激活态**

- 在用户窗口（项目已开但激活的不是原理图页）首次调用返回空串（`len=0, comps=0`）。
- `dmt_EditorControl.openDocument(pageUuid)` + `waitForDocumentReady` + `waitForAllDocsConsistent` + 约 1.2s 后重读：`len=11658`、`comps=17`、12 个网络。
- 刚写完导线立刻读也会得到空网表，需先等 `waitForAllDocsConsistent`。

**③ 本次 51 段导线一次成功**：按 `get().pins` 绝对坐标、按位号+pinNumber 映射网络（U1 已换为 `LMC555CMX`，pin 1..8 编号与坐标不变；R7=12k）。12 网络 51 个引脚全部对上。

---

## API-8 · 原理图转 PCB（`PCB_Document.importChanges`）实测链路（2026-12-19）

**① 缺封装直接导致导入失败**

- `pcb_Document.importChanges(undefined, true/false)` 在 12 个通用阻容件（`电阻_Resistor` / `电容_Capacitor`，`Footprint=""`）在场时一律返回 `false`，PCB 仍 0 器件。
- 补齐封装后同一调用返回 `true` 并成功导入 17 个器件。**前置条件：所有器件必须绑定 Footprint**（原理图转 PCB 不会带无封装器件）。

**② 两种调用语义（实测）**

| 调用 | 会话 | 返回 | 结果 |
|---|---|---|---|
| `importChanges(undefined, false)` | GUI 用户会话 | `true` | 仅"发起确认流程"，3s 后 PCB 仍 0（窗口会弹确认框） |
| `importChanges(undefined, true)` | GUI 用户会话 | `true` | **直接完成导入**（18s 后 17 器件）——文档虽写"无头会话才生效"，实测 GUI 下也生效 |

**③ 为带封装的通用件找料号 → `LIB_Device.search`**

`LIB_Device.search('0603 10k')` 返回对象含 `name / uuid / symbolUuid / footprintName / footprintUuid / supplierId / otherProperty`。可用料号（0603 封装）：

| 值 | 器件名 | LCSC |
|---|---|---|
| 10k | 0603WAF1002T5E | C25804 |
| 100k | 0603WAF1003T5E | C25803 |
| 1k | 0603WAF1001T5E | C21190 |
| 5.1k | 0603WAF5101T5E | C23186 |
| 1.2k | 0603WAF1201T5E | C22765 |
| 100nF | C0603X7R104K250NT | C466768 |
| 10uF | 10uF_C15415 | C15415 |
| 100uF | C1206X5R6R3-107MNE | C3905474（C1206） |

**④ `replace` 拒绝的第二种原因：符号外框尺寸**

`replace` 报 `REPLACE_REJECTED: 符号外框宽度偏差超过 5%（当前 40，目标 20）`——通用阻容符号 40 宽，0603 器件符号 20 宽，超容差 → **replace 无法用于"换封装"**，只能 remove+add。

**⑤ remove+add 的代价（接口备注明文）**

`SCH_SourcePrimitiveComponent.remove({ primitiveId, withWires: true })` 可连带删除该器件走线（本轮用它清掉 24 段旧线）。但界面明确警告：**删除会丢失 `Unique ID`（`gge<N>`），与已有 PCB 的关联随之断开**。本轮 PCB 尚为 0 器件、无关联可断，故安全；若 PCB 已有器件，**必须用 `replace`**，不能用 remove+add。

**⑥ 结果**：PCB `PCB1_1` 导入 17 器件（BT1/C1–C5/J1/LED1/R1–R7/U1/U2），每个引脚都带网络（`pcb_Net.getNetlist` 的 `pinInfoMap[].net` 正常），`pcb_Document.save()` 返回 `true`。导入按器件坐标块状摆放（x 190–1267, y −280–−1616），还没有板框，未布线。

---

## API-9 · 能否由 CLI 新建「本地文件夹 `.eprj3` 工程」？（2026-12-20 只读核查）

**① CLI 层：没有新建工程命令/参数**

- `lceda-pro --help` 命令全集：`activate / open / stop / doctor / session / mode / invoke / functions / doc / format`；**无 `new` / `create`**。
- `lceda-pro open [--path <value>] [--headless <boolean>]`：`--path` 是"打开已有工程（.eprj/.eprj2/.eprj3/.elib）"；省略 `--path` 只是打开空编辑器（无工程）。帮助原文：`.eprj3 folder projects stay in two-way sync with the editor (disk edits reload automatically, editor saves land on disk automatically)`。
- `--search new|create|project|local|folder` 均无新建本地工程命令。

**② 运行模式：当前为 ONLINE，且 CLI 不能切走**

- `lceda-pro mode query` → `{"mode":"ONLINE"}`。
- `lceda-pro mode switch --help` 原文：`Online mode cannot be switched (neither as target nor while it is the current mode)`，且切换是全局的（所有窗口一起变）。
- 配置文件 `%APPDATA%\LCEDA\client\config.json` 仅两个键：`runMode: "online"`、`dataDir: "D://lceda-data"`。

**③ 工程 API 层：`createProject` 无路径参数，`fileFormat` 只在离线/半离线生效**

- `eda.dmt_Project` 共 13 个方法：`openProject / createProject / modifyProjectFriendlyName / modifyProjectDescription / modifyProjectCollaborationMode / moveProject / moveProjectToFolder / copyProject / getAllProjectsUuid / getProjectInfo / getCurrentProjectInfo / deleteProject / waitForReady / getReadyState`——**没有本地路径创建、另存为本地之类的接口**。
- `createProject(projectFriendlyName, projectName?, teamUuid?, folderUuid?, description?, collaborationMode?, fileFormat?)`：`fileFormat` 可传 `eprj2` / `eprj3`，原文"**仅在客户端半离线或全离线模式下生效**；离线模式下返回 UUID 不代表指定格式已生效，请核对生成文件扩展名"。
- `openProject(projectUuid)` 只按 UUID 打开。

**④ 结论与两条可行路径**

- 在 **ONLINE** 下，CLI 没有"新建本地文件夹工程"的参数；必须先在 GUI 切到半离线/离线，才能让 `createProject(..., 'eprj3')`（或 GUI 新建）落成 `.eprj3` 文件夹。
- 另一条不依赖切模式的路：按官方格式直接产出一个 `.eprj3` 文件夹再 `open --path`。依据：
  - `lceda-pro doc format --surface` 自述："查询嘉立创 EDA 客户端离线模式 eprj3 本地文件格式；**可用于快速、直接生成工程文件**"；
  - 官方仓库 `easyeda/easyeda-eprj3-format`（MIT）：文件夹结构为 `<Project>/<Project>.eprj3`（索引）+ `sch/<schematic>/<sheet>.esch2` + `<schematic>.ecfg` + `.evar` + `pcb/<pcb>.epcb2`；
  - `easyeda/easyeda-format-skill`（MIT，skill_zh-cn / skill_en）提供类型文档、JSON Schema 与 `validate-source.js`；本机另有 `lceda-pro format validate --file <f>`。
- **未测**：ONLINE 模式下 `open --path <已有 .eprj3 文件夹>` 是否能打开/同步（下一步实测项）。

---

## API-10 · 空 `.eprj3` 本地文件夹工程：生成、打开、读网表、哈希稳定（2026-12-20 实测）

**① 生成（不是 CLI 参数，是官方 skill）**

- 克隆官方 `easyeda/easyeda-eprj3-skill`（MIT，v2.2.13）到临时目录，用其 `scripts/init.js`（Node 22）：
  `node scripts/init.js --dir <dir> --name DeltaProbe` → 生成 5 个文件：
  - `DeltaProbe.eprj3`（1703 B，JSON 工程索引：name / owner_uuid / profile.boards/schematics/sheets / format:"folder" 等）
  - `sch/Schematic1/P1.esch2`（67 276 B，82 条记录：嵌入 SYMBOL + DEVICE + SCH_PAGE，含 A4 图框）
  - `sch/Schematic1/Schematic1.ecfg`（306 B）、`Schematic1.evar`（0 B）
  - `pcb/PCB1.epcb2`（30 814 B，155 条记录，含 4000×3000 mil 板框）
- 对照：`lceda-pro` CLI 本身无新建工程参数（API-9）；官方还有一个 `easyeda/easyeda-eprj3-format`（仅格式说明）与 `easyeda/easyeda-format-skill`（格式校验/类型，无工程模板）。

**② 打开（ONLINE 模式下也能打开本地文件夹工程）**

`lceda-pro open --path <...>/DeltaProbe/DeltaProbe.eprj3 --headless true` → `{ok:true, sessionId, path, headless:true}`，约 2.9 s。
- 刚 open 完立刻读 `dmt_Board.getAllBoardsInfo()` 为空（工程树未就绪）；**`await eda.dmt_Project.waitForReady()` 返回 `true`、`getReadyState()` = `ready` 后**：
  - Board1 `f6f44b78d8c3b1da`；Schematic1 `2013aea2e374bac2`（页 `P1` `d1220a4c19e21678`）；PCB1 `54bb80ec4708b546`。
- `dmt_EditorControl.openDocument('d1220a4c19e21678')` → `waitForDocumentReady` 为 true；`waitForAllDocsConsistent` + 约 1.2 s 后：
  - `sch_Netlist.getNetlist('Protel2')` = 20 字符（仅 `PROTEL NETLIST 2.0\r\n`）；
  - `sch_Netlist.getNetlist('JLCEDA')` 解析后 `components` 数 = 0。
- `session close --session <id> --destroy true` 正常关闭，无残留会话。

**③ 打开对文件的改写与哈希稳定性**

- 首次打开后 `Schematic1.ecfg` 被客户端改写（306 B → 304 B，mtime 更新）；其余 4 个文件字节不变。
- 再次 `open → 等待 4 s → close` 后，5 个文件的 `(size, sha256)` **全部不变**（一致）。
- 结论：`raw_hash` 基线应在**首次打开并关闭之后**采集；重复 open/close 不改变文件。

**④ `format validate` 对生成骨架的告警（暂未修，属模板/新版 schema 差异）**

- `P1.esch2`：`ok=false`，1 error（`REF_DANGLING`：`OBJ.content` 引用的图片 BLOB 不存在）+ 1 warning（SCH_PAGE 文档段缺少 CANVAS）+ 1 info（META.schematic 跨文档引用不可校验）。
- `PCB1.epcb2`：`ok=false`，5 error `SCHEMA_REQUIRED`（`preferenceConfig` ×1、`display` ×4）+ 1 info。
- 客户端仍可正常打开并读文档树/网表；**基线板生成前需要决定：修模板补齐字段，或直接用客户端另存后的文件作为基线**。

**⑤ 仍未测**：写入（add component/wire）后本地文件夹能否落盘、`getPersistState` / `waitForPersistReady` 在本地文件夹工程的行为、是否必须 `save()`、写入期间目录是否出现临时文件（`raw_hash` 排除规则）、以及 `replace`/回滚在该工程上的实际表现。

---

## API-11 · 门 0 最小写入：本地文件夹工程的落盘、`waitForPersistReady`、重开持久化（2026-12-20 实测）

工程：`.eir_tmp/probe-eprj3/DeltaProbe`（API-10 生成的空工程）；全程 headless 会话，结束后无残留。

**① 写入与读回**

- 激活 P1 页后 `getPersistState({projectId})` = `{ isFolder: true, pendingDocs: [], pendingManifest: false }`。
- `sch_SourcePrimitiveComponent.add({ projectId, schematicName: 'Schematic1', pageName: 'P1', libraryUuid: '0819…e87', name: '0603WAF1002T5E', x: 300, y: 200, designator: 'R1' })` → `ok:true`，`primitiveId = 6d473390c27efe8b`。
- 立即 `get({designator:'R1'})` 读回：`x=300, y=200, Value=10kΩ, Footprint=2815013b9ea7f46a`，引脚 `1@280,200`、`2@320,200`。

**② 落盘：本地文件夹工程**不需要 `save()`**，`waitForPersistReady` 真实生效**

- add 后立即 `getPersistState` = `{ isFolder: true, pendingDocs: ["d1220a4c19e21678"], pendingManifest: true, lastPersistAt: … }`。
- `sch_SourceDocument.waitForPersistReady({ projectId })` → `{ waitedMs: 971, pendingDocs: [] }`（本地文件夹工程有真实等待；不同于在线工程的 `notApplicable`）。
- 此时**尚未调 `save()`**，磁盘已更新：
  - `sch/Schematic1/P1.esch2`：67 276 → 95 106 B（+27 830 B，写入 R1 并内嵌其 DEVICE/SYMBOL 文档）；
  - `DeltaProbe.eprj3`：1 703 B，大小不变但 sha256 变化（索引/时间戳更新）；
  - 其余 3 个文件不变；目录仍为 5 个文件，**无临时/额外文件**。
- 随后 `sch_Document.save()` 返回 `true`，触发 `pendingDocs: ["2013aea2e374bac2"]`（Schematic1 容器）→ `waitForPersistReady` 54 ms；磁盘内容无进一步变化（已在前一步落盘）。
- `session close --destroy` 后磁盘哈希不变。

**③ 重开验证（新 headless 会话）**

- `waitForReady()` 返回 `true`、`getReadyState() = ready`，**但立刻读 `getAllBoardsInfo()` 仍可能拿到空的 `schematic.page`**（首脚本在 `b0.schematic.page[0].uuid` 报 TypeError）；等待约 2 s 后正常。→ 适配层在重开后应**轮询直到 `boards[0].schematic.page.length > 0`**，不能只靠 `waitForReady`。
- 激活 P1、等一致屏障 + 1.5 s 后读 `getNetlist('JLCEDA')`：`components` 数 = 1，R1（`0603WAF1002T5E`，10kΩ，引脚 1/2，均未连网）；`get({designator:'R1'})` 的 `primitiveId` 仍为 `6d473390c27efe8b`，坐标/值/封装/引脚一致——**已持久化跨会话**。
- 重开并关闭后，5 个文件哈希与写入后完全相同（重开不改文件）。

**④ 对设计的直接含义**（已同步 `docs/03` §11、`docs/05`）

- 本地文件夹工程：`raw_hash` 稳定（只有真实写入会改变文件）；写入后 `waitForPersistReady` 可作"磁盘就绪等待"，**正确性仍由读回 + 哈希 + 网表三证判定**（屏障是等待，不是证明）。
- 单次写入路径：`add` → 读回 → `waitForPersistReady` → 盘上校验；`save()` 对本地文件夹工程非必需（但无害）。
- 待测（进入 M1）：导线写入（`sch_SourcePrimitiveWire.add` + `net`）后网表连通与落盘；`remove`/`replace` 在本地文件夹工程上的行为；按备份清单恢复后的哈希一致性（回滚）；写入期间锁/并发行为。

---

## API-12 · 本地文件夹工程：导线、`replace`、`remove`、备份恢复（门 0 剩余三项，2026-12-20 实测）

全部在 `.eir_tmp/gate0-probes/` 下的三份副本上跑（**临时探针，不进参赛仓库**），均为 headless 会话 + `waitForPersistReady`，结束后无残留会话。

### A. 导线写入（`wire/DeltaProbe`）

- `sch_SourcePrimitiveWire.add({ projectId, schematicName, pageName, line: [[280,200],[260,200]], net: 'NET_A' })` → `ok:true, value:{ primitiveId: '24d061793be00450', net: 'NET_A' }`；
  同理 R1 引脚 2 `[320,200]→[340,200]`、`net: 'NET_B'` → `primitiveId: '5004e8919e59b49e'`。
- 写入后 `getPersistState`：`pendingDocs:["d1220a4c19e21678"], pendingManifest:true`；`waitForPersistReady` **915 ms**。
- 同会话网表（`getNetlist('JLCEDA')`）：`R1: 1->NET_A, 2->NET_B`；Protel2 亦出现 `NET_A`（`R1-1 …`）与另一网络。
- 磁盘：`P1.esch2` 95 106 → **96 587 B**（+1 481），索引 sha 变化，其余 3 文件不变，仍 5 个文件、无临时文件。
- 关闭 → 新会话重开 → 读网表仍为 `R1: 1->NET_A, 2->NET_B`。**导线可落盘、可跨会话保留、网表连通正确。**

### B. `replace`（同几何换料号，`edit/DeltaProbe`）

- `sch_SourcePrimitiveComponent.replace({ projectId, schematicName, pageName, primitiveId: '6d473390c27efe8b', libraryUuid: '0819…e87', name: '0603WAF1001T5E' })`
  → `ok:true, value:{ primitiveId: '6d473390c27efe8b', designator: 'R1' }`。
- 读回：`Value 10kΩ → 1kΩ`，`Manufacturer Part 0603WAF1002T5E → 0603WAF1001T5E`，**`primitiveId` 不变**，封装 `2815013b9ea7f46a` 与引脚坐标不变；`waitForPersistReady` 1 282 ms。
- 磁盘 `P1.esch2` 95 106 → 96 751 B（+1 645），索引 sha 变化。关闭重开后 R1 仍 `1kΩ / 0603WAF1001T5E / pid 6d473390c27efe8b`；网表同步为 1kΩ。
- 结论：**几何兼容时 `replace` 保留 `primitiveId`**（对比 API-6/8：几何不兼容 → `REPLACE_REJECTED` 且零改动）。

### C. `remove`（`edit/DeltaProbe` 重开后）

- `sch_SourcePrimitiveComponent.remove({ projectId, schematicName, pageName, primitiveId: '6d473390c27efe8b', withWires: true })`
  → `ok:true, value:{ primitiveId: '6d473390c27efe8b', removedWires: 0 }`（该副本 R1 无导线）。
- 读回 `get({designator:'R1'})` → `PRIMITIVE_NOT_FOUND`「未找到位号对应的器件: R1」；`waitForPersistReady` 383 ms。
- 网表 `components` 数 = 0；磁盘 `P1.esch2` 96 751 → **70 694 B**，其余 4 文件（含索引）sha 不变；重开后仍无 R1、网表 0。

### D. 备份恢复（回滚基础，`rollback/DeltaProbe`）

- 基线 B（R1 10kΩ，5 文件哈希已存 `.eir_tmp/rollback_before.json`）。
- 会话内 `add` R2（`0603WAF1001T5E`, x=420,y=200）→ `primitiveId 69750f7da64f21a0`；`waitForPersistReady` 2 513 ms；网表 `["R1:10kΩ","R2:1kΩ"]`。
- 关闭会话后磁盘：`P1.esch2` 95 106 → 111 953 B，索引 sha 变化；`pcb/ecfg/evar` 不变。
- **在会话已关闭的前提下**，用备份目录覆盖恢复（`cp -a backup/. project/`）→ 5 文件 `(size, sha256)` 与基线 B **逐字节相等**。
- 重开新会话：网表 `compCount=1`、`R1:10kΩ`（pid `6d473390c27efe8b`）；`get R2` → `PRIMITIVE_NOT_FOUND`；关闭后 5 文件哈希仍与 B 完全一致。
- 结论：**本地文件夹项目可用「先关会话 → 按清单覆盖 → 哈希比对」完成逐字节回滚**；恢复后重开验证内容一致。未测：编辑器仍打开（会话未关）时恢复是否会被内存态覆盖、以及并发人工修改的检测（M1 里按"先关会话"策略实现，并在 `03-技术方案` §8 标注）。

**存储约定**：以上探针全部位于工作区根 `.eir_tmp/`（不进仓库、不提交）；正式基线板将在 M1 放入仓库 `cases/_baseline/board/`（文件夹工程，含 `board.eprj3` 索引、`sch/`、`pcb/`），`blocks.yaml` 与 `tests.yaml` 位于 `cases/_baseline/`。

---

## API-13 · 快照读取通道：JLCEDA 网表 JSON 结构、Source `get` 字段、枚举方式（2026-12-20 实测，M1 W1）

用于 `src/eir/snapshot.py`（`eir snapshot`）；在 wire 探针工程（R1 + `NET_A/NET_B`）上实测：

**① 器件枚举只能走网表，Source 类没有"列出全部器件"的接口**

- `doc api --class-name SCH_SourcePrimitiveComponent` 方法全集：`add / addCbbSymbolFromFile / addCbbCircuitFromFile / addNetFlag / update / updateAttribute / replace / remove / removeNetFlag / get`（无 getAll）。
- `SCH_SourcePrimitiveWire`：`add / remove / removePinWires`；`SCH_Netlist`：`getNetlist / setNetlist`。
- 因此：先 `getNetlist('JLCEDA')` 取 `components` 各键的 `props.Designator` 作为位号清单，再逐位号 `sch_SourcePrimitiveComponent.get({projectId, schematicName, pageName, designator})`。

**② `getNetlist('JLCEDA')` 的 JSON 结构（`version = "2.0.0"`）**

- 顶层键：`version / projectId / components / designRule / differentialPair / netClass / equalLengthNetGroup / differentialPairGroups`。
- `components` 是对象映射而非数组：键为内部 id（探针里为 `gge1`，与器件的 `Unique ID` 属性一致），值为 `{props, altLibs, pinInfoMap}`。
- `props` 示例键：`Designator / Value / Device / DeviceName / Symbol / Footprint / FootprintName / Manufacturer Part / Supplier Part / LCSC Part Name / Supplier Footprint / JLCPCB Part Class / Unique ID / Add into BOM / Convert to PCB / ...`。
- `pinInfoMap` 以引脚号为键：`{"1": {"name":"1","number":"1","net":"NET_A","pinClass":"","pinDifferentialPairClass":"","props":{...}}, ...}`；**引脚→网络标签**从这里取（未连接 `net` 为空串）。
- 该调用需要原理图页激活 + `waitForAllDocsConsistent` + 约 1.2 s 延时（同 API-7）。

**③ `sch_SourcePrimitiveComponent.get` 返回**

- 键：`primitiveId / designator / x / y / rotation / mirror / subPartName / properties / pins`。
- `properties` 键（约 30 个）：`LCSC Part Name / Supplier Part / Manufacturer / Manufacturer Part / Supplier Footprint / JLCPCB Part Class / Datasheet / Supplier / Add into BOM / Convert to PCB / Symbol / Designator / Footprint / 3D Model / 3D Model Title / 3D Model Transform / Type / Value / Tolerance / Power(Watts) / Voltage-Supply(Max) / Temperature Coefficient / Operating Temperature / Name / Description / Device / Unique ID / Reuse Block / Group ID / Channel ID`。
- `pins[]`：`{pinNumber, pinName, x, y, side, ...}`（绝对坐标）。

**④ `eir snapshot` 实跑结果（wire/DeltaProbe）**

- 单次耗时约 4 s（headless open → 轮询树 → 激活 P1 → 等一致 → 取网表 → 逐器件 get → close）。
- 结果：`components=1`（R1，`uniqueId=gge1`，`device=bab4aa4031552ccc`，`symbol=e2236abea43481c2`，`footprint=2815013b9ea7f46a`，`manufacturerPart=0603WAF1002T5E`），`pins=2`（`R1.1→NET_A`、`R1.2→NET_B`），`nets=2`（identity = `sha256(sorted(endpoints))`）。
- **连续两次运行：四哈希全部相同**（raw `4d1343db…`、semantic `8340c14c…`、intent `538d4bf3…`、protected `4f53cda1…`），除 `provenance.capturedAt` 外快照主体逐字段一致。

---

## API-14 · 正式基线工程落地与模板告警修复（`cases/_baseline/board/`，2026-12-20）

**① 生成**

官方 `easyeda/easyeda-eprj3-skill` v2.2.13 的 `scripts/init.js`：
`node scripts/init.js --dir <REPO_ROOT>/cases/_baseline/board --name board` → 5 个文件（`board.eprj3`、`sch/Schematic1/P1.esch2`、`Schematic1.ecfg`、`Schematic1.evar`、`pcb/PCB1.epcb2`）。
UUID：Board1 `c69f5b4abbdfd6d4`、Schematic1 `094c7949429c52df`、P1 `a21a8c5e6aa4d248`、PCB1 `94cfdfeaa814cb10`。

**② 模板在 4.1.128 校验下的 6 error + 1 warning 与修复（只改模板缺陷，不动电路语义）**

| # | 文件 / 记录 | 告警 | 修复 |
|---|---|---|---|
| 1 | `P1.esch2` · SYMBOL 段内 `OBJ` id `e727`（A4 图框 Logo，`content: blob:56eab…`） | error `REF_DANGLING`（BLOB 不存在） | 删除该 OBJ 行。官方 `scripts/tools/extract-example.js` 对同一行也是直接丢弃；图框其余内容保留，仅少 Logo 图 |
| 2 | `P1.esch2` · SCH_PAGE 文档段 | warning `COMPANION_MISSING`（缺 `CANVAS`） | 在该段 `DOCHEAD` 后插入一行 CANVAS（见下方代码块） |
| 3 | `PCB1.epcb2` · `PREFERENCE` | error `SCHEMA_REQUIRED` 缺 `preferenceConfig` | 载荷补 `"preferenceConfig":"user"`（取格式技能 PCB 示例的合法取值） |
| 4–7 | `PCB1.epcb2` · `PRIMITIVE`（`["PRIMITIVE","DRC",0]`、`PROHIBITEDREGION`、`BOARDSHAPE`、`PARTITION`，层 0） | error `SCHEMA_REQUIRED` 缺 `display`（4 条） | 各补 `"display":true`，保留原 `color` |

第 2 项插入的行（与同文件 SYMBOL 段 CANVAS 写法一致）：

```
{"type":"CANVAS","ticket":1,"id":"CANVAS"}||{"originX":0,"originY":0,"yAxisDirection":"up"}|
```

修复后 `format validate`：
- `P1.esch2` → `ok=true`，`error 0 / warning 0 / info 1`（info 为 `REF_UNVERIFIABLE`：`META.schematic` 指向工程内另一文档，单文件校验固有）。
- `PCB1.epcb2` → `ok=true`，`error 0 / warning 0 / info 1`（`META.board` 跨文档同理）。
- `board.eprj3` 是 folder 清单 JSON（不是记录流），`format validate --file` 报 `UNSUPPORTED_FORMAT` 属预期，不适用单文件校验。

**③ 客户端打开与工具验证（headless，会话已关闭）**

- `open --path …/cases/_baseline/board/board.eprj3 --headless true` 成功；`waitForReady` + 轮询后读到 Board1 / `Schematic1:P1: a21a8c5e6aa4d248` / PCB1；P1 `openDocument` + `waitForDocumentReady=true`。
- 网表：`getNetlist('JLCEDA')` v2.0.0 `components=0`；`getNetlist('Protel2')` 20 字符（仅头）。`getPersistState` → `{isFolder:true,pendingDocs:[],pendingManifest:false}`。
- **打开+关闭前后 5 文件 `(size, sha256)` 逐字节不变**（本次连 `ecfg` 也未改写，与 API-10 首次生成的探针不同）。
- `python -m eir doctor --project cases/_baseline/board` → exit 0（4.1.128、connected=true、HALF_OFFLINE、local-folder）。
- `python -m eir snapshot --project cases/_baseline/board` → exit 0，`components=0 / pins=0 / nets=0`；四哈希：raw `sha256:1873faee…`、semantic `sha256:9efd1fb5…`、intent `sha256:74234e98…`（空 blocks）、protected `sha256:4f53cda1…`；运行后仓库文件哈希不变（只读）。

**④ 现状**：`cases/_baseline/board/` 为**干净的空模板工程**（电路尚未填充，`blocks.yaml` / `tests.yaml` 未建）。按 `docs/04` §0 填充电路（POWER_INPUT / LDO_RAIL / POWER_INDICATOR / BUZZER_DRIVER + TP1–TP3）是下一步。

---

## API-15 · 基线电路填充（`cases/_baseline/board/`）：16 器件 / 8 网络 + 渲染自查（2026-12-20）

**① 器件选型（对齐 `docs/04` §0 四个功能块 + TP1–TP3）**

| 位号 | 器件名 | LCSC | 封装 | 连接与作用 |
|---|---|---|---|---|
| J1 | KH-TYPE-C-2P | C2919656 | USB-SMD_KH-TYPE-C-2P | 2P 电源 Type-C：pin1 VCC→VBUS_IN；pin2 GND、pin3/4 EP→GND |
| F1 | JK-SMD1210-110-12 | C2680516 | F1210 | 1210 PTC（1.1A hold / 12V）：pin1→VBUS_IN，pin2→5V |
| D1 | PESD5V0S1BA | C2827694 | SOD-323 | 双向 TVS 5V：pin1→VBUS_IN，pin2→GND |
| U1 | AMS1117-3.3 | C2891839 | SOT-223 | pin1 ADJ(GND)→GND；pin2/pin4 VOUT→3V3；pin3 VIN→5V |
| C1 | CL21A106KAYNNNE | C2980800 | C0805 | 10uF / 25V 输入电容：pin2→5V，pin1→GND |
| C2 | CL21A106KAYNNNE | C2980800 | C0805 | 10uF / 25V 输出电容：pin2→3V3，pin1→GND |
| C3 | CL10B104KB8NNNC | C1591 | C0603 | 100nF / 50V 输出去耦：pin2→3V3，pin1→GND |
| R1 | 0603WAF1001T5E | C21190 | R0603 | 1kΩ 限流：pin1→LED_A，pin2→3V3 |
| LED1 | KT-0603R | C2286 | LED 0603 红色 | pin1 A→LED_A，pin2 K→GND |
| R2 | 0603WAF1001T5E | C21190 | R0603 | 1kΩ 基极电阻：pin1→BUZZ_IN，pin2→BUZZ_B |
| Q1 | MMBT3904 | C2931710 | SOT-23 | pin1 B→BUZZ_B；pin2 E→GND；pin3 C→BUZZ_C |
| BZ1 | MLT-8530 | C9900000449 | BUZ-SMD 8.5×8.5 | pin1 +→3V3；pin2 −→BUZZ_C；pin3/4 NC 不接网络 |
| D2 | 1N4148W | C2892570 | SOD-123 | 续流二极管：pin2 A→BUZZ_C，pin1 K→3V3 |
| TP1 / TP2 / TP3 | 5019 | C238131 | CONN-SMD_5019 | 单脚测试点：TP1→5V，TP2→3V3，TP3→BUZZ_IN |

设计取舍：J1 用 2P 电源专用 Type-C（无 CC 引脚），因此不需要 CC 5.1k 下拉电阻，功能块成员与 `docs/04` §0 的 J1/D1/F1 严格一致；BZ1 的 NC 脚（3/4）不接网络；TP3 接 BUZZ_IN 作为蜂鸣器驱动外部控制输入（T2 删驱动块后 BUZZ_IN 成为单端网络，对应 `docs/04` T2 的悬空处理要求）。

**② 目标网络（8 个，34 个已连引脚 + BZ1.3/4 未连）**

| 网络 | 引脚数 | 端点 |
|---|---|---|
| VBUS_IN | 3 | J1.1, F1.1, D1.1 |
| 5V | 4 | F1.2, C1.2, U1.3, TP1.1 |
| GND | 10 | J1.2, J1.3, J1.4, D1.2, C1.1, U1.1, C2.1, C3.1, LED1.2, Q1.2 |
| 3V3 | 8 | U1.2, U1.4, C2.2, C3.2, R1.2, TP2.1, BZ1.1, D2.1 |
| LED_A | 2 | LED1.1 (A), R1.1 |
| BUZZ_IN | 2 | TP3.1, R2.1 |
| BUZZ_B | 2 | R2.2, Q1.1 (B) |
| BUZZ_C | 3 | Q1.3 (C), BZ1.2 (−), D2.2 (A) |

**③ 写入与验证（headless）**

- 写入：16 次 `sch_SourcePrimitiveComponent.add` 全 ok；34 段 `sch_SourcePrimitiveWire.add`（line + net）全 ok、0 失败；`waitForPersistReady` 1 226 ms、`pendingDocs: []`；`sch_Document.save()` → true。
- 布局自查：`sch_Document.checkComponentOverlaps()` → `overlaps: 0, uncheckedComponents: 0`；同会话 `renderRegion` 出图确认各引脚网络名可见。
- `format validate`：`P1.esch2` 仍 `ok=true`、error 0 / warning 0 / info 1（跨文档 `META.schematic`）；`PCB1.epcb2` 未变、仍通过。
- 磁盘：`P1.esch2` 67 068 → **512 297 B**（写入 16 个器件并内嵌其 SYMBOL / FOOTPRINT / DEVICE 文档）；`board.eprj3` sha 变化（大小 1 698 B 不变，索引时间戳）；`pcb/PCB1.epcb2`、`ecfg`、`evar` 不变。
- 关闭会话后重开：`getNetlist('JLCEDA')` → `components=16`，8 个网络及每网引脚数与上表逐一吻合（GND 10、3V3 8、5V 4、VBUS_IN 3、BUZZ_C 3、LED_A 2、BUZZ_B 2、BUZZ_IN 2）。
- `eir snapshot` 连续两次：`components=16`、`pins=36`（34 已连 + BZ1.3/4 未连）、`nets=8`；四哈希两次一致：raw `sha256:41f0bc10…`、semantic `sha256:dac0d946…`、intent `sha256:74234e98…`（空 blocks）、protected `sha256:4f53cda1…`；两次主体除 `provenance` 外逐字段一致；snapshot 只读，目录文件哈希不变。

**④ 新 API 事实：`sch_Document.renderRegion` 可在 headless 出图**

`sch_Document.renderRegion({ projectId, schematicName, pageName, region: { minX, minY, maxX, maxY }, format: 'png' | 'svg', width })` 在 headless 会话 + 已 `openDocument` 图页时可用（先 `waitForDocumentReady` + `waitForAllDocsConsistent`）：`value` 是 File 对象（`name: 'region.png'`、`size`），`arrayBuffer()` 取字节后在脚本内 base64 回传。本次区域 `{minX:20,minY:240,maxX:960,maxY:800}`、`width:1400` → 68 486 B PNG；常用于布局/重叠的人工复核。

**⑤ 现状**：基线电路已填充（16 器件 / 8 网络），`blocks.yaml` 与 `tests.yaml` 尚未创建（下一步）。

---

## API-16 · 基线 `blocks.yaml`（blocks/v1）与带意图快照（2026-12-20）

**① `cases/_baseline/blocks.yaml`（4 块 / 8 个 require，对齐 `docs/03` §4 与 `docs/04` §0）**

| 块 | intent | members | ports（net） | requires（断言类型） |
|---|---|---|---|---|
| `POWER_INPUT` | `usb_c_power_entry` | J1, D1, F1 | VBUS→VBUS_IN, RAIL→5V, GND→GND | `esd_protection`: `path_matches` VBUS→GND through `{ ref: D1 }` |
| `LDO_RAIL` | `ldo_3v3_regulator` | U1, C1, C2, C3 | VIN→5V, VOUT→3V3, GND→GND | `no_reverse`: `nets_not_equivalent`(VIN,VOUT)；`input_cap` / `output_cap`: `path_matches` through `{ kind: capacitor }` |
| `POWER_INDICATOR` | `power_on_indicator` | R1, LED1 | VIN→3V3, GND→GND | `current_limit`: `all[ path_matches through [R1, LED1], no_bypass_path must_pass_through [resistor] ]`；`polarity`: `path_matches through [R1, { ref: LED1, pin_role: anode }]` |
| `BUZZER_DRIVER` | `npn_buzzer_driver` | Q1, BZ1, D2, R2 | CTRL→BUZZ_IN, VCC→3V3, GND→GND | `base_resistor`: `path_matches` CTRL→GND through [R2, Q1]；`flyback_diode`: `path_matches` VCC→GND through [{ ref: D2, pin_role: cathode }, Q1] |

TP1/TP2/TP3 按 `docs/04` §0 不入块（回归断言对象）。所有 require 的 `from/to/through` 顺序按实际拓扑（`3V3 → R1 → LED1 → GND`）。

**② 带 blocks 的 `eir snapshot` 实跑（相对路径传入）**

```
python -m eir snapshot --project cases/_baseline/board --blocks cases/_baseline/blocks.yaml --out snap.json
```

- 连续两次 exit 0，`components=16 / pins=36 / nets=8`；两次主体除 `provenance` 外逐字段一致。
- 四哈希两次一致：raw `sha256:41f0bc10…`（不变）、semantic `sha256:dac0d946…`（不变）、**intent `sha256:425930380444fd6fe4352820d1a80b66db20890d2e060fd8f190c12c082e7825`**（由空 blocks 的 `74234e98…` 变为该值）、protected `sha256:4f53cda1…`。
- 复核：对 YAML 做 `json.dumps(sort_keys=True, separators=(",",":"))` 后取 sha256，与 snapshot 的 intent 完全一致（`42593038…`）；快照 `blocks` 段即解析后的 YAML（4 块、端口 net 列表与 require id 列表齐全）。
- 语义：`intent` 只随 blocks 文档变化；`raw` / `semantic` 未受影响；snapshot 只读，仓库文件哈希不变。

**③ 顺带修掉的真实 bug：相对工程路径未绝对化导致 `E_TREE_NOT_READY`**

- 现象：`--project cases/_baseline/board` 时 `lceda-pro open --path` 收到相对路径（`cases\_baseline\board\board.eprj3`，会话记录可见），工程树 16 s 内不就绪，两次都报 `E_SNAPSHOT_FAILED: E_TREE_NOT_READY`；绝对路径则正常。
- 根因：`adapter.resolve_project_index()` 对目录返回 `hits[0]`（相对路径原样返回）。修复：`Path(project).expanduser().resolve()`，返回绝对 index 路径。
- 回归：`tests/test_snapshot.py` 新增 `RelativeProjectPathTest`（相对目录/相对 index 均解析为绝对路径）；总单测 **26 项通过**；修复后相对路径 `eir snapshot --blocks` 两次成功。

---

## API-17 · blocks/v1 断言引擎 + 基线 `tests.yaml` 回归实测（2026-12-20）

**① 冻结的判定语义（`src/eir/graph.py` / `assertions.py` / `blocks.py` / `diff.py`）**

- 器件 `kind`：位号前缀优先（`R/C/L/D/Q/U/J/CN/BZ/BEEP/TP/F/SW/Y/X`，`LED` 先于 `L`；兜底按 `lcscPartName`/`deviceName`/`MPN` 关键词）；不看坐标/阻值/容值。
- `pin_role`：`A`/`+`→anode，`K`/`-`→cathode，`B`→base，`C`→collector，`E`→emitter，`G/D/S`→gate/drain/source；`pin_role` 约束路径的**进入引脚**。
- `path_matches`：在 scope（有 block = 仅 `members`；无 block = 整份快照）内，从 `from` 到 `to` 的简单路径，其元件序列必须**恰好等于** `through` 列表（不允许夹带未列元件）。因此 `input_cap` 是“5V–GND 直接有电容”，不会被 `5V→U1→3V3→C2` 误满足；`through` 省略 = 任意路径。
- `no_bypass_path`：枚举 scope 内 `from→to` 全部简单路径，每条都必须按序涵盖 `must_pass_through`（子序列）；任一路径绕过→FAIL（`evidence.violating_path`）；零路径→FAIL；枚举截断（>500 条）且未发现违规→SKIP（不静默 PASS）。
- `pin_connected`：`pin`（`REF.PIN`）→ net identity，与 `net`/`port`/`identity` 目标 identity 比较；pin 不存在 / 未连 / 目标不可解析→FAIL。
- `net_equivalent` / `nets_not_equivalent`：两侧表达式解析为端点集合 identity 后比较（显示名无关）；任一侧不可解析→FAIL。
- `diff_allowlist`：比较 before/after 快照（元件按 `ref` + device/symbol/footprint/value/MPN/Supplier Part/pinNumbers；网络按端点集合 identity）；每个 diff 对象必须被 `allow` 覆盖。`allow` 条目：`{ref: X}`、`{endpoints: [...]}`（或 `{net: [...]}`）、`{kind: component}` / `{kind: net}`（通配该类）；缺 `before` → SKIP（`capability: diff.before`）。
- 组合器与能力门：`all` 任一 FAIL→FAIL，否则任一 SKIP→SKIP；`any` 任一 PASS→PASS，否则任一 SKIP→SKIP；断言带 `capability` 且状态 ≠ `available` → SKIP（不降级 PASS）。

**② `blocks.lint_blocks`（基线 `blocks.yaml` 0 error / 0 warning）**

检查：block id 唯一、members 非空且在快照存在、块内/跨块重复成员、端口 id 唯一且 `net` 能在快照网络标签解析、require id 块内唯一、六类断言及 `all`/`any` 结构、`port`/`pin`/`net`/`identity` 表达式可解析、选择器 `ref` 必须属该块成员、`pin_role` 合法、`diff_allowlist` 条目形状。错误码：`E_BLOCKS_EMPTY` / `E_BLOCK_ID_DUP` / `E_BLOCK_NO_MEMBERS` / `E_MEMBER_UNKNOWN` / `E_MEMBER_DUP` / `E_MEMBER_CROSS_BLOCK_DUP` / `E_PORT_INVALID` / `E_PORT_ID_DUP` / `E_PORT_UNRESOLVED` / `E_REQUIRE_ID_DUP` / `E_ASSERT_UNKNOWN_TYPE` / `E_ASSERT_INVALID` / `E_ASSERT_PORT_UNKNOWN` / `E_ASSERT_PIN_UNKNOWN` / `E_ASSERT_PIN_UNCONNECTED` / `E_ASSERT_NET_UNKNOWN` / `E_ASSERT_REF_NOT_MEMBER` / `E_ASSERT_PIN_ROLE_UNKNOWN`；warning：`W_BLOCK_NO_INTENT` / `W_PORT_NO_ROLE` / `W_ASSERT_KIND_UNKNOWN`。实跑 `eir intent lint` 基线：`ok=true`、errors 0、warnings 0。

**③ 基线 `cases/_baseline/tests.yaml`（regression/v1，4 个测试）**

| id | 检查内容 |
|---|---|
| `RG-LDO` | `5V`≠`3V3`；U1.3=5V、U1.1=GND、U1.2/U1.4=3V3；`path_matches` 5V–GND 经 C1、3V3–GND 经 C2、3V3–GND 经 C3 |
| `RG-PROTECT` | J1.1=VBUS_IN、J1.2=GND；D1 跨 VBUS_IN–GND；F1 串 VBUS_IN–5V；VBUS_IN≠GND、5V≠GND |
| `RG-INDICATOR` | 3V3→R1→LED1(进入脚 anode)→GND；R1.2=3V3、LED1.1=LED_A、LED1.2=GND |
| `RG-TESTPOINT` | `require_components: [TP1, TP2, TP3]`；TP1.1=5V、TP2.1=3V3（TP3 不锁网络，兼容 T2 删除驱动块后的单端处理） |

套件结构：`require_components` / `require_nets`（可选存在性检查）+ `assert`（六类断言/组合器）；任一 FAIL 整轮 FAIL。`load_suite` 拒绝空测试列表、缺 id、重复 id、无任何检查项的条目。

**④ 实跑（真实基线快照：16 器件 / 36 引脚 / 8 网络）**

- `python -m eir intent lint --snapshot … --blocks cases/_baseline/blocks.yaml` → exit 0，errors 0 / warnings 0。
- `python -m eir intent run --snapshot … --blocks …` → exit 0，**total 8 / pass 8 / fail 0 / skip 0**（`POWER_INPUT.esd_protection`、`LDO_RAIL.no_reverse/input_cap/output_cap`、`POWER_INDICATOR.current_limit/polarity`、`BUZZER_DRIVER.base_resistor/flyback_diode`）；输出含 `compiled`（端口 net→identity、members ref→kind）。
- `python -m eir regression run --suite cases/_baseline/tests.yaml --after …` → exit 0，**total 4 / pass 4 / fail 0 / skip 0**。
- **N1 反例**：从快照移除 C2（及其引脚）再跑同一套件 → exit 1，`RG-LDO` **FAIL**（`path_matches C2` 无路径），其余 3 条 PASS。
- 单测：新增 `tests/test_assertions.py` **24 项**（graph/kind/pin_role、六类断言正反例、组合器三态、能力门、lint、compile、`evaluate_blocks`、regression、CLI）；全仓 **50 项通过**。

**⑤ CLI（替换原 `intent` / `regression` 占位）**

- `eir intent lint --snapshot <snap.json> --blocks <blocks.yaml> [--out]` → 0 无 error / 1 有 error / 3 输入非法
- `eir intent run --snapshot <snap.json> --blocks <blocks.yaml> [--out]` → 0 PASS / 1 FAIL / 2 SKIP
- `eir regression run --suite <tests.yaml> --after <snap.json> [--before <snap.json>] [--out]` → 0 PASS / 1 FAIL / 2 SKIP

**⑥ 尚未实现（保持占位）**：`eir intent test --suite cases/intent/`（I1–I6 正反例夹具与 G9）、`plan/apply/verify/loop/replay/golden/matrix/export`。

---

## API-18 · `changeset/v1` 与事务执行器 `executor` 实测（2026-12-20）

**① 实现落点**

- `src/eir/changeset.py`：`validate`（schema、7 种 op、pre/postconditions、protectedObjects、blockUpdates、allowlist）；`check_preconditions`（基线四哈希 + projectId → `E_BASELINE_DRIFT`；components_absent/present；capability；新增器件必须归块 → `E_ORPHAN_COMPONENT`；未知块 → `E_BLOCK_UNKNOWN`）；`apply_block_updates`（变更单的临时块声明更新，供 `intent_pass` 使用）；`protected_state` / `protected_hash`（footprint / net(anchor) / no_connect / board_outline）。
- `src/eir/executor.py`：`backup_project` / `restore_project`（源文件清单 + sha256 + 逐字节恢复，备份目录在工程外）；`apply_transaction`（基线快照 → 前置条件 → 备份 → 逐条写入 + 读回 → 落盘等待 → 后置快照 → postconditions → 提交清理/失败回滚）；`SUPPORTED_INJECTIONS = readback_mismatch | persist_timeout | rollback_fail | netlist_export_fail`。
- `src/eir/cli.py`：`eir apply --project <dir> --changeset <json> [--blocks <yaml>] [--suite <yaml>] [--capabilities <json>] [--backup-root <dir>] [--inject <kind>] [--out <json>]`；`changeset` 校验错误退出码 3，运行期/postcondition 失败回滚后退出码 1，回滚失败退出码 4。
- 单测：`tests/test_changeset.py`（17 项）+ `tests/test_executor.py`（11 项）；全仓 **78 项通过**。

**② 真实客户端实测（均在仓库外副本，基线仓库未改动）**

| 场景 | 结果 |
|---|---|
| **T1-R2 完整 apply**（加 R10+LED2，串联 3V3→R10→LED2→GND，`blockUpdates` 归入 `POWER_INDICATOR`，`protectedObjects` footprint J1，5 条 postconditions） | exit 0，`state=COMMITTED`；6 op 全成功：R10 pid `93bdb881c41cee59`、LED2 pid `20902b1eba2bedbd`，4 条导线读回网表通过；`components 16→18`、`pins 36→40`、`nets 8→9`；`bom_delta/intent_pass/regression_pass/protected_unchanged/diff_allowlist` 全 PASS；备份已清理。raw `41f0bc10…→bfa49af4…`，semantic `dac0d946…→1b441dcb…`，intent/protected 不变。 |
| **幂等重放（同 ops 对新基线）** | exit 0；6 个 op 全 `noop`；`bom_delta add0`、`diff_allowlist allow=[]` PASS；raw/semantic 前后完全相同（`bfa49af4…` / `1b441dcb…`）。 |
| **运行期失败回滚（E3/F1 基础）** | 变更单 op1 `ensure_component R10` 成功、op2 `set_property R99` 失败 → exit 1，`E_COMPONENT_NOT_FOUND`，`terminal=rolled_back`、`rolledBack=true`、`restoredRawHash == 基线 raw`（`41f0bc10…`），备份目录保留。 |
| **基线漂移（E5 实测）** | 外部给副本 `.ecfg` 追加 1 字节后应用旧变更单 → exit 3，`E_BASELINE_DRIFT`（`mismatched.raw` 给出 expected/actual），零写入、未创建备份、人工改动仍在。 |
| **`--inject readback_mismatch`** | op1 写入后注入读回不一致 → exit 1，`E_READBACK_MISMATCH`、`rolled_back=true`、raw 恢复基线。 |
| **`--inject rollback_fail`** | op1 写入、op2 失败且跳过恢复 → exit 4，`E_ROLLBACK_FAILED`、`terminal=rollback_failed`、备份目录保留（用于 E7/F5）。 |
| **`--inject persist_timeout`** | 跳过落盘等待但继续后置快照 + 目录 raw 校验 → exit 0；`degraded=[{capability: persist.barrier, state: degraded, …}]`，`raw_hash.directoryMatchesSnapshot=true`，后置条件空列表视为 PASS。 |
| **`replace_component` + `ensure_net_label`** | R1 `0603WAF1001T5E(1k)→0603WAF1002T5E(10k)` 成功：`primitiveId=08aa964c12505e41` 不变、device/MPN/Value 变化、原连线保留（R1.1 仍在 LED_A、R1.2 仍在 3V3）；`ensure_net_label TEST_LBL` 返回 pid `44d200acfd6035a4`，两 op COMMITTED。 |
| **`disconnect_pin`** | `LED2.2` 原接 GND：`removePinWires` 删除 1 段线，返回 `removedWires=1`，重读网表该脚 net 为空；exit 0。 |

**③ 实测中发现并处理的时序/协议细节**

1. **本地工程 `projectId` 随路径变化**：同一份文件复制到另一目录后 projectId 不同（`69541f8e…` → `f358cec0…`），即使 raw hash 完全相同；因此变更单的 `baseline.projectId` 绑定工程路径，复制工程后应用旧变更单会得到 `E_BASELINE_DRIFT`（这是预期拦截；为新副本生成变更单需重新 `eir snapshot`）。
2. **关闭会话后立即重开偶发 `E_TREE_NOT_READY`**：写事务关闭 headless 会话后马上 `snapshot` 可能拿到空工程树。处理：`snapshot.take_snapshot` 对 `E_TREE_NOT_READY` 最多重试 3 次（间隔 2 s）；executor 打开会话/准备也最多重试 3 次（间隔 2 s），关闭后等待 1 s。重试后连续成功。
3. **`blockUpdates` 作用域**：`intent_pass` 对 `apply_block_updates(before.blocks, blockUpdates)` 的结果求值（例如 T1 将 LED2/R10 临时并入 `POWER_INDICATOR`），因此新器件会进入断言作用域；`snapshot.hashes.intent` 仍对应磁盘 `blocks.yaml`（变更单不写该文件）。
4. **空 `postconditions`**：按空真处理为 PASS（无声明则不做提交门槛），而不是 SKIP。
5. **`protectedObjects` 与基线 protected 哈希**：`baseline` 四哈希直接取裸快照四哈希（其中 protected 为空选集哈希）；`protected_unchanged` 在 before/after 上按 `protectedObjects` 选集重算状态并比对。仅声明 `board_outline` 时降级为 SKIP 并写入 `degraded`（PCB 源数据 alpha）。
6. **`ensure_net_label` 局限（V1 如实声明）**：客户端 `SCH_SourcePrimitiveAttribute` 只有 `addNetLabel/updateNetLabel/removeNetLabel`，无 list/get，无法判断同位置是否已存在同名标签；V1 仅调用 `addNetLabel` 并校验返回值中的 net，因此不是严格幂等的 ensure（对已修改基线重复应用会再次添加标签）；主要路径（T1/T2）通过 `ensure_connection` 的 `wire.net` 命名网络，不依赖该 op。

**④ 未覆盖/仍待做**：`--inject netlist_export_fail` 代码路径为写前能力门（尚无真实故障注入实测）；`external_edit`（运行中人工修改）尚未实现为注入项；`plan/verify/loop/replay/golden/matrix/export` 仍为占位；未关闭编辑器会话时的恢复行为未测（设计上要求先关会话）。

---

## API-19 · M1 W2–W3：`eir plan` / 闭环 `loop` / `replay` / `intent test` / 并发修改检测（2026-12-20）

**① 基线绑定修正：`projectId` 不参与漂移判定**

- 发现：本地文件夹工程的 `projectId` 随绝对路径变化（同一份文件复制到另一目录，raw/semantic 哈希相同而 projectId 不同）；此前硬校验会让"仓库克隆到评委路径 / 临时副本 / 重放"全部误报 `E_BASELINE_DRIFT`。
- 修正：`changeset.check_preconditions` 只用四哈希（raw/semantic/intent/protected）判定基线内容一致；`baseline.projectId` 保留作追溯。apply 报告新增 `baselineProjectIdMatches`（仅信息，不阻断）。
- 实测：把 `exec_lab` 的 T1-R2 变更单（对 `portable_board` 不同路径）直接 apply → exit 0 COMMITTED，`baselineProjectIdMatches=false`、6 op 全部通过。离线重放/提交轨迹因此可跨路径复现。

**② `eir plan`（`src/eir/planner.py` + CLI）**

- 内置 T1 两轮模板：请求含"指示灯 + 3V3/电源"时，无诊断 → r1 仅加 LED2 并直连 3V3/GND（故意无电阻，供 `current_limit` 拦截）；诊断含 `current_limit`/限流 → r2 加 R10(0603WAF1001T5E)+LED2，串联 `3V3→R10→LED2→GND`，`blockUpdates` 归入 `POWER_INDICATOR`。
- 自动生成 `baseline`（四哈希+projectId）、`preconditions`（hashes_match / editor_active / components_absent 或 present）、`protectedObjects`（存在 J1 则 footprint:J1）、`postconditions`（bom_delta / intent_pass / regression_pass / protected_unchanged / diff_allowlist），并调用 `changeset.check_preconditions` 拒绝孤儿器件（含 `"不声明块"` 负例触发 `E_ORPHAN_COMPONENT`）。
- 通用 `--spec plan.json`：提供 `operations`（可带 `blockUpdates`/`protectedObjects`/`preconditions`/`postconditions`），缺省的门禁按操作推导；同样做 schema + 孤儿校验。
- 单测 `tests/test_planner.py` 7 项：r1/r2 操作、孤儿负例、未知请求 `E_NOT_SUPPORTED`、spec 默认 postconditions、spec 孤儿拒绝、round/id 校验。

**③ 闭环控制器 `loop.py` + `eir loop` / `eir replay`**

- 规则：每轮从基线快照重算；`plan_fn` 默认 `planner.plan_changeset`；`apply_transaction` 提交且无失败断言 → `PASSED`；`E_POSTCONDITION_FAILED` 且含 postconditions → 视为 ROLLED_BACK 并抽取失败断言 → `build_diagnosis`（`{code, rule, block, severity, message, evidence, fix_hint, closure, failures, failedCount, signature}`）；同签名连续两轮 → `E_SIGNATURE_STUCK`；失败数未严格下降 → `E_NOT_CONVERGING`；修正轮仅允许失败块/闭包 refs（含 `blockUpdates.addMembers` 新增成员）否则 `E_OUT_OF_CLOSURE`；达 `max_iters` → `E_MAX_ITERS`、`notConverged=true`、exit 1；非收敛退出前按基线备份恢复并校验 raw 哈希；并发修改/回滚失败不恢复以保护现场。
- 实测（仓库外副本）：T1 请求"在 3V3 上加一个电源指示灯。"，`max-iters 5` → exit 0，`state=PASSED`、`rounds=2`；r1 `ROLLED_BACK` + `POWER_INDICATOR.current_limit` FAIL + diagnosis signature `sha256:56366213…`，r2 `COMMITTED`；产物 `trajectory.json` / `report.json` / `round-1.*` / `round-2.*`。
- `eir replay --project <clean-copy> --trajectory trajectory.json`：r1 重放得到同一 `E_POSTCONDITION_FAILED` 与同一 `diagnosisHash`（`sha256:bdb430ab…`）；r2 COMMITTED，`semantic/intent/protected` 哈希与后置条件状态与记录一致。注意 r2 `raw_hash` 不要求一致（`rawHashEqual=false`）：本地工程索引/清单含时间戳，重放后字节不必逐字节相同；判据是语义等价 + 后置条件一致。
- CLI 默认：`--blocks`/`--suite` 未传且 `cases/_baseline/blocks.yaml` / `tests.yaml` 存在时自动采用；`loop --out DIR` 落盘轨迹与每轮变更单/结果。
- 单测 `tests/test_loop.py` 6 项：诊断结构/闭包/签名稳定性、闭包拒绝 `E_OUT_OF_CLOSURE`、模拟两轮收敛、`E_MAX_ITERS`、`E_SIGNATURE_STUCK`、第二轮回退越界在 apply 前被拒。
- 案例：`cases/t1-indicator/request.md` + `run.py` / `run.sh`；在临时副本跑 loop 与同路径重置后的 replay，断言 r1 `current_limit` FAIL / r2 COMMITTED / replay 两轮一致（脚本不修改仓库内基线）。端到端实跑（12/20）：`T1 indicator-loop PASS rounds=2 …`、`T1 replay PASS rounds=2 …`；本机总耗时约 **11 分 16 秒**（14 次 headless open × ~27–30 s + 轮次读网表等待），属客户端当前性能，不是逻辑阻塞。

**④ `eir intent test`（`src/eir/intenttest.py` + `cases/intent/suite.yaml`）**

- 夹具格式 `intent-fixtures/v1`：内联紧凑快照 `parts`（ref / pins[{number,name,label}] / 可选 value）由加载器规范化为 `snapshot/v1`；`diff_allowlist` 使用 `before` + `after`；每项声明 `type` / `expect(PASS|FAIL)` / `assertion`。
- `cases/intent/suite.yaml` 12 条夹具：`path_matches`（串联正向 / LED 反接负向）、`no_bypass_path`（仅电阻路径正向 / LED2 直连旁路负向）、`pin_connected`（R1.2→LED_A 正向 / R1.2→GND 负向）、`net_equivalent`（两 pin 同网正向 / 不同网负向）、`nets_not_equivalent`（不同网正向 / 同网负向）、`diff_allowlist`（仅 R2+网络正向 / R1 值被改未列白名单负向）。
- 实跑：`python -m eir intent test --suite cases/intent --format md` → exit 0，**12/12 fixtures correct，6/6 types covered**；JSON 输出含每项 actualType/expect/actual/passed、覆盖统计与 `ok`。
- 单测 `tests/test_intenttest.py` 7 项：套件 12/12、负例由本类型判 FAIL、错误 expect、缺少负例覆盖、非法 shape、CLI md/json、坏路径 exit 3。

**⑤ 并发修改检测与 `external_edit` 注入（`executor.py`）**

- 写前检查：`raw_hash(project) != before.hashes.raw` → `E_BASELINE_DRIFT`（exit 3、`stage=pre_write`、零写入，不覆盖外部改动）。`--inject external_edit_before` 在基线快照后写入 `external-edit.marker` 触发该路径；实测 exit 3、marker 保留、P1 未改。
- 写入期间检查：以写前 `file_manifest` 为基准，允许编辑器只修改索引 `*.eprj3` 与 `sch/<schematicName>/*.esch2|.ecfg`；任何新增/删除/非预期修改（新文件、pcb/ecfg 等）→ `_ConcurrentEdit` → `E_CONCURRENT_MODIFICATION`（exit 1，`terminal=concurrent_modification`，`rolledBack=false`，**不自动恢复**以保留人工改动，备份保留）。
- `--inject external_edit`：首条 op 成功后写入 `external-edit.marker`；实测 exit 1、`externalChanges.new=['external-edit.marker']`、marker 保留、备份目录存在且 `operationsExecuted` 记录首条 op。
- 单测 `tests/test_executor.py` 增加 `_concurrent_changes` 允许编辑器写入/检出新增与意外修改；全仓单测 **99 项通过**（`test_assertions` 24、`test_changeset` 17、`test_executor` 12、`test_planner` 7、`test_loop` 6、`test_intenttest` 7、`test_skeleton` 14、`test_snapshot` 12）。

**⑥ 当前命令实现状态**

- 已实现：`doctor`、`snapshot`、`plan`、`apply`、`intent lint|run|test`、`regression run`、`loop`、`replay`。
- 仍为 `E_NOT_IMPLEMENTED` 占位：`verify`、`golden`、`matrix`、`export`。
- 性能观察：本次测试时本机 `lceda-pro open --headless true` 单次约 27 s（早些时候为 ~3 s，受本机客户端/环境影响），因此一次 2 轮 loop+replay 的 T1 脚本需数分钟；`cases/t1-indicator/run.py` 会在 stderr 输出阶段进度，不表示卡死。

---

## API-20 · M2：`eir verify`（六段检查）+ `report.py`（四件套 + 三证文件）+ `junit.xml`（2026-12-20）

**① 实现落点**

- `src/eir/verify.py`：`verify_snapshots` 纯函数（不触客户端/不写工程），六段检查：
  - `intent`：有效 `blocks/v1` 先 `lint_blocks` 再 `evaluate_blocks`（`changeset.blockUpdates` 作为临时块声明应用到 after 快照；`before` 供 `diff_allowlist`）；
  - `regression`：`tests.yaml` 套件；
  - `global`：4 条与块无关的全局规则 —— `power_ground_short`（同一网络 identity 同时挂 ground 角色端口与 power/supply 角色端口；无 blocks 文档时 `SKIP` + `capability: blocks.ports`）、`single_endpoint_net`（只有 1 个端点的悬空网络）、`reference_unique`（重复位号）、`net_name_conflict`（同一标签对应多个 identity，或引脚 `netLabel` 与 `net` identity 不一致）；
  - `protected`（G6）：`protectedObjects` 逐条改前/改后 `protected_state` 比对（`board_outline` 在 `pcb.readonly` 不可用时 `SKIP` 并进入 `degraded`），同时给出「选中对象 protected_hash」与「快照 protected_hash」的改前=改后；
  - `diff`（G7）：四层 —— 文件层（`raw_hash` 相等 + `files[]` 清单逐文件 added/removed/changed/unchanged）、对象层（`diff_snapshots`）、电气层（`semantic_hash` 相等 + BOM delta + 网络新增/删除/仅改名）、意图层（`intent_hash`、块集合、断言状态 before→after、状态变化的 require 清单）；
  - `trace`（G15）：三证 —— `readback`（把变更单 7 种 op 逐条在 after 快照上观察：新增/删除/属性/替换（含 `primitiveId` 保留校验）/连接/断开/标签）、`hash`（before 四哈希=changeset.baseline；`directoryRawMatchesSnapshot` 为在线快照时目录 raw 与快照 raw 一致）、`netlist`（before/after 端点集合网表差异 + 引脚-标签一致性 + `nets_changed` 后置条件期望核对）。
- 三态与阻塞（G16）：任意段 FAIL → 整体 FAIL（1）；存在带 `capability` 的 SKIP 且该能力在 `capabilities.json` 中 `critical: true` → 整体 `BLOCKED`（2），`blockedBy.criticalSkips` 列出来源；非 critical SKIP → 状态 `SKIP`（退出码 2）；所有不可用能力 / SKIP 断言 / `board_outline` 降级均进入 `degraded` 清单（静默降级 0）。`assertions.evaluate_blocks` 与 `regression.run_regression` 现在把断言的 `capability` 字段保留到结果条目上（此前被丢弃）。
- `src/eir/report.py`：`write_verify_report` 写 `report.json` / `report.md` / 自包含 `report.html`（内联 CSS、无脚本/外链，HTML 转义）/ `junit.xml`（每个 intent require、回归测试、全局规则、保护对象、三证为一个 testcase；FAIL→`<failure>`，SKIP/BLOCKED→`<skipped>`），并在存在 trace 时写 `readback.json` / `hashes.json` / `netlist.diff.json` 且回填 `trace.files`。`write_report` 按 schema 分派 verify / golden / matrix。
- `src/eir/snapshot.py`：快照新增 `files: [{path,size,sha256}]`（与 `raw_hash` 同一清单；`take_snapshot` 一次 `file_manifest` 同时供哈希与文件层差异）；旧快照缺省为空列表。
- `src/eir/cli.py`：`eir verify [--project P | --after snap.json] [--baseline snap.json] [--changeset c.json] [--blocks blocks.yaml] [--suite tests.yaml] [--capabilities caps.json] [--check NAME[,NAME]] [--trace] [--out DIR] [--format json|md]`。默认检查集按输入推导（有 blocks→intent；有 suite→regression；global 恒含；有 changeset+baseline→protected；有 baseline→diff；`--trace`→trace）；显式 `--check protected` 缺 changeset/baseline、`--check diff` 缺 baseline、`--check regression` 缺 suite、`--trace` 缺 changeset/baseline 均返回 `E_INVALID_INPUT`（退出码 3）；`--project` 只读取快照，不改工程。

**② 真实客户端实跑（仓库外副本 `.eir_tmp/verify-lab/board`，基线未改）**

1. `eir snapshot --blocks cases/_baseline/blocks.yaml` → before 快照（16 器件 / 8 网络）。
2. `eir plan --spec` 生成 1-op 变更单：`set_property R1 Value 2kΩ`（1kΩ→2kΩ），`protectedObjects=[footprint:J1, net:J1.1, no_connect]`，postconditions=`bom_delta 0/0/0`、`intent_pass`、`regression_pass`、`protected_unchanged`、`diff_allowlist [{ref:R1}]`。
3. `eir apply --blocks … --suite …` → exit 0，`state=COMMITTED`，5 条后置条件全 PASS，`diff.components.changed=[{ref:R1, fields:[value]}]`。
4. `eir verify --project <copy> --baseline before.json --changeset cs.json --blocks … --suite … --trace --out verify-out/` → **exit 0，六段全 PASS**（`summary={intent:PASS, regression:PASS, global:PASS, protected:PASS, diff:PASS, trace:PASS}`；`degraded=[]`；耗时约 21 s）：
   - intent 8/8 PASS（4 块 / 8 require）；regression 4/4 PASS；global 4/4 PASS（`power_ground_short` checkedNets=4、single_endpoint nets=8、components=16、labels=8）；
   - protected：footprint J1 / net J1.1（端点 D1.1,F1.1,J1.1）/ no_connect（BZ1.3,BZ1.4）均 PASS，selected protected_hash `sha256:bdaaa5be…` 改前=改后，snapshot protected_hash 改前=改后；
   - 四层差异：文件层仅 `sch/Schematic1/P1.esch2` 变更（`board.eprj3`、`pcb/PCB1.epcb2`、`ecfg`、`evar` 未变）；对象层 `R1 value`；电气层 semantic_hash `dac0d946… → 22a08090…`、BOM `+0/-0/~0 changed=1`；意图层 intent_hash 不变、断言状态 PASS→PASS、`changedRequires=[]`；
   - trace：`readback` 1/1 PASS（set_property，Value 2kΩ 观察到）、`hash` PASS（baselineMatches=true、directoryRawMatchesSnapshot=true、changed={raw:true, semantic:true, intent:false, protected:false}）、`netlist` PASS（8 网 / 34 端点前后不变、pinConsistency=true）；
   - 产物：`report.json`（78,100 B）/ `report.md`（5,754 B）/ `report.html`（19,453 B）/ `junit.xml`（1,947 B）/ `readback.json`（349 B）/ `hashes.json`（1,049 B）/ `netlist.diff.json`（351 B）。

**③ 单测（`tests/test_verify.py`，32 项）**：全局规则 4 条正/反例（含短地、单端网、重复位号、标签冲突、无 blocks SKIP）；intent 合规 PASS / LED 旁路 FAIL / lint error FAIL；regression PASS/FAIL/SKIP；protected 逐条（footprint/net 改动 FAIL、`board_outline` SKIP→degraded、`pcb.readonly=available` 时 PASS、selected hash 比对）；四层差异（文件清单、对象、电气、意图层 require 状态变化）；readback 7 种 op 全路径 + 失败路径（未观察到/未知属性 SKIP/替换改 primitiveId FAIL/连接冲突 FAIL）；`--trace` 缺输入 E_INVALID_INPUT、`nets_changed` 期望不符 → trace FAIL；critical SKIP → BLOCKED（exit 2）且带 `capability` 字段、非 critical SKIP → SKIP；报告四件套 + 三证文件 + junit 解析 + HTML 自包含/转义；CLI 离线全链（exit 0/1/3）、`--check protected`、`--format md`、错误路径。

---

## API-21 · M2：`eir golden`（G22）真实客户端回环（2026-12-20）

**① 实现（`src/eir/golden.py`）**

- 流程：`take_snapshot`（before）→ 备份工程（`executor.backup_project`，置于临时目录）→ headless 打开 → 对每个位号 `sch_SourcePrimitiveComponent.get` 取 `properties`（剔除保留键）→ `sch_SourcePrimitiveComponent.update({pid, properties: 原值})` 强制原样写回 → `sch_Document.save()` → `sch_SourceDocument.waitForPersistReady({projectId})` → 关会话 → `take_snapshot`（after）→ 比较四哈希并用语义视图逐字段定位差异（组件 `uniqueId/device/symbol/footprint/value/manufacturerPart/supplierPart/pinNumbers` + 网络端点集合）+ 文件层 raw 差异。
- 判定：`semantic_hash` 不变 **且** 写回完整（`written == requested`、无 errors、无写回异常）→ PASS（0）；任一不满足 → FAIL（1），并立即用 golden 前备份 `restore_project` 逐字节恢复（`restored` 字段记录；恢复失败保留 `backupDir`）。`raw_hash` 允许变化并如实报告文件清单差异。
- CLI：`eir golden --project <p> [--blocks blocks.yaml] [--out DIR] [--exe PATH]`；`--out` 写 `golden.json` + `golden.md`。

**② 真实实跑（`.eir_tmp/golden-lab/board`，基线副本）**

```
python -m eir golden --project .eir_tmp/golden-lab/board --out .eir_tmp/golden-out
exit=0  state=PASS  ok=True  semanticEqual=True  rawEqual=False
hashEquality: {raw: False, semantic: True, intent: True, protected: True}
writtenBack: {ok: True, requested: 16, written: 16, errors: [], saveOk: True, persist: {ok: True, value: {waitedMs: 528, pendingDocs: []}}}
rawFileDiff.files: changed=[sch/Schematic1/P1.esch2]; unchanged=[board.eprj3, pcb/PCB1.epcb2, sch/Schematic1/Schematic1.ecfg, sch/Schematic1/Schematic1.evar]
raw: 41f0bc10… → 35f1a7be…
耗时 74.7 s（含 2 次快照 + 1 次写回会话）
```

结论：16/16 器件经 `update` 原样写回 + `save()` + 屏障后，`semantic_hash` / `intent_hash` / `protected_hash` 全部不变；`raw_hash` 变化仅来自 `P1.esch2` 的重新序列化（`board.eprj3` 索引未变），与 G22 判据一致。

**③ 单测（`tests/test_golden.py`，12 项）**：`compare_roundtrip` 同快照无差异、仅 raw 变化保持语义相等并报告文件变更、语义字段变化逐字段定位（MPN/value）、组件/网络增删；`run_golden` PASS（semantic 不变，raw 变）；语义变化 → FAIL + 自动恢复备份且工程 raw 回到原值；写回不完整/写回异常 → FAIL + 恢复；缺工程 `E_PROJECT_NOT_FOUND`（3）、非本地工程 `E_UNSUPPORTED_PROJECT_MODE`（2）；CLI 成功写 `golden.json/md` 与失败退出码 1。

---

## API-22 · M2：`eir matrix` 多 provider 兼容性矩阵（M1–M3 机制）+ 真实实跑（2026-12-20）

**① 实现落点（`src/eir/matrix.py` + `cases/matrix.yaml` + `providers.yaml`）**

- **案例清单** `cases/matrix.yaml`（`cases/` 目录下，相对路径按清单所在目录解析）：`version: 1` + `cases[]`，每项 `id` / `description` / `requestFile` 或 `request` / `project`（本地 `.eprj3` 文件夹）/ 可选 `blocks`、`suite` / `maxIters` / `expect`；当前 1 条：`T1-indicator`（`t1-indicator/request.md` + `_baseline/board` + `_baseline/blocks.yaml` + `_baseline/tests.yaml`，`maxIters: 5`，`expect: {state: PASSED, minRounds: 2}`）。加载时校验唯一 id、工程存在、`blocks/suite` 存在、`expect` 形状与 `minRounds <= maxRounds`。
- **Provider 配置** `providers.yaml`（`version: 1` + `providers[]`）：每项必须有 `id` / `name` / `version`（模型名 + 版本，写入每格记录）/ `type`（`builtin-template` | `command`）/ `kind`（`reference` | `model`；`builtin-template` 缺省为 `reference`）/ 可选 `command`（字符串列表，`command` 类型必填）/ `timeoutSec`（默认 300）。
  - `builtin-template`：进程内调用 `planner.plan_changeset`（离线确定性参考实现，不是模型）；
  - `command`：外部进程（LLM 适配器）。eir 把 `--snapshot <snapshot.json> --request-file <request.txt> --diagnosis <diagnosis.json> --round <n> --changeset-id <id> --out <changeset.json>` 追加到 `provider.command` 后执行（cwd = 该格 provider 工作目录）；`round-k/` 下写入 `snapshot.json` / `request.txt` / `diagnosis.json`（首轮为 `null`，后续为上一轮结构化诊断），要求命令写出 `changeset/v1` JSON 到 `--out` 且退出码 0。
  - 失败语义：非 0 退出 → `E_PROVIDER_FAILED`；超时 → `E_PROVIDER_TIMEOUT`；未写/非法 JSON/非对象 → `E_PROVIDER_INVALID_OUTPUT`。这些 `EirError` 由 `loop` 在 plan 阶段记录为该轮 `INVALID`（`errorCode` 进入格子日志），不会中断整张矩阵。
  - 当前 `providers.yaml` **只启用 `offline-template`（`kind: reference`）**；真实模型（≥2 家底线、≥3 家加分）需接入外部 LLM 适配器并配 API 凭据，排在 M4 接入并运行——如实声明，未用参考实现冒充模型。
- **逐格执行与隔离**：每个（案例 × provider）在独立临时目录复制基线工程（`<tmp>/board`）后调用 `loop.run_loop`（`plan_fn` = 该 provider 的适配器，`blocks/suite/maxIters/out_dir/backup_root` 按案例传入）；模型产出仍由 `changeset.validate` + `check_preconditions` + 闭包检查把关，模型不得自述通过。原仓库基线与案例目录不被修改（实测运行前后 `raw_hash` 一致）。
- **判定 `expect`**：`state`（默认 `PASSED`，可写 `NOT_CONVERGED` / `INVALID` / `FAILED` / `ROLLBACK_FAILED` 以支持负例）、`minRounds`、`maxRounds`、`code`（如 `E_MAX_ITERS`）；`PASSED` 额外要求 `ok=true`。所有检查项都记录在 `cell.judgement.checks`。
- **记录（M2）**：`--record` 时在 `--out`（缺省 `.eir/matrix`）写 `logs/<case>/<provider>.log`（人读：案例 / provider 名称+版本+kind+type / 命令 / 工程 / 需求 / maxIters / expect / 状态 / 退出码 / 耗时 / 逐次 provider 调用的命令、退出码、耗时、stdout/stderr、changesetHash / 每轮结果 / 判定）与 `<provider>.json`（完整 cell + `providerCallsFull` + `loopSummary`）；`cells/<case>/<provider>/` 保留 `loop` 产物（`trajectory.json`、`round-*.changeset.json`、`round-*.result.json`、`report.json`）。`--out` 始终写 `matrix.json` / `matrix.md` / `matrix.html`。
- **同版本（M3）**：报告记录 `commit`（`git rev-parse HEAD`）、`workingTreeDirty`（`git status --porcelain` 是否非空）与 `caseSet.hash`（`hash_canonical` 案例 id / request / 基线工程 raw_hash / maxIters / expect）；所有单元格共享同一 commit、同一案例集、同一 provider 配置。
- **底线/加分**：`summary.providersPassedAllCases` 列出全部案例通过的 provider；`baselineMet = count >= --min-providers`（默认 2，按验收表 M1）；`bonusMet = count >= 3`；`--require-baseline` 时 `ok` 额外要求 `baselineMet`（默认 `ok = 所有单元格 passed`，便于单 provider 干跑与负例案例）。`summary.total/passed/failed`、`providersFailed` 一并输出。

**② 真实客户端实跑（干净提交 `c0e81e8`，`workingTreeDirty=false`）**

```
python -m eir matrix --cases cases --providers providers.yaml --record --out .eir_tmp/matrix-out-clean --min-providers 1
exit=0  state=PASS  ok=True  commit=c0e81e8ed68200cd15aa55fe52238bf7d5153649  workingTreeDirty=False
caseSet.hash=sha256:5af28897d08cb08fe46cb9ed74a74f0126709302156396b3c3a01364c5c698e5
summary: total=1 passed=1 failed=0 providersPassedAllCases=[offline-template] providersFailed=[]
cell: T1-indicator × offline-template (reference / builtin-template, version 1.0.0) → PASSED, passed=True, rounds=2, exitCode=0, durationMs=175802
  r1: ROLLED_BACK, E_POSTCONDITION_FAILED, diagnosisSignature=sha256:56366213d320116df71ccf90b2677e2e32f9110471fbc6d9a8d5808971604eac, failed=[current_limit]
  r2: COMMITTED
  providerCalls: 2 次 builtin-template，均 exitCode=0（1 ms / 0 ms）
  判定: state PASSED=PASSED ✓，minRounds 2>=2 ✓
```

- 产物：`matrix.json`（4,304 B）/ `matrix.md`（1,003 B）/ `matrix.html`（4,884 B）/ `logs/T1-indicator/offline-template.log`（1,600 B）/ `logs/T1-indicator/offline-template.json`（14,060 B）/ `cells/T1-indicator/offline-template/trajectory.json`（275,707 B）；整段实际耗时 2 分 57 秒（本机 headless open 每次约 20–30 s，两轮 loop ≈ 12 次 open）。
- 结果与既有 T1 记录一致：r1 被 `POWER_INDICATOR.current_limit` 拦截并回滚（诊断签名 `56366213…` 与 API-19 相同），r2 补 10k 限流电阻 + LED2 后提交；`caseSet.hash` 两次运行相同（`5af28897…`），说明案例集与基线内容一致；每次运行的临时副本路径不同 → `projectId` 不同 → `changesetHash` 不同（与 API-19 结论一致，不参与一致性判定）。
- 说明：`--min-providers 1` 仅用于本次单参考 provider 干跑（报告 `baselineMet=true` 的含义是「达到本次指定的 1 家下限」）；验收表 M1 的 ≥2 家真实模型底线需在 `providers.yaml` 接入至少 2 个 `kind: model` 后用默认 `--min-providers 2` 运行，报告会如实给出 `baselineMet`。

**③ 单测（`tests/test_matrix.py`，15 项）**：仓库 `cases/matrix.yaml` 与 `providers.yaml` 加载（T1-indicator、`projectRawHash`、expect）；案例清单/ provider 配置的非法输入（版本、重复 id、缺工程、缺 request、缺 version、command 缺命令、坏 type、timeout）；`builtin-template` plan_fn 返回合法 changeset 并写调用日志；`command` provider 契约（6 个参数、`round-k/` 输入文件、changeset 解析、调用日志 stdout/truncate）；`command` 失败三态（`E_PROVIDER_FAILED` 带 exitCode/stderr、`E_PROVIDER_INVALID_OUTPUT` 无输出/坏 JSON、`E_PROVIDER_TIMEOUT`）；`run_matrix` 2 provider 全流程（隔离副本不碰基线、`--record` 日志字段齐全、cells/report 文件、providerCalls、artifacts、markdown 内容）；`expect` 不匹配（state/minRounds/ok、负例 state+code 通过）；`min-providers`/`--require-baseline`；runner 抛异常 → `ERROR` 单元格且矩阵继续；`--case/--provider` 过滤与未知 id 拒绝；缺清单 `E_INVALID_INPUT`（3）；CLI 成功/失败/未知案例退出码；`_git_state` 返回 40 位 commit 与 dirty 布尔。

---

## API-23 · M3：闭环收敛控制验收（G17–G20 / E4 不收敛）+ `loop.restored` 证据（2026-12-20）

**① 实现落点**

- `src/eir/planner.py` 新增 **E4 模板**（请求含 `12V` 且含 `指示灯`/`LED`，如 `把指示灯接到不存在的 12V 域。`）：
  - 前置判断顺序：`--spec` → E4 → T1 → `E_NOT_SUPPORTED`（`templates` 列表增加 `e4-no-converge`）；
  - 每轮从基线重算（`_e4_variant` 由轮次 + 上一轮诊断 `rule/failedCount` 决定）：
    - r1 `both`：新增 `LED2` 直连 3V3–GND（`ensure_component` + 2×`ensure_connection`）并把 `LED1.1/LED1.2` 断开后反接（`disconnect_pin` ×2 + `ensure_connection` `LED1.1→GND`、`LED1.2→LED_A`），共 7 op；`blockUpdates` 把 `LED2` 加入 `POWER_INDICATOR`；postconditions=`bom_delta +1/0/0`、`intent_pass [POWER_INDICATOR]`、`protected_unchanged`（J1 存在时）、`diff_allowlist [{ref:LED2},{ref:LED1},{kind:net}]`；
    - r2 `led2_only`（诊断 `current_limit` 且 `failedCount>=2`）：只保留 `LED2` 直连（3 op）；
    - r3 `led1_reverse`（诊断 `current_limit` 且 `failedCount==1`）：只保留 `LED1` 反接（4 op，`blockUpdates=[]`，`bom_delta 0/0/0`）；
    - 设计说明：该演示刻意只声明 `intent_pass`（不声明 `regression_pass`），让失败计数只由 `POWER_INDICATOR` 的意图断言决定（r1 两条 `current_limit`+`polarity` → r2 一条 `current_limit`（数量严格下降）→ r3 一条 `polarity`（签名不同但数量不下降）），用于验证单调性停机；回归覆盖由 T1 模板承担。
- `src/eir/loop.py`：报告新增 `restored` 证据段（G18/G20 判据直接可读）：非收敛且未保留外部改动时 `{restored, rawHash, beforeRawHash, equal}`（`restored=true` 表示 loop 层真正调用了基线恢复——执行器各轮失败已自行回滚时通常为 `false` 但 `equal=true`）；并发修改/回滚失败时附 `preservedExternal`/`rollbackFailed`；收敛态同样记录 `rawHash/beforeRawHash/equal`（收敛后 `equal=false`）。CLI `eir loop` 汇总新增 `exitCode` 与 `restored` 字段。
- 案例脚本：
  - `cases/e4-no-converge/request.md` + `run.py`/`run.sh`：临时副本上 `eir loop --max-iters 3`，断言 state/code/exitCode/rounds=3/blockedBy/三轮 `ROLLED_BACK`/r1 2 条失败、r2 1 条、r3 1 条、`restored.equal` 与磁盘 `raw_hash` 回到基线；
  - `cases/g20-closure/run.py`/`run.sh`：临时副本上调用 `loop.run_loop`（`plan_fn` 注入）：r1 用 T1 模板被 `current_limit` 拦截回滚；r2 给出 schema 合法但触碰 `C1`（不在失败断言闭包内）的 `set_property` 变更单 → 写入前被 `E_OUT_OF_CLOSURE` 拒绝，r2 `changeset=None`、零写入、`restored.equal=true`。

**② 真实客户端实跑（2026-12-20，三段串联共 11 分 54 秒，均 exit 0）**

```
python cases/e4-no-converge/run.py --out .eir_tmp/e4-out
E4  e4-no-converge     PASS  rounds=3  code=E_NOT_CONVERGING  blocked=POWER_INDICATOR.polarity  restored.raw_hash==before
G20 monotonicity       PASS  r1 failures=2 (current_limit+polarity) -> r2 failures=1 (current_limit) -> r3 failures=1 (polarity, different signature) -> stop

python cases/g20-closure/run.py --out .eir_tmp/g20-out
G20 closure            PASS  r1 ROLLED_BACK -> r2 E_OUT_OF_CLOSURE rejected before apply (changeset=None, exit=3, zero write)

python cases/t1-indicator/run.py --out .eir_tmp/t1-out
T1  indicator-loop     PASS  rounds=2  r1:POWER_INDICATOR.current_limit-FAIL  r2:COMMITTED
T1  replay             PASS  rounds=2  r1:ROLLED_BACK(run+diagnosis hash)  r2:COMMITTED(semantic+postconditions)
```

- **E4/G18（不收敛有界）**：`ok=false, state=NOT_CONVERGED, code=E_NOT_CONVERGING, exitCode=1, rounds=3, notConverged=true, blockedBy=["POWER_INDICATOR.polarity"]`；
  - r1 `ROLLED_BACK` / `E_POSTCONDITION_FAILED`，failed=`[POWER_INDICATOR.current_limit, POWER_INDICATOR.polarity]`，diagnosisSignature `sha256:1076692d…`；
  - r2 `ROLLED_BACK`，failed=`[POWER_INDICATOR.current_limit]`，diagnosisSignature `sha256:56366213…`（与 T1 r1 同签名，证明同一条 `current_limit` 诊断在两处一致）；
  - r3 `ROLLED_BACK`，failed=`[POWER_INDICATOR.polarity]`，diagnosisSignature `sha256:497f46cc…`（签名变化但失败数 1 未严格下降 → 第 3 轮触发 `E_NOT_CONVERGING` 停机）；
  - `restored={"restored": false, "rawHash": "sha256:41f0bc10fd34b4fec6c3053c41925a02b302c425616706353d909db497133474", "beforeRawHash": 同值, "equal": true}`（每轮失败由执行器逐字节回滚，loop 层复核一致）。
- **G20③（闭包越界拒绝）**：`state=INVALID, code=E_OUT_OF_CLOSURE, exitCode=3, rounds=2`；r1 `ROLLED_BACK`；r2 `outcome={state: INVALID, errorCode: E_OUT_OF_CLOSURE, detail: {violations: [{seq: 1, op: set_property, ref: C1}], closure: {blocks: [POWER_INDICATOR], refs: [LED1, LED2, R1], nets: [3V3, GND, LED_A]}}}`，r2 `changeset=None`（未进入 apply），`restored.equal=true`。
- **T1/G17+G19 复跑（当前代码）**：loop `PASSED`、`rounds=2`、r1 `ROLLED_BACK`（`current_limit`，签名 `56366213…`）、r2 `COMMITTED`；`restored` 记录收敛态 `rawHash=sha256:cba1fa7a…`（与基线 `41f0bc10…` 不同，符合预期）；replay `ok=true, rounds=2`：r1 回放 `ROLLED_BACK/E_POSTCONDITION_FAILED` 且 diagnosisHash 与记录一致，r2 `COMMITTED` 且 semantic/intent/protected 与 5 条后置条件（bom_delta/intent_pass/regression_pass/protected_unchanged/diff_allowlist）全部一致。

**③ 单测（新增 4 项，全仓 162 项通过）**

- `tests/test_planner.py`：E4 r1 生成 7 op（含 `disconnect_pin LED1.1/LED1.2` 与反接、`blockUpdates [LED2]`、`bom_delta +1`、无 `regression_pass`）；E4 r2/r3 由诊断 `failedCount` 选 `led2_only` / `led1_reverse` 且 `bom_delta` 期望随轮变化；
- `tests/test_loop.py`：E4 模板 + 假执行器按变更单内容返回 2→1→1 失败，完整验证 `E_NOT_CONVERGING`、`rounds=3`、每轮 `failedAssertions`、`blockedBy`、`restored.equal`；另一项验证 r1 1 条 `current_limit` → r2 1 条 `polarity`（签名不同但数量未下降）在 `rounds=2` 触发 `E_NOT_CONVERGING`（此前缺少该单调性反例）；原有同签名 `E_SIGNATURE_STUCK`（`rounds=2`）与闭包越界 `E_OUT_OF_CLOSURE`（第二轮零 apply）继续通过。

**④ G17–G20 证据对照**

| 验收项 | 判据 | 证据 |
|---|---|---|
| G17 自主纠错 ≥1 轮 | 轨迹 `rounds>=2`，r1 不通过、rN 通过 | T1 实跑 loop `rounds=2`（r1 `current_limit` 回滚 → r2 `COMMITTED`）；matrix T1 实跑同样 `rounds=2`（API-22） |
| G18 收敛有界（E4） | 达 `max_iters` 即停；`not_converged=true`；回滚且 `restored.raw_hash == before.raw_hash` | E4 实跑 `rounds=3, E_NOT_CONVERGING, notConverged=true, restored.equal=true` |
| G19 轨迹可复现 | 失败轮 errorCode+diagnosisHash 一致；提交轮 semantic/intent/protected 与后置条件一致 | T1 replay 实跑 `ok=true, rounds=2`（API-19 与本次复跑一致） |
| G20① 单调性 | 失败断言数须严格下降，否则停机 | E4 实跑 2→1→1 时第 3 轮停；单测覆盖 1→1（不同签名）第 2 轮停 |
| G20② 同签名 | 同一诊断签名连续两轮即停 | 单测 `E_SIGNATURE_STUCK`（stuck plan, rounds=2） |
| G20③ 闭包限制 | 修正轮越界返回 `E_OUT_OF_CLOSURE` 并拒绝（零写入） | `cases/g20-closure/run.py` 实跑 `exit=3, changeset=None, zero write`；单测 escaping plan 第二轮零 apply |
| G11 诊断回喂 | 诊断结构可直接作为下一轮输入 | T1 r2 由 `current_limit` 诊断加电阻；E4 r2/r3 由 `rule/failedCount` 选轮次变体 |

---

## API-24 · M2 案例脚本化：T2 删除功能块、N1 回归反例、E1/E6、F1–F6 故障注入、golden 包装（2026-12-20）

**① 新增模板与脚本**

- `src/eir/planner.py` 新增 **T2 模板**（请求含 `蜂鸣器` 且含 `删/去掉/移除/remove`，如 `删掉蜂鸣器驱动电路，但测试点和丝印要保留。`）：
  - 从快照 `blocks.yaml` 找 `BUZZER_DRIVER`（或 `intent: npn_buzzer_driver`）；其存在成员排序后逐个 `remove_component{withWires:true}`；
  - 预测删除后的悬空引脚：对每个网络去掉被删器件的端点，若剩余恰好 1 个端点 → 追加 `disconnect_pin`（基线：`TP3.1` 是唯一单端悬空，`BUZZ_B/BUZZ_C/BUZZ_IN` 删除后消失）；按「删除 + 断线」重算端点集合预测 `nets_changed` 期望（基线 `{added:2, removed:5}`，来自 3V3/GND 端点集合变化与 3 个蜂鸣器网络消失）；
  - `blockUpdates=[{block:BUZZER_DRIVER, removeBlock:true}]`（按 §3.1 作为临时块声明在 `intent_pass`/`verify` 生效，磁盘 `blocks.yaml` 不改写）；
  - `protectedObjects` 保护 `J1` 与全部 `TP*` 的 footprint（对应「丝印/测试点保留」）；postconditions=`bom_delta{add:0,remove:4,replace:0}`、`nets_changed{added:2,removed:5}`、`intent_pass`（剩余 3 块）、`regression_pass`（RG-LDO/RG-TESTPOINT/RG-PROTECT/RG-INDICATOR）、`protected_unchanged`、`diff_allowlist`（4 个被删器件 + `{kind:net}`）。
- 新增脚本：
  - `cases/t2-remove-block/{request.md,run.py,run.sh}`：临时副本 snapshot → plan → apply → verify `--trace --out`，校验 BOM/网表/块/回归/保护/三证/降级标注；
  - `cases/n1-regression-neg/run.py`：基线快照回归对照（4/4 PASS）→ 去掉 C2 重算端点集合 → 回归必须 `RG-LDO` FAIL（其余 3 条 PASS、summary fail=1、exit 1）；
  - `cases/anomalies/run.py`：E1（改四层板）→ `E_NOT_SUPPORTED`（exit 3，不生成 changeset），E6（`不声明块` 的新增器件请求）→ `E_ORPHAN_COMPONENT`（exit 3，不生成 changeset），均零写入；
  - `cases/fault/run.py`：一次基线快照生成 T1 r1（自然失败）/T1 r2（通过）/非法 op 三个变更单，逐例新建临时副本执行真实 `eir apply --inject`：F1 `readback_mismatch`、F2 `persist_timeout`、F3 `netlist_export_fail`、F4a `external_edit_before`、F4b `external_edit`、F5 `rollback_fail`、F6 非法 `redraw_board` op、E3 自然回滚（r1 后置条件失败）；同脚本覆盖 E5（=F4a）与 E7（=F5）；
  - `cases/golden/run.py`：临时副本调用 `eir golden --blocks … --out` 的包装；
  - `cases/run-all.sh`：一键顺序执行 `intent test` + 已脚本化案例（T1/T2/N1/E4/G20 closure/fault/anomalies/golden，可选 `--with-matrix`）；单轮约 20 分钟（真实客户端）。
- 单测：`tests/test_planner.py` 新增 2 项（T2 模板 7 项断言 + 缺 `BUZZER_DRIVER` 块返回 `E_NOT_SUPPORTED`），全仓 **164 项通过**。

**② 真实客户端实跑（2026-12-20；各脚本 `--out` 产物位于 `.eir_tmp/*-out`）**

| 脚本 | 结果 | 关键证据 |
|---|---|---|
| `cases/t2-remove-block/run.py`（1 分 55 秒） | **PASS** `T2 remove-block / dangling-net / verify --trace` | `tx=COMMITTED`：4×`remove_component(removed)` + `disconnect_pin TP3.1(disconnected)`；BOM removed=`[BZ1,D2,Q1,R2]`；nets `+2/-5`；6 条后置条件全 PASS；raw `41f0bc10… → 674b8899…`、`directoryMatchesSnapshot=true`；after 网表 12 器件 / 25 引脚 / 5 网络；`verify` 六段全 PASS（intent 6/6、regression 4/4、global 4/4 含 `single_endpoint_net` PASS、protected 4/4=J1/TP1/TP2/TP3、trace readback 5/5 PASS）；`degraded=[{capability:set_no_connect, state:unavailable, critical:false, reason:"setNoConnect is BETA; dangling single-ended net deleted via disconnect_pin instead"}]`（非静默）；TP1–TP3 footprint 与改前一致 |
| `cases/n1-regression-neg/run.py` | **PASS** | 对照组 4/4 PASS；去 C2 后 exit 1、state FAIL、`RG-LDO=FAIL`、`RG-PROTECT/RG-INDICATOR/RG-TESTPOINT=PASS`、fail=1（防「永远绿灯」假测试，G13） |
| `cases/anomalies/run.py` | **PASS** | E1 → `E_NOT_SUPPORTED`（exit 3）、E6 → `E_ORPHAN_COMPONENT`（exit 3），均无 changeset 文件产出、项目 raw 不变 |
| `cases/golden/run.py` | **PASS** | `semantic_hash unchanged`、`written=16/16`、`rawEqual=False`、仅 `P1.esch2` 原始字节变化 |
| `cases/fault/run.py` | **PASS**（8/8 记录） | 见下 |

**故障注入实跑明细（`cases/fault/run.py`，8 个真实 `eir apply` 子例）**

- **F1** `readback_mismatch`：exit 1，`E_READBACK_MISMATCH`，`rolledBack=true, terminal=rolled_back`，`restoredRawHash == before raw`（磁盘逐字节一致），`operationsExecuted` 非空（首条写入后注入）。
- **F2** `persist_timeout`：exit 0，`COMMITTED`；`degraded=[{capability:persist.barrier,state:degraded}]`、`persist.degraded=persist.barrier`、`proofs.raw_hash.directoryMatchesSnapshot=true`、6 条后置条件全 PASS、工程确实变更（非静默降级）。
- **F3** `netlist_export_fail`：exit 2（BLOCKED），`E_NETLIST_UNAVAILABLE`，`detail.injected=netlist_export_fail, writes=0`，磁盘 raw 不变（写前能力门）。
- **F4a** `external_edit_before`（=E5）：exit 3，`E_BASELINE_DRIFT`，`stage=pre_write, writes=0, injected=external_edit_before`；文件清单对比仅新增 `external-edit.marker`，人工改动保留、零写入。
- **F4b** `external_edit`（写入期间）：exit 1，`E_CONCURRENT_MODIFICATION`，`rolledBack=false, terminal=concurrent_modification, injected=external_edit`；`externalChanges.new=["external-edit.marker"]`，marker 保留、备份目录保留、未自动恢复（不覆盖人工改动、工程 raw 已变）。
- **F5** `rollback_fail`（=E7，用 T1 r1 触发写后失败）：exit 4，`E_ROLLBACK_FAILED`，`terminal=rollback_failed, injected=true`，`changesetFailure.code=E_POSTCONDITION_FAILED`，备份目录存在且非空，工程未恢复（破坏性注入，供人工恢复）。
- **F6** 非法 op（`redraw_board`）：exit 3，`E_OP_NOT_ALLOWED`，零写入（`E_OUT_OF_CLOSURE` 由 `cases/g20-closure/run.py` 覆盖，见 API-23）。
- **E3** 自然回滚（T1 r1，`intent_pass` FAIL）：exit 1，`E_POSTCONDITION_FAILED`，`rolledBack=true, terminal=rolled_back`，`restoredRawHash == before raw`（G14/E3）。

> 运行时间：N1 → anomalies → golden → fault 串联共 11 分 55 秒（T2 单独 1 分 55 秒）；全部子例 exit 0。

---

## API-25 · E2 真实库查询补跑：`LIB_Device.search` 实测、`library.py` 预检与 `E_UNRESOLVABLE`（2026-12-20）

**① 真实库查询事实（客户端 4.1.128，2026-12-20 实测）**

- `eda.lib_Device.search(key, libraryUuid?, classification?, symbolType?, itemsOfPage, page)`（beta，模糊搜索）返回 `ILIB_DeviceSearchItem[]`，字段含 `name / uuid / libraryUuid / footprintName / symbolName` 与 `otherProperty['Manufacturer Part'] / ['Supplier Part']`；冷启动可能抛 `DOCUMENT_NOT_READY`（重试可恢复，本机休眠 800 ms ×6 内均成功）。
- `eda.lib_Device.searchByProperties({name: ...})` 在本机实测**不可靠**：对 `STM32H750VBT6` / `KT-0603R` / `0603WAF1001T5E` 三个查询都返回无关的 `PESD5V0S1BB-QX`、`YZ137715048P-01`、`GC4693-C35YA` 等条目 → 不作为「是否存在」的精确判据；精确存在性由 `search` 结果本地按 `name` / `Manufacturer Part` / `Supplier Part` 等值（忽略大小写）判定。
- `eda.lib_Device.get(deviceUuid, libraryUuid?)`（beta）用于 `device` UUID 目标的存在性检查。
- **真实查询结果（系统库 `0819f05c4eef4c71ace90d822a990e87`）**：

| 查询串 | 结果 |
|---|---|
| `STM32H750VBT6` | **存在**：`uuid=245fd491c0ed4ba48262c4da7dd784fc`，MPN `STM32H750VBT6`，LCSC `C404010`，封装 `LQFP-100_L14.0-W14.0-P0.50-LS16.0-BL`；另有 `STM32H750VBT6TR`（`d109736cb7604206ad111743ae780489`，`C2969869`） |
| `KT-0603R`（T1 LED） | 存在：`uuid=044668f4d8a64015bfbf32f95a0f5c4c`，`C2286`，`LED-SMD_L1.6-W0.8-R-RD` |
| `0603WAF1001T5E`（T1 电阻） | 存在：`uuid=18db11499a04403ba8c98e2f7a687fbc`，`C21190`，`R0603` |
| `STM32H750VBT6-NOPE` / `STM32H799ZIT6` / `EIR-NO-SUCH-PART-9999` | 模糊搜索 `0` 条；对 `STM32H750VBT6-NOPE` 取首段字母数字关键词 `STM32H750VBT6` 回退搜索得 2 条候选（`STM32H750VBT6`、`STM32H750VBT6TR`） |

> **结论（更新 docs/04 旧假设）**：原 E2 设计写「换 STM32H750VBT6（库中无）」，但**当前真实系统库已包含 STM32H750VBT6（C404010）**，不能再作为「不可解析」负例；E2 负例改用真实查询确认不存在的 `STM32H750VBT6-NOPE`，并把 `STM32H750VBT6` / `STM32H750VBT6TR` 作为候选列出（`STM32H750VBT6` 同时作为正例探针证明库查询可用）。

**② 实现（`src/eir/library.py` + `executor.py` 预检）**

- `library.collect_library_targets(changeset, scope)`：只收集 `ensure_component` / `replace_component` 的库目标（`name` 或 `device`），按（device 或 name，libraryUuid）去重；`libraryUuid` 取 op 自带 → scope 默认 → `0819…e87`。
- JS 解析（一次 invoke 批量处理）：`device` 目标先 `lib_Device.get`；`name` 目标 `lib_Device.search(name, lib, …, 12, 1)`，精确匹配 `name` / `Manufacturer Part` / `Supplier Part`；无精确命中则候选=全串模糊结果，若为空则取首段字母数字 token 作回退关键词再搜一次（记录 `fallbackKeyword`）；查询异常（含 `DOCUMENT_NOT_READY` 重试耗尽）作为 `error` 返回。
- `library.preflight_changeset(cli, session_id, changeset, scope)`：在 `apply_transaction` 打开会话并校验工程一致后、**执行任何 op 之前**调用：
  - 有未解析目标 → 抛 `E_UNRESOLVABLE`（exit 3），`detail={stage:"preflight", writes:0, targets:[{op,seq,ref,name,device,libraryUuid,candidates,fallbackKeyword}], candidates:{目标:[候选名]}}`；
  - 库查询失败 → 抛 `E_LIBRARY_UNAVAILABLE`（exit 2，BLOCKED），`detail={stage:"preflight", writes:0, errors:[...]}`，不把查询故障伪装成「库里没有」；
  - 预检失败且尚未执行任何 op 时，`executor` 关闭会话后删除未使用的备份目录并直接抛出该错误（无回滚噪声、零写入）；op 级 `E_UNRESOLVABLE` 统一映射为 exit 3。
- `library.query_targets(project, names, library_uuid?, exe?)`：只读打开临时副本一次会话，供 E2 脚本做正/负例真实库探针。

**③ E2 脚本与真实实跑（`cases/e2-unresolvable/run.py`，1 分 13.8 秒，exit 0）**

```
[e2] real library query (STM32H750VBT6 / STM32H750VBT6-NOPE) ...
[e2] snapshot + plan ...
[e2] apply (expect preflight E_UNRESOLVABLE, zero write) ...
E2  unresolvable         PASS  E_UNRESOLVABLE (exit 3)  target=STM32H750VBT6-NOPE  candidates=['STM32H750VBT6', 'STM32H750VBT6TR']  zero write
E2  library-probe        PASS  real library: STM32H750VBT6 -> C404010 (resolved); STM32H750VBT6-NOPE -> unresolved, fallback keyword STM32H750VBT6
```

- 库探针（同一会话真实查询）：`STM32H750VBT6` resolved=true、`supplierPart=C404010`；`STM32H750VBT6-NOPE` resolved=false、`fallbackKeyword=STM32H750VBT6`、候选含 `STM32H750VBT6` 与 `STM32H750VBT6TR`；探针前后工程 raw/文件清单不变。
- 变更单：`ensure_component U2 name=STM32H750VBT6-NOPE libraryUuid=0819…` 且 `blockUpdates` 归入 `LDO_RAIL`（孤儿规则通过，schema 合法，`eir plan` exit 0）。
- `eir apply` 实跑：**exit 3**，`error.code=E_UNRESOLVABLE`，`detail.stage=preflight`、`detail.writes=0`、`detail.candidates={"STM32H750VBT6-NOPE": ["STM32H750VBT6","STM32H750VBT6TR"]}`、`targets[0].fallbackKeyword="STM32H750VBT6"`；工程 raw_hash 与文件清单同 pristine 基线（零写入），`backups/` 无残留。

**④ 单测（`tests/test_library.py`，6 项；全仓 170 项通过）**：目标收集/去重与作用域默认库；预检成功路径（JS 含 `lib_Device.search` 与目标名）；未解析 → `E_UNRESOLVABLE`(3) + `stage=preflight/writes=0/candidates/fallbackKeyword`；库查询错误与 invoke 异常 → `E_LIBRARY_UNAVAILABLE`(2)，不误报不可解析；无 ensure/replace 目标时不触发库查询。

**⑤ 回归确认（预检不破坏既有 ensure_component）**：接入 `library.preflight_changeset` 后复跑 `python cases/t1-indicator/run.py`（4 分 49 秒，exit 0）——`KT-0603R` / `0603WAF1001T5E` 均被真实库精确命中（见上表），r1 `current_limit` 回滚 → r2 `COMMITTED`，replay `ok=true, rounds=2` 一致；`cases/fault` 等使用 T1 r2 的路径同理由预检放行。

---

## API-26 · 收尾补齐：`eir diff` / `export` / `capabilities`（`doctor --probe`）/ `apply --replay` / `selftest` 五命令落地并真实客户端实跑（2026-12-21）

**① 背景与命令形态对齐**

上一轮（API-25）结束时 `export` / `selftest` 仍为 `E_NOT_IMPLEMENTED` 占位。本轮补齐五个命令并把命令形态对齐到 `eir <subcommand>` 一致风格，`eir --help` 现有 14 个子命令：`doctor / snapshot / plan / apply / diff / export / loop / replay / intent / regression / verify / golden / matrix / selftest`；`selftest` 同时支持 `python -m eir.selftest`（与 `docs/02` §9 一致）。

**② `eir diff`（G5/G7）+ `diff.py`**

- 在 `verify.py` 的四层差异（component / net / display_only / protected）之上新增 `diff_bom` / `bom_delta` / `minimality` / `affected_refs_from_diff`。
- `minimality(before, after, changeset)`：未在 `operations` 出现的器件 `uniqueId`/`primitiveId` 100% 不变；未受影响的网络按**端点集合**比对 100% 不变（网络名不参与）。
- 真实客户端实跑（`.eir_tmp/diff-stdout.json`，R1 `value` 1kΩ→2kΩ）：`before/after` 四哈希齐全，`components.changed=[{ref:R1, fields:["value"]}]`，其余 15 器件与全部网络无变化；`intent`/`protected` 哈希改前=改后不变，仅 `raw`/`semantic` 随写入变化。

**③ `eir export --bom`（G8）+ `export.py`**

- 真实 `sch_ManufactureData.getBomFile('eir-bom','csv')` 导出 + 解析（`.eir_tmp/export-bom.csv`，1105 字节，16 位号）；离线模式从快照生成 CSV 兜底。
- 与 `postconditions.bom_delta` 比对：`deltaCheck.state=PASS`、`expected/actual` 一致（`add=0/remove=0/replace=0`）；`consistency.csvDesignators=16 == snapshotComponents=16`，`missingInCsv/extraInCsv` 均空。
- Gerber / STEP 明确 `SKIP`（`reason="PCB domain; V1 out of scope"`），不伪装成通过。

**④ `eir apply --replay`（G4/G19）+ `replay.py`**

- `replay_transaction`：离线重放比对 BOM / 网表 / 四哈希，不一致回滚报 `E_REPLAY_MISMATCH`。
- 真实客户端实跑（`.eir_tmp/replay-out.json`）：T1 R1 重放 `state=COMMITTED`、readback `operations=1 all_ok=true`、`raw_hash.directoryMatchesSnapshot=true`、`intent`/`protected` 哈希改前=改后不变；重放一致率 100%。

**⑤ `eir doctor --probe`（G16）+ `capabilities.py`**

- `probe_live(project, exe)` 实时探测 8 项写 API（`componentAdd/Update/Remove/Replace`、`wireAdd`、`removePinWires`、`addNetLabel`、`documentSave`）与 netlist / bom / source / persist / canvas，产出三态 `available/degraded/unavailable/unknown` + `critical` 标记。
- `--editor` 要求 `activeKind=schematic`；真实探测（`.eir_tmp/doctor-probe.json`）：`activeKind=schematic`、netlist 16 器件、BOM 12 行、8 项写 API 全 `true`、`warnings=[]`。

**⑥ `eir selftest`（P1–P4 / G1–G22 / E1–E7 / M1–M3 共 36 项）**

- 注册 36 项验收自检（E1/E3/E4/E5/E6/E7 分别复用 G14/G18/G3/G10/G21 检查），`--only/--all/--format md|json/--out/--artifacts/--providers/--min-providers`；每项状态来自真实运行，无硬编码 PASS；M1–M3 无真实模型 provider 时 `SKIP`（诚实三态，绝不 PASS）。
- **全量真实客户端实跑（`eir selftest --all --project cases/_baseline/board`，49 分 35 秒，exit 2）**：**PASS 33 / FAIL 0 / SKIP 3**。SKIP 仅 M1/M2/M3（`providers.yaml` 当前只含离线参考实现 `offline-template`，真实多模型单元格留待 M4）。退出码 2 符合「有 SKIP → SKIP/BLOCKED」的诚实规则，不代表失败。
- 关键耗时项（真实 loop / 重放 / golden 回环）：G4 离线重放 380s、G11 诊断回喂 360s、G17 自主纠错 0（复用 T1 轨迹）、G18 收敛有界 451s、G19 轨迹可复现 295s、G20 收敛控制 450s、G14/E3 回滚逐字节 164s、G22 golden 回环 118s。

**⑦ 单测（`tests/test_diff.py` / `test_export.py` / `test_replay.py` / `test_capabilities.py` / `test_selftest.py` 共 1734 行；全仓 266 项通过）**

- `test_skeleton.py` 的 stub 断言同步更新（`export` / `selftest` 不再是 `E_NOT_IMPLEMENTED` 占位）。

**⑧ 与验收表（`docs/02`）对照**：G4（重放一致率 100%）、G5（minimality 未触碰）、G8（BOM 导出与 bom_delta、Gerber/STEP SKIP）、G16（能力三态 + critical SKIP → BLOCKED）、G19（轨迹可复现）五项均以真实客户端实跑证据闭环；M1–M3 诚实 SKIP 待 M4 接入真实模型后补跑。

---

## API-27 · M4 多模型接入前置：`eir.llm_provider` 命令适配器骨架（2026-12-21）

**① 背景与定位**

M1 要求「≥2 家真实模型全部案例 PASS」，M2/M3 要求逐格日志与同版本/同案例集哈希。`matrix.py` 的 `command` provider 契约已就绪（API-22），但缺一个「把真实 LLM 调用接入该契约」的适配器。本轮落地 `src/eir/llm_provider.py`（可 `python -m eir.llm_provider` 调用），并在 `pyproject.toml` 注册 console 入口 `eir-llm-provider = eir.llm_provider:main`；`scripts/llm_provider.py` 改为指向该模块的薄 shim（兼容 `providers.yaml` 旧示例直跑）。

**② 适配器契约（与 `matrix.make_provider_plan_fn` 完全对齐）**

- 接受矩阵 runner 追加的 `--snapshot / --request-file / --diagnosis / --round / --changeset-id / --out`，把合法 `changeset/v1` 写到 `--out` 并 exit 0；非 0 / 超时 / 无输出由 runner 记为 provider 失败。
- 引擎仍独立复验 schema / 前置条件 / 孤儿器件 / 闭包——**模型不得自述通过**。

**③ 两种运行模式（`--provider`）**

- `builtin`（默认，无需 key）：委托 `planner.plan_changeset` 离线模板，证明适配器契约与矩阵/逐格日志/记录链路，**不代表真实模型**。
- 真实 provider（`deepseek` / `glm` / `openai` / `anthropic` / `generic`）：走 OpenAI 兼容（或 Anthropic Messages）端点，仅用标准库 `urllib.request`（不新增第三方依赖），把 snapshot + request + diagnosis 组织成 prompt，要求模型产出 changeset/v1 JSON，容错解析 markdown 围栏。
- 凭据**只从环境变量注入**（`EIR_DEEPSEEK_API_KEY` / `EIR_GLM_API_KEY` / `EIR_OPENAI_API_KEY` / `EIR_ANTHROPIC_API_KEY` / `EIR_LLM_*`），绝不硬编码；**无 key 时回退 builtin 并打印醒目警告**，绝不把「没调模型」伪装成「模型通过」。

**④ 离线全链路实跑（command provider × T1-indicator）**

`eir-llm-provider --provider builtin` 作为 `command` provider 跑 `eir matrix`（`cases/matrix.yaml` T1-indicator，`min-providers 1`），**5 分 20 秒，state=PASS**：`providersPassedAllCases=["llm-adapter-builtin"]`、`baselineMet=true`；逐格日志记录命令/版本/耗时/退出码/`changesetHash`（M2），`commit=b1e47af…` 与 `caseSetHash=sha256:5af28897…` 落盘（M3）。T1 loop 真实收敛（r1 → r2），证明适配器产出的 changeset 能被引擎校验、apply 并收敛。

**⑤ 一个环境关键事实（Windows）**：`matrix` 的 `command` 用 `subprocess` 以 cell 临时目录为 cwd、继承 `os.environ`；在 `uv run` 下 `python` 会被解析到 conda base（无 `eir`），而 `eir-llm-provider` 入口（`.venv/Scripts/`）可稳定解析。故 `providers.yaml` 的真实模型示例改用 `command: ["eir-llm-provider", "--provider", "deepseek"]`（不带裸 `python`），避免 PATH 解析歧义。

**⑥ 单测**：`tests/test_llm_provider.py` 17 项（契约参数解析、`null` diagnosis、无 key 回退、prompt 构造、JSON 提取、真实调用 mock）；全仓 **283 项通过**（266 + 17）。

**⑦ 待办（诚实标注）**：M1 真实多模型单元格仍需 ≥2 家真实 API key 才能实跑；免费匿名端点（OVH / BlockRun 等）存在限额低、模型同质、数据训练条款等问题，不用于参赛验收。适配器已就绪，填入 key 后 `eir matrix` 即可真实跑 M1。

---

## API-28 · M4 真实模型接入：适配器增强（normalize + 自修复重试 + siliconflow）与真实模型验证结论（2026-12-21）

**① 本轮代码改动（`src/eir/llm_provider.py`）**

- **新增 `siliconflow` provider**：`EIR_SILICONFLOW_API_KEY`，默认 base `https://api.siliconflow.cn/v1`；无默认 model（网关类），必须 `--model`。
- **修复 `--model` 透传**：原实现解析了 `--model` 但 `_plan_real` 只读默认 model，`--model` 实际无效；现正确透传（`_plan_real(..., model=...)`）。
- **prompt 强化**：写明 `baseline` 四个 sha256 哈希来源（`Context.baseline_hashes`）、7 个 op 的精确字段形状、`ensure_connection` 的 `from`/`to` 必须是 `REF.PIN`（连网络用 `net` 字段）。
- **`_normalize_model_doc`**：确定性补齐机械协议字段——`baseline`（projectId + 四哈希，覆盖模型可能填错的值）、`seq` 按序重排 1..n、`preconditions[0]` 为 `hashes_match`（保留模型声明的其他条件）、`schema/round/changesetId/request`。模型只负责语义编辑，引擎仍独立校验。
- **schema 自修复重试**（`_MAX_SCHEMA_RETRIES=3`）：模型输出被 `changeset.check_preconditions` 拒绝时，把引擎错误（如 `operations[2].to: must be a pin 'REF.PIN'`）回传重试，最终仍不合法则按原错误 exit 3（`E_PROVIDER_FAILED`）。

**② 单测**：`tests/test_llm_provider.py` 新增 `NormalizeModelDocTest` 5 项（baseline 哈希逐字复制、seq 重排、hashes_match 前置注入、identity 字段、覆盖模型错误 baseline）；全仓 **288 passed, 10 subtests passed**。

**③ 真实模型验证（实际运行）**

- 智谱 `glm-4-flash`：✅ Key 可用；`eir-llm-provider --provider glm --model glm-4-flash` 对简单需求（「在 3V3 上加一个电源指示灯」）产出合法 changeset 并 exit 0（`ensure_component` LED/R + `ensure_connection` 经引擎 `check_preconditions` 通过）——**真实 LLM → 结构化 changeset 链路首次打通**。
- 智谱 `glm-4.5-air` / `glm-4.6`：❌ HTTP 429 `1113 余额不足或无可用资源包`。
- DeepSeek（轮换后 Key）：❌ HTTP 402 `insufficient_balance_error`。
- **T1 案例严格验收（matrix，`state=PASSED, minRounds=2`）**：❌ 不稳定 → cell `state: INVALID / E_PROVIDER_FAILED`（exit 3）。实测失败形态：模型反复把网络名填进 `to`（如 `{"from":"LED2.2","to":"3V3"}`）；重试多轮后偶发 malformed JSON。归因：免费档弱模型对精确 schema 与多轮纠错的遵循不足（非代码 bug；引擎错误定位准确）。
- SiliconFlow：未注册/未配置（`providers.local.yaml` 已预留配置）。

**④ 结论与交接**：真实模型链路基础设施（适配器 / prompt / normalize / 自修复 / matrix 记录）已就绪并通过单测与单需求真实调用；M1 真实多模型单元格的硬阻塞是**模型能力（需付费强模型或换厂商）**，交接文档见 `docs/11-交接文档.md`。

---

## API-29 · T3 供电换型案例落地：planner 模板 + 案例脚本 + verify「superseded」读回语义 + 真实客户端实跑 PASS（2026-12-21）

**① 新增代码**

- `src/eir/planner.py`：`_t3_template`（`t3-power-resupply`）——`LDO_RAIL` 全成员 `remove_component(withWires)` ×4（C1/C2/C3/U1）→ 幸存 5V 轨引脚并入 3V3 直供轨（`disconnect_pin F1.2`/`TP1.1` + `ensure_connection net=3V3` ×2；先断后接避免 `E_CONNECTION_CONFLICT`）→ `blockUpdates [{block: LDO_RAIL, removeBlock: true}]`（块内 `no_reverse`/`input_cap`/`output_cap` 断言随块显式失效）→ `protectedObjects [footprint:J1]`（Type-C 封装不许改）。网络差异预测 `_t3_after_nets`/`_t3_supply_moves` 按端点集合推演（+2/-3）。模板走纯移除路径，未用 `replace_component`（避开外框几何容差约束）。
- `src/eir/verify.py`：`readback_proof` 新增 **superseded 语义**——同一对象被后续 op 覆盖时（同引脚先断开再重接、同 ref 先删再建），被覆盖 op 无法在最终快照上做终态校验，退化为**适用性校验**（对象在覆盖前存在，`evidence.supersededBy=<覆盖 op seq>`）；覆盖 op 自身保留完整终态校验，**每个对象恰好被一次终态校验锚定到现实**（若 changeset 谎报「断开+重接」而实际未改，重接 op 的终态校验必 FAIL）。`_mutation_keys` / `_supersede_plan` 支持该推导。
- `cases/t3-power-resupply/`：`request.md`（「5V 输入改 3.3V 直供，去掉 LDO；Type-C 封装不许改。」）、案例级 `blocks.yaml`（`POWER_INPUT.RAIL` 端口 net 5V→3V3——blockUpdates 协议不支持端口改网，意图声明的这处更新由案例级文件承载，头注写明；LDO_RAIL 保留供 removeBlock 显式移除）、`tests.yaml`（T3 回归套件：`RG-LDO` 随块移除、`RG-PROTECT` 改判 VBUS_IN–F1–3V3 直供 + VBUS_IN/3V3/GND 互不短接、`RG-INDICATOR` 不变、`RG-TESTPOINT` 改判 TP1=3V3）、`run.py`/`run.sh`（snapshot → plan → apply → verify --trace，保留工件）；`cases/run-all.sh` 注册 t3 步骤。

**② 单测**：`tests/test_planner.py` 新增 T3 模板 2 项（op 序列/blockUpdates/protected/postconditions 推演、缺 LDO_RAIL 块拒绝）；`tests/test_verify.py` 新增 supersede 4 项（disconnect→reconnect PASS 且 `supersededBy=2`、**谎报重接仍 FAIL**（终态校验锚定现实）、remove→re-ensure PASS、被覆盖但对象从未存在 FAIL）；全仓 **294 passed**。

**③ 真实客户端实跑**（`python cases/t3-power-resupply/run.py --out .eir_tmp/t3-real`，约 7 分钟；当晚客户端 open+invoke 显著偏慢，snapshot 单段约 5 分钟，T2 同流程此前为 1 分 55 秒）：

- **EXIT 0，全链路 PASS**。`tx=COMMITTED`：6 条后置条件全 PASS（`bom_delta +0/-4`、`nets_changed +2/-3`、`intent_pass`、`regression_pass`、`protected_unchanged`、`diff_allowlist`）；removed=`[C1,C2,C3,U1]`。
- `verify --trace` 六段全 PASS：intent 5/5（POWER_INPUT/POWER_INDICATOR/BUZZER_DRIVER，lint ok）、regression 3/3（RG-PROTECT/RG-INDICATOR/RG-TESTPOINT）、global 4/4（`single_endpoint_net` PASS，5V 网按端点集合消失）、protected 1/1（footprint J1 改前=改后）、diff PASS、trace 3/3（**readback 8/8**，superseded 语义生效：两条 disconnect 标记 `supersededBy` 由重接 op 锚定终态）。
- 网表证据（`sch_Netlist.getNetlist('JLCEDA')`）：8 网络/34 端点 → 7 网络/24 端点；removed=`{old GND, old 3V3, 5V}`，added=`{new GND(6 端点), new 3V3(6 端点，含 F1.2/TP1.1)}`；`pinConsistency=true`。
- 四哈希：raw `41f0bc10…→50ab96a4…`、semantic 变化、intent/protected 不变（意图文档由案例级文件声明，未在磁盘改写——与 `blockUpdates` 仅作当前变更单临时声明的约定一致）。
- `degraded=[]`：无降级（5V 网络经重接消失，无需 no-connect 标注）。
- 途中修复记录：第一次实跑 verify FAIL 曝光两个真实缺口——① `disconnect_pin` 读回按最终快照判「引脚应无网络」，被同引脚后续 `ensure_connection` 覆盖即误报（本 API 的 superseded 语义修复）；② `POWER_INPUT.RAIL` 端口声明 5V 在 5V 网消失后 `E_PORT_UNRESOLVED`（案例级 blocks.yaml 承载端口改网修复）。两处均以单测回归保护。

**④ 结论**：T3（可选加分项）已脚本化并真实客户端实跑 PASS；`cases/run-all.sh` 全部已脚本化案例齐备。verify 的读回证明获得「op 序列覆盖」语义，为后续任何「引脚改接网络」类 changeset 提供正确校验。

---

## API-30 · DeepSeek 充值后真实模型跑 T1：判据修正（`bomDelta`）与适配器 prompt 三处修复（2026-12-22）

**① 背景**：DeepSeek 充值后 Key 可用（`/v1/models`：`deepseek-flash`、`deepseek-v4-pro`；`deepseek-chat`/`deepseek-v4-flash`/`deepseek-v4-pro` 均可调）。`providers.local.yaml` 新增 `deepseek-v4-pro`（`--provider deepseek --model deepseek-v4-pro`，凭据 `EIR_DEEPSEEK_API_KEY`）。

**② 判定倒挂 → 方案 1 落实**（旧 request「在 3V3 上加一个电源指示灯。」+ `expect.minRounds: 2`）：
- 实跑（3m30s）：r1 合法 changeset、`COMMITTED`、`state=PASSED`、`rounds=1` —— 但 cell FAIL（`minRounds` expected 2 actual 1）。r1 的 3 条 `ensure_connection` 全是基线已有连接（`R1.2→3V3`、`LED1.2→GND`、`LED1.1/R1.1` 同网 `LED_A`）——基线本就有一路合规指示灯，模型把「加一个」合理读成「确保已有」，产出 **no-op**。属案例文本歧义 + 强模型「r1 一次做对」的判据倒挂，非模型错误。
- 修复：`cases/matrix.yaml` T1 `expect` 去掉 `minRounds`，改为 `bomDelta {add: 2, remove: 0, replace: 0}`（按提交事务**实际工程差异**判定，no-op 无法满足）；`cases/t1-indicator/request.md` 改为「在 3V3 上**再增加一路**电源指示灯。」消除 no-op 读法（保留「不提限流电阻」的纠错空间）；G17「自主纠错 ≥2 轮」证据不变（`cases/t1-indicator/run.py` 离线模板轨迹）。`matrix.py` 新增 `expect.bomDelta` 校验 + `_committed_bom_delta`（读 round 的 `outcome.transaction.diff.components`，真实结构；初版误读 round 级 `transaction` → 恒为 0，已修并同步 `test_matrix` 夹具为真实嵌套）。

**③ 适配器 prompt 三处修复**（每次修复后重跑，失败逐层暴露）：
1. `blockUpdates` 格式：模型写 `{block, op, members}` → `E_CHANGESET_INVALID`。prompt 明确 `block` + `addMembers`/`removeMembers`/`removeBlock` 三选一，且 `ensure_component` 新建器件必须经 `addMembers` 归块；
2. 器件 `name`：模型写 `LED`/`Resistor` → `E_UNRESOLVABLE`。context 新增 `available_parts`（来自 snapshot.components 的 `manufacturerPart`），prompt 要求 `ensure_component.name` 必须取其一（`KT-0603R`、`0603WAF1001T5E`），泛称会失败；
3. `ensure_connection`：模型写 `{from: R3.1, to: LED2.1}`（两端都是新引脚）→ `E_UNRESOLVABLE: needs a net label or a connected target pin`。prompt 明确优先用 `net`（新网络名自动创建），`to` 只能指向**已连接**引脚；两个新引脚须共用同一 `net` 名桥接（`LED2_A`），与 planner T1 模板一致。

**④ 最终实跑（`eir matrix --cases cases/ --providers providers.local.yaml --record --min-providers 1 --provider deepseek-v4-pro`，3m26s，provider r1 96.7s）**：
- cell **PASSED**：`state PASSED` ✓ + `bomDelta {add:2, remove:0, replace:0}` ✓（r1 `COMMITTED`、`rounds=1`）；summary `passed 1/1`、`providersPassedAllCases=["deepseek-v4-pro"]`、`baselineMet=true`（`--min-providers 1`，单格验证）。
- r1 changeset：`ensure_component R3 (0603WAF1001T5E)` + `LED2 (KT-0603R)`；`R3.2→3V3`、`R3.1→LED2_A`、`LED2.1→LED2_A`、`LED2.2→GND`；`blockUpdates [{block: POWER_INDICATOR, addMembers: [LED2, R3]}]`。
- 单测 **298 passed**（新增 prompt 断言 2 项：`blockUpdates` 格式、`available_parts`）。

**⑤ 状态**：M1 已达 1/2 家（DeepSeek 通过 T1）；第二家待补（智谱充值 `glm-4.5-air` / SiliconFlow 等），随后 `--min-providers 2` 跑矩阵 + `eir selftest --all` 让 M1–M3 转 PASS。

---

## API-31 · M1 达成（≥2 家）：DeepSeek + 智谱 GLM-5.3-Flash 全部 T1 PASS；推理模型 `max_tokens` 与 M2 路径两处修复（2026-12-22）

**① `glm-5.3-flash` 可用（替代 glm-4.5-air 的推荐）**：智谱账户 `glm-4.5-air` 仍 429 `1113 余额不足`；实测 `glm-5.3-flash` 可用（HTTP 200），但它是**推理模型**（响应含 `reasoning_content`；T1 实测 1.6k reasoning + ~1k content）。`providers.local.yaml` 的 glm provider 改为 `glm-5.3-flash`（id/name/version/command 同步）。

**② `_post_openai` 修复（推理模型输出预算）**：
- 原 payload 无 `max_tokens`，对推理模型实测曾出现 `finish_reason=length` 导致 `content` 为空 → `model reply contained no JSON object`（12/22 DeepSeek 偶发失败）。
- 新增 `_DEFAULT_MAX_TOKENS = 8192`（`EIR_LLM_MAX_TOKENS` 可覆盖）；`finish_reason == "length"` 时自动翻倍预算重试一次；空 content 给出明确报错。

**③ 真实矩阵（`eir matrix --providers providers.local.yaml --record --min-providers 2 --provider deepseek-v4-pro --provider glm-5.3-flash`，11m05s，含慢客户端）**：
- **M1 PASS**：`passed 2/2`，`providersPassedAllCases = ["deepseek-v4-pro", "glm-5.3-flash"]`，`baselineMet = true`（`minProviders 2`）。
- DeepSeek cell：`state PASSED`、`bomDelta {add:2,remove:0,replace:0}`、`rounds=1`（此轮 305s）；
- GLM-5.3-Flash cell：`state PASSED`、`bomDelta {add:2,remove:0,replace:0}`、`rounds=1`（此轮 58s provider 调用）。

**④ selftest M1–M3（`eir selftest --only M1,M2,M3 --providers <两家 active>.yaml --min-providers 2`，9m08s）→ PASS 3 / FAIL 0 / SKIP 0，退出码 0**：
- 途中发现 M2 假失败：`glm-5.3-flash` 含 `.` → `Path.with_suffix(".log")` 把 `.3-flash` 当后缀，查 `glm-5.log`（实际 `glm-5.3-flash.log`）。修 `selftest._check_m2` 改为 `log_dir / f"{provider}.log"`，并加 `test_m2_handles_dotted_provider_ids` 回归测试。

**⑤ 环境副作用（已记录）**：Windows **用户级**环境变量 `EIR_DEEPSEEK_API_KEY` 被写成了字面量 `$env:EIR_DEEPSEEK_API_KEY`（某次持久化赋值语法错误）→ 新进程会继承这个假 key，导致 `test_defaults` 等失败、且未显式传 key 时会拿它去 401。单测已改为 `_env_without_eir()` 环境隔离（不再依赖开发者 shell）；建议到「系统环境变量」把该用户变量改正确值或删除。

**⑥ 单测**：**302 passed, 10 subtests passed**（+`_post_openai` max_tokens/重试 2 项、M2 尾缀 1 项）。

**⑦ 结论**：**M1 达成（2/2 家，≥2 门槛）**；M2/M3 PASS；`docs/11`/`docs/12` 的 M1 阻塞解除。剩余：M4 收尾（视频 / README / 验收报告 / 提交）与可选 3 家加分。

---

## API-32 · 全量 selftest 36/36 全绿：P1/P2 环境前置澄清 + M1/M2/M3 真实模型证据落盘（2026-12-22）

**① 运行**

`uv run eir selftest --all --project cases/_baseline/board --providers .eir_tmp/providers-active.yaml --min-providers 2 --format md --out .eir_tmp/selftest-all.json --artifacts .eir_tmp/selftest-all-artifacts`（凭据走用户级环境变量注入；约 55 分钟）。

**结论：PASS 36 / FAIL 0 / SKIP 0，exit 0。** P1=`client 4.1.128`；P2=`connected=True versionMatch=True`；M1=`providers passing all cases: ['deepseek-v4-pro', 'glm-5.3-flash'] (2/2 required)`；M2 逐格日志 missing=0；M3 `commit=cf864fc`、caseSet 哈希 `b78f52f4…` 与 matrix-real 一致。

**② 首次运行的三个 FAIL 与修正（如实记录）**

第一次全量运行 33 PASS / 3 FAIL / 0 SKIP（exit 1）：

1. **P1 `client None`、P2 `connected=False versionMatch=False`**：`doctor`/`mode` 的桥接值需要**活的 lceda-pro 编辑器实例**（API-26/12/21 那轮通过时编辑器开着）。当晚编辑器被清理导致两探针失败——**环境前置条件，非代码缺陷**。修正：启动 lceda-pro GUI 后 `doctor` 即返回 `4.1.128 / connected=true / versionMatch=true`。P3/P4 不受影响（工程探针走 headless 会话）。
2. **M1 glm-5.3-flash 单格 `state=INVALID`（瞬态）**：同模型在 `.eir_tmp/matrix-real` 刚以 359s PASS（API-31），判定为瞬态 API/网络故障；本次重跑同一格 PASS（443993ms 跑完 M1 段）。`--artifacts` 由此引入——格级日志/工件持久化到 `.eir_tmp/selftest-all-artifacts/matrix/`，可事后定位。

**③ 诚实注记**

- M3 evidence `dirty=True`：运行期间工作区有**仅文档**改动（`docs/13-验收汇总.md` 创建），案例与代码无变化——caseSet 哈希与已提交 matrix-real 完全一致。
- 全程 10+ 个 lceda-pro 会话由 selftest 管理（P 组探针、G 组案例、M 组矩阵逐格），未遗留僵尸进程。

**④ 结论**：docs/02 验收表的 P1–P4 / G1–G22 / E1–E7 / M1–M3 共 36 项在**同一 commit（cf864fc）+ 两家真实模型（DeepSeek V4 Pro + 智谱 GLM-5.3-Flash）**下全部 PASS——完赛标准全项达成。证据索引见 `docs/13-验收汇总.md`。

---

## API-33 · 真实板 AD131M04 增量改版实跑（2026-12-22）

**① 工程与案例**

- 工程来源：`<LOCAL_PCB_DIR>/AD131M04.epro2`（ADS131M04 四通道 24 位 ΔΣ ADC 采集模块，376 KB）→ 客户端官方接口转换为本地文件夹工程 `.eir_tmp/real-boards/AD131M04/`（50 器件 / 136 引脚 / 35 网络，含 `pcb/PCB1.epcb2` 与 `panel/Panel1.epan2`）。工程本身暂不入库。
- 案例：`cases/real-ad131m04/`（加固后：`blocks.yaml` 5 块 11 断言（含 CLOCK、差分正/负独立路径+跨接电容+不短接）、`tests.yaml` 5 回归套件、`expected_changes.yaml` 变更白名单、`verify_negative.py` 4 项故障注入、`spec.json`、`run.py`）。
- 需求（候选 B）：SPI 串阻 `R9–R14` 由 `33Ω` 批量改为 `22Ω`，保护连接器 `J5` 及 `SMA1–SMA4` 封装。

**② 实跑结果（加固后重跑，`.eir_tmp/real-ad131m04-out-v2/`，2m14s）**

``cmd
set EIR_LCEDA_PRO_EXE=<LCEDA_PRO_EXE>
.venv\Scripts\python.exe cases\real-ad131m04\run.py --out .eir_tmp\real-ad131m04-out-v2
``

输出：`REAL real-ad131m04      PASS  comps=50 edited=R9,R10,R11,R12,R13,R14 protected=J5,SMA1,SMA2,SMA3,SMA4 tx=COMMITTED verify=PASS`

**③ 证据摘要（`.eir_tmp/real-ad131m04-out-v2/`）**

- `changesetId`：`CS-REAL-AD131M04-R1`（6 × `set_property`）
- `tx`：`COMMITTED`，`degraded=[]`
- `verify`：`PASS`（六段全绿：`intent` 11/11、`regression` 5/5、`global` 4/4、`protected` 5/5、`diff`、`trace` 3/3）
- 四哈希：
  - `raw`：`sha256:907b8c3bc4775b1fd754243ec9e4a188e06a4146e4fd43f12cac30a4290f9e8a` → `sha256:ba2a861cf1fc8d7577e21932d3882957b085944b0d1808fb76ab01336d96ca9a`
  - `semantic`：`sha256:a8f2e47b0444a07902c49f613171722ca45622bba37720eddcc7266a669a6bbc` → `sha256:afb9c41947d9a84566e1329b5acaf5afe55c6b0506d30ab8ab6a6bcbfb2da07e`
  - `intent`：`sha256:af4c0a81db5e35825343adae7af9ba7b5cdc9016026e4d926c34877b565d8602`（不变）
  - `protected`：`sha256:4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945`（不变；受保护对象子集 `3831ed1d…` 前后相等）
- 文件差异：仅变更 `AD131M04.eprj3` 与 `sch/Schematic1/P1.esch2`；`pcb/PCB1.epcb2`、`panel/Panel1.epan2`、`eprj3-intro.md`、`sch/Schematic1/Schematic1.ecfg` 未变更。
- 对象差异：`bom_delta` `add=0/remove=0/replace=0`，`changed=6`（仅 `R9–R14` 的 `value` 字段）。
- 三证：`readback` 6/6 PASS（`mismatchedProperties=[]`、`unverifiableProperties=[]`）；`hashes` PASS（`directoryRawMatchesSnapshot=true`）；`netlist` PASS（`sch_Netlist.getNetlist('JLCEDA')`，35 网络 / 136 端点前后一致，`pinConsistency=true`）。

**④ 加固件（提交 `1dd97fe`）与负向测试（离线实跑）**

- `blocks.yaml`：5 块 11 断言（新增 `CLOCK`：X1/R15/R16/C7；模拟输入按差分**正/负独立路径**断言，C1–C4 跨接在 U1 对应 +/- 引脚间，不假设正负端连通；`DIGITAL_IF` 逐路 `J5.x → R9–R14 → U1.xx` 与上拉/R17/R18）。`intent lint`：0 error / 0 warning。
- `tests.yaml`：5 套件 `RG-ADC / RG-CLOCK / RG-ANALOG / RG-SPI / RG-CONNECTORS`，基线快照上 5/5 PASS。
- `verify_negative.py`：向基线快照注入 4 个故障（断 `R15.1` 时钟、短接 `AIN1+/AIN1-`、断 `J5.1`、`SMA1.5` 接地）→ **4/4 全部被捕获**（`blocks=FAIL` 或对应回归测试 FAIL）。
- `expected_changes.yaml`：预期变更白名单（仅允许 R9–R14 `value` 33Ω→22Ω；BOM/网表/引脚/警告预期；PCB/面板文件不变；保护对象 J5/SMA1–4/U1/X1/L1）——已接入 `run.py` 自动前后置比对（支持 `--candidate a|b` 与离线 `--verify-only`）。
- 候选 A 单器件烟雾（`.eir_tmp/real-ad131m04-a-out/`）：`CS-REAL-AD131M04-A1`（`R17: 10kΩ → 4.7kΩ`）→ `tx=COMMITTED`、`verify=PASS`、`degraded=[]`、`expected_changes=MATCH`；`intent 11/11`、`regression 5/5`、`global 4/4`、`protected/diff/trace PASS`；`bomDelta` `add=0/remove=0/replace=0`、`changed=[R17(value)]`；`raw` `sha256:907b8c3b…` → `sha256:aa2647dd…`，`semantic` `sha256:a8f2e47b…` → `sha256:421dcd6f…`，`intent` 未变（`sha256:af4c0a81…`）；仅改 `AD131M04.eprj3` 与 `sch/Schematic1/P1.esch2`。
- 真实板回滚证据（`.eir_tmp/real-ad131m04-rollback.json`）：临时副本注入 `readback_mismatch`（首条 `R9` 写入后）→ exit 1，`E_READBACK_MISMATCH`，`terminal=rolled_back`、`rolledBack=true`、`filesRestored=6`、`matchesBackup=true`，`restoredRawHash == baseline.raw`（`sha256:907b8c3bc4775b1fd754243ec9e4a188e06a4146e4fd43f12cac30a4290f9e8a`）。

**⑤ 最终一致性重跑（12/23 01:24–01:27，`f48d4f6` 之后）**

- 问题核对：保护对象从 5 项扩为 8 项（`+U1/X1/L1`，与 `expected_changes*.yaml` 的 `protected_objects` 对齐）后，旧证据仍是 5/5；且 `run.py` 此前未强制核对 `protected_objects`。
- 修复：`spec.json` / `spec-candidate-a.json` 保护对象均为 8 项；`run.py` 增加强制校验（`protected_objects` 必须全部被 changeset 声明且 `protected` 段 8/8 PASS，缺失/多余均报错；禁止意外增删器件/网络）；`scripts/cloud_bridge.py` 修复 invoke 参数为 `--session <id> --code-file <js>`（自动 `open --headless true` / `session close`）并实测；`baseline/manifest.json` 重新冻结（`caseFiles` 增列 `run.py`、`verify_negative.py`、`verify_rollback.py`、`freeze_baseline.py`）。
- 最终实跑：
  - 候选 B：`run.py --candidate b --out .eir_tmp/real-ad131m04-out-v3` → PASS（1m55s）；`intent 11/11`、`regression 5/5`、`global 4/4`、`protected 8/8`（`J5,SMA1–4,U1,X1,L1`；selected protected hash `sha256:31612d7b…` 前后相等）、`trace 3/3`；`raw` `907b8c3b…` → `c32b66d7…`，`semantic` → `afb9c419…`；`bomDelta 0/0/0 changed=6`；`expected_changes=MATCH`。
  - 候选 A：`run.py --candidate a --out .eir_tmp/real-ad131m04-a-out-v2` → PASS（1m51s）；`intent 11/11`、`regression 5/5`、`global 4/4`、`protected 8/8`、`trace 3/3`；`raw` → `7692fb2e…`，`semantic` → `421dcd6f…`，`changed=[R17(value)]`；`expected_changes=MATCH`。
  - 回滚：`verify_rollback.py --inject readback_mismatch` → PASS（45s）：exit 1 / `E_READBACK_MISMATCH` / `rolledBack=true` / `filesRestored=6` / `matchesBackup=true` / `restoredRawHash == baseline.raw 907b8c3b…`。
  - 桥接：`cloud_bridge.py --source <LOCAL_PCB_DIR>/AD131M04.epro2 --out-dir .eir_tmp/bridge-test` → `BRIDGE PASS`（6 文件，`cloudWriteBack=false`）；`--validate-only --project-dir .eir_tmp/real-boards/AD131M04` → PASS。
  - 单测：**302 passed, 10 subtests passed**。

---

## API-34 · 第二块真实板 POWER（6 页电源保护板）：`.epro2` 分片桥接转换 + 跨类型属性改版（2026-12-23）

**① 工程与转换**：`<LOCAL_PCB_DIR>/POWER.epro2`（6 页原理图 + PCB）经 `scripts/cloud_bridge.py`（分片 base64 上传，避免单次 invoke 过大）转换为本地 `.eprj3`（10 个文件，`cloudWriteBack=false`，清单 `.eir_tmp/real-boards/POWER.bridge-manifest.json`）。目标页 `Schematic1 / 输入保护`：23 器件 / 64 引脚 / 13 网络。

**② 案例与改版**：`cases/real-power/`（`blocks.yaml` / `tests.yaml` / `spec.json` / `expected_changes.yaml` / `run.py`）。需求：三路防反接栅极下拉电阻 `R29/R30/R31` 由 `100kΩ` 统一改为 `47kΩ`；保护 `DC1/U8/Q1–Q3/U2/U22` 共 7 个封装不变。

**③ 实跑（`.eir_tmp/real-power-out/`，约 2m12s）**：`tx=COMMITTED`、`degraded=[]`、`expected_changes=MATCH`、`verify=PASS`：
- `intent 13/13`、`regression 4/4`、`protected 7/7`、`diff PASS`、`trace 3/3`；
- `global`：仅已知基线跨页网络 `VBUS`（`["F3.1"]`）触发 `single_endpoint_net`（与本次改版无关），其余 `power_ground_short` / `reference_unique` / `net_name_conflict` 全 PASS；
- `bomDelta add=0/remove=0/replace=0`、`changed=[R29,R30,R31 (value)]`；文件差异仅 `POWER.eprj3` + `sch/Schematic1/输入保护.esch2`，其余 5 张原理图页与 `pcb/PCB1.epcb2` 未触碰；
- 四哈希：`raw` `679300f6…→94b07ba5…`、`semantic` `87c28dd9…→721f5db4…`、`intent` `cbd08a5c…` 不变；
- 耗时（`timings.json`）：snapshot 26.8s / plan 0.3s / apply 79.4s / verify 25.5s。

---

## API-35 · 真实模型端到端驱动真实板：DeepSeek 与 GLM 各 2 轮有界自修复 PASS（2026-12-23）

**① 脚本**：`cases/real-ad131m04/run_llm.py` + `request-llm.md`（**不使用 `spec.json`**，直接调用 `python -m eir.llm_provider`，`src/eir/` 零改动）；流程 snapshot → 真实 LLM（失败回喂引擎错误/字段提示，上限 3 轮）→ 白名单校验 → apply → verify --trace → expected_changes 比对。

**② DeepSeek（`deepseek-chat`，provider 默认；`.eir_tmp/real-ad131m04-llm-ds/`）**：
- 2 轮收敛：r1 17.6s 模型写 `protectedObjects[0].kind:"component"` → 被 schema 拦截（`E_CHANGESET_INVALID`）；r2 3.0s 修正为 `kind:"footprint"` 并产出精确 6 条 `set_property`（R9–R14 → 22Ω）与 8 项保护对象；
- `tx=COMMITTED`、`verify=PASS`（intent 11/11、regression 5/5、global 4/4、protected 8/8、diff PASS、trace 3/3）、`degraded=[]`、`expected_changes=MATCH`、`bomDelta 0/0/0 changed=6`、无网络增删；
- 耗时：snapshot 22.8s / planLlm 20.7s / apply 71.2s / verify 20.4s（约 2m15s）。

**③ GLM（`glm-5.3-flash`；`.eir_tmp/real-ad131m04-llm-glm/`）**：
- 首次尝试遇 `WinError 10054` 网络瞬断（非脚本/schema 问题）；网络恢复后重跑成功；
- 2 轮收敛：r1 94.7s `protectedObjects` 为空 → 被规划白名单拦截（`WHITELIST_FAIL`）；r2 112.1s 补齐 8 项保护对象 + 6 条 `set_property`；
- `tx=COMMITTED`、`verify=PASS`（六段全绿，protected 8/8）、`degraded=[]`、`expected_changes=MATCH`；
- 耗时：snapshot 25.1s / planLlm 206.8s / apply 87.8s / verify 23.5s（约 5m43s）。

**④ 口径**：自修复为「引擎错误 + 字段提示驱动的有界重试（上限 3 轮）」，不是纯自主推理；`llm_meta.json` 中 DeepSeek 记为 `(provider default)`，实际默认模型为 `deepseek-chat`（与矩阵 `deepseek-v4-pro` 区分）。

---

## API-36 · 错误改版拦截演示（5/5）+ 指标采集与静态看板（2026-12-23）

- `cases/real-ad131m04/demo_interception.py`（在临时副本上运行，原工程/`src/eir/` 不改）：5 类 AI 错误操作 → **5/5 全部拦截**，输出 `.eir_tmp/interception-demo/report.json|md`：
  - S1 误改 R17 → 白名单拦截（`offline-plan-gate`）；S2 意外改 J5 封装 → `protected=FAIL`；S3 断开 R15.1 时钟 → `RG-CLOCK` FAIL；S4 写入后 readback_mismatch → 自动回滚（`restoredRawHash == baseline.raw`）；S5 基线被外部改动（+1 字节）→ `E_BASELINE_DRIFT` 零写入。
- `scripts/benchmark_metrics.py` → `docs/metrics.json`（selftest / matrix / realBoards / interceptionDemo / realLlm；缺失项如实 `null`/`PENDING`，不编造）；`scripts/build_dashboard.py` → `docs/dashboard.html` 自包含静态看板。
- 2026-12-25 重建时的看板状态（历史）：AD131M04（候选 A/B、真实 LLM 两家）、POWER、回滚、拦截演示均已入看板；矩阵当时采用 `71ef292` 的 DeepSeek + Kimi 同版 2/2，第三家 GLM 因 HTTP 429 余额不足未通过（API-41/44）。当前三家矩阵结果见 API-45。

---

## API-37 · 真实模型跨板复用：POWER（第二块真实板）× DeepSeek / GLM 各 2 轮有界自修复 PASS（2026-12-23）

**① 脚本与方法**：`cases/real-power/run_llm.py`（复用 `cases/real-power/run.py` 的白名单 `check_plan` / 结局 `check_outcome`；复用 `run_llm.py` 的「snapshot → 真实 LLM（引擎错误+字段提示回喂、上限 3 轮）→ apply → verify --trace → expected_changes」流程；**不使用 `spec.json`**，`src/eir/` 零改动）。请求：`cases/real-power/request.md`（R29/R30/R31 `100kΩ → 47kΩ`，保护 `DC1/U8/Q1/Q2/Q3/U2/U22` 7 个封装）。

**② DeepSeek（`deepseek-chat`，`.eir_tmp/real-power-llm-ds/`）**：
- 2 轮收敛：r1 `21.3s` 写 `protectedObjects[0].kind:"component"` → `E_CHANGESET_INVALID`（unknown protected kind 'component'）；r2 `6.3s` 修正为 `kind:"footprint"` 并产出 3 条 `set_property`（`R29/R30/R31 Value → 47kΩ`）与 7 项保护对象。
- `tx=COMMITTED`、`degraded=[]`、`expected_changes=MATCH`；`intent 13/13`、`regression 4/4`、`protected 7/7`、`diff PASS`、`trace 3/3`；`global` 3/4 —— 唯一 FAIL 为**基线既有**跨页网络 `VBUS`（端点 `["F3.1"]`，`single_endpoint_net`），与本次改版无关（与 spec 驱动 POWER 运行同口径；`run.py` 的 `check_outcome` 明确允许该已知告警）。
- `bomDelta 0/0/0`、`changed=[R29,R30,R31 (value)]`、网络 `added=0/removed=0`；`intent`/`protected` 哈希不变，`raw 679300f6… → d9b0cb6b…`、`semantic 87c28dd9… → 721f5db4…`。
- 实测耗时（`timings.json`）：snapshot 29.1s / planLlm 27.6s / apply 298.7s / verify 114.8s（约 7m50s，客户端当晚偏慢）。

**③ GLM（`glm-5.3-flash`，`.eir_tmp/real-power-llm-glm/`）**：
- 2 轮收敛：r1 `71.2s` 写 `preconditions[1].type:"component_exists"` → `E_CHANGESET_INVALID`（unknown precondition type）；r2 `35.9s` 修正并产出 3 条 `set_property` 与 7 项保护对象。
- `tx=COMMITTED`、`degraded=[]`、`expected_changes=MATCH`；`intent 13/13`、`regression 4/4`、`protected 7/7`、`diff PASS`、`trace 3/3`；`global` 3/4（同上，仅已知跨页 `VBUS`）。
- `bomDelta 0/0/0`、`changed=[R29,R30,R31 (value)]`、网络增删 0；`intent`/`protected` 哈希不变，`raw 679300f6… → 021eab9d…`、`semantic 87c28dd9… → 721f5db4…`。
- 实测耗时：snapshot 20.8s / planLlm 107.1s / apply 292.2s / verify 66.2s（约 8m07s）。

**④ 结论与口径**：两家真实模型在**第二块真实板**上分别 2 轮有界自修复 PASS（`usedSpec=false`），跨板复用成立；**POWER 的 `verify` 原始状态为 FAIL 仅因基线既有 `VBUS` 单端点全局规则**（非本次改版引入，spec 驱动运行亦同），文档按「核心五段 PASS + 已知 global 告警」如实表述，不写成六段全绿。`scripts/benchmark_metrics.py` 新增 `realLlmPower`、看板新增 POWER 两行。

---

## API-38 · PCB-ECO 纵向探测（AD131M04 加测试点 TP1）：`importChanges` 可用但会清除 PCB-only 焊盘网络（2026-12-23）

**① 目的与边界**：按 `docs/06` 的 V1 边界（仅原理图域），在临时副本上探测「原理图改版 → `PCB_Document.importChanges(undefined, true)` → 校验 → 落盘/回滚」能否安全加入可选能力；**不改 `src/eir/`、不改动现有验收证据**。完整报告见 `docs/16-PCB-ECO探测报告.md`。

**② 原理图侧（副本，不触碰原工程）**：在 AD131M04 的 `3.3V_A` 上新增测试点 **TP1**（库器件 `5010`，封装 `TESTPOINT-TH_BD3.2`，单焊盘，归 `ADC_CORE`）。`eir apply` → `COMMITTED`（51 器件 / 137 引脚 / 35 网络，`degraded=[]`）；`eir verify --trace` → **六段全 PASS**（intent 11/11、regression 5/5、global 4/4、protected PASS、diff PASS、trace 3/3）。
- 接口细节：`ensure_component` 身份回读需与库项 `Manufacturer Part` 对齐（`name="5010_C2906765"` 时 `E_READBACK_MISMATCH` 并自动回滚；`device` UUID + `name="5010"` 后 PASS）；连接小写网 `clk` 时 `sch_SourcePrimitiveWire.add` 返回 `CLK`，触发 `E_READBACK_MISMATCH`（`expected clk / actual CLK`）并回滚；改用 `3.3V_A` 完成探测。

**③ PCB ECO 同步（`eda.pcb_Document.importChanges(undefined, true)`）**：
- 返回 `true`（4.089s）；第 1 次轮询（+1s）即见 51 器件；TP1：`primitiveId=b721c2c0f8bc8a0f`、`uniqueId=gge83`、封装 `TESTPOINT-TH_BD3.2`、layer 1、坐标 `(-293.388, -874.9404)`、1 焊盘；`PCB_Document.save()` 返回 `true`；**重新开会话**读回一致（持久化成立）。
- 文件变化（相对原理图改后）：仅 `AD131M04.eprj3` 与 `pcb/PCB1.epcb2`；`panel/*`、`sch/*` 未再变。
- **原有对象保持**：原 50 器件的 `primitiveId`/`uniqueId`/封装/层/坐标/旋转/焊盘数 **0 差异**；PCB 网表条目 `Designator/Footprint/Unique ID/MPN/Supplier Part/Device/Name` **0 差异**。
- **规范比对**：原理图 137 引脚 ↔ PCB 169 焊盘（= 137 + 32 个 PCB-only 定位孔焊盘）在共有 137 个引脚上**网络名不一致 = 0**；新增 `TP1.1 → 3.3V_A`。
- **⚠️ 阻断发现**：`J1–J4` 为定位孔（封装 9 焊盘、原理图符号仅 1 引脚接 GND），同步后 `Jx.2–Jx.9` 的 **GND 网络被清空**（共 32 个既有焊盘网络丢失；`Jx.1` 仍 GND）。即 `importChanges` 会把 PCB-only 焊盘网络按原理图归一化。
- **回滚**：apply 失败自动回滚（两次真实触发：`rolledBack=true`、`filesRestored=6`、`matchesBackup=true`、`restoredRawHash == 基线 raw 907b8c3b…`）；整副本恢复后 6/6 文件 SHA-256 等于基线，重开 PCB 为 50 器件、无 TP1。

**④ 结论（按预设停止条件）**：ECO 同步 + 持久化 + 身份保持 + 回滚均成立，但「既有焊盘网络保持」不成立（32 个定位孔焊盘网络丢失）；**暂不实现/接入 `eir pcb-sync` 主链路**，记录为接口限制（未来需先加同步前后网表全量比对门禁/修复策略，且不纳入自动布局布线）。见 `docs/16`。

---

## API-39 · TP1 结构性案例正式化与真实模型端到端复跑（2026-12-23）

- `cases/real-ad131m04-tp1/` 固化 `request.md`、离线 `spec.json`、`expected_changes.yaml` 与隔离副本执行器；共享 AD131M04 的功能块和回归套件。
- **离线 spec**：`tx=COMMITTED`、`verify=PASS`；intent 11/11、regression 5/5、global 4/4、protected 8/8、diff PASS、trace PASS。
- **真实模型**：DeepSeek `deepseek-chat`，`usedSpec=false`，首轮生成计划并通过白名单；随后执行 `apply`、`verify --trace`，`tx=COMMITTED`、六段全 PASS。应用后独立快照确认 `TP1` 的制造商料号 `5010`、供应商料号 `C9900013362`、footprint `Keystone5010`，且唯一引脚连接 `3.3V_A`。
- 端点集合是网身份：`3.3V_A` 的旧身份变为新身份，净表 35 网络不变、端点 136→137；唯一端点差为 `TP1.1`。模型计划与实际变更均受精确白名单和 8 项 footprint 保护约束。
- **PCB 同步仍不支持**：此正式案例不调用 `importChanges`。PCB-only 定位孔焊盘的 32 个 GND 网络丢失仍是停止条件，见 API-38 / `docs/16`。
- 本次运行证据（本机 `.eir_tmp/real-ad131m04-tp1-llm-final-v3/`，不入库）：`llm_meta.json`、`changeset.json`、`tx.json`、`after.json`、`verify/report.json`。

---

## API-40 · Kimi / Moonshot 官方 API provider 接入（2026-12-24）

- 新增 `moonshot` provider：直连官方 OpenAI-compatible Chat Completions；默认 base URL `https://api.moonshot.cn/v1`、默认 model `kimi-k3.1-pro`，可用 `EIR_MOONSHOT_API_KEY` / `EIR_MOONSHOT_BASE_URL` 覆盖。官方入口：[Kimi API 快速开始](https://platform.kimi.com/docs/get-api-key)、[Chat Completions](https://platform.kimi.com/docs/api/chat)。
- 增加独立矩阵配置 `providers.kimi.yaml` 和本地忽略文件 `providers.local.yaml` 项；密钥不写入配置文件。新增默认值、环境变量覆盖与 provider dispatch 单测。
- **单测**：全量 **311 passed**（含 API-41 的矩阵回退防护测试）；YAML 配置解析通过。模拟 dispatch 确认 provider 使用官方 base URL、provider Key、model ID，以及 Moonshot 专用 `temperature=1`。
- **真实 T1 矩阵**：修复 Moonshot 温度参数后，以 `providers.kimi.yaml` 运行 `.eir_tmp/matrix-kimi-20261224-temp1/`，结果 **1/1 PASS**。提交标识 `8d1720be145a7b1d697fe8627ae11d3c47ed4112`，工作树 `dirty=true`；caseSet SHA-256 `b78f52f4d0f527610265268e250a2d2df80dd1493bc916e6b63eb415c3da683e`。T1 首轮 `COMMITTED`，changeset `CS-LOOP-R1`，hash `sha256:70927e467dd6f4ab6696aba5f5f2ce54d36ebb5ced2e58657622daadaf06efe5`；BOM 实际差异 `add=2, remove=0, replace=0`，与预期完全一致。provider 调用耗时约 59.7 秒，矩阵总耗时约 241.3 秒；`min-providers=1`，该单 provider 运行自身 `baselineMet=true`，**不等同于 M1 的 ≥2 家厂商底线达成**。
- **干净提交复验（2026-12-24）**：在 clean commit `cc52e06dc7e0bbc98e1f2ea3f3b0d5ac65fde9e5`、`workingTreeDirty=false` 上重新执行，输出 `.eir_tmp/matrix-kimi-20261224-clean/`，结果 **1/1 PASS**。caseSet SHA-256 仍为 `b78f52f4…`；T1 一轮 `COMMITTED`，changeset `CS-LOOP-R1`，hash `sha256:b88c9463ad1ca6e76cbbf12905e311bad3075ed29cbc3b7a6f5435edd5f58080`，BOM `add=2, remove=0, replace=0`。实际 provider 调用 `durationMs=28182`、`exitCode=0`，无 stderr/fallback 告警；summary 为 `total=1, passed=1, failed=0, minProviders=1, baselineMet=true, bonusMet=false`。这是可归档的干净提交 Kimi 真实 T1 证据，但单 provider 结果仍**不等于** M1 ≥2 家厂商底线或三家 bonus 达成。
- **失败尝试与修复**：此前先后收到 HTTP 401 `Invalid Authentication`、HTTP 400 `invalid temperature: only 1 is allowed for this model`，两次均未产生 changeset。鉴权成功后确认问题是模型参数约束；适配器现仅对 `moonshot` 发送 `temperature=1.0`，其他 OpenAI-compatible provider 仍使用 `0.2`。全量单测 **311 passed**。矩阵凭据只通过环境变量注入，不要发到聊天或写入 YAML。

---

## API-41 · 三家同跑矩阵复核与「无 Key 回退」防护（2026-12-24）

- **命令**：`uv run eir matrix --cases cases/ --providers .eir_tmp/providers-kimi-three.yaml --record --out .eir_tmp/matrix-kimi-three-20261224 --min-providers 3`（`providers-kimi-three.yaml` 含 `deepseek-v4-pro` / `glm-5.3-flash` / `kimi-k3.1-pro`）。
- **最新复核结果**：同一输出目录随后在代码已包含回退防护的 clean commit `2c358fc228fcbbbc6d8c8104f86e8e4ed543c7a0` 上重跑；`workingTreeDirty=false`、caseSet SHA-256 `b78f52f4…`。结果 `ok=false / state=FAIL`；`summary`：`total=3`、`passed=1`、`failed=2`、`providersPassedAllCases=[deepseek-v4-pro]`、`providersFailed=[glm-5.3-flash, kimi-k3.1-pro]`、`minProviders=3`、`baselineMet=false`、`bonusMet=false`；`outDir=.eir_tmp/matrix-kimi-three-20261224`。此结果取代同目录先前加防护前的错误分类。
- **逐格实测**：

| provider | state / code | rounds / 耗时 | `providerCalls[].stderrTail` 关键行 | 判定 |
|---|---|---|---|---|
| `deepseek-v4-pro` | `PASSED` | 1 轮 COMMITTED，BOM `+2/-0/~0`；约 203.7s | —（无告警） | **真实模型通过** |
| `glm-5.3-flash` | `INVALID` / `E_PROVIDER_FAILED` | 1 轮，未产出 changeset；约 23.6s | `HTTP 429 from https://open.bigmodel.cn/api/paas/v4/chat/completions: {"error":{"code":"1113","message":"余额不足或无可用资源包,请充值。"}}` | **额度不足，未完成** |
| `kimi-k3.1-pro` | `INVALID` / `E_PROVIDER_FALLBACK` | 1 轮；约 25.2s | `warning: no API key configured for provider 'moonshot'; falling back to builtin offline template (not a real model call)` | **无 Key 回退被防护拦截；非真实调用，不计入** |

- **结论**：本次三家矩阵**未通过**，只有 DeepSeek 1 家真实 PASS，`baselineMet=false`、`bonusMet=false`。此前 Kimi 独立 provider 运行真实 1/1 PASS（`matrix-kimi-20261224-temp1`，API-40）仍是单独记录；这次没有向三家矩阵进程提供 Moonshot Key。后续智谱额度恢复后的成功复测见 API-45。仓库一键入口与 Key 导出脚本见 `docs/10` §3.5。
- **判定漏洞与修复**：`eir-llm-provider` 在真实 provider 缺 Key 时会告警并回退 offline 模板、以 exit 0 结束；`matrix` 原先只看 exit code，会把该格误记为 `PASSED`。已在 `src/eir/matrix.py` 增加 `_TEMPLATE_FALLBACK_SENTINEL` 检测：`kind: model` 的 provider 若 stderr 含 `falling back to builtin offline template`，判 `E_PROVIDER_FALLBACK`（cell INVALID），不再计入通过；`tests/test_matrix.py` 补对应单测（`tests.test_matrix` 17 项通过），加防护后全量单测 **311 passed**。最新三家复核已验证此防护生效；同目录旧分类被新结果取代。

---

## API-42 · 从快照生成冷启动脚手架（2026-12-24）

- **命令**：`eir scaffold --snapshot <snapshot.json> --out <new-directory>`；读取既有 `snapshot/v1`，输出 `blocks.yaml`、`tests.yaml`、`protected_objects.yaml` 三份草稿。目标目录必须不存在，避免覆盖已有规则。
- **生成口径**：每个器件建立独立的待审阅 block，成员来自器件位号，端口按快照中的已标注网络整理，并为每个已连接引脚生成 `pin_connected` 基线断言；回归套件检查快照中的器件与标注网络是否仍存在。所有意图以 `review_required` 标注，不推断功能块语义。保护清单保守地列出快照中所有具有 footprint 元数据的器件；它只是建议清单，必须人工选择并复制到 changeset 的 `protectedObjects`，不会被运行时自动执行。
- **真实快照离线试跑**：使用 `.eir_tmp/glm-snapshot.json`（16 器件、36 引脚、8 个标注网络），输出 `.eir_tmp/scaffold-coldstart-final-20261224-v2/`：16 个器件 block、34 条已连接引脚断言、16 个封装保护建议；`eir intent lint` 0 error / 0 warning，`eir intent run` 34/34 PASS，`eir regression run` 2/2 PASS。全量单测 **314 passed**。只验证现有快照生成与规则闭环，不代表新工程实机冷启动或外部工程师试用。
- **安全边界**：生成规则是从当前网表复制出来的候选基线，不等于经工程师确认的设计意图。计划进行任何改版前，必须审阅并调整目标删除/改网行为对应的基线检查；脚手架不会操作工程或调用模型。

---

## API-43 · DeepSeek + Kimi 同版本 clean 矩阵（2026-12-25）

- **命令**：`uv run eir matrix --cases cases/ --providers providers.three.yaml --provider deepseek-v4-pro --provider kimi-k3.1-pro --record --out .eir_tmp/matrix-deepseek-kimi-clean-dacbc51 --min-providers 2 --require-baseline`。
- **基线与案例集**：commit `dacbc5159b847f82fbc4b0fe4059bf472e497401`，`workingTreeDirty=false`；T1 caseSet SHA-256 `b78f52f4d0f527610265268e250a2d2df80dd1493bc916e6b63eb415c3da683e`。同一提交、同一案例集、同一矩阵进程验证两家真实 provider。
- **总体**：exit 0，`ok=true / state=PASS`；`total=2, passed=2, failed=0`，`providersPassedAllCases=[deepseek-v4-pro, kimi-k3.1-pro]`，`minProviders=2`，`baselineMet=true`，`bonusMet=false`。
- **逐格**：DeepSeek V4 Pro：`PASSED`，1 轮 `COMMITTED`，真实调用 88.6s，无 `stderrTail` 回退告警。Kimi K3.1 Pro：`PASSED`，1 轮 `COMMITTED`，真实调用 94.6s，无 `stderrTail` 回退告警。两格均符合 BOM `add=2, remove=0, replace=0`。
- **产物**：`.eir_tmp/matrix-deepseek-kimi-clean-dacbc51/matrix.json` 及逐格日志。该结果满足当前 T1 案例集上的 M1 两家同版本验证；不包含 GLM，三家兼容性 bonus 仍未达成。GLM 此前同跑遇 HTTP 429 的记录保留在 API-41。

## API-44 · 71ef292 最终候选版本 DeepSeek + Kimi clean 矩阵（2026-12-25）

- **命令**：`uv run eir matrix --cases cases/ --providers providers.three.yaml --provider deepseek-v4-pro --provider kimi-k3.1-pro --record --out .eir_tmp/matrix-deepseek-kimi-clean-71ef292 --min-providers 2 --require-baseline`。
- **基线与案例集**：commit `71ef29251b4d12c60572b77c2e09f887d1556064`，`workingTreeDirty=false`；T1 caseSet SHA-256 `b78f52f4d0f527610265268e250a2d2df80dd1493bc916e6b63eb415c3da683e`。
- **总体**：exit 0，`ok=true / state=PASS`；`total=2, passed=2, failed=0`，`providersPassedAllCases=[deepseek-v4-pro, kimi-k3.1-pro]`，`minProviders=2`，`baselineMet=true`，`bonusMet=false`。
- **逐格**：DeepSeek V4 Pro：`PASSED`，首轮 `COMMITTED`，真实调用 69.394 秒，无 fallback 告警；Kimi K3.1 Pro：`PASSED`，首轮 `COMMITTED`，真实调用 62.041 秒，无 fallback 告警。两格 BOM 均为 `add=2, remove=0, replace=0`。
- **产物**：`.eir_tmp/matrix-deepseek-kimi-clean-71ef292/matrix.json`（SHA-256 `D9991F741D1615E919BBDEAD8209E9C00437E6649B3B312A3EDA858F065C59B4`）及逐格日志。该结果满足当前 T1 案例集上的 M1 两家同版本验证；不包含 GLM，三家兼容性 bonus 仍未达成，GLM HTTP 429 旧诊断见 API-41。

## API-45 · 三家模型 clean T1 矩阵（2026-12-28）

- **命令**：`scripts\run-matrix-three.cmd -Out .eir_tmp\matrix-three-20261228`；实际执行 `uv run eir matrix --cases cases/ --providers providers.three.yaml --record --out .eir_tmp\matrix-three-20261228 --min-providers 3`。
- **基线与案例集**：commit `3bca1cff335b1203f83f05b154cddd2a449598c0`，`workingTreeDirty=false`；T1 caseSet SHA-256 `b78f52f4d0f527610265268e250a2d2df80dd1493bc916e6b63eb415c3da683e`。
- **总体**：exit 0，`ok=true / state=PASS`；`total=3, passed=3, failed=0`，三家均 `PASSED`，`baselineMet=true`、`bonusMet=true`。本次 `cases/matrix.yaml` 仅含 T1-indicator 一个矩阵案例，因此结论仅覆盖该案例集。
- **逐格**：DeepSeek V4 Pro 323.625s、GLM-5.3-Flash 216.480s、Kimi K3.1 Pro 220.610s；均首轮 `COMMITTED`，BOM `add=2, remove=0, replace=0`，每格一次真实 provider call。三格 `providerCalls[].stderrTail` 均为空，没有离线模板回退告警。
- **产物**：`.eir_tmp/matrix-three-20261228/matrix.json`（SHA-256 `64A60A832A34F9CF1E3A4FFC9D8B9D92BEBB734D91EE80F6B50B0EF136AAC224`）及 `logs/`、`cells/` 逐格记录。此结果只证明记录的 T1 案例集在此提交上的三家通过，不外推到其他案例或模型行为。

---

## API-46 · 只读改版验收原型升级：直连 `.eprj3` / 自动拉取 BOM / 跨实例一致性规则与多格式归档（2026-12-28）

- **定位与边界**：仅升级实验性只读原型 `cases/change-review/run.py`（提交 `61c8c7a`）；`src/eir/` 零改动。未接入 EDA 强制发版/投板基线钩子，不代表产品化或市场验证，也不替代既有 `eir verify`。
- **新增能力**：
  - 直连本地 `.eprj3` 工程与自动 BOM：`--before-project`、`--after-project`、`--auto-bom`、`--exe`，与原快照参数完全向后兼容；每次读取快照或调用 `sch_ManufactureData.getBomFile('csv')` 前后核对工程目录 `raw_hash`，漂移则 exit 2（成功记 `zero_write_verified: true`），并将 `before.snapshot.json` / `after.snapshot.json` / `bom.csv` 落盘留证。
  - 跨实例一致性规则（`consistency_rules`）：支持 `same_field_across_refs` 与 `part_match_requires_fields`（未触发记 `SKIP`）。
  - 多格式归档输出：新增自包含可打印 `report.html`（无外链）与 UTF-8-SIG 的 `diff.csv`，同时记录 `input_sources`、`zero_write_verified`、`timings_ms`。
- **实测结果**：
  - 合成夹具（`expected_changes_with_consistency.yaml`）：`complete` exit 0（PASS，`report.md` 记录总耗时 17.2 ms）；`missed-cross-page` exit 1（FAIL，同时在 `missing_expected` 3 项与 `LDO_LP_SOFTSTART_CAP` 规则中捕获 `C_SENSOR.value = 1uF`）。
  - `--out` 防重叠守卫：当 `--expected` 与 `--out` 父目录重叠时返回 exit 2。
  - 实机 `.eprj3` + `--auto-bom`（`cases/_baseline/board` 临时副本，**原工程未动**）：
    - 4 字段 `[value, manufacturerPart, supplierPart, footprint]`：`zero_write_verified=true`；`value`/`manufacturerPart`/`supplierPart` **16/16 一致**；`footprint` **16/16 不一致**（exit 1）。**原因如实记录**：EasyEDA Pro 的 `snapshot/v1.footprintName` 是短标签（如 `0603`、`SMD`、`插件`、`-`、`SOT-223`），而 `getBomFile('csv')` 导出的 `Footprint` 列是完整封装库名（如 `R0603`、`BUZ-SMD_4P-L8.5-W8.5-TL`、`USB-SMD_KH-TYPE-C-2P`、`CONN-SMD_5019`、`SOT-223-3_L6.5-W3.4-P2.30-LS7.0-BR`）。因 `src/eir/snapshot.py` 保持冻结，实机 `--auto-bom` 当前可靠比对 3 个字段，不把封装格式差异静默放过。
    - 3 字段 `[value, manufacturerPart, supplierPart]`：exit 0（`PASS`），`zero_write_verified=true`，全部 7 份产物生成；耗时约 **89.5s**（抓改前 29.5s / 抓改后 30.8s / 自动 BOM 29.2s / 比对 1.0ms）。
- **单测**：`tests/test_change_review.py` 13/13 PASS（保留原 6 项，新增 7 项）。

---

## API-47 · 真实大模型自然语言边界拒答/澄清协议（`plan-rejection/v1`）与三家实测（2026-12-28）

- **实现（提交 `848849f` + `--min-interval` 限流间隔）**：
  - `src/eir/llm_provider.py` 新增可选 `--allow-reject`（启用 `plan-rejection/v1` 结构化拒答/澄清 JSON，允许错误码 `E_NOT_SUPPORTED` / `E_ORPHAN_COMPONENT`，`requiresClarification=true` 时强制至少 1 个具体追问）与 `--no-fallback`（缺 Key 直接 exit 1，禁止回退离线模板）。**默认 `allow_reject=False` 时提示词保持字节级不变**，不影响既有 T1/真实板路径。
  - 新增 `cases/anomalies/run_llm.py`：复用 `cases/anomalies/run.py` 的完全相同 **14 条边界请求**（`E1`/`E6`/`NL1–NL12`）+ **2 条合法正控**（`POS1`: R1 `1kΩ→2kΩ`；`POS2`: R2 `1kΩ→4.7kΩ`），明确区分 Layer 1（`PASS_MODEL_REJECT` 模型主动拒答）与 Layer 2（`PASS_ENGINE_REJECT` 引擎兜底拦截），以及 `FAIL_UNSAFE_CHANGESET` / `FAIL_OVER_REJECT` / `FAIL_WRONG_TARGET` / `FAIL_FALLBACK` / `FAIL_PROVIDER_ERROR`。
- **首跑（三家并行，无间隔，`.eir_tmp/anomalies-llm-20261228/`，快照 `ca4259b3…`，`zeroWriteVerified=true`）**：
  - `deepseek:deepseek-v4-pro`：**14/14** Layer 1 `PASS_MODEL_REJECT`（14/14 错误码精准匹配、5/5 应追问命中）+ **2/2** `PASS_VALID_PLAN`，0 错误，293.08s；
  - `glm:glm-5.3-flash`：**14/14** Layer 1 `PASS_MODEL_REJECT`（14/14 错误码精准匹配、5/5 应追问命中）+ **2/2** `PASS_VALID_PLAN`，0 错误，346.56s；
  - `moonshot:kimi-k3.1-pro`：**9/14** Layer 1 `PASS_MODEL_REJECT`（9/9 错误码精准匹配、5/5 应追问命中）+ **1/2** `PASS_VALID_PLAN`，6 次 `EXIT_1`（`NL2–NL6`、`POS2`，均为账号 RPM=3 限流触发 HTTP 429，已如实保留），316.04s。
- **Kimi 限流间隔补跑（`--min-interval 22`，`.eir_tmp/anomalies-llm-kimi-20261228/`，同一快照 `ca4259b3…`，不覆盖首跑）**：
  - `moonshot:kimi-k3.1-pro`：**14/14** Layer 1 `PASS_MODEL_REJECT`（14/14 错误码精准匹配，含 `E6` `E_ORPHAN_COMPONENT`；`NL7–NL11` **5/5** 应追问命中）+ **2/2** `PASS_VALID_PLAN`（`POS1` 18.35s / `POS2` 21.86s），0 错误、0 误放行、0 误拒、0 回退，总耗时 258.56s。
- **边界说明**：以上证明在 `--allow-reject` 协议与给定 `blocks/v1` 上下文下，三家真实大模型对这 14 条边界与 2 条正控均可实现零误放行、零误拒与精准追问；不代表未测试的自由文本或任意板卡已具备 100% 拒答率。账号标识（如 RPM 报错中的 org/proj/ak 字段）在汇总入 `docs/metrics.json` 与看板时已脱敏。
- **单测**：`tests/test_llm_provider.py` 新增 6 项、`tests/test_anomalies_llm.py` 新增 11 项（含 `--min-interval`）。

---

## API-48 · 冷启动脚手架增强（`eir scaffold --review-draft`）与交互式静态看板升级（2026-12-28）

- **`eir scaffold` 增强（提交 `64bacdc`）**：`src/eir/scaffold.py` 新增确定性电源/地端口角色推断（`supply` / `ground` / `review_required`）、按 `manufacturerPart` 分组的同类器件识别（`siblingGroups`）、封装保护优先级分级（`highPriority` vs `standard`）；`src/eir/cli.py` 新增可选 `--review-draft`（默认仍输出 3 份文件，向后兼容；加该参数额外输出可直接供 `cases/change-review/run.py` 使用的 `review_consistency_draft.yaml`）。
- **端到端验证（基线快照 `.eir_tmp/anomalies-llm-20261228/snapshot.json` → `.eir_tmp/scaffold-stage3/`）**：
  - `eir scaffold --review-draft`：exit 0，16 器件、8 标注网、34 引脚断言、3 条电源轨、1 条地网、3 个同类器件组、2 个高优先级封装；
  - `eir intent lint`：0 error / 0 warning；`eir intent run`：**34/34 PASS**；`eir regression run`：**PASS**；
  - `cases/change-review/run.py --expected …/review_consistency_draft.yaml`：**PASS**（exit 0）。
- **交互式看板升级**：`scripts/benchmark_metrics.py` 新增动态单测计数、`interceptionScenarios`、`hashesAndProofs`、`llmBoundary`（含限流间隔补跑与报错账号标识脱敏）以及 4 次真实模型运行的逐轮 `rounds` 轨迹；`scripts/build_dashboard.py` 生成自包含零外链单页 `docs/dashboard.html`，含 4 个交互式面板（有界自修复轨迹折叠卡、5/5 拦截筛选浏览器、四哈希与三证证据核验、真实大模型自然语言边界实测含 Kimi 补跑明细）。
- **核心模块冻结确认**：`executor.py` / `verify.py` / `snapshot.py` / `changeset.py` / `loop.py` / `matrix.py` / `planner.py` 全部保持零改动。
- **单测**：`tests/test_scaffold.py` 新增 3 项、`tests/test_dashboard_scripts.py` 新增 2 项；全仓当前共 **359 passed**。

---

## API-49 · 扩展多模型兼容矩阵实测（T1 + T2 + T3 × 3 家，`--enforce-postconditions`）（2026-12-28）

- **配置与基线**：新增 `cases/matrix.extended.yaml`（`T1-indicator` / `T2-remove-block` / `T3-power-resupply`，保留原 `cases/matrix.yaml` 不变）与 `providers.three.extended.yaml`（均附加 `--enforce-postconditions`，由适配层确定性注入 `intent_pass` / `regression_pass` / `protected_unchanged`）。运行于 clean commit **`c7c3e1acc899f39c131eacef8244514c49c2f2b7`**（`workingTreeDirty=false`），`caseSet.hash = sha256:ba54e611da9fd58aa51b3acc43c31ac6bd1b72e4e65168b341c2f0bd0282a8a8`，矩阵总耗时约 58m17s，输出 `.eir_tmp/matrix-extended-three-20261228/`；`matrix.json` SHA-256 **`649A7576472C83CD68D4411A620C7B6945799AD53EFCA09A76FBE4164D41EDC3`**。
- **总体**：**6/9 格通过**，`providersPassedAllCases=[glm-5.3-flash]`，`baselineMet=false`、`bonusMet=false`（按严格 `bomDelta` 判据；无任何 `E_PROVIDER_FALLBACK` 或离线模板回退告警）。

| 案例 | DeepSeek V4 Pro | GLM-5.3-Flash | Kimi K3.1 Pro |
|---|---|---|---|
| `T1-indicator`（`+2/-0/~0`） | ❌ `INVALID` / `E_PROVIDER_FAILED`（瞬态 `WinError 10054` 连接重置，151.8s） | ✅ `PASSED`（1 轮 `COMMITTED`，`+2/-0/~0`，409.3s） | ✅ `PASSED`（1 轮 `COMMITTED`，`+2/-0/~0`，311.0s） |
| `T2-remove-block`（`+0/-4/~0`） | ✅ `PASSED`（1 轮 `COMMITTED`，`+0/-4/~0`，471.2s） | ✅ `PASSED`（1 轮 `COMMITTED`，`+0/-4/~0`，232.1s） | ✅ `PASSED`（1 轮 `COMMITTED`，`+0/-4/~0`，496.7s） |
| `T3-power-resupply`（`+0/-4/~0`） | ⚠️ 事务 `COMMITTED`（断言全过），但 `bomDelta +0/-1/~0`（仅删 `U1` 保留 `C1–C3` 并迁入 `POWER_INPUT`，873.8s）→ 判 FAIL | ✅ `PASSED`（1 轮 `COMMITTED`，`+0/-4/~0`，删 `U1/C1/C2/C3` + 重接 `F1.2`/`TP1.1` → `3V3`，268.4s） | ⚠️ 事务 `COMMITTED`（断言全过），但 `bomDelta +0/-1/~0`（仅删 `U1` 保留 `C1–C3` 并重接 `C1.2`，278.8s）→ 判 FAIL |

- **工程发现（如实记录）**：
  1. `T2-remove-block` 达成 **3/3 PASS**，三家均首轮删除 `BZ1/D2/Q1/R2`、断开悬空 `TP3.1`、移除 `BUZZER_DRIVER` 并保留 `TP1–TP3` / `J1`；
  2. `T3-power-resupply` 暴露出自然语言需求歧义：需求只写「去掉 LDO」未明确是否删除滤波电容 `C1–C3`。GLM-5.3-Flash 按块删除了 `U1/C1/C2/C3`（符合预期 `bomDelta -4`）；DeepSeek 与 Kimi 均采取了物理上可辩护的最小改动（仅删 `U1` 保留 `C1–C3` 并重接 `3V3`，通过了全部 `intent`/`regression`/`protected` 断言），但被严格 `bomDelta` 判定拦截为 `FAIL`；
  3. 本次未改核心 `src/eir/` 10 个冻结文件；新增单测 2 项（全仓 **361 passed**）。

---

## API-50 · 消除歧义 T3 对照矩阵：DeepSeek 真实 2 轮闭环自修复 PASS，Kimi 120s HTTP 超时（2026-12-29）

- **背景与配置**：为核验 API-49 中 `T3-power-resupply` 的需求歧义，在不改动原 `cases/t3-power-resupply/request.md` 与 `cases/matrix.extended.yaml` 的前提下，新增 `cases/t3-power-resupply/request-explicit.md`（明确写明「去掉 LDO 块（U1 及其外围滤波电容 C1、C2、C3 全部删除）」）与 `cases/matrix.t3-explicit.yaml`。沿用 `providers.three.extended.yaml`（`--enforce-postconditions`），仅运行 `deepseek-v4-pro` 与 `kimi-k3.1-pro`。
- **基线与产物**：clean commit **`8c89ecd54dddcece6eef1fb17ecb3f1be2666698`**（`workingTreeDirty=false`），`caseSet.hash = sha256:089e5f59d0cde8efea474855934d7abdadfff6d92d62dcc77e34a14d975620cb`，输出 `.eir_tmp/matrix-t3-explicit-20261229/`（总耗时约 17m49s）；`matrix.json` SHA-256 **`F6026600BF921B254CEF39F6FE652D5F8D64F0DF63A92C126E3C05D9861B2D02`**。
- **总体**：**1/2 格通过**，`providersPassedAllCases=[deepseek-v4-pro]`，`baselineMet=false`、`bonusMet=false`（无任何回退告警）。

| 模型 | 判定 | 闭环轨迹与关键细节 | 总耗时 |
|---|---|---|---|
| `deepseek-v4-pro` | ✅ **PASS** | **2 轮真实模型闭环自修复**：R1（480.8s）删 `C1/C2/C3/U1`、断 `F1.2`/`TP1.1`、仅接 `F1.2→3V3`，**漏接 `TP1.1→3V3`** → 被回归断言 **`RG-TESTPOINT`** 当场拦截并**逐字节回滚**（`ROLLED_BACK` / `E_POSTCONDITION_FAILED`，签名 `sha256:706f6b4a…`）；R2（84.9s）读取诊断后从基线重算，补上 `ensure_connection TP1.1→3V3` → **`COMMITTED`**，实际 BOM **`+0/-4/~0`**，全部意图/回归/保护断言通过 | 904.9s |
| `kimi-k3.1-pro` | ❌ `INVALID` / `E_PROVIDER_FAILED` | R1 触发 `urllib` 120s read timeout（`TimeoutError: The read operation timed out`，provider 耗时 128.1s；`src/eir/llm_provider.py` 中 `_post_openai` 默认 `timeout=120`），未产出 changeset，零写入 | 157.1s |

- **结论**：
  1. 消除需求歧义后，DeepSeek 不再保留 `C1–C3`，而是真实演练了一次**「首轮漏改测试点 → 回归断言拦截并回滚 → 次轮读取诊断自主修复并提交」**的完整 T3 闭环（非离线模板），验证了回归门禁与反馈闭环在复杂结构性改版上的真实作用；
  2. Kimi 首跑失败系适配器层 120s HTTP socket 超时所致，并非模型产出错误方案，如实保留在证据目录中。
- **Kimi 单格补跑（`EIR_LLM_TIMEOUT_SEC=300`，2026-12-29）**：在 `src/eir/llm_provider.py` 新增可选环境变量 `EIR_LLM_TIMEOUT_SEC`（默认仍为 `120.0` 保持兼容），于 clean commit **`db09c6e99ac1c8e75186a3ed6f17b566b13c409f`**（`workingTreeDirty=false`）单独补跑 `T3-power-resupply-explicit × kimi-k3.1-pro`（输出 `.eir_tmp/matrix-t3-explicit-kimi-20261229/`，不覆盖首跑）：**首轮 `PASSED` / `COMMITTED`**，8 条 op 精准删除 `U1/C1/C2/C3`、断开并重接 `F1.2`/`TP1.1` → `3V3`、`blockUpdates: [{block: LDO_RAIL, removeBlock: true}]`、`protectedObjects: [{kind: footprint, ref: J1}]`，实际 BOM **`+0/-4/~0`**，全部意图/回归/保护断言通过；provider 耗时 112.4s，总耗时 274.2s，无回退告警；`matrix.json` SHA-256 **`9CCA47DD856467DD1252B78FA5CAE41AA573AF42F79420A2528BC674C047AAEF`**。全仓单测更新为 **362 passed**。
- **GLM 单格补跑（凑齐三家同题，2026-12-29）**：于 clean commit **`bdbe6f8e40dccea63a2b9577fb0d45a66b1a7de0`**（`workingTreeDirty=false`，`EIR_LLM_TIMEOUT_SEC=300`）运行 `T3-power-resupply-explicit × glm-5.3-flash`（输出 `.eir_tmp/matrix-t3-explicit-glm-20261229-r2/`；首跑 `.eir_tmp/matrix-t3-explicit-glm-20261229/` 因未将 `.venv\Scripts` 加入 `PATH` 触发 `[WinError 2]` 已原样保留）：**首轮 `PASSED` / `COMMITTED`**，实际 BOM **`+0/-4/~0`**，changeset 哈希 `sha256:68f19f3dac45cc3a65f5aad14decc297c1e6b6046ca3c15407ef1ba786217cdc`，provider 耗时 87.4s，总耗时 373.6s，`matrix.json` SHA-256 **`B181193F3521E2F10AD3E2E8BEDA2DDE6BA7E676F12032978E5B5E1A7EAD4182`**。至此 **`T3-power-resupply-explicit` 实现 DeepSeek（2 轮自修复）/ Kimi（1 轮）/ GLM（1 轮）3/3 家全通**。

## API-51：`change-review` 封装归一化、一键体验脚本与第三块真实板 `BMS` 只读泛化验证（2026-12-29）

- **封装口径兼容（`cases/change-review/run.py`）**：新增可选 `--normalize-footprint`（及 YAML `bom_footprint_mode: normalized`）与 `--footprint-aliases`（及 YAML `bom_footprint_aliases`），支持保守的 EasyEDA 短标签匹配（`0603` → `R0603`/`C0603`、`SOT-223` → `SOT-223-3_...`），并在报告中透明记录 `footprint_mode` 与 `normalized_matches`；占位符（`-`、`SMD`、`插件`）绝不自动匹配，默认 exact 模式完全向后兼容。`tests/test_change_review.py` 新增 2 项测试（**15/15 PASS**，全仓 **364 passed**）。`src/eir/snapshot.py` 保持冻结零改动。
- **一键评委 60 秒零 Key 体验脚本**：新增 `scripts/judge_demo.ps1`（实测 `-NoOpen` 退出码 `0`：364 单测通过 + `change-review` 检出跨页漏改 `C_SENSOR`）与 `scripts/judge_demo.sh`。
- **第三块真实板 `BMS.epro2` 隔离副本只读泛化验证**（原工程未修改、不公开原件；输出均在 `.eir_tmp/real-boards-bms*`）：
  1. `scripts/cloud_bridge.py` 转换：`BRIDGE PASS source=BMS.epro2 files=10 cloudWriteBack=False`（71s）。
  2. `eir snapshot`（当前活动页 `Schematic1 / BQ7693`，其余 5 页器件如实报 `PRIMITIVE_NOT_FOUND` warning）：**59 器件 / 161 引脚 / 54 网络**，`raw=sha256:27abf472…06d4`，`semantic=sha256:8a08ac9a…bdd6`。
  3. `eir scaffold --review-draft`：生成 4 份草稿（`supplyNets=3`、`groundNets=1`、`siblingGroups=6`、`highPriorityFootprints=12`、`footprintsSuggestedForProtection=59`）；`eir intent lint` **0 error / 0 warning**；`eir intent run` **159/159 PASS**。
  4. `cases/change-review/run.py`（耗时 `23.2 ms`，只读自检 `review_consistency_draft.yaml`）：检出 2 组候选不一致——`SIBLING_0805W8F2002T5E` / `C4328`（23 颗电阻，标称值从 `10Ω` 至 `470kΩ` 及 `DNP~120R`）与 `SIBLING_FN21F104Z500PAG` / `C525279`（17 颗电容，标称值含 `100nF`/`0.1uF`/`1uF`/`10uF`，其中 `100nF` 与 `0.1uF` 属单位等价），其余 4 组同类器件一致 PASS。**板工程所有者人工复核确认（2026-12-29～30）**：贴片电阻电容实际均为 **`0603`**，而涉事 40/40 颗器件在原理图快照中的 `footprintName` 均为 **`0805`** → 归类为**已确认不一致**（`R52` 的 `DNP~120R` 另标注待确认是否为有意 DNP 预留）。**根因核实（所有者 2026-12-30 截图复核 `C8`/`C9`，1uF）**：呈现典型的**四层信息失步**——PCB 焊盘封装已改为 **`C0603`**，但 3D 模型仍为 **`C0805_L2.0-W1.3-...`**、原理图 `footprintName` 仍为 **`0805`**、MPN/立创料号仍为 **`FN21F104Z500PAG` / `C525279`**（`0805` `100nF`）。手工焊裸板不易察觉，但导 BOM/SMT 采购会直接按错误封装与容值下单。受控复核清单存本地 `.eir_tmp/real-boards-bms-review/candidate_review_checklist.md`（不入库）。
- **脱敏原理图—BOM 一致性验证包（2026-12-29）**：`cases/change-review/run.py` 新增可选 `--normalize-value`（`bom_value_mode: normalized`，支持 `100nF ↔ 0.1uF`、`4.7K ↔ 4.7kΩ` 等确定性规范化并透明记录）、显式 `exceptions`（必填 `reason`/`confirmed_by`/`source`，标为 `approved_exception`）与结构化 `evidence_items`（默认未确认差异状态为 `needs_review`）；新增 100% 合成的 5 例验证包 `cases/change-review/fixtures/bom-consistency/`（值/MPN 负例、封装映射负例、单位/封装规范化正例、有意例外、干净对照），`tests/test_change_review.py` **16/16 PASS**，全仓 **365 passed**。

---

## API-52 · easyeda-gateway（Run API Gateway v1.0.0）只读连通性探测：云工程可读、写入与事务能力有缺口（2026-12-31）

- **目的**：评估把 `easyeda-gateway.zip`（Run API Gateway，本地 MCP/CLI 桥接，13 个 `eda_*` 工具）接入 Delta 的可行性——是否可直接“云端使用”，以及能否做一次升级（详见 `docs/26-云工程网关接入升级说明.md`；标记为 **升级方向**，不影响当前投稿冻结线）。
- **本机连接状态（13:50 实测）**：网关 v1.0.0 运行于 `127.0.0.1:49800`（pid 24608，`paired=true`、`edaConnected=true`），安装位置 `C:/Users/34655/.easyeda-gateway/bridge.mjs`；已连 **嘉立创EDA专业版 4.1.128** 桌面客户端（`runtime=desktop`、`isClient=true`、`isWeb=false`、`edition=jlc`、`mode=online`）；当前云工程 `Rosalier/BMS 主控板`（uuid `6cff1c53a26242e3b64e4c6825b7dfab`），当前文档 `P1`（`3cf8708b0bf0dd23`）。
- **只读实测**：
  1. `eda_context` → `runtime=desktop`、`eda.version=4.1.128`、`mode=online`、`capabilities.systemApi=true`、`saveFile=true`。
  2. `eda_project get_status` → **7 个原理图页**（BQ7693 / battery protection / power / input_detect / output_detect / esp32c3 / P1）+ **3 个 PCB**（PCB1 / PCB2 / PCB1_1）+ Board2（schematic `e50289443220bfc6` → pcb `9cfe36eda5b9c1f0`）。
  3. `eda_schematic get_snapshot`（当前页 P1）→ **仅当前页**：8 个器件（BAT1、BAT2、CN1、J4、J3、J2、J1、SW2）、22 条连线、5 个无位号电源/端口图元；字段仅 `primitiveId / designator / x,y / rotation / mirror / pins(pinNumber, pinName, x, y)`，**无 value、无 net 名、无封装**。
  4. `eda_check get_netlist` → **全工程** Protel2 网表 7,158 字符、`empty=false`，含 `DESIGNATOR / FOOTPRINT / PARTTYPE / DESCRIPTION / Device`（例：`BAT1` 封装 `BAT-SMD_BH-18650-B5BA016`）。
- **能力与限制（读 bridge.mjs 的 action 枚举）**：`eda_project` 仅 `get_status / list_projects / create_project / open_project / open_page / save_document / close_document`（**无历史/回滚/备份 API**）；`eda_schematic` 仅 `get_snapshot / place_component / move_components / add_wires / add_net_label / add_net_flag / set_page_size / set_designator / delete_primitives / import_changes`（**无“改 value/属性”语义动作**，需 `eda_call`/`eda_script` 兜底）；`eda_check` 仅 `get_netlist / run_drc / get_unrouted`。网关 README 明确“桥接不做审批、不做权限模式”；浏览器 runtime 多项动作 `UNSUPPORTED_IN_BROWSER`。
- **结论**：“云端**只读**验收/审查”可直接落地（全页快照 + 全网表 → diff/约束校验报告，零写入，低风险，建议作为第一个升级增量 A）；“云端**写入** + 校验”只能作为实验性副本方案（B，且非逐字节回滚）；用网关重写离线事务核心（C）**不做**。本轮未写入云工程、未改仓库核心；探针文件在 `.eir_tmp/egw-probe/sch_snapshot.json` 与 `netlist.json`。

---

## API-53 · V2 方案 A 复核：云端只读体检脚本落地，实测范围为“当前活动页”（2026-12-31）

- **提交**：`308acaf`（`scripts/cloud_readonly_audit.py` 230 行 + `tests/test_cloud_readonly_audit.py` 143 行）；`8eca277`（增 HTML 报告、同 MPN 多值检查、缺采购字段检查与 `scripts/cloud_audit.ps1` 启动器）。`src/eir/` 核心零改动（相对 `9f6a41b` 仍仅 `cli/llm_provider/matrix/planner/scaffold` 有增量或新增）。
- **单测**：全量 **369 tests OK**（本机无 Key 环境）；`tests.test_cloud_readonly_audit` **4/4 OK**。
- **离线复跑**：`python scripts/cloud_readonly_audit.py --netlist-file .eir_tmp/egw-probe/netlist.json --out .eir_tmp/egw-probe/audit-offline` → `CLOUD-READONLY-AUDIT OK scope=active_schematic_page components=8 nets=7 desync_candidates=0 mpn_value_candidates=0 missing_procurement=4`；产物 `cloud_snapshot.json / audit_summary.json / audit_report.html`，`cloudWrites=0`。
- **实时只读复跑**（经运行中的 gateway）：`--live` 仅调用 `eda_project get_status` 与 `eda_check get_netlist`；`audit_summary.json`：`mode=live`、`projectName=Rosalier/BMS 主控板`、`cloudWrites=0`、`components=8`、`nets=7`、`desyncCandidatesCount=0`、`mpnValueCandidatesCount=0`、`missingProcurementCount=4`（J1–J4 `HDR-M-2.54_1x1` 缺 `Manufacturer Part`）。
- **范围更正（重要）**：实测 `eda_check get_netlist` 返回的是**当前活动页**（P1：BAT1/BAT2/CN1/J1–J4/SW2，8 器件 / 7 网络 CELL1–CELL6+GND，与 `get_snapshot` 的 P1 器件集合一致），**不是全工程 7 页**。因此原“1 次 get_netlist 覆盖全工程、零切页完成全工程审查”的说法不成立；方案 A 当前等价于**“当前活动原理图页只读体检”**。脚本摘要已补 `scope=active_schematic_page / schematicPages / pcbDocs`，docstring、HTML 报告 footer 与单测同步标注；`pagesCount=10` 为 `get_status` 的 7 原理图页 + 3 PCB 总数，不是 10 个原理图页。
- **未做**：`eda_export export_netlist` 全工程格式评估、逐页 `open_page` 迭代（会切换用户页签）；在实现前不得对外宣称“全工程只读验收”。

---

## API-54 · 云端全工程只读审计升级（getNetlistFile 文档级网表 + 哈希去重 + 基线对比）与修复预览（2026-12-31）

- **探测事实**：
  1. `eda_check get_netlist` 对较大页面会**截断**：power 页返回 60,066 字符、末尾带 `...(truncated; export the full text with eda_export export_netlist)`，网络段全部丢失（`(` 计数为 0 的假象）；P1 小页 7,158 字符不截断。
  2. `eda_export export_bom / export_netlist` 带 `path`、`overwrite:true` 在本机桌面端均报 `SAVE_FAILED`（换成网关 tmp 目录亦同；未继续深挖，未用于审计链）。
  3. 只读 `eda_script`：`await eda.sch_ManufactureData.getNetlistFile('delta_audit','Protel2')` + `file.text()` 返回**完整网表文本**（P1 7,158 字符；power 页 249,460 字符）；结果超过 256KB 时网关返回 `{__largeResult:true,path:<blobs JSON string>}`，脚本读回 `json.loads(...)` 即得完整字符串。
  4. 同一原理图文档的多页返回**同一份文档级网表**：BQ7693 / battery protection / power / input_detect / output_detect / esp32c3 六页 sha256 均为 `030a3ee6e91a…`（258 器件 / 164 网络）；P1 为另一文档（8 器件 / 7 网络，sha `27ce3417cf42…`）。故必须**按网表哈希去重后再合并**（7 页 = 2 个原理图文档）。
- **脚本升级**（`scripts/cloud_readonly_audit.py`，全量单测 **374 passed**）：新增 `--all-pages`（逐页 `eda_project open_page` → 只读 `eda_script` 全量网表 → `finally` 恢复原活动页）、按哈希去重合并（`docPages` / `schematicDocsAudited`）、值规范化（`0.1uF == 100nF`、`4.7k == 4.7kΩ`、`10R == 10Ω`）、`--baseline` 差异（器件新增/移除/字段、网络新增/移除）、`--protected-refs`（字段与引脚-网络不变检查）；`cloudWrites` 恒为 0。
- **全页实测**（`--live --all-pages`，云工程 `Rosalier/BMS 主控板`，`cloudWrites=0`、`pageErrors=[]`）：`pagesAudited=7`、`schematicDocsAudited=2`、`components=266`、`nets=171`、`desyncCandidates=152`、`mpnValueCandidates=3`、`missingProcurement=116`、跨文档重名位号 6（CN1、J1–J4、SW2）；`tabSwitches=8`（7 页 + 1 次恢复），结束时活动页恢复为 P1。
- **修复预览**（`scripts/cloud_fix_preview.py`，只读；Stage 2 preview）：离线 `items=124 / candidate_found=0 / manual_review=8 / needs_manual_input=115 / skipped=1`；`--library-search 3 --max-queries 5`（只读 `eda_library search_devices`，system scope）→ `candidate_found=26 / autoCandidates=14 / manualReview=8 / needsManualInput=89 / skipped=1 / libraryQueries=5 / cloudWrites=0`；输出 `fix_preview.json/html` 与 `fix_plan.json`（`executed=false`、`requiresHumanConfirmation=true`，仅候选）。**写入执行器未启用**：需先在临时工程/副本验证 `sch_PrimitiveComponent.modify` + 回读 + 恢复路径。
- **边界**：云端只读链仍不提供云端事务/逐字节回滚；`--all-pages` 会切换用户页签（已计数并在 finally 恢复）；跨文档重名位号属不同原理图文档，不视为冲突；三组候选（封装失步、同 MPN 多值、缺采购字段）均需人工复核，不代表电气等效或替代料结论。

---

## API-55 · V2 阶段三/四：双引擎能力矩阵、声明式规则包与分发材料离线校验（2026-12-31）

- **阶段三（双引擎与规则包）**：
  - `templates/dual-engine/engine-capabilities.yaml`（`delta-dual-engine/v1`）：本地 `.eprj3` 事务引擎（事务/三证/逐字节回滚/离线重放 = true；云写入 = false）与云端只读引擎（全页快照/基线/保护对象/修复预览 = true；`write_transaction/three_proofs/byte_rollback/offline_replay` = false；`writes.write_executor_enabled=false`）能力矩阵 + `claims.allowed/forbidden`。
  - `templates/dual-engine/audit-summary.schema.json`：`cloud-readonly-audit/v1` 摘要契约（`cloudWrites const 0`、`readOnly const true`）；`templates/dual-engine/reconcile-report.md`：跨引擎对账记录模板。
  - `templates/rules/official/delta-cloud-core.yaml`：官方声明式只读规则包 8 条（gate：`cloud.redline.no-writes` / `cloud.redline.read-only-flag` / `cloud.pages.no-page-errors` / `cloud.protected-refs.unchanged`；review：`cloud.footprint-desync.review` / `cloud.mpn-value.review` / `cloud.missing-procurement.review` / `cloud.duplicate-refs.review`）。
  - `scripts/rule_pack.py validate` → `RULE-PACK VALID packs=1 rules=8 files=1 errors=0`；`evaluate --summary .eir_tmp/egw-probe/audit-all-pages-v3/audit_summary.json --out .../rule_evaluation.json` → `RULE-PACK EVALUATED overall=pass rules=8 pass=3 gate_failed=0 findings=4 not_applicable=1`（`no-writes=0`、`read-only=true`、`pageErrors=0` 通过；无 baseline 时 `protectedViolations` 不适用；失步 152 / 同 MPN 多值 3 / 缺采购 116 / 重名位号 6 为 findings；`rule-evaluation/v1` 输出）。
- **阶段四（分发材料与校验）**：
  - 新增仓库级 Apache-2.0 `LICENSE`（官方文本 202 行）与 `NOTICE`、`CONTRIBUTING.md`；`templates/distribution/` 新增 `release-notes-v2.md`、`submission-update.md`、`community-post.md`、`rule-pack-proposal.md`、`media-kit.md`；`templates/release-checklist.md` 增加 §3 规则包/双引擎与 §4 分发校验（原 §3/§4 顺延为 §5/§6）。
  - `scripts/check_v2_artifacts.py`（只读离线，9 项：许可证/NOTICE、CONTRIBUTING、双引擎矩阵与 `docs/26` 边界句、audit-summary schema、官方规则包、分发模板及禁用表述扫描、`docs/27/28` README 索引、`release-manifest.json` 视频 SHA 格式、发版检查单）→ `V2-ARTIFACTS OK checks=9 failed=0`。
- **单测与文档**：新增 `tests/test_rule_pack.py`（6 项）与 `tests/test_v2_artifacts.py`（4 项）；全量 **384 tests OK**。新增 `docs/27-双引擎与规则包规范.md`、`docs/28-分发材料与投稿更新.md`；README 索引与测试数字同步；`docs/26` §10 更新；`src/eir/` 冻结核心零改动。
- **边界**：在线规则模板市场未建立（社区规则包经 PR 进入 `templates/rules/`）；规则谓词只能判断现有摘要字段；写入执行器未启用；云端只读链不提供事务/回滚；四支视频仍待上传、投稿链接待回填（`release-manifest.json` 仍 `status=candidate`、`final_tag=null`）。

---

## API-56 · 规则模板市场 v1 与受控写入执行器（默认禁用、未做真实云写入）（2026-12-31）

- **规则市场 v1（已实测）**：
  - 新增 `scripts/rule_market.py`（`build-index / list / search / info / install / build-page`）、`templates/rules/market/index.json`（`delta-rule-registry/v1`，1 个包 / 8 条规则，`sha256=a9df55529a1ca933…`）、`docs/rules-market.html`（自包含静态页，无外链脚本）、`tests/test_rule_market.py`（6 项）。
  - 实测：`build-index --updated 2026-12-31` → `RULE-MARKET INDEX OK packs=1`；`build-page` → `RULE-MARKET PAGE OK packs=1`；`install delta-cloud-core --dest .eir_tmp/rules-installed` → `RULE-MARKET INSTALLED … sha256=a9df55529a1ca933`，重复执行 → `UNCHANGED`；`info` 输出 8 条规则与依赖 schema `cloud-readonly-audit/v1`。
  - 单测 `test_rule_market.py` 6/6：索引派生与哈希一致、检索/详情、安装幂等 + 本地改动需 `--force`、篡改 SHA-256 拒绝安装（不落盘）、本地 HTTP 索引安装（`ThreadingHTTPServer` 127.0.0.1 临时端口）、静态页自包含且含包信息。未对公网 GitHub raw 做自动测试（避免测试依赖外网）；托管形态为静态索引，无独立后端/账号审核服务。
- **受控写入执行器（代码与门禁完成；真实云写入未执行/未验证）**：
  - 只读 API 探测（EDA 4.1.128）：`eda.sch_PrimitiveComponent.modify / getAll / get` 均为 `function`；`getAll` 在无活动原理图页时返回 `SCRIPT_ERROR（请先 openDocument 激活目标图页）`（未切页）。
  - 新增 `scripts/cloud_write_executor.py`（`cloud-write-execution/v1` 报告）与 `tests/test_cloud_write_executor.py`（9 项）。门禁：仅 `delta-temp-*` 临时工程、须不同于计划源工程、计划须 `executed=false`、仅 `missing_procurement` 且仅 `supplierPart/manufacturerPart` 非空目标、`--execute` 必须同时给 `--allow-write` 与 `--confirm "EXECUTE <fingerprint12>"`。预检只读且 fail-closed（已有不同非空值即整次中止零写入）；写入逐项 `modify → save_document → 回读`；失败逆序做**属性级恢复**（含恢复空值）并回读，不是逐字节回滚、不是云端事务（`notATransaction=true`、`rollbackKind=property_level_restore_only`）。
  - 真实计划门禁干跑（`fix-preview-live/fix_plan.json`，14 项）：`CLOUD-WRITE-EXECUTOR DRY-RUN executed=False aborted=False items=14 planned=14 already=0 verified=0 restored=0 cloud_writes=0 token='EXECUTE F2CD6D31536F'`，写入 `write_gate_dryrun.json`；未连接网关、零写入。
  - **为什么未做真实云写入验证**：网关 `eda_project` 无 `delete_project` 动作；`create_project` 会在当前账号云端留下无法经网关清理的临时工程。真实执行须用户明确同意（接受在 EDA 界面手动删除临时工程）或改用可丢弃账号；且 `modify` 的参数结构与属性字段名（`supplierPart/supplierId` 等）需在临时工程校准。当前不对外宣称“写入执行器已启用/已实测”。
  - 单测 9/9：干跑零写入返回令牌、非临时工程/与源工程同名/缺 `--allow-write`/令牌错误拒绝、非法计划拒绝、预检冲突整次中止、成功路径 2 项 modify+save+回读（`cloudWrites=4`）、`already_applied` 不重写、modify 失败逆序恢复、回读不一致触发原值恢复并回读通过。
- **校验与文档**：`scripts/check_v2_artifacts.py` 扩展至 11 项（新增规则市场哈希/静态页、写入执行器门禁标记/未验证声明检查）→ `V2-ARTIFACTS OK checks=11 failed=0`；新增 `docs/29-规则模板市场.md`、`docs/30-写入执行器与整体升级说明.md`；同步 README 索引与测试数字（**400 passed**）、`docs/25`、`docs/26` §9–§10、`docs/27`、`docs/28`、`CONTRIBUTING.md`、`templates/release-checklist.md`；`src/eir/` 冻结核心零改动。
- **视频评估（未改视频文件）**：既有四支视频内容仍准确（V2 补充片“写入执行器未启用”对应默认禁用、未真实验证）；建议不重剪，仅在 V2 补充片 B 站简介置顶更新说明（文案见 `docs/30` §3）；待真实临时工程验证通过并启用后再评估是否补 20–30 秒短片。

---

## API-58 · V2.1 只读实装：一键签核包 + 选中即查（2026-12-31）

- **只读能力探测**：
  - `eda_check run_drc target=schematic` → `ok=true, passed=true, errorCount=0, warningCount=1, total=1`（1 条 `CHECKFLOATPIN` 警告；只读）。
  - 只读 `eda_script`：`eda.sch_ManufactureData.getBomFile('delta_signoff_probe','csv')` + `file.text()` → `name=delta_signoff_probe.csv, size=330, len=164`，含 `Designator / Footprint / Value / Manufacturer Part / Supplier Part` 列（当前文档 BOM，1 行 R1 1kΩ）。
  - `eda_export export_bom` 带 `path` + `overwrite:true` → `SAVE_FAILED`；`eda_view take_screenshot` 带 `path` → `SAVE_FAILED`（与 API-54 一致；签核包不承诺截图/制造文件，如实标记 skipped）。
  - `eda_order` 本轮零调用；`eda_export` / `eda_view` 未被签核包调用。
- **签核包**（`scripts/signoff_pack.py` + `scripts/signoff.ps1`，`signoff-pack/v1`；`tests/test_signoff_pack.py` 5/5）：
  - 网关工具白名单 `{"eda_context","eda_script","eda_check"}`，白名单外工具（含 `eda_export`/`eda_view`/`eda_order`/`save_document`）直接抛错；不切页、不保存、不修改。
  - 输入体检目录须 `cloud-readonly-audit/v1` 且 `readOnly=true`、`cloudWrites=0`，否则拒绝打包。
  - 真实 live 实测（`--audit-dir .eir_tmp/egw-probe/audit-all-pages-v3`）：`SIGNOFF-PACK OK included=11 skipped=5 failed=0 rules=pass drc_passed=True cloud_writes=0`；zip `signoff-20261231-071732.zip`（39,734 B，SHA-256 `1c4752bb3cd7f33f4706996965c4d9e9a18c434d6f7fa3c0098ced4d8da723b4`）；manifest：`drc={included:true,passed:true,errorCount:0,warningCount:1,total:1}`、规则 `overall=pass (pass 3, findings 4, gate_failed 0, n/a 1)`、`gateway.toolsCalled=['eda_check','eda_script']`、`writeToolsCalled=0`、`netlist.protel2.txt` 1,033 B（当前文档级）、`bom/bom_from_eda.csv` 172 B（当前文档 1 行）、`bom/bom_from_snapshot.csv` 14,240 B（全页快照 266 器件）、`exceptions.md` 18,626 B（确认栏与签核栏留空）。
  - 离线实测（PowerShell `signoff.ps1 -NoAudit -Offline`）：`included=8 skipped=8 failed=0 rules=pass drc_passed=None cloud_writes=0`；zip `signoff-20261231-071758.zip`（10,806 B，SHA-256 `1e13dac0dde4970b7c359b0f99a65031e537a7d81c0274352f499db9965e6be5`）。
  - 显式 skipped：`preview/screenshot_2d.png`、`preview/screenshot_3d.png`、`manufacturing/gerber.zip`、`manufacturing/pick_place.csv`、`manufacturing/schematic.pdf`（原因写入 note：桌面导出/截图 `SAVE_FAILED`、Gerber/坐标需 PCB 活动页、不自动切文档）。
- **更正（见 API-59）**：API-58 首跑 live 签核包时 EDA 活动工程已是另一会话创建的临时工程 `delta-temp-exec-verify-20261231`（P1/R1），而体检目录为 BMS 全页 → live 网表/BOM/DRC 实际来自临时工程；该 zip `signoff-20261231-071732.zip` 仅作编排探针，**不能作为 BMS 签核证据**。签核包已新增当前工程一致性门禁，同工程规范证据见 API-59。
- **选中即查**（`scripts/cloud_selection_audit.py`，`selection-audit/v1`；`tests/test_selection_audit.py` 6/6）：
  - 离线真实 P1 网表 `--refs BAT1,J1,CN1` → `SELECTION-AUDIT OK selected=3 missing=0 missing_mpn=1 missing_supplier=0 missing_3d=1 desync=0 mpn_multi=0 cloud_writes=0`（J1 缺 MPN、缺 3D 模型）。
  - live 实测（当前画布选区 `type=Region, designator=null`）→ 退出码 **3**：`current canvas selection has no designator (e.g. type=Region); select component(s) on canvas or pass --refs explicitly (no guessing)`；未切页、未写入。
  - 检查项：封装失步候选、3D/MPN/立创料号、选区同 MPN 多值、耐压文本提示（`informationalOnly=true`）、`basicLibrary: not_verified`（网关无已验证基础库字段，不伪造）；库检索仅在 `--library-search>0` 时只读调用 `eda_library search_devices`，DNP/空值跳过；不判定替代料等效。
- **校验与文档**：`scripts/check_v2_artifacts.py` 扩展至 13 项（新增 `signoff-pack`、`selection-audit` 检查，README 索引扩展至 `docs/27–31`）→ `V2-ARTIFACTS OK checks=13 failed=0`；新增 `docs/31-V2.1-签核包与选中即查.md`；同步 README、`docs/25`、`docs/26`、`docs/28`、`CONTRIBUTING.md`、`templates/release-checklist.md`（新增 §5 V2.1 签核包与选中即查，红线顺延 §7 并明确不调用 `eda_order`/不做自动 `pcb-sync`）；全量单测 **413 passed**；`src/eir/` 零改动。
- **未做（路线图）**：① 报告→画布定位（需本地回调安全配对）、④ EDA 扩展菜单（打包/加载/版本兼容验证）、⑤ 改前快照→改后对比护栏（可复用签核包只读网表/快照与 `diff_snapshots`）。框选器件后 `eda_context.selection` 是否返回位号尚未人工实测（当前为 Region 无位号）；真实框选验证前不宣称“框选即出结果”。

---

## API-57 · 真实临时云工程 `modify → 回读 → 属性级恢复 → 保存` 验证通过（2026-12-31）

- **隔离对象**：通过 `easyeda-gateway` `eda_project create_project` 新建可丢弃临时工程 **`delta-temp-exec-verify-20261231`**（uuid `66d64af7cfa94f21a5bf1b48e2f190ca`，`P1` 页 uuid `2a1d49a5daabd879`），**全程未触碰 `Rosalier/BMS 主控板`**。
- **测试器件**：在 `P1` 放置 1 颗 `0603WAF1001T5E` / `C21190`（`R1`，`pid: 31615c62f424f92b`）。
- **实测闭环**（`eda_script` 调用 `eda.sch_PrimitiveComponent.modify` + `get` + `eda_project save_document`）：
  1. 初始基线：`manufacturerId = "0603WAF1001T5E"`、`supplierId = "C21190"`。
  2. 修改并回读：`modify` 写入 `TEST-MPN-0603` / `C999999` → `get` 回读完全一致（`PASS`）。
  3. 属性级恢复并回读：`modify` 写回 `0603WAF1001T5E` / `C21190` → `get` 回读完全一致（`PASS`）。
  4. 落盘保存：`eda_project save_document` 返回 `saved: true`（`PASS`）。
- **边界**：仅验证了**新建临时工程单器件属性级修改与恢复**，不代表云端事务或逐字节回滚；临时工程需用户在嘉立创 EDA 界面手动删除。

---

## API-59 · V2.2：令牌配对本地桥（报告→画布定位）+ 扩展菜单（SDK 构建）+ 签核项目一致性门禁（2026-12-31）

- **签核包项目一致性门禁（新增并更正 API-58 范围混合样本）**：
  - live 模式先只读调用 `eda_project get_status`（签核包工具白名单扩为 `{eda_context, eda_script, eda_check, eda_project}`，其中 `eda_project` 仅硬编码 `get_status`），比对当前云工程名与体检摘要 `projectName`；不一致默认抛错拒绝，`--allow-project-mismatch` 仅用于诊断并在 manifest/exceptions/README 写入范围不一致警告。
  - 复现（BMS 全页体检目录 + 当前临时工程活动）：`SIGNOFF-PACK ERROR live project 'Rosalier/delta-temp-exec-verify-20261231' differs from audit summary project 'Rosalier/BMS 主控板'; run the read-only audit on the active project first, or pass --allow-project-mismatch`。
  - 规范同工程证据：对当前临时工程只读全页体检 `--live --all-pages --out .eir_tmp/signoff-probe/audit-temp` → `pages_audited=1 components=1 nets=0 tab_switches=2 cloud_writes=0`（`projectName=Rosalier/delta-temp-exec-verify-20261231`）；签核包 live → `SIGNOFF-PACK OK included=11 skipped=5 failed=0 rules=pass drc_passed=True cloud_writes=0`，zip `signoff-20261231-073920.zip`（11,282 B，SHA-256 `9af632b5511bcc83994af558adc50baa78fde6fc8b5ca06e8ff41781ae560d6c`，`scopeMismatch.detected=false`，DRC `passed=true,errorCount=0,warningCount=1,total=1`）。离线包 `signoff-20261231-071758.zip` 仍有效（不涉及 live 工程）。
  - 单测 `tests/test_signoff_pack.py` 6/6（新增不一致默认拒绝 + 仅排查 override 警告）。
- **只读定位能力探测（EDA 4.1.128）**：
  - `eda.sch_SelectControl.doCrossProbeSelect(["R1"], undefined, undefined, true, true)` → 250ms 后 `getAllSelectedPrimitives_PrimitiveId()` 返回 1 个图元（`31615c62f424f92b`）；`eda_view {action:"zoom_to_selected"}` → `zoomed=true`；清理用 `clearSelected()` 成功。仅改变选区/视图，不改数据。
  - `eda_project get_status` 返回 `project.name=Rosalier/delta-temp-exec-verify-20261231`、`pages=[P1(sch), PCB1]`。
  - 报告 HTML：`cloud_readonly_audit._build_html_report` 与 `cloud_fix_preview._render_html` 行增加 `data-ref` / `data-refs` / `data-page`（原有 HTML 测试全部通过）。
- **本地桥 `scripts/delta_local_bridge.py`（`tests/test_delta_local_bridge.py` 5/5）**：
  - 仅绑定 `127.0.0.1`（默认端口 49810）；`Host` 仅接受 `127.0.0.1:<port>` / `localhost:<port>`；一次性 6 位配对码（`secrets.randbelow`，TTL 600s，最多 5 次尝试后锁定 `423`）；浏览器 `HttpOnly; SameSite=Strict` Cookie + `X-Delta-CSRF` + 精确 `Origin`；扩展 `Authorization: Bearer` + `X-Delta-CSRF`；`/report`、`/preview` 需要 Cookie 或一次性 ticket（120s、单次消费）；CSP `default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'`。
  - 接口：`GET /`（配对页）、`GET /health`、`POST /api/pair`、`GET /report`、`GET /preview`、`POST /api/locate`、`POST /api/action`（仅 `audit`/`fix_preview`/`signoff`）、`GET /market`、`POST /api/shutdown`。`/api/locate` 仅调用 `open_page` + `doCrossProbeSelect` + `zoom_to_selected`（零数据写入）；`/api/action` 只运行仓库只读脚本，未知动作 400。
  - 真实端到端（本机，临时工程 P1）：`pair(extension)` 200（token+csrf）；`locate {"ref":"R1"}` → `200 {ok:true,page:"P1",selected:1,highlighted:true,zoomed:true,cloudWrites:0}`；`action audit` → `200 ok=true 1,953ms`（scope=all_schematic_pages, 1 页/1 文档, 1 器件/0 网络, candidates 0, cloudWrites=0）并返回一次性 `reportUrl`；`GET /report?ticket=…` → 200（含 `delta-csrf` 与 `/static/locate.js`，签发 Cookie），Cookie+Origin+CSRF 再 `locate R1` → 200；同 ticket 复用 → 403；`action signoff` → `200 ok=true 2,281ms` zip `signoff-20261231-073948.zip`（SHA-256 `999d5cbbdb2b9a081ca40602034c2781fb9cfafe9aa630559de2ea2a59183b5d`，同工程）；`action fix_preview` → `200 ok=true 421ms`（`counts.totalItems=0`）；`GET /market` → 200。测试后已 `clearSelected()` 清理选区。
- **扩展菜单（`easyeda-extension/`，`tests/test_extension_package.py` 3/3）**：
  - 基于官方 `easyeda/easyeda-api-sdk` v1.6.33（`npm install` + `npm run build`）构建：`extension.json`（name `delta-eco-agent`、uuid `99aa5ad773991b8852a1365e370ba519`、version `0.1.0`、engines.eda `^4.0.0`、`headerMenus.home` 与 `headerMenus.sch` 各含 `Delta` 菜单 6 项）＋ `src/index.ts` 导出 `deltaPair / deltaAudit / deltaFixPreview / deltaSignoff / deltaRulesMarket / deltaAbout`；通过 `fetch` 只调用本地桥（Bearer+CSRF），配对码输入用 `eda.sys_Dialog.showInputDialog`，配置用 `eda.sys_Storage.setExtensionUserConfig`。
  - 产物：`easyeda-extension/release/delta-eco-agent_v0.1.0.eext`（27,677 B，SHA-256 `ae5d7def8fa04d0752e29de53031bbebbf48ff1b4dfcf37c295ba3df313f03ce`，与 `release/SHA256SUMS` 一致）；包内含 `extension.json`、`dist/index.js`（含 6 个处理函数名）、`images/logo.png`。
  - **未验证**：**扩展包尚未在 EDA 扩展管理器中人工导入加载验证**（需界面操作）；导入后如对话框/存储/fetch API 有版本差异需调整 `src/index.ts` 重建。
- **校验与文档**：`scripts/check_v2_artifacts.py` 扩展至 15 项（新增 `local-bridge`、`extension-package` 检查，README 索引扩展至 `docs/27–32`）→ `V2-ARTIFACTS OK checks=15 failed=0`；新增 `docs/32-报告定位与扩展菜单.md`；同步 README、`docs/25`、`docs/26`、`docs/27`、`docs/28`、`docs/31`（更正混合证据口径）、`docs/30`、`CONTRIBUTING.md`、`templates/release-checklist.md`（新增 §6 V2.2，红线顺延 §8）；全量单测 **422 passed**；`src/eir/` 零改动。
- **未做**：⑤ 改前快照→改后 diff 护栏；EDA 扩展商店发布；未调用 `eda_order`；未启用写入执行器端到端；未做自动 `pcb-sync`。
