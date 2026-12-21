"""Capability probing and the ``capabilities/1`` manifest (P2/P3/G16).

``doctor`` without flags stays a fast client/bridge check.  With ``--probe``
(and a local project) or ``--editor`` it opens a short read-only headless
session and records what actually worked:

- the schematic page opened and became ready (active editor kind);
- ``sch_Netlist.getNetlist('JLCEDA')`` returned a non-empty netlist;
- ``sch_ManufactureData.getBomFile('csv')`` returned a readable file;
- ``sch_SourcePrimitiveComponent.get`` returned pins with numeric geometry;
- the write API surface and the two BETA barriers exist (presence check only,
  no write is performed by the probe).

A critical capability that is not ``available`` blocks (exit 2); anything that
is unavailable is listed in ``degraded`` so nothing is silently downgraded.
"""
from __future__ import annotations

import os
import time
from typing import Any

from . import __version__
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
    E_PROJECT_NOT_FOUND,
    E_UNSUPPORTED_PROJECT_MODE,
    EXIT_BLOCKED,
    EXIT_INVALID_INPUT,
    EirError,
)

SCHEMA = "capabilities/1"

_PROBE_JS = r"""
const sleep = (ms) => new Promise((r) => eda.sys_Timer.setTimeoutTimer('eir-cap-' + Math.random(), ms, r));
const out = { ok: true, warnings: [] };
try { await eda.dmt_Project.waitForReady(); } catch (e) {}
let boards = null;
for (let i = 0; i < 40; i++) {
  try {
    const b = await eda.dmt_Board.getAllBoardsInfo();
    if (b && b.length && b[0].schematic && b[0].schematic.page && b[0].schematic.page.length) { boards = b; break; }
  } catch (e) {}
  await sleep(400);
}
if (!boards) return { ok: false, error: { code: 'E_TREE_NOT_READY', message: 'project tree not ready after 16s' } };
const board = boards[0];
const page = board.schematic.page[0];
const schematicName = board.schematic.name;
const pageName = page.name;
const current = await eda.dmt_Project.getCurrentProjectInfo();
const projectId = current.uuid;
const scope = { projectId: projectId, schematicName: schematicName, pageName: pageName };
out.projectId = projectId;

let tabId = null;
try {
  tabId = await eda.dmt_EditorControl.openDocument(page.uuid);
  try { await eda.dmt_EditorControl.waitForDocumentReady(tabId, 20000); } catch (e) { out.warnings.push('waitForDocumentReady: ' + String(e && e.message || e).slice(0, 120)); }
} catch (e) { out.warnings.push('openDocument: ' + String(e && e.message || e).slice(0, 120)); }

let readyState = null;
try { readyState = await eda.dmt_EditorControl.getDocumentReadyState(tabId); } catch (e) {}
out.readyState = readyState;

let consistentOk = false;
const hasConsistent = typeof eda.sch_Document?.waitForAllDocsConsistent === 'function';
if (hasConsistent) {
  try { await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 20000 }); consistentOk = true; } catch (e) { out.warnings.push('waitForAllDocsConsistent: ' + String(e && e.message || e).slice(0, 120)); }
}
await sleep(800);

out.editor = { tabId: tabId, tabs: [], activeKind: null, activeDocumentType: null };
try {
  const tree = await eda.dmt_EditorControl.getSplitScreenTree();
  const tabs = [];
  (function walk(node) {
    if (!node) return;
    if (Array.isArray(node.tabs)) tabs.push(...node.tabs);
    (node.children || []).forEach(walk);
  })(tree);
  out.editor.tabs = tabs.map((t) => ({ title: t.title, tabId: t.tabId, documentType: t.documentType }));
  const active = tabs.find((t) => t.tabId === tabId) || null;
  if (active) {
    out.editor.activeDocumentType = active.documentType;
    out.editor.activeKind = ({ '-1': 'home', '0': 'blank', '1': 'schematic', '2': 'symbol', '3': 'pcb', '4': 'footprint', '5': 'project' })[String(active.documentType)] || ('type-' + active.documentType);
  }
} catch (e) { out.warnings.push('getSplitScreenTree: ' + String(e && e.message || e).slice(0, 120)); }

out.netlist = { ok: false, length: 0, error: null };
try {
  const raw = await eda.sch_Netlist.getNetlist('JLCEDA');
  out.netlist.length = raw ? raw.length : 0;
  out.netlist.ok = !!(raw && raw.length > 2);
  if (out.netlist.ok) {
    let parsed = null;
    try { parsed = JSON.parse(raw); } catch (e) {}
    const comps = (parsed && parsed.components) || {};
    const keys = Object.keys(comps);
    out.netlist.components = keys.length;
    let designator = null;
    for (const k of keys) {
      const d = comps[k] && comps[k].props && comps[k].props.Designator;
      if (d) { designator = String(d); break; }
    }
    out.source = { ok: false, designator: null, pins: 0, geometry: false, error: null };
    if (designator) {
      try {
        const g = await eda.sch_SourcePrimitiveComponent.get({ ...scope, designator: designator });
        if (g && g.ok && g.value) {
          const pins = Array.isArray(g.value.pins) ? g.value.pins : [];
          out.source.designator = designator;
          out.source.pins = pins.length;
          out.source.geometry = pins.length > 0 && pins.every((p) => typeof p.x === 'number' && typeof p.y === 'number');
          out.source.ok = true;
        } else {
          out.source.error = JSON.stringify(g && g.error).slice(0, 160);
        }
      } catch (e) { out.source.error = String(e && e.message || e).slice(0, 160); }
    }
  }
} catch (e) { out.netlist.error = String(e && e.message || e).slice(0, 200); }

out.bom = { ok: false, bytes: 0, error: null };
try {
  const f = await eda.sch_ManufactureData.getBomFile('eir-probe-bom', 'csv');
  if (f && typeof f.text === 'function') {
    const text = await f.text();
    out.bom.bytes = text ? text.length : 0;
    out.bom.ok = out.bom.bytes > 0;
    if (out.bom.ok) out.bom.rows = Math.max(0, text.split(/\r?\n/).filter((l) => l.trim().length > 0).length - 1);
  } else {
    out.bom.error = 'getBomFile returned no readable file';
  }
} catch (e) { out.bom.error = String(e && e.message || e).slice(0, 200); }

let persistOk = false;
const hasPersist = typeof eda.sch_SourceDocument?.waitForPersistReady === 'function';
if (hasPersist) {
  try {
    const w = await eda.sch_SourceDocument.waitForPersistReady({ projectId: projectId });
    persistOk = !!(w && w.ok);
  } catch (e) { out.warnings.push('waitForPersistReady: ' + String(e && e.message || e).slice(0, 120)); }
}
out.persist = { api: hasPersist, ok: persistOk };
out.canvas = { api: hasConsistent, ok: consistentOk };
out.writeApis = {
  componentAdd: typeof eda.sch_SourcePrimitiveComponent?.add === 'function',
  componentUpdate: typeof eda.sch_SourcePrimitiveComponent?.update === 'function',
  componentRemove: typeof eda.sch_SourcePrimitiveComponent?.remove === 'function',
  componentReplace: typeof eda.sch_SourcePrimitiveComponent?.replace === 'function',
  wireAdd: typeof eda.sch_SourcePrimitiveWire?.add === 'function',
  removePinWires: typeof eda.sch_SourcePrimitiveWire?.removePinWires === 'function',
  addNetLabel: typeof eda.sch_SourcePrimitiveAttribute?.addNetLabel === 'function',
  documentSave: typeof eda.sch_Document?.save === 'function',
};
return out;
"""


