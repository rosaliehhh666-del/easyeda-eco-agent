import copy
import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "cloud_write_executor.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("cloud_write_executor", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _plan(items=None):
    if items is None:
        items = [
            {"ref": "C12", "page": "BQ7693", "kind": "missing_procurement", "changes": {"supplierPart": "C7393880"}},
            {"ref": "C20", "page": "BQ7693", "kind": "missing_procurement", "changes": {"supplierPart": "C45071194"}},
        ]
    return {
        "schema": "cloud-fix-plan/v1",
        "readOnlyPreview": True,
        "requiresHumanConfirmation": True,
        "executed": False,
        "projectName": "Rosalier/BMS 主控板",
        "items": items,
    }


class FakeOps:
    def __init__(self, components, fail_modify_refs=None, verify_mismatch_refs=None):
        self.components = copy.deepcopy(components)
        self.initial = copy.deepcopy(components)
        self.calls = []
        self.fail_modify_refs = set(fail_modify_refs or [])
        self.verify_mismatch_refs = set(verify_mismatch_refs or [])

    def open_page(self, page):
        self.calls.append(("open_page", page))
        return {"ok": True}

    def read_component(self, page, ref):
        self.calls.append(("read", page, ref))
        comp = self.components.get((page, ref))
        if not comp:
            return {"found": False}
        return {"found": True, "primitiveId": comp["primitiveId"], "props": dict(comp["props"])}

    def modify_component(self, page, ref, primitive_id, changes):
        self.calls.append(("modify", page, ref, dict(changes)))
        if ref in self.fail_modify_refs:
            raise RuntimeError(f"modify failed for {ref}")
        comp = self.components[(page, ref)]
        original = self.initial[(page, ref)]["props"]
        is_restore = any(str(changes.get(k)) == str(original.get(k)) for k in changes)
        if ref in self.verify_mismatch_refs and not is_restore:
            for k in changes:
                comp["props"][k] = "BROKEN_READBACK"
        else:
            for k, v in changes.items():
                comp["props"][k] = v
        return {"ok": True}

    def save_document(self, page):
        self.calls.append(("save", page))
        return {"ok": True}


def _components():
    return {
        ("BQ7693", "C12"): {"primitiveId": "p-c12", "props": {"supplierPart": "", "manufacturerPart": ""}},
        ("BQ7693", "C20"): {"primitiveId": "p-c20", "props": {"supplierPart": "", "manufacturerPart": ""}},
    }


def _modify_calls(ops):
    return [c for c in ops.calls if c[0] == "modify"]


