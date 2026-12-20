"""Unit tests for changeset/v1 validation, preconditions, block updates and protected state."""
from __future__ import annotations

import copy
import unittest

from eir import changeset, errors, snapshot


def make_snapshot() -> dict:
    pins = [
        {"ref": "R1", "number": "1", "name": "1", "x": 0, "y": 0, "netLabel": "3V3", "net": None},
        {"ref": "R1", "number": "2", "name": "2", "x": 0, "y": 0, "netLabel": "LED_A", "net": None},
        {"ref": "LED1", "number": "1", "name": "A", "x": 0, "y": 0, "netLabel": "LED_A", "net": None},
        {"ref": "LED1", "number": "2", "name": "K", "x": 0, "y": 0, "netLabel": "GND", "net": None},
        {"ref": "BZ1", "number": "1", "name": "+", "x": 0, "y": 0, "netLabel": "3V3", "net": None},
        {"ref": "BZ1", "number": "2", "name": "NC", "x": 0, "y": 0, "netLabel": None, "net": None},
    ]
    by_label: dict[str, list[str]] = {}
    for p in pins:
        if p["netLabel"]:
            by_label.setdefault(p["netLabel"], []).append(f"{p['ref']}.{p['number']}")
    label_to_id: dict[str, str] = {}
    nets = []
    for label, eps in sorted(by_label.items()):
        ident = snapshot.net_identity(eps)
        label_to_id[label] = ident
        nets.append({"identity": ident, "label": label, "labels": [label], "endpoints": sorted(eps)})
    for p in pins:
        if p["netLabel"]:
            p["net"] = label_to_id[p["netLabel"]]
    components = [
        {
            "ref": "R1", "uniqueId": "gge1", "primitiveId": "pid-r1", "value": "1kΩ",
            "device": "dev-r", "deviceName": None, "symbol": "sym-r", "footprint": "fp-r0603",
            "footprintName": "0603", "manufacturerPart": "0603WAF1001T5E", "supplierPart": "C21190",
            "lcscPartName": "1kΩ", "at": [0, 0], "rotation": 0, "mirror": False, "pinNumbers": ["1", "2"],
        },
        {
            "ref": "LED1", "uniqueId": "gge2", "primitiveId": "pid-led1", "value": None,
            "device": "dev-led", "deviceName": None, "symbol": "sym-led", "footprint": "fp-led",
            "footprintName": "0603", "manufacturerPart": "KT-0603R", "supplierPart": "C2286",
            "lcscPartName": "LED", "at": [0, 0], "rotation": 0, "mirror": False, "pinNumbers": ["1", "2"],
        },
        {
            "ref": "BZ1", "uniqueId": "gge3", "primitiveId": "pid-bz1", "value": None,
            "device": "dev-bz", "deviceName": None, "symbol": "sym-bz", "footprint": "fp-bz",
            "footprintName": "BUZ", "manufacturerPart": "MLT-8530", "supplierPart": "C9900000449",
            "lcscPartName": "Buzzer", "at": [0, 0], "rotation": 0, "mirror": False, "pinNumbers": ["1", "2"],
        },
    ]
    blocks = {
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
                "requires": [],
            }
        ],
    }
    return {
        "schema": "snapshot/v1",
        "project": {"projectId": "proj-1", "friendlyName": "board", "name": "/board"},
        "schematic": {"name": "Schematic1", "page": "P1", "pageUuid": "p1"},
        "components": components,
        "pins": pins,
        "nets": nets,
        "blocks": blocks,
        "protected": [],
        "hashes": {
            "raw": "sha256:" + "1" * 64,
            "semantic": "sha256:" + "2" * 64,
            "intent": snapshot.hash_canonical(blocks),
            "protected": snapshot.hash_canonical([]),
        },
        "provenance": {},
    }


def make_changeset(snap: dict, **overrides) -> dict:
    doc = {
        "schema": "changeset/v1",
        "changesetId": "CS-TEST",
        "round": 1,
        "request": "add indicator",
        "baseline": {
            "projectId": snap["project"]["projectId"],
            **{k: snap["hashes"][k] for k in ("raw", "semantic", "intent", "protected")},
        },
        "preconditions": [{"type": "editor_active", "kind": "schematic"}],
        "operations": [
            {
                "seq": 1,
                "op": "ensure_component",
                "ref": "LED2",
                "name": "KT-0603R",
                "at": [600, 400],
            }
        ],
        "protectedObjects": [],
        "blockUpdates": [{"block": "POWER_INDICATOR", "addMembers": ["LED2"]}],
        "postconditions": [],
    }
    doc.update(overrides)
    return doc


