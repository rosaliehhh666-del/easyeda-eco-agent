"""Unit tests for diff: bom_delta, minimality (G5), BOM CSV diff."""
from __future__ import annotations

import unittest

from eir import diff, snapshot


def make_snap(parts, *, unique=None, values=None, footprints=None, mpns=None):
    """parts = {ref: [(pin_number, net_label), ...]}."""
    unique = unique or {}
    values = values or {}
    footprints = footprints or {}
    mpns = mpns or {}
    pins = []
    labels: dict[str, list[str]] = {}
    for ref, entries in parts.items():
        for number, label in entries:
            pins.append({"ref": ref, "number": number, "name": number, "x": 0, "y": 0, "netLabel": label, "net": None})
            if label:
                labels.setdefault(label, []).append(f"{ref}.{number}")
    nets = []
    label_to_id: dict[str, str] = {}
    for label, eps in sorted(labels.items()):
        eps = sorted(set(eps))
        ident = snapshot.net_identity(eps)
        label_to_id[label] = ident
        nets.append({"identity": ident, "label": label, "labels": [label], "endpoints": eps})
    for pin in pins:
        if pin["netLabel"]:
            pin["net"] = label_to_id[pin["netLabel"]]
    comps = []
    for ref in sorted(parts):
        numbers = sorted(str(n) for n, _ in parts[ref])
        comps.append(
            {
                "ref": ref,
                "uniqueId": unique.get(ref, "uid-" + ref),
                "primitiveId": "pid-" + ref,
                "value": values.get(ref),
                "device": "dev-" + ref,
                "deviceName": None,
                "symbol": "sym-" + ref,
                "footprint": footprints.get(ref, "fp-" + ref),
                "footprintName": "0603",
                "manufacturerPart": mpns.get(ref, "MPN-" + ref),
                "supplierPart": "C-" + ref,
                "lcscPartName": "",
                "at": [0, 0],
                "rotation": 0,
                "mirror": False,
                "pinNumbers": numbers,
            }
        )
    return {
        "schema": "snapshot/v1",
        "components": comps,
        "pins": pins,
        "nets": nets,
        "hashes": {
            "raw": "raw-1",
            "semantic": snapshot.hash_canonical({"components": comps, "nets": nets}),
            "intent": "intent-1",
            "protected": "prot-1",
        },
    }


BASE = {
    "R1": [("1", "VIN"), ("2", "MID")],
    "LED1": [("1", "MID"), ("2", "GND")],
    "R2": [("1", "VIN"), ("2", "AUX")],
    "C1": [("1", "AUX"), ("2", "GND")],
}


def add_led2():
    parts = {ref: list(entries) for ref, entries in BASE.items()}
    parts["LED2"] = [("1", "VIN"), ("2", "GND")]
    return make_snap(parts)


def op_changeset(operations, block_updates=None):
    return {
        "schema": "changeset/v1",
        "changesetId": "CS-TEST",
        "round": 1,
        "request": "test",
        "baseline": {"projectId": "p", "raw": "r", "semantic": "s", "intent": "i", "protected": "p"},
        "preconditions": [],
        "operations": operations,
        "protectedObjects": [],
        "blockUpdates": block_updates or [],
        "postconditions": [],
    }


class BomDeltaTest(unittest.TestCase):
    def test_counts_add_remove_and_replace(self):
        before = make_snap(BASE, values={"R1": "1k"})
        after_parts = {k: list(v) for k, v in BASE.items() if k != "C1"}
        after_parts["R1"] = [("1", "VIN"), ("2", "MID")]
        after_parts["LED2"] = [("1", "VIN"), ("2", "GND")]
        after = make_snap(after_parts, values={"R1": "2k"}, footprints={"R2": "R0805"})
        objects = diff.diff_snapshots(before, after)
        delta = diff.bom_delta(objects)
        self.assertEqual(delta["add"], 1)
        self.assertEqual(delta["remove"], 1)
        # R1 value-only change is not a replace; R2 footprint change is.
        self.assertEqual(delta["replace"], 1)
        self.assertEqual(delta["added"], ["LED2"])
        self.assertEqual(delta["removed"], ["C1"])
        changed = {item["ref"]: item["fields"] for item in delta["changed"]}
        self.assertEqual(changed["R1"], ["value"])
        self.assertEqual(changed["R2"], ["footprint"])


