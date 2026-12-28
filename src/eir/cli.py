"""``eir`` command line entry point.

Commands: ``doctor``, ``snapshot``, ``plan``, ``apply`` (``--replay`` included),
``diff``, ``verify``, ``export``, ``golden``, ``intent lint|run|test``,
``regression run``, ``loop``, ``replay``, ``matrix``, ``selftest``.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

from . import __version__, assertions, executor, golden, intenttest, loop as loop_mod, planner, regression, snapshot
from . import blocks as blocks_mod
from . import capabilities as capabilities_mod
from . import changeset as changeset_mod
from . import diff as diff_mod
from . import export as export_mod
from . import matrix as matrix_mod
from . import replay as replay_mod
from . import report as report_mod
from . import scaffold as scaffold_mod
from . import selftest as selftest_mod
from . import verify as verify_mod
from .adapter import AdapterError, resolve_project_index
from .errors import (
    E_ADAPTER_UNAVAILABLE,
    E_INVALID_INPUT,
    E_PROJECT_NOT_FOUND,
    E_REPLAY_MISMATCH,
    E_ROLLBACK_FAILED,
    E_SNAPSHOT_FAILED,
    E_UNSUPPORTED_PROJECT_MODE,
    EXIT_BLOCKED,
    EXIT_FAIL,
    EXIT_INVALID_INPUT,
    EXIT_OK,
    EXIT_ROLLBACK_FAILED,
    EirError,
)


def _cmd_doctor(args: argparse.Namespace) -> int:
    manifest = capabilities_mod.collect_manifest(
        args.project,
        exe=args.exe,
        probe=bool(getattr(args, "probe", False)),
        editor=bool(getattr(args, "editor", False)),
    )
    text = json.dumps(manifest, ensure_ascii=False, indent=2)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
    print(text)

    client = manifest.get("client") or {}
    editor = manifest.get("editor") or {}
    probe = manifest.get("probe") or {}
    ok = bool(client.get("cliCapable") and editor.get("connected") and editor.get("versionMatch"))
    if ok and getattr(args, "editor", False):
        ok = editor.get("activeKind") == "schematic"
    if ok and probe.get("performed"):
        ok = not (manifest.get("blockedBy") or {}).get("criticalCapabilities")
    return EXIT_OK if ok else EXIT_BLOCKED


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


def _cmd_scaffold(args: argparse.Namespace) -> int:
    snap = _load_snapshot_file(args.snapshot)
    try:
        result = scaffold_mod.write_scaffold(
            snap,
            args.out,
            include_review_draft=bool(getattr(args, "review_draft", False)),
        )
    except (FileExistsError, ValueError, OSError) as exc:
        raise EirError(E_INVALID_INPUT, str(exc), exit_code=EXIT_INVALID_INPUT) from exc
    print(json.dumps(result, ensure_ascii=False, indent=2))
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
    replay_mode = bool(getattr(args, "replay", False))
    reference_path = getattr(args, "reference", None)
    if reference_path and not replay_mode:
        raise EirError(E_INVALID_INPUT, "--reference is only valid with --replay", exit_code=EXIT_INVALID_INPUT)
    if replay_mode and args.inject:
        raise EirError(E_INVALID_INPUT, "--replay cannot be combined with --inject", exit_code=EXIT_INVALID_INPUT)
    reference = replay_mod.load_apply_reference(reference_path) if reference_path else None

    # With --reference a mismatch must leave the project untouched: keep our own
    # pre-apply copy and restore it if the replay differs from the recording.
    pre_root: Path | None = None
    pre_tmp: Path | None = None
    pre_backup_dir: Path | None = None
    if replay_mode and reference is not None:
        try:
            index = resolve_project_index(args.project)
        except AdapterError as exc:
            raise EirError(E_PROJECT_NOT_FOUND, str(exc), exit_code=EXIT_INVALID_INPUT) from exc
        pre_root = index.parent
        pre_tmp = Path(tempfile.mkdtemp(prefix="eir-replay-pre-"))
        pre_backup_dir = pre_tmp / "backup"
        try:
            executor.backup_project(pre_root, pre_backup_dir)
        except Exception:
            shutil.rmtree(pre_tmp, ignore_errors=True)
            raise

    try:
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
        payload: dict = {"ok": True, **report}
        if replay_mode:
            section = replay_mod.build_replay_section(
                payload,
                reference,
                referencePath=str(reference_path) if reference_path else None,
            )
            payload["replay"] = section
            if reference is not None and not section.get("consistent"):
                consistency = section.get("consistency") or {}
                try:
                    executor.restore_project(pre_root, pre_backup_dir)
                except Exception as restore_exc:  # noqa: BLE001
                    raise EirError(
                        E_ROLLBACK_FAILED,
                        f"replay mismatch and pre-apply restore failed: {restore_exc}",
                        exit_code=EXIT_ROLLBACK_FAILED,
                        detail={"replay": section},
                    ) from restore_exc
                restored_hash = snapshot.raw_hash(pre_root)
                exc = EirError(
                    E_REPLAY_MISMATCH,
                    f"replayed result differs from the reference (consistency {consistency.get('rate')})",
                    exit_code=EXIT_FAIL,
                    detail={
                        "changesetId": changeset.get("changesetId"),
                        "rolledBack": True,
                        "restoredRawHash": restored_hash,
                        "replay": section,
                    },
                )
                _write_json_out(args.out, exc.to_dict())
                raise exc
        _write_json_out(args.out, payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return EXIT_OK
    finally:
        if pre_tmp is not None:
            shutil.rmtree(pre_tmp, ignore_errors=True)


def _cmd_diff(args: argparse.Namespace) -> int:
    before = _load_snapshot_file(args.before)
    after = _load_snapshot_file(args.after)
    changeset = _load_json_file(args.changeset, "changeset") if getattr(args, "changeset", None) else None
    if changeset is not None:
        changeset_mod.validate(changeset)
    before_blocks = before.get("blocks") if isinstance(before.get("blocks"), dict) else None
    after_blocks = before_blocks
    if before_blocks is not None and changeset is not None and changeset.get("blockUpdates"):
        after_blocks = changeset_mod.apply_block_updates(before_blocks, changeset.get("blockUpdates") or [])
    layers = verify_mod.four_layer_diff(
        before,
        after,
        before_blocks=before_blocks,
        after_blocks=after_blocks,
    )
    check = diff_mod.minimality(before, after, changeset)
    ok = check.get("state") == "PASS"
    report = {
        "schema": "diff/v1",
        "ok": ok,
        "state": "PASS" if ok else "FAIL",
        "exitCode": EXIT_OK if ok else EXIT_FAIL,
        "changesetId": (changeset or {}).get("changesetId"),
        "before": {"hashes": before.get("hashes")},
        "after": {"hashes": after.get("hashes")},
        "objects": layers["object"],
        "layers": layers,
        "minimality": check,
    }
    _write_json_out(args.out, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(report["exitCode"])


def _cmd_export(args: argparse.Namespace) -> int:
    wanted = {"bom": bool(getattr(args, "bom", False)), "gerber": bool(getattr(args, "gerber", False)), "step": bool(getattr(args, "step", False))}
    if not any(wanted.values()):
        raise EirError(
            E_INVALID_INPUT,
            "nothing to export; pass --bom (Gerber/STEP are reported SKIP in V1)",
            exit_code=EXIT_INVALID_INPUT,
        )
    if bool(args.project) == bool(args.snapshot):
        raise EirError(
            E_INVALID_INPUT,
            "provide exactly one of --project <dir> or --snapshot <snap.json>",
            exit_code=EXIT_INVALID_INPUT,
        )
    changeset = _load_json_file(args.changeset, "changeset") if getattr(args, "changeset", None) else None
    if not wanted["bom"]:
        # Gerber/STEP are PCB-domain artifacts: V1 reports them SKIP without touching the project.
        report = {
            "schema": export_mod.SCHEMA,
            "ok": False,
            "state": "SKIP",
            "exitCode": EXIT_BLOCKED,
            "changesetId": (changeset or {}).get("changesetId"),
            "bom": None,
            "delta": None,
            "deltaCheck": {"state": "SKIP", "reason": "BOM not requested"},
            "requested": sorted(name for name, flag in wanted.items() if flag),
            "skips": [dict(item) for item in export_mod.PCB_DOMAIN_SKIPS],
        }
        if getattr(args, "report", None):
            _write_json_out(args.report, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return int(report["exitCode"])
    after = _load_snapshot_file(args.after) if getattr(args, "after", None) else None
    before = _load_snapshot_file(args.baseline) if getattr(args, "baseline", None) else None
    report = export_mod.export_bom(
        project=args.project,
        snapshot=_load_snapshot_file(args.snapshot) if args.snapshot else None,
        after=after,
        before=before,
        changeset=changeset,
        out=args.out,
        exe=getattr(args, "exe", None),
    )
    report["requested"] = sorted(name for name, flag in wanted.items() if flag)
    report["exitCode"] = EXIT_OK if report.get("ok") else EXIT_FAIL
    if getattr(args, "report", None):
        _write_json_out(args.report, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(report["exitCode"])


def _cmd_selftest(args: argparse.Namespace) -> int:
    return selftest_mod.execute(args)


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
    doctor.add_argument("--probe", action="store_true", help="live read-only capability probe (with --project)")
    doctor.add_argument("--editor", action="store_true", help="probe the active editor kind (requires --project)")
    doctor.set_defaults(func=_cmd_doctor)

    snap = sub.add_parser("snapshot", help="read-only snapshot + four hashes (docs/03 §2)")
    snap.add_argument("--project", required=True, help="local .eprj3 folder project (dir or index file)")
    snap.add_argument("--blocks", help="optional blocks.yaml (blocks/v1)")
    snap.add_argument("--exe", help="path to lceda-pro executable (or env EIR_LCEDA_PRO_EXE)")
    snap.add_argument("--out", help="write snapshot JSON to this path")
    snap.set_defaults(func=_cmd_snapshot)

    scaffold_p = sub.add_parser(
        "scaffold",
        help="generate review-required blocks, regression and footprint-protection drafts from a snapshot",
    )
    scaffold_p.add_argument("--snapshot", required=True, help="snapshot JSON from 'eir snapshot'")
    scaffold_p.add_argument("--out", required=True, help="new output directory (must not already exist)")
    scaffold_p.add_argument(
        "--review-draft",
        action="store_true",
        help="also emit review_consistency_draft.yaml for cases/change-review",
    )
    scaffold_p.set_defaults(func=_cmd_scaffold)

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
    apply.add_argument("--replay", action="store_true", help="offline replay mode: apply without any model call and report replay info (G4)")
    apply.add_argument("--reference", help="with --replay: recorded transaction/v1 JSON (eir apply --out) to compare BOM/netlist/hash consistency against")
    apply.add_argument("--out", help="write transaction JSON report to this path")
    apply.set_defaults(func=_cmd_apply)

    diff_p = sub.add_parser("diff", help="minimality + four-layer diff between two snapshots (G5)")
    diff_p.add_argument("--before", required=True, help="baseline (before) snapshot JSON")
    diff_p.add_argument("--after", required=True, help="after snapshot JSON")
    diff_p.add_argument("--changeset", help="optional changeset/v1: allowed operations define the affected refs")
    diff_p.add_argument("--out", help="write diff JSON report to this path")
    diff_p.set_defaults(func=_cmd_diff)

    export_p = sub.add_parser("export", help="export BOM (real getBomFile) and check its delta against bom_delta (G8)")
    export_p.add_argument("--bom", action="store_true", help="export the BOM CSV")
    export_p.add_argument("--gerber", action="store_true", help="request Gerber (reported SKIP: PCB domain, V1)")
    export_p.add_argument("--step", action="store_true", help="request STEP (reported SKIP: PCB domain, V1)")
    export_p.add_argument("--project", help="local .eprj3 project: live export via sch_ManufactureData.getBomFile('csv')")
    export_p.add_argument("--snapshot", help="offline after snapshot JSON (alternative to --project; BOM derived from snapshot)")
    export_p.add_argument("--after", help="optional after snapshot JSON when --project is live (avoids a second read)")
    export_p.add_argument("--baseline", help="baseline snapshot JSON (before) to compute the delta")
    export_p.add_argument("--changeset", help="changeset/v1 JSON whose postconditions.bom_delta is checked")
    export_p.add_argument("--out", help="BOM CSV path (or directory; default <project>/.eir/exports/bom.csv)")
    export_p.add_argument("--report", help="optional JSON summary output path")
    export_p.add_argument("--exe", help="path to lceda-pro executable (or env EIR_LCEDA_PRO_EXE)")
    export_p.set_defaults(func=_cmd_export)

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

    selftest_p = sub.add_parser(
        "selftest",
        help="acceptance-table self-test: P1-P4, G1-G22, E1-E7, M1-M3 (same as 'python -m eir.selftest')",
    )
    selftest_mod.add_arguments(selftest_p)
    selftest_p.set_defaults(func=_cmd_selftest)

    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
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
