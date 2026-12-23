#!/usr/bin/env python3
"""Run the AD131M04 TP1 structural ECO on a disposable local project copy."""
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
BLOCKS = ROOT / "cases" / "real-ad131m04" / "blocks.yaml"
SUITE = ROOT / "cases" / "real-ad131m04" / "tests.yaml"
REQUEST = CASE_DIR / "request.md"
SPEC = CASE_DIR / "spec.json"
EXPECTED_PATH = CASE_DIR / "expected_changes.yaml"
CHANGES_ID = "CS-PCB-PROBE-TP1"
PROTECTED_REFS = {"J5", "SMA1", "SMA2", "SMA3", "SMA4", "U1", "X1", "L1"}


def _run(args: list[str], *, cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=str(cwd),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=os.environ.copy(),
    )


def _eir(*args: str) -> subprocess.CompletedProcess[str]:
    return _run([sys.executable, "-m", "eir", *args])


def _fail(message: str) -> int:
    print(f"REAL real-ad131m04-tp1 FAIL  {message}", file=sys.stderr)
    return 1


def _expected() -> dict[str, Any]:
    return yaml.safe_load(EXPECTED_PATH.read_text(encoding="utf-8")) or {}


def _plan_errors(changeset: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    allowed_ops = expected.get("allowed_operations", [])
    actual_ops = changeset.get("operations", [])
    component_rules = [op for op in allowed_ops if op.get("op") == "ensure_component"]
    connection_rules = [op for op in allowed_ops if op.get("op") == "ensure_connection"]
    components = [op for op in actual_ops if op.get("op") == "ensure_component"]
    connections = [op for op in actual_ops if op.get("op") == "ensure_connection"]
    if len(actual_ops) != len(allowed_ops) or len(components) != 1 or len(connections) != 1:
        errors.append(f"expected exactly one component add and one connection, got {actual_ops}")
    if len(component_rules) != 1 or len(connection_rules) != 1:
        errors.append("expected_changes.yaml must declare one allowed component add and one connection")

    if len(component_rules) == 1 and len(components) == 1:
        rule, op = component_rules[0], components[0]
        extra_fields = set(op) - {"seq", "op", "ref", "name", "libraryUuid", "device", "at", "properties"}
        if extra_fields:
            errors.append(f"ensure_component has non-whitelisted fields: {sorted(extra_fields)}")
        for key in ("ref", "name"):
            if op.get(key) != rule.get(key):
                errors.append(f"ensure_component.{key}: expected {rule.get(key)!r}, got {op.get(key)!r}")
        allowed_uuid, allowed_device = rule.get("accepted_libraryUuid"), rule.get("accepted_device")
        actual_uuid, actual_device = op.get("libraryUuid"), op.get("device")
        if (actual_uuid, actual_device) not in ((None, None), (allowed_uuid, allowed_device)):
            errors.append("ensure_component library identity is not one of the approved forms")
        properties = op.get("properties")
        if properties not in (None, rule.get("accepted_properties")):
            errors.append(f"ensure_component properties are not approved: {properties}")
        at = op.get("at")
        if not isinstance(at, list) or len(at) != 2 or not all(isinstance(v, (int, float)) for v in at):
            errors.append("ensure_component TP1 requires a numeric two-coordinate 'at' position")

    if len(connection_rules) == 1 and len(connections) == 1:
        rule, op = connection_rules[0], connections[0]
        extra_fields = set(op) - {"seq", "op", "from", "net"}
        if extra_fields:
            errors.append(f"ensure_connection has non-whitelisted fields: {sorted(extra_fields)}")
        if op.get("from") != rule.get("from") or op.get("net") != rule.get("net"):
            errors.append(f"ensure_connection must be TP1.1 -> 3.3V_A, got {op}")

    wanted_protected = sorted(PROTECTED_REFS)
    actual_protected = sorted(
        str(obj.get("ref"))
        for obj in changeset.get("protectedObjects", [])
        if isinstance(obj, dict) and obj.get("kind") == "footprint" and obj.get("ref")
    )
    if actual_protected != wanted_protected:
        errors.append(f"protectedObjects differ: expected={wanted_protected}, got={actual_protected}")

    wanted_updates = expected.get("block_updates", [])
    actual_updates = changeset.get("blockUpdates", [])
    if actual_updates != wanted_updates:
        errors.append(f"blockUpdates differ: expected={wanted_updates}, got={actual_updates}")
    return errors


def _snapshot_errors(after: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    component_expect = expected.get("expected_component") or {}
    tp_components = [c for c in after.get("components", []) if c.get("ref") == "TP1"]
    if len(tp_components) != 1:
        return [f"expected exactly one TP1 in after snapshot, got {len(tp_components)}"]
    component = tp_components[0]
    for key in ("manufacturerPart", "supplierPart", "footprintName"):
        if component.get(key) != component_expect.get(key):
            errors.append(f"TP1.{key}: expected {component_expect.get(key)!r}, got {component.get(key)!r}")
    pins = [p for p in after.get("pins", []) if p.get("ref") == "TP1"]
    if len(pins) != 1 or str(pins[0].get("number")) != str(component_expect.get("pin")):
        errors.append(f"TP1 expected one pin {component_expect.get('pin')}, got {pins}")
    elif pins[0].get("netLabel") != component_expect.get("net"):
        errors.append(f"TP1.1 expected net {component_expect.get('net')}, got {pins[0].get('netLabel')}")
    return errors


def _outcome_errors(
    before: dict[str, Any],
    changeset: dict[str, Any],
    tx: dict[str, Any],
    report: dict[str, Any],
    expected: dict[str, Any],
) -> list[str]:
    errors = _plan_errors(changeset, expected)
    if tx.get("state") != "COMMITTED":
        errors.append(f"tx.state expected COMMITTED, got {tx.get('state')!r}")
    if report.get("state") != "PASS":
        errors.append(f"verify.state expected PASS, got {report.get('state')!r}")

    sections = report.get("sections") or {}
    summary = report.get("summary") or {}
    if summary != {
        "intent": "PASS",
        "regression": "PASS",
        "global": "PASS",
        "protected": "PASS",
        "diff": "PASS",
        "trace": "PASS",
    }:
        errors.append(f"verify sections are not all PASS: {summary}")

    intent = (sections.get("intent") or {}).get("summary") or {}
    regression = (sections.get("regression") or {}).get("summary") or {}
    if intent.get("total") != 11 or intent.get("pass") != 11:
        errors.append(f"intent expected 11/11 PASS, got {intent}")
    if regression.get("total") != 5 or regression.get("pass") != 5:
        errors.append(f"regression expected 5/5 PASS, got {regression}")

    protected = (sections.get("protected") or {})
    protected_refs = sorted(
        str((result.get("object") or {}).get("ref"))
        for result in protected.get("results", [])
        if isinstance(result, dict) and isinstance(result.get("object"), dict)
    )
    if protected.get("state") != "PASS" or protected_refs != sorted(PROTECTED_REFS):
        errors.append(f"protected section mismatch: state={protected.get('state')}, refs={protected_refs}")

    diff = report.get("diff") or {}
    obj = diff.get("object") or {}
    comps = obj.get("components") or {}
    nets = obj.get("nets") or {}
    if sorted(comps.get("added") or []) != ["TP1"]:
        errors.append(f"expected only TP1 added, got {comps.get('added')}")
    for key in ("removed", "changed"):
        if comps.get(key) or []:
            errors.append(f"unexpected component {key}: {comps[key]}")
    net_added = nets.get("added") or []
    net_removed = nets.get("removed") or []
    if len(net_added) != 1 or len(net_removed) != 1:
        errors.append(f"expected one endpoint-identity update to 3.3V_A, got added={net_added}, removed={net_removed}")
    elif any(net.get("label") != "3.3V_A" for net in net_added + net_removed):
        errors.append(f"unexpected logical net identity changed: added={net_added}, removed={net_removed}")
    else:
        before_endpoints = set(net_removed[0].get("endpoints") or [])
        after_endpoints = set(net_added[0].get("endpoints") or [])
        if not before_endpoints.issubset(after_endpoints) or after_endpoints - before_endpoints != {"TP1.1"}:
            errors.append(
                f"3.3V_A endpoints changed beyond TP1.1: before={sorted(before_endpoints)}, after={sorted(after_endpoints)}"
            )
    bom = ((diff.get("electrical") or {}).get("bomDelta") or {})
    if any(bom.get(k) != v for k, v in {"add": 1, "remove": 0, "replace": 0}.items()):
        errors.append(f"expected BOM delta +1/-0/replace-0, got {bom}")

    files = ((diff.get("file") or {}).get("files") or {})
    unchanged = set(files.get("unchanged") or [])
    mutated = set(files.get("changed") or []) | set(files.get("added") or []) | set(files.get("removed") or [])
    for path in expected.get("unchanged_files", []):
        if path not in unchanged or path in mutated:
            errors.append(f"expected unchanged file violated: {path}")

    before_refs = {c.get("ref") for c in before.get("components", [])}
    if "TP1" in before_refs:
        errors.append("baseline already contains TP1; refusing to mislabel a no-op as an addition")
    return errors


def _call_provider(
    *,
    provider: str,
    model: str,
    snapshot_path: Path,
    diagnosis_path: Path,
    round_no: int,
    changeset_path: Path,
) -> subprocess.CompletedProcess[str]:
    return _run([
        sys.executable,
        "-m",
        "eir.llm_provider",
        "--provider",
        provider,
        "--model",
        model,
        "--snapshot",
        str(snapshot_path),
        "--request-file",
        str(REQUEST),
        "--diagnosis",
        str(diagnosis_path),
        "--round",
        str(round_no),
        "--changeset-id",
        CHANGES_ID,
        "--out",
        str(changeset_path),
    ])


def _make_model_plan(
    snapshot_path: Path,
    changeset_path: Path,
    *,
    provider: str,
    model: str,
    max_rounds: int,
    expected: dict[str, Any],
    artifacts_dir: Path,
) -> tuple[bool, str]:
    diagnosis: dict[str, Any] = {"round": 1, "failures": []}
    attempt_dir = artifacts_dir / "llm-attempts"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    meta: dict[str, Any] = {
        "schema": "real-case-llm-meta/v1",
        "case": "real-ad131m04-tp1",
        "provider": provider,
        "model": model,
        "usedSpec": False,
        "changesetId": CHANGES_ID,
        "planPassed": False,
        "rounds": [],
    }

    def save_meta() -> None:
        meta["roundsUsed"] = len(meta["rounds"])
        meta["timestamp"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        (artifacts_dir / "llm_meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    for round_no in range(1, max_rounds + 1):
        diagnosis_path = changeset_path.parent / f"diagnosis.round{round_no}.json"
        round_path = changeset_path.parent / f"changeset.round{round_no}.json"
        attempt_started = time.perf_counter()
        diagnosis_path.write_text(json.dumps(diagnosis, ensure_ascii=False, indent=2), encoding="utf-8")
        shutil.copy2(diagnosis_path, attempt_dir / diagnosis_path.name)
        proc = _call_provider(
            provider=provider,
            model=model,
            snapshot_path=snapshot_path,
            diagnosis_path=diagnosis_path,
            round_no=round_no,
            changeset_path=round_path,
        )
        attempt: dict[str, Any] = {
            "round": round_no,
            "exitCode": proc.returncode,
            "durationMs": round((time.perf_counter() - attempt_started) * 1000, 1),
        }
        if round_path.is_file():
            shutil.copy2(round_path, attempt_dir / round_path.name)
        stderr = (proc.stderr or "").strip()
        if "falling back to builtin" in stderr.lower() or "no api key configured" in stderr.lower():
            attempt["status"] = "FALLBACK_BLOCKED"
            meta["rounds"].append(attempt)
            save_meta()
            return False, "provider credentials are missing or the provider fell back; no changes were applied"
        if proc.returncode != 0 or not round_path.is_file():
            issue = (stderr or proc.stdout or f"provider exit {proc.returncode}")[:400]
            attempt["providerError"] = issue
            failures = [{"code": "E_CHANGESET_INVALID", "message": issue, "hint": "Return exactly the TP1 operations and protections in expected_changes.yaml."}]
            attempt["status"] = "PROVIDER_OR_SCHEMA_FAIL"
        else:
            try:
                candidate = json.loads(round_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                candidate = {}
                failures = [{"code": "E_CHANGESET_INVALID", "message": str(exc), "hint": "Return a valid changeset/v1 JSON document."}]
                attempt["status"] = "INVALID_JSON"
            else:
                issues = _plan_errors(candidate, expected)
                if not issues:
                    shutil.copy2(round_path, changeset_path)
                    attempt["status"] = "PASS"
                    meta["rounds"].append(attempt)
                    meta["planPassed"] = True
                    save_meta()
                    print(f"[real-model] plan accepted on round {round_no}")
                    return True, ""
                failures = [{
                    "code": "E_WHITELIST_MISMATCH",
                    "message": "; ".join(issues),
                    "hint": "Change only TP1: add it to ADC_CORE and connect TP1.1 to 3.3V_A. Preserve the exact protectedObjects whitelist.",
                }]
                attempt["status"] = "WHITELIST_FAIL"
                attempt["validationErrors"] = issues
        meta["rounds"].append(attempt)
        save_meta()
        diagnosis = {"round": round_no + 1, "failures": failures}
        print(f"[real-model] round {round_no} rejected by schema/whitelist; retrying within bound")
    return False, f"model did not produce an allowed plan within {max_rounds} rounds"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--planner", choices=("spec", "llm"), default="spec")
    parser.add_argument("--provider", default="deepseek")
    parser.add_argument("--model", default="deepseek-v4-pro")
    parser.add_argument("--max-rounds", type=int, default=3)
    parser.add_argument("--plan-only", action="store_true", help="stop after the real-model plan passes the whitelist")
    parser.add_argument("--project", default=str(ROOT / ".eir_tmp" / "real-boards" / "AD131M04"))
    parser.add_argument("--out", required=True, help="directory for run artifacts")
    args = parser.parse_args()
    if args.max_rounds < 1:
        return _fail("--max-rounds must be at least one")

    source = Path(args.project).expanduser().resolve()
    if not source.is_dir():
        return _fail(f"local project directory not found: {source}")
    out = Path(args.out).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    expected = _expected()

    with tempfile.TemporaryDirectory(prefix="eir-ad131m04-tp1-") as temp_dir:
        temp = Path(temp_dir)
        project = temp / "AD131M04"
        shutil.copytree(source, project)
        before_path = temp / "before.json"
        cs_path = temp / "changeset.json"
        tx_path = temp / "tx.json"
        verify_dir = temp / "verify"

        print("[case] snapshot ...")
        proc = _eir("snapshot", "--project", str(project), "--blocks", str(BLOCKS), "--out", str(before_path))
        if proc.returncode != 0:
            return _fail(f"snapshot failed: {(proc.stderr or proc.stdout).strip()[:300]}")
        before = json.loads(before_path.read_text(encoding="utf-8"))

        if args.planner == "spec":
            print("[case] plan from checked-in spec ...")
            proc = _eir(
                "plan",
                "--snapshot", str(before_path),
                "--request-file", str(REQUEST),
                "--spec", str(SPEC),
                "--changeset-id", CHANGES_ID,
                "--out", str(cs_path),
            )
            if proc.returncode != 0:
                return _fail(f"spec plan failed: {(proc.stderr or proc.stdout).strip()[:300]}")
        else:
            ok, reason = _make_model_plan(
                before_path,
                cs_path,
                provider=args.provider,
                model=args.model,
                max_rounds=args.max_rounds,
                expected=expected,
                artifacts_dir=out,
            )
            if not ok:
                return _fail(reason)

        changeset = json.loads(cs_path.read_text(encoding="utf-8"))
        errors = _plan_errors(changeset, expected)
        if errors:
            return _fail(f"pre-apply whitelist rejected the plan: {'; '.join(errors)}")
        if args.planner == "llm" and args.plan_only:
            shutil.copy2(before_path, out / "before.json")
            shutil.copy2(cs_path, out / "changeset.json")
            print(f"REAL real-ad131m04-tp1 PASS mode=plan-only provider={args.provider} model={args.model}")
            return 0

        print("[case] apply on disposable copy ...")
        proc = _eir(
            "apply",
            "--project", str(project),
            "--changeset", str(cs_path),
            "--blocks", str(BLOCKS),
            "--suite", str(SUITE),
            "--out", str(tx_path),
        )
        if tx_path.is_file():
            shutil.copy2(tx_path, out / "tx.json")
        if proc.returncode != 0 or not tx_path.is_file():
            return _fail(f"apply failed: {(proc.stderr or proc.stdout).strip()[:300]}")

        print("[case] verify --trace ...")
        proc = _eir(
            "verify",
            "--project", str(project),
            "--baseline", str(before_path),
            "--changeset", str(cs_path),
            "--blocks", str(BLOCKS),
            "--suite", str(SUITE),
            "--trace",
            "--out", str(verify_dir),
        )
        if proc.returncode != 0 or not (verify_dir / "report.json").is_file():
            return _fail(f"verify failed: {(proc.stderr or proc.stdout).strip()[:300]}")

        tx = json.loads(tx_path.read_text(encoding="utf-8"))
        report = json.loads((verify_dir / "report.json").read_text(encoding="utf-8"))
        errors = _outcome_errors(before, changeset, tx, report, expected)
        if errors:
            return _fail(f"post-apply evidence mismatch: {'; '.join(errors)}")

        after_path = temp / "after.json"
        proc = _eir("snapshot", "--project", str(project), "--blocks", str(BLOCKS), "--out", str(after_path))
        if proc.returncode != 0 or not after_path.is_file():
            return _fail(f"after snapshot failed: {(proc.stderr or proc.stdout).strip()[:300]}")
        after = json.loads(after_path.read_text(encoding="utf-8"))
        errors = _snapshot_errors(after, expected)
        if errors:
            return _fail(f"TP1 library identity/readback mismatch: {'; '.join(errors)}")

        shutil.copy2(before_path, out / "before.json")
        shutil.copy2(after_path, out / "after.json")
        shutil.copy2(cs_path, out / "changeset.json")
        shutil.copy2(tx_path, out / "tx.json")
        if (out / "verify").exists():
            shutil.rmtree(out / "verify")
        shutil.copytree(verify_dir, out / "verify")

    print(
        f"REAL real-ad131m04-tp1 PASS planner={args.planner} "
        "TP1->3.3V_A intent=11/11 regression=5/5 protected=8/8 "
        "tx=COMMITTED verify=PASS"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
