---
name: easyeda-eco
description: >-
  在已有的嘉立创EDA专业版原理图工程上做增量改版（ECO / Engineering Change Order）。
  用自然语言提出变更需求，生成结构化补丁（eco-patch/1），事务性应用并自动复验，
  产出改版前后的 BOM / 网表 / DRC 差异报告。触发词："改版"、"增量修改"、
  "在现有工程上加"、"把 5V 改成 3.3V"、"删掉这个功能块"、"ECO"、"engineering change"。
  仅处理原理图域；PCB 布局布线、结构件、仿真超出本 skill 范围，应明确拒绝。
---

# easyeda-eco · 原理图增量改版

## 这个 skill 解决什么

用户已经有一个 `.eprj3` 原理图工程，现在要改。你要做的是**最小增量修改**，而不是重画，并且要能证明"没动的地方真的没动"。

核心原则：**你只产出补丁，不直接操作编辑器。** 补丁由 `eco apply` 事务性落地。

## 每次会话必须先做的事

```bash
eco doctor
```

它会校验客户端版本（需 ≥ v4.1.118）、发行版、桥接状态与运行模式。

- `version < 4.1.118` → 停止，告知用户需升级桌面客户端。**不要尝试用旧版本绕过**：低于该版本的 `cli.js` 是空壳，CLI 不可用。
- `connected=false` → 请用户先打开客户端，或用 `open` 建立会话。

## 标准流程

### 1. 取快照

```bash
eco snapshot --project <path/to/board.eprj3> --out snap.json
```

快照含四段：`components` / `nets` / `pins` / `constraints`，并给出 `snapshotHash`。

### 2. 判断需求是否在能力范围内

**先判边界，再动手。** 出现下列任一情况，直接返回 `not_supported`，不要尝试变通：

| 用户要求涉及 | 处理 |
|---|---|
| PCB 布局、布线、层数、叠层 | 拒绝，说明 V1 仅支持原理图域 |
| 外壳、结构件、3D | 拒绝，指向官方 `eext-pcb-enclosure-generator` |
| 仿真、SI/PI | 拒绝，指向官方 `eext-simulation-with-ngspice` |
| 器件在库中无法匹配 | 返回 `unresolvable`，列出候选，不进入 apply |

### 3. 生成补丁

```bash
eco plan --snapshot snap.json --request "<用户原话>" --out patch.json
```

补丁必须包含：

- `base.snapshotHash` —— 取自快照，用于乐观并发校验
- `operations` —— 只允许 7 种 op：`add_component` / `update_attribute` / `replace_component` / `remove_component` / `add_wire` / `remove_wire` / `add_net_label` / `update_net_label` / `remove_net_label` / `set_no_connect`
- `locked` —— 从需求中提取的约束（用户说"不许改封装"就写 `connector_footprint`）
- `expected` —— 预期的 `bomDelta` 与 `netsTouched`，**必须写，且必须是你真实预期的值**

生成后先给用户看补丁摘要（改了几处、分别是什么），得到确认再应用。

### 4. 应用（事务性）

```bash
eco apply --patch patch.json
```

内部顺序：备份工程目录 → 逐条写入 → `waitForPersistReady` → `waitForAllDocsConsistent` → 复验 → 提交或回滚。

- 返回 `rolled_back=true` → 工程已完整还原，把失败原因和 `error.code` 如实告诉用户，不要重试同一补丁。
- 返回 `stale_baseline` → 工程在取快照后被改过。重新取快照并重新生成补丁。

### 5. 复验与报告

```bash
eco verify --patch patch.json --baseline snap.json --out report.md
```

报告含：改动清单、BOM 差异、网表差异、约束逐条校验、DRC 前后对比。把 `report.md` 的结论摘要给用户。

## 写入时必须遵守的规则

1. **Source API 优先**。原理图数据走 `eda.sch_Source*` 系列，它们不依赖当前打开的页面，比画布 API 快得多。
2. **每次写入后必须等屏障**：
   - 需要磁盘文件是最新的 → `eda.sch_SourceDocument.waitForPersistReady({ projectId })`
   - 需要网表/DRC/区域查询是最新的 → `await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 60000 })`
   - 两者独立，按下一步依赖哪一个来选。**不要用固定 sleep 代替屏障。**
3. **Source 写入是字面量语义**：不会自动吸附、合并或清理已有几何。导线端点必须精确重合才连接；导线只是跨过引脚不算连接；导线必须水平或垂直。
4. **不要往 `properties` 里塞内部保留键**（`Symbol`、`Device`、`Footprint`、`Unique ID`），会被拒绝并返回 `PARAM_INVALID`。
5. **先查后写**。任何 options 形状、枚举值、方法签名，都以本机 `lceda-pro doc api --class-name <Class> --method-name <method>` 为准，不要凭记忆或本文档猜测。
6. **只写允许的目录**。`eda.sys_FileSystem.getProjectsPaths()` 返回的工程根目录及其子目录之外不可写。
7. **用完关闭会话**。CLI 自建 session 必须以 `session close --session <id> --destroy` 收尾；`origin=user` 的会话不要动。

## 边界之外的正确做法

被问到能力之外的事情时，给出**可执行的替代方案**，而不是简单说"不支持"：

- "改四层板" → 说明本 skill 只改原理图；PCB 侧可用官方 CLI 的导出与 DRC 能力配合人工处理
- "换个芯片" → 先在库里查，查不到就明确说"库中无此器件，需要你提供符号与封装或换一个型号"

## 参考

- 补丁格式与事务细节：`docs/03-技术方案.md`
- 验收判据：`docs/02-验收表.md`
- 案例与预期结果：`docs/04-测试案例.md`