def probe_live(project: str | os.PathLike[str], *, exe: str | None = None) -> dict[str, Any]:
    """Open a headless session on *project* and run the read-only capability probe."""
    try:
        index = resolve_project_index(project)
    except AdapterError as exc:
        raise EirError(E_PROJECT_NOT_FOUND, str(exc), exit_code=EXIT_INVALID_INPUT) from exc
    if not index.is_file():
        raise EirError(E_PROJECT_NOT_FOUND, f"project not found: {index}", exit_code=EXIT_INVALID_INPUT)
    if index.suffix.lower() != ".eprj3":
        raise EirError(
            E_UNSUPPORTED_PROJECT_MODE,
            f"only local folder .eprj3 projects are supported: {index}",
            exit_code=EXIT_BLOCKED,
        )
    try:
        cli = LcedaCLI(exe)
    except AdapterError as exc:
        raise EirError(E_ADAPTER_UNAVAILABLE, str(exc), exit_code=EXIT_BLOCKED) from exc

    payload: Any = None
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with cli.session(index) as session_id:
                payload = cli.invoke(session_id, _PROBE_JS, timeout_ms=180_000)
        except AdapterError as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2.0)
                continue
            raise EirError(
                E_ADAPTER_UNAVAILABLE,
                f"capability probe failed: {exc}",
                exit_code=EXIT_BLOCKED,
            ) from exc
        if isinstance(payload, dict) and payload.get("ok"):
            break
        code = payload.get("error", {}).get("code") if isinstance(payload, dict) else None
        last_error = EirError(
            E_ADAPTER_UNAVAILABLE,
            f"capability probe failed: {code}: {(payload or {}).get('error', {}).get('message', '')}",
            exit_code=EXIT_BLOCKED,
        )
        if code == "E_TREE_NOT_READY" and attempt < 2:
            time.sleep(2.0)
            continue
        break
    if not isinstance(payload, dict) or not payload.get("ok"):
        if isinstance(last_error, EirError):
            raise last_error
        raise EirError(E_ADAPTER_UNAVAILABLE, "capability probe failed", exit_code=EXIT_BLOCKED)
    payload.pop("ok", None)
    return payload


