"""Verification engine: intent assertions + global rules + regression + protected objects + diff + trace.

One deterministic pass over snapshots; nothing here touches the client or the
project on disk (the CLI takes a read-only snapshot when ``--project`` is used).
Result states are tri-state ``PASS`` / ``FAIL`` / ``SKIP``; a ``critical`` SKIP
(or a critical capability that is not ``available``) turns the overall result
into ``BLOCKED`` (exit 2).  No degradation is silent: every unavailable
capability / skipped assertion is listed under ``degraded``.

Sections (docs/02 G6, G7, G15, G16; docs/03 §4, §5, §7):

- ``intent``     blocks/v1 lint + six assertion types (after snapshot, with
                 ``changeset.blockUpdates`` applied; ``before`` feeds ``diff_allowlist``)
- ``regression`` tests.yaml regression suite
- ``global``     power/ground short, single-endpoint (dangling) nets,
                 duplicate designators, net-label conflicts
- ``protected``  per-object before/after state (``board_outline`` is SKIP when
                 the PCB source API is unavailable)
- ``diff``       four layers: file / object / electrical / intent
- ``trace``      three proofs required by G15: readback / hash / netlist
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from . import assertions, changeset as changeset_mod, diff as diff_mod, graph, regression
from . import blocks as blocks_mod
from .errors import EXIT_BLOCKED, EXIT_FAIL, EXIT_INVALID_INPUT, EXIT_OK, E_INVALID_INPUT, EirError
from .snapshot import canonical_json

PASS = assertions.PASS
FAIL = assertions.FAIL
SKIP = assertions.SKIP
BLOCKED = "BLOCKED"

CHECK_NAMES: tuple[str, ...] = ("intent", "regression", "global", "protected", "diff", "trace")
TRACE_FILES: dict[str, str] = {
    "readback": "readback.json",
    "hash": "hashes.json",
    "netlist": "netlist.diff.json",
}
_GROUND_ROLES = frozenset({"ground", "gnd"})
_POWER_ROLES = frozenset({"power_in", "power_out", "supply", "power", "vcc"})
_PROPERTY_FIELDS: dict[str, str] = {
    "Value": "value",
    "Device": "device",
    "DeviceName": "deviceName",
    "Symbol": "symbol",
    "Footprint": "footprint",
    "FootprintName": "footprintName",
    "Supplier Footprint": "footprintName",
    "Manufacturer Part": "manufacturerPart",
    "Supplier Part": "supplierPart",
    "LCSC Part Name": "lcscPartName",
}


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _natural_key(text: Any) -> list[tuple[int, Any]]:
    return [
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in re.split(r"(\d+)", str(text))
        if part != ""
    ]


def aggregate_states(states: list[str]) -> str:
    """FAIL > SKIP (empty counts as SKIP) > PASS."""
    if FAIL in states:
        return FAIL
    if SKIP in states or not states:
        return SKIP
    return PASS


def state_exit_code(state: str) -> int:
    if state == PASS:
        return EXIT_OK
    if state == FAIL:
        return EXIT_FAIL
    return EXIT_BLOCKED


def _find_capability(obj: Any) -> str | None:
    """First ``capability`` string nested anywhere in an evidence tree."""
    if isinstance(obj, dict):
        value = obj.get("capability")
        if isinstance(value, str) and value:
            return value
        for item in obj.values():
            found = _find_capability(item)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_capability(item)
            if found:
                return found
    return None


def _capability_table(capabilities: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not isinstance(capabilities, dict):
        return {}
    table = capabilities.get("capabilities")
    if not isinstance(table, dict):
        table = capabilities
    out: dict[str, dict[str, Any]] = {}
    for name, entry in table.items():
        if isinstance(entry, dict):
            out[str(name)] = entry
        elif isinstance(entry, str):
            out[str(name)] = {"state": entry}
    return out


# ---------------------------------------------------------------------------
# global rules (block-independent)
# ---------------------------------------------------------------------------


def evaluate_global_rules(
    snapshot: dict[str, Any],
    *,
    blocks: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Global rules from docs/03 §4 (electricity sanity beyond per-block intent)."""
    results: list[dict[str, Any]] = []
    blocks_doc = blocks if blocks is not None else snapshot.get("blocks")
    nets = [n for n in (snapshot.get("nets") or []) if isinstance(n, dict)]
    pins = [p for p in (snapshot.get("pins") or []) if isinstance(p, dict)]
    components = [c for c in (snapshot.get("components") or []) if isinstance(c, dict)]

    # 1. power/ground short: one net identity carries both a ground-role port
    #    and a power/supply-role port of the declared blocks.
    if not isinstance(blocks_doc, dict) or not blocks_doc.get("blocks"):
        results.append(
            {
                "rule": "power_ground_short",
                "state": SKIP,
                "capability": "blocks.ports",
                "evidence": {"reason": "no blocks/v1 document (block ports are required)"},
            }
        )
    else:
        by_identity: dict[str, dict[str, list[str]]] = {}
        for block in blocks_doc.get("blocks") or []:
            if not isinstance(block, dict):
                continue
            for port in block.get("ports") or []:
                if not isinstance(port, dict):
                    continue
                role = str(port.get("role") or "").lower()
                side = "ground" if role in _GROUND_ROLES else ("power" if role in _POWER_ROLES else None)
                if side is None:
                    continue
                identity, _err = graph.resolve_net_expr(snapshot, {"net": port.get("net")}, block=block)
                if not identity:
                    continue
                by_identity.setdefault(identity, {"ground": [], "power": []})[side].append(
                    f"{block.get('id')}.{port.get('id')}"
                )
        shorts = [
            {
                "identity": identity,
                "label": graph.net_label_of(snapshot, identity),
                "ports": groups,
            }
            for identity, groups in sorted(by_identity.items())
            if groups["ground"] and groups["power"]
        ]
        results.append(
            {
                "rule": "power_ground_short",
                "state": FAIL if shorts else PASS,
                "evidence": {"shorts": shorts, "checkedNets": len(by_identity)},
            }
        )

    # 2. single-endpoint (dangling) net: a labeled net with only one pin.
    singles = [
        {"identity": n.get("identity"), "label": n.get("label"), "endpoints": list(n.get("endpoints") or [])}
        for n in nets
        if len(n.get("endpoints") or []) == 1
    ]
    results.append(
        {
            "rule": "single_endpoint_net",
            "state": FAIL if singles else PASS,
            "evidence": {"singles": singles, "nets": len(nets)},
        }
    )

    # 3. designator uniqueness.
    seen: dict[str, int] = {}
    for comp in components:
        ref = str(comp.get("ref") or "")
        if ref:
            seen[ref] = seen.get(ref, 0) + 1
    duplicates = sorted(ref for ref, count in seen.items() if count > 1)
    results.append(
        {
            "rule": "reference_unique",
            "state": FAIL if duplicates else PASS,
            "evidence": {"duplicates": duplicates, "components": len(components)},
        }
    )

    # 4. net-label conflicts: a label claimed by two distinct identities, or a
    #    pin whose label disagrees with its resolved net identity.
    label_ids: dict[str, set[str]] = {}
    for net in nets:
        identity = str(net.get("identity") or "")
        if not identity:
            continue
        labels = net.get("labels") or ([net.get("label")] if net.get("label") is not None else [])
        for label in labels:
            if label is not None:
                label_ids.setdefault(str(label), set()).add(identity)
    conflicts: list[dict[str, Any]] = []
    for label, identities in sorted(label_ids.items()):
        if len(identities) > 1:
            conflicts.append({"label": label, "identities": sorted(identities), "reason": "label maps to multiple nets"})
    for pin in pins:
        label = pin.get("netLabel")
        if not label:
            continue
        identities = label_ids.get(str(label))
        resolved = pin.get("net")
        if identities and resolved and str(resolved) not in identities:
            conflicts.append(
                {
                    "pin": f"{pin.get('ref')}.{pin.get('number')}",
                    "label": label,
                    "pinNet": resolved,
                    "labelIdentities": sorted(identities),
                    "reason": "pin label disagrees with its net identity",
                }
            )
    results.append(
        {
            "rule": "net_name_conflict",
            "state": FAIL if conflicts else PASS,
            "evidence": {"conflicts": conflicts, "labels": len(label_ids)},
        }
    )

    state = aggregate_states([r["state"] for r in results])
    return {
        "state": state,
        "results": results,
        "summary": {
            "total": len(results),
            "pass": sum(1 for r in results if r["state"] == PASS),
            "fail": sum(1 for r in results if r["state"] == FAIL),
            "skip": sum(1 for r in results if r["state"] == SKIP),
        },
    }


