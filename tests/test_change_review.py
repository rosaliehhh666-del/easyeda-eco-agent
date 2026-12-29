from __future__ import annotations

import runpy
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "cases" / "change-review" / "fixtures"
REVIEW = runpy.run_path(str(ROOT / "cases" / "change-review" / "run.py"))["review_snapshots"]


def load_json(name: str) -> dict:
    import json

    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def load_expected() -> dict:
    return yaml.safe_load((FIXTURES / "expected_changes.yaml").read_text(encoding="utf-8"))


def load_bom(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class ChangeReviewTest(unittest.TestCase):
    def test_complete_scope_and_bom_pass(self):
        report = REVIEW(
            load_json("before.json"),
            load_json("complete.json"),
            load_expected(),
            load_bom("complete-bom.csv"),
        )
        self.assertEqual(report["state"], "PASS")
        self.assertEqual(report["summary"]["bom"], "PASS")

    def test_cross_page_omission_fails_even_when_bom_matches_candidate(self):
        report = REVIEW(
            load_json("before.json"),
            load_json("missed-cross-page.json"),
            load_expected(),
            load_bom("missed-cross-page-bom.csv"),
        )
        self.assertEqual(report["state"], "FAIL")
        self.assertIn(
            "C_SENSOR",
            {item["ref"] for item in report["component_review"]["missing_expected"]},
        )
        self.assertEqual(report["bom_review"]["state"], "PASS")

    def test_stale_bom_part_number_fails(self):
        report = REVIEW(
            load_json("before.json"),
            load_json("complete.json"),
            load_expected(),
            load_bom("stale-bom.csv"),
        )
        self.assertEqual(report["state"], "FAIL")
        self.assertIn(
            ("U_SENSOR", "manufacturerPart"),
            {
                (item["ref"], item["field"])
                for item in report["bom_review"]["mismatches"]
            },
        )

    def test_unexpected_property_change_fails(self):
        after = load_json("complete.json")
        after["components"][0]["footprint"] = "unexpected-footprint"
        report = REVIEW(
            load_json("before.json"),
            after,
            load_expected(),
            load_bom("complete-bom.csv"),
        )
        self.assertEqual(report["state"], "FAIL")
        self.assertIn(
            ("U_PWR", "footprint"),
            {
                (item["ref"], item["field"])
                for item in report["component_review"]["unexpected_actual"]
            },
        )

    def test_expected_component_and_net_additions_pass(self):
        before = {
            "schema": "snapshot/v1",
            "components": [{"ref": "U1", "value": "LDO"}],
            "nets": [
                {
                    "identity": "net-before",
                    "label": "3V3",
                    "labels": ["3V3"],
                    "endpoints": ["U1.1"],
                }
            ],
        }
        after = {
            "schema": "snapshot/v1",
            "components": [
                {"ref": "U1", "value": "LDO"},
                {"ref": "TP1", "value": "TP"},
            ],
            "nets": [
                {
                    "identity": "net-after",
                    "label": "3V3",
                    "labels": ["3V3"],
                    "endpoints": ["TP1.1", "U1.1"],
                }
            ],
        }
        expected = {
            "version": 1,
            "expected_component_changes": [],
            "expected_component_additions": ["TP1"],
            "expected_net_additions": [
                {"endpoints": ["TP1.1", "U1.1"], "label": "3V3"}
            ],
            "expected_net_removals": [{"endpoints": ["U1.1"], "label": "3V3"}],
        }
        report = REVIEW(before, after, expected)
        self.assertEqual(report["state"], "PASS")
        self.assertEqual(report["component_review"]["state"], "PASS")
        self.assertEqual(report["net_review"]["state"], "PASS")
        self.assertEqual(report["summary"]["component_additions"], 1)

    def test_net_label_change_is_reported(self):
        before = {
            "schema": "snapshot/v1",
            "components": [{"ref": "U1", "value": "LDO"}],
            "nets": [
                {
                    "identity": "stable-net",
                    "label": "3V3",
                    "labels": ["3V3"],
                    "endpoints": ["U1.1"],
                }
            ],
        }
        after = {
            "schema": "snapshot/v1",
            "components": [{"ref": "U1", "value": "LDO"}],
            "nets": [
                {
                    "identity": "stable-net",
                    "label": "VIN",
                    "labels": ["VIN"],
                    "endpoints": ["U1.1"],
                }
            ],
        }
        report = REVIEW(
            before,
            after,
            {"version": 1, "expected_component_changes": []},
        )
        self.assertEqual(report["state"], "FAIL")
        self.assertEqual(report["net_review"]["label_changes"][0]["before"], ["3V3"])
        self.assertEqual(report["net_review"]["label_changes"][0]["after"], ["VIN"])


def _load_change_review_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "change_review_runner", ROOT / "cases" / "change-review" / "run.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ChangeReviewConsistencyAndCliTest(unittest.TestCase):
    def _load_expected_consistency(self) -> dict:
        return yaml.safe_load(
            (FIXTURES / "expected_changes_with_consistency.yaml").read_text(encoding="utf-8")
        )

    def test_same_field_across_refs_passes_on_complete(self):
        report = REVIEW(
            load_json("before.json"),
            load_json("complete.json"),
            self._load_expected_consistency(),
            load_bom("complete-bom.csv"),
        )
        self.assertEqual(report["state"], "PASS")
        self.assertEqual(report["consistency_review"]["state"], "PASS")
        self.assertEqual(report["summary"]["consistency"], "PASS")
        self.assertEqual(report["summary"]["consistency_failures"], 0)

    def test_same_field_across_refs_fails_on_divergence_and_missing_ref(self):
        after = load_json("complete.json")
        for comp in after["components"]:
            if comp["ref"] == "U_SENSOR":
                comp["manufacturerPart"] = "MPN-LDO-OTHER"
        expected = {
            "version": 1,
            "expected_component_changes": [],
            "consistency_rules": [
                {
                    "id": "SIBLING_CHECK",
                    "type": "same_field_across_refs",
                    "refs": ["U_PWR", "U_SENSOR"],
                    "fields": ["manufacturerPart"],
                },
                {
                    "id": "MISSING_REF_CHECK",
                    "type": "same_field_across_refs",
                    "refs": ["U_PWR", "U_MISSING"],
                    "fields": ["value"],
                },
            ],
        }
        report = REVIEW(after, after, expected)
        self.assertEqual(report["state"], "FAIL")
        self.assertEqual(report["consistency_review"]["state"], "FAIL")
        self.assertEqual(report["summary"]["consistency_failures"], 2)
        by_id = {r["id"]: r for r in report["consistency_review"]["rules"]}
        self.assertEqual(by_id["SIBLING_CHECK"]["state"], "FAIL")
        self.assertEqual(by_id["SIBLING_CHECK"]["mismatches"][0]["field"], "manufacturerPart")
        self.assertEqual(by_id["MISSING_REF_CHECK"]["missing_refs"], ["U_MISSING"])

    def test_part_match_requires_fields_pass_fail_and_skip(self):
        expected = self._load_expected_consistency()
        # PASS on complete
        ok_report = REVIEW(
            load_json("before.json"),
            load_json("complete.json"),
            expected,
            load_bom("complete-bom.csv"),
        )
        ok_rule = next(
            r for r in ok_report["consistency_review"]["rules"] if r["id"] == "LDO_LP_SOFTSTART_CAP"
        )
        self.assertEqual(ok_rule["state"], "PASS")
        self.assertTrue(ok_rule["triggered"])

        # FAIL on missed cross-page (C_SENSOR remains 1uF)
        fail_report = REVIEW(
            load_json("before.json"),
            load_json("missed-cross-page.json"),
            expected,
            load_bom("missed-cross-page-bom.csv"),
        )
        self.assertEqual(fail_report["state"], "FAIL")
        fail_rule = next(
            r for r in fail_report["consistency_review"]["rules"] if r["id"] == "LDO_LP_SOFTSTART_CAP"
        )
        self.assertEqual(fail_rule["state"], "FAIL")
        self.assertEqual(fail_rule["violations"][0]["ref"], "C_SENSOR")
        self.assertEqual(fail_rule["violations"][0]["actual"], "1uF")

        # SKIP when trigger value is absent (before.json still has MPN-LDO-OLD)
        skip_expected = {
            "version": 1,
            "expected_component_changes": [],
            "consistency_rules": [expected["consistency_rules"][1]],
        }
        skip_report = REVIEW(load_json("before.json"), load_json("before.json"), skip_expected)
        self.assertEqual(skip_report["consistency_review"]["state"], "SKIP")
        self.assertEqual(skip_report["consistency_review"]["rules"][0]["state"], "SKIP")
        self.assertFalse(skip_report["consistency_review"]["rules"][0]["triggered"])

    def test_invalid_consistency_rules_raise_value_error(self):
        before = load_json("before.json")
        with self.assertRaises(ValueError):
            REVIEW(
                before,
                before,
                {
                    "version": 1,
                    "expected_component_changes": [],
                    "consistency_rules": [{"id": "BAD", "type": "unknown_rule"}],
                },
            )
        with self.assertRaises(ValueError):
            REVIEW(
                before,
                before,
                {
                    "version": 1,
                    "expected_component_changes": [],
                    "consistency_rules": [
                        {
                            "id": "DUP",
                            "type": "same_field_across_refs",
                            "refs": ["U_PWR", "U_SENSOR"],
                            "fields": ["value"],
                        },
                        {
                            "id": "DUP",
                            "type": "same_field_across_refs",
                            "refs": ["U_PWR", "U_SENSOR"],
                            "fields": ["footprint"],
                        },
                    ],
                },
            )

    def test_cli_live_project_and_auto_bom_generates_archivable_reports(self):
        import csv
        import io
        import json
        import tempfile
        from unittest import mock

        mod = _load_change_review_module()
        before_snap = load_json("before.json")
        after_snap = load_json("complete.json")
        bom_text = load_bom("complete-bom.csv")

        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            before_dir = tmp / "before-proj"
            after_dir = tmp / "after-proj"
            before_dir.mkdir()
            after_dir.mkdir()
            (before_dir / "board.eprj3").write_text("{}", encoding="utf-8")
            (after_dir / "board.eprj3").write_text("{}", encoding="utf-8")
            out_dir = tmp / "out"
            expected_path = FIXTURES / "expected_changes_with_consistency.yaml"

            with (
                mock.patch.object(mod, "raw_hash", return_value="sha256:stable"),
                mock.patch.object(mod, "take_snapshot", side_effect=[before_snap, after_snap]),
                mock.patch.object(mod, "export_bom_live", return_value={"text": bom_text}),
            ):
                rc = mod.main(
                    [
                        "--before-project",
                        str(before_dir),
                        "--after-project",
                        str(after_dir),
                        "--auto-bom",
                        "--expected",
                        str(expected_path),
                        "--out",
                        str(out_dir),
                    ]
                )

            self.assertEqual(rc, 0)
            for fname in (
                "report.json",
                "report.md",
                "report.html",
                "diff.csv",
                "before.snapshot.json",
                "after.snapshot.json",
                "bom.csv",
            ):
                self.assertTrue((out_dir / fname).is_file(), f"missing {fname}")

            report = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["state"], "PASS")
            self.assertEqual(
                report["input_sources"],
                {
                    "before": "live_project",
                    "after": "live_project",
                    "bom": "live_project_bom",
                },
            )
            self.assertTrue(report["zero_write_verified"])
            self.assertGreaterEqual(report["timings_ms"]["total"], 0.0)

            html_text = (out_dir / "report.html").read_text(encoding="utf-8")
            self.assertIn("PASS", html_text)
            for digest in report["input_sha256"].values():
                self.assertIn(digest, html_text)

            csv_text = (out_dir / "diff.csv").read_text(encoding="utf-8-sig")
            rows = list(csv.reader(io.StringIO(csv_text)))
            self.assertEqual(
                rows[0],
                [
                    "category",
                    "status",
                    "target",
                    "field",
                    "expected_or_before",
                    "actual_or_after",
                    "detail",
                ],
            )
            self.assertGreater(len(rows), 1)

    def test_cli_flag_validation_and_out_guard(self):
        import contextlib
        import io
        import tempfile

        mod = _load_change_review_module()
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            proj_dir = tmp / "proj"
            proj_dir.mkdir()
            (proj_dir / "board.eprj3").write_text("{}", encoding="utf-8")
            expected_path = FIXTURES / "expected_changes.yaml"
            before_file = FIXTURES / "before.json"
            after_file = FIXTURES / "complete.json"
            bom_file = FIXTURES / "complete-bom.csv"
            out_dir = tmp / "out"

            bad_argvs = [
                # Both --before and --before-project
                [
                    "--before", str(before_file),
                    "--before-project", str(proj_dir),
                    "--after", str(after_file),
                    "--expected", str(expected_path),
                    "--out", str(out_dir),
                ],
                # Both --bom and --auto-bom
                [
                    "--before", str(before_file),
                    "--after-project", str(proj_dir),
                    "--bom", str(bom_file),
                    "--auto-bom",
                    "--expected", str(expected_path),
                    "--out", str(out_dir),
                ],
                # --auto-bom without --after-project
                [
                    "--before", str(before_file),
                    "--after", str(after_file),
                    "--auto-bom",
                    "--expected", str(expected_path),
                    "--out", str(out_dir),
                ],
                # --out inside project directory
                [
                    "--before-project", str(proj_dir),
                    "--after-project", str(proj_dir),
                    "--expected", str(expected_path),
                    "--out", str(proj_dir / "nested-out"),
                ],
            ]
            for argv in bad_argvs:
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as ctx:
                        mod.main(argv)
                self.assertEqual(ctx.exception.code, 2)

    def test_cli_fails_if_live_project_raw_hash_changes_during_read(self):
        import contextlib
        import io
        import tempfile
        from unittest import mock

        mod = _load_change_review_module()
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            proj_dir = tmp / "proj"
            proj_dir.mkdir()
            (proj_dir / "board.eprj3").write_text("{}", encoding="utf-8")
            out_dir = tmp / "out"

            with (
                mock.patch.object(
                    mod, "raw_hash", side_effect=["sha256:before", "sha256:changed"]
                ),
                mock.patch.object(mod, "take_snapshot", return_value=load_json("before.json")),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                rc = mod.main(
                    [
                        "--before-project", str(proj_dir),
                        "--after", str(FIXTURES / "complete.json"),
                        "--expected", str(FIXTURES / "expected_changes.yaml"),
                        "--out", str(out_dir),
                    ]
                )
            self.assertEqual(rc, 2)

    def test_footprint_normalization_matches_standard_easyeda_labels_and_rejects_placeholders(self):
        mod = _load_change_review_module()
        snap = {
            "schema": "snapshot/v1",
            "components": [
                {"ref": "R1", "footprintName": "0603", "value": "10k"},
                {"ref": "U1", "footprintName": "SOT-223", "value": "AMS1117"},
                {"ref": "BZ1", "footprintName": "SMD", "value": "Buzzer"},
                {"ref": "J1", "footprintName": "-", "value": "Type-C"},
            ],
        }
        bom = (
            "Designator,Value,Footprint,Manufacturer Part,Supplier Part\n"
            "R1,10k,R0603,,\n"
            "U1,AMS1117,SOT-223-3_L6.5-W3.4-P2.30-LS7.0-BR,,\n"
            "BZ1,Buzzer,BUZ-SMD_4P-L8.5-W8.5-TL,,\n"
            "J1,Type-C,USB-SMD_KH-TYPE-C-2P,,\n"
        )
        exact = mod._bom_review(snap, bom, ["footprint"], normalize_footprint=False)
        self.assertEqual(exact["state"], "FAIL")
        self.assertEqual(exact["footprint_mode"], "exact")
        self.assertEqual(len(exact["mismatches"]), 4)

        norm = mod._bom_review(snap, bom, ["footprint"], normalize_footprint=True)
        self.assertEqual(norm["state"], "FAIL")
        self.assertEqual(norm["footprint_mode"], "normalized")
        # Only generic placeholders ('SMD', '-') remain mismatched
        self.assertEqual(
            [m["ref"] for m in norm["mismatches"]], ["BZ1", "J1"]
        )
        self.assertEqual(
            [(m["ref"], m["match_mode"]) for m in norm["normalized_matches"]],
            [("R1", "normalized"), ("U1", "normalized")],
        )

    def test_footprint_alias_map_passes_and_records_match_mode(self):
        mod = _load_change_review_module()
        snap = {
            "schema": "snapshot/v1",
            "components": [
                {"ref": "R1", "footprintName": "0603", "value": "10k"},
                {"ref": "BZ1", "footprintName": "SMD", "value": "Buzzer"},
            ],
        }
        bom = (
            "Designator,Value,Footprint,Manufacturer Part,Supplier Part\n"
            "R1,10k,R0603,,\n"
            "BZ1,Buzzer,BUZ-SMD_4P-L8.5-W8.5-TL,,\n"
        )
        res = mod._bom_review(
            snap,
            bom,
            ["footprint"],
            normalize_footprint=True,
            footprint_aliases={"SMD": "BUZ-SMD_4P-L8.5-W8.5-TL"},
        )
        self.assertEqual(res["state"], "PASS")
        self.assertEqual(
            [(m["ref"], m["match_mode"]) for m in res["normalized_matches"]],
            [("BZ1", "alias"), ("R1", "normalized")],
        )

    def test_desensitized_bom_consistency_5case_pack_and_zero_write(self):
        import contextlib
        import hashlib
        import io
        import json
        import tempfile

        mod = _load_change_review_module()
        pack = FIXTURES / "bom-consistency"
        inputs = [
            pack / "snapshot.json",
            pack / "bom.csv",
            pack / "expected.yaml",
        ]
        before_hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}

        with tempfile.TemporaryDirectory() as tmp_name:
            out_dir = Path(tmp_name) / "out"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = mod.main(
                    [
                        "--before", str(pack / "snapshot.json"),
                        "--after", str(pack / "snapshot.json"),
                        "--expected", str(pack / "expected.yaml"),
                        "--bom", str(pack / "bom.csv"),
                        "--out", str(out_dir),
                    ]
                )
            self.assertEqual(rc, 1)
            report = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
            bom = report["bom_review"]
            self.assertEqual(bom["state"], "FAIL")
            self.assertEqual(bom["value_mode"], "normalized")
            self.assertEqual(bom["footprint_mode"], "normalized")
            # Negative cases: R_LOAD (value vs MPN) and U_REG (footprint mapping)
            self.assertEqual(
                [(m["ref"], m["field"], m["status"]) for m in bom["mismatches"]],
                [
                    ("R_LOAD", "value", "needs_review"),
                    ("U_REG", "footprint", "needs_review"),
                ],
            )
            # Intentional exception: R_OPT recorded transparently
            self.assertEqual(
                [(e["ref"], e["field"], e["status"]) for e in bom["approved_exceptions"]],
                [("R_OPT", "value", "approved_exception")],
            )
            # Positive normalization matches include C_DEC (100nF == 0.1uF) and R_PU (4.7K == 4.7kΩ)
            norm_keys = {(m["ref"], m["field"], m["match_mode"]) for m in bom["normalized_matches"]}
            self.assertIn(("C_DEC", "value", "value_normalized"), norm_keys)
            self.assertIn(("R_PU", "value", "value_normalized"), norm_keys)
            self.assertIn(("R_CTRL", "footprint", "normalized"), norm_keys)
            # Every evidence item carries traceable ref, field, mpn, footprint, rule, source, status
            self.assertTrue(len(bom["evidence_items"]) >= 20)
            for item in bom["evidence_items"]:
                for key in ("ref", "field", "mpn", "footprint", "rule", "source", "status"):
                    self.assertIn(key, item)

        after_hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}
        self.assertEqual(before_hashes, after_hashes)


if __name__ == "__main__":
    unittest.main()

