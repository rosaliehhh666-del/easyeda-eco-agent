"""BOM export (G8): real ``sch_ManufactureData.getBomFile('csv')`` or snapshot fallback.

The acceptance table (docs/02 G8) asks for:

- a non-empty BOM CSV exported through the client (``getBomFile`` is verified
  available, ``docs/07`` API-6/API-26);
- the BOM delta to agree with the changeset's ``postconditions.bom_delta``;
- Gerber / STEP to be reported as ``SKIP`` (PCB domain, V1 out of scope).

This module never writes to the project: the live export opens a headless
session, reads the BOM file text, and closes the session.  When a baseline
snapshot and a changeset are supplied the delta is computed with the same
object-level rules as ``verify`` (``diff.bom_delta``).
"""
from __future__ import annotations

import csv
import hashlib
import io
import os
import time
from pathlib import Path
from typing import Any

from . import diff as diff_mod
from . import snapshot as snapshot_mod
from .adapter import AdapterError, LcedaCLI, find_exe, resolve_project_index
from .errors import (
    E_ADAPTER_UNAVAILABLE,
    E_BOM_EXPORT_FAILED,
    E_INVALID_INPUT,
    E_PROJECT_NOT_FOUND,
    E_SNAPSHOT_FAILED,
    E_UNSUPPORTED_PROJECT_MODE,
    EXIT_BLOCKED,
    EXIT_FAIL,
    EXIT_INVALID_INPUT,
    EirError,
)

SCHEMA = "export/v1"

PCB_DOMAIN_SKIPS: tuple[dict[str, Any], ...] = (
    {
        "artifact": "gerber",
        "state": "SKIP",
        "reason": "Gerber belongs to the PCB domain; PCB source API is alpha, V1 out of scope",
    },
    {
        "artifact": "step",
        "state": "SKIP",
        "reason": "STEP belongs to the PCB domain; PCB source API is alpha, V1 out of scope",
    },
)

_BOM_JS = r"""
const sleep = (ms) => new Promise((r) => eda.sys_Timer.setTimeoutTimer('eir-bom-' + Math.random(), ms, r));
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
const page = boards[0].schematic.page[0];
try {
  const tab = await eda.dmt_EditorControl.openDocument(page.uuid);
  try { await eda.dmt_EditorControl.waitForDocumentReady(tab, 20000); } catch (e) {}
} catch (e) {}
try { await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 20000 }); } catch (e) {}
await sleep(800);
try {
  const f = await eda.sch_ManufactureData.getBomFile('eir-bom', 'csv');
  if (!f) return { ok: false, error: { code: 'E_BOM_EXPORT_FAILED', message: 'getBomFile returned undefined' } };
  const text = (typeof f.text === 'function') ? await f.text() : '';
  return { ok: true, bom: { name: f.name || 'eir-bom.csv', size: (typeof f.size === 'number' ? f.size : null), text: text || '' } };
} catch (e) {
  return { ok: false, error: { code: 'E_BOM_EXPORT_FAILED', message: String(e && e.message || e).slice(0, 300) } };
}
"""


