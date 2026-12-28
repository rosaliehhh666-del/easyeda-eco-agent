"""Generate review-required intent, regression, and optional change-review drafts from a snapshot."""
from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

_GROUND_NET_RE = re.compile(r"^(?:[ADP]?GND\w*|VSS\w*|0V|COM)$", re.IGNORECASE)
_SUPPLY_NET_RE = re.compile(
    r"^(?:\+?\d+(?:[._V]\d+)?V\w*|V(?:CC|DD|BUS|BAT|IN|OUT|REF|SYS)\w*|AVDD\w*|DVDD\w*|PVDD\w*)$",
    re.IGNORECASE,
)
_HIGH_PRIORITY_REF_RE = re.compile(
    r"^(?:J|U|IC|X|Y|SMA|USB|CON|CN|SW|BT|ANT|MOD)\d+",
    re.IGNORECASE,
)
_SIBLING_FIELDS = ["value", "manufacturerPart", "supplierPart", "footprint"]


def _safe_id(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_]+", "_", value).strip("_").upper()
    return normalized or "ITEM"


def _unique_id(base: str, used: set[str]) -> str:
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _classify_net_role(label: str) -> str:
    text = (label or "").strip()
    if not text:
        return "review_required"
    if _GROUND_NET_RE.match(text):
        return "ground"
    if _SUPPLY_NET_RE.match(text):
        return "supply"
    return "review_required"


