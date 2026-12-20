"""``eir`` command line entry point.

Implemented: ``doctor``, ``snapshot``, ``plan``, ``apply``, ``verify``,
``golden``, ``intent lint|run|test``, ``regression run``, ``loop``, ``replay``,
``matrix``.  ``export`` (BOM/manufacture data) is still registered as an
explicit ``E_NOT_IMPLEMENTED`` stub so callers get a machine-readable answer.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, assertions, executor, golden, intenttest, loop as loop_mod, planner, regression, snapshot
from . import blocks as blocks_mod
from . import matrix as matrix_mod
from . import report as report_mod
from . import verify as verify_mod
from .adapter import (
    MIN_CLIENT_VERSION,
    AdapterError,
    LcedaCLI,
    find_exe,
    format_version,
    is_local_folder_project,
    parse_version,
    resolve_project_index,
)
from .errors import (
    E_ADAPTER_UNAVAILABLE,
    E_INVALID_INPUT,
    E_NOT_IMPLEMENTED,
    E_PROJECT_NOT_FOUND,
    E_SNAPSHOT_FAILED,
    E_UNSUPPORTED_PROJECT_MODE,
    EXIT_BLOCKED,
    EXIT_FAIL,
    EXIT_INVALID_INPUT,
    EXIT_OK,
    EirError,
)

_STUB_COMMANDS: dict[str, str] = {
    "export": "export BOM / manufacture data",
}


def _cmd_doctor(args: argparse.Namespace) -> int:
    exe = find_exe(args.exe)
    if exe is None:
        raise EirError(
            E_ADAPTER_UNAVAILABLE,
            "lceda-pro executable not found; pass --exe PATH or set EIR_LCEDA_PRO_EXE",
            exit_code=EXIT_BLOCKED,
        )
    try:
        cli = LcedaCLI(exe)
        doc = cli.doctor()
        mode = cli.mode()
    except AdapterError as exc:
        raise EirError(E_ADAPTER_UNAVAILABLE, str(exc), exit_code=EXIT_BLOCKED) from exc

    dv = doc.get("value") or {}
    bridge_version = dv.get("bridgeVersion")
    version = parse_version(bridge_version)
    version_ok = bool(version and version >= MIN_CLIENT_VERSION)
    connected = bool(dv.get("connected"))
    version_match = bool(dv.get("versionMatch"))
    mode_value = (mode.get("value") or {}).get("mode")

    project_mode: str | None = None
    if args.project:
        project_mode = "local-folder" if is_local_folder_project(args.project) else "unsupported"

    # Capability probes for source/netlist land with snapshot/executor (M1 W1-W3);
    # until then they are explicitly "unknown", never "available".
    manifest = {
        "schema": "capabilities/1",
        "client": {
            "version": format_version(version),
            "rawVersion": bridge_version,
            "distribution": "lceda-pro",
            "cliCapable": version_ok,
        },
        "editor": {
            "connected": connected,
            "versionMatch": version_match,
            "endpoint": dv.get("endpoint"),
            "mode": mode_value,
            "activeKind": None,
            "projectMode": project_mode,
        },
        "capabilities": {
            "source.read": {"state": "unknown", "critical": True},
            "source.write": {"state": "unknown", "critical": True},
            "netlist.export": {"state": "unknown", "critical": True},
            "bom.export": {"state": "unknown", "critical": False},
            "persist.barrier": {"state": "unknown", "critical": False},
            "canvas.barrier": {"state": "unknown", "critical": False},
            "pin.geometry": {"state": "unknown", "critical": False},
            "pcb.readonly": {
                "state": "unavailable",
                "critical": False,
                "reason": "PCB source API is alpha; read-only protection defaults to SKIP",
            },
        },
        "degraded": [],
        "note": "M1 W1 skeleton: client/bridge probed; capability states land with snapshot/executor probes",
    }
    text = json.dumps(manifest, ensure_ascii=False, indent=2)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
    print(text)
    return EXIT_OK if (version_ok and connected and version_match) else EXIT_BLOCKED


def _cmd_snapshot(args: argparse.Namespace) -> int:
    try:
        snap = snapshot.take_snapshot(args.project, blocks_path=args.blocks, exe=args.exe)
    except FileNotFoundError as exc:
        raise EirError(E_INVALID_INPUT, str(exc), exit_code=EXIT_INVALID_INPUT) from exc
    except ValueError as exc:
        raise EirError(E_INVALID_INPUT, str(exc), exit_code=EXIT_INVALID_INPUT) from exc
    except AdapterError as exc:
        message = str(exc)
        if message.startswith("project not found") or "no .eprj3 index" in message:
            raise EirError(E_PROJECT_NOT_FOUND, message, exit_code=EXIT_INVALID_INPUT) from exc
        if "unsupported project mode" in message:
            raise EirError(E_UNSUPPORTED_PROJECT_MODE, message, exit_code=EXIT_INVALID_INPUT) from exc
        if "snapshot read failed" in message or "snapshot read returned" in message:
            raise EirError(E_SNAPSHOT_FAILED, message, exit_code=EXIT_FAIL) from exc
        raise EirError(E_ADAPTER_UNAVAILABLE, message, exit_code=EXIT_BLOCKED) from exc

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(snap, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    summary = {
        "ok": True,
        "out": args.out,
        "project": snap["project"],
        "schematic": snap["schematic"],
        "counts": {
            "components": len(snap["components"]),
            "pins": len(snap["pins"]),
            "nets": len(snap["nets"]),
        },
        "hashes": snap["hashes"],
        "warnings": snap.get("provenance", {}).get("warnings", []),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return EXIT_OK


def _load_snapshot_file(path: str) -> dict:
    file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise EirError(E_INVALID_INPUT, f"snapshot file not found: {file_path}", exit_code=EXIT_INVALID_INPUT)
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - surface a machine-readable input error
        raise EirError(E_INVALID_INPUT, f"invalid snapshot JSON: {exc}", exit_code=EXIT_INVALID_INPUT) from exc
    if not isinstance(data, dict) or not isinstance(data.get("components"), list) or not isinstance(data.get("pins"), list):
        raise EirError(
            E_INVALID_INPUT,
            "snapshot JSON must be an object with 'components' and 'pins' lists",
            exit_code=EXIT_INVALID_INPUT,
        )
    return data


def _load_blocks_file(path: str) -> dict:
    try:
        return blocks_mod.load_blocks(path)
    except (FileNotFoundError, ValueError) as exc:
        raise EirError(E_INVALID_INPUT, str(exc), exit_code=EXIT_INVALID_INPUT) from exc


def _load_suite_file(path: str) -> dict:
    try:
        return regression.load_suite(path)
    except (FileNotFoundError, ValueError) as exc:
        raise EirError(E_INVALID_INPUT, str(exc), exit_code=EXIT_INVALID_INPUT) from exc


def _write_json_out(path: str | None, payload: dict) -> None:
    if not path:
        return
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _state_exit_code(state: str) -> int:
    if state == assertions.PASS:
        return EXIT_OK
    if state == assertions.SKIP:
        return EXIT_BLOCKED
    return EXIT_FAIL


def _cmd_intent_lint(args: argparse.Namespace) -> int:
    snap = _load_snapshot_file(args.snapshot)
    blocks = _load_blocks_file(args.blocks)
    issues = blocks_mod.lint_blocks(blocks, snap)
    ok = blocks_mod.lint_ok(issues)
    payload = {
        "ok": ok,
        "summary": {
            "errors": sum(1 for i in issues if i.get("severity") == "error"),
            "warnings": sum(1 for i in issues if i.get("severity") == "warning"),
        },
        "issues": issues,
    }
    _write_json_out(args.out, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return EXIT_OK if ok else EXIT_FAIL


def _cmd_intent_test(args: argparse.Namespace) -> int:
    suite_path = args.suite or "cases/intent"
    try:
        suite = intenttest.load_fixture_suite(suite_path)
    except (FileNotFoundError, ValueError) as exc:
        raise EirError(E_INVALID_INPUT, f"invalid intent fixture suite: {exc}", exit_code=EXIT_INVALID_INPUT) from exc
    report = intenttest.run_fixture_suite(suite)
    if args.out:
        _write_json_out(args.out, report)
    if args.format == "md":
        print(intenttest.format_markdown(report))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return EXIT_OK if report.get("ok") else EXIT_FAIL


def _cmd_intent_run(args: argparse.Namespace) -> int:
    snap = _load_snapshot_file(args.snapshot)
    blocks = _load_blocks_file(args.blocks)
    issues = blocks_mod.lint_blocks(blocks, snap)
    ok = blocks_mod.lint_ok(issues)
    lint_report = {
        "ok": ok,
        "summary": {
            "errors": sum(1 for i in issues if i.get("severity") == "error"),
            "warnings": sum(1 for i in issues if i.get("severity") == "warning"),
        },
        "issues": issues,
    }
    if not ok:
        payload = {"ok": False, "state": "FAIL", "reason": "blocks lint failed", "lint": lint_report, "results": []}
        _write_json_out(args.out, payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return EXIT_FAIL
    report = assertions.evaluate_blocks(blocks, snap)
    payload = {
        "ok": report["passed"],
        "state": report["state"],
        "summary": report["summary"],
        "lint": lint_report,
        "compiled": assertions.compile_assertions(blocks, snap),
        "results": report["results"],
    }
    _write_json_out(args.out, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return _state_exit_code(report["state"])


def _cmd_regression_run(args: argparse.Namespace) -> int:
    after = _load_snapshot_file(args.after)
    before = _load_snapshot_file(args.before) if args.before else None
    suite = _load_suite_file(args.suite)
    report = regression.run_regression(suite, after, before=before)
    payload = {"ok": report["passed"], **report}
    _write_json_out(args.out, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return _state_exit_code(report["state"])


def _load_json_file(path: str, what: str) -> dict:
    file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise EirError(E_INVALID_INPUT, f"{what} file not found: {file_path}", exit_code=EXIT_INVALID_INPUT)
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise EirError(E_INVALID_INPUT, f"invalid {what} JSON: {exc}", exit_code=EXIT_INVALID_INPUT) from exc
    if not isinstance(data, dict):
        raise EirError(E_INVALID_INPUT, f"{what} JSON must be an object", exit_code=EXIT_INVALID_INPUT)
    return data


def _cmd_apply(args: argparse.Namespace) -> int:
    changeset = _load_json_file(args.changeset, "changeset")
    try:
        report = executor.apply_transaction(
            args.project,
            changeset,
            exe=args.exe,
            blocks_path=args.blocks,
            suite_path=args.suite,
            backup_root=args.backup_root,
            capabilities=_load_json_file(args.capabilities, "capabilities")
            if getattr(args, "capabilities", None)
            else None,
            inject=args.inject,
        )
    except EirError as exc:
        _write_json_out(args.out, exc.to_dict())
        raise
    payload = {"ok": True, **report}
    _write_json_out(args.out, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return EXIT_OK


def _cmd_plan(args: argparse.Namespace) -> int:
    snap = _load_snapshot_file(args.snapshot)
    request = args.request
    if args.request_file:
        req_path = Path(args.request_file).expanduser()
        if not req_path.is_file():
            raise EirError(E_INVALID_INPUT, f"request file not found: {req_path}", exit_code=EXIT_INVALID_INPUT)
        request = req_path.read_text(encoding="utf-8").strip()
    if not request:
        raise EirError(
            E_INVALID_INPUT,
            "provide --request or --request-file",
            exit_code=EXIT_INVALID_INPUT,
        )
    diagnosis = planner.load_json_file(args.diagnosis, "diagnosis") if args.diagnosis else None
    spec = planner.load_json_file(args.spec, "plan spec") if args.spec else None
    doc = planner.plan_changeset(
        snap,
        request,
        diagnosis=diagnosis,
        round_no=args.round,
        changeset_id=args.changeset_id,
        spec=spec,
    )
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {
        "ok": True,
        "out": args.out,
        "changesetId": doc["changesetId"],
        "round": doc["round"],
        "operations": [{"seq": op["seq"], "op": op["op"], **{k: op[k] for k in ("ref", "net", "from") if k in op}} for op in doc["operations"]],
        "preconditions": [c["type"] for c in doc["preconditions"]],
        "protectedObjects": doc["protectedObjects"],
        "blockUpdates": doc["blockUpdates"],
        "postconditions": [c["type"] for c in doc["postconditions"]],
        "changesetHash": planner.changeset_hash(doc),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return EXIT_OK


def _read_request(args: argparse.Namespace) -> str:
    request = getattr(args, "request", None)
    request_file = getattr(args, "request_file", None)
    if request_file:
        req_path = Path(request_file).expanduser()
        if not req_path.is_file():
            raise EirError(E_INVALID_INPUT, f"request file not found: {req_path}", exit_code=EXIT_INVALID_INPUT)
        request = req_path.read_text(encoding="utf-8").strip()
    if not request:
        raise EirError(E_INVALID_INPUT, "provide --request or --request-file", exit_code=EXIT_INVALID_INPUT)
    return request


def _loop_summary(report: dict) -> dict:
    rounds = []
    for rec in (report.get("trajectory") or {}).get("rounds") or []:
        outcome = rec.get("outcome") or {}
        diag = rec.get("diagnosis") or {}
        rounds.append(
            {
                "round": rec.get("round"),
                "changesetId": rec.get("changesetId"),
                "outcome": outcome.get("state"),
                "errorCode": outcome.get("errorCode"),
                "failed": [f"{f.get('block') or f.get('test') or f.get('kind')}.{f.get('require') or ''}".rstrip(".") for f in rec.get("failedAssertions") or []],
                "diagnosisRule": diag.get("rule"),
                "diagnosisSignature": rec.get("diagnosisSignature"),
            }
        )
    return {
        "ok": report.get("ok"),
        "state": report.get("state"),
        "code": report.get("code"),
        "exitCode": report.get("exitCode"),
        "rounds": report.get("rounds"),
        "notConverged": report.get("notConverged"),
        "blockedBy": report.get("blockedBy"),
        "restored": report.get("restored"),
        "outDir": report.get("outDir"),
        "lastDiagnosis": report.get("lastDiagnosis"),
        "roundsDetail": rounds,
    }


def _cmd_loop(args: argparse.Namespace) -> int:
    request = _read_request(args)
    capabilities = _load_json_file(args.capabilities, "capabilities") if args.capabilities else None
    report = loop_mod.run_loop(
        args.project,
        request,
        blocks=args.blocks,
        suite=args.suite,
        max_iters=args.max_iters,
        exe=args.exe,
        out_dir=args.out,
        backup_root=args.backup_root,
        capabilities=capabilities,
    )
    print(json.dumps(_loop_summary(report), ensure_ascii=False, indent=2))
    return int(report.get("exitCode", EXIT_FAIL))


def _cmd_replay(args: argparse.Namespace) -> int:
    trajectory = loop_mod.load_trajectory(args.trajectory)
    report = loop_mod.replay_trajectory(
        args.project,
        trajectory,
        blocks=args.blocks,
        suite=args.suite,
        exe=args.exe,
        backup_root=args.backup_root,
    )
    _write_json_out(args.out, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return EXIT_OK if report.get("ok") else EXIT_FAIL


def _take_live_snapshot(project: str, *, blocks: str | None, exe: str | None):
    try:
        return snapshot.take_snapshot(project, blocks_path=blocks, exe=exe)
    except FileNotFoundError as exc:
        raise EirError(E_INVALID_INPUT, str(exc), exit_code=EXIT_INVALID_INPUT) from exc
    except ValueError as exc:
        raise EirError(E_INVALID_INPUT, str(exc), exit_code=EXIT_INVALID_INPUT) from exc
    except AdapterError as exc:
        message = str(exc)
        if message.startswith("project not found") or "no .eprj3 index" in message:
            raise EirError(E_PROJECT_NOT_FOUND, message, exit_code=EXIT_INVALID_INPUT) from exc
        if "unsupported project mode" in message:
            raise EirError(E_UNSUPPORTED_PROJECT_MODE, message, exit_code=EXIT_INVALID_INPUT) from exc
        if "snapshot read failed" in message or "snapshot read returned" in message:
            raise EirError(E_SNAPSHOT_FAILED, message, exit_code=EXIT_FAIL) from exc
        raise EirError(E_ADAPTER_UNAVAILABLE, message, exit_code=EXIT_BLOCKED) from exc


def _cmd_verify(args: argparse.Namespace) -> int:
    raw_checks: list[str] = []
    for item in args.check or []:
        for part in str(item).split(","):
            part = part.strip()
            if part:
                raw_checks.append(part)
    if args.project and args.after:
        raise EirError(E_INVALID_INPUT, "use either --project or --after, not both", exit_code=EXIT_INVALID_INPUT)
    if not args.project and not args.after:
        raise EirError(E_INVALID_INPUT, "provide --project <dir> or --after <snapshot.json>", exit_code=EXIT_INVALID_INPUT)

    blocks_doc = _load_blocks_file(args.blocks) if args.blocks else None
    suite_doc = _load_suite_file(args.suite) if args.suite else None
    capabilities = _load_json_file(args.capabilities, "capabilities") if args.capabilities else None
    changeset_doc = _load_json_file(args.changeset, "changeset") if args.changeset else None
    baseline = _load_snapshot_file(args.baseline) if args.baseline else None

    meta: dict[str, object] = {"live": bool(args.project)}
    directory_raw = None
    if args.project:
        try:
            index = resolve_project_index(args.project)
        except AdapterError as exc:
            raise EirError(E_PROJECT_NOT_FOUND, str(exc), exit_code=EXIT_INVALID_INPUT) from exc
        if index.suffix.lower() != ".eprj3":
            raise EirError(
                E_UNSUPPORTED_PROJECT_MODE,
                f"only local folder .eprj3 projects are supported: {index}",
                exit_code=EXIT_BLOCKED,
            )
        after = _take_live_snapshot(str(index.parent), blocks=args.blocks, exe=args.exe)
        directory_raw = snapshot.raw_hash(index.parent)
        meta["projectPath"] = str(index)
    else:
        after = _load_snapshot_file(args.after)

    checks_requested = [c for c in raw_checks if c != "all"]
    if raw_checks and "all" not in raw_checks and len(checks_requested) == len(raw_checks):
        checks = checks_requested
    else:
        checks = []
        effective_blocks = blocks_doc
        if effective_blocks is None and isinstance(after.get("blocks"), dict):
            effective_blocks = after["blocks"]
        if effective_blocks is None and isinstance(baseline, dict) and isinstance(baseline.get("blocks"), dict):
            effective_blocks = baseline["blocks"]
        if effective_blocks is not None:
            checks.append("intent")
        if suite_doc is not None:
            checks.append("regression")
        checks.append("global")
        if changeset_doc is not None and baseline is not None:
            checks.append("protected")
        if baseline is not None:
            checks.append("diff")
        if args.trace:
            checks.append("trace")

    report = verify_mod.verify_snapshots(
        after,
        before=baseline,
        changeset=changeset_doc,
        blocks=blocks_doc,
        suite=suite_doc,
        capabilities=capabilities,
        checks=checks,
        trace=bool(args.trace),
        directory_raw=directory_raw,
        meta=meta,
    )
    if args.out:
        report_mod.write_verify_report(report, args.out)
    if args.format == "md":
        print(report_mod.render_verify_markdown(report))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(report.get("exitCode", EXIT_FAIL))


def _cmd_golden(args: argparse.Namespace) -> int:
    report = golden.run_golden(args.project, exe=args.exe, blocks_path=args.blocks)
    if args.out:
        paths = report_mod.write_golden_report(report, args.out)
        report["outDir"] = str(Path(args.out).expanduser())
        report["reports"] = {k: Path(v).name for k, v in paths.items()}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return EXIT_OK if report.get("ok") else EXIT_FAIL


def _cmd_matrix(args: argparse.Namespace) -> int:
    try:
        report = matrix_mod.run_matrix(
            args.cases,
            args.providers,
            out_dir=args.out,
            record=bool(args.record),
            exe=args.exe,
            min_providers=args.min_providers,
            require_baseline=bool(args.require_baseline),
            only_cases=args.case_filter,
            only_providers=args.provider_filter,
        )
    except (FileNotFoundError, ValueError) as exc:
        raise EirError(E_INVALID_INPUT, str(exc), exit_code=EXIT_INVALID_INPUT) from exc
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return EXIT_OK if report.get("ok") else EXIT_FAIL


def _cmd_stub(args: argparse.Namespace) -> int:
    payload = {
        "ok": False,
        "error": {
            "code": E_NOT_IMPLEMENTED,
            "message": f"'{args.command}' is not implemented yet",
        },
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return EXIT_FAIL


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eir",
        description="Delta · 原理图增量改版 Agent — local .eprj3 schematic changesets with intent assertions and rollback.",
    )
    parser.add_argument("--version", action="version", version=f"eir {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    doctor = sub.add_parser("doctor", help="probe client/bridge and build capabilities.json")
    doctor.add_argument("--exe", help="path to lceda-pro executable (or env EIR_LCEDA_PRO_EXE)")
    doctor.add_argument("--out", help="write capabilities.json to this path")
    doctor.add_argument("--project", help="optional project path to classify projectMode")
    doctor.add_argument("--probe", action="store_true", help="reserved: deeper source/netlist probes")
    doctor.add_argument("--editor", action="store_true", help="reserved: active editor document probe")
    doctor.set_defaults(func=_cmd_doctor)

    snap = sub.add_parser("snapshot", help="read-only snapshot + four hashes (docs/03 §2)")
    snap.add_argument("--project", required=True, help="local .eprj3 folder project (dir or index file)")
    snap.add_argument("--blocks", help="optional blocks.yaml (blocks/v1)")
    snap.add_argument("--exe", help="path to lceda-pro executable (or env EIR_LCEDA_PRO_EXE)")
    snap.add_argument("--out", help="write snapshot JSON to this path")
    snap.set_defaults(func=_cmd_snapshot)

    plan = sub.add_parser("plan", help="produce a changeset/v1 from a snapshot and request (docs/03 §3)")
    plan.add_argument("--snapshot", required=True, help="snapshot JSON from 'eir snapshot'")
    plan.add_argument("--request", help="natural-language request text")
    plan.add_argument("--request-file", help="read request text from this file")
    plan.add_argument("--diagnosis", help="optional previous-round diagnosis JSON for a fix round")
    plan.add_argument("--spec", help="optional explicit plan spec JSON (operations/blockUpdates/postconditions)")
    plan.add_argument("--round", type=int, default=1, help="round number (default 1)")
    plan.add_argument("--changeset-id", help="override changesetId")
    plan.add_argument("--out", help="write changeset JSON to this path")
    plan.set_defaults(func=_cmd_plan)

    apply = sub.add_parser("apply", help="transactional apply + readback/hash/netlist proofs (docs/03 §8)")
    apply.add_argument("--project", required=True, help="local .eprj3 folder project (dir or index file)")
    apply.add_argument("--changeset", required=True, help="changeset/v1 JSON file")
    apply.add_argument("--blocks", help="blocks.yaml (blocks/v1) for snapshot/intent postconditions")
    apply.add_argument("--suite", help="tests.yaml (regression/v1) for regression postconditions")
    apply.add_argument("--capabilities", help="optional capabilities.json for capability preconditions")
    apply.add_argument("--backup-root", help="base directory for backups (default: <project_parent>/.eir/backups)")
    apply.add_argument("--inject", help="fault injection: readback_mismatch|persist_timeout|rollback_fail|netlist_export_fail|external_edit|external_edit_before")
    apply.add_argument("--exe", help="path to lceda-pro executable (or env EIR_LCEDA_PRO_EXE)")
    apply.add_argument("--out", help="write transaction JSON report to this path")
    apply.set_defaults(func=_cmd_apply)

    loop = sub.add_parser("loop", help="bounded plan -> apply -> diagnose convergence loop (docs/03 §6)")
    loop.add_argument("--project", required=True, help="local .eprj3 folder project (dir or index file)")
    loop.add_argument("--request", help="natural-language request text")
    loop.add_argument("--request-file", help="read request text from this file")
    loop.add_argument("--blocks", help="blocks.yaml (default: cases/_baseline/blocks.yaml if present)")
    loop.add_argument("--suite", help="tests.yaml (default: cases/_baseline/tests.yaml if present)")
    loop.add_argument("--max-iters", type=int, default=5, help="maximum rounds (default 5)")
    loop.add_argument("--out", help="directory for trajectory.json / round artifacts")
    loop.add_argument("--capabilities", help="optional capabilities.json")
    loop.add_argument("--backup-root", help="base directory for transaction backups")
    loop.add_argument("--exe", help="path to lceda-pro executable (or env EIR_LCEDA_PRO_EXE)")
    loop.set_defaults(func=_cmd_loop)

    replay = sub.add_parser("replay", help="replay a recorded trajectory/v1 without a model")
    replay.add_argument("--project", required=True, help="clean baseline local .eprj3 project")
    replay.add_argument("--trajectory", required=True, help="trajectory.json from 'eir loop --out'")
    replay.add_argument("--blocks", help="override blocks.yaml (default: path stored in trajectory)")
    replay.add_argument("--suite", help="override tests.yaml (default: path stored in trajectory)")
    replay.add_argument("--backup-root", help="base directory for transaction backups")
    replay.add_argument("--exe", help="path to lceda-pro executable")
    replay.add_argument("--out", help="write replay JSON report to this path")
    replay.set_defaults(func=_cmd_replay)

    intent = sub.add_parser("intent", help="blocks/v1 lint and assertion evaluation")
    intent_sub = intent.add_subparsers(dest="intent_command", metavar="<lint|run>")
    intent_sub.required = True
    intent_lint = intent_sub.add_parser("lint", help="lint blocks.yaml against a snapshot JSON")
    intent_lint.add_argument("--snapshot", required=True, help="snapshot JSON from 'eir snapshot'")
    intent_lint.add_argument("--blocks", required=True, help="blocks.yaml (blocks/v1)")
    intent_lint.add_argument("--out", help="write JSON report to this path")
    intent_lint.set_defaults(func=_cmd_intent_lint)
    intent_run = intent_sub.add_parser("run", help="evaluate every blocks/v1 requires against a snapshot JSON")
    intent_run.add_argument("--snapshot", required=True, help="snapshot JSON from 'eir snapshot'")
    intent_run.add_argument("--blocks", required=True, help="blocks.yaml (blocks/v1)")
    intent_run.add_argument("--out", help="write JSON report to this path")
    intent_run.set_defaults(func=_cmd_intent_run)
    intent_test = intent_sub.add_parser("test", help="run the I1-I6 assertion fixture suite (cases/intent/)")
    intent_test.add_argument("--suite", default="cases/intent", help="fixture suite dir/file (default: cases/intent)")
    intent_test.add_argument("--format", choices=("json", "md"), default="json")
    intent_test.add_argument("--out", help="write report to this path")
    intent_test.set_defaults(func=_cmd_intent_test)

    reg = sub.add_parser("regression", help="hardware regression suite")
    reg_sub = reg.add_subparsers(dest="regression_command", metavar="<run>")
    reg_sub.required = True
    reg_run = reg_sub.add_parser("run", help="run a regression suite against a snapshot JSON")
    reg_run.add_argument("--suite", required=True, help="tests.yaml regression suite")
    reg_run.add_argument("--after", required=True, help="snapshot JSON after the change")
    reg_run.add_argument("--before", help="optional snapshot JSON before the change (for diff_allowlist)")
    reg_run.add_argument("--out", help="write JSON report to this path")
    reg_run.set_defaults(func=_cmd_regression_run)

    verify = sub.add_parser(
        "verify",
        help="assertions + global rules + regression + protected objects + four-layer diff + trace (G6/G7/G15/G16)",
    )
    verify_src = verify.add_mutually_exclusive_group()
    verify_src.add_argument("--project", help="live local .eprj3 project, read-only (taken as the AFTER state)")
    verify_src.add_argument("--after", help="after snapshot JSON (alternative to --project)")
    verify.add_argument("--baseline", "--before", dest="baseline", help="baseline (before) snapshot JSON")
    verify.add_argument("--changeset", help="changeset/v1 JSON (protected check, blockUpdates, readback/hash/netlist proofs)")
    verify.add_argument("--blocks", help="blocks.yaml (default: blocks document embedded in the snapshot)")
    verify.add_argument("--suite", help="tests.yaml regression suite")
    verify.add_argument("--capabilities", help="capabilities.json from 'eir doctor --out'")
    verify.add_argument(
        "--check",
        action="append",
        metavar="NAME",
        help="restrict checks (repeatable/comma-separated): intent, regression, global, protected, diff, trace, all",
    )
    verify.add_argument("--trace", action="store_true", help="require readback/hash/netlist proofs (G15)")
    verify.add_argument("--out", help="output directory for report.json/md/html + junit.xml (+ evidence files)")
    verify.add_argument("--format", choices=("json", "md"), default="json")
    verify.add_argument("--exe", help="path to lceda-pro executable (or env EIR_LCEDA_PRO_EXE)")
    verify.set_defaults(func=_cmd_verify)

    golden_p = sub.add_parser(
        "golden",
        help="golden round-trip test: read -> write back unchanged -> semantic_hash unchanged (G22)",
    )
    golden_p.add_argument("--project", required=True, help="local .eprj3 folder project (use a copy; write-back is in place)")
    golden_p.add_argument("--blocks", help="optional blocks.yaml (keeps the intent hash comparable)")
    golden_p.add_argument("--out", help="output directory for golden.json / golden.md")
    golden_p.add_argument("--exe", help="path to lceda-pro executable (or env EIR_LCEDA_PRO_EXE)")
    golden_p.set_defaults(func=_cmd_golden)

    matrix_p = sub.add_parser(
        "matrix",
        help="multi-provider compatibility matrix: same commit + same cases across providers (M1-M3)",
    )
    matrix_p.add_argument("--cases", default="cases", help="cases dir containing matrix.yaml or the manifest file itself")
    matrix_p.add_argument("--providers", default="providers.yaml", help="providers.yaml (default: providers.yaml)")
    matrix_p.add_argument("--out", help="output directory for matrix.json/md/html and cell artifacts")
    matrix_p.add_argument("--record", action="store_true", help="keep per-(case x provider) logs: command/version/duration/exit code")
    matrix_p.add_argument("--case", action="append", dest="case_filter", help="only run this case id (repeatable)")
    matrix_p.add_argument("--provider", action="append", dest="provider_filter", help="only run this provider id (repeatable)")
    matrix_p.add_argument("--min-providers", type=int, default=2, help="providers that must pass all cases for the M1 baseline (default 2)")
    matrix_p.add_argument("--require-baseline", action="store_true", help="exit non-zero unless >= --min-providers providers pass all cases")
    matrix_p.add_argument("--exe", help="path to lceda-pro executable (or env EIR_LCEDA_PRO_EXE)")
    matrix_p.set_defaults(func=_cmd_matrix)

    for name, description in _STUB_COMMANDS.items():
        stub = sub.add_parser(name, help=description, description=description)
        stub.set_defaults(func=_cmd_stub)

    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Stub commands accept arbitrary trailing arguments (documented CLI surface)
    # so option-like flags reach the stub without argparse rejecting them.
    if argv and argv[0] in _STUB_COMMANDS:
        if any(token in ("-h", "--help") for token in argv[1:]):
            build_parser().parse_args([argv[0], "--help"])  # argparse prints help and exits 0
        return _cmd_stub(argparse.Namespace(command=argv[0], rest=argv[1:]))
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_OK
    try:
        return int(args.func(args) or EXIT_OK)
    except EirError as exc:
        print(json.dumps(exc.to_dict(), ensure_ascii=False, indent=2))
        return exc.exit_code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