def _sha256(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _natural_sort(refs: list[str]) -> list[str]:
    def key(ref: str) -> list[tuple[int, Any]]:
        parts: list[tuple[int, Any]] = []
        token = ""
        digits = False
        for ch in ref:
            if ch.isdigit():
                if token and not digits:
                    parts.append((0, token))
                    token = ""
                token += ch
                digits = True
            else:
                if token and digits:
                    parts.append((1, int(token)))
                    token = ""
                elif token:
                    parts.append((0, token))
                    token = ""
                token += ch
                digits = False
        if token:
            parts.append((1, int(token)) if digits else (0, token))
        return parts

    return sorted(refs, key=key)


def _norm_header(name: str) -> str:
    return " ".join(str(name or "").strip().lstrip("\ufeff").lower().split())


_HEADER_ALIASES: dict[str, str] = {
    "no.": "no",
    "no": "no",
    "quantity": "quantity",
    "qty": "quantity",
    "comment": "comment",
    "designator": "designator",
    "designators": "designator",
    "ref": "designator",
    "footprint": "footprint",
    "value": "value",
    "manufacturer part": "manufacturerPart",
    "mpn": "manufacturerPart",
    "manufacturer": "manufacturer",
    "supplier part": "supplierPart",
    "lcsc part": "supplierPart",
    "lcsc part name": "lcscPartName",
    "supplier": "supplier",
}


def parse_bom_csv(text: str) -> list[dict[str, Any]]:
    """Parse a client BOM export (TSV) or plain CSV into rows with designator lists."""
    raw = (text or "").lstrip("\ufeff")
    lines = [line for line in raw.splitlines() if line.strip()]
    if not lines:
        return []
    delimiter = "\t" if "\t" in lines[0] else ","
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    rows = list(reader)
    if not rows:
        return []
    header = [_norm_header(cell) for cell in rows[0]]
    mapping = {_HEADER_ALIASES[h]: idx for idx, h in enumerate(header) if h in _HEADER_ALIASES}
    if "designator" not in mapping:
        raise ValueError(
            "BOM CSV has no Designator column; header was: " + ", ".join(rows[0])[:200]
        )
    start = 1
    out: list[dict[str, Any]] = []
    for cells in rows[start:]:
        if not any(str(c).strip() for c in cells):
            continue

        def cell(key: str) -> str | None:
            idx = mapping.get(key)
            if idx is None or idx >= len(cells):
                return None
            value = str(cells[idx]).strip()
            return value or None

        raw_des = cell("designator") or ""
        designators = [part for part in raw_des.replace("，", ",").replace(";", ",").replace(" ", ",").split(",") if part]
        try:
            quantity = int(float(cell("quantity") or "1"))
        except ValueError:
            quantity = 1
        out.append(
            {
                "no": cell("no"),
                "quantity": quantity,
                "comment": cell("comment"),
                "designators": designators,
                "footprint": cell("footprint"),
                "value": cell("value"),
                "manufacturerPart": cell("manufacturerPart"),
                "manufacturer": cell("manufacturer"),
                "supplierPart": cell("supplierPart"),
                "lcscPartName": cell("lcscPartName"),
                "supplier": cell("supplier"),
            }
        )
    return out


def snapshot_bom_csv(snapshot: dict[str, Any]) -> str:
    """Offline BOM (TSV, same header as the client export) derived from a snapshot."""
    groups: dict[tuple[str, str, str], list[str]] = {}
    for comp in snapshot.get("components") or []:
        if not isinstance(comp, dict) or not comp.get("ref"):
            continue
        key = (
            str(comp.get("manufacturerPart") or comp.get("deviceName") or comp.get("device") or ""),
            str(comp.get("value") or ""),
            str(comp.get("footprintName") or comp.get("footprint") or ""),
        )
        groups.setdefault(key, []).append(str(comp["ref"]))
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter="\t", lineterminator="\n")
    writer.writerow(
        [
            "No.",
            "Quantity",
            "Comment",
            "Designator",
            "Footprint",
            "Value",
            "Manufacturer Part",
            "Manufacturer",
            "Supplier Part",
            "Supplier",
        ]
    )
    for idx, (key, refs) in enumerate(
        sorted(groups.items(), key=lambda item: (item[0][0].upper(), item[0][1], item[0][2])),
        start=1,
    ):
        writer.writerow([idx, len(refs), key[0], ",".join(_natural_sort(refs)), key[2], key[1], key[0], "", "", ""])
    return buffer.getvalue()


def export_bom_live(project: str | os.PathLike[str], *, exe: str | None = None) -> dict[str, Any]:
    """Read the client BOM file (``getBomFile('csv')``) from a headless session."""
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
                payload = cli.invoke(session_id, _BOM_JS, timeout_ms=120_000)
        except AdapterError as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2.0)
                continue
            raise EirError(
                E_BOM_EXPORT_FAILED,
                f"BOM export failed: {exc}",
                exit_code=EXIT_FAIL,
            ) from exc
        if isinstance(payload, dict) and payload.get("ok"):
            break
        code = (payload or {}).get("error", {}).get("code") if isinstance(payload, dict) else None
        message = (payload or {}).get("error", {}).get("message") if isinstance(payload, dict) else None
        last_error = EirError(E_BOM_EXPORT_FAILED, str(message or "BOM export returned no payload"), exit_code=EXIT_FAIL)
        if code == "E_TREE_NOT_READY" and attempt < 2:
            time.sleep(2.0)
            continue
        break
    if not isinstance(payload, dict) or not payload.get("ok"):
        if isinstance(last_error, EirError):
            raise last_error
        raise EirError(E_BOM_EXPORT_FAILED, "BOM export failed", exit_code=EXIT_FAIL)
    bom = payload.get("bom") or {}
    return {
        "source": "sch_ManufactureData.getBomFile('csv')",
        "name": bom.get("name"),
        "size": bom.get("size"),
        "text": str(bom.get("text") or ""),
    }


def _resolve_csv_out(out: str | None, *, project_root: Path | None) -> Path:
    if out:
        target = Path(out).expanduser()
        if target.exists() and target.is_dir():
            return target / "bom.csv"
        if target.suffix.lower() == ".csv":
            return target
        return target / "bom.csv"
    base = (project_root / ".eir" / "exports") if project_root is not None else Path.cwd()
    return base / "bom.csv"


