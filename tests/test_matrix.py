"""Unit tests for the multi-provider matrix (M1-M3): loaders, provider adapters, runner, CLI."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from eir import cli, errors, matrix, snapshot

ROOT = Path(__file__).resolve().parents[1]


def _write_project(root: Path) -> None:
    (root / "sch" / "Schematic1").mkdir(parents=True)
    (root / "board.eprj3").write_text('{"format":"folder"}\n', encoding="utf-8")
    (root / "sch" / "Schematic1" / "P1.esch2").write_text("rows\n", encoding="utf-8")


def _write_case_manifest(root: Path, providers: list[dict] | None = None) -> None:
    (root / "cases").mkdir(exist_ok=True)
    _write_project(root / "cases" / "board")
    text = textwrap.dedent(
        """\
        version: 1
        cases:
          - id: T1-mock
            request: "在 3V3 上加一个电源指示灯。"
            project: board
            maxIters: 3
            expect:
              state: PASSED
              minRounds: 2
        """
    )
    (root / "cases" / "matrix.yaml").write_text(text, encoding="utf-8")


def _write_providers(path: Path, providers_yaml: str) -> Path:
    path.write_text(providers_yaml, encoding="utf-8")
    return path


def _mock_provider_script(path: Path, behaviour: str = "ok") -> Path:
    body = {
        "ok": textwrap.dedent(
            """\
            import argparse, json, sys
            p = argparse.ArgumentParser()
            p.add_argument("--snapshot"); p.add_argument("--request-file"); p.add_argument("--diagnosis")
            p.add_argument("--round", type=int); p.add_argument("--changeset-id"); p.add_argument("--out")
            a = p.parse_args()
            snap = json.load(open(a.snapshot, encoding="utf-8"))
            diag = json.load(open(a.diagnosis, encoding="utf-8"))
            req = open(a.request_file, encoding="utf-8").read()
            print("mock provider ok round", a.round, "diagnosis", bool(diag))
            doc = {"schema": "changeset/v1", "changesetId": a.changeset_id, "round": a.round,
                   "request": req, "diagnosisSeen": diag, "componentsSeen": len(snap.get("components", []))}
            json.dump(doc, open(a.out, "w", encoding="utf-8"))
            """
        ),
        "fail": textwrap.dedent(
            """\
            import sys
            sys.stderr.write("provider exploded\\n")
            sys.exit(2)
            """
        ),
        "no_output": "print('did nothing')\n",
        "fallback": textwrap.dedent(
            """\
            import argparse, json, sys
            p = argparse.ArgumentParser()
            p.add_argument("--snapshot"); p.add_argument("--request-file"); p.add_argument("--diagnosis")
            p.add_argument("--round", type=int); p.add_argument("--changeset-id"); p.add_argument("--out")
            a = p.parse_args()
            sys.stderr.write("[llm_provider] warning: no API key configured for provider 'moonshot'; "
                             "falling back to builtin offline template (not a real model call)\\n")
            doc = {"schema": "changeset/v1", "changesetId": a.changeset_id, "round": a.round, "request": "r"}
            json.dump(doc, open(a.out, "w", encoding="utf-8"))
            """
        ),
        "bad_json": textwrap.dedent(
            """\
            import argparse
            p = argparse.ArgumentParser()
            p.add_argument("--snapshot"); p.add_argument("--request-file"); p.add_argument("--diagnosis")
            p.add_argument("--round", type=int); p.add_argument("--changeset-id"); p.add_argument("--out")
            a = p.parse_args()
            open(a.out, "w", encoding="utf-8").write("not json")
            """
        ),
        "slow": textwrap.dedent(
            """\
            import time
            time.sleep(3)
            """
        ),
    }[behaviour]
    path.write_text(body, encoding="utf-8")
    return path


def _command_provider(script: Path, **overrides) -> dict:
    provider = {
        "id": "mock-cmd",
        "name": "Mock provider",
        "version": "mock-1.0",
        "kind": "model",
        "type": "command",
        "command": [sys.executable, str(script)],
        "timeoutSec": 20.0,
        "note": "",
    }
    provider.update(overrides)
    return provider


class LoaderTest(unittest.TestCase):
    def test_repo_manifest_and_providers_load(self) -> None:
        case_doc = matrix.load_matrix_cases(ROOT / "cases")
        ids = [c["id"] for c in case_doc["cases"]]
        self.assertIn("T1-indicator", ids)
        t1 = next(c for c in case_doc["cases"] if c["id"] == "T1-indicator")
        self.assertIn("指示灯", t1["request"])
        self.assertIn("再增加", t1["request"])  # no-op-proof wording: baseline already has an indicator
        self.assertEqual(t1["expect"], {"state": "PASSED", "bomDelta": {"add": 2, "remove": 0, "replace": 0}})
        self.assertTrue(Path(t1["project"]).is_dir())
        self.assertTrue(Path(t1["blocks"]).is_file())
        self.assertTrue(Path(t1["suite"]).is_file())
        self.assertTrue(t1["projectRawHash"].startswith("sha256:"))
        provider_doc = matrix.load_providers(ROOT / "providers.yaml")
        ref = next(p for p in provider_doc["providers"] if p["id"] == "offline-template")
        self.assertEqual(ref["kind"], "reference")
        self.assertEqual(ref["type"], "builtin-template")

    def test_repo_extended_manifest_and_providers_load(self) -> None:
        case_doc = matrix.load_matrix_cases(ROOT / "cases" / "matrix.extended.yaml")
        by_id = {c["id"]: c for c in case_doc["cases"]}
        self.assertEqual(set(by_id), {"T1-indicator", "T2-remove-block", "T3-power-resupply"})
        self.assertEqual(by_id["T1-indicator"]["expect"]["bomDelta"], {"add": 2, "remove": 0, "replace": 0})
        self.assertEqual(by_id["T2-remove-block"]["expect"]["bomDelta"], {"add": 0, "remove": 4, "replace": 0})
        self.assertEqual(by_id["T3-power-resupply"]["expect"]["bomDelta"], {"add": 0, "remove": 4, "replace": 0})
        provider_doc = matrix.load_providers(ROOT / "providers.three.extended.yaml")
        self.assertEqual(len(provider_doc["providers"]), 3)
        for p in provider_doc["providers"]:
            self.assertEqual(p["kind"], "model")
            self.assertIn("--enforce-postconditions", p["command"])

    def test_case_manifest_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            _write_case_manifest(root)
            manifest = root / "cases" / "matrix.yaml"
            doc = matrix.load_matrix_cases(manifest)
            self.assertEqual(doc["cases"][0]["id"], "T1-mock")
            self.assertEqual(doc["cases"][0]["project"], str((root / "cases" / "board").resolve()))

            manifest.write_text("version: 2\ncases: []\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                matrix.load_matrix_cases(manifest)
            manifest.write_text("version: 1\ncases:\n  - {id: A, request: x, project: board}\n  - {id: A, request: y, project: board}\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                matrix.load_matrix_cases(manifest)
            manifest.write_text("version: 1\ncases:\n  - {id: A, request: x, project: missing}\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                matrix.load_matrix_cases(manifest)
            manifest.write_text("version: 1\ncases:\n  - {id: A, project: board}\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                matrix.load_matrix_cases(manifest)
            with self.assertRaises(FileNotFoundError):
                matrix.load_matrix_cases(root / "nowhere")

    def test_provider_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            path = Path(tmp_name) / "providers.yaml"
            _write_providers(path, "version: 1\nproviders:\n  - {id: a, name: A, version: '1', type: builtin-template}\n")
            doc = matrix.load_providers(path)
            self.assertEqual(doc["providers"][0]["kind"], "reference")
            bad_cases = [
                "version: 1\nproviders:\n  - {id: a, name: A, version: '1', type: nope}\n",
                "version: 1\nproviders:\n  - {id: a, name: A, version: '1', type: command}\n",
                "version: 1\nproviders:\n  - {id: a, name: A, type: builtin-template}\n",
                "version: 1\nproviders:\n  - {id: a, name: A, version: '1', type: builtin-template}\n  - {id: a, name: B, version: '1', type: builtin-template}\n",
                "version: 2\nproviders: []\n",
            ]
            for text in bad_cases:
                _write_providers(path, text)
                with self.assertRaises(ValueError):
                    matrix.load_providers(path)
            with self.assertRaises(FileNotFoundError):
                matrix.load_providers(Path(tmp_name) / "missing.yaml")


class ProviderPlanFnTest(unittest.TestCase):
    def test_builtin_template_provider(self) -> None:
        try:
            from test_changeset import make_snapshot
        except ImportError:  # pragma: no cover
            from tests.test_changeset import make_snapshot

        provider = {"id": "ref", "type": "builtin-template", "command": None}
        log: list[dict] = []
        with tempfile.TemporaryDirectory() as tmp:
            plan_fn = matrix.make_provider_plan_fn(provider, Path(tmp), log)
            doc = plan_fn(make_snapshot(), "在 3V3 上加一个电源指示灯。", diagnosis=None, round_no=1, changeset_id="CS-R1")
        self.assertEqual(doc["schema"], "changeset/v1")
        self.assertEqual(doc["changesetId"], "CS-R1")
        self.assertEqual(log[0]["exitCode"], 0)
        self.assertTrue(log[0]["ok"])
        self.assertEqual(log[0]["changesetId"], "CS-R1")

    def test_command_provider_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            script = _mock_provider_script(tmp / "provider.py", "ok")
            provider = _command_provider(script)
            log: list[dict] = []
            work_dir = tmp / "work"
            plan_fn = matrix.make_provider_plan_fn(provider, work_dir, log)
            snap = {"components": [], "pins": [], "nets": [], "hashes": {}, "project": {}}
            doc = plan_fn(
                snap, "在 3V3 上加一个电源指示灯。", diagnosis={"rule": "current_limit"}, round_no=2, changeset_id="CS-2"
            )
            self.assertEqual(doc["changesetId"], "CS-2")
            self.assertEqual(doc["round"], 2)
            self.assertEqual(doc["diagnosisSeen"], {"rule": "current_limit"})
            self.assertEqual(doc["request"], "在 3V3 上加一个电源指示灯。")
            entry = log[0]
            self.assertEqual(entry["exitCode"], 0)
            self.assertEqual(entry["round"], 2)
            for flag in ("--snapshot", "--request-file", "--diagnosis", "--round", "--changeset-id", "--out"):
                self.assertIn(flag, entry["command"])
            self.assertIn("mock provider ok round 2", entry["stdout"])
            round_dir = work_dir / "round-2"
            for name in ("snapshot.json", "request.txt", "diagnosis.json", "changeset.json"):
                self.assertTrue((round_dir / name).is_file(), name)
            self.assertEqual(json.loads((round_dir / "diagnosis.json").read_text(encoding="utf-8")), {"rule": "current_limit"})
            public = matrix._public_call(entry)
            self.assertIn("stdoutTail", public)
            self.assertNotIn("stdout", public)

    def test_command_provider_failures(self) -> None:
        snap = {"components": [], "pins": [], "nets": [], "hashes": {}, "project": {}}
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            for behaviour, code in (
                ("fail", "E_PROVIDER_FAILED"),
                ("fallback", "E_PROVIDER_FALLBACK"),
                ("no_output", "E_PROVIDER_INVALID_OUTPUT"),
                ("bad_json", "E_PROVIDER_INVALID_OUTPUT"),
            ):
                script = _mock_provider_script(tmp / f"{behaviour}.py", behaviour)
                log: list[dict] = []
                plan_fn = matrix.make_provider_plan_fn(_command_provider(script), tmp / f"work-{behaviour}", log)
                with self.assertRaises(errors.EirError) as ctx:
                    plan_fn(snap, "req", round_no=1, changeset_id="CS-1")
                self.assertEqual(ctx.exception.code, code, behaviour)
                self.assertEqual(len(log), 1)
                if behaviour == "fail":
                    self.assertEqual(log[0]["exitCode"], 2)
                    self.assertIn("provider exploded", log[0]["stderr"])
                    self.assertEqual(ctx.exception.detail["exitCode"], 2)
                if behaviour == "fallback":
                    # exit 0 + valid changeset, but the provider admitted it used the offline template
                    self.assertEqual(log[0]["exitCode"], 0)
                    self.assertEqual(ctx.exception.detail["exitCode"], 0)
                    self.assertIn("falling back to builtin offline template", ctx.exception.detail["stderrTail"])

            # timeout
            script = _mock_provider_script(tmp / "slow.py", "slow")
            log = []
            plan_fn = matrix.make_provider_plan_fn(_command_provider(script, timeoutSec=0.3), tmp / "work-slow", log)
            with self.assertRaises(errors.EirError) as ctx:
                plan_fn(snap, "req", round_no=1, changeset_id="CS-1")
            self.assertEqual(ctx.exception.code, "E_PROVIDER_TIMEOUT")
            self.assertTrue(log[0]["timedOut"])

    def test_command_provider_template_fallback_is_rejected(self) -> None:
        """A `kind: model` cell that quietly fell back to the offline template must not pass."""
        snap = {"components": [], "pins": [], "nets": [], "hashes": {}, "project": {}}
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            script = _mock_provider_script(tmp / "fallback.py", "fallback")
            log: list[dict] = []
            plan_fn = matrix.make_provider_plan_fn(_command_provider(script), tmp / "work-fallback", log)
            with self.assertRaises(errors.EirError) as ctx:
                plan_fn(snap, "req", round_no=1, changeset_id="CS-1")
            self.assertEqual(ctx.exception.code, "E_PROVIDER_FALLBACK")
            self.assertEqual(log[0]["exitCode"], 0)  # exit 0 alone is not enough
            self.assertIn("falling back to builtin offline template", ctx.exception.detail["stderrTail"])
            # the guard is model-only: a reference-kind provider with the same output still passes
            ref = _command_provider(script, id="ref-cmd", kind="reference")
            log_ref: list[dict] = []
            plan_ref = matrix.make_provider_plan_fn(ref, tmp / "work-ref", log_ref)
            doc = plan_ref(snap, "req", round_no=1, changeset_id="CS-1")
            self.assertEqual(doc["changesetId"], "CS-1")


def _fake_snapshot() -> dict:
    try:
        from test_changeset import make_snapshot
    except ImportError:  # pragma: no cover
        from tests.test_changeset import make_snapshot

    return make_snapshot()


def _fake_runner_factory(state: str = "PASSED", rounds: int = 2, code: str | None = None, call_plan: bool = True):
    invocations: list[dict] = []

    def runner(project, request, *, blocks=None, suite=None, max_iters=5, plan_fn=None, exe=None, out_dir=None, backup_root=None, **_kwargs):
        invocations.append({"project": project, "request": request, "blocks": blocks, "suite": suite, "max_iters": max_iters, "out_dir": out_dir})
        if call_plan and plan_fn is not None:
            plan_fn(
                _fake_snapshot(),
                request,
                diagnosis=None,
                round_no=1,
                changeset_id="CS-FAKE-R1",
            )
        if out_dir:
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            (Path(out_dir) / "trajectory.json").write_text('{"schema":"trajectory/v1","rounds":[]}\n', encoding="utf-8")
        ok = state == "PASSED"
        return {
            "ok": ok,
            "state": state,
            "code": code,
            "rounds": rounds,
            "exitCode": 0 if ok else 1,
            "trajectory": {
                "rounds": [
                    {
                        "round": 1,
                        "changesetId": "CS-FAKE-R1",
                        "outcome": {"state": "ROLLED_BACK" if rounds > 1 else "COMMITTED", "errorCode": "E_POSTCONDITION_FAILED" if rounds > 1 else None},
                        "failedAssertions": [{"require": "current_limit"}] if rounds > 1 else [],
                    }
                ]
            },
        }

    return runner, invocations


class RunMatrixTest(unittest.TestCase):
    def _setup(self, tmp: Path):
        _write_case_manifest(tmp)
        script = _mock_provider_script(tmp / "provider.py", "ok")
        providers_yaml = textwrap.dedent(
            """\
            version: 1
            providers:
              - id: offline-template
                name: "Delta offline template planner"
                version: "1.0.0"
                kind: reference
                type: builtin-template
              - id: mock-cmd
                name: "Mock provider"
                version: "mock-1.0"
                kind: model
                type: command
                command: [%s, %s]
            """
            % (json.dumps(sys.executable), json.dumps(str(script)))
        )
        providers = _write_providers(tmp / "providers.yaml", providers_yaml)
        return providers

    def test_run_matrix_records_cells_and_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            providers = self._setup(tmp)
            original_raw = snapshot.raw_hash(tmp / "cases" / "board")
            runner, invocations = _fake_runner_factory()
            out_dir = tmp / "out"
            report = matrix.run_matrix(
                tmp / "cases",
                providers,
                out_dir=out_dir,
                record=True,
                loop_runner=runner,
                min_providers=2,
            )
            self.assertEqual(report["schema"], "matrix/v1")
            self.assertTrue(report["ok"], report)
            self.assertEqual(report["state"], "PASS")
            self.assertEqual(report["summary"]["total"], 2)
            self.assertEqual(report["summary"]["passed"], 2)
            self.assertEqual(sorted(report["summary"]["providersPassedAllCases"]), ["mock-cmd", "offline-template"])
            self.assertTrue(report["summary"]["baselineMet"])
            self.assertFalse(report["summary"]["bonusMet"])
            self.assertTrue(report["recorded"])
            # each cell ran on an isolated copy
            self.assertEqual(len(invocations), 2)
            self.assertTrue(all("eir-matrix-" in inv["project"] for inv in invocations))
            self.assertFalse(any(Path(inv["project"]) == tmp / "cases" / "board" for inv in invocations))
            self.assertEqual(snapshot.raw_hash(tmp / "cases" / "board"), original_raw)
            # logs + reports
            for name in ("matrix.json", "matrix.md", "matrix.html"):
                self.assertTrue((out_dir / name).is_file(), name)
            cells = {c["provider"]: c for c in report["cells"]}
            for pid in ("offline-template", "mock-cmd"):
                cell = cells[pid]
                self.assertTrue(cell["passed"])
                self.assertEqual(cell["state"], "PASSED")
                self.assertEqual(cell["rounds"], 2)
                self.assertEqual(cell["exitCode"], 0)
                self.assertGreaterEqual(cell["durationMs"], 0)
                self.assertEqual(cell["log"], f"logs/T1-mock/{pid}.log")
                log_path = out_dir / cell["log"]
                self.assertTrue(log_path.is_file())
                self.assertTrue((out_dir / "logs" / "T1-mock" / f"{pid}.json").is_file())
                text = log_path.read_text(encoding="utf-8")
                self.assertIn(f"version={cell['providerVersion']}", text)
                self.assertIn("exitCode: 0", text)
                self.assertIn("durationMs:", text)
                self.assertIn("passed: True", text)
                self.assertIn("provider call round 1", text)
                self.assertEqual(len(cell["providerCalls"]), 1)
                self.assertTrue((out_dir / "cells" / "T1-mock" / pid / "trajectory.json").is_file())
            self.assertEqual(report["cells"][1]["providerCalls"][0]["exitCode"], 0)
            md = (out_dir / "matrix.md").read_text(encoding="utf-8")
            self.assertIn("mock-cmd", md)
            self.assertIn("M1 底线", md)

    def test_expectation_mismatch_fails_cell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            providers = self._setup(tmp)
            runner, _ = _fake_runner_factory(state="NOT_CONVERGED", rounds=3, code="E_MAX_ITERS")
            report = matrix.run_matrix(tmp / "cases", providers, loop_runner=runner, only_providers=["offline-template"], min_providers=1)
            cell = report["cells"][0]
            self.assertFalse(cell["passed"])
            self.assertFalse(report["ok"])
            self.assertEqual(report["state"], "FAIL")
            failed_checks = [c["name"] for c in cell["judgement"]["checks"] if not c["ok"]]
            self.assertIn("state", failed_checks)
            self.assertIn("ok", failed_checks)
            self.assertNotIn("minRounds", failed_checks)  # rounds=3 satisfies minRounds=2
            # a minRounds-only mismatch is also caught
            judged = matrix._judge_cell({"state": "PASSED", "minRounds": 3}, {"state": "PASSED", "ok": True, "rounds": 2, "code": None})
            self.assertFalse(judged["passed"])
            self.assertEqual([c["name"] for c in judged["checks"] if not c["ok"]], ["minRounds"])
            judged_ok = matrix._judge_cell({"state": "NOT_CONVERGED", "code": "E_MAX_ITERS", "minRounds": 2}, {"state": "NOT_CONVERGED", "ok": False, "rounds": 3, "code": "E_MAX_ITERS"})
            self.assertTrue(judged_ok["passed"])

    def test_bom_delta_expectation_judges_applied_diff(self) -> None:
        committed = {
            "state": "PASSED",
            "ok": True,
            "rounds": 1,
            "code": None,
            "trajectory": {
                "rounds": [
                    {
                        "round": 1,
                        "outcome": {
                            "state": "COMMITTED",
                            "transaction": {"diff": {"components": {"added": ["LED2", "R10"], "removed": [], "changed": []}}},
                        },
                    }
                ]
            },
        }
        judged = matrix._judge_cell({"state": "PASSED", "bomDelta": {"add": 2, "remove": 0, "replace": 0}}, committed)
        self.assertTrue(judged["passed"], judged)
        # a no-op changeset (nothing actually applied) cannot satisfy the expectation
        noop = {
            "state": "PASSED",
            "ok": True,
            "rounds": 1,
            "code": None,
            "trajectory": {
                "rounds": [
                    {
                        "round": 1,
                        "outcome": {
                            "state": "COMMITTED",
                            "transaction": {"diff": {"components": {"added": [], "removed": [], "changed": []}}},
                        },
                    }
                ]
            },
        }
        judged_noop = matrix._judge_cell({"state": "PASSED", "bomDelta": {"add": 2, "remove": 0, "replace": 0}}, noop)
        self.assertFalse(judged_noop["passed"])
        self.assertEqual([c["name"] for c in judged_noop["checks"] if not c["ok"]], ["bomDelta"])
        # replace counts only device/symbol/footprint swaps, not value tweaks
        replaced = {
            "state": "PASSED",
            "ok": True,
            "rounds": 1,
            "code": None,
            "trajectory": {
                "rounds": [
                    {
                        "round": 1,
                        "outcome": {
                            "state": "COMMITTED",
                            "transaction": {
                                "diff": {
                                    "components": {
                                        "added": [],
                                        "removed": [],
                                        "changed": [{"ref": "U1", "fields": ["device"]}, {"ref": "R1", "fields": ["value"]}],
                                    }
                                }
                            },
                        },
                    }
                ]
            },
        }
        judged_rep = matrix._judge_cell({"state": "PASSED", "bomDelta": {"add": 0, "remove": 0, "replace": 1}}, replaced)
        self.assertTrue(judged_rep["passed"], judged_rep)

    def test_bom_delta_manifest_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            _write_case_manifest(root)
            manifest = root / "cases" / "matrix.yaml"
            manifest.write_text(
                "version: 1\ncases:\n  - {id: A, request: x, project: board, expect: {state: PASSED, bomDelta: {add: -1}}}\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                matrix.load_matrix_cases(manifest)
            manifest.write_text(
                "version: 1\ncases:\n  - {id: A, request: x, project: board, expect: {state: PASSED, bomDelta: {}}}\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                matrix.load_matrix_cases(manifest)
            manifest.write_text(
                "version: 1\ncases:\n  - {id: A, request: x, project: board, expect: {state: PASSED, bomDelta: {add: 2}}}\n",
                encoding="utf-8",
            )
            doc = matrix.load_matrix_cases(manifest)
            self.assertEqual(doc["cases"][0]["expect"], {"state": "PASSED", "bomDelta": {"add": 2}})

    def test_baseline_requirement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            providers = self._setup(tmp)
            runner, _ = _fake_runner_factory()
            report = matrix.run_matrix(
                tmp / "cases", providers, loop_runner=runner, only_providers=["offline-template"], min_providers=2
            )
            self.assertTrue(report["ok"])
            self.assertFalse(report["summary"]["baselineMet"])
            report = matrix.run_matrix(
                tmp / "cases", providers, loop_runner=runner, only_providers=["offline-template"], min_providers=2, require_baseline=True
            )
            self.assertFalse(report["ok"])
            self.assertEqual(report["state"], "FAIL")
            self.assertFalse(report["recorded"])
            self.assertIsNone(report["outDir"])

    def test_runner_exception_becomes_error_cell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            providers = self._setup(tmp)

            def boom(**kwargs):
                raise RuntimeError("loop crashed")

            report = matrix.run_matrix(tmp / "cases", providers, loop_runner=boom, min_providers=1)
            self.assertEqual(len(report["cells"]), 2)
            for cell in report["cells"]:
                self.assertEqual(cell["state"], "ERROR")
                self.assertFalse(cell["passed"])
                self.assertIn("loop crashed", cell["runnerError"])
            self.assertFalse(report["ok"])

    def test_filters_and_unknown_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            providers = self._setup(tmp)
            runner, _ = _fake_runner_factory()
            with self.assertRaises(errors.EirError) as ctx:
                matrix.run_matrix(tmp / "cases", providers, loop_runner=runner, only_cases=["nope"])
            self.assertEqual(ctx.exception.code, errors.E_INVALID_INPUT)
            with self.assertRaises(errors.EirError):
                matrix.run_matrix(tmp / "cases", providers, loop_runner=runner, only_providers=["nope"])
            report = matrix.run_matrix(tmp / "cases", providers, loop_runner=runner, only_providers=["mock-cmd"])
            self.assertEqual([c["provider"] for c in report["cells"]], ["mock-cmd"])
            self.assertEqual(report["filters"]["providers"], ["mock-cmd"])

    def test_missing_manifests_are_invalid_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            with self.assertRaises(errors.EirError) as ctx:
                matrix.run_matrix(tmp / "missing-cases", tmp / "missing.yaml")
            self.assertEqual(ctx.exception.exit_code, errors.EXIT_INVALID_INPUT)


class MatrixCliTest(unittest.TestCase):
    def test_git_state_reports_commit_and_dirty_flag(self) -> None:
        commit, dirty = matrix._git_state(ROOT)
        self.assertRegex(commit or "", r"^[0-9a-f]{40}$")
        self.assertIsInstance(dirty, bool)

    def test_cli_error_on_unknown_case_without_client(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["matrix", "--cases", str(ROOT / "cases"), "--providers", str(ROOT / "providers.yaml"), "--case", "nope"])
        self.assertEqual(code, errors.EXIT_INVALID_INPUT)
        self.assertEqual(json.loads(buf.getvalue())["error"]["code"], errors.E_INVALID_INPUT)

    def test_cli_ok_and_failure_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            out_dir = Path(tmp_name) / "out"
            fake = {"schema": "matrix/v1", "ok": True, "state": "PASS", "summary": {"total": 1, "passed": 1}, "cells": []}
            buf = io.StringIO()
            with mock.patch.object(cli.matrix_mod, "run_matrix", return_value=dict(fake)) as mocked:
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["matrix", "--cases", "c", "--providers", "p", "--out", str(out_dir), "--record", "--min-providers", "3", "--require-baseline"])
            self.assertEqual(code, errors.EXIT_OK)
            kwargs = mocked.call_args.kwargs
            self.assertEqual(kwargs["out_dir"], str(out_dir))
            self.assertTrue(kwargs["record"])
            self.assertEqual(kwargs["min_providers"], 3)
            self.assertTrue(kwargs["require_baseline"])
            self.assertTrue(json.loads(buf.getvalue())["ok"])

            fake["ok"] = False
            fake["state"] = "FAIL"
            buf = io.StringIO()
            with mock.patch.object(cli.matrix_mod, "run_matrix", return_value=dict(fake)):
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["matrix"])
            self.assertEqual(code, errors.EXIT_FAIL)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["matrix", "--cases", "definitely-missing", "--providers", "definitely-missing.yaml"])
            self.assertEqual(code, errors.EXIT_INVALID_INPUT)


if __name__ == "__main__":
    unittest.main()
