#!/usr/bin/env python3
"""Run POWER end-to-end with a REAL LLM provider (no spec.json).

Proves the real-LLM ECO workflow generalizes across a second real board
(multi-sheet power protection board POWER, target sheet Schematic1 / 输入保护):
  "把 POWER 输入保护页的三路防反接栅极下拉电阻 R29、R30、R31 从 100kΩ 统一调整为 47kΩ；
   保护输入连接器 DC1、U8 以及主功率器件 Q1–Q3、U2、U22 的封装不被改动。"

Uses engine error + field-hint-guided bounded self-repair (default max 3 rounds),
reuses `cases/real-power/run.py` whitelist/outcome checks (including allowing only
the known pre-existing cross-sheet net VBUS/F3.1), and never modifies `src/eir/`.

Usage:
    # Fast plan-only check using an existing baseline snapshot (no lceda-pro needed):
    .venv\\Scripts\\python.exe cases\\real-power\\run_llm.py --provider deepseek ^
        --model deepseek-chat --plan-only .eir_tmp\\real-power-out\\before.json ^
        --out .eir_tmp\\real-power-llm-ds

    # Full live run (snapshot -> real LLM -> whitelist -> apply -> verify --trace):
    .venv\\Scripts\\python.exe cases\\real-power\\run_llm.py --provider deepseek ^
        --model deepseek-chat --out .eir_tmp\\real-power-llm-ds
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

CASE_DIR = Path(__file__).resolve().parent
ROOT = CASE_DIR.parents[1]
if str(CASE_DIR) not in sys.path:
    sys.path.insert(0, str(CASE_DIR))

import run as power_run  # noqa: E402

DEFAULT_BOARD = power_run.DEFAULT_BOARD
BLOCKS = power_run.BLOCKS
REQUEST = power_run.REQUEST
EXPECTED = power_run.EXPECTED
SUITE = power_run.SUITE


def _run(cmd: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(ROOT),
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )


def _fail(label: str, message: str) -> int:
    print(f"REAL_LLM {label:<14} FAIL  {message}")
    return 1


def _find_exe(name: str) -> str:
    venv_bin = ROOT / ".venv" / "Scripts" / name
    return str(venv_bin) if venv_bin.exists() else name


def _call_llm_provider(
    *,
    provider: str,
    model: str | None,
    snapshot_path: Path,
    request_path: Path,
    diagnosis: dict[str, Any],
    round_num: int,
    changeset_id: str,
    out_cs: Path,
) -> tuple[dict[str, Any], subprocess.CompletedProcess[str]]:
    diag_path = out_cs.parent / f"diagnosis.round{round_num}.json"
    diag_path.write_text(json.dumps(diagnosis, ensure_ascii=False, indent=2), encoding="utf-8")
    py = _find_exe("python.exe")
    cmd = [
        py,
        "-m",
        "eir.llm_provider",
        "--provider",
        provider,
        "--snapshot",
        str(snapshot_path),
        "--request-file",
        str(request_path),
        "--diagnosis",
        str(diag_path),
        "--round",
        str(round_num),
        "--changeset-id",
        changeset_id,
        "--out",
        str(out_cs),
    ]
    if model:
        cmd.extend(["--model", model])

    env = os.environ.copy()
    t0 = time.perf_counter()
    proc = _run(cmd, env=env)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    stderr_txt = (proc.stderr or "").strip()
    meta: dict[str, Any] = {
        "round": round_num,
        "durationMs": elapsed_ms,
        "exitCode": proc.returncode,
        "stderrTail": stderr_txt[-500:] if (proc.returncode != 0 or "warning:" in stderr_txt.lower()) else "",
    }
    return meta, proc


def _check_provider_not_fallback(round_meta: dict[str, Any]) -> str | None:
    stderr = str(round_meta.get("stderrTail") or "")
    if "falling back to builtin" in stderr.lower() or "no api key configured" in stderr.lower():
        return f"provider fell back to builtin (missing key): {stderr}"
    return None


def _build_meta(
    provider: str,
    model: str | None,
    changeset_id: str,
    total_ms: float,
    rounds: list[dict[str, Any]],
    passed: bool,
) -> dict[str, Any]:
    return {
        "schema": "real-llm-run-meta/v1",
        "board": "POWER",
        "sheet": "Schematic1/输入保护",
        "provider": provider,
        "model": model or "(provider default)",
        "changesetId": changeset_id,
        "totalDurationMs": total_ms,
        "roundsUsed": len(rounds),
        "planPassed": passed,
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "usedSpec": False,
        "rounds": rounds,
    }


def _plan_with_repair(
    *,
    provider: str,
    model: str | None,
    snapshot_path: Path,
    request_path: Path,
    expected: dict[str, Any],
    changeset_id: str,
    out_cs: Path,
    max_rounds: int,
) -> tuple[dict[str, Any], str | None]:
    before = json.loads(snapshot_path.read_text(encoding="utf-8"))
    wanted_prot = sorted(str(o["ref"]) for o in (expected.get("protected_objects") or []) if isinstance(o, dict) and o.get("ref"))
    rounds: list[dict[str, Any]] = []
    diagnosis: dict[str, Any] = {"round": 1, "failures": []}
    total_ms = 0.0
    last_error = "unknown failure"

    for r in range(1, max_rounds + 1):
        round_cs = out_cs.parent / f"changeset.round{r}.json"
        if round_cs.exists():
            round_cs.unlink()
        print(f"[real-llm-power] round {r}/{max_rounds} ({provider}) ...")
        rmeta, proc = _call_llm_provider(
            provider=provider,
            model=model,
            snapshot_path=snapshot_path,
            request_path=request_path,
            diagnosis=diagnosis,
            round_num=r,
            changeset_id=changeset_id,
            out_cs=round_cs,
        )
        total_ms = round(total_ms + float(rmeta["durationMs"]), 1)
        fb_err = _check_provider_not_fallback(rmeta)
        if fb_err:
            rounds.append({**rmeta, "status": "FALLBACK_BLOCKED"})
            return _build_meta(provider, model, changeset_id, total_ms, rounds, False), fb_err

        if proc.returncode != 0 or not round_cs.is_file():
            err_msg = (proc.stderr or proc.stdout).strip()[:400]
            last_error = f"round {r} llm_provider exit={proc.returncode}: {err_msg}"
            rounds.append({**rmeta, "status": "SCHEMA_OR_CALL_FAIL", "error": err_msg})
            diagnosis = {
                "round": r + 1,
                "failures": [{
                    "code": "E_CHANGESET_INVALID",
                    "message": err_msg,
                    "hint": f'protectedObjects entries use {{"kind":"footprint","ref":"REF"}} (valid kinds do not include "component"). Only modify R29, R30, R31 value to 47kΩ, and protect {wanted_prot}.',
                }],
            }
            continue

        cs = json.loads(round_cs.read_text(encoding="utf-8"))
        plan_errors = power_run.check_plan(expected, before, cs)
        if plan_errors:
            err_msg = "; ".join(plan_errors)
            last_error = f"round {r} whitelist mismatch: {err_msg}"
            rounds.append({**rmeta, "status": "WHITELIST_FAIL", "error": err_msg})
            diagnosis = {
                "round": r + 1,
                "failures": [{
                    "code": "E_WHITELIST_MISMATCH",
                    "message": err_msg,
                    "hint": f"Edit only R29, R30, R31 value to 47kΩ and include protectedObjects footprint entries for {wanted_prot}.",
                }],
            }
            continue

        shutil.copy2(round_cs, out_cs)
        rounds.append({**rmeta, "status": "PASS", "opsCount": len(cs.get("operations") or [])})
        return _build_meta(provider, model, changeset_id, total_ms, rounds, True), None

    return _build_meta(provider, model, changeset_id, total_ms, rounds, False), last_error


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", default="deepseek", help="LLM provider id (deepseek, glm, siliconflow, generic)")
    parser.add_argument("--model", default=None, help="optional model override")
    parser.add_argument("--max-rounds", type=int, default=3, help="max bounded self-repair rounds (default 3)")
    parser.add_argument("--project", default=str(DEFAULT_BOARD), help="local .eprj3 folder path for POWER")
    parser.add_argument("--request-file", default=str(REQUEST), help="natural-language request file")
    parser.add_argument("--expected", default=str(EXPECTED), help="expected_changes.yaml whitelist path")
    parser.add_argument("--changeset-id", default=None, help="override changeset id")
    parser.add_argument("--plan-only", default=None, help="existing before.json snapshot; skip lceda-pro and only test LLM planning + whitelist")
    parser.add_argument("--out", required=True, help="output directory for artifacts")
    args = parser.parse_args()

    out_dir = Path(args.out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    request_path = Path(args.request_file).expanduser().resolve()
    expected_path = Path(args.expected).expanduser().resolve()
    expected = yaml.safe_load(expected_path.read_text(encoding="utf-8")) or {}
    changeset_id = args.changeset_id or f"CS-REAL-POWER-LLM-{args.provider.upper()}"
    label = f"power/{args.provider}"
    eir_exe = _find_exe("eir.exe")

    if args.plan_only:
        before_path = Path(args.plan_only).expanduser().resolve()
        if not before_path.is_file():
            return _fail(label, f"snapshot not found: {before_path}")
        shutil.copy2(before_path, out_dir / "before.json")
        cs_path = out_dir / "changeset.json"
        meta, err = _plan_with_repair(
            provider=args.provider,
            model=args.model,
            snapshot_path=before_path,
            request_path=request_path,
            expected=expected,
            changeset_id=changeset_id,
            out_cs=cs_path,
            max_rounds=args.max_rounds,
        )
        (out_dir / "llm_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        if err:
            return _fail(label, err)
        cs = json.loads(cs_path.read_text(encoding="utf-8"))
        print(
            f"REAL_LLM {label:<14} PASS  mode=plan-only rounds={meta['roundsUsed']} "
            f"ops={len(cs.get('operations') or [])} expected_changes=MATCH "
            f"totalDurationMs={meta['totalDurationMs']}"
        )
        return 0

    src_project = Path(args.project).expanduser().resolve()
    if not src_project.is_dir():
        return _fail(label, f"project dir not found: {src_project}")

    with tempfile.TemporaryDirectory(prefix="eir-power-llm-") as td:
        tmp = Path(td)
        work_project = tmp / src_project.name
        shutil.copytree(src_project, work_project)
        before_path = tmp / "before.json"
        cs_path = out_dir / "changeset.json"
        tx_path = tmp / "tx.json"
        verify_dir = tmp / "verify"

        timings: dict[str, float] = {}
        t = time.perf_counter()
        print("[real-llm-power] snapshot before ...")
        p = _run([eir_exe, "snapshot", "--project", str(work_project), "--blocks", str(BLOCKS), "--out", str(before_path)])
        timings["snapshotMs"] = round((time.perf_counter() - t) * 1000.0, 1)
        if p.returncode != 0 or not before_path.is_file():
            return _fail(label, f"snapshot failed: {(p.stderr or p.stdout).strip()[:300]}")
        shutil.copy2(before_path, out_dir / "before.json")

        meta, err = _plan_with_repair(
            provider=args.provider,
            model=args.model,
            snapshot_path=before_path,
            request_path=request_path,
            expected=expected,
            changeset_id=changeset_id,
            out_cs=cs_path,
            max_rounds=args.max_rounds,
        )
        timings["planLlmMs"] = float(meta["totalDurationMs"])
        (out_dir / "llm_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        if err:
            return _fail(label, err)

        before = json.loads(before_path.read_text(encoding="utf-8"))
        cs = json.loads(cs_path.read_text(encoding="utf-8"))

        t = time.perf_counter()
        print("[real-llm-power] apply ...")
        p = _run([
            eir_exe, "apply",
            "--project", str(work_project),
            "--changeset", str(cs_path),
            "--blocks", str(BLOCKS),
            "--suite", str(SUITE),
            "--out", str(tx_path),
        ])
        timings["applyMs"] = round((time.perf_counter() - t) * 1000.0, 1)
        if tx_path.is_file():
            shutil.copy2(tx_path, out_dir / "tx.json")
        if p.returncode != 0 or not tx_path.is_file():
            return _fail(label, f"apply failed: {(p.stderr or p.stdout).strip()[:300]}")

        t = time.perf_counter()
        print("[real-llm-power] verify --trace ...")
        p = _run([
            eir_exe, "verify",
            "--project", str(work_project),
            "--baseline", str(before_path),
            "--changeset", str(cs_path),
            "--blocks", str(BLOCKS),
            "--suite", str(SUITE),
            "--trace",
            "--out", str(verify_dir),
        ])
        timings["verifyMs"] = round((time.perf_counter() - t) * 1000.0, 1)
        if verify_dir.is_dir():
            dst_verify = out_dir / "verify"
            if dst_verify.exists():
                shutil.rmtree(dst_verify)
            shutil.copytree(verify_dir, dst_verify)
        (out_dir / "timings.json").write_text(json.dumps(timings, ensure_ascii=False, indent=2), encoding="utf-8")

        report_path = verify_dir / "report.json"
        if not report_path.is_file():
            return _fail(label, f"verify missing report.json (exit={p.returncode})")
        tx = json.loads(tx_path.read_text(encoding="utf-8"))
        report = json.loads(report_path.read_text(encoding="utf-8"))
        errors = power_run.check_outcome(expected, before, cs, tx, report)
        if errors:
            return _fail(label, f"expected_changes check failed: {'; '.join(errors)}")

        edited = ",".join(str(i["ref"]) for i in expected.get("allowed_changes", []))
        g_note = "PASS" if (report.get("summary") or {}).get("global") == "PASS" else "KNOWN_CROSS_SHEET(VBUS)"
        print(
            f"REAL_LLM {label:<14} PASS  provider={args.provider} rounds={meta['roundsUsed']} "
            f"comps={len(before.get('components', []))} edited={edited} "
            f"protected={len(expected.get('protected_objects', []))} expected_changes=MATCH "
            f"tx={tx.get('state')} verify=global={g_note} planLlmMs={timings['planLlmMs']}"
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
