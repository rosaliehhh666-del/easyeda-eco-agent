# M1 真实模型 API Key 申请指引

> 目标：拿到 **≥2 家不同厂商**的可用 API Key，用于真实跑 `eir matrix`（M1「≥2 家真实模型全部案例 PASS」）。
> 本文档基于 2026-12 两家的**当前**注册流程与免费额度政策整理；额度与入口可能随时间调整，操作前以各家官网控制台为准。

---

## 0. 为什么选这两家

| 维度 | DeepSeek（深度求索） | 智谱 GLM（BigModel） |
|---|---|---|
| 厂商独立性 | 独立厂商 | 独立厂商（与 DeepSeek 不同上游） |
| 新用户免费额度 | 送体验额度（第三方称 500 万–1000 万 token，以账单页为准） | Flash 系列模型持续免费 + 新用户常送体验包（以「财务→资源包」为准） |
| 实名要求 | **强制实名认证**（否则无法创建 Key） | 需实名认证（未实名可能无法解锁赠送额度） |
| 兼容性 | OpenAI 兼容 | OpenAI 兼容 |
| 模型 ID（M1 用） | `deepseek-v4-flash` / `deepseek-v4-pro` | `glm-4-flash`（免费档）或 `glm-5.x` |
| 对应本项目环境变量 | `EIR_DEEPSEEK_API_KEY` | `EIR_GLM_API_KEY` |

> 关键：两家是**真实独立厂商**，满足 M1「跨厂商泛化」的本意；不像匿名网关那样「同一上游换 model 参数」。额度足够支撑 T1 案例的多轮 loop。

---

## 1. 申请 DeepSeek API Key

### 1.1 注册

1. 打开官方开放平台：**https://platform.deepseek.com**
2. 用中国大陆手机号（或邮箱）注册 / 登录；新手机号会自动建号，也可微信扫码。
3. 注意区分：网页版 `chat.deepseek.com` 的免费对话与 API 计费**互相独立**，申请 API 必须走 `platform.deepseek.com`。

### 1.2 实名认证（强制前置）

1. 登录后进入「账号设置 / 个人中心 → 实名认证」。
2. 个人开发者：上传身份证正反面 + 人脸核验；企业：营业执照 + 法人信息。
3. **未认证时「创建 API Key」按钮是灰色、无法点击**，务必先通过认证。

### 1.3 创建并保存 API Key

1. 左侧菜单「**API Keys**」→「创建 API key」。
2. 命名（如 `delta-matrix`，避免空格与特殊字符），确认生成。
3. 生成的 `sk-...` 密钥**只完整显示这一次**，关闭后无法再查看——立即复制到密码管理器 / 加密笔记。
4. **不要**提交到 GitHub、不要写进公开代码。

### 1.4 核对免费额度

- 进入「账单 / 余额 / Usage」页，确认赠送额度已到账、余额 > 0。
- 若额度为 0，调用会返回 `402 余额不足`，需按需充值（支付宝/微信均可）。

### 1.5 关键参数（对接本项目）

| 项 | 值 |
|---|---|
| Base URL | `https://api.deepseek.com` |
| 模型 ID | `deepseek-v4-flash`（或 `deepseek-v4-pro`） |
| 环境变量 | `EIR_DEEPSEEK_API_KEY=sk-...` |

---

## 2. 申请智谱 GLM API Key

### 2.1 注册

1. 打开官方开放平台：**https://open.bigmodel.cn**（国内站 BigModel）。
2. 用手机号 / 微信扫码注册。
3. 注意区分三套入口：国内站 `bigmodel.cn`（人民币、直连延迟最低）、国际站 `z.ai`（美元、免中国手机号）、`ZCode` 客户端（活动额度仅客户端内有效）。**M1 用国内站 `open.bigmodel.cn`**。

### 2.2 实名认证

1. 进入控制台完成实名认证。
2. 未实名可能无法解锁赠送额度，调用时直接提示额度不可用。

