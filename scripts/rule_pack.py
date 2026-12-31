#!/usr/bin/env python3
"""Delta rule pack: load, validate and evaluate declarative YAML rule packs.

A rule pack is a declarative layer on top of real audit artifacts
(`audit_summary.json` with schema `cloud-readonly-audit/v1`). It never
writes to a project and never invents checks that the audit script does
not already produce.

Usage:
  python scripts/rule_pack.py validate [--rules PATH]
  python scripts/rule_pack.py evaluate --summary <audit_summary.json> [--rules PATH] [--out FILE]

Rule predicate (all deterministic, no code execution):
  check.field      top-level key or dotted path in audit_summary.json
  check.aggregate  value | count   (count = len(list/tuple))
  check.op         eq | ne | gt | ge | lt | le
  check.value      expected value
  check.require_present  if false, a missing field is ignored (not_applicable)

Rule level:
  gate    red line; a failed gate makes the evaluation overall not ok
  review  engineering review candidate; a hit is reported as `findings`
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RULES = ROOT / "templates" / "rules" / "official"

PACK_SCHEMA = "delta-rule-pack/v1"
EVAL_SCHEMA = "rule-evaluation/v1"
SEVERITIES = {"error", "warning", "info"}
LEVELS = {"gate", "review"}
AGGREGATES = {"value", "count"}
OPS = {"eq", "ne", "gt", "ge", "lt", "le"}
REQUIRED_RULE_KEYS = ("id", "title", "level", "severity", "check", "message")


def _rule_files(path: Path) -> list[Path]:
    if path.is_dir():
        return sorted([*path.glob("*.yaml"), *path.glob("*.yml")])
    return [path]


def validate_pack(data: Any, source: str = "<memory>") -> list[str]:
    """Return a list of validation error strings (empty = valid)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return [f"{source}: top level must be a mapping"]
    for key in ("schema", "id", "version", "title", "rules"):
        if key not in data:
            errors.append(f"{source}: missing top-level key '{key}'")
    if data.get("schema") != PACK_SCHEMA:
        errors.append(f"{source}: schema must be '{PACK_SCHEMA}'")
    rules = data.get("rules")
    if not isinstance(rules, list) or not rules:
        errors.append(f"{source}: 'rules' must be a non-empty list")
        return errors
    seen: set[str] = set()
    for idx, rule in enumerate(rules):
        where = f"{source}: rules[{idx}]"
        if not isinstance(rule, dict):
            errors.append(f"{where}: must be a mapping")
            continue
        rid = rule.get("id")
        if not isinstance(rid, str) or not rid.strip():
            errors.append(f"{where}: missing string 'id'")
        elif rid in seen:
            errors.append(f"{where}: duplicate rule id '{rid}'")
        else:
            seen.add(rid)
        for key in REQUIRED_RULE_KEYS:
            if key not in rule:
                errors.append(f"{where}: missing '{key}'")
        if rule.get("level") not in LEVELS:
            errors.append(f"{where}: level must be one of {sorted(LEVELS)}")
        if rule.get("severity") not in SEVERITIES:
            errors.append(f"{where}: severity must be one of {sorted(SEVERITIES)}")
        check = rule.get("check")
        if not isinstance(check, dict):
            errors.append(f"{where}: 'check' must be a mapping")
            continue
        if not isinstance(check.get("field"), str) or not check["field"]:
            errors.append(f"{where}: check.field must be a non-empty string")
        if check.get("aggregate", "value") not in AGGREGATES:
            errors.append(f"{where}: check.aggregate must be one of {sorted(AGGREGATES)}")
        if check.get("op") not in OPS:
            errors.append(f"{where}: check.op must be one of {sorted(OPS)}")
        if "value" not in check:
            errors.append(f"{where}: check.value is required")
        if "require_present" in check and not isinstance(check["require_present"], bool):
            errors.append(f"{where}: check.require_present must be boolean")
    return errors


