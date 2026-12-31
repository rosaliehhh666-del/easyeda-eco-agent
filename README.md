# easyeda-eco-agent

[![CI](https://github.com/rosaliehhh666-del/easyeda-eco-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/rosaliehhh666-del/easyeda-eco-agent/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](https://www.apache.org/licenses/LICENSE-2.0)

> **Delta · 原理图增量改版 Agent** —— 在已有原理图上按显式约束提出最小改动、校验并留证；失败可回滚，全程可离线重放。

`#嘉立创EDA AI生态热身赛`

## 30 秒看懂这个项目

**它是什么**：给已经画好的电路原理图做"小手术"的 AI 助手。你说一句「给 3V3 再加一路电源指示灯」「把这 6 个电阻从 33Ω 改成 22Ω」，它生成一份改动清单，只动最小范围的原理图，再按用户声明的约束检查、纠错并留下证据。

**它针对什么风险**：已有设计发生 ECO 时，风险可能包括**漏改**、**误改**（动到非目标器件或受保护属性）、以及**违反已声明的电路意图**（例如规则要求串联限流电阻，却出现旁路）。这里描述的是项目要处理的风险类型，不代表其发生频率已由外部用户研究证明。

**它凭什么让工程师放心**：
1. **只改该改的**：改动前有"改动清单 + 保护对象"，改别的器件或关键封装会被当场拦下；
2. **改完自己验**：电路必须满足的断言 + 回归测试 + 三重验证（读回器件值、落盘指纹、独立导出网表），**模型说了不算，由引擎判定**；
3. **改坏能恢复**：任一步失败自动回滚，回滚后工程与原始文件逐字节一致；
4. **全程可复现**：改动记录可离线重放，评委**不需要模型或 API Key**。

**实测**：2 块真实电路板改版 PASS（AD131M04 / POWER）· 第 3 块真实板（BMS，只读隔离副本）`intent run` 159/159 PASS 且 `change-review` 23.2 ms 检出 2 组候选不一致（经板工程所有者确认：**涉事 40 颗 R/C 工程封装 `0805` 与实际贴片封装 `0603` 不符**，且同 MPN 混用多种标称值；`R52` `DNP~120R` 待另行确认，API-51）· 2 块真实板 × 2 家真实大模型端到端 PASS（4 次，均无 spec.json）· AD131M04 新增 TP1 结构性案例（DeepSeek Chat 真实模型额外 1 次 PASS）· 事务故障恢复与网表语义测试已补齐 · 当前工作区全量单元测试 **422 passed**（含 V2 规则包/分发校验与 change-review 封装/单位归一化与脱敏原理图—BOM 一致性 5 例验证包、真实大模型 `plan-rejection/v1` 边界协议、scaffold 增强、看板校验、扩展矩阵与超时配置测试） · **T1 三家矩阵 3/3 PASS** + **扩展 T1+T2+T3 三家矩阵 6/9 格通过** + **消除歧义 T3 对照 3/3 家全通**（DeepSeek 2 轮闭环自修复 PASS、Kimi 与 GLM `EIR_LLM_TIMEOUT_SEC=300` 补跑各 1 轮 PASS；API-49/50）· 离线自然语言边界集 **14/14 安全拒绝、零写入** + **真实大模型边界实测（`--allow-reject --no-fallback`，14 边界 + 2 正控）**：DeepSeek V4 Pro **14/14+2/2**、GLM-5.3-Flash **14/14+2/2**、Kimi K3.1 Pro `--min-interval 22` 补跑 **14/14+2/2** · 最近一次全量 selftest 为 33 PASS / 0 FAIL / 3 SKIP（默认配置无真实模型 provider；历史配置下 36/36 见 API-32）。逐项证据见 [`docs/13-验收汇总.md`](docs/13-验收汇总.md) · [`docs/07-API核实记录.md`](docs/07-API核实记录.md) · [`docs/dashboard.html`](docs/dashboard.html)。

> **术语一句话版（正文仍用精确术语，这里给评委/新读者）**：**变更单（changeset）**= 给编辑器的改动清单；**blocks / 意图断言**= 你声明的「哪些器件属于哪块电路、必须满足什么条件」；**四哈希**= 原始文件 / 电路连接 / 设计意图 / 受保护对象的 4 个指纹；**三证**= 读回、落盘哈希、独立网表三重验证；**回滚**= 失败自动恢复原样；**selftest**= 把验收表逐条真跑一遍。

> **当前状态（2026-12-31）**：`main` 已合入阶段升级（`61c8c7a` / `848849f` / `64bacdc`）以及扩展多模型矩阵、消除歧义 T3 对照与 Kimi `EIR_LLM_TIMEOUT_SEC=300` 补跑（API-49/50），核心 `executor.py` / `verify.py` / `snapshot.py` / `changeset.py` 保持冻结零改动。全量单测 **422 passed**；离线自然语言边界集 **14/14** 拒绝且零写入；真实大模型 `--allow-reject --no-fallback` 边界实测（14 边界 + 2 正控 `POS1/POS2`）中 DeepSeek、GLM 首跑即 **14/14 + 2/2**，Kimi `--min-interval 22` 补跑 **14/14 + 2/2**（API-47）。`cases/change-review/` 已支持直连本地 `.eprj3` 工程、`--auto-bom`、跨实例一致性规则与 HTML/CSV 报告（实机 `zero_write_verified=true`，仍为实验性只读原型，API-46）。`eir scaffold --review-draft` 与交互式四面板看板 [`docs/dashboard.html`](docs/dashboard.html) 已升级验证（API-48）。最近一次全量 selftest 为 **33 PASS / 0 FAIL / 3 SKIP**（历史 **36/36** 仍仅指 API-32 记录）；clean commit `3bca1cf` 上 DeepSeek + GLM + Kimi 同版 T1 矩阵 **3/3 PASS**；扩展 T1+T2+T3 矩阵 **6/9 格通过**；消除歧义 T3 对照中 DeepSeek 2 轮闭环自修复 PASS、Kimi 300s 补跑 1 轮 PASS。V2 升级方向已落地：`scripts/cloud_readonly_audit.py`（`--all-pages` 全页只读体检：7 页→2 个原理图文档、266 器件/171 网络、`cloudWrites=0`；含基线对比与保护对象检查）、`scripts/cloud_audit.ps1`、`scripts/cloud_fix_preview.py`（只读修复预览，候选不写入）与 `templates/release-checklist.md`；V2 阶段三/四已补齐双引擎能力矩阵、官方只读规则包（8 条，`scripts/rule_pack.py`）与分发材料包（`LICENSE`/`NOTICE`/`CONTRIBUTING.md`、`templates/distribution/`、`scripts/check_v2_artifacts.py`）；见 [`docs/26`](docs/26-云端工程网关接入升级说明.md)、[`docs/27`](docs/27-双引擎与规则包规范.md)、[`docs/28`](docs/28-分发材料与投稿更新.md) 与 `docs/07` API-54/55；本轮新增规则模板市场 v1（`scripts/rule_market.py`、`templates/rules/market/index.json`、`docs/rules-market.html`）与受控写入执行器 `scripts/cloud_write_executor.py`（默认禁用，仅允许 `delta-temp-*` 临时工程 + `--execute --allow-write --confirm`，失败做属性级恢复、非云端事务；API 级 `modify → 回读 → 属性级恢复 → save_document` 已在临时工程单器件验证 PASS（API-57），**执行器端到端真实写入未验证**）；见 [`docs/29`](docs/29-规则模板市场.md)、[`docs/30`](docs/30-写入执行器与整体升级说明.md) 与 API-56。V2.1 只读实装：`scripts/signoff_pack.py` / `scripts/signoff.ps1`（一键签核包：只读体检 + 规则评估 + 异常确认单 + 网表/BOM/原理图 DRC + manifest；live 模式新增当前工程一致性门禁，同工程规范证据 zip `signoff-20261231-073920.zip` SHA-256 `9af632b5…`、`cloudWrites=0`）与 `scripts/cloud_selection_audit.py`（选中即查：按 `eda_context` 选区或 `--refs` 仅查选中位号；无位号选区退出码 3 不猜测）；见 [`docs/31`](docs/31-V2.1-签核包与选中即查.md) 与 API-58/59。V2.2 只读实装：`scripts/delta_local_bridge.py`（仅 127.0.0.1、一次性 6 位配对码、Cookie+CSRF+Origin / 扩展 Bearer+CSRF）为 `/report`、`/preview` 注入「在 EDA 中定位」按钮（`open_page` + `doCrossProbeSelect` 高亮选中 + `zoom_to_selected`，只改视图/选区），并提供扩展菜单动作（audit / fix_preview / signoff）；扩展包 `easyeda-extension/release/delta-eco-agent_v0.1.0.eext`（官方 SDK 1.6.33 构建，SHA-256 `ae5d7def…`，**尚未在 EDA 扩展管理器内人工导入验证**）；见 [`docs/32`](docs/32-报告定位与扩展菜单.md) 与 API-59。视频仍待上传 B 站并回填链接。详见 [`docs/13-验收汇总.md`](docs/13-验收汇总.md)。

## 评委 60 秒零 Key 体验入口

无需 API Key、无需安装或启动嘉立创EDA Pro，在仓库根目录直接执行：

```powershell
# 1) 全量单元测试（422 passed）
.\.venv\Scripts\python.exe -m unittest discover -s tests

# 2) 只读 ECO 复核原型演示：检出跨页漏改 C_SENSOR
.\.venv\Scripts\python.exe cases\change-review\run.py `
  --before cases\change-review\fixtures\before.json `
  --after cases\change-review\fixtures\missed-cross-page.json `
  --expected cases\change-review\fixtures\expected_changes.yaml `
  --out .eir_tmp\judge-demo-review

# 3) 打开自包含交互式成果看板（零外链，含 3 组消融对照 + 4 个交互面板）
Start-Process docs\dashboard.html
```

（一键脚本：Windows 运行 `powershell -ExecutionPolicy Bypass -File .\scripts\judge_demo.ps1`，Linux/macOS 运行 `bash scripts/judge_demo.sh`。）

## 三组真实消融对照

以下三组对照全部来自已留证的真实大模型运行记录（零虚构数字），分别证明「回归门禁」「严格 `bomDelta`」与「`plan-rejection/v1` 拒答协议」的独立价值：

| 对照维度 | 无该机制时的风险 / 基线表现 | 有该机制时的实测结果 | 证据来源 |
|---|---|---|---|
| **回归门禁 (`RG-TESTPOINT`)** vs 无门禁 | `T3-power-resupply-explicit` 中 DeepSeek R1 遗漏 `TP1.1→3V3` 改接；若无回归断言将直接落盘形成悬空测试点 | R1 被 `RG-TESTPOINT` 拦截并**逐字节回滚**（`E_POSTCONDITION_FAILED`），R2 补齐 `TP1.1→3V3` 后 `COMMITTED`，BOM `+0/-4/~0` | `.eir_tmp/matrix-t3-explicit-20261229/` · `docs/07` API-50 |
| **严格 `bomDelta` 判据** vs 仅看断言 | 模糊需求 `T3-power-resupply` 下，DeepSeek 与 Kimi 仅删除 `U1` 而保留 `C1–C3`，却通过了 `intent` / `regression` / `protected` 断言 | 严格 `bomDelta` 检出 `+0/-1/~0 ≠ +0/-4/~0` 并判该格未通过，避免“断言全绿但漏删外围器件”的假阳性 | `.eir_tmp/matrix-extended-three-20261228/` · `docs/07` API-49 |
| **`plan-rejection/v1` 主动拒答** vs 仅变更单 | 普通 prompt 迫使模型对越界/模糊需求硬出 changeset，只能靠事后引擎拦截 | `--allow-reject --no-fallback` 下三家（DeepSeek / GLM / Kimi 限流间隔补跑）全部 **14/14 Layer 1 主动拒答 + 5/5 预期中文追问 + 2/2 正控通过** | `.eir_tmp/anomalies-llm-20261228/` · `.eir_tmp/anomalies-llm-kimi-20261228/` · `docs/07` API-47 |

> **真实板复核结论（API-51，`BMS.epro2` 隔离副本，原工程未修改/未公开）**：在 6 页 4 层 `BMS` 板的活动页 `BQ7693`（59 器件 / 54 网络）上只读运行 `eir scaffold --review-draft` + `cases/change-review/run.py`（`23.2 ms`），`intent lint` **0/0**、`intent run` **159/159 PASS**，并检出 2 组候选不一致：`0805W8F2002T5E` / `C4328`（23 颗电阻，标称值 `10Ω–470kΩ` 及 `DNP~120R`）与 `FN21F104Z500PAG` / `C525279`（17 颗电容，标称值含 `100nF/0.1uF/1uF/10uF`）。**经板工程所有者人工复核确认（含 `C8`/`C9` 截图核实）**：呈现典型的**四层信息失步**——PCB 焊盘封装已改为 **`C0603`**，但 3D 模型仍为 **`C0805_L2.0-W1.3-...`**、原理图快照 `footprintName` 仍为 **`0805`**、MPN/立创料号仍停留在旧 `0805` 器件 → 归类为**已确认不一致**（`R52` 的 `DNP~120R` 另标注待确认是否为有意 DNP 预留）。另已提供脱敏可复现的 5 例原理图—BOM 一致性验证包：[`cases/change-review/fixtures/bom-consistency/README.md`](cases/change-review/fixtures/bom-consistency/README.md)。

| 验收项 | 结果 | 证据 |
|---|---|---|
| 单元测试 | **当前工作区 422 passed**（冻结复现包 306 passed 为历史基线） | `uv run python -m unittest discover -s tests` |
| 案例真实客户端实跑 | T1（rounds=2 纠错轨迹 + 逐轮 replay 一致）、T2（删块保测试点，BOM `+0/-4`、回归 4/4）、T3（供电换型，BOM `+0/-4`、网络身份 `+2/-3`、footprint J1 受保护）、**真实板 AD131M04**（50 器件，SPI 串阻 R9–R14 `33Ω→22Ω`、`J5`/`SMA1–4`/`U1`/`X1`/`L1` 封装受保护（8/8），tx `COMMITTED` / verify 6/6 PASS）、**第二块真实板 POWER**（6 页电源保护板，`R29–R31 100kΩ→47kΩ`，intent 13/13、regression 4/4、protected 7/7、tx `COMMITTED`）、N1 回归反例、E1–E7、F1–F6 故障注入、golden 回环 —— **全 PASS** | `docs/07` API-19…37；一键 `bash cases/run-all.sh`（真实板本地无工程时自动 SKIP） |
| **真实模型端到端改真实板（跨板）** | **2 块真实板 × 2 家真实模型 = 4 次 PASS**（`run_llm.py`，**均不使用 spec.json**，仅 `eir-llm-provider` → 白名单/断言/verify；`src/eir/` 零改动）：`AD131M04`（DeepSeek `deepseek-chat`、GLM `glm-5.3-flash`：各 2 轮有界自修复，六段全绿，intent 11/11、regression 5/5、protected 8/8、`bomDelta changed=6`）；`POWER`（DeepSeek、GLM 各 2 轮，`tx=COMMITTED`、`expected_changes=MATCH`、intent 13/13、regression 4/4、protected 7/7、`bomDelta changed=3`；`global` 仅基线既有跨页 `VBUS` 告警） | `docs/07` API-35/37；`docs/13` §10、§10.1 |
| **真实结构性案例（AD131M04 TP1）** | 在 `3.3V_A` 新增测试点 TP1；真实模型 DeepSeek Chat 首轮计划通过白名单，`tx=COMMITTED`，verify 六段全 PASS（intent 11/11、regression 5/5、protected 8/8），应用后独立快照确认库器件和单针网络 | `cases/real-ad131m04-tp1/`；`docs/07` API-39；`docs/13` §12 |
| **多模型矩阵（M1）** | **T1**：clean `3bca1cf` 上 DeepSeek + GLM + Kimi **3/3 PASS**（`baselineMet=true`、`bonusMet=true`，API-45）；**扩展 T1+T2+T3**（clean `c7c3e1a`，`--enforce-postconditions`）：**6/9 格通过**（`T2` **3/3 PASS**、`GLM` **3/3 PASS**，API-49）；**消除歧义 T3 对照**（clean `8c89ecd` / `db09c6e` / `bdbe6f8`）：**3/3 家全通**——DeepSeek **2 轮闭环自修复 PASS**（R1 漏接 `TP1.1→3V3` 被 `RG-TESTPOINT` 回滚 → R2 补齐提交），Kimi `EIR_LLM_TIMEOUT_SEC=300` 补跑 **1 轮 PASS**，GLM `EIR_LLM_TIMEOUT_SEC=300` 补跑 **1 轮 PASS**（均 BOM `+0/-4/~0`，API-50） | `.eir_tmp/matrix-three-20261228/`、`.eir_tmp/matrix-extended-three-20261228/`、`.eir_tmp/matrix-t3-explicit-20261229/`、`.eir_tmp/matrix-t3-explicit-kimi-20261229/`、`.eir_tmp/matrix-t3-explicit-glm-20261229-r2/`；细节见 `docs/13` §4 与 `docs/07` API-45/49/50 |
| **Kimi 官方 API 接入** | Moonshot 官方 provider 在 clean commit `71ef292` 的 DeepSeek + Kimi 同版 T1 矩阵中真实 **1/1 PASS**：`workingTreeDirty=false`，一轮 `COMMITTED`，BOM `+2/-0/~0`，真实调用约 62.0 秒 | `providers.three.yaml`（以 provider filters 选 DeepSeek + Kimi）；`.eir_tmp/matrix-deepseek-kimi-clean-71ef292/`；`docs/07` API-44 |
| 事务安全 | 回滚逐字节一致、回滚失败独立终态（exit 4）、三证（读回/哈希/独立网表）齐备、降级零静默 | API-18/20/24 |
| 模型接入方式 | `eir-llm-provider` 命令适配器（`deepseek`/`glm`/`moonshot`/`openai`/`anthropic`/`siliconflow`/`generic` 可插拔），凭据仅环境变量注入；模型只产出变更单，**引擎是唯一裁判** | API-27/28 |

命令全集与案例预期见下文；进度明细见 [`docs/05-里程碑.md`](docs/05-里程碑.md)，API 逐条实测记录见 [`docs/07-API核实记录.md`](docs/07-API核实记录.md)。

---

## 这是什么

一块板子已经画完、甚至已经下过单。这时需求变了：加个指示灯、换个供电电压、砍掉一个功能块。

EDA 工具已有设计变更能力，并非没有 ECO：例如 [Altium Designer 文档](https://www.altium.com/documentation/altium-designer/sch-pcb)介绍了原理图/PCB 比较、ECO 生成、校验与执行；[KiCad 文档](https://docs.kicad.org/9.0/en/eeschema/eeschema.html#schematic-to-pcb)介绍了原理图与 PCB 的正向/反向注释，且包含 ERC。Delta 不替代这些功能，也不声称它们缺少变更同步。

本项目探索的是一个更窄的补充环节：对本地 `.eprj3` 原理图改动，把请求对应的允许范围、用户声明的意图/回归约束与实际差异一起检查并留证。要回答的问题是：

1. 该改的地方改全了吗？
2. 不该动的地方真的没动吗？
3. 改动是否仍满足用户**明确声明的设计意图与回归约束**？
4. 怎么证明？

Delta 只能判定已有规则能表达的约束；它不独立证明电气等效、模拟性能或整机安全。比如，LED 的限流要求必须由工程师显式建模为约束，验证通过也不等于替工程师作出电气设计批准。

本项目只做原理图域；只支持**本地文件夹 `.eprj3` 工程**；不做 PCB、不做从零生成。（PCB-ECO 已做时间盒探测，结论见 [`docs/16-PCB-ECO探测报告.md`](docs/16-PCB-ECO探测报告.md)：`importChanges` 会清除 PCB-only 焊盘网络，暂不纳入主链路。）

评审材料：[`docs/18-生态贡献说明.md`](docs/18-生态贡献说明.md) · [`docs/19-适用边界与场景选择.md`](docs/19-适用边界与场景选择.md)。真实结构性案例：[`cases/real-ad131m04-tp1/`](cases/real-ad131m04-tp1/)（在 AD131M04 的 `3.3V_A` 新增 TP1；PCB 同步风险仍按 `docs/16` 的停止条件排除）。

## 核心机制：`changeset/v1` 闭环收敛

```mermaid
flowchart TD
    REQ["需求（本地 .eprj3 工程 + blocks.yaml）"] --> DOC["⓪ eir doctor<br/>capabilities.json 三态探测"]
    DOC -->|"critical 缺失 → exit 2"| BLK["BLOCKED（零写入）"]
    DOC --> SNAP["① eir snapshot<br/>快照 + 四哈希（raw / semantic / intent / protected）"]
    SNAP --> PLAN["② eir plan<br/>changeset.vN.json（≤ 7 种 op + 前后置条件 + 保护对象）"]
    PLAN --> APPLY["③ eir apply<br/>备份清单 → 逐条写入 + 读回 → 三证（读回 / 哈希 / 独立网表）"]
    APPLY --> VERIFY["④ eir verify<br/>6 类断言 + 全局规则 + 回归 + 保护对象"]
    VERIFY -->|"全 PASS"| DONE["COMMITTED + 报告（json / md / html / junit）"]
    VERIFY -->|"失败且满足有界单调条件"| PLAN
    VERIFY -->|"超限 / 非单调 / 同诊断签名"| RB["自动回滚（逐字节一致）+ 未收敛诊断"]
```

四条硬约束：

- **从基线重算**：每轮变更单都是「基线 → 目标」的完整描述，可独立重放，不会越改越偏。
- **契约由引擎判定**：`preconditions` / `postconditions` / `blockUpdates` 必填，通过与否由引擎逐条判定，模型不得自述通过。
- **规则只判定不自动修**：修正动作仍由模型生成变更单，规则引擎保持确定性。
- **有界收敛**：迭代上限 + 失败断言数须单调下降 + 同诊断签名连续两轮即停 + 修正轮只能触碰失败断言的依赖闭包。

允许的 op 只有 7 种，枚举外一律拒绝：

`ensure_component` · `remove_component` · `set_property` · `replace_component` · `ensure_net_label` · `ensure_connection` · `disconnect_pin`

## 设计意图显式化：`blocks/v1`

KiCad 的 ERC 通过 `Pin Conflicts Map` 用引脚电气类型判冲突；客户端自身也提供 ERC/DRC。**本项目不重写 ERC**，而是补两层它查不出的东西。

**第一层：块级设计意图。** 意图由用户显式声明（不让 AI 推断），并编译为 6 种确定性断言：

```yaml
version: 1
blocks:
  - id: POWER_INDICATOR
    intent: power_on_indicator
    members: [R1, LED1]
    ports:
      - { id: VIN, net: 3V3, role: supply }
      - { id: GND, net: GND, role: ground }
    requires:
      - id: current_limit
        assert:
          all:
            - { type: path_matches, from: { port: VIN }, to: { port: GND }, through: [{ ref: LED1 }, { kind: resistor }] }
            - { type: no_bypass_path, from: { port: VIN }, to: { port: GND }, must_pass_through: [{ kind: resistor }] }
```

6 种断言类型：`path_matches`（有序路径）、`no_bypass_path`（禁止旁路）、`pin_connected`（引脚归属）、`net_equivalent`（同网，按端点集合）、`nets_not_equivalent`（防短接）、`diff_allowlist`（允许差异白名单）。完整语法见 `docs/03-技术方案.md` §4。

**第二层：硬件回归。** 删除一个功能块时，真问题不是"删干净了吗"，而是"有没有连带伤到别的"：

```yaml
- id: RG-LDO
  desc: 3V3 稳压轨未被破坏
  assert: { block: LDO_RAIL, state: present, requires_pass: [input_cap, output_cap, no_reverse] }
```

`cases/neg/` 提供反例（人为破坏 LDO 后 `RG-LDO` 必须 FAIL），防止回归测试变成"永远绿灯"的假测试。

## 四哈希与三证：不信任 BETA 屏障

**网络身份 = 引脚端点集合**（如 `C1.1, R2.2, U1.6, U1.2` 的排序哈希）。只改网络名属 `display_only`，不算电气变化；名字不变而端点变了才是差异。

| 哈希 | 覆盖 | 不覆盖 |
|---|---|---|
| `raw_hash` | 工程源文件清单 + 逐文件 sha256 | 备份/轨迹、临时文件、日志 |
| `semantic_hash` | 器件 + 引脚归属 + 网络端点集合 | 坐标、符号摆放、网络显示名、颜色 |
| `intent_hash` | 规范化后的 `blocks.yaml` | — |
| `protected_hash` | 仅 `protectedObjects` 选中的对象 | 其他一切 |

官方文档明确 `waitForPersistReady` 处于 BETA（原文：「请不要将它用于任何正式环境」），`getGeometry` / `setNoConnect` 亦为 BETA。因此**屏障是性能优化，不是正确性保证**；正确性只由三证证明：

| 证 | 证明什么 |
|---|---|
| 读回 | 写入真的生效，而非仅入队 |
| 哈希 | 回滚彻底、保护对象未动、改动受控 |
| 独立网表比对 | 拓扑正确，不依赖画布与屏障 |

**能力三态**：启动探测生成 `capabilities.json`；每条断言结果是 PASS / FAIL / SKIP。依赖不可用能力的断言只能 SKIP，**不得降级为属性级 PASS**；`critical SKIP` 直接 `BLOCKED`（退出码 2）；降级必须写进报告——静默降级计 0。

## 安装

| 项 | 要求 |
|---|---|
| 客户端 | 嘉立创EDA专业版桌面版 **≥ v4.1.118**（实测 4.1.128；CLI 需 v4.1.70+） |
| 浏览器版 | **不支持**，CLI 仅存在于桌面客户端 |
| 工程 | **本地文件夹 `.eprj3`**；在线云工程（ONLINE）不支持（`E_UNSUPPORTED_PROJECT_MODE`） |
| Python | ≥ 3.10 |

```bash
git clone https://github.com/rosaliehhh666-del/easyeda-eco-agent.git
cd easyeda-eco-agent
pip install -e .
eir doctor --out capabilities.json   # 校验客户端版本、桥接状态、能力清单
```

## 运行

```bash
# 一键跑 T1（在临时副本上 loop + 重置同路径后 replay；不会改仓库内基线）
python cases/t1-indicator/run.py
python cases/t1-indicator/run.py --out /tmp/t1-artifacts   # 可选：保留轨迹/报告

# 收敛控制验收（G18/G20）
python cases/e4-no-converge/run.py    # E4：max-iters 3 → rounds=3 NOT_CONVERGED / E_NOT_CONVERGING / 回滚
python cases/g20-closure/run.py       # G20③：r2 越界操作在写入前被 E_OUT_OF_CLOSURE 拒绝

# M2 案例脚本（各自在临时副本上运行）
python cases/t2-remove-block/run.py   # T2：删蜂鸣器块保测试点 + verify --trace
python cases/t3-power-resupply/run.py # T3：5V→3.3V 直供去 LDO（Type-C 封装受保护）+ verify --trace
python cases/n1-regression-neg/run.py # N1：去 C2 → RG-LDO 必须 FAIL
python cases/anomalies/run.py         # E1/E6：越界/孤儿请求拒绝
python cases/e2-unresolvable/run.py   # E2：真实库查询 → E_UNRESOLVABLE 列候选（零写入）
python cases/fault/run.py             # F1–F6 + E3/E5/E7 故障注入
python cases/golden/run.py            # G22 golden 回环

# 一键回归（全部已脚本化案例；真实客户端约 20 分钟）
bash cases/run-all.sh [--out <dir>] [--with-matrix]

# 单独运行（请对基线副本操作，不要直接改 cases/_baseline/board）
eir snapshot --project <copy> --blocks cases/_baseline/blocks.yaml --out snap.json
# 从快照生成可审阅的意图、回归、封装保护（含电源/地推断、同类组与优先级分级）及可选 change-review 一致性草稿
eir snapshot --project <copy> --out snap.json
eir scaffold --snapshot snap.json --out scaffold/ --review-draft
eir intent lint --snapshot snap.json --blocks scaffold/blocks.yaml
eir intent run --snapshot snap.json --blocks scaffold/blocks.yaml
eir regression run --suite scaffold/tests.yaml --after snap.json
# protected_objects.yaml 是保守建议清单；检查后将选中项复制到 changeset protectedObjects
eir plan --snapshot snap.json --request "在 3V3 上再增加一路电源指示灯。" --out changeset.json
eir apply --project <copy> --changeset changeset.json \
          --blocks cases/_baseline/blocks.yaml --suite cases/_baseline/tests.yaml --out tx.json
eir loop --project <clean-copy> --blocks cases/_baseline/blocks.yaml \
         --suite cases/_baseline/tests.yaml --request-file cases/t1-indicator/request.md \
         --max-iters 5 --out <out-dir>
eir replay --project <reset-clean-copy> --trajectory <out-dir>/trajectory.json --out replay.json
eir intent lint --snapshot snap.json --blocks cases/_baseline/blocks.yaml
eir intent run  --snapshot snap.json --blocks cases/_baseline/blocks.yaml
eir intent test --suite cases/intent/ --format md
eir regression run --suite cases/_baseline/tests.yaml --after snap.json

# 校验与报告（G6/G7/G15/G16）：--after 用快照文件离线校验；--project 对本地工程做只读快照
eir verify --after snap.json --blocks cases/_baseline/blocks.yaml --suite cases/_baseline/tests.yaml
eir verify --project <copy> --baseline before.json --changeset changeset.json \
           --blocks cases/_baseline/blocks.yaml --suite cases/_baseline/tests.yaml \
           --trace --out verify-out/   # 产出 report.json/md/html + junit.xml + readback/hashes/netlist.diff

# golden 回环（G22：读 → 原样写回 → 重读，semantic_hash 不变；请对临时副本运行）
eir golden --project <copy> --out golden-out/

# 多 provider 兼容性矩阵（M1–M3：同一 commit + 同一案例集；--record 落盘逐格日志）
# 离线参考 provider（评委回归无需任何 Key）：
eir matrix --cases cases/ --providers providers.yaml --record --out matrix-out/ --min-providers 1
# 真实模型（本地 providers 文件，凭据走环境变量；已实测 3/3 家 PASS、baselineMet=true、bonusMet=true）：
eir matrix --cases cases/ --providers providers.local.yaml --record --out matrix-out/ --min-providers 2

# 真实模型 command 适配器（M4）：凭据从环境变量注入，无 key 回退离线模板
eir-llm-provider --provider deepseek --snapshot snap.json --request-file req.txt \
                 --diagnosis diag.json --round 1 --changeset-id CS-R1 --out cs.json
python -m eir.llm_provider --provider glm --snapshot snap.json --request-file req.txt \
                 --diagnosis diag.json --round 1 --changeset-id CS-R1 --out cs.json

# 差异报告（G7/G5：before/after 快照或工程，四层差异 + minimality 未触碰判定）
eir diff --before before.json --after after.json --out diff.json
eir diff --project <copy> --baseline before.json --changeset changeset.json

# BOM 导出（G8：真实 sch_ManufactureData.getBomFile('csv') + bom_delta 比对；Gerber/STEP SKIP）
eir export --project <copy> --after after.json --changeset changeset.json --bom --out export-out/

# 离线重放（G4/G19：--replay 比对 BOM/网表/四哈希一致率；--reference 提供提交轨迹）
eir apply --project <reset-clean-copy> --changeset changeset.json \
          --replay --reference trajectory.json --out replay.json

# 能力探测（三态 available/degraded/unavailable + critical；--editor 要求 activeKind=schematic）
eir doctor --probe --editor --out capabilities.json

# 验收表自检（P1–P4 / G1–G22 / E1–E7 / M1–M3 共 36 项；--only 子集、--all 全量、--format md|json）
eir selftest --project <copy> --only G9,G12,G17 --format md
eir selftest --project <copy> --all --out selftest.json   # 全量真实客户端，耗时数十分钟
# 含真实模型 M1–M3 判定（providers 文件含两家 kind: model 的 command provider；需编辑器在线 + Key 走环境变量）
eir selftest --all --project cases/_baseline/board --providers providers.local.yaml --min-providers 2 \
             --format md --out selftest.json --artifacts selftest-artifacts/
```

退出码：`0=PASS`　`1=FAIL`　`2=BLOCKED`　`3=INVALID_INPUT`　`4=ROLLBACK_FAILED`（回滚失败为独立终态）。

## 案例与预期结果（设计预期）

| 案例 | 输入 | 预期 |
|---|---|---|
| **T1** 模糊需求引发纠错（已实跑） | 「在 3V3 上**再增加一路**电源指示灯」（**不提限流电阻**；12/22 加「再增加一路」消除 no-op 读法——基线已有指示灯，DeepSeek 实测旧措辞被合理读成 no-op） | 离线模板轨迹：r1 `POWER_INDICATOR.current_limit` FAIL（`no_bypass_path`）→ 回滚；r2 自动补 1k 电阻 → COMMITTED；`rounds=2`，replay 一致（G17 证据）。真实模型矩阵判据：`state PASSED` + 实际 BOM `+2/-0`（`expect.bomDelta`，no-op 无法满足），rounds 不设下限（r1 一次做对是能力） |
| **I1–I6** 断言套件（已实跑） | `cases/intent/suite.yaml` 12 条内联夹具 | 12/12 correct、6/6 类型覆盖；正例 PASS、反例由本类型判 FAIL |
| **N1** 回归反例 | 人为破坏 LDO 输出电容 | `RG-LDO` 必须 FAIL（防假测试） |
| **E2** 不可解析（已实跑） | 换库中不存在的 `STM32H750VBT6-NOPE`（真实库查询确认） | `E_UNRESOLVABLE`（exit 3）、写前预检 `writes=0`、列候选 `STM32H750VBT6` / `STM32H750VBT6TR` |
| **E3** 事务回滚 | 注入非法 changeset | `rolled_back=true`，`restored.raw_hash == before.raw_hash` |
| **E4** 不收敛即停（已实跑） | 「把指示灯接到不存在的 12V 域」 | `rounds=3` 触发 `E_NOT_CONVERGING`、回滚 `restored.raw_hash == before.raw_hash`、`blockedBy=[POWER_INDICATOR.polarity]`，退出码 1 |
| **F1–F6** 故障注入 | 读回不一致 / 持久化超时 / 网表失败 / 运行中人工修改 / 回滚中断 / 模型越权 | 分别回滚、降级标注、BLOCKED、零写入或中止；回滚中断 → 退出码 4 |
| **T2** 删除功能块（已实跑） | 「删掉蜂鸣器驱动电路，但测试点和丝印要保留」 | 4×`remove_component(withWires)` + `disconnect_pin TP3.1` + `removeBlock`；BOM `+0/-4`、网络 `+2/-5`；回归 4/4、verify 六段全 PASS；`set_no_connect` BETA 降级入报告 |
| **T3** 供电换型（已实跑，可选加分） | 「5V 输入改 3.3V 直供，去掉 LDO；Type-C 封装不许改」 | 4×`remove_component` + F1.2/TP1.1 重接 3V3 直供 + `removeBlock LDO_RAIL`（断言随块显式失效）；BOM `+0/-4`、网络身份 `+2/-3`（5V 并入 3V3）；verify 六段全 PASS（intent 5/5、regression 3/3、protected 1/1 footprint J1、trace 3/3）；`degraded=[]` |
| **Change review**（实验性只读原型） | 合成跨页 LDO 夹具 + 实机 `.eprj3` 副本 `--auto-bom` 冒烟 | 支持直连本地 `.eprj3`、`--auto-bom`（`zero_write_verified=true`）、`consistency_rules` 与 HTML/CSV 归档报告；实机 `footprintName` 短标签与 BOM 完整封装名存在已知口径差异（3 字段 16/16 一致）；仍无强制发版基线钩子，不写工程、不判电气等效、不代表 P1 原工程复现。命令和边界见 [`cases/change-review/README.md`](cases/change-review/README.md) |

一键回归（`bash cases/run-all.sh`）预期：

```
T1  indicator-loop      PASS  rounds=2  r1:POWER_INDICATOR.current_limit-FAIL  r2:PASS
T2  remove-block        PASS  bom +0/-4  RG-LDO/RG-TESTPOINT/RG-PROTECT PASS
T3  power-resupply      PASS  bom +0/-4  nets +2/-3  RG-PROTECT/RG-INDICATOR/RG-TESTPOINT PASS
I   intent-suite        PASS  6/6 types  pos=PASS neg=FAIL
N1  regression-neg      PASS  RG-LDO correctly FAIL（非假测试）
F1–F6 fault-injection   PASS  回滚 / 降级 / BLOCKED / 中止 / 退出码 4 / 零写入
E1–E7 anomalies         PASS  错误码与零写入 / 回滚
G   golden（可选）       PASS  semantic_hash unchanged
```

量化指标：断言检出率 100% · 受保护对象误改率 0 · 离线重放一致率 100% · 回滚成功率 100% · 静默降级 0。

## 能力边界（V1）

**适用边界（诚实声明）**：单点改值 / 批量改值（如把 6 个电阻 33Ω 改 22Ω），在 EDA 里框选直接改更快——这不是本项目的场景。Delta 解决的是**涉及多对象、跨网络、带保护约束、需要证明「没改错」的改版**：它回答三个 GUI 不会替你回答的问题——①不该动的地方真的没动吗（保护对象 + 变更白名单）；②连上了但电路对吗（意图断言 + 硬件回归）；③怎么证明（三证 + 六段报告 + 离线重放）。

另外：V1 仅支持本地 `.eprj3`，**不支持云端原地修改**。云端工程的现实路径是「导出 → 本地改版 + 完整校验 → 人工导回」（回写是显式确认步骤，不伪装成自动事务）——本地文件的字节级安全模型（`raw_hash`、备份恢复、并发检测、离线重放）在云端持久化（编辑器 `save()`）上不成立，强行套用是不诚实的。

请求以下变更时返回 `E_NOT_SUPPORTED`，并给出替代方案：

- PCB 布局 / 布线 / 层数 / 一致性（PCB 源数据标注 alpha；只读保护默认 SKIP；列 roadmap V3）
- 从零生成整板（官方已有 `using-easyeda-cli-to-design-pcb-with-ai`）
- 结构件与外壳（官方已有 `eext-pcb-enclosure-generator`）
- 仿真与 SI/PI（官方已有 `eext-simulation-with-ngspice`）
- 在线云工程改版（V1 仅支持本地文件夹 `.eprj3`）

## 仓库结构（提交范围与存储约定）

```
easyeda-eco-agent/                 # 参赛仓库（GitHub: rosaliehhh666-del/easyeda-eco-agent）
├── README.md · SKILL.md · pyproject.toml
├── docs/                          # 00–25 设计、API 核实、验收汇总、视频脚本、桥接、PCB-ECO 探测与评审材料
├── src/eir/                       # CLI 与引擎（snapshot/plan/apply/verify/loop/matrix/selftest/llm_provider 等）
├── cases/                         # 可运行夹具（随仓库提交）
│   ├── _baseline/                 # board/（.eprj3 文件夹工程）+ blocks.yaml + tests.yaml
│   ├── t1-indicator/ · t2-remove-block/ · t3-power-resupply/
│   ├── change-review/             # 合成输入的实验性只读审查原型
│   ├── intent/ · n1-regression-neg/ · e2-unresolvable/ · e4-no-converge/ · g20-closure/
│   ├── anomalies/ · fault/ · golden/ · matrix.yaml · run-all.sh
└── scripts/
```

- **只有本仓库是参赛交付物**；客户端里的 555 练习工程是验证素材，不提交。
- 探针与被丢弃的生成物放在仓库外的 `.eir_tmp/`，不进版本库；正式基线板放在 `cases/_baseline/board/`。
- `.eprj3` 是**文件夹工程**（`board/board.eprj3` 索引 + `sch/` + `pcb/`），`blocks.yaml` / `tests.yaml` 与工程同级放在 `cases/_baseline/`。

## 文档

| 文档 | 内容 |
|---|---|
| [docs/00-方向与亮点.md](docs/00-方向与亮点.md) | 方向、七个亮点、M0–M4 决策门 |
| [docs/01-立项书.md](docs/01-立项书.md) | 问题定义、目标与非目标、与官方实现的关系 |
| [docs/02-验收表.md](docs/02-验收表.md) | 每条目标对应的命令与判据（四哈希 / 7 op / 6 断言 / 三态 / G20–G22） |
| [docs/03-技术方案.md](docs/03-技术方案.md) | 四层与模块、`changeset/v1`、`blocks/v1`、四哈希、三证、事务、待实测 |
| [docs/04-测试案例.md](docs/04-测试案例.md) | T1/T2/T3、I1–I6、N1、F1–F6、E1–E7、golden |
| [docs/05-里程碑.md](docs/05-里程碑.md) | M0–M4 排期、决策门、commit 节奏 |
| [docs/06-报名立项表填写.md](docs/06-报名立项表填写.md) | 报名资料（已提交，不改） |
| [docs/07-API核实记录.md](docs/07-API核实记录.md) | API-1…50 逐条实测事实（屏障 BETA、导出走 invoke、写入/回滚、多模型矩阵与历史 36/36 自检、PCB-ECO 探测、TP1 案例、Kimi 接入、两家/三家同版 clean 矩阵、只读审查直连与 BOM 口径差异、真实大模型 `plan-rejection/v1` 边界实测、脚手架增强、交互式看板、T1+T2+T3 扩展矩阵与消除歧义 T3 闭环对照） |
| [docs/08-方案评审与合并.md](docs/08-方案评审与合并.md) | v0.4 合并纪要（采纳与裁剪项） |
| [docs/09-总览与防跑偏.md](docs/09-总览与防跑偏.md) | 一页看清边界、现状与下一步 |
| [docs/10-API-Key申请指引.md](docs/10-API-Key申请指引.md) | 智谱 / DeepSeek Key 申请与环境变量注入 |
| [docs/11-交接文档.md](docs/11-交接文档.md) | M4 交接：真实模型链路、剩余工作、已知坑 |
| [docs/12-M1解锁方案.md](docs/12-M1解锁方案.md) | M1 解锁执行方案（含判定细节与 no-op 教训） |
| [docs/13-验收汇总.md](docs/13-验收汇总.md) | 验收判据 → 命令 → 证据的逐项映射 + 量化指标 |
| [docs/14-演示视频分镜脚本.md](docs/14-演示视频分镜脚本.md) | 3 分钟演示视频分镜（镜头/命令/预期画面/录制注意） |
| [docs/15-本地桥接说明.md](docs/15-本地桥接说明.md) | `.epro2 → 本地 .eprj3` 单向转换桥接（源哈希校验、官方导入接口、结构校验、转换清单） |
| [docs/16-PCB-ECO探测报告.md](docs/16-PCB-ECO探测报告.md) | PCB-ECO 时间盒探测：`importChanges` 可用但会清除 PCB-only 焊盘网络，暂不纳入主链路（含完整实测与复现材料） |
| [docs/17-现场演示脚本.md](docs/17-现场演示脚本.md) | 现场/录屏 v3 实机演示脚本（改前/改后工程、终端、报告切换） |
| [docs/18-生态贡献说明.md](docs/18-生态贡献说明.md) | 生态贡献：给已有 EDA 能力补上“改版可信闭环”，模型可替换、裁判不随模型变 |
| [docs/19-适用边界与场景选择.md](docs/19-适用边界与场景选择.md) | 适用边界与场景选择（何时不该用 Delta、能力边界表、一句话定位） |
| [docs/20-评委速览.md](docs/20-评委速览.md) | 一页项目定位、实测指标、运行入口、证据索引与当前边界 |
| [docs/21-答辩讲稿与实机补充演示.md](docs/21-答辩讲稿与实机补充演示.md) | 3 分钟答辩讲稿与 59 秒 EDA 实机补充片说明（补充片已合成，待上传） |
| [docs/22-版本冻结清单.md](docs/22-版本冻结清单.md) | 稳定提交、标签解引用、bundle/证据 ZIP/视频/实机截图的 SHA-256 清单 |
| [docs/23-干净环境复现.md](docs/23-干净环境复现.md) | 从冻结 bundle 建立干净检出的复现记录（无 Key、无 `.eir_tmp`、306 单测、run-all PASS/SKIP） |
| [docs/24-ECO痛点访谈提纲.md](docs/24-ECO痛点访谈提纲.md) | 10 题访谈提纲、单例与二手/模拟证据边界、受限原型判定，以及零手工输入、基线、规则责任等产品化待验证门槛 |
| [docs/25-AI交接说明.md](docs/25-AI交接说明.md) | 给接手 AI/协作者的交接：当前提交与状态、已完成证据、未完成事项（上传/投稿/访谈/冻结）、红线与关键文件 |
| [docs/26-云端工程网关接入升级说明.md](docs/26-云端工程网关接入升级说明.md) | **升级方向（V2 候选）**：easyeda-gateway 只读连通性实测、云工程能力边界与只读验收方案（不影响投稿冻结线） |
| [docs/27-双引擎与规则包规范.md](docs/27-双引擎与规则包规范.md) | **V2 阶段三**：双引擎能力矩阵（机读 YAML）、只读报告 schema、声明式规则包规范与评估器实测 |
| [docs/28-分发材料与投稿更新.md](docs/28-分发材料与投稿更新.md) | **V2 阶段四**：许可证 / 贡献指南 / 发版与分发模板、离线校验器、投稿更新与人工回填顺序 |
| [docs/29-规则模板市场.md](docs/29-规则模板市场.md) | **V2 增量**：规则模板市场 v1（机读索引、SHA-256 校验安装 CLI、自包含静态页）与在线安装边界 |
| [docs/30-写入执行器与整体升级说明.md](docs/30-写入执行器与整体升级说明.md) | **V2 增量**：受控写入执行器（默认禁用、门禁/预检/回读/属性级恢复、未真实验证）、视频更新评估与 V1→V2 整体升级说明 |
| [docs/31-V2.1-签核包与选中即查.md](docs/31-V2.1-签核包与选中即查.md) | **V2.1 实装（只读）**：发版前只读签核包（`signoff_pack.py`/`signoff.ps1`，zip + manifest + 异常确认单，降级项如实 skipped）与选中即查（`cloud_selection_audit.py`）；含路线图 1/4/5 与红线 |
| [docs/32-报告定位与扩展菜单.md](docs/32-报告定位与扩展菜单.md) | **V2.2 实装（只读）**：令牌配对本地桥（报告行「在 EDA 中定位」= 切页 + 高亮选中 + 缩放）、嘉立创EDA 扩展菜单（`easyeda-extension/`，.eext 包）与签核项目一致性门禁 |
| [docs/dashboard.html](docs/dashboard.html) · [docs/metrics.json](docs/metrics.json) | 静态验收看板（由实测数据生成）与指标 JSON（缺失项如实 `null`/`PENDING`） |

## 开发状态

- [x] 方案 v0.4 回填（`docs/00–05`、`README.md`、`SKILL.md` 命名统一为 `eir`）
- [x] 客户端 4.1.128 升级与 CLI 链路验证（M0，用 555 练习实跑）
- [x] 本地文件夹 `.eprj3` 工程探测（门 0）：生成、headless 打开、`add` 落盘、导线连通、`replace`/`remove`、重开持久化、关会话后备份恢复逐字节一致（`docs/07` API-10/11/12）
- [x] `src/eir/` 骨架（M1 W1）：`pyproject.toml` + CLI 入口 + adapter + 模块占位
- [x] `eir snapshot`：读器件/引脚/网络、四哈希（raw / semantic / intent / protected）、端点集合网络身份；两次运行四哈希一致
- [x] 断言/回归引擎：`graph`（kind/pin_role/路径）、`blocks.lint_blocks`、6 类断言 + `all`/`any`、`diff_allowlist`、`regression`（`tests/test_assertions.py` 24 项；当时总计 50 项，现全仓 158 项）
- [x] `changeset/v1` 校验 + 前置条件 + `blockUpdates` + `protected_state`：`src/eir/changeset.py`
- [x] 事务执行器 `src/eir/executor.py` + `eir apply`：备份/恢复逐字节一致、逐条写入读回、落盘等待、后置条件复验、失败回滚、`readback_mismatch`/`persist_timeout`/`rollback_fail`/`external_edit`/`external_edit_before` 注入；真实副本 6-op T1-R2 COMMITTED、no-op 重放哈希不变、运行期失败回滚、`E_BASELINE_DRIFT` 零写入、并发修改 `E_CONCURRENT_MODIFICATION` 不回滚（`docs/07` API-18/19）
- [x] `eir plan` + `planner.py`：T1 两轮模板与显式 `--spec`；孤儿器件 `E_ORPHAN_COMPONENT` 拒绝；`eir loop`/`eir replay`：有界收敛、结构化诊断回喂、失败数单调/同签名/闭包限制、退出前基线恢复（`docs/07` API-19）
- [x] `eir intent test --suite cases/intent`：6 类断言 × 正/反例共 12 条夹具，12/12 PASS
- [x] `cases/t1-indicator/`：`request.md` + `run.py`/`run.sh`（临时副本 T1 loop + 同路径重置 replay）
- [x] 并发人工修改检测：写前 raw 漂移零写入；写入期间意外文件变化中止且不覆盖人工改动、保留备份
- [x] `eir verify` + `report.py`：六段检查（intent / regression / global / protected / diff / trace）、三态与 `critical SKIP → BLOCKED`、降级清单（静默降级 0）、四层差异、三证（`readback.json` / `hashes.json` / `netlist.diff.json`）、`report.json/md/html` + `junit.xml`；真实客户端实跑六段全 PASS（`docs/07` API-20）
- [x] `eir golden`（G22）：真实客户端回环 16/16 器件原样写回，`semantic_hash`/`intent`/`protected` 不变、`raw_hash` 变化仅 `P1.esch2`；写回不完整或语义变化时自动按备份恢复并记 FAIL（`docs/07` API-21）
- [x] `eir matrix`（M1–M3 机制）：provider 抽象（`builtin-template` 离线参考实现 + `command` 外部 LLM 适配器契约）、逐格隔离副本、`expect` 判定、`--record` 逐格日志（命令 / 模型版本 / 耗时 / 退出码）、`matrix.json/md/html`；`cases/matrix.yaml`（T1-indicator）+ `providers.yaml`（当前仅离线参考实现；真实多模型单元格留待 M4）（`docs/07` API-22）
- [x] `eir.llm_provider` 命令适配器（M4 前置）：`python -m eir.llm_provider` + `eir-llm-provider` 入口，`builtin`/`deepseek`/`glm`/`moonshot`/`openai`/`anthropic`/`generic` 可插拔，凭据仅环境变量注入，无 key 回退离线模板并告警；Kimi 官方 provider 配置、单测及真实 T1 矩阵均通过（`docs/07` API-40）；`matrix` 对 `kind: model` 回退离线模板判 `E_PROVIDER_FALLBACK`（`docs/07` API-41）
- [x] M3 闭环收敛控制验收：E4 不收敛模板 + `cases/e4-no-converge/` 实跑（`rounds=3`、`E_NOT_CONVERGING`、`restored.raw_hash==before`）；`cases/g20-closure/` 实跑（r2 越界 `E_OUT_OF_CLOSURE` 零写入）；T1 loop+replay 复跑一致；`loop` 报告新增 `restored` 证据；单调性/同签名/闭包反例测试补齐（`docs/07` API-23）
- [x] `eir diff` + `diff.py`：四层差异（component/net/display_only/protected）+ `minimality`（未触碰器件 uniqueId/primitiveId 与网络端点集合不变）+ `bom_delta`/`affected_refs_from_diff`；真实客户端实跑（R1 `value` 1k→2k，其余对象不变）
- [x] `eir export` + `export.py`：真实 `sch_ManufactureData.getBomFile('csv')` 导出 + 解析，与 `postconditions.bom_delta` 比对，CSV 16 器件与快照一致；Gerber/STEP 明确 SKIP（PCB 域，V1 范围外）
- [x] `eir apply --replay` + `replay.py`：离线重放比对 BOM/网表/四哈希，一致率 100%；不一致回滚报 `E_REPLAY_MISMATCH`
- [x] `eir doctor --probe` + `capabilities.py`：实时探测 8 项写 API + netlist/bom/source/persist/canvas，三态 available/degraded/unavailable + critical；`--editor` 要求 `activeKind=schematic`
- [x] `eir selftest` + `selftest.py`：P1–P4/G1–G22/E1–E7/M1–M3 共 36 项验收自检，`--only/--all/--format/--out/--artifacts`；诚实三态（M1–M3 无真实模型时 SKIP 不 PASS）
- [x] T3 供电换型案例（可选加分）：`cases/t3-power-resupply/`（planner 模板 + 案例级 blocks.yaml + T3 回归套件 + run.py）；真实客户端实跑 PASS（`docs/07` API-29：BOM `+0/-4`、网络 `+2/-3`、verify 六段全 PASS、readback 8/8）；verify 读回证明新增 superseded 语义（同对象被后续 op 覆盖时退化为适用性校验，由覆盖 op 终态校验锚定现实）
- [x] M2 案例脚本化：T2（`cases/t2-remove-block/`）、N1（`cases/n1-regression-neg/`）、E1/E6（`cases/anomalies/`）、F1–F6+E3/E5/E7（`cases/fault/`）、golden（`cases/golden/`）、一键 `cases/run-all.sh`（`docs/07` API-24）
- [x] E2 真实库查询补跑：`src/eir/library.py` 写前预检 + `cases/e2-unresolvable/run.py`（真实库：`STM32H750VBT6` 现为 `C404010`；负例 `STM32H750VBT6-NOPE` → `E_UNRESOLVABLE`(3)、候选 `STM32H750VBT6`/`STM32H750VBT6TR`、零写入；`docs/07` API-25）
- [x] `cases/_baseline/board/` 基线工程模板落地：`format validate` 0 error / 0 warning，headless 可打开、`eir snapshot` 可读（`docs/07` API-14）
- [x] 基线电路填充（`docs/04` §0）：16 器件 / 8 网络（`POWER_INPUT` J1/F1/D1、`LDO_RAIL` U1/C1–C3、`POWER_INDICATOR` LED1/R1、`BUZZER_DRIVER` R2/Q1/BZ1/D2、TP1–TP3），网表与设计一致、`eir snapshot` 两次一致（`docs/07` API-15）
- [x] `cases/_baseline/blocks.yaml`：4 个功能块 / 8 个 require（`path_matches`、`no_bypass_path`、`nets_not_equivalent`、`all`）；`eir snapshot --blocks` 两次一致，intent `sha256:42593038…`（`docs/07` API-16）
- [x] `cases/_baseline/tests.yaml`：`RG-LDO` / `RG-PROTECT` / `RG-INDICATOR` / `RG-TESTPOINT`；`intent lint` 0 error/0 warning、`intent run` 8/8 PASS、`regression run` 4/4 PASS、N1 去 C2 反例 `RG-LDO` FAIL（`docs/07` API-17）
- [x] T1 闭环 + I1–I6 断言套件样本 + 基础故障注入（读回/落盘/回滚/外部修改；M1–M2 提前）
- [x] 故障注入 F1–F6 全量脚本（含 F2 降级、F3 写前 BLOCKED、F4 前/后人工修改、F5 回滚失败 exit 4、F6 非法 op 零写入）与 E3/E5/E7 覆盖（`cases/fault/run.py`）
- [x] 可选 T3 供电换型脚本（加分项，不计入完赛；已实跑 PASS，见上）
- [x] 多模型矩阵真实模型单元格：`deepseek-v4-pro` + `glm-5.3-flash` + `kimi-k3.1-pro` 在 clean commit `3bca1cf` 同一 T1 矩阵 **3/3 PASS**，`baselineMet=true`、`bonusMet=true`（API-45）；旧三家失败诊断及 Kimi 缺 Key 的 `E_PROVIDER_FALLBACK` 防护见 API-41。历史判据 `bomDelta` 防 no-op，request 改「再增加一路」。
- [x] 全量验收自检 36/36 全绿（12/22，API-32）：`selftest --all` PASS 36 / FAIL 0 / SKIP 0，exit 0；判据→命令→证据逐项映射见 `docs/13-验收汇总.md`
- [x] 真实项目改版（AD131M04，12/22，API-33）：`cases/real-ad131m04/`（50 器件 / 136 引脚 / 35 网络，R9–R14 `33Ω→22Ω`、`J5`/`SMA1–4`/`U1`/`X1`/`L1` 封装受保护 8/8；加固后 5 块 11 断言 + 5 回归 + 4 项故障注入负向测试 4/4 捕获 + 白名单强制校验 + 回滚与桥接实测），实跑 `tx=COMMITTED`、`verify=PASS`（intent 11/11、regression 5/5、protected 8/8、trace 3/3、`degraded=[]`），详见 `docs/13` §8
- [x] 第二块真实板 POWER（12/23，API-34）：6 页原理图电源保护板，`R29–R31 100kΩ→47kΩ`，intent 13/13、regression 4/4、protected 7/7，`expected_changes=MATCH`，详见 `docs/13` §9
- [x] 真实模型端到端改真实板（12/23，API-35）：DeepSeek（`deepseek-chat`）与智谱（`glm-5.3-flash`）均 2 轮有界自修复 PASS，全程无 `spec.json`、`src/eir/` 零改动，详见 `docs/13` §10
- [x] 真实模型跨板复用 POWER（12/23，API-37）：`cases/real-power/run_llm.py` 跑 DeepSeek 与 GLM 各 2 轮有界自修复 PASS（`tx=COMMITTED`、`expected_changes=MATCH`、protected 7/7；global 仅基线既有跨页 VBUS 告警），详见 `docs/13` §10.1
- [x] 5 类 AI 错误拦截演示（5/5）+ 指标/静态看板（12/23，API-36）：`demo_interception.py`、`benchmark_metrics.py`、`build_dashboard.py`，详见 `docs/13` §11
- [x] 真实结构性案例 AD131M04 TP1（12/23，API-39）：`cases/real-ad131m04-tp1/`，在 `3.3V_A` 新增测试点 `TP1`，离线 spec 与 DeepSeek Chat 真实模型端到端均 PASS（六段全 PASS、intent 11/11、regression 5/5、protected 8/8）；评审材料 `docs/18`/`19`
- [ ] 演示视频（M4）：本地终稿 `easyeda-eco-agent-demo-v4.mp4`（3:28，配音+字幕）+ 59 秒 EDA 实机补充片 `easyeda-eco-agent-demo-eda-supplement.mp4`（改前 33Ω → 离线复放 → 改后 22Ω → verify 报告；说明见 `docs/21`）+ 58.7 秒高光补充片 `easyeda-eco-agent-demo-highlights.mp4`（可选；三支 SHA-256 均见 `docs/22`，`release-manifest.json` 已登记）；备份位于 `<BACKUP_DIR>`；**待上传 B 站后回填链接**
- [x] GitHub 公开仓库已建并推送（`main` 分支，连续 commit 记录从 12/10 起；remote：`https://github.com/rosaliehhh666-del/easyeda-eco-agent`）

> 本表随 commit 更新，与 `docs/05-里程碑.md` 同步。

## 许可证

Apache-2.0