### 2.3 创建并保存 API Key

1. 控制台「**访问管理 / API 密钥**」（或「API Key 管理」）→「新建 API Key」。
2. 命名、确认生成；密钥 `sk-...` **仅在创建时完整显示一次**，立即复制保存。
3. 到「财务 → 资源包」核对赠送额度是否到账。

### 2.4 免费模型说明（省钱关键）

- 智谱的 `glm-4.x-flash` 系列（如 `glm-4-flash`）**持续免费、无 token 总量上限**，仅需 API Key、无需预充值。
- 新用户赠送的体验包（第三方称最高 2000 万 token，含 GLM-4.5-Air 等）有效期一般 3 个月。
- 复杂推理场景可切换到旗舰 `glm-5.x`（按量计费），但 M1 跑 T1 案例用 `glm-4-flash` 免费档通常足够。

### 2.5 关键参数（对接本项目）

| 项 | 值 |
|---|---|
| Base URL | `https://open.bigmodel.cn/api/paas/v4/` |
| 模型 ID | `glm-4-flash`（免费）或 `glm-5.x` |
| 环境变量 | `EIR_GLM_API_KEY=sk-...` |

---

## 3. 拿到 Key 后：如何在本项目真实跑 M1

### 3.1 注入环境变量

```bash
# Windows Git Bash / 终端
export EIR_DEEPSEEK_API_KEY="sk-你的DeepSeek密钥"
export EIR_GLM_API_KEY="你的智谱GLM密钥"
```

### 3.2 取消 `providers.yaml` 中两个 model 段的注释

把 `providers.yaml` 里 `deepseek-v4` 与 `claude-sonnet` 示例段，改成真实的 `deepseek` + `glm` 两个 provider：

```yaml
  - id: deepseek-v4
    name: "DeepSeek V4 Flash"
    version: "deepseek-v4-flash@2026-12"
    kind: model
    type: command
    command: ["eir-llm-provider", "--provider", "deepseek", "--model", "deepseek-v4-flash"]
    timeoutSec: 600

  - id: glm-4-flash
    name: "Zhipu GLM-4 Flash"
    version: "glm-4-flash@2026-12"
    kind: model
    type: command
    command: ["eir-llm-provider", "--provider", "glm", "--model", "glm-4-flash"]
    timeoutSec: 600
```

> 注意：command 用 `eir-llm-provider` 入口（不带裸 `python`），规避 Windows 下 `python` 被解析到 conda（无 `eir`）的 PATH 歧义（见 `docs/07` API-27 ⑤）。

### 3.3 跑矩阵

```bash
EIR_LCEDA_PRO_EXE="<LCEDA_PRO_EXE>" \
uv run eir matrix \
  --cases cases/ \
  --providers providers.yaml \
  --record \
  --out matrix-out/ \
  --min-providers 2
```

- `--min-providers 2`：M1 底线是「≥2 家通过全部案例」。
- `--record` 落盘逐格日志（M2：命令/模型版本/耗时/退出码/changesetHash）。
- 矩阵报告里 `commit` 与 `caseSetHash` 字段对应 M3（同版本 + 同案例集哈希）。

### 3.4 验证 M1–M3 是否闭环

```bash
# 全量自检（会重跑矩阵单元格，真实调用模型）
EIR_LCEDA_PRO_EXE="<LCEDA_PRO_EXE>" \
uv run eir selftest --all --project cases/_baseline/board \
  --providers providers.yaml --min-providers 2
```

预期：M1/M2/M3 从 SKIP 变为 PASS（`providersPassedAllCases` 含 ≥2 家）。

### 3.5 一键导出三家 Key 到当前 shell（DeepSeek / 智谱 GLM / Moonshot Kimi）

三家矩阵（`--min-providers 3`）要求同一进程里同时存在 `EIR_DEEPSEEK_API_KEY`、`EIR_GLM_API_KEY`、`EIR_MOONSHOT_API_KEY`。仓库提供三个入口（Key 只在内存环境变量里：不落盘、不回显、不打印明文）：

