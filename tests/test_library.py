"""Unit tests for real library preflight (E2 / E_UNRESOLVABLE) with a fake CLI."""
from __future__ import annotations

import unittest

from eir import errors, library
from eir.adapter import AdapterError


class FakeCLI:
    def __init__(self, payload=None, *, raises: Exception | None = None):
        self.payload = payload
        self.raises = raises
        self.calls: list[dict] = []

    def invoke(self, session_id, code, *, timeout_ms=60_000):
        self.calls.append({"session_id": session_id, "code": code, "timeout_ms": timeout_ms})
        if self.raises is not None:
            raise self.raises
        return self.payload


def _changeset(ops: list[dict]) -> dict:
    return {"schema": "changeset/v1", "changesetId": "CS-LIB", "round": 1, "operations": ops}


class CollectTargetsTest(unittest.TestCase):
    def test_collects_only_ensure_and_replace_and_dedupes(self) -> None:
        doc = _changeset(
            [
                {"seq": 1, "op": "ensure_component", "ref": "R10", "name": "0603WAF1001T5E"},
                {"seq": 2, "op": "ensure_component", "ref": "LED2", "name": "KT-0603R", "libraryUuid": "lib-x"},
                {"seq": 3, "op": "replace_component", "ref": "U1", "name": "0603WAF1001T5E"},
                {"seq": 4, "op": "remove_component", "ref": "Q1"},
                {"seq": 5, "op": "ensure_connection", "from": "LED2.1", "net": "3V3"},
                {"seq": 6, "op": "ensure_component", "ref": "X1", "device": "a" * 32},
            ]
        )
        targets = library.collect_library_targets(doc, {"libraryUuid": "scope-lib"})
        self.assertEqual(len(targets), 3)
        self.assertEqual(targets[0]["name"], "0603WAF1001T5E")
        self.assertEqual(targets[0]["libraryUuid"], "scope-lib")
        self.assertEqual(targets[1]["libraryUuid"], "lib-x")
        self.assertEqual(targets[2]["device"], "a" * 32)
        # replace with the same name+library is deduplicated
        self.assertEqual([t["seq"] for t in targets], [1, 2, 6])


class PreflightTest(unittest.TestCase):
    def _resolved(self, **overrides):
        item = {
            "target": {"op": "ensure_component", "seq": 1, "ref": "R10", "name": "0603WAF1001T5E", "device": None, "libraryUuid": "lib"},
            "libraryUuid": "lib",
            "resolved": True,
            "match": {"name": "0603WAF1001T5E", "supplierPart": "C21190"},
            "candidates": [],
            "fallbackKeyword": None,
            "error": None,
        }
        item.update(overrides)
        return item

    def test_preflight_success(self) -> None:
        cli = FakeCLI({"ok": True, "results": [self._resolved()]})
        doc = _changeset([{"seq": 1, "op": "ensure_component", "ref": "R10", "name": "0603WAF1001T5E"}])
        outcome = library.preflight_changeset(cli, "sid", doc, {"libraryUuid": "lib"})
        self.assertEqual(len(outcome["checked"]), 1)
        self.assertEqual(outcome["unresolved"], [])
        self.assertEqual(len(cli.calls), 1)
        self.assertIn("0603WAF1001T5E", cli.calls[0]["code"])
        self.assertIn("lib_Device.search", cli.calls[0]["code"])

    def test_preflight_unresolved_lists_candidates_and_exit_3(self) -> None:
        result = self._resolved(
            target={"op": "ensure_component", "seq": 1, "ref": "U2", "name": "STM32H750VBT6-NOPE", "device": None, "libraryUuid": "lib"},
            resolved=False,
            match=None,
            candidates=[
                {"name": "STM32H750VBT6", "manufacturerPart": "STM32H750VBT6", "supplierPart": "C404010"},
                {"name": "STM32H750VBT6TR", "manufacturerPart": "STM32H750VBT6TR", "supplierPart": "C2969869"},
            ],
            fallbackKeyword="STM32H750VBT6",
            error=None,
        )
        cli = FakeCLI({"ok": True, "results": [result]})
        doc = _changeset([{"seq": 1, "op": "ensure_component", "ref": "U2", "name": "STM32H750VBT6-NOPE"}])
        with self.assertRaises(errors.EirError) as ctx:
            library.preflight_changeset(cli, "sid", doc, {"libraryUuid": "lib"})
        exc = ctx.exception
        self.assertEqual(exc.code, errors.E_UNRESOLVABLE)
        self.assertEqual(exc.exit_code, errors.EXIT_INVALID_INPUT)
        self.assertIn("STM32H750VBT6", exc.message)
        self.assertEqual(exc.detail["stage"], "preflight")
        self.assertEqual(exc.detail["writes"], 0)
        self.assertEqual(exc.detail["candidates"]["STM32H750VBT6-NOPE"], ["STM32H750VBT6", "STM32H750VBT6TR"])
        self.assertEqual(exc.detail["targets"][0]["fallbackKeyword"], "STM32H750VBT6")

    def test_preflight_library_error_is_blocked_not_unresolvable(self) -> None:
        result = self._resolved(resolved=None, match=None, error={"code": "INTERNAL_ERROR", "message": "http 500"})
        cli = FakeCLI({"ok": True, "results": [result]})
        doc = _changeset([{"seq": 1, "op": "ensure_component", "ref": "U2", "name": "X"}])
        with self.assertRaises(errors.EirError) as ctx:
            library.preflight_changeset(cli, "sid", doc)
        self.assertEqual(ctx.exception.code, errors.E_LIBRARY_UNAVAILABLE)
        self.assertEqual(ctx.exception.exit_code, errors.EXIT_BLOCKED)
        self.assertEqual(ctx.exception.detail["writes"], 0)

    def test_preflight_invoke_failure_is_blocked(self) -> None:
        cli = FakeCLI(raises=AdapterError("invoke failed"))
        doc = _changeset([{"seq": 1, "op": "replace_component", "ref": "U1", "name": "X"}])
        with self.assertRaises(errors.EirError) as ctx:
            library.preflight_changeset(cli, "sid", doc)
        self.assertEqual(ctx.exception.code, errors.E_LIBRARY_UNAVAILABLE)
        self.assertEqual(ctx.exception.exit_code, errors.EXIT_BLOCKED)

    def test_no_targets_skips_library_call(self) -> None:
        cli = FakeCLI({"ok": True, "results": []})
        doc = _changeset([{"seq": 1, "op": "set_property", "ref": "R1", "properties": {"Value": "2k"}}])
        outcome = library.preflight_changeset(cli, "sid", doc)
        self.assertEqual(outcome, {"checked": [], "unresolved": []})
        self.assertEqual(cli.calls, [])


if __name__ == "__main__":
    unittest.main()
