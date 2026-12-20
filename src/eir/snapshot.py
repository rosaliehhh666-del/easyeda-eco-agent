"""Read-only snapshot and the four hashes (docs/03 §2, §3, §9).

Implementation notes (M1 W1, verified in docs/07 API-10...API-12):

- after ``open`` the project tree can be empty until ``waitForReady()`` plus a
  poll (the first board can exist with ``schematic.page == []``), so the reader
  polls until the page list is non-empty;
- electrical truth is read from ``sch_Netlist.getNetlist('JLCEDA')`` after the
  schematic page is active and ``waitForAllDocsConsistent`` has settled;
- component geometry/properties come from ``sch_SourcePrimitiveComponent.get``;
- net identity is the endpoint-set hash; net labels are display-only.

Hash definitions (docs/03 §2.2):

- ``raw``       batch hash over ``(path, size, sha256)`` of every source file;
- ``semantic``  canonical payload of electrical identity only (no coordinates,
                no rotation, no display net labels);
- ``intent``    canonical ``blocks.yaml`` document (``null`` when not given);
- ``protected`` selected protected objects; selection happens in the changeset
                (verify/apply), so a bare snapshot has an empty selection.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from .adapter import AdapterError, LcedaCLI, format_version, parse_version, resolve_project_index
from .blocks import load_blocks

# Keep the documented order: raw / semantic / intent / protected.
HASH_KEYS: tuple[str, ...] = ("raw", "semantic", "intent", "protected")
EXCLUDED_DIR_NAMES: frozenset[str] = frozenset({".eir", ".git", "__pycache__"})
EXCLUDED_SUFFIXES: tuple[str, ...] = (".tmp", ".log", ".swp")

SCHEMA = "snapshot/v1"

# Executed inside the editor command space via `lceda-pro invoke`.
_READ_JS = r"""
const sleep = (ms) => new Promise((r) => eda.sys_Timer.setTimeoutTimer('eir-' + Math.random(), ms, r));
try { await eda.dmt_Project.waitForReady(); } catch (e) {}
let boards = null;
for (let i = 0; i < 40; i++) {
  try {
    const b = await eda.dmt_Board.getAllBoardsInfo();
    if (b && b.length && b[0].schematic && b[0].schematic.page && b[0].schematic.page.length) { boards = b; break; }
  } catch (e) {}
  await sleep(400);
}
if (!boards) return { error: 'E_TREE_NOT_READY', message: 'project tree not ready after 16s' };
const board = boards[0];
const page = board.schematic.page[0];
const schematicName = board.schematic.name;
const pageName = page.name;
const current = await eda.dmt_Project.getCurrentProjectInfo();
const projectId = current.uuid;
try {
  const tab = await eda.dmt_EditorControl.openDocument(page.uuid);
  try { await eda.dmt_EditorControl.waitForDocumentReady(tab, 20000); } catch (e) {}
} catch (e) {}
await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 20000 }).catch(function () { return null; });
await sleep(1200);
const warnings = [];
let netlist = {};
try {
  const raw = await eda.sch_Netlist.getNetlist('JLCEDA');
  netlist = JSON.parse(raw || '{}');
} catch (e) {
  return { error: 'E_NETLIST_UNAVAILABLE', message: String(e && e.message || e).slice(0, 300) };
}
const netComponents = netlist.components || {};
const designators = [];
for (const key of Object.keys(netComponents)) {
  const item = netComponents[key];
  const d = item && item.props && item.props.Designator;
  if (d) designators.push(String(d));
  else warnings.push('netlist component without Designator: ' + key);
}
designators.sort();
const scope = { projectId: projectId, schematicName: schematicName, pageName: pageName };
const sourceComponents = [];
for (const d of designators) {
  try {
    const g = await eda.sch_SourcePrimitiveComponent.get({ ...scope, designator: d });
    if (g && g.ok) sourceComponents.push(g.value);
    else warnings.push('source read failed for ' + d + ': ' + JSON.stringify(g && g.error).slice(0, 200));
  } catch (e) {
    warnings.push('source read threw for ' + d + ': ' + String(e && e.message || e).slice(0, 160));
  }
}
return {
  project: { projectId: projectId, name: current.name, friendlyName: current.friendlyName },
  schematic: { name: schematicName, page: pageName, pageUuid: page.uuid },
  netlistComponents: netComponents,
  sourceComponents: sourceComponents,
  warnings: warnings
};
"""


def canonical_json(obj: Any) -> str:
    """Deterministic JSON used for every semantic/intent/protected digest."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_canonical(obj: Any) -> str:
    return "sha256:" + sha256_hex(canonical_json(obj).encode("utf-8"))


def _natural_key(text: str) -> list[tuple[int, Any]]:
    """Sort helper: R2 before R10, numeric pin numbers ordered."""
    return [
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in re.split(r"(\d+)", str(text))
        if part != ""
    ]