def load_packs(rules_path: Path) -> tuple[list[dict[str, Any]], list[str], list[Path]]:
    """Load and validate one pack file or a directory of pack files."""
    packs: list[dict[str, Any]] = []
    errors: list[str] = []
    files = _rule_files(rules_path)
    if not files:
        return [], [f"{rules_path}: no rule pack (*.yaml/*.yml) found"], []
    seen_ids: dict[str, str] = {}
    for file in files:
        try:
            data = yaml.safe_load(file.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - report parse failure as validation error
            errors.append(f"{file}: YAML parse error: {exc}")
            continue
        file_errors = validate_pack(data, str(file))
        if file_errors:
            errors.extend(file_errors)
            continue
        for rule in data["rules"]:
            rid = rule["id"]
            if rid in seen_ids:
                errors.append(f"{file}: duplicate rule id '{rid}' also defined in {seen_ids[rid]}")
            else:
                seen_ids[rid] = str(file)
        packs.append(data)
    return packs, errors, files


def _resolve_field(summary: dict[str, Any], field: str) -> tuple[bool, Any]:
    if field in summary:
        return True, summary[field]
    cur: Any = summary
    for part in field.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False, None
    return True, cur


def _compare(op: str, observed: Any, expected: Any) -> bool:
    if isinstance(expected, bool):
        # bool must compare by identity; do not let True == 1 pass silently
        if not isinstance(observed, bool):
            return False
        eq = observed is expected
        return eq if op == "eq" else (not eq) if op == "ne" else False
    if op == "eq":
        return observed == expected
    if op == "ne":
        return observed != expected
    if not isinstance(observed, (int, float)) or isinstance(observed, bool):
        return False
    if op == "gt":
        return observed > expected
    if op == "ge":
        return observed >= expected
    if op == "lt":
        return observed < expected
    if op == "le":
        return observed <= expected
    return False


def evaluate_rule(rule: dict[str, Any], summary: dict[str, Any]) -> dict[str, Any]:
    check = rule["check"]
    present, raw = _resolve_field(summary, check["field"])
    aggregate = check.get("aggregate", "value")
    observed: Any = None
    if present:
        if aggregate == "count":
            observed = len(raw) if isinstance(raw, (list, tuple)) else None
        else:
            observed = raw
    if observed is None:
        status = "not_applicable"
    else:
        passed = _compare(check["op"], observed, check["value"])
        status = "pass" if passed else ("gate_failed" if rule["level"] == "gate" else "findings")
    expected = f"{aggregate}({check['field']}) {check['op']} {check['value']}"
    return {
        "id": rule["id"],
        "title": rule["title"],
        "level": rule["level"],
        "severity": rule["severity"],
        "status": status,
        "observed": observed,
        "expected": expected,
        "message": rule["message"],
        "remediation": rule.get("remediation"),
        "evidence": rule.get("evidence", []),
        "tags": rule.get("tags", []),
    }


def evaluate(summary: dict[str, Any], packs: list[dict[str, Any]]) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    for pack in packs:
        for rule in pack["rules"]:
            results.append(evaluate_rule(rule, summary))
    counts = {
        "rulesTotal": len(results),
        "pass": sum(1 for r in results if r["status"] == "pass"),
        "findingsReview": sum(1 for r in results if r["status"] == "findings"),
        "gateFailed": sum(1 for r in results if r["status"] == "gate_failed"),
        "notApplicable": sum(1 for r in results if r["status"] == "not_applicable"),
    }
    ok = counts["gateFailed"] == 0
    return {
        "schema": EVAL_SCHEMA,
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "packIds": [p["id"] for p in packs],
        "packVersions": {p["id"]: str(p["version"]) for p in packs},
        "summarySchema": summary.get("schema"),
        "readOnlyEvaluation": True,
        "overall": {"ok": ok, "status": "pass" if ok else "gate_failed"},
        "counts": counts,
        "rules": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate and evaluate Delta YAML rule packs (read-only).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_val = sub.add_parser("validate", help="validate rule pack files")
    p_val.add_argument("--rules", type=Path, default=DEFAULT_RULES)
    p_eval = sub.add_parser("evaluate", help="evaluate rule packs against audit_summary.json")
    p_eval.add_argument("--summary", type=Path, required=True)
    p_eval.add_argument("--rules", type=Path, default=DEFAULT_RULES)
    p_eval.add_argument("--out", type=Path, default=None)
    p_eval.add_argument("--exit-zero", action="store_true", help="always exit 0 even if a gate rule fails")
    args = parser.parse_args(argv)

    packs, errors, files = load_packs(args.rules)
    if errors:
        for e in errors:
            print(f"RULE-PACK ERROR {e}", file=sys.stderr)
        print(f"RULE-PACK INVALID packs=0 files={len(files)} errors={len(errors)}")
        return 1
    if args.cmd == "validate":
        total = sum(len(p["rules"]) for p in packs)
        print(f"RULE-PACK VALID packs={len(packs)} rules={total} files={len(files)} errors=0")
        return 0

    summary = json.loads(args.summary.read_text(encoding="utf-8"))
    if not isinstance(summary, dict):
        print("RULE-PACK ERROR summary must be a JSON object", file=sys.stderr)
        return 1
    report = evaluate(summary, packs)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    c = report["counts"]
    print(
        f"RULE-PACK EVALUATED overall={report['overall']['status']} rules={c['rulesTotal']} "
        f"pass={c['pass']} gate_failed={c['gateFailed']} findings={c['findingsReview']} "
        f"not_applicable={c['notApplicable']}"
        + (f" out={args.out}" if args.out else "")
    )
    if not report["overall"]["ok"] and not args.exit_zero:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