**A. 一键加载并跑三家矩阵（任意终端，最省事，不受执行策略限制）**

```bat
scripts\run-matrix-three.cmd
```

行为：读取已保存的三家 Key（缺失的用隐藏输入补录）→ 校验三家齐全 → 执行 `uv run eir matrix --cases cases/ --providers providers.three.yaml --record --out .eir_tmp/matrix-kimi-three-20261224-r2 --min-providers 3`。可选参数：`-Persist`（补录的 Key 同时写入 Windows 用户级环境变量）、`-DryRun`（只加载并打印命令，不跑矩阵）、`-Out <dir>`。`.cmd` 内部只用一次性的 `-ExecutionPolicy Bypass` 启动子进程，所以本机 PowerShell 执行策略为 `Restricted` 时也能直接运行。

**B. 只导出到当前 PowerShell 会话（之后在同一窗口手动跑命令）**

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass   # 仅当前窗口生效，关闭即失效
. .\scripts\export-keys.ps1              # 读取用户级/系统级/当前进程；缺失的隐藏输入
. .\scripts\export-keys.ps1 -Persist     # 缺失的输入后同时保存到用户级环境变量
. .\scripts\export-keys.ps1 -CheckOnly   # 只报告哪家已就绪/缺失
```

**C. Git Bash**

```bash
source scripts/export-keys.sh            # 可加 --persist / --check / --no-prompt
```

两套脚本的共同约定：
- 读取优先级：PowerShell 版为「用户级环境变量 → 系统级 → 当前进程」；Git Bash 版读取当前进程（新开的 Git Bash 会自动继承用户级变量），缺失则隐藏输入；`--persist` 会把补录的 Key 写入用户级环境变量。
- 若当前会话值与用户级不一致，或值本身是占位符（如字面量 `$env:EIR_...`、含 `$`/空白），以有效值为准并给出 `[!!]` 提示；输出只含来源、掩码与长度（如 `[OK] EIR_GLM_API_KEY <- User f7e******Wzag (len=49)`）。
- **只有点引用 / `source` 才会作用于当前窗口**：直接 `.\scripts\export-keys.ps1` 或 `bash scripts/export-keys.sh` 只影响子进程。
- 跑完后逐格检查 `matrix.json` 的 `state` 与 `providerCalls[].stderrTail`：出现 `falling back to builtin offline template` 说明该 provider 没带 Key、走了离线模板，不计真实调用（`matrix` 现已判 `E_PROVIDER_FALLBACK`，见 `docs/07` API-41）。

---

## 4. 常见问题与避坑

1. **402 余额不足**：免费额度未到账或已用完，去账单页核对 / 充值。
2. **401 认证失败**：Key 缺失或过期，确认 Header 拼写、必要时重生成 Key。
3. **429 限流**：免费档并发较低；T1 案例是多轮 loop，若频繁 429，可适当降低并发、或换付费档 / 换免费额度更充裕的模型。
4. **Key 只显示一次**：丢失只能删除重建，务必当场保存。
5. **数据训练条款**：官方厂商默认不把 API 输入用于训练（以各自服务条款为准），相比匿名网关更安全、合规。
6. **实名认证耗时**：个人实名通常即时/数分钟，企业可能需审核，请预留时间。
7. **别走错站**：DeepSeek 是 `platform.deepseek.com`（不是网页版 `chat.deepseek.com`）；智谱是 `open.bigmodel.cn`（不是第三方聚合平台的同名付费模型）。

---

## 5. 安全提醒

- API Key 一律走**环境变量**注入，本项目的 `eir.llm_provider` 只从 `EIR_*_API_KEY` 读取，**不落盘、不入 git**。
- 请把两个 Key 加入 `.gitignore` 保护（本项目 `providers.yaml` 不含任何真实凭据，仅示例注释）。
- 提交代码前用 `git status` 确认没有误提交含 Key 的文件。
