"""Multi-model / multi-provider compatibility matrix (docs/02 §6, M1-M3; roadmap M4).

A *provider* is a planner backend: it receives ``(snapshot, request, diagnosis,
round_no, changeset_id)`` and returns a ``changeset/v1`` document.  Two types
are supported:

- ``builtin-template``: the deterministic offline planner (``planner.plan_changeset``)
  — a reference cell that proves the harness itself works;
- ``command``: an external process (LLM adapter).  Contract: the runner appends

      --snapshot <snapshot.json> --request-file <request.txt>
      --diagnosis <diagnosis.json> --round <n>
      --changeset-id <id> --out <changeset.json>

  to ``provider.command`` and runs it with the cell work directory as cwd.  The
  command must write a ``changeset/v1`` JSON object to ``--out`` and exit 0.

Every cell = one case × one provider, executed on a fresh temporary copy of the
case's baseline project so cells never contaminate each other or the repo.
A cell passes when the loop outcome matches the case's ``expect`` block
(default: ``state == PASSED``; optional ``minRounds`` / ``maxRounds`` / ``code``
/ ``bomDelta`` — the latter judges the *applied* project diff of the committed
transaction, so a no-op changeset cannot satisfy it).
``--record`` keeps a per-(case × provider) log with command, model version,
duration and exit code (M2 acceptance item) plus the loop artifacts.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import loop, planner, snapshot
from .adapter import AdapterError, resolve_project_index
from .errors import E_INVALID_INPUT, EXIT_FAIL, EXIT_INVALID_INPUT, EirError
from .snapshot import hash_canonical

SCHEMA = "matrix/v1"
_CASE_MANIFEST_NAMES = ("matrix.yaml", "matrix.yml", "cases.yaml")
_PROVIDER_TYPES = ("builtin-template", "command")
_PROVIDER_KINDS = ("reference", "model")
# Emitted by eir-llm-provider when a keyless real provider silently degrades to the
# deterministic offline planner. A `kind: model` cell must never be counted as a
# real-model pass on the strength of that fallback.
_TEMPLATE_FALLBACK_SENTINEL = "falling back to builtin offline template"


# ---------------------------------------------------------------------------
# loaders
# ---------------------------------------------------------------------------


def _resolve(base: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (base / path).resolve()


def load_matrix_cases(path: str | Path) -> dict[str, Any]:
    """Load ``cases/matrix.yaml`` (or a directory containing it) and validate it."""
    import yaml

    file_path = Path(path).expanduser()
    if file_path.is_dir():
        manifest = next((file_path / name for name in _CASE_MANIFEST_NAMES if (file_path / name).is_file()), None)
        if manifest is None:
            raise FileNotFoundError(
                f"no matrix case manifest ({'/'.join(_CASE_MANIFEST_NAMES)}) in {file_path}"
            )
        file_path = manifest
    if not file_path.is_file():
        raise FileNotFoundError(f"matrix case manifest not found: {file_path}")
    file_path = file_path.resolve()
    base = file_path.parent
    try:
        doc = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"invalid YAML in {file_path}: {exc}") from exc
    if not isinstance(doc, dict):
        raise ValueError(f"matrix case manifest must be a mapping: {file_path}")
    if doc.get("version") is not None and str(doc.get("version")) != "1":
        raise ValueError(f"unsupported matrix case manifest version: {doc.get('version')!r} (expected 1)")
    raw_cases = doc.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError("matrix case manifest needs a non-empty 'cases' list")

    cases: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_cases):
        if not isinstance(raw, dict):
            raise ValueError(f"cases[{index}] must be a mapping")
        cid = raw.get("id")
        if not isinstance(cid, str) or not cid.strip():
            raise ValueError(f"cases[{index}] is missing 'id'")
        cid = cid.strip()
        if cid in seen:
            raise ValueError(f"duplicate matrix case id: {cid!r}")
        seen.add(cid)

        request_text = raw.get("request")
        request_file = raw.get("requestFile")
        if request_file:
            req_path = _resolve(base, str(request_file))
            if not req_path.is_file():
                raise ValueError(f"case {cid!r}: requestFile not found: {req_path}")
            request_text = req_path.read_text(encoding="utf-8").strip()
            request_ref = str(req_path)
        elif isinstance(request_text, str) and request_text.strip():
            request_text = request_text.strip()
            request_ref = None
        else:
            raise ValueError(f"case {cid!r}: provide 'requestFile' or non-empty 'request'")
        if not request_text:
            raise ValueError(f"case {cid!r}: request text is empty")

        project_raw = raw.get("project")
        if not isinstance(project_raw, str) or not project_raw.strip():
            raise ValueError(f"case {cid!r}: missing 'project' (local .eprj3 folder)")
        project_path = _resolve(base, project_raw)
        try:
            project_index = resolve_project_index(project_path)
        except AdapterError as exc:
            raise ValueError(f"case {cid!r}: {exc}") from exc
        if project_index.suffix.lower() != ".eprj3":
            raise ValueError(f"case {cid!r}: only local folder .eprj3 projects are supported: {project_index}")
        project_root = project_index.parent

        blocks_path = None
        if raw.get("blocks"):
            blocks_path = _resolve(base, str(raw["blocks"]))
            if not blocks_path.is_file():
                raise ValueError(f"case {cid!r}: blocks file not found: {blocks_path}")
        suite_path = None
        if raw.get("suite"):
            suite_path = _resolve(base, str(raw["suite"]))
            if not suite_path.is_file():
                raise ValueError(f"case {cid!r}: suite file not found: {suite_path}")

        max_iters = raw.get("maxIters", 5)
        if not isinstance(max_iters, int) or isinstance(max_iters, bool) or max_iters < 1:
            raise ValueError(f"case {cid!r}: maxIters must be an integer >= 1")

        expect_raw = raw.get("expect") or {}
        if not isinstance(expect_raw, dict):
            raise ValueError(f"case {cid!r}: 'expect' must be a mapping")
        expect: dict[str, Any] = {"state": str(expect_raw.get("state") or "PASSED")}
        for key in ("minRounds", "maxRounds"):
            if key in expect_raw and expect_raw[key] is not None:
                value = expect_raw[key]
                if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                    raise ValueError(f"case {cid!r}: expect.{key} must be a non-negative integer")
                expect[key] = value
        if expect_raw.get("code") is not None:
            expect["code"] = str(expect_raw["code"])
        if "minRounds" in expect and "maxRounds" in expect and expect["minRounds"] > expect["maxRounds"]:
            raise ValueError(f"case {cid!r}: expect.minRounds > expect.maxRounds")
        if expect_raw.get("bomDelta") is not None:
            bom_raw = expect_raw["bomDelta"]
            if not isinstance(bom_raw, dict) or not bom_raw:
                raise ValueError(f"case {cid!r}: expect.bomDelta must be a non-empty mapping")
            bom_expect: dict[str, int] = {}
            for key in ("add", "remove", "replace"):
                if key in bom_raw:
                    value = bom_raw[key]
                    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                        raise ValueError(f"case {cid!r}: expect.bomDelta.{key} must be a non-negative integer")
                    bom_expect[key] = value
            if not bom_expect:
                raise ValueError(f"case {cid!r}: expect.bomDelta needs at least one of add/remove/replace")
            expect["bomDelta"] = bom_expect

        cases.append(
            {
                "id": cid,
                "description": str(raw.get("description") or ""),
                "request": request_text,
                "requestFile": request_ref,
                "project": str(project_root),
                "projectIndex": str(project_index),
                "projectRawHash": snapshot.raw_hash(project_root),
                "blocks": str(blocks_path) if blocks_path else None,
                "suite": str(suite_path) if suite_path else None,
                "maxIters": max_iters,
                "expect": expect,
            }
        )
    return {"version": 1, "manifest": str(file_path), "baseDir": str(base), "cases": cases}


def load_providers(path: str | Path) -> dict[str, Any]:
    """Load and validate ``providers.yaml``."""
    import yaml

    file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise FileNotFoundError(f"providers file not found: {file_path}")
    file_path = file_path.resolve()
    try:
        doc = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"invalid YAML in {file_path}: {exc}") from exc
    if not isinstance(doc, dict):
        raise ValueError(f"providers file must be a mapping: {file_path}")
    if doc.get("version") is not None and str(doc.get("version")) != "1":
        raise ValueError(f"unsupported providers version: {doc.get('version')!r} (expected 1)")
    raw_providers = doc.get("providers")
    if not isinstance(raw_providers, list) or not raw_providers:
        raise ValueError("providers file needs a non-empty 'providers' list")
    providers: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_providers):
        if not isinstance(raw, dict):
            raise ValueError(f"providers[{index}] must be a mapping")
        pid = raw.get("id")
        if not isinstance(pid, str) or not pid.strip():
            raise ValueError(f"providers[{index}] is missing 'id'")
        pid = pid.strip()
        if pid in seen:
            raise ValueError(f"duplicate provider id: {pid!r}")
        seen.add(pid)
        ptype = raw.get("type")
        if ptype not in _PROVIDER_TYPES:
            raise ValueError(f"provider {pid!r}: type must be one of {list(_PROVIDER_TYPES)}")
        kind = raw.get("kind") or ("reference" if ptype == "builtin-template" else "model")
        if kind not in _PROVIDER_KINDS:
            raise ValueError(f"provider {pid!r}: kind must be one of {list(_PROVIDER_KINDS)}")
        name = raw.get("name")
        version = raw.get("version")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"provider {pid!r}: missing 'name'")
        if not isinstance(version, str) or not version.strip():
            raise ValueError(f"provider {pid!r}: missing 'version' (record the model name + version)")
        command = raw.get("command")
        if ptype == "command":
            if not isinstance(command, list) or not command or not all(isinstance(x, str) and x for x in command):
                raise ValueError(f"provider {pid!r}: command providers need a non-empty string list 'command'")
        elif command is not None:
            if not isinstance(command, list) or not all(isinstance(x, str) for x in command):
                raise ValueError(f"provider {pid!r}: 'command' must be a list of strings")
        timeout = raw.get("timeoutSec", 300)
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
            raise ValueError(f"provider {pid!r}: timeoutSec must be a positive number")
        providers.append(
            {
                "id": pid,
                "name": name.strip(),
                "version": version.strip(),
                "kind": kind,
                "type": ptype,
                "command": list(command) if command else None,
                "timeoutSec": float(timeout),
                "note": str(raw.get("note") or ""),
            }
        )
    return {"version": 1, "path": str(file_path), "providers": providers}


# ---------------------------------------------------------------------------
# provider plan functions
# ---------------------------------------------------------------------------


def make_provider_plan_fn(
    provider: dict[str, Any],
    work_dir: Path,
    call_log: list[dict[str, Any]],
) -> Callable[..., dict[str, Any]]:
    """Return a ``plan_fn`` compatible with ``loop.run_loop`` for *provider*."""
    work_dir.mkdir(parents=True, exist_ok=True)
    if provider["type"] == "builtin-template":
        def plan_builtin(
            snapshot_doc: dict[str, Any],
            request: str,
            *,
            diagnosis: dict[str, Any] | None = None,
            round_no: int = 1,
            changeset_id: str | None = None,
            **_kwargs: Any,
        ) -> dict[str, Any]:
            started = time.perf_counter()
            try:
                doc = planner.plan_changeset(
                    snapshot_doc,
                    request,
                    diagnosis=diagnosis,
                    round_no=round_no,
                    changeset_id=changeset_id,
                )
            except EirError as exc:
                call_log.append(
                    {
                        "round": round_no,
                        "command": ["builtin-template"],
                        "exitCode": 1,
                        "durationMs": int((time.perf_counter() - started) * 1000),
                        "ok": False,
                        "errorCode": exc.code,
                        "errorMessage": exc.message,
                    }
                )
                raise
            call_log.append(
                {
                    "round": round_no,
                    "command": ["builtin-template"],
                    "exitCode": 0,
                    "durationMs": int((time.perf_counter() - started) * 1000),
                    "ok": True,
                    "changesetId": doc.get("changesetId"),
                    "changesetHash": hash_canonical(doc),
                }
            )
            return doc

        return plan_builtin

    def plan_command(
        snapshot_doc: dict[str, Any],
        request: str,
        *,
        diagnosis: dict[str, Any] | None = None,
        round_no: int = 1,
        changeset_id: str | None = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        round_dir = work_dir / f"round-{round_no}"
        round_dir.mkdir(parents=True, exist_ok=True)
        snapshot_path = round_dir / "snapshot.json"
        request_path = round_dir / "request.txt"
        diagnosis_path = round_dir / "diagnosis.json"
        out_path = round_dir / "changeset.json"
        snapshot_path.write_text(json.dumps(snapshot_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        request_path.write_text(request, encoding="utf-8")
        diagnosis_path.write_text(json.dumps(diagnosis if diagnosis is not None else None, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        argv = [
            *[str(part) for part in provider["command"]],
            "--snapshot", str(snapshot_path),
            "--request-file", str(request_path),
            "--diagnosis", str(diagnosis_path),
            "--round", str(round_no),
            "--changeset-id", str(changeset_id or f"CS-MATRIX-R{round_no}"),
            "--out", str(out_path),
        ]
        started = time.perf_counter()
        timed_out = False
        try:
            proc = subprocess.run(
                argv,
                cwd=str(work_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=float(provider.get("timeoutSec") or 300),
                env=os.environ.copy(),
            )
            exit_code = proc.returncode
            stdout = proc.stdout or ""
            stderr = proc.stderr or ""
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            exit_code = 124
            stdout = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        except OSError as exc:
            exit_code = 127
            stdout = ""
            stderr = str(exc)
        duration_ms = int((time.perf_counter() - started) * 1000)
        entry: dict[str, Any] = {
            "round": round_no,
            "command": argv,
            "exitCode": exit_code,
            "durationMs": duration_ms,
            "timedOut": timed_out,
            "stdout": stdout,
            "stderr": stderr,
        }
        call_log.append(entry)
        if timed_out:
            raise EirError(
                "E_PROVIDER_TIMEOUT",
                f"provider {provider['id']} timed out on round {round_no} after {duration_ms} ms",
                exit_code=EXIT_FAIL,
                detail={"round": round_no, "durationMs": duration_ms, "exitCode": exit_code},
            )
        if exit_code != 0:
            raise EirError(
                "E_PROVIDER_FAILED",
                f"provider {provider['id']} exited {exit_code} on round {round_no}",
                exit_code=EXIT_FAIL,
                detail={"round": round_no, "exitCode": exit_code, "stderrTail": stderr[-600:]},
            )
        if provider.get("kind") == "model" and _TEMPLATE_FALLBACK_SENTINEL in stderr:
            raise EirError(
                "E_PROVIDER_FALLBACK",
                f"provider {provider['id']} fell back to the builtin offline template on round {round_no} "
                f"(missing API key or credentials?); not a real model call",
                exit_code=EXIT_FAIL,
                detail={"round": round_no, "exitCode": exit_code, "stderrTail": stderr[-600:]},
            )
        if not out_path.is_file():
            raise EirError(
                "E_PROVIDER_INVALID_OUTPUT",
                f"provider {provider['id']} did not write {out_path.name} on round {round_no}",
                exit_code=EXIT_FAIL,
                detail={"round": round_no, "expected": str(out_path)},
            )
        try:
            doc = json.loads(out_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise EirError(
                "E_PROVIDER_INVALID_OUTPUT",
                f"provider {provider['id']} wrote invalid JSON on round {round_no}: {exc}",
                exit_code=EXIT_FAIL,
                detail={"round": round_no},
            ) from exc
        if not isinstance(doc, dict):
            raise EirError(
                "E_PROVIDER_INVALID_OUTPUT",
                f"provider {provider['id']} output must be a changeset/v1 JSON object",
                exit_code=EXIT_FAIL,
                detail={"round": round_no},
            )
        entry["changesetId"] = doc.get("changesetId")
        entry["changesetHash"] = hash_canonical(doc)
        return doc

    return plan_command


# ---------------------------------------------------------------------------
# cell execution
# ---------------------------------------------------------------------------


def _committed_bom_delta(report: dict[str, Any]) -> dict[str, int] | None:
    """BOM-level delta of the committed transaction, from the applied project diff.

    This reads what *actually changed* in the cell's project (components
    added/removed/changed in the executor's diff), not what the changeset's
    declared postconditions claim — a no-op changeset cannot satisfy a
    ``bomDelta`` expectation.
    """
    for rec in reversed((report.get("trajectory") or {}).get("rounds") or []):
        if not isinstance(rec, dict):
            continue
        outcome = rec.get("outcome") or {}
        if outcome.get("state") != "COMMITTED":
            continue
        # The loop report carries the applied transaction under ``outcome.transaction``
        # (a round-level ``transaction`` is accepted too for older fixtures).
        tx = outcome.get("transaction") or rec.get("transaction") or {}
        comps = ((tx.get("diff") or {}).get("components")) or {}
        replace = sum(
            1
            for item in comps.get("changed") or []
            if isinstance(item, dict) and any(f in ("device", "symbol", "footprint") for f in (item.get("fields") or []))
        )
        return {
            "add": len(comps.get("added") or []),
            "remove": len(comps.get("removed") or []),
            "replace": replace,
        }
    return None


def _judge_cell(expect: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    state = report.get("state") or ("PASSED" if report.get("ok") else "FAILED")
    rounds = int(report.get("rounds") or 0)
    code = report.get("code")
    checks: list[dict[str, Any]] = []
    want_state = str(expect.get("state") or "PASSED")
    checks.append({"name": "state", "expected": want_state, "actual": state, "ok": state == want_state})
    if "minRounds" in expect:
        checks.append({"name": "minRounds", "expected": expect["minRounds"], "actual": rounds, "ok": rounds >= int(expect["minRounds"])})
    if "maxRounds" in expect:
        checks.append({"name": "maxRounds", "expected": expect["maxRounds"], "actual": rounds, "ok": rounds <= int(expect["maxRounds"])})
    if "code" in expect:
        checks.append({"name": "code", "expected": expect["code"], "actual": code, "ok": code == expect["code"]})
    if "bomDelta" in expect:
        want_bom = expect["bomDelta"]
        actual_bom = _committed_bom_delta(report)
        ok = actual_bom is not None and all(actual_bom[key] == want for key, want in want_bom.items())
        checks.append({"name": "bomDelta", "expected": want_bom, "actual": actual_bom, "ok": ok})
    if want_state == "PASSED" and report.get("ok") is not True:
        checks.append({"name": "ok", "expected": True, "actual": report.get("ok"), "ok": False})
    passed = all(c["ok"] for c in checks)
    failed = [c["name"] for c in checks if not c["ok"]]
    return {"passed": passed, "checks": checks, "reason": None if passed else f"failed checks: {failed}"}


def _rounds_detail(report: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for rec in (report.get("trajectory") or {}).get("rounds") or []:
        if not isinstance(rec, dict):
            continue
        outcome = rec.get("outcome") or {}
        out.append(
            {
                "round": rec.get("round"),
                "changesetId": rec.get("changesetId"),
                "changesetHash": rec.get("changesetHash"),
                "outcome": outcome.get("state"),
                "errorCode": outcome.get("errorCode"),
                "diagnosisSignature": rec.get("diagnosisSignature"),
                "failedAssertions": [
                    f.get("require") or f.get("test") or f.get("kind")
                    for f in (rec.get("failedAssertions") or [])
                    if isinstance(f, dict)
                ],
            }
        )
    return out


def _public_call(call: dict[str, Any]) -> dict[str, Any]:
    entry = {k: v for k, v in call.items() if k not in ("stdout", "stderr")}
    if call.get("stdout"):
        entry["stdoutTail"] = str(call["stdout"])[-800:]
    if call.get("stderr"):
        entry["stderrTail"] = str(call["stderr"])[-800:]
    return entry


def _write_cell_log(
    path: Path,
    case: dict[str, Any],
    provider: dict[str, Any],
    cell: dict[str, Any],
    call_log: list[dict[str, Any]],
) -> None:
    lines = [
        "eir matrix cell log",
        f"case: {case['id']}",
        f"provider: {provider['id']} | {provider['name']} | version={provider['version']} | kind={provider['kind']} | type={provider['type']}",
        f"command: {' '.join(map(str, provider.get('command') or ['builtin-template']))}",
        f"project: {case['project']}",
        f"request: {case['request']!r}",
        f"maxIters: {case['maxIters']}",
        f"expected: {json.dumps(case['expect'], ensure_ascii=False)}",
        f"state: {cell['state']} | code: {cell.get('code')} | rounds: {cell['rounds']} | exitCode: {cell['exitCode']} | durationMs: {cell['durationMs']}",
        f"passed: {cell['passed']} | {json.dumps(cell['judgement'], ensure_ascii=False)}",
        "",
    ]
    for call in call_log:
        lines.append(f"--- provider call round {call.get('round')} ---")
        lines.append(f"command: {' '.join(map(str, call.get('command') or []))}")
        lines.append(
            f"exitCode: {call.get('exitCode')} | durationMs: {call.get('durationMs')} | timedOut: {call.get('timedOut', False)}"
        )
        if call.get("changesetHash"):
            lines.append(f"changesetHash: {call.get('changesetHash')}")
        if call.get("errorCode"):
            lines.append(f"error: {call.get('errorCode')}: {call.get('errorMessage')}")
        if call.get("stdout"):
            lines.append("stdout:")
            lines.append(str(call["stdout"]).rstrip())
        if call.get("stderr"):
            lines.append("stderr:")
            lines.append(str(call["stderr"]).rstrip())
        lines.append("")
    lines.append("--- rounds ---")
    for item in cell.get("roundsDetail") or []:
        lines.append(json.dumps(item, ensure_ascii=False))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", errors="replace")


def _git_commit(cwd: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except Exception:  # noqa: BLE001
        return None
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    return value or None


def _git_state(cwd: Path) -> tuple[str | None, bool | None]:
    """Return ``(commit, working_tree_dirty)`` for the repository containing *cwd*."""
    commit = _git_commit(cwd)
    if commit is None:
        return None, None
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except Exception:  # noqa: BLE001
        return commit, None
    if proc.returncode != 0:
        return commit, None
    return commit, bool(proc.stdout.strip())


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------


def run_matrix(
    cases_path: str | Path,
    providers_path: str | Path = "providers.yaml",
    *,
    out_dir: str | Path | None = None,
    record: bool = False,
    exe: str | None = None,
    min_providers: int = 2,
    require_baseline: bool = False,
    only_cases: list[str] | None = None,
    only_providers: list[str] | None = None,
    loop_runner: Callable[..., dict[str, Any]] | None = None,
    copy_project: Callable[[Path, Path], None] | None = None,
) -> dict[str, Any]:
    """Run every (case × provider) cell on isolated copies and aggregate the matrix."""
    if not isinstance(min_providers, int) or isinstance(min_providers, bool) or min_providers < 1:
        raise EirError(E_INVALID_INPUT, "min_providers must be an integer >= 1", exit_code=EXIT_INVALID_INPUT)
    try:
        case_doc = load_matrix_cases(cases_path)
    except (FileNotFoundError, ValueError) as exc:
        raise EirError(E_INVALID_INPUT, f"invalid matrix cases: {exc}", exit_code=EXIT_INVALID_INPUT) from exc
    try:
        provider_doc = load_providers(providers_path)
    except (FileNotFoundError, ValueError) as exc:
        raise EirError(E_INVALID_INPUT, f"invalid providers: {exc}", exit_code=EXIT_INVALID_INPUT) from exc

    cases = list(case_doc["cases"])
    providers = list(provider_doc["providers"])
    if only_cases:
        wanted = set(only_cases)
        known = {c["id"] for c in cases}
        unknown = sorted(wanted - known)
        if unknown:
            raise EirError(E_INVALID_INPUT, f"unknown case id(s): {unknown}; known: {sorted(known)}", exit_code=EXIT_INVALID_INPUT)
        cases = [c for c in cases if c["id"] in wanted]
    if only_providers:
        wanted = set(only_providers)
        known = {p["id"] for p in providers}
        unknown = sorted(wanted - known)
        if unknown:
            raise EirError(E_INVALID_INPUT, f"unknown provider id(s): {unknown}; known: {sorted(known)}", exit_code=EXIT_INVALID_INPUT)
        providers = [p for p in providers if p["id"] in wanted]
    if not cases or not providers:
        raise EirError(E_INVALID_INPUT, "matrix selection is empty (check --case / --provider)", exit_code=EXIT_INVALID_INPUT)

    out_path = Path(out_dir).expanduser().resolve() if out_dir else ((Path(".eir") / "matrix").resolve() if record else None)
    keep_logs = bool(record and out_path is not None)
    case_manifest = Path(case_doc["manifest"])
    commit, working_tree_dirty = _git_state(case_manifest.parent)
    case_set_hash = hash_canonical(
        [
            {
                "id": c["id"],
                "request": c["request"],
                "projectRawHash": c["projectRawHash"],
                "maxIters": c["maxIters"],
                "expect": c["expect"],
            }
            for c in cases
        ]
    )
    public_providers = [
        {k: p.get(k) for k in ("id", "name", "version", "kind", "type", "command", "timeoutSec", "note")}
        for p in providers
    ]
    runner = loop_runner or loop.run_loop
    copier = copy_project or (lambda src, dst: shutil.copytree(src, dst))

    cells: list[dict[str, Any]] = []
    for case in cases:
        for provider in providers:
            cell_id = f"{case['id']}__{provider['id']}"
            tmp_root = Path(tempfile.mkdtemp(prefix="eir-matrix-"))
            started_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            try:
                board_copy = tmp_root / "board"
                copier(Path(case["project"]), board_copy)
                provider_work = tmp_root / "provider"
                backup_root = tmp_root / "backups"
                if keep_logs:
                    loop_out = out_path / "cells" / case["id"] / provider["id"]
                else:
                    loop_out = tmp_root / "loop-out"
                call_log: list[dict[str, Any]] = []
                plan_fn = make_provider_plan_fn(provider, provider_work, call_log)
                kwargs: dict[str, Any] = {
                    "project": str(board_copy),
                    "request": case["request"],
                    "blocks": case.get("blocks"),
                    "suite": case.get("suite"),
                    "max_iters": case["maxIters"],
                    "plan_fn": plan_fn,
                    "exe": exe,
                    "out_dir": str(loop_out),
                    "backup_root": str(backup_root),
                }
                started = time.perf_counter()
                runner_error: str | None = None
                try:
                    loop_report = runner(**kwargs)
                    if not isinstance(loop_report, dict):
                        raise TypeError(f"loop runner returned {type(loop_report).__name__}, expected dict")
                except Exception as exc:  # noqa: BLE001 - a crashing provider must not abort the matrix
                    runner_error = f"{type(exc).__name__}: {exc}"
                    loop_report = {
                        "ok": False,
                        "state": "ERROR",
                        "code": type(exc).__name__,
                        "rounds": 0,
                        "exitCode": EXIT_FAIL,
                        "trajectory": {"rounds": []},
                    }
                duration_ms = int((time.perf_counter() - started) * 1000)
                state = str(loop_report.get("state") or ("PASSED" if loop_report.get("ok") else "FAILED"))
                exit_code = loop_report.get("exitCode")
                if exit_code is None:
                    exit_code = 0 if state == "PASSED" else EXIT_FAIL
                rounds = int(loop_report.get("rounds") or 0)
                judged = _judge_cell(case["expect"], loop_report)
                cell: dict[str, Any] = {
                    "id": cell_id,
                    "case": case["id"],
                    "provider": provider["id"],
                    "providerName": provider["name"],
                    "providerVersion": provider["version"],
                    "kind": provider["kind"],
                    "providerType": provider["type"],
                    "state": state,
                    "ok": bool(loop_report.get("ok")),
                    "code": loop_report.get("code"),
                    "rounds": rounds,
                    "exitCode": int(exit_code),
                    "durationMs": duration_ms,
                    "startedAt": started_at,
                    "finishedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                    "expected": case["expect"],
                    "passed": bool(judged["passed"]),
                    "judgement": judged,
                    "roundsDetail": _rounds_detail(loop_report),
                    "providerCalls": [_public_call(c) for c in call_log],
                    "command": provider.get("command") or ["builtin-template"],
                    "log": None,
                }
                if runner_error:
                    cell["runnerError"] = runner_error
                if keep_logs:
                    log_dir = out_path / "logs" / case["id"]
                    log_path = log_dir / f"{provider['id']}.log"
                    cell_path = log_dir / f"{provider['id']}.json"
                    _write_cell_log(log_path, case, provider, cell, call_log)
                    cell_payload = {**cell, "providerCallsFull": call_log, "loopSummary": {
                        k: loop_report.get(k) for k in ("ok", "state", "code", "rounds", "exitCode", "notConverged", "blockedBy", "lastDiagnosis")
                    }}
                    cell_path.write_text(json.dumps(cell_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    cell["log"] = str(log_path.relative_to(out_path)).replace("\\", "/")
                    cell["logFile"] = str(log_path)
                    cell["cellFile"] = str(cell_path)
                    cell["artifactsDir"] = str(loop_out)
                cells.append(cell)
            finally:
                shutil.rmtree(tmp_root, ignore_errors=True)

    total = len(cells)
    passed = sum(1 for c in cells if c["passed"])
    providers_passing = [
        p["id"]
        for p in providers
        if all(c["passed"] for c in cells if c["provider"] == p["id"])
    ]
    providers_failing = [p["id"] for p in providers if p["id"] not in providers_passing]
    baseline_met = len(providers_passing) >= min_providers
    bonus_met = len(providers_passing) >= 3
    all_cells_passed = total > 0 and passed == total
    ok = all_cells_passed and (baseline_met if require_baseline else True)

    report: dict[str, Any] = {
        "schema": SCHEMA,
        "ok": ok,
        "state": "PASS" if ok else "FAIL",
        "commit": commit,
        "workingTreeDirty": working_tree_dirty,
        "caseSet": {"manifest": str(case_manifest), "hash": case_set_hash},
        "providersManifest": provider_doc["path"],
        "providers": public_providers,
        "cells": cells,
        "summary": {
            "total": total,
            "passed": passed,
            "failed": total - passed,
            "providersPassedAllCases": providers_passing,
            "providersFailed": providers_failing,
            "minProviders": min_providers,
            "baselineMet": baseline_met,
            "bonusMet": bonus_met,
            "requireBaseline": bool(require_baseline),
        },
        "filters": {"cases": only_cases, "providers": only_providers},
        "recorded": keep_logs,
        "outDir": None,
        "generatedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }
    if out_path is not None:
        from . import report as report_mod

        report["outDir"] = str(out_path)
        report_mod.write_matrix_report(report, out_path)
    return report


def format_markdown(report: dict[str, Any]) -> str:
    from . import report as report_mod

    return report_mod.render_matrix_markdown(report)
