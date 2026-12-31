# 发版前检查单（V2.1 · 云端只读体检 + 修复预览 + 规则市场 + 签核包 + 选中即查）

> 适用：本地 `.eprj3` 改版（Delta V1 事务链）与嘉立创 EDA 云工程（V2 easyeda-gateway 只读链）。
> 所有命令在仓库根目录执行；只读命令不修改任何工程文件。

## 1. 只读体检（零写入）

```powershell
# 当前活动图页（零切页签）
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\cloud_audit.ps1 -NoOpen
# 全部原理图页（会临时切换页签并恢复；仍零写入）
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\cloud_audit.ps1 -NoOpen -AllPages
```

- [ ] `audit_summary.json`：`cloudWrites == 0`、`pageErrors == []`
- [ ] `scope` 明确（`active_schematic_page` 或 `all_schematic_pages`）；`-AllPages` 时 `pagesAudited` 与 `schematicDocsAudited` 均符合预期
- [ ] 三类候选已复核：`desyncCandidates`（封装/3D/供应商封装尺寸码）、`mpnValueCandidates`（同 MPN 多值）、`missingProcurementFields`（缺 MPN / 立创料号）
- [ ] 跨原理图文档重名的位号（`duplicateRefs`，如 CN1/J1–J4/SW2）已确认属不同子图，未误判为冲突
- [ ] 与上一版基线比较（可选）：`python scripts/cloud_readonly_audit.py --live --all-pages --baseline <上一版 cloud_snapshot.json> --protected-refs <位号,...> --out <dir>`
  - [ ] `audit_diff.json`：器件新增/移除/字段变更、网络新增/移除已逐条解释
  - [ ] `protectedViolations == []`（受保护位号的字段与引脚-网络均未变）

## 2. 修复预览（只读，不写入）

```powershell
.\.venv\Scripts\python.exe scripts\cloud_fix_preview.py --audit-dir .eir_tmp\cloud-audit-latest --out .eir_tmp\cloud-fix-preview --library-search 3 --max-queries 15
```

- [ ] `fix_preview.json/html` 已复核；`DNP` 项与空值项为 `skipped`
- [ ] `candidate_found` 的候选料号由工程师确认（封装、耐压、精度、温漂、供货），不是自动替代结论
- [ ] `mpn_value_mismatch` 与 `footprint_desync` 仅作人工复核项（未自动改值/改封装）
- [ ] `fix_plan.json` 中 `executed == false`、`requiresHumanConfirmation == true`
- [ ] 写入执行器尚未启用；若后续启用，必须先满足：仅在临时工程/副本实测通过 + 保存后回读校验 + 恢复路径已验证

## 3. 规则包与双引擎口径校验（只读）

```powershell
.\.venv\Scripts\python.exe scripts\rule_pack.py validate
.\.venv\Scripts\python.exe scripts\rule_pack.py evaluate --summary .eir_tmp\cloud-audit-latest\audit_summary.json --out .eir_tmp\cloud-audit-latest\rule_evaluation.json
```

- [ ] `RULE-PACK VALID packs=1 rules=8 errors=0`
- [ ] 评估输出 `overall=pass` 且 `gate_failed=0`（`cloud.protected-refs.unchanged` 在无基线时为 `not_applicable`，属预期）
- [ ] 对外口径与 `templates/dual-engine/engine-capabilities.yaml` 一致：本地 = 事务 / 三证 / 逐字节回滚 / 离线重放；云端 = 只读体检 / 基线对比 / 保护对象 / 修复预览
- [ ] 未把 `review` 类候选（失步 / 同 MPN 多值 / 缺采购字段 / 重名位号）写成“缺陷”或“已修复”
- [ ] 规则市场索引与静态页与规则包一致：`.\.venv\Scripts\python.exe scripts\rule_market.py build-index --updated <YYYY-MM-DD>` 后 `index.json` 无未提交差异；`scripts\rule_market.py build-page` 生成 `docs/rules-market.html` 无差异
- [ ] 规则包安装校验可用：`scripts\rule_market.py install delta-cloud-core --dest .eir_tmp\rules-installed`（SHA-256 匹配；不写仓库）
- [ ] 写入执行器保持默认禁用：`scripts\cloud_write_executor.py --plan <fix_plan.json> --project delta-temp-<...>` 干跑 `cloud_writes=0`；真实 `--execute --allow-write --confirm` 仅在用户明确同意的临时工程、且完成预检后使用
- [ ] 未把“写入执行器已启用 / 云端已实测写入”写进对外表述（当前真实云写入未验证）

## 4. 分发材料离线校验（阶段四）

```powershell
.\.venv\Scripts\python.exe scripts\check_v2_artifacts.py
```

- [ ] `V2-ARTIFACTS OK`（15 项）：许可证 / CONTRIBUTING / 双引擎模板 / 规则包 / 规则市场索引与静态页 / 写入执行器门禁与未验证声明 / 签核包白名单 / 选中即查边界 / 本地桥配对与定位标记 / 扩展清单与 .eext 校验和 / 分发模板 / 文档索引（27–32）/ manifest 视频 SHA 格式 / 检查单全部通过
- [ ] 分发文案中的 `<...>` 占位（视频链接、最终 tag、bundle SHA）在人工上传 / 发布后回填
- [ ] 发布文案保留 `#嘉立创EDA AI生态热身赛`，且未出现 `engine-capabilities.yaml` 的 `claims.forbidden` 表述