class NetlistSemanticDiffTest(unittest.TestCase):
    def test_endpoint_and_net_order_changes_are_equivalent(self):
        before = make_snap(BASE)
        after = make_snap(BASE)
        after["nets"].reverse()
        for net in after["nets"]:
            net["endpoints"].reverse()
            net["labels"].reverse()

        result = diff.diff_snapshots(before, after)

        self.assertEqual(result["nets"]["added"], [])
        self.assertEqual(result["nets"]["removed"], [])
        self.assertEqual(result["display_only"], [])
        self.assertEqual(result["objects"], [])

    def test_automatic_net_name_change_is_display_only(self):
        before = make_snap({"R1": [("1", "N$1"), ("2", "GND")]})
        after = make_snap({"R1": [("1", "N$2"), ("2", "GND")]})

        result = diff.diff_snapshots(before, after)

        self.assertEqual(result["nets"]["added"], [])
        self.assertEqual(result["nets"]["removed"], [])
        renamed_identity = next(
            net["identity"] for net in before["nets"] if net["endpoints"] == ["R1.1"]
        )
        self.assertEqual(
            result["display_only"],
            [{"identity": renamed_identity, "before": ["N$1"], "after": ["N$2"]}],
        )
        self.assertEqual(diff.minimality(before, after)["state"], "PASS")

    def test_moved_pin_is_located_on_added_and_removed_net_endpoints(self):
        before = make_snap(BASE)
        changed_parts = {ref: list(entries) for ref, entries in BASE.items()}
        changed_parts["R2"][1] = ("2", "GND")
        after = make_snap(changed_parts)

        result = diff.diff_snapshots(before, after)

        added_endpoints = {
            endpoint for net in result["nets"]["added"] for endpoint in net["endpoints"]
        }
        removed_endpoints = {
            endpoint for net in result["nets"]["removed"] for endpoint in net["endpoints"]
        }
        self.assertIn("R2.2", added_endpoints)
        self.assertIn("R2.2", removed_endpoints)
        self.assertTrue(
            any(
                obj.get("kind") == "net" and "R2.2" in obj.get("endpoints", [])
                for obj in result["objects"]
            )
        )


class MinimalityTest(unittest.TestCase):
    def test_untouched_components_and_extended_nets_pass(self):
        before = make_snap(BASE)
        after = add_led2()
        cs = op_changeset(
            [
                {"seq": 1, "op": "ensure_component", "ref": "LED2", "name": "KT-0603R"},
                {"seq": 2, "op": "ensure_connection", "from": "LED2.1", "net": "VIN"},
                {"seq": 3, "op": "ensure_connection", "from": "LED2.2", "net": "GND"},
            ],
            block_updates=[{"block": "IND", "addMembers": ["LED2"]}],
        )
        check = diff.minimality(before, after, cs)
        self.assertEqual(check["state"], "PASS", check)
        self.assertEqual(check["basis"], "changeset")
        self.assertEqual(check["affected"]["refs"], ["LED2"])
        comps = check["components"]
        self.assertEqual(comps["checked"], 4)
        self.assertEqual(comps["unchanged"], 4)
        self.assertTrue(comps["uuidSetUnchanged"])
        nets = check["nets"]
        self.assertEqual(nets["checked"], 4)
        self.assertEqual(nets["unchanged"], 2)  # MID, AUX
        self.assertEqual(nets["extendedByAffected"], 2)  # VIN, GND gained LED2 pins
        self.assertEqual(nets["violations"], [])

    def test_untouched_component_uuid_change_detected(self):
        before = make_snap(BASE)
        after = make_snap(BASE, unique={"R1": "uid-REPLACED"})
        cs = op_changeset([{"seq": 1, "op": "set_property", "ref": "R2", "properties": {"Value": "2k"}}])
        check = diff.minimality(before, after, cs)
        self.assertEqual(check["state"], "FAIL")
        self.assertFalse(check["components"]["uuidSetUnchanged"])
        violations = check["components"]["violations"]
        self.assertEqual([v["ref"] for v in violations], ["R1"])
        self.assertIn("uniqueId changed", violations[0]["reasons"])

    def test_untouched_component_field_change_detected(self):
        before = make_snap(BASE)
        after = make_snap(BASE, values={"R2": "9k"})
        cs = op_changeset([{"seq": 1, "op": "set_property", "ref": "R1", "properties": {"Value": "2k"}}])
        check = diff.minimality(before, after, cs)
        self.assertEqual(check["state"], "FAIL")
        self.assertEqual([v["ref"] for v in check["components"]["violations"]], ["R2"])

    def test_affected_component_may_change(self):
        before = make_snap(BASE, values={"R1": "1k"})
        after = make_snap(BASE, values={"R1": "2k"})
        cs = op_changeset([{"seq": 1, "op": "set_property", "ref": "R1", "properties": {"Value": "2k"}}])
        check = diff.minimality(before, after, cs)
        self.assertEqual(check["state"], "PASS")
        self.assertEqual(check["components"]["checked"], 3)
        self.assertEqual(check["components"]["unchanged"], 3)

    def test_untouched_net_endpoint_change_detected(self):
        before = make_snap(BASE)
        parts = {ref: list(entries) for ref, entries in BASE.items()}
        parts["R2"] = [("1", "VIN"), ("2", None)]
        after = make_snap(parts)
        cs = op_changeset([{"seq": 1, "op": "set_property", "ref": "R1", "properties": {"Value": "2k"}}])
        check = diff.minimality(before, after, cs)
        self.assertEqual(check["state"], "FAIL")
        kinds = {v["kind"] for v in check["nets"]["violations"]}
        self.assertIn("before-net-changed", kinds)
        self.assertIn("after-net-new-without-affected-pins", kinds)

    def test_pin_connect_operation_marks_net_affected(self):
        # Connecting an existing affected pin to an existing net changes that net's endpoints.
        before = make_snap(BASE)
        parts = {ref: list(entries) for ref, entries in BASE.items()}
        parts["R2"] = [("1", "VIN"), ("2", "MID")]
        after = make_snap(parts)
        cs = op_changeset(
            [
                {"seq": 1, "op": "disconnect_pin", "pin": "R2.2"},
                {"seq": 2, "op": "ensure_connection", "from": "R2.2", "net": "MID"},
            ]
        )
        check = diff.minimality(before, after, cs)
        # R2 is named by the operations, so every net touching R2 is affected.
        self.assertEqual(check["components"]["violations"], [])
        self.assertEqual(check["state"], "PASS", check)
        nets = check["nets"]
        self.assertEqual(nets["violations"], [])
        self.assertEqual(nets["checked"], 2)  # MID and GND have no affected endpoint in before
        self.assertEqual(nets["unchanged"], 1)  # GND
        self.assertEqual(nets["extendedByAffected"], 1)  # MID gained R2.2 (affected pin)

    def test_net_rename_display_only_passes(self):
        before = make_snap(BASE)
        parts = {ref: list(entries) for ref, entries in BASE.items()}
        parts["R1"] = [("1", "VIN_MAIN"), ("2", "MID")]
        parts["R2"] = [("1", "VIN_MAIN"), ("2", "AUX")]
        after = make_snap(parts)
        check = diff.minimality(before, after)
        self.assertEqual(check["basis"], "inferred")
        self.assertEqual(check["state"], "PASS", check)
        self.assertEqual(check["components"]["violations"], [])
        self.assertEqual(check["nets"]["violations"], [])

    def test_inferred_mode_detects_uuid_only_change(self):
        before = make_snap(BASE)
        after = make_snap(BASE, unique={"C1": "uid-OTHER"})
        check = diff.minimality(before, after)
        self.assertEqual(check["basis"], "inferred")
        self.assertEqual(check["state"], "FAIL")
        self.assertEqual([v["ref"] for v in check["components"]["violations"]], ["C1"])

    def test_changeset_affected_refs_cover_pin_fields_and_members(self):
        cs = op_changeset(
            [
                {"seq": 1, "op": "ensure_connection", "from": "LED2.1", "net": "GND"},
                {"seq": 2, "op": "disconnect_pin", "pin": "TP1.1"},
                {"seq": 3, "op": "remove_component", "ref": "BZ1"},
            ],
            block_updates=[{"block": "B", "addMembers": ["C9"], "removeMembers": ["C8"]}],
        )
        refs = diff.affected_refs_from_changeset(cs)
        self.assertEqual(refs, {"LED2", "TP1", "BZ1", "C9", "C8"})

    def test_inferred_affected_refs_from_objects(self):
        before = make_snap(BASE)
        after = add_led2()
        objects = diff.diff_snapshots(before, after)
        refs = diff.affected_refs_from_diff(objects)
        self.assertIn("LED2", refs)
        self.assertIn("R1", refs)  # added/removed net endpoints contribute pin refs


