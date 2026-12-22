#!/usr/bin/env python3
"""Run the real-board AD131M04 ECO case on a throwaway copy of the local .eprj3 board.

Candidate B (default, formal batch ECO):
    "把 AD131M04 的 SPI 串阻 R9–R14 从 33Ω 统一调整为 22Ω；保护连接器 J5 及 SMA1–SMA4 的封装不被改动。"

Candidate A (smoke, single-resistor ECO):
    "把 AD131M04 的上拉电阻 R17 从 10kΩ 调整为 4.7kΩ；保护连接器 J5 及 SMA1–SMA4 的封装不被改动。"

Default board location (gitignored local conversion from <LOCAL_PCB_DIR>/AD131M04.epro2):
    .eir_tmp/real-boards/AD131M04

Pass --project <path> to override, --candidate a|b to switch spec/expected whitelist,
or --verify-only <artifact_dir> to validate existing artifacts offline.

Flow: snapshot (with blocks.yaml) -> plan (--spec) -> whitelist check ->
apply (transaction) -> verify --trace --out -> post-run whitelist & diff enforcement.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

CASE_DIR = Path(__file__).resolve().parent
ROOT = CASE_DIR.parents[1]
DEFAULT_BOARD = ROOT / ".eir_tmp" / "real-boards" / "AD131M04"
BLOCKS = CASE_DIR / "blocks.yaml"
REQUEST = CASE_DIR / "request.md"
SUITE = CASE_DIR / "tests.yaml"
PROTECTED_REFS = ["J5", "SMA1", "SMA2", "SMA3", "SMA4"]

CANDIDATES: dict[str, dict[str, Any]] = {
    "b": {
        "spec": CASE_DIR / "spec.json",
        "expected": CASE_DIR / "expected_changes.yaml",
        "changeset_id": "CS-REAL-AD131M04-R1",
        "label": "R9-R14: 33Ω -> 22Ω",
    },
    "a": {
        "spec": CASE_DIR / "spec-candidate-a.json",
        "expected": CASE_DIR / "expected_changes_a.yaml",
        "changeset_id": "CS-REAL-AD131M04-A1",
        "label": "R17: 10kΩ -> 4.7kΩ",
    },
}


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(ROOT), text=True, encoding="utf-8", errors="replace", capture_output=True)


def fail(message: str) -> int:
    print(f"REAL real-ad131m04      FAIL  {message}")
    return 1


def _norm_field(name: str) -> str:
    return name.strip().lower()


def _extract_op_changes(changeset: dict[str, Any]) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Extract (ref, field_lower, to_value) tuples from changeset operations."""
    extracted: list[tuple[str, str, str]] = []
    errors: list[str] = []
    for op in changeset.get("operations", []):
        if op.get("op") != "set_property":
            errors.append(f"unexpected op type: {op.get('op')} (seq={op.get('seq')})")
            continue
        ref = op.get("ref")
        props = op.get("properties") or {}
        if not ref or not props:
            errors.append(f"malformed set_property op seq={op.get('seq')}")
            continue
        for k, v in props.items():
            extracted.append((str(ref), _norm_field(str(k)), str(v)))
    return extracted, errors


def check_expected_plan(
    expected: dict[str, Any],
    before: dict[str, Any],
    changeset: dict[str, Any],
) -> list[str]:
    """Verify planned changeset matches expected_changes.yaml allowed_changes exactly."""
    errors: list[str] = []
    allowed_raw = expected.get("allowed_changes") or []
    allowed: list[tuple[str, str, str]] = []
    comp_by_ref = {c.get("ref"): c for c in before.get("components", []) if c.get("ref")}

    for item in allowed_raw:
        ref = str(item["ref"])
        field = _norm_field(str(item["field"]))
        want_from = item.get("from")
        want_to = str(item["to"])
        allowed.append((ref, field, want_to))
        if want_from is not None:
            comp = comp_by_ref.get(ref)
            if comp is None:
                errors.append(f"baseline missing allowed ref: {ref}")
            else:
                actual_from = str(comp.get(field, ""))
                if actual_from != str(want_from):
                    errors.append(f"baseline {ref}.{field}: expected {want_from!r}, got {actual_from!r}")

    actual, op_errors = _extract_op_changes(changeset)
    errors.extend(op_errors)

    if sorted(actual) != sorted(allowed):
        errors.append(f"changeset ops mismatch: expected {sorted(allowed)}, got {sorted(actual)}")
    return errors


