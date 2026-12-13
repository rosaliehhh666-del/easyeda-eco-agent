# easyeda-eco-agent

> 原理图**增量改版 Agent** —— 在已有工程上做最小改动，自己检查、自己修正，直到电路真的对。

`#嘉立创EDA AI生态热身赛`

---

## 这是什么

一块板子已经画完、甚至已经下过单。这时需求变了：加个指示灯、换个供电电压、砍掉一个功能块。

现有的 AI 硬件工具几乎都在做「一句话生成一块新板」。但工程师真实工作里，**改版远比新建频繁**，而改版最难的不是画，是回答四个问题：

1. 该改的地方改全了吗？
2. 不该动的地方真的没动吗？
3. 改完的电路**电气上真的对吗**？
4. 怎么证明？

第 3 个问题是本项目与同类作品的分界点。**连上了不等于连对了**——LED 直连 3V3 也能通过所有几何检查，但少了限流电阻。

## 核心机制：闭环收敛

Agent 不是改一次就交差，而是 **改 → 看 → 判断 → 再改**，直到器件用法级规则全部通过。

```
需求
 │
 ▼
① plan   ──▶ patch.rN.json（含 base 哈希 / locked / expected）
 │
② apply  ──▶ 重置基线 → 事务写入 → 双屏障
 │
③ observe ─▶ 网表 / BOM / ERC（导出主路径 + Source 几何兜底）
 │
④ reflect ─▶ 5 条器件用法规则 + expected 断言比对 ──▶ 结构化诊断
 │
 ├─ 通过 ─────────────▶ 收敛报告（含每轮轨迹）
 ├─ 不通过 且 N<上限 ──▶ 回到 ①
 └─ 不通过 且 N=上限 ──▶ 停止 + 回滚基线 + 报「未收敛」
```

三个硬约束：

- **从基线重算**：每轮补丁都是「基线 → 目标」的完整描述，可独立重放，不会越改越偏。
- **expected 必填**：模型先声明改完应该是什么样，再被机器检验。输出因此可被证伪。
- **规则只判定不自动修**：修正动作仍由模型生成补丁，规则引擎保持确定性。

## 设计意图显式化：从「通用规则」升到「块级意图」

KiCad 的 ERC 通过 `Pin Conflicts Map` 用引脚电气类型判冲突；客户端自身也提供 ERC/DRC。**本项目不重写 ERC**，而是补两层它查不出的东西。

**第一层：器件用法。** 「LED 必须有串联电阻」这类规则谁都能写，可替代性高。因此本项目不让规则漂浮在器件层，而是绑定到功能块：

```yaml
- id: POWER_INDICATOR
  refs: [R1, LED1]
  intent: power_on_indicator
  params: { supply_net: 3V3 }
  requires: [current_limit, polarity]
```

诊断因此从「LED1 缺限流」变成「新增对象落入 `POWER_INDICATOR` 块，未满足 `current_limit`；该块电源域为 3V3」。

**意图由用户显式声明，不由 AI 推断。** 功能块聚类没有标准答案，误判会污染整条闭环；显式声明换来确定性、可审阅、可版本化——而且它把只存在于工程师脑子里的设计意图，变成了机器可校验的工程产物。

**第二层：硬件回归。** 删除一个功能块时，真问题不是"删干净了吗"，而是"有没有连带伤到别的功能"：

```yaml
- id: RG-LDO
  desc: 3V3 稳压轨未被破坏
  assert: { block: LDO_RAIL, state: present, requires_pass: [input_cap, output_cap, no_reverse] }
```

`cases/neg/` 提供反例（人为破坏 LDO 后回归必须 FAIL），防止回归测试变成"永远绿灯"的假测试。

## 三证正确性：不信任 BETA 屏障

官方文档明确 `waitForPersistReady` 处于 BETA（原文：「请不要将它用于任何正式环境」），`getGeometry` / `setNoConnect` 亦为 BETA。

因此**屏障是性能优化，不是正确性保证**。提交前必须走完三证：

| 证 | 证明什么 |
|---|---|
| 读回 | 写入真的生效，而非仅入队 |
| 目录哈希 | 回滚彻底、工程指纹一致 |
| 独立网表比对 | 拓扑正确，不依赖画布与屏障 |

能力不可用时显式降级并在报告标注，**不允许静默降级**。

## 安装

