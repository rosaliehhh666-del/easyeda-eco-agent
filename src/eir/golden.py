"""Golden round-trip test (G22): read -> write back unchanged -> re-read.

The test forces a write-back through the real source API for every component
(``sch_SourcePrimitiveComponent.update`` with the component's own properties,
then ``sch_Document.save()`` + ``waitForPersistReady``) and compares the
semantic hash before and after.  ``raw_hash`` is allowed to change (the editor
may re-serialize the index/manifest); file-level raw changes are reported.
If ``semantic_hash`` changes, or the write-back itself was incomplete, the
project is restored from the pre-test backup and the run is recorded as FAIL.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import executor, snapshot
from .adapter import AdapterError, LcedaCLI, resolve_project_index
from .errors import (
    E_ADAPTER_UNAVAILABLE,
    E_INVALID_INPUT,
    E_OPERATION_FAILED,
    E_PROJECT_NOT_FOUND,
    E_SNAPSHOT_FAILED,
    E_UNSUPPORTED_PROJECT_MODE,
    EXIT_BLOCKED,
    EXIT_FAIL,
    EXIT_INVALID_INPUT,
    EXIT_OK,
    EirError,
)
from .verify import file_diff

SCHEMA = "golden/v1"

_WRITEBACK_JS = r"""
const scope = __SCOPE__;
const designators = __DESIGNATORS__;
const reserved = ['Symbol','SymbolName','Device','DeviceName','Devices','Footprint','FootprintName','Footprints','Unique ID','Designator'];
const id = { projectId: scope.projectId, schematicName: scope.schematicName, pageName: scope.pageName };
const written = [];
const errors = [];
for (const d of designators) {
  try {
    const g = await eda.sch_SourcePrimitiveComponent.get({ ...id, designator: d });
    if (!g || !g.ok) { errors.push({ designator: d, stage: 'get', error: (g && g.error) || 'get failed' }); continue; }
    const props = g.value.properties || {};
    const out = {};
    for (const k of Object.keys(props)) if (!reserved.includes(k)) out[k] = props[k];
    const upd = await eda.sch_SourcePrimitiveComponent.update({ ...id, primitiveId: g.value.primitiveId, properties: out });
    if (!upd || !upd.ok) { errors.push({ designator: d, stage: 'update', error: (upd && upd.error) || 'update failed' }); continue; }
    written.push(d);
  } catch (e) {
    errors.push({ designator: d, stage: 'exception', error: String(e && e.message || e).slice(0, 200) });
  }
}
let saveOk = null;
let saveError = null;
try { saveOk = await eda.sch_Document.save(); } catch (e) { saveError = String(e && e.message || e).slice(0, 200); }
let persist = null;
try {
  const w = await eda.sch_SourceDocument.waitForPersistReady({ projectId: scope.projectId });
  persist = w && typeof w === 'object' ? { ok: !!w.ok, value: w.value || null, error: w.error || null } : { ok: false, error: String(w) };
} catch (e) {
  persist = { ok: false, error: String(e && e.message || e).slice(0, 200) };
}
return {
  ok: errors.length === 0 && written.length === designators.length,
  requested: designators.length,
  written: written.length,
  writtenRefs: written,
  errors: errors,
  saveOk: saveOk,
  saveError: saveError,
  persist: persist
};
"""


def _semantic_view(snapshot_doc: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    comps: dict[str, dict[str, Any]] = {}
    for comp in snapshot_doc.get("components") or []:
        if not isinstance(comp, dict) or not comp.get("ref"):
            continue
        comps[str(comp["ref"])] = {
            "uniqueId": comp.get("uniqueId"),
            "device": comp.get("device"),
            "symbol": comp.get("symbol"),
            "footprint": comp.get("footprint"),
            "value": comp.get("value"),
            "manufacturerPart": comp.get("manufacturerPart"),
            "supplierPart": comp.get("supplierPart"),
            "pinNumbers": list(comp.get("pinNumbers") or []),
        }
    nets: dict[str, dict[str, Any]] = {}
    for net in snapshot_doc.get("nets") or []:
        if isinstance(net, dict) and net.get("identity"):
            nets[str(net["identity"])] = {
                "endpoints": sorted(str(e) for e in (net.get("endpoints") or [])),
                "labels": sorted(str(x) for x in (net.get("labels") or [net.get("label")] if net.get("label") is not None else [])),
            }
    return comps, nets


def compare_roundtrip(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Compare semantic payloads of two snapshots and localize every difference."""
    hb = before.get("hashes") or {}
    ha = after.get("hashes") or {}
    hash_equality = {key: hb.get(key) == ha.get(key) for key in ("raw", "semantic", "intent", "protected")}
    comps_b, nets_b = _semantic_view(before)
    comps_a, nets_a = _semantic_view(after)
    differences: list[dict[str, Any]] = []
    for ref in sorted(set(comps_b) - set(comps_a)):
        differences.append({"kind": "component", "ref": ref, "change": "removed", "before": comps_b[ref]})
    for ref in sorted(set(comps_a) - set(comps_b)):
        differences.append({"kind": "component", "ref": ref, "change": "added", "after": comps_a[ref]})
    for ref in sorted(set(comps_b) & set(comps_a)):
        fields = [field for field in comps_b[ref] if comps_b[ref].get(field) != comps_a[ref].get(field)]
        if fields:
            differences.append(
                {
                    "kind": "component",
                    "ref": ref,
                    "change": "changed",
                    "fields": fields,
                    "before": {field: comps_b[ref].get(field) for field in fields},
                    "after": {field: comps_a[ref].get(field) for field in fields},
                }
            )
    for identity in sorted(set(nets_b) - set(nets_a)):
        differences.append({"kind": "net", "identity": identity, "change": "removed", "before": nets_b[identity]})
    for identity in sorted(set(nets_a) - set(nets_b)):
        differences.append({"kind": "net", "identity": identity, "change": "added", "after": nets_a[identity]})
    display_only = [
        {"identity": identity, "before": nets_b[identity]["labels"], "after": nets_a[identity]["labels"]}
        for identity in sorted(set(nets_b) & set(nets_a))
        if nets_b[identity]["labels"] != nets_a[identity]["labels"]
    ]
    return {
        "hashEquality": hash_equality,
        "semanticEqual": bool(hash_equality["semantic"]),
        "rawEqual": bool(hash_equality["raw"]),
        "differences": differences,
        "displayOnly": display_only,
        "rawFileDiff": file_diff(before, after),
    }