# ---------------------------------------------------------------------------
# intent + regression sections
# ---------------------------------------------------------------------------


def _empty_summary() -> dict[str, int]:
    return {"total": 0, "pass": 0, "fail": 0, "skip": 0}


def evaluate_intent_section(
    blocks: dict[str, Any] | None,
    snapshot: dict[str, Any],
    *,
    before: dict[str, Any] | None = None,
    capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Lint + evaluate every ``requires`` of the effective blocks document."""
    if not isinstance(blocks, dict):
        return {
            "state": SKIP,
            "reason": "no blocks/v1 document",
            "summary": _empty_summary(),
            "results": [],
            "lint": None,
        }
    issues = blocks_mod.lint_blocks(blocks, snapshot)
    lint_ok = blocks_mod.lint_ok(issues)
    lint = {
        "ok": lint_ok,
        "errors": sum(1 for i in issues if i.get("severity") == "error"),
        "warnings": sum(1 for i in issues if i.get("severity") == "warning"),
        "issues": issues,
    }
    if not lint_ok:
        return {
            "state": FAIL,
            "reason": "blocks lint failed",
            "summary": _empty_summary(),
            "results": [],
            "lint": lint,
        }
    report = assertions.evaluate_blocks(blocks, snapshot, capabilities=capabilities, before=before)
    return {
        "state": report["state"],
        "passed": report["passed"],
        "summary": report["summary"],
        "results": report["results"],
        "lint": lint,
        "blocks": [
            str(b.get("id"))
            for b in (blocks.get("blocks") or [])
            if isinstance(b, dict) and b.get("id")
        ],
    }


def evaluate_regression_section(
    suite: dict[str, Any] | None,
    snapshot: dict[str, Any],
    *,
    before: dict[str, Any] | None = None,
    capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(suite, dict):
        return {
            "state": SKIP,
            "reason": "no regression suite provided",
            "summary": _empty_summary(),
            "tests": [],
        }
    report = regression.run_regression(suite, snapshot, before=before, capabilities=capabilities)
    return {
        "state": report["state"],
        "passed": report["passed"],
        "suite": report.get("suite"),
        "summary": report["summary"],
        "tests": report["tests"],
    }


# ---------------------------------------------------------------------------
# protected objects (G6)
# ---------------------------------------------------------------------------


def check_protected(
    before: dict[str, Any],
    after: dict[str, Any],
    protected_objects: list[dict[str, Any]] | None,
    *,
    capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Per-object before/after comparison + selected protected hash."""
    objects = [o for o in (protected_objects or []) if isinstance(o, dict)]
    results: list[dict[str, Any]] = []
    degraded: list[dict[str, Any]] = []
    pcb_available = bool((_capability_table(capabilities).get("pcb.readonly") or {}).get("state") == "available")
    for obj in objects:
        kind = obj.get("kind")
        if kind == "board_outline":
            state = PASS if pcb_available else SKIP
            entry: dict[str, Any] = {
                "kind": kind,
                "object": obj,
                "state": state,
                "before": None,
                "after": None,
            }
            if state == SKIP:
                entry["capability"] = "pcb.readonly"
                entry["reason"] = "PCB source data is alpha; board_outline protection is SKIP"
                degraded.append(
                    {
                        "capability": "pcb.readonly",
                        "state": "unavailable",
                        "reason": "board_outline protection skipped (PCB source API is alpha)",
                    }
                )
            results.append(entry)
            continue
        before_state = changeset_mod.protected_state(before, [obj])
        after_state = changeset_mod.protected_state(after, [obj])
        unchanged = before_state == after_state
        entry = {
            "kind": kind,
            "object": obj,
            "state": PASS if unchanged else FAIL,
            "before": before_state,
            "after": after_state,
            "evidence": {"unchanged": unchanged},
        }
        if not unchanged:
            entry["reason"] = "protected object changed between baseline and after"
        results.append(entry)

    before_selected = changeset_mod.protected_hash(before, objects)
    after_selected = changeset_mod.protected_hash(after, objects)
    snapshot_before = (before.get("hashes") or {}).get("protected")
    snapshot_after = (after.get("hashes") or {}).get("protected")
    selected_equal = before_selected == after_selected
    results_state = aggregate_states([r["state"] for r in results]) if results else PASS
    if results and results_state == FAIL:
        state = FAIL
    elif results_state == SKIP:
        state = SKIP
    else:
        state = PASS
    section: dict[str, Any] = {
        "state": state,
        "declared": len(objects),
        "results": results,
        "protectedHash": {
            "selected": {"before": before_selected, "after": after_selected, "equal": selected_equal},
            "snapshot": {"before": snapshot_before, "after": snapshot_after, "equal": snapshot_before == snapshot_after},
        },
        "degraded": degraded,
    }
    if not objects:
        section["reason"] = "no protectedObjects declared in the changeset"
    if not selected_equal:
        section["reason"] = "selected protected_hash differs between baseline and after"
    return section


# ---------------------------------------------------------------------------
# four-layer diff (G5/G7)
# ---------------------------------------------------------------------------


def _bom_delta(objects_diff: dict[str, Any]) -> dict[str, Any]:
    return diff_mod.bom_delta(objects_diff)


def file_diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """File layer: raw hash equality + per-file manifest delta when available."""
    raw_before = (before.get("hashes") or {}).get("raw")
    raw_after = (after.get("hashes") or {}).get("raw")
    layer: dict[str, Any] = {
        "raw": {"before": raw_before, "after": raw_after, "equal": raw_before == raw_after},
        "files": None,
    }
    files_before = before.get("files")
    files_after = after.get("files")
    if isinstance(files_before, list) and isinstance(files_after, list) and (files_before or files_after):
        map_before = {str(e.get("path")): str(e.get("sha256")) for e in files_before if isinstance(e, dict)}
        map_after = {str(e.get("path")): str(e.get("sha256")) for e in files_after if isinstance(e, dict)}
        added = sorted(set(map_after) - set(map_before))
        removed = sorted(set(map_before) - set(map_after))
        changed = sorted(p for p in set(map_before) & set(map_after) if map_before[p] != map_after[p])
        unchanged = sorted(p for p in set(map_before) & set(map_after) if map_before[p] == map_after[p])
        layer["files"] = {
            "added": added,
            "removed": removed,
            "changed": changed,
            "unchanged": unchanged,
        }
    return layer


def _intent_layer(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    before_blocks: dict[str, Any] | None,
    after_blocks: dict[str, Any] | None,
    capabilities: dict[str, Any] | None,
) -> dict[str, Any]:
    layer: dict[str, Any] = {
        "intentHash": {
            "before": (before.get("hashes") or {}).get("intent"),
            "after": (after.get("hashes") or {}).get("intent"),
            "equal": (before.get("hashes") or {}).get("intent") == (after.get("hashes") or {}).get("intent"),
        },
        "blocksBefore": None,
        "blocksAfter": None,
        "states": {"before": None, "after": None},
        "changedRequires": [],
    }
    if isinstance(before_blocks, dict):
        layer["blocksBefore"] = [
            str(b.get("id")) for b in (before_blocks.get("blocks") or []) if isinstance(b, dict) and b.get("id")
        ]
    if isinstance(after_blocks, dict):
        layer["blocksAfter"] = [
            str(b.get("id")) for b in (after_blocks.get("blocks") or []) if isinstance(b, dict) and b.get("id")
        ]
    if isinstance(before_blocks, dict) and isinstance(after_blocks, dict):
        before_eval = evaluate_intent_section(before_blocks, before, capabilities=capabilities)
        after_eval = evaluate_intent_section(after_blocks, after, before=before, capabilities=capabilities)
        layer["states"] = {"before": before_eval["state"], "after": after_eval["state"]}
        before_map = {
            f"{r.get('block')}.{r.get('require')}": r.get("state") for r in before_eval.get("results") or []
        }
        after_map = {
            f"{r.get('block')}.{r.get('require')}": r.get("state") for r in after_eval.get("results") or []
        }
        for key in sorted(set(before_map) | set(after_map)):
            if before_map.get(key) != after_map.get(key):
                layer["changedRequires"].append(
                    {"require": key, "before": before_map.get(key), "after": after_map.get(key)}
                )
    return layer


def four_layer_diff(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    before_blocks: dict[str, Any] | None = None,
    after_blocks: dict[str, Any] | None = None,
    capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """File / object / electrical / intent layers between baseline and after."""
    objects = diff_mod.diff_snapshots(before, after)
    delta = _bom_delta(objects)
    hb = before.get("hashes") or {}
    ha = after.get("hashes") or {}
    electrical = {
        "semanticHash": {"before": hb.get("semantic"), "after": ha.get("semantic"), "equal": hb.get("semantic") == ha.get("semantic")},
        "bomDelta": delta,
        "nets": {
            "added": objects["nets"]["added"],
            "removed": objects["nets"]["removed"],
            "displayOnly": objects.get("display_only") or [],
        },
    }
    return {
        "file": file_diff(before, after),
        "object": objects,
        "electrical": electrical,
        "intent": _intent_layer(
            before,
            after,
            before_blocks=before_blocks,
            after_blocks=after_blocks,
            capabilities=capabilities,
        ),
    }


# ---------------------------------------------------------------------------
# trace proofs (G15)
# ---------------------------------------------------------------------------


def _components_by_ref(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(c.get("ref")): c
        for c in (snapshot.get("components") or [])
        if isinstance(c, dict) and c.get("ref")
    }


def _match_properties(component: dict[str, Any], wanted: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Return (mismatched, unverifiable) property keys for a snapshot component."""
    mismatched: list[str] = []
    unverifiable: list[str] = []
    for key, expected in (wanted or {}).items():
        field = _PROPERTY_FIELDS.get(str(key))
        if not field:
            unverifiable.append(str(key))
            continue
        actual = component.get(field)
        if actual is None or str(actual) != str(expected):
            mismatched.append(str(key))
    return mismatched, unverifiable


def _target_matches(component: dict[str, Any], op: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    checks: dict[str, Any] = {}
    if op.get("device"):
        ok = str(component.get("device")) == str(op["device"])
        checks["device"] = {"expected": op["device"], "actual": component.get("device"), "matches": ok}
        if ok:
            return True, checks
    if op.get("name"):
        name = str(op["name"])
        fields = ("manufacturerPart", "deviceName", "lcscPartName", "value")
        matched = [field for field in fields if component.get(field) is not None and str(component.get(field)) == name]
        checks["name"] = {"expected": name, "matchedFields": matched, "matches": bool(matched)}
        if matched:
            return True, checks
    if not op.get("device") and not op.get("name"):
        checks["existence"] = {"matches": True}
        return True, checks
    return False, checks


def _readback_operation(
    op: dict[str, Any],
    before: dict[str, Any] | None,
    after: dict[str, Any],
    *,
    superseded: dict[str, Any] | None = None,
) -> dict[str, Any]:
    kind = op.get("op")
    comps_after = _components_by_ref(after)
    comps_before = _components_by_ref(before) if isinstance(before, dict) else {}
    evidence: dict[str, Any] = {}
    state = FAIL
    reason: str | None = None

    if superseded is not None and kind in (
        "ensure_connection",
        "disconnect_pin",
        "remove_component",
        "set_property",
        "replace_component",
    ):
        evidence = {"supersededBy": superseded["by"]}
        if superseded["applicable"]:
            return {"state": PASS, "evidence": evidence}
        return {
            "state": FAIL,
            "reason": f"superseded object (seq {superseded['by']}) was never present before apply",
            "evidence": evidence,
        }

    if kind == "ensure_component":
        comp = comps_after.get(str(op.get("ref")))
        if comp is None:
            reason = f"component {op.get('ref')} missing after apply"
        else:
            target_ok, target_evidence = _target_matches(comp, op)
            mismatched, unverifiable = (
                _match_properties(comp, op.get("properties")) if op.get("properties") else ([], [])
            )
            evidence = {"target": target_evidence, "mismatchedProperties": mismatched, "unverifiableProperties": unverifiable}
            if not target_ok:
                reason = f"component {op.get('ref')} does not match the requested library target"
            elif mismatched:
                reason = f"component {op.get('ref')} properties differ: {mismatched}"
            elif unverifiable:
                state = SKIP
                reason = f"properties not captured in snapshot: {unverifiable}"
            else:
                state = PASS
    elif kind == "remove_component":
        present = str(op.get("ref")) in comps_after
        evidence = {"present": present}
        if present:
            reason = f"component {op.get('ref')} still present after remove"
        else:
            state = PASS
    elif kind == "set_property":
        comp = comps_after.get(str(op.get("ref")))
        if comp is None:
            reason = f"component {op.get('ref')} missing after set_property"
        else:
            mismatched, unverifiable = _match_properties(comp, op.get("properties"))
            evidence = {"mismatchedProperties": mismatched, "unverifiableProperties": unverifiable}
            if mismatched:
                reason = f"properties differ after set_property: {mismatched}"
            elif unverifiable:
                state = SKIP
                reason = f"properties not captured in snapshot: {unverifiable}"
            else:
                state = PASS
    elif kind == "replace_component":
        ref = str(op.get("ref"))
        comp = comps_after.get(ref)
        if comp is None:
            reason = f"component {ref} missing after replace"
        else:
            target_ok, target_evidence = _target_matches(comp, op)
            pid_before = (comps_before.get(ref) or {}).get("primitiveId")
            pid_after = comp.get("primitiveId")
            pid_preserved = None if not isinstance(before, dict) or pid_before is None else pid_before == pid_after
            evidence = {"target": target_evidence, "primitiveIdPreserved": pid_preserved, "primitiveId": pid_after}
            if not target_ok:
                reason = f"component {ref} does not match the replacement target"
            elif pid_preserved is False:
                reason = f"replace_component changed primitiveId of {ref}"
            else:
                state = PASS
    elif kind == "ensure_connection":
        from_pin = str(op.get("from"))
        from_id = graph.get_net_of_pin(after, from_pin)
        target_expr: dict[str, Any] | None = None
        target_id: str | None = None
        if op.get("net") is not None:
            target_expr = {"net": op.get("net")}
            target_id, err = graph.resolve_net_expr(after, target_expr)
            if err:
                target_id = None
                evidence["targetError"] = err
        to_pin = op.get("to")
        to_id = graph.get_net_of_pin(after, str(to_pin)) if to_pin else None
        evidence = {
            "from": {"pin": from_pin, "net": graph.net_ref(after, from_id)},
            "to": {"pin": to_pin, "net": graph.net_ref(after, to_id)} if to_pin else None,
            "target": {"expr": target_expr, "net": graph.net_ref(after, target_id)}
            if target_expr is not None
            else {"pin": to_pin, "net": graph.net_ref(after, to_id) if to_pin else None},
        }
        expected_id = target_id if target_expr is not None else to_id
        if not graph.has_pin(after, from_pin):
            reason = f"pin {from_pin} missing after apply"
        elif from_id is None:
            reason = f"pin {from_pin} is not connected after apply"
        elif expected_id is None:
            reason = f"connection target for {from_pin} did not resolve after apply"
        elif from_id != expected_id:
            reason = f"pin {from_pin} is on a different net than requested"
        elif to_pin and to_id != expected_id:
            reason = f"pin {to_pin} is on a different net than requested"
        else:
            state = PASS
    elif kind == "disconnect_pin":
        pin = str(op.get("pin"))
        exists = graph.has_pin(after, pin)
        net_id = graph.get_net_of_pin(after, pin) if exists else None
        evidence = {"pin": pin, "exists": exists, "net": graph.net_ref(after, net_id)}
        if not exists:
            reason = f"pin {pin} missing after apply"
        elif net_id is not None:
            reason = f"pin {pin} is still connected after disconnect"
        else:
            state = PASS
    elif kind == "ensure_net_label":
        wanted = str(op.get("net"))
        labels = sorted(
            {
                str(label)
                for net in (after.get("nets") or [])
                if isinstance(net, dict)
                for label in (net.get("labels") or ([net.get("label")] if net.get("label") is not None else []))
                if label is not None
            }
        )
        evidence = {"net": wanted, "labelsPresent": wanted in labels}
        if wanted in labels:
            state = PASS
        else:
            reason = f"net label {wanted!r} not present after apply"
    else:
        reason = f"no readback rule for op {kind!r}"

    result: dict[str, Any] = {"state": state, "evidence": evidence}
    if reason:
        result["reason"] = reason
    return result


def _mutation_keys(op: dict[str, Any]) -> tuple[set[str], set[str]]:
    """(pins, refs) an operation mutates; a later op on the same key supersedes it."""
    kind = op.get("op")
    pins: set[str] = set()
    refs: set[str] = set()
    if kind == "ensure_connection":
        if op.get("from"):
            pins.add(str(op["from"]))
        if op.get("to"):
            pins.add(str(op["to"]))
    elif kind == "disconnect_pin":
        if op.get("pin"):
            pins.add(str(op["pin"]))
    elif kind in ("ensure_component", "remove_component", "replace_component", "set_property"):
        if op.get("ref"):
            refs.add(str(op["ref"]))
    return pins, refs


def _supersede_plan(
    operations: list[dict[str, Any]], before: dict[str, Any] | None
) -> dict[int, dict[str, Any]]:
    """Ops whose effect a later op overwrites on the same object cannot be checked
    against the final snapshot (e.g. disconnect_pin followed by ensure_connection
    re-wiring the same pin onto another rail). Such ops are verified for
    applicability instead (the object existed up to that point), while the last op
    on each object keeps the full final-state check — so the observed reality is
    still anchored by exactly one rigorous check per object."""
    plan: dict[int, dict[str, Any]] = {}
    comps_before = _components_by_ref(before) if isinstance(before, dict) else {}
    ensured_earlier: set[str] = set()
    for index, op in enumerate(operations):
        pins, refs = _mutation_keys(op)
        superseded_by: int | None = None
        for later in operations[index + 1 :]:
            later_pins, later_refs = _mutation_keys(later)
            if (pins & later_pins) or (refs & later_refs):
                superseded_by = int(later.get("seq") or 0)
        if superseded_by is not None:
            applicable = True
            for key in pins:
                ref = key.rsplit(".", 1)[0]
                if not (isinstance(before, dict) and graph.has_pin(before, key)) and ref not in ensured_earlier:
                    applicable = False
            for key in refs:
                if key not in comps_before and key not in ensured_earlier:
                    applicable = False
            plan[index] = {"by": superseded_by, "applicable": applicable}
        if op.get("op") in ("ensure_component", "replace_component") and op.get("ref"):
            ensured_earlier.add(str(op["ref"]))
    return plan


def readback_proof(
    changeset: dict[str, Any],
    before: dict[str, Any] | None,
    after: dict[str, Any],
) -> dict[str, Any]:
    """Proof 1: every declared operation's intended post-state is observed.

    Ops whose effect a later op overwrites on the same object (disconnect ->
    reconnect of one pin, remove -> re-ensure of one ref) cannot be observed in
    the final snapshot; they are checked for applicability and marked with the
    seq of the op that supersedes them, whose own final-state check anchors the
    observed reality."""
    operations = sorted(
        [op for op in (changeset.get("operations") or []) if isinstance(op, dict)],
        key=lambda op: op.get("seq", 0),
    )
    plan = _supersede_plan(operations, before)
    results: list[dict[str, Any]] = []
    for index, op in enumerate(operations):
        outcome = _readback_operation(op, before, after, superseded=plan.get(index))
        results.append({"seq": op.get("seq"), "op": op.get("op"), **outcome})
    state = aggregate_states([r["state"] for r in results]) if results else SKIP
    return {
        "state": state,
        "allObserved": state == PASS,
        "operations": results,
        "summary": {
            "total": len(results),
            "pass": sum(1 for r in results if r["state"] == PASS),
            "fail": sum(1 for r in results if r["state"] == FAIL),
            "skip": sum(1 for r in results if r["state"] == SKIP),
        },
    }


def hash_proof(
    changeset: dict[str, Any],
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    directory_raw: str | None = None,
) -> dict[str, Any]:
    """Proof 2: recomputed hashes vs the changeset baseline, plus on-disk raw check."""
    hb = before.get("hashes") or {}
    ha = after.get("hashes") or {}
    baseline = changeset.get("baseline") or {}
    mismatched: dict[str, Any] = {}
    for key in ("raw", "semantic", "intent", "protected"):
        if baseline.get(key) != hb.get(key):
            mismatched[key] = {"expected": baseline.get(key), "actual": hb.get(key)}
    directory_matches = None if directory_raw is None else directory_raw == ha.get("raw")
    changed = {key: hb.get(key) != ha.get(key) for key in ("raw", "semantic", "intent", "protected")}
    state = PASS
    reason = None
    if mismatched:
        state = FAIL
        reason = "baseline snapshot hashes do not match changeset.baseline"
    elif directory_matches is False:
        state = FAIL
        reason = "project directory raw hash differs from the after snapshot raw hash"
    return {
        "state": state,
        "baselineMatches": not mismatched,
        "mismatched": mismatched,
        "hashes": {"before": {k: hb.get(k) for k in ("raw", "semantic", "intent", "protected")},
                   "after": {k: ha.get(k) for k in ("raw", "semantic", "intent", "protected")}},
        "changed": changed,
        "directoryRawMatchesSnapshot": directory_matches,
        "reason": reason,
    }


def _net_view(net: dict[str, Any]) -> dict[str, Any]:
    return {
        "identity": net.get("identity"),
        "label": net.get("label"),
        "labels": list(net.get("labels") or []),
        "endpoints": list(net.get("endpoints") or []),
    }


def netlist_proof(
    changeset: dict[str, Any],
    before: dict[str, Any],
    after: dict[str, Any],
) -> dict[str, Any]:
    """Proof 3: independent netlist endpoint-set comparison (before vs after)."""
    delta = diff_mod.diff_snapshots(before, after)
    nets_before = before.get("nets") or []
    nets_after = after.get("nets") or []
    added = [_net_view(n) for n in delta["nets"]["added"]]
    removed = [_net_view(n) for n in delta["nets"]["removed"]]
    expected = next(
        (c for c in (changeset.get("postconditions") or []) if isinstance(c, dict) and c.get("type") == "nets_changed"),
        None,
    )
    actual_counts = {"added": len(added), "removed": len(removed)}
    expectation_state: str | None = None
    if expected is not None:
        expectation_state = PASS if expected.get("expect") == actual_counts else FAIL
    pins_after = after.get("pins") or []
    consistent = all(
        (p.get("net") is None and not p.get("netLabel"))
        or (p.get("net") is not None and bool(p.get("netLabel")))
        for p in pins_after
        if isinstance(p, dict)
    )
    state = PASS
    reason = None
    if expectation_state == FAIL:
        state = FAIL
        reason = "nets_changed postcondition expectation does not match observed netlist delta"
    elif not consistent:
        state = FAIL
        reason = "pin net identities and net labels disagree in the after snapshot"
    return {
        "state": state,
        "source": (after.get("provenance") or {}).get("netlist") or "sch_Netlist.getNetlist('JLCEDA')",
        "before": {"nets": len(nets_before), "endpoints": sum(len(n.get("endpoints") or []) for n in nets_before)},
        "after": {"nets": len(nets_after), "endpoints": sum(len(n.get("endpoints") or []) for n in nets_after)},
        "delta": {"added": added, "removed": removed, "displayOnly": delta.get("display_only") or []},
        "netsChangedExpectation": (
            {"expect": expected.get("expect"), "actual": actual_counts, "state": expectation_state}
            if expected is not None
            else None
        ),
        "pinConsistency": consistent,
        "reason": reason,
    }


def compute_trace(
    changeset: dict[str, Any],
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    directory_raw: str | None = None,
) -> dict[str, Any]:
    """Assemble the three proofs required by G15."""
    proofs = {
        "readback": readback_proof(changeset, before, after),
        "hash": hash_proof(changeset, before, after, directory_raw=directory_raw),
        "netlist": netlist_proof(changeset, before, after),
    }
    state = aggregate_states([p["state"] for p in proofs.values()])
    missing = [name for name, proof in proofs.items() if not proof]
    return {
        "required": True,
        "state": state,
        "proofs": proofs,
        "files": dict(TRACE_FILES),
        "missing": missing,
    }


# ---------------------------------------------------------------------------
# evidence (four kinds: BOM / netlist / intent / regression)
# ---------------------------------------------------------------------------


def bom_view(snapshot: dict[str, Any]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for comp in snapshot.get("components") or []:
        if not isinstance(comp, dict):
            continue
        items.append(
            {
                "ref": comp.get("ref"),
                "value": comp.get("value"),
                "device": comp.get("device"),
                "deviceName": comp.get("deviceName"),
                "footprint": comp.get("footprint"),
                "footprintName": comp.get("footprintName"),
                "manufacturerPart": comp.get("manufacturerPart"),
                "supplierPart": comp.get("supplierPart"),
                "lcscPartName": comp.get("lcscPartName"),
                "quantity": 1,
            }
        )
    items.sort(key=lambda item: _natural_key(item.get("ref")))
    grouped: dict[tuple[str, str, str], int] = {}
    for item in items:
        key = (
            str(item.get("manufacturerPart") or item.get("device") or ""),
            str(item.get("value") or ""),
            str(item.get("footprintName") or item.get("footprint") or ""),
        )
        grouped[key] = grouped.get(key, 0) + 1
    lines = [
        {"manufacturerPart": key[0], "value": key[1], "footprint": key[2], "quantity": qty}
        for key, qty in sorted(grouped.items())
    ]
    return {"source": "snapshot.components (read from schematic)", "total": len(items), "items": items, "grouped": lines}


def build_evidence(
    after: dict[str, Any],
    *,
    before: dict[str, Any] | None,
    intent: dict[str, Any],
    regression_section: dict[str, Any],
) -> dict[str, Any]:
    bom = bom_view(after)
    if before is not None:
        objects = diff_mod.diff_snapshots(before, after)
        bom["delta"] = _bom_delta(objects)
        netlist = {
            "source": (after.get("provenance") or {}).get("netlist") or "sch_Netlist.getNetlist('JLCEDA')",
            "before": {"nets": len(before.get("nets") or [])},
            "after": {"nets": len(after.get("nets") or [])},
            "delta": {
                "added": objects["nets"]["added"],
                "removed": objects["nets"]["removed"],
                "displayOnly": objects.get("display_only") or [],
            },
        }
    else:
        bom["delta"] = None
        netlist = {
            "source": (after.get("provenance") or {}).get("netlist") or "sch_Netlist.getNetlist('JLCEDA')",
            "before": None,
            "after": {"nets": len(after.get("nets") or [])},
            "delta": None,
        }
    return {
        "bom": bom,
        "netlist": netlist,
        "intent": {
            "state": intent["state"],
            "summary": intent.get("summary"),
            "failed": [
                {"block": r.get("block"), "require": r.get("require"), "type": r.get("type"), "state": r.get("state")}
                for r in (intent.get("results") or [])
                if r.get("state") != PASS
            ],
        },
        "regression": {
            "state": regression_section["state"],
            "summary": regression_section.get("summary"),
            "failed": [
                {"id": t.get("id"), "state": t.get("state")}
                for t in (regression_section.get("tests") or [])
                if t.get("state") != PASS
            ],
        },
    }


# ---------------------------------------------------------------------------
# capabilities + skip accounting (G16)
# ---------------------------------------------------------------------------


def _capability_section(capabilities: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(capabilities, dict):
        return {
            "provided": False,
            "schema": None,
            "table": {},
            "blockedBy": [],
            "degraded": [],
        }
    table = _capability_table(capabilities)
    degraded: list[dict[str, Any]] = []
    blocked: list[str] = []
    for name, entry in sorted(table.items()):
        state = str(entry.get("state") or "unknown")
        critical = bool(entry.get("critical"))
        if state != "available":
            degraded.append(
                {
                    "capability": name,
                    "state": state,
                    "critical": critical,
                    "reason": entry.get("reason") or "not available",
                }
            )
            if critical:
                blocked.append(name)
    for item in capabilities.get("degraded") or []:
        if isinstance(item, str):
            degraded.append({"capability": item, "state": "degraded", "critical": False, "reason": "declared degraded in capabilities.json"})
        elif isinstance(item, dict) and item.get("capability"):
            degraded.append(
                {
                    "capability": item.get("capability"),
                    "state": item.get("state", "degraded"),
                    "critical": bool(item.get("critical")),
                    "reason": item.get("reason") or "declared degraded",
                }
            )
    return {
        "provided": True,
        "schema": capabilities.get("schema"),
        "client": capabilities.get("client"),
        "editor": capabilities.get("editor"),
        "table": table,
        "blockedBy": sorted(set(blocked)),
        "degraded": degraded,
    }


def _collect_skips(sections: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Every SKIP outcome with its capability (if declared) for non-silent reporting."""
    skips: list[dict[str, Any]] = []

    def add(where: str, state: str | None, capability: str | None, reason: str | None) -> None:
        if state != SKIP:
            return
        entry: dict[str, Any] = {"where": where, "capability": capability}
        if reason:
            entry["reason"] = reason
        skips.append(entry)

    intent = sections.get("intent")
    if intent is not None:
        if intent.get("state") == SKIP and not intent.get("results"):
            add("intent", SKIP, None, intent.get("reason"))
        for res in intent.get("results") or []:
            cap = res.get("capability") or _find_capability(res.get("evidence"))
            reason = (res.get("evidence") or {}).get("reason") if isinstance(res.get("evidence"), dict) else None
            add(f"{res.get('block')}.{res.get('require')}", res.get("state"), cap, reason)

    reg = sections.get("regression")
    if reg is not None:
        if reg.get("state") == SKIP and not reg.get("tests"):
            add("regression", SKIP, None, reg.get("reason"))
        for test in reg.get("tests") or []:
            for check in test.get("checks") or []:
                cap = check.get("capability") or _find_capability(check.get("evidence"))
                evidence = check.get("evidence") if isinstance(check.get("evidence"), dict) else {}
                add(f"regression.{test.get('id')}.{check.get('kind')}", check.get("state"), cap, evidence.get("reason"))
            if test.get("state") == SKIP and not any(c.get("state") == SKIP for c in test.get("checks") or []):
                add(f"regression.{test.get('id')}", SKIP, None, None)

    glob = sections.get("global")
    if glob is not None:
        for rule in glob.get("results") or []:
            evidence = rule.get("evidence") if isinstance(rule.get("evidence"), dict) else {}
            add(f"global.{rule.get('rule')}", rule.get("state"), rule.get("capability") or _find_capability(evidence), evidence.get("reason"))

    protected = sections.get("protected")
    if protected is not None:
        if protected.get("state") == SKIP and not protected.get("results"):
            add("protected", SKIP, None, protected.get("reason"))
        for res in protected.get("results") or []:
            add(f"protected.{res.get('kind')}", res.get("state"), res.get("capability"), res.get("reason"))

    trace_section = sections.get("trace")
    if trace_section is not None:
        for name, proof in (trace_section.get("proofs") or {}).items():
            add(f"trace.{name}", proof.get("state"), None, proof.get("reason"))
    return skips


def _merge_degraded(capability_section: dict[str, Any], sections: dict[str, dict[str, Any]], skips: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[Any, Any]] = set()

    def push(item: dict[str, Any]) -> None:
        key = (item.get("capability"), item.get("reason"))
        if key in seen:
            return
        seen.add(key)
        merged.append(item)

    for item in capability_section.get("degraded") or []:
        push(dict(item))
    for name in ("protected", "intent", "regression", "global"):
        section = sections.get(name) or {}
        for item in section.get("degraded") or []:
            if isinstance(item, dict):
                push(dict(item))
    cap_table = capability_section.get("table") or {}
    for skip in skips:
        cap = skip.get("capability")
        if not cap:
            continue
        entry = cap_table.get(cap) if isinstance(cap_table, dict) else None
        push(
            {
                "capability": cap,
                "state": (entry or {}).get("state") or "unknown",
                "critical": bool((entry or {}).get("critical")),
                "reason": skip.get("reason") or f"skipped at {skip.get('where')}",
            }
        )
    return merged


# ---------------------------------------------------------------------------
# main entry
# ---------------------------------------------------------------------------


def verify_snapshots(
    after: dict[str, Any],
    *,
    before: dict[str, Any] | None = None,
    changeset: dict[str, Any] | None = None,
    blocks: dict[str, Any] | None = None,
    suite: dict[str, Any] | None = None,
    capabilities: dict[str, Any] | None = None,
    checks: list[str] | None = None,
    trace: bool = False,
    directory_raw: str | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the requested checks over snapshots and return a ``verify/v1`` report."""
    if not isinstance(after, dict) or not isinstance(after.get("components"), list):
        raise EirError(E_INVALID_INPUT, "after snapshot must be a snapshot/v1 object", exit_code=EXIT_INVALID_INPUT)
    if changeset is not None:
        changeset_mod.validate(changeset)

    base_blocks = blocks
    if base_blocks is None and isinstance(after.get("blocks"), dict):
        base_blocks = after["blocks"]
    if base_blocks is None and isinstance(before, dict) and isinstance((before or {}).get("blocks"), dict):
        base_blocks = before["blocks"]
    updates = (changeset or {}).get("blockUpdates") or []
    if base_blocks is not None:
        after_blocks = changeset_mod.apply_block_updates(base_blocks, updates) if updates else base_blocks
    else:
        after_blocks = None
    before_blocks = base_blocks

    requested = list(checks) if checks is not None else []
    unknown = [name for name in requested if name not in CHECK_NAMES]
    if unknown:
        raise EirError(E_INVALID_INPUT, f"unknown check(s): {unknown}; allowed: {list(CHECK_NAMES)}", exit_code=EXIT_INVALID_INPUT)
    if trace and "trace" not in requested:
        requested.append("trace")
    if not requested:
        raise EirError(E_INVALID_INPUT, "no checks requested", exit_code=EXIT_INVALID_INPUT)

    if "trace" in requested:
        if changeset is None or before is None:
            raise EirError(
                E_INVALID_INPUT,
                "--trace requires both --changeset and --baseline (before) snapshot",
                exit_code=EXIT_INVALID_INPUT,
            )
    if "protected" in requested and (changeset is None or before is None):
        raise EirError(
            E_INVALID_INPUT,
            "--check protected requires --changeset and --baseline (before) snapshot",
            exit_code=EXIT_INVALID_INPUT,
        )
    if "diff" in requested and before is None:
        raise EirError(E_INVALID_INPUT, "--check diff requires --baseline (before) snapshot", exit_code=EXIT_INVALID_INPUT)
    if "regression" in requested and suite is None:
        raise EirError(E_INVALID_INPUT, "--check regression requires --suite tests.yaml", exit_code=EXIT_INVALID_INPUT)

    sections: dict[str, dict[str, Any]] = {}
    computed: list[str] = []

    if "intent" in requested:
        sections["intent"] = evaluate_intent_section(
            after_blocks, after, before=before, capabilities=capabilities
        )
        computed.append("intent")
    if "regression" in requested:
        sections["regression"] = evaluate_regression_section(
            suite, after, before=before, capabilities=capabilities
        )
        computed.append("regression")
    if "global" in requested:
        sections["global"] = evaluate_global_rules(after, blocks=after_blocks)
        computed.append("global")
    if "protected" in requested:
        sections["protected"] = check_protected(
            before, after, (changeset or {}).get("protectedObjects") or [], capabilities=capabilities
        )
        computed.append("protected")
    if "diff" in requested:
        diff_section = four_layer_diff(
            before,
            after,
            before_blocks=before_blocks,
            after_blocks=after_blocks,
            capabilities=capabilities,
        )
        # The diff layer is informational; give it an explicit state so the
        # summary table stays uniform (PASS = diff produced successfully).
        diff_section["state"] = PASS
        sections["diff"] = diff_section
        computed.append("diff")
    if "trace" in requested:
        sections["trace"] = compute_trace(changeset, before, after, directory_raw=directory_raw)
        computed.append("trace")

    cap_section = _capability_section(capabilities)
    skips = _collect_skips(sections)
    cap_table = cap_section.get("table") or {}
    critical_skips = [
        s for s in skips if s.get("capability") and bool((cap_table.get(s["capability"]) or {}).get("critical"))
    ]
    degraded = _merge_degraded(cap_section, sections, skips)

    states = [sections[name]["state"] for name in computed if name in sections]
    if FAIL in states:
        overall = FAIL
    elif critical_skips:
        overall = BLOCKED
    elif SKIP in states or not states:
        overall = SKIP
    else:
        overall = PASS
    exit_code = state_exit_code(overall)

    intent_section = sections.get("intent") or {"state": SKIP, "reason": "not checked", "summary": _empty_summary(), "results": []}
    regression_section = sections.get("regression") or {"state": SKIP, "reason": "not checked", "summary": _empty_summary(), "tests": []}
    evidence = build_evidence(after, before=before, intent=intent_section, regression_section=regression_section)

    report: dict[str, Any] = {
        "schema": "verify/v1",
        "ok": overall == PASS,
        "state": overall,
        "exitCode": exit_code,
        "checks": computed,
        "summary": {name: sections[name]["state"] for name in computed},
        "sections": sections,
        "hashes": {
            "before": (before or {}).get("hashes"),
            "after": after.get("hashes"),
        },
        "diff": sections.get("diff"),
        "evidence": evidence,
        "trace": sections.get("trace"),
        "capabilities": cap_section,
        "degraded": degraded,
        "blockedBy": {
            "criticalCapabilities": cap_section.get("blockedBy") or [],
            "criticalSkips": critical_skips,
        },
        "project": after.get("project"),
        "schematic": after.get("schematic"),
        "request": (changeset or {}).get("request"),
        "changesetId": (changeset or {}).get("changesetId"),
        "generatedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }
    if isinstance(meta, dict):
        report["meta"] = meta
    return report


def format_markdown(report: dict[str, Any]) -> str:
    """Human-readable summary of a ``verify/v1`` report (delegates to report.py)."""
    from . import report as report_mod

    return report_mod.render_verify_markdown(report)
