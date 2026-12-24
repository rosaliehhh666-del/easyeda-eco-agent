#requires -Version 5.1
<#
.SYNOPSIS
    一键把三家模型 Key（DeepSeek / 智谱 GLM / Moonshot Kimi）导出到当前 PowerShell 会话。

.DESCRIPTION
    必须在当前会话里用「点引用」(dot-source) 运行，变量才会留在当前 shell：
        . .\scripts\export-keys.ps1              # 读取已保存的 Key；缺失的隐藏输入
        . .\scripts\export-keys.ps1 -Persist     # 缺失的 Key 输入后同时保存到用户级环境变量
        . .\scripts\export-keys.ps1 -CheckOnly   # 只检查/报告，不提示输入
        . .\scripts\export-keys.ps1 -NoPrompt    # 缺失也不提示（自动化/测试用）

    读取优先级：Windows「用户级环境变量」→「系统级」→「当前进程」。
    若当前会话里的值（Process）与用户级环境变量不一致，以用户级为准并覆盖当前会话（会提示，不打印明文）。
    Key 值不会显示完整、不会写入任何文件；只打印来源、长度与掩码；占位符（字面量 $env:...）会被忽略。
    若本机执行策略阻止脚本运行（Restricted），先在当前窗口执行：
        Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
    或改用无需脚本的入口：scripts\run-matrix-three.cmd（加载三家 Key 并直接跑三家矩阵）。

.EXAMPLE
    . .\scripts\export-keys.ps1 -Persist
    uv run eir matrix --cases cases/ --providers providers.three.yaml --record --out .eir_tmp/matrix-kimi-three-20261224-r2 --min-providers 3
#>
[CmdletBinding()]
param(
    [switch]$Persist,
    [switch]$CheckOnly,
    [switch]$NoPrompt
)

function Get-EirKeyMask {
    param([string]$Value)
    if (-not $Value) { return '' }
    if ($Value.Length -le 8) { return ('*' * $Value.Length) + " (len=$($Value.Length))" }
    return $Value.Substring(0, 3) + ('*' * 6) + $Value.Substring($Value.Length - 4) + " (len=$($Value.Length))"
}

function Test-EirKeyValue {
    param([string]$Value)
    if ([string]::IsNullOrWhiteSpace($Value)) { return $false }
    if ($Value -match '[\s\$]') { return $false }   # 占位符（如字面量 $env:EIR_...）或带空白的值不可用
    return $true
}

function ConvertFrom-EirSecure {
    param([Security.SecureString]$Secure)
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secure)
    try {
        return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
}

function Import-EirKeys {
    param(
        [switch]$PersistKeys,
        [switch]$CheckOnlyOnly,
        [switch]$NoPromptInput
    )

    $defs = @(
        @{ Name = 'EIR_DEEPSEEK_API_KEY'; Label = 'DeepSeek' },
        @{ Name = 'EIR_GLM_API_KEY';      Label = 'Zhipu GLM' },
        @{ Name = 'EIR_MOONSHOT_API_KEY'; Label = 'Moonshot Kimi' }
    )

    $loaded = 0
    $missing = @()

    foreach ($def in $defs) {
        $name = $def.Name
        $label = $def.Label
        $user = [Environment]::GetEnvironmentVariable($name, 'User')
        $machine = [Environment]::GetEnvironmentVariable($name, 'Machine')
        $proc = [Environment]::GetEnvironmentVariable($name, 'Process')

        foreach ($pair in @(@('User', $user), @('Machine', $machine), @('Process', $proc))) {
            $srcName = $pair[0]; $srcVal = $pair[1]
            if ($srcVal -and -not (Test-EirKeyValue $srcVal)) {
                Write-Host ("[!!] {0,-22} {1} 值格式异常（含 `$ 或空白，像未展开的占位符；len={2}），已忽略" -f $name, $srcName, $srcVal.Length) -ForegroundColor Yellow
            }
        }

        $value = $null
        $source = $null
        if (Test-EirKeyValue $user) { $value = $user; $source = 'User' }
        elseif (Test-EirKeyValue $machine) { $value = $machine; $source = 'Machine' }
        elseif (Test-EirKeyValue $proc) { $value = $proc; $source = 'Process' }

        if ($value -and $source -eq 'User' -and (Test-EirKeyValue $proc) -and ($proc -cne $user)) {
            Write-Host ("[!!] {0,-22} 当前会话值与用户级环境变量不一致（Process len={1} / User len={2}），以用户级为准并覆盖当前会话" -f $name, $proc.Length, $user.Length) -ForegroundColor Yellow
        }

        if (-not $value) {
            if ($CheckOnlyOnly -or $NoPromptInput) {
                Write-Host ("[--] {0,-22} 缺失（{1}）未导出" -f $name, $label) -ForegroundColor Red
                $missing += $name
                continue
            }
            Write-Host ("[??] {0}（{1}）未找到。请粘贴 Key（隐藏输入，不回显；直接回车跳过）：" -f $name, $label) -ForegroundColor Yellow
            try {
                $secure = Read-Host -AsSecureString
            } catch {
                Write-Host ("[!!] {0,-22} 无法交互输入（非交互会话），跳过" -f $name) -ForegroundColor Red
                $missing += $name
                continue
            }
            $plain = ConvertFrom-EirSecure $secure
            if ($plain) { $plain = $plain.Trim() }
            if (-not (Test-EirKeyValue $plain)) {
                Write-Host ("[--] {0,-22} 已跳过（空值或格式异常）" -f $name) -ForegroundColor Red
                $missing += $name
                continue
            }
            [Environment]::SetEnvironmentVariable($name, $plain, 'Process')
            $source = '输入'
            if ($PersistKeys) {
                [Environment]::SetEnvironmentVariable($name, $plain, 'User')
                $source = '输入+User'
            }
            $value = $plain
        } else {
            # 确保当前会话（以及它启动的 uv / python 子进程）能读到选定值
            [Environment]::SetEnvironmentVariable($name, $value, 'Process')
        }

        Write-Host ("[OK] {0,-22} <- {1,-9} {2}  [{3}]" -f $name, $source, (Get-EirKeyMask $value), $label) -ForegroundColor Green
        $loaded++
    }

    $total = $defs.Count
    Write-Host ''
    if ($missing.Count -eq 0) {
        Write-Host ("已导出 {0}/{1} 家 Key 到当前会话（子进程 uv/python 自动继承）。" -f $loaded, $total) -ForegroundColor Cyan
        Write-Host '下一步（同一窗口）：' -ForegroundColor Cyan
        Write-Host '  uv run eir matrix --cases cases/ --providers providers.three.yaml --record --out .eir_tmp/matrix-kimi-three-20261224-r2 --min-providers 3'
        Write-Host '或一步到位：  .\scripts\run-matrix-three.cmd（无需改执行策略）' -ForegroundColor Cyan
    } else {
        Write-Host ("已导出 {0}/{1} 家；缺失：{2}" -f $loaded, $total, ($missing -join ', ')) -ForegroundColor Yellow
        if (-not ($CheckOnlyOnly -or $NoPromptInput)) {
            Write-Host '提示：重新运行  . .\scripts\export-keys.ps1 -Persist  可补录缺失 Key 并保存到用户级环境变量。' -ForegroundColor Yellow
        }
    }
}

Import-EirKeys -PersistKeys:$Persist -CheckOnlyOnly:$CheckOnly -NoPromptInput:$NoPrompt
