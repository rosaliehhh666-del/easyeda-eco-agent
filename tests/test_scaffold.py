from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from eir import blocks, cli, regression, scaffold


def _snapshot() -> dict:
    return {
        "schema": "snapshot/v1",
        "components": [
            {"ref": "U1", "footprint": "pkg-u1", "footprintName": "IC"},
            {"ref": "C1", "footprint": None, "footprintName": None},
        ],
        "pins": [
            {"ref": "U1", "number": "1", "netLabel": "3V3", "net": "net-3v3"},
            {"ref": "U1", "number": "2", "netLabel": "GND", "net": "net-gnd"},
            {"ref": "C1", "number": "1", "netLabel": "3V3", "net": "net-3v3"},
            {"ref": "C1", "number": "2", "netLabel": "GND", "net": "net-gnd"},
        ],
        "nets": [
            {"identity": "net-3v3", "label": "3V3", "labels": ["3V3"], "endpoints": ["U1.1", "C1.1"]},
            {"identity": "net-gnd", "label": "GND", "labels": ["GND"], "endpoints": ["U1.2", "C1.2"]},
        ],
    }


class ScaffoldTest(unittest.TestCase):
    def test_generated_drafts_lint_and_check_baseline_snapshot(self) -> None:
        snapshot_doc = _snapshot()
        documents = scaffold.build_documents(snapshot_doc)
        blocks_doc = documents["blocks.yaml"]
        suite_doc = documents["tests.yaml"]

        self.assertEqual(len(blocks_doc["blocks"]), 2)
        self.assertEqual(documents["_summary"]["connectedPinAssertions"], 4)
        self.assertEqual(
            documents["protected_objects.yaml"]["protectedObjects"],
            [{"kind": "footprint", "ref": "U1"}],
        )
        self.assertEqual(blocks.lint_blocks(blocks_doc, snapshot_doc), [])
        self.assertTrue(regression.run_regression(suite_doc, snapshot_doc)["passed"])

    def test_cli_writes_review_drafts_and_refuses_to_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot_path = root / "snapshot.json"
            out_dir = root / "scaffold"
            snapshot_path.write_text(json.dumps(_snapshot()), encoding="utf-8")

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                result = cli.main(
                    ["scaffold", "--snapshot", str(snapshot_path), "--out", str(out_dir)]
                )
            self.assertEqual(result, 0)
            payload = json.loads(stdout.getvalue())
            self.assertTrue(payload["reviewRequired"])
            self.assertEqual(len(payload["files"]), 3)
            self.assertTrue((out_dir / "blocks.yaml").is_file())
            self.assertTrue((out_dir / "tests.yaml").is_file())
            self.assertTrue((out_dir / "protected_objects.yaml").is_file())

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                result = cli.main(
                    ["scaffold", "--snapshot", str(snapshot_path), "--out", str(out_dir)]
                )
            self.assertEqual(result, 3)
            self.assertEqual(
                json.loads(stdout.getvalue())["error"]["code"],
                "E_INVALID_INPUT",
            )

    def test_rejects_duplicate_component_refs_and_unknown_pin_refs(self) -> None:
        wrong_schema = _snapshot()
        wrong_schema["schema"] = "other/v1"
        with self.assertRaisesRegex(ValueError, "snapshot schema"):
            scaffold.build_documents(wrong_schema)

        duplicate = _snapshot()
        duplicate["components"].append({"ref": "U1"})
        with self.assertRaisesRegex(ValueError, "duplicate component ref"):
            scaffold.build_documents(duplicate)

        unknown_pin = _snapshot()
        unknown_pin["pins"].append({"ref": "R99", "number": "1", "netLabel": "GND"})
        with self.assertRaisesRegex(ValueError, "unknown ref"):
            scaffold.build_documents(unknown_pin)


if __name__ == "__main__":
    unittest.main()