class ValidationTests(unittest.TestCase):
    def test_valid_changeset_passes(self) -> None:
        snap = make_snapshot()
        changeset.validate(make_changeset(snap))

    def test_all_seven_ops_validate(self) -> None:
        ops = [
            {"seq": 1, "op": "ensure_component", "ref": "LED2", "name": "KT-0603R", "at": [1, 2]},
            {"seq": 2, "op": "remove_component", "ref": "R1", "withWires": True},
            {"seq": 3, "op": "set_property", "ref": "R1", "properties": {"Value": "2kΩ"}},
            {"seq": 4, "op": "replace_component", "ref": "R1", "name": "0603WAF1001T5E"},
            {"seq": 5, "op": "ensure_net_label", "net": "N1", "at": [3, 4]},
            {"seq": 6, "op": "ensure_connection", "from": "R1.1", "net": "3V3"},
            {"seq": 7, "op": "disconnect_pin", "pin": "R1.2"},
        ]
        doc = make_changeset(make_snapshot(), operations=ops)
        changeset.validate(doc)

    def test_schema_and_missing_sections(self) -> None:
        snap = make_snapshot()
        for bad in (
            {"schema": "changeset/v2"},
            {"operations": []},
            {"protectedObjects": None},
            {"blockUpdates": None},
            {"postconditions": None},
            {"round": 0},
        ):
            doc = make_changeset(snap, **bad)
            with self.subTest(bad=bad):
                with self.assertRaises(errors.EirError) as ctx:
                    changeset.validate(doc)
                self.assertEqual(ctx.exception.code, errors.E_CHANGESET_INVALID)

    def test_unknown_op_is_rejected_with_specific_code(self) -> None:
        doc = make_changeset(make_snapshot())
        doc["operations"] = [{"seq": 1, "op": "redraw_board", "ref": "U1"}]
        with self.assertRaises(errors.EirError) as ctx:
            changeset.validate(doc)
        self.assertEqual(ctx.exception.code, errors.E_OP_NOT_ALLOWED)

    def test_duplicate_seq_and_reserved_property_rejected(self) -> None:
        snap = make_snapshot()
        doc = make_changeset(
            snap,
            operations=[
                {"seq": 1, "op": "ensure_component", "ref": "LED2", "name": "KT-0603R", "at": [1, 2]},
                {"seq": 1, "op": "remove_component", "ref": "R1"},
            ],
        )
        with self.assertRaises(errors.EirError):
            changeset.validate(doc)
        doc = make_changeset(
            snap,
            operations=[{"seq": 1, "op": "set_property", "ref": "R1", "properties": {"Footprint": "X"}}],
        )
        with self.assertRaises(errors.EirError) as ctx:
            changeset.validate(doc)
        self.assertIn("reserved", ctx.exception.message)

    def test_invalid_connection_and_unknown_postcondition(self) -> None:
        snap = make_snapshot()
        doc = make_changeset(snap, operations=[{"seq": 1, "op": "ensure_connection", "from": "bad"}])
        with self.assertRaises(errors.EirError):
            changeset.validate(doc)
        doc = make_changeset(snap, postconditions=[{"type": "magic"}])
        with self.assertRaises(errors.EirError):
            changeset.validate(doc)