| 项 | 要求 |
|---|---|
| 客户端 | 嘉立创EDA专业版桌面版 **≥ v4.1.118**（CLI 需 v4.1.70+） |
| 浏览器版 | **不支持**，CLI 仅存在于桌面客户端 |
| Python | ≥ 3.10 |

```bash
git clone https://github.com/<your-name>/easyeda-eco-agent.git
cd easyeda-eco-agent
pip install -e .
eco doctor        # 硬性校验客户端版本与桥接状态
```

## 运行

```bash
# 闭环：一句话进去，自己循环到通过
eco loop --project cases/_baseline/board.eprj3 \
         --request "$(cat cases/t1-indicator/request.md)" \
         --max-iters 5 --out cases/t1-indicator/out

# 逐轮复现收敛轨迹（无需模型）
eco replay --trajectory cases/t1-indicator/out/trajectory.json

# 规则套件（正反例）
eco rules test --suite cases/rules/ --format md
```

## 案例与预期结果

| 案例 | 输入 | 预期 |
|---|---|---|
| **T1** 模糊需求引发纠错 | 「在 3V3 上加一个电源指示灯」（**不提限流电阻**） | r1：SR1 FAIL（LED 无串联电阻）→ r2：补 1k 电阻 → PASS；BOM `+2/-0/~0`；约束 4/4 |
| **R1–R5** 规则套件 | 每规则 1 正例 1 反例 | 正例 PASS、反例 FAIL 且 rule_id 正确；误报率 ≤ 1/10（实测值见下） |
| **E3** 事务回滚 | 注入非法补丁 | `rolled_back=true`，哈希与改前逐字节一致 |
| **E4** 不收敛即停 | 「把指示灯接到 12V 域」（基线无 12V） | 3 次后停止、回滚、报告阻塞规则 SR4 |
| T2/T3（可选） | 删蜂鸣器保测试点 / 换供电 | 加分项，不计入完赛 |

一键回归：

```bash
bash cases/run-all.sh
```

```
T1  indicator-loop     PASS   rounds=2   r1:SR1-FAIL  r2:PASS
R1  sr1-led-limit      PASS   positive=PASS  negative=FAIL
R2  sr2-i2c-pullup     PASS   positive=PASS  negative=FAIL
R3  sr3-ldo-cap        PASS   positive=PASS  negative=FAIL
R4  sr4-power-short    PASS   positive=PASS  negative=FAIL
R5  sr5-dangling-net   PASS   positive=PASS  negative=FAIL
E3  rollback           PASS   restored  hash identical
E4  no-converge        PASS   stopped@3  restored
误报率 0/10
```

## 能力边界（V1）

请求以下变更时返回 `not_supported`，并给出替代方案：

- PCB 布局 / 布线 / 层数（`PCB_SourcePrimitiveComponent` 标注为 alpha）
- 从零生成整板（官方已有 `using-easyeda-cli-to-design-pcb-with-ai`）
- 结构件与外壳（官方已有 `eext-pcb-enclosure-generator`）
- 仿真与 SI/PI（官方已有 `eext-simulation-with-ngspice`）

## 文档

| 文档 | 内容 |
|---|---|
| [docs/00-方向与亮点.md](docs/00-方向与亮点.md) | 方向定稿、六个亮点、阶段决策门 |
| [docs/01-立项书.md](docs/01-立项书.md) | 问题定义、目标与非目标、与官方实现的关系 |
| [docs/02-验收表.md](docs/02-验收表.md) | 每条目标对应的命令与判据（含 G10–G13 闭环项） |
| [docs/03-技术方案.md](docs/03-技术方案.md) | 闭环控制器、Patch DSL、规则引擎、事务模型 |
| [docs/04-测试案例.md](docs/04-测试案例.md) | T1 收敛案例 + 规则套件 + E1–E4 异常 |
| [docs/05-里程碑.md](docs/05-里程碑.md) | 四阶段排期、决策门、commit 节奏 |

## 开发状态

- [x] 方向定稿（v0.2）、验收表、技术方案、案例设计
- [ ] 环境验证（客户端 ≥ v4.1.118）
- [ ] `eco snapshot`
- [ ] `eco apply`（事务 + 从基线重算 + 回滚）
- [ ] 网表构造（双路径）
- [ ] 规则引擎 SR1–SR5 + 误报率实测
- [ ] `eco loop` 闭环控制器
- [ ] T1 收敛案例 + 规则套件
- [ ] 多模型兼容矩阵
- [ ] 演示视频

> 本表每周更新，与 commit 记录同步。

## 许可证

Apache-2.0