def write_back(
    project_root: Path,
    designators: list[str],
    *,
    exe: str | None = None,
) -> dict[str, Any]:
    """Open headless, rewrite every component's own properties, save, wait for persist."""
    try:
        cli = LcedaCLI(exe)
    except AdapterError as exc:
        raise EirError(E_ADAPTER_UNAVAILABLE, str(exc), exit_code=EXIT_BLOCKED) from exc
    index = resolve_project_index(project_root)
    session_id, prep = executor._open_prepared_session(cli, index)
    try:
        scope = executor._render_scope(prep)
        script = _WRITEBACK_JS.replace(
            "__SCOPE__", json.dumps(scope, ensure_ascii=True, separators=(",", ":"))
        ).replace("__DESIGNATORS__", json.dumps(list(designators), ensure_ascii=True))
        try:
            result = cli.invoke(session_id, script, timeout_ms=300_000)
        except AdapterError as exc:
            raise EirError(E_OPERATION_FAILED, f"golden write-back failed: {exc}", exit_code=EXIT_FAIL) from exc
    finally:
        try:
            cli.close_session(session_id, destroy=True)
        except AdapterError:
            pass
        time.sleep(1.0)
    if not isinstance(result, dict):
        raise EirError(
            E_OPERATION_FAILED,
            f"golden write-back returned unexpected payload: {type(result).__name__}",
            exit_code=EXIT_FAIL,
        )
    return result


