# Delta V2.1 一键只读签核包（先只读体检 -> 再打签核 zip）
# 零写入：不调用 eda_export / eda_view / eda_order / save_document / modify；不切换页签。
# 默认：cloud_audit.ps1 -NoOpen（当前活动页）-> signoff_pack.py（live：只读网表 + 当前文档 BOM + 原理图 DRC）
# -AllPages：体检覆盖全部原理图页（会临时切页并在结束时恢复，仍零写入）
# -Offline：签核包不连网关，仅使用已有体检目录（BOM 由只读快照派生；网表/DRC 标记 skipped）
# -NoAudit：跳过体检，直接使用 .eir_tmp\cloud-audit-latest
[CmdletBinding()]
param(
    [switch]$AllPages,
    [switch]$Offline,
    [switch]$NoAudit,
    [string]$Baseline = "",
    [string]$ProtectedRefs = "",
    [string]$Project = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Push-Location $Root
try {
    $Py = Join-Path $Root ".venv\Scripts\python.exe"
    if (-not (Test-Path $Py)) {
        $Py = "python"
    }
    $AuditDir = Join-Path $Root ".eir_tmp\cloud-audit-latest"
    if (-not $NoAudit) {
        $AuditParams = @{ NoOpen = $true }
        if ($AllPages) { $AuditParams["AllPages"] = $true }
        if ($Baseline) { $AuditParams["Baseline"] = $Baseline }
        if ($ProtectedRefs) { $AuditParams["ProtectedRefs"] = $ProtectedRefs }
        & (Join-Path $PSScriptRoot "cloud_audit.ps1") @AuditParams
    }
    $OutDir = Join-Path $Root ".eir_tmp\signoff-packs"
    $SignArgs = @("scripts\signoff_pack.py", "--audit-dir", $AuditDir, "--out-dir", $OutDir)
    if ($Offline) { $SignArgs += "--offline" }
    if ($Project) { $SignArgs += @("--project", $Project) }
    & $Py @SignArgs
    if ($LASTEXITCODE -ne 0) {
        throw "signoff_pack failed with exit code $LASTEXITCODE"
    }
    Write-Host "DONE: 签核包已生成 -> $OutDir" -ForegroundColor Green
} finally {
    Pop-Location
}
