"""Unit tests for verify (G6/G7/G15/G16), report writers and the verify CLI (offline)."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from eir import assertions, changeset, cli, errors, report, snapshot, verify


def make_snap(
    parts: dict[str, list[tuple]],
    *,
    blocks: dict | None = None,
    value: dict[str, str] | None = None,
    mpns: dict[str, str] | None = None,
    footprints: dict[str, str] | None = None,
    hashes: dict[str, str] | None = None,
    files: list[dict] | None = None,
    project_id: str = "proj-1",
):
    """Compact snapshot builder: parts = {ref: [(pin, netLabel[, pinName]), ...]}."""
    pins = []
    labels: dict[str, list[str]] = {}
    comps = []
    for ref, entries in parts.items():
        numbers = []
        for entry in entries:
            number, label = entry[0], entry[1]
            name = entry[2] if len(entry) > 2 else number
            numbers.append(number)
            pins.append({"ref": ref, "number": number, "name": name, "x": 0, "y": 0, "netLabel": label, "net": None})
            if label:
                labels.setdefault(label, []).append(f"{ref}.{number}")
        comps.append(
            {
                "ref": ref,
                "uniqueId": "u-" + ref,
                "primitiveId": "pid-" + ref,
                "value": (value or {}).get(ref),
                "device": "dev-" + ref,
                "deviceName": None,
                "symbol": "sym-" + ref,
                "footprint": (footprints or {}).get(ref, "fp-" + ref),
                "footprintName": "0603",
                "manufacturerPart": (mpns or {}).get(ref, "MPN-" + ref),
                "supplierPart": "C-" + ref,
                "lcscPartName": "",
                "at": [0, 0],
                "rotation": 0,
                "mirror": False,
                "pinNumbers": sorted(numbers),
            }
        )
    nets = []
    id_by_label: dict[str, str] = {}
    for label, eps in sorted(labels.items()):
        ident = snapshot.net_identity(eps)
        id_by_label[label] = ident
        nets.append({"identity": ident, "label": label, "labels": [label], "endpoints": sorted(eps)})
    for p in pins:
        if p["netLabel"]:
            p["net"] = id_by_label[p["netLabel"]]
    default_hashes = {
        "raw": snapshot.hash_canonical(files if files is not None else comps),
        "semantic": snapshot.hash_canonical({"components": comps, "nets": nets}),
        "intent": snapshot.hash_canonical(blocks),
        "protected": snapshot.hash_canonical([]),
    }
    if hashes:
        default_hashes.update(hashes)
    return {
        "schema": "snapshot/v1",
        "project": {"projectId": project_id, "friendlyName": "board", "name": "/board"},
        "schematic": {"name": "Schematic1", "page": "P1", "pageUuid": "p1"},
        "components": comps,
        "pins": pins,
        "nets": nets,
        "files": files or [],
        "blocks": blocks,
        "protected": [],
        "hashes": default_hashes,
        "provenance": {"netlist": "sch_Netlist.getNetlist('JLCEDA')"},
    }


INDICATOR_BLOCKS = {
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
            ],
        },
        {
            "id": "POWER_INPUT",
            "members": ["J1", "D1"],
            "ports": [
                {"id": "VBUS", "net": "VBUS", "role": "power_in"},
                {"id": "GND", "net": "GND", "role": "ground"},
            ],
            "requires": [],
        },
    ],
}

BOARD_PARTS = {
    "R1": [("1", "LED_A"), ("2", "3V3")],
    "LED1": [("1", "LED_A", "A"), ("2", "GND", "K")],
    "C9": [("1", "3V3"), ("2", "GND")],
    "J1": [("1", "VBUS"), ("2", "GND")],
    "D1": [("1", "VBUS"), ("2", "GND", "K")],
}


def board_snap(**kwargs):
    blocks = kwargs.pop("blocks", INDICATOR_BLOCKS)
    parts = kwargs.pop("parts", BOARD_PARTS)
    return make_snap(parts, blocks=blocks, **kwargs)


def base_changeset(before: dict, operations: list[dict], **overrides) -> dict:
    doc = {
        "schema": "changeset/v1",
        "changesetId": "CS-VERIFY",
        "round": 1,
        "request": "add LED2 via R10",
        "baseline": {
            "projectId": before["project"]["projectId"],
            **{k: before["hashes"][k] for k in ("raw", "semantic", "intent", "protected")},
        },
        "preconditions": [],
        "operations": operations,
        "protectedObjects": [],
        "blockUpdates": [],
        "postconditions": [],
    }
    doc.update(overrides)
    return doc


class GlobalRulesTest(unittest.TestCase):
    def test_clean_board_passes_all_four_rules(self) -> None:
        section = verify.evaluate_global_rules(board_snap())
        self.assertEqual(section["state"], "PASS", section)
        self.assertEqual([r["rule"] for r in section["results"]], [
            "power_ground_short", "single_endpoint_net", "reference_unique", "net_name_conflict"
        ])

    def test_power_ground_short_detected_from_block_ports(self) -> None:
        snap = board_snap()
        # Merge the labels so VIN (3V3, supply) and GND (ground) resolve to one identity.
        merged = snap["nets"][0]
        merged["labels"] = sorted(set(merged["labels"] + ["3V3", "GND"]))
        section = verify.evaluate_global_rules(snap)
        result = next(r for r in section["results"] if r["rule"] == "power_ground_short")
        self.assertEqual(result["state"], "FAIL")
        self.assertTrue(result["evidence"]["shorts"])
        self.assertEqual(section["state"], "FAIL")

    def test_power_ground_short_skips_without_blocks(self) -> None:
        snap = make_snap(BOARD_PARTS, blocks=None)
        section = verify.evaluate_global_rules(snap)
        result = next(r for r in section["results"] if r["rule"] == "power_ground_short")
        self.assertEqual(result["state"], "SKIP")
        self.assertEqual(result["capability"], "blocks.ports")

    def test_single_endpoint_net_duplicate_ref_and_label_conflict(self) -> None:
        snap = make_snap({"TP1": [("1", "SOLO")], "R1": [("1", "A"), ("2", "B")], "R2": [("1", "A"), ("2", "B")]})
        section = verify.evaluate_global_rules(snap, blocks={"version": 1, "blocks": []})
        results = {r["rule"]: r for r in section["results"]}
        self.assertEqual(results["single_endpoint_net"]["state"], "FAIL")
        self.assertEqual(results["single_endpoint_net"]["evidence"]["singles"][0]["label"], "SOLO")
        self.assertEqual(results["reference_unique"]["state"], "PASS")
        snap["components"].append(dict(snap["components"][0]))
        section = verify.evaluate_global_rules(snap, blocks={"version": 1, "blocks": []})
        results = {r["rule"]: r for r in section["results"]}
        self.assertEqual(results["reference_unique"]["state"], "FAIL")
        self.assertIn("TP1", results["reference_unique"]["evidence"]["duplicates"])
        # conflict: a pin claims a label whose identity differs from the pin's resolved net
        snap2 = board_snap()
        snap2["pins"][0]["net"] = "sha256:" + "f" * 64
        section = verify.evaluate_global_rules(snap2)
        result = next(r for r in section["results"] if r["rule"] == "net_name_conflict")
        self.assertEqual(result["state"], "FAIL")
        self.assertTrue(result["evidence"]["conflicts"])


class IntentRegressionTest(unittest.TestCase):
    def test_intent_section_passes_on_compliant_board(self) -> None:
        section = verify.evaluate_intent_section(INDICATOR_BLOCKS, board_snap())
        self.assertEqual(section["state"], "PASS", section)
        self.assertEqual(section["summary"]["total"], 2)
        self.assertEqual(section["summary"]["pass"], 2)

    def test_intent_section_fails_when_led_bypasses_resistor(self) -> None:
        parts = dict(BOARD_PARTS)
        parts["LED1"] = [("1", "3V3", "A"), ("2", "GND", "K")]
        parts["R1"] = [("1", "LED_A"), ("2", "3V3")]
        parts["TP9"] = [("1", "LED_A")]  # keep LED_A a net with 1 endpoint is fine for this section
        snap = make_snap(parts, blocks=INDICATOR_BLOCKS)
        section = verify.evaluate_intent_section(INDICATOR_BLOCKS, snap)
        self.assertEqual(section["state"], "FAIL")
        current = next(r for r in section["results"] if r["require"] == "current_limit")
        self.assertEqual(current["state"], "FAIL")

    def test_blocks_lint_error_fails_intent_section(self) -> None:
        bad = {"version": 1, "blocks": [{"id": "B", "members": ["NOPE"], "requires": []}]}
        section = verify.evaluate_intent_section(bad, board_snap())
        self.assertEqual(section["state"], "FAIL")
        self.assertIn("blocks lint failed", section["reason"])

    def test_regression_section_pass_and_fail(self) -> None:
        suite = {
            "version": 1,
            "suite": "t",
            "tests": [
                {"id": "RG-1", "assert": {"type": "pin_connected", "pin": "R1.2", "net": "3V3"}},
            ],
        }
        section = verify.evaluate_regression_section(suite, board_snap())
        self.assertEqual(section["state"], "PASS")
        bad_parts = dict(BOARD_PARTS)
        bad_parts["R1"] = [("1", "LED_A"), ("2", "GND")]
        section = verify.evaluate_regression_section(suite, make_snap(bad_parts, blocks=INDICATOR_BLOCKS))
        self.assertEqual(section["state"], "FAIL")
        empty = verify.evaluate_regression_section(None, board_snap())
        self.assertEqual(empty["state"], "SKIP")


class ProtectedTest(unittest.TestCase):
    def _changeset(self, snap: dict) -> dict:
        return base_changeset(
            snap,
            [
                {
                    "seq": 1,
                    "op": "ensure_component",
                    "ref": "LED2",
                    "name": "KT-0603R",
                    "at": [600, 400],
                }
            ],
            protectedObjects=[
                {"kind": "footprint", "ref": "J1"},
                {"kind": "net", "anchor": "R1.2"},
                {"kind": "no_connect"},
                {"kind": "board_outline"},
            ],
        )

    def test_protected_objects_pass_and_board_outline_skips(self) -> None:
        before = board_snap()
        after = board_snap()
        section = verify.check_protected(before, after, self._changeset(before)["protectedObjects"])
        states = [(r["kind"], r["state"]) for r in section["results"]]
        self.assertEqual(
            states,
            [("footprint", "PASS"), ("net", "PASS"), ("no_connect", "PASS"), ("board_outline", "SKIP")],
        )
        self.assertEqual(section["state"], "SKIP")
        self.assertTrue(section["protectedHash"]["selected"]["equal"])
        self.assertEqual(section["degraded"][0]["capability"], "pcb.readonly")

    def test_protected_board_outline_passes_when_capability_available(self) -> None:
        before = board_snap()
        caps = {"capabilities": {"pcb.readonly": {"state": "available", "critical": False}}}
        section = verify.check_protected(
            before, board_snap(), self._changeset(before)["protectedObjects"], capabilities=caps
        )
        self.assertEqual(section["state"], "PASS")
        self.assertEqual(section["degraded"], [])

    def test_protected_footprint_change_fails(self) -> None:
        before = board_snap()
        after = board_snap(footprints={"J1": "USB-C-ALT"})
        section = verify.check_protected(before, after, [{"kind": "footprint", "ref": "J1"}])
        self.assertEqual(section["state"], "FAIL")
        self.assertEqual(section["results"][0]["state"], "FAIL")
        self.assertFalse(section["protectedHash"]["selected"]["equal"])

    def test_protected_net_anchor_change_fails(self) -> None:
        before = board_snap()
        parts = dict(BOARD_PARTS)
        parts["R1"] = [("1", "LED_A"), ("2", "GND")]  # R1.2 moved from 3V3 to GND
        after = make_snap(parts, blocks=INDICATOR_BLOCKS)
        section = verify.check_protected(before, after, [{"kind": "net", "anchor": "R1.2"}])
        self.assertEqual(section["state"], "FAIL")


class FourLayerDiffTest(unittest.TestCase):
    def _after_with_led2(self):
        parts = dict(BOARD_PARTS)
        parts["LED2"] = [("1", "LED2_A", "A"), ("2", "GND", "K")]
        parts["R10"] = [("1", "3V3"), ("2", "LED2_A")]
        blocks_after = {
            "version": 1,
            "blocks": [
                dict(INDICATOR_BLOCKS["blocks"][0], members=["R1", "LED1", "LED2", "R10"]),
                INDICATOR_BLOCKS["blocks"][1],
            ],
        }
        files = [
            {"path": "board.eprj3", "size": 1700, "sha256": "b" * 64},
            {"path": "sch/Schematic1/P1.esch2", "size": 520000, "sha256": "c" * 64},
            {"path": "pcb/PCB1.epcb2", "size": 30814, "sha256": "d" * 64},
        ]
        return make_snap(parts, blocks=blocks_after, files=files)

    def test_four_layers_are_present_and_localize_changes(self) -> None:
        files_before = [
            {"path": "board.eprj3", "size": 1700, "sha256": "a" * 64},
            {"path": "sch/Schematic1/P1.esch2", "size": 520000, "sha256": "c" * 64},
            {"path": "pcb/PCB1.epcb2", "size": 30814, "sha256": "d" * 64},
        ]
        before = board_snap(files=files_before)
        after = self._after_with_led2()
        blocks_after = changeset.apply_block_updates(
            INDICATOR_BLOCKS, [{"block": "POWER_INDICATOR", "addMembers": ["LED2", "R10"]}]
        )
        diff = verify.four_layer_diff(
            before, after, before_blocks=INDICATOR_BLOCKS, after_blocks=blocks_after
        )
        self.assertEqual(diff["file"]["files"]["changed"], ["board.eprj3"])
        self.assertEqual(diff["file"]["files"]["unchanged"], ["pcb/PCB1.epcb2", "sch/Schematic1/P1.esch2"])
        self.assertTrue(diff["file"]["raw"]["equal"] is False)
        self.assertEqual(diff["object"]["components"]["added"], ["LED2", "R10"])
        self.assertEqual(diff["electrical"]["bomDelta"]["add"], 2)
        self.assertFalse(diff["electrical"]["semanticHash"]["equal"])
        self.assertEqual(diff["intent"]["states"], {"before": "PASS", "after": "PASS"})
        self.assertEqual(diff["intent"]["changedRequires"], [])
        self.assertEqual(diff["intent"]["blocksAfter"], ["POWER_INDICATOR", "POWER_INPUT"])

    def test_intent_layer_reports_require_state_changes(self) -> None:
        before = board_snap()
        parts = dict(BOARD_PARTS)
        parts["LED1"] = [("1", "3V3", "A"), ("2", "GND", "K")]
        after = make_snap(parts, blocks=INDICATOR_BLOCKS)
        diff = verify.four_layer_diff(
            before, after, before_blocks=INDICATOR_BLOCKS, after_blocks=INDICATOR_BLOCKS
        )
        changed = {c["require"]: c for c in diff["intent"]["changedRequires"]}
        self.assertIn("POWER_INDICATOR.current_limit", changed)
        self.assertEqual(changed["POWER_INDICATOR.current_limit"]["before"], "PASS")
        self.assertEqual(changed["POWER_INDICATOR.current_limit"]["after"], "FAIL")


class ReadbackProofTest(unittest.TestCase):
    def _after_all_ops(self):
        parts = {
            "R1": [("1", "LED_A"), ("2", "3V3")],
            "LED1": [("1", "LED_A", "A"), ("2", "GND", "K")],
            "LED2": [("1", "3V3", "A"), ("2", "GND", "K")],
            "C9": [("1", "3V3"), ("2", "GND")],
            "J1": [("1", "VBUS"), ("2", "GND")],
            "D1": [("1", "VBUS"), ("2", "GND", "K")],
        }
        return make_snap(parts, blocks=INDICATOR_BLOCKS)

    def test_all_seven_ops_readback(self) -> None:
        before = board_snap()
        after = self._after_all_ops()
        ops = [
            {"seq": 1, "op": "ensure_component", "ref": "LED2", "name": "MPN-LED2", "at": [10, 10]},
            {"seq": 2, "op": "remove_component", "ref": "TP1", "withWires": True},
            {"seq": 3, "op": "set_property", "ref": "R1", "properties": {"Value": "2kΩ"}},
            {"seq": 4, "op": "replace_component", "ref": "LED1", "name": "MPN-LED1"},
            {"seq": 5, "op": "ensure_connection", "from": "LED2.1", "net": "3V3"},
            {"seq": 6, "op": "ensure_connection", "from": "LED2.1", "to": "R1.2"},
            {"seq": 7, "op": "disconnect_pin", "pin": "D1.1"},
            {"seq": 8, "op": "ensure_net_label", "net": "LED_A", "at": [0, 0]},
        ]
        # TP1 absent in after; LED2 present; R1 value default is None → mismatch expected, so give value map
        after = self._after_all_ops()
        cs = base_changeset(before, ops)
        proof = verify.readback_proof(cs, before, after)
        by_seq = {r["seq"]: r for r in proof["operations"]}
        self.assertEqual(by_seq[1]["state"], "PASS", by_seq[1])
        self.assertEqual(by_seq[2]["state"], "PASS", by_seq[2])
        self.assertEqual(by_seq[3]["state"], "FAIL")  # R1 has no Value in the fixture
        self.assertEqual(by_seq[4]["state"], "PASS", by_seq[4])
        self.assertEqual(by_seq[5]["state"], "PASS", by_seq[5])
        self.assertEqual(by_seq[6]["state"], "PASS", by_seq[6])
        self.assertEqual(by_seq[7]["state"], "FAIL")  # D1.1 is still on VBUS in after
        self.assertEqual(by_seq[8]["state"], "PASS", by_seq[8])
        self.assertEqual(proof["state"], "FAIL")

    def test_readback_pass_with_value_and_primitive_id(self) -> None:
        before = board_snap(value={"R1": "1kΩ"})
        parts = dict(BOARD_PARTS)
        parts["LED2"] = [("1", "3V3", "A"), ("2", "GND", "K")]
        after = make_snap(parts, blocks=INDICATOR_BLOCKS, value={"R1": "2kΩ"})
        ops = [
            {"seq": 1, "op": "ensure_component", "ref": "LED2", "name": "MPN-LED2", "at": [1, 1]},
            {"seq": 2, "op": "set_property", "ref": "R1", "properties": {"Value": "2kΩ"}},
            {"seq": 3, "op": "replace_component", "ref": "LED1", "name": "MPN-LED1"},
            {"seq": 4, "op": "ensure_connection", "from": "LED2.1", "net": "3V3"},
        ]
        proof = verify.readback_proof(base_changeset(before, ops), before, after)
        self.assertEqual(proof["state"], "PASS", proof)
        self.assertTrue(proof["allObserved"])
        # primitiveId preserved for replace, also recorded for the connection
        self.assertTrue(proof["operations"][2]["evidence"]["primitiveIdPreserved"])

    def test_readback_unknown_property_is_skip_not_pass(self) -> None:
        before = board_snap()
        after = board_snap()
        op = {"seq": 1, "op": "set_property", "ref": "R1", "properties": {"Tolerance": "1%"}}
        proof = verify.readback_proof(base_changeset(before, [op]), before, after)
        self.assertEqual(proof["state"], "SKIP")
        self.assertEqual(proof["operations"][0]["state"], "SKIP")
        self.assertEqual(proof["operations"][0]["evidence"]["unverifiableProperties"], ["Tolerance"])

    def test_readback_replace_that_changes_primitive_id_fails(self) -> None:
        before = board_snap()
        after = board_snap()
        after["components"][0]["primitiveId"] = "pid-changed"  # R1
        op = {"seq": 1, "op": "replace_component", "ref": "R1", "name": "MPN-R1"}
        proof = verify.readback_proof(base_changeset(before, [op]), before, after)
        self.assertEqual(proof["state"], "FAIL")
        self.assertFalse(proof["operations"][0]["evidence"]["primitiveIdPreserved"])

    def test_readback_connection_conflict_fails(self) -> None:
        before = board_snap()
        after = board_snap()
        op = {"seq": 1, "op": "ensure_connection", "from": "R1.2", "net": "GND"}  # R1.2 is on 3V3
        proof = verify.readback_proof(base_changeset(before, [op]), before, after)
        self.assertEqual(proof["state"], "FAIL")

    def test_readback_disconnect_superseded_by_reconnect_passes(self) -> None:
        # T3 pattern: move a pin to another rail = disconnect_pin + ensure_connection.
        # The disconnect's post-state (pin unconnected) is overwritten by the reconnect,
        # so it is checked for applicability; the reconnect keeps the final-state check.
        before = board_snap()
        parts = dict(BOARD_PARTS)
        parts["R1"] = [("1", "LED_A"), ("2", "GND")]  # R1.2 moved 3V3 -> GND
        after = make_snap(parts, blocks=INDICATOR_BLOCKS)
        ops = [
            {"seq": 1, "op": "disconnect_pin", "pin": "R1.2"},
            {"seq": 2, "op": "ensure_connection", "from": "R1.2", "net": "GND"},
        ]
        proof = verify.readback_proof(base_changeset(before, ops), before, after)
        self.assertEqual(proof["state"], "PASS", proof)
        self.assertTrue(proof["allObserved"])
        self.assertEqual(proof["operations"][0]["state"], "PASS")
        self.assertEqual(proof["operations"][0]["evidence"]["supersededBy"], 2)
        self.assertEqual(proof["operations"][1]["state"], "PASS")

    def test_readback_reconnect_lie_still_fails(self) -> None:
        # disconnect + reconnect declared, but the pin was never actually moved:
        # the reconnect's final-state check must anchor reality and FAIL.
        before = board_snap()
        after = board_snap()  # R1.2 still on 3V3 in reality
        ops = [
            {"seq": 1, "op": "disconnect_pin", "pin": "R1.2"},
            {"seq": 2, "op": "ensure_connection", "from": "R1.2", "net": "GND"},
        ]
        proof = verify.readback_proof(base_changeset(before, ops), before, after)
        self.assertEqual(proof["state"], "FAIL")
        self.assertEqual(proof["operations"][0]["state"], "PASS")  # applicability only
        self.assertEqual(proof["operations"][1]["state"], "FAIL")

    def test_readback_remove_superseded_by_reensure_passes(self) -> None:
        before = board_snap()
        after = board_snap()  # C9 re-ensured with the same library target
        ops = [
            {"seq": 1, "op": "remove_component", "ref": "C9", "withWires": True},
            {"seq": 2, "op": "ensure_component", "ref": "C9", "name": "MPN-C9", "at": [1, 1]},
        ]
        proof = verify.readback_proof(base_changeset(before, ops), before, after)
        self.assertEqual(proof["state"], "PASS", proof)
        self.assertEqual(proof["operations"][0]["evidence"]["supersededBy"], 2)
        self.assertEqual(proof["operations"][1]["state"], "PASS")

    def test_readboard_superseded_unknown_object_fails(self) -> None:
        # a disconnect of a pin that never existed, even superseded, must FAIL
        before = board_snap()
        parts = dict(BOARD_PARTS)
        parts["R1"] = [("1", "LED_A"), ("2", "GND")]
        after = make_snap(parts, blocks=INDICATOR_BLOCKS)
        ops = [
            {"seq": 1, "op": "disconnect_pin", "pin": "R9.9"},
            {"seq": 2, "op": "ensure_connection", "from": "R9.9", "net": "GND"},
        ]
        proof = verify.readback_proof(base_changeset(before, ops), before, after)
        self.assertEqual(proof["state"], "FAIL")
        self.assertEqual(proof["operations"][0]["state"], "FAIL")


class VerifySnapshotsTest(unittest.TestCase):
    def _after(self):
        parts = dict(BOARD_PARTS)
        parts["LED2"] = [("1", "LED2_A", "A"), ("2", "GND", "K")]
        parts["R10"] = [("1", "3V3"), ("2", "LED2_A")]
        return make_snap(parts, blocks=INDICATOR_BLOCKS)

    def _changeset(self, before, after):
        return base_changeset(
            before,
            [
                {"seq": 1, "op": "ensure_component", "ref": "LED2", "name": "MPN-LED2", "at": [500, 300]},
                {"seq": 2, "op": "ensure_component", "ref": "R10", "name": "MPN-R10", "at": [480, 300]},
                {"seq": 3, "op": "ensure_connection", "from": "R10.1", "net": "3V3"},
                {"seq": 4, "op": "ensure_connection", "from": "R10.2", "net": "LED2_A"},
                {"seq": 5, "op": "ensure_connection", "from": "LED2.1", "net": "LED2_A"},
                {"seq": 6, "op": "ensure_connection", "from": "LED2.2", "net": "GND"},
            ],
            blockUpdates=[{"block": "POWER_INDICATOR", "addMembers": ["LED2", "R10"]}],
            protectedObjects=[{"kind": "footprint", "ref": "J1"}, {"kind": "board_outline"}],
            postconditions=[{"type": "nets_changed", "expect": {"added": 3, "removed": 2}}],
        )

    def test_full_verify_with_trace(self) -> None:
        before = board_snap()
        after = self._after()
        cs = self._changeset(before, after)
        suite = {
            "version": 1,
            "suite": "t",
            "tests": [
                {"id": "RG-R1", "assert": {"type": "pin_connected", "pin": "R1.2", "net": "3V3"}},
            ],
        }
        result = verify.verify_snapshots(
            after,
            before=before,
            changeset=cs,
            suite=suite,
            checks=["intent", "regression", "global", "protected", "diff", "trace"],
            trace=True,
        )
        # board_outline is non-critical SKIP → overall SKIP (exit 2), everything else PASS
        self.assertEqual(result["summary"]["intent"], "PASS", result["sections"]["intent"])
        self.assertEqual(result["summary"]["regression"], "PASS")
        self.assertEqual(result["summary"]["global"], "PASS")
        self.assertEqual(result["summary"]["protected"], "SKIP")
        self.assertEqual(result["summary"]["diff"], "PASS")
        self.assertEqual(result["summary"]["trace"], "PASS", result["trace"])
        self.assertEqual(result["state"], "SKIP")
        self.assertEqual(result["exitCode"], errors.EXIT_BLOCKED)
        self.assertTrue(result["evidence"]["bom"]["delta"]["add"] == 2)
        self.assertEqual(result["trace"]["files"]["readback"], "readback.json")
        self.assertEqual(result["degraded"][0]["capability"], "pcb.readonly")

    def test_direct_led_across_rail_is_rejected_like_t1_round1(self) -> None:
        before = board_snap()
        parts = dict(BOARD_PARTS)
        parts["LED2"] = [("1", "3V3", "A"), ("2", "GND", "K")]
        after = make_snap(parts, blocks=INDICATOR_BLOCKS)
        cs = base_changeset(
            before,
            [
                {"seq": 1, "op": "ensure_component", "ref": "LED2", "name": "MPN-LED2", "at": [1, 1]},
                {"seq": 2, "op": "ensure_connection", "from": "LED2.1", "net": "3V3"},
                {"seq": 3, "op": "ensure_connection", "from": "LED2.2", "net": "GND"},
            ],
            blockUpdates=[{"block": "POWER_INDICATOR", "addMembers": ["LED2"]}],
        )
        result = verify.verify_snapshots(after, before=before, changeset=cs, checks=["intent"])
        self.assertEqual(result["state"], "FAIL")
        current = next(
            r for r in result["sections"]["intent"]["results"] if r["require"] == "current_limit"
        )
        self.assertEqual(current["state"], "FAIL")

    def test_trace_fails_on_netlist_expectation_mismatch(self) -> None:
        before = board_snap()
        after = self._after()
        cs = self._changeset(before, after)
        cs["postconditions"] = [{"type": "nets_changed", "expect": {"added": 5, "removed": 0}}]
        result = verify.verify_snapshots(after, before=before, changeset=cs, checks=["trace"], trace=True)
        self.assertEqual(result["state"], "FAIL")
        self.assertEqual(result["sections"]["trace"]["proofs"]["netlist"]["state"], "FAIL")
        self.assertEqual(result["exitCode"], errors.EXIT_FAIL)

    def test_trace_requires_changeset_and_baseline(self) -> None:
        with self.assertRaises(errors.EirError) as ctx:
            verify.verify_snapshots(board_snap(), checks=["trace"], trace=True)
        self.assertEqual(ctx.exception.code, errors.E_INVALID_INPUT)
        self.assertEqual(ctx.exception.exit_code, errors.EXIT_INVALID_INPUT)

    def test_critical_skip_blocks_overall(self) -> None:
        blocks = {
            "version": 1,
            "blocks": [
                {
                    "id": "POWER_INDICATOR",
                    "members": ["R1", "LED1"],
                    "ports": [{"id": "VIN", "net": "3V3", "role": "supply"}, {"id": "GND", "net": "GND", "role": "ground"}],
                    "requires": [
                        {
                            "id": "netlist_backed",
                            "assert": {
                                "type": "nets_not_equivalent",
                                "a": {"port": "VIN"},
                                "b": {"port": "GND"},
                                "capability": "netlist.export",
                            },
                        }
                    ],
                }
            ],
        }
        capabilities = {
            "schema": "capabilities/1",
            "capabilities": {
                "netlist.export": {"state": "unavailable", "critical": True, "reason": "injected"},
                "pcb.readonly": {"state": "unavailable", "critical": False, "reason": "alpha"},
            },
        }
        snap = make_snap(BOARD_PARTS, blocks=blocks)
        result = verify.verify_snapshots(snap, blocks=blocks, capabilities=capabilities, checks=["intent"])
        self.assertEqual(result["sections"]["intent"]["state"], "SKIP")
        req = result["sections"]["intent"]["results"][0]
        self.assertEqual(req["state"], "SKIP")
        self.assertEqual(req["capability"], "netlist.export")
        self.assertEqual(result["state"], "BLOCKED")
        self.assertEqual(result["exitCode"], errors.EXIT_BLOCKED)
        self.assertTrue(any(d["capability"] == "netlist.export" for d in result["degraded"]))
        self.assertEqual(result["blockedBy"]["criticalSkips"][0]["capability"], "netlist.export")

    def test_non_critical_skip_is_skip_not_blocked(self) -> None:
        capabilities = {
            "capabilities": {
                "netlist.export": {"state": "unavailable", "critical": False},
            }
        }
        blocks = {
            "version": 1,
            "blocks": [
                {
                    "id": "POWER_INDICATOR",
                    "members": ["R1", "LED1"],
                    "ports": [{"id": "VIN", "net": "3V3", "role": "supply"}, {"id": "GND", "net": "GND", "role": "ground"}],
                    "requires": [
                        {
                            "id": "netlist_backed",
                            "assert": {
                                "type": "nets_not_equivalent",
                                "a": {"port": "VIN"},
                                "b": {"port": "GND"},
                                "capability": "netlist.export",
                            },
                        }
                    ],
                }
            ],
        }
        snap = make_snap(BOARD_PARTS, blocks=blocks)
        result = verify.verify_snapshots(snap, blocks=blocks, capabilities=capabilities, checks=["intent"])
        self.assertEqual(result["state"], "SKIP")
        self.assertEqual(result["exitCode"], errors.EXIT_BLOCKED)
        self.assertEqual(result["blockedBy"]["criticalSkips"], [])

    def test_unknown_check_rejected(self) -> None:
        with self.assertRaises(errors.EirError):
            verify.verify_snapshots(board_snap(), checks=["bogus"])


class ReportWriterTest(unittest.TestCase):
    def _report(self):
        before = board_snap()
        parts = dict(BOARD_PARTS)
        parts["LED2"] = [("1", "LED2_A", "A"), ("2", "GND", "K")]
        parts["R10"] = [("1", "3V3"), ("2", "LED2_A")]
        after = make_snap(parts, blocks=INDICATOR_BLOCKS)
        cs = base_changeset(
            before,
            [
                {"seq": 1, "op": "ensure_component", "ref": "LED2", "name": "MPN-LED2", "at": [1, 1]},
                {"seq": 2, "op": "ensure_component", "ref": "R10", "name": "MPN-R10", "at": [1, 1]},
                {"seq": 3, "op": "ensure_connection", "from": "R10.1", "net": "3V3"},
                {"seq": 4, "op": "ensure_connection", "from": "R10.2", "net": "LED2_A"},
                {"seq": 5, "op": "ensure_connection", "from": "LED2.1", "net": "LED2_A"},
                {"seq": 6, "op": "ensure_connection", "from": "LED2.2", "net": "GND"},
            ],
            request="<script>alert('x')</script> 加指示灯",
            protectedObjects=[{"kind": "footprint", "ref": "J1"}],
            blockUpdates=[{"block": "POWER_INDICATOR", "addMembers": ["LED2", "R10"]}],
        )
        suite = {"version": 1, "suite": "t", "tests": [{"id": "RG-R1", "assert": {"type": "pin_connected", "pin": "R1.2", "net": "3V3"}}]}
        return verify.verify_snapshots(
            after, before=before, changeset=cs, suite=suite,
            checks=["intent", "regression", "global", "protected", "diff", "trace"], trace=True,
        )

    def test_write_verify_report_outputs_all_files(self) -> None:
        result = self._report()
        self.assertEqual(result["state"], "PASS", result["summary"])
        with tempfile.TemporaryDirectory() as tmp:
            paths = report.write_report(result, tmp)
            for key in ("json", "md", "html", "junit", "trace.readback", "trace.hash", "trace.netlist"):
                self.assertIn(key, paths)
                self.assertTrue(Path(paths[key]).is_file(), key)
            payload = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))
            self.assertEqual(payload["schema"], "verify/v1")
            self.assertEqual(payload["trace"]["files"], {"readback": "readback.json", "hash": "hashes.json", "netlist": "netlist.diff.json"})
            hashes = json.loads(Path(paths["trace.hash"]).read_text(encoding="utf-8"))
            self.assertTrue(hashes["baselineMatches"])
            md = Path(paths["md"]).read_text(encoding="utf-8")
            self.assertIn("四层差异", md)
            self.assertIn("三证", md)
            html_text = Path(paths["html"]).read_text(encoding="utf-8")
            self.assertIn("<!DOCTYPE html>", html_text)
            self.assertNotIn("<script>alert", html_text)
            self.assertNotIn("src=\"http", html_text)
            self.assertNotIn("href=\"http", html_text)
            self.assertIn("&lt;script&gt;", html_text)
            tree = ET.parse(paths["junit"])
            root = tree.getroot()
            self.assertEqual(root.tag, "testsuites")
            suite_el = root.find("testsuite")
            self.assertEqual(int(suite_el.attrib["failures"]), 0)
            names = [tc.attrib["name"] for tc in suite_el.findall("testcase")]
            self.assertIn("current_limit", names)
            self.assertIn("RG-R1", names)
            self.assertIn("readback", names)

    def test_golden_and_matrix_writers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            golden_doc = {
                "schema": "golden/v1",
                "state": "PASS",
                "ok": True,
                "project": {"friendlyName": "board"},
                "hashes": {"before": {"raw": "r1", "semantic": "s1", "intent": "i1", "protected": "p1"}, "after": {"raw": "r2", "semantic": "s1", "intent": "i1", "protected": "p1"}},
                "hashEquality": {"raw": False, "semantic": True, "intent": True, "protected": True},
                "semanticEqual": True,
                "rawEqual": False,
                "writtenBack": {"ok": True, "written": 3, "saveOk": True, "persist": {"ok": True}},
                "differences": [],
                "rawFileDiff": {"files": {"changed": ["board.eprj3"]}},
            }
            paths = report.write_report(golden_doc, tmp)
            self.assertTrue(Path(paths["json"]).is_file())
            self.assertIn("semantic_hash 不变", Path(paths["md"]).read_text(encoding="utf-8"))
            matrix_doc = {
                "schema": "matrix/v1",
                "state": "PASS",
                "ok": True,
                "commit": "abc123",
                "caseSet": {"hash": "sha256:x"},
                "providers": [{"id": "p1", "name": "P1", "version": "1.0", "kind": "reference", "type": "builtin-template"}],
                "cells": [{"case": "T1", "provider": "p1", "providerName": "P1", "providerVersion": "1.0", "kind": "reference", "state": "PASSED", "expected": {"state": "PASSED"}, "passed": True, "rounds": 2, "exitCode": 0, "durationMs": 12}],
                "summary": {"total": 1, "passed": 1, "providersPassedAllCases": ["p1"], "minProviders": 1, "baselineMet": True, "bonusMet": False},
                "logs": [],
            }
            paths = report.write_report(matrix_doc, tmp)
            self.assertTrue(Path(paths["html"]).is_file())
            self.assertIn("P1", Path(paths["md"]).read_text(encoding="utf-8"))


class VerifyCliTest(unittest.TestCase):
    def _write(self, tmp: Path, name: str, payload: dict) -> Path:
        path = tmp / name
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def test_offline_verify_cli_pass_with_out(self) -> None:
        before = board_snap()
        parts = dict(BOARD_PARTS)
        parts["LED2"] = [("1", "LED2_A", "A"), ("2", "GND", "K")]
        parts["R10"] = [("1", "3V3"), ("2", "LED2_A")]
        after = make_snap(parts, blocks=INDICATOR_BLOCKS)
        cs = base_changeset(
            before,
            [
                {"seq": 1, "op": "ensure_component", "ref": "LED2", "name": "MPN-LED2", "at": [1, 1]},
                {"seq": 2, "op": "ensure_component", "ref": "R10", "name": "MPN-R10", "at": [1, 1]},
                {"seq": 3, "op": "ensure_connection", "from": "R10.1", "net": "3V3"},
                {"seq": 4, "op": "ensure_connection", "from": "R10.2", "net": "LED2_A"},
                {"seq": 5, "op": "ensure_connection", "from": "LED2.1", "net": "LED2_A"},
                {"seq": 6, "op": "ensure_connection", "from": "LED2.2", "net": "GND"},
            ],
            protectedObjects=[{"kind": "footprint", "ref": "J1"}],
            blockUpdates=[{"block": "POWER_INDICATOR", "addMembers": ["LED2", "R10"]}],
        )
        suite = {"version": 1, "suite": "t", "tests": [{"id": "RG-R1", "assert": {"type": "pin_connected", "pin": "R1.2", "net": "3V3"}}]}
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            b = self._write(tmp, "before.json", before)
            a = self._write(tmp, "after.json", after)
            c = self._write(tmp, "cs.json", cs)
            s = tmp / "tests.yaml"
            s.write_text(json.dumps(suite), encoding="utf-8")
            out_dir = tmp / "out"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main([
                    "verify", "--after", str(a), "--baseline", str(b), "--changeset", str(c),
                    "--suite", str(s), "--trace", "--out", str(out_dir),
                ])
            self.assertEqual(code, errors.EXIT_OK)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["state"], "PASS")
            self.assertTrue((out_dir / "report.html").is_file())
            self.assertTrue((out_dir / "junit.xml").is_file())
            self.assertTrue((out_dir / "readback.json").is_file())

            # markdown format
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["verify", "--after", str(a), "--baseline", str(b), "--changeset", str(c), "--format", "md"])
            self.assertEqual(code, errors.EXIT_OK)
            self.assertIn("# eir verify", buf.getvalue())

    def test_protected_check_only_cli(self) -> None:
        before = board_snap()
        after = make_snap(dict(BOARD_PARTS), blocks=INDICATOR_BLOCKS, footprints={"J1": "USB-C-NEW"})
        cs = base_changeset(before, [{"seq": 1, "op": "ensure_component", "ref": "X1", "name": "X", "at": [0, 0]}], protectedObjects=[{"kind": "footprint", "ref": "J1"}])
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            a = self._write(tmp, "after.json", after)
            b = self._write(tmp, "before.json", before)
            c = self._write(tmp, "cs.json", cs)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["verify", "--after", str(a), "--baseline", str(b), "--changeset", str(c), "--check", "protected"])
            self.assertEqual(code, errors.EXIT_FAIL)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["checks"], ["protected"])
            self.assertEqual(payload["sections"]["protected"]["results"][0]["state"], "FAIL")

    def test_cli_input_errors(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["verify"])
        self.assertEqual(code, errors.EXIT_INVALID_INPUT)
        self.assertEqual(json.loads(buf.getvalue())["error"]["code"], errors.E_INVALID_INPUT)

        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            a = self._write(tmp, "after.json", board_snap())
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["verify", "--after", str(a), "--check", "protected"])
            self.assertEqual(code, errors.EXIT_INVALID_INPUT)
            self.assertEqual(json.loads(buf.getvalue())["error"]["code"], errors.E_INVALID_INPUT)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["verify", "--project", "definitely/missing/project"])
            self.assertEqual(code, errors.EXIT_INVALID_INPUT)
            self.assertEqual(json.loads(buf.getvalue())["error"]["code"], errors.E_PROJECT_NOT_FOUND)

    def test_snapshot_files_manifest_round_trip(self) -> None:
        # take_snapshot fills files; build_snapshot stays backward compatible
        snap = snapshot.build_snapshot(
            project_meta={"projectId": "p"},
            schematic={"name": "S", "page": "P1"},
            source_components=[],
            netlist_components={},
            blocks=None,
            raw_hash_value="sha256:" + "0" * 64,
            files=[{"path": "board.eprj3", "size": 2, "sha256": "a" * 64}],
        )
        self.assertEqual(snap["files"][0]["path"], "board.eprj3")
        bare = snapshot.build_snapshot(
            project_meta={"projectId": "p"},
            schematic={"name": "S", "page": "P1"},
            source_components=[],
            netlist_components={},
            blocks=None,
            raw_hash_value="sha256:" + "0" * 64,
        )
        self.assertEqual(bare["files"], [])


if __name__ == "__main__":
    unittest.main()
