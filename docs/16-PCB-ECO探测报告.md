# PCB-ECO 纵向探测报告（AD131M04 · 2026-12-23）

> 定位：按 `docs/06` 的边界，V1 只做原理图域；本报告是**时间盒内的可行性探测**，用于判断「原理图改版 → ECO 同步到 PCB → 校验」能否安全加入可选能力，不改变现有主链路与验收证据。
> 探测对象：真实板 **AD131M04** 的临时副本（50 器件 / 136 引脚 / 35 网络；6 个工程文件），不在原工程上操作。
> 探测改动：在模拟电源网络 `3.3V_A` 上新增测试点 **TP1**（库器件 `5010`，封装 `TESTPOINT-TH_BD3.2`，单焊盘），归入 `ADC_CORE` 块。
> 环境：嘉立创 EDA 专业版 4.1.128（`lceda-pro` CLI/API），`.eprj3` 本地文件夹工程，仓库 `44f9c7c` 之后的探测工作区（未改 `src/eir/`）。

## 1. 先给结论（按预先设定的停止条件）

**ECO 同步本身可用**：`PCB_Document.importChanges(undefined, true)` 成功把新测试点 TP1 同步进 PCB（50 → 51 器件，焊盘 1 连到 `3.3V_A`），`PCB_Document.save()` 落盘，重新开会话读回仍正确；原有 50 个器件的位号、封装、`Unique ID`、`primitiveId`、坐标/层/旋转与焊盘数**零变化**；原理图↔PCB 规范化网表在**有原理图引脚对应的 137 个引脚上零不一致**；整副本回滚 6/6 文件哈希回到基线。

**但同时发现一个不能忽略的接口副作用**：`importChanges` 会把「只在 PCB 上存在的焊盘网络」按原理图归一化——AD131M04 的 4 个定位孔 `J1–J4`（封装 `定位孔`，各 9 个焊盘，原理图符号只有 1 个引脚）在 PCB 上原本 9 个焊盘全部接 `GND`，同步后**焊盘 2–9 的 GND 网络被清空**（共 32 个既有焊盘网络丢失）。这不符合「原有器件的网络保持」这一探测判据。

**处置（按事先设定的停止条件）**：**暂不把 `eir pcb-sync` 纳入主链路/验收项，也不宣称支持 PCB 同步**；保留为接口限制记录。若未来继续：必须先设计防护（同步前/后 PCB 网表全量比对，发现任一既有网络丢失即中止并回滚整副本；或显式白名单/修复），并在没有此类 PCB-only 焊盘的板上复测。当前不进行这些扩展，以免影响已冻结的 302 单测 / 36 项验收证据。

## 2. 探测步骤与实测结果

### 2.1 基线与原理图改动（在副本上）

| 步骤 | 命令/操作 | 结果 |
|---|---|---|
| 基线清单 | 复制 `.eir_tmp/real-boards/AD131M04` → 工作副本与基线副本；记录 6 个文件的 SHA-256 | 6 文件一致；`before.json` 四哈希 `raw 907b8c3b…` / `semantic a8f2e47b…` / `intent af4c0a81…` / `protected 4f53cda1…` |
| 生成计划 | `eir plan --snapshot before.json --spec spec.json` | `CS-PCB-PROBE-TP1`：`ensure_component TP1 (name=5010, device=c6ef889f…)` + `ensure_connection TP1.1 → 3.3V_A`；`blockUpdates: ADC_CORE addMembers [TP1]` |
| 应用原理图改动 | `eir apply --project <副本> --changeset … --blocks cases/real-ad131m04/blocks.yaml --suite cases/real-ad131m04/tests.yaml` | `COMMITTED`；`proofs.readback` 2/2 OK；净表 50→51 器件、136→137 引脚、35 网络不变；`degraded=[]` |
| 原理图验证 | `eir verify --trace …` | **六段全 PASS**：`intent 11/11`、`regression 5/5`、`global 4/4`、`protected PASS`、`diff PASS`（新增 `TP1`；`3.3V_A` 端点集合增加 `TP1.1`）、`trace 3/3` |

