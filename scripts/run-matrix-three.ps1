#requires -Version 5.1
<#
.SYNOPSIS
    一键导出三家 Key，并在同一个进程里跑三家矩阵（DeepSeek + 智谱 GLM + Moonshot Kimi，--min-providers 3）。

.DESCRIPTION
    1) 点引用 export-keys.ps1：把三家 Key 读入本进程（用户级环境变量优先；缺失的 Key 隐藏输入，可加 -Persist 持久化）；
    2) 校验三家 Key 都在、providers 文件存在；工作区有未提交改动时给出警告（matrix.json 会记录 workingTreeDirty）；
    3) 执行：uv run eir matrix --cases cases/ --providers providers.three.yaml --record --out <Out> --min-providers 3。

    凭据只存在于当前进程的环境变量里，不写文件、不回显明文、随进程退出而消失。

.EXAMPLE
    .\scripts\run-matrix-three.ps1
    .\scripts\run-matrix-three.ps1 -Persist
    .\scripts\run-matrix-three.ps1 -Out .eir_tmp/matrix-three-r2
    .\scripts\run-matrix-three.ps1 -DryRun
#>
[CmdletBinding()]
param(
    [switch]$Persist,
    [string]$Out = '.eir_tmp/matrix-kimi-three-20261224-r2',
    [string]$Providers = 'providers.three.yaml',
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

# 1) 把 Key 加载进当前进程（点引用后环境变量对本进程及子进程 uv 可见）
. (Join-Path $PSScriptRoot 'export-keys.ps1') -Persist:$Persist

# 2) 校验：三家 Key 必须都在
$required = @('EIR_DEEPSEEK_API_KEY', 'EIR_GLM_API_KEY', 'EIR_MOONSHOT_API_KEY')
$missing = @($required | Where-Object { -not [Environment]::GetEnvironmentVariable($_, 'Process') })
if ($missing.Count -gt 0) {
    Write-Host ("[run-matrix-three] 缺少 Key：{0}；已中止，未启动矩阵。可先运行  . .\scripts\export-keys.ps1 -Persist 补录。" -f ($missing -join ', ')) -ForegroundColor Red
    exit 2
}
if (-not (Test-Path $Providers)) {
    Write-Host "[run-matrix-three] providers 文件不存在：$Providers" -ForegroundColor Red
    exit 2
}

# 3) 工作区是否干净（诚实记录：dirty 会写入 matrix.json）
try {
    $dirty = @(git status --porcelain 2>$null)
    if ($dirty.Count -gt 0) {
        Write-Host ('[run-matrix-three] 警告：工作区有 {0} 个未提交改动，matrix.json 会记录 workingTreeDirty=true；需要干净证据请先提交再重跑。' -f $dirty.Count) -ForegroundColor Yellow
    }
} catch { }

$matrixArgs = @('run', 'eir', 'matrix', '--cases', 'cases/', '--providers', $Providers, '--record', '--out', $Out, '--min-providers', '3')
if ($DryRun) {
    Write-Host ("[run-matrix-three] DryRun：三家 Key 已加载，未执行矩阵。命令：uv " + ($matrixArgs -join ' ')) -ForegroundColor Cyan
    exit 0
}

Write-Host ("[run-matrix-three] uv " + ($matrixArgs -join ' ')) -ForegroundColor Cyan
& uv @matrixArgs
$code = $LASTEXITCODE
Write-Host ("[run-matrix-three] exit={0}；结果：{1}" -f $code, (Join-Path $repo ($Out + '/matrix.json'))) -ForegroundColor Cyan
Write-Host '[run-matrix-three] 判定要点：逐格看 state 与 providerCalls[].stderrTail（出现 falling back to builtin offline template 即回退离线模板，不计真实调用）。' -ForegroundColor Cyan
exit $code
