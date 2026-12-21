"""Changeset replay comparison for ``eir apply --replay`` (G4).

``apply --replay`` applies a changeset transactionally without any model call
(the executor never calls a model).  When ``--reference <tx.json>`` is given
(the recorded result of an earlier apply of the same changeset, e.g. from the
model path), the replay compares:

- BOM delta: added / removed / changed refs and changed field names;
- netlist delta: added / removed endpoint sets (display labels included) and
  display-only label changes;
- after hashes: semantic / intent / protected (raw is reported but not
  required, because the local index embeds timestamps and project ids).

Consistency rate is ``passed / total``; G4 requires 100%.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .errors import E_INVALID_INPUT, EXIT_INVALID_INPUT, EirError

SCHEMA = "apply-replay/v1"
CONSISTENCY_CHECKS = ("bom", "netlist", "semantic", "intent", "protected")


def _load_json(path: str | Path, what: str) -> dict[str, Any]:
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


def load_apply_reference(path: str | Path) -> dict[str, Any]:
    """Load a recorded ``transaction/v1`` report produced by ``eir apply --out``."""
    doc = _load_json(path, "apply reference")
    if doc.get("schema") != "transaction/v1":
        raise EirError(
            E_INVALID_INPUT,
            "apply reference must be a transaction/v1 report (from 'eir apply --out')",
            exit_code=EXIT_INVALID_INPUT,
        )
    if doc.get("state") != "COMMITTED":
        raise EirError(
            E_INVALID_INPUT,
            "apply reference must be a COMMITTED transaction",
            exit_code=EXIT_INVALID_INPUT,
            detail={"state": doc.get("state")},
        )
    return doc


def _bom_key(tx: dict[str, Any]) -> dict[str, Any]:
    comps = (tx.get("diff") or {}).get("components") or {}
    added = sorted(str(ref) for ref in comps.get("added") or [])
    removed = sorted(str(ref) for ref in comps.get("removed") or [])
    changed = sorted(
        (str(item.get("ref")), tuple(sorted(str(f) for f in (item.get("fields") or []))))
        for item in comps.get("changed") or []
        if isinstance(item, dict) and item.get("ref")
    )
    return {
        "added": added,
        "removed": removed,
        "changed": [{"ref": ref, "fields": list(fields)} for ref, fields in changed],
    }


def _net_key(tx: dict[str, Any]) -> dict[str, Any]:
    nets = (tx.get("diff") or {}).get("nets") or {}
    display = nets.get("display_only") or []

    def one(net: dict[str, Any]) -> dict[str, Any]:
        labels = net.get("labels")
        if not labels:
            labels = [net.get("label")] if net.get("label") is not None else []
        return {"endpoints": sorted(str(e) for e in (net.get("endpoints") or [])), "labels": sorted(str(l) for l in labels)}

    def sort(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(items, key=lambda item: (item["endpoints"], item["labels"]))

    return {
        "added": sort([one(n) for n in nets.get("added") or [] if isinstance(n, dict)]),
        "removed": sort([one(n) for n in nets.get("removed") or [] if isinstance(n, dict)]),
        "displayOnly": sorted(
            [
                {"identity": item.get("identity"), "before": item.get("before"), "after": item.get("after")}
                for item in display
                if isinstance(item, dict)
            ],
            key=lambda item: str(item.get("identity")),
        ),
    }


def _hashes(tx: dict[str, Any]) -> dict[str, Any]:
    return dict((tx.get("hashes") or {}).get("after") or {})


def compare_apply_results(actual: dict[str, Any], reference: dict[str, Any]) -> dict[str, Any]:
    """Compare two committed transactions; consistency rate must be 1.0 for G4."""
    checks: list[dict[str, Any]] = []
    details: dict[str, Any] = {}

    bom_actual, bom_ref = _bom_key(actual), _bom_key(reference)
    bom_equal = bom_actual == bom_ref
    checks.append({"name": "bom", "ok": bom_equal})
    if not bom_equal:
        details["bom"] = {"actual": bom_actual, "reference": bom_ref}

    net_actual, net_ref = _net_key(actual), _net_key(reference)
    net_equal = net_actual == net_ref
    checks.append({"name": "netlist", "ok": net_equal})
    if not net_equal:
        details["netlist"] = {"actual": net_actual, "reference": net_ref}

    hashes_actual, hashes_ref = _hashes(actual), _hashes(reference)
    for name in ("semantic", "intent", "protected"):
        ok = hashes_actual.get(name) is not None and hashes_actual.get(name) == hashes_ref.get(name)
        checks.append({"name": name, "ok": ok})
        if not ok:
            details[name] = {"actual": hashes_actual.get(name), "reference": hashes_ref.get(name)}

    passed = sum(1 for check in checks if check["ok"])
    total = len(checks)
    rate = round(passed / total, 4) if total else 0.0
    return {
        "ok": passed == total,
        "rate": rate,
        "passed": passed,
        "total": total,
        "checks": checks,
        "rawHashEqual": bool(hashes_actual.get("raw") and hashes_actual.get("raw") == hashes_ref.get("raw")),
        "actualRawHash": hashes_actual.get("raw"),
        "referenceRawHash": hashes_ref.get("raw"),
        "mismatches": details,
    }


def build_replay_section(
    actual: dict[str, Any],
    reference: dict[str, Any] | None,
    *,
    referencePath: str | None = None,
) -> dict[str, Any]:
    consistency = compare_apply_results(actual, reference) if isinstance(reference, dict) else None
    return {
        "schema": SCHEMA,
        "mode": "offline",
        "modelCalls": 0,
        "referencePath": referencePath,
        "consistent": bool(consistency and consistency.get("ok")),
        "consistency": consistency,
    }
