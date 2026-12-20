"""Transactional executor: backup -> write/readback -> proofs -> rollback (docs/03 §8).

Verified preconditions for local folder projects (docs/07 API-11/12):
- ``waitForPersistReady({projectId})`` is a real wait (~0.4-2.5 s per edit);
- rollback restore happens while no editor session holds the project;
- ``sch_SourcePrimitiveComponent.get`` returns absolute pin coordinates;
- wire additions name the net directly (``line`` + ``net``).

The executor never lets a model decide PASS: it validates the changeset,
checks the baseline/preconditions, writes one operation at a time, reads each
write back, waits for persistence, takes a fresh snapshot and evaluates the
declared postconditions.  Any failure after the first write restores the
backup and asserts ``restored.raw_hash == before.raw_hash``.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import assertions, changeset as changeset_mod, diff as diff_mod, library as library_mod, regression, snapshot
from .adapter import AdapterError, LcedaCLI, resolve_project_index
from .errors import (
    E_ADAPTER_UNAVAILABLE,
    E_BASELINE_DRIFT,
    E_CONCURRENT_MODIFICATION,
    E_LIBRARY_UNAVAILABLE,
    E_NETLIST_UNAVAILABLE,
    E_OPERATION_FAILED,
    E_PERSIST_FAILED,
    E_POSTCONDITION_FAILED,
    E_PROJECT_NOT_FOUND,
    E_READBACK_MISMATCH,
    E_ROLLBACK_FAILED,
    E_SNAPSHOT_FAILED,
    E_UNRESOLVABLE,
    E_UNSUPPORTED_PROJECT_MODE,
    EXIT_BLOCKED,
    EXIT_FAIL,
    EXIT_INVALID_INPUT,
    EXIT_ROLLBACK_FAILED,
    EirError,
)
from .snapshot import canonical_json, file_manifest, hash_canonical, raw_hash, raw_hash_from_manifest

DEFAULT_LIBRARY_UUID = "0819f05c4eef4c71ace90d822a990e87"
SUPPORTED_INJECTIONS: frozenset[str] = frozenset(
    {
        "readback_mismatch",
        "persist_timeout",
        "rollback_fail",
        "netlist_export_fail",
        "external_edit",
        "external_edit_before",
    }
)


# ---------------------------------------------------------------------------
# backups / restore
# ---------------------------------------------------------------------------


def _project_root(project: str | os.PathLike[str]) -> tuple[Path, Path]:
    try:
        index = resolve_project_index(project)
    except AdapterError as exc:
        raise EirError(
            E_PROJECT_NOT_FOUND,
            str(exc),
            exit_code=EXIT_INVALID_INPUT,
        ) from exc
    if index.suffix.lower() != ".eprj3":
        raise EirError(
            E_UNSUPPORTED_PROJECT_MODE,
            f"only local folder .eprj3 projects are supported: {index}",
            exit_code=EXIT_BLOCKED,
        )
    return index.parent, index


def backup_project(project: str | os.PathLike[str], backup_root: str | os.PathLike[str]) -> dict[str, Any]:
    """Copy every source file of *project* into *backup_root* and write a manifest."""
    root, _index = _project_root(project)
    backup_dir = Path(backup_root).expanduser().resolve()
    files_dir = backup_dir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    entries = file_manifest(root)
    if not entries:
        raise ValueError(f"project has no source files to back up: {root}")
    copied: list[dict[str, Any]] = []
    for entry in entries:
        rel = entry["path"]
        src = root / rel
        dst = files_dir / rel
        data = src.read_bytes()
        digest = snapshot.sha256_hex(data)
        if digest != entry["sha256"] or len(data) != entry["size"]:
            raise ValueError(f"source changed while backing up: {rel}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        copied.append({"path": rel, "size": entry["size"], "sha256": entry["sha256"]})
    manifest = {
        "schema": "backup/v1",
        "projectRoot": str(root),
        "createdAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "files": copied,
        "rawHash": raw_hash_from_manifest(copied),
    }
    manifest_path = backup_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return {
        "backupDir": str(backup_dir),
        "manifestPath": str(manifest_path),
        "files": len(copied),
        "rawHash": manifest["rawHash"],
        "projectRoot": str(root),
    }


def _rollback_failed(message: str, detail: dict[str, Any]) -> EirError:
    terminal = {"terminal": "rollback_failed"}
    terminal.update(detail)
    return EirError(
        E_ROLLBACK_FAILED,
        message,
        exit_code=EXIT_ROLLBACK_FAILED,
        detail=terminal,
    )


def restore_project(project: str | os.PathLike[str], backup_dir: str | os.PathLike[str]) -> dict[str, Any]:
    """Restore *project* from a backup made by :func:`backup_project`.

    The caller must ensure no editor session is open on the project; restoring
    while the editor still holds unsaved state can be overwritten by the
    editor's in-memory copy (docs/07 API-12).
    """
    root, _index = _project_root(project)
    backup_path = Path(backup_dir).expanduser().resolve()
    manifest_path = backup_path / "manifest.json"
    if not manifest_path.is_file():
        raise _rollback_failed("backup manifest not found", {"backupDir": str(backup_path)})
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        expected_files = {
            str(item["path"]): (int(item["size"]), str(item["sha256"]))
            for item in manifest["files"]
        }
    except Exception as exc:  # noqa: BLE001
        raise _rollback_failed(f"invalid backup manifest: {exc}", {"backupDir": str(backup_path)}) from exc

    files_dir = backup_path / "files"
    # Validate backup payload before touching the project.
    for rel, (size, digest) in expected_files.items():
        src = files_dir / rel
        if not src.is_file():
            raise _rollback_failed("backup payload missing a file", {"backupDir": str(backup_path), "file": rel})
        data = src.read_bytes()
        if len(data) != size or snapshot.sha256_hex(data) != digest:
            raise _rollback_failed(
                "backup payload does not match manifest hash",
                {"backupDir": str(backup_path), "file": rel},
            )

    restored: list[str] = []
    removed: list[str] = []
    try:
        # Remove source files that did not exist at backup time.
        current = {entry["path"] for entry in file_manifest(root)}
        for rel in sorted(current - set(expected_files)):
            target = root / rel
            if target.is_file():
                target.unlink()
                removed.append(rel)
        # Copy every backed-up file back byte-for-byte.
        for rel, (size, digest) in sorted(expected_files.items()):
            data = (files_dir / rel).read_bytes()
            if len(data) != size or snapshot.sha256_hex(data) != digest:
                raise RuntimeError(f"backup file changed during restore: {rel}")
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            restored.append(rel)
        actual = raw_hash(root)
    except EirError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _rollback_failed(f"restore failed: {exc}", {"backupDir": str(backup_path)}) from exc

    expected_raw = manifest.get("rawHash")
    if actual != expected_raw:
        raise _rollback_failed(
            "restored raw hash differs from backup manifest",
            {
                "backupDir": str(backup_path),
                "expected": expected_raw,
                "actual": actual,
            },
        )
    return {
        "ok": True,
        "restored": True,
        "backupDir": str(backup_path),
        "rawHash": actual,
        "filesRestored": len(restored),
        "filesRemoved": removed,
        "matchesBackup": True,
    }


# ---------------------------------------------------------------------------
# headless editor scripts
# ---------------------------------------------------------------------------

_PREPARE_JS = r"""
const sleep = (ms) => new Promise((r) => eda.sys_Timer.setTimeoutTimer('eir-' + Math.random(), ms, r));
try {
  try { await eda.dmt_Project.waitForReady(); } catch (e) {}
  let boards = null;
  for (let i = 0; i < 50; i++) {
    try {
      const b = await eda.dmt_Board.getAllBoardsInfo();
      if (b && b.length && b[0].schematic && b[0].schematic.page && b[0].schematic.page.length) { boards = b; break; }
    } catch (e) {}
    await sleep(300);
  }
  if (!boards) return { ok: false, error: { code: 'E_TREE_NOT_READY', message: 'project tree not ready after 15s' } };
  const board = boards[0];
  const page = board.schematic.page[0];
  const current = await eda.dmt_Project.getCurrentProjectInfo();
  const tab = await eda.dmt_EditorControl.openDocument(page.uuid);
  try { await eda.dmt_EditorControl.waitForDocumentReady(tab, 20000); } catch (e) {}
  await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 20000 }).catch(function () { return null; });
  await sleep(300);
  return {
    ok: true,
    projectId: current.uuid,
    schematicName: board.schematic.name,
    pageName: page.name,
    pageUuid: page.uuid
  };
} catch (e) {
  return { ok: false, error: { code: 'E_OPERATION_FAILED', message: String(e && e.message || e).slice(0, 250) } };
}
"""

_PERSIST_JS = r"""
const scope = __SCOPE__;
try {
  const w = await eda.sch_SourceDocument.waitForPersistReady({ projectId: scope.projectId });
  if (!w || !w.ok) {
    return { ok: false, error: { code: (w && w.error && w.error.code) || 'E_PERSIST_FAILED', message: (w && w.error && w.error.message) || 'persist failed', detail: (w && w.error) || null } };
  }
  let state = null;
  try {
    const s = await eda.sch_SourceDocument.getPersistState({ projectId: scope.projectId });
    state = s && s.ok ? s.value : (s && s.error) || null;
  } catch (e) {}
  return { ok: true, value: w.value, state: state };
} catch (e) {
  return { ok: false, error: { code: 'E_PERSIST_FAILED', message: String(e && e.message || e).slice(0, 250) } };
}
"""

_COMMON_JS = r"""
const scope = __SCOPE__;
const op = __OP__;
const DEFAULT_LIB = __DEFAULT_LIB__;
const id = { projectId: scope.projectId, schematicName: scope.schematicName, pageName: scope.pageName };
const sleep = (ms) => new Promise((r) => eda.sys_Timer.setTimeoutTimer('eir-' + Math.random(), ms, r));
const fail = (code, message, detail) => ({ ok: false, error: { code: code, message: message || code, detail: detail === undefined ? null : detail } });
const atOf = () => (op.at ? op.at : [op.x, op.y]);
const reservedKeys = ['Symbol','SymbolName','Device','DeviceName','Devices','Footprint','FootprintName','Footprints','Unique ID','Designator'];
function propMatches(props, wanted) {
  if (!wanted) return true;
  props = props || {};
  for (const k of Object.keys(wanted)) {
    if (props[k] === undefined || String(props[k]) !== String(wanted[k])) return false;
  }
  return true;
}
function targetMatchesProps(props, name, info) {
  props = props || {};
  if (info && info.property) {
    const other = info.property.otherProperty || {};
    const mpn = other['Manufacturer Part'] || info.property.manufacturerId;
    const sid = other['Supplier Part'] || info.property.supplierId;
    if (mpn && props['Manufacturer Part'] && String(props['Manufacturer Part']) === String(mpn)) return true;
    if (sid && props['Supplier Part'] && String(props['Supplier Part']) === String(sid)) return true;
    if (name && (String(props['LCSC Part Name'] || '') === String(name) || String(props['Name'] || '') === String(name))) return true;
    return false;
  }
  return String(props['Manufacturer Part']) === String(name) || String(props['Name']) === String(name) || String(props['LCSC Part Name']) === String(name);
}
async function resolveTarget() {
  const lib = op.libraryUuid || scope.libraryUuid || DEFAULT_LIB;
  let name = op.name || null;
  let info = null;
  if (op.device && /^[0-9a-fA-F]{32}$/.test(String(op.device))) {
    try { info = await eda.lib_Device.get(String(op.device), lib); } catch (e) { info = null; }
    if (!name && info && info.name) name = info.name;
  }
  if (!name && op.device) name = String(op.device);
  return { lib: lib, name: name, info: info };
}
async function readNetlist() {
  await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 20000 }).catch(function () { return null; });
  await sleep(1000);
  const raw = await eda.sch_Netlist.getNetlist('JLCEDA');
  return JSON.parse(raw || '{}');
}
function pinNet(nl, ref, number) {
  const comps = (nl && nl.components) || {};
  for (const k of Object.keys(comps)) {
    const c = comps[k] || {};
    const props = c.props || {};
    if (String(props.Designator) !== String(ref)) continue;
    const pm = c.pinInfoMap || {};
    for (const pk of Object.keys(pm)) {
      const p = pm[pk] || {};
      if (String(p.number) === String(number) || String(pk) === String(number)) return p.net ? String(p.net) : '';
    }
    return '';
  }
  return null;
}
async function readPinNet(ref, number) {
  let value = null;
  for (let i = 0; i < 4; i++) {
    const nl = await readNetlist();
    value = pinNet(nl, ref, number);
    if (value !== null) return value;
  }
  return null;
}
function splitPin(text) {
  const s = String(text);
  const i = s.indexOf('.');
  return i > 0 ? { ref: s.slice(0, i), pin: s.slice(i + 1) } : null;
}
"""

_OP_SCRIPTS: dict[str, str] = {
    "ensure_component": r"""
