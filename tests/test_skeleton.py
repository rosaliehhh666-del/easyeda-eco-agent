"""Smoke tests for the M1 skeleton (no desktop client required)."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from eir import __version__
from eir import assertions, blocks, changeset, cli, diff, errors, executor, graph, loop, matrix, regression, report, selftest, snapshot
from eir.adapter import AdapterError, is_local_folder_project, parse_json_output, parse_version, resolve_project_index


class ProtocolConstantsTest(unittest.TestCase):
    def test_module_surface_exists(self) -> None:
        for module in (assertions, blocks, changeset, diff, executor, graph, loop, matrix, regression, report, selftest, snapshot):
            self.assertTrue(hasattr(module, "__doc__"))

    def test_seven_ops(self) -> None:
        self.assertEqual(
            set(changeset.OPS),
            {
                "ensure_component",
                "remove_component",
                "set_property",
                "replace_component",
                "ensure_net_label",
                "ensure_connection",
                "disconnect_pin",
            },
        )
        self.assertEqual(len(changeset.OPS), 7)

    def test_six_assertion_types(self) -> None:
        self.assertEqual(
            set(blocks.ASSERTION_TYPES),
            {
                "path_matches",
                "no_bypass_path",
                "pin_connected",
                "net_equivalent",
                "nets_not_equivalent",
                "diff_allowlist",
            },
        )
        self.assertEqual(len(blocks.ASSERTION_TYPES), 6)

    def test_four_hashes_and_exit_codes(self) -> None:
        self.assertEqual(snapshot.HASH_KEYS, ("raw", "semantic", "intent", "protected"))
        self.assertEqual(
            (errors.EXIT_OK, errors.EXIT_FAIL, errors.EXIT_BLOCKED, errors.EXIT_INVALID_INPUT, errors.EXIT_ROLLBACK_FAILED),
            (0, 1, 2, 3, 4),
        )
        self.assertEqual(changeset.BASELINE_HASH_KEYS, snapshot.HASH_KEYS)


class AdapterHelpersTest(unittest.TestCase):
    def test_parse_version(self) -> None:
        self.assertEqual(parse_version("4.1.128.eafc08c8"), (4, 1, 128))
        self.assertEqual(parse_version("4.1.118"), (4, 1, 118))
        self.assertIsNone(parse_version(None))
        self.assertIsNone(parse_version("not-a-version"))

    def test_parse_json_output_tolerates_noise(self) -> None:
        payload = parse_json_output('NODE_OPTION warning\n\n{"ok": true, "value": {"x": 1}}\n')
        self.assertEqual(payload, {"ok": True, "value": {"x": 1}})
        with self.assertRaises(ValueError):
            parse_json_output("")

    def test_resolve_project_index_and_local_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            index = root / "board.eprj3"
            index.write_text("{}", encoding="utf-8")
            self.assertEqual(resolve_project_index(root), index)
            self.assertEqual(resolve_project_index(index), index)
            self.assertTrue(is_local_folder_project(root))
            self.assertFalse(is_local_folder_project(root / "missing"))
            with self.assertRaises(AdapterError):
                resolve_project_index(root / "missing")


class SnapshotHashingTest(unittest.TestCase):
    def test_raw_hash_is_deterministic_and_ignores_noise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "board.eprj3").write_text("{}", encoding="utf-8")
            (root / "sch").mkdir()
            (root / "sch" / "P1.esch2").write_text("row1\n", encoding="utf-8")
            first = snapshot.raw_hash(root)
            self.assertTrue(first.startswith("sha256:"))
            self.assertEqual(first, snapshot.raw_hash(root))

            # runtime backups / temp files must not affect raw_hash
            (root / ".eir").mkdir()
            (root / ".eir" / "backup.txt").write_text("noise", encoding="utf-8")
            (root / "sch" / "P1.esch2.tmp").write_text("temp", encoding="utf-8")
            self.assertEqual(first, snapshot.raw_hash(root))

            # a real source change must affect raw_hash
            (root / "sch" / "P1.esch2").write_text("row1\nrow2\n", encoding="utf-8")
            self.assertNotEqual(first, snapshot.raw_hash(root))

    def test_manifest_sorted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "b.eprj3").write_text("{}", encoding="utf-8")
            (root / "a.eprj3").write_text("{}", encoding="utf-8")
            self.assertEqual([e["path"] for e in snapshot.file_manifest(root)], ["a.eprj3", "b.eprj3"])

    def test_hash_canonical_is_order_independent(self) -> None:
        self.assertEqual(snapshot.hash_canonical({"a": 1, "b": 2}), snapshot.hash_canonical({"b": 2, "a": 1}))


class CliSkeletonTest(unittest.TestCase):
    def test_version_string(self) -> None:
        self.assertTrue(__version__)

    def test_export_without_inputs_is_invalid(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["export", "--bom"])
        self.assertEqual(code, errors.EXIT_INVALID_INPUT)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], errors.E_INVALID_INPUT)

    def test_doctor_with_missing_exe_is_blocked(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["doctor", "--exe", "definitely-not-a-real-lceda-exe"])
        self.assertEqual(code, errors.EXIT_BLOCKED)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], errors.E_ADAPTER_UNAVAILABLE)

    def test_selftest_requires_a_selection(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = selftest.main([])
        self.assertEqual(code, errors.EXIT_INVALID_INPUT)
        self.assertEqual(json.loads(buf.getvalue())["error"]["code"], errors.E_INVALID_INPUT)


if __name__ == "__main__":
    unittest.main()
