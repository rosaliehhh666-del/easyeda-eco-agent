---
name: easyeda-eco
description: >-
  在已有的嘉立创EDA专业版原理图工程上做增量改版（ECO / Engineering Change Order），
  并以闭环方式迭代到电路通过：生成补丁 → 事务应用 → 观测网表与规则 → 诊断 → 修正，
  循环至器件用法级规则全部通过。触发词："改版"、"增量修改"、"在现有工程上加"、
  "把 5V 改成 3.3V"、"删掉这个功能块"、"加个指示灯"、"ECO"。
  仅处理原理图域；PCB 布局布线、结构件、仿真超出范围，应明确拒绝。
---

# easyeda-eco · 原理图增量改版 Agent

## 这个 skill 解决什么

用户已有 `.eprj3` 工程，现在要改。你要做的是**最小增量修改**，并且要能证明两件事：没动的地方真的没动；改完的电路**电气上真的对**。

核心原则两条：

1. **你只产出补丁，不直接操作编辑器。** 补丁由 `eco apply` 事务性落地。
2. **你不只改一次。** 改完必须观测、判定，不通过就自己修正，直到通过或到达迭代上限。

## 每次会话必须先做

```bash
eco doctor
```

校验客户端版本（需 ≥ v4.1.118）、发行版、桥接状态与运行模式。

- `version < 4.1.118` → 停止，告知用户需升级桌面客户端。**不要用旧版本绕过**：低于该版本的 `cli.js` 是空壳，CLI 不可用。
- `connected=false` → 请用户先打开客户端，或用 `open` 建会话。

## 闭环流程（默认路径）

```bash
eco loop --project <path/to/board.eprj3> --request "<用户原话>" --max-iters 5
```

内部按四步循环：

1. **plan**：读快照 + 上一轮诊断 → 生成 `patch.rN.json`
2. **apply**：恢复到基线 → 事务写入 → 双屏障
3. **observe**：导出网表 / BOM / ERC（不通则用 Source 几何兜底）
4. **reflect**：跑 5 条器件用法规则 + 比对 `expected` 断言 → 结构化诊断

通过则出报告；不通过且未到上限则回到 1；到上限则停止、回滚基线、报「未收敛」。

**三条不可违反的规则**：

- **不许自行放宽 `max_iters`**。
- **每轮补丁必须描述「基线 → 目标」的完整改动**，不是在上一轮结果上再叠一层。
- **退出前必须让工程回到基线或已收敛态**，不留半成品。

## 生成补丁时必须包含

| 字段 | 要求 |
|---|---|
| `base.snapshotHash` | 取自快照，用于乐观并发；基线变了就拒绝应用 |
| `locked` | 从需求中提取的约束（用户说"不许改封装"就写 `connector_footprint`） |
| `expected` | `bomDelta`、`netsTouched`、`rulesRequiredPass`——**必须是你真实预期的值** |

`expected` 是你要兑现的承诺，reflect 阶段会被逐项检验。不要写你希望成立的值。

允许的 op 只有 10 种：`add_component` / `update_attribute` / `replace_component` / `remove_component` / `add_wire` / `remove_wire` / `add_net_label` / `update_net_label` / `remove_net_label` / `set_no_connect`。枚举外一律拒绝。

## 器件用法级规则（reflect 阶段会跑）

| ID | 规则 | 典型修复方向 |
|---|---|---|
| SR1 | LED 必须串限流 | 在 LED 与电源间串电阻，或换恒流驱动 |
| SR2 | I²C/SMBus 必须有上拉 | 加 SDA/SCL 到 VCC 的上拉电阻 |
| SR3 | LDO 输入输出不得同域 / 需去耦 | 补输入输出电容，检查输入输出方向 |
| SR4 | 电源与 GND 不得同网络 | 拆开短接，检查隔离地设计 |
| SR5 | 单端悬空网络须标 no-connect 或删除 | 加 no-connect 标记或删除残留网络 |

收到诊断后，**按 `fix_hint` 的方向生成新补丁**，不要盲试。若你判断该诊断是误报（例如恒流源驱动 LED 本就无需串阻），在补丁中说明理由并保持原设计——此时该规则会被记为「已知误报」，需在报告里显式列出。

## 边界判定：先判，再动手

出现下列任一情况，直接返回 `not_supported`，不要变通：

| 涉及 | 处理 |
|---|---|
| PCB 布局、布线、层数、叠层 | 拒绝，说明 V1 仅支持原理图域 |
| 外壳、结构件、3D | 拒绝，指向官方 `eext-pcb-enclosure-generator` |
| 仿真、SI/PI | 拒绝，指向官方 `eext-simulation-with-ngspice` |
| 器件在库中无法匹配 | 返回 `unresolvable`，列候选，不进入 apply |

被拒绝时给**可执行的替代方案**，不要只说"不支持"。

## 写入时必须遵守

1. **Source API 优先**：`eda.sch_Source*` 不依赖当前打开的页面，比画布 API 快得多。
2. **每次写入后必须等屏障**：
   - 磁盘要最新 → `eda.sch_SourceDocument.waitForPersistReady({ projectId })`
   - 网表/DRC/区域查询要最新 → `await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 60000 })`
   - 两者独立，按下一步依赖哪个来选。**不要用固定 sleep 代替屏障。**
3. **Source 写入是字面量语义**：不吸附、不合并、不清理已有几何。导线端点必须精确重合才连接；跨过引脚不算连接；导线必须水平或垂直。
4. **不要往 `properties` 塞内部保留键**（`Symbol`、`Device`、`Footprint`、`Unique ID`），会被拒并返回 `PARAM_INVALID`。
5. **先查后写**：任何 options 形状、枚举值、方法签名，以本机 `lceda-pro doc api --class-name <Class> --method-name <method>` 为准。
6. **只写允许的目录**：`eda.sys_FileSystem.getProjectsPaths()` 返回的根目录及其子目录之外不可写。
7. **用完关会话**：CLI 自建 session 必须 `session close --session <id> --destroy`；`origin=user` 的会话不要动。

## 参考

- 闭环与规则细节：`docs/03-技术方案.md`
- 验收判据：`docs/02-验收表.md`
- 案例与预期：`docs/04-测试案例.md`
