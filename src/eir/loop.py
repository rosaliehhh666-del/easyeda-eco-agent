"""Bounded convergence controller and deterministic trajectory replay (docs/03 §6).

Hard rules:
- ``max_iters`` is caller-owned; every round is planned from the baseline snapshot
  and applied as a fresh transaction (never stacked on the previous round);
- a new round's failed-assertion count must strictly decrease;
- the same diagnosis signature in two consecutive rounds stops immediately;
- fix-round operations may only touch the failed assertion's dependency closure
  (plus the failing block / refs derived from evidence), else ``E_OUT_OF_CLOSURE``;
- before returning a non-converged result the project is restored to baseline.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from . import assertions, changeset, executor, planner, snapshot
from .adapter import AdapterError, resolve_project_index
from .errors import (
    E_BASELINE_DRIFT,
    E_CONCURRENT_MODIFICATION,
    E_INVALID_INPUT,
    E_MAX_ITERS,
    E_NOT_CONVERGING,
    E_OUT_OF_CLOSURE,
    E_POSTCONDITION_FAILED,
    E_ROLLBACK_FAILED,
    E_SIGNATURE_STUCK,
    EXIT_BLOCKED,
    EXIT_FAIL,
    EXIT_INVALID_INPUT,
    EXIT_OK,
    EXIT_ROLLBACK_FAILED,
    EirError,
)
from .snapshot import canonical_json, hash_canonical

PASSED = "PASSED"
NOT_CONVERGED = "NOT_CONVERGED"
INVALID = "INVALID"
FAILED = "FAILED"
ROLLBACK_FAILED = "ROLLBACK_FAILED"

_FIX_HINTS: dict[str, str] = {
    "current_limit": "在回路中串入限流元件（电阻），使 VIN 到 GND 的所有路径都经过电阻",
    "polarity": "调整 LED 极性，使阳极朝向电源侧",
    "base_resistor": "检查基极电阻是否串联在控制端与三极管基极之间",
    "flyback_diode": "检查续流二极管方向与位置",
    "input_cap": "补充输入去耦电容",
    "output_cap": "补充输出去耦电容",
    "no_reverse": "检查稳压器输入输出是否短路",
}


# ---------------------------------------------------------------------------
# diagnosis helpers
# ---------------------------------------------------------------------------


def _extract_failures(postconditions: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Flatten non-PASS postcondition results into structured failure entries."""
    failures: list[dict[str, Any]] = []
    for pc in postconditions or []:
        if not isinstance(pc, dict):
            continue
        ptype = pc.get("type")
        state = pc.get("state")
        if ptype == "intent_pass":
            evidence = pc.get("evidence") or {}
            for res in evidence.get("results") or []:
                if not isinstance(res, dict) or res.get("state") == assertions.PASS:
                    continue
                failures.append(
                    {
                        "kind": "intent",
                        "block": res.get("block"),
                        "require": res.get("require"),
                        "type": res.get("type"),
                        "state": res.get("state"),
                        "assertion": res.get("assertion"),
                        "evidence": res.get("evidence"),
                    }
                )
        elif ptype == "regression_pass":
            evidence = pc.get("evidence") or {}
            for test in evidence.get("tests_detail") or []:
                if not isinstance(test, dict) or test.get("state") == assertions.PASS:
                    continue
                failures.append(
                    {
                        "kind": "regression",
                        "test": test.get("id"),
                        "state": test.get("state"),
                        "checks": test.get("checks"),
                    }
                )
        elif state != assertions.PASS:
            failures.append(
                {
                    "kind": str(ptype),
                    "state": state,
                    "evidence": pc.get("evidence"),
                }
            )
    return failures


def _collect_refs_nets(obj: Any, refs: set[str], nets: set[str]) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key == "ref" and isinstance(value, str) and value:
                refs.add(value)
            elif key in ("entry_pin", "exit_pin") and isinstance(value, str) and "." in value:
                refs.add(value.split(".", 1)[0])
            elif key in ("endpoints", "path_refs") and isinstance(value, list):
                for item in value:
                    if isinstance(item, str):
                        if "." in item:
                            refs.add(item.split(".", 1)[0])
                    elif isinstance(item, list):
                        for sub in item:
                            if isinstance(sub, str) and "." in sub:
                                refs.add(sub.split(".", 1)[0])
            elif key in ("label", "netLabel") and isinstance(value, str) and value:
                nets.add(value)
            _collect_refs_nets(value, refs, nets)
    elif isinstance(obj, list):
        for item in obj:
            _collect_refs_nets(item, refs, nets)


