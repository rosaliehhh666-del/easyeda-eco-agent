#!/usr/bin/env bash
# Delta · 评委 60 秒零 Key 一键体验脚本（bash / Linux / macOS）
# 无需 API Key，无需安装或启动嘉立创EDA Pro。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ -x ".venv/bin/python" ]]; then
  PY=".venv/bin/python"
else
  PY="python3"
fi

echo "[1/3] 运行全量单元测试..."
"$PY" -m unittest discover -s tests

echo ""
echo "[2/3] 运行只读 ECO 复核原型（检出跨页漏改 C_SENSOR）..."
OUT="$ROOT/.eir_tmp/judge-demo-review"
set +e
"$PY" cases/change-review/run.py \
  --before cases/change-review/fixtures/before.json \
  --after cases/change-review/fixtures/missed-cross-page.json \
  --expected cases/change-review/fixtures/expected_changes.yaml \
  --out "$OUT"
RC=$?
set -e
echo "  (exit=$RC；预期非零表示成功检出跨页漏改 C_SENSOR，报告位于 $OUT)"

echo ""
echo "[3/3] 自包含交互式看板: $ROOT/docs/dashboard.html"
if [[ "${1:-}" != "--no-open" ]]; then
  if command -v open >/dev/null 2>&1; then
    open "$ROOT/docs/dashboard.html"
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$ROOT/docs/dashboard.html"
  fi
fi
echo "DONE"