def _delta_check(
    delta: dict[str, Any] | None,
    changeset: dict[str, Any] | None,
    *,
    has_before: bool,
) -> dict[str, Any]:
    if changeset is None:
        return {"state": "SKIP", "reason": "no changeset provided", "expected": None, "actual": None, "matches": None}
    declared = [
        p for p in (changeset.get("postconditions") or []) if isinstance(p, dict) and p.get("type") == "bom_delta"
    ]
    if not declared:
        return {
            "state": "SKIP",
            "reason": "changeset declares no bom_delta postcondition",
            "expected": None,
            "actual": None,
            "matches": None,
        }
    expect = declared[0].get("expect") or {}
    if delta is None or not has_before:
        return {
            "state": "SKIP",
            "reason": "no baseline snapshot was provided; delta cannot be computed",
            "expected": expect,
            "actual": None,
            "matches": None,
        }
    actual = {key: int(delta.get(key) or 0) for key in ("add", "remove", "replace")}
    mismatched = {
        key: {"expected": int(expect[key]), "actual": actual[key]}
        for key in ("add", "remove", "replace")
        if key in expect and int(expect[key]) != actual[key]
    }
    return {
        "state": "PASS" if not mismatched else "FAIL",
        "expected": {k: expect[k] for k in ("add", "remove", "replace") if k in expect},
        "actual": actual,
        "matches": not mismatched,
        "mismatched": mismatched,
    }


def export_bom(
    *,
    project: str | os.PathLike[str] | None = None,
    snapshot: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    before: dict[str, Any] | None = None,
    changeset: dict[str, Any] | None = None,
    out: str | None = None,
    exe: str | None = None,
) -> dict[str, Any]:
    """Export a BOM (CSV) and, when inputs allow, check its delta against ``bom_delta``."""
    if project is None and snapshot is None:
        raise EirError(
            E_INVALID_INPUT,
            "export needs --project <dir> (live getBomFile) or --snapshot <snap.json> (offline)",
            exit_code=EXIT_INVALID_INPUT,
        )
    project_root: Path | None = None
    after_snapshot = after if isinstance(after, dict) else snapshot
    if project is not None:
        try:
            index = resolve_project_index(project)
        except AdapterError as exc:
            raise EirError(E_PROJECT_NOT_FOUND, str(exc), exit_code=EXIT_INVALID_INPUT) from exc
        project_root = index.parent
        live = export_bom_live(index, exe=exe)
        text = live["text"]
        csv_source = live["source"]
        if after_snapshot is None and (before is not None or changeset is not None):
            try:
                after_snapshot = snapshot_mod.take_snapshot(project_root, exe=exe)
            except AdapterError as exc:
                raise EirError(E_SNAPSHOT_FAILED, f"after snapshot failed: {exc}", exit_code=EXIT_FAIL) from exc
    else:
        text = snapshot_bom_csv(snapshot or {})
        csv_source = "snapshot.components (offline; not the client export)"

    if not text.strip():
        raise EirError(E_BOM_EXPORT_FAILED, "BOM export is empty", exit_code=EXIT_FAIL)
    try:
        rows = parse_bom_csv(text)
    except ValueError as exc:
        raise EirError(E_BOM_EXPORT_FAILED, str(exc), exit_code=EXIT_FAIL) from exc
    if not rows:
        raise EirError(E_BOM_EXPORT_FAILED, "BOM CSV has no data rows", exit_code=EXIT_FAIL)

    csv_path = _resolve_csv_out(out, project_root=project_root)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    csv_path.write_text(text, encoding="utf-8")

    designators: list[str] = []
    for row in rows:
        designators.extend(row.get("designators") or [])
    designators = sorted(set(designators))

    delta: dict[str, Any] | None = None
    delta_check = _delta_check(None, changeset, has_before=before is not None)
    consistency: dict[str, Any] | None = None
    if before is not None and after_snapshot is not None:
        objects = diff_mod.diff_snapshots(before, after_snapshot)
        delta = diff_mod.bom_delta(objects)
        delta_check = _delta_check(delta, changeset, has_before=True)
        after_refs = sorted(
            str(c.get("ref")) for c in after_snapshot.get("components") or [] if isinstance(c, dict) and c.get("ref")
        )
        consistency = {
            "csvDesignators": len(designators),
            "snapshotComponents": len(after_refs),
            "missingInCsv": sorted(set(after_refs) - set(designators)),
            "extraInCsv": sorted(set(designators) - set(after_refs)),
        }

    ok = bool(rows) and delta_check.get("state") != "FAIL"
    report: dict[str, Any] = {
        "schema": SCHEMA,
        "ok": ok,
        "state": "PASS" if ok else "FAIL",
        "changesetId": (changeset or {}).get("changesetId"),
        "bom": {
            "source": csv_source,
            "path": str(csv_path),
            "bytes": len(text.encode("utf-8")),
            "sha256": _sha256(text),
            "rows": len(rows),
            "designators": designators,
            "designatorCount": len(designators),
        },
        "delta": delta,
        "deltaCheck": delta_check,
        "consistency": consistency,
        "skips": [dict(item) for item in PCB_DOMAIN_SKIPS],
    }
    return report
