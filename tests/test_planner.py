"""Unit tests for eir plan built-in templates, explicit spec and orphan rejection."""
from __future__ import annotations

import unittest

from eir import changeset, errors, planner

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
