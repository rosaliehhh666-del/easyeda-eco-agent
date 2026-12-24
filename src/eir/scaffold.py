"""Generate review-required intent and regression drafts from a snapshot."""
from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path
from typing import Any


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


def build_documents(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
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
                "role": "review_required",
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

    return {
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
        },
        "_summary": {
            "components": len(refs),
            "labeledNets": len(labels),
            "connectedPinAssertions": connected_pin_count,
            "footprintsSuggestedForProtection": len(protected_objects),
        },
    }


def write_scaffold(snapshot: dict[str, Any], out_dir: str | Path) -> dict[str, Any]:
    """Write all generated files atomically to a new output directory."""
    import yaml

    target = Path(out_dir).expanduser()
    if target.exists():
        raise FileExistsError(f"output directory already exists: {target}")
    documents = build_documents(snapshot)
    summary = documents.pop("_summary")
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".{target.name}.tmp-", dir=target.parent))
    try:
        for name, document in documents.items():
            header = (
                "# Generated draft from a snapshot. Review electrical intent before using.\n"
                if name == "blocks.yaml"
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
