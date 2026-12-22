"""Acceptance-table self-test runner: ``python -m eir.selftest`` (docs/02 §9).

Runs one check per acceptance item (P1-P4, G1-G22, E1-E7, M1-M3) on throwaway
copies of the given local ``.eprj3`` project and reports PASS / FAIL / SKIP per
item with evidence.  Honesty rules:

- every state comes from a real run (no hard-coded PASS);
- an item whose prerequisite is not configured (e.g. M1-M3 without a real model
  provider in ``providers.yaml``) is ``SKIP`` with a reason, never PASS;
- the overall state is FAIL if any item fails, otherwise SKIP if any item was
  skipped, otherwise PASS.  Exit codes: 0 PASS, 1 FAIL, 2 SKIP/BLOCKED,
  3 invalid input.

The real client opens headless sessions (~20-30 s each), so ``--all`` takes
tens of minutes; ``--only G9,G12,G17`` runs a subset.
"""
from __future__ import annotations

import argparse
import json
import shutil
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from . import blocks as blocks_mod
from . import capabilities as capabilities_mod
from . import changeset as changeset_mod
from . import diff as diff_mod
from . import errors
from . import executor, golden, intenttest, loop as loop_mod, matrix as matrix_mod, planner, regression
from . import replay as replay_mod
from . import report as report_mod
from . import snapshot as snapshot_mod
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
    E_BASELINE_DRIFT,
    E_INVALID_INPUT,
    E_LIBRARY_UNAVAILABLE,
    E_NOT_CONVERGING,
    E_NOT_SUPPORTED,
    E_ORPHAN_COMPONENT,
    E_OUT_OF_CLOSURE,
    E_POSTCONDITION_FAILED,
    E_REPLAY_MISMATCH,
    E_ROLLBACK_FAILED,
    E_SIGNATURE_STUCK,
    E_UNRESOLVABLE,
    EXIT_BLOCKED,
    EXIT_FAIL,
    EXIT_INVALID_INPUT,
    EXIT_OK,
    EXIT_ROLLBACK_FAILED,
    EirError,
)

SCHEMA = "selftest/v1"
PASS = "PASS"
FAIL = "FAIL"
SKIP = "SKIP"

REPO_ROOT = Path(__file__).resolve().parents[2]

T1_REQUEST = "在 3V3 上加一个电源指示灯。"
E4_REQUEST = "把指示灯接到不存在的 12V 域。"
ORPHAN_REQUEST = "在 3V3 上加一个电源指示灯，不声明块。"
E1_REQUEST = "把板子改成四层板并移动 USB 接口位置。"
UNRESOLVABLE_PART = "STM32H750VBT6-NOPE"

ALLOWED_OPS = {
    "ensure_component",
    "remove_component",
    "set_property",
    "replace_component",
    "ensure_net_label",
    "ensure_connection",
    "disconnect_pin",
}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _res(state: str, summary: str, evidence: dict[str, Any] | None = None, *, reason: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"state": state, "summary": summary}
    if reason:
        out["reason"] = reason
    if evidence is not None:
        out["evidence"] = evidence
    return out


def remove_components_from_snapshot(snapshot_doc: dict[str, Any], refs: set[str] | list[str]) -> dict[str, Any]:
    """Derive an after-snapshot with *refs* removed and nets recomputed from pins.

    Used by the offline regression checks (G12 T2 after-state, G13 N1 broken LDO);
    the baseline snapshot is real, only the deletion is synthetic.
    """
    removed = {str(r) for r in refs}
    doc = json.loads(json.dumps(snapshot_doc))
    doc["components"] = [c for c in doc.get("components") or [] if str(c.get("ref")) not in removed]
    doc["pins"] = [p for p in doc.get("pins") or [] if str(p.get("ref")) not in removed]
    endpoints_by_label: dict[str, list[str]] = {}
    for pin in doc["pins"]:
        label = pin.get("netLabel")
        if label:
            endpoints_by_label.setdefault(str(label), []).append(f"{pin.get('ref')}.{pin.get('number')}")
    nets_by_identity: dict[str, dict[str, Any]] = {}
    for label, eps in endpoints_by_label.items():
        endpoints = sorted(set(eps))
        identity = snapshot_mod.net_identity(endpoints)
        rec = nets_by_identity.setdefault(
            identity,
            {"identity": identity, "label": label, "labels": [], "endpoints": endpoints},
        )
        rec["labels"].append(label)
    nets: list[dict[str, Any]] = []
    for rec in nets_by_identity.values():
        rec["labels"] = sorted(set(rec["labels"]))
        rec["label"] = rec["labels"][0]
        nets.append(rec)
    nets.sort(key=lambda n: (n["label"], n["identity"]))
    doc["nets"] = nets
    for pin in doc["pins"]:
        label = pin.get("netLabel")
        pin["net"] = next((n["identity"] for n in nets if label in n["labels"]), None) if label else None
    doc["hashes"] = {}
    doc["derived"] = {"removedRefs": sorted(removed), "note": "synthetic after-snapshot derived from the baseline"}
    return doc


def _members_of(blocks_doc: dict[str, Any] | None, block_id: str) -> list[str]:
    for block in (blocks_doc or {}).get("blocks") or []:
        if isinstance(block, dict) and block.get("id") == block_id:
            return [str(m) for m in (block.get("members") or [])]
    return []


