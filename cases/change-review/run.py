#!/usr/bin/env python3
"""Read-only review of snapshot or live .eprj3 project changes against an ECO expectation and BOM."""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from eir.adapter import AdapterError, resolve_project_index
from eir.diff import diff_snapshots
from eir.errors import EirError
from eir.export import export_bom_live, parse_bom_csv
from eir.snapshot import raw_hash, take_snapshot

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
_RULE_TYPES = {
    "same_field_across_refs",
    "part_match_requires_fields",
}


def _component_map(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(component["ref"]): component
        for component in snapshot.get("components", [])
        if isinstance(component, dict) and component.get("ref")
    }


def _norm_value(val: Any) -> str:
    if isinstance(val, (list, dict)):
        return json.dumps(val, sort_keys=True, ensure_ascii=False)
    return "" if val is None else str(val).strip()


def _fmt_value(val: Any) -> str:
    if isinstance(val, (list, dict)):
        return json.dumps(val, sort_keys=True, ensure_ascii=False)
    return "" if val is None else str(val)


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


_GENERIC_FOOTPRINT_LABELS = {"", "-", "--", "SMD", "THT", "DIP", "插件", "贴片"}
_VALUE_UNIT_RE = re.compile(
    r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([pPnNuUµμmMkKgG]?)\s*(Ω|ohm|OHM|R|r|F|f|H|h)?\s*$"
)
_VALUE_R_NOTATION_RE = re.compile(r"^\s*([0-9]+)([rRkKmM])([0-9]+)\s*$")
_UNIT_SCALES = {
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "µ": 1e-6,
    "μ": 1e-6,
    "m": 1e-3,
    "": 1.0,
    "k": 1e3,
    "M": 1e6,
    "G": 1e9,
}


def _canonical_value(raw: Any) -> tuple[str, float] | None:
    """Parse common R/C/L numeric values into (unit_family, base_value) or None."""
    s = "" if raw is None else str(raw).strip()
    if not s:
        return None
    m_rn = _VALUE_R_NOTATION_RE.match(s)
    if m_rn:
        whole, letter, frac = m_rn.groups()
        val = float(f"{whole}.{frac}")
        scale = 1.0 if letter.upper() == "R" else (1e3 if letter.upper() == "K" else 1e6)
        return ("R", val * scale)
    m = _VALUE_UNIT_RE.match(s)
    if not m:
        return None
    num_s, prefix, unit = m.groups()
    unit = unit or ""
    if prefix == "M":
        scale = _UNIT_SCALES["M"]
    elif prefix == "m":
        scale = _UNIT_SCALES["m"]
    elif prefix.lower() in _UNIT_SCALES:
        scale = _UNIT_SCALES[prefix.lower()]
    else:
        return None
    unit_low = unit.lower()
    if unit_low in ("f",):
        family = "C"
    elif unit_low in ("h",):
        family = "L"
    elif unit_low in ("ω", "ohm", "r") or prefix.lower() in ("k", "m", "g"):
        family = "R"
    else:
        return None
    return (family, float(num_s) * scale)


def _values_match(
    snapshot_val: Any,
    bom_val: Any,
    *,
    normalize: bool = False,
) -> tuple[bool, str | None]:
    """Return (matched, mode) where mode is 'exact', 'value_normalized', or None."""
    s = "" if snapshot_val is None else str(snapshot_val).strip()
    b = "" if bom_val is None else str(bom_val).strip()
    if s == b:
        return True, "exact"
    if not normalize:
        return False, None
    if s.lower() == b.lower():
        return True, "value_normalized"
    cs = _canonical_value(s)
    cb = _canonical_value(b)
    if cs is not None and cb is not None and cs[0] == cb[0]:
        denom = max(abs(cs[1]), abs(cb[1]), 1e-30)
        if abs(cs[1] - cb[1]) / denom <= 1e-9:
            return True, "value_normalized"
    return False, None


def _index_exceptions(exceptions: Any) -> dict[tuple[str, str], dict[str, Any]]:
    if exceptions is None:
        return {}
    if not isinstance(exceptions, list):
        raise ValueError("exceptions must be a list")
    indexed: dict[tuple[str, str], dict[str, Any]] = {}
    for item in exceptions:
        if not isinstance(item, dict):
            raise ValueError("each exception entry must be a mapping")
        ref = str(item.get("ref") or "").strip()
        field = str(item.get("field") or "").strip()
        reason = str(item.get("reason") or "").strip()
        confirmed_by = str(item.get("confirmed_by") or "").strip()
        source = str(item.get("source") or "").strip()
        if not (ref and field and reason and confirmed_by and source):
            raise ValueError(
                "each exception requires non-empty ref, field, reason, confirmed_by, and source"
            )
        indexed[(ref, field)] = {
            "ref": ref,
            "field": field,
            "reason": reason,
            "confirmed_by": confirmed_by,
            "source": source,
            "status": "approved_exception",
        }
    return indexed


def _footprints_match(
    snapshot_val: Any,
    bom_val: Any,
    *,
    normalize: bool = False,
    aliases: dict[str, str] | None = None,
) -> tuple[bool, str | None]:
    """Return (matched, mode) where mode is 'exact', 'alias', 'normalized', or None."""
    s = "" if snapshot_val is None else str(snapshot_val).strip()
    b = "" if bom_val is None else str(bom_val).strip()
    if s == b:
        return True, "exact"
    if not normalize:
        return False, None
    s_up, b_up = s.upper(), b.upper()
    if aliases:
        mapped = aliases.get(s)
        if mapped is None:
            mapped = aliases.get(s_up)
        if mapped is not None and str(mapped).strip().upper() == b_up:
            return True, "alias"
    if s_up in _GENERIC_FOOTPRINT_LABELS or not b_up:
        return False, None
    if s_up == b_up:
        return True, "normalized"
    if re.fullmatch(r"\d{4}", s_up) and re.fullmatch(
        rf"(?:R|C|L|D|FB|LED|F|RN)?[_-]?{re.escape(s_up)}", b_up
    ):
        return True, "normalized"
    if len(s_up) >= 4 and re.match(rf"^{re.escape(s_up)}(?:[-_][A-Z0-9.]+)+$", b_up):
        return True, "normalized"
    return False, None


