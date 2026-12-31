# Delta · 嘉立创EDA专业版扩展菜单（V2.2）

把 Delta 的只读能力接进嘉立创EDA专业版顶部菜单，普通画板用户不必打开 PowerShell：

`Delta → 配对本机服务… / 一键只读体检 / 只读修复预览 / 导出签核包 / 规则模板市场 / 关于 / 边界`

## 安装（人工步骤，未在扩展管理器内自动验证）

1. 安装包：`release/delta-eco-agent_v0.1.0.eext`（SHA-256 见 `release/SHA256SUMS`）。
2. 在嘉立创EDA专业版 4.x 桌面版：**高级 → 扩展管理器 → 导入扩展**，选择该 `.eext` 文件。
3. 在仓库根目录启动本地桥（仅监听 127.0.0.1:49810，需终端保持运行）：

   ```powershell
   .\.venv\Scripts\python.exe scripts\delta_local_bridge.py --audit-dir .eir_tmp\cloud-audit-latest
   ```

   终端会显示 `PAIRING CODE: 6 位数字`（一次性，默认 600 秒内有效，最多 5 次尝试）。
4. 在 EDA 菜单点击 **Delta → 配对本机服务…**，输入终端里的 6 位配对码。成功后扩展保存 Bearer + CSRF（仅本机 EDA 配置）。
5. 之后即可直接用菜单：首次先「一键只读体检」，再「只读修复预览 / 导出签核包 / 规则模板市场」。

## 菜单与本地桥接口

| 菜单 | 本地桥接口 | 行为 | 写入 |
|---|---|---|---|
| 配对本机服务… | `POST /api/pair {code, client:"extension"}` | 换取 Bearer token + CSRF | 无 |
| 一键只读体检 | `POST /api/action {action:"audit"}` | `cloud_readonly_audit.py --live --all-pages`（临时切页并恢复；结束后返回一次性报告链接，浏览器打开可点「在 EDA 中定位」） | 0 |
| 只读修复预览 | `POST /api/action {action:"fix_preview"}` | `cloud_fix_preview.py`（只读库检索候选；不写入） | 0 |
| 导出签核包 | `POST /api/action {action:"signoff"}` | `signoff_pack.py`（只读体检 + 规则评估 + 异常确认单 + zip + manifest） | 0 |
| 规则模板市场 | `GET /market` | 静态规则市场页（`docs/rules-market.html`） | 无 |

## 安全边界

- 扩展**不直接读写工程数据**；只与本机回环 `127.0.0.1:49810` 通信，所有 POST 需 `Authorization: Bearer` + `X-Delta-CSRF`。
- 本地桥只监听 127.0.0.1、校验 Host、配对码一次性 + 过期 + 次数锁定；浏览器报告页使用 HttpOnly + SameSite=Strict Cookie + CSRF + 严格 Origin 校验。
- 报告页「在 EDA 中定位」只调用 `open_page` / `sch_SelectControl.doCrossProbeSelect`（高亮选中）/ `eda_view zoom_to_selected`，只改变视图与选区，不保存工程、不改数据。
- 红线不变：不调用 `eda_order` 自动下单；不做无确认的云端批量写入（写入执行器仍默认禁用）；不做自动 `pcb-sync`。

## 状态（如实）

- 已用官方 SDK（`easyeda/easyeda-api-sdk` v1.6.33，Apache-2.0）编译产出 `release/delta-eco-agent_v0.1.0.eext`；
- 本地桥接口、配对、定位与动作已在本机实测（`docs/07` API-59）；**扩展包本身尚未在 EDA 扩展管理器中人工导入加载验证**（需要 EDA 界面操作）。导入后若菜单注册/对话框 API 有版本差异，请以 `src/index.ts` 为准调整并重新构建。

## 重新构建

```powershell
git clone --depth=1 https://github.com/easyeda/easyeda-api-sdk.git
cd easyeda-api-sdk
npm install
# 覆盖为本仓库的扩展文件
copy ..\easyeda-extension\extension.json .\extension.json
copy ..\easyeda-extension\src\index.ts .\src\index.ts
copy ..\easyeda-extension\images\logo.png .\images\logo.png
copy ..\easyeda-extension\README.md .\README.md
npm run build
# 产物：build/dist/delta-eco-agent_v0.1.0.eext
```

许可证：Apache-2.0（见仓库根 `LICENSE` 与 `NOTICE`）。