try {
  const t = await resolveTarget();
  if (!t.name) return fail('E_UNRESOLVABLE', 'ensure_component needs a library name or device UUID');
  const at = atOf();
  const g = await eda.sch_SourcePrimitiveComponent.get({ ...id, designator: op.ref });
  if (g.ok) {
    const props = g.value.properties || {};
    const sameTarget = targetMatchesProps(props, t.name, t.info);
    const sameProps = propMatches(props, op.properties);
    if (!sameTarget || !sameProps) {
      return fail('E_COMPONENT_CONFLICT', 'existing component differs from requested target', {
        ref: op.ref,
        existing: { device: props.Device, mpn: props['Manufacturer Part'], supplierPart: props['Supplier Part'] },
        expected: { name: t.name, properties: op.properties || null }
      });
    }
    return { ok: true, action: 'noop', ref: op.ref, primitiveId: g.value.primitiveId };
  }
  const propsOut = {};
  if (op.properties) {
    for (const k of Object.keys(op.properties)) {
      if (!reservedKeys.includes(k)) propsOut[k] = String(op.properties[k]);
    }
  }
  const addOpts = { ...id, libraryUuid: t.lib, name: t.name, x: at[0], y: at[1], designator: op.ref };
  if (op.rotation !== undefined) addOpts.rotation = op.rotation;
  if (op.mirror !== undefined) addOpts.mirror = op.mirror;
  if (op.subPartName) addOpts.subPartName = op.subPartName;
  if (Object.keys(propsOut).length) addOpts.properties = propsOut;
  const add = await eda.sch_SourcePrimitiveComponent.add(addOpts);
  if (!add.ok) return fail('E_OPERATION_FAILED', 'add component failed: ' + JSON.stringify(add.error || {}).slice(0, 220), add.error || null);
  const pid = add.value && add.value.primitiveId;
  const rb = await eda.sch_SourcePrimitiveComponent.get({ ...id, designator: op.ref });
  if (!rb.ok) return fail('E_READBACK_MISMATCH', 'component missing after add', rb.error || null);
  const p = rb.value.properties || {};
  const checks = {
    primitiveId: String(rb.value.primitiveId) === String(pid),
    at: Number(rb.value.x) === Number(at[0]) && Number(rb.value.y) === Number(at[1]),
    identity: targetMatchesProps(p, t.name, t.info),
    properties: propMatches(p, op.properties)
  };
  if (!checks.primitiveId || !checks.at || !checks.identity || !checks.properties) {
    return fail('E_READBACK_MISMATCH', 'component readback differs from request', {
      checks: checks,
      readback: { primitiveId: rb.value.primitiveId, x: rb.value.x, y: rb.value.y, mpn: p['Manufacturer Part'], supplierPart: p['Supplier Part'] }
    });
  }
  return { ok: true, action: 'added', ref: op.ref, primitiveId: rb.value.primitiveId, device: p.Device, at: [rb.value.x, rb.value.y] };
} catch (e) {
  return fail('E_OPERATION_FAILED', String(e && e.message || e).slice(0, 250));
}
""",
    "remove_component": r"""
