"""Unit tests for the snapshot builder, four-hash rules and blocks loader."""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from eir import blocks, cli, errors, snapshot
from eir.adapter import AdapterError, resolve_project_index


def _source_component(ref: str, *, x: float = 300, y: float = 200, value: str = "10kΩ", rotation: float = 0):
    return {
        "designator": ref,
        "primitiveId": "6d473390c27efe8b",
        "x": x,
        "y": y,
        "rotation": rotation,
        "mirror": False,
        "subPartName": None,
        "properties": {
            "Value": value,
            "Device": "0819f05c4eef4c71ace90d822a990e87",
            "DeviceName": "厚膜电阻 10kΩ ±1% 100mW",
            "Symbol": "e2236abea43481c2",
            "Footprint": "2815013b9ea7f46a",
            "FootprintName": "R0603",
            "Manufacturer Part": "0603WAF1002T5E",
            "Supplier Part": "C25804",
            "LCSC Part Name": "厚膜电阻 10kΩ ±1% 100mW",
            "Unique ID": "gge1",
        },
        "pins": [
            {"pinNumber": "1", "pinName": "1", "x": x - 20, "y": y, "side": "left"},
            {"pinNumber": "2", "pinName": "2", "x": x + 20, "y": y, "side": "right"},
        ],
    }


def _netlist_components(ref: str = "R1", nets: dict[str, str] | None = None):
    nets = nets if nets is not None else {"1": "NET_A", "2": ""}
    return {
        "gge1": {
            "props": {"Designator": ref, "Value": "10kΩ"},
            "pinInfoMap": {
                key: {"name": key, "number": key, "net": value}
                for key, value in nets.items()
            },
        }
    }


def _build(*, source_components=None, netlist_components=None, blocks_doc=None, raw="sha256:raw"):
    return snapshot.build_snapshot(
        project_meta={"projectId": "pid", "friendlyName": "DeltaProbe", "name": "/DeltaProbe"},
        schematic={"name": "Schematic1", "page": "P1", "pageUuid": "page-uuid"},
        source_components=source_components if source_components is not None else [_source_component("R1")],
        netlist_components=netlist_components if netlist_components is not None else _netlist_components(),
        blocks=blocks_doc,
        raw_hash_value=raw,
        client_version="4.1.128",
    )


class SnapshotBuilderTest(unittest.TestCase):
    def test_shape_and_four_hashes(self) -> None:
        snap = _build(blocks_doc={"version": 1, "blocks": []})
        self.assertEqual(snap["schema"], "snapshot/v1")
        for segment in ("components", "pins", "nets", "blocks", "protected"):
            self.assertIn(segment, snap)
        self.assertEqual(set(snap["hashes"]), {"raw", "semantic", "intent", "protected"})
        for key, value in snap["hashes"].items():
            self.assertTrue(value.startswith("sha256:"), key)
        self.assertEqual(snap["pins"][0]["ref"], "R1")
        self.assertEqual(snap["nets"][0]["label"], "NET_A")
        self.assertEqual(snap["nets"][0]["endpoints"], ["R1.1"])

    def test_net_identity_is_endpoint_set_not_label(self) -> None:
        base = _build()
        renamed = _build(netlist_components=_netlist_components(nets={"1": "RENAMED_NET", "2": ""}))
        self.assertEqual(base["nets"][0]["identity"], renamed["nets"][0]["identity"])
        self.assertEqual(base["hashes"]["semantic"], renamed["hashes"]["semantic"])
        self.assertNotEqual(base["nets"][0]["label"], renamed["nets"][0]["label"])
        self.assertEqual(
            snapshot.net_identity(["R1.2", "R1.1"]),
            snapshot.net_identity(["R1.1", "R1.2"]),
        )

    def test_geometry_is_excluded_from_semantic_hash(self) -> None:
        base = _build()
        moved = _build(source_components=[_source_component("R1", x=999, y=-40, rotation=90)])
        self.assertEqual(base["hashes"]["semantic"], moved["hashes"]["semantic"])
        self.assertNotEqual(base["components"][0]["at"], moved["components"][0]["at"])

    def test_value_or_connectivity_change_changes_semantic_hash(self) -> None:
        base = _build()
        changed_value = _build(source_components=[_source_component("R1", value="1kΩ")])
        self.assertNotEqual(base["hashes"]["semantic"], changed_value["hashes"]["semantic"])
        both_pins_same_net = _build(netlist_components=_netlist_components(nets={"1": "NET_A", "2": "NET_A"}))
        self.assertNotEqual(base["hashes"]["semantic"], both_pins_same_net["hashes"]["semantic"])
        self.assertEqual(both_pins_same_net["nets"][0]["endpoints"], ["R1.1", "R1.2"])

    def test_unconnected_pin_has_no_net(self) -> None:
        snap = _build()
        pin2 = [p for p in snap["pins"] if p["number"] == "2"][0]
        self.assertIsNone(pin2["net"])
        self.assertIsNone(pin2["netLabel"])

    def test_intent_hash_tracks_blocks_document(self) -> None:
        none_blocks = _build(blocks_doc=None)
        empty = _build(blocks_doc={"version": 1, "blocks": []})
        doc_a = _build(blocks_doc={"version": 1, "blocks": [{"id": "POWER_INDICATOR", "members": ["R1"]}]})
        doc_b = _build(blocks_doc={"blocks": [{"members": ["R1"], "id": "POWER_INDICATOR"}], "version": 1})
        self.assertNotEqual(none_blocks["hashes"]["intent"], empty["hashes"]["intent"])
        self.assertNotEqual(empty["hashes"]["intent"], doc_a["hashes"]["intent"])
        self.assertEqual(doc_a["hashes"]["intent"], doc_b["hashes"]["intent"])


