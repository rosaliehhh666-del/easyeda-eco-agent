"""Unit tests for loop diagnosis/closure, bounded stopping rules and planner integration."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eir import changeset, errors, loop, planner

try:
    from test_changeset import make_snapshot
except ImportError:  # pragma: no cover
    from tests.test_changeset import make_snapshot


def make_project(tmp: str) -> Path:
    board = Path(tmp) / "board"
    board.mkdir()
    (board / "board.eprj3").write_text('{"format":"folder"}\n', encoding="utf-8")
    return board


def fail_postconditions(rule: str = "current_limit", ref: str = "LED2") -> list[dict]:
    return [
        {
            "type": "intent_pass",
            "state": "FAIL",
            "evidence": {
                "results": [
                    {
                        "block": "POWER_INDICATOR",
                        "require": rule,
                        "state": "FAIL",
                        "type": "all",
                        "assertion": {"all": []},
                        "evidence": {
                            "from": {"label": "3V3", "identity": "i1"},
                            "to": {"label": "GND", "identity": "i2"},
                            "results": [
                                {
                                    "type": "no_bypass_path",
                                    "state": "FAIL",
                                    "evidence": {"violating_path": [{"ref": ref}]},
                                }
                            ],
                        },
                    }
                ]
            },
        }
    ]


class DiagnosisTests(unittest.TestCase):
    def test_build_diagnosis_structure_and_closure(self) -> None:
        base = make_snapshot()
        failures = loop._extract_failures(fail_postconditions())
        diag = loop.build_diagnosis(failures, base["blocks"])
        self.assertEqual(diag["code"], "INTENT_FAIL")
        self.assertEqual(diag["rule"], "current_limit")
        self.assertEqual(diag["block"], "POWER_INDICATOR")
        self.assertEqual(diag["severity"], "error")
        self.assertIn("串入限流元件", diag["fix_hint"])
        self.assertEqual(diag["closure"]["blocks"], ["POWER_INDICATOR"])
        self.assertIn("LED2", diag["closure"]["refs"])
        self.assertIn("R1", diag["closure"]["refs"])  # from failing block members
        self.assertIn("3V3", diag["closure"]["nets"])
        self.assertTrue(diag["signature"].startswith("sha256:"))
        # signature depends on failure keys, not evidence ordering
        reordered = list(reversed(failures))
        self.assertEqual(diag["signature"], loop.build_diagnosis(reordered, base["blocks"])["signature"])

    def test_check_closure_allows_failing_block_and_rejects_unrelated(self) -> None:
        base = make_snapshot()
        failures = loop._extract_failures(fail_postconditions())
        diag = loop.build_diagnosis(failures, base["blocks"])
        doc = planner.plan_changeset(
            base,
            "在 3V3 上加一个电源指示灯。",
            diagnosis=diag,
            round_no=2,
        )
        loop.check_closure(doc, base, diag)  # R10/LED2 inside POWER_INDICATOR closure

        bad = {
            "schema": changeset.SCHEMA,
            "changesetId": "CS-BAD",
            "round": 2,
            "baseline": {
                "projectId": "proj-1",
                **{k: base["hashes"][k] for k in changeset.BASELINE_HASH_KEYS},
            },
            "preconditions": [{"type": "editor_active", "kind": "schematic"}],
            "operations": [{"seq": 1, "op": "set_property", "ref": "R9", "properties": {"Value": "1k"}}],
            "protectedObjects": [],
            "blockUpdates": [],
            "postconditions": [],
        }
        with self.assertRaises(errors.EirError) as ctx:
            loop.check_closure(bad, base, diag)
        self.assertEqual(ctx.exception.code, errors.E_OUT_OF_CLOSURE)
        self.assertEqual(ctx.exception.exit_code, errors.EXIT_INVALID_INPUT)


class LoopControlTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = make_snapshot()
        # make hashes realistic enough for planner/changeset baseline
        self.base["hashes"] = {
            "raw": "sha256:" + "1" * 64,
            "semantic": "sha256:" + "2" * 64,
            "intent": self.base["hashes"]["intent"],
            "protected": self.base["hashes"]["protected"],
        }

    def _patches(self, apply_impl):
        return [
            mock.patch("eir.snapshot.take_snapshot", return_value=self.base),
            mock.patch("eir.executor.backup_project", return_value={"backupDir": "b", "rawHash": self.base["hashes"]["raw"]}),
            mock.patch("eir.executor.apply_transaction", side_effect=apply_impl),
            mock.patch("eir.snapshot.raw_hash", return_value=self.base["hashes"]["raw"]),
            mock.patch("eir.executor.restore_project", return_value={"ok": True}),
        ]

    def _fail_postconditions_multi(self, rules: list[str]) -> list[dict]:
        """Build an intent_pass failure postcondition with one entry per rule."""
        results = [
            {
                "block": "POWER_INDICATOR",
                "require": rule,
                "state": "FAIL",
                "type": "all",
                "assertion": {"all": []},
                "evidence": {
                    "results": [
                        {
                            "type": "no_bypass_path",
                            "state": "FAIL",
                            "evidence": {"violating_path": [{"ref": "LED2"}]},
                        }
                    ]
                },
            }
            for rule in rules
        ]
        return [{"type": "intent_pass", "state": "FAIL", "evidence": {"results": results}}]

    def test_t1_converges_in_two_rounds(self) -> None:
        calls: list[str] = []

        def fake_apply(project, cs, **kwargs):
            calls.append(cs["changesetId"])
            has_r10 = any(op.get("ref") == "R10" for op in cs["operations"])
            if not has_r10:
                raise errors.EirError(
                    errors.E_POSTCONDITION_FAILED,
                    "postconditions did not pass",
                    exit_code=errors.EXIT_FAIL,
                    detail={
                        "postconditions": fail_postconditions(),
                        "restoredRawHash": self.base["hashes"]["raw"],
                    },
                )
            return {
                "hashes": {"before": self.base["hashes"], "after": self.base["hashes"]},
                "postconditions": [{"type": "intent_pass", "state": "PASS", "evidence": {"results": []}}],
                "degraded": [],
                "diff": {},
                "proofs": {},
            }

        with tempfile.TemporaryDirectory() as tmp:
            board = make_project(tmp)
            patches = self._patches(fake_apply)
            with patches[0], patches[1], patches[2], patches[3], patches[4]:
                report = loop.run_loop(board, "在 3V3 上加一个电源指示灯。", max_iters=5)
        self.assertTrue(report["ok"])
        self.assertEqual(report["state"], loop.PASSED)
        self.assertEqual(report["rounds"], 2)
        self.assertEqual(calls, ["CS-LOOP-R1", "CS-LOOP-R2"])
        r1, r2 = report["trajectory"]["rounds"]
        self.assertEqual(r1["outcome"]["state"], "ROLLED_BACK")
        self.assertEqual(r1["diagnosis"]["rule"], "current_limit")
        self.assertIn("串入限流元件", r1["diagnosis"]["fix_hint"])
        self.assertEqual(r2["outcome"]["state"], "COMMITTED")
        self.assertIsNone(r2["diagnosis"])

    def test_max_iters_stops_and_reports_not_converged(self) -> None:
        def fake_apply(project, cs, **kwargs):
            raise errors.EirError(
                errors.E_POSTCONDITION_FAILED,
                "postconditions did not pass",
                exit_code=errors.EXIT_FAIL,
                detail={"postconditions": fail_postconditions(), "restoredRawHash": self.base["hashes"]["raw"]},
            )

        with tempfile.TemporaryDirectory() as tmp:
            board = make_project(tmp)
            patches = self._patches(fake_apply)
            with patches[0], patches[1], patches[2], patches[3], patches[4]:
                report = loop.run_loop(board, "在 3V3 上加一个电源指示灯。", max_iters=1)
        self.assertFalse(report["ok"])
        self.assertEqual(report["state"], loop.NOT_CONVERGED)
        self.assertEqual(report["code"], errors.E_MAX_ITERS)
        self.assertTrue(report["notConverged"])
        self.assertEqual(report["rounds"], 1)
        self.assertEqual(report["exitCode"], errors.EXIT_FAIL)

    def test_same_signature_twice_stops_with_signature_stuck(self) -> None:
        calls = 0

        def fake_apply(project, cs, **kwargs):
            nonlocal calls
            calls += 1
            raise errors.EirError(
                errors.E_POSTCONDITION_FAILED,
                "postconditions did not pass",
                exit_code=errors.EXIT_FAIL,
                detail={"postconditions": fail_postconditions(), "restoredRawHash": self.base["hashes"]["raw"]},
            )

        def stuck_plan(base, request, *, diagnosis, round_no, changeset_id=None):
            # always returns the same (non-fixing) round-1 changeset
            return planner.plan_changeset(base, request, round_no=round_no, changeset_id=changeset_id)

        with tempfile.TemporaryDirectory() as tmp:
            board = make_project(tmp)
            patches = self._patches(fake_apply)
            with patches[0], patches[1], patches[2], patches[3], patches[4]:
                report = loop.run_loop(
                    board,
                    "在 3V3 上加一个电源指示灯。",
                    max_iters=5,
                    plan_fn=stuck_plan,
                )
        self.assertFalse(report["ok"])
        self.assertEqual(report["state"], loop.NOT_CONVERGED)
        self.assertEqual(report["code"], errors.E_SIGNATURE_STUCK)
        self.assertEqual(calls, 2)
        self.assertEqual(report["rounds"], 2)

    def test_out_of_closure_second_round_rejected_before_apply(self) -> None:
        apply_calls = 0

        def fake_apply(project, cs, **kwargs):
            nonlocal apply_calls
            apply_calls += 1
            raise errors.EirError(
                errors.E_POSTCONDITION_FAILED,
                "postconditions did not pass",
                exit_code=errors.EXIT_FAIL,
                detail={"postconditions": fail_postconditions(), "restoredRawHash": self.base["hashes"]["raw"]},
            )

        def escaping_plan(base, request, *, diagnosis, round_no, changeset_id=None):
            if round_no == 1:
                return planner.plan_changeset(base, request, round_no=1, changeset_id=changeset_id)
            return {
                "schema": changeset.SCHEMA,
                "changesetId": changeset_id,
                "round": 2,
                "baseline": {
                    "projectId": base["project"]["projectId"],
                    **{k: base["hashes"][k] for k in changeset.BASELINE_HASH_KEYS},
                },
                "preconditions": [{"type": "editor_active", "kind": "schematic"}],
                "operations": [{"seq": 1, "op": "set_property", "ref": "R9", "properties": {"Value": "1k"}}],
                "protectedObjects": [],
                "blockUpdates": [],
                "postconditions": [],
            }

        with tempfile.TemporaryDirectory() as tmp:
            board = make_project(tmp)
            patches = self._patches(fake_apply)
            with patches[0], patches[1], patches[2], patches[3], patches[4]:
                report = loop.run_loop(
                    board,
                    "在 3V3 上加一个电源指示灯。",
                    max_iters=5,
                    plan_fn=escaping_plan,
                )
        self.assertFalse(report["ok"])
        self.assertEqual(report["state"], loop.INVALID)
        self.assertEqual(report["code"], errors.E_OUT_OF_CLOSURE)
        self.assertEqual(apply_calls, 1)  # round 2 never applied
        self.assertEqual(report["rounds"], 2)
        self.assertEqual(report["trajectory"]["rounds"][1]["outcome"]["state"], "INVALID")

    def test_e4_non_converging_stops_after_three_rounds_with_monotonicity(self) -> None:
        calls: list[str] = []

        def fake_apply(project, cs, **kwargs):
            calls.append(cs["changesetId"])
            ops = cs["operations"]
            has_led2 = any(op.get("op") == "ensure_component" and op.get("ref") == "LED2" for op in ops)
            reverses_led1 = any(op.get("op") == "disconnect_pin" and op.get("pin") == "LED1.1" for op in ops)
            rules: list[str] = []
            if has_led2:
                rules.append("current_limit")
            if reverses_led1:
                rules.append("polarity")
            raise errors.EirError(
                errors.E_POSTCONDITION_FAILED,
                "postconditions did not pass",
                exit_code=errors.EXIT_FAIL,
                detail={
                    "postconditions": self._fail_postconditions_multi(rules),
                    "restoredRawHash": self.base["hashes"]["raw"],
                },
            )

        with tempfile.TemporaryDirectory() as tmp:
            board = make_project(tmp)
            patches = self._patches(fake_apply)
            with patches[0], patches[1], patches[2], patches[3], patches[4]:
                report = loop.run_loop(board, "把指示灯接到不存在的 12V 域。", max_iters=3)
        self.assertFalse(report["ok"])
        self.assertEqual(report["state"], loop.NOT_CONVERGED)
        self.assertEqual(report["code"], errors.E_NOT_CONVERGING)
        self.assertTrue(report["notConverged"])
        self.assertEqual(report["rounds"], 3)
        self.assertEqual(report["exitCode"], errors.EXIT_FAIL)
        self.assertEqual(calls, ["CS-LOOP-R1", "CS-LOOP-R2", "CS-LOOP-R3"])
        r1, r2, r3 = report["trajectory"]["rounds"]
        self.assertEqual([f["require"] for f in r1["failedAssertions"]], ["current_limit", "polarity"])
        self.assertEqual([f["require"] for f in r2["failedAssertions"]], ["current_limit"])
        self.assertEqual([f["require"] for f in r3["failedAssertions"]], ["polarity"])
        self.assertEqual(r1["diagnosis"]["failedCount"], 2)
        self.assertEqual(r2["diagnosis"]["failedCount"], 1)
        self.assertEqual(r3["diagnosis"]["rule"], "polarity")
        self.assertEqual(report["blockedBy"], ["POWER_INDICATOR.polarity"])
        self.assertTrue(report["restored"]["equal"])
        self.assertEqual(report["restored"]["rawHash"], self.base["hashes"]["raw"])

    def test_non_decreasing_failures_with_different_signature_stop(self) -> None:
        counter = {"n": 0}

        def fake_apply(project, cs, **kwargs):
            counter["n"] += 1
            rule = "current_limit" if counter["n"] == 1 else "polarity"
            raise errors.EirError(
                errors.E_POSTCONDITION_FAILED,
                "postconditions did not pass",
                exit_code=errors.EXIT_FAIL,
                detail={
                    "postconditions": self._fail_postconditions_multi([rule]),
                    "restoredRawHash": self.base["hashes"]["raw"],
                },
            )

        with tempfile.TemporaryDirectory() as tmp:
            board = make_project(tmp)
            patches = self._patches(fake_apply)
            with patches[0], patches[1], patches[2], patches[3], patches[4]:
                report = loop.run_loop(board, "在 3V3 上加一个电源指示灯。", max_iters=5)
        self.assertFalse(report["ok"])
        self.assertEqual(report["state"], loop.NOT_CONVERGED)
        self.assertEqual(report["code"], errors.E_NOT_CONVERGING)
        self.assertEqual(report["rounds"], 2)
        self.assertEqual(counter["n"], 2)
        self.assertEqual(report["blockedBy"], ["POWER_INDICATOR.polarity"])
        self.assertTrue(report["restored"]["equal"])


if __name__ == "__main__":
    unittest.main()
