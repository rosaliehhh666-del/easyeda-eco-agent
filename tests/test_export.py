"""Unit tests for export.py (G8): BOM parsing, snapshot CSV, delta check and CLI."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eir import cli, errors, export, snapshot

HEADER = "No.\tQuantity\tComment\tDesignator\tFootprint\tValue\tManufacturer Part\tManufacturer\tSupplier Part\tSupplier\n"


def make_snap(parts, *, values=None, footprints=None, mpns=None):
    """parts = {ref: [(pin_number, net_label), ...]}."""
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
                "uniqueId": "uid-" + ref,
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
    return {"schema": "snapshot/v1", "components": comps, "pins": pins, "nets": nets}


BEFORE_PARTS = {"R1": [("1", "3V3"), ("2", "LED_A")], "LED1": [("1", "LED_A"), ("2", "GND")]}
AFTER_PARTS = {
    "R1": [("1", "3V3"), ("2", "LED_A")],
    "LED1": [("1", "LED_A"), ("2", "GND")],
    "R10": [("1", "3V3"), ("2", "LED2_A")],
    "LED2": [("1", "LED2_A"), ("2", "GND")],
}


def changeset_with(postconditions):
    return {
        "schema": "changeset/v1",
        "changesetId": "CS-EXP",
        "round": 1,
        "request": "add indicator",
        "baseline": {"projectId": "p", "raw": "r", "semantic": "s", "intent": "i", "protected": "p"},
        "preconditions": [],
        "operations": [],
        "protectedObjects": [],
        "blockUpdates": [],
        "postconditions": postconditions,
    }


class ParseBomTest(unittest.TestCase):
    def test_parse_client_tsv_with_grouped_designators(self):
        text = HEADER + "1\t2\tCL21A106KAYNNNE\tC1,C2\tC0805\t\tCL21A106KAYNNNE\tSAMSUNG\tC2980800\tLCSC\n2\t1\t100nF\tC3\tC0603\t100nF\tCL10B104KB8NNNC\t\tC1591\tLCSC\n"
        rows = export.parse_bom_csv(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["designators"], ["C1", "C2"])
        self.assertEqual(rows[0]["quantity"], 2)
        self.assertEqual(rows[0]["manufacturerPart"], "CL21A106KAYNNNE")
        self.assertEqual(rows[0]["supplierPart"], "C2980800")
        self.assertEqual(rows[1]["designators"], ["C3"])
        self.assertEqual(rows[1]["value"], "100nF")

    def test_parse_comma_csv_and_bom_prefix(self):
        text = "\ufeffNo.,Quantity,Designator,Footprint,Value,Manufacturer Part\n1,1,\"R1, R2\",R0603,1k,MPN-1K\n"
        rows = export.parse_bom_csv(text)
        self.assertEqual(rows[0]["designators"], ["R1", "R2"])
        self.assertEqual(rows[0]["footprint"], "R0603")

    def test_parse_empty_and_invalid(self):
        self.assertEqual(export.parse_bom_csv(""), [])
        self.assertEqual(export.parse_bom_csv("\n\n"), [])
        with self.assertRaises(ValueError):
            export.parse_bom_csv("No,Quantity,Comment\n1,2,10k\n")

    def test_snapshot_bom_csv_groups_like_parts(self):
        snap = make_snap(
            {"R1": [("1", "A")], "R2": [("1", "B")], "LED1": [("1", "A")]},
            values={"R1": "1k", "R2": "1k", "LED1": None},
            footprints={"R1": "R0603", "R2": "R0603", "LED1": "LED0603"},
            mpns={"R1": "MPN-1K", "R2": "MPN-1K", "LED1": "MPN-LED"},
        )
        text = export.snapshot_bom_csv(snap)
        rows = export.parse_bom_csv(text)
        combined = {ref: row for row in rows for ref in row["designators"]}
        self.assertEqual(sorted(combined), ["LED1", "R1", "R2"])
        self.assertEqual(combined["R1"]["quantity"], 2)
        self.assertIn("R1,R2", text)
        self.assertEqual(combined["LED1"]["manufacturerPart"], "MPN-LED")


class ExportBomOfflineTest(unittest.TestCase):
    def setUp(self):
        self.before = make_snap(BEFORE_PARTS, values={"R1": "1k"}, mpns={"R1": "MPN-1K", "LED1": "MPN-LED"})
        self.after = make_snap(AFTER_PARTS, values={"R1": "1k", "R10": "10k"}, mpns={"R1": "MPN-1K", "LED1": "MPN-LED", "R10": "MPN-10K", "LED2": "MPN-LED"})

    def test_offline_export_pass_with_matching_bom_delta(self):
        cs = changeset_with([{"type": "bom_delta", "expect": {"add": 2, "remove": 0, "replace": 0}}])
        with tempfile.TemporaryDirectory() as tmp:
            out_csv = Path(tmp) / "bom.csv"
            rep = export.export_bom(snapshot=self.after, before=self.before, changeset=cs, out=str(out_csv))
            self.assertTrue(rep["ok"])
            self.assertEqual(rep["state"], "PASS")
            self.assertEqual(rep["schema"], "export/v1")
            self.assertTrue(out_csv.is_file() and out_csv.stat().st_size > 0)
            self.assertEqual(rep["bom"]["rows"], 3)
            self.assertEqual(rep["bom"]["designatorCount"], 4)
            self.assertIn("snapshot.components", rep["bom"]["source"])
            self.assertEqual(rep["delta"]["add"], 2)
            self.assertEqual(rep["deltaCheck"]["state"], "PASS")
            self.assertEqual(rep["deltaCheck"]["expected"], {"add": 2, "remove": 0, "replace": 0})
            self.assertEqual(rep["deltaCheck"]["actual"], {"add": 2, "remove": 0, "replace": 0})
            self.assertEqual(rep["consistency"]["missingInCsv"], [])
            self.assertEqual(rep["consistency"]["extraInCsv"], [])
            skips = {s["artifact"]: s["state"] for s in rep["skips"]}
            self.assertEqual(skips, {"gerber": "SKIP", "step": "SKIP"})
            self.assertTrue(rep["skips"][0]["reason"].startswith("Gerber"))

    def test_delta_mismatch_fails(self):
        cs = changeset_with([{"type": "bom_delta", "expect": {"add": 3, "remove": 0, "replace": 0}}])
        with tempfile.TemporaryDirectory() as tmp:
            rep = export.export_bom(snapshot=self.after, before=self.before, changeset=cs, out=str(Path(tmp) / "bom.csv"))
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["state"], "FAIL")
        self.assertEqual(rep["deltaCheck"]["state"], "FAIL")
        self.assertEqual(rep["deltaCheck"]["mismatched"], {"add": {"expected": 3, "actual": 2}})

    def test_delta_check_skips_when_not_checkable(self):
        with tempfile.TemporaryDirectory() as tmp:
            # no changeset
            rep = export.export_bom(snapshot=self.after, out=str(Path(tmp) / "a.csv"))
            self.assertEqual(rep["deltaCheck"]["state"], "SKIP")
            self.assertIsNone(rep["delta"])
            # changeset without a bom_delta postcondition
            rep = export.export_bom(
                snapshot=self.after, before=self.before, changeset=changeset_with([{"type": "intent_pass"}]), out=str(Path(tmp) / "b.csv")
            )
            self.assertEqual(rep["deltaCheck"]["state"], "SKIP")
            self.assertEqual(rep["deltaCheck"]["reason"], "changeset declares no bom_delta postcondition")
            # changeset + bom_delta but no baseline snapshot
            rep = export.export_bom(
                snapshot=self.after,
                changeset=changeset_with([{"type": "bom_delta", "expect": {"add": 2}}]),
                out=str(Path(tmp) / "c.csv"),
            )
            self.assertEqual(rep["deltaCheck"]["state"], "SKIP")
            self.assertIsNone(rep["delta"])
            self.assertTrue(rep["ok"])

    def test_requires_project_or_snapshot(self):
        with self.assertRaises(errors.EirError) as ctx:
            export.export_bom()
        self.assertEqual(ctx.exception.code, errors.E_INVALID_INPUT)
        self.assertEqual(ctx.exception.exit_code, errors.EXIT_INVALID_INPUT)

    def test_empty_snapshot_bom_fails(self):
        empty = make_snap({})
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(errors.EirError) as ctx:
                export.export_bom(snapshot=empty, out=str(Path(tmp) / "bom.csv"))
        self.assertEqual(ctx.exception.code, errors.E_BOM_EXPORT_FAILED)


class ExportBomLiveTest(unittest.TestCase):
    def test_live_text_and_default_output_path(self):
        before = make_snap(BEFORE_PARTS)
        after = make_snap(AFTER_PARTS)
        csv_text = HEADER + "1\t1\t1k\tR1\tR0603\t1k\tMPN-1K\t\tC-R1\tLCSC\n2\t1\tLED\tLED1\tLED0603\t\tMPN-LED\t\tC-LED1\tLCSC\n3\t1\t10k\tR10\tR0603\t10k\tMPN-10K\t\tC-R10\tLCSC\n4\t1\tLED\tLED2\tLED0603\t\tMPN-LED\t\tC-LED2\tLCSC\n"
        cs = changeset_with([{"type": "bom_delta", "expect": {"add": 2, "remove": 0, "replace": 0}}])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "board"
            root.mkdir()
            (root / "board.eprj3").write_text("{}", encoding="utf-8")
            with mock.patch.object(
                export,
                "export_bom_live",
                return_value={"source": "sch_ManufactureData.getBomFile('csv')", "name": "eir-bom.csv", "size": 123, "text": csv_text},
            ) as live:
                rep = export.export_bom(project=root, snapshot=after, before=before, changeset=cs)
            live.assert_called_once()
            self.assertEqual(rep["bom"]["source"], "sch_ManufactureData.getBomFile('csv')")
            self.assertEqual(rep["bom"]["rows"], 4)
            self.assertEqual(rep["deltaCheck"]["state"], "PASS")
            default_csv = root / ".eir" / "exports" / "bom.csv"
            self.assertTrue(default_csv.is_file())
            self.assertEqual(rep["bom"]["path"], str(default_csv))

    def test_out_directory_resolution(self):
        snap = make_snap(AFTER_PARTS)
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "exports"
            out_dir.mkdir()
            rep = export.export_bom(snapshot=snap, out=str(out_dir))
            self.assertEqual(Path(rep["bom"]["path"]), out_dir / "bom.csv")
            self.assertTrue((out_dir / "bom.csv").is_file())
            rep2 = export.export_bom(snapshot=snap, out=str(Path(tmp) / "newdir"))
            self.assertEqual(Path(rep2["bom"]["path"]), Path(tmp) / "newdir" / "bom.csv")

    def test_live_empty_or_unparsable_text_fails(self):
        snap = make_snap(AFTER_PARTS)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "board"
            root.mkdir()
            (root / "board.eprj3").write_text("{}", encoding="utf-8")
            with mock.patch.object(export, "export_bom_live", return_value={"source": "x", "text": "   \n"}):
                with self.assertRaises(errors.EirError) as ctx:
                    export.export_bom(project=root, snapshot=snap)
            self.assertEqual(ctx.exception.code, errors.E_BOM_EXPORT_FAILED)
            with mock.patch.object(export, "export_bom_live", return_value={"source": "x", "text": "ColA,ColB\n1,2\n"}):
                with self.assertRaises(errors.EirError) as ctx:
                    export.export_bom(project=root, snapshot=snap)
            self.assertEqual(ctx.exception.code, errors.E_BOM_EXPORT_FAILED)

    def test_live_mode_with_before_takes_after_snapshot(self):
        root = Path(tempfile.mkdtemp()) / "board"
        root.mkdir(parents=True)
        (root / "board.eprj3").write_text("{}", encoding="utf-8")
        before = make_snap(BEFORE_PARTS)
        after = make_snap(AFTER_PARTS)
        csv_text = export.snapshot_bom_csv(after)
        cs = changeset_with([{"type": "bom_delta", "expect": {"add": 2, "remove": 0, "replace": 0}}])
        with mock.patch.object(export, "export_bom_live", return_value={"source": "live", "text": csv_text}), mock.patch.object(
            export.snapshot_mod, "take_snapshot", return_value=after
        ) as take:
            rep = export.export_bom(project=root, before=before, changeset=cs)
        take.assert_called_once()
        self.assertEqual(rep["deltaCheck"]["state"], "PASS")
        import shutil

        shutil.rmtree(root.parent, ignore_errors=True)


class ExportCliTest(unittest.TestCase):
    def _write(self, tmp: Path, name: str, payload) -> str:
        path = tmp / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def test_cli_offline_bom_export_pass(self):
        before = make_snap(BEFORE_PARTS)
        after = make_snap(AFTER_PARTS)
        cs = changeset_with([{"type": "bom_delta", "expect": {"add": 2, "remove": 0, "replace": 0}}])
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            out_csv = tmp / "bom.csv"
            report_path = tmp / "export.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(
                    [
                        "export",
                        "--bom",
                        "--gerber",
                        "--step",
                        "--snapshot",
                        self._write(tmp, "after.json", after),
                        "--baseline",
                        self._write(tmp, "before.json", before),
                        "--changeset",
                        self._write(tmp, "cs.json", cs),
                        "--out",
                        str(out_csv),
                        "--report",
                        str(report_path),
                    ]
                )
            self.assertEqual(code, errors.EXIT_OK)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["requested"], ["bom", "gerber", "step"])
            self.assertEqual(payload["deltaCheck"]["state"], "PASS")
            self.assertTrue(out_csv.is_file())
            self.assertTrue(report_path.is_file())
            self.assertEqual(json.loads(report_path.read_text(encoding="utf-8"))["state"], "PASS")

    def test_cli_delta_mismatch_exit_1(self):
        before = make_snap(BEFORE_PARTS)
        after = make_snap(AFTER_PARTS)
        cs = changeset_with([{"type": "bom_delta", "expect": {"add": 9}}])
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(
                    [
                        "export",
                        "--bom",
                        "--snapshot",
                        self._write(tmp, "after.json", after),
                        "--baseline",
                        self._write(tmp, "before.json", before),
                        "--changeset",
                        self._write(tmp, "cs.json", cs),
                        "--out",
                        str(tmp / "bom.csv"),
                    ]
                )
            self.assertEqual(code, errors.EXIT_FAIL)
            self.assertEqual(json.loads(buf.getvalue())["deltaCheck"]["state"], "FAIL")

    def test_cli_gerber_only_is_skip_exit_2_without_bom(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            after = self._write(tmp, "after.json", make_snap(AFTER_PARTS))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["export", "--gerber", "--snapshot", after, "--out", str(tmp / "bom.csv")])
            self.assertEqual(code, errors.EXIT_BLOCKED)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["state"], "SKIP")
            self.assertIsNone(payload["bom"])
            self.assertEqual({s["artifact"] for s in payload["skips"]}, {"gerber", "step"})
            self.assertFalse((tmp / "bom.csv").exists())

    def test_cli_input_errors(self):
        cases = [
            ["export"],
            ["export", "--bom"],
            ["export", "--bom", "--snapshot", "a.json", "--project", "b"],
            ["export", "--bom", "--snapshot", "does-not-exist.json"],
        ]
        for argv in cases:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(argv)
            self.assertEqual(code, errors.EXIT_INVALID_INPUT, argv)
            payload = json.loads(buf.getvalue())
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"]["code"], errors.E_INVALID_INPUT, argv)


if __name__ == "__main__":
    unittest.main()
