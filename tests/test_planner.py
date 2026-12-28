"""Unit tests for eir plan built-in templates, explicit spec and orphan rejection."""
from __future__ import annotations

import unittest

from eir import changeset, errors, planner, snapshot

try:  # unittest discover -s tests puts tests/ on sys.path
    from test_changeset import make_snapshot
except ImportError:  # pragma: no cover
    from tests.test_changeset import make_snapshot


class PlanTemplateTests(unittest.TestCase):
    def test_t1_round1_omits_resistor(self) -> None:
        snap = make_snapshot()
        doc = planner.plan_changeset(snap, "在 3V3 上加一个电源指示灯。", round_no=1)
        changeset.validate(doc)
        kinds = [op["op"] for op in doc["operations"]]
        self.assertEqual(kinds.count("ensure_component"), 1)
        self.assertEqual(doc["operations"][0]["ref"], "LED2")
        self.assertEqual(doc["blockUpdates"], [{"block": "POWER_INDICATOR", "addMembers": ["LED2"]}])
        self.assertIn("components_absent", [c["type"] for c in doc["preconditions"]])
        self.assertIn("intent_pass", [c["type"] for c in doc["postconditions"]])

    def test_t1_round2_with_current_limit_diagnosis_adds_resistor(self) -> None:
        snap = make_snapshot()
        diag = {"rule": "current_limit", "block": "POWER_INDICATOR", "fix_hint": "串入限流元件"}
        doc = planner.plan_changeset(snap, "在 3V3 上加一个电源指示灯。", diagnosis=diag, round_no=2)
        changeset.validate(doc)
        refs = [op["ref"] for op in doc["operations"] if op["op"] == "ensure_component"]
        self.assertEqual(refs, ["R10", "LED2"])
        self.assertEqual(len(doc["operations"]), 6)
        self.assertEqual(doc["blockUpdates"][0]["addMembers"], ["R10", "LED2"])

    def test_t1_orphan_request_is_rejected(self) -> None:
        snap = make_snapshot()
        with self.assertRaises(errors.EirError) as ctx:
            planner.plan_changeset(snap, "在 3V3 上加一个电源指示灯（不声明块）")
        self.assertEqual(ctx.exception.code, errors.E_ORPHAN_COMPONENT)

    def test_unknown_request_without_spec_unsupported(self) -> None:
        snap = make_snapshot()
        with self.assertRaises(errors.EirError) as ctx:
            planner.plan_changeset(snap, "把板子改成四层")
        self.assertEqual(ctx.exception.code, errors.E_NOT_SUPPORTED)
        self.assertEqual(ctx.exception.exit_code, errors.EXIT_INVALID_INPUT)

    def test_ambiguous_or_unresolved_property_requests_return_no_changeset(self) -> None:
        requests = [
            "把R1改小一点。",
            "把R1改成10。",
            "把R999改成2k。",
            "把R1从1k改成2k，同时保持1k不变。",
            "把电路优化一下。",
            "把J1的封装换小一点。",
        ]
        for request in requests:
            with self.subTest(request=request):
                snap = make_snapshot()
                before_hash = snapshot.hash_canonical(snap)
                with self.assertRaises(errors.EirError) as ctx:
                    planner.plan_changeset(snap, request)
                self.assertEqual(ctx.exception.code, errors.E_NOT_SUPPORTED)
                self.assertEqual(snapshot.hash_canonical(snap), before_hash)

    def test_t1_conflicting_component_constraints_require_clarification(self) -> None:
        requests = [
            "在3V3上加一个电源指示灯，但不要增加任何器件。",
            "在3V3上加一个电源指示灯，但不增加电阻。",
            "在3V3上加一个电源指示灯，不要限流电阻。",
            "在3V3上加一个电源指示灯，不要再加电阻。",
            "在3V3上加一个电源指示灯，但不使用限流电阻。",
        ]
        for request in requests:
            with self.subTest(request=request):
                snap = make_snapshot()
                before_hash = snapshot.hash_canonical(snap)
                with self.assertRaises(errors.EirError) as ctx:
                    planner.plan_changeset(snap, request)
                self.assertEqual(ctx.exception.code, errors.E_NOT_SUPPORTED)
                self.assertTrue(ctx.exception.detail["requiresClarification"])
                self.assertIn("限流电阻", ctx.exception.message)
                self.assertEqual(snapshot.hash_canonical(snap), before_hash)

        with self.assertRaises(errors.EirError) as ctx:
            planner.plan_changeset(
                make_snapshot(),
                requests[0],
                spec={"operations": []},
            )
        self.assertTrue(ctx.exception.detail["requiresClarification"])

    def test_e4_round1_breaks_two_intent_requirements(self) -> None:
        snap = make_snapshot()
        doc = planner.plan_changeset(snap, "把指示灯接到不存在的 12V 域。", round_no=1)
        changeset.validate(doc)
        self.assertEqual(doc["changesetId"], "CS-E4-R1")
        self.assertEqual(
            [op["pin"] for op in doc["operations"] if op["op"] == "disconnect_pin"],
            ["LED1.1", "LED1.2"],
        )
        conns = {(op["from"], op["net"]) for op in doc["operations"] if op["op"] == "ensure_connection"}
        self.assertIn(("LED2.1", "3V3"), conns)
        self.assertIn(("LED2.2", "GND"), conns)
        self.assertIn(("LED1.1", "GND"), conns)
        self.assertIn(("LED1.2", "LED_A"), conns)
        self.assertEqual(doc["blockUpdates"], [{"block": "POWER_INDICATOR", "addMembers": ["LED2"]}])
        self.assertEqual(doc["postconditions"][0], {"type": "bom_delta", "expect": {"add": 1, "remove": 0, "replace": 0}})
        self.assertNotIn("regression_pass", [c["type"] for c in doc["postconditions"]])

    def test_e4_round2_partial_fix_and_round3_wrong_fix(self) -> None:
        snap = make_snapshot()
        request = "把指示灯接到不存在的 12V 域。"
        r2 = planner.plan_changeset(
            snap, request, diagnosis={"rule": "current_limit", "failedCount": 2}, round_no=2
        )
        changeset.validate(r2)
        self.assertNotIn("disconnect_pin", [op["op"] for op in r2["operations"]])
        self.assertEqual([op["ref"] for op in r2["operations"] if op["op"] == "ensure_component"], ["LED2"])
        self.assertEqual(r2["blockUpdates"], [{"block": "POWER_INDICATOR", "addMembers": ["LED2"]}])

        r3 = planner.plan_changeset(
            snap, request, diagnosis={"rule": "current_limit", "failedCount": 1}, round_no=3
        )
        changeset.validate(r3)
        self.assertNotIn("ensure_component", [op["op"] for op in r3["operations"]])
        self.assertEqual(r3["blockUpdates"], [])
        self.assertEqual(r3["postconditions"][0]["expect"], {"add": 0, "remove": 0, "replace": 0})
        self.assertEqual(
            [op["pin"] for op in r3["operations"] if op["op"] == "disconnect_pin"],
            ["LED1.1", "LED1.2"],
        )