class DiffBomCsvTest(unittest.TestCase):
    HEADER = "No.\tQuantity\tComment\tDesignator\tFootprint\tValue\tManufacturer Part\tManufacturer\tSupplier Part\tSupplier\n"

    def test_diff_bom_detects_added_removed_changed(self):
        before = self.HEADER + "1\t1\t10k\tR1\tR0603\t10k\tMPN-10K\t\tC1\tLCSC\n2\t2\t1uF\tC1,C2\tC0603\t1uF\tMPN-1U\t\tC2\tLCSC\n"
        after = self.HEADER + "1\t1\t22k\tR1\tR0603\t22k\tMPN-22K\t\tC3\tLCSC\n2\t1\t1uF\tC2\tC0603\t1uF\tMPN-1U\t\tC2\tLCSC\n3\t1\tLED\tLED2\tLED0603\t\tMPN-LED\t\tC4\tLCSC\n"
        result = diff.diff_bom(before, after)
        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"], {"added": 1, "removed": 1, "changed": 1})
        self.assertEqual([item["ref"] for item in result["added"]], ["LED2"])
        self.assertEqual([item["ref"] for item in result["removed"]], ["C1"])
        changed = result["changed"][0]
        self.assertEqual(changed["ref"], "R1")
        self.assertEqual(changed["fields"], ["manufacturerPart", "value"])
        self.assertEqual(changed["before"]["value"], "10k")
        self.assertEqual(changed["after"]["value"], "22k")

    def test_diff_bom_identical_is_ok(self):
        text = self.HEADER + "1\t2\t1uF\tC1,C2\tC0603\t1uF\tMPN-1U\t\tC2\tLCSC\n"
        result = diff.diff_bom(text, text)
        self.assertTrue(result["ok"])
        self.assertEqual(result["summary"], {"added": 0, "removed": 0, "changed": 0})


if __name__ == "__main__":
    unittest.main()