try {
  const g = await eda.sch_SourcePrimitiveComponent.get({ ...id, designator: op.ref });
  if (!g.ok) return fail('E_COMPONENT_NOT_FOUND', 'component not found: ' + op.ref, g.error || null);
  const pid = g.value.primitiveId;
  const rm = await eda.sch_SourcePrimitiveComponent.remove({ ...id, primitiveId: pid, withWires: !!op.withWires });
  if (!rm.ok) return fail('E_OPERATION_FAILED', 'remove component failed: ' + JSON.stringify(rm.error || {}).slice(0, 220), rm.error || null);
  const rb = await eda.sch_SourcePrimitiveComponent.get({ ...id, designator: op.ref });
  if (rb.ok) return fail('E_READBACK_MISMATCH', 'component still present after remove', { primitiveId: rb.value && rb.value.primitiveId });
  const removedWires = rm.value && typeof rm.value === 'object' ? rm.value.removedWires : rm.value;
  return { ok: true, action: 'removed', ref: op.ref, primitiveId: pid, removedWires: removedWires };
} catch (e) {
  return fail('E_OPERATION_FAILED', String(e && e.message || e).slice(0, 250));
}
""",
    "set_property": r"""
try {
  const g = await eda.sch_SourcePrimitiveComponent.get({ ...id, designator: op.ref });
  if (!g.ok) return fail('E_COMPONENT_NOT_FOUND', 'component not found: ' + op.ref, g.error || null);
  const pid = g.value.primitiveId;
  const current = g.value.properties || {};
  const props = {};
  for (const k of Object.keys(current)) if (!reservedKeys.includes(k)) props[k] = current[k];
  let changed = false;
  for (const k of Object.keys(op.properties)) {
    const wanted = String(op.properties[k]);
    if (props[k] === undefined || String(props[k]) !== wanted) changed = true;
    props[k] = wanted;
  }
  if (!changed) return { ok: true, action: 'noop', ref: op.ref, primitiveId: pid };
  const upd = await eda.sch_SourcePrimitiveComponent.update({ ...id, primitiveId: pid, properties: props });
  if (!upd.ok) return fail('E_OPERATION_FAILED', 'update component failed: ' + JSON.stringify(upd.error || {}).slice(0, 220), upd.error || null);
  const rb = await eda.sch_SourcePrimitiveComponent.get({ ...id, designator: op.ref });
  if (!rb.ok) return fail('E_READBACK_MISMATCH', 'component missing after update', rb.error || null);
  const afterProps = rb.value.properties || {};
  const bad = [];
  for (const k of Object.keys(op.properties)) {
    if (afterProps[k] === undefined || String(afterProps[k]) !== String(op.properties[k])) bad.push(k);
  }
  if (String(rb.value.primitiveId) !== String(pid) || bad.length) {
    return fail('E_READBACK_MISMATCH', 'property readback differs from request', { mismatched: bad, primitiveId: rb.value.primitiveId });
  }
  return { ok: true, action: 'updated', ref: op.ref, primitiveId: rb.value.primitiveId, properties: op.properties };
} catch (e) {
  return fail('E_OPERATION_FAILED', String(e && e.message || e).slice(0, 250));
}
""",
    "replace_component": r"""
try {
  const g = await eda.sch_SourcePrimitiveComponent.get({ ...id, designator: op.ref });
  if (!g.ok) return fail('E_COMPONENT_NOT_FOUND', 'component not found: ' + op.ref, g.error || null);
  const before = g.value.properties || {};
  const pid = g.value.primitiveId;
  const t = await resolveTarget();
  if (!t.name) return fail('E_UNRESOLVABLE', 'replace_component needs a library name or device UUID');
  const rep = await eda.sch_SourcePrimitiveComponent.replace({ ...id, primitiveId: pid, libraryUuid: t.lib, name: t.name });
  if (!rep.ok) {
    const code = rep.error && rep.error.code === 'REPLACE_REJECTED' ? 'E_REPLACE_REJECTED' : 'E_OPERATION_FAILED';
    return fail(code, 'replace component failed: ' + JSON.stringify(rep.error || {}).slice(0, 240), rep.error || null);
  }
  const rb = await eda.sch_SourcePrimitiveComponent.get({ ...id, designator: op.ref });
  if (!rb.ok) return fail('E_READBACK_MISMATCH', 'component missing after replace', rb.error || null);
  const afterProps = rb.value.properties || {};
  const checks = {
    primitiveId: String(rb.value.primitiveId) === String(pid),
    identity: targetMatchesProps(afterProps, t.name, t.info)
  };
  if (!checks.primitiveId || !checks.identity) {
    return fail('E_READBACK_MISMATCH', 'replace readback differs from request', {
      checks: checks,
      before: { mpn: before['Manufacturer Part'], device: before.Device },
      after: { mpn: afterProps['Manufacturer Part'], device: afterProps.Device }
    });
  }
  return { ok: true, action: 'replaced', ref: op.ref, primitiveId: rb.value.primitiveId, before: { mpn: before['Manufacturer Part'], device: before.Device }, after: { mpn: afterProps['Manufacturer Part'], device: afterProps.Device } };
} catch (e) {
  return fail('E_OPERATION_FAILED', String(e && e.message || e).slice(0, 250));
}
""",
    "ensure_net_label": r"""
