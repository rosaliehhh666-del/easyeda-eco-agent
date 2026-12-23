#!/usr/bin/env bash
# One-click regression for every scripted case (real lceda-pro client required).
# Usage:
#   bash cases/run-all.sh [--out BASE_DIR] [--with-matrix]
# Notes:
#   - every case runs on a throwaway copy; the repo baseline is never modified;
#   - full run takes roughly 20 minutes on the current client (headless open ~20-30 s);
#   - real-board cases (AD131M04 / POWER) run only when their local `.eprj3` exists under
#     `.eir_tmp/real-boards/`; otherwise they print SKIP (boards are not committed);
#   - `eir export`, `selftest` and real multi-model matrix are documented in README (`--with-matrix`
#     uses the offline reference provider; real model cells run via `eir matrix --providers <local>`).
set -uo pipefail
cd "$(dirname "$0")/.."

OUT=""
WITH_MATRIX=0
while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT="${2:-}"; shift 2 ;;
    --with-matrix) WITH_MATRIX=1; shift ;;
    *) echo "run-all: unknown argument: $1" >&2; exit 2 ;;
  esac
done
if [ -n "$OUT" ]; then mkdir -p "$OUT"; fi

status=0

# I — intent assertion fixture suite (offline, 6 types x positive/negative)
INTENT_JSON="${OUT:+$OUT/intent-suite.json}"
if [ -z "$INTENT_JSON" ]; then INTENT_JSON="$(mktemp)"; fi
if python -m eir intent test --suite cases/intent > "$INTENT_JSON"; then
  python - "$INTENT_JSON" <<'PY'
import json, sys
r = json.load(open(sys.argv[1], encoding="utf-8"))
s = r.get("summary", {})
print(f"I   intent-suite        {'PASS' if r.get('ok') else 'FAIL'}  fixtures={s.get('passed')}/{s.get('total')}  types={s.get('typesCovered')}/{s.get('typesRequired')}")
PY
else
  echo "I   intent-suite        FAIL"
  status=1
fi

step() {
  local outname="$1"; shift
  if [ -n "$OUT" ]; then
    mkdir -p "$OUT/$outname"
    if ! "$@" --out "$OUT/$outname"; then echo "[run-all] FAILED: $outname" >&2; status=1; fi
  else
    if ! "$@"; then echo "[run-all] FAILED: $outname" >&2; status=1; fi
  fi
}

step t1           python cases/t1-indicator/run.py
step t2           python cases/t2-remove-block/run.py
step t3           python cases/t3-power-resupply/run.py
step n1           python cases/n1-regression-neg/run.py
step e4           python cases/e4-no-converge/run.py
step g20-closure  python cases/g20-closure/run.py
step fault        python cases/fault/run.py
step anomalies    python cases/anomalies/run.py
step e2           python cases/e2-unresolvable/run.py
step golden       python cases/golden/run.py

# Real-board cases (optional: need locally converted boards under .eir_tmp/real-boards/)
if [ -d .eir_tmp/real-boards/AD131M04 ]; then
  step real-ad131m04 python cases/real-ad131m04/run.py --candidate b
else
  echo "RB  real-ad131m04      SKIP  (local board not found: .eir_tmp/real-boards/AD131M04)"
fi
if [ -d .eir_tmp/real-boards/POWER ]; then
  step real-power   python cases/real-power/run.py
else
  echo "RB  real-power         SKIP  (local board not found: .eir_tmp/real-boards/POWER)"
fi

if [ "$WITH_MATRIX" -eq 1 ]; then
  MATRIX_OUT="${OUT:+$OUT/matrix}"
  MATRIX_ARGS=(python -m eir matrix --cases cases --providers providers.yaml --record --min-providers 1)
  if [ -n "$MATRIX_OUT" ]; then MATRIX_ARGS+=(--out "$MATRIX_OUT"); fi
  if ! "${MATRIX_ARGS[@]}" > /dev/null; then
    echo "MX  matrix              FAIL"
    status=1
  else
    echo "MX  matrix              PASS  (offline reference provider; real model cells land in M4)"
  fi
fi

if [ "$status" -eq 0 ]; then
  echo "run-all                 PASS"
else
  echo "run-all                 FAIL"
fi
exit "$status"
