# Delta · 一键云端只读体检（通过已连接的 easyeda-gateway）
# 零写入；默认只读当前活动图页。-AllPages 会临时遍历所有原理图页（会切换页签并在结束时恢复），
# 仍为零写入。自动生成并打开自包含 HTML 体检报告。
[CmdletBinding()]
param(
    [switch]$NoOpen,
    [switch]$AllPages,
    [string]$Baseline = "",
    [string]$ProtectedRefs = ""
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
    $AuditArgs = @("scripts\cloud_readonly_audit.py", "--live", "--out", $Out)
    if ($AllPages) {
        $AuditArgs += "--all-pages"
        Write-Host "正在只读扫描全部原理图页（零写入；会临时切换页签并在结束时恢复）..." -ForegroundColor Cyan
    } else {
        Write-Host "正在只读扫描当前活动图页（零写入、零切页签；需要全页请加 -AllPages）..." -ForegroundColor Cyan
    }
    if ($Baseline) { $AuditArgs += @("--baseline", $Baseline) }
    if ($ProtectedRefs) { $AuditArgs += @("--protected-refs", $ProtectedRefs) }
    & $Py @AuditArgs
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
