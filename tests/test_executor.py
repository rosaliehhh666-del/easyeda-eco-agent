"""Unit tests for executor backup/restore, operation scripts, postconditions and CLI."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

from eir import assertions, changeset, cli, errors, executor, snapshot


def _write_project(root: Path) -> None:
    (root / "sch" / "Schematic1").mkdir(parents=True)
    (root / "pcb").mkdir()
    (root / "board.eprj3").write_text('{"format":"folder"}\n', encoding="utf-8")
    (root / "sch" / "Schematic1" / "P1.esch2").write_text('{"type":"DOCHEAD"}\n', encoding="utf-8")
    (root / "pcb" / "PCB1.epcb2").write_text("pcb-data\n", encoding="utf-8")


def _snap(parts: dict[str, list[tuple[str, str | None]]], value: dict[str, str] | None = None) -> dict:
    """Minimal snapshot with pins/nets for postcondition tests."""
    pins = []
    labels: dict[str, list[str]] = {}
    comps = []
    for ref, entries in parts.items():
        numbers = []
        for number, label in entries:
            numbers.append(number)
            pins.append({"ref": ref, "number": number, "name": number, "x": 0, "y": 0, "netLabel": label, "net": None})
            if label:
                labels.setdefault(label, []).append(f"{ref}.{number}")
        comps.append(
            {
                "ref": ref, "uniqueId": "u-" + ref, "primitiveId": "p-" + ref,
                "value": (value or {}).get(ref), "device": "d-" + ref, "deviceName": None,
                "symbol": "s-" + ref, "footprint": "f-" + ref, "footprintName": "0603",
                "manufacturerPart": "MPN-" + ref, "supplierPart": "C-" + ref,
                "lcscPartName": "", "at": [0, 0], "rotation": 0, "mirror": False,
                "pinNumbers": sorted(numbers),
            }
        )
    nets = []
    id_by_label = {}
    for label, eps in sorted(labels.items()):
        ident = snapshot.net_identity(eps)
        id_by_label[label] = ident
        nets.append({"identity": ident, "label": label, "labels": [label], "endpoints": sorted(eps)})
    for p in pins:
        if p["netLabel"]:
            p["net"] = id_by_label[p["netLabel"]]
    return {
        "schema": "snapshot/v1",
        "project": {"projectId": "p", "friendlyName": "b", "name": "/b"},
        "schematic": {"name": "S", "page": "P1", "pageUuid": "p1"},
        "components": comps,
        "pins": pins,
        "nets": nets,
        "blocks": None,
        "protected": [],
        "hashes": {},
    }


def _base_changeset(postconditions: list[dict], protected: list[dict] | None = None) -> dict:
    return {
        "schema": "changeset/v1",
        "changesetId": "CS-1",
        "round": 1,
        "baseline": {
            "projectId": "p",
            "raw": "sha256:" + "1" * 64,
            "semantic": "sha256:" + "2" * 64,
            "intent": "sha256:" + "3" * 64,
            "protected": snapshot.hash_canonical([]),
        },
        "preconditions": [],
        "operations": [{"seq": 1, "op": "set_property", "ref": "R1", "properties": {"Value": "2k"}}],
        "protectedObjects": protected or [],
        "blockUpdates": [],
        "postconditions": postconditions,
    }


class BackupRestoreTests(unittest.TestCase):
    def test_backup_then_restore_is_byte_identical(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            project = tmp_path / "board"
            _write_project(project)
            before = snapshot.raw_hash(project)
            backup_dir = tmp_path / "backup"
            manifest = executor.backup_project(project, backup_dir)
            self.assertEqual(manifest["rawHash"], before)
            self.assertEqual(manifest["files"], 3)
            self.assertTrue((backup_dir / "manifest.json").is_file())

            # modify existing, add an extra source file, then restore
            (project / "pcb" / "PCB1.epcb2").write_text("changed\n", encoding="utf-8")
            (project / "sch" / "Schematic1" / "extra.esch2").write_text("extra\n", encoding="utf-8")
            self.assertNotEqual(snapshot.raw_hash(project), before)
            restored = executor.restore_project(project, backup_dir)
            self.assertTrue(restored["restored"])
            self.assertEqual(restored["rawHash"], before)
            self.assertEqual(snapshot.raw_hash(project), before)
            self.assertFalse((project / "sch" / "Schematic1" / "extra.esch2").exists())
            self.assertEqual((project / "pcb" / "PCB1.epcb2").read_text(encoding="utf-8"), "pcb-data\n")

    def test_tampered_backup_fails_with_rollback_code_and_leaves_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            project = tmp_path / "board"
            _write_project(project)
            backup_dir = tmp_path / "backup"
            executor.backup_project(project, backup_dir)
            (project / "pcb" / "PCB1.epcb2").write_text("changed\n", encoding="utf-8")
            changed_hash = snapshot.raw_hash(project)
            # tamper with backup payload
            (backup_dir / "files" / "pcb" / "PCB1.epcb2").write_text("tampered\n", encoding="utf-8")
            with self.assertRaises(errors.EirError) as ctx:
                executor.restore_project(project, backup_dir)
            self.assertEqual(ctx.exception.code, errors.E_ROLLBACK_FAILED)
            self.assertEqual(ctx.exception.exit_code, errors.EXIT_ROLLBACK_FAILED)
            self.assertEqual(snapshot.raw_hash(project), changed_hash)

    def test_concurrent_changes_detects_new_or_unexpected_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "board"
            _write_project(project)
            baseline = executor.file_manifest(project)
            self.assertEqual(
                executor._concurrent_changes(project, baseline, "Schematic1"),
                {"new": [], "changed": [], "removed": []},
            )
            # editor's own expected writes are ignored
            (project / "sch" / "Schematic1" / "P1.esch2").write_text("editor-write\n", encoding="utf-8")
            (project / "board.eprj3").write_text('{"format":"folder","v":2}\n', encoding="utf-8")
            self.assertEqual(
                executor._concurrent_changes(project, baseline, "Schematic1"),
                {"new": [], "changed": [], "removed": []},
            )
            # new source file and unexpected modified file are reported
            (project / "external-edit.marker").write_text("human edit\n", encoding="utf-8")
            (project / "pcb" / "PCB1.epcb2").write_text("human pcb edit\n", encoding="utf-8")
            changes = executor._concurrent_changes(project, baseline, "Schematic1")
            self.assertIn("external-edit.marker", changes["new"])
            self.assertIn("pcb/PCB1.epcb2", changes["changed"])

    def test_missing_backup_manifest_fails_with_rollback_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "board"
            _write_project(project)
            with self.assertRaises(errors.EirError) as ctx:
                executor.restore_project(project, Path(tmp) / "nope")
            self.assertEqual(ctx.exception.code, errors.E_ROLLBACK_FAILED)
            self.assertEqual(ctx.exception.exit_code, errors.EXIT_ROLLBACK_FAILED)


class OperationScriptTests(unittest.TestCase):
    def test_script_rendering_contains_scope_and_op(self) -> None:
        scope = {"projectId": "p1", "schematicName": "S", "pageName": "P1"}
        op = {"seq": 1, "op": "disconnect_pin", "pin": "LED2.2"}
        script = executor.build_op_script(scope, op)
        self.assertIn("LED2.2", script)
        self.assertIn("p1", script)
        self.assertIn("removePinWires", script)
        with self.assertRaises(errors.EirError) as ctx:
            executor.build_op_script(scope, {"seq": 1, "op": "redraw_board"})
        self.assertEqual(ctx.exception.code, "E_OP_NOT_ALLOWED")


class PostconditionTests(unittest.TestCase):
    def test_bom_nets_protected_and_diff_allowlist(self) -> None:
        before = _snap({"R1": [("1", "3V3"), ("2", "LED_A")], "BZ1": [("1", "3V3"), ("2", None)]})
        after = _snap(
            {
                "R1": [("1", "3V3"), ("2", "LED_A")],
                "BZ1": [("1", "3V3"), ("2", None)],
                "R2": [("1", "LED_A"), ("2", "GND")],
            }
        )
        cs = _base_changeset(
            [
                {"type": "bom_delta", "expect": {"add": 1, "remove": 0, "replace": 0}},
                {"type": "nets_changed", "expect": {"added": 2, "removed": 1}},
                {"type": "protected_unchanged"},
                {"type": "diff_allowlist", "allow": [{"ref": "R2"}, {"kind": "net"}]},
            ],
            protected=[{"kind": "footprint", "ref": "R1"}],
        )
        degraded: list[dict] = []
        results = executor.evaluate_postconditions(cs, before, after, degraded=degraded)
        self.assertEqual([(r["type"], r["state"]) for r in results], [
            ("bom_delta", "PASS"),
            ("nets_changed", "PASS"),
            ("protected_unchanged", "PASS"),
            ("diff_allowlist", "PASS"),
        ])
        self.assertEqual(executor.postconditions_state(results), "PASS")
        self.assertEqual(degraded, [])

    def test_bom_delta_failure_and_uncovered_diff(self) -> None:
        before = _snap({"R1": [("1", "3V3"), ("2", "LED_A")]})
        after = _snap({"R1": [("1", "3V3"), ("2", "LED_A")], "R2": [("1", "LED_A"), ("2", "GND")]})
        cs = _base_changeset(
            [
                {"type": "bom_delta", "expect": {"add": 0, "remove": 0, "replace": 0}},
                {"type": "diff_allowlist", "allow": []},
            ]
        )
        results = executor.evaluate_postconditions(cs, before, after)
        self.assertEqual(results[0]["state"], "FAIL")
        self.assertEqual(results[1]["state"], "FAIL")

    def test_board_outline_only_is_skip_and_degraded(self) -> None:
        snap = _snap({"R1": [("1", "3V3")]})
        cs = _base_changeset([{"type": "protected_unchanged"}], protected=[{"kind": "board_outline"}])
        degraded: list[dict] = []
        results = executor.evaluate_postconditions(cs, snap, copy.deepcopy(snap), degraded=degraded)
        self.assertEqual(results[0]["state"], "SKIP")
        self.assertEqual(degraded[0]["capability"], "pcb.readonly")

    def test_footprint_change_fails_protected(self) -> None:
        before = _snap({"R1": [("1", "3V3")]})
        after = copy.deepcopy(before)
        after["components"][0]["footprint"] = "other-footprint"
        cs = _base_changeset([{"type": "protected_unchanged"}], protected=[{"kind": "footprint", "ref": "R1"}])
        results = executor.evaluate_postconditions(cs, before, after)
        self.assertEqual(results[0]["state"], "FAIL")

    def test_intent_pass_uses_updated_blocks(self) -> None:
        before = _snap({"R1": [("1", "3V3"), ("2", "LED_A")], "LED1": [("1", "LED_A"), ("2", "GND")]})
        after = _snap(
            {
                "R1": [("1", "3V3"), ("2", "LED_A")],
                "LED1": [("1", "LED_A"), ("2", "GND")],
                "LED2": [("1", "3V3"), ("2", "GND")],
            }
        )
        blocks = {
            "version": 1,
            "blocks": [
                {
                    "id": "POWER_INDICATOR",
                    "intent": "power_on_indicator",
                    "members": ["R1", "LED1", "LED2"],
                    "ports": [
                        {"id": "VIN", "net": "3V3", "role": "supply"},
                        {"id": "GND", "net": "GND", "role": "ground"},
                    ],
                    "requires": [
                        {
                            "id": "current_limit",
                            "assert": {
                                "type": "no_bypass_path",
                                "from": {"port": "VIN"},
                                "to": {"port": "GND"},
                                "must_pass_through": [{"kind": "resistor"}],
                            },
                        }
                    ],
                }
            ],
        }
        # LED2 bypasses the resistor -> FAIL
        cs = _base_changeset([{"type": "intent_pass", "blocks": ["POWER_INDICATOR"]}])
        results = executor.evaluate_postconditions(cs, before, after, updated_blocks=blocks)
        self.assertEqual(results[0]["state"], "FAIL")
        # removing the bypassing LED2 makes it PASS
        after_ok = _snap({"R1": [("1", "3V3"), ("2", "LED_A")], "LED1": [("1", "LED_A"), ("2", "GND")]})
        results = executor.evaluate_postconditions(cs, before, after_ok, updated_blocks=blocks)
        self.assertEqual(results[0]["state"], "PASS")


class CliApplyInputTests(unittest.TestCase):
    def test_invalid_changeset_returns_exit_3_before_touching_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"schema": "changeset/v1"}), encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["apply", "--project", str(Path(tmp) / "nope"), "--changeset", str(bad)])
            self.assertEqual(code, errors.EXIT_INVALID_INPUT)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["error"]["code"], errors.E_CHANGESET_INVALID)

    def test_missing_changeset_file_returns_exit_3(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["apply", "--project", "x", "--changeset", "no-such-file.json"])
        self.assertEqual(code, errors.EXIT_INVALID_INPUT)
        self.assertEqual(json.loads(buf.getvalue())["error"]["code"], errors.E_INVALID_INPUT)


if __name__ == "__main__":
    unittest.main()