def _cap(state: str, critical: bool, **extra: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"state": state, "critical": critical}
    entry.update({k: v for k, v in extra.items() if v is not None})
    return entry


def _unknown_capabilities(reason: str) -> dict[str, dict[str, Any]]:
    return {
        "source.read": _cap("unknown", True, reason=reason),
        "source.write": _cap("unknown", True, reason=reason),
        "netlist.export": _cap("unknown", True, reason=reason),
        "bom.export": _cap("unknown", False, reason=reason),
        "persist.barrier": _cap("unknown", False, reason=reason),
        "canvas.barrier": _cap("unknown", False, reason=reason),
        "pin.geometry": _cap("unknown", False, reason=reason),
        "pcb.readonly": _cap(
            "unavailable",
            False,
            reason="PCB source API is alpha; read-only protection defaults to SKIP",
        ),
    }


def _probed_capabilities(probe: dict[str, Any]) -> dict[str, dict[str, Any]]:
    netlist = probe.get("netlist") or {}
    source = probe.get("source") or {}
    bom = probe.get("bom") or {}
    persist = probe.get("persist") or {}
    canvas = probe.get("canvas") or {}
    apis = probe.get("writeApis") or {}
    required_write = ("componentAdd", "componentUpdate", "componentRemove", "componentReplace", "wireAdd", "removePinWires", "addNetLabel", "documentSave")
    missing_write = [name for name in required_write if not apis.get(name)]
    source_ok = bool(source.get("ok"))
    write_ok = bool(source_ok and not missing_write)

    caps: dict[str, dict[str, Any]] = {}
    if source_ok:
        caps["source.read"] = _cap(
            "available",
            True,
            via="sch_SourcePrimitiveComponent.get (probe read %s, %s pins)" % (source.get("designator"), source.get("pins")),
        )
    else:
        caps["source.read"] = _cap("unavailable", True, reason=f"source probe failed: {source.get('error') or 'no designator'}")
    if write_ok:
        caps["source.write"] = _cap(
            "available",
            True,
            via="api surface present: sch_SourcePrimitiveComponent.add/update/remove/replace + sch_SourcePrimitiveWire.add/removePinWires + addNetLabel + sch_Document.save (no write performed by probe)",
        )
    else:
        caps["source.write"] = _cap(
            "unavailable",
            True,
            reason=("source read failed" if not source_ok else f"missing write APIs: {missing_write}"),
        )
    if netlist.get("ok"):
        caps["netlist.export"] = _cap("available", True, via="sch_Netlist.getNetlist('JLCEDA')")
    else:
        caps["netlist.export"] = _cap("unavailable", True, reason=f"netlist empty or failed: {netlist.get('error') or 'empty'}")
    if bom.get("ok"):
        caps["bom.export"] = _cap("available", False, via="sch_ManufactureData.getBomFile('csv')")
    else:
        caps["bom.export"] = _cap("unavailable", False, reason=f"getBomFile failed: {bom.get('error') or 'empty'}")
    if persist.get("api") and persist.get("ok"):
        caps["persist.barrier"] = _cap("available", False, note="BETA; waitForPersistReady returned ok in probe")
    else:
        caps["persist.barrier"] = _cap(
            "unavailable",
            False,
            reason="waitForPersistReady not present" if not persist.get("api") else "waitForPersistReady returned not ok",
        )
    if canvas.get("api") and canvas.get("ok"):
        caps["canvas.barrier"] = _cap("available", False, note="BETA; waitForAllDocsConsistent returned ok in probe")
    else:
        caps["canvas.barrier"] = _cap(
            "unavailable",
            False,
            reason="waitForAllDocsConsistent not present" if not canvas.get("api") else "waitForAllDocsConsistent failed",
        )
    if source_ok and source.get("geometry"):
        caps["pin.geometry"] = _cap("available", False, via="sch_SourcePrimitiveComponent.get().pins with numeric x/y")
    else:
        caps["pin.geometry"] = _cap("unavailable", False, reason="pins did not expose numeric geometry")
    caps["pcb.readonly"] = _cap(
        "unavailable",
        False,
        reason="PCB source API is alpha; read-only protection defaults to SKIP",
    )
    return caps


