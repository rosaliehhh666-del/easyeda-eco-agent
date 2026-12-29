# Delta · 评委 60 秒零 Key 一键体验脚本（PowerShell）
# 无需 API Key，无需安装或启动嘉立创EDA Pro。
[CmdletBinding()]
param(
    [switch]$NoOpen
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Push-Location $Root
try {
    $Py = Join-Path $Root ".venv\Scripts\python.exe"
    if (-not (Test-Path $Py)) {
        $Py = "python"
    }

    Write-Host "[1/3] 运行全量单元测试（362+ passed）..." -ForegroundColor Cyan
    & $Py -m unittest discover -s tests
    if ($LASTEXITCODE -ne 0) {
        throw "Unit tests failed with exit code $LASTEXITCODE"
    }

    Write-Host ""
    Write-Host "[2/3] 运行只读 ECO 复核原型（检出跨页漏改 C_SENSOR）..." -ForegroundColor Cyan
    $ReviewOut = Join-Path $Root ".eir_tmp\judge-demo-review"
    & $Py "cases\change-review\run.py" `
        --before "cases\change-review\fixtures\before.json" `
        --after "cases\change-review\fixtures\missed-cross-page.json" `
        --expected "cases\change-review\fixtures\expected_changes.yaml" `
        --out $ReviewOut
    Write-Host "  (预期返回 exit=1 以表示成功检出漏改；报告已写入 $ReviewOut)" -ForegroundColor DarkGray

    Write-Host ""
    Write-Host "[3/3] 准备自包含交互式成果看板（docs\dashboard.html）..." -ForegroundColor Cyan
    $Dash = Join-Path $Root "docs\dashboard.html"
    if (-not $NoOpen) {
        Start-Process $Dash
    }
    Write-Host "DONE: 体验完成。看板路径: $Dash" -ForegroundColor Green
} finally {
    Pop-Location
}
