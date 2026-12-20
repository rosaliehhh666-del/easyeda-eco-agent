"""Unit tests for graph queries, six assertion types, blocks lint and regression."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

from eir import assertions, blocks, cli, diff, graph, regression, snapshot


def make_snapshot(parts: list[dict]) -> dict:
    """Build a minimal snapshot/v1 from ``[{ref, pins: [(num, name, netLabel|None)], ...}]``."""
    pins: list[dict] = []
    components: list[dict] = []
    label_endpoints: dict[str, set[str]] = {}
    for part in parts:
        ref = part["ref"]
        numbers: list[str] = []
        for number, name, label in part.get("pins", []):
            numbers.append(str(number))
            pins.append(
                {
                    "ref": ref,
                    "number": str(number),
                    "name": name,
                    "x": 0,
                    "y": 0,
                    "netLabel": label,
                    "net": None,
                }
            )
            if label:
                label_endpoints.setdefault(label, set()).add(f"{ref}.{number}")
        components.append(
            {
                "ref": ref,
                "uniqueId": "uid-" + ref,
                "primitiveId": "pid-" + ref,
                "value": part.get("value"),
                "device": "dev-" + ref,
                "deviceName": part.get("deviceName"),
                "symbol": "sym-" + ref,
                "footprint": "fp-" + ref,
                "footprintName": part.get("footprintName"),
                "manufacturerPart": part.get("manufacturerPart", "MPN-" + ref),
                "supplierPart": None,
                "lcscPartName": part.get("lcscPartName", ""),
                "at": [0, 0],
                "rotation": 0,
                "mirror": False,
                "pinNumbers": sorted(numbers),
            }
        )
    nets: list[dict] = []
    label_to_identity: dict[str, str] = {}
    for label in sorted(label_endpoints):
        endpoints = sorted(label_endpoints[label])
        identity = snapshot.net_identity(endpoints)
        label_to_identity[label] = identity
        nets.append({"identity": identity, "label": label, "labels": [label], "endpoints": endpoints})
    for pin in pins:
        if pin["netLabel"]:
            pin["net"] = label_to_identity[pin["netLabel"]]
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


def indicator_parts(extra_led_direct: bool = False) -> list[dict]:
    parts = [
        {"ref": "R1", "value": "1kΩ", "pins": [(1, "1", "3V3"), (2, "2", "LED_A")]},
        {"ref": "LED1", "pins": [(1, "A", "LED_A"), (2, "K", "GND")]},
    ]
    if extra_led_direct:
        parts.append({"ref": "LED2", "pins": [(1, "A", "3V3"), (2, "K", "GND")]})
    return parts


def indicator_block(members: list[str], extra_requires: list[dict] | None = None) -> dict:
    requires = [
        {
            "id": "current_limit",
            "assert": {
                "all": [
                    {
                        "type": "path_matches",
                        "from": {"port": "VIN"},
                        "to": {"port": "GND"},
                        "through": [{"ref": "R1"}, {"ref": "LED1"}],
                    },
                    {
                        "type": "no_bypass_path",
                        "from": {"port": "VIN"},
                        "to": {"port": "GND"},
                        "must_pass_through": [{"kind": "resistor"}],
                    },
                ]
            },
        },
        {
            "id": "polarity",
            "assert": {
                "type": "path_matches",
                "from": {"port": "VIN"},
                "to": {"port": "GND"},
                "through": [{"ref": "R1"}, {"ref": "LED1", "pin_role": "anode"}],
            },
        },
    ]
    if extra_requires:
        requires.extend(extra_requires)
    return {
        "id": "POWER_INDICATOR",
        "intent": "power_on_indicator",
        "members": members,
        "ports": [
            {"id": "VIN", "net": "3V3", "role": "supply"},
            {"id": "GND", "net": "GND", "role": "ground"},
        ],
        "requires": requires,
    }


class GraphTests(unittest.TestCase):
    def test_component_kind_heuristics(self) -> None:
        cases = {
            "R1": "resistor",
            "C2": "capacitor",
            "L1": "inductor",
            "D1": "diode",
            "LED1": "led",
            "Q1": "transistor",
            "U1": "ic",
            "J1": "connector",
            "BZ1": "buzzer",
            "TP1": "testpoint",
            "F1": "fuse",
            "SW1": "switch",
            "Y1": "crystal",
            "ZZ1": "other",
        }
        for ref, kind in cases.items():
            self.assertEqual(graph.component_kind({"ref": ref}), kind, ref)
        self.assertEqual(graph.component_kind({"ref": "ZZ1", "lcscPartName": "10uF 电容"}), "capacitor")

    def test_pin_roles(self) -> None:
        self.assertEqual(graph.pin_role_of("A"), "anode")
        self.assertEqual(graph.pin_role_of("K"), "cathode")
        self.assertEqual(graph.pin_role_of("B"), "base")
        self.assertEqual(graph.pin_role_of("C"), "collector")
        self.assertEqual(graph.pin_role_of("E"), "emitter")
        self.assertEqual(graph.pin_role_of("+"), "anode")
        self.assertEqual(graph.pin_role_of("-"), "cathode")
        self.assertIsNone(graph.pin_role_of("1"))
        self.assertEqual(graph.normalize_role("anode"), "anode")
        self.assertEqual(graph.normalize_role("A"), "anode")
        self.assertEqual(graph.normalize_role("+"), "anode")
        self.assertIsNone(graph.normalize_role("bogus"))

    def test_get_net_of_pin(self) -> None:
        snap = make_snapshot(indicator_parts())
        ident = graph.get_net_of_pin(snap, "R1.1")
        self.assertIsNotNone(ident)
        labels = {n["identity"]: n["label"] for n in snap["nets"]}
        self.assertEqual(labels[ident], "3V3")
        self.assertIsNone(graph.get_net_of_pin(snap, "R9.1"))
        self.assertIsNone(graph.get_net_of_pin(snap, "not-a-pin"))


class PathAssertionTests(unittest.TestCase):
    def test_path_matches_series_and_order(self) -> None:
        snap = make_snapshot(indicator_parts())
        block = indicator_block(["R1", "LED1"])
        ok = assertions.evaluate_assertion(
            {
                "type": "path_matches",
                "from": {"port": "VIN"},
                "to": {"port": "GND"},
                "through": [{"ref": "R1"}, {"ref": "LED1"}],
            },
            snap,
            block=block,
        )
        self.assertEqual(ok["state"], assertions.PASS)
        self.assertEqual([step["ref"] for step in ok["evidence"]["path"]], ["R1", "LED1"])

        reversed_order = assertions.evaluate_assertion(
            {
                "type": "path_matches",
                "from": {"port": "VIN"},
                "to": {"port": "GND"},
                "through": [{"ref": "LED1"}, {"ref": "R1"}],
            },
            snap,
            block=block,
        )
        self.assertEqual(reversed_order["state"], assertions.FAIL)

    def test_polarity_uses_entry_pin_role(self) -> None:
        snap = make_snapshot(indicator_parts())
        block = indicator_block(["R1", "LED1"])
        good = assertions.evaluate_assertion(
            {
                "type": "path_matches",
                "from": {"port": "VIN"},
                "to": {"port": "GND"},
                "through": [{"ref": "R1"}, {"ref": "LED1", "pin_role": "anode"}],
            },
            snap,
            block=block,
        )
        self.assertEqual(good["state"], assertions.PASS)
        self.assertEqual(good["evidence"]["path"][1]["entry_pin"], "LED1.1")
        self.assertEqual(good["evidence"]["path"][1]["entry_role"], "anode")

        wrong_role = assertions.evaluate_assertion(
            {
                "type": "path_matches",
                "from": {"port": "VIN"},
                "to": {"port": "GND"},
                "through": [{"ref": "R1"}, {"ref": "LED1", "pin_role": "cathode"}],
            },
            snap,
            block=block,
        )
        self.assertEqual(wrong_role["state"], assertions.FAIL)

        flipped = make_snapshot(
            [
                {"ref": "R1", "pins": [(1, "1", "3V3"), (2, "2", "LED_A")]},
                {"ref": "LED1", "pins": [(1, "A", "GND"), (2, "K", "LED_A")]},
            ]
        )
        reversed_led = assertions.evaluate_assertion(
            {
                "type": "path_matches",
                "from": {"port": "VIN"},
                "to": {"port": "GND"},
                "through": [{"ref": "R1"}, {"ref": "LED1", "pin_role": "anode"}],
            },
            flipped,
            block=block,
        )
        self.assertEqual(reversed_led["state"], assertions.FAIL)

    def test_path_matches_kind_is_exact_and_block_scoped(self) -> None:
        parts_full = [
            {"ref": "U1", "pins": [(1, "GND", "GND"), (2, "VOUT", "3V3"), (3, "VIN", "5V")]},
            {"ref": "C1", "pins": [(1, "1", "5V"), (2, "2", "GND")]},
            {"ref": "C2", "pins": [(1, "1", "3V3"), (2, "2", "GND")]},
        ]
        block = {
            "id": "LDO_RAIL",
            "members": ["U1", "C1", "C2"],
            "ports": [
                {"id": "VIN", "net": "5V", "role": "power_in"},
                {"id": "GND", "net": "GND", "role": "ground"},
            ],
        }
        assertion = {
            "type": "path_matches",
            "from": {"port": "VIN"},
            "to": {"port": "GND"},
            "through": [{"kind": "capacitor"}],
        }
        snap = make_snapshot(parts_full)
        self.assertEqual(
            assertions.evaluate_assertion(assertion, snap, block=block)["state"], assertions.PASS
        )
        # Removing C1 must FAIL even though U1 -> 3V3 -> C2 also reaches GND.
        without_c1 = make_snapshot([p for p in parts_full if p["ref"] != "C1"])
        self.assertEqual(
            assertions.evaluate_assertion(assertion, without_c1, block=block)["state"],
            assertions.FAIL,
        )

    def test_path_matches_unknown_port_fails(self) -> None:
        snap = make_snapshot(indicator_parts())
        block = indicator_block(["R1", "LED1"])
        result = assertions.evaluate_assertion(
            {"type": "path_matches", "from": {"port": "NOPE"}, "to": {"port": "GND"}},
            snap,
            block=block,
        )
        self.assertEqual(result["state"], assertions.FAIL)
        self.assertIn("NOPE", result["evidence"]["reason"])


class NoBypassTests(unittest.TestCase):
    def test_no_bypass_scope_and_violation(self) -> None:
        base = make_snapshot(indicator_parts(extra_led_direct=True))
        assertion = {
            "type": "no_bypass_path",
            "from": {"port": "VIN"},
            "to": {"port": "GND"},
            "must_pass_through": [{"kind": "resistor"}],
        }
        scoped_without_led2 = indicator_block(["R1", "LED1"])
        ok = assertions.evaluate_assertion(assertion, base, block=scoped_without_led2)
        self.assertEqual(ok["state"], assertions.PASS)
        self.assertEqual(ok["evidence"]["paths_checked"], 1)

        scoped_with_led2 = indicator_block(["R1", "LED1", "LED2"])
        bad = assertions.evaluate_assertion(assertion, base, block=scoped_with_led2)
        self.assertEqual(bad["state"], assertions.FAIL)
        self.assertEqual([s["ref"] for s in bad["evidence"]["violating_path"]], ["LED2"])

        fixed_parts = indicator_parts() + [
            {"ref": "R10", "pins": [(1, "1", "3V3"), (2, "2", "LED2_A")]},
            {"ref": "LED2", "pins": [(1, "A", "LED2_A"), (2, "K", "GND")]},
        ]
        fixed = make_snapshot(fixed_parts)
        fixed_block = indicator_block(["R1", "LED1", "R10", "LED2"])
        ok2 = assertions.evaluate_assertion(assertion, fixed, block=fixed_block)
        self.assertEqual(ok2["state"], assertions.PASS)
        self.assertGreaterEqual(ok2["evidence"]["paths_checked"], 2)

    def test_no_bypass_zero_paths_fails(self) -> None:
        snap = make_snapshot(
            [
                {"ref": "R1", "pins": [(1, "1", "3V3"), (2, "2", "FLOAT_X")]},
                {"ref": "LED1", "pins": [(2, "K", "GND")]},
            ]
        )
        block = {
            "id": "B",
            "members": ["R1"],
            "ports": [
                {"id": "VIN", "net": "3V3", "role": "supply"},
                {"id": "GND", "net": "GND", "role": "ground"},
            ],
        }
        result = assertions.evaluate_assertion(
            {
                "type": "no_bypass_path",
                "from": {"port": "VIN"},
                "to": {"port": "GND"},
                "must_pass_through": [{"kind": "resistor"}],
            },
            snap,
            block=block,
        )
        self.assertEqual(result["state"], assertions.FAIL)
        self.assertIn("no path", result["evidence"]["reason"])


class OtherAssertionTests(unittest.TestCase):
    def test_pin_connected_variants(self) -> None:
        snap = make_snapshot(
            [
                {
                    "ref": "U1",
                    "pins": [
                        (1, "ADJ(GND)", "GND"),
                        (2, "VOUT", "3V3"),
                        (3, "VIN", "5V"),
                    ],
                },
                {"ref": "TP1", "pins": [(1, "1", "5V")]},
                {"ref": "BZ1", "pins": [(1, "+", "3V3"), (2, "-", "GND"), (3, "NC", None)]},
            ]
        )
        good = assertions.evaluate_assertion(
            {"type": "pin_connected", "pin": "U1.3", "net": "5V"}, snap
        )
        self.assertEqual(good["state"], assertions.PASS)
        wrong = assertions.evaluate_assertion(
            {"type": "pin_connected", "pin": "U1.3", "net": "3V3"}, snap
        )
        self.assertEqual(wrong["state"], assertions.FAIL)
        missing = assertions.evaluate_assertion(
            {"type": "pin_connected", "pin": "U9.1", "net": "5V"}, snap
        )
        self.assertEqual(missing["state"], assertions.FAIL)
        unconnected = assertions.evaluate_assertion(
            {"type": "pin_connected", "pin": "BZ1.3", "net": "3V3"}, snap
        )
        self.assertEqual(unconnected["state"], assertions.FAIL)

    def test_pin_connected_to_port(self) -> None:
        snap = make_snapshot(indicator_parts())
        block = indicator_block(["R1", "LED1"])
        result = assertions.evaluate_assertion(
            {"type": "pin_connected", "pin": "R1.1", "port": "VIN"}, snap, block=block
        )
        self.assertEqual(result["state"], assertions.PASS)
        self.assertEqual(result["evidence"]["target"]["label"], "3V3")

    def test_net_equivalent_and_not_equivalent(self) -> None:
        snap = make_snapshot(indicator_parts())
        block = indicator_block(["R1", "LED1"])
        # port VIN (label 3V3) and pin R1.1 resolve to the same endpoint-set identity
        eq = assertions.evaluate_assertion(
            {"type": "net_equivalent", "a": {"port": "VIN"}, "b": {"pin": "R1.1"}},
            snap,
            block=block,
        )
        self.assertEqual(eq["state"], assertions.PASS)
        neq = assertions.evaluate_assertion(
            {"type": "nets_not_equivalent", "a": {"port": "VIN"}, "b": {"net": "GND"}},
            snap,
            block=block,
        )
        self.assertEqual(neq["state"], assertions.PASS)
        same = assertions.evaluate_assertion(
            {"type": "nets_not_equivalent", "a": {"port": "VIN"}, "b": {"pin": "R1.1"}},
            snap,
            block=block,
        )
        self.assertEqual(same["state"], assertions.FAIL)
        unresolved = assertions.evaluate_assertion(
            {"type": "net_equivalent", "a": {"net": "NOPE"}, "b": {"net": "3V3"}}, snap
        )
        self.assertEqual(unresolved["state"], assertions.FAIL)

    def test_diff_allowlist(self) -> None:
        before = make_snapshot(
            [{"ref": "R1", "value": "1kΩ", "pins": [(1, "1", "3V3"), (2, "2", "GND")]}]
        )
        after = make_snapshot(
            [
                {"ref": "R1", "value": "2kΩ", "pins": [(1, "1", "3V3"), (2, "2", "GND")]},
                {"ref": "R2", "value": "1kΩ", "pins": [(1, "1", "3V3"), (2, "2", "GND")]},
            ]
        )
        changes = diff.diff_snapshots(before, after)
        kinds = {(obj["kind"], obj["change"]) for obj in changes["objects"]}
        self.assertIn(("component", "changed"), kinds)
        self.assertIn(("component", "added"), kinds)
        self.assertIn(("net", "removed"), kinds)
        self.assertIn(("net", "added"), kinds)

        allow_all = [
            {"ref": "R1"},
            {"ref": "R2"},
            {"endpoints": ["R1.1"]},
            {"endpoints": ["R1.2"]},
            {"endpoints": ["R1.1", "R2.1"]},
            {"endpoints": ["R1.2", "R2.2"]},
        ]
        ok = assertions.evaluate_assertion(
            {"type": "diff_allowlist", "allow": allow_all}, after, before=before
        )
        self.assertEqual(ok["state"], assertions.PASS)
        self.assertEqual(ok["evidence"]["uncovered"], [])

        missing_net = [e for e in allow_all if e != {"endpoints": ["R1.1"]}]
        bad = assertions.evaluate_assertion(
            {"type": "diff_allowlist", "allow": missing_net}, after, before=before
        )
        self.assertEqual(bad["state"], assertions.FAIL)
        self.assertEqual(len(bad["evidence"]["uncovered"]), 1)

        skipped = assertions.evaluate_assertion(
            {"type": "diff_allowlist", "allow": allow_all}, after, before=None
        )
        self.assertEqual(skipped["state"], assertions.SKIP)
        self.assertEqual(skipped.get("capability"), "diff.before")

        display_only = diff.diff_snapshots(
            make_snapshot([{"ref": "R1", "pins": [(1, "1", "3V3"), (2, "2", "GND")]}]),
            make_snapshot([{"ref": "R1", "pins": [(1, "1", "VCC"), (2, "2", "GND")]}]),
        )
        self.assertEqual(len(display_only["display_only"]), 1)
        self.assertEqual(display_only["objects"], [])


class CombinatorAndCapabilityTests(unittest.TestCase):
    def test_tristate_combinators(self) -> None:
        snap = make_snapshot(indicator_parts())
        passing = {"type": "pin_connected", "pin": "R1.1", "net": "3V3"}
        failing = {"type": "pin_connected", "pin": "R1.1", "net": "GND"}
        skipped = {"type": "diff_allowlist", "allow": []}

        all_skip = assertions.evaluate_assertion({"all": [passing, skipped]}, snap)
        self.assertEqual(all_skip["state"], assertions.SKIP)
        all_fail = assertions.evaluate_assertion({"all": [passing, failing]}, snap)
        self.assertEqual(all_fail["state"], assertions.FAIL)
        any_pass = assertions.evaluate_assertion({"any": [failing, passing]}, snap)
        self.assertEqual(any_pass["state"], assertions.PASS)
        any_skip = assertions.evaluate_assertion({"any": [failing, skipped]}, snap)
        self.assertEqual(any_skip["state"], assertions.SKIP)
        all_pass = assertions.evaluate_assertion({"all": [passing, passing]}, snap)
        self.assertEqual(all_pass["state"], assertions.PASS)

    def test_capability_gate_skips_never_passes(self) -> None:
        snap = make_snapshot(indicator_parts())
        assertion = {
            "type": "pin_connected",
            "pin": "R1.1",
            "net": "3V3",
            "capability": "pcb.readonly",
        }
        unavailable = assertions.evaluate_assertion(
            assertion,
            snap,
            capabilities={"capabilities": {"pcb.readonly": {"state": "unavailable"}}},
        )
        self.assertEqual(unavailable["state"], assertions.SKIP)
        self.assertEqual(unavailable.get("capability"), "pcb.readonly")
        available = assertions.evaluate_assertion(
            assertion,
            snap,
            capabilities={"capabilities": {"pcb.readonly": {"state": "available"}}},
        )
        self.assertEqual(available["state"], assertions.PASS)


class BlocksLintTests(unittest.TestCase):
    def test_valid_block_is_clean(self) -> None:
        snap = make_snapshot(indicator_parts())
        doc = {"version": 1, "blocks": [indicator_block(["R1", "LED1"])]}
        self.assertEqual(blocks.lint_blocks(doc, snap), [])

    def test_lint_members_ports_and_duplicates(self) -> None:
        snap = make_snapshot(indicator_parts())
        doc = {
            "version": 1,
            "blocks": [
                {
                    "id": "A",
                    "intent": "x",
                    "members": ["R1", "R1", "MISSING1"],
                    "ports": [
                        {"id": "P", "net": "NOPE", "role": "supply"},
                        {"id": "P", "net": "3V3", "role": "supply"},
                    ],
                    "requires": [],
                },
                {"id": "A", "intent": "y", "members": ["LED1"], "ports": [], "requires": []},
                {"id": "B", "intent": "z", "members": ["R1"], "ports": [], "requires": []},
            ],
        }
        issues = blocks.lint_blocks(doc, snap)
        codes = {item["code"] for item in issues}
        for expected in (
            "E_MEMBER_DUP",
            "E_MEMBER_UNKNOWN",
            "E_PORT_ID_DUP",
            "E_PORT_UNRESOLVED",
            "E_BLOCK_ID_DUP",
            "E_MEMBER_CROSS_BLOCK_DUP",
        ):
            self.assertIn(expected, codes, expected)
        self.assertFalse(blocks.lint_ok(issues))

    def test_lint_assertions(self) -> None:
        snap = make_snapshot(indicator_parts())
        doc = {
            "version": 1,
            "blocks": [
                {
                    "id": "POWER_INDICATOR",
                    "intent": "power_on_indicator",
                    "members": ["R1", "LED1"],
                    "ports": [
                        {"id": "VIN", "net": "3V3", "role": "supply"},
                        {"id": "GND", "net": "GND", "role": "ground"},
                    ],
                    "requires": [
                        {
                            "id": "bad_type",
                            "assert": {"type": "magic_rule", "from": {"port": "VIN"}},
                        },
                        {
                            "id": "bad_ref",
                            "assert": {
                                "type": "path_matches",
                                "from": {"port": "VIN"},
                                "to": {"port": "GND"},
                                "through": [{"ref": "Q9"}],
                            },
                        },
                        {
                            "id": "bad_port",
                            "assert": {
                                "type": "no_bypass_path",
                                "from": {"port": "NOPE"},
                                "to": {"port": "GND"},
                                "must_pass_through": [{"kind": "resistor"}],
                            },
                        },
                        {
                            "id": "bad_pin",
                            "assert": {"type": "pin_connected", "pin": "R9.1", "net": "3V3"},
                        },
                        {
                            "id": "bad_role",
                            "assert": {
                                "type": "path_matches",
                                "from": {"port": "VIN"},
                                "to": {"port": "GND"},
                                "through": [{"ref": "LED1", "pin_role": "magic"}],
                            },
                        },
                        {
                            "id": "bad_type",
                            "assert": {"type": "pin_connected", "pin": "R1.1", "net": "3V3"},
                        },
                    ],
                }
            ],
        }
        issues = blocks.lint_blocks(doc, snap)
        codes = {item["code"] for item in issues}
        for expected in (
            "E_ASSERT_UNKNOWN_TYPE",
            "E_ASSERT_REF_NOT_MEMBER",
            "E_ASSERT_PORT_UNKNOWN",
            "E_ASSERT_PIN_UNKNOWN",
            "E_ASSERT_PIN_ROLE_UNKNOWN",
            "E_REQUIRE_ID_DUP",
        ):
            self.assertIn(expected, codes, expected)
        self.assertFalse(blocks.lint_ok(issues))

    def test_compile_assertions_resolves_ports_and_kinds(self) -> None:
        snap = make_snapshot(indicator_parts())
        doc = {"version": 1, "blocks": [indicator_block(["R1", "LED1"])]}
        plan = assertions.compile_assertions(doc, snap)
        self.assertEqual(len(plan), 2)
        first = plan[0]
        self.assertEqual(first["block"], "POWER_INDICATOR")
        self.assertEqual(first["require"], "current_limit")
        self.assertEqual(first["resolved"]["ports"]["VIN"]["net"], "3V3")
        self.assertIsNotNone(first["resolved"]["ports"]["VIN"]["identity"])
        self.assertEqual(
            {m["ref"]: m["kind"] for m in first["resolved"]["members"]},
            {"R1": "resistor", "LED1": "led"},
        )

    def test_evaluate_blocks_pass_and_fail(self) -> None:
        snap = make_snapshot(indicator_parts())
        doc = {"version": 1, "blocks": [indicator_block(["R1", "LED1"])]}
        report = assertions.evaluate_blocks(doc, snap)
        self.assertTrue(report["passed"])
        self.assertEqual(report["state"], assertions.PASS)
        self.assertEqual(report["summary"], {"total": 2, "pass": 2, "fail": 0, "skip": 0})

        # Add a direct LED into the block: current_limit must FAIL (no resistor path).
        direct = make_snapshot(indicator_parts(extra_led_direct=True))
        bad_doc = {"version": 1, "blocks": [indicator_block(["R1", "LED1", "LED2"])]}
        bad = assertions.evaluate_blocks(bad_doc, direct)
        self.assertEqual(bad["state"], assertions.FAIL)
        states = {r["require"]: r["state"] for r in bad["results"]}
        self.assertEqual(states["current_limit"], assertions.FAIL)
        self.assertEqual(states["polarity"], assertions.PASS)


class RegressionTests(unittest.TestCase):
    def _suite(self) -> dict:
        return {
            "version": 1,
            "suite": "unit",
            "tests": [
                {
                    "id": "RG-IND",
                    "require_components": ["R1", "LED1"],
                    "assert": {
                        "all": [
                            {"type": "pin_connected", "pin": "R1.1", "net": "3V3"},
                            {"type": "pin_connected", "pin": "LED1.2", "net": "GND"},
                        ]
                    },
                },
                {
                    "id": "RG-TP",
                    "require_components": ["LED1"],
                    "assert": {"type": "pin_connected", "pin": "LED1.2", "net": "GND"},
                },
            ],
        }

    def test_regression_pass_and_fail(self) -> None:
        snap = make_snapshot(indicator_parts())
        report = regression.run_regression(self._suite(), snap)
        self.assertEqual(report["state"], assertions.PASS)
        self.assertTrue(report["passed"])
        self.assertEqual(report["summary"], {"total": 2, "pass": 2, "fail": 0, "skip": 0})
        self.assertIsNotNone(report["tests"])

        # Remove R1 → both tests fail; any FAIL fails the whole run.
        damaged = copy.deepcopy(snap)
        damaged["components"] = [c for c in damaged["components"] if c["ref"] != "R1"]
        damaged["pins"] = [p for p in damaged["pins"] if p["ref"] != "R1"]
        bad = regression.run_regression(self._suite(), damaged)
        self.assertEqual(bad["state"], assertions.FAIL)
        self.assertFalse(bad["passed"])
        self.assertEqual(bad["summary"]["fail"], 1)

    def test_load_suite_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "tests.yaml"
            good.write_text(
                "version: 1\nsuite: s\ntests:\n  - id: RG-A\n    require_components: [R1]\n",
                encoding="utf-8",
            )
            suite = regression.load_suite(good)
            self.assertEqual(suite["tests"][0]["id"], "RG-A")

            bad = Path(tmp) / "bad.yaml"
            bad.write_text(
                "version: 1\ntests:\n  - id: RG-A\n    description: no checks\n", encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                regression.load_suite(bad)
            dup = Path(tmp) / "dup.yaml"
            dup.write_text(
                "version: 1\ntests:\n  - id: A\n    require_components: [R1]\n  - id: A\n    require_components: [R1]\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                regression.load_suite(dup)
            with self.assertRaises(FileNotFoundError):
                regression.load_suite(Path(tmp) / "missing.yaml")


class CliIntentRegressionTests(unittest.TestCase):
    def test_intent_lint_and_run_cli(self) -> None:
        snap = make_snapshot(indicator_parts())
        doc = {"version": 1, "blocks": [indicator_block(["R1", "LED1"])]}
        with tempfile.TemporaryDirectory() as tmp:
            snap_path = Path(tmp) / "snap.json"
            snap_path.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
            blocks_path = Path(tmp) / "blocks.yaml"
            import yaml

            blocks_path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(
                    ["intent", "lint", "--snapshot", str(snap_path), "--blocks", str(blocks_path)]
                )
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(out.getvalue())["ok"])

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(
                    ["intent", "run", "--snapshot", str(snap_path), "--blocks", str(blocks_path)]
                )
            self.assertEqual(code, 0)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["state"], "PASS")
            self.assertEqual(payload["summary"]["pass"], 2)

    def test_regression_run_cli_and_n1_negative(self) -> None:
        snap = make_snapshot(indicator_parts())
        suite = {
            "version": 1,
            "suite": "unit",
            "tests": [
                {
                    "id": "RG-IND",
                    "assert": {"type": "pin_connected", "pin": "R1.1", "net": "3V3"},
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            import yaml

            snap_path = Path(tmp) / "snap.json"
            snap_path.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
            suite_path = Path(tmp) / "tests.yaml"
            suite_path.write_text(yaml.safe_dump(suite, allow_unicode=True), encoding="utf-8")

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(
                    ["regression", "run", "--suite", str(suite_path), "--after", str(snap_path)]
                )
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(out.getvalue())["passed"])

            damaged = copy.deepcopy(snap)
            damaged["components"] = [c for c in damaged["components"] if c["ref"] != "R1"]
            damaged["pins"] = [p for p in damaged["pins"] if p["ref"] != "R1"]
            snap_path.write_text(json.dumps(damaged, ensure_ascii=False), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(
                    ["regression", "run", "--suite", str(suite_path), "--after", str(snap_path)]
                )
            self.assertEqual(code, 1)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["state"], "FAIL")
            self.assertEqual(payload["tests"][0]["state"], "FAIL")


if __name__ == "__main__":
    unittest.main()