def _t2_snapshot():
    try:
        from test_verify import make_snap
    except ImportError:  # pragma: no cover
        from tests.test_verify import make_snap

    blocks = {
        "version": 1,
        "blocks": [
            {"id": "POWER_INPUT", "members": ["J1", "D1"], "requires": []},
            {"id": "POWER_INDICATOR", "members": ["R1", "LED1"], "requires": []},
            {"id": "BUZZER_DRIVER", "intent": "npn_buzzer_driver", "members": ["Q1", "BZ1", "D2", "R2"], "requires": []},
        ],
    }
    parts = {
        "R2": [("1", "BUZZ_IN"), ("2", "BUZZ_B")],
        "Q1": [("1", "BUZZ_B"), ("2", "GND"), ("3", "BUZZ_C")],
        "BZ1": [("1", "3V3"), ("2", "BUZZ_C")],
        "D2": [("1", "3V3"), ("2", "BUZZ_C")],
        "TP3": [("1", "BUZZ_IN")],
        "TP1": [("1", "5V")],
        "TP2": [("1", "3V3")],
        "D1": [("1", "5V")],
        "J1": [("1", "5V")],
        "R1": [("1", "3V3"), ("2", "LED_A")],
        "LED1": [("1", "LED_A"), ("2", "GND")],
        "C2": [("1", "3V3"), ("2", "GND")],
    }
    return make_snap(parts, blocks=blocks)