try {
  const at = atOf();
  const add = await eda.sch_SourcePrimitiveAttribute.addNetLabel({ ...id, net: op.net, x: at[0], y: at[1], rotation: op.rotation || 0, mirror: !!op.mirror });
  if (!add.ok) return fail('E_OPERATION_FAILED', 'addNetLabel failed: ' + JSON.stringify(add.error || {}).slice(0, 220), add.error || null);
  const v = add.value || {};
  if (v.net !== undefined && String(v.net) !== String(op.net)) {
    return fail('E_READBACK_MISMATCH', 'net label readback differs from request', { expected: op.net, actual: v.net });
  }
  return { ok: true, action: 'added', net: op.net, primitiveId: v.primitiveId || null, readback: 'add-result' };
} catch (e) {
  return fail('E_OPERATION_FAILED', String(e && e.message || e).slice(0, 250));
}
""",
    "ensure_connection": r"""
try {
  const fromPin = splitPin(op.from);
  if (!fromPin) return fail('E_UNRESOLVABLE', 'invalid from pin: ' + op.from);
  const gFrom = await eda.sch_SourcePrimitiveComponent.get({ ...id, designator: fromPin.ref });
  if (!gFrom.ok) return fail('E_UNRESOLVABLE', 'from component not found: ' + fromPin.ref);
  const pFrom = (gFrom.value.pins || []).find((p) => String(p.pinNumber) === String(fromPin.pin));
  if (!pFrom) return fail('E_UNRESOLVABLE', 'from pin not found: ' + op.from);
  let toPin = null;
  let pTo = null;
  let gTo = null;
  if (op.to) {
    toPin = splitPin(op.to);
    if (!toPin) return fail('E_UNRESOLVABLE', 'invalid to pin: ' + op.to);
    gTo = await eda.sch_SourcePrimitiveComponent.get({ ...id, designator: toPin.ref });
    if (!gTo.ok) return fail('E_UNRESOLVABLE', 'to component not found: ' + toPin.ref);
    pTo = (gTo.value.pins || []).find((p) => String(p.pinNumber) === String(toPin.pin));
    if (!pTo) return fail('E_UNRESOLVABLE', 'to pin not found: ' + op.to);
  }
  const curFrom = await readPinNet(fromPin.ref, fromPin.pin);
  if (curFrom === null) return fail('E_NETLIST_UNAVAILABLE', 'from pin not present in netlist');
  let targetNet = op.net ? String(op.net) : '';
  let curTo = null;
  if (toPin) {
    curTo = await readPinNet(toPin.ref, toPin.pin);
    if (curTo === null) return fail('E_NETLIST_UNAVAILABLE', 'to pin not present in netlist');
    if (!targetNet && curTo) targetNet = curTo;
  }
  if (!targetNet) return fail('E_UNRESOLVABLE', 'ensure_connection needs a net label or a connected target pin');
  if (curFrom && curFrom !== targetNet) {
    return fail('E_CONNECTION_CONFLICT', 'pin is already connected to a different net', { pin: op.from, current: curFrom, target: targetNet });
  }
  if (toPin && curTo && curTo !== targetNet) {
    return fail('E_CONNECTION_CONFLICT', 'target pin is already connected to a different net', { pin: op.to, current: curTo, target: targetNet });
  }
  const writes = [];
  async function ensurePin(ref, number, pinObj, comp, currentNet) {
    if (currentNet === targetNet) return;
    let dx = 0, dy = 0;
    if (Math.abs(pinObj.x - comp.x) >= Math.abs(pinObj.y - comp.y)) dx = pinObj.x > comp.x ? 15 : -15;
    else dy = pinObj.y > comp.y ? 15 : -15;
    const line = [[pinObj.x, pinObj.y], [pinObj.x + dx, pinObj.y + dy]];
    const w = await eda.sch_SourcePrimitiveWire.add({ ...id, line: line, net: targetNet });
    if (!w.ok) throw { code: 'E_OPERATION_FAILED', message: 'wire add failed: ' + JSON.stringify(w.error || {}).slice(0, 220), detail: w.error || null };
    writes.push({ pin: ref + '.' + number, primitiveId: w.value && w.value.primitiveId, net: w.value && w.value.net, line: line });
  }
  await ensurePin(fromPin.ref, fromPin.pin, pFrom, gFrom.value, curFrom);
  if (toPin) await ensurePin(toPin.ref, toPin.pin, pTo, gTo.value, curTo);
  if (writes.length) {
    const afterFrom = await readPinNet(fromPin.ref, fromPin.pin);
    if (afterFrom !== targetNet) {
      return fail('E_READBACK_MISMATCH', 'from pin net differs after wire write', { expected: targetNet, actual: afterFrom, writes: writes });
    }
    if (toPin) {
      const afterTo = await readPinNet(toPin.ref, toPin.pin);
      if (afterTo !== targetNet) {
        return fail('E_READBACK_MISMATCH', 'to pin net differs after wire write', { expected: targetNet, actual: afterTo, writes: writes });
      }
    }
  }
  return { ok: true, action: writes.length ? 'connected' : 'noop', from: op.from, to: op.to || null, net: targetNet, writes: writes };
} catch (e) {
  if (e && e.code) return fail(e.code, e.message, e.detail);
  return fail('E_OPERATION_FAILED', String(e && e.message || e).slice(0, 250));
}
""",
    "disconnect_pin": r"""
