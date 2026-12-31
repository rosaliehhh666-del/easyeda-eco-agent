# Delta · 一键云端只读体检（通过已连接的 easyeda-gateway）
# 零写入、零切页签，自动生成并打开自包含 HTML 体检报告。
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
    $Out = Join-Path $Root ".eir_tmp\cloud-audit-latest"
    Write-Host "正在只读扫描当前嘉立创 EDA 工程（零写入、零切页签）..." -ForegroundColor Cyan
    & $Py "scripts\cloud_readonly_audit.py" --live --out $Out
    if ($LASTEXITCODE -ne 0) {
        throw "cloud_readonly_audit failed with exit code $LASTEXITCODE"
    }
    $Report = Join-Path $Out "audit_report.html"
    if (-not $NoOpen -and (Test-Path $Report)) {
        Start-Process $Report
    }
    Write-Host "DONE: 体检报告已生成 -> $Report" -ForegroundColor Green
} finally {
    Pop-Location
}
