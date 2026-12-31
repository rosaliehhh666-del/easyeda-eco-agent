# 贡献指南（CONTRIBUTING）

感谢关注 Delta（easyeda-eco-agent）。仓库以 **Apache-2.0** 发布；提交贡献即表示同意按该许可证授权。

## 可以贡献什么

| 类型 | 入口 / 模板 | 说明 |
|---|---|---|
| 规则包（只读体检规则声明） | `templates/distribution/rule-pack-proposal.md` · `templates/rules/official/` | 只允许引用 `audit_summary.json` 已真实存在的字段；不得声明脚本未产出的检查 |
| 文档修正 / 边界澄清 | 直接 PR | 以实测证据为准，注明命令、环境与日期 |
| 测试 / 缺陷修复 | `tests/` | 优先补最小复现；修改前先跑全量单测 |
| 分发材料改进 | `templates/distribution/` | 不得出现 `templates/dual-engine/engine-capabilities.yaml` 中的 `claims.forbidden` 表述 |

## 本地校验（提交前必跑）

```powershell
# 全量单测
.\.venv\Scripts\python.exe -m unittest discover -s tests

# 规则包校验 + 对一份 audit_summary.json 评估
.\.venv\Scripts\python.exe scripts\rule_pack.py validate
.\.venv\Scripts\python.exe scripts\rule_pack.py evaluate --summary .eir_tmp\egw-probe\audit-all-pages-v3\audit_summary.json

# 规则市场：列出索引 / 校验安装（安装到指定目录，不改仓库）
.\.venv\Scripts\python.exe scripts\rule_market.py list
.\.venv\Scripts\python.exe scripts\rule_market.py install delta-cloud-core --dest .eir_tmp\rules-installed

# 写入执行器默认只做门禁干跑（不要对真实云工程执行 --execute）
.\.venv\Scripts\python.exe scripts\cloud_write_executor.py --plan <fix_plan.json> --project delta-temp-selftest

# V2.1 只读签核包（离线模式不连网关）与选中即查（显式位号离线）
.\.venv\Scripts\python.exe scripts\signoff_pack.py --audit-dir .eir_tmp\cloud-audit-latest --out-dir .eir_tmp\signoff-packs --offline
.\.venv\Scripts\python.exe scripts\cloud_selection_audit.py --netlist-file <netlist.json> --refs C8,C9

# V2.2 本地桥（仅 127.0.0.1:49810；启动后终端打印一次性 6 位配对码）
.\.venv\Scripts\python.exe scripts\delta_local_bridge.py --audit-dir .eir_tmp\cloud-audit-latest
# 浏览器打开 http://127.0.0.1:49810/ 输入配对码 -> /report 每行出现「在 EDA 中定位」

# 分发材料 / 双引擎口径离线校验
.\.venv\Scripts\python.exe scripts\check_v2_artifacts.py
```

新增或修改 `templates/rules/` 下的规则包后，必须重新生成索引与静态页：

```powershell
.\.venv\Scripts\python.exe scripts\rule_market.py build-index --updated <YYYY-MM-DD>
.\.venv\Scripts\python.exe scripts\rule_market.py build-page
```

## 红线

1. **不改冻结核心**：`src/eir/` 的事务 / 回滚 / verify 逻辑（`executor.py` / `verify.py` / `snapshot.py` / `changeset.py`）除非单独提案并附完整回归证据，否则不收改动。
2. **不写真实云工程**：任何贡献不得在未获人工确认的真实云工程上写入；只读链路必须保持 `cloudWrites=0`。
3. **不夸大**：本地引擎才有事务、三证、逐字节回滚与离线重放；云端只读引擎仅提供只读体检、基线对比、保护对象检查与修复预览。不得写成“云端事务/回滚”“一键自动修复”“替代料电气等效”。
4. **不带敏感数据**：不提交 API Key、令牌、真实客户工程文件、个人信息；测试数据必须脱敏或合成。
5. **规则包只声明已实现的检查**：新增规则若依赖新检查逻辑，需同时提交脚本实现与单测。

## PR 描述最小内容

- 改了什么、为什么（链接到事实或 issue）；
- 验证命令与结果（例如 `422 tests OK`、`RULE-PACK VALID`、`V2-ARTIFACTS OK`）；
- 是否触碰 `src/eir/` 冻结核心（是/否）；
- 是否引入新的对外口径（是/否；是则同步 `templates/dual-engine/engine-capabilities.yaml` 与 `docs/26`）。
