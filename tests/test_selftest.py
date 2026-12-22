"""Unit tests for selftest: registry, runner, markdown, offline checks and CLI wiring."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eir import cli, errors, selftest, snapshot


def sample_snapshot():
    parts = {
        "R1": [("1", "VIN"), ("2", "MID")],
        "LED1": [("1", "MID"), ("2", "GND")],
        "C1": [("1", "VIN"), ("2", "GND")],
    }
    pins = []
    labels: dict[str, list[str]] = {}
    for ref, entries in parts.items():
        for number, label in entries:
            pins.append({"ref": ref, "number": number, "name": number, "x": 0, "y": 0, "netLabel": label, "net": None})
            labels.setdefault(label, []).append(f"{ref}.{number}")
    nets = []
    label_to_id = {}
    for label, eps in sorted(labels.items()):
        eps = sorted(eps)
        ident = snapshot.net_identity(eps)
        label_to_id[label] = ident
        nets.append({"identity": ident, "label": label, "labels": [label], "endpoints": eps})
    for pin in pins:
        pin["net"] = label_to_id.get(pin["netLabel"])
    comps = [
        {"ref": ref, "uniqueId": "uid-" + ref, "primitiveId": "pid-" + ref, "pinNumbers": [n for n, _ in entries]}
        for ref, entries in sorted(parts.items())
    ]
    return {"schema": "snapshot/v1", "components": comps, "pins": pins, "nets": nets, "hashes": {"raw": "x"}}


class RegistryTest(unittest.TestCase):
    def test_registry_covers_acceptance_table_exactly(self):
        expected = (
            ["P1", "P2", "P3", "P4"]
            + [f"G{i}" for i in range(1, 23)]
            + [f"E{i}" for i in range(1, 8)]
            + ["M1", "M2", "M3"]
        )
        self.assertEqual(list(selftest.ALL_IDS), expected)
        self.assertEqual(len(selftest.ALL_IDS), 36)
        checks = selftest._registry()
        for cid in expected:
            spec = checks[cid]
            self.assertEqual(spec.id, cid)
            self.assertTrue(spec.title)
            self.assertIsInstance(spec.needs_project, bool)
            self.assertTrue(callable(spec.fn))

    def test_pure_offline_checks_do_not_need_project(self):
        checks = selftest._registry()
        for cid in ("P1", "P2", "G9", "M1", "M2", "M3"):
            self.assertFalse(checks[cid].needs_project, cid)
        for cid in ("P3", "P4", "G1", "G4", "G8", "G17", "G22", "E2"):
            self.assertTrue(checks[cid].needs_project, cid)

    def test_alias_checks_reuse_the_same_function(self):
        checks = selftest._registry()
        self.assertIs(checks["E3"].fn, checks["G14"].fn)
        self.assertIs(checks["E4"].fn, checks["G18"].fn)
        self.assertIs(checks["E5"].fn, checks["G3"].fn)
        self.assertIs(checks["E6"].fn, checks["G10"].fn)
        self.assertIs(checks["E7"].fn, checks["G21"].fn)


class RemoveComponentsTest(unittest.TestCase):
    def test_remove_recomputes_components_pins_and_nets(self):
        snap = sample_snapshot()
        derived = selftest.remove_components_from_snapshot(snap, ["C1"])
        self.assertEqual([c["ref"] for c in derived["components"]], ["LED1", "R1"])
        self.assertFalse(any(p["ref"] == "C1" for p in derived["pins"]))
        labels = {n["label"]: n["endpoints"] for n in derived["nets"]}
        self.assertEqual(labels, {"MID": ["LED1.1", "R1.2"], "VIN": ["R1.1"], "GND": ["LED1.2"]})
        for net in derived["nets"]:
            self.assertEqual(net["identity"], snapshot.net_identity(net["endpoints"]))
        self.assertEqual(derived["hashes"], {})
        self.assertEqual(derived["derived"]["removedRefs"], ["C1"])
        # the source snapshot is not mutated
        self.assertEqual(len(snap["components"]), 3)
        self.assertIn("C1", [p["ref"] for p in snap["pins"]])

    def test_net_identity_matches_original_for_untouched_net(self):
        snap = sample_snapshot()
        derived = selftest.remove_components_from_snapshot(snap, ["C1"])
        before_mid = next(n for n in snap["nets"] if n["label"] == "MID")["identity"]
        after_mid = next(n for n in derived["nets"] if n["label"] == "MID")["identity"]
        self.assertEqual(before_mid, after_mid)


class ArgumentValidationTest(unittest.TestCase):
    def _run(self, argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = selftest.main(argv)
        return code, json.loads(buf.getvalue())

    def test_no_selection_is_invalid(self):
        code, payload = self._run([])
        self.assertEqual(code, errors.EXIT_INVALID_INPUT)
        self.assertEqual(payload["error"]["code"], errors.E_INVALID_INPUT)
        self.assertIn("--all or --only", payload["error"]["message"])

    def test_all_and_only_together_is_invalid(self):
        code, payload = self._run(["--all", "--only", "G9"])
        self.assertEqual(code, errors.EXIT_INVALID_INPUT)
        self.assertEqual(payload["error"]["code"], errors.E_INVALID_INPUT)

    def test_unknown_id_is_invalid(self):
        code, payload = self._run(["--only", "G9,ZZ9"])
        self.assertEqual(code, errors.EXIT_INVALID_INPUT)
        msg = payload["error"]["message"]
        self.assertIn("ZZ9", msg)
        self.assertIn("G9", msg)

    def test_missing_project_for_project_checks_is_invalid(self):
        for argv in (["--all"], ["--only", "G1"], ["--only", "G9,G4"]):
            code, payload = self._run(argv)
            self.assertEqual(code, errors.EXIT_INVALID_INPUT, argv)
            self.assertIn("--project", payload["error"]["message"], argv)

    def test_bad_project_path_is_invalid(self):
        code, payload = self._run(["--only", "G9", "--project", "definitely-not-a-project"])
        self.assertEqual(code, errors.EXIT_INVALID_INPUT)
        self.assertEqual(payload["error"]["code"], errors.E_PROJECT_NOT_FOUND)

    def test_min_providers_must_be_positive(self):
        code, payload = self._run(["--only", "M1", "--min-providers", "0"])
        self.assertEqual(code, errors.EXIT_INVALID_INPUT)


class OfflineRealChecksTest(unittest.TestCase):
    def test_g9_runs_without_project_via_module_main(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = selftest.main(["--only", "G9"])
        self.assertEqual(code, errors.EXIT_OK, buf.getvalue()[:800])
        report = json.loads(buf.getvalue())
        self.assertEqual(report["schema"], "selftest/v1")
        self.assertEqual(report["state"], "PASS")
        self.assertEqual(report["exitCode"], errors.EXIT_OK)
        self.assertEqual(report["summary"], {"total": 1, "pass": 1, "fail": 0, "skip": 0})
        result = report["results"][0]
        self.assertEqual(result["id"], "G9")
        self.assertEqual(result["state"], "PASS")
        self.assertEqual(result["evidence"]["summary"]["total"], 12)
        self.assertEqual(result["evidence"]["summary"]["typesCovered"], 6)

    def test_g9_runs_through_eir_selftest_subcommand(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["selftest", "--only", "G9", "--format", "md"])
        self.assertEqual(code, errors.EXIT_OK, buf.getvalue()[:800])
        text = buf.getvalue()
        self.assertIn("# 验收表自检报告（selftest/v1）", text)
        self.assertIn("| G9 |", text)
        self.assertIn("**PASS**", text)

    def test_m_checks_skip_without_real_model_providers(self):
        providers = (
            "version: 1\n"
            "providers:\n"
            "  - id: offline-template\n"
            "    name: Offline Template\n"
            "    version: 1.0.0\n"
            "    type: builtin-template\n"
            "    kind: reference\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "providers.yaml"
            path.write_text(providers, encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = selftest.main(["--only", "M1,M2,M3", "--providers", str(path)])
        self.assertEqual(code, errors.EXIT_BLOCKED)
        report = json.loads(buf.getvalue())
        self.assertEqual(report["state"], "SKIP")
        self.assertEqual(report["summary"]["skip"], 3)
        for result in report["results"]:
            self.assertEqual(result["state"], "SKIP")
            self.assertIn("no real model providers", result["reason"])


class FakeCtx:
    def __init__(self, state):
        self.state = state
        self.min_providers = 2

    def matrix_for_models(self):
        return self.state


class MatrixChecksTest(unittest.TestCase):
    def _report(self, **overrides):
        report = {
            "commit": "a" * 40,
            "workingTreeDirty": False,
            "caseSet": {"hash": "sha256:abc"},
            "recorded": True,
            "cells": [{"case": "T1-indicator", "provider": "m1", "providerName": "Model One", "providerVersion": "v1", "state": "PASSED", "passed": True, "rounds": 2}],
            "summary": {"baselineMet": True, "bonusMet": False, "providersPassedAllCases": ["m1", "m2"]},
        }
        report.update(overrides)
        return report

    def test_m1_pass_fail_skip(self):
        done = {"state": "DONE", "report": self._report(), "outDir": "/tmp/x"}
        res = selftest._check_m1(FakeCtx(done))
        self.assertEqual(res["state"], "PASS")
        self.assertIn("m1", res["summary"])
        fail = {"state": "DONE", "report": self._report(summary={"baselineMet": False, "bonusMet": False, "providersPassedAllCases": ["m1"]}), "outDir": "/tmp/x"}
        self.assertEqual(selftest._check_m1(FakeCtx(fail))["state"], "FAIL")
        skip = {"state": "SKIP", "reason": "no real model providers configured"}
        res = selftest._check_m1(FakeCtx(skip))
        self.assertEqual(res["state"], "SKIP")
        self.assertEqual(res["reason"], "no real model providers configured")

    def test_m2_requires_complete_logs(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            out_dir = Path(tmp_name)
            logs = out_dir / "logs" / "T1-indicator"
            logs.mkdir(parents=True)
            (logs / "m1.log").write_text("log content", encoding="utf-8")
            payload = {
                "providerName": "Model One",
                "providerVersion": "v1",
                "durationMs": 10,
                "exitCode": 0,
                "providerCalls": [],
            }
            (logs / "m1.json").write_text(json.dumps(payload), encoding="utf-8")
            done = {"state": "DONE", "report": self._report(), "outDir": str(out_dir)}
            res = selftest._check_m2(FakeCtx(done))
            self.assertEqual(res["state"], "PASS", res)
            # remove a required field -> FAIL
            payload.pop("providerVersion")
            (logs / "m1.json").write_text(json.dumps(payload), encoding="utf-8")
            res = selftest._check_m2(FakeCtx(done))
            self.assertEqual(res["state"], "FAIL")
            self.assertTrue(any("providerVersion" in item for item in res["evidence"]["missing"]))
            # missing log file -> FAIL
            (logs / "m1.log").unlink()
            payload["providerVersion"] = "v1"
            (logs / "m1.json").write_text(json.dumps(payload), encoding="utf-8")
            res = selftest._check_m2(FakeCtx(done))
            self.assertEqual(res["state"], "FAIL")
            self.assertTrue(any("log" in item for item in res["evidence"]["missing"]))

    def test_m2_handles_dotted_provider_ids(self):
        # Provider ids may contain dots (e.g. "glm-5.3-flash"): Path.with_suffix() would
        # treat ".3-flash" as the suffix and look for "glm-5.log" instead of the real file.
        with tempfile.TemporaryDirectory() as tmp_name:
            out_dir = Path(tmp_name)
            logs = out_dir / "logs" / "T1-indicator"
            logs.mkdir(parents=True)
            (logs / "glm-5.3-flash.log").write_text("log content", encoding="utf-8")
            payload = {
                "providerName": "Zhipu GLM-5.3 Flash",
                "providerVersion": "glm-5.3-flash@2026-12",
                "durationMs": 10,
                "exitCode": 0,
                "providerCalls": [],
            }
            (logs / "glm-5.3-flash.json").write_text(json.dumps(payload), encoding="utf-8")
            report = self._report(
                cells=[
                    {
                        "case": "T1-indicator",
                        "provider": "glm-5.3-flash",
                        "providerName": "Zhipu GLM-5.3 Flash",
                        "providerVersion": "glm-5.3-flash@2026-12",
                        "state": "PASSED",
                        "passed": True,
                        "rounds": 1,
                    }
                ]
            )
            done = {"state": "DONE", "report": report, "outDir": str(out_dir)}
            res = selftest._check_m2(FakeCtx(done))
            self.assertEqual(res["state"], "PASS", res)

    def test_m3_requires_commit_and_case_set(self):
        done = {"state": "DONE", "report": self._report(), "outDir": "/tmp/x"}
        res = selftest._check_m3(FakeCtx(done))
        self.assertEqual(res["state"], "PASS")
        self.assertEqual(res["evidence"]["commit"], "a" * 40)
        no_commit = {"state": "DONE", "report": self._report(commit=None), "outDir": "/tmp/x"}
        self.assertEqual(selftest._check_m3(FakeCtx(no_commit))["state"], "FAIL")
        no_set = {"state": "DONE", "report": self._report(caseSet={}), "outDir": "/tmp/x"}
        self.assertEqual(selftest._check_m3(FakeCtx(no_set))["state"], "FAIL")


class RunnerTest(unittest.TestCase):
    def _run(self, specs, argv):
        with mock.patch.multiple(selftest, _CHECKS={s.id: s for s in specs}, ALL_IDS=tuple(s.id for s in specs)):
            args = selftest.build_parser().parse_args(argv)
            return selftest.run_selftest(args)

    def _spec(self, cid, fn, needs_project=False, title=None):
        return selftest.CheckSpec(cid, title or f"check {cid}", needs_project, fn)

    def test_all_pass(self):
        calls = []

        def ok(ctx):
            calls.append("ok")
            return {"state": "PASS", "summary": "fine", "evidence": {"a": 1}}

        specs = [self._spec("X1", ok), self._spec("X2", ok)]
        report = self._run(specs, ["--all"])
        self.assertEqual(report["state"], "PASS")
        self.assertEqual(report["exitCode"], errors.EXIT_OK)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"], {"total": 2, "pass": 2, "fail": 0, "skip": 0})
        self.assertEqual([r["id"] for r in report["results"]], ["X1", "X2"])
        self.assertEqual(len(calls), 2)
        for r in report["results"]:
            self.assertIn("durationMs", r)
            self.assertEqual(r["summary"], "fine")
            self.assertEqual(r["evidence"], {"a": 1})

    def test_skip_and_fail_overall(self):
        specs = [
            self._spec("X1", lambda ctx: {"state": "SKIP", "summary": "not configured", "reason": "why"}),
            self._spec("X2", lambda ctx: {"state": "PASS", "summary": "ok"}),
        ]
        report = self._run(specs, ["--all"])
        self.assertEqual(report["state"], "SKIP")
        self.assertEqual(report["exitCode"], errors.EXIT_BLOCKED)
        self.assertFalse(report["ok"])
        self.assertEqual(report["results"][0]["reason"], "why")
        specs.append(self._spec("X3", lambda ctx: {"state": "FAIL", "summary": "broken"}))
        report = self._run(specs, ["--all"])
        self.assertEqual(report["state"], "FAIL")
        self.assertEqual(report["exitCode"], errors.EXIT_FAIL)
        self.assertEqual(report["summary"]["fail"], 1)

    def test_only_selects_subset_in_order(self):
        specs = [
            self._spec("A", lambda ctx: {"state": "PASS", "summary": "a"}),
            self._spec("B", lambda ctx: {"state": "PASS", "summary": "b"}),
            self._spec("C", lambda ctx: {"state": "PASS", "summary": "c"}),
        ]
        report = self._run(specs, ["--only", "C, A", "--format", "json"])
        self.assertEqual([r["id"] for r in report["results"]], ["C", "A"])
        self.assertEqual(report["requested"], ["C", "A"])

    def test_needs_project_enforced(self):
        specs = [self._spec("X1", lambda ctx: {"state": "PASS", "summary": "ok"}, needs_project=True)]
        with self.assertRaises(errors.EirError) as ctx:
            self._run(specs, ["--all"])
        self.assertEqual(ctx.exception.code, errors.E_INVALID_INPUT)
        self.assertIn("X1", ctx.exception.message)

    def test_exception_mapping(self):
        def adapter_skip(ctx):
            raise errors.EirError(errors.E_ADAPTER_UNAVAILABLE, "no client", exit_code=errors.EXIT_BLOCKED)

        def library_skip(ctx):
            raise errors.EirError(errors.E_LIBRARY_UNAVAILABLE, "lib down", exit_code=errors.EXIT_BLOCKED)

        def domain_fail(ctx):
            raise errors.EirError(errors.E_NOT_SUPPORTED, "nope", exit_code=errors.EXIT_INVALID_INPUT)

        def boom(ctx):
            raise ValueError("kaboom")

        specs = [
            self._spec("S1", adapter_skip),
            self._spec("S2", library_skip),
            self._spec("F1", domain_fail),
            self._spec("F2", boom),
        ]
        report = self._run(specs, ["--all"])
        by_id = {r["id"]: r for r in report["results"]}
        self.assertEqual(by_id["S1"]["state"], "SKIP")
        self.assertEqual(by_id["S2"]["state"], "SKIP")
        self.assertEqual(by_id["F1"]["state"], "FAIL")
        self.assertIn("E_NOT_SUPPORTED", by_id["F1"]["summary"])
        self.assertEqual(by_id["F1"]["evidence"]["code"], errors.E_NOT_SUPPORTED)
        self.assertEqual(by_id["F2"]["state"], "FAIL")
        self.assertIn("unexpected error: ValueError: kaboom", by_id["F2"]["summary"])
        self.assertEqual(report["state"], "FAIL")

    def test_unknown_state_defaults_to_fail(self):
        specs = [self._spec("X1", lambda ctx: {"state": "WEIRD", "summary": "?"})]
        report = self._run(specs, ["--all"])
        self.assertEqual(report["results"][0]["state"], "FAIL")
        self.assertEqual(report["state"], "FAIL")

    def test_output_written_and_markdown_format(self):
        specs = [
            self._spec("X1", lambda ctx: {"state": "PASS", "summary": "ok"}),
            self._spec("X2", lambda ctx: {"state": "FAIL", "summary": "a very long summary " + "x" * 200, "evidence": {"k": "v"}}),
            self._spec("X3", lambda ctx: {"state": "SKIP", "summary": "skipped", "reason": "not configured"}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            with mock.patch.multiple(selftest, _CHECKS={s.id: s for s in specs}, ALL_IDS=tuple(s.id for s in specs)):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["selftest", "--all", "--format", "md", "--out", str(out)])
            self.assertEqual(code, errors.EXIT_FAIL)
            self.assertTrue(out.is_file())
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["summary"], {"total": 3, "pass": 1, "fail": 1, "skip": 1})
            text = buf.getvalue()
            self.assertIn("## FAIL 明细", text)
            self.assertIn("- **X2** a very long summary", text)
            self.assertIn("## SKIP 明细", text)
            self.assertIn("- **X3** not configured", text)
            self.assertIn("...", text)
            self.assertIn("evidence:", text)


class MarkdownTest(unittest.TestCase):
    def test_render_markdown_escapes_pipes_and_truncates(self):
        report = {
            "project": "C:/board/board.eprj3",
            "generatedAt": "2026-12-20T00:00:00+00:00",
            "durationMs": 1500,
            "state": "FAIL",
            "exitCode": 1,
            "summary": {"total": 2, "pass": 1, "fail": 1, "skip": 0},
            "results": [
                {"id": "G1", "title": "snapshot", "state": "PASS", "summary": "a|b", "durationMs": 10},
                {"id": "G2", "title": "plan", "state": "FAIL", "summary": "y" * 200, "durationMs": 20, "evidence": {"x": 1}},
            ],
        }
        text = selftest.render_markdown(report)
        self.assertIn("# 验收表自检报告（selftest/v1）", text)
        self.assertIn("**FAIL**（退出码 1）", text)
        self.assertIn("| G1 | snapshot | **PASS** | a\\|b | 10 |", text)
        self.assertIn("| G2 | plan | **FAIL** | " + "y" * 157 + "... | 20 |", text)
        self.assertIn("## FAIL 明细", text)
        self.assertNotIn("## SKIP 明细", text)


if __name__ == "__main__":
    unittest.main()
