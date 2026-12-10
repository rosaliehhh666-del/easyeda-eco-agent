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

## 器件用法级校验：补在 ERC 之上

KiCad 的 ERC 通过 `Pin Conflicts Map` 用引脚电气类型判冲突，能报「Input Power pin not driven」「Unconnected pin」「网络多重命名」等；客户端自身也提供 ERC/DRC。

**本项目不重写 ERC，只补它查不出的一层：**

| 规则 | 判据 | 为什么 ERC 查不出 |
|---|---|---|
| SR1 LED 必须串限流 | LED 两端网络间除 LED 外无二端器件 | 引脚类型合法 |
| SR2 I²C/SMBus 必须有上拉 | 网络成员 ≥2 且无到 VCC 的电阻 | 连通性正常 |
| SR3 LDO 输入输出不得同域 / 需去耦 | 引脚拓扑与器件用法比对 | 拓扑合法，用法错 |
| SR4 电源与 GND 不得同网络 | 网表合并检测 | 只报网络名冲突 |
| SR5 单端悬空网络须标 no-connect | 网络成员数 = 1 | 查的是引脚不是网络 |

**误报率实测并公示**。器件类型靠 BOM/Comment/库属性启发式识别，会有误报；超标即在本文件如实标注建议关闭。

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
