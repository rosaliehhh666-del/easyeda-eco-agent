# GitHub Release 文案模板 · V2 候选（云端只读体检 + 双引擎口径）

> 使用前替换 `<...>` 占位；所有数字必须与当次提交的实测产物一致，不得沿用旧数字。
> 不要把本页内容写成“云端事务/回滚”“一键自动修复”。

## 标题

`Delta V2 预览 · 本地事务 + 云端只读体检（easyeda-gateway）`

## 摘要

Delta（easyeda-eco-agent）在原有本地 `.eprj3` 事务引擎之上，新增**云端工程只读体检**链路：经本机 `easyeda-gateway` 读取嘉立创EDA云工程全页网表，生成只读报告、基线差异与修复预览；**全链路零云端写入**。本地引擎的事务/三证/逐字节回滚/离线重放保持不变。

## 本版新增

- **全页只读体检**：`scripts/cloud_readonly_audit.py --all-pages`（逐页只读网表、按网表 SHA-256 去重、结束恢复原活动页；会临时切换页签并在结束时恢复，仍零写入）。
- **基线对比与保护对象**：`--baseline` 输出器件/字段/网络差异；`--protected-refs` 检查受保护位号的字段与引脚-网络是否变化。
- **只读修复预览**：`scripts/cloud_fix_preview.py` 生成 `fix_preview.json/html` 与 `fix_plan.json`（恒 `executed=false`、`requiresHumanConfirmation=true`），候选料号来自只读 `eda_library search_devices`。
- **双引擎能力矩阵 / 规则包**：`templates/dual-engine/engine-capabilities.yaml`、`templates/rules/official/delta-cloud-core.yaml`、`scripts/rule_pack.py`（规则声明与门禁/复核分级评估）。
- **发版与分发材料**：`templates/release-checklist.md`、`templates/distribution/`、`CONTRIBUTING.md`、`NOTICE`、`scripts/check_v2_artifacts.py`。
- **V2 演示补充片**（可选）：`easyeda-eco-agent-demo-v2-cloud-audit.mp4`（63 秒，实测画面；B 站链接：`<B站链接>`）。

## 实测数据（截至 `<COMMIT>`，`<YYYY-MM-DD>`）

| 项 | 实测值 | 证据 |
|---|---|---|
| 云工程 / 环境 | `Rosalier/BMS 主控板`，嘉立创EDA专业版 4.1.128 桌面版 `mode=online` | `docs/26` §1 |
| 全页只读体检 | 7 页 → 2 个原理图文档；266 器件 / 171 网络 | `docs/07` API-54 |
| 三类候选 | 封装失步 152 · 同 MPN 多值 3 · 缺采购字段 116 | `docs/26` §8 |
| 只读红线 | `cloudWrites=0`；切页 8 次（7 页 + 1 次恢复）并恢复 P1 | `docs/26` §8 |
| 修复预览（只读） | 候选 26 / 自动候选 14 / 人工复核 8 / 待补录 89 / 跳过 1（库检索 5 次） | `docs/26` §9 |
| 规则包评估 | 8 条规则：gate 失败 0、复核命中 4、不适用 1 | `scripts/rule_pack.py`（见 `docs/27`） |
| 本地事务引擎 | 保持冻结；全量单测 `<N>` passed | `.venv\Scripts\python.exe -m unittest discover -s tests` |

## 已知限制（必须保留）

- 云端只读链**不提供**云端事务、三证、逐字节回滚与离线重放；没有云工程历史/回滚 API。
- `fix_plan.json` 仅候选清单，**写入执行器未启用**；在临时工程/副本验证 `sch_PrimitiveComponent.modify` + 回读 + 恢复之前不提供“一键修复”。
- `--all-pages` 会临时切换用户页签并在 `finally` 中恢复原活动页；默认模式仍是当前活动页、零切页。
- 三组候选与库检索候选项均需工程师复核，不代表替代料电气等效或封装可用性结论。
- 本版本为**投稿后升级候选**，不改变已冻结的投稿提交与历史标签。

## 升级与校验

```powershell
# 单测
.\.venv\Scripts\python.exe -m unittest discover -s tests
# 规则包校验
.\.venv\Scripts\python.exe scripts\rule_pack.py validate
# 分发材料离线校验
.\.venv\Scripts\python.exe scripts\check_v2_artifacts.py
# 云端只读体检（需本机 gateway 已连接云工程）
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\cloud_audit.ps1 -NoOpen -AllPages
```

## 校验和（SHA-256）

| 文件 | SHA-256 |
|---|---|
| `<bundle/tag>` | `<sha256>` |
| `<演示视频文件>` | `<sha256>` |

许可证：Apache-2.0（见 `LICENSE` 与 `NOTICE`）。
