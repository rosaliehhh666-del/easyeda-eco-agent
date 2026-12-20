"""Hardware regression suite (docs/03 §4): declarative assertions over a snapshot.

Suite format (``tests.yaml``)::

    version: 1
    suite: baseline-regression
    tests:
      - id: RG-LDO
        description: "..."
        require_components: [U1, C1]   # optional existence checks
        require_nets: [5V, 3V3]        # optional net-label presence checks
        assert: { ... }                # optional assertion (six types / all / any)

Each test is PASS / FAIL / SKIP; any FAIL makes the whole run FAIL. A test must
carry at least one check (``require_components`` / ``require_nets`` / ``assert``).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from . import assertions

REQUIRED_KEYS = ("require_components", "require_nets", "assert")


def load_suite(path: str | Path) -> dict[str, Any]:
    """Load and structurally validate ``tests.yaml``."""
    import yaml  # lazy import like blocks.load_blocks

    file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise FileNotFoundError(f"regression suite not found: {file_path}")
    doc = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    if doc is None:
        doc = {}
    if not isinstance(doc, dict):
        raise ValueError(f"regression suite must be a mapping, got {type(doc).__name__}")
    version = doc.get("version")
    if version is not None and str(version) != "1":
        raise ValueError(f"unsupported regression suite version: {version!r} (expected 1)")
    tests = doc.get("tests")
    if not isinstance(tests, list) or not tests:
        raise ValueError("regression suite needs a non-empty 'tests' list")
    seen: set[str] = set()
    for index, test in enumerate(tests):
        if not isinstance(test, dict):
            raise ValueError(f"tests[{index}] must be a mapping")
        tid = test.get("id")
        if not isinstance(tid, str) or not tid:
            raise ValueError(f"tests[{index}] is missing 'id'")
        if tid in seen:
            raise ValueError(f"duplicate regression test id: {tid!r}")
        seen.add(tid)
        if not any(key in test for key in REQUIRED_KEYS):
            raise ValueError(f"test {tid!r} has no checks (require_components / require_nets / assert)")
        for key in ("require_components", "require_nets"):
            if key in test and (
                not isinstance(test[key], list) or not all(isinstance(x, str) for x in test[key])
            ):
                raise ValueError(f"test {tid!r}: {key} must be a list of strings")
        if "assert" in test and not isinstance(test["assert"], dict):
            raise ValueError(f"test {tid!r}: 'assert' must be a mapping")
    return doc


def _snapshot_refs(snapshot: dict[str, Any]) -> set[str]:
    return {
        str(c.get("ref"))
        for c in snapshot.get("components") or []
        if isinstance(c, dict) and c.get("ref")
    }


def _snapshot_net_labels(snapshot: dict[str, Any]) -> set[str]:
    labels: set[str] = set()
    for net in snapshot.get("nets") or []:
        if not isinstance(net, dict):
            continue
        for label in net.get("labels") or [net.get("label")]:
            if label is not None:
                labels.add(str(label))
    return labels


def run_regression(
    suite: dict[str, Any],
    snapshot: dict[str, Any],
    *,
    before: dict[str, Any] | None = None,
    capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run every test in ``suite`` against ``snapshot``; any FAIL fails the run."""
    refs = _snapshot_refs(snapshot)
    labels = _snapshot_net_labels(snapshot)
    tests_out: list[dict[str, Any]] = []

    for test in suite.get("tests") or []:
        if not isinstance(test, dict):
            continue
        checks: list[dict[str, Any]] = []
        if "require_components" in test:
            required = list(test.get("require_components") or [])
            missing = [ref for ref in required if ref not in refs]
            checks.append(
                {
                    "kind": "components_present",
                    "state": assertions.FAIL if missing else assertions.PASS,
                    "required": required,
                    "missing": missing,
                }
            )
        if "require_nets" in test:
            required_nets = list(test.get("require_nets") or [])
            missing_nets = [label for label in required_nets if label not in labels]
            checks.append(
                {
                    "kind": "nets_present",
                    "state": assertions.FAIL if missing_nets else assertions.PASS,
                    "required": required_nets,
                    "missing": missing_nets,
                }
            )
        if "assert" in test:
            result = assertions.evaluate_assertion(
                test["assert"],
                snapshot,
                block=None,
                capabilities=capabilities,
                before=before,
            )
            check_entry = {
                "kind": "assertion",
                "state": result["state"],
                "type": result.get("type"),
                "assertion": test["assert"],
                "evidence": result.get("evidence"),
            }
            if result.get("capability"):
                check_entry["capability"] = result["capability"]
            checks.append(check_entry)
        states = [check["state"] for check in checks]
        if not states:
            state = assertions.SKIP
        elif assertions.FAIL in states:
            state = assertions.FAIL
        elif assertions.SKIP in states:
            state = assertions.SKIP
        else:
            state = assertions.PASS
        tests_out.append(
            {
                "id": test.get("id"),
                "description": test.get("description", ""),
                "state": state,
                "checks": checks,
            }
        )

    summary = {
        "total": len(tests_out),
        "pass": sum(1 for t in tests_out if t["state"] == assertions.PASS),
        "fail": sum(1 for t in tests_out if t["state"] == assertions.FAIL),
        "skip": sum(1 for t in tests_out if t["state"] == assertions.SKIP),
    }
    if summary["fail"]:
        state = assertions.FAIL
    elif summary["skip"] or not tests_out:
        state = assertions.SKIP
    else:
        state = assertions.PASS
    return {
        "schema": "regression/v1",
        "suite": suite.get("suite"),
        "state": state,
        "passed": state == assertions.PASS,
        "summary": summary,
        "tests": tests_out,
    }