def _detect_sibling_groups(component_by_ref: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    by_mpn: dict[str, list[str]] = {}
    for ref, component in component_by_ref.items():
        mpn = component.get("manufacturerPart")
        if isinstance(mpn, str) and mpn.strip():
            by_mpn.setdefault(mpn.strip(), []).append(ref)
    groups: list[dict[str, Any]] = []
    for mpn in sorted(by_mpn):
        refs = sorted(by_mpn[mpn])
        if len(refs) >= 2:
            groups.append(
                {
                    "manufacturerPart": mpn,
                    "refs": refs,
                    "fields": list(_SIBLING_FIELDS),
                }
            )
    return groups


def build_documents(
    snapshot: dict[str, Any],
    *,
    include_review_draft: bool = False,
) -> dict[str, dict[str, Any]]:
    """Build deterministic review drafts; assertions only reflect observed topology."""
    if snapshot.get("schema") != "snapshot/v1":
        raise ValueError("snapshot schema must be 'snapshot/v1'")
    components = snapshot.get("components")
    pins = snapshot.get("pins")
    nets = snapshot.get("nets")
    if not isinstance(components, list) or not components:
        raise ValueError("snapshot needs a non-empty components list")
    if not isinstance(pins, list) or not isinstance(nets, list):
        raise ValueError("snapshot needs pins and nets lists")

    refs: list[str] = []
    component_by_ref: dict[str, dict[str, Any]] = {}
    for index, component in enumerate(components):
        if not isinstance(component, dict) or not isinstance(component.get("ref"), str):
            raise ValueError(f"snapshot components[{index}] is missing a string ref")
        ref = component["ref"].strip()
        if not ref:
            raise ValueError(f"snapshot components[{index}] has an empty ref")
        if ref in component_by_ref:
            raise ValueError(f"snapshot contains duplicate component ref: {ref}")
        refs.append(ref)
        component_by_ref[ref] = component

    labels = sorted(
        {
            str(label)
            for net in nets
            if isinstance(net, dict)
            for label in (net.get("labels") or [net.get("label")])
            if isinstance(label, str) and label.strip()
        }
    )
    supply_nets = [label for label in labels if _classify_net_role(label) == "supply"]
    ground_nets = [label for label in labels if _classify_net_role(label) == "ground"]
    sibling_groups = _detect_sibling_groups(component_by_ref)

    pins_by_ref: dict[str, list[dict[str, Any]]] = {ref: [] for ref in refs}
    for index, pin in enumerate(pins):
        if not isinstance(pin, dict):
            raise ValueError(f"snapshot pins[{index}] must be a mapping")
        ref = pin.get("ref")
        number = pin.get("number")
        if ref not in component_by_ref or number is None:
            raise ValueError(f"snapshot pins[{index}] has an unknown ref or missing number")
        pins_by_ref[str(ref)].append(pin)

    blocks: list[dict[str, Any]] = []
    used_block_ids: set[str] = set()
    protected_objects: list[dict[str, str]] = []
    high_priority_refs: list[str] = []
    standard_refs: list[str] = []
    connected_pin_count = 0
    for ref in sorted(refs):
        component = component_by_ref[ref]
        block_id = _unique_id(f"COMP_{_safe_id(ref)}", used_block_ids)
        connected_pins = [
            pin for pin in pins_by_ref[ref]
            if isinstance(pin.get("netLabel"), str) and pin["netLabel"].strip()
        ]
        component_labels = sorted({str(pin["netLabel"]) for pin in connected_pins})
        used_port_ids: set[str] = set()
        ports = [
            {
                "id": _unique_id(f"NET_{_safe_id(label)}", used_port_ids),
                "net": label,
                "role": _classify_net_role(label),
            }
            for label in component_labels
        ]
        requires: list[dict[str, Any]] = []
        used_require_ids: set[str] = set()
        for pin in sorted(connected_pins, key=lambda item: str(item["number"])):
            number = str(pin["number"])
            requires.append(
                {
                    "id": _unique_id(f"PIN_{_safe_id(number)}", used_require_ids),
                    "assert": {
                        "type": "pin_connected",
                        "pin": f"{ref}.{number}",
                        "net": str(pin["netLabel"]),
                    },
                }
            )
            connected_pin_count += 1
        blocks.append(
            {
                "id": block_id,
                "intent": "review_required",
                "members": [ref],
                "ports": ports,
                "requires": requires,
            }
        )
        if isinstance(component.get("footprint"), str) and component["footprint"].strip():
            protected_objects.append({"kind": "footprint", "ref": ref})
            if _HIGH_PRIORITY_REF_RE.match(ref):
                high_priority_refs.append(ref)
            else:
                standard_refs.append(ref)

    suite_tests: list[dict[str, Any]] = [
        {
            "id": "RG_BASELINE_COMPONENTS",
            "description": "Generated baseline inventory; remove intended component removals before use.",
            "require_components": sorted(refs),
        }
    ]
    if labels:
        suite_tests.append(
            {
                "id": "RG_BASELINE_NETS",
                "description": "Generated baseline labeled-net inventory; review intended net changes.",
                "require_nets": labels,
            }
        )

    docs: dict[str, dict[str, Any]] = {
        "blocks.yaml": {
            "version": 1,
            "blocks": blocks,
        },
        "tests.yaml": {
            "version": 1,
            "suite": "generated-baseline",
            "tests": suite_tests,
        },
        "protected_objects.yaml": {
            "version": 1,
            "note": (
                "Conservative draft: every component with footprint metadata is listed. "
                "Review and copy selected entries into changeset protectedObjects; "
                "this file is not automatically enforced."
            ),
            "protectedObjects": protected_objects,
            "priorityTiers": {
                "highPriority": high_priority_refs,
                "standard": standard_refs,
            },
            "powerRails": {
                "supply": supply_nets,
                "ground": ground_nets,
            },
            "siblingGroups": sibling_groups,
        },
        "_summary": {
            "components": len(refs),
            "labeledNets": len(labels),
            "connectedPinAssertions": connected_pin_count,
            "footprintsSuggestedForProtection": len(protected_objects),
            "supplyNets": len(supply_nets),
            "groundNets": len(ground_nets),
            "siblingGroups": len(sibling_groups),
            "highPriorityFootprints": len(high_priority_refs),
        },
    }

    if include_review_draft:
        used_rule_ids: set[str] = set()
        docs["review_consistency_draft.yaml"] = {
            "version": 1,
            "case": "generated-review-draft",
            "provenance": "generated by eir scaffold --review-draft; review before use",
            "bom_fields": ["value", "manufacturerPart", "supplierPart"],
            "expected_component_changes": [],
            "consistency_rules": [
                {
                    "id": _unique_id(f"SIBLING_{_safe_id(g['manufacturerPart'])}", used_rule_ids),
                    "type": "same_field_across_refs",
                    "desc": f"Same manufacturerPart ({g['manufacturerPart']}) instances stay aligned",
                    "refs": g["refs"],
                    "fields": g["fields"],
                }
                for g in sibling_groups
            ],
        }

    return docs


def write_scaffold(
    snapshot: dict[str, Any],
    out_dir: str | Path,
    *,
    include_review_draft: bool = False,
) -> dict[str, Any]:
    """Write all generated files atomically to a new output directory."""
    import yaml

    target = Path(out_dir).expanduser()
    if target.exists():
        raise FileExistsError(f"output directory already exists: {target}")
    documents = build_documents(snapshot, include_review_draft=include_review_draft)
    summary = documents.pop("_summary")
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".{target.name}.tmp-", dir=target.parent))
    try:
        for name, document in documents.items():
            header = (
                "# Generated draft from a snapshot. Review electrical intent before using.\n"
                if name in ("blocks.yaml", "review_consistency_draft.yaml")
                else ""
            )
            content = yaml.safe_dump(
                document,
                allow_unicode=True,
                sort_keys=False,
                width=100,
            )
            (stage / name).write_text(header + content, encoding="utf-8")
        stage.rename(target)
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
    return {
        "ok": True,
        "out": str(target.resolve()),
        "files": [str(target / name) for name in documents],
        "reviewRequired": True,
        **summary,
    }