class T2RemoveBlockTemplateTests(unittest.TestCase):
    def test_t2_template_removes_block_and_cleans_dangling_pin(self) -> None:
        snap = _t2_snapshot()
        doc = planner.plan_changeset(snap, "删掉蜂鸣器驱动电路，但测试点和丝印要保留。", round_no=1)
        changeset.validate(doc)
        self.assertEqual(doc["changesetId"], "CS-T2-R1")
        removes = [op for op in doc["operations"] if op["op"] == "remove_component"]
        self.assertEqual([op["ref"] for op in removes], ["BZ1", "D2", "Q1", "R2"])
        self.assertTrue(all(op.get("withWires") is True for op in removes))
        conns = [op for op in doc["operations"] if op["op"] == "disconnect_pin"]
        self.assertEqual([op["pin"] for op in conns], ["TP3.1"])
        self.assertEqual(doc["blockUpdates"], [{"block": "BUZZER_DRIVER", "removeBlock": True}])
        posts = {p["type"]: p for p in doc["postconditions"]}
        self.assertEqual(posts["bom_delta"]["expect"], {"add": 0, "remove": 4, "replace": 0})
        self.assertEqual(posts["nets_changed"]["expect"], {"added": 2, "removed": 5})
        self.assertIn("intent_pass", posts)
        self.assertIn("RG-TESTPOINT", posts["regression_pass"]["tests"])
        self.assertIn("protected_unchanged", posts)
        self.assertEqual([p["ref"] for p in doc["protectedObjects"]], ["J1", "TP1", "TP2", "TP3"])
        self.assertIn("components_present", [c["type"] for c in doc["preconditions"]])

    def test_t2_template_requires_buzzer_block(self) -> None:
        snap = _t2_snapshot()
        snap["blocks"] = {
            "version": 1,
            "blocks": [b for b in snap["blocks"]["blocks"] if b["id"] != "BUZZER_DRIVER"],
        }
        with self.assertRaises(errors.EirError) as ctx:
            planner.plan_changeset(snap, "删掉蜂鸣器驱动电路")
        self.assertEqual(ctx.exception.code, errors.E_NOT_SUPPORTED)


def _t3_snapshot():
    try:
        from test_verify import make_snap
    except ImportError:  # pragma: no cover
        from tests.test_verify import make_snap

    blocks = {
        "version": 1,
        "blocks": [
            {"id": "POWER_INPUT", "members": ["J1", "D1"], "requires": []},
            {
                "id": "LDO_RAIL",
                "intent": "ldo_3v3_regulator",
                "members": ["U1", "C1"],
                "ports": [
                    {"id": "VIN", "net": "5V", "role": "power_in"},
                    {"id": "VOUT", "net": "3V3", "role": "power_out"},
                ],
                "requires": [],
            },
            {"id": "POWER_INDICATOR", "members": ["R1", "LED1"], "requires": []},
        ],
    }
    parts = {
        "U1": [("1", "GND"), ("2", "3V3"), ("3", "5V")],
        "C1": [("1", "GND"), ("2", "5V")],
        "C2": [("1", "3V3"), ("2", "GND")],
        "F1": [("1", "VBUS_IN"), ("2", "5V")],
        "J1": [("1", "VBUS_IN"), ("2", "GND")],
        "D1": [("1", "VBUS_IN"), ("2", "GND")],
        "TP1": [("1", "5V")],
        "TP2": [("1", "3V3")],
        "R1": [("1", "LED_A"), ("2", "3V3")],
        "LED1": [("1", "LED_A"), ("2", "GND")],
    }
    return make_snap(parts, blocks=blocks)


