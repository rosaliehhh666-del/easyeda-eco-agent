"""Unit tests for the golden round-trip test (G22) and its CLI (client mocked)."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eir import cli, errors, golden, snapshot


def _write_project(root: Path) -> None:
    (root / "sch" / "Schematic1").mkdir(parents=True)
    (root / "pcb").mkdir()
    (root / "board.eprj3").write_text('{"format":"folder"}\n', encoding="utf-8")
    (root / "sch" / "Schematic1" / "P1.esch2").write_text('{"type":"DOCHEAD"}\n', encoding="utf-8")
    (root / "pcb" / "PCB1.epcb2").write_text("pcb-data\n", encoding="utf-8")


def _snap(mpn: str = "0603WAF1001T5E", raw: str = "sha256:" + "a" * 64, files: list[dict] | None = None):
    pins = [
        {"ref": "R1", "number": "1", "name": "1", "x": 0, "y": 0, "netLabel": "NET_A", "net": "sha256:" + "1" * 64},
        {"ref": "R1", "number": "2", "name": "2", "x": 0, "y": 0, "netLabel": None, "net": None},
    ]
    nets = [{"identity": "sha256:" + "1" * 64, "label": "NET_A", "labels": ["NET_A"], "endpoints": ["R1.1"]}]
    comps = [
        {
            "ref": "R1",
            "uniqueId": "gge1",
            "primitiveId": "pid-r1",
            "value": "1kΩ",
            "device": "dev-r",
            "deviceName": "resistor",
            "symbol": "sym-r",
            "footprint": "fp-r",
            "footprintName": "R0603",
            "manufacturerPart": mpn,
            "supplierPart": "C21190",
            "lcscPartName": "1kΩ",
            "at": [300, 200],
            "rotation": 0,
            "mirror": False,
            "pinNumbers": ["1", "2"],
        }
    ]
    semantic = snapshot.hash_canonical({"components": comps, "nets": nets})
    return {
        "schema": "snapshot/v1",
        "project": {"projectId": "p", "friendlyName": "board", "name": "/board"},
        "schematic": {"name": "Schematic1", "page": "P1", "pageUuid": "p1"},
        "components": comps,
        "pins": pins,
        "nets": nets,
        "files": files or [],
        "blocks": None,
        "protected": [],
        "hashes": {
            "raw": raw,
            "semantic": semantic,
            "intent": snapshot.hash_canonical(None),
            "protected": snapshot.hash_canonical([]),
        },
        "provenance": {},
    }


class CompareRoundtripTest(unittest.TestCase):
    def test_identical_snapshots_have_no_differences(self) -> None:
        cmp = golden.compare_roundtrip(_snap(), _snap())
        self.assertTrue(cmp["semanticEqual"])
        self.assertTrue(cmp["rawEqual"])
        self.assertEqual(cmp["differences"], [])

    def test_raw_only_change_keeps_semantic_equal(self) -> None:
        before = _snap(
            raw="sha256:" + "a" * 64,
            files=[{"path": "board.eprj3", "size": 10, "sha256": "a" * 64}],
        )
        after = _snap(
            raw="sha256:" + "b" * 64,
            files=[{"path": "board.eprj3", "size": 12, "sha256": "b" * 64}],
        )
        cmp = golden.compare_roundtrip(before, after)
        self.assertTrue(cmp["semanticEqual"])
        self.assertFalse(cmp["rawEqual"])
        self.assertEqual(cmp["differences"], [])
        self.assertEqual(cmp["rawFileDiff"]["files"]["changed"], ["board.eprj3"])

    def test_semantic_change_is_localized(self) -> None:
        before = _snap()
        after = _snap(mpn="0603WAF1002T5E")
        cmp = golden.compare_roundtrip(before, after)
        self.assertFalse(cmp["semanticEqual"])
        self.assertEqual(len(cmp["differences"]), 1)
        diff = cmp["differences"][0]
        self.assertEqual(diff["kind"], "component")
        self.assertEqual(diff["ref"], "R1")
        self.assertEqual(diff["fields"], ["manufacturerPart"])
        self.assertEqual(diff["before"]["manufacturerPart"], "0603WAF1001T5E")
        self.assertEqual(diff["after"]["manufacturerPart"], "0603WAF1002T5E")

    def test_added_component_and_net_are_reported(self) -> None:
        before = _snap()
        after = _snap()
        after["components"].append(
            dict(after["components"][0], ref="R2", uniqueId="gge2", primitiveId="pid-r2")
        )
        after["nets"].append({"identity": "sha256:" + "2" * 64, "label": "B", "labels": ["B"], "endpoints": ["R2.1"]})
        after["hashes"]["semantic"] = snapshot.hash_canonical({"components": after["components"], "nets": after["nets"]})
        cmp = golden.compare_roundtrip(before, after)
        self.assertFalse(cmp["semanticEqual"])
        kinds = sorted((d["kind"], d.get("ref") or d.get("identity"), d["change"]) for d in cmp["differences"])
        self.assertIn(("component", "R2", "added"), kinds)
        self.assertIn(("net", "sha256:" + "2" * 64, "added"), kinds)


class RunGoldenTest(unittest.TestCase):
    def _patches(self, before, after, actions):
        return (
            mock.patch.object(golden.snapshot, "take_snapshot", side_effect=[before, after]),
            mock.patch.object(golden, "write_back", return_value=actions),
        )

    def test_pass_when_semantic_hash_unchanged(self) -> None:
        before = _snap()
        after = _snap(raw="sha256:" + "b" * 64)
        actions = {"ok": True, "requested": 1, "written": 1, "writtenRefs": ["R1"], "errors": [], "saveOk": True, "persist": {"ok": True}}
        p_snap, p_write = self._patches(before, after, actions)
        with tempfile.TemporaryDirectory() as tmp_name:
            project = Path(tmp_name) / "board"
            _write_project(project)
            with p_snap, p_write:
                report = golden.run_golden(project)
            self.assertTrue(report["ok"])
            self.assertEqual(report["state"], "PASS")
            self.assertTrue(report["semanticEqual"])
            self.assertFalse(report["rawEqual"])
            self.assertIsNone(report["restored"])
            self.assertEqual(report["schema"], "golden/v1")

    def test_semantic_change_fails_and_restores_backup(self) -> None:
        before = _snap()
        after = _snap(mpn="0603WAF1002T5E", raw="sha256:" + "b" * 64)
        actions = {"ok": True, "requested": 1, "written": 1, "writtenRefs": ["R1"], "errors": [], "saveOk": True, "persist": {"ok": True}}
        p_snap, p_write = self._patches(before, after, actions)
        with tempfile.TemporaryDirectory() as tmp_name:
            project = Path(tmp_name) / "board"
            _write_project(project)
            original_raw = snapshot.raw_hash(project)
            # simulate the write-back touching the file on disk so restore is observable
            with p_snap, p_write:
                report = golden.run_golden(project)
            self.assertFalse(report["ok"])
            self.assertEqual(report["state"], "FAIL")
            self.assertIn("semantic_hash changed", report["reason"])
            self.assertIsNotNone(report["restored"])
            self.assertTrue(report["restored"]["ok"])
            self.assertEqual(snapshot.raw_hash(project), original_raw)

    def test_incomplete_write_back_fails_even_if_semantic_equal(self) -> None:
        before = _snap()
        after = _snap()
        actions = {
            "ok": False,
            "requested": 2,
            "written": 1,
            "writtenRefs": ["R1"],
            "errors": [{"designator": "R2", "stage": "update", "error": "boom"}],
        }
        p_snap, p_write = self._patches(before, after, actions)
        with tempfile.TemporaryDirectory() as tmp_name:
            project = Path(tmp_name) / "board"
            _write_project(project)
            with p_snap, p_write:
                report = golden.run_golden(project)
            self.assertFalse(report["ok"])
            self.assertEqual(report["state"], "FAIL")
            self.assertIn("write-back", report["reason"])
            self.assertIsNotNone(report["restored"])

    def test_write_back_exception_is_reported_and_restored(self) -> None:
        before = _snap()
        after = _snap()
        p_snap = mock.patch.object(golden.snapshot, "take_snapshot", side_effect=[before, after])
        p_write = mock.patch.object(
            golden, "write_back", side_effect=errors.EirError("E_OPERATION_FAILED", "editor crashed")
        )
        with tempfile.TemporaryDirectory() as tmp_name:
            project = Path(tmp_name) / "board"
            _write_project(project)
            with p_snap, p_write:
                report = golden.run_golden(project)
            self.assertFalse(report["ok"])
            self.assertIn("E_OPERATION_FAILED", report["reason"])
            self.assertTrue(report["restored"]["ok"])

    def test_missing_project_is_invalid_input(self) -> None:
        with self.assertRaises(errors.EirError) as ctx:
            golden.run_golden("definitely/missing/project")
        self.assertEqual(ctx.exception.code, errors.E_PROJECT_NOT_FOUND)
        self.assertEqual(ctx.exception.exit_code, errors.EXIT_INVALID_INPUT)

    def test_non_local_project_is_unsupported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            legacy = Path(tmp) / "old.eprj2"
            legacy.write_text("{}", encoding="utf-8")
            with self.assertRaises(errors.EirError) as ctx:
                golden.run_golden(legacy)
            self.assertEqual(ctx.exception.code, errors.E_UNSUPPORTED_PROJECT_MODE)
            self.assertEqual(ctx.exception.exit_code, errors.EXIT_BLOCKED)


class GoldenCliTest(unittest.TestCase):
    def test_cli_success_writes_reports(self) -> None:
        fake_report = {
            "schema": "golden/v1",
            "ok": True,
            "state": "PASS",
            "project": {"friendlyName": "board"},
            "hashes": {"before": {}, "after": {}},
            "hashEquality": {"raw": False, "semantic": True, "intent": True, "protected": True},
            "semanticEqual": True,
            "rawEqual": False,
            "writtenBack": {"ok": True, "written": 1, "saveOk": True, "persist": {"ok": True}},
            "differences": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            buf = io.StringIO()
            with mock.patch.object(golden, "run_golden", return_value=dict(fake_report)):
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["golden", "--project", "x", "--out", str(out_dir)])
            self.assertEqual(code, errors.EXIT_OK)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["reports"]["json"], "golden.json")
            self.assertTrue((out_dir / "golden.json").is_file())
            self.assertTrue((out_dir / "golden.md").is_file())

    def test_cli_failure_exit_code(self) -> None:
        fake_report = {
            "schema": "golden/v1",
            "ok": False,
            "state": "FAIL",
            "reason": "semantic_hash changed after write-back (golden bug)",
            "hashEquality": {"semantic": False},
            "hashes": {"before": {}, "after": {}},
            "writtenBack": {"ok": True, "written": 1},
            "differences": [{"kind": "component", "ref": "R1", "change": "changed", "fields": ["value"]}],
        }
        buf = io.StringIO()
        with mock.patch.object(golden, "run_golden", return_value=fake_report):
            with contextlib.redirect_stdout(buf):
                code = cli.main(["golden", "--project", "x"])
        self.assertEqual(code, errors.EXIT_FAIL)
        self.assertFalse(json.loads(buf.getvalue())["ok"])


if __name__ == "__main__":
    unittest.main()
