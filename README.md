# easyeda-eco-agent

> 原理图**增量改版**引擎 —— 让 AI 在已有工程上做最小改动，并证明它真的只改了该改的地方。

`#嘉立创EDA AI生态热身赛`

---

## 这是什么

一块板子已经画完、甚至已经下过单。这时需求变了：加个指示灯、换个供电电压、砍掉一个功能块。

现有的 AI 硬件工具几乎都在做「从一句话生成一块新板」。但工程师真实工作里，**改版远比新建频繁**，而改版最难的不是画，是回答三个问题：

1. 该改的地方改全了吗？
2. 不该动的地方真的没动吗？
3. 怎么证明？

本项目针对这三个问题：用自然语言提出变更，Agent 在原工程上做**最小增量修改**，保留已锁定的设计约束，并自动产出可核验的差异报告。

## 核心机制

**LLM 只产出补丁，不直接操作编辑器。**

```
需求 ──▶ 快照 snapshot ──▶ 补丁 patch.json ──▶ 事务应用 ──▶ 复验 ──▶ 报告
                              │                    │
                        可审阅 / 可离线回放    失败自动回滚
```

补丁是 JSON（`eco-patch/1`），携带三个关键字段：

- `base.snapshotHash` —— 乐观并发控制，基线变了就拒绝应用
- `locked` —— 本次改版必须保留的约束清单
- `expected` —— **预期**的 BOM 变化与受影响网络；复验时逐项比对，不一致即判失败

第三个字段是设计核心：它让 Agent 的输出**可被证伪**，而不是"看起来改对了"。

因为补丁是文件，评委不需要任何 API key，`eco apply --replay` 就能重放全部改动。

## 安装

### 前置条件

| 项 | 要求 |
|---|---|
| 客户端 | 嘉立创EDA专业版桌面版 **≥ v4.1.118**（CLI 需 v4.1.70+，`waitForAllDocsConsistent` 需 v4.1.118） |
| 浏览器版 | **不支持**，CLI 仅存在于桌面客户端 |
| Python | ≥ 3.10 |

> 版本低于 v4.1.118 时，`resources/app/cli.js` 是空壳，CLI 全部命令不可用。

### 步骤

```bash
# 1. 克隆
git clone https://github.com/<your-name>/easyeda-eco-agent.git
cd easyeda-eco-agent

# 2. 安装
pip install -e .

# 3. 环境自检（会硬性校验客户端版本）
eco doctor

# 4. 安装 Agent Skill（可选，供 Claude Code / WorkBuddy 等宿主加载）
#    将本仓库根目录放入宿主的 skills 目录，确保 SKILL.md 位于该目录下
```

## 运行

```bash
# 生成快照
eco snapshot --project cases/_baseline/board.eprj3 --out snap.json

# 需求 → 补丁（由 Agent 完成，或人工编写）
eco plan --snapshot snap.json --request "在 3V3 上加一个电源指示灯，限流电阻 1k" --out patch.json

# 应用（事务性，失败自动回滚）
eco apply --patch patch.json

# 复验并出报告
eco verify --patch patch.json --baseline snap.json --out report.md

# 端到端
eco run --project cases/_baseline/board.eprj3 --request "$(cat cases/t1-add-led/request.md)"
```

## 三个测试案例

| 案例 | 需求 | 预期结果 |
|---|---|---|
| **T1** 加电源指示灯 | 在 3V3 上加一个电源指示灯，限流电阻 1k | BOM `+2/-0/~0`；受影响网络 `3V3`、`GND`；其余器件 UUID 全部不变 |
| **T2** 供电换型 | 5V 输入改 3.3V 直供，去掉 LDO，Type-C 封装不许改 | BOM `+0/-1/~1`；`5V` 网络消失；`connector_footprint` 约束 PASS |
| **T3** 删功能块 | 删掉蜂鸣器驱动，测试点和丝印保留 | BOM `+0/-3/~0`；TP1/TP2/TP3 保留；DRC 新增 ERROR 为 0 |

一键回归：

```bash
bash cases/run-all.sh
```

预期输出：

```
T1 add-led            PASS   bom +2/-0/~0   constraints 4/4
T2 rail-change        PASS   bom +0/-1/~1   constraints 4/4
T3 remove-block       PASS   bom +0/-3/~0   preserved 3/3
E3 rollback           PASS   restored       hash identical
```

## 能力边界（V1）

**明确不做**，且请求这类变更时会返回 `not_supported` 而不是硬做：

- PCB 布局 / 布线 / 层数变更（`PCB_SourcePrimitiveComponent` 等标注为 alpha）
- 从零生成整板（官方已有范例 `using-easyeda-cli-to-design-pcb-with-ai`）
- 结构件与外壳（官方已有 `eext-pcb-enclosure-generator`）
- 仿真与 SI/PI（官方已有 `eext-simulation-with-ngspice`）

## 文档

| 文档 | 内容 |
|---|---|
| [docs/01-立项书.md](docs/01-立项书.md) | 问题定义、目标与非目标、与官方实现的关系 |
| [docs/02-验收表.md](docs/02-验收表.md) | 每条目标对应的命令与判定判据 |
| [docs/03-技术方案.md](docs/03-技术方案.md) | Patch DSL、事务模型、约束保留、双屏障 |
| [docs/04-测试案例.md](docs/04-测试案例.md) | 3 个正向 + 3 个异常案例设计 |
| [docs/05-里程碑.md](docs/05-里程碑.md) | 9 周排期与 commit 节奏 |

## 开发状态

- [x] 立项书 / 验收表 / 技术方案 / 案例设计
- [ ] 环境验证（客户端 ≥ v4.1.118）
- [ ] `eco snapshot`
- [ ] `eco apply`（事务 + 回滚）
- [ ] `eco verify`
- [ ] 基线板与三个案例
- [ ] 多模型兼容矩阵
- [ ] 演示视频

> 本表每周更新一次，与 commit 记录同步。

## 许可证

Apache-2.0