def build_manifest(
    *,
    version_raw: str | None,
    mode_info: dict[str, Any] | None,
    project_mode: str | None,
    probe: dict[str, Any] | None = None,
    probe_skipped: str | None = None,
) -> dict[str, Any]:
    """Assemble a ``capabilities/1`` manifest from bridge info and optional live probe."""
    version = parse_version(version_raw)
    version_ok = bool(version and version >= MIN_CLIENT_VERSION)
    # ``mode_info`` is the bridge doctor value: connected / versionMatch / endpoint / mode.
    info = mode_info or {}
    connected = bool(info.get("connected"))
    version_match = bool(info.get("versionMatch"))

    if isinstance(probe, dict):
        capabilities = _probed_capabilities(probe)
        degraded = sorted(name for name, entry in capabilities.items() if entry.get("state") != "available")
        editor = probe.get("editor") or {}
        active_kind = editor.get("activeKind")
        probe_block: dict[str, Any] = {
            "performed": True,
            "readOnly": True,
            "projectId": probe.get("projectId"),
            "readyState": probe.get("readyState"),
            "activeKind": active_kind,
            "tabs": [t.get("title") for t in (editor.get("tabs") or [])],
            "netlist": probe.get("netlist"),
            "bom": probe.get("bom"),
            "source": probe.get("source"),
            "persist": probe.get("persist"),
            "canvas": probe.get("canvas"),
            "writeApis": probe.get("writeApis"),
            "warnings": probe.get("warnings") or [],
        }
        note = "live read-only probe performed; capability states reflect the probe"
    else:
        capabilities = _unknown_capabilities(
            probe_skipped or "not probed (run 'eir doctor --probe --project <p>')"
        )
        degraded = ["pcb.readonly"]
        active_kind = None
        probe_block = {"performed": False, "skipped": probe_skipped or "no live probe requested"}
        note = "bridge probed; capability states stay 'unknown' until 'eir doctor --probe --project <p>'"

    critical_blocked = sorted(
        name
        for name, entry in capabilities.items()
        if entry.get("critical") and entry.get("state") != "available" and isinstance(probe, dict)
    )
    return {
        "schema": SCHEMA,
        "tool": {"name": "eir", "version": __version__},
        "client": {
            "version": format_version(version),
            "rawVersion": version_raw,
            "distribution": "lceda-pro",
            "cliCapable": version_ok,
        },
        "editor": {
            "connected": connected,
            "versionMatch": version_match,
            "endpoint": info.get("endpoint"),
            "mode": info.get("mode"),
            "activeKind": active_kind,
            "projectMode": project_mode,
        },
        "capabilities": capabilities,
        "degraded": degraded,
        "blockedBy": {"criticalCapabilities": critical_blocked},
        "probe": probe_block,
        "note": note,
    }


def probe_project_mode(project: str | os.PathLike[str] | None) -> str | None:
    if not project:
        return None
    return "local-folder" if is_local_folder_project(project) else "unsupported"


def collect_manifest(
    project: str | os.PathLike[str] | None = None,
    *,
    exe: str | None = None,
    probe: bool = False,
    editor: bool = False,
) -> dict[str, Any]:
    """Run the bridge checks and (optionally) the live read-only project probe."""
    exe_path = find_exe(exe)
    if exe_path is None:
        raise EirError(
            E_ADAPTER_UNAVAILABLE,
            "lceda-pro executable not found; pass --exe PATH or set EIR_LCEDA_PRO_EXE",
            exit_code=EXIT_BLOCKED,
        )
    if editor and not project:
        raise EirError(
            E_INVALID_INPUT,
            "--editor requires --project <local .eprj3 folder>",
            exit_code=EXIT_INVALID_INPUT,
        )
    try:
        cli = LcedaCLI(exe_path)
        doc = cli.doctor()
        mode = cli.mode()
    except AdapterError as exc:
        raise EirError(E_ADAPTER_UNAVAILABLE, str(exc), exit_code=EXIT_BLOCKED) from exc
    dv = doc.get("value") or {}
    mode_value = (mode.get("value") or {}).get("mode")
    project_mode = probe_project_mode(project)
    live: dict[str, Any] | None = None
    skipped: str | None = None
    if probe or editor:
        if project:
            live = probe_live(project, exe=str(exe_path))
        else:
            skipped = "no --project given; only client/bridge was probed"
    return build_manifest(
        version_raw=dv.get("bridgeVersion"),
        mode_info={
            "connected": dv.get("connected"),
            "versionMatch": dv.get("versionMatch"),
            "endpoint": dv.get("endpoint"),
            "mode": mode_value,
        },
        project_mode=project_mode,
        probe=live,
        probe_skipped=skipped,
    )
