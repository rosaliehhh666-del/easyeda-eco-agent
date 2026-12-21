"""Unit tests for G4: apply --replay comparison and CLI replay mode."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eir import cli, errors, replay

BASE_HASHES = {"raw": "raw-1", "semantic": "sem-1", "intent": "int-1", "protected": "prot-1"}


def make_tx(
    *,
    added=None,
    removed=None,
    changed=None,
    nets_added=None,
    nets_removed=None,
    display_only=None,
    hashes=None,
    state="COMMITTED",
    schema="transaction/v1",
):
    return {
        "schema": schema,
        "ok": state == "COMMITTED",
        "state": state,
        "changesetId": "CS-1",
        "diff": {
            "components": {
                "added": list(added or []),
                "removed": list(removed or []),
                "changed": list(changed or []),
            },
            "nets": {
                "added": list(nets_added or []),
                "removed": list(nets_removed or []),
                "display_only": list(display_only or []),
            },
        },
        "hashes": {"before": dict(BASE_HASHES), "after": dict(hashes or {"raw": "raw-2", "semantic": "sem-1", "intent": "int-1", "protected": "prot-1"})},
    }


def net(endpoints, label="3V3", labels=None, identity="id-net"):
    return {"identity": identity, "endpoints": list(endpoints), "label": label, "labels": list(labels or [label])}


class CompareApplyResultsTest(unittest.TestCase):
    def test_identical_transactions_are_consistent(self):
        tx = make_tx(
            added=["LED2", "R10"],
            changed=[{"ref": "C1", "fields": ["value"]}],
            nets_added=[net(["C1.1", "LED2.2"])],
            nets_removed=[net(["C1.1"])],
        )
        result = replay.compare_apply_results(tx, copy.deepcopy(tx))
        self.assertTrue(result["ok"])
        self.assertEqual(result["rate"], 1.0)
        self.assertEqual(result["passed"], 5)
        self.assertEqual(result["total"], 5)
        self.assertTrue(result["rawHashEqual"])
        self.assertEqual(result["mismatches"], {})
        self.assertEqual([c["name"] for c in result["checks"]], ["bom", "netlist", "semantic", "intent", "protected"])

    def test_raw_hash_only_difference_is_ignored(self):
        actual = make_tx(hashes={"raw": "raw-different", "semantic": "sem-1", "intent": "int-1", "protected": "prot-1"})
        reference = make_tx(hashes={"raw": "raw-2", "semantic": "sem-1", "intent": "int-1", "protected": "prot-1"})
        result = replay.compare_apply_results(actual, reference)
        self.assertTrue(result["ok"])
        self.assertFalse(result["rawHashEqual"])
        self.assertEqual(result["rate"], 1.0)

    def test_order_normalisation(self):
        actual = make_tx(
            added=["R10", "LED2"],
            changed=[{"ref": "C1", "fields": ["value", "footprint"]}],
            nets_added=[net(["LED2.2", "C1.1"], labels=["3V3", "VCC"])],
        )
        reference = make_tx(
            added=["LED2", "R10"],
            changed=[{"ref": "C1", "fields": ["footprint", "value"]}],
            nets_added=[net(["C1.1", "LED2.2"], labels=["VCC", "3V3"])],
        )
        result = replay.compare_apply_results(actual, reference)
        self.assertTrue(result["ok"], result)

    def test_bom_difference_fails_with_details(self):
        actual = make_tx(added=["LED2"])
        reference = make_tx(added=["LED2", "R10"])
        result = replay.compare_apply_results(actual, reference)
        self.assertFalse(result["ok"])
        self.assertEqual(result["rate"], 0.8)
        self.assertFalse(result["checks"][0]["ok"])
        self.assertEqual(result["mismatches"]["bom"]["actual"]["added"], ["LED2"])
        self.assertEqual(result["mismatches"]["bom"]["reference"]["added"], ["LED2", "R10"])

    def test_changed_fields_difference_fails(self):
        actual = make_tx(changed=[{"ref": "C1", "fields": ["value"]}])
        reference = make_tx(changed=[{"ref": "C1", "fields": ["footprint"]}])
        result = replay.compare_apply_results(actual, reference)
        self.assertFalse(result["ok"])
        self.assertFalse(result["checks"][0]["ok"])

    def test_netlist_difference_fails(self):
        actual = make_tx(nets_added=[net(["C1.1", "LED2.2"])])
        reference = make_tx(nets_added=[net(["C1.1", "R10.2"])])
        result = replay.compare_apply_results(actual, reference)
        self.assertFalse(result["ok"])
        self.assertFalse(result["checks"][1]["ok"])
        self.assertIn("netlist", result["mismatches"])

    def test_netlist_display_only_difference_fails(self):
        actual = make_tx(display_only=[{"identity": "id-1", "before": ["A"], "after": ["B"]}])
        reference = make_tx(display_only=[])
        result = replay.compare_apply_results(actual, reference)
        self.assertFalse(result["ok"])
        self.assertFalse(result["checks"][1]["ok"])

    def test_netlist_labels_difference_fails(self):
        actual = make_tx(nets_added=[net(["C1.1"], labels=["3V3", "VCC"])])
        reference = make_tx(nets_added=[net(["C1.1"], labels=["3V3"])])
        result = replay.compare_apply_results(actual, reference)
        self.assertFalse(result["ok"])
        self.assertFalse(result["checks"][1]["ok"])

    def test_hash_differences_fail(self):
        reference = make_tx()
        for index, key in ((2, "semantic"), (3, "intent"), (4, "protected")):
            actual = make_tx(hashes={"raw": "raw-2", "semantic": "sem-1", "intent": "int-1", "protected": "prot-1"})
            actual["hashes"]["after"][key] = "different"
            result = replay.compare_apply_results(actual, reference)
            self.assertFalse(result["ok"], key)
            self.assertFalse(result["checks"][index]["ok"], key)
            self.assertIn(key, result["mismatches"])

    def test_missing_hash_in_actual_fails(self):
        actual = make_tx(hashes={"raw": "raw-2", "intent": "int-1", "protected": "prot-1"})
        result = replay.compare_apply_results(actual, make_tx())
        self.assertFalse(result["ok"])
        self.assertFalse(result["checks"][2]["ok"])


class ReplaySectionAndReferenceTest(unittest.TestCase):
    def test_build_section_without_reference(self):
        section = replay.build_replay_section(make_tx(), None)
        self.assertEqual(section["schema"], "apply-replay/v1")
        self.assertEqual(section["mode"], "offline")
        self.assertEqual(section["modelCalls"], 0)
        self.assertFalse(section["consistent"])
        self.assertIsNone(section["consistency"])
        self.assertIsNone(section["referencePath"])

    def test_build_section_with_reference(self):
        tx = make_tx(added=["LED2"])
        section = replay.build_replay_section(tx, make_tx(added=["LED2"]), referencePath="ref.json")
        self.assertTrue(section["consistent"])
        self.assertEqual(section["consistency"]["rate"], 1.0)
        self.assertEqual(section["referencePath"], "ref.json")

    def test_load_reference_validates_shape(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            good = tmp / "good.json"
            good.write_text(json.dumps(make_tx()), encoding="utf-8")
            self.assertEqual(replay.load_apply_reference(good)["changesetId"], "CS-1")

            bad_schema = tmp / "bad-schema.json"
            bad_schema.write_text(json.dumps(make_tx(schema="other/v1")), encoding="utf-8")
            with self.assertRaises(errors.EirError) as ctx:
                replay.load_apply_reference(bad_schema)
            self.assertEqual(ctx.exception.code, errors.E_INVALID_INPUT)

            not_committed = tmp / "not-committed.json"
            not_committed.write_text(json.dumps(make_tx(state="ROLLED_BACK")), encoding="utf-8")
            with self.assertRaises(errors.EirError) as ctx:
                replay.load_apply_reference(not_committed)
            self.assertEqual(ctx.exception.code, errors.E_INVALID_INPUT)
            self.assertEqual(ctx.exception.detail.get("state"), "ROLLED_BACK")

            bad_json = tmp / "bad.json"
            bad_json.write_text("{not json", encoding="utf-8")
            with self.assertRaises(errors.EirError) as ctx:
                replay.load_apply_reference(bad_json)
            self.assertEqual(ctx.exception.code, errors.E_INVALID_INPUT)

            with self.assertRaises(errors.EirError) as ctx:
                replay.load_apply_reference(tmp / "missing.json")
            self.assertEqual(ctx.exception.code, errors.E_INVALID_INPUT)


class ApplyReplayCliTest(unittest.TestCase):
    def _setup(self, tmp: Path, reference_tx: dict, changeset: dict | None = None):
        board = tmp / "board"
        board.mkdir()
        (board / "board.eprj3").write_text('{"format":"folder"}\n', encoding="utf-8")
        cs = tmp / "changeset.json"
        cs.write_text(json.dumps(changeset if changeset is not None else {"changesetId": "CS-1", "operations": []}), encoding="utf-8")
        ref = tmp / "reference.json"
        ref.write_text(json.dumps(reference_tx), encoding="utf-8")
        return board, cs, ref

    def test_reference_requires_replay_flag(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            board, cs, ref = self._setup(tmp, make_tx())
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(
                    ["apply", "--project", str(board), "--changeset", str(cs), "--reference", str(ref)]
                )
            self.assertEqual(code, errors.EXIT_INVALID_INPUT)
            self.assertEqual(json.loads(buf.getvalue())["error"]["code"], errors.E_INVALID_INPUT)

    def test_replay_cannot_combine_with_inject(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            board, cs, ref = self._setup(tmp, make_tx())
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(
                    [
                        "apply", "--project", str(board), "--changeset", str(cs),
                        "--replay", "--inject", "readback_mismatch",
                    ]
                )
            self.assertEqual(code, errors.EXIT_INVALID_INPUT)
            self.assertEqual(json.loads(buf.getvalue())["error"]["code"], errors.E_INVALID_INPUT)

    def test_replay_happy_path_consistent(self):
        tx = make_tx(
            added=["LED2", "R10"],
            changed=[{"ref": "C1", "fields": ["value"]}],
            nets_added=[net(["C1.1", "LED2.2"])],
        )
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            board, cs, ref = self._setup(tmp, tx)
            out = tmp / "out.json"
            with mock.patch("eir.executor.backup_project", return_value={"backupDir": str(tmp / "bk")}) as backup, mock.patch(
                "eir.executor.restore_project", return_value={"ok": True, "rawHash": "raw-1"}
            ) as restore, mock.patch("eir.executor.apply_transaction", return_value=copy.deepcopy(tx)) as apply_tx:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(
                        [
                            "apply", "--project", str(board), "--changeset", str(cs),
                            "--replay", "--reference", str(ref), "--out", str(out),
                        ]
                    )
            self.assertEqual(code, errors.EXIT_OK)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["replay"]["schema"], "apply-replay/v1")
            self.assertEqual(payload["replay"]["modelCalls"], 0)
            self.assertTrue(payload["replay"]["consistent"])
            self.assertEqual(payload["replay"]["consistency"]["rate"], 1.0)
            backup.assert_called_once()
            restore.assert_not_called()
            apply_tx.assert_called_once()
            self.assertTrue(out.is_file())
            self.assertTrue(json.loads(out.read_text(encoding="utf-8"))["replay"]["consistent"])

    def test_replay_without_reference_reports_section(self):
        tx = make_tx(added=["LED2"])
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            board, cs, _ = self._setup(tmp, tx)
            with mock.patch("eir.executor.apply_transaction", return_value=copy.deepcopy(tx)):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["apply", "--project", str(board), "--changeset", str(cs), "--replay"])
            self.assertEqual(code, errors.EXIT_OK)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["replay"]["modelCalls"], 0)
            self.assertIsNone(payload["replay"]["consistency"])
            self.assertFalse(payload["replay"]["consistent"])

    def test_replay_mismatch_rolls_back_and_raises(self):
        reference_tx = make_tx(added=["LED2", "R10"])
        applied_tx = make_tx(added=["LED2"])
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            board, cs, ref = self._setup(tmp, reference_tx)
            out = tmp / "out.json"
            with mock.patch("eir.executor.backup_project", return_value={"backupDir": str(tmp / "bk")}) as backup, mock.patch(
                "eir.executor.restore_project", return_value={"ok": True, "rawHash": "raw-1"}
            ) as restore, mock.patch("eir.executor.apply_transaction", return_value=copy.deepcopy(applied_tx)), mock.patch(
                "eir.snapshot.raw_hash", return_value="raw-1"
            ):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(
                        [
                            "apply", "--project", str(board), "--changeset", str(cs),
                            "--replay", "--reference", str(ref), "--out", str(out),
                        ]
                    )
            self.assertEqual(code, errors.EXIT_FAIL)
            payload = json.loads(buf.getvalue())
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"]["code"], errors.E_REPLAY_MISMATCH)
            detail = payload["error"]["detail"]
            self.assertTrue(detail["rolledBack"])
            self.assertEqual(detail["restoredRawHash"], "raw-1")
            self.assertEqual(detail["replay"]["consistency"]["rate"], 0.8)
            backup.assert_called_once()
            restore.assert_called_once()
            self.assertTrue(out.is_file())
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["error"]["code"], errors.E_REPLAY_MISMATCH)

    def test_replay_apply_error_is_propagated(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            board, cs, ref = self._setup(tmp, make_tx())
            with mock.patch("eir.executor.backup_project", return_value={"backupDir": str(tmp / "bk")}), mock.patch(
                "eir.executor.restore_project", return_value={"ok": True}
            ) as restore, mock.patch(
                "eir.executor.apply_transaction",
                side_effect=errors.EirError(errors.E_BASELINE_DRIFT, "drift", exit_code=errors.EXIT_INVALID_INPUT),
            ):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(
                        ["apply", "--project", str(board), "--changeset", str(cs), "--replay", "--reference", str(ref)]
                    )
            self.assertEqual(code, errors.EXIT_INVALID_INPUT)
            self.assertEqual(json.loads(buf.getvalue())["error"]["code"], errors.E_BASELINE_DRIFT)
            restore.assert_not_called()


if __name__ == "__main__":
    unittest.main()