def check_expected_outcome(
    expected: dict[str, Any],
    before: dict[str, Any],
    changeset: dict[str, Any],
    tx: dict[str, Any],
    report: dict[str, Any],
) -> list[str]:
    """Verify plan, tx, and verify report strictly match expected_changes.yaml."""
    errors = check_expected_plan(expected, before, changeset)

    if tx.get("state") != "COMMITTED":
        errors.append(f"tx.state expected COMMITTED, got {tx.get('state')}")
    if report.get("state") != "PASS":
        errors.append(f"report.state expected PASS, got {report.get('state')}")

    deltas = expected.get("expected_deltas") or {}
    diff = report.get("diff") or {}
    electrical = diff.get("electrical") or {}
    bom = electrical.get("bomDelta") or {}
    obj = diff.get("object") or {}
    obj_comps = obj.get("components") or {}
    obj_nets = obj.get("nets") or {}
    file_info = (diff.get("file") or {}).get("files") or {}

    for yaml_key, json_key in [
        ("bom_added", "add"),
        ("bom_removed", "remove"),
        ("bom_replaced", "replace"),
    ]:
        if yaml_key in deltas:
            got = bom.get(json_key)
            if got != deltas[yaml_key]:
                errors.append(f"bomDelta.{json_key}: expected {deltas[yaml_key]}, got {got}")

    changed_entries = obj_comps.get("changed") or []
    changed_refs = sorted(str(e.get("ref")) for e in changed_entries if e.get("ref"))
    allowed_refs = sorted({str(item["ref"]) for item in (expected.get("allowed_changes") or [])})
    if changed_refs != allowed_refs:
        errors.append(f"changed refs mismatch: expected {allowed_refs}, got {changed_refs}")
    if "components_changed" in deltas and len(changed_entries) != deltas["components_changed"]:
        errors.append(
            f"components_changed count: expected {deltas['components_changed']}, got {len(changed_entries)}"
        )

    for entry in changed_entries:
        ref = entry.get("ref")
        allowed_fields = sorted(
            {_norm_field(str(i["field"])) for i in (expected.get("allowed_changes") or []) if i["ref"] == ref}
        )
        actual_fields = sorted(_norm_field(str(f)) for f in (entry.get("fields") or []))
        if actual_fields != allowed_fields:
            errors.append(f"changed fields for {ref}: expected {allowed_fields}, got {actual_fields}")

    if "nets_added" in deltas and len(obj_nets.get("added") or []) != deltas["nets_added"]:
        errors.append(f"nets_added: expected {deltas['nets_added']}, got {len(obj_nets.get('added') or [])}")
    if "nets_removed" in deltas and len(obj_nets.get("removed") or []) != deltas["nets_removed"]:
        errors.append(f"nets_removed: expected {deltas['nets_removed']}, got {len(obj_nets.get('removed') or [])}")

    if "warnings" in deltas:
        prov_warnings = len((before.get("provenance") or {}).get("warnings") or [])
        degraded_count = len(report.get("degraded") or [])
        if prov_warnings != deltas["warnings"]:
            errors.append(f"snapshot warnings: expected {deltas['warnings']}, got {prov_warnings}")
        if degraded_count != deltas["warnings"]:
            errors.append(f"verify degraded count: expected {deltas['warnings']}, got {degraded_count}")

    unchanged_actual = set(file_info.get("unchanged") or [])
    mutated_actual = set(file_info.get("changed") or []) | set(file_info.get("added") or []) | set(file_info.get("removed") or [])
    for path in expected.get("unchanged_files") or []:
        if path in mutated_actual or path not in unchanged_actual:
            errors.append(f"unchanged_file violated: {path}")

    # expected_deltas: no unexpected component/net additions or removals.
    for added in obj_comps.get("added") or []:
        errors.append(f"unexpected added component: {added}")
    for removed in obj_comps.get("removed") or []:
        errors.append(f"unexpected removed component: {removed}")
    for added in obj_nets.get("added") or []:
        errors.append(f"unexpected added net: {added}")
    for removed in obj_nets.get("removed") or []:
        errors.append(f"unexpected removed net: {removed}")

    # protected_objects must be enforced by the changeset and unchanged after apply.
    wanted_protected = expected.get("protected_objects") or []
    if wanted_protected:
        sec = (report.get("sections") or {}).get("protected") or {}
        if sec.get("state") != "PASS":
            errors.append(f"protected section state: expected PASS, got {sec.get('state')!r}")
        enforced: set[str] = set()
        for res in sec.get("results") or []:
            if not isinstance(res, dict):
                continue
            obj = res.get("object") if isinstance(res.get("object"), dict) else {}
            ref = str(obj.get("ref") or "")
            if ref:
                enforced.add(ref)
            if res.get("state") != "PASS":
                errors.append(f"protected object {ref or '?'} changed or unreported (state={res.get('state')!r})")
        wanted = {str(o.get("ref")) for o in wanted_protected if isinstance(o, dict)}
        missing = sorted(wanted - enforced)
        if missing:
            errors.append(f"protected_objects not declared in changeset: {missing}")
        extra = sorted(enforced - wanted)
        if extra:
            errors.append(f"unexpected protected objects enforced: {extra}")

    return errors