> 探测中暴露的两个小接口细节（未影响最终结果）：
> 1. `ensure_component` 的身份回读需要与库项 `Manufacturer Part` 对齐——最初用 `name="5010_C2906765"`（库项显示名）被 `apply` 回读判为身份不一致并自动回滚（`E_READBACK_MISMATCH`，回滚后 6 文件哈希回到基线）；改为库项 `device` UUID + `name="5010"` 后 `apply` 与 `verify` 均 PASS。
> 2. 同一操作若连接到小写网络 `clk`，`sch_SourcePrimitiveWire.add` 返回的网络名为 `CLK`，触发 `E_READBACK_MISMATCH`（`expected clk / actual CLK`）并被自动回滚；改用 `3.3V_A` 完成探测。该大小写归一化行为建议后续单独核对，本次不据此改动核心。

### 2.2 PCB 侧 ECO 同步（`importChanges`）

| 检查项 | 实测结果 |
|---|---|
| 同步前 PCB | 50 器件、无 TP1；`pcb_Net.getNetlist('JLCEDA')` 50 个器件条目 |
| 调用 `PCB_Document.importChanges(undefined, true)` | 返回 `true`，耗时 **4.089s** |
| 轮询 `pcb_PrimitiveComponent.getAll()` | 第 1 次轮询（+1s）即看到 **51 器件**；`TP1`：`primitiveId=b721c2c0f8bc8a0f`、`uniqueId=gge83`、封装 `TESTPOINT-TH_BD3.2`、layer 1、坐标 `(-293.388, -874.9404)`、旋转 0、**1 个焊盘** |
| `PCB_Document.save()` | 返回 `true` |
| **重新开会话**再读 PCB | 仍为 **51 器件**，TP1 的 `primitiveId`/`uniqueId`/封装/坐标/焊盘数与同步后一致（**保存持久化成立**） |
| TP1 焊盘网络（PCB 网表） | `pinInfoMap["1"].net = "3.3V_A"`（与原理图一致） |
| 文件变化（vs 同步前的原理图改后状态） | 仅 `AD131M04.eprj3` 与 `pcb/PCB1.epcb2` 改变；`sch/Schematic1/P1.esch2` 未再改；`panel/Panel1.epan2` 未改 |

### 2.3 原有对象与网络是否保持（关键判据）

| 判据 | 结果 |
|---|---|
| 原 50 个 PCB 器件位号/封装/`Unique ID`/`primitiveId`/坐标层旋转/焊盘数 | **0 差异**（逐字段比对） |
| 原 50 个 PCB 网表条目的 `Designator / Footprint / Unique ID / Manufacturer Part / Supplier Part / Device / Name` | **0 差异** |
| 新器件 | 仅新增 `gge83`（`TP1`），焊盘 1 → `3.3V_A`；无双写、无丢失 |
| **原 50 器件的焊盘网络** | ❌ **32 个既有焊盘网络丢失**：`J1.2–J1.9`、`J2.2–J2.9`、`J3.2–J3.9`、`J4.2–J4.9` 同步前均为 `GND`，同步后变为空；`J1.1–J4.1` 仍为 `GND` |
| 丢失原因（已定位） | `J1–J4` 是 **定位孔**（封装 `定位孔`，9 个焊盘），原理图符号只暴露 1 个引脚（`pinNumbers=["1"]`，接 GND）。`importChanges` 将 PCB 焊盘网络按原理图引脚映射归一化，未在原理图中体现的焊盘 2–9 被清空。`pcb_PrimitiveComponent.getAll()` 显示这 4 个器件的 `pads` 数仍为 9，仅网络归属被清掉 |

### 2.4 规范化网表一致性（原理图 ↔ PCB）

- 同步后原理图快照：51 器件 / 35 网络 / **137 个引脚**（`TP1.1 → 3.3V_A`）。
- 同步后 PCB 网表：**169 个焊盘** = 137 个原理图引脚 + **32 个 PCB-only 定位孔焊盘**（`J1–J4` 的焊盘 2–9）。
- 在两者共有的 137 个引脚上：**网络名不一致数 = 0**（`schematic_only = 0`）；PCB-only 的 32 个焊盘即 2.3 中丢失 GND 的定位孔焊盘。
- 结论：`importChanges` 后「有原理图引脚支撑」的电气连接与原理图完全一致；差异集中在 PCB-only 焊盘上——它们被归一化清空而不是保留。

