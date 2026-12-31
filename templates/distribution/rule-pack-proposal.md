# 规则包贡献模板（Issue / PR）

> 适用：向 `templates/rules/` 提交新的声明式只读规则包，或修订 `templates/rules/official/delta-cloud-core.yaml`。
> 校验器：`scripts/rule_pack.py`（`schema: delta-rule-pack/v1`）。规则只允许读取 `audit_summary.json` 已真实存在的字段。

## Issue 模板

```markdown
### 规则包名称 / ID
`<namespace>-<name>`（例如 `acme-bom-core`），版本 `<x.y.z>`

### 目标工程类型
<例如：多页原理图 / 含 DNP 预留 / 含连接器>

### 想检出的问题（每条规则一行）
- `<rule.id>`：<一句话说明>；证据字段：`<audit_summary 字段>`；级别：gate / review

### 该字段是否已由现有脚本产出？
- [ ] 是，`scripts/cloud_readonly_audit.py` 已有字段：`<字段名>`
- [ ] 否（需要新增检查逻辑，请在 Issue 中说明实现与单测计划，不要只加规则声明）

### 误报 / 漏报边界
- 已知误报场景：`<...>`
- 为什么它不应自动修复：`<...>`

### 许可
- [ ] 同意以 Apache-2.0 随仓库分发
```

## PR 模板

```markdown
### 变更
- 新增/修改规则包：`templates/rules/<path>.yaml`

### 规则清单
| rule id | level | field | 谓词 | 说明 |
|---|---|---|---|---|
| `<id>` | gate/review | `<field>` | `count(desyncCandidates) eq 0` | `<...>` |

### 验证
- [ ] `python scripts/rule_pack.py validate` → `RULE-PACK VALID`
- [ ] 用真实 `audit_summary.json` 评估并粘贴结果：`RULE-PACK EVALUATED overall=...`
- [ ] 新增/修改规则已在单测中覆盖（`tests/test_rule_pack.py` 或新增测试）
- [ ] 未修改 `src/eir/` 冻结核心

### 口径确认
- [ ] 未新增未经实测的字段或结论
- [ ] 未出现“云端事务/回滚”“一键自动修复”类表述
```

## 规则编写最小规范

1. 顶层必填：`schema`（必须为 `delta-rule-pack/v1`）、`id`、`version`、`title`、`rules`；建议填写 `license`、`engines`、`requires_schema`、`description`。
2. 每条规则必填：`id`（全局唯一）、`title`、`level`（`gate` | `review`）、`severity`（`error` | `warning` | `info`）、`check`、`message`。
3. `check` 只支持：`field`、`aggregate`（`value` | `count`）、`op`（`eq`/`ne`/`gt`/`ge`/`lt`/`le`）、`value`、`require_present`。
4. `gate` 用于红线（例如 `cloudWrites == 0`、`protectedViolations == 0`）；“候选检出”一律用 `review`，避免把待人工复核项误报为缺陷。
5. 每条规则建议写 `remediation`、`evidence`、`tags`，便于报告归档与审计。