def run_golden(
    project: str | Path,
    *,
    exe: str | None = None,
    blocks_path: str | Path | None = None,
) -> dict[str, Any]:
    """Read snapshot -> write back unchanged -> re-read -> compare four hashes."""
    try:
        index = resolve_project_index(project)
    except AdapterError as exc:
        raise EirError(E_PROJECT_NOT_FOUND, str(exc), exit_code=EXIT_INVALID_INPUT) from exc
    if index.suffix.lower() != ".eprj3":
        raise EirError(
            E_UNSUPPORTED_PROJECT_MODE,
            f"only local folder .eprj3 projects are supported: {index}",
            exit_code=EXIT_BLOCKED,
        )
    project_root = index.parent
    try:
        before = snapshot.take_snapshot(project_root, blocks_path=blocks_path, exe=exe)
    except (FileNotFoundError, ValueError) as exc:
        raise EirError(E_INVALID_INPUT, str(exc), exit_code=EXIT_INVALID_INPUT) from exc
    except AdapterError as exc:
        raise EirError(E_SNAPSHOT_FAILED, f"golden baseline snapshot failed: {exc}", exit_code=EXIT_FAIL) from exc

    designators = [str(c.get("ref")) for c in before.get("components") or [] if isinstance(c, dict) and c.get("ref")]
    tmp_root = Path(tempfile.mkdtemp(prefix="eir-golden-"))
    backup_dir = tmp_root / "backup"
    executor.backup_project(project_root, backup_dir)

    actions: dict[str, Any]
    write_error: str | None = None
    try:
        actions = write_back(project_root, designators, exe=exe)
    except EirError as exc:
        write_error = f"{exc.code}: {exc.message}"
        actions = {"ok": False, "requested": len(designators), "written": 0, "errors": [{"error": write_error}]}

    try:
        after = snapshot.take_snapshot(project_root, blocks_path=blocks_path, exe=exe)
    except AdapterError as exc:
        # Re-reading failed: treat as a failed golden run and restore the backup.
        after = before
        write_error = (write_error + "; " if write_error else "") + f"after snapshot failed: {exc}"

    cmp = compare_roundtrip(before, after)
    actions_ok = bool(actions.get("ok")) and write_error is None
    ok = bool(cmp["semanticEqual"] and actions_ok)
    state = "PASS" if ok else "FAIL"
    reason: str | None = None
    if not actions_ok:
        reason = write_error or "write-back was incomplete"
    elif not cmp["semanticEqual"]:
        reason = "semantic_hash changed after write-back (golden bug)"

    restored: dict[str, Any] | None = None
    if not ok:
        # Never leave a project semantically corrupted by the test: restore the
        # pre-test backup byte-for-byte (raw hash verified by restore_project).
        try:
            restored = executor.restore_project(project_root, backup_dir)
            restored["restoredAfterFailure"] = True
        except Exception as exc:  # noqa: BLE001
            restored = {"ok": False, "error": str(exc), "backupDir": str(backup_dir)}
    if ok or (restored and restored.get("ok")):
        shutil.rmtree(tmp_root, ignore_errors=True)
    elif restored and not restored.get("ok"):
        # Keep the backup directory on disk for manual recovery.
        pass
    else:
        shutil.rmtree(tmp_root, ignore_errors=True)

    def counts(snap: dict[str, Any]) -> dict[str, int]:
        return {
            "components": len(snap.get("components") or []),
            "pins": len(snap.get("pins") or []),
            "nets": len(snap.get("nets") or []),
        }

    return {
        "schema": SCHEMA,
        "ok": ok,
        "state": state,
        "exitCode": EXIT_OK if ok else EXIT_FAIL,
        "project": before.get("project"),
        "schematic": before.get("schematic"),
        "hashes": {"before": before.get("hashes"), "after": after.get("hashes")},
        "hashEquality": cmp["hashEquality"],
        "semanticEqual": cmp["semanticEqual"],
        "rawEqual": cmp["rawEqual"],
        "before": {"counts": counts(before), "hashes": before.get("hashes")},
        "after": {"counts": counts(after), "hashes": after.get("hashes")},
        "writtenBack": actions,
        "differences": cmp["differences"],
        "displayOnly": cmp["displayOnly"],
        "rawFileDiff": cmp["rawFileDiff"],
        "restored": restored,
        "backupDir": str(backup_dir) if (restored and not restored.get("ok")) else None,
        "reason": reason,
        "generatedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }
