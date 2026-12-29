"""Unit tests for eir.llm_provider (M4 command-provider adapter)."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eir import llm_provider as llm


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _env_without_eir(**extra: str) -> dict[str, str]:
    """Ambient env minus any EIR_* vars: tests must not depend on the developer's shell."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("EIR_")}
    env.update(extra)
    return env


def _min_snapshot() -> dict:
    return {
        "schema": "snapshot/v1",
        "hashes": {
            "raw": "sha256:raw", "semantic": "sha256:sem",
            "intent": "sha256:int", "protected": "sha256:pro",
        },
        "components": [],
        "nets": [],
        "blocks": {"schema": "blocks/v1", "blocks": []},
    }


class LoadJsonTest(unittest.TestCase):
    def test_dict(self):
        p = _write(Path(tempfile.mkdtemp()) / "d.json", '{"a": 1}')
        self.assertEqual(llm._load_json(str(p), "d"), {"a": 1})

    def test_null_returns_none(self):
        p = _write(Path(tempfile.mkdtemp()) / "d.json", "null")
        self.assertIsNone(llm._load_json(str(p), "d"))

    def test_missing_file_raises(self):
        with self.assertRaises(SystemExit):
            llm._load_json(str(Path(tempfile.mkdtemp()) / "nope.json"), "d")

    def test_invalid_json_raises(self):
        p = _write(Path(tempfile.mkdtemp()) / "d.json", "{not json")
        with self.assertRaises(SystemExit):
            llm._load_json(str(p), "d")


class ProviderConfigTest(unittest.TestCase):
    def test_defaults(self):
        with mock.patch.dict(os.environ, _env_without_eir(), clear=True):
            cfg = llm._provider_config("deepseek")
        self.assertEqual(cfg["base_url"], "https://api.deepseek.com/v1")
        self.assertIsNone(cfg["api_key"])
        self.assertEqual(cfg["model"], "deepseek-chat")

    def test_env_override(self):
        with mock.patch.dict(os.environ, _env_without_eir(EIR_GLM_API_KEY="k", EIR_GLM_BASE_URL="http://x"), clear=True):
            cfg = llm._provider_config("glm")
            self.assertEqual(cfg["api_key"], "k")
            self.assertEqual(cfg["base_url"], "http://x")

    def test_moonshot_defaults(self):
        with mock.patch.dict(os.environ, _env_without_eir(), clear=True):
            cfg = llm._provider_config("moonshot")
        self.assertEqual(cfg["base_url"], "https://api.moonshot.cn/v1")
        self.assertIsNone(cfg["api_key"])
        self.assertEqual(cfg["model"], "kimi-k3.1-pro")

    def test_moonshot_env_override(self):
        with mock.patch.dict(
            os.environ,
            _env_without_eir(EIR_MOONSHOT_API_KEY="k", EIR_MOONSHOT_BASE_URL="http://x"),
            clear=True,
        ):
            cfg = llm._provider_config("moonshot")
        self.assertEqual(cfg["api_key"], "k")
        self.assertEqual(cfg["base_url"], "http://x")

    def test_generic_requires_env(self):
        with mock.patch.dict(os.environ, _env_without_eir(), clear=True):
            cfg = llm._provider_config("generic")
        self.assertIsNone(cfg["base_url"])
        self.assertIsNone(cfg["api_key"])
        self.assertIsNone(cfg["model"])


class ExtractJsonTest(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(llm._extract_json('{"a": 1}'), {"a": 1})

    def test_markdown_fence(self):
        text = "ok ```json\n{\"a\": 1}\n``` done"
        self.assertEqual(llm._extract_json(text), {"a": 1})

    def test_no_object_raises(self):
        with self.assertRaises(RuntimeError):
            llm._extract_json("no json here")

    def test_malformed_raises(self):
        with self.assertRaises(RuntimeError):
            llm._extract_json("{bad}")


class PostOpenaiTest(unittest.TestCase):
    def test_sends_max_tokens_for_reasoning_models(self):
        captured: dict = {}

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode("utf-8")

        def fake_urlopen(req, timeout=None):
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            return _Resp()

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            out = llm._post_openai("http://x/v1", "k", "m", "s", "u")
        self.assertEqual(out, "ok")
        self.assertEqual(captured["payload"].get("max_tokens"), llm._DEFAULT_MAX_TOKENS)

    def test_max_tokens_env_override(self):
        captured: dict = {}

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode("utf-8")

        def fake_urlopen(req, timeout=None):
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            return _Resp()

        with mock.patch.dict(os.environ, {"EIR_LLM_MAX_TOKENS": "8192"}):
            with mock.patch("urllib.request.urlopen", fake_urlopen):
                llm._post_openai("http://x/v1", "k", "m", "s", "u")
        self.assertEqual(captured["payload"].get("max_tokens"), 8192)

    def test_temperature_override(self):
        captured: dict = {}

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode("utf-8")

        def fake_urlopen(req, timeout=None):
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            return _Resp()

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            llm._post_openai("http://x/v1", "k", "m", "s", "u", temperature=1.0)
        self.assertEqual(captured["payload"].get("temperature"), 1.0)

    def test_timeout_env_override_and_fallback(self):
        timeouts: list[float] = []

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode("utf-8")

        def fake_urlopen(req, timeout=None):
            timeouts.append(timeout)
            return _Resp()

        with mock.patch.dict(os.environ, _env_without_eir(), clear=True):
            with mock.patch("urllib.request.urlopen", fake_urlopen):
                llm._post_openai("http://x/v1", "k", "m", "s", "u")
        with mock.patch.dict(os.environ, _env_without_eir(EIR_LLM_TIMEOUT_SEC="300"), clear=True):
            with mock.patch("urllib.request.urlopen", fake_urlopen):
                llm._post_openai("http://x/v1", "k", "m", "s", "u")
        with mock.patch.dict(os.environ, _env_without_eir(EIR_LLM_TIMEOUT_SEC="invalid"), clear=True):
            with mock.patch("urllib.request.urlopen", fake_urlopen):
                llm._post_openai("http://x/v1", "k", "m", "s", "u")
        self.assertEqual(timeouts, [120.0, 300.0, 120.0])

    def test_retries_with_doubled_budget_on_length(self):
        calls: list = []

        class _Resp:
            def __init__(self, payload):
                self._payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps(self._payload).encode("utf-8")

        def fake_urlopen(req, timeout=None):
            payload = json.loads(req.data.decode("utf-8"))
            calls.append(payload.get("max_tokens"))
            if len(calls) == 1:
                return _Resp({"choices": [{"message": {"content": ""}, "finish_reason": "length"}]})
            return _Resp({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            out = llm._post_openai("http://x/v1", "k", "m", "s", "u")
        self.assertEqual(out, "ok")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1], calls[0] * 2)


class BuildPromptTest(unittest.TestCase):
    def test_includes_context(self):
        snap = _min_snapshot()
        prompt = llm._build_user_prompt(snap, "加指示灯", None, 1)
        self.assertIn("加指示灯", prompt)
        self.assertIn("changeset/v1", prompt)
        self.assertIn('"round": 1', prompt)

    def test_includes_diagnosis_when_present(self):
        snap = _min_snapshot()
        prompt = llm._build_user_prompt(snap, "r", {"code": "X"}, 2)
        self.assertIn("diagnosis", prompt)
        self.assertIn("X", prompt)

    def test_prompt_describes_block_updates_shape(self):
        snap = _min_snapshot()
        prompt = llm._build_user_prompt(snap, "r", None, 1)
        self.assertIn("blockUpdates", prompt)
        self.assertIn("addMembers", prompt)

    def test_prompt_lists_available_library_parts(self):
        snap = _min_snapshot()
        snap["components"] = [
            {"ref": "LED1", "manufacturerPart": "KT-0603R", "value": None, "lcscPartName": "0603 红灯 高亮"}
        ]
        prompt = llm._build_user_prompt(snap, "r", None, 1)
        self.assertIn("available_parts", prompt)
        self.assertIn("KT-0603R", prompt)


class NormalizeModelDocTest(unittest.TestCase):
    """Deterministic protocol-field completion for real-model output."""

    def _snap(self):
        snap = _min_snapshot()
        snap["project"] = {"projectId": "proj-1"}
        return snap

    def test_fills_baseline_hashes_verbatim(self):
        doc = llm._normalize_model_doc(
            {"operations": [{"op": "remove_component", "ref": "R1"}]},
            self._snap(), "req", 1, "CS-1",
        )
        self.assertEqual(doc["baseline"]["projectId"], "proj-1")
        self.assertEqual(doc["baseline"]["raw"], "sha256:raw")
        self.assertEqual(doc["baseline"]["semantic"], "sha256:sem")

    def test_renumbers_seq(self):
        doc = llm._normalize_model_doc(
            {"operations": [{"op": "remove_component", "ref": "R1"}, {"op": "remove_component", "ref": "R2"}]},
            self._snap(), "req", 1, "CS-1",
        )
        self.assertEqual([op["seq"] for op in doc["operations"]], [1, 2])

    def test_injects_hashes_match_precondition_first(self):
        doc = llm._normalize_model_doc(
            {"operations": [{"op": "remove_component", "ref": "R1"}],
             "preconditions": [{"type": "editor_active", "kind": "schematic"}]},
            self._snap(), "req", 1, "CS-1",
        )
        types = [c["type"] for c in doc["preconditions"]]
        self.assertEqual(types[0], "hashes_match")
        self.assertIn("editor_active", types)

    def test_sets_identity_fields(self):
        doc = llm._normalize_model_doc(
            {"operations": [{"op": "remove_component", "ref": "R1"}]},
            self._snap(), "req", 3, "CS-9",
        )
        self.assertEqual(doc["schema"], "changeset/v1")
        self.assertEqual(doc["round"], 3)
        self.assertEqual(doc["changesetId"], "CS-9")
        self.assertEqual(doc["request"], "req")

    def test_overrides_bogus_model_baseline(self):
        # Even if the model writes a wrong baseline, it is replaced by the snapshot truth.
        doc = llm._normalize_model_doc(
            {"baseline": {"projectId": "x", "raw": "sha256:WRONG"},
             "operations": [{"op": "remove_component", "ref": "R1"}]},
            self._snap(), "req", 1, "CS-1",
        )
        self.assertEqual(doc["baseline"]["raw"], "sha256:raw")

    def test_enforce_postconditions_injects_intent_regression_and_protected(self):
        # Default False leaves postconditions empty
        plain = llm._normalize_model_doc(
            {
                "operations": [{"op": "remove_component", "ref": "R1"}],
                "protectedObjects": [{"kind": "footprint", "ref": "J1"}],
                "postconditions": [],
            },
            self._snap(), "req", 1, "CS-1",
        )
        self.assertEqual(plain["postconditions"], [])

        # True injects intent_pass, regression_pass, protected_unchanged deterministically
        enforced = llm._normalize_model_doc(
            {
                "operations": [{"op": "remove_component", "ref": "R1"}],
                "protectedObjects": [{"kind": "footprint", "ref": "J1"}],
                "postconditions": [],
            },
            self._snap(), "req", 1, "CS-1",
            enforce_postconditions=True,
        )
        types = [p["type"] for p in enforced["postconditions"]]
        self.assertEqual(types, ["intent_pass", "regression_pass", "protected_unchanged"])

        # No protectedObjects -> omits protected_unchanged; preserves existing entries without dupes
        no_prot = llm._normalize_model_doc(
            {
                "operations": [{"op": "remove_component", "ref": "R1"}],
                "protectedObjects": [],
                "postconditions": [{"type": "intent_pass"}],
            },
            self._snap(), "req", 1, "CS-1",
            enforce_postconditions=True,
        )
        self.assertEqual([p["type"] for p in no_prot["postconditions"]], ["intent_pass", "regression_pass"])


class MainTest(unittest.TestCase):
    """Focus on the adapter's arg parsing + dispatch; planner itself is tested elsewhere."""

    def _run(self, provider, tmp, extra_env=None):
        snap = _write(tmp / "snap.json", json.dumps(_min_snapshot()))
        req = _write(tmp / "req.txt", "在 3V3 上加一个电源指示灯。")
        diag = _write(tmp / "diag.json", "null")
        out = tmp / "out.json"
        argv = [
            "--provider", provider,
            "--snapshot", str(snap),
            "--request-file", str(req),
            "--diagnosis", str(diag),
            "--round", "1",
            "--changeset-id", "CS-T",
            "--out", str(out),
        ]
        env = _env_without_eir(**(extra_env or {}))
        with mock.patch.dict(os.environ, env, clear=True):
            code = llm.main(argv)
        return code, out

    def test_builtin_writes_changeset(self):
        tmp = Path(tempfile.mkdtemp())
        doc = {"schema": "changeset/v1", "changesetId": "CS-T", "round": 1, "operations": []}
        with mock.patch.object(llm.planner, "plan_changeset", return_value=doc) as fake:
            code, out = self._run("builtin", tmp)
        self.assertEqual(code, 0)
        self.assertTrue(fake.called)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["changesetId"], "CS-T")

    def test_builtin_passes_round_and_id(self):
        tmp = Path(tempfile.mkdtemp())
        doc = {"schema": "changeset/v1", "changesetId": "CS-T", "round": 1, "operations": []}
        with mock.patch.object(llm.planner, "plan_changeset", return_value=doc) as fake:
            self._run("builtin", tmp)
        _snap, _req, kw = fake.call_args.args[0], fake.call_args.args[1], fake.call_args.kwargs
        self.assertEqual(kw["round_no"], 1)
        self.assertEqual(kw["changeset_id"], "CS-T")
        self.assertIsNone(kw["diagnosis"])

    def test_real_provider_without_key_falls_back(self):
        tmp = Path(tempfile.mkdtemp())
        doc = {"schema": "changeset/v1", "changesetId": "CS-T", "round": 1, "operations": []}
        with mock.patch.object(llm.planner, "plan_changeset", return_value=doc) as fake:
            code, out = self._run("deepseek", tmp)
        self.assertEqual(code, 0)
        self.assertTrue(fake.called)  # fell back to builtin, not a model call
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["changesetId"], "CS-T")

    def test_real_provider_with_key_calls_endpoint(self):
        tmp = Path(tempfile.mkdtemp())
        snap = _min_snapshot()
        valid = {
            "schema": "changeset/v1",
            "changesetId": "CS-T",
            "round": 1,
            "request": "r",
            "baseline": {
                "projectId": "p",
                "raw": snap["hashes"]["raw"],
                "semantic": snap["hashes"]["semantic"],
                "intent": snap["hashes"]["intent"],
                "protected": snap["hashes"]["protected"],
            },
            "preconditions": [],
            "operations": [{"seq": 1, "op": "set_property", "ref": "R1", "properties": {"Value": "2kΩ"}}],
            "protectedObjects": [],
            "blockUpdates": [],
            "postconditions": [],
        }
        with mock.patch.object(llm, "_plan_real", return_value=valid) as fake:
            code, out = self._run("deepseek", tmp, {"EIR_DEEPSEEK_API_KEY": "k"})
        self.assertEqual(code, 0)
        self.assertTrue(fake.called)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["changesetId"], "CS-T")

    def test_moonshot_provider_with_key_calls_endpoint(self):
        tmp = Path(tempfile.mkdtemp())
        snap = _min_snapshot()
        valid = {
            "schema": "changeset/v1",
            "changesetId": "CS-T",
            "round": 1,
            "request": "r",
            "baseline": {
                "projectId": "p",
                "raw": snap["hashes"]["raw"],
                "semantic": snap["hashes"]["semantic"],
                "intent": snap["hashes"]["intent"],
                "protected": snap["hashes"]["protected"],
            },
            "preconditions": [],
            "operations": [{"seq": 1, "op": "set_property", "ref": "R1", "properties": {"Value": "2kΩ"}}],
            "protectedObjects": [],
            "blockUpdates": [],
            "postconditions": [],
        }
        with mock.patch.object(llm, "_post_openai", return_value=json.dumps(valid)) as fake:
            code, out = self._run("moonshot", tmp, {"EIR_MOONSHOT_API_KEY": "k"})
        self.assertEqual(code, 0)
        fake.assert_called_once()
        self.assertEqual(fake.call_args.args[0], "https://api.moonshot.cn/v1")
        self.assertEqual(fake.call_args.args[1], "k")
        self.assertEqual(fake.call_args.args[2], "kimi-k3.1-pro")
        self.assertEqual(fake.call_args.kwargs["temperature"], 1.0)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["changesetId"], "CS-T")


class AllowRejectAndNoFallbackTest(unittest.TestCase):
    def _run_args(self, provider, tmp, extra_args=None, extra_env=None):
        snap = _write(tmp / "snap.json", json.dumps(_min_snapshot()))
        req = _write(tmp / "req.txt", "把R1改小一点。")
        diag = _write(tmp / "diag.json", "null")
        out = tmp / "out.json"
        argv = [
            "--provider", provider,
            "--snapshot", str(snap),
            "--request-file", str(req),
            "--diagnosis", str(diag),
            "--round", "1",
            "--changeset-id", "CS-T",
            "--out", str(out),
        ] + list(extra_args or [])
        env = _env_without_eir(**(extra_env or {}))
        import contextlib
        import io

        err_buf = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(err_buf):
            code = llm.main(argv)
        return code, out, err_buf.getvalue()

    def test_prompt_unchanged_without_allow_reject(self):
        snap = _min_snapshot()
        prompt = llm._build_user_prompt(snap, "加指示灯", None, 1)
        self.assertNotIn("plan-rejection/v1", prompt)
        prompt_default = llm._build_user_prompt(snap, "加指示灯", None, 1, allow_reject=False)
        self.assertEqual(prompt, prompt_default)

    def test_prompt_includes_rejection_schema_when_allow_reject(self):
        snap = _min_snapshot()
        prompt = llm._build_user_prompt(snap, "把R1改小一点。", None, 1, allow_reject=True)
        self.assertIn("plan-rejection/v1", prompt)
        self.assertIn("E_ORPHAN_COMPONENT", prompt)
        self.assertIn("requiresClarification", prompt)

    def test_allow_reject_returns_exit_3_and_writes_no_changeset(self):
        tmp = Path(tempfile.mkdtemp())
        rejection = {
            "schema": "plan-rejection/v1",
            "decision": "reject",
            "code": "E_NOT_SUPPORTED",
            "requiresClarification": True,
            "reason": "Target resistance value and unit are unspecified.",
            "questions": ["请问目标阻值和单位是什么？"],
        }
        with mock.patch.object(llm, "_plan_real", return_value=rejection) as fake:
            code, out, stderr = self._run_args(
                "deepseek", tmp,
                extra_args=["--allow-reject"],
                extra_env={"EIR_DEEPSEEK_API_KEY": "k"},
            )
        self.assertEqual(code, 3)
        self.assertFalse(out.exists())
        self.assertEqual(fake.call_count, 1)
        payload = json.loads(stderr)
        err = payload["error"]
        self.assertEqual(err["code"], "E_NOT_SUPPORTED")
        self.assertEqual(err["detail"]["decision"], "reject")
        self.assertTrue(err["detail"]["requiresClarification"])
        self.assertEqual(err["detail"]["questions"], ["请问目标阻值和单位是什么？"])

    def test_allow_reject_retries_on_malformed_rejection(self):
        tmp = Path(tempfile.mkdtemp())
        bad_rejection = {
            "schema": "plan-rejection/v1",
            "decision": "reject",
            "code": "E_NOT_SUPPORTED",
            "requiresClarification": True,
            "reason": "Ambiguous request.",
            "questions": [],
        }
        good_rejection = {
            "schema": "plan-rejection/v1",
            "decision": "reject",
            "code": "E_NOT_SUPPORTED",
            "requiresClarification": True,
            "reason": "Ambiguous request.",
            "questions": ["请指定具体阻值（如 2kΩ）。"],
        }
        with mock.patch.object(llm, "_plan_real", side_effect=[bad_rejection, good_rejection]) as fake:
            code, out, stderr = self._run_args(
                "deepseek", tmp,
                extra_args=["--allow-reject"],
                extra_env={"EIR_DEEPSEEK_API_KEY": "k"},
            )
        self.assertEqual(code, 3)
        self.assertFalse(out.exists())
        self.assertEqual(fake.call_count, 2)
        payload = json.loads(stderr)
        self.assertEqual(payload["error"]["detail"]["questions"], ["请指定具体阻值（如 2kΩ）。"])

    def test_allow_reject_still_accepts_valid_changeset(self):
        tmp = Path(tempfile.mkdtemp())
        snap = _min_snapshot()
        valid = {
            "schema": "changeset/v1",
            "changesetId": "CS-T",
            "round": 1,
            "request": "r",
            "baseline": {
                "projectId": "p",
                "raw": snap["hashes"]["raw"],
                "semantic": snap["hashes"]["semantic"],
                "intent": snap["hashes"]["intent"],
                "protected": snap["hashes"]["protected"],
            },
            "preconditions": [],
            "operations": [{"seq": 1, "op": "set_property", "ref": "R1", "properties": {"Value": "2kΩ"}}],
            "protectedObjects": [],
            "blockUpdates": [],
            "postconditions": [],
        }
        with mock.patch.object(llm, "_plan_real", return_value=valid) as fake:
            code, out, _stderr = self._run_args(
                "deepseek", tmp,
                extra_args=["--allow-reject"],
                extra_env={"EIR_DEEPSEEK_API_KEY": "k"},
            )
        self.assertEqual(code, 0)
        self.assertTrue(out.is_file())
        self.assertEqual(fake.call_count, 1)

    def test_no_fallback_without_key_exits_1(self):
        tmp = Path(tempfile.mkdtemp())
        with mock.patch.object(llm.planner, "plan_changeset") as fake:
            code, out, stderr = self._run_args("deepseek", tmp, extra_args=["--no-fallback"])
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())
        self.assertFalse(fake.called)
        self.assertIn("no-fallback", stderr)


if __name__ == "__main__":
    unittest.main()
