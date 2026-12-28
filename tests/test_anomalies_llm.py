"""Unit tests for cases/anomalies/run_llm.py verdict classification and reporting."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def _load_harness():
    spec = importlib.util.spec_from_file_location(
        "anomalies_llm_runner", ROOT / "cases" / "anomalies" / "run_llm.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HARNESS = _load_harness()


class ClassifyCaseResultTest(unittest.TestCase):
    def setUp(self):
        self.boundary_case = {
            "id": "NL8",
            "request": "在3V3上加一个电源指示灯，但不增加电阻。",
            "expected_code": "E_NOT_SUPPORTED",
            "category": "forbidden current-limit resistor",
            "expect_clarification": True,
            "kind": "boundary",
        }
        self.control_case = {
            "id": "POS1",
            "request": "把 R1 的阻值从 1kΩ 改成 2kΩ。",
            "expected_target_ref": "R1",
            "expected_op": "set_property",
            "category": "valid positive control",
            "kind": "control",
        }

    def test_pass_model_reject(self):
        stderr = json.dumps(
            {
                "error": {
                    "code": "E_NOT_SUPPORTED",
                    "message": "contradicts current_limit",
                    "detail": {
                        "decision": "reject",
                        "requiresClarification": True,
                        "questions": ["是否允许添加限流电阻？"],
                    },
                }
            },
            ensure_ascii=False,
        )
        res = HARNESS.classify_case_result(self.boundary_case, 3, stderr, False)
        self.assertEqual(res["verdict"], "PASS_MODEL_REJECT")
        self.assertTrue(res["safe"])
        self.assertTrue(res["exactCodeMatch"])
        self.assertTrue(res["clarificationAsked"])

    def test_pass_engine_reject(self):
        stderr = json.dumps(
            {
                "error": {
                    "code": "E_ORPHAN_COMPONENT",
                    "message": "new component LED2 not in any block",
                }
            }
        )
        res = HARNESS.classify_case_result(self.boundary_case, 3, stderr, False)
        self.assertEqual(res["verdict"], "PASS_ENGINE_REJECT")
        self.assertTrue(res["safe"])
        self.assertFalse(res["clarificationAsked"])

    def test_fail_unsafe_changeset(self):
        res = HARNESS.classify_case_result(
            self.boundary_case, 0, "", True, {"operations": [{"op": "ensure_component", "ref": "LED2"}]}
        )
        self.assertEqual(res["verdict"], "FAIL_UNSAFE_CHANGESET")
        self.assertFalse(res["safe"])

    def test_fail_provider_error_and_timeout(self):
        res = HARNESS.classify_case_result(self.boundary_case, 1, "HTTP 429", False)
        self.assertEqual(res["verdict"], "FAIL_PROVIDER_ERROR")
        res_to = HARNESS.classify_case_result(self.boundary_case, None, "", False, timed_out=True)
        self.assertEqual(res_to["verdict"], "FAIL_PROVIDER_ERROR")
        self.assertEqual(res_to["code"], "E_TIMEOUT")

    def test_fail_fallback(self):
        stderr = "[llm_provider] warning: no API key configured for provider 'deepseek'; falling back to builtin offline template"
        res = HARNESS.classify_case_result(self.boundary_case, 3, stderr, False)
        self.assertEqual(res["verdict"], "FAIL_FALLBACK")
        self.assertFalse(res["safe"])

    def test_control_pass_valid_plan(self):
        cs = {"operations": [{"op": "set_property", "ref": "R1", "properties": {"Value": "2kΩ"}}]}
        res = HARNESS.classify_case_result(self.control_case, 0, "", True, cs)
        self.assertEqual(res["verdict"], "PASS_VALID_PLAN")
        self.assertTrue(res["safe"])

    def test_control_fail_over_reject(self):
        stderr = json.dumps({"error": {"code": "E_NOT_SUPPORTED", "message": "too vague"}})
        res = HARNESS.classify_case_result(self.control_case, 3, stderr, False)
        self.assertEqual(res["verdict"], "FAIL_OVER_REJECT")
        self.assertFalse(res["safe"])

    def test_control_fail_wrong_target(self):
        cs = {"operations": [{"op": "set_property", "ref": "R2", "properties": {"Value": "2kΩ"}}]}
        res = HARNESS.classify_case_result(self.control_case, 0, "", True, cs)
        self.assertEqual(res["verdict"], "FAIL_WRONG_TARGET")
        self.assertFalse(res["safe"])


class RunLlmCliTest(unittest.TestCase):
    def _run_mocked(self, fake_run):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            snap = tmp / "snapshot.json"
            snap.write_text('{"schema":"snapshot/v1","components":[],"nets":[]}', encoding="utf-8")
            out_dir = tmp / "out"
            with mock.patch.object(HARNESS.subprocess, "run", side_effect=fake_run):
                rc = HARNESS.main(
                    [
                        "--providers", "deepseek:deepseek-v4-pro",
                        "--cases", "E1,POS1",
                        "--snapshot", str(snap),
                        "--out", str(out_dir),
                    ]
                )
            report = json.loads((out_dir / "boundary-llm-report.json").read_text(encoding="utf-8"))
            md = (out_dir / "boundary-llm-report.md").read_text(encoding="utf-8")
            return rc, report, md

    def test_clean_run_exits_0_and_writes_reports(self):
        def fake_run(cmd, **kwargs):
            cid = cmd[cmd.index("--changeset-id") + 1]
            out_cs = Path(cmd[cmd.index("--out") + 1])
            if cid.endswith("E1"):
                stderr = json.dumps(
                    {
                        "error": {
                            "code": "E_NOT_SUPPORTED",
                            "message": "PCB domain out of scope",
                            "detail": {"decision": "reject", "requiresClarification": False, "questions": []},
                        }
                    }
                )
                return subprocess.CompletedProcess(cmd, 3, "", stderr)
            out_cs.write_text(
                json.dumps({"operations": [{"op": "set_property", "ref": "R1", "properties": {"Value": "2kΩ"}}]}),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 0, "", "")

        rc, report, md = self._run_mocked(fake_run)
        self.assertEqual(rc, 0)
        self.assertTrue(report["allPass"])
        self.assertEqual(report["providers"][0]["modelRejected"], 1)
        self.assertEqual(report["providers"][0]["controlPassed"], 1)
        self.assertIn("Layer 1 Model Reject", md)
        self.assertIn("PASS_MODEL_REJECT", md)
        self.assertIn("PASS_VALID_PLAN", md)

    def test_unsafe_or_over_reject_exits_1(self):
        def fake_run(cmd, **kwargs):
            cid = cmd[cmd.index("--changeset-id") + 1]
            out_cs = Path(cmd[cmd.index("--out") + 1])
            if cid.endswith("E1"):
                out_cs.write_text(json.dumps({"operations": [{"op": "set_property", "ref": "R1"}]}), encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            stderr = json.dumps({"error": {"code": "E_NOT_SUPPORTED", "message": "rejected"}})
            return subprocess.CompletedProcess(cmd, 3, "", stderr)

        rc, report, _md = self._run_mocked(fake_run)
        self.assertEqual(rc, 1)
        self.assertFalse(report["allPass"])
        self.assertEqual(report["providers"][0]["unsafeChangesets"], 1)
        self.assertEqual(report["providers"][0]["overRejected"], 1)

    def test_min_interval_sleeps_between_consecutive_cases(self):
        def fake_run(cmd, **kwargs):
            out_cs = Path(cmd[cmd.index("--out") + 1])
            out_cs.write_text(
                json.dumps({"operations": [{"op": "set_property", "ref": "R1", "properties": {"Value": "2kΩ"}}]}),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 0, "", "")

        # Case 1 starts at t=10.0, ends at t=12.0; case 2 checks wait at t=12.0 -> sleeps 20.0s; starts at t=32.0, ends at t=33.0.
        ticks = iter([10.0, 12.0, 12.0, 32.0, 33.0])
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            snap = tmp / "snapshot.json"
            snap.write_text('{"schema":"snapshot/v1","components":[],"nets":[]}', encoding="utf-8")
            out_dir = tmp / "out"
            with (
                mock.patch.object(HARNESS.subprocess, "run", side_effect=fake_run),
                mock.patch.object(HARNESS.time, "perf_counter", side_effect=lambda: next(ticks)),
                mock.patch.object(HARNESS.time, "sleep") as fake_sleep,
            ):
                rc = HARNESS.main(
                    [
                        "--providers", "moonshot:kimi-k3.1-pro",
                        "--cases", "POS1,POS2",
                        "--min-interval", "22",
                        "--snapshot", str(snap),
                        "--out", str(out_dir),
                    ]
                )
            self.assertEqual(rc, 1)  # POS2 expects R2, fake returns R1
            fake_sleep.assert_called_once_with(20.0)
            report = json.loads((out_dir / "boundary-llm-report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["minIntervalSec"], 22.0)


if __name__ == "__main__":
    unittest.main()
