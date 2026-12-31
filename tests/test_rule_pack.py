import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "rule_pack.py"
OFFICIAL = ROOT / "templates" / "rules" / "official"


def _load_mod():
    spec = importlib.util.spec_from_file_location("rule_pack", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _summary(**overrides):
    data = {
        "schema": "cloud-readonly-audit/v1",
        "mode": "offline_file",
        "scope": "all_schematic_pages",
        "readOnly": True,
        "cloudWrites": 0,
        "projectName": "Mock/BMS",
        "components": 266,
        "nets": 171,
        "desyncCandidatesCount": 0,
        "desyncCandidates": [],
        "mpnValueCandidatesCount": 0,
        "mpnValueCandidates": [],
        "missingProcurementCount": 0,
        "missingProcurementFields": [],
        "pageErrors": [],
        "duplicateRefs": [],
        "protectedRefs": ["R1"],
        "protectedViolations": [],
    }
    data.update(overrides)
    return data


class RulePackTest(unittest.TestCase):
    def test_official_pack_is_valid_and_unique(self):
        mod = _load_mod()
        packs, errors, files = mod.load_packs(OFFICIAL)
        self.assertEqual(errors, [])
        self.assertEqual(len(packs), 1)
        pack = packs[0]
        self.assertEqual(pack["schema"], "delta-rule-pack/v1")
        self.assertEqual(pack["id"], "delta-cloud-core")
        ids = [r["id"] for r in pack["rules"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(ids), 8)
        self.assertEqual(len(files), 1)
        # every official rule must point at an actual audit_summary field
        summary = _summary()
        for rule in pack["rules"]:
            present, _ = mod._resolve_field(summary, rule["check"]["field"])
            self.assertTrue(present, f"rule {rule['id']} references unknown field {rule['check']['field']}")

    def test_invalid_pack_reports_errors(self):
        mod = _load_mod()
        bad = {
            "schema": "delta-rule-pack/v1",
            "id": "bad-pack",
            "version": "0.1.0",
            "title": "bad",
            "rules": [
                {"id": "dup", "title": "a", "level": "gate", "severity": "error", "message": "m",
                 "check": {"field": "cloudWrites", "op": "eq", "value": 0}},
                {"id": "dup", "title": "b", "level": "gate", "severity": "error",
                 "check": {"field": "cloudWrites", "op": "wat", "value": 0}},
            ],
        }
        errors = mod.validate_pack(bad, "bad.yaml")
        joined = "\n".join(errors)
        self.assertIn("duplicate rule id 'dup'", joined)
        self.assertIn("missing 'message'", joined)
        self.assertIn("check.op must be one of", joined)

    def test_evaluate_clean_summary_passes_all(self):
        mod = _load_mod()
        packs, errors, _ = mod.load_packs(OFFICIAL)
        self.assertEqual(errors, [])
        report = mod.evaluate(_summary(), packs)
        self.assertTrue(report["overall"]["ok"])
        self.assertEqual(report["overall"]["status"], "pass")
        c = report["counts"]
        self.assertEqual(c["rulesTotal"], 8)
        self.assertEqual(c["pass"], 8)
        self.assertEqual(c["gateFailed"], 0)
        self.assertEqual(c["findingsReview"], 0)
        by_id = {r["id"]: r for r in report["rules"]}
        self.assertEqual(by_id["cloud.redline.no-writes"]["status"], "pass")
        self.assertEqual(by_id["cloud.redline.read-only-flag"]["status"], "pass")

    def test_review_candidates_are_findings_not_gate_failures(self):
        mod = _load_mod()
        packs, _, _ = mod.load_packs(OFFICIAL)
        summary = _summary(
            desyncCandidatesCount=152,
            desyncCandidates=[{"ref": "C1"}] * 152,
            mpnValueCandidatesCount=3,
            mpnValueCandidates=[{"manufacturerPart": "X"}] * 3,
            missingProcurementCount=116,
            missingProcurementFields=[{"ref": "J1"}] * 116,
            duplicateRefs=["CN1", "J1"],
        )
        report = mod.evaluate(summary, packs)
        self.assertTrue(report["overall"]["ok"])
        c = report["counts"]
        self.assertEqual(c["pass"], 4)
        self.assertEqual(c["findingsReview"], 4)
        self.assertEqual(c["gateFailed"], 0)
        by_id = {r["id"]: r for r in report["rules"]}
        self.assertEqual(by_id["cloud.footprint-desync.review"]["status"], "findings")
        self.assertEqual(by_id["cloud.footprint-desync.review"]["observed"], 152)
        self.assertEqual(by_id["cloud.missing-procurement.review"]["observed"], 116)

    def test_gate_failure_and_missing_protected_section(self):
        mod = _load_mod()
        packs, _, _ = mod.load_packs(OFFICIAL)
        summary = _summary(cloudWrites=1, readOnly=False, pageErrors=[{"page": "power"}])
        del summary["protectedViolations"]
        report = mod.evaluate(summary, packs)
        self.assertFalse(report["overall"]["ok"])
        self.assertEqual(report["overall"]["status"], "gate_failed")
        by_id = {r["id"]: r for r in report["rules"]}
        self.assertEqual(by_id["cloud.redline.no-writes"]["status"], "gate_failed")
        self.assertEqual(by_id["cloud.pages.no-page-errors"]["status"], "gate_failed")
        self.assertEqual(by_id["cloud.redline.read-only-flag"]["status"], "gate_failed")
        self.assertEqual(by_id["cloud.protected-refs.unchanged"]["status"], "not_applicable")
        self.assertEqual(report["counts"]["gateFailed"], 3)
        self.assertEqual(report["counts"]["notApplicable"], 1)

    def test_cli_evaluate_writes_report_and_exit_codes(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            summary_path = td_path / "audit_summary.json"
            out_path = td_path / "rule_evaluation.json"
            summary_path.write_text(json.dumps(_summary(cloudWrites=2), ensure_ascii=False), encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(io.StringIO()):
                rc = mod.main(["evaluate", "--summary", str(summary_path), "--rules", str(OFFICIAL), "--out", str(out_path)])
            self.assertEqual(rc, 2)
            self.assertIn("gate_failed=1", buf.getvalue())
            data = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(data["schema"], "rule-evaluation/v1")
            self.assertFalse(data["overall"]["ok"])
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = mod.main(["evaluate", "--summary", str(summary_path), "--exit-zero"])
            self.assertEqual(rc2, 0)
            buf3 = io.StringIO()
            with redirect_stdout(buf3):
                rc3 = mod.main(["validate", "--rules", str(OFFICIAL)])
            self.assertEqual(rc3, 0)
            self.assertIn("RULE-PACK VALID", buf3.getvalue())


if __name__ == "__main__":
    unittest.main()
