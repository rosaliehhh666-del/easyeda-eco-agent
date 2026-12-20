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


def diff_bom(before_csv: str, after_csv: str) -> dict[str, Any]:
    """TODO(M1): ``{added, removed, changed}`` keyed by designator + value."""
    raise NotImplementedError("diff.diff_bom: M1")