def _bom_review(
    snapshot: dict[str, Any],
    bom_text: str,
    expected_fields: list[str],
    *,
    normalize_footprint: bool = False,
    footprint_aliases: dict[str, str] | None = None,
    normalize_value: bool = False,
    exceptions: dict[tuple[str, str], dict[str, Any]] | None = None,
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
    normalized_matches: list[dict[str, Any]] = []
    approved_exceptions: list[dict[str, Any]] = []
    evidence_items: list[dict[str, Any]] = []
    exc_map = exceptions or {}
    for ref in sorted(set(components) & set(bom_components)):
        component = components[ref]
        bom_row = bom_components[ref]
        mpn = bom_row.get("manufacturerPart") or component.get("manufacturerPart") or ""
        fp = bom_row.get("footprint") or component.get("footprintName") or component.get("footprint") or ""
        for field in expected_fields:
            snapshot_field = _BOM_FIELDS[field]
            snapshot_value = component.get(snapshot_field)
            if field == "footprint":
                snapshot_value = snapshot_value or component.get("footprint")
            bom_value = bom_row.get(field)
            if field == "footprint":
                matched, mode = _footprints_match(
                    snapshot_value,
                    bom_value,
                    normalize=normalize_footprint,
                    aliases=footprint_aliases,
                )
            elif field == "value":
                matched, mode = _values_match(
                    snapshot_value,
                    bom_value,
                    normalize=normalize_value,
                )
            else:
                s_val = "" if snapshot_value is None else str(snapshot_value).strip()
                b_val = "" if bom_value is None else str(bom_value).strip()
                matched, mode = (s_val == b_val), ("exact" if s_val == b_val else None)

            if matched:
                if mode in ("alias", "normalized", "value_normalized"):
                    normalized_matches.append(
                        {
                            "ref": ref,
                            "field": field,
                            "snapshot": snapshot_value,
                            "bom": bom_value,
                            "match_mode": mode,
                        }
                    )
                evidence_items.append(
                    {
                        "ref": ref,
                        "field": field,
                        "snapshot_value": snapshot_value,
                        "bom_value": bom_value,
                        "mpn": mpn,
                        "footprint": fp,
                        "rule": f"bom_{field}_match",
                        "match_mode": mode,
                        "source": "snapshot+bom",
                        "status": "pass",
                    }
                )
                continue

            exc = exc_map.get((ref, field))
            if exc is not None:
                exc_record = {
                    "ref": ref,
                    "field": field,
                    "snapshot": snapshot_value,
                    "bom": bom_value,
                    "mpn": mpn,
                    "footprint": fp,
                    "reason": exc["reason"],
                    "confirmed_by": exc["confirmed_by"],
                    "source": exc["source"],
                    "status": "approved_exception",
                }
                approved_exceptions.append(exc_record)
                evidence_items.append(
                    {
                        "ref": ref,
                        "field": field,
                        "snapshot_value": snapshot_value,
                        "bom_value": bom_value,
                        "mpn": mpn,
                        "footprint": fp,
                        "rule": f"bom_{field}_match",
                        "source": exc["source"],
                        "confirmed_by": exc["confirmed_by"],
                        "reason": exc["reason"],
                        "status": "approved_exception",
                    }
                )
                continue

            mismatches.append(
                {
                    "ref": ref,
                    "field": field,
                    "snapshot": snapshot_value,
                    "bom": bom_value,
                    "status": "needs_review",
                }
            )
            evidence_items.append(
                {
                    "ref": ref,
                    "field": field,
                    "snapshot_value": snapshot_value,
                    "bom_value": bom_value,
                    "mpn": mpn,
                    "footprint": fp,
                    "rule": f"bom_{field}_match",
                    "source": "snapshot+bom",
                    "status": "needs_review",
                }
            )

    result: dict[str, Any] = {
        "state": "PASS"
        if not (missing_refs or extra_refs or duplicate_refs or mismatches)
        else "FAIL",
        "fields_checked": expected_fields,
        "footprint_mode": "normalized" if normalize_footprint else "exact",
        "value_mode": "normalized" if normalize_value else "exact",
        "missing_refs": missing_refs,
        "extra_refs": extra_refs,
        "duplicate_refs": sorted(set(duplicate_refs)),
        "mismatches": mismatches,
        "evidence_items": evidence_items,
    }
    if normalized_matches:
        result["normalized_matches"] = normalized_matches
    if approved_exceptions:
        result["approved_exceptions"] = approved_exceptions
    return result


def _consistency_review(
    after: dict[str, Any], rules: Any
) -> dict[str, Any]:
    if rules is None or rules == []:
        return {
            "state": "SKIP",
            "reason": "no consistency_rules declared",
            "rules": [],
        }
    if not isinstance(rules, list):
        raise ValueError("consistency_rules must be a list")

    components = _component_map(after)
    seen_ids: set[str] = set()
    evaluated: list[dict[str, Any]] = []

    for rule in rules:
        if not isinstance(rule, dict):
            raise ValueError("each consistency rule must be a mapping")
        rule_id = rule.get("id")
        if not isinstance(rule_id, str) or not rule_id.strip():
            raise ValueError("each consistency rule requires a non-empty string id")
        if rule_id in seen_ids:
            raise ValueError(f"duplicate consistency rule id: {rule_id}")
        seen_ids.add(rule_id)

        rule_type = rule.get("type")
        if rule_type not in _RULE_TYPES:
            raise ValueError(f"unsupported consistency rule type: {rule_type}")
        desc = rule.get("desc")
        if desc is not None and not isinstance(desc, str):
            raise ValueError(f"consistency rule '{rule_id}' desc must be a string")

        if rule_type == "same_field_across_refs":
            refs = rule.get("refs")
            fields = rule.get("fields")
            if (
                not isinstance(refs, list)
                or len(refs) < 2
                or not all(isinstance(r, str) and r.strip() for r in refs)
                or len(set(refs)) != len(refs)
            ):
                raise ValueError(
                    f"rule '{rule_id}' requires refs with at least 2 unique non-empty strings"
                )
            if (
                not isinstance(fields, list)
                or not fields
                or not all(isinstance(f, str) and f in _COMPONENT_FIELDS for f in fields)
            ):
                raise ValueError(
                    f"rule '{rule_id}' requires a non-empty fields list from supported fields"
                )
            missing_refs = [r for r in refs if r not in components]
            present_refs = [r for r in refs if r in components]
            mismatches: list[dict[str, Any]] = []
            for field in fields:
                values_by_ref = {r: components[r].get(field) for r in present_refs}
                distinct = {_norm_value(v) for v in values_by_ref.values()}
                if len(distinct) > 1:
                    mismatches.append({"field": field, "values": values_by_ref})
            state = "PASS" if not missing_refs and not mismatches else "FAIL"
            entry: dict[str, Any] = {
                "id": rule_id,
                "type": rule_type,
                "state": state,
                "refs": refs,
                "fields": fields,
                "missing_refs": missing_refs,
                "mismatches": mismatches,
            }
            if desc is not None:
                entry["desc"] = desc
            evaluated.append(entry)

        elif rule_type == "part_match_requires_fields":
            has_when_ref = "when_ref" in rule
            has_when_any_ref = "when_any_ref" in rule
            if has_when_ref == has_when_any_ref:
                raise ValueError(
                    f"rule '{rule_id}' requires exactly one of when_ref or when_any_ref"
                )
            if has_when_ref:
                when_ref = rule.get("when_ref")
                if not isinstance(when_ref, str) or not when_ref.strip():
                    raise ValueError(f"rule '{rule_id}' when_ref must be a non-empty string")
                trigger_refs = [when_ref]
            else:
                when_any_ref = rule.get("when_any_ref")
                if (
                    not isinstance(when_any_ref, list)
                    or not when_any_ref
                    or not all(isinstance(r, str) and r.strip() for r in when_any_ref)
                ):
                    raise ValueError(
                        f"rule '{rule_id}' when_any_ref must be a non-empty list of strings"
                    )
                trigger_refs = list(when_any_ref)

            when_field = rule.get("when_field")
            if when_field not in _COMPONENT_FIELDS:
                raise ValueError(
                    f"rule '{rule_id}' when_field must be a supported component field"
                )
            if "when_value" not in rule or rule.get("when_value") is None:
                raise ValueError(f"rule '{rule_id}' requires a non-null when_value")
            when_value = rule.get("when_value")
            if isinstance(when_value, (list, dict)):
                raise ValueError(f"rule '{rule_id}' when_value must be a scalar")

            require_list = rule.get("require")
            if not isinstance(require_list, list) or not require_list:
                raise ValueError(f"rule '{rule_id}' requires a non-empty require list")
            validated_reqs: list[dict[str, Any]] = []
            for req in require_list:
                if not isinstance(req, dict):
                    raise ValueError(f"rule '{rule_id}' require entries must be mappings")
                req_ref = req.get("ref")
                req_field = req.get("field")
                if not isinstance(req_ref, str) or not req_ref.strip():
                    raise ValueError(f"rule '{rule_id}' require entry needs a non-empty ref")
                if req_field not in _COMPONENT_FIELDS:
                    raise ValueError(
                        f"rule '{rule_id}' require field must be a supported component field"
                    )
                has_eq = "equals" in req
                has_allowed = "allowed" in req
                if has_eq == has_allowed:
                    raise ValueError(
                        f"rule '{rule_id}' require entry needs exactly one of equals or allowed"
                    )
                if has_allowed:
                    allowed = req.get("allowed")
                    if not isinstance(allowed, list) or not allowed:
                        raise ValueError(
                            f"rule '{rule_id}' require allowed must be a non-empty list"
                        )
                validated_reqs.append(req)

            target_norm = _norm_value(when_value)
            matched_refs = [
                r
                for r in trigger_refs
                if r in components and _norm_value(components[r].get(when_field)) == target_norm
            ]
            if not matched_refs:
                entry = {
                    "id": rule_id,
                    "type": rule_type,
                    "state": "SKIP",
                    "triggered": False,
                    "matched_refs": [],
                    "violations": [],
                }
                if desc is not None:
                    entry["desc"] = desc
                evaluated.append(entry)
                continue

            violations: list[dict[str, Any]] = []
            for req in validated_reqs:
                req_ref = req["ref"]
                req_field = req["field"]
                expected_val = req["equals"] if "equals" in req else req["allowed"]
                if req_ref not in components:
                    violations.append(
                        {
                            "ref": req_ref,
                            "field": req_field,
                            "expected": expected_val,
                            "actual": None,
                            "reason": "missing_ref",
                        }
                    )
                    continue
                actual_val = components[req_ref].get(req_field)
                actual_norm = _norm_value(actual_val)
                if "equals" in req:
                    ok_val = actual_norm == _norm_value(req["equals"])
                else:
                    ok_val = actual_norm in {_norm_value(v) for v in req["allowed"]}
                if not ok_val:
                    violations.append(
                        {
                            "ref": req_ref,
                            "field": req_field,
                            "expected": expected_val,
                            "actual": actual_val,
                            "reason": "value_mismatch",
                        }
                    )
            entry = {
                "id": rule_id,
                "type": rule_type,
                "state": "PASS" if not violations else "FAIL",
                "triggered": True,
                "matched_refs": matched_refs,
                "violations": violations,
            }
            if desc is not None:
                entry["desc"] = desc
            evaluated.append(entry)

    states = [r["state"] for r in evaluated]
    if "FAIL" in states:
        overall = "FAIL"
    elif "PASS" in states:
        overall = "PASS"
    else:
        overall = "SKIP"
    return {"state": overall, "rules": evaluated}


def review_snapshots(
    before: dict[str, Any],
    after: dict[str, Any],
    expected: dict[str, Any],
    bom_text: str | None = None,
    *,
    normalize_footprint: bool = False,
    footprint_aliases: dict[str, str] | None = None,
    normalize_value: bool = False,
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
        if not any(_net_matches(expected_net, net) for expected_net in expected_net_additions)
    ]
    unexpected_net_removals = [
        net
        for net in object_diff["nets"]["removed"]
        if not any(_net_matches(expected_net, net) for expected_net in expected_net_removals)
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
        effective_norm = normalize_footprint or (
            str(expected.get("bom_footprint_mode", "")).strip().lower() == "normalized"
        )
        effective_value_norm = normalize_value or (
            str(expected.get("bom_value_mode", "")).strip().lower() == "normalized"
        )
        effective_aliases: dict[str, str] = {}
        yaml_aliases = expected.get("bom_footprint_aliases")
        if isinstance(yaml_aliases, dict):
            effective_aliases.update({str(k): str(v) for k, v in yaml_aliases.items()})
        if footprint_aliases:
            effective_aliases.update({str(k): str(v) for k, v in footprint_aliases.items()})
        exc_map = _index_exceptions(expected.get("exceptions"))
        bom_result = _bom_review(
            after,
            bom_text,
            bom_fields,
            normalize_footprint=effective_norm,
            footprint_aliases=effective_aliases or None,
            normalize_value=effective_value_norm,
            exceptions=exc_map or None,
        )

    consistency_result = _consistency_review(after, expected.get("consistency_rules"))
    consistency_failures = sum(
        1 for rule in consistency_result["rules"] if rule["state"] == "FAIL"
    )

    component_scope_ok = not (
        missing_expected
        or unexpected_actual
        or unexpected_component_additions
        or unexpected_component_removals
        or missing_component_additions
        or missing_component_removals
    )
    ok = (
        component_scope_ok
        and net_scope_ok
        and bom_result["state"] in ("PASS", "SKIP")
        and consistency_result["state"] in ("PASS", "SKIP")
    )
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
            "consistency": consistency_result["state"],
            "consistency_failures": consistency_failures,
        },
        "component_review": {
            "state": "PASS" if component_scope_ok else "FAIL",
            "expected": expected_changes,
            "actual": actual_changes,
            "added": actual_additions,
            "removed": actual_removals,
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
        "consistency_review": consistency_result,
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _project_root(path: Path) -> Path:
    return resolve_project_index(path).parent


def _capture_live_project(
    project_path: Path, *, exe: str | None
) -> tuple[dict[str, Any], Path, str]:
    root = _project_root(project_path)
    before_raw = raw_hash(root)
    snap = take_snapshot(project_path, exe=exe)
    after_raw = raw_hash(root)
    if before_raw != after_raw:
        raise ValueError("live project modified during read-only snapshot")
    return snap, root, after_raw


def _capture_live_bom(
    project_path: Path, project_root: Path, *, exe: str | None
) -> str:
    before_raw = raw_hash(project_root)
    live = export_bom_live(project_path, exe=exe)
    after_raw = raw_hash(project_root)
    if before_raw != after_raw:
        raise ValueError("live project modified during read-only BOM export")
    return str(live["text"])


def _markdown(report: dict[str, Any], inputs: dict[str, str]) -> str:
    lines = [
        f"# ECO review: {report['case']}",
        "",
        f"- Result: **{report['state']}**",
        f"- Provenance: {report['provenance']}",
        "- Input handling: read-only; reports are written only to the selected output directory.",
    ]
    sources = report.get("input_sources")
    if isinstance(sources, dict):
        lines.append(
            f"- Input sources: before=`{sources.get('before')}`, "
            f"after=`{sources.get('after')}`, bom=`{sources.get('bom')}`"
        )
    if report.get("zero_write_verified") is True:
        lines.append("- Zero-write verification: **PASS** (live project raw hash unchanged)")
    timings = report.get("timings_ms")
    if isinstance(timings, dict) and "total" in timings:
        lines.append(f"- End-to-end duration: {timings['total']} ms")
    lines.extend(["", "## Inputs", ""])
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
            f"- BOM consistency: **{report['bom_review']['state']}**",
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
    consistency = report.get("consistency_review") or {}
    if consistency.get("rules"):
        lines.extend(
            [
                "",
                "## Consistency rules",
                "",
                f"- Overall consistency: **{consistency['state']}**",
            ]
        )
        for rule in consistency["rules"]:
            desc_part = f" — {rule['desc']}" if rule.get("desc") else ""
            lines.append(f"- `{rule['id']}` ({rule['type']}): **{rule['state']}**{desc_part}")
            for ref in rule.get("missing_refs", []):
                lines.append(f"  - MISSING ref: `{ref}`")
            for mm in rule.get("mismatches", []):
                formatted = ", ".join(f"{r}={v!r}" for r, v in mm["values"].items())
                lines.append(f"  - MISMATCH `{mm['field']}`: {formatted}")
            for viol in rule.get("violations", []):
                lines.append(
                    f"  - VIOLATION `{viol['ref']}.{viol['field']}` "
                    f"({viol['reason']}): expected `{viol['expected']}`, actual `{viol['actual']}`"
                )
    lines.extend(
        [
            "",
            "> This prototype checks declared component additions/removals and property "
            "changes, expected net endpoint changes, optional snapshot-to-BOM consistency, "
            "and optional explicit consistency rules. It does not judge electrical equivalence, "
            "validate BOM manufacturer suitability, or approve an ECO.",
            "",
        ]
    )
    return "\n".join(lines)


def _diff_csv(report: dict[str, Any]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        ["category", "status", "target", "field", "expected_or_before", "actual_or_after", "detail"]
    )

    comp = report["component_review"]
    missing_keys = {_change_key(item) for item in comp["missing_expected"]}
    unexpected_keys = {_change_key(item) for item in comp["unexpected_actual"]}
    for item in comp["actual"]:
        status = "UNEXPECTED" if _change_key(item) in unexpected_keys else "EXPECTED_MATCH"
        writer.writerow(
            [
                "component_change",
                status,
                item["ref"],
                item["field"],
                _fmt_value(item["from"]),
                _fmt_value(item["to"]),
                "",
            ]
        )
    for item in comp["missing_expected"]:
        if _change_key(item) in missing_keys:
            writer.writerow(
                [
                    "component_change",
                    "MISSING",
                    item["ref"],
                    item["field"],
                    _fmt_value(item["from"]),
                    _fmt_value(item["to"]),
                    "expected change not observed",
                ]
            )

    unexpected_adds = set(comp["unexpected_additions"])
    missing_adds = set(comp["missing_additions"])
    unexpected_rems = set(comp["unexpected_removals"])
    missing_rems = set(comp["missing_removals"])
    for ref in sorted(comp.get("added", [])):
        status = "UNEXPECTED" if ref in unexpected_adds else "EXPECTED_MATCH"
        writer.writerow(["component_addition", status, ref, "", "added" if status == "EXPECTED_MATCH" else "", "added", ""])
    for ref in sorted(missing_adds):
        writer.writerow(["component_addition", "MISSING", ref, "", "added", "", "expected addition not observed"])
    for ref in sorted(comp.get("removed", [])):
        status = "UNEXPECTED" if ref in unexpected_rems else "EXPECTED_MATCH"
        writer.writerow(["component_removal", status, ref, "", "removed" if status == "EXPECTED_MATCH" else "", "removed", ""])
    for ref in sorted(missing_rems):
        writer.writerow(["component_removal", "MISSING", ref, "", "removed", "", "expected removal not observed"])

    net = report["net_review"]
    for item in net["unexpected_additions"]:
        writer.writerow(
            ["net_change", "UNEXPECTED_ADD", ",".join(item["endpoints"]), "", "", item.get("label") or "", ""]
        )
    for item in net["unexpected_removals"]:
        writer.writerow(
            ["net_change", "UNEXPECTED_REMOVE", ",".join(item["endpoints"]), "", item.get("label") or "", "", ""]
        )
    for item in net["missing_additions"]:
        writer.writerow(
            ["net_change", "MISSING_ADD", ",".join(item["endpoints"]), "", item.get("label") or "", "", ""]
        )
    for item in net["missing_removals"]:
        writer.writerow(
            ["net_change", "MISSING_REMOVE", ",".join(item["endpoints"]), "", item.get("label") or "", "", ""]
        )
    for item in net["label_changes"]:
        writer.writerow(
            [
                "net_change",
                "LABEL_CHANGE",
                item.get("identity") or "",
                "labels",
                _fmt_value(item.get("before")),
                _fmt_value(item.get("after")),
                "display-only net label change",
            ]
        )

    bom = report["bom_review"]
    for item in bom.get("mismatches", []):
        writer.writerow(
            [
                "bom",
                "MISMATCH",
                item["ref"],
                item["field"],
                _fmt_value(item["snapshot"]),
                _fmt_value(item["bom"]),
                "snapshot vs BOM mismatch",
            ]
        )
    for ref in bom.get("missing_refs", []):
        writer.writerow(["bom", "MISSING_REF", ref, "", "in_snapshot", "", "missing in BOM"])
    for ref in bom.get("extra_refs", []):
        writer.writerow(["bom", "EXTRA_REF", ref, "", "", "in_bom", "extra in BOM"])
    for ref in bom.get("duplicate_refs", []):
        writer.writerow(["bom", "DUPLICATE_REF", ref, "", "", "duplicate", "duplicate ref in BOM"])

    consistency = report.get("consistency_review") or {}
    for rule in consistency.get("rules", []):
        if rule["state"] != "FAIL":
            continue
        rid = rule["id"]
        for ref in rule.get("missing_refs", []):
            writer.writerow(["consistency", "FAIL", ref, "", "present", "missing", f"rule={rid} missing_ref"])
        for mm in rule.get("mismatches", []):
            writer.writerow(
                [
                    "consistency",
                    "FAIL",
                    ",".join(rule.get("refs", [])),
                    mm["field"],
                    "equal_across_refs",
                    json.dumps(mm["values"], ensure_ascii=False, sort_keys=True),
                    f"rule={rid} mismatch",
                ]
            )
        for viol in rule.get("violations", []):
            writer.writerow(
                [
                    "consistency",
                    "FAIL",
                    viol["ref"],
                    viol["field"],
                    _fmt_value(viol["expected"]),
                    _fmt_value(viol["actual"]),
                    f"rule={rid} {viol['reason']}",
                ]
            )

    return buffer.getvalue()


def _html(report: dict[str, Any], inputs: dict[str, str]) -> str:
    esc = html.escape
    state = report["state"]
    badge_class = "pass" if state == "PASS" else "fail"
    summary = report["summary"]
    sources = report.get("input_sources") or {}
    timings = report.get("timings_ms") or {}
    zero_write = report.get("zero_write_verified")

    input_rows = "\n".join(
        f"<tr><td><code>{esc(label)}</code></td><td><code>{esc(digest)}</code></td></tr>"
        for label, digest in inputs.items()
    )

    comp = report["component_review"]
    missing_keys = {_change_key(item) for item in comp["missing_expected"]}
    unexpected_keys = {_change_key(item) for item in comp["unexpected_actual"]}
    comp_rows_list: list[str] = []
    for item in comp["actual"]:
        st = "UNEXPECTED" if _change_key(item) in unexpected_keys else "MATCH"
        cls = "fail" if st == "UNEXPECTED" else "pass"
        comp_rows_list.append(
            f"<tr><td><span class='tag {cls}'>{esc(st)}</span></td>"
            f"<td><code>{esc(str(item['ref']))}</code></td>"
            f"<td><code>{esc(str(item['field']))}</code></td>"
            f"<td>{esc(_fmt_value(item['from']))}</td>"
            f"<td>{esc(_fmt_value(item['to']))}</td></tr>"
        )
    for item in comp["missing_expected"]:
        if _change_key(item) in missing_keys:
            comp_rows_list.append(
                f"<tr><td><span class='tag fail'>MISSING</span></td>"
                f"<td><code>{esc(str(item['ref']))}</code></td>"
                f"<td><code>{esc(str(item['field']))}</code></td>"
                f"<td>{esc(_fmt_value(item['from']))}</td>"
                f"<td>{esc(_fmt_value(item['to']))}</td></tr>"
            )
    for ref in comp["unexpected_additions"]:
        comp_rows_list.append(
            f"<tr><td><span class='tag fail'>UNEXPECTED ADD</span></td>"
            f"<td><code>{esc(ref)}</code></td><td>-</td><td>-</td><td>added</td></tr>"
        )
    for ref in comp["missing_additions"]:
        comp_rows_list.append(
            f"<tr><td><span class='tag fail'>MISSING ADD</span></td>"
            f"<td><code>{esc(ref)}</code></td><td>-</td><td>added</td><td>-</td></tr>"
        )
    for ref in comp["unexpected_removals"]:
        comp_rows_list.append(
            f"<tr><td><span class='tag fail'>UNEXPECTED REMOVE</span></td>"
            f"<td><code>{esc(ref)}</code></td><td>-</td><td>-</td><td>removed</td></tr>"
        )
    for ref in comp["missing_removals"]:
        comp_rows_list.append(
            f"<tr><td><span class='tag fail'>MISSING REMOVE</span></td>"
            f"<td><code>{esc(ref)}</code></td><td>-</td><td>removed</td><td>-</td></tr>"
        )
    comp_rows = "\n".join(comp_rows_list) or "<tr><td colspan='5'>No component changes.</td></tr>"

    bom = report["bom_review"]
    bom_rows_list: list[str] = []
    for item in bom.get("mismatches", []):
        bom_rows_list.append(
            f"<tr><td><span class='tag fail'>MISMATCH</span></td>"
            f"<td><code>{esc(str(item['ref']))}</code></td>"
            f"<td><code>{esc(str(item['field']))}</code></td>"
            f"<td>{esc(_fmt_value(item['snapshot']))}</td>"
            f"<td>{esc(_fmt_value(item['bom']))}</td></tr>"
        )
    for label, status in (
        ("missing_refs", "MISSING_REF"),
        ("extra_refs", "EXTRA_REF"),
        ("duplicate_refs", "DUPLICATE_REF"),
    ):
        for ref in bom.get(label, []):
            bom_rows_list.append(
                f"<tr><td><span class='tag fail'>{status}</span></td>"
                f"<td><code>{esc(str(ref))}</code></td><td>-</td><td>-</td><td>-</td></tr>"
            )
    bom_rows = "\n".join(bom_rows_list) or f"<tr><td colspan='5'>BOM state: {esc(bom['state'])}</td></tr>"

    consistency = report.get("consistency_review") or {}
    cons_rows_list: list[str] = []
    for rule in consistency.get("rules", []):
        rstate = rule["state"]
        rcls = "pass" if rstate == "PASS" else ("fail" if rstate == "FAIL" else "skip")
        details: list[str] = []
        if rule.get("desc"):
            details.append(rule["desc"])
        if rule.get("missing_refs"):
            details.append("missing refs: " + ", ".join(rule["missing_refs"]))
        for mm in rule.get("mismatches", []):
            details.append(
                f"mismatch {mm['field']}: "
                + ", ".join(f"{r}={v}" for r, v in mm["values"].items())
            )
        for viol in rule.get("violations", []):
            details.append(
                f"violation {viol['ref']}.{viol['field']} ({viol['reason']}): "
                f"expected {_fmt_value(viol['expected'])}, actual {_fmt_value(viol['actual'])}"
            )
        cons_rows_list.append(
            f"<tr><td><code>{esc(rule['id'])}</code></td>"
            f"<td><code>{esc(rule['type'])}</code></td>"
            f"<td><span class='tag {rcls}'>{esc(rstate)}</span></td>"
            f"<td>{esc('; '.join(details) if details else '-')}</td></tr>"
        )
    cons_rows = "\n".join(cons_rows_list) or "<tr><td colspan='4'>No consistency rules declared.</td></tr>"

    timing_html = ""
    if timings:
        t_items = "".join(
            f"<tr><td><code>{esc(str(k))}</code></td><td>{esc(str(v))} ms</td></tr>"
            for k, v in timings.items()
        )
        timing_html = f"<section><h2>Timings</h2><table><thead><tr><th>Stage</th><th>Duration</th></tr></thead><tbody>{t_items}</tbody></table></section>"

    zero_write_banner = ""
    if zero_write is True:
        zero_write_banner = "<div class='banner pass-bg'>Read-only zero-write check: <strong>PASS</strong> (live project raw hash unchanged)</div>"
    elif sources:
        zero_write_banner = "<div class='banner'>Read-only file review (no live project opened)</div>"

    source_line = ""
    if sources:
        source_line = (
            f"<p class='meta'>Sources: before=<code>{esc(str(sources.get('before')))}</code> · "
            f"after=<code>{esc(str(sources.get('after')))}</code> · "
            f"bom=<code>{esc(str(sources.get('bom')))}</code></p>"
        )

    net = report["net_review"]
    net_summary = (
        f"<p>Network scope: <span class='tag {'pass' if net['state'] == 'PASS' else 'fail'}'>"
        f"{esc(net['state'])}</span> — added {len(net['added'])}, removed {len(net['removed'])}, "
        f"label changes {len(net['label_changes'])}, unexpected add {len(net['unexpected_additions'])}, "
        f"unexpected remove {len(net['unexpected_removals'])}, missing add {len(net['missing_additions'])}, "
        f"missing remove {len(net['missing_removals'])}.</p>"
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>ECO Review — {esc(str(report['case']))}</title>
<style>
  body {{ font-family: system-ui, -apple-system, Segoe UI, sans-serif; color: #1f2937; margin: 24px auto; max-width: 980px; padding: 0 16px; line-height: 1.45; }}
  h1 {{ margin: 0 0 8px 0; font-size: 24px; }}
  h2 {{ font-size: 16px; margin: 22px 0 8px 0; border-bottom: 1px solid #e5e7eb; padding-bottom: 4px; }}
  .meta {{ color: #4b5563; font-size: 13px; margin: 4px 0; }}
  .banner {{ padding: 8px 12px; border-radius: 6px; background: #f3f4f6; margin: 12px 0; font-size: 13px; }}
  .pass-bg {{ background: #ecfdf5; color: #065f46; border: 1px solid #a7f3d0; }}
  .tag {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; }}
  .pass {{ background: #dcfce7; color: #166534; }}
  .fail {{ background: #fee2e2; color: #991b1b; }}
  .skip {{ background: #e5e7eb; color: #374151; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px; margin: 14px 0; }}
  .kpi {{ border: 1px solid #e5e7eb; border-radius: 8px; padding: 10px; background: #fafafa; }}
  .kpi .label {{ font-size: 11px; color: #6b7280; text-transform: uppercase; }}
  .kpi .value {{ font-size: 18px; font-weight: 700; margin-top: 2px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 6px; }}
  th, td {{ border: 1px solid #e5e7eb; padding: 6px 8px; text-align: left; vertical-align: top; }}
  th {{ background: #f9fafb; font-weight: 600; }}
  code {{ font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 12px; }}
  footer {{ margin-top: 24px; padding-top: 10px; border-top: 1px solid #e5e7eb; font-size: 12px; color: #6b7280; }}
  @media print {{ body {{ margin: 0; max-width: none; }} .kpi {{ break-inside: avoid; }} table {{ break-inside: auto; }} tr {{ break-inside: avoid; }} }}
</style>
</head>
<body>
<header>
  <h1>ECO Review: {esc(str(report['case']))} <span class="tag {badge_class}">{esc(state)}</span></h1>
  <p class="meta">Provenance: {esc(str(report['provenance']))} · Schema: <code>{esc(str(report['schema']))}</code></p>
  {source_line}
  {zero_write_banner}
</header>
<section class="kpis">
  <div class="kpi"><div class="label">Component Changes</div><div class="value">{summary['actual_component_changes']} / {summary['expected_component_changes']}</div></div>
  <div class="kpi"><div class="label">Missing / Unexpected</div><div class="value">{summary['missing_expected']} / {summary['unexpected_actual']}</div></div>
  <div class="kpi"><div class="label">Network Scope</div><div class="value">{esc(net['state'])}</div></div>
  <div class="kpi"><div class="label">BOM Consistency</div><div class="value">{esc(summary['bom'])}</div></div>
  <div class="kpi"><div class="label">Consistency Rules</div><div class="value">{esc(summary['consistency'])} ({summary['consistency_failures']} fail)</div></div>
</section>
<section>
  <h2>Inputs (SHA-256)</h2>
  <table><thead><tr><th>Input</th><th>SHA-256</th></tr></thead><tbody>{input_rows}</tbody></table>
</section>
<section>
  <h2>Component Changes</h2>
  <table><thead><tr><th>Status</th><th>Ref</th><th>Field</th><th>Before / Expected</th><th>After / Expected</th></tr></thead><tbody>{comp_rows}</tbody></table>
</section>
<section>
  <h2>Network Scope</h2>
  {net_summary}
</section>
<section>
  <h2>BOM Consistency</h2>
  <table><thead><tr><th>Status</th><th>Ref</th><th>Field</th><th>Snapshot</th><th>BOM</th></tr></thead><tbody>{bom_rows}</tbody></table>
</section>
<section>
  <h2>Consistency Rules</h2>
  <table><thead><tr><th>Rule ID</th><th>Type</th><th>State</th><th>Details</th></tr></thead><tbody>{cons_rows}</tbody></table>
</section>
{timing_html}
<footer>
  This experimental read-only prototype checks declared component additions/removals and property changes, expected net endpoint changes, optional snapshot-to-BOM consistency, and optional explicit consistency rules. It does not judge electrical equivalence, validate manufacturer suitability, or approve an ECO.
</footer>
</body>
</html>
"""


def _load_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return value


def _protected_dir_for_project(path: Path) -> Path:
    resolved = path.resolve()
    if resolved.suffix.lower() == ".eprj3" and resolved.exists() and resolved.is_file():
        return resolved.parent
    return resolved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, help="baseline snapshot/v1 JSON")
    parser.add_argument("--before-project", type=Path, help="baseline local .eprj3 project or dir")
    parser.add_argument("--after", type=Path, help="candidate snapshot/v1 JSON")
    parser.add_argument("--after-project", type=Path, help="candidate local .eprj3 project or dir")
    parser.add_argument("--expected", required=True, type=Path, help="version-1 expected changes YAML")
    parser.add_argument("--bom", type=Path, help="optional external BOM CSV/TSV")
    parser.add_argument("--auto-bom", action="store_true", help="export BOM live from --after-project")
    parser.add_argument(
        "--normalize-footprint",
        action="store_true",
        help="allow conservative EasyEDA short-label to BOM package-name matching (logged transparently)",
    )
    parser.add_argument(
        "--footprint-aliases",
        type=Path,
        help="optional YAML/JSON mapping of snapshot footprintName -> BOM footprint name (implies --normalize-footprint)",
    )
    parser.add_argument(
        "--normalize-value",
        action="store_true",
        help="allow deterministic R/C/L unit normalization (e.g. 100nF == 0.1uF, 1k == 1kΩ)",
    )
    parser.add_argument("--exe", default=None, help="optional path to lceda-pro executable")
    parser.add_argument("--out", required=True, type=Path, help="separate report output directory")
    args = parser.parse_args(argv)

    if (args.before is None) == (args.before_project is None):
        parser.error("provide exactly one of --before or --before-project")
    if (args.after is None) == (args.after_project is None):
        parser.error("provide exactly one of --after or --after-project")
    if args.bom is not None and args.auto_bom:
        parser.error("--bom and --auto-bom are mutually exclusive")
    if args.auto_bom and args.after_project is None:
        parser.error("--auto-bom requires --after-project")

    protected_dirs = [args.expected.resolve().parent]
    if args.before is not None:
        protected_dirs.append(args.before.resolve().parent)
    if args.after is not None:
        protected_dirs.append(args.after.resolve().parent)
    if args.bom is not None:
        protected_dirs.append(args.bom.resolve().parent)
    if args.before_project is not None:
        protected_dirs.append(_protected_dir_for_project(args.before_project))
    if args.after_project is not None:
        protected_dirs.append(_protected_dir_for_project(args.after_project))

    output_dir = args.out.resolve()
    if any(
        output_dir == d or d in output_dir.parents or output_dir in d.parents
        for d in protected_dirs
    ):
        parser.error("--out must be outside all input and project directories")

    t_start = time.perf_counter()
    timings_ms: dict[str, float] = {
        "before_capture": 0.0,
        "after_capture": 0.0,
        "bom_capture": 0.0,
        "review": 0.0,
        "report_write": 0.0,
        "total": 0.0,
    }
    project_raw_hashes: dict[str, str] = {}
    used_live = False

    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        named_paths: dict[str, Path] = {"expected": args.expected.resolve()}

        t0 = time.perf_counter()
        if args.before_project is not None:
            used_live = True
            before, _before_root, before_raw = _capture_live_project(
                args.before_project, exe=args.exe
            )
            project_raw_hashes["before"] = before_raw
            before_out = output_dir / "before.snapshot.json"
            before_out.write_text(
                json.dumps(before, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            named_paths["before"] = before_out
            before_source = "live_project"
        else:
            before = _load_json(args.before)
            named_paths["before"] = args.before.resolve()
            before_source = "snapshot_file"
        timings_ms["before_capture"] = round((time.perf_counter() - t0) * 1000.0, 1)

        t0 = time.perf_counter()
        after_root: Path | None = None
        if args.after_project is not None:
            used_live = True
            after, after_root, after_raw = _capture_live_project(
                args.after_project, exe=args.exe
            )
            project_raw_hashes["after"] = after_raw
            after_out = output_dir / "after.snapshot.json"
            after_out.write_text(
                json.dumps(after, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            named_paths["after"] = after_out
            after_source = "live_project"
        else:
            after = _load_json(args.after)
            named_paths["after"] = args.after.resolve()
            after_source = "snapshot_file"
        timings_ms["after_capture"] = round((time.perf_counter() - t0) * 1000.0, 1)

        t0 = time.perf_counter()
        if args.auto_bom:
            assert after_root is not None
            bom_text = _capture_live_bom(args.after_project, after_root, exe=args.exe)
            bom_out = output_dir / "bom.csv"
            bom_out.write_text(bom_text, encoding="utf-8")
            named_paths["bom"] = bom_out
            bom_source = "live_project_bom"
        elif args.bom is not None:
            bom_text = args.bom.read_text(encoding="utf-8-sig")
            named_paths["bom"] = args.bom.resolve()
            bom_source = "external_bom"
        else:
            bom_text = None
            bom_source = "none"
        timings_ms["bom_capture"] = round((time.perf_counter() - t0) * 1000.0, 1)

        expected_doc = yaml.safe_load(args.expected.read_text(encoding="utf-8")) or {}
        if not isinstance(expected_doc, dict):
            raise ValueError("expected changes YAML must contain a mapping")

        aliases: dict[str, str] | None = None
        if args.footprint_aliases is not None:
            raw_aliases = yaml.safe_load(args.footprint_aliases.read_text(encoding="utf-8")) or {}
            if not isinstance(raw_aliases, dict):
                raise ValueError("--footprint-aliases must contain a mapping")
            aliases = {str(k): str(v) for k, v in raw_aliases.items()}

        t0 = time.perf_counter()
        report = review_snapshots(
            before,
            after,
            expected_doc,
            bom_text,
            normalize_footprint=bool(args.normalize_footprint or aliases),
            footprint_aliases=aliases,
            normalize_value=bool(args.normalize_value),
        )
        timings_ms["review"] = round((time.perf_counter() - t0) * 1000.0, 1)

        input_hashes = {label: _sha256(path) for label, path in named_paths.items()}
        report["input_sha256"] = input_hashes
        report["input_sources"] = {
            "before": before_source,
            "after": after_source,
            "bom": bom_source,
        }
        report["zero_write_verified"] = True if used_live else None
        if project_raw_hashes:
            report["project_raw_hashes"] = project_raw_hashes
        report["timings_ms"] = timings_ms

        t0 = time.perf_counter()
        timings_ms["total"] = round((t0 - t_start) * 1000.0, 1)
        (output_dir / "report.md").write_text(
            _markdown(report, input_hashes), encoding="utf-8"
        )
        (output_dir / "report.html").write_text(
            _html(report, input_hashes), encoding="utf-8"
        )
        (output_dir / "diff.csv").write_text(
            _diff_csv(report), encoding="utf-8-sig"
        )
        timings_ms["report_write"] = round((time.perf_counter() - t0) * 1000.0, 1)
        timings_ms["total"] = round((time.perf_counter() - t_start) * 1000.0, 1)
        (output_dir / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    except (
        OSError,
        json.JSONDecodeError,
        yaml.YAMLError,
        csv.Error,
        ValueError,
        AdapterError,
        EirError,
    ) as exc:
        print(f"change-review: invalid input: {exc}", file=sys.stderr)
        return 2

    print(f"CHANGE-REVIEW {report['case']} {report['state']} out={output_dir}")
    return 0 if report["state"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
