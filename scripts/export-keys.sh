# shellcheck shell=bash
# 一键把三家模型 Key（DeepSeek / 智谱 GLM / Moonshot Kimi）导出到当前 Git Bash 会话。
#
# 必须在当前 shell 里 `source`，变量才会留在当前会话：
#   source scripts/export-keys.sh              # 读取当前会话已有变量；缺失的隐藏输入
#   source scripts/export-keys.sh --persist    # 缺失的 Key 输入后同时保存到 Windows 用户级环境变量
#   source scripts/export-keys.sh --check      # 只检查/报告，不提示输入
#   source scripts/export-keys.sh --no-prompt  # 缺失也不提示（自动化/测试用）
#
# 说明：新打开的 Git Bash 会自动继承 Windows 用户级环境变量；本脚本读取当前进程里已有且格式有效的
# Key，缺失的用隐藏输入补录（也可先运行 PowerShell 版 export-keys.ps1 -Persist 持久化）。
# Key 值不会完整显示、不会写入任何文件；只打印来源、长度与掩码；占位符（如字面量 $env:...）会被忽略。

if (return 0 2>/dev/null); then :; else
  echo "[export-keys] 请用 source 运行：source scripts/export-keys.sh（直接执行无法改变父 shell 的环境变量）" >&2
fi

_eir_export_key_valid() {
  local v="$1"
  [ -n "$v" ] || return 1
  case "$v" in
    *'$'*|*[[:space:]]*) return 1 ;;
  esac
  return 0
}

_eir_export_mask() {
  local v="$1" n="${#1}"
  if [ "$n" -le 8 ]; then
    printf '%s (len=%s)' "$(printf '%*s' "$n" '' | tr ' ' '*')" "$n"
  else
    printf '%s******%s (len=%s)' "${v:0:3}" "${v:n-4}" "$n"
  fi
}

_eir_export_keys() {
  local persist=0 check=0 noprompt=0 a
  for a in "$@"; do
    case "$a" in
      --persist) persist=1 ;;
      --check) check=1 ;;
      --no-prompt) noprompt=1 ;;
      *) echo "[export-keys] 未知参数: $a" >&2; return 2 ;;
    esac
  done

  local defs=(
    "EIR_DEEPSEEK_API_KEY|DeepSeek"
    "EIR_GLM_API_KEY|Zhipu GLM"
    "EIR_MOONSHOT_API_KEY|Moonshot Kimi"
  )
  local loaded=0 missing=() item name label proc value source
  for item in "${defs[@]}"; do
    name="${item%%|*}"; label="${item#*|}"
    proc="${!name:-}"

    value=""; source=""
    if _eir_export_key_valid "$proc"; then
      value="$proc"; source="Process"
    elif [ -n "$proc" ]; then
      echo "[!!] $name 当前值格式异常（含 \$ 或空白，像未展开的占位符；len=${#proc}），已忽略"
    fi

    if [ -z "$value" ]; then
      if [ "$check" -eq 1 ] || [ "$noprompt" -eq 1 ] || [ ! -t 0 ]; then
        echo "[--] $name 缺失（$label）未导出"
        missing+=("$name")
        continue
      fi
      printf '[??] %s（%s）未找到。请粘贴 Key（隐藏输入，不回显；直接回车跳过）：' "$name" "$label"
      IFS= read -r -s value
      echo
      value="${value#"${value%%[![:space:]]*}"}"; value="${value%"${value##*[![:space:]]}"}"
      if ! _eir_export_key_valid "$value"; then
        echo "[--] $name 已跳过（空值或格式异常）"
        missing+=("$name")
        continue
      fi
      export "$name=$value"
      source="输入"
      if [ "$persist" -eq 1 ]; then
        if command -v setx.exe >/dev/null 2>&1; then
          setx.exe "$name" "$value" >/dev/null 2>&1 && source="输入+User" || echo "[!!] setx 写入失败，仅在本会话生效"
        else
          echo "[!!] 未找到 setx，仅在本会话生效"
        fi
      fi
    else
      export "$name=$value"
    fi
    echo "[OK] $(printf '%-22s' "$name") <- $(printf '%-9s' "$source") $(_eir_export_mask "$value")  [$label]"
    loaded=$((loaded + 1))
  done

  echo
  if [ "${#missing[@]}" -eq 0 ]; then
    echo "已导出 $loaded/${#defs[@]} 家 Key 到当前会话（子进程 uv/python 自动继承）。"
    echo "下一步（同一窗口）："
    echo "  uv run eir matrix --cases cases/ --providers providers.three.yaml --record --out .eir_tmp/matrix-kimi-three-20261224-r2 --min-providers 3"
  else
    echo "已导出 $loaded/${#defs[@]} 家；缺失：${missing[*]}"
    if [ "$check" -eq 0 ] && [ "$noprompt" -eq 0 ]; then
      echo "提示：重新运行  source scripts/export-keys.sh  可直接粘贴缺失 Key；加 --persist 可写入 Windows 用户级环境变量（新开终端自动继承）。"
    fi
  fi
}

_eir_export_keys "$@"
unset -f _eir_export_keys _eir_export_key_valid _eir_export_mask