class BlocksLoaderTest(unittest.TestCase):
    def test_load_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "blocks.yaml"
            path.write_text("version: 1\nblocks:\n  - id: POWER_INDICATOR\n    members: [R1, LED1]\n", encoding="utf-8")
            doc = blocks.load_blocks(path)
            self.assertEqual(doc["version"], 1)
            self.assertEqual(doc["blocks"][0]["id"], "POWER_INDICATOR")

    def test_bad_blocks_raise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.yaml"
            path.write_text("version: 2\nblocks: []\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                blocks.load_blocks(path)
            with self.assertRaises(FileNotFoundError):
                blocks.load_blocks(Path(tmp) / "missing.yaml")


class SnapshotCliErrorsTest(unittest.TestCase):
    def test_missing_project_is_invalid_input(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["snapshot", "--project", "definitely/missing/project"])
        self.assertEqual(code, errors.EXIT_INVALID_INPUT)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], errors.E_PROJECT_NOT_FOUND)

    def test_unsupported_project_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            legacy = Path(tmp) / "old.eprj2"
            legacy.write_text("{}", encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["snapshot", "--project", str(legacy)])
        self.assertEqual(code, errors.EXIT_INVALID_INPUT)
        self.assertEqual(json.loads(buf.getvalue())["error"]["code"], errors.E_UNSUPPORTED_PROJECT_MODE)

    def test_take_snapshot_missing_raises_adapter_error(self) -> None:
        with self.assertRaises(AdapterError):
            snapshot.take_snapshot("definitely/missing/project")


class RelativeProjectPathTest(unittest.TestCase):
    def test_resolve_project_index_returns_absolute_for_relative_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp).resolve() / "board"
            proj.mkdir()
            index = proj / "board.eprj3"
            index.write_text("{}", encoding="utf-8")
            cwd = os.getcwd()
            try:
                os.chdir(tmp)
                resolved_dir = resolve_project_index("board")
                resolved_index = resolve_project_index(Path("board") / "board.eprj3")
            finally:
                os.chdir(cwd)
            self.assertTrue(resolved_dir.is_absolute())
            self.assertEqual(resolved_dir, index.resolve())
            self.assertTrue(resolved_index.is_absolute())
            self.assertEqual(resolved_index, index.resolve())


if __name__ == "__main__":
    unittest.main()