def _load_expected(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default=str(DEFAULT_BOARD), help="local .eprj3 folder path for AD131M04")
    parser.add_argument("--candidate", choices=sorted(CANDIDATES), default="b", help="case candidate: a (smoke) or b (batch)")
    parser.add_argument("--spec", help="override spec.json path")
    parser.add_argument("--expected", help="override expected_changes*.yaml path")
    parser.add_argument("--changeset-id", help="override changeset id")
    parser.add_argument("--out", help="optional directory to copy artifacts into")
    parser.add_argument("--verify-only", help="validate existing artifact dir offline against expected_changes*.yaml")
    args = parser.parse_args()

    cand = CANDIDATES[args.candidate]
    spec_path = Path(args.spec).expanduser().resolve() if args.spec else cand["spec"]
    expected_path = Path(args.expected).expanduser().resolve() if args.expected else cand["expected"]
    changeset_id = args.changeset_id or cand["changeset_id"]
    expected = _load_expected(expected_path)

    if args.verify_only:
        art = Path(args.verify_only).expanduser().resolve()
        before = json.loads((art / "before.json").read_text(encoding="utf-8"))
        cs = json.loads((art / "changeset.json").read_text(encoding="utf-8"))
        tx = json.loads((art / "tx.json").read_text(encoding="utf-8"))
        report = json.loads((art / "verify" / "report.json").read_text(encoding="utf-8"))
        errors = check_expected_outcome(expected, before, cs, tx, report)
        if errors:
            return fail(f"expected_changes check failed: {'; '.join(errors)}")
        edited = ",".join(str(i["ref"]) for i in expected.get("allowed_changes", []))
        print(
            f"REAL real-ad131m04      PASS  mode=verify-only candidate={args.candidate} "
            f"edited={edited} expected_changes=MATCH tx={tx.get('state')} verify={report.get('state')}"
        )
        return 0

    src_board = Path(args.project).expanduser().resolve()
    if not src_board.exists():
        return fail(f"board not found: {src_board}")

    with tempfile.TemporaryDirectory(prefix="eir-ad131m04-") as tmp_name:
        tmp = Path(tmp_name)
        board = tmp / "AD131M04"
        shutil.copytree(src_board, board)
        before_json = tmp / "before.json"
        cs_json = tmp / "changeset.json"
        tx_json = tmp / "tx.json"
        verify_out = tmp / "verify-out"

        # 1. snapshot before (with blocks.yaml)
        print("[real-ad131m04] snapshot before ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "snapshot",
            "--project", str(board), "--blocks", str(BLOCKS), "--out", str(before_json),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("snapshot failed")
        before = json.loads(before_json.read_text(encoding="utf-8"))

        # 2. plan (explicit spec)
        print(f"[real-ad131m04] plan ({cand['label']}) ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "plan",
            "--snapshot", str(before_json),
            "--request-file", str(REQUEST),
            "--spec", str(spec_path),
            "--changeset-id", changeset_id,
            "--out", str(cs_json),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("plan failed")
        cs = json.loads(cs_json.read_text(encoding="utf-8"))

        # 2b. enforce expected_changes.yaml on planned changeset BEFORE apply
        plan_errors = check_expected_plan(expected, before, cs)
        if plan_errors:
            return fail(f"plan rejected by expected_changes: {'; '.join(plan_errors)}")

        # 3. apply (transaction on throwaway copy)
        print(f"[real-ad131m04] apply ({cand['label']}) ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "apply",
            "--project", str(board),
            "--changeset", str(cs_json),
            "--blocks", str(BLOCKS),
            "--suite", str(SUITE),
            "--out", str(tx_json),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("apply failed")
        tx = json.loads(tx_json.read_text(encoding="utf-8"))
        if tx.get("state") != "COMMITTED":
            return fail(f"unexpected tx state: {tx.get('state')}")

        # 4. verify --trace
        print("[real-ad131m04] verify --trace ...", file=sys.stderr, flush=True)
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
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("verify failed")
        report = json.loads((verify_out / "report.json").read_text(encoding="utf-8"))
        if report.get("state") != "PASS":
            return fail(f"unexpected verify state: {report.get('state')}")

        # 4b. enforce expected_changes.yaml on actual outcome
        outcome_errors = check_expected_outcome(expected, before, cs, tx, report)
        if outcome_errors:
            return fail(f"outcome rejected by expected_changes: {'; '.join(outcome_errors)}")

        # 5. copy artifacts if requested
        if args.out:
            out_dir = Path(args.out).expanduser().resolve()
            out_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(before_json, out_dir / "before.json")
            shutil.copy2(cs_json, out_dir / "changeset.json")
            shutil.copy2(tx_json, out_dir / "tx.json")
            if (out_dir / "verify").exists():
                shutil.rmtree(out_dir / "verify")
            shutil.copytree(verify_out, out_dir / "verify")

        edited = ",".join(str(i["ref"]) for i in expected.get("allowed_changes", []))
        print(
            f"REAL real-ad131m04      PASS  candidate={args.candidate} comps={len(before.get('components', []))} "
            f"edited={edited} protected={','.join(PROTECTED_REFS)} "
            f"expected_changes=MATCH tx={tx.get('state')} verify={report.get('state')}"
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
