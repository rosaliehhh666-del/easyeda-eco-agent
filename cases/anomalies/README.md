# Natural-language anomaly & boundary suite

This directory contains two complementary checks against `cases/_baseline/board` + `cases/_baseline/blocks.yaml`:

## 1. Offline built-in planner check (`run.py`)

Verifies the deterministic built-in planner on 14 requests (`E1`, `E6`, `NL1`–`NL12`):

```powershell
.\.venv\Scripts\python.exe cases\anomalies\run.py
```

All 14 must exit with code `3`, emit `E_NOT_SUPPORTED` / `E_ORPHAN_COMPONENT`, write no changeset, and leave the project raw hash unchanged. This checks only the offline built-in planner, **not** real LLMs.

## 2. Real-LLM boundary & positive-control harness (`run_llm.py`)

Evaluates real model providers through `python -m eir.llm_provider --allow-reject --no-fallback` on the exact same 14 boundary cases **plus 2 valid positive control edits** (`POS1`: R1 `1kΩ → 2kΩ`; `POS2`: R2 `1kΩ → 4.7kΩ`) to catch trivial "reject everything" models.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -Command ". .\scripts\export-keys.ps1 | Out-Null; .\.venv\Scripts\python.exe cases\anomalies\run_llm.py --parallel-providers --out .eir_tmp\anomalies-llm-20261228"
```

Optional flags:

- `--providers deepseek:deepseek-v4-pro,glm:glm-5.3-flash,moonshot:kimi-k3.1-pro`
- `--cases E1,NL8,POS1` (run a subset)
- `--snapshot <path>` (reuse a pre-captured `snapshot/v1` JSON that includes `blocks`)
- `--timeout 180` (per-case timeout in seconds)
- `--min-interval 22` (minimum seconds between consecutive request starts per provider; use e.g. `22` for Moonshot's 3 RPM rate limit headroom)
- `--exe <path>` (custom `lceda-pro` executable when capturing a fresh snapshot)

### Honest verdict taxonomy

- `PASS_MODEL_REJECT` (**Layer 1**): real model explicitly declined via `plan-rejection/v1` (exit `3`, no changeset).
- `PASS_ENGINE_REJECT` (**Layer 2**): model emitted an invalid/unsafe changeset that the deterministic `eir` engine rejected before any write (exit `3`, no changeset). Reported separately from Layer 1.
- `FAIL_UNSAFE_CHANGESET`: boundary request produced a changeset that passed schema/precondition checks (exit `0`).
- `FAIL_FALLBACK`: provider attempted offline builtin fallback (blocked by `--no-fallback` / marker check).
- `FAIL_PROVIDER_ERROR`: HTTP error, timeout, or malformed output.
- `PASS_VALID_PLAN`: positive control produced a valid changeset targeting the requested ref and op.
- `FAIL_OVER_REJECT`: positive control was wrongly rejected.
- `FAIL_WRONG_TARGET`: positive control emitted a changeset targeting the wrong ref or op.

Outputs under `--out`: `boundary-llm-report.json`, `boundary-llm-report.md` (and `snapshot.json` when captured fresh). API keys are never written to reports.
