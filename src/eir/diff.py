"""Four-layer diff (file / object / electrical / intent) plus BOM and netlist diffs (docs/03 §2, §7)."""
from __future__ import annotations

from typing import Any

_SIG_FIELDS: tuple[str, ...] = (
    "device",
    "symbol",
    "footprint",
    "value",
    "manufacturerPart",
    "supplierPart",
    "pinNumbers",
)


def _component_sig(component: dict[str, Any]) -> dict[str, Any]:
    return {field: component.get(field) for field in _SIG_FIELDS}


def _net_labels(net: dict[str, Any]) -> list[str]:
    labels = net.get("labels")
    if not labels:
        labels = [net.get("label")] if net.get("label") is not None else []
    return sorted(str(label) for label in labels)


def diff_snapshots(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    allowlist: list[str] | None = None,
) -> dict[str, Any]:
    """Object-level diff between two snapshots (identity based).

    - Components: by ``ref``; fields compared are device/symbol/footprint/value/
      manufacturerPart/supplierPart/pinNumbers. No coordinates or rotation.
    - Nets: by endpoint-set ``identity``; a renamed net keeps its identity and is
      reported under ``display_only`` (not electrical).
    - ``objects`` is the flat list used by ``diff_allowlist``:
      ``{kind: component, change: added|removed|changed, ref, fields?}`` and
      ``{kind: net, change: added|removed, endpoints, label}``.
    - ``allowlist`` is reserved here; coverage is evaluated by the assertion engine.
    """
    before_comps = {
        str(c.get("ref")): c
        for c in before.get("components") or []
        if isinstance(c, dict) and c.get("ref")
    }
    after_comps = {
        str(c.get("ref")): c
        for c in after.get("components") or []
        if isinstance(c, dict) and c.get("ref")
    }
    added_refs = sorted(set(after_comps) - set(before_comps))
    removed_refs = sorted(set(before_comps) - set(after_comps))
    changed: list[dict[str, Any]] = []
    for ref in sorted(set(before_comps) & set(after_comps)):
        sig_b = _component_sig(before_comps[ref])
        sig_a = _component_sig(after_comps[ref])
        fields = [field for field in _SIG_FIELDS if sig_b.get(field) != sig_a.get(field)]
        if fields:
            changed.append({"ref": ref, "fields": fields})

    def nets_by_identity(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for net in snapshot.get("nets") or []:
            if isinstance(net, dict) and net.get("identity"):
                out[str(net["identity"])] = {
                    "identity": str(net["identity"]),
                    "endpoints": sorted(str(e) for e in (net.get("endpoints") or [])),
                    "label": net.get("label"),
                    "labels": _net_labels(net),
                }
        return out

    before_nets = nets_by_identity(before)
    after_nets = nets_by_identity(after)
    added_nets = [after_nets[k] for k in sorted(set(after_nets) - set(before_nets))]
    removed_nets = [before_nets[k] for k in sorted(set(before_nets) - set(after_nets))]
    display_only: list[dict[str, Any]] = []
    for identity in sorted(set(before_nets) & set(after_nets)):
        if before_nets[identity]["labels"] != after_nets[identity]["labels"]:
            display_only.append(
                {
                    "identity": identity,
                    "before": before_nets[identity]["labels"],
                    "after": after_nets[identity]["labels"],
                }
            )

    objects: list[dict[str, Any]] = []
    for ref in added_refs:
        objects.append({"kind": "component", "change": "added", "ref": ref})
    for ref in removed_refs:
        objects.append({"kind": "component", "change": "removed", "ref": ref})
    for item in changed:
        objects.append(
            {
                "kind": "component",
                "change": "changed",
                "ref": item["ref"],
                "fields": list(item["fields"]),
            }
        )
    for net in sorted(added_nets, key=lambda n: (n["endpoints"], n["identity"])):
        objects.append(
            {
                "kind": "net",
                "change": "added",
                "endpoints": list(net["endpoints"]),
                "label": net.get("label"),
            }
        )
    for net in sorted(removed_nets, key=lambda n: (n["endpoints"], n["identity"])):
        objects.append(
            {
                "kind": "net",
                "change": "removed",
                "endpoints": list(net["endpoints"]),
                "label": net.get("label"),
            }
        )

    result: dict[str, Any] = {
        "components": {
            "added": added_refs,
            "removed": removed_refs,
            "changed": changed,
        },
        "nets": {
            "added": added_nets,
            "removed": removed_nets,
        },
        "display_only": display_only,
        "objects": objects,
    }
    if allowlist is not None:
        result["allowlist"] = list(allowlist)
    return result


def bom_delta(objects_diff: dict[str, Any]) -> dict[str, Any]:
    """BOM-level delta derived from the object diff.

    ``replace`` counts changed components whose ``device``/``symbol``/``footprint``
    changed (i.e. a part swap rather than a value/property tweak).
    """
    comps = objects_diff.get("components") or {}
    changed = list(comps.get("changed") or [])
    replace_count = sum(
        1
        for item in changed
        if any(field in ("device", "symbol", "footprint") for field in (item.get("fields") or []))
    )
    return {
        "add": len(comps.get("added") or []),
        "remove": len(comps.get("removed") or []),
        "replace": replace_count,
        "changed": changed,
        "added": list(comps.get("added") or []),
        "removed": list(comps.get("removed") or []),
    }


def _ref_of_pin(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or "." not in text:
        return None
    return text.rsplit(".", 1)[0]


def affected_refs_from_changeset(changeset: dict[str, Any]) -> set[str]:
    """Component refs an explicit changeset is allowed to touch (G5 closure)."""
    refs: set[str] = set()
    for op in changeset.get("operations") or []:
        if not isinstance(op, dict):
            continue
        if op.get("ref"):
            refs.add(str(op["ref"]))
        for key in ("from", "pin", "to"):
            ref = _ref_of_pin(op.get(key))
            if ref:
                refs.add(ref)
    for update in changeset.get("blockUpdates") or []:
        if not isinstance(update, dict):
            continue
        for key in ("addMembers", "removeMembers", "members"):
            for member in update.get(key) or []:
                if member:
                    refs.add(str(member))
    return refs


def affected_refs_from_diff(objects: dict[str, Any]) -> set[str]:
    """Infer the touched refs from an object diff (used when no changeset is given)."""
    refs: set[str] = set()
    comps = objects.get("components") or {}
    for ref in list(comps.get("added") or []) + list(comps.get("removed") or []):
        refs.add(str(ref))
    for item in comps.get("changed") or []:
        if item.get("ref"):
            refs.add(str(item["ref"]))
    for net in list((objects.get("nets") or {}).get("added") or []) + list((objects.get("nets") or {}).get("removed") or []):
        for endpoint in net.get("endpoints") or []:
            ref = _ref_of_pin(endpoint)
            if ref:
                refs.add(ref)
    return refs


def _net_endpoint_refs(net: dict[str, Any]) -> set[str]:
    return {ref for ref in (_ref_of_pin(ep) for ep in (net.get("endpoints") or [])) if ref}


def _component_signature(component: dict[str, Any]) -> dict[str, Any]:
    sig = _component_sig(component)
    sig["pinNumbers"] = sorted(str(p) for p in (component.get("pinNumbers") or []))
    return sig


def minimality(
    before: dict[str, Any],
    after: dict[str, Any],
    changeset: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """G5 minimality: untouched components keep UUID + semantics; untouched nets keep endpoint sets.

    With a changeset the allowed set is exactly the refs named by ``operations``
    (plus ``blockUpdates`` members).  Without one, the touched refs are inferred
    from the object diff itself.  Networks are identified by endpoint-set
    identity, so a display-name-only rename is not a change.
    """
    objects = diff_snapshots(before, after)
    if isinstance(changeset, dict):
        refs = affected_refs_from_changeset(changeset)
        basis = "changeset"
    else:
        refs = affected_refs_from_diff(objects)
        basis = "inferred"

    before_comps = {
        str(c.get("ref")): c for c in before.get("components") or [] if isinstance(c, dict) and c.get("ref")
    }
    after_comps = {
        str(c.get("ref")): c for c in after.get("components") or [] if isinstance(c, dict) and c.get("ref")
    }

    comp_violations: list[dict[str, Any]] = []
    checked_comps = 0
    unchanged_comps = 0
    for ref in sorted(set(before_comps) & set(after_comps)):
        if ref in refs:
            continue
        checked_comps += 1
        b = before_comps[ref]
        a = after_comps[ref]
        reasons: list[str] = []
        b_uid, a_uid = b.get("uniqueId"), a.get("uniqueId")
        if b_uid is not None or a_uid is not None:
            if b_uid != a_uid:
                reasons.append("uniqueId changed")
        elif b.get("primitiveId") != a.get("primitiveId"):
            reasons.append("primitiveId changed")
        sig_b = _component_signature(b)
        sig_a = _component_signature(a)
        changed_fields = sorted(field for field in sig_b if sig_b.get(field) != sig_a.get(field))
        if changed_fields:
            reasons.append("fields changed: " + ", ".join(changed_fields))
        if reasons:
            comp_violations.append(
                {
                    "ref": ref,
                    "reasons": reasons,
                    "before": {"uniqueId": b_uid, "primitiveId": b.get("primitiveId")},
                    "after": {"uniqueId": a_uid, "primitiveId": a.get("primitiveId")},
                }
            )
        else:
            unchanged_comps += 1

    before_nets = [n for n in before.get("nets") or [] if isinstance(n, dict) and n.get("identity")]
    after_nets = [n for n in after.get("nets") or [] if isinstance(n, dict) and n.get("identity")]
    after_ids = {str(n["identity"]) for n in after_nets}
    after_sets = [set(str(e) for e in (n.get("endpoints") or [])) for n in after_nets]

    net_violations: list[dict[str, Any]] = []
    net_checked = 0
    net_unchanged = 0
    net_extended = 0
    for net in before_nets:
        endpoints = set(str(e) for e in (net.get("endpoints") or []))
        if _net_endpoint_refs(net) & refs:
            continue
        net_checked += 1
        if str(net["identity"]) in after_ids:
            net_unchanged += 1
            continue
        # The net may legitimately gain endpoints that belong to affected refs.
        extended = False
        for aset in after_sets:
            if endpoints < aset:
                extra = aset - endpoints
                if {ref for ref in (_ref_of_pin(ep) for ep in extra) if ref} <= refs:
                    extended = True
                    break
        if extended:
            net_extended += 1
        else:
            net_violations.append(
                {
                    "kind": "before-net-changed",
                    "endpoints": sorted(endpoints),
                    "label": net.get("label"),
                    "identity": net.get("identity"),
                }
            )

    before_ids = {str(n["identity"]) for n in before_nets}
    before_sets = [set(str(e) for e in (n.get("endpoints") or [])) for n in before_nets]
    for net, aset in zip(after_nets, after_sets):
        if _net_endpoint_refs(net) & refs:
            continue
        if str(net["identity"]) in before_ids:
            continue
        # A net that only *lost* pins belonging to affected refs is a legitimate
        # shrink (e.g. disconnect_pin on an affected part); anything else is not.
        shrunk_by_affected = any(
            aset < bset
            and {ref for ref in (_ref_of_pin(ep) for ep in (bset - aset)) if ref} <= refs
            for bset in before_sets
        )
        if shrunk_by_affected:
            continue
        net_violations.append(
            {
                "kind": "after-net-new-without-affected-pins",
                "endpoints": sorted(aset),
                "label": net.get("label"),
                "identity": net.get("identity"),
            }
        )

    state = "PASS" if not comp_violations and not net_violations else "FAIL"
    uuid_changed = any(
        ("uniqueId" in reason or "primitiveId" in reason)
        for violation in comp_violations
        for reason in violation["reasons"]
    )
    return {
        "state": state,
        "basis": basis,
        "affected": {"refs": sorted(refs)},
        "components": {
            "checked": checked_comps,
            "unchanged": unchanged_comps,
            "violations": comp_violations,
            "uuidSetUnchanged": not uuid_changed,
        },
        "nets": {
            "checked": net_checked,
            "unchanged": net_unchanged,
            "extendedByAffected": net_extended,
            "violations": net_violations,
        },
    }


def diff_bom(before_csv: str, after_csv: str) -> dict[str, Any]:
    """BOM CSV diff keyed by designator (grouped designator cells are expanded)."""
    from .export import parse_bom_csv

    def by_ref(text: str) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for row in parse_bom_csv(text):
            for ref in row.get("designators") or []:
                out[str(ref)] = {
                    "value": row.get("value"),
                    "footprint": row.get("footprint"),
                    "manufacturerPart": row.get("manufacturerPart"),
                    "quantity": row.get("quantity"),
                }
        return out

    before = by_ref(before_csv)
    after = by_ref(after_csv)
    added = [{"ref": ref, **after[ref]} for ref in sorted(set(after) - set(before))]
    removed = [{"ref": ref, **before[ref]} for ref in sorted(set(before) - set(after))]
    changed: list[dict[str, Any]] = []
    for ref in sorted(set(before) & set(after)):
        fields = sorted(
            field
            for field in ("value", "footprint", "manufacturerPart")
            if before[ref].get(field) != after[ref].get(field)
        )
        if fields:
            changed.append(
                {
                    "ref": ref,
                    "fields": fields,
                    "before": {field: before[ref].get(field) for field in fields},
                    "after": {field: after[ref].get(field) for field in fields},
                }
            )
    return {
        "ok": not added and not removed and not changed,
        "added": added,
        "removed": removed,
        "changed": changed,
        "summary": {"added": len(added), "removed": len(removed), "changed": len(changed)},
    }
