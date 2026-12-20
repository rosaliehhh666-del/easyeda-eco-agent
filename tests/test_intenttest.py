"""Unit tests for intent test fixtures (I1-I6) and CLI."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from eir import assertions, blocks, cli, errors, intenttest

ROOT = Path(__file__).resolve().parents[1]
SUITE_DIR = ROOT / "cases" / "intent"


class IntentFixtureSuiteTests(unittest.TestCase):
    def test_committed_suite_covers_all_types_pos_and_neg(self) -> None:
        suite = intenttest.load_fixture_suite(SUITE_DIR)
        report = intenttest.run_fixture_suite(suite)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["total"], 12)
        self.assertEqual(report["summary"]["passed"], 12)
        self.assertEqual(report["summary"]["typesCovered"], len(blocks.ASSERTION_TYPES))
        for atype in blocks.ASSERTION_TYPES:
            bucket = report["types"][atype]
            self.assertGreaterEqual(bucket["positive"], 1, atype)
            self.assertGreaterEqual(bucket["negative"], 1, atype)
            self.assertEqual(bucket["incorrect"], 0, atype)
            self.assertTrue(bucket["covered"], atype)

    def test_negative_fixture_must_fail_on_its_own_type(self) -> None:
        suite = intenttest.load_fixture_suite(SUITE_DIR)
        report = intenttest.run_fixture_suite(suite)
        for row in report["results"]:
            self.assertEqual(row["actualType"], row["type"], row["id"])
            self.assertEqual(row["actual"], row["expect"], row["id"])

    def test_wrong_expectation_makes_suite_fail(self) -> None:
        suite = intenttest.load_fixture_suite(SUITE_DIR)
        suite["fixtures"][0]["expect"] = assertions.FAIL  # positive fixture forced to FAIL
        report = intenttest.run_fixture_suite(suite)
        self.assertFalse(report["ok"])
        self.assertGreater(report["summary"]["failed"], 0)

    def test_missing_negative_coverage_fails(self) -> None:
        suite = intenttest.load_fixture_suite(SUITE_DIR)
        suite["fixtures"] = [f for f in suite["fixtures"] if f["expect"] == assertions.PASS]
        report = intenttest.run_fixture_suite(suite)
        self.assertFalse(report["ok"])
        self.assertFalse(report["summary"]["coverageOk"])
        self.assertLess(report["summary"]["typesCovered"], len(blocks.ASSERTION_TYPES))

    def test_invalid_fixture_shapes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "suite.yaml"
            p.write_text(
                "schema: intent-fixtures/v1\nfixtures:\n"
                "  - id: X1\n    type: magic\n    expect: PASS\n    assertion: {type: magic}\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                intenttest.load_fixture_suite(p)
            p.write_text(
                "schema: intent-fixtures/v1\nfixtures:\n"
                "  - id: X2\n    type: path_matches\n    expect: FAIL\n    assertion: {type: path_matches}\n"
                "    snapshot: {parts: [{ref: R1, pins: [{number: '1', label: 'N'}]}]}\n",
                encoding="utf-8",
            )
            # valid shape but no coverage of all 6 types -> report must fail
            suite = intenttest.load_fixture_suite(p)
            self.assertFalse(intenttest.run_fixture_suite(suite)["ok"])

    def test_cli_intent_test_markdown_and_json(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["intent", "test", "--suite", str(SUITE_DIR), "--format", "md"])
        self.assertEqual(code, errors.EXIT_OK)
        output = buf.getvalue()
        self.assertIn("PASS", output)
        self.assertIn("12/12", output)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["intent", "test", "--suite", str(SUITE_DIR), "--format", "json"])
        self.assertEqual(code, errors.EXIT_OK)
        report = json.loads(buf.getvalue())
        self.assertTrue(report["ok"])

    def test_cli_bad_suite_is_invalid_input(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["intent", "test", "--suite", "no-such-suite-dir"])
        self.assertEqual(code, errors.EXIT_INVALID_INPUT)
        self.assertEqual(json.loads(buf.getvalue())["error"]["code"], errors.E_INVALID_INPUT)


if __name__ == "__main__":
    unittest.main()