def _failure_key(entry: dict[str, Any]) -> str:
    if entry.get("kind") == "intent":
        return f"{entry.get('block')}.{entry.get('require')}"
    if entry.get("kind") == "regression":
        return f"RG:{entry.get('test')}"
    return str(entry.get("kind"))


def _failure_signature(failures: list[dict[str, Any]]) -> str:
    material = sorted(
        [
            {
                "kind": f.get("kind"),
                "block": f.get("block"),
                "require": f.get("require"),
                "test": f.get("test"),
                "state": f.get("state"),
            }
            for f in failures
        ],
        key=canonical_json,
    )
    return hash_canonical(material)


def _failure_severity(entry: dict[str, Any]) -> str:
    state = entry.get("state")
    return "error" if state == assertions.FAIL else str(state or "error").lower()


def build_diagnosis(failures: list[dict[str, Any]], blocks_snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a structured, feed-forward diagnosis from failed assertions."""
    if not failures:
        return {}
    primary = failures[0]
    refs: set[str] = set()
    nets: set[str] = set()
    blocks: list[str] = []
    for entry in failures:
        _collect_refs_nets(entry.get("evidence"), refs, nets)
        if entry.get("kind") == "intent" and entry.get("block"):
            blocks.append(str(entry["block"]))
        pin = entry.get("pin")
        if isinstance(pin, str) and "." in pin:
            refs.add(pin.split(".", 1)[0])
    if isinstance(blocks_snapshot, dict):
        for block in blocks_snapshot.get("blocks") or []:
            if isinstance(block, dict) and block.get("id") in blocks:
                refs.update(str(m) for m in (block.get("members") or []))
    closure = {
        "blocks": sorted(set(blocks)),
        "refs": sorted(refs),
        "nets": sorted(nets),
    }
    rule = primary.get("require") or primary.get("test") or primary.get("kind")
    if primary.get("kind") == "intent":
        message = f"{primary.get('block')}.{primary.get('require')} failed ({primary.get('state')})"
        code = "INTENT_FAIL"
    elif primary.get("kind") == "regression":
        message = f"regression test {primary.get('test')} failed ({primary.get('state')})"
        code = "REGRESSION_FAIL"
    else:
        message = f"postcondition {primary.get('kind')} failed ({primary.get('state')})"
        code = "POSTCONDITION_FAIL"
    fix_hint = _FIX_HINTS.get(str(rule), "根据 evidence 仅修改失败断言依赖闭包内的对象，然后重新规划")
    return {
        "code": code,
        "rule": rule,
        "block": primary.get("block") or (closure["blocks"][0] if closure["blocks"] else None),
        "severity": _failure_severity(primary),
        "message": message,
        "evidence": primary.get("evidence"),
        "fix_hint": fix_hint,
        "closure": closure,
        "failures": failures,
        "failedCount": len(failures),
        "signature": _failure_signature(failures),
    }


# ---------------------------------------------------------------------------
# closure restriction
# ---------------------------------------------------------------------------


def check_closure(
    cs: dict[str, Any],
    baseline_snapshot: dict[str, Any],
    diagnosis: dict[str, Any],
) -> None:
    """Reject fix-round operations that touch objects outside the diagnosis closure."""
    closure = diagnosis.get("closure") if isinstance(diagnosis, dict) else None
    if not isinstance(closure, dict):
        return
    blocks = {str(b) for b in closure.get("blocks") or [] if b}
    refs = {str(r) for r in closure.get("refs") or [] if r}
    nets = {str(n) for n in closure.get("nets") or [] if n}
    if not blocks and not refs and not nets:
        return

    base_blocks = baseline_snapshot.get("blocks") or {}
    for block in base_blocks.get("blocks") or []:
        if isinstance(block, dict) and str(block.get("id")) in blocks:
            refs.update(str(m) for m in (block.get("members") or []))
    # New members explicitly assigned to a failing block are within closure.
    for upd in cs.get("blockUpdates") or []:
        if str(upd.get("block")) in blocks:
            refs.update(str(m) for m in upd.get("addMembers") or [])
            refs.difference_update(str(m) for m in upd.get("removeMembers") or [])

    violations: list[dict[str, Any]] = []
    for op in cs.get("operations") or []:
        kind = op.get("op")
        if kind == "ensure_component":
            if str(op.get("ref")) not in refs:
                violations.append({"seq": op.get("seq"), "op": kind, "ref": op.get("ref")})
        elif kind in ("remove_component", "set_property", "replace_component"):
            if str(op.get("ref")) not in refs:
                violations.append({"seq": op.get("seq"), "op": kind, "ref": op.get("ref")})
        elif kind == "ensure_connection":
            for field in ("from", "to"):
                value = op.get(field)
                if isinstance(value, str) and "." in value:
                    ref = value.split(".", 1)[0]
                    if ref not in refs:
                        violations.append({"seq": op.get("seq"), "op": kind, field: value, "ref": ref})
        elif kind == "disconnect_pin":
            value = op.get("pin")
            if isinstance(value, str) and "." in value:
                ref = value.split(".", 1)[0]
                if ref not in refs:
                    violations.append({"seq": op.get("seq"), "op": kind, "pin": value, "ref": ref})
        elif kind == "ensure_net_label":
            if nets and str(op.get("net")) not in nets:
                violations.append({"seq": op.get("seq"), "op": kind, "net": op.get("net")})
    if violations:
        raise EirError(
            E_OUT_OF_CLOSURE,
            "fix-round operations touch objects outside the failed assertion closure",
            exit_code=EXIT_INVALID_INPUT,
            detail={
                "violations": violations,
                "closure": {"blocks": sorted(blocks), "refs": sorted(refs), "nets": sorted(nets)},
            },
        )


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------


def _resolve_blocks_suite(blocks: str | None, suite: str | None) -> tuple[str | None, str | None]:
    if blocks is None and Path("cases/_baseline/blocks.yaml").is_file():
        blocks = "cases/_baseline/blocks.yaml"
    if suite is None and Path("cases/_baseline/tests.yaml").is_file():
        suite = "cases/_baseline/tests.yaml"
    return blocks, suite


def _summarize_transaction(tx: dict[str, Any]) -> dict[str, Any]:
    return {
        "hashes": tx.get("hashes"),
        "proofs": tx.get("proofs"),
        "diff": tx.get("diff"),
        "degraded": tx.get("degraded"),
        "postconditions": tx.get("postconditions"),
        "backup": tx.get("backup"),
    }


def _write_round_artifacts(out_dir: Path, round_record: dict[str, Any]) -> None:
    n = round_record["round"]
    (out_dir / f"round-{n}.changeset.json").write_text(
        json.dumps(round_record["changeset"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    result_view = {k: v for k, v in round_record.items() if k != "changeset"}
    (out_dir / f"round-{n}.result.json").write_text(
        json.dumps(result_view, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _exit_code_for_state(state: str, code: str | None) -> int:
    if state == PASSED:
        return EXIT_OK
    if state == ROLLBACK_FAILED:
        return EXIT_ROLLBACK_FAILED
    if state == INVALID:
        return EXIT_INVALID_INPUT
    return EXIT_FAIL


def run_loop(
    project: str | Path,
    request: str,
    *,
    blocks: str | None = None,
    suite: str | None = None,
    max_iters: int = 5,
    plan_fn: Callable[..., dict[str, Any]] | None = None,
    exe: str | None = None,
    out_dir: str | Path | None = None,
    backup_root: str | Path | None = None,
    capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the bounded plan -> apply -> observe -> diagnose loop.

    Returns a ``loop/v1`` report (with embedded ``trajectory/v1``).  The
    project is left in the converged state on PASSED, and restored to the
    baseline snapshot on every non-converged outcome (except concurrent
    modification / rollback failure, where restoring could overwrite a human
    edit or the backup is already the recovery path).
    """
    if not isinstance(max_iters, int) or isinstance(max_iters, bool) or max_iters < 1:
        raise EirError(E_INVALID_INPUT, "max_iters must be an integer >= 1", exit_code=EXIT_INVALID_INPUT)
    if not isinstance(request, str) or not request.strip():
        raise EirError(E_INVALID_INPUT, "loop request must be non-empty", exit_code=EXIT_INVALID_INPUT)
    try:
        index = resolve_project_index(project)
    except AdapterError as exc:
        raise EirError("E_PROJECT_NOT_FOUND", str(exc), exit_code=EXIT_INVALID_INPUT) from exc
    if index.suffix.lower() != ".eprj3":
        raise EirError(
            "E_UNSUPPORTED_PROJECT_MODE",
            f"only local folder .eprj3 projects are supported: {index}",
            exit_code=EXIT_BLOCKED,
        )
    project_root = index.parent
    blocks, suite = _resolve_blocks_suite(blocks, suite)

    try:
        base = snapshot.take_snapshot(project_root, blocks_path=blocks, exe=exe)
    except AdapterError as exc:
        raise EirError("E_SNAPSHOT_FAILED", f"baseline snapshot failed: {exc}", exit_code=EXIT_FAIL) from exc

    planner_fn = plan_fn or planner.plan_changeset
    tmp_root = Path(tempfile.mkdtemp(prefix="eir-loop-"))
    baseline_backup_dir = tmp_root / "baseline"
    executor.backup_project(project_root, baseline_backup_dir)
    baseline_hashes = dict(base["hashes"])
    baseline_raw = baseline_hashes["raw"]

    trajectory: dict[str, Any] = {
        "schema": "trajectory/v1",
        "request": request,
        "maxIters": max_iters,
        "blocksPath": blocks,
        "suitePath": suite,
        "baselineHashes": baseline_hashes,
        "baselineProjectId": (base.get("project") or {}).get("projectId"),
        "rounds": [],
        "final": {},
    }
    report: dict[str, Any] = {
        "schema": "loop/v1",
        "ok": False,
        "state": FAILED,
        "request": request,
        "maxIters": max_iters,
        "rounds": 0,
        "code": None,
        "notConverged": True,
        "project": base.get("project"),
        "baselineHashes": baseline_hashes,
        "lastDiagnosis": None,
        "blockedBy": [],
        "trajectory": trajectory,
    }

    diag: dict[str, Any] | None = None
    prev_count: int | None = None
    prev_sig: str | None = None
    prev_record: dict[str, Any] | None = None
    state = NOT_CONVERGED
    code: str | None = E_MAX_ITERS
    exit_code = EXIT_FAIL
    preserve_external = False
    dirty_possible = False

    try:
        for n in range(1, max_iters + 1):
            # ---- plan -----------------------------------------------------
            try:
                cs = planner_fn(
                    base,
                    request,
                    diagnosis=diag,
                    round_no=n,
                    changeset_id=f"CS-LOOP-R{n}",
                )
                changeset.validate(cs)
                changeset.check_preconditions(cs, base, capabilities=capabilities)
                if n > 1 and prev_record is not None:
                    check_closure(cs, base, prev_record["diagnosis"])
            except EirError as exc:
                record = {
                    "round": n,
                    "changesetId": None,
                    "changesetHash": None,
                    "changeset": None,
                    "inputDiagnosis": diag,
                    "outcome": {
                        "state": "INVALID",
                        "errorCode": exc.code,
                        "errorMessage": exc.message,
                        "detail": exc.detail,
                    },
                    "postconditions": [],
                    "failedAssertions": [],
                    "diagnosis": None,
                    "diagnosisHash": None,
                    "diagnosisSignature": None,
                }
                trajectory["rounds"].append(record)
                state = INVALID
                code = exc.code
                exit_code = exc.exit_code if exc.exit_code in (EXIT_BLOCKED, EXIT_INVALID_INPUT) else EXIT_INVALID_INPUT
                break

            cs_hash = planner.changeset_hash(cs)
            failures: list[dict[str, Any]] = []
            postconditions: list[dict[str, Any]] = []
            # ---- apply ----------------------------------------------------
            dirty_possible = True
            try:
                tx = executor.apply_transaction(
                    project_root,
                    cs,
                    exe=exe,
                    blocks_path=blocks,
                    suite_path=suite,
                    backup_root=backup_root,
                    capabilities=capabilities,
                )
                postconditions = tx.get("postconditions") or []
                failures = _extract_failures(postconditions)
                outcome = {
                    "state": "COMMITTED",
                    "errorCode": None,
                    "errorMessage": None,
                    "hashesAfter": tx.get("hashes", {}).get("after"),
                    "transaction": _summarize_transaction(tx),
                }
                record = {
                    "round": n,
                    "changesetId": cs["changesetId"],
                    "changesetHash": cs_hash,
                    "changeset": cs,
                    "inputDiagnosis": diag,
                    "outcome": outcome,
                    "postconditions": postconditions,
                    "failedAssertions": failures,
                    "diagnosis": None,
                    "diagnosisHash": None,
                    "diagnosisSignature": None,
                }
                trajectory["rounds"].append(record)
                if not failures:
                    state = PASSED
                    code = None
                    exit_code = EXIT_OK
                    break
                state = FAILED
                code = E_POSTCONDITION_FAILED
                exit_code = EXIT_FAIL
                break
            except EirError as exc:
                detail = exc.detail or {}
                if exc.code == E_ROLLBACK_FAILED:
                    record = {
                        "round": n,
                        "changesetId": cs["changesetId"],
                        "changesetHash": cs_hash,
                        "changeset": cs,
                        "inputDiagnosis": diag,
                        "outcome": {
                            "state": "ROLLBACK_FAILED",
                            "errorCode": exc.code,
                            "errorMessage": exc.message,
                            "detail": detail,
                        },
                        "postconditions": [],
                        "failedAssertions": [],
                        "diagnosis": None,
                        "diagnosisHash": None,
                        "diagnosisSignature": None,
                    }
                    trajectory["rounds"].append(record)
                    state = ROLLBACK_FAILED
                    code = exc.code
                    exit_code = EXIT_ROLLBACK_FAILED
                    preserve_external = True
                    break
                if exc.code == E_CONCURRENT_MODIFICATION:
                    record = {
                        "round": n,
                        "changesetId": cs["changesetId"],
                        "changesetHash": cs_hash,
                        "changeset": cs,
                        "inputDiagnosis": diag,
                        "outcome": {
                            "state": "CONCURRENT_MODIFICATION",
                            "errorCode": exc.code,
                            "errorMessage": exc.message,
                            "detail": detail,
                        },
                        "postconditions": [],
                        "failedAssertions": [],
                        "diagnosis": None,
                        "diagnosisHash": None,
                        "diagnosisSignature": None,
                    }
                    trajectory["rounds"].append(record)
                    state = FAILED
                    code = exc.code
                    exit_code = EXIT_FAIL
                    preserve_external = True
                    break
                if exc.code == E_POSTCONDITION_FAILED and isinstance(detail.get("postconditions"), list):
                    postconditions = detail["postconditions"]
                    failures = _extract_failures(postconditions)
                    record = {
                        "round": n,
                        "changesetId": cs["changesetId"],
                        "changesetHash": cs_hash,
                        "changeset": cs,
                        "inputDiagnosis": diag,
                        "outcome": {
                            "state": "ROLLED_BACK",
                            "errorCode": exc.code,
                            "errorMessage": exc.message,
                            "hashesAfter": None,
                            "postconditions": postconditions,
                            "restoredRawHash": detail.get("restoredRawHash"),
                            "backupDir": detail.get("backupDir"),
                        },
                        "postconditions": postconditions,
                        "failedAssertions": failures,
                        "diagnosis": None,
                        "diagnosisHash": None,
                        "diagnosisSignature": None,
                    }
                    trajectory["rounds"].append(record)
                else:
                    record = {
                        "round": n,
                        "changesetId": cs["changesetId"],
                        "changesetHash": cs_hash,
                        "changeset": cs,
                        "inputDiagnosis": diag,
                        "outcome": {
                            "state": "FAILED",
                            "errorCode": exc.code,
                            "errorMessage": exc.message,
                            "detail": detail,
                        },
                        "postconditions": detail.get("postconditions") or [],
                        "failedAssertions": [],
                        "diagnosis": None,
                        "diagnosisHash": None,
                        "diagnosisSignature": None,
                    }
                    trajectory["rounds"].append(record)
                    state = INVALID if exc.code in (
                        E_BASELINE_DRIFT,
                        "E_ORPHAN_COMPONENT",
                        "E_CHANGESET_INVALID",
                        "E_PRECONDITION_FAILED",
                        E_OUT_OF_CLOSURE,
                        E_INVALID_INPUT,
                    ) else FAILED
                    code = exc.code
                    exit_code = exc.exit_code if exc.exit_code in (EXIT_BLOCKED, EXIT_INVALID_INPUT) else EXIT_FAIL
                    if exc.code in (E_BASELINE_DRIFT, E_CONCURRENT_MODIFICATION):
                        preserve_external = True
                    break

            # ---- diagnose + stopping controls -----------------------------
            diag_now = build_diagnosis(failures, base.get("blocks"))
            sig = diag_now.get("signature")
            record["diagnosis"] = diag_now
            record["diagnosisHash"] = hash_canonical(diag_now)
            record["diagnosisSignature"] = sig
            trajectory["rounds"][-1] = record
            report["lastDiagnosis"] = diag_now

            if n > 1 and prev_count is not None:
                if sig == prev_sig:
                    state = NOT_CONVERGED
                    code = E_SIGNATURE_STUCK
                    exit_code = EXIT_FAIL
                    report["blockedBy"] = [_failure_key(f) for f in failures]
                    break
                if len(failures) >= prev_count:
                    state = NOT_CONVERGED
                    code = E_NOT_CONVERGING
                    exit_code = EXIT_FAIL
                    report["blockedBy"] = [_failure_key(f) for f in failures]
                    break
            prev_count = len(failures)
            prev_sig = sig
            diag = diag_now
            prev_record = record
        else:
            state = NOT_CONVERGED
            code = E_MAX_ITERS
            exit_code = EXIT_FAIL
            report["blockedBy"] = (
                [_failure_key(f) for f in trajectory["rounds"][-1].get("failedAssertions", [])]
                if trajectory["rounds"]
                else []
            )
    finally:
        # Restore baseline when we might have left partial state (never after
        # concurrent modification or rollback failure: those must preserve the
        # evidence / human edit and keep the executor backup).
        if state != PASSED and not preserve_external:
            did_restore = False
            try:
                if dirty_possible and snapshot.raw_hash(project_root) != baseline_raw:
                    executor.restore_project(project_root, baseline_backup_dir)
                    did_restore = True
            except Exception as exc:  # noqa: BLE001
                report["state"] = ROLLBACK_FAILED
                report["code"] = E_ROLLBACK_FAILED
                report["exitCode"] = EXIT_ROLLBACK_FAILED
                report["ok"] = False
                report["error"] = {
                    "code": E_ROLLBACK_FAILED,
                    "message": f"failed to restore baseline after loop: {exc}",
                }
                report["restored"] = {
                    "restored": True,
                    "rawHash": None,
                    "beforeRawHash": baseline_raw,
                    "equal": False,
                    "rollbackFailed": True,
                }
                report["rounds"] = len(trajectory["rounds"])
                report["notConverged"] = True
                trajectory["final"] = {"state": ROLLBACK_FAILED, "code": E_ROLLBACK_FAILED, "rounds": len(trajectory["rounds"])}
                report["trajectory"] = trajectory
                shutil.rmtree(tmp_root, ignore_errors=True)
                if out_dir:
                    out_path = Path(out_dir).expanduser()
                    out_path.mkdir(parents=True, exist_ok=True)
                    for rec in trajectory["rounds"]:
                        if rec.get("changeset") is not None:
                            _write_round_artifacts(out_path, rec)
                    (out_path / "trajectory.json").write_text(
                        json.dumps(trajectory, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                    )
                    (out_path / "report.json").write_text(
                        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                    )
                    report["outDir"] = str(out_path)
                return report
            try:
                final_raw = snapshot.raw_hash(project_root)
            except Exception:  # noqa: BLE001
                final_raw = None
            report["restored"] = {
                "restored": did_restore,
                "rawHash": final_raw,
                "beforeRawHash": baseline_raw,
                "equal": final_raw == baseline_raw,
            }
        elif state != PASSED and preserve_external:
            report["restored"] = {
                "restored": False,
                "rawHash": None,
                "beforeRawHash": baseline_raw,
                "equal": False,
                "preservedExternal": True,
            }
        else:
            try:
                final_raw = snapshot.raw_hash(project_root)
            except Exception:  # noqa: BLE001
                final_raw = None
            report["restored"] = {
                "restored": False,
                "rawHash": final_raw,
                "beforeRawHash": baseline_raw,
                "equal": final_raw == baseline_raw,
            }
        shutil.rmtree(tmp_root, ignore_errors=True)

    trajectory["final"] = {
        "state": state,
        "code": code,
        "rounds": len(trajectory["rounds"]),
    }
    report.update(
        {
            "ok": state == PASSED,
            "state": state,
            "code": code,
            "exitCode": exit_code,
            "rounds": len(trajectory["rounds"]),
            "notConverged": state != PASSED,
            "blockedBy": report.get("blockedBy") or [],
        }
    )
    if out_dir:
        out_path = Path(out_dir).expanduser()
        out_path.mkdir(parents=True, exist_ok=True)
        for record in trajectory["rounds"]:
            if record.get("changeset") is not None:
                _write_round_artifacts(out_path, record)
        (out_path / "trajectory.json").write_text(
            json.dumps(trajectory, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (out_path / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        report["outDir"] = str(out_path)
    return report


# ---------------------------------------------------------------------------
# replay
# ---------------------------------------------------------------------------


def load_trajectory(path: str | Path) -> dict[str, Any]:
    file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise EirError(E_INVALID_INPUT, f"trajectory file not found: {file_path}", exit_code=EXIT_INVALID_INPUT)
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise EirError(E_INVALID_INPUT, f"invalid trajectory JSON: {exc}", exit_code=EXIT_INVALID_INPUT) from exc
    if not isinstance(data, dict) or data.get("schema") != "trajectory/v1":
        raise EirError(E_INVALID_INPUT, "trajectory must be a trajectory/v1 JSON object", exit_code=EXIT_INVALID_INPUT)
    if not isinstance(data.get("rounds"), list) or not data["rounds"]:
        raise EirError(E_INVALID_INPUT, "trajectory has no rounds", exit_code=EXIT_INVALID_INPUT)
    return data


def replay_trajectory(
    project: str | Path,
    trajectory: dict[str, Any],
    *,
    blocks: str | None = None,
    suite: str | None = None,
    exe: str | None = None,
    backup_root: str | Path | None = None,
    capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Replay stored round changesets against a clean baseline project."""
    if trajectory.get("schema") != "trajectory/v1" or not isinstance(trajectory.get("rounds"), list) or not trajectory.get("rounds"):
        raise EirError(E_INVALID_INPUT, "invalid trajectory/v1 document", exit_code=EXIT_INVALID_INPUT)
    try:
        index = resolve_project_index(project)
    except AdapterError as exc:
        raise EirError("E_PROJECT_NOT_FOUND", str(exc), exit_code=EXIT_INVALID_INPUT) from exc
    if index.suffix.lower() != ".eprj3":
        raise EirError("E_UNSUPPORTED_PROJECT_MODE", f"only local folder .eprj3: {index}", exit_code=EXIT_BLOCKED)
    project_root = index.parent
    blocks_path = blocks if blocks is not None else trajectory.get("blocksPath")
    suite_path = suite if suite is not None else trajectory.get("suitePath")

    try:
        base = snapshot.take_snapshot(project_root, blocks_path=blocks_path, exe=exe)
    except AdapterError as exc:
        raise EirError("E_SNAPSHOT_FAILED", f"replay baseline snapshot failed: {exc}", exit_code=EXIT_FAIL) from exc
    expected_baseline = trajectory.get("baselineHashes") or {}
    if any(base["hashes"].get(k) != expected_baseline.get(k) for k in ("raw", "semantic", "intent", "protected")):
        raise EirError(
            E_BASELINE_DRIFT,
            "replay project does not match the trajectory baseline hashes",
            exit_code=EXIT_INVALID_INPUT,
            detail={"expected": expected_baseline, "actual": base["hashes"]},
        )

    tmp_root = Path(tempfile.mkdtemp(prefix="eir-replay-"))
    baseline_backup_dir = tmp_root / "baseline"
    executor.backup_project(project_root, baseline_backup_dir)
    results: list[dict[str, Any]] = []
    ok = True
    try:
        for idx, record in enumerate(trajectory["rounds"]):
            if idx > 0 and snapshot.raw_hash(project_root) != base["hashes"]["raw"]:
                executor.restore_project(project_root, baseline_backup_dir)
                time.sleep(1.0)
            stored_cs = record.get("changeset")
            stored_hash = record.get("changesetHash")
            expected_outcome = record.get("outcome") or {}
            cs_check = isinstance(stored_cs, dict) and planner.changeset_hash(stored_cs) == stored_hash
            entry: dict[str, Any] = {
                "round": record.get("round", idx + 1),
                "changesetHash": stored_hash,
                "changesetMatches": cs_check,
                "expected": {
                    "outcome": expected_outcome.get("state"),
                    "errorCode": expected_outcome.get("errorCode"),
                    "diagnosisHash": record.get("diagnosisHash"),
                },
                "actual": {},
                "ok": False,
            }
            if not cs_check:
                entry["actual"] = {"error": "stored changeset missing or hash mismatch"}
                results.append(entry)
                ok = False
                break
            actual_outcome: dict[str, Any]
            actual_postconditions: list[dict[str, Any]] = []
            try:
                tx = executor.apply_transaction(
                    project_root,
                    stored_cs,
                    exe=exe,
                    blocks_path=blocks_path,
                    suite_path=suite_path,
                    backup_root=backup_root,
                    capabilities=capabilities,
                )
                actual_postconditions = tx.get("postconditions") or []
                actual_outcome = {
                    "state": "COMMITTED",
                    "errorCode": None,
                    "diagnosisHash": None,
                    "hashesAfter": tx.get("hashes", {}).get("after"),
                    "postconditions": [(p.get("type"), p.get("state")) for p in actual_postconditions],
                }
            except EirError as exc:
                detail = exc.detail or {}
                if exc.code == E_POSTCONDITION_FAILED and isinstance(detail.get("postconditions"), list):
                    actual_postconditions = detail["postconditions"]
                    actual_failures = _extract_failures(actual_postconditions)
                    actual_diag = build_diagnosis(actual_failures, base.get("blocks"))
                    actual_outcome = {
                        "state": "ROLLED_BACK",
                        "errorCode": exc.code,
                        "diagnosisHash": hash_canonical(actual_diag),
                        "diagnosisSignature": actual_diag.get("signature"),
                    }
                else:
                    actual_outcome = {
                        "state": "FAILED",
                        "errorCode": exc.code,
                        "diagnosisHash": None,
                    }
            entry["actual"] = actual_outcome
            matches = actual_outcome["state"] == expected_outcome.get("state")
            if expected_outcome.get("state") == "ROLLED_BACK":
                matches = matches and actual_outcome.get("errorCode") == expected_outcome.get("errorCode")
                matches = matches and actual_outcome.get("diagnosisHash") == record.get("diagnosisHash")
            elif expected_outcome.get("state") == "COMMITTED":
                exp_hashes = expected_outcome.get("hashesAfter") or {}
                act_hashes = actual_outcome.get("hashesAfter") or {}
                semantic_match = all(
                    act_hashes.get(k) == exp_hashes.get(k)
                    for k in ("semantic", "intent", "protected")
                )
                raw_equal = act_hashes.get("raw") == exp_hashes.get("raw")
                exp_post = [
                    (p.get("type"), p.get("state"))
                    for p in ((expected_outcome.get("transaction") or {}).get("postconditions") or [])
                ]
                post_match = (not exp_post) or (actual_outcome.get("postconditions") == exp_post)
                entry["semanticMatches"] = semantic_match
                entry["rawHashEqual"] = raw_equal
                entry["postconditionsMatch"] = post_match
                matches = matches and semantic_match and post_match
            entry["ok"] = bool(matches)
            results.append(entry)
            if not matches:
                ok = False
                break
    finally:
        if not ok and snapshot.raw_hash(project_root) != base["hashes"]["raw"]:
            try:
                executor.restore_project(project_root, baseline_backup_dir)
            except Exception:
                pass
        shutil.rmtree(tmp_root, ignore_errors=True)

    return {
        "schema": "replay/v1",
        "ok": ok,
        "state": PASSED if ok else FAILED,
        "rounds": len(results),
        "results": results,
        "trajectory": {
            "request": trajectory.get("request"),
            "maxIters": trajectory.get("maxIters"),
            "final": trajectory.get("final"),
        },
    }
