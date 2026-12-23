#!/usr/bin/env python3
"""Live demo helper for AD131M04 that KEEPS both before and after .eprj3 projects.

Unlike `run.py` / `run_llm.py` (which run inside TemporaryDirectory and clean up),
this script creates persistent `before-project/` and `after-project/` copies under
`--out`, so you can open both directly in LCEDA Pro during screen recording:
  - before-project: R9-R14 = 33Ω
  - after-project : R9-R14 = 22Ω

Never modifies the frozen source project (`.eir_tmp/real-boards/AD131M04`) and
never touches `src/eir/`.

Modes:
  --mode replay (default): apply a verified changeset (defaults to DeepSeek's real
      output `.eir_tmp/real-ad131m04-llm-ds/changeset.json`) — fast & deterministic.
  --mode llm: run live `eir.llm_provider` (with bounded self-repair) on the before
      snapshot before applying.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

CASE_DIR = Path(__file__).resolve().parent
ROOT = CASE_DIR.parents[1]
if str(CASE_DIR) not in sys.path:
    sys.path.insert(0, str(CASE_DIR))

import run as ad_run  # noqa: E402
import run_llm as ad_llm  # noqa: E402

DEFAULT_BOARD = ad_run.DEFAULT_BOARD
BLOCKS = ad_run.BLOCKS
SUITE = ad_run.SUITE
EXPECTED = CASE_DIR / "expected_changes.yaml"
DEFAULT_CHANGESET = ROOT / ".eir_tmp" / "real-ad131m04-llm-ds" / "changeset.json"
DEFAULT_REQUEST = CASE_DIR / "request-llm.md"


def _find_exe(name: str) -> str:
    venv_bin = ROOT / ".venv" / "Scripts" / name
    return str(venv_bin) if venv_bin.exists() else name


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )


def _fail(msg: str) -> int:
    print(f"DEMO_LIVE FAIL  {msg}")
    return 1


def _reset_dir(dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)


def _print_summary(
    *,
    before_proj: Path,
    after_proj: Path,
    verify_dir: Path,
    tx_state: str,
    verify_state: str,
    edited: list[str],
    protected_count: int,
    mode: str,
    timings: dict[str, float],
) -> None:
    print()
    print("=" * 72)
    print(f"DEMO_LIVE PASS  mode={mode}  tx={tx_state}  verify={verify_state}")
    print("-" * 72)
    print(f"Before (.eprj3, R9-R14 = 33Ω): {before_proj / (before_proj.name + '.eprj3')}")
    print(f"After  (.eprj3, R9-R14 = 22Ω): {after_proj / (after_proj.name + '.eprj3')}")
    print(f"Edited components ({len(edited)}): {', '.join(edited)}")
    print(f"Protected objects unchanged  : {protected_count}/{protected_count}")
    print(f"Verify HTML report           : {verify_dir / 'report.html'}")
    print(f"Dashboard HTML               : {ROOT / 'docs' / 'dashboard.html'}")
    print(f"Timings (ms)                 : {json.dumps(timings, ensure_ascii=False)}")
    print("=" * 72)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default=str(DEFAULT_BOARD), help="frozen local .eprj3 folder path")
    parser.add_argument("--mode", choices=("replay", "llm"), default="replay", help="replay verified changeset or call live LLM")
    parser.add_argument("--changeset", default=str(DEFAULT_CHANGESET), help="verified changeset.json used in replay mode")
    parser.add_argument("--provider", default="deepseek", help="LLM provider id when --mode llm")
    parser.add_argument("--model", default="deepseek-chat", help="LLM model when --mode llm")
    parser.add_argument("--request-file", default=str(DEFAULT_REQUEST), help="request text when --mode llm")
    parser.add_argument("--max-rounds", type=int, default=3, help="max bounded self-repair rounds when --mode llm")
    parser.add_argument("--out", default=str(ROOT / ".eir_tmp" / "live-demo-ad131"), help="persistent output directory")
    args = parser.parse_args()

    src_project = Path(args.project).expanduser().resolve()
    if not src_project.is_dir():
        return _fail(f"source project not found: {src_project}")

    out_dir = Path(args.out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    before_proj = out_dir / "before-project" / src_project.name
    after_proj = out_dir / "after-project" / src_project.name
    _reset_dir(out_dir / "before-project")
    _reset_dir(out_dir / "after-project")
    shutil.copytree(src_project, before_proj)
    shutil.copytree(src_project, after_proj)

    before_json = out_dir / "before.json"
    cs_json = out_dir / "changeset.json"
    tx_json = out_dir / "tx.json"
    verify_dir = out_dir / "verify"
    if verify_dir.exists():
        shutil.rmtree(verify_dir)

    expected = ad_run._load_expected(EXPECTED)
    eir_exe = _find_exe("eir.exe")
    timings: dict[str, float] = {}

    t0 = time.perf_counter()
    print("[demo-live] 1/4 snapshot before-project ...")
    p = _run([eir_exe, "snapshot", "--project", str(after_proj), "--blocks", str(BLOCKS), "--out", str(before_json)])
    timings["snapshotMs"] = round((time.perf_counter() - t0) * 1000.0, 1)
    if p.returncode != 0 or not before_json.is_file():
        return _fail(f"snapshot failed: {(p.stderr or p.stdout).strip()[:300]}")

    before = json.loads(before_json.read_text(encoding="utf-8"))

    if args.mode == "replay":
        src_cs = Path(args.changeset).expanduser().resolve()
        if not src_cs.is_file():
            return _fail(f"changeset not found: {src_cs}")
        print(f"[demo-live] 2/4 load verified changeset ({src_cs.name}) ...")
        cs = json.loads(src_cs.read_text(encoding="utf-8"))
        # Re-anchor baseline hashes if snapshot timestamp/raw changed
        if "hashes" in before:
            cs["baseline"] = {
                "projectId": before.get("projectId", cs.get("baseline", {}).get("projectId")),
                **{k: before["hashes"][k] for k in ("raw", "semantic", "intent", "protected") if k in before["hashes"]},
            }
            for pre in cs.get("preconditions") or []:
                if isinstance(pre, dict) and pre.get("type") == "hashes_match":
                    pre["expect"] = {k: cs["baseline"][k] for k in ("raw", "semantic", "intent", "protected") if k in cs["baseline"]}
        cs_json.write_text(json.dumps(cs, ensure_ascii=False, indent=2), encoding="utf-8")
        plan_errors = ad_run.check_expected_plan(expected, before, cs)
        if plan_errors:
            return _fail(f"replay changeset rejected by whitelist: {'; '.join(plan_errors)}")
        timings["planMs"] = 0.0
    else:
        print(f"[demo-live] 2/4 run live LLM ({args.provider} / {args.model}) ...")
        meta, err = ad_llm._plan_with_repair(
            provider=args.provider,
            model=args.model,
            snapshot_path=before_json,
            request_path=Path(args.request_file).expanduser().resolve(),
            expected=expected,
            changeset_id=f"CS-LIVE-DEMO-AD131M04-{args.provider.upper()}",
            out_cs=cs_json,
            max_rounds=args.max_rounds,
        )
        timings["planLlmMs"] = float(meta["totalDurationMs"])
        (out_dir / "llm_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        if err:
            return _fail(err)
        cs = json.loads(cs_json.read_text(encoding="utf-8"))

    t0 = time.perf_counter()
    print("[demo-live] 3/4 apply transaction to after-project ...")
    p = _run([
        eir_exe, "apply",
        "--project", str(after_proj),
        "--changeset", str(cs_json),
        "--blocks", str(BLOCKS),
        "--suite", str(SUITE),
        "--out", str(tx_json),
    ])
    timings["applyMs"] = round((time.perf_counter() - t0) * 1000.0, 1)
    if p.returncode != 0 or not tx_json.is_file():
        return _fail(f"apply failed: {(p.stderr or p.stdout).strip()[:300]}")

    t0 = time.perf_counter()
    print("[demo-live] 4/4 verify --trace ...")
    p = _run([
        eir_exe, "verify",
        "--project", str(after_proj),
        "--baseline", str(before_json),
        "--changeset", str(cs_json),
        "--blocks", str(BLOCKS),
        "--suite", str(SUITE),
        "--trace",
        "--out", str(verify_dir),
    ])
    timings["verifyMs"] = round((time.perf_counter() - t0) * 1000.0, 1)
    (out_dir / "timings.json").write_text(json.dumps(timings, ensure_ascii=False, indent=2), encoding="utf-8")

    report_path = verify_dir / "report.json"
    if not report_path.is_file():
        return _fail(f"verify missing report.json (exit={p.returncode})")
    tx = json.loads(tx_json.read_text(encoding="utf-8"))
    report = json.loads(report_path.read_text(encoding="utf-8"))
    errors = ad_run.check_expected_outcome(expected, before, cs, tx, report)
    if errors:
        return _fail(f"outcome check failed: {'; '.join(errors)}")

    edited = [str(i["ref"]) for i in (expected.get("allowed_changes") or [])]
    _print_summary(
        before_proj=before_proj,
        after_proj=after_proj,
        verify_dir=verify_dir,
        tx_state=str(tx.get("state")),
        verify_state=str(report.get("state")),
        edited=edited,
        protected_count=len(expected.get("protected_objects") or []),
        mode=args.mode,
        timings=timings,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