try {
  const sp = splitPin(op.pin);
  if (!sp) return fail('E_UNRESOLVABLE', 'invalid pin: ' + op.pin);
  const g = await eda.sch_SourcePrimitiveComponent.get({ ...id, designator: sp.ref });
  if (!g.ok) return fail('E_UNRESOLVABLE', 'component not found: ' + sp.ref);
  const p = (g.value.pins || []).find((x) => String(x.pinNumber) === String(sp.pin));
  if (!p) return fail('E_UNRESOLVABLE', 'pin not found: ' + op.pin);
  const current = await readPinNet(sp.ref, sp.pin);
  if (current === null) return fail('E_NETLIST_UNAVAILABLE', 'pin not present in netlist');
  if (current === '') return { ok: true, action: 'noop', pin: op.pin };
  if (!p.pinId) return fail('E_UNRESOLVABLE', 'pin has no pinId for removePinWires', { pin: op.pin });
  const rm = await eda.sch_SourcePrimitiveWire.removePinWires({ ...id, primitiveId: g.value.primitiveId, pinId: p.pinId });
  if (!rm.ok) return fail('E_OPERATION_FAILED', 'removePinWires failed: ' + JSON.stringify(rm.error || {}).slice(0, 220), rm.error || null);
  const after = await readPinNet(sp.ref, sp.pin);
  if (after !== '') {
    return fail('E_READBACK_MISMATCH', 'pin is still connected after disconnect_pin', { expected: '', actual: after, pin: op.pin });
  }
  const removedWires = rm.value && typeof rm.value === 'object' ? rm.value.removedWires : rm.value;
  return { ok: true, action: 'disconnected', pin: op.pin, removedWires: removedWires, primitiveId: g.value.primitiveId };
} catch (e) {
  return fail('E_OPERATION_FAILED', String(e && e.message || e).slice(0, 250));
}
""",
}


def _js_literal(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def _render_scope(scope: dict[str, Any]) -> dict[str, Any]:
    return {
        "projectId": scope["projectId"],
        "schematicName": scope["schematicName"],
        "pageName": scope["pageName"],
        "libraryUuid": scope.get("libraryUuid") or DEFAULT_LIBRARY_UUID,
    }


def build_op_script(scope: dict[str, Any], op: dict[str, Any]) -> str:
    """Render the self-contained JS for one operation (public for tests)."""
    if op.get("op") not in _OP_SCRIPTS:
        raise EirError(
            "E_OP_NOT_ALLOWED",
            f"operation {op.get('op')!r} has no executor implementation",
            exit_code=EXIT_INVALID_INPUT,
        )
    common = (
        _COMMON_JS.replace("__SCOPE__", _js_literal(_render_scope(scope)))
        .replace("__OP__", _js_literal(op))
        .replace("__DEFAULT_LIB__", _js_literal(DEFAULT_LIBRARY_UUID))
    )
    return common + "\n" + _OP_SCRIPTS[op["op"]]


# ---------------------------------------------------------------------------
# postconditions
# ---------------------------------------------------------------------------


def _summary_state(results: list[dict[str, Any]]) -> str:
    states = [r.get("state") for r in results]
    if assertions.FAIL in states:
        return assertions.FAIL
    if assertions.SKIP in states or not states:
        return assertions.SKIP
    return assertions.PASS


def evaluate_postconditions(
    changeset: dict[str, Any],
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    updated_blocks: dict[str, Any] | None = None,
    suite: dict[str, Any] | None = None,
    capabilities: dict[str, Any] | None = None,
    degraded: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Evaluate every declared postcondition against before/after snapshots."""
    degraded = degraded if degraded is not None else []
    results: list[dict[str, Any]] = []
    change = diff_mod.diff_snapshots(before, after)
    for cond in changeset.get("postconditions") or []:
        ctype = cond["type"]
        evidence: dict[str, Any] = {}
        if ctype == "bom_delta":
            comps = change["components"]
            actual = {
                "add": len(comps["added"]),
                "remove": len(comps["removed"]),
                "replace": sum(
                    1
                    for item in comps["changed"]
                    if any(field in ("device", "symbol", "footprint") for field in item.get("fields", []))
                ),
            }
            state = assertions.PASS if actual == cond["expect"] else assertions.FAIL
            evidence = {"expected": cond["expect"], "actual": actual, "components": comps}
        elif ctype == "nets_changed":
            nets = change["nets"]
            actual = {"added": len(nets["added"]), "removed": len(nets["removed"])}
            state = assertions.PASS if actual == cond["expect"] else assertions.FAIL
            evidence = {"expected": cond["expect"], "actual": actual, "nets": nets}
        elif ctype == "intent_pass":
            if not isinstance(updated_blocks, dict):
                state = assertions.FAIL
                evidence = {"reason": "blocks/v1 document not available"}
            else:
                report = assertions.evaluate_blocks(
                    updated_blocks, after, capabilities=capabilities, before=before
                )
                wanted = list(cond.get("blocks") or [])
                selected = [
                    r for r in report["results"] if not wanted or r.get("block") in wanted
                ]
                if wanted and not selected:
                    state = assertions.FAIL
                    evidence = {"reason": f"no requires found for blocks {wanted}", "blocks": wanted}
                else:
                    state = _summary_state(selected)
                    evidence = {
                        "blocks": wanted or "all",
                        "summary": {
                            "total": len(selected),
                            "pass": sum(1 for r in selected if r["state"] == assertions.PASS),
                            "fail": sum(1 for r in selected if r["state"] == assertions.FAIL),
                            "skip": sum(1 for r in selected if r["state"] == assertions.SKIP),
                        },
                        "results": selected,
                    }
        elif ctype == "regression_pass":
            if not isinstance(suite, dict):
                state = assertions.FAIL
                evidence = {"reason": "regression suite not available"}
            else:
                report = regression.run_regression(
                    suite, after, before=before, capabilities=capabilities
                )
                wanted = list(cond.get("tests") or [])
                selected = [
                    t for t in report["tests"] if not wanted or t.get("id") in wanted
                ]
                if wanted and not selected:
                    state = assertions.FAIL
                    evidence = {"reason": f"no tests found for ids {wanted}", "tests": wanted}
                else:
                    state = _summary_state(selected)
                    evidence = {
                        "tests": wanted or "all",
                        "summary": {
                            "total": len(selected),
                            "pass": sum(1 for t in selected if t["state"] == assertions.PASS),
                            "fail": sum(1 for t in selected if t["state"] == assertions.FAIL),
                            "skip": sum(1 for t in selected if t["state"] == assertions.SKIP),
                        },
                        "tests_detail": selected,
                    }
        elif ctype == "protected_unchanged":
            protected = changeset.get("protectedObjects") or []
            available = [obj for obj in protected if obj.get("kind") != "board_outline"]
            skipped = [obj for obj in protected if obj.get("kind") == "board_outline"]
            if not protected:
                state = assertions.PASS
                evidence = {"reason": "no protected objects declared"}
            elif not available:
                state = assertions.SKIP
                evidence = {
                    "reason": "PCB source data is alpha; board_outline protection is SKIP",
                    "skipped": skipped,
                }
                degraded.append(
                    {
                        "capability": "pcb.readonly",
                        "state": "unavailable",
                        "reason": "board_outline protection skipped (PCB source API is alpha)",
                    }
                )
            else:
                before_state = changeset_mod.protected_state(before, available)
                after_state = changeset_mod.protected_state(after, available)
                state = assertions.PASS if before_state == after_state else assertions.FAIL
                evidence = {"before": before_state, "after": after_state}
                if skipped:
                    evidence["skipped"] = skipped
                    degraded.append(
                        {
                            "capability": "pcb.readonly",
                            "state": "unavailable",
                            "reason": "board_outline protection skipped (PCB source API is alpha)",
                        }
                    )
        elif ctype == "diff_allowlist":
            res = assertions.evaluate_assertion(
                {"type": "diff_allowlist", "allow": cond["allow"]},
                after,
                before=before,
            )
            state = res["state"]
            evidence = res.get("evidence") or {}
        else:  # pragma: no cover - validate() rejects unknown types
            state = assertions.FAIL
            evidence = {"reason": f"unknown postcondition {ctype!r}"}
        results.append({"type": ctype, "state": state, "evidence": evidence})
    return results