## 5. V2.1 只读签核包与选中即查

```powershell
# 一键只读签核包（体检 -> zip；不调用 eda_export / eda_view / eda_order）
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\signoff.ps1 -NoOpen
# 或直接调用编排脚本（--offline 仅用已有体检目录，不连网关）
.\.venv\Scripts\python.exe scripts\signoff_pack.py --audit-dir .eir_tmp\cloud-audit-latest --out-dir .eir_tmp\signoff-packs
# 离线签核包（仅用已有体检目录；BOM 由快照派生；网表/DRC 标记 skipped）
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\signoff.ps1 -NoAudit -Offline
# 选中即查（live 读取当前选区；无位号时退出码 3，不猜测）；或显式位号离线
.\.venv\Scripts\python.exe scripts\cloud_selection_audit.py --live --library-search 3
.\.venv\Scripts\python.exe scripts\cloud_selection_audit.py --netlist-file <netlist.json> --refs C8,C9,R52
```

- [ ] 签核 zip 的 `manifest.json`：`mode`、`cloudWrites == 0`、`gateway.writeToolsCalled == 0`、逐文件 SHA-256 核对通过
- [ ] 降级项如实为 `skipped`（截图 / Gerber / 坐标 / PDF 因桌面导出 `SAVE_FAILED` 或需 PCB 活动页未生成），未伪造文件
- [ ] `exceptions.md` 确认栏与签核栏为空白待人工签字，未预填“通过”
- [ ] 明确口径：签核包中 live 网表/BOM 为**当前活动文档级**；跨页全量以 `bom_from_snapshot.csv` 与全页体检为准
- [ ] 选中即查：`selection_audit.json` 的 `cloudWrites == 0`、`basicLibrary == not_verified`；无位号选区报错而非猜测
- [ ] 未调用 `eda_order`、未自动下单、未做自动 PCB 同步；写入执行器仍默认禁用

## 6. V2.2 报告定位与扩展菜单（只读）

```powershell
# 启动本地桥（仅 127.0.0.1:49810；终端打印一次性 6 位配对码）
.\.venv\Scripts\python.exe scripts\delta_local_bridge.py --audit-dir .eir_tmp\cloud-audit-latest
# 浏览器打开 http://127.0.0.1:49810/ 输入配对码 → /report 每行出现「在 EDA 中定位」
# 扩展包：easyeda-extension/release/delta-eco-agent_v0.1.0.eext（扩展管理器导入，需人工验证）
```

- [ ] 本地桥只监听 `127.0.0.1`；配对页需一次性配对码（默认 600s、最多 5 次尝试，超限锁定）；POST 均要求配对会话 + `X-Delta-CSRF`；Cookie 会话还要求精确 `Origin`
- [ ] `/report`、`/preview` 需配对 Cookie 或一次性 ticket；直接双击磁盘上的 HTML 报告不注入按钮、不受影响
- [ ] 「在 EDA 中定位」只执行 `open_page` + `sch_SelectControl.doCrossProbeSelect`（高亮选中）+ `eda_view zoom_to_selected`，只改视图/选区，不保存、不改数据
- [ ] 扩展菜单动作（audit / fix_preview / signoff）只调用仓库只读脚本；未知动作被拒绝；`eda_order` 从未调用
- [ ] 签核包 live 模式会校验当前云工程与体检摘要工程名一致，不一致默认拒绝（`--allow-project-mismatch` 仅用于排查并写入范围不一致警告）
- [ ] 扩展包 SHA-256 与 `easyeda-extension/release/SHA256SUMS` 一致；已注明“尚未在 EDA 扩展管理器人工导入验证”

## 7. 签核归档包（建议）

- [ ] `docs/` 索引与 `README.md` 状态数字与实际一致（单测数、提交号、矩阵/案例口径）
- [ ] 提交 `cloud_snapshot.json`、`audit_summary.json`、`audit_report.html`、`fix_preview.*`、`fix_plan.json`（如需归档，用脱敏副本；真实工程文件与原板不入库）
- [ ] 记录有意例外：位号、原因、确认人（`confirmed_by` / `reason`），不要用沉默覆盖告警
- [ ] 冻结核心未改：`git diff --name-only 9f6a41b..HEAD -- src/eir` 仅列出允许的增量文件
- [ ] 全量单测通过：`.\.venv\Scripts\python.exe -m unittest discover -s tests`
- [ ] 如发布新版本：打 tag、更新 `docs/22-版本冻结清单.md`、`docs/release-manifest.json`、刷新 bundle 与备份

## 8. 红线

- 不在未获人工确认的情况下向真实云工程写入；不调用 `eda_order` 自动下单；不做自动 `pcb-sync`；
- 不自动宣称“替代料电气等效”或“自动布局布线/PCB 同步”；
- 不把只读体检报告说成“已修复”；
- 任何“云端写入/回滚”表述必须有实测证据；当前只读链不提供云端事务与逐字节回滚。
