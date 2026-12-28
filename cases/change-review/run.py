#!/usr/bin/env python3
"""Read-only review of snapshot changes against an ECO expectation and optional BOM."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from eir.diff import diff_snapshots
from eir.export import parse_bom_csv

_COMPONENT_FIELDS = {
    "device",
    "symbol",
    "footprint",
    "value",
    "manufacturerPart",
    "supplierPart",
    "pinNumbers",
}
_BOM_FIELDS = {
    "value": "value",
    "manufacturerPart": "manufacturerPart",
    "supplierPart": "supplierPart",
    "footprint": "footprintName",
}


def _component_map(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(component["ref"]): component
        for component in snapshot.get("components", [])
        if isinstance(component, dict) and component.get("ref")
    }


def _change_key(item: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(item["ref"]),
        str(item["field"]),
        json.dumps(item["from"], ensure_ascii=False, sort_keys=True),
        json.dumps(item["to"], ensure_ascii=False, sort_keys=True),
    )


def _net_key(net: dict[str, Any]) -> tuple[str, ...]:
    endpoints = net.get("endpoints")
    if not isinstance(endpoints, list) or not endpoints:
        raise ValueError("each expected net change requires a non-empty endpoints list")
    return tuple(sorted(str(endpoint) for endpoint in endpoints))


def _net_matches(expected: dict[str, Any], actual: dict[str, Any]) -> bool:
    if _net_key(expected) != _net_key(actual):
        return False
    if "label" in expected and expected["label"] != actual.get("label"):
        return False
    if "labels" in expected:
        expected_labels = sorted(str(label) for label in expected["labels"])
        actual_labels = sorted(str(label) for label in actual.get("labels") or [])
        if expected_labels != actual_labels:
            return False
    return True


def _field_changes(
    before: dict[str, Any], after: dict[str, Any], object_diff: dict[str, Any]
) -> list[dict[str, Any]]:
    before_components = _component_map(before)
    after_components = _component_map(after)
    changes: list[dict[str, Any]] = []
    for item in object_diff["components"]["changed"]:
        ref = item["ref"]
        for field in item["fields"]:
            changes.append(
                {
                    "ref": ref,
                    "field": field,
                    "from": before_components[ref].get(field),
                    "to": after_components[ref].get(field),
                }
            )
    return changes


def _bom_review(
    snapshot: dict[str, Any], bom_text: str, expected_fields: list[str]
) -> dict[str, Any]:
    rows = parse_bom_csv(bom_text)
    components = _component_map(snapshot)
    bom_components: dict[str, dict[str, Any]] = {}
    duplicate_refs: list[str] = []
    for row in rows:
        for ref in row["designators"]:
            if ref in bom_components:
                duplicate_refs.append(ref)
            bom_components[ref] = row

    missing_refs = sorted(set(components) - set(bom_components))
    extra_refs = sorted(set(bom_components) - set(components))
    mismatches: list[dict[str, Any]] = []
    for ref in sorted(set(components) & set(bom_components)):
        component = components[ref]
        bom_row = bom_components[ref]
        for field in expected_fields:
            snapshot_field = _BOM_FIELDS[field]
            snapshot_value = component.get(snapshot_field)
            if field == "footprint":
                snapshot_value = snapshot_value or component.get("footprint")
            bom_value = bom_row.get(field)
            if ("" if snapshot_value is None else str(snapshot_value).strip()) != (
                "" if bom_value is None else str(bom_value).strip()
            ):
                mismatches.append(
                    {
                        "ref": ref,
                        "field": field,
                        "snapshot": snapshot_value,
                        "bom": bom_value,
                    }
                )

    return {
        "state": "PASS"
        if not (missing_refs or extra_refs or duplicate_refs or mismatches)
        else "FAIL",
        "fields_checked": expected_fields,
        "missing_refs": missing_refs,
        "extra_refs": extra_refs,
        "duplicate_refs": sorted(set(duplicate_refs)),
        "mismatches": mismatches,
    }


def review_snapshots(
    before: dict[str, Any],
    after: dict[str, Any],
    expected: dict[str, Any],
    bom_text: str | None = None,
) -> dict[str, Any]:
    for name, snapshot in (("before", before), ("after", after)):
        if snapshot.get("schema") != "snapshot/v1":
            raise ValueError(f"{name} input must use snapshot/v1")
        if not isinstance(snapshot.get("components"), list):
            raise ValueError(f"{name} snapshot must contain a components list")
        refs = [
            str(component.get("ref"))
            for component in snapshot["components"]
            if isinstance(component, dict) and component.get("ref")
        ]
        if len(refs) != len(snapshot["components"]):
            raise ValueError(f"{name} snapshot contains a component without a ref")
        if len(refs) != len(set(refs)):
            raise ValueError(f"{name} snapshot contains duplicate component refs")
    if expected.get("version") != 1:
        raise ValueError("expected_changes must declare version: 1")

    expected_changes = expected.get("expected_component_changes")
    if not isinstance(expected_changes, list):
        raise ValueError("expected_component_changes must be a list")
    for item in expected_changes:
        if (
            not isinstance(item, dict)
            or not item.get("ref")
            or item.get("field") not in _COMPONENT_FIELDS
            or "from" not in item
            or "to" not in item
        ):
            raise ValueError(
                "each expected component change requires ref, supported field, from, and to"
            )
    expected_additions = expected.get("expected_component_additions", [])
    expected_removals = expected.get("expected_component_removals", [])
    if not isinstance(expected_additions, list) or not all(
        isinstance(ref, str) and ref for ref in expected_additions
    ):
        raise ValueError("expected_component_additions must be a list of non-empty refs")
    if not isinstance(expected_removals, list) or not all(
        isinstance(ref, str) and ref for ref in expected_removals
    ):
        raise ValueError("expected_component_removals must be a list of non-empty refs")
    if len(set(expected_additions)) != len(expected_additions) or len(
        set(expected_removals)
    ) != len(expected_removals):
        raise ValueError("expected component additions/removals contain duplicates")

    expected_net_additions = expected.get("expected_net_additions", [])
    expected_net_removals = expected.get("expected_net_removals", [])
    if (
        not isinstance(expected_net_additions, list)
        or not all(isinstance(net, dict) for net in expected_net_additions)
        or not isinstance(expected_net_removals, list)
        or not all(isinstance(net, dict) for net in expected_net_removals)
    ):
        raise ValueError("expected net additions/removals must be lists of mappings")
    expected_net_add_keys = [_net_key(net) for net in expected_net_additions]
    expected_net_remove_keys = [_net_key(net) for net in expected_net_removals]
    if len(set(expected_net_add_keys)) != len(expected_net_add_keys) or len(
        set(expected_net_remove_keys)
    ) != len(expected_net_remove_keys):
        raise ValueError("expected net additions/removals contain duplicate endpoint sets")

    object_diff = diff_snapshots(before, after)
    actual_changes = _field_changes(before, after, object_diff)
    expected_keys = {_change_key(item) for item in expected_changes}
    if len(expected_keys) != len(expected_changes):
        raise ValueError("expected_component_changes contains duplicate entries")
    actual_keys = {_change_key(item) for item in actual_changes}
    missing_expected = [
        item for item in expected_changes if _change_key(item) not in actual_keys
    ]
    unexpected_actual = [item for item in actual_changes if _change_key(item) not in expected_keys]
    actual_additions = object_diff["components"]["added"]
    actual_removals = object_diff["components"]["removed"]
    unexpected_component_additions = sorted(set(actual_additions) - set(expected_additions))
    unexpected_component_removals = sorted(set(actual_removals) - set(expected_removals))
    missing_component_additions = sorted(set(expected_additions) - set(actual_additions))
    missing_component_removals = sorted(set(expected_removals) - set(actual_removals))

    net_label_changes = object_diff["display_only"]
    unexpected_net_additions = [
        net
        for net in object_diff["nets"]["added"]
        if not any(_net_matches(expected, net) for expected in expected_net_additions)
    ]
    unexpected_net_removals = [
        net
        for net in object_diff["nets"]["removed"]
        if not any(_net_matches(expected, net) for expected in expected_net_removals)
    ]
    missing_net_additions = [
        net
        for net in expected_net_additions
        if not any(_net_matches(net, actual) for actual in object_diff["nets"]["added"])
    ]
    missing_net_removals = [
        net
        for net in expected_net_removals
        if not any(_net_matches(net, actual) for actual in object_diff["nets"]["removed"])
    ]
    net_scope_ok = not (
        unexpected_net_additions
        or unexpected_net_removals
        or missing_net_additions
        or missing_net_removals
        or net_label_changes
    )

    bom_fields = expected.get("bom_fields", [])
    if not isinstance(bom_fields, list) or not all(
        isinstance(field, str) for field in bom_fields
    ):
        raise ValueError("bom_fields must be a list of field names")
    for field in bom_fields:
        if field not in _BOM_FIELDS:
            raise ValueError(f"unsupported BOM field: {field}")
    if expected.get("require_bom") and bom_text is None:
        bom_result = {"state": "FAIL", "reason": "BOM input is required but missing"}
    elif bom_text is None:
        bom_result = {"state": "SKIP", "reason": "no external BOM supplied"}
    else:
        bom_result = _bom_review(after, bom_text, bom_fields)

    component_scope_ok = not (
        missing_expected
        or unexpected_actual
        or unexpected_component_additions
        or unexpected_component_removals
        or missing_component_additions
        or missing_component_removals
    )
    ok = component_scope_ok and net_scope_ok and bom_result["state"] in ("PASS", "SKIP")
    return {
        "schema": "change-review/v1",
        "case": expected.get("case", "unnamed"),
        "provenance": expected.get("provenance", "unspecified"),
        "read_only": True,
        "state": "PASS" if ok else "FAIL",
        "summary": {
            "expected_component_changes": len(expected_changes),
            "actual_component_changes": len(actual_changes),
            "missing_expected": len(missing_expected),
            "unexpected_actual": len(unexpected_actual),
            "component_additions": len(actual_additions),
            "component_removals": len(actual_removals),
            "unexpected_component_additions": len(unexpected_component_additions),
            "unexpected_component_removals": len(unexpected_component_removals),
            "missing_component_additions": len(missing_component_additions),
            "missing_component_removals": len(missing_component_removals),
            "net_additions": len(object_diff["nets"]["added"]),
            "net_removals": len(object_diff["nets"]["removed"]),
            "missing_net_additions": len(missing_net_additions),
            "missing_net_removals": len(missing_net_removals),
            "net_label_changes": len(net_label_changes),
            "bom": bom_result["state"],
        },
        "component_review": {
            "state": "PASS" if component_scope_ok else "FAIL",
            "expected": expected_changes,
            "actual": actual_changes,
            "missing_expected": missing_expected,
            "unexpected_actual": unexpected_actual,
            "unexpected_additions": unexpected_component_additions,
            "unexpected_removals": unexpected_component_removals,
            "missing_additions": missing_component_additions,
            "missing_removals": missing_component_removals,
        },
        "net_review": {
            "state": "PASS" if net_scope_ok else "FAIL",
            "expected_additions": expected_net_additions,
            "expected_removals": expected_net_removals,
            "added": object_diff["nets"]["added"],
            "removed": object_diff["nets"]["removed"],
            "label_changes": net_label_changes,
            "missing_additions": missing_net_additions,
            "missing_removals": missing_net_removals,
            "unexpected_additions": unexpected_net_additions,
            "unexpected_removals": unexpected_net_removals,
        },
        "bom_review": bom_result,
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _markdown(report: dict[str, Any], inputs: dict[str, str]) -> str:
    lines = [
        f"# ECO review: {report['case']}",
        "",
        f"- Result: **{report['state']}**",
        f"- Provenance: {report['provenance']}",
        "- Input handling: read-only; reports are written only to the selected output directory.",
        "",
        "## Inputs",
        "",
    ]
    for label, digest in inputs.items():
        lines.append(f"- `{label}` SHA-256: `{digest}`")
    lines.extend(["", "## Expected vs actual component changes", ""])
    for item in report["component_review"]["actual"]:
        lines.append(
            f"- `{item['ref']}.{item['field']}`: "
            f"`{item['from']}` → `{item['to']}`"
        )
    if not report["component_review"]["actual"]:
        lines.append("- No component property changes.")
    for item in report["component_review"]["missing_expected"]:
        lines.append(
            f"- MISSING `{item['ref']}.{item['field']}`: "
            f"expected `{item['from']}` → `{item['to']}`"
        )
    for item in report["component_review"]["unexpected_actual"]:
        lines.append(
            f"- UNEXPECTED `{item['ref']}.{item['field']}`: "
            f"`{item['from']}` → `{item['to']}`"
        )
    lines.extend(
        [
            "",
            "## Network and BOM checks",
            "",
            f"- Network scope: **{report['net_review']['state']}** "
            f"(added {len(report['net_review']['added'])}, "
            f"removed {len(report['net_review']['removed'])}, "
            f"label changes {len(report['net_review']['label_changes'])})",
            f"- External BOM consistency: **{report['bom_review']['state']}**",
        ]
    )
    for item in report["component_review"]["unexpected_additions"]:
        lines.append(f"- UNEXPECTED component addition: `{item}`")
    for item in report["component_review"]["unexpected_removals"]:
        lines.append(f"- UNEXPECTED component removal: `{item}`")
    for item in report["component_review"]["missing_additions"]:
        lines.append(f"- MISSING expected component addition: `{item}`")
    for item in report["component_review"]["missing_removals"]:
        lines.append(f"- MISSING expected component removal: `{item}`")
    for kind in (
        "unexpected_additions",
        "unexpected_removals",
        "missing_additions",
        "missing_removals",
    ):
        for net in report["net_review"][kind]:
            lines.append(
                f"- {kind.replace('_', ' ').upper()} net endpoints: "
                f"`{', '.join(net['endpoints'])}`"
            )
    for label in ("missing_refs", "extra_refs", "duplicate_refs"):
        values = report["bom_review"].get(label, [])
        if values:
            lines.append(f"- BOM {label.replace('_', ' ')}: {', '.join(values)}")
    for item in report["bom_review"].get("mismatches", []):
        lines.append(
            f"- BOM mismatch `{item['ref']}.{item['field']}`: "
            f"snapshot `{item['snapshot']}`, BOM `{item['bom']}`"
        )
    lines.extend(
        [
            "",
            "> This prototype checks declared component additions/removals and property "
            "changes, expected net endpoint changes, and optional snapshot-to-BOM consistency. "
            "It does not judge electrical equivalence, validate BOM manufacturer suitability, "
            "or approve an ECO.",
            "",
        ]
    )
    return "\n".join(lines)


def _load_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", required=True, type=Path, help="baseline snapshot/v1 JSON")
    parser.add_argument("--after", required=True, type=Path, help="candidate snapshot/v1 JSON")
    parser.add_argument("--expected", required=True, type=Path, help="version-1 expected changes YAML")
    parser.add_argument("--bom", type=Path, help="optional external BOM CSV/TSV")
    parser.add_argument("--out", required=True, type=Path, help="separate report output directory")
    args = parser.parse_args(argv)

    input_paths = [args.before.resolve(), args.after.resolve(), args.expected.resolve()]
    if args.bom is not None:
        input_paths.append(args.bom.resolve())
    output_dir = args.out.resolve()
    if any(
        output_dir == path.parent
        or path.parent in output_dir.parents
        or output_dir in path.parents
        for path in input_paths
    ):
        parser.error("--out must be outside the input files' parent directories")

    try:
        before = _load_json(args.before)
        after = _load_json(args.after)
        expected_doc = yaml.safe_load(args.expected.read_text(encoding="utf-8")) or {}
        if not isinstance(expected_doc, dict):
            raise ValueError("expected changes YAML must contain a mapping")
        bom_text = args.bom.read_text(encoding="utf-8-sig") if args.bom else None
        report = review_snapshots(before, after, expected_doc, bom_text)
        named_paths = {
            "before": args.before.resolve(),
            "after": args.after.resolve(),
            "expected": args.expected.resolve(),
        }
        if args.bom is not None:
            named_paths["bom"] = args.bom.resolve()
        input_hashes = {label: _sha256(path) for label, path in named_paths.items()}
        report["input_sha256"] = input_hashes
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (output_dir / "report.md").write_text(
            _markdown(report, input_hashes), encoding="utf-8"
        )
    except (OSError, json.JSONDecodeError, yaml.YAMLError, csv.Error, ValueError) as exc:
        print(f"change-review: invalid input: {exc}", file=sys.stderr)
        return 2

    print(f"CHANGE-REVIEW {report['case']} {report['state']} out={output_dir}")
    return 0 if report["state"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