def net_identity(endpoints: Iterable[str]) -> str:
    """Network identity = hash of the sorted pin-endpoint set (labels excluded)."""
    return hash_canonical(sorted({str(endpoint) for endpoint in endpoints}))


# --- raw hash ---------------------------------------------------------------

def _iter_source_files(root: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIR_NAMES)
        for name in sorted(filenames):
            if name.lower().endswith(EXCLUDED_SUFFIXES):
                continue
            path = Path(dirpath) / name
            if path.is_file():
                yield path


def file_manifest(project: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """Sorted ``[{path, size, sha256}]`` for every source file of an eprj3 folder."""
    root = Path(project).expanduser()
    if not root.is_dir():
        raise ValueError(f"project folder not found: {root}")
    entries: list[dict[str, Any]] = []
    for path in _iter_source_files(root):
        data = path.read_bytes()
        entries.append(
            {
                "path": path.relative_to(root).as_posix(),
                "size": len(data),
                "sha256": sha256_hex(data),
            }
        )
    entries.sort(key=lambda entry: entry["path"])
    return entries


def raw_hash_from_manifest(entries: list[dict[str, Any]]) -> str:
    return hash_canonical(
        [{"path": e["path"], "size": e["size"], "sha256": e["sha256"]} for e in entries]
    )


def raw_hash(project: str | os.PathLike[str]) -> str:
    """``raw_hash``: batch hash over the project's source-file manifest."""
    return raw_hash_from_manifest(file_manifest(project))


# --- snapshot builder (pure) ------------------------------------------------

def _pin_label_map(netlist_components: dict[str, Any]) -> dict[tuple[str, str], str]:
    """``(ref, pinNumber) -> net label`` from the JLCEDA netlist JSON."""
    mapping: dict[tuple[str, str], str] = {}
    for item in (netlist_components or {}).values():
        if not isinstance(item, dict):
            continue
        props = item.get("props") or {}
        ref = props.get("Designator")
        if ref is None:
            continue
        for pin in (item.get("pinInfoMap") or {}).values():
            if not isinstance(pin, dict):
                continue
            number = pin.get("number")
            if number is None:
                number = pin.get("name")
            if number is None:
                continue
            label = pin.get("net")
            if isinstance(label, str) and label.strip():
                mapping[(str(ref), str(number).strip())] = label.strip()
    return mapping


def build_snapshot(
    *,
    project_meta: dict[str, Any],
    schematic: dict[str, Any],
    source_components: list[dict[str, Any]],
    netlist_components: dict[str, Any],
    blocks: dict[str, Any] | None,
    raw_hash_value: str,
    client_version: str | None = None,
    warnings: list[str] | None = None,
    files: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assemble ``snapshot/v1`` and the four hashes from raw client reads."""
    pin_labels = _pin_label_map(netlist_components)
    extra_warnings = list(warnings or [])
    components: list[dict[str, Any]] = []
    pins: list[dict[str, Any]] = []
    endpoints_by_label: dict[str, set[str]] = {}

    for src in source_components:
        if not isinstance(src, dict):
            continue
        props = src.get("properties") or {}
        ref = str(src.get("designator") or props.get("Designator") or "").strip()
        if not ref:
            extra_warnings.append("source component without designator")
            continue
        pin_numbers: list[str] = []
        for pin in sorted(src.get("pins") or [], key=lambda p: _natural_key(p.get("pinNumber", ""))):
            number = str(pin.get("pinNumber", "")).strip()
            if not number:
                continue
            pin_numbers.append(number)
            label = pin_labels.get((ref, number))
            pins.append(
                {
                    "ref": ref,
                    "number": number,
                    "name": pin.get("pinName"),
                    "x": pin.get("x"),
                    "y": pin.get("y"),
                    "netLabel": label,
                    "net": None,  # filled with the endpoint-set identity below
                }
            )
            if label:
                endpoints_by_label.setdefault(label, set()).add(f"{ref}.{number}")
        components.append(
            {
                "ref": ref,
                "uniqueId": props.get("Unique ID"),
                "primitiveId": src.get("primitiveId"),
                "value": props.get("Value"),
                "device": props.get("Device"),
                "deviceName": props.get("DeviceName"),
                "symbol": props.get("Symbol"),
                "footprint": props.get("Footprint"),
                "footprintName": props.get("FootprintName") or props.get("Supplier Footprint"),
                "manufacturerPart": props.get("Manufacturer Part"),
                "supplierPart": props.get("Supplier Part"),
                "lcscPartName": props.get("LCSC Part Name"),
                "at": [src.get("x"), src.get("y")],
                "rotation": src.get("rotation"),
                "mirror": src.get("mirror"),
                "pinNumbers": sorted(pin_numbers, key=_natural_key),
            }
        )

    components.sort(key=lambda c: _natural_key(c["ref"]))
    pins.sort(key=lambda p: (_natural_key(p["ref"]), _natural_key(p["number"])))

    nets_by_identity: dict[str, dict[str, Any]] = {}
    label_to_identity: dict[str, str] = {}
    for label in sorted(endpoints_by_label, key=_natural_key):
        endpoints = sorted(endpoints_by_label[label], key=_natural_key)
        identity = net_identity(endpoints)
        record = nets_by_identity.setdefault(
            identity,
            {"identity": identity, "label": label, "labels": [], "endpoints": endpoints},
        )
        record["labels"].append(label)
        label_to_identity[label] = identity
    nets = []
    for record in nets_by_identity.values():
        record["labels"] = sorted(set(record["labels"]), key=_natural_key)
        record["label"] = record["labels"][0]
        nets.append(record)
    nets.sort(key=lambda n: (_natural_key(n["label"]), n["identity"]))

    for pin in pins:
        if pin["netLabel"]:
            pin["net"] = label_to_identity.get(pin["netLabel"])

    semantic_components = [
        {
            "ref": c["ref"],
            "uniqueId": c["uniqueId"],
            "device": c["device"],
            "symbol": c["symbol"],
            "footprint": c["footprint"],
            "value": c["value"],
            "manufacturerPart": c["manufacturerPart"],
            "supplierPart": c["supplierPart"],
            "pins": c["pinNumbers"],
        }
        for c in components
    ]
    semantic_nets = [{"identity": n["identity"], "endpoints": n["endpoints"]} for n in nets]
    semantic_hash_value = hash_canonical(
        {"components": semantic_components, "nets": semantic_nets}
    )

    protected: list[dict[str, Any]] = []  # selected per changeset.protectedObjects
    hashes = {
        "raw": raw_hash_value,
        "semantic": semantic_hash_value,
        "intent": hash_canonical(blocks),
        "protected": hash_canonical(protected),
    }

    return {
        "schema": SCHEMA,
        "project": {
            "projectId": project_meta.get("projectId"),
            "friendlyName": project_meta.get("friendlyName"),
            "name": project_meta.get("name"),
        },
        "schematic": {
            "name": schematic.get("name"),
            "page": schematic.get("page"),
            "pageUuid": schematic.get("pageUuid"),
        },
        "components": components,
        "pins": pins,
        "nets": nets,
        "files": [
            {"path": str(e["path"]), "size": int(e["size"]), "sha256": str(e["sha256"])}
            for e in (files or [])
        ],
        "blocks": blocks,
        "protected": protected,
        "hashes": hashes,
        "provenance": {
            "clientVersion": client_version,
            "netlist": "sch_Netlist.getNetlist('JLCEDA')",
            "capturedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "warnings": extra_warnings,
        },
    }


def take_snapshot(
    project: str | os.PathLike[str],
    *,
    blocks_path: str | os.PathLike[str] | None = None,
    exe: str | None = None,
) -> dict[str, Any]:
    """Open *project* headless, read it read-only, close, then build the snapshot."""
    index = resolve_project_index(project)
    if index.suffix.lower() != ".eprj3":
        raise AdapterError(
            f"unsupported project mode (only local .eprj3 folder projects): {index}"
        )
    blocks = load_blocks(blocks_path) if blocks_path else None
    cli = LcedaCLI(exe)
    try:
        client_version = format_version(parse_version(cli.version()))
    except AdapterError:
        client_version = None
    payload: Any = None
    last_error: AdapterError | None = None
    for attempt in range(3):
        try:
            with cli.session(index) as session_id:
                payload = cli.invoke(session_id, _READ_JS, timeout_ms=120_000)
        except AdapterError as exc:
            last_error = exc
            payload = None
            if attempt < 2:
                time.sleep(2.0)
                continue
            raise
        if not isinstance(payload, dict):
            last_error = AdapterError(
                f"snapshot read returned unexpected payload: {type(payload).__name__}"
            )
            if attempt < 2:
                time.sleep(2.0)
                continue
            raise last_error
        if payload.get("error") == "E_TREE_NOT_READY" and attempt < 2:
            last_error = AdapterError(
                f"snapshot read failed: {payload.get('error')}: {payload.get('message', '')}"
            )
            time.sleep(2.0)
            continue
        break
    if not isinstance(payload, dict):
        raise last_error or AdapterError("snapshot read returned no payload")
    if payload.get("error"):
        raise AdapterError(
            f"snapshot read failed: {payload.get('error')}: {payload.get('message', '')}"
        )
    # Raw hash is captured after the session closed, on the final on-disk state.
    manifest = file_manifest(index.parent)
    raw_value = raw_hash_from_manifest(manifest)
    return build_snapshot(
        project_meta=payload.get("project") or {},
        schematic=payload.get("schematic") or {},
        source_components=payload.get("sourceComponents") or [],
        netlist_components=payload.get("netlistComponents") or {},
        blocks=blocks,
        raw_hash_value=raw_value,
        client_version=client_version,
        warnings=payload.get("warnings") or [],
        files=manifest,
    )