def postconditions_state(results: list[dict[str, Any]]) -> str:
    if not results:
        return assertions.PASS
    return _summary_state(results)


# ---------------------------------------------------------------------------
# transaction
# ---------------------------------------------------------------------------


def _safe_name(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("._")
    return (cleaned or "changeset")[:48]


def _rollback_or_raise(
    project_root: Path,
    backup_dir: Path,
    failure: EirError,
    op_results: list[dict[str, Any]],
    before: dict[str, Any],
    inject: str | None,
) -> None:
    """Restore the backup (unless rollback is injected to fail) and raise."""
    base_detail: dict[str, Any] = {
        "changesetFailure": {"code": failure.code, "message": failure.message},
        "operationsExecuted": op_results,
        "backupDir": str(backup_dir),
    }
    if inject == "rollback_fail":
        raise EirError(
            E_ROLLBACK_FAILED,
            f"rollback failed (injected); original error: {failure.code}: {failure.message}",
            exit_code=EXIT_ROLLBACK_FAILED,
            detail={**base_detail, "terminal": "rollback_failed", "injected": True},
        ) from failure
    try:
        restored = restore_project(project_root, backup_dir)
    except Exception as exc:  # noqa: BLE001
        detail = {
            **base_detail,
            "terminal": "rollback_failed",
            "rollbackError": str(exc),
        }
        if isinstance(exc, EirError):
            detail["rollbackErrorDetail"] = exc.detail
        raise EirError(
            E_ROLLBACK_FAILED,
            f"rollback failed after {failure.code}: {exc}",
            exit_code=EXIT_ROLLBACK_FAILED,
            detail=detail,
        ) from failure
    expected_raw = (before.get("hashes") or {}).get("raw")
    actual_raw = restored.get("rawHash")
    if expected_raw and actual_raw != expected_raw:
        raise EirError(
            E_ROLLBACK_FAILED,
            "restored raw hash does not match pre-transaction snapshot",
            exit_code=EXIT_ROLLBACK_FAILED,
            detail={
                **base_detail,
                "terminal": "rollback_failed",
                "expectedRawHash": expected_raw,
                "actualRawHash": actual_raw,
                "restore": restored,
            },
        ) from failure
    detail = {
        **failure.detail,
        **base_detail,
        "terminal": "rolled_back",
        "rolledBack": True,
        "restoredRawHash": actual_raw,
        "restore": restored,
    }
    raise EirError(
        failure.code,
        failure.message,
        exit_code=failure.exit_code,
        detail=detail,
    ) from failure


def _open_prepared_session(cli: LcedaCLI, index: Path) -> tuple[str, dict[str, Any]]:
    """Open a headless session and wait for the schematic document to be ready.

    Closing a session and immediately opening the same local folder project can
    transiently yield an empty project tree (E_TREE_NOT_READY); retry with a
    short delay instead of treating that as a project error.
    """
    last_error: EirError | None = None
    for attempt in range(3):
        session_id: str | None = None
        ready = False
        try:
            session_id = cli.open_project(index, headless=True)
            prep = cli.invoke(session_id, _PREPARE_JS, timeout_ms=90_000)
            if isinstance(prep, dict) and prep.get("ok"):
                ready = True
                return session_id, prep
            err = prep.get("error") if isinstance(prep, dict) else None
            last_error = EirError(
                (err or {}).get("code") or E_OPERATION_FAILED,
                f"editor preparation failed: {(err or {}).get('message') or prep}",
                exit_code=EXIT_FAIL,
                detail={"stage": "prepare", "error": err, "attempt": attempt + 1},
            )
        except AdapterError as exc:
            last_error = EirError(
                E_OPERATION_FAILED,
                f"editor session failed: {exc}",
                exit_code=EXIT_FAIL,
                detail={"stage": "prepare", "attempt": attempt + 1},
            )
        finally:
            if session_id and not ready:
                try:
                    cli.close_session(session_id, destroy=True)
                except AdapterError:
                    pass
        if attempt < 2:
            time.sleep(2.0)
    assert last_error is not None
    raise last_error


class _ConcurrentEdit(Exception):
    """Raised when a source-file change outside the editor's expected writes is seen."""

    def __init__(self, changes: dict[str, Any]) -> None:
        super().__init__("concurrent modification detected")
        self.changes = changes


def _concurrent_changes(
    project_root: Path,
    baseline_entries: list[dict[str, Any]],
    schematic_name: str | None,
) -> dict[str, Any]:
    """Unexpected source-file changes relative to the pre-transaction manifest.

    The editor's own writes are confined to the project index (``*.eprj3``) and
    the active schematic folder (``sch/<schematicName>/*.esch2`` / ``.ecfg``).
    Any new, removed, or modified source file outside that set is treated as an
    external (human/other tool) edit.
    """
    baseline = {str(e["path"]): (int(e["size"]), str(e["sha256"])) for e in baseline_entries}
    current = {str(e["path"]): (int(e["size"]), str(e["sha256"])) for e in file_manifest(project_root)}
    prefix = f"sch/{schematic_name}/" if schematic_name else None

    def editor_writable(path: str) -> bool:
        if path.endswith(".eprj3"):
            return True
        if prefix and path.startswith(prefix) and path.endswith((".esch2", ".ecfg")):
            return True
        return False

    new = sorted(path for path in current if path not in baseline)
    removed = sorted(path for path in baseline if path not in current)
    changed = sorted(
        path
        for path in current
        if path in baseline and current[path] != baseline[path] and not editor_writable(path)
    )
    return {"new": new, "changed": changed, "removed": removed}


def _execute_session_operations(
    cli: LcedaCLI,
    session_id: str,
    scope: dict[str, Any],
    changeset: dict[str, Any],
    *,
    project_root: Path,
    before_manifest: list[dict[str, Any]],
    schematic_name: str | None,
    inject: str | None,
    op_results: list[dict[str, Any]],
    degraded: list[dict[str, Any]],
) -> dict[str, Any]:
    """Run all operations in order, then wait for persistence (or inject slow wait)."""
    def check_concurrent() -> None:
        changes = _concurrent_changes(project_root, before_manifest, schematic_name)
        if changes["new"] or changes["changed"] or changes["removed"]:
            raise _ConcurrentEdit(changes)

    check_concurrent()
    for op in sorted(changeset["operations"], key=lambda item: item["seq"]):
        script = build_op_script(scope, op)
        result = cli.invoke(session_id, script, timeout_ms=180_000)
        if not isinstance(result, dict):
            raise EirError(
                E_OPERATION_FAILED,
                f"operation seq={op['seq']} returned unexpected payload",
                exit_code=EXIT_FAIL,
            )
        if not result.get("ok"):
            err = result.get("error") or {}
            raise EirError(
                str(err.get("code") or E_OPERATION_FAILED),
                f"seq={op['seq']} {op['op']}: {err.get('message') or 'operation failed'}",
                exit_code=EXIT_FAIL,
                detail={"seq": op["seq"], "op": op["op"], "error": err},
            )
        op_results.append(
            {
                "seq": op["seq"],
                "op": op["op"],
                "action": result.get("action"),
                "result": result,
            }
        )
        if inject == "readback_mismatch" and len(op_results) == 1:
            raise EirError(
                E_READBACK_MISMATCH,
                f"injected readback mismatch after seq={op['seq']}",
                exit_code=EXIT_FAIL,
                detail={"injected": "readback_mismatch", "seq": op["seq"]},
            )
        if inject == "external_edit" and len(op_results) == 1:
            marker = project_root / "external-edit.marker"
            marker.write_text("injected external edit during apply\n", encoding="utf-8")
        check_concurrent()
    if inject == "persist_timeout":
        degraded.append(
            {
                "capability": "persist.barrier",
                "state": "degraded",
                "reason": "injected persist_timeout; directory raw hash verification used",
            }
        )
        return {
            "ok": True,
            "degraded": "persist.barrier",
            "reason": "injected persist_timeout; falling back to raw_hash verification",
        }
    persist = cli.invoke(
        session_id,
        _PERSIST_JS.replace("__SCOPE__", _js_literal(scope)),
        timeout_ms=120_000,
    )
    if not isinstance(persist, dict) or not persist.get("ok"):
        err = (persist or {}).get("error") if isinstance(persist, dict) else None
        raise EirError(
            E_PERSIST_FAILED,
            f"persist wait failed: {(err or {}).get('message') or persist}",
            exit_code=EXIT_FAIL,
            detail={"error": err},
        )
    return persist


def apply_transaction(
    project: str | os.PathLike[str],
    changeset: dict[str, Any],
    *,
    exe: str | os.PathLike[str] | None = None,
    blocks_path: str | os.PathLike[str] | None = None,
    suite_path: str | os.PathLike[str] | None = None,
    backup_root: str | os.PathLike[str] | None = None,
    capabilities: dict[str, Any] | None = None,
    inject: str | None = None,
) -> dict[str, Any]:
    """Apply *changeset* transactionally to a local ``.eprj3`` folder project.

    On success returns a ``transaction/v1`` report and removes the backup.
    On any failure after a write, restores the backup (raw hash verified) and
    raises ``EirError`` with ``rolledBack=True`` in the detail; rollback
    failure raises ``E_ROLLBACK_FAILED`` (exit code 4) and keeps the backup.
    """
    if inject is not None and inject not in SUPPORTED_INJECTIONS:
        raise EirError(
            "E_INVALID_INPUT",
            f"unknown fault injection {inject!r}; supported: {sorted(SUPPORTED_INJECTIONS)}",
            exit_code=EXIT_INVALID_INPUT,
        )
    changeset_mod.validate(changeset)
    project_root, index = _project_root(project)
    postconditions = changeset.get("postconditions") or []

    # Resource preflight: fail before any write if a postcondition cannot run.
    needs_blocks = any(c["type"] == "intent_pass" for c in postconditions)
    needs_suite = any(c["type"] == "regression_pass" for c in postconditions)
    if needs_blocks and not blocks_path:
        raise EirError(
            "E_INVALID_INPUT",
            "changeset declares intent_pass but no --blocks blocks.yaml was provided",
            exit_code=EXIT_INVALID_INPUT,
        )
    if needs_suite and not suite_path:
        raise EirError(
            "E_INVALID_INPUT",
            "changeset declares regression_pass but no --suite tests.yaml was provided",
            exit_code=EXIT_INVALID_INPUT,
        )
    suite_doc: dict[str, Any] | None = None
    if suite_path:
        try:
            suite_doc = regression.load_suite(suite_path)
        except (FileNotFoundError, ValueError) as exc:
            raise EirError(
                "E_INVALID_INPUT",
                f"invalid regression suite: {exc}",
                exit_code=EXIT_INVALID_INPUT,
            ) from exc

    try:
        cli = LcedaCLI(exe)
    except AdapterError as exc:
        raise EirError(E_ADAPTER_UNAVAILABLE, str(exc), exit_code=EXIT_BLOCKED) from exc

    try:
        before = snapshot.take_snapshot(project_root, blocks_path=blocks_path, exe=str(cli.exe))
    except AdapterError as exc:
        raise EirError(E_SNAPSHOT_FAILED, f"baseline snapshot failed: {exc}", exit_code=EXIT_FAIL) from exc
    changeset_mod.check_preconditions(changeset, before, capabilities=capabilities)
    if needs_blocks and not isinstance(before.get("blocks"), dict):
        raise EirError(
            "E_INVALID_INPUT",
            "changeset declares intent_pass but the snapshot has no blocks document",
            exit_code=EXIT_INVALID_INPUT,
        )
    updated_blocks = changeset_mod.apply_block_updates(
        before.get("blocks"), changeset.get("blockUpdates") or []
    )
    before_manifest = file_manifest(project_root)
    schematic_name = (before.get("schematic") or {}).get("name")
    baseline_project_id = str(changeset["baseline"].get("projectId"))
    snapshot_project_id = str((before.get("project") or {}).get("projectId"))

    if inject == "netlist_export_fail":
        raise EirError(
            "E_NETLIST_UNAVAILABLE",
            "injected netlist export failure (pre-write capability gate)",
            exit_code=EXIT_BLOCKED,
            detail={"injected": "netlist_export_fail", "writes": 0},
        )

    base_dir = (
        Path(backup_root).expanduser().resolve()
        if backup_root
        else project_root.parent / ".eir" / "backups"
    )
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_dir = base_dir / f"{_safe_name(str(changeset['changesetId']))}-{stamp}-{uuid.uuid4().hex[:6]}"
    try:
        backup = backup_project(project_root, backup_dir)
    except Exception as exc:  # noqa: BLE001
        raise EirError(
            E_OPERATION_FAILED,
            f"backup failed before any write: {exc}",
            exit_code=EXIT_FAIL,
            detail={"stage": "backup", "backupDir": str(backup_dir)},
        ) from exc

    # External edit after baseline snapshot but before the first write: zero
    # writes, never overwrite the human change, and do not enter the editor.
    if inject == "external_edit_before":
        marker = project_root / "external-edit.marker"
        marker.write_text("injected external edit before apply\n", encoding="utf-8")
    if raw_hash(project_root) != before["hashes"]["raw"]:
        try:
            shutil.rmtree(backup_dir)
        except OSError:
            pass
        raise EirError(
            E_BASELINE_DRIFT,
            "project changed on disk after the baseline snapshot; zero writes performed",
            exit_code=EXIT_INVALID_INPUT,
            detail={
                "stage": "pre_write",
                "expected": before["hashes"]["raw"],
                "actual": raw_hash(project_root),
                "injected": "external_edit_before" if inject == "external_edit_before" else None,
                "writes": 0,
            },
        )

    op_results: list[dict[str, Any]] = []
    persist_info: dict[str, Any] = {}
    degraded: list[dict[str, Any]] = []
    failure: EirError | None = None
    concurrent_error: EirError | None = None

    session_id: str | None = None
    try:
        session_id, prep = _open_prepared_session(cli, index)
        scope = _render_scope(prep)
        # The active editor must be the same project the baseline was read from.
        if before.get("project", {}).get("projectId") and str(prep["projectId"]) != str(
            before["project"]["projectId"]
        ):
            raise EirError(
                E_BASELINE_DRIFT,
                "opened editor project differs from the snapshot project",
                exit_code=EXIT_INVALID_INPUT,
            )
        # Real library lookup for every ensure/replace target before any write:
        # unresolved targets raise E_UNRESOLVABLE (exit 3, candidates listed).
        library_mod.preflight_changeset(cli, session_id, changeset, scope)
        persist_info = _execute_session_operations(
            cli,
            session_id,
            scope,
            changeset,
            project_root=project_root,
            before_manifest=before_manifest,
            schematic_name=schematic_name,
            inject=inject,
            op_results=op_results,
            degraded=degraded,
        )
    except _ConcurrentEdit as exc:
        concurrent_error = EirError(
            E_CONCURRENT_MODIFICATION,
            "external modification detected during apply; aborted without automatic rollback to preserve the edit",
            exit_code=EXIT_FAIL,
            detail={
                "terminal": "concurrent_modification",
                "rolledBack": False,
                "backupDir": str(backup_dir),
                "externalChanges": exc.changes,
                "operationsExecuted": op_results,
                "injected": "external_edit" if inject == "external_edit" else None,
            },
        )
    except EirError as exc:
        if exc.code == E_UNRESOLVABLE and exc.exit_code != EXIT_INVALID_INPUT:
            failure = EirError(exc.code, exc.message, exit_code=EXIT_INVALID_INPUT, detail=exc.detail)
        else:
            failure = exc
    except AdapterError as exc:
        failure = EirError(E_OPERATION_FAILED, f"adapter failure: {exc}", exit_code=EXIT_FAIL)
    except Exception as exc:  # noqa: BLE001
        failure = EirError(E_OPERATION_FAILED, f"unexpected executor error: {exc}", exit_code=EXIT_FAIL)
    finally:
        if session_id:
            try:
                cli.close_session(session_id, destroy=True)
            except AdapterError:
                pass
            # Give the editor a moment to release the local folder project.
            time.sleep(1.0)

    if concurrent_error is not None:
        # Deliberately do NOT restore from backup: that could overwrite the
        # external edit.  Backup stays on disk for manual recovery.
        raise concurrent_error
    if failure is not None:
        if not op_results and failure.code in (E_UNRESOLVABLE, E_LIBRARY_UNAVAILABLE):
            # Preflight rejection before any write: drop the unused backup and
            # surface the machine-readable error (no rollback noise).
            try:
                shutil.rmtree(backup_dir, ignore_errors=True)
            except OSError:
                pass
            raise failure
        _rollback_or_raise(project_root, backup_dir, failure, op_results, before, inject)

    # Session is closed.  Verify the final on-disk state and postconditions.
    try:
        after = snapshot.take_snapshot(project_root, blocks_path=blocks_path, exe=str(cli.exe))
    except Exception as exc:  # noqa: BLE001
        failure = EirError(
            E_OPERATION_FAILED,
            f"post-apply snapshot failed: {exc}",
            exit_code=EXIT_FAIL,
            detail={"stage": "snapshot_after"},
        )
        _rollback_or_raise(project_root, backup_dir, failure, op_results, before, inject)

    try:
        post_results = evaluate_postconditions(
            changeset,
            before,
            after,
            updated_blocks=updated_blocks,
            suite=suite_doc,
            capabilities=capabilities,
            degraded=degraded,
        )
    except Exception as exc:  # noqa: BLE001
        failure = EirError(
            E_POSTCONDITION_FAILED,
            f"postcondition evaluation failed: {exc}",
            exit_code=EXIT_FAIL,
            detail={"stage": "postconditions", "error": str(exc)},
        )
        _rollback_or_raise(project_root, backup_dir, failure, op_results, before, inject)
    post_state = postconditions_state(post_results)
    if post_state != assertions.PASS:
        evidence = [
            {"type": r["type"], "state": r["state"], "evidence": r["evidence"]}
            for r in post_results
            if r["state"] != assertions.PASS
        ]
        failure = EirError(
            E_POSTCONDITION_FAILED,
            f"postconditions did not pass (state={post_state})",
            exit_code=EXIT_FAIL,
            detail={"postconditions": post_results, "nonPassing": evidence},
        )
        _rollback_or_raise(project_root, backup_dir, failure, op_results, before, inject)

    if inject == "persist_timeout":
        # Directory hash proof: the after snapshot was read fresh from disk.
        if after["hashes"]["raw"] != raw_hash(project_root):
            failure = EirError(
                E_READBACK_MISMATCH,
                "raw hash verification failed after degraded persistence wait",
                exit_code=EXIT_FAIL,
            )
            _rollback_or_raise(project_root, backup_dir, failure, op_results, before, inject)

    change = diff_mod.diff_snapshots(before, after)
    raw_now = raw_hash(project_root)
    backup_cleaned = False
    try:
        shutil.rmtree(backup_dir)
        backup_cleaned = not backup_dir.exists()
    except OSError:
        backup_cleaned = False
    return {
        "schema": "transaction/v1",
        "ok": True,
        "state": "COMMITTED",
        "changesetId": changeset["changesetId"],
        "round": changeset["round"],
        "request": changeset.get("request"),
        "project": before.get("project"),
        "baselineProjectIdMatches": baseline_project_id == snapshot_project_id,
        "operations": op_results,
        "persist": persist_info,
        "proofs": {
            "readback": {"operations": len(op_results), "all_ok": True},
            "raw_hash": {
                "before": before["hashes"]["raw"],
                "after": after["hashes"]["raw"],
                "directoryMatchesSnapshot": raw_now == after["hashes"]["raw"],
            },
            "semantic_hash": {
                "before": before["hashes"]["semantic"],
                "after": after["hashes"]["semantic"],
            },
            "intent_hash": {
                "before": before["hashes"]["intent"],
                "after": after["hashes"]["intent"],
            },
            "protected_hash": {
                "before": before["hashes"]["protected"],
                "after": after["hashes"]["protected"],
            },
            "netlist": {
                "source": "sch_Netlist.getNetlist('JLCEDA')",
                "before": {
                    "components": len(before.get("components") or []),
                    "pins": len(before.get("pins") or []),
                    "nets": len(before.get("nets") or []),
                },
                "after": {
                    "components": len(after.get("components") or []),
                    "pins": len(after.get("pins") or []),
                    "nets": len(after.get("nets") or []),
                },
            },
        },
        "hashes": {"before": before["hashes"], "after": after["hashes"]},
        "diff": {
            "components": change["components"],
            "nets": {
                "added": change["nets"]["added"],
                "removed": change["nets"]["removed"],
                "display_only": change["display_only"],
            },
        },
        "postconditions": post_results,
        "degraded": degraded,
        "backup": {
            "dir": backup["backupDir"],
            "files": backup["files"],
            "cleaned": backup_cleaned,
        },
    }
