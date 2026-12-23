#!/usr/bin/env python3
"""Run the real-board POWER ECO case on a throwaway copy of the local .eprj3 board.

Request: "把 POWER 输入保护页的三路防反接栅极下拉电阻 R29、R30、R31 从 100kΩ 统一调整为 47kΩ；
          保护输入连接器 DC1、U8 以及主功率器件 Q1–Q3、U2、U22 的封装不被改动。"

Default board location (gitignored local conversion from <LOCAL_PCB_DIR>/POWER.epro2):
    .eir_tmp/real-boards/POWER

Flow: snapshot -> plan (--spec) -> whitelist check -> apply -> verify --trace ->
post-run whitelist & unchanged-file enforcement.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

CASE_DIR = Path(__file__).resolve().parent
ROOT = CASE_DIR.parents[1]
DEFAULT_BOARD = ROOT / ".eir_tmp" / "real-boards" / "POWER"
BLOCKS = CASE_DIR / "blocks.yaml"
REQUEST = CASE_DIR / "request.md"
SPEC = CASE_DIR / "spec.json"
EXPECTED = CASE_DIR / "expected_changes.yaml"
SUITE = CASE_DIR / "tests.yaml"
CHANGESET_ID = "CS-REAL-POWER-R1"


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(ROOT), text=True, encoding="utf-8", errors="replace", capture_output=True)


def fail(message: str) -> int:
    print(f"REAL real-power         FAIL  {message}")
    return 1


def _norm(name: str) -> str:
    return name.strip().lower()


def check_plan(expected: dict[str, Any], before: dict[str, Any], changeset: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    comp_by_ref = {c.get("ref"): c for c in before.get("components", []) if c.get("ref")}
    allowed: list[tuple[str, str, str]] = []
    for item in expected.get("allowed_changes") or []:
        ref = str(item["ref"])
        field = _norm(str(item["field"]))
        want_from = item.get("from")
        want_to = str(item["to"])
        allowed.append((ref, field, want_to))
        if want_from is not None:
            comp = comp_by_ref.get(ref)
            if comp is None:
                errors.append(f"baseline missing ref: {ref}")
            elif str(comp.get(field, "")) != str(want_from):
                errors.append(f"baseline {ref}.{field}: expected {want_from!r}, got {comp.get(field)!r}")

    actual: list[tuple[str, str, str]] = []
    for op in changeset.get("operations", []):
        if op.get("op") != "set_property":
            errors.append(f"unexpected op: {op.get('op')}")
            continue
        for k, v in (op.get("properties") or {}).items():
            actual.append((str(op.get("ref")), _norm(str(k)), str(v)))
    if sorted(actual) != sorted(allowed):
        errors.append(f"ops mismatch: expected {sorted(allowed)}, got {sorted(actual)}")

    want_prot = sorted((str(p["kind"]), str(p["ref"])) for p in (expected.get("protected_objects") or []))
    got_prot = sorted((str(p["kind"]), str(p["ref"])) for p in (changeset.get("protectedObjects") or []))
    if got_prot != want_prot:
        errors.append(f"protectedObjects mismatch: expected {want_prot}, got {got_prot}")
    return errors


KNOWN_CROSS_SHEET_SINGLES = {("VBUS", ("F3.1",))}


def _check_verify_summary(report: dict[str, Any]) -> list[str]:
    """Allow only the known pre-existing cross-sheet net (VBUS/F3.1) in global single_endpoint_net."""
    errors: list[str] = []
    summary = report.get("summary") or {}
    for sec in ("intent", "regression", "protected", "diff", "trace"):
        if summary.get(sec) != "PASS":
            errors.append(f"section {sec} expected PASS, got {summary.get(sec)}")

    if summary.get("global") != "PASS":
        g_results = ((report.get("sections") or {}).get("global") or {}).get("results") or []
        for rule in g_results:
            r_name = rule.get("rule")
            r_state = rule.get("state")
            if r_state == "PASS":
                continue
            if r_name == "single_endpoint_net":
                singles = (rule.get("evidence") or {}).get("singles") or []
                unexpected = [
                    s for s in singles
                    if (s.get("label"), tuple(s.get("endpoints") or [])) not in KNOWN_CROSS_SHEET_SINGLES
                ]
                if unexpected:
                    errors.append(f"unexpected single_endpoint_net: {unexpected}")
            else:
                errors.append(f"global rule {r_name} failed: {r_state}")
    return errors


def check_outcome(
    expected: dict[str, Any],
    before: dict[str, Any],
    changeset: dict[str, Any],
    tx: dict[str, Any],
    report: dict[str, Any],
) -> list[str]:
    errors = check_plan(expected, before, changeset)
    if tx.get("state") != "COMMITTED":
        errors.append(f"tx.state={tx.get('state')}")
    errors.extend(_check_verify_summary(report))

    deltas = expected.get("expected_deltas") or {}
    diff = report.get("diff") or {}
    bom = (diff.get("electrical") or {}).get("bomDelta") or {}
    obj_comps = (diff.get("object") or {}).get("components") or {}
    obj_nets = (diff.get("object") or {}).get("nets") or {}
    files = (diff.get("file") or {}).get("files") or {}

    for yk, jk in [("bom_added", "add"), ("bom_removed", "remove"), ("bom_replaced", "replace")]:
        if yk in deltas and bom.get(jk) != deltas[yk]:
            errors.append(f"bomDelta.{jk}: expected {deltas[yk]}, got {bom.get(jk)}")

    changed_entries = obj_comps.get("changed") or []
    changed_refs = sorted(str(e.get("ref")) for e in changed_entries if e.get("ref"))
    allowed_refs = sorted({str(i["ref"]) for i in (expected.get("allowed_changes") or [])})
    if changed_refs != allowed_refs:
        errors.append(f"changed refs: expected {allowed_refs}, got {changed_refs}")
    if "nets_added" in deltas and len(obj_nets.get("added") or []) != deltas["nets_added"]:
        errors.append(f"nets_added: expected {deltas['nets_added']}, got {len(obj_nets.get('added') or [])}")
    if "nets_removed" in deltas and len(obj_nets.get("removed") or []) != deltas["nets_removed"]:
        errors.append(f"nets_removed: expected {deltas['nets_removed']}, got {len(obj_nets.get('removed') or [])}")

    unchanged_actual = set(files.get("unchanged") or [])
    mutated_actual = set(files.get("changed") or []) | set(files.get("added") or []) | set(files.get("removed") or [])
    for path in expected.get("unchanged_files") or []:
        if path in mutated_actual or path not in unchanged_actual:
            errors.append(f"unchanged_file violated: {path}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default=str(DEFAULT_BOARD), help="local .eprj3 folder path for POWER")
    parser.add_argument("--out", help="output directory (use .eir_tmp/real-power-out for dashboard)")
    args = parser.parse_args()

    src_board = Path(args.project).expanduser().resolve()
    if not src_board.is_dir():
        return fail(f"board not found: {src_board}")

    expected = yaml.safe_load(EXPECTED.read_text(encoding="utf-8")) or {}
    timings: dict[str, float] = {}

    with tempfile.TemporaryDirectory(prefix="eir-power-") as tmp_name:
        tmp = Path(tmp_name)
        board = tmp / "POWER"
        shutil.copytree(src_board, board)
        before_json = tmp / "before.json"
        cs_json = tmp / "changeset.json"
        tx_json = tmp / "tx.json"
        verify_out = tmp / "verify-out"

        t0 = time.perf_counter()
        print("[real-power] snapshot before ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "snapshot",
            "--project", str(board), "--blocks", str(BLOCKS), "--out", str(before_json),
        ])
        timings["snapshotMs"] = round((time.perf_counter() - t0) * 1000, 1)
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("snapshot failed")
        before = json.loads(before_json.read_text(encoding="utf-8"))

        t0 = time.perf_counter()
        print("[real-power] plan (R29-R31: 100kΩ -> 47kΩ) ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "plan",
            "--snapshot", str(before_json),
            "--request-file", str(REQUEST),
            "--spec", str(SPEC),
            "--changeset-id", CHANGESET_ID,
            "--out", str(cs_json),
        ])
        timings["planMs"] = round((time.perf_counter() - t0) * 1000, 1)
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("plan failed")
        cs = json.loads(cs_json.read_text(encoding="utf-8"))

        plan_errors = check_plan(expected, before, cs)
        if plan_errors:
            return fail(f"plan rejected by expected_changes: {'; '.join(plan_errors)}")

        t0 = time.perf_counter()
        print("[real-power] apply (R29-R31: 100kΩ -> 47kΩ) ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "apply",
            "--project", str(board),
            "--changeset", str(cs_json),
            "--blocks", str(BLOCKS),
            "--suite", str(SUITE),
            "--out", str(tx_json),
        ])
        timings["applyMs"] = round((time.perf_counter() - t0) * 1000, 1)
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("apply failed")
        tx = json.loads(tx_json.read_text(encoding="utf-8"))

        t0 = time.perf_counter()
        print("[real-power] verify --trace ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "verify",
            "--project", str(board),
            "--baseline", str(before_json),
            "--changeset", str(cs_json),
            "--blocks", str(BLOCKS),
            "--suite", str(SUITE),
            "--trace",
            "--out", str(verify_out),
        ])
        timings["verifyMs"] = round((time.perf_counter() - t0) * 1000, 1)
        report_file = verify_out / "report.json"
        if not report_file.is_file():
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail(f"verify produced no report (exit={proc.returncode})")
        report = json.loads(report_file.read_text(encoding="utf-8"))

        if args.out:
            out_dir = Path(args.out).expanduser().resolve()
            out_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(before_json, out_dir / "before.json")
            shutil.copy2(cs_json, out_dir / "changeset.json")
            shutil.copy2(tx_json, out_dir / "tx.json")
            (out_dir / "timings.json").write_text(json.dumps(timings, indent=2) + "\n", encoding="utf-8")
            if (out_dir / "verify").exists():
                shutil.rmtree(out_dir / "verify")
            shutil.copytree(verify_out, out_dir / "verify")

        outcome_errors = check_outcome(expected, before, cs, tx, report)
        if outcome_errors:
            return fail(f"outcome rejected: {'; '.join(outcome_errors)}")

        global_note = "global=PASS" if (report.get("summary") or {}).get("global") == "PASS" else "global=KNOWN_CROSS_SHEET(VBUS)"
        print(
            f"REAL real-power         PASS  comps={len(before.get('components', []))} "
            f"edited=R29,R30,R31 protected=7 expected_changes=MATCH tx={tx.get('state')} "
            f"verify={global_note}"
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
