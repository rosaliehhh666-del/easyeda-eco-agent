"""Unit tests for capability probing and the capabilities/1 manifest (P2/P3/G16)."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eir import capabilities, cli, errors

WRITE_KEYS = (
    "componentAdd",
    "componentUpdate",
    "componentRemove",
    "componentReplace",
    "wireAdd",
    "removePinWires",
    "addNetLabel",
    "documentSave",
)


def make_probe(**overrides):
    probe = {
        "projectId": "proj-1",
        "readyState": "ready",
        "editor": {
            "tabId": "t1",
            "activeKind": "schematic",
            "activeDocumentType": 1,
            "tabs": [
                {"title": "Start Page", "tabId": "tab_page1", "documentType": -1},
                {"title": "P1.Schematic1", "tabId": "t1", "documentType": 1},
            ],
        },
        "netlist": {"ok": True, "length": 4200, "components": 16, "error": None},
        "source": {"ok": True, "designator": "R1", "pins": 2, "geometry": True, "error": None},
        "bom": {"ok": True, "bytes": 900, "rows": 13, "error": None},
        "persist": {"api": True, "ok": True},
        "canvas": {"api": True, "ok": True},
        "writeApis": {key: True for key in WRITE_KEYS},
        "warnings": [],
    }
    probe.update(overrides)
    return probe


def mode_info(**overrides):
    info = {
        "connected": True,
        "versionMatch": True,
        "endpoint": "http://127.0.0.1:1",
        "mode": "headless",
    }
    info.update(overrides)
    return info


class ManifestUnprobedTest(unittest.TestCase):
    def test_unknown_states_and_pcb_degraded(self):
        manifest = capabilities.build_manifest(version_raw="4.1.128", mode_info=mode_info(), project_mode="local-folder")
        self.assertEqual(manifest["schema"], "capabilities/1")
        self.assertEqual(manifest["client"]["version"], "4.1.128")
        self.assertTrue(manifest["client"]["cliCapable"])
        self.assertEqual(manifest["editor"]["activeKind"], None)
        self.assertEqual(manifest["editor"]["projectMode"], "local-folder")
        self.assertEqual(manifest["editor"]["connected"], True)
        self.assertEqual(manifest["editor"]["versionMatch"], True)
        caps = manifest["capabilities"]
        for name in ("source.read", "source.write", "netlist.export", "bom.export", "persist.barrier", "canvas.barrier", "pin.geometry"):
            self.assertEqual(caps[name]["state"], "unknown", name)
        self.assertEqual(caps["source.read"]["critical"], True)
        self.assertEqual(caps["netlist.export"]["critical"], True)
        self.assertEqual(caps["source.write"]["critical"], True)
        self.assertEqual(caps["bom.export"]["critical"], False)
        self.assertEqual(caps["pcb.readonly"]["state"], "unavailable")
        self.assertEqual(manifest["degraded"], ["pcb.readonly"])
        self.assertEqual(manifest["blockedBy"]["criticalCapabilities"], [])
        self.assertFalse(manifest["probe"]["performed"])
        self.assertIn("unknown", manifest["note"])

    def test_old_client_not_cli_capable(self):
        manifest = capabilities.build_manifest(version_raw="4.1.100", mode_info=mode_info(), project_mode=None)
        self.assertFalse(manifest["client"]["cliCapable"])
        self.assertEqual(manifest["client"]["version"], "4.1.100")

    def test_probe_skipped_reason_is_recorded(self):
        manifest = capabilities.build_manifest(
            version_raw="4.1.128",
            mode_info=mode_info(),
            project_mode=None,
            probe_skipped="no --project given; only client/bridge was probed",
        )
        self.assertFalse(manifest["probe"]["performed"])
        self.assertEqual(manifest["probe"]["skipped"], "no --project given; only client/bridge was probed")
        self.assertEqual(manifest["capabilities"]["source.read"]["reason"], "no --project given; only client/bridge was probed")


class ManifestProbedTest(unittest.TestCase):
    def _manifest(self, **probe_overrides):
        return capabilities.build_manifest(
            version_raw="4.1.128",
            mode_info=mode_info(),
            project_mode="local-folder",
            probe=make_probe(**probe_overrides),
        )

    def test_all_available_manifest(self):
        manifest = self._manifest()
        caps = manifest["capabilities"]
        for name in ("source.read", "source.write", "netlist.export", "bom.export", "persist.barrier", "canvas.barrier", "pin.geometry"):
            self.assertEqual(caps[name]["state"], "available", name)
        self.assertEqual(caps["pcb.readonly"]["state"], "unavailable")
        self.assertEqual(manifest["degraded"], ["pcb.readonly"])
        self.assertEqual(manifest["blockedBy"]["criticalCapabilities"], [])
        self.assertEqual(manifest["editor"]["activeKind"], "schematic")
        probe = manifest["probe"]
        self.assertTrue(probe["performed"])
        self.assertTrue(probe["readOnly"])
        self.assertEqual(probe["tabs"], ["Start Page", "P1.Schematic1"])
        self.assertEqual(probe["readyState"], "ready")

    def test_netlist_failure_blocks_critical(self):
        manifest = self._manifest(netlist={"ok": False, "length": 0, "error": "empty"})
        self.assertEqual(manifest["capabilities"]["netlist.export"]["state"], "unavailable")
        self.assertEqual(manifest["blockedBy"]["criticalCapabilities"], ["netlist.export"])
        self.assertIn("netlist.export", manifest["degraded"])

    def test_bom_failure_is_degraded_not_blocking(self):
        manifest = self._manifest(bom={"ok": False, "bytes": 0, "error": "getBomFile returned undefined"})
        self.assertEqual(manifest["capabilities"]["bom.export"]["state"], "unavailable")
        self.assertFalse(manifest["capabilities"]["bom.export"]["critical"])
        self.assertEqual(manifest["blockedBy"]["criticalCapabilities"], [])
        self.assertIn("bom.export", manifest["degraded"])

    def test_missing_write_api_marks_source_write_unavailable(self):
        apis = {key: True for key in WRITE_KEYS}
        apis["removePinWires"] = False
        manifest = self._manifest(writeApis=apis)
        entry = manifest["capabilities"]["source.write"]
        self.assertEqual(entry["state"], "unavailable")
        self.assertIn("removePinWires", entry["reason"])
        self.assertEqual(manifest["blockedBy"]["criticalCapabilities"], ["source.write"])

    def test_source_read_failure_blocks_read_and_write(self):
        manifest = self._manifest(source={"ok": False, "designator": None, "pins": 0, "geometry": False, "error": "PRIMITIVE_NOT_FOUND"})
        caps = manifest["capabilities"]
        self.assertEqual(caps["source.read"]["state"], "unavailable")
        self.assertEqual(caps["source.write"]["state"], "unavailable")
        self.assertEqual(caps["pin.geometry"]["state"], "unavailable")
        self.assertEqual(manifest["blockedBy"]["criticalCapabilities"], ["source.read", "source.write"])

    def test_geometry_and_barriers_degrade(self):
        manifest = self._manifest(
            source={"ok": True, "designator": "R1", "pins": 2, "geometry": False, "error": None},
            persist={"api": False, "ok": False},
            canvas={"api": True, "ok": False},
        )
        caps = manifest["capabilities"]
        self.assertEqual(caps["pin.geometry"]["state"], "unavailable")
        self.assertEqual(caps["persist.barrier"]["state"], "unavailable")
        self.assertIn("not present", caps["persist.barrier"]["reason"])
        self.assertEqual(caps["canvas.barrier"]["state"], "unavailable")
        self.assertIn("failed", caps["canvas.barrier"]["reason"])
        self.assertEqual(manifest["blockedBy"]["criticalCapabilities"], [])
        self.assertEqual(
            manifest["degraded"],
            ["canvas.barrier", "pcb.readonly", "persist.barrier", "pin.geometry"],
        )

    def test_probe_tabs_and_non_schematic_active_kind(self):
        manifest = self._manifest(
            editor={
                "tabId": "t3",
                "activeKind": "pcb",
                "activeDocumentType": 3,
                "tabs": [{"title": "PCB1", "tabId": "t3", "documentType": 3}],
            }
        )
        self.assertEqual(manifest["editor"]["activeKind"], "pcb")


class CollectManifestTest(unittest.TestCase):
    def test_missing_exe_blocks(self):
        with mock.patch.object(capabilities, "find_exe", return_value=None):
            with self.assertRaises(errors.EirError) as ctx:
                capabilities.collect_manifest(None, exe="nope")
        self.assertEqual(ctx.exception.code, errors.E_ADAPTER_UNAVAILABLE)
        self.assertEqual(ctx.exception.exit_code, errors.EXIT_BLOCKED)

    def test_editor_without_project_is_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = Path(tmp) / "lceda-pro.exe"
            fake_exe.write_text("", encoding="utf-8")
            with self.assertRaises(errors.EirError) as ctx:
                capabilities.collect_manifest(None, exe=str(fake_exe), editor=True)
        self.assertEqual(ctx.exception.code, errors.E_INVALID_INPUT)
        self.assertEqual(ctx.exception.exit_code, errors.EXIT_INVALID_INPUT)

    def test_collect_manifest_without_project_skips_probe(self):
        class FakeCLI:
            def __init__(self, exe):
                self.exe = exe

            def doctor(self):
                return {"ok": True, "value": {"bridgeVersion": "4.1.128", "connected": True, "versionMatch": True, "endpoint": "ep"}}

            def mode(self):
                return {"ok": True, "value": {"mode": "gui"}}

        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = Path(tmp) / "lceda-pro.exe"
            fake_exe.write_text("", encoding="utf-8")
            with mock.patch.object(capabilities, "LcedaCLI", FakeCLI):
                manifest = capabilities.collect_manifest(None, exe=str(fake_exe), probe=True)
        self.assertFalse(manifest["probe"]["performed"])
        self.assertEqual(manifest["probe"]["skipped"], "no --project given; only client/bridge was probed")
        self.assertEqual(manifest["editor"]["mode"], "gui")
        self.assertEqual(manifest["editor"]["endpoint"], "ep")

    def test_collect_manifest_with_project_calls_probe(self):
        class FakeCLI:
            def __init__(self, exe):
                self.exe = exe

            def doctor(self):
                return {"ok": True, "value": {"bridgeVersion": "4.1.128", "connected": True, "versionMatch": True}}

            def mode(self):
                return {"ok": True, "value": {"mode": "headless"}}

        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = Path(tmp) / "lceda-pro.exe"
            fake_exe.write_text("", encoding="utf-8")
            board = Path(tmp) / "board"
            board.mkdir()
            (board / "board.eprj3").write_text("{}", encoding="utf-8")
            with mock.patch.object(capabilities, "LcedaCLI", FakeCLI), mock.patch.object(
                capabilities, "probe_live", return_value=make_probe()
            ) as probe:
                manifest = capabilities.collect_manifest(board, exe=str(fake_exe), probe=True, editor=True)
            probe.assert_called_once()
        self.assertTrue(manifest["probe"]["performed"])
        self.assertEqual(manifest["editor"]["activeKind"], "schematic")
        self.assertEqual(manifest["editor"]["projectMode"], "local-folder")
        self.assertEqual(manifest["blockedBy"]["criticalCapabilities"], [])

    def test_collect_manifest_adapter_error_blocks(self):
        class FailingCLI:
            def __init__(self, exe):
                raise capabilities.AdapterError("bridge offline")

        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = Path(tmp) / "lceda-pro.exe"
            fake_exe.write_text("", encoding="utf-8")
            with mock.patch.object(capabilities, "LcedaCLI", FailingCLI):
                with self.assertRaises(errors.EirError) as ctx:
                    capabilities.collect_manifest(None, exe=str(fake_exe))
        self.assertEqual(ctx.exception.code, errors.E_ADAPTER_UNAVAILABLE)
        self.assertEqual(ctx.exception.exit_code, errors.EXIT_BLOCKED)


class DoctorCliTest(unittest.TestCase):
    def _run(self, argv, manifest):
        buf = io.StringIO()
        with mock.patch("eir.capabilities.collect_manifest", return_value=manifest):
            with contextlib.redirect_stdout(buf):
                code = cli.main(argv)
        return code, json.loads(buf.getvalue())

    def _manifest(self, *, active="schematic", probe_performed=True, blocked=None, version_ok=True, connected=True):
        probe = make_probe() if probe_performed else None
        manifest = capabilities.build_manifest(
            version_raw="4.1.128" if version_ok else "4.1.100",
            mode_info=mode_info(connected=connected, versionMatch=connected),
            project_mode="local-folder",
            probe=probe,
        )
        if blocked:
            manifest["blockedBy"]["criticalCapabilities"] = list(blocked)
        if active:
            manifest["editor"]["activeKind"] = active
        return manifest

    def test_doctor_ok(self):
        code, payload = self._run(["doctor", "--exe", "x"], self._manifest())
        self.assertEqual(code, errors.EXIT_OK)
        self.assertEqual(payload["editor"]["activeKind"], "schematic")
        self.assertTrue(payload["probe"]["performed"])

    def test_doctor_editor_non_schematic_blocked(self):
        code, payload = self._run(["doctor", "--exe", "x", "--editor"], self._manifest(active="pcb"))
        self.assertEqual(code, errors.EXIT_BLOCKED)
        self.assertEqual(payload["editor"]["activeKind"], "pcb")

    def test_doctor_probe_with_blocked_critical(self):
        code, payload = self._run(["doctor", "--exe", "x", "--probe"], self._manifest(blocked=["netlist.export"]))
        self.assertEqual(code, errors.EXIT_BLOCKED)
        self.assertEqual(payload["blockedBy"]["criticalCapabilities"], ["netlist.export"])

    def test_doctor_unprobed_manifest_not_blocked_by_unknown_capabilities(self):
        manifest = capabilities.build_manifest(
            version_raw="4.1.128", mode_info=mode_info(), project_mode=None, probe_skipped="no --project given"
        )
        code, payload = self._run(["doctor", "--exe", "x", "--probe"], manifest)
        self.assertEqual(code, errors.EXIT_OK)
        self.assertFalse(payload["probe"]["performed"])

    def test_doctor_old_client_blocked(self):
        code, _payload = self._run(["doctor", "--exe", "x"], self._manifest(version_ok=False))
        self.assertEqual(code, errors.EXIT_BLOCKED)

    def test_doctor_writes_out_file(self):
        manifest = self._manifest()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "capabilities.json"
            code, payload = self._run(["doctor", "--exe", "x", "--out", str(out)], manifest)
            self.assertEqual(code, errors.EXIT_OK)
            self.assertTrue(out.is_file())
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["schema"], "capabilities/1")

    def test_doctor_editor_without_project_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = Path(tmp) / "lceda-pro.exe"
            fake_exe.write_text("", encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["doctor", "--exe", str(fake_exe), "--editor"])
            self.assertEqual(code, errors.EXIT_INVALID_INPUT)
            self.assertEqual(json.loads(buf.getvalue())["error"]["code"], errors.E_INVALID_INPUT)


if __name__ == "__main__":
    unittest.main()