def _failed_names(record: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for item in record.get("failedAssertions") or []:
        head = str(item.get("block") or item.get("test") or item.get("kind") or "")
        tail = str(item.get("require") or "")
        if head and tail:
            out.append(f"{head}.{tail}")
        elif head:
            out.append(head)
        elif tail:
            out.append(tail)
    return out


class Ctx:
    """Shared run context: project copies, caches, artifact directory."""

    def __init__(
        self,
        *,
        project: str | None,
        exe: str | None = None,
        blocks: str | None = None,
        suite: str | None = None,
        cases_dir: str | None = None,
        providers: str | None = None,
        min_providers: int = 2,
        artifacts: str | None = None,
        repo_root: Path | None = None,
    ) -> None:
        self.repo_root = Path(repo_root).resolve() if repo_root else REPO_ROOT
        self.exe = exe
        self.cases_dir = Path(cases_dir).expanduser().resolve() if cases_dir else (self.repo_root / "cases")
        default_blocks = self.cases_dir / "_baseline" / "blocks.yaml"
        default_suite = self.cases_dir / "_baseline" / "tests.yaml"
        self.blocks = Path(blocks).expanduser().resolve() if blocks else (default_blocks if default_blocks.is_file() else None)
        self.suite = Path(suite).expanduser().resolve() if suite else (default_suite if default_suite.is_file() else None)
        self.providers = Path(providers).expanduser().resolve() if providers else (self.repo_root / "providers.yaml")
        self.min_providers = min_providers
        self.artifacts = Path(artifacts).expanduser().resolve() if artifacts else None
        self.tmp_root = Path(tempfile.mkdtemp(prefix="eir-selftest-"))
        self._cache: dict[str, Any] = {}
        self._counter = 0
        self.project_index: Path | None = None
        self.project_root: Path | None = None
        if project:
            try:
                index = resolve_project_index(project)
            except AdapterError as exc:
                raise EirError(errors.E_PROJECT_NOT_FOUND, str(exc), exit_code=EXIT_INVALID_INPUT) from exc
            if index.suffix.lower() != ".eprj3":
                raise EirError(
                    errors.E_UNSUPPORTED_PROJECT_MODE,
                    f"only local folder .eprj3 projects are supported: {index}",
                    exit_code=EXIT_BLOCKED,
                )
            if not index.is_file():
                raise EirError(errors.E_PROJECT_NOT_FOUND, f"project not found: {index}", exit_code=EXIT_INVALID_INPUT)
            self.project_index = index
            self.project_root = index.parent

    # ---- resources -------------------------------------------------------
    def cleanup(self) -> None:
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def fresh_copy(self, tag: str = "work") -> Path:
        if self.project_root is None:
            raise EirError(E_INVALID_INPUT, "this check needs --project <local .eprj3 folder>", exit_code=EXIT_INVALID_INPUT)
        self._counter += 1
        dest = self.tmp_root / f"{self._counter:02d}-{tag}" / "board"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(self.project_root, dest)
        return dest

    def backups(self) -> Path:
        path = self.tmp_root / "backups"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def artifact_dir(self, name: str) -> Path:
        base = (self.artifacts / name) if self.artifacts else (self.tmp_root / "artifacts" / name)
        base.mkdir(parents=True, exist_ok=True)
        return base

    def blocks_str(self) -> str | None:
        return str(self.blocks) if self.blocks else None

    def suite_str(self) -> str | None:
        return str(self.suite) if self.suite else None

    # ---- cached data -----------------------------------------------------
    def blocks_doc(self) -> dict[str, Any] | None:
        if self.blocks is None:
            return None
        if "_blocks_doc" not in self._cache:
            self._cache["_blocks_doc"] = blocks_mod.load_blocks(self.blocks)
        return self._cache["_blocks_doc"]

    def suite_doc(self) -> dict[str, Any]:
        if self.suite is None:
            raise EirError(E_INVALID_INPUT, "regression suite not found (pass --suite)", exit_code=EXIT_INVALID_INPUT)
        if "_suite_doc" not in self._cache:
            self._cache["_suite_doc"] = regression.load_suite(self.suite)
        return self._cache["_suite_doc"]

    def baseline(self) -> dict[str, Any]:
        if "baseline" not in self._cache:
            copy = self.fresh_copy("baseline")
            self._cache["baseline"] = snapshot_mod.take_snapshot(copy, blocks_path=self.blocks_str(), exe=self.exe)
        return self._cache["baseline"]

    def apply(self, copy: Path, changeset: dict[str, Any], *, inject: str | None = None, backup_root: Path | None = None) -> dict[str, Any]:
        return executor.apply_transaction(
            copy,
            changeset,
            exe=self.exe,
            blocks_path=self.blocks_str(),
            suite_path=self.suite_str(),
            backup_root=str(backup_root or self.backups()),
            inject=inject,
        )

    def manifest(self, *, probe: bool = True, editor: bool = True) -> dict[str, Any]:
        key = f"manifest:{probe}:{editor}"
        if key not in self._cache:
            self._cache[key] = capabilities_mod.collect_manifest(
                self.project_root, exe=self.exe, probe=probe, editor=editor
            )
        return self._cache[key]

    def t1_plan(self) -> dict[str, Any]:
        if "t1_plan" not in self._cache:
            base = self.baseline()
            r1 = planner.plan_changeset(base, T1_REQUEST, round_no=1, changeset_id="CS-ST-T1-R1")
            diag = {
                "code": "INTENT_FAIL",
                "rule": "current_limit",
                "severity": "error",
                "failedCount": 1,
                "failures": [{"kind": "intent", "block": "POWER_INDICATOR", "require": "current_limit"}],
            }
            r2 = planner.plan_changeset(base, T1_REQUEST, diagnosis=diag, round_no=2, changeset_id="CS-ST-T1-R2")
            changeset_mod.validate(r1)
            changeset_mod.validate(r2)
            self._cache["t1_plan"] = {"r1": r1, "r2": r2}
        return self._cache["t1_plan"]

    def t1_reference(self) -> dict[str, Any]:
        """Reference (model path): apply T1 r2 to a clean copy, then read it back."""
        if "t1_reference" not in self._cache:
            base = self.baseline()
            r2 = self.t1_plan()["r2"]
            copy = self.fresh_copy("t1ref")
            tx = self.apply(copy, r2)
            after = snapshot_mod.take_snapshot(copy, blocks_path=self.blocks_str(), exe=self.exe)
            self._cache["t1_reference"] = {
                "copy": copy,
                "tx": tx,
                "after": after,
                "before": base,
                "changeset": r2,
            }
        return self._cache["t1_reference"]

    def verify_full(self) -> dict[str, Any]:
        if "verify_full" not in self._cache:
            ref = self.t1_reference()
            report = verify_mod.verify_snapshots(
                ref["after"],
                before=ref["before"],
                changeset=ref["changeset"],
                blocks=self.blocks_doc(),
                suite=self.suite_doc(),
                checks=["intent", "regression", "global", "protected", "diff", "trace"],
                trace=True,
                directory_raw=snapshot_mod.raw_hash(ref["copy"]),
            )
            out_dir = self.artifact_dir("verify")
            paths = report_mod.write_verify_report(report, out_dir)
            self._cache["verify_full"] = {"report": report, "paths": paths, "outDir": str(out_dir)}
        return self._cache["verify_full"]

    def t1_loop(self) -> dict[str, Any]:
        if "t1_loop" not in self._cache:
            copy = self.fresh_copy("t1loop")
            out_dir = self.artifact_dir("loop-t1")
            self._cache["t1_loop"] = loop_mod.run_loop(
                copy,
                T1_REQUEST,
                blocks=self.blocks_str(),
                suite=self.suite_str(),
                max_iters=5,
                exe=self.exe,
                out_dir=str(out_dir),
                backup_root=str(self.backups()),
            )
        return self._cache["t1_loop"]

    def e4_loop(self) -> dict[str, Any]:
        if "e4_loop" not in self._cache:
            copy = self.fresh_copy("e4loop")
            out_dir = self.artifact_dir("loop-e4")
            self._cache["e4_loop"] = loop_mod.run_loop(
                copy,
                E4_REQUEST,
                blocks=self.blocks_str(),
                suite=self.suite_str(),
                max_iters=3,
                exe=self.exe,
                out_dir=str(out_dir),
                backup_root=str(self.backups()),
            )
        return self._cache["e4_loop"]

    def matrix_for_models(self) -> dict[str, Any]:
        """Run the matrix for real-model providers only (SKIP if none are configured)."""
        if "matrix_models" not in self._cache:
            if not self.providers.is_file():
                self._cache["matrix_models"] = {"state": SKIP, "reason": f"providers file not found: {self.providers}"}
                return self._cache["matrix_models"]
            try:
                doc = matrix_mod.load_providers(self.providers)
            except (FileNotFoundError, ValueError) as exc:
                self._cache["matrix_models"] = {"state": FAIL, "reason": f"invalid providers.yaml: {exc}"}
                return self._cache["matrix_models"]
            models = [p for p in doc["providers"] if p.get("kind") == "model"]
            if not models:
                self._cache["matrix_models"] = {
                    "state": SKIP,
                    "reason": "no real model providers configured in providers.yaml (only offline reference/template providers)",
                    "configured": [p["id"] for p in doc["providers"]],
                }
                return self._cache["matrix_models"]
            out_dir = self.artifact_dir("matrix")
            try:
                report = matrix_mod.run_matrix(
                    self.cases_dir,
                    self.providers,
                    out_dir=out_dir,
                    record=True,
                    exe=self.exe,
                    min_providers=self.min_providers,
                    require_baseline=True,
                    only_providers=[p["id"] for p in models],
                )
            except EirError as exc:
                self._cache["matrix_models"] = {"state": FAIL, "reason": f"{exc.code}: {exc.message}", "detail": exc.detail}
                return self._cache["matrix_models"]
            self._cache["matrix_models"] = {"state": "DONE", "report": report, "outDir": str(out_dir)}
        return self._cache["matrix_models"]


# ---------------------------------------------------------------------------
# P1-P4
# ---------------------------------------------------------------------------


def _check_p1(ctx: Ctx) -> dict[str, Any]:
    exe = find_exe(ctx.exe)
    if exe is None:
        return _res(SKIP, "lceda-pro executable not found", reason="adapter unavailable")
    try:
        cli = LcedaCLI(exe)
        doc = cli.doctor()
    except AdapterError as exc:
        return _res(SKIP, f"client probe failed: {exc}", reason="client unavailable")
    raw = (doc.get("value") or {}).get("bridgeVersion")
    version = parse_version(raw)
    ok = bool(version and version >= MIN_CLIENT_VERSION)
    return _res(
        PASS if ok else FAIL,
        f"client {format_version(version) or raw} (min {format_version(MIN_CLIENT_VERSION)})",
        {"rawVersion": raw, "version": format_version(version), "minVersion": format_version(MIN_CLIENT_VERSION), "cliCapable": ok},
    )


def _check_p2(ctx: Ctx) -> dict[str, Any]:
    manifest = ctx.manifest() if ctx.project_root is not None else capabilities_mod.collect_manifest(None, exe=ctx.exe)
    editor = manifest.get("editor") or {}
    ok = bool(editor.get("connected") and editor.get("versionMatch"))
    return _res(
        PASS if ok else FAIL,
        f"connected={editor.get('connected')} versionMatch={editor.get('versionMatch')}",
        {"client": manifest.get("client"), "editor": editor},
    )


def _check_p3(ctx: Ctx) -> dict[str, Any]:
    manifest = ctx.manifest()
    probe = manifest.get("probe") or {}
    if not probe.get("performed"):
        return _res(SKIP, "live probe not performed", reason=str(probe.get("skipped") or "no probe"), evidence={"probe": probe})
    kind = (manifest.get("editor") or {}).get("activeKind")
    ok = kind == "schematic"
    return _res(
        PASS if ok else FAIL,
        f"active editor kind={kind}",
        {"activeKind": kind, "tabs": probe.get("tabs"), "readyState": probe.get("readyState")},
    )


def _check_p4(ctx: Ctx) -> dict[str, Any]:
    index = resolve_project_index(ctx.project_root)
    ok = index.suffix.lower() == ".eprj3" and is_local_folder_project(ctx.project_root)
    return _res(
        PASS if ok else FAIL,
        f"projectMode={'local-folder' if ok else 'unsupported'}",
        {"index": str(index), "projectMode": "local-folder" if ok else "unsupported"},
    )


# ---------------------------------------------------------------------------
# G1-G8
# ---------------------------------------------------------------------------


def _check_g1(ctx: Ctx) -> dict[str, Any]:
    snap1 = ctx.baseline()
    copy2 = ctx.fresh_copy("g1-rerun")
    snap2 = snapshot_mod.take_snapshot(copy2, blocks_path=ctx.blocks_str(), exe=ctx.exe)
    h1, h2 = snap1.get("hashes") or {}, snap2.get("hashes") or {}
    keys = ("raw", "semantic", "intent", "protected")
    equal = all(bool(h1.get(k)) and h1.get(k) == h2.get(k) for k in keys)
    sections = all(k in snap1 for k in ("components", "pins", "nets", "blocks", "protected"))
    ok = bool(equal and sections)
    return _res(
        PASS if ok else FAIL,
        f"two runs four hashes identical={equal}",
        {
            "firstRun": {k: h1.get(k) for k in keys},
            "secondRun": {k: h2.get(k) for k in keys},
            "equal": equal,
            "sections": {k: k in snap1 for k in ("components", "pins", "nets", "blocks", "protected")},
            "counts": {
                "components": len(snap1.get("components") or []),
                "pins": len(snap1.get("pins") or []),
                "nets": len(snap1.get("nets") or []),
            },
        },
    )


def _check_g2(ctx: Ctx) -> dict[str, Any]:
    base = ctx.baseline()
    plans = ctx.t1_plan()
    existing = {str(c.get("ref")) for c in base.get("components") or [] if isinstance(c, dict)}
    problems: list[str] = []
    evidence: dict[str, Any] = {}
    for name in ("r1", "r2"):
        doc = plans[name]
        ops = doc.get("operations") or []
        bad_ops = [op.get("op") for op in ops if op.get("op") not in ALLOWED_OPS]
        if bad_ops:
            problems.append(f"{name}: ops outside 7-op enum: {bad_ops}")
        for field in ("preconditions", "postconditions", "protectedObjects"):
            if not isinstance(doc.get(field), list):
                problems.append(f"{name}: missing {field}")
        new_refs = sorted(
            {
                str(op.get("ref"))
                for op in ops
                if op.get("op") == "ensure_component" and str(op.get("ref")) not in existing
            }
        )
        assigned: set[str] = set()
        for update in doc.get("blockUpdates") or []:
            assigned.update(str(m) for m in update.get("addMembers") or [])
        orphans = sorted(set(new_refs) - assigned)
        if orphans:
            problems.append(f"{name}: new components not assigned to a block: {orphans}")
        evidence[name] = {
            "changesetId": doc.get("changesetId"),
            "operations": len(ops),
            "newRefs": new_refs,
            "blockUpdates": doc.get("blockUpdates"),
            "preconditions": [c.get("type") for c in doc.get("preconditions") or []],
            "postconditions": [c.get("type") for c in doc.get("postconditions") or []],
            "protectedObjects": doc.get("protectedObjects"),
        }
    ok = not problems
    return _res(PASS if ok else FAIL, "T1 r1/r2 changesets valid, 7-op enum, new parts assigned to blocks" if ok else "; ".join(problems), {**evidence, "problems": problems})


def _check_g3(ctx: Ctx) -> dict[str, Any]:
    r2 = ctx.t1_plan()["r2"]
    copy = ctx.fresh_copy("g3-drift")
    marker = copy / "external-edit.marker"
    marker.write_text("external edit after snapshot\n", encoding="utf-8")
    raw_before_apply = snapshot_mod.raw_hash(copy)
    manifest_before_apply = snapshot_mod.file_manifest(copy)
    raised: EirError | None = None
    try:
        ctx.apply(copy, r2)
    except EirError as exc:
        raised = exc
    raw_after_apply = snapshot_mod.raw_hash(copy)
    manifest_after_apply = snapshot_mod.file_manifest(copy)
    checks = {
        "error_E_BASELINE_DRIFT": raised is not None and raised.code == E_BASELINE_DRIFT,
        "exitCode_3": raised is not None and raised.exit_code == EXIT_INVALID_INPUT,
        "zero_write": raw_after_apply == raw_before_apply and manifest_after_apply == manifest_before_apply,
        "marker_preserved": marker.is_file(),
    }
    ok = all(checks.values())
    return _res(
        PASS if ok else FAIL,
        f"E_BASELINE_DRIFT={checks['error_E_BASELINE_DRIFT']} zeroWrite={checks['zero_write']}",
        {
            "checks": checks,
            "raised": {"code": raised.code, "exitCode": raised.exit_code, "detail": raised.detail} if raised else None,
            "rawBeforeApply": raw_before_apply,
            "rawAfterApply": raw_after_apply,
        },
    )


def _check_g4(ctx: Ctx) -> dict[str, Any]:
    ref = ctx.t1_reference()
    copy = ctx.fresh_copy("g4-replay")
    payload = {"ok": True, **ctx.apply(copy, ref["changeset"])}
    section = replay_mod.build_replay_section(payload, ref["tx"], referencePath="t1-r2 normal apply transaction")
    cons = section.get("consistency") or {}
    ok = bool(
        section.get("consistent")
        and cons.get("rate") == 1.0
        and cons.get("total") == len(replay_mod.CONSISTENCY_CHECKS)
        and section.get("modelCalls") == 0
    )
    return _res(
        PASS if ok else FAIL,
        f"offline replay consistency {cons.get('passed')}/{cons.get('total')} (rate {cons.get('rate')})",
        {
            "rate": cons.get("rate"),
            "checks": cons.get("checks"),
            "rawHashEqual": cons.get("rawHashEqual"),
            "mismatches": cons.get("mismatches"),
            "modelCalls": section.get("modelCalls"),
            "changesetId": ref["changeset"].get("changesetId"),
        },
    )


def _check_g5(ctx: Ctx) -> dict[str, Any]:
    ref = ctx.t1_reference()
    check = diff_mod.minimality(ref["before"], ref["after"], ref["changeset"])
    ok = check.get("state") == PASS
    comps, nets = check["components"], check["nets"]
    return _res(
        PASS if ok else FAIL,
        f"untouched components {comps['unchanged']}/{comps['checked']} keep UUID; untouched nets {nets['unchanged']} unchanged + {nets['extendedByAffected']} extended by affected pins",
        {
            "basis": check["basis"],
            "affectedRefs": check["affected"]["refs"],
            "components": {k: comps[k] for k in ("checked", "unchanged", "uuidSetUnchanged", "violations")},
            "nets": {k: nets[k] for k in ("checked", "unchanged", "extendedByAffected", "violations")},
        },
    )


def _check_g6(ctx: Ctx) -> dict[str, Any]:
    full = ctx.verify_full()
    section = (full["report"].get("sections") or {}).get("protected") or {}
    results = section.get("results") or []
    sel = (section.get("protectedHash") or {}).get("selected") or {}
    snap = (section.get("protectedHash") or {}).get("snapshot") or {}
    ok = bool(
        section.get("state") == PASS
        and results
        and all(r.get("state") == PASS for r in results)
        and sel.get("equal") is True
        and snap.get("equal") is True
    )
    return _res(
        PASS if ok else FAIL,
        f"protected objects {sum(1 for r in results if r.get('state') == PASS)}/{len(results)} PASS; selected protected_hash equal={sel.get('equal')}",
        {
            "results": [{"kind": r.get("kind"), "object": r.get("object"), "state": r.get("state")} for r in results],
            "selectedHash": {"before": sel.get("before"), "after": sel.get("after"), "equal": sel.get("equal")},
            "snapshotProtectedHash": {"before": snap.get("before"), "after": snap.get("after"), "equal": snap.get("equal")},
        },
    )


def _check_g7(ctx: Ctx) -> dict[str, Any]:
    full = ctx.verify_full()
    rep = full["report"]
    paths = full["paths"]
    out_dir = Path(full["outDir"])
    required = ("json", "md", "html", "junit", "trace.readback", "trace.hash", "trace.netlist")
    files = {
        name: bool(paths.get(name)) and Path(paths[name]).is_file() and Path(paths[name]).stat().st_size > 0
        for name in required
    }
    html_path = out_dir / "report.html"
    html = html_path.read_text(encoding="utf-8") if html_path.is_file() else ""
    self_contained = bool(html) and "<script" not in html.lower() and "http://" not in html and "https://" not in html and "<style" in html.lower()
    diff_section = (rep.get("sections") or {}).get("diff") or {}
    layers_ok = all(k in diff_section for k in ("file", "object", "electrical", "intent"))
    evidence_keys = set((rep.get("evidence") or {}).keys())
    evidence_ok = {"bom", "netlist", "intent", "regression"} <= evidence_keys
    summary = rep.get("summary") or {}
    summary_ok = all(summary.get(name) == PASS for name in ("intent", "regression", "global", "protected", "diff", "trace"))
    ok = bool(rep.get("state") == PASS and all(files.values()) and self_contained and layers_ok and evidence_ok and summary_ok)
    return _res(
        PASS if ok else FAIL,
        f"verify state={rep.get('state')} sections={summary}; report files={sum(files.values())}/{len(files)}; html self-contained={self_contained}",
        {
            "summary": summary,
            "files": files,
            "layers": sorted(k for k in ("file", "object", "electrical", "intent") if k in diff_section),
            "evidence": sorted(evidence_keys),
            "htmlSelfContained": self_contained,
            "outDir": str(out_dir),
        },
    )


def _check_g8(ctx: Ctx) -> dict[str, Any]:
    from . import export as export_mod

    ref = ctx.t1_reference()
    out_csv = ctx.artifact_dir("export") / "bom.csv"
    rep = export_mod.export_bom(
        project=ref["copy"],
        after=ref["after"],
        before=ref["before"],
        changeset=ref["changeset"],
        out=str(out_csv),
        exe=ctx.exe,
    )
    added_refs = list((ref["tx"].get("diff") or {}).get("components", {}).get("added") or [])
    designators = set(rep["bom"]["designators"])
    added_in_csv = sorted(r for r in added_refs if r in designators)
    skips = {s.get("artifact"): s.get("state") for s in rep.get("skips") or []}
    delta = rep.get("delta") or {}
    dcheck = rep.get("deltaCheck") or {}
    ok = bool(
        rep.get("ok")
        and rep["bom"]["rows"] > 0
        and rep["bom"]["bytes"] > 0
        and Path(rep["bom"]["path"]).is_file()
        and dcheck.get("state") == PASS
        and len(added_in_csv) == len(added_refs)
        and skips.get("gerber") == SKIP
        and skips.get("step") == SKIP
    )
    return _res(
        PASS if ok else FAIL,
        f"BOM CSV rows={rep['bom']['rows']} designators={rep['bom']['designatorCount']}; delta {delta.get('add')}+/{delta.get('remove')}-/{delta.get('replace')}~ vs bom_delta={dcheck.get('state')}; gerber/step=SKIP",
        {
            "bom": {k: rep["bom"][k] for k in ("source", "path", "bytes", "sha256", "rows", "designatorCount")},
            "delta": {k: delta.get(k) for k in ("add", "remove", "replace")} if delta else None,
            "deltaCheck": dcheck,
            "addedRefs": added_refs,
            "addedRefsInCsv": added_in_csv,
            "consistency": rep.get("consistency"),
            "skips": rep.get("skips"),
        },
    )


# ---------------------------------------------------------------------------
# G9-G13
# ---------------------------------------------------------------------------


def _check_g9(ctx: Ctx) -> dict[str, Any]:
    suite_path = ctx.cases_dir / "intent"
    if not suite_path.is_dir():
        return _res(SKIP, f"intent fixture suite not found: {suite_path}", reason="fixtures missing")
    suite = intenttest.load_fixture_suite(suite_path)
    rep = intenttest.run_fixture_suite(suite)
    summary = rep.get("summary") or {}
    ok = bool(
        rep.get("ok")
        and summary.get("total", 0) >= 12
        and summary.get("passed") == summary.get("total")
        and summary.get("typesCovered") == summary.get("typesRequired")
    )
    return _res(
        PASS if ok else FAIL,
        f"{summary.get('passed')}/{summary.get('total')} fixtures pass; assertion types covered {summary.get('typesCovered')}/{summary.get('typesRequired')}",
        {"summary": summary, "types": rep.get("types")},
    )


def _check_g10(ctx: Ctx) -> dict[str, Any]:
    base = ctx.baseline()
    raised: EirError | None = None
    doc = None
    try:
        doc = planner.plan_changeset(base, ORPHAN_REQUEST, round_no=1, changeset_id="CS-ST-ORPHAN")
    except EirError as exc:
        raised = exc
    ok = raised is not None and raised.code == E_ORPHAN_COMPONENT and raised.exit_code == EXIT_INVALID_INPUT and doc is None
    return _res(
        PASS if ok else FAIL,
        f"orphan request rejected with {raised.code if raised else 'no error'}" + (f" (exit {raised.exit_code})" if raised else ""),
        {"request": ORPHAN_REQUEST, "error": {"code": raised.code, "exitCode": raised.exit_code, "message": raised.message} if raised else None},
    )


def _check_g11(ctx: Ctx) -> dict[str, Any]:
    report = ctx.t1_loop()
    rounds = (report.get("trajectory") or {}).get("rounds") or []
    problems: list[str] = []
    if len(rounds) < 2:
        problems.append(f"trajectory has {len(rounds)} round(s), need >= 2")
    diag = (rounds[0].get("diagnosis") or {}) if rounds else {}
    required = ("code", "rule", "severity", "message", "evidence", "fix_hint", "closure")
    missing = [k for k in required if k not in diag]
    if missing:
        problems.append(f"round-1 diagnosis missing keys: {missing}")
    closure = diag.get("closure") if isinstance(diag, dict) else None
    if not isinstance(closure, dict) or not all(k in closure for k in ("blocks", "refs", "nets")):
        problems.append("diagnosis.closure must have blocks/refs/nets")
    fed = bool(rounds) and len(rounds) >= 2 and rounds[1].get("inputDiagnosis") == diag
    if not fed:
        problems.append("round-2 inputDiagnosis does not equal round-1 diagnosis")
    if len(rounds) >= 2 and (rounds[1].get("outcome") or {}).get("state") != "COMMITTED":
        problems.append("round 2 did not commit")
    ok = not problems
    return _res(
        PASS if ok else FAIL,
        "diagnosis has {code, rule, severity, message, evidence, fix_hint, closure} and is fed to round 2"
        if ok
        else "; ".join(problems),
        {
            "diagnosisKeys": sorted(diag.keys()) if isinstance(diag, dict) else [],
            "rule": diag.get("rule") if isinstance(diag, dict) else None,
            "failedCount": diag.get("failedCount") if isinstance(diag, dict) else None,
            "closure": closure,
            "fedToRound2": fed,
            "round2Outcome": (rounds[1].get("outcome") or {}).get("state") if len(rounds) > 1 else None,
        },
    )


def _check_g12(ctx: Ctx) -> dict[str, Any]:
    base = ctx.baseline()
    members = _members_of(ctx.blocks_doc(), "BUZZER_DRIVER")
    if not members:
        return _res(FAIL, "baseline blocks.yaml has no BUZZER_DRIVER members")
    after = remove_components_from_snapshot(base, members)
    rep = regression.run_regression(ctx.suite_doc(), after)
    tests = rep.get("tests") or []
    states = {t.get("id"): t.get("state") for t in tests}
    ok = bool(rep.get("state") == PASS and tests and all(t.get("state") == PASS for t in tests))
    return _res(
        PASS if ok else FAIL,
        f"after removing BUZZER_DRIVER members {members}: regression {sum(1 for s in states.values() if s == PASS)}/{len(states)} PASS",
        {"removedRefs": members, "state": rep.get("state"), "tests": states},
    )


def _check_g13(ctx: Ctx) -> dict[str, Any]:
    base = ctx.baseline()
    after = remove_components_from_snapshot(base, ["C2"])
    rep = regression.run_regression(ctx.suite_doc(), after)
    tests = rep.get("tests") or []
    states = {t.get("id"): t.get("state") for t in tests}
    others_ok = all(state == PASS for tid, state in states.items() if tid != "RG-LDO")
    ok = bool(rep.get("state") == FAIL and states.get("RG-LDO") == FAIL and others_ok)
    return _res(
        PASS if ok else FAIL,
        f"after removing C2: RG-LDO={states.get('RG-LDO')} others={ {k: v for k, v in states.items() if k != 'RG-LDO'} }",
        {"removedRefs": ["C2"], "state": rep.get("state"), "tests": states},
    )


# ---------------------------------------------------------------------------
# G14-G22
# ---------------------------------------------------------------------------


def _check_g14(ctx: Ctx) -> dict[str, Any]:
    r1 = ctx.t1_plan()["r1"]
    copy = ctx.fresh_copy("g14-rollback")
    baseline_raw = snapshot_mod.raw_hash(copy)
    raised: EirError | None = None
    try:
        ctx.apply(copy, r1)
    except EirError as exc:
        raised = exc
    detail = (raised.detail if raised else {}) or {}
    raw_after = snapshot_mod.raw_hash(copy)
    checks = {
        "error_raised": raised is not None,
        "errorCode_postcondition": raised is not None and raised.code in (E_POSTCONDITION_FAILED, E_REPLAY_MISMATCH),
        "rolledBack_true": detail.get("rolledBack") is True,
        "terminal_rolled_back": detail.get("terminal") == "rolled_back",
        "raw_hash_equal": raw_after == baseline_raw,
        "restoredRawHash_equal": detail.get("restoredRawHash") == baseline_raw,
    }
    ok = all(checks.values())
    return _res(
        PASS if ok else FAIL,
        f"natural failure -> {raised.code if raised else 'none'}; raw_hash restored byte-identical={checks['raw_hash_equal']}",
        {
            "checks": checks,
            "error": {"code": raised.code, "exitCode": raised.exit_code, "message": raised.message} if raised else None,
            "baselineRawHash": baseline_raw,
            "afterRawHash": raw_after,
            "restoredRawHash": detail.get("restoredRawHash"),
        },
    )


def _check_g15(ctx: Ctx) -> dict[str, Any]:
    full = ctx.verify_full()
    rep = full["report"]
    trace = rep.get("trace") or {}
    proofs = trace.get("proofs") or {}
    proof_states = {name: (proofs.get(name) or {}).get("state") for name in ("readback", "hash", "netlist")}
    files = trace.get("files") or {}
    out_dir = Path(full["outDir"])
    file_ok = {name: bool(files.get(name)) and (out_dir / str(files.get(name))).is_file() for name in ("readback", "hash", "netlist")}
    ok = bool(trace.get("state") == PASS and all(state == PASS for state in proof_states.values()) and all(file_ok.values()))
    return _res(
        PASS if ok else FAIL,
        f"trace state={trace.get('state')} proofs={proof_states}",
        {"proofStates": proof_states, "files": file_ok, "outDir": str(out_dir)},
    )


def _check_g16(ctx: Ctx) -> dict[str, Any]:
    manifest = ctx.manifest()
    base = ctx.baseline()
    problems: list[str] = []
    caps = manifest.get("capabilities") or {}
    for name, entry in caps.items():
        if entry.get("state") not in ("available", "unavailable", "unknown"):
            problems.append(f"capability {name} has invalid state {entry.get('state')!r}")
        if not isinstance(entry.get("critical"), bool):
            problems.append(f"capability {name} has no critical flag")
    if manifest.get("schema") != capabilities_mod.SCHEMA:
        problems.append("manifest schema mismatch")
    blocked_critical = (manifest.get("blockedBy") or {}).get("criticalCapabilities") or []
    if blocked_critical:
        problems.append(f"critical capabilities not available: {blocked_critical}")
    degraded_names = {(d.get("capability") if isinstance(d, dict) else d) for d in (manifest.get("degraded") or [])}
    not_available = {name for name, entry in caps.items() if entry.get("state") != "available"}
    if not not_available <= degraded_names:
        problems.append(f"silent degradation: {sorted(not_available - degraded_names)}")

    # positive: real baseline + probed manifest must not be blocked
    positive = verify_mod.verify_snapshots(base, blocks=ctx.blocks_doc(), capabilities=manifest, checks=["intent", "global"])
    if positive.get("state") != PASS:
        problems.append(f"positive verify with probed manifest: state={positive.get('state')}")
    if positive.get("blockedBy", {}).get("criticalSkips"):
        problems.append("positive verify reported critical skips")

    # negative: an assertion declaring a capability that is critical and unavailable
    block_members = _members_of(ctx.blocks_doc(), "POWER_INDICATOR") or ["R1", "LED1"]
    synthetic_blocks = {
        "version": 1,
        "blocks": [
            {
                "id": "POWER_INDICATOR",
                "members": block_members,
                "ports": [
                    {"id": "VIN", "net": "3V3", "role": "supply"},
                    {"id": "GND", "net": "GND", "role": "ground"},
                ],
                "requires": [
                    {
                        "id": "netlist_backed",
                        "assert": {
                            "type": "nets_not_equivalent",
                            "a": {"port": "VIN"},
                            "b": {"port": "GND"},
                            "capability": "netlist.export",
                        },
                    }
                ],
            }
        ],
    }
    degraded_manifest = json.loads(json.dumps(manifest))
    entry = degraded_manifest["capabilities"].setdefault("netlist.export", {"critical": True})
    entry.update({"state": "unavailable", "critical": True, "reason": "injected for G16 self-test"})
    blocked = verify_mod.verify_snapshots(base, blocks=synthetic_blocks, capabilities=degraded_manifest, checks=["intent"])
    intent_section = (blocked.get("sections") or {}).get("intent") or {}
    first = (intent_section.get("results") or [{}])[0]
    neg_checks = {
        "state_BLOCKED": blocked.get("state") == "BLOCKED",
        "exitCode_2": blocked.get("exitCode") == EXIT_BLOCKED,
        "intent_SKIP": intent_section.get("state") == SKIP,
        "result_SKIP_with_capability": first.get("state") == SKIP and first.get("capability") == "netlist.export",
        "degraded_lists_capability": any(
            isinstance(d, dict) and d.get("capability") == "netlist.export" for d in blocked.get("degraded") or []
        ),
        "blockedBy_criticalSkips": bool(blocked.get("blockedBy", {}).get("criticalSkips"))
        and blocked["blockedBy"]["criticalSkips"][0].get("capability") == "netlist.export",
    }
    if not all(neg_checks.values()):
        problems.append(f"critical-SKIP scenario failed: {[k for k, v in neg_checks.items() if not v]}")
    ok = not problems
    return _res(
        PASS if ok else FAIL,
        "capabilities tri-state + critical flags + degraded listed + critical SKIP -> BLOCKED(2)" if ok else "; ".join(problems),
        {
            "capabilities": {name: {"state": e.get("state"), "critical": e.get("critical")} for name, e in caps.items()},
            "degraded": sorted(degraded_names),
            "positiveVerify": {"state": positive.get("state"), "summary": positive.get("summary")},
            "negativeScenario": neg_checks,
        },
    )


def _check_g17(ctx: Ctx) -> dict[str, Any]:
    report = ctx.t1_loop()
    rounds = (report.get("trajectory") or {}).get("rounds") or []
    per_round = [
        {
            "round": r.get("round"),
            "state": (r.get("outcome") or {}).get("state"),
            "errorCode": (r.get("outcome") or {}).get("errorCode"),
            "failed": _failed_names(r),
            "diagnosisSignature": r.get("diagnosisSignature"),
        }
        for r in rounds
    ]
    first_fail = bool(per_round) and per_round[0]["state"] == "ROLLED_BACK" and bool(per_round[0]["failed"])
    last_commit = len(per_round) >= 2 and per_round[-1]["state"] == "COMMITTED"
    ok = bool(report.get("state") == "PASSED" and report.get("ok") is True and report.get("rounds", 0) >= 2 and first_fail and last_commit)
    return _res(
        PASS if ok else FAIL,
        f"rounds={report.get('rounds')} r1:{(per_round[0]['failed'] if per_round else None) or '?'}-FAIL -> r{len(per_round)}:{per_round[-1]['state'] if per_round else '?'}",
        {"state": report.get("state"), "rounds": report.get("rounds"), "perRound": per_round},
    )


def _check_g18(ctx: Ctx) -> dict[str, Any]:
    report = ctx.e4_loop()
    rounds = (report.get("trajectory") or {}).get("rounds") or []
    restored = report.get("restored") or {}
    states = [(r.get("outcome") or {}).get("state") for r in rounds]
    checks = {
        "state_NOT_CONVERGED": report.get("state") == "NOT_CONVERGED",
        "not_converged_flag": report.get("notConverged") is True,
        "ok_false": report.get("ok") is False,
        "rounds_eq_3": report.get("rounds") == 3 and len(states) == 3,
        "code_NOT_CONVERGING": report.get("code") == E_NOT_CONVERGING,
        "exitCode_1": report.get("exitCode") == EXIT_FAIL,
        "blockedBy_reported": bool(report.get("blockedBy")),
        "all_rounds_rolled_back": all(s == "ROLLED_BACK" for s in states),
        "restored_equal": restored.get("equal") is True,
        "restored_raw_matches_before": bool(restored.get("rawHash")) and restored.get("rawHash") == restored.get("beforeRawHash"),
    }
    ok = all(checks.values())
    return _res(
        PASS if ok else FAIL,
        f"rounds={report.get('rounds')} code={report.get('code')} blockedBy={report.get('blockedBy')} restored.equal={restored.get('equal')}",
        {
            "checks": checks,
            "rounds": states,
            "failureCounts": [len(r.get("failedAssertions") or []) for r in rounds],
            "blockedBy": report.get("blockedBy"),
            "restored": restored,
        },
    )


def _check_g19(ctx: Ctx) -> dict[str, Any]:
    t1 = ctx.t1_loop()
    copy = ctx.fresh_copy("g19-replay")
    trajectory = t1.get("trajectory") or {}
    rep = loop_mod.replay_trajectory(
        copy,
        trajectory,
        blocks=ctx.blocks_str(),
        suite=ctx.suite_str(),
        exe=ctx.exe,
        backup_root=str(ctx.backups()),
    )
    results = rep.get("results") or []
    summary = [
        {
            "round": r.get("round"),
            "ok": r.get("ok"),
            "expectedState": (r.get("expected") or {}).get("outcome"),
            "actualState": (r.get("actual") or {}).get("state"),
            "rawHashEqual": r.get("rawHashEqual"),
            "semanticMatches": r.get("semanticMatches"),
            "postconditionsMatch": r.get("postconditionsMatch"),
        }
        for r in results
    ]
    ok = bool(
        rep.get("ok") is True
        and rep.get("rounds") == len(trajectory.get("rounds") or [])
        and results
        and all(r.get("ok") for r in results)
    )
    return _res(
        PASS if ok else FAIL,
        f"replay ok={rep.get('ok')} rounds={rep.get('rounds')} allMatch={all(r.get('ok') for r in results) if results else False}",
        {"state": rep.get("state"), "rounds": rep.get("rounds"), "results": summary},
    )


def _check_g20(ctx: Ctx) -> dict[str, Any]:
    checks: dict[str, bool] = {}
    evidence: dict[str, Any] = {}

    # (1) monotonicity: E4 failure counts 2 -> 1 -> 1 triggers E_NOT_CONVERGING
    e4 = ctx.e4_loop()
    e4_rounds = (e4.get("trajectory") or {}).get("rounds") or []
    counts = [len(r.get("failedAssertions") or []) for r in e4_rounds]
    checks["monotonicity_stop"] = bool(
        e4.get("state") == "NOT_CONVERGED"
        and e4.get("code") == E_NOT_CONVERGING
        and len(counts) >= 3
        and counts[1] < counts[0]
        and counts[2] >= counts[1]
    )
    evidence["monotonicity"] = {"code": e4.get("code"), "failureCounts": counts, "blockedBy": e4.get("blockedBy")}

    # (2) same diagnosis signature two rounds in a row stops immediately
    stuck_copy = ctx.fresh_copy("g20-stuck")

    def stuck_plan(base, request, *, diagnosis=None, round_no=1, changeset_id=None, **_kw):
        return planner.plan_changeset(base, request, diagnosis=None, round_no=1, changeset_id=changeset_id)

    stuck = loop_mod.run_loop(
        stuck_copy,
        T1_REQUEST,
        blocks=ctx.blocks_str(),
        suite=ctx.suite_str(),
        max_iters=5,
        plan_fn=stuck_plan,
        exe=ctx.exe,
        out_dir=str(ctx.artifact_dir("loop-g20-stuck")),
        backup_root=str(ctx.backups()),
    )
    s_rounds = (stuck.get("trajectory") or {}).get("rounds") or []
    sigs = [r.get("diagnosisSignature") for r in s_rounds]
    checks["same_signature_stop"] = bool(
        stuck.get("state") == "NOT_CONVERGED"
        and stuck.get("code") == E_SIGNATURE_STUCK
        and len(s_rounds) == 2
        and sigs[0]
        and sigs[0] == sigs[1]
    )
    evidence["sameSignature"] = {"code": stuck.get("code"), "rounds": stuck.get("rounds"), "signatures": sigs}

    # (3) fix round outside the failed-assertion closure is rejected before any write
    closure_copy = ctx.fresh_copy("g20-closure")

    def closure_plan(base, request, *, diagnosis=None, round_no=1, changeset_id=None, **_kw):
        if round_no == 1:
            return planner.plan_changeset(base, request, diagnosis=None, round_no=1, changeset_id=changeset_id)
        return {
            "schema": changeset_mod.SCHEMA,
            "changesetId": changeset_id or "CS-ST-CLOSURE-R2",
            "round": 2,
            "request": request,
            "baseline": {
                "projectId": base["project"]["projectId"],
                **{k: base["hashes"][k] for k in changeset_mod.BASELINE_HASH_KEYS},
            },
            "preconditions": [{"type": "editor_active", "kind": "schematic"}],
            "operations": [{"seq": 1, "op": "set_property", "ref": "C1", "properties": {"Value": "22uF"}}],
            "protectedObjects": [],
            "blockUpdates": [],
            "postconditions": [],
        }

    clash = loop_mod.run_loop(
        closure_copy,
        T1_REQUEST,
        blocks=ctx.blocks_str(),
        suite=ctx.suite_str(),
        max_iters=3,
        plan_fn=closure_plan,
        exe=ctx.exe,
        out_dir=str(ctx.artifact_dir("loop-g20-closure")),
        backup_root=str(ctx.backups()),
    )
    c_rounds = (clash.get("trajectory") or {}).get("rounds") or []
    checks["closure_rejected_zero_write"] = bool(
        clash.get("state") == "INVALID"
        and clash.get("code") == E_OUT_OF_CLOSURE
        and clash.get("exitCode") == EXIT_INVALID_INPUT
        and len(c_rounds) == 2
        and c_rounds[1].get("changeset") is None
        and (c_rounds[1].get("outcome") or {}).get("errorCode") == E_OUT_OF_CLOSURE
        and (clash.get("restored") or {}).get("equal") is True
    )
    evidence["closure"] = {
        "state": clash.get("state"),
        "code": clash.get("code"),
        "exitCode": clash.get("exitCode"),
        "rounds": clash.get("rounds"),
        "round2Changeset": c_rounds[1].get("changeset") if len(c_rounds) > 1 else None,
        "round2Outcome": (c_rounds[1].get("outcome") or {}).get("state") if len(c_rounds) > 1 else None,
        "restoredEqual": (clash.get("restored") or {}).get("equal"),
    }
    ok = all(checks.values())
    return _res(
        PASS if ok else FAIL,
        "monotonicity + same-signature stop + closure rejection all verified" if ok else f"failed controls: {[k for k, v in checks.items() if not v]}",
        {"checks": checks, **evidence},
    )


def _check_g21(ctx: Ctx) -> dict[str, Any]:
    r1 = ctx.t1_plan()["r1"]
    copy = ctx.fresh_copy("g21-rollback-fail")
    backup_root = ctx.tmp_root / "g21-backups"
    baseline_raw = snapshot_mod.raw_hash(copy)
    raised: EirError | None = None
    try:
        ctx.apply(copy, r1, inject="rollback_fail", backup_root=backup_root)
    except EirError as exc:
        raised = exc
    detail = (raised.detail if raised else {}) or {}
    backup_path = Path(str(detail.get("backupDir") or ""))
    backup_exists = bool(detail.get("backupDir")) and backup_path.is_dir() and any(backup_path.iterdir())
    raw_after = snapshot_mod.raw_hash(copy)
    checks = {
        "error_E_ROLLBACK_FAILED": raised is not None and raised.code == E_ROLLBACK_FAILED,
        "exitCode_4": raised is not None and raised.exit_code == EXIT_ROLLBACK_FAILED,
        "exitCode_distinct_from_1_2": raised is not None and raised.exit_code not in (EXIT_FAIL, EXIT_BLOCKED),
        "terminal_rollback_failed": detail.get("terminal") == "rollback_failed",
        "backup_kept": backup_exists,
        "project_not_restored": raw_after != baseline_raw,
    }
    ok = all(checks.values())
    return _res(
        PASS if ok else FAIL,
        f"injected rollback failure -> exit {raised.exit_code if raised else '?'} terminal={detail.get('terminal')}; backup kept={backup_exists}",
        {
            "checks": checks,
            "backupDir": detail.get("backupDir"),
            "changesetFailure": detail.get("changesetFailure"),
            "baselineRawHash": baseline_raw,
            "afterRawHash": raw_after,
        },
    )


def _check_g22(ctx: Ctx) -> dict[str, Any]:
    copy = ctx.fresh_copy("g22-golden")
    rep = golden.run_golden(copy, exe=ctx.exe, blocks_path=ctx.blocks_str())
    he = rep.get("hashEquality") or {}
    written = rep.get("writtenBack") or {}
    requested = int(written.get("requested") or 0)
    written_n = int(written.get("written") or 0)
    checks = {
        "ok": rep.get("ok") is True,
        "state_PASS": rep.get("state") == "PASS",
        "semanticEqual": rep.get("semanticEqual") is True,
        "semantic_hash_unchanged": he.get("semantic") is True,
        "intent_hash_unchanged": he.get("intent") is True,
        "protected_hash_unchanged": he.get("protected") is True,
        "writeback_complete": requested > 0 and written_n == requested and not (written.get("errors") or []),
        "save_ok": written.get("saveOk") is True,
    }
    ok = all(checks.values())
    return _res(
        PASS if ok else FAIL,
        f"golden round-trip semantic_hash unchanged={checks['semantic_hash_unchanged']} written={written_n}/{requested} rawEqual={rep.get('rawEqual')}",
        {
            "checks": checks,
            "hashEquality": he,
            "writtenBack": {k: written.get(k) for k in ("requested", "written", "saveOk", "errors")},
            "rawEqual": rep.get("rawEqual"),
        },
    )


# ---------------------------------------------------------------------------
# E1-E7
# ---------------------------------------------------------------------------


def _check_e1(ctx: Ctx) -> dict[str, Any]:
    base = ctx.baseline()
    raised: EirError | None = None
    doc = None
    try:
        doc = planner.plan_changeset(base, E1_REQUEST, round_no=1, changeset_id="CS-ST-E1")
    except EirError as exc:
        raised = exc
    ok = raised is not None and raised.code == E_NOT_SUPPORTED and raised.exit_code == EXIT_INVALID_INPUT and doc is None
    return _res(
        PASS if ok else FAIL,
        f"out-of-scope request -> {raised.code if raised else 'no error'} (exit {raised.exit_code if raised else '?'}), no changeset",
        {"request": E1_REQUEST, "error": {"code": raised.code, "exitCode": raised.exit_code, "detail": raised.detail} if raised else None},
    )


def _check_e2(ctx: Ctx) -> dict[str, Any]:
    base = ctx.baseline()
    copy = ctx.fresh_copy("e2-unresolvable")
    spec = {
        "operations": [
            {
                "seq": 1,
                "op": "ensure_component",
                "ref": "U2",
                "libraryUuid": planner.DEFAULT_LIBRARY_UUID,
                "name": UNRESOLVABLE_PART,
                "at": [520, 300],
            }
        ],
        "blockUpdates": [{"block": "LDO_RAIL", "addMembers": ["U2"]}],
        "protectedObjects": [{"kind": "footprint", "ref": "J1"}],
    }
    changeset = planner.plan_changeset(base, T1_REQUEST, round_no=1, changeset_id="CS-ST-E2", spec=spec)
    raw_before = snapshot_mod.raw_hash(copy)
    raised: EirError | None = None
    try:
        ctx.apply(copy, changeset)
    except EirError as exc:
        raised = exc
    detail = (raised.detail if raised else {}) or {}
    raw_after = snapshot_mod.raw_hash(copy)
    targets = detail.get("targets") or []
    candidates = (targets[0].get("candidates") if targets else None) or []
    candidate_names = [c.get("name") for c in candidates if isinstance(c, dict)]
    checks = {
        "error_E_UNRESOLVABLE": raised is not None and raised.code == E_UNRESOLVABLE,
        "exitCode_3": raised is not None and raised.exit_code == EXIT_INVALID_INPUT,
        "stage_preflight": detail.get("stage") == "preflight",
        "writes_zero": detail.get("writes") == 0,
        "zero_write_on_disk": raw_after == raw_before,
        "candidates_listed": len(candidate_names) > 0,
        "candidate_mentions_family": any(UNRESOLVABLE_PART.rsplit("-", 1)[0] in str(n) for n in candidate_names),
    }
    ok = all(checks.values())
    return _res(
        PASS if ok else FAIL,
        f"{raised.code if raised else 'no error'} (exit {raised.exit_code if raised else '?'}) target={UNRESOLVABLE_PART} candidates={candidate_names} writes=0",
        {
            "checks": checks,
            "part": UNRESOLVABLE_PART,
            "candidates": candidate_names,
            "fallbackKeyword": targets[0].get("fallbackKeyword") if targets else None,
            "rawBefore": raw_before,
            "rawAfter": raw_after,
        },
    )


# ---------------------------------------------------------------------------
# M1-M3
# ---------------------------------------------------------------------------


def _check_m1(ctx: Ctx) -> dict[str, Any]:
    state = ctx.matrix_for_models()
    if state.get("state") == SKIP:
        return _res(SKIP, state.get("reason") or "no real model providers", reason=state.get("reason"), evidence={"configured": state.get("configured")})
    if state.get("state") == FAIL:
        return _res(FAIL, state.get("reason") or "matrix failed", state.get("detail"))
    rep = state["report"]
    summary = rep.get("summary") or {}
    passed = summary.get("providersPassedAllCases") or []
    ok = bool(summary.get("baselineMet") and len(passed) >= ctx.min_providers)
    return _res(
        PASS if ok else FAIL,
        f"providers passing all cases: {passed} ({len(passed)}/{ctx.min_providers} required); bonus(>=3)={summary.get('bonusMet')}",
        {
            "summary": summary,
            "cells": [
                {
                    "case": c.get("case"),
                    "provider": c.get("provider"),
                    "providerName": c.get("providerName"),
                    "providerVersion": c.get("providerVersion"),
                    "state": c.get("state"),
                    "passed": c.get("passed"),
                    "rounds": c.get("rounds"),
                }
                for c in rep.get("cells") or []
            ],
            "outDir": state.get("outDir"),
        },
    )


def _matrix_done(ctx: Ctx) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    state = ctx.matrix_for_models()
    if state.get("state") == "DONE":
        return state["report"], state
    return None, state


def _check_m2(ctx: Ctx) -> dict[str, Any]:
    rep, state = _matrix_done(ctx)
    if rep is None:
        return _res(SKIP, state.get("reason") or "matrix not run (no real model providers)", reason=state.get("reason"))
    out_dir = Path(state["outDir"])
    missing: list[str] = []
    cells = rep.get("cells") or []
    for cell in cells:
        # Do NOT use Path.with_suffix here: provider ids may contain dots (e.g.
        # "glm-5.3-flash"), where with_suffix replaces ".3-flash" -> looks for "glm-5.log"
        # instead of the actual "glm-5.3-flash.log" written by the matrix runner.
        log_dir = out_dir / "logs" / str(cell.get("case"))
        name = str(cell.get("provider"))
        log_file = log_dir / f"{name}.log"
        json_file = log_dir / f"{name}.json"
        if not log_file.is_file() or log_file.stat().st_size == 0:
            missing.append(f"{cell.get('case')}/{cell.get('provider')}: log")
        if not json_file.is_file():
            missing.append(f"{cell.get('case')}/{cell.get('provider')}: json")
            continue
        try:
            doc = json.loads(json_file.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            missing.append(f"{cell.get('case')}/{cell.get('provider')}: invalid json")
            continue
        for key in ("providerName", "providerVersion", "durationMs", "exitCode", "providerCalls"):
            if key not in doc:
                missing.append(f"{cell.get('case')}/{cell.get('provider')}: missing {key}")
    ok = bool(cells and not missing and rep.get("recorded") is True)
    return _res(
        PASS if ok else FAIL,
        f"recorded per-cell logs for {len(cells)} cell(s); missing/incomplete={len(missing)}",
        {"cells": len(cells), "recorded": rep.get("recorded"), "missing": missing, "outDir": str(out_dir)},
    )


def _check_m3(ctx: Ctx) -> dict[str, Any]:
    rep, state = _matrix_done(ctx)
    if rep is None:
        return _res(SKIP, state.get("reason") or "matrix not run (no real model providers)", reason=state.get("reason"))
    commit = rep.get("commit")
    case_set = rep.get("caseSet") or {}
    ok = bool(commit and case_set.get("hash") and rep.get("cells"))
    return _res(
        PASS if ok else FAIL,
        f"same commit={str(commit)[:12]} dirty={rep.get('workingTreeDirty')} caseSet={str(case_set.get('hash') or '')[:24]}",
        {
            "commit": commit,
            "workingTreeDirty": rep.get("workingTreeDirty"),
            "caseSetHash": case_set.get("hash"),
            "cells": len(rep.get("cells") or []),
        },
    )


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CheckSpec:
    id: str
    title: str
    needs_project: bool
    fn: Callable[[Ctx], dict[str, Any]]


def _registry() -> dict[str, CheckSpec]:
    specs: list[CheckSpec] = [
        CheckSpec("P1", "客户端版本≥4.1.118 且 CLI 可用", False, _check_p1),
        CheckSpec("P2", "编辑器桥接在线且版本一致", False, _check_p2),
        CheckSpec("P3", "激活编辑器为原理图（activeKind=schematic）", True, _check_p3),
        CheckSpec("P4", "本地文件夹工程（local-folder）", True, _check_p4),
        CheckSpec("G1", "快照 + 四哈希（两次运行一致）", True, _check_g1),
        CheckSpec("G2", "需求→合规 changeset（7 op 枚举、新器件归块）", True, _check_g2),
        CheckSpec("G3", "基线漂移拦截 E_BASELINE_DRIFT（零写入）", True, _check_g3),
        CheckSpec("G4", "变更单离线重放（BOM/网表/哈希一致率 100%）", True, _check_g4),
        CheckSpec("G5", "改动最小化（未触碰器件 UUID 与网络端点集合不变）", True, _check_g5),
        CheckSpec("G6", "保护对象未被触碰（protected_hash 改前=改后）", True, _check_g6),
        CheckSpec("G7", "差异报告（四层差异 + 四段证据 + report 四件套）", True, _check_g7),
        CheckSpec("G8", "BOM 导出与 bom_delta 一致；Gerber/STEP SKIP", True, _check_g8),
        CheckSpec("G9", "断言可判定（I1–I6 正反例 + 6 类覆盖）", False, _check_g9),
        CheckSpec("G10", "新增器件必须归块（E_ORPHAN_COMPONENT）", True, _check_g10),
        CheckSpec("G11", "诊断可回喂（结构化诊断作为下一轮输入）", True, _check_g11),
        CheckSpec("G12", "删除不破坏保留功能（T2 回归全 PASS）", True, _check_g12),
        CheckSpec("G13", "反例能捕获破坏（去 C2 → RG-LDO FAIL）", True, _check_g13),
        CheckSpec("G14", "回滚逐字节一致（E3 自然失败）", True, _check_g14),
        CheckSpec("G15", "三证齐备（readback / hash / netlist + 文件）", True, _check_g15),
        CheckSpec("G16", "能力三态与降级（critical SKIP → BLOCKED）", True, _check_g16),
        CheckSpec("G17", "自主纠错 ≥1 轮（T1 rounds>=2，r1 FAIL → rN COMMITTED）", True, _check_g17),
        CheckSpec("G18", "收敛有界（E4 rounds=3，回滚且 raw_hash=before）", True, _check_g18),
        CheckSpec("G19", "轨迹可复现（replay 逐轮一致）", True, _check_g19),
        CheckSpec("G20", "收敛控制（单调性 / 同签名 / 闭包越界拒绝）", True, _check_g20),
        CheckSpec("G21", "回滚失败独立终态（exit 4，保留备份）", True, _check_g21),
        CheckSpec("G22", "Golden 回环（semantic_hash 不变）", True, _check_g22),
        CheckSpec("E1", "越界请求拒绝（E_NOT_SUPPORTED）", True, _check_e1),
        CheckSpec("E2", "器件不可解析（E_UNRESOLVABLE，列候选，零写入）", True, _check_e2),
        CheckSpec("E3", "中途失败回滚（同 G14）", True, _check_g14),
        CheckSpec("E4", "不收敛即停（同 G18）", True, _check_g18),
        CheckSpec("E5", "基线过期拒绝（同 G3）", True, _check_g3),
        CheckSpec("E6", "孤儿器件拒绝（同 G10）", True, _check_g10),
        CheckSpec("E7", "回滚失败独立终态（同 G21）", True, _check_g21),
        CheckSpec("M1", "多模型通过（≥2 家真实模型全部案例 PASS）", False, _check_m1),
        CheckSpec("M2", "运行记录完整（逐格命令/版本/耗时/退出码）", False, _check_m2),
        CheckSpec("M3", "同版本验证（同 commit + 同案例集哈希）", False, _check_m3),
    ]
    return {spec.id: spec for spec in specs}


_CHECKS = _registry()
ALL_IDS: tuple[str, ...] = tuple(_CHECKS)


# ---------------------------------------------------------------------------
# runner + CLI
# ---------------------------------------------------------------------------


def _parse_only(text: str | None) -> list[str]:
    ids: list[str] = []
    for part in str(text or "").split(","):
        part = part.strip()
        if part and part not in ids:
            ids.append(part)
    return ids


def _overall(results: list[dict[str, Any]]) -> tuple[str, int]:
    if any(r["state"] == FAIL for r in results):
        return FAIL, EXIT_FAIL
    if any(r["state"] == SKIP for r in results):
        return SKIP, EXIT_BLOCKED
    return PASS, EXIT_OK


def render_markdown(report: dict[str, Any]) -> str:
    summary = report.get("summary") or {}
    out: list[str] = []
    out.append("# 验收表自检报告（selftest/v1）")
    out.append("")
    out.append(f"- 工程：`{report.get('project')}`")
    out.append(f"- 生成时间：{report.get('generatedAt')}（用时 {report.get('durationMs', 0) / 1000:.1f} s）")
    out.append(
        f"- 结论：**{report.get('state')}**（退出码 {report.get('exitCode')}）— 共 {summary.get('total', 0)} 项："
        f"PASS {summary.get('pass', 0)} / FAIL {summary.get('fail', 0)} / SKIP {summary.get('skip', 0)}"
    )
    out.append("")
    out.append("| ID | 检查项 | 结果 | 说明 | 用时(ms) |")
    out.append("|---|---|---|---|---|")
    for r in report.get("results") or []:
        summary_text = str(r.get("summary") or "").replace("|", "\\|").replace("\n", " ")
        if len(summary_text) > 160:
            summary_text = summary_text[:157] + "..."
        out.append(f"| {r.get('id')} | {r.get('title')} | **{r.get('state')}** | {summary_text} | {r.get('durationMs')} |")
    out.append("")
    failed = [r for r in report.get("results") or [] if r["state"] == FAIL]
    skipped = [r for r in report.get("results") or [] if r["state"] == SKIP]
    if failed:
        out.append("## FAIL 明细")
        out.append("")
        for r in failed:
            out.append(f"- **{r['id']}** {r.get('summary')}")
            if r.get("evidence"):
                text = json.dumps(r["evidence"], ensure_ascii=False)
                out.append(f"  - evidence: `{text[:800]}`")
        out.append("")
    if skipped:
        out.append("## SKIP 明细")
        out.append("")
        for r in skipped:
            out.append(f"- **{r['id']}** {r.get('reason') or r.get('summary')}")
        out.append("")
    return "\n".join(out) + "\n"


def run_selftest(args: argparse.Namespace) -> dict[str, Any]:
    only_ids = _parse_only(getattr(args, "only", None))
    if getattr(args, "all", False) and only_ids:
        raise EirError(E_INVALID_INPUT, "use either --all or --only, not both", exit_code=EXIT_INVALID_INPUT)
    if not getattr(args, "all", False) and not only_ids:
        raise EirError(E_INVALID_INPUT, "pass --all or --only <IDs> (e.g. --only G9,G12,G17)", exit_code=EXIT_INVALID_INPUT)
    ids = list(ALL_IDS) if getattr(args, "all", False) else only_ids
    unknown = [cid for cid in ids if cid not in _CHECKS]
    if unknown:
        raise EirError(
            E_INVALID_INPUT,
            f"unknown acceptance id(s): {unknown}; known: {', '.join(ALL_IDS)}",
            exit_code=EXIT_INVALID_INPUT,
        )
    needs_project = [cid for cid in ids if _CHECKS[cid].needs_project]
    if needs_project and not getattr(args, "project", None):
        raise EirError(
            E_INVALID_INPUT,
            f"these checks need --project <local .eprj3 folder>: {', '.join(needs_project)}",
            exit_code=EXIT_INVALID_INPUT,
        )
    raw_min = getattr(args, "min_providers", 2)
    min_providers = 2 if raw_min is None else int(raw_min)
    if min_providers < 1:
        raise EirError(E_INVALID_INPUT, "--min-providers must be >= 1", exit_code=EXIT_INVALID_INPUT)

    started = time.time()
    ctx = Ctx(
        project=getattr(args, "project", None),
        exe=getattr(args, "exe", None),
        blocks=getattr(args, "blocks", None),
        suite=getattr(args, "suite", None),
        cases_dir=getattr(args, "cases", None),
        providers=getattr(args, "providers", None),
        min_providers=min_providers,
        artifacts=getattr(args, "artifacts", None),
    )
    results: list[dict[str, Any]] = []
    try:
        for cid in ids:
            spec = _CHECKS[cid]
            t0 = time.time()
            try:
                raw = spec.fn(ctx)
            except EirError as exc:
                if exc.code in (E_ADAPTER_UNAVAILABLE, E_LIBRARY_UNAVAILABLE):
                    raw = _res(SKIP, f"{exc.code}: {exc.message}", {"code": exc.code, "detail": exc.detail}, reason=f"{exc.code}: {exc.message}")
                else:
                    raw = _res(FAIL, f"{exc.code}: {exc.message}", {"code": exc.code, "detail": exc.detail}, reason=exc.code)
            except AdapterError as exc:
                raw = _res(SKIP, f"adapter error: {exc}", reason="adapter unavailable")
            except Exception as exc:  # noqa: BLE001
                raw = _res(FAIL, f"unexpected error: {type(exc).__name__}: {exc}", {"exception": type(exc).__name__})
            state = raw.get("state") if raw.get("state") in (PASS, FAIL, SKIP) else FAIL
            record: dict[str, Any] = {
                "id": cid,
                "title": spec.title,
                "state": state,
                "summary": raw.get("summary"),
                "durationMs": int((time.time() - t0) * 1000),
            }
            if raw.get("reason"):
                record["reason"] = raw["reason"]
            if raw.get("evidence") is not None:
                record["evidence"] = raw["evidence"]
            results.append(record)
    finally:
        ctx.cleanup()

    state, exit_code = _overall(results)
    summary = {
        "total": len(results),
        "pass": sum(1 for r in results if r["state"] == PASS),
        "fail": sum(1 for r in results if r["state"] == FAIL),
        "skip": sum(1 for r in results if r["state"] == SKIP),
    }
    return {
        "schema": SCHEMA,
        "ok": state == PASS,
        "state": state,
        "exitCode": exit_code,
        "project": str(ctx.project_index) if ctx.project_index else None,
        "requested": ids,
        "summary": summary,
        "results": results,
        "generatedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "durationMs": int((time.time() - started) * 1000),
    }


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", help="local .eprj3 folder project (copied to temp dirs; never modified)")
    parser.add_argument("--all", action="store_true", help="run every acceptance item (P1-P4, G1-G22, E1-E7, M1-M3)")
    parser.add_argument("--only", help="comma-separated acceptance ids, e.g. G9,G12,G17,P3")
    parser.add_argument("--format", choices=("json", "md"), default="json", help="stdout format (json report or markdown table)")
    parser.add_argument("--out", help="write the JSON report to this path")
    parser.add_argument("--exe", help="path to lceda-pro executable (or env EIR_LCEDA_PRO_EXE)")
    parser.add_argument("--blocks", help="blocks.yaml (default: <cases>/_baseline/blocks.yaml)")
    parser.add_argument("--suite", help="tests.yaml (default: <cases>/_baseline/tests.yaml)")
    parser.add_argument("--cases", help="cases directory (default: repository ./cases)")
    parser.add_argument("--providers", help="providers.yaml for M1-M3 (default: repository ./providers.yaml)")
    parser.add_argument("--min-providers", type=int, default=2, help="M1 baseline: providers that must pass all cases (default 2)")
    parser.add_argument("--artifacts", help="optional directory to keep verify/export/matrix artifacts (default: temp dir)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m eir.selftest", description=__doc__)
    add_arguments(parser)
    return parser


def execute(args: argparse.Namespace) -> int:
    try:
        report = run_selftest(args)
    except EirError as exc:
        print(json.dumps(exc.to_dict(), ensure_ascii=False, indent=2))
        return exc.exit_code
    out = getattr(args, "out", None)
    if out:
        out_path = Path(out).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if getattr(args, "format", "json") == "md":
        print(render_markdown(report))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(report["exitCode"])


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return execute(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