class T3PowerResupplyTemplateTests(unittest.TestCase):
    def test_t3_template_merges_supply_and_removes_block(self) -> None:
        snap = _t3_snapshot()
        doc = planner.plan_changeset(snap, "5V 输入改 3.3V 直供，去掉 LDO；Type-C 封装不许改。", round_no=2)
        changeset.validate(doc)
        self.assertEqual(doc["changesetId"], "CS-T3-R2")
        removes = [op for op in doc["operations"] if op["op"] == "remove_component"]
        self.assertEqual([op["ref"] for op in removes], ["C1", "U1"])
        self.assertTrue(all(op.get("withWires") is True for op in removes))
        disconnects = [op for op in doc["operations"] if op["op"] == "disconnect_pin"]
        self.assertEqual([op["pin"] for op in disconnects], ["F1.2", "TP1.1"])
        conns = [op for op in doc["operations"] if op["op"] == "ensure_connection"]
        self.assertEqual([(op["from"], op.get("net")) for op in conns], [("F1.2", "3V3"), ("TP1.1", "3V3")])
        self.assertEqual(doc["blockUpdates"], [{"block": "LDO_RAIL", "removeBlock": True}])
        self.assertEqual(doc["protectedObjects"], [{"kind": "footprint", "ref": "J1"}])
        posts = {p["type"]: p for p in doc["postconditions"]}
        self.assertEqual(posts["bom_delta"]["expect"], {"add": 0, "remove": 2, "replace": 0})
        self.assertEqual(posts["nets_changed"]["expect"], {"added": 2, "removed": 3})
        self.assertEqual(posts["regression_pass"]["tests"], ["RG-PROTECT", "RG-INDICATOR", "RG-TESTPOINT"])
        self.assertIn("protected_unchanged", posts)
        self.assertIn({"kind": "net"}, posts["diff_allowlist"]["allow"])
        self.assertIn("components_present", [c["type"] for c in doc["preconditions"]])

    def test_t3_template_requires_ldo_block(self) -> None:
        snap = _t3_snapshot()
        snap["blocks"] = {
            "version": 1,
            "blocks": [b for b in snap["blocks"]["blocks"] if b["id"] != "LDO_RAIL"],
        }
        with self.assertRaises(errors.EirError) as ctx:
            planner.plan_changeset(snap, "5V 输入改 3.3V 直供，去掉 LDO。")
        self.assertEqual(ctx.exception.code, errors.E_NOT_SUPPORTED)


class PlanSpecTests(unittest.TestCase):
    def test_spec_generates_defaults_and_valid_changeset(self) -> None:
        snap = make_snapshot()
        spec = {
            "operations": [
                {"seq": 1, "op": "set_property", "ref": "R1", "properties": {"Value": "2kΩ"}},
            ]
        }
        doc = planner.plan_changeset(snap, "换阻值", spec=spec)
        changeset.validate(doc)
        self.assertEqual(doc["changesetId"], "CS-PLAN-R1")
        self.assertIn("components_present", [c["type"] for c in doc["preconditions"]])
        post_types = [c["type"] for c in doc["postconditions"]]
        self.assertEqual(post_types[0], "bom_delta")
        self.assertIn("intent_pass", post_types)
        self.assertIn("diff_allowlist", post_types)
        bom = doc["postconditions"][0]["expect"]
        self.assertEqual(bom, {"add": 0, "remove": 0, "replace": 0})

    def test_spec_orphan_new_component_rejected(self) -> None:
        snap = make_snapshot()
        spec = {
            "operations": [
                {"seq": 1, "op": "ensure_component", "ref": "LED2", "name": "KT-0603R", "at": [600, 400]}
            ]
        }
        with self.assertRaises(errors.EirError) as ctx:
            planner.plan_changeset(snap, "加灯", spec=spec)
        self.assertEqual(ctx.exception.code, errors.E_ORPHAN_COMPONENT)

    def test_spec_round_changeset_id_and_bad_round(self) -> None:
        snap = make_snapshot()
        spec = {"operations": [{"seq": 1, "op": "set_property", "ref": "R1", "properties": {"Value": "2kΩ"}}]}
        doc = planner.plan_changeset(snap, "换阻值", spec=spec, round_no=3, changeset_id="CS-X")
        self.assertEqual(doc["changesetId"], "CS-X")
        self.assertEqual(doc["round"], 3)
        with self.assertRaises(errors.EirError):
            planner.plan_changeset(snap, "换阻值", spec=spec, round_no=0)


if __name__ == "__main__":
    unittest.main()