class CloudWriteExecutorTest(unittest.TestCase):
    def test_dry_run_gate_only_returns_token_without_writes(self):
        mod = _load_mod()
        plan = _plan()
        report = mod.execute_plan(plan, "delta-temp-selftest", ops=None)
        self.assertTrue(report["dryRun"])
        self.assertFalse(report["executed"])
        self.assertEqual(report["cloudWrites"], 0)
        self.assertFalse(report["preflightDone"])
        self.assertEqual(report["counts"]["planned"], 2)
        self.assertTrue(report["requiredToken"].startswith("EXECUTE "))
        self.assertTrue(report["notATransaction"])

    def test_gate_rejects_non_temp_same_project_and_bad_tokens(self):
        mod = _load_mod()
        plan = _plan()
        with self.assertRaises(mod.ExecutorError):
            mod.gate_plan(plan, "Rosalier/BMS 主控板")
        with self.assertRaises(mod.ExecutorError):
            mod.gate_plan(plan, "delta-temp-selftest", execute=True)  # no allow_write / confirm
        token = mod.confirmation_token(plan, "delta-temp-selftest")
        with self.assertRaises(mod.ExecutorError):
            mod.gate_plan(plan, "delta-temp-selftest", execute=True, allow_write=True, confirm="EXECUTE WRONG")
        # same project as plan source is refused even if it starts with the temp prefix
        same = _plan()
        same["projectName"] = "delta-temp-src"
        with self.assertRaises(mod.ExecutorError):
            mod.gate_plan(same, "delta-temp-src", execute=True, allow_write=True, confirm=mod.confirmation_token(same, "delta-temp-src"))
        ok = mod.gate_plan(plan, "delta-temp-selftest", execute=True, allow_write=True, confirm=token)
        self.assertTrue(ok["execute"])
        self.assertEqual(ok["fingerprint"], token.split(" ", 1)[1])

    def test_invalid_plan_items_are_rejected(self):
        mod = _load_mod()
        for bad_item in (
            {"ref": "R1", "page": "p", "kind": "mpn_value_mismatch", "changes": {"supplierPart": "C1"}},
            {"ref": "R1", "page": "p", "kind": "missing_procurement", "changes": {"value": "22k"}},
            {"ref": "R1", "page": "p", "kind": "missing_procurement", "changes": {"supplierPart": ""}},
        ):
            with self.assertRaises(mod.ExecutorError):
                mod.normalize_plan(_plan([bad_item]))
        executed = _plan()
        executed["executed"] = True
        with self.assertRaises(mod.ExecutorError):
            mod.normalize_plan(executed)
        duplicate = _plan([_plan()["items"][0], _plan()["items"][0]])
        with self.assertRaises(mod.ExecutorError):
            mod.normalize_plan(duplicate)

    def test_preflight_conflict_aborts_with_zero_writes(self):
        mod = _load_mod()
        comps = _components()
        comps[("BQ7693", "C20")]["props"]["supplierPart"] = "C999999"
        ops = FakeOps(comps)
        report = mod.execute_plan(_plan(), "delta-temp-selftest", ops=ops, execute=True, allow_write=True, confirm=mod.confirmation_token(_plan(), "delta-temp-selftest"))
        self.assertTrue(report["aborted"])
        self.assertFalse(report["executed"])
        self.assertEqual(report["cloudWrites"], 0)
        self.assertEqual(report["counts"]["skippedConflict"], 1)
        self.assertEqual(_modify_calls(ops), [])

    def test_execute_success_writes_saves_and_verifies(self):
        mod = _load_mod()
        ops = FakeOps(_components())
        plan = _plan()
        token = mod.confirmation_token(plan, "delta-temp-selftest")
        report = mod.execute_plan(plan, "delta-temp-selftest", ops=ops, execute=True, allow_write=True, confirm=token)
        self.assertTrue(report["executed"])
        self.assertFalse(report["aborted"])
        self.assertEqual(report["counts"]["verified"], 2)
        self.assertEqual(report["counts"]["writeCalls"], 2)
        self.assertEqual(report["counts"]["saves"], 2)
        self.assertEqual(report["cloudWrites"], 4)
        self.assertEqual([r["status"] for r in report["items"]], ["verified", "verified"])
        self.assertEqual(ops.components[("BQ7693", "C12")]["props"]["supplierPart"], "C7393880")
        self.assertEqual(ops.components[("BQ7693", "C20")]["props"]["supplierPart"], "C45071194")
        self.assertEqual([c[0] for c in ops.calls].count("modify"), 2)
        self.assertEqual([c[0] for c in ops.calls].count("save"), 2)

    def test_already_applied_item_is_not_rewritten(self):
        mod = _load_mod()
        comps = _components()
        comps[("BQ7693", "C12")]["props"]["supplierPart"] = "C7393880"
        ops = FakeOps(comps)
        plan = _plan([{"ref": "C12", "page": "BQ7693", "kind": "missing_procurement", "changes": {"supplierPart": "C7393880"}}])
        token = mod.confirmation_token(plan, "delta-temp-selftest")
        report = mod.execute_plan(plan, "delta-temp-selftest", ops=ops, execute=True, allow_write=True, confirm=token)
        self.assertTrue(report["executed"])
        self.assertEqual(report["items"][0]["status"], "already_applied")
        self.assertEqual(report["counts"]["alreadyApplied"], 1)
        self.assertEqual(_modify_calls(ops), [])
        self.assertEqual(report["cloudWrites"], 0)

    def test_modify_failure_restores_previous_items(self):
        mod = _load_mod()
        ops = FakeOps(_components(), fail_modify_refs={"C20"})
        plan = _plan()
        token = mod.confirmation_token(plan, "delta-temp-selftest")
        report = mod.execute_plan(plan, "delta-temp-selftest", ops=ops, execute=True, allow_write=True, confirm=token)
        self.assertFalse(report["executed"])
        self.assertTrue(report["rollback"]["attempted"])
        self.assertTrue(report["rollback"]["allRestored"])
        self.assertEqual(report["counts"]["restored"], 1)
        # the first item's original empty value is restored via the same best-effort property path
        self.assertEqual(report["items"][0]["status"], "restored")
        self.assertEqual(ops.components[("BQ7693", "C12")]["props"]["supplierPart"], "")

    def test_verify_mismatch_triggers_property_restore(self):
        mod = _load_mod()
        ops = FakeOps(_components(), verify_mismatch_refs={"C12"})
        plan = _plan([{"ref": "C12", "page": "BQ7693", "kind": "missing_procurement", "changes": {"supplierPart": "C7393880"}}])
        token = mod.confirmation_token(plan, "delta-temp-selftest")
        report = mod.execute_plan(plan, "delta-temp-selftest", ops=ops, execute=True, allow_write=True, confirm=token)
        self.assertFalse(report["executed"])
        self.assertTrue(report["rollback"]["attempted"])
        self.assertTrue(report["rollback"]["allRestored"])
        self.assertEqual(report["counts"]["restored"], 1)
        self.assertEqual(report["items"][0]["status"], "restored")
        self.assertEqual(ops.components[("BQ7693", "C12")]["props"]["supplierPart"], "")

    def test_eda_field_mapping_matches_live_verification(self):
        mod = _load_mod()
        self.assertEqual(
            mod.map_changes_to_eda_fields({"supplierPart": "C21190", "manufacturerPart": "0603WAF1001T5E"}),
            {"supplierId": "C21190", "manufacturerId": "0603WAF1001T5E"},
        )
        self.assertEqual(mod.map_changes_to_eda_fields({"supplierPart": "C1"}), {"supplierId": "C1"})

    def test_cli_dry_run_and_refusal_exit_codes(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            plan_path = Path(td) / "fix_plan.json"
            plan_path.write_text(json.dumps(_plan(), ensure_ascii=False), encoding="utf-8")
            out_path = Path(td) / "report.json"
            buf = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(io.StringIO()):
                rc = mod.main(["--plan", str(plan_path), "--project", "delta-temp-selftest", "--out", str(out_path)])
            self.assertEqual(rc, 0)
            self.assertIn("DRY-RUN", buf.getvalue())
            self.assertIn("EXECUTE ", buf.getvalue())
            data = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(data["counts"]["planned"], 2)
            self.assertEqual(data["cloudWrites"], 0)
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                rc2 = mod.main(["--plan", str(plan_path), "--project", "Rosalier/BMS 主控板"])
            self.assertEqual(rc2, 2)
            self.assertIn("delta-temp-", err.getvalue())
            err2 = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err2):
                rc3 = mod.main(["--plan", str(plan_path), "--project", "delta-temp-selftest", "--execute"])
            self.assertEqual(rc3, 2)
            self.assertIn("--allow-write", err2.getvalue())


if __name__ == "__main__":
    unittest.main()
