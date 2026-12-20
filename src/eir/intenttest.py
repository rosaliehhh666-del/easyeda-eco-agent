"""``eir intent test``: deterministic positive/negative fixtures for the six assertion types.

Fixture suite format (``intent-fixtures/v1``)::

    schema: intent-fixtures/v1
    fixtures:
      - id: I1-path_matches-positive
        type: path_matches
        expect: PASS            # PASS or FAIL
        assertion: {type: path_matches, from: ..., to: ..., through: [...]}
        snapshot:               # compact snapshot description
          parts:
            - ref: R1
              value: "1kΩ"      # optional
              pins:
                - {number: "1", name: "1", label: "3V3"}
                - {number: "2", label: "LED_A"}
      - id: I6-diff_allowlist-positive
        type: diff_allowlist
        expect: PASS
        assertion: {type: diff_allowlist, allow: [...]}
        before: {parts: [...]}
        after:  {parts: [...]}

The suite can be a directory containing ``suite.yaml`` / ``suite.yml`` /
``suite.json`` or a direct file path.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from . import assertions, blocks, snapshot

SCHEMA = "intent-fixtures/v1"


def _build_snapshot(spec: Any) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("snapshot description must be a mapping")
    if "parts" in spec:
        parts = spec.get("parts")
        if not isinstance(parts, list) or not parts:
            raise ValueError("snapshot.parts must be a non-empty list")
        pins: list[dict[str, Any]] = []
        components: list[dict[str, Any]] = []
        labels: dict[str, list[str]] = {}
        seen_refs: set[str] = set()
        for i, part in enumerate(parts):
            if not isinstance(part, dict) or not part.get("ref"):
                raise ValueError(f"snapshot.parts[{i}] needs a designator 'ref'")
            ref = str(part["ref"])
            if ref in seen_refs:
                raise ValueError(f"duplicate component ref {ref!r} in fixture snapshot")
            seen_refs.add(ref)
            part_pins = part.get("pins")
            if not isinstance(part_pins, list) or not part_pins:
                raise ValueError(f"component {ref} needs a non-empty pins list")
            numbers: list[str] = []
            for j, pin in enumerate(part_pins):
                if not isinstance(pin, dict) or pin.get("number") is None:
                    raise ValueError(f"component {ref} pins[{j}] needs 'number'")
                number = str(pin["number"])
                if number in numbers:
                    raise ValueError(f"component {ref} duplicate pin number {number}")
                numbers.append(number)
                label = pin.get("label")
                if label is not None and not str(label).strip():
                    label = None
                if label is not None:
                    labels.setdefault(str(label), []).append(f"{ref}.{number}")
                pins.append(
                    {
                        "ref": ref,
                        "number": number,
                        "name": str(pin.get("name") or number),
                        "x": 0,
                        "y": 0,
                        "netLabel": str(label) if label is not None else None,
                        "net": None,
                    }
                )
            components.append(
                {
                    "ref": ref,
                    "uniqueId": f"uid-{ref}",
                    "primitiveId": f"pid-{ref}",
                    "value": part.get("value"),
                    "device": f"dev-{ref}",
                    "deviceName": None,
                    "symbol": f"sym-{ref}",
                    "footprint": f"fp-{ref}",
                    "footprintName": "0603",
                    "manufacturerPart": str(part.get("mpn") or f"MPN-{ref}"),
                    "supplierPart": None,
                    "lcscPartName": str(part.get("lcscPartName") or ""),
                    "at": [0, 0],
                    "rotation": 0,
                    "mirror": False,
                    "pinNumbers": sorted(numbers),
                }
            )
        nets: list[dict[str, Any]] = []
        label_to_id: dict[str, str] = {}
        for label, endpoints in sorted(labels.items()):
            endpoints_sorted = sorted(endpoints)
            ident = snapshot.net_identity(endpoints_sorted)
            label_to_id[label] = ident
            nets.append(
                {
                    "identity": ident,
                    "label": label,
                    "labels": [label],
                    "endpoints": endpoints_sorted,
                }
            )
        for pin in pins:
            if pin["netLabel"]:
                pin["net"] = label_to_id[pin["netLabel"]]
        components.sort(key=lambda c: c["ref"])
        pins.sort(key=lambda p: (p["ref"], p["number"]))
        return {
            "schema": "snapshot/v1",
            "project": {},
            "schematic": {},
            "components": components,
            "pins": pins,
            "nets": nets,
            "blocks": None,
            "protected": [],
            "hashes": {},
        }
    if all(key in spec for key in ("components", "pins", "nets")):
        return dict(spec)
    raise ValueError("snapshot description needs 'parts' (or components/pins/nets)")


def load_fixture_suite(path: str | Path) -> dict[str, Any]:
    import yaml

    target = Path(path).expanduser()
    if target.is_dir():
        candidates = [target / name for name in ("suite.yaml", "suite.yml", "suite.json")]
        found = next((c for c in candidates if c.is_file()), None)
        if found is None:
            raise FileNotFoundError(f"no suite.yaml/suite.yml/suite.json in {target}")
        target = found
    if not target.is_file():
        raise FileNotFoundError(f"fixture suite not found: {target}")
    raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("fixture suite must be a mapping")
    schema = raw.get("schema", SCHEMA)
    if schema != SCHEMA:
        raise ValueError(f"unsupported fixture suite schema {schema!r} (expected {SCHEMA})")
    fixtures_raw = raw.get("fixtures")
    if not isinstance(fixtures_raw, list) or not fixtures_raw:
        raise ValueError("fixture suite needs a non-empty 'fixtures' list")

    fixtures: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(fixtures_raw):
        if not isinstance(item, dict):
            raise ValueError(f"fixtures[{idx}] must be a mapping")
        fid = item.get("id")
        if not isinstance(fid, str) or not fid:
            raise ValueError(f"fixtures[{idx}] is missing 'id'")
        if fid in seen:
            raise ValueError(f"duplicate fixture id {fid!r}")
        seen.add(fid)
        ftype = item.get("type")
        if ftype not in blocks.ASSERTION_TYPES:
            raise ValueError(f"fixture {fid}: unknown assertion type {ftype!r}")
        expect = item.get("expect")
        if expect not in (assertions.PASS, assertions.FAIL):
            raise ValueError(f"fixture {fid}: expect must be PASS or FAIL")
        assertion = item.get("assertion")
        if not isinstance(assertion, dict) or assertion.get("type") != ftype:
            raise ValueError(f"fixture {fid}: assertion.type must equal fixture type {ftype!r}")
        before = None
        if ftype == "diff_allowlist":
            if "before" not in item or ("after" not in item and "snapshot" not in item):
                raise ValueError(f"fixture {fid}: diff_allowlist requires before and after")
            before = _build_snapshot(item["before"])
            snap = _build_snapshot(item.get("after", item.get("snapshot")))
        else:
            if "snapshot" not in item:
                raise ValueError(f"fixture {fid}: missing snapshot")
            snap = _build_snapshot(item["snapshot"])
        fixtures.append(
            {
                "id": fid,
                "type": ftype,
                "expect": expect,
                "assertion": assertion,
                "snapshot": snap,
                "before": before,
                "description": item.get("description", ""),
            }
        )
    return {
        "schema": SCHEMA,
        "path": str(target),
        "description": raw.get("description", ""),
        "fixtures": fixtures,
    }


def run_fixture_suite(suite: dict[str, Any]) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    per_type: dict[str, dict[str, int]] = {
        t: {"positive": 0, "negative": 0, "correct": 0, "incorrect": 0, "total": 0}
        for t in blocks.ASSERTION_TYPES
    }
    for fx in suite.get("fixtures") or []:
        ftype = fx["type"]
        res = assertions.evaluate_assertion(
            fx["assertion"],
            fx["snapshot"],
            before=fx.get("before"),
        )
        actual = res["state"]
        # The verdict must come from the declared assertion type (no accidental
        # PASS/FAIL from another rule or malformed assertion).
        type_ok = res.get("type") == ftype
        passed = type_ok and actual == fx["expect"]
        bucket = per_type.setdefault(
            ftype, {"positive": 0, "negative": 0, "correct": 0, "incorrect": 0, "total": 0}
        )
        if fx["expect"] == assertions.PASS:
            bucket["positive"] += 1
        else:
            bucket["negative"] += 1
        bucket["total"] += 1
        bucket["correct" if passed else "incorrect"] += 1
        results.append(
            {
                "id": fx["id"],
                "type": ftype,
                "expect": fx["expect"],
                "actual": actual,
                "actualType": res.get("type"),
                "passed": passed,
                "description": fx.get("description", ""),
                "evidence": res.get("evidence"),
            }
        )

    types_summary: dict[str, Any] = {}
    coverage_ok = True
    for t in blocks.ASSERTION_TYPES:
        bucket = per_type[t]
        covered = bucket["positive"] >= 1 and bucket["negative"] >= 1
        if not covered:
            coverage_ok = False
        types_summary[t] = {**bucket, "covered": covered, "ok": covered and bucket["incorrect"] == 0}
    total = len(results)
    passed_count = sum(1 for r in results if r["passed"])
    ok = coverage_ok and passed_count == total and total > 0
    return {
        "schema": "intent-test/v1",
        "ok": ok,
        "suite": suite.get("path"),
        "summary": {
            "total": total,
            "passed": passed_count,
            "failed": total - passed_count,
            "typesCovered": sum(1 for t in blocks.ASSERTION_TYPES if types_summary[t]["covered"]),
            "typesRequired": len(blocks.ASSERTION_TYPES),
            "coverageOk": coverage_ok,
        },
        "types": types_summary,
        "results": results,
    }


def format_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Intent Assertion Fixtures",
        "",
        f"- suite: `{report.get('suite')}`",
        f"- result: **{'PASS' if report.get('ok') else 'FAIL'}**",
        f"- summary: {report['summary']['passed']}/{report['summary']['total']} fixtures correct; "
        f"types covered {report['summary']['typesCovered']}/{report['summary']['typesRequired']}",
        "",
        "| Fixture | Type | Expect | Actual | Result |",
        "|---|---|---|---|---|",
    ]
    for r in report.get("results") or []:
        lines.append(
            f"| {r['id']} | `{r['type']}` | {r['expect']} | {r['actual']} | "
            f"{'PASS' if r['passed'] else 'FAIL'} |"
        )
    lines += ["", "## Coverage", "", "| Type | Positive | Negative | Correct | Incorrect | Covered |", "|---|---|---|---|---|---|"]
    for t, b in (report.get("types") or {}).items():
        lines.append(
            f"| `{t}` | {b['positive']} | {b['negative']} | {b['correct']} | {b['incorrect']} | "
            f"{'yes' if b['covered'] else 'NO'} |"
        )
    return "\n".join(lines) + "\n"
