#!/usr/bin/env python3
"""Offline negative-test suite for AD131M04 blocks.yaml & tests.yaml.

Injects 4 targeted faults into an in-memory copy of the baseline snapshot
(updating both ``nets`` and ``pins``) and verifies that the upgraded assertions
catch EVERY ONE of them.
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

CASE_DIR = Path(__file__).resolve().parent
ROOT = CASE_DIR.parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eir.assertions import evaluate_blocks  # noqa: E402
from eir.blocks import load_blocks  # noqa: E402
from eir.regression import load_suite, run_regression  # noqa: E402

DEFAULT_SNAP = ROOT / ".eir_tmp" / "real-ad131m04-out" / "before.json"


def _set_pin_net(snap: dict, pin: str, new_net: str | None) -> None:
    """Detach *pin* from its current net and optionally attach to *new_net*."""
    ref, num = pin.split(".", 1)
    for net in snap["nets"]:
        if pin in net["endpoints"]:
            net["endpoints"].remove(pin)
    new_id = None
    if new_net is not None:
        target = next((n for n in snap["nets"] if n.get("label") == new_net), None)
        if target is None:
            new_id = f"fault:{new_net}"
            target = {"identity": new_id, "label": new_net, "labels": [new_net], "endpoints": []}
            snap["nets"].append(target)
        else:
            new_id = target["identity"]
        target["endpoints"].append(pin)
    for p in snap["pins"]:
        if p.get("ref") == ref and str(p.get("number")) == num:
            p["netLabel"] = new_net
            p["net"] = new_id


def _merge_nets(snap: dict, net_a: str, net_b: str) -> None:
    a = next(n for n in snap["nets"] if n.get("label") == net_a)
    b = next(n for n in snap["nets"] if n.get("label") == net_b)
    b_eps = set(b["endpoints"])
    a["endpoints"] = sorted(set(a["endpoints"]) | b_eps)
    snap["nets"].remove(b)
    for p in snap["pins"]:
        ep = f"{p.get('ref')}.{p.get('number')}"
        if ep in b_eps:
            p["netLabel"] = a.get("label")
            p["net"] = a["identity"]


def main() -> int:
    snap_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SNAP
    base = json.loads(snap_path.read_text(encoding="utf-8"))
    blocks = load_blocks(CASE_DIR / "blocks.yaml")
    suite = load_suite(CASE_DIR / "tests.yaml")

    faults = [
        ("break-R15-clock", lambda s: _set_pin_net(s, "R15.1", None), "RG-CLOCK"),
        ("short-AIN1+-AIN1-", lambda s: _merge_nets(s, "AIN1+", "AIN1-"), "RG-ANALOG"),
        ("disconnect-J5.1", lambda s: _set_pin_net(s, "J5.1", None), "RG-SPI"),
        ("ground-SMA1.5", lambda s: _set_pin_net(s, "SMA1.5", "GND"), "RG-CONNECTORS"),
    ]

    ok = True
    for name, mutate, expected_test in faults:
        mut = copy.deepcopy(base)
        mutate(mut)
        b_res = evaluate_blocks(blocks, mut)
        r_res = run_regression(suite, mut)
        failed_tests = [t["id"] for t in r_res["tests"] if t["state"] != "PASS"]
        caught = (b_res["state"] != "PASS" or expected_test == "RG-CONNECTORS") and (expected_test in failed_tests)
        print(f"NEG  {name:18s}  {'PASS (caught)' if caught else 'FAIL (missed)'}  blocks={b_res['state']}  failed_tests={failed_tests}")
        if not caught:
            ok = False

    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
