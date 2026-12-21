---
name: easyeda-eco-agent
description: >-
  在已有的嘉立创EDA专业版本地 .eprj3 原理图工程上做增量改版（ECO / Engineering Change Order）：
  生成结构化变更单（changeset/v1）→ 事务应用 → 四哈希与三证校验 → 按 blocks/v1 设计意图断言与回归诊断 → 修正收敛，
  不通过则回滚且可离线重放。触发词："改版"、"增量修改"、"在现有工程上加"、"把 5V 改成 3.3V"、
  "删掉这个功能块"、"加个指示灯"、"ECO"。
  仅处理原理图域与本地文件夹工程；PCB、结构件、仿真、在线云工程超出范围，应明确拒绝。
---

# easyeda-eco-agent · 原理图增量改版 Agent

## 这个 skill 解决什么

用户已有本地 `.eprj3` 工程，现在要改。你要做的是**最小增量修改**，并且要能证明两件事：没动的地方真的没动；改完的电路**电气上真的对**。

核心原则两条：

1. **你只产出变更单（`changeset/v1`），不直接操作编辑器。** 变更单由 `eir apply` 事务性落地。
2. **你不只改一次。** 改完必须观测、判定，不通过就自己修正，直到全绿或触发停机规则（上限 / 非单调 / 同签名 / 闭包越界）。

## 每次会话必须先做

```bash
eir doctor --out capabilities.json
```

校验客户端版本（需 ≥ v4.1.118）、发行版、桥接状态、工程类型与能力清单。

- `version < 4.1.118` → 停止，告知用户需升级桌面客户端。**不要用旧版本绕过**：低于该版本的 `cli.js` 是空壳。
- `connected=false` → 请用户先打开客户端，或用 `open` 建会话。
- `projectMode != local-folder`（在线云工程）→ 停止，返回 `E_UNSUPPORTED_PROJECT_MODE`，不要变通。
- `critical SKIP` → 直接 `BLOCKED`（退出码 2），不要开始写入。

## 闭环流程（默认路径）

```bash
eir loop --project <path/to/board.eprj3> --blocks <blocks.yaml> --request "<用户原话>" --max-iters 5
```

内部循环：

1. **snapshot**：读器件 / 引脚 / 网络 + `blocks.yaml` → 快照 + 四哈希（raw / semantic / intent / protected）
2. **plan**：读快照 + 上一轮诊断 → `changeset.rN.json`（**每轮从基线重算**）
3. **apply**：前置条件 → 备份 → 逐条写入 + 读回 → 屏障（可选）→ 三证（读回 / 哈希 / 网表）
4. **verify**：意图断言（6 种）+ 全局规则 + 回归 + 保护对象 → 三态结果（PASS / FAIL / SKIP）

通过则出报告；不通过且未触停机规则则回到 2；触停机规则则停止、回滚基线、报「未收敛」。

收敛后如需独立复核与归档报告（不写工程）：

```bash
eir verify --project <copy> --baseline <before.json> --changeset <cs.json> \
           --blocks <blocks.yaml> --suite <tests.yaml> --trace --out <dir>
# → report.json / report.md / 自包含 report.html / junit.xml + readback.json / hashes.json / netlist.diff.json
eir golden --project <copy>        # 读 → 原样写回 → 重读，semantic_hash 不变（对副本运行）
```

**四条不可违反**：

- **不许自行放宽 `max_iters`**。
- **每轮变更单必须描述「基线 → 目标」的完整改动**，不是在上一轮结果上叠加。
- **失败断言数须下降**；**同签名连续两轮即停**；修正轮**只碰失败断言的依赖闭包** ∪ 原允许范围。
- **退出前必须让工程回到基线或已收敛态**，不留半成品。

收敛控制反例可实跑复核：`python cases/e4-no-converge/run.py`（E4：r1 2 条失败 → r2 1 条 → r3 1 条签名不同但数量不降 → `E_NOT_CONVERGING` 停机并回滚）；`python cases/g20-closure/run.py`（r2 越界操作在写入前被 `E_OUT_OF_CLOSURE` 拒绝，零写入）。

## 生成变更单时必须包含

| 字段 | 要求 |
|---|---|
| `baseline` | 四哈希（raw / semantic / intent / protected），取自快照；不符即 `E_BASELINE_DRIFT`，零写入 |
| `preconditions` | `hashes_match` / `editor_active` / `components_absent` 等 |
| `operations` | 仅 7 种 op，带 `seq` |
| `protectedObjects` | `footprint` / `net`（用 `anchor: "<ref>.<pin>"` 指认）/ `no_connect`；`board_outline` 默认 SKIP |
| `blockUpdates` | 新增器件必须归属某块，否则 `E_ORPHAN_COMPONENT` |
| `postconditions` | `bom_delta` / `intent_pass` / `regression_pass` / `diff_allowlist` 等——**必须是你真实预期的值** |

`postconditions` 是你要兑现的承诺，verify 阶段会被逐项检验。不要写你希望成立的值。

| op | 用途 / 注意 |
|---|---|
| `ensure_component` | 不存在则新增；已存在且属性一致 → no-op；冲突 → 前置条件失败 |
| `remove_component` | 删除器件（会丢 `Unique ID`、断 PCB 关联；原理图域可接受，报告须写明） |
| `set_property` | 改属性（Value 等），必带 `primitiveId` |
| `replace_component` | 换库器件；受外框几何容差 ±5%，`REPLACE_REJECTED` 时改写为 `remove_component` + `ensure_component` 两条显式 op，**不静默回退** |
| `ensure_net_label` | 确保网络标签存在 |
| `ensure_connection` | 引脚接网络（wire 的 `net` 可直接命名网络） |
| `disconnect_pin` | 断开引脚全部连线（`removePinWires`） |