class PreconditionTests(unittest.TestCase):
    def test_matching_baseline_passes(self) -> None:
        snap = make_snapshot()
        changeset.check_preconditions(make_changeset(snap), snap)

    def test_baseline_hash_mismatch_is_drift(self) -> None:
        snap = make_snapshot()
        for key in ("raw", "semantic", "intent", "protected"):
            doc = make_changeset(snap)
            doc["baseline"][key] = "sha256:" + "0" * 64
            with self.subTest(key=key):
                with self.assertRaises(errors.EirError) as ctx:
                    changeset.check_preconditions(doc, snap)
                self.assertEqual(ctx.exception.code, errors.E_BASELINE_DRIFT)
                self.assertEqual(ctx.exception.exit_code, errors.EXIT_INVALID_INPUT)

    def test_project_id_mismatch_is_drift(self) -> None:
        snap = make_snapshot()
        doc = make_changeset(snap)
        doc["baseline"]["projectId"] = "other"
        with self.assertRaises(errors.EirError) as ctx:
            changeset.check_preconditions(doc, snap)
        self.assertEqual(ctx.exception.code, errors.E_BASELINE_DRIFT)

    def test_components_absent_and_present(self) -> None:
        snap = make_snapshot()
        doc = make_changeset(snap, preconditions=[{"type": "components_absent", "refs": ["R1"]}])
        with self.assertRaises(errors.EirError) as ctx:
            changeset.check_preconditions(doc, snap)
        self.assertEqual(ctx.exception.code, errors.E_PRECONDITION_FAILED)
        doc = make_changeset(snap, preconditions=[{"type": "components_present", "refs": ["NOPE"]}])
        with self.assertRaises(errors.EirError) as ctx:
            changeset.check_preconditions(doc, snap)
        self.assertEqual(ctx.exception.code, errors.E_PRECONDITION_FAILED)

    def test_capability_precondition_blocks_when_unknown(self) -> None:
        snap = make_snapshot()
        doc = make_changeset(snap, preconditions=[{"type": "capability_available", "name": "netlist.export"}])
        with self.assertRaises(errors.EirError) as ctx:
            changeset.check_preconditions(doc, snap)
        self.assertEqual(ctx.exception.code, errors.E_CAPABILITY_UNAVAILABLE)
        self.assertEqual(ctx.exception.exit_code, errors.EXIT_BLOCKED)
        caps = {"capabilities": {"netlist.export": {"state": "available"}}}
        changeset.check_preconditions(doc, snap, capabilities=caps)

    def test_orphan_component_requires_block_assignment(self) -> None:
        snap = make_snapshot()
        doc = make_changeset(snap, blockUpdates=[])
        with self.assertRaises(errors.EirError) as ctx:
            changeset.check_preconditions(doc, snap)
        self.assertEqual(ctx.exception.code, errors.E_ORPHAN_COMPONENT)
        self.assertEqual(ctx.exception.exit_code, errors.EXIT_INVALID_INPUT)

    def test_unknown_block_update_rejected_before_write(self) -> None:
        snap = make_snapshot()
        doc = make_changeset(snap, blockUpdates=[{"block": "NO_SUCH_BLOCK", "addMembers": ["LED2"]}])
        with self.assertRaises(errors.EirError) as ctx:
            changeset.check_preconditions(doc, snap)
        self.assertEqual(ctx.exception.code, errors.E_BLOCK_UNKNOWN)

    def test_existing_component_does_not_need_block_assignment(self) -> None:
        snap = make_snapshot()
        doc = make_changeset(
            snap,
            operations=[{"seq": 1, "op": "set_property", "ref": "R1", "properties": {"Value": "2kΩ"}}],
            blockUpdates=[],
        )
        changeset.check_preconditions(doc, snap)


class BlockAndProtectedTests(unittest.TestCase):
    def test_apply_block_updates_add_remove_and_remove_block(self) -> None:
        snap = make_snapshot()
        original = copy.deepcopy(snap["blocks"])
        updated = changeset.apply_block_updates(
            snap["blocks"],
            [
                {"block": "POWER_INDICATOR", "addMembers": ["R10", "LED2"]},
                {"block": "POWER_INDICATOR", "removeMembers": ["R1"]},
            ],
        )
        self.assertIn("R10", updated["blocks"][0]["members"])
        self.assertIn("LED2", updated["blocks"][0]["members"])
        self.assertNotIn("R1", updated["blocks"][0]["members"])
        self.assertEqual(snap["blocks"], original)  # input not mutated
        removed = changeset.apply_block_updates(
            snap["blocks"], [{"block": "POWER_INDICATOR", "removeBlock": True}]
        )
        self.assertEqual(removed["blocks"], [])
        with self.assertRaises(errors.EirError) as ctx:
            changeset.apply_block_updates(snap["blocks"], [{"block": "X", "addMembers": ["R1"]}])
        self.assertEqual(ctx.exception.code, errors.E_BLOCK_UNKNOWN)

    def test_protected_state_footprint_net_no_connect_and_board_outline(self) -> None:
        snap = make_snapshot()
        objs = [
            {"kind": "footprint", "ref": "R1"},
            {"kind": "net", "anchor": "R1.1"},
            {"kind": "no_connect"},
            {"kind": "board_outline"},
        ]
        state = changeset.protected_state(snap, objs)
        by_kind = {item["kind"]: item for item in state}
        self.assertEqual(by_kind["footprint"]["footprint"], "fp-r0603")
        self.assertEqual(by_kind["net"]["endpoints"], ["BZ1.1", "R1.1"])
        self.assertEqual(by_kind["no_connect"]["pins"], ["BZ1.2"])
        self.assertFalse(by_kind["board_outline"]["available"])

        changed = copy.deepcopy(snap)
        changed["components"] = [c for c in changed["components"] if c["ref"] != "R1"]
        changed_state = changeset.protected_state(changed, objs)
        self.assertNotEqual(state, changed_state)

    def test_protected_hash_is_deterministic_and_net_rename_invisible(self) -> None:
        snap = make_snapshot()
        objs = [{"kind": "net", "anchor": "R1.1"}]
        self.assertEqual(changeset.protected_hash(snap, objs), changeset.protected_hash(snap, objs))
        renamed = copy.deepcopy(snap)
        for net in renamed["nets"]:
            if net["labels"] == ["3V3"]:
                net["labels"] = ["VCC"]
                net["label"] = "VCC"
        # net identity is endpoint-set based: display-only rename must not alter protected state
        self.assertEqual(
            changeset.protected_hash(snap, objs),
            changeset.protected_hash(renamed, objs),
        )


if __name__ == "__main__":
    unittest.main()