### 2.5 回滚与恢复

| 检查 | 结果 |
|---|---|
| apply 失败时自动回滚（探测中两次真实触发：身份不一致、`clk`→`CLK`） | `terminal=rolled_back`、`rolledBack=true`、`filesRestored=6`、`matchesBackup=true`、`restoredRawHash == 基线 raw (907b8c3b…)` |
| 整副本恢复（从基线副本覆盖回工作副本，覆盖前先确认无额外文件） | 6/6 文件 SHA-256 **逐文件等于基线**（`restore-check.json`）；重新打开 PCB：**50 器件、无 TP1** |
| 说明 | ECO 同步与保存涉及多个文件（`AD131M04.eprj3`、`pcb/PCB1.epcb2` 等），**必须整副本备份**，不能只备份 PCB 单文件——与预设一致 |

## 3. 探测结论与后续建议

1. **能力确认**：`importChanges(undefined, true)` 可在本地 `.eprj3` 上免人工确认完成 ECO 同步、`PCB_Document.save()` 可持久化；新增测试点与网络连接正确；原有器件的身份/封装/`Unique ID`/参数/位置保持；整副本回滚可靠。**这部分为后续 PCB-ECO 功能提供了真实依据。**
2. **阻断项**：`importChanges` 会清除「PCB-only 焊盘网络」（本例 4 个定位孔的 32 个 GND 焊盘）。在不做防护的情况下直接提供 `pcb-sync` 可能静默削弱既有连接，**因此按停止条件不进入主链路**。
3. **如果未来继续（另开任务，需重新评估）**：
   - 前置门禁：同步前抓取完整 `pcb_Net.getNetlist`；同步后逐焊盘比对，发现任一既有焊盘网络丢失即中止并整副本回滚（可配合显式白名单/修复策略）；
   - 或选择符号/封装映射完整的板卡（不存在 PCB-only 焊盘），再验证一次；
   - 形态仍限定为「**原理图 ECO 同步 + 网表校验 + 可回滚**」；新增器件默认块状落位，**布局/布线/DRC 由工程师在 EDA 里完成**，不纳入自动布局布线；报告需明确标注待人工事项。
4. **与现有验收的关系**：本探测**不改变** `src/eir/`、`cases/real-*`、302 项单测、36/36 验收自检与两块真实板的既有证据；V1 边界仍为「仅原理图域」。

## 4. 证据与复现材料

- 本机证据目录（`.eir_tmp` 不入库）：`.eir_tmp/pcb-probe/`
  - `before.json` / `after.json`（原理图快照）、`changeset.json`、`tx.json`、`verify/report.*`
  - `pcb-before-sync.json` / `pcb-after-reopen.json` / `pcb-after-restore.json`（PCB 器件与网表）
  - `pcb-sync-result.json`（`importChanges`/保存/TP1 轮询）、`compare-report.json`（规范化比对）、`restore-check.json`
  - 探测脚本：`pcb_read.py` / `pcb_capture.py` / `pcb_sync.py` / `compare.py`；`baseline-manifest.json` / `post-schematic-manifest.json`
  - 正式原理图案例：[`cases/real-ad131m04-tp1/`](../cases/real-ad131m04-tp1/)；可用 `--planner spec` 离线复现 TP1 变更，也可用 `--planner llm` 执行模型计划→白名单→事务应用→`verify --trace`。案例不会执行 PCB `importChanges`，不应把它解释为 PCB 同步能力已正式支持。
- 命令要点：
  ```text
  eir snapshot --project <副本> --blocks cases/real-ad131m04/blocks.yaml --out before.json
  eir plan --snapshot before.json --request-file request.txt --spec spec.json --out changeset.json
  eir apply  --project <副本> --changeset changeset.json --blocks … --suite … --out tx.json
  eir verify --project <副本> --baseline before.json --changeset changeset.json --blocks … --suite … --trace --out verify
  # 会话内：await eda.pcb_Document.importChanges(undefined, true); await eda.pcb_Document.save()
  ```