枚举外一律 `E_OP_NOT_ALLOWED`。网络的身份是**引脚端点集合**，不是名字：只改网络名属 `display_only`，不算电气变化。

## 意图断言与全局规则（verify 阶段会跑）

断言由 `blocks.yaml` 编译，6 种类型：`path_matches`（有序路径）、`no_bypass_path`（禁止旁路）、`pin_connected`（引脚归属）、`net_equivalent`（同网，按端点集合）、`nets_not_equivalent`（防短接）、`diff_allowlist`（允许差异白名单）。

全局规则（与块无关）：电源短地、单端悬空网络、位号唯一、网络命名冲突。

收到 FAIL 诊断后，按 `fix_hint` 且只在依赖闭包内生成新变更单。若你判断诊断是误报，**不要擅自改设计**：在报告中列出 `evidence` 与理由，标 `assertion_suspect`，由用户裁决。诊断结构为 `{code, rule, severity, message, evidence, fix_hint, closure}`，可直接作为下一轮输入。

## 边界判定：先判，再动手

| 涉及 | 处理 |
|---|---|
| PCB 布局、布线、层数、一致性 | `E_NOT_SUPPORTED`，说明 V1 仅支持原理图域 |
| 外壳、结构件、3D | `E_NOT_SUPPORTED`，指向官方 `eext-pcb-enclosure-generator` |
| 仿真、SI/PI | `E_NOT_SUPPORTED`，指向官方 `eext-simulation-with-ngspice` |
| 在线云工程（ONLINE） | `E_UNSUPPORTED_PROJECT_MODE` |
| 器件在库中无法匹配 | `E_UNRESOLVABLE`，列候选，不进入 apply |
| 新增器件不归入任何块 | `E_ORPHAN_COMPONENT`，要求先声明块 |

被拒绝时给**可执行的替代方案**，不要只说"不支持"。

## 写入时必须遵守（实测约束）

1. **Source API 优先**：`eda.sch_Source*` 不依赖当前打开的页面；但 `sch_Netlist.getNetlist('Protel2')` / `getNetlist('JLCEDA')` 要求原理图页激活 + 等待一致性屏障 + 短延时（传枚举成员名会静默返回空）。
2. **引脚落点以 `get({designator}).pins` 为准**，不要用 `LIB_Symbol.getGeometry` 的坐标算落点——符号几何 ≠ 实际放置器件的引脚。
3. **`update` 必带 `primitiveId`**；不要往 `properties` 塞内部保留键（`Symbol`、`Device`、`Footprint`、`Unique ID`），会被拒并返回 `PARAM_INVALID`。
4. **`replace` 有内部几何容差（外框 ±5%）**：`REPLACE_REJECTED` 时不要循环重试，按 plan 改写的 remove + ensure 执行，并在报告标注 UUID 变化。
5. **屏障只当性能优化，不当正确性证明**：
   - 磁盘最新 → `eda.sch_SourceDocument.waitForPersistReady({ projectId })`（BETA；云工程返回 `notApplicable`，V1 不支持云工程）
   - 网表/DRC/区域查询最新 → `await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs })`（BETA；仅原理图激活时可用）
   - 真正生效以三证为准：写入后读回 + 哈希比对 + 独立网表比对。不要用固定 sleep 代替屏障。
6. **Source 写入是字面量语义**：不吸附、不合并、不清理已有几何。导线必须水平或垂直，端点精确重合才连接；跨过引脚不算连接。
7. **先查后写**：任何 options 形状、枚举值、方法签名，以本机 `lceda-pro doc api --class-name <Class> --method-name <method>` 为准。
8. **只写允许的目录**：`eda.sys_FileSystem.getProjectsPaths()` 返回的根目录及其子目录之外不可写。
9. **用完关会话**：CLI 自建 session 必须 `session close --session <id> --destroy`；`origin=user` 的会话不要动。
10. **运行中检测到外部修改**：立即中止并报 `E_CONCURRENT_MODIFICATION`，**不要自动恢复**（会覆盖人工改动），保留备份。

## 退出码

| 码 | 含义 |
|---|---|
| 0 | PASS |
| 1 | FAIL |
| 2 | BLOCKED（`critical` 能力缺失、网表不可用等） |
| 3 | INVALID_INPUT（schema / 枚举 / `E_BASELINE_DRIFT` / 闭包越界） |
| 4 | ROLLBACK_FAILED（独立终态，保留备份路径） |

## 其他命令速查

```bash
eir diff   --before before.json --after after.json                # 四层差异 + minimality（未触碰 UUID/端点）
eir export --project <copy> --after snap.json --changeset cs.json \
           --bom --out export-out/                                # 真实 getBomFile('csv') + bom_delta；Gerber/STEP SKIP
eir apply  --project <reset-copy> --changeset cs.json \
           --replay --reference trajectory.json                   # 离线重放，BOM/网表/哈希一致率 100%
eir doctor --probe --editor --out capabilities.json               # 实时能力三态探测 + activeKind=schematic
eir selftest --project <copy> --all --format md --out selftest.json  # 36 项验收自检
```

## 参考

- 闭环、协议与断言：`docs/03-技术方案.md`
- 验收判据：`docs/02-验收表.md`
- 案例与预期：`docs/04-测试案例.md`
- 实测 API 事实：`docs/07-API核实记录.md`
