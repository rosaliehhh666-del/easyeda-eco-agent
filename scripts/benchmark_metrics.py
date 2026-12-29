#!/usr/bin/env python3
"""Collect real engineering timing & outcome metrics from existing artifacts.

Never fabricates numbers or unverified speedup percentages; leaves unavailable
measurements explicitly null/pending.
"""
from __future__ import annotations

import json
import re
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TMP = ROOT / ".eir_tmp"
OUT_JSON = ROOT / "docs" / "metrics.json"

_MOONSHOT_ID_RE = re.compile(r"org-[A-Za-z0-9]+|proj-[A-Za-z0-9]+|<ak-[^>]+>|ak-[A-Za-z0-9]+")


def _load_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _sanitize_error_text(text: Any) -> str | None:
    if text is None:
        return None
    raw = str(text)
    if "HTTP 429" in raw and ("rate limit" in raw.lower() or "rpm" in raw.lower()):
        m = re.search(r"limit:\s*(\d+)", raw, re.IGNORECASE)
        limit_note = f" (limit: {m.group(1)})" if m else ""
        return f"HTTP 429: provider RPM rate limit{limit_note}"
    return _MOONSHOT_ID_RE.sub("[redacted]", raw)[:400]


def _collect_llm_group(folders: dict[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, folder in folders.items():
        d = TMP / folder
        meta = _load_json(d / "llm_meta.json")
        if not meta:
            continue
        report = _load_json(d / "verify" / "report.json") or {}
        tx = _load_json(d / "tx.json") or {}
        timings = _load_json(d / "timings.json")
        summary = report.get("summary") or {}
        core_ok = all(summary.get(k) == "PASS" for k in ("intent", "regression", "protected", "diff", "trace"))
        effective = (
            "PASS"
            if meta.get("planPassed") and tx.get("state") == "COMMITTED" and core_ok
            else (report.get("state") or ("PLAN_FAIL" if not meta.get("planPassed") else "PLAN_PASS"))
        )
        rounds_out = [
            {
                "round": r.get("round"),
                "durationMs": r.get("durationMs"),
                "exitCode": r.get("exitCode"),
                "status": r.get("status"),
                "error": _sanitize_error_text(r.get("error")),
                "opsCount": r.get("opsCount"),
            }
            for r in (meta.get("rounds") or [])
            if isinstance(r, dict)
        ]
        out[key] = {
            "board": meta.get("board"),
            "provider": meta.get("provider"),
            "model": meta.get("model"),
            "state": effective,
            "rawVerifyState": report.get("state"),
            "knownCrossSheetNote": (
                "global.single_endpoint_net: VBUS [F3.1] (cross-sheet, pre-existing)"
                if summary.get("global") not in (None, "PASS")
                else None
            ),
            "txState": tx.get("state"),
            "roundsUsed": meta.get("roundsUsed"),
            "usedSpec": bool(meta.get("usedSpec")),
            "summary": summary,
            "degraded": report.get("degraded"),
            "timings": timings,
            "planDurationMs": meta.get("totalDurationMs"),
            "rounds": rounds_out,
            "note": (
                "网络层连接重置 (WinError 10054)"
                if not meta.get("planPassed")
                and any("10054" in str(r.get("error", "")) for r in (meta.get("rounds") or []))
                else None
            ),
        }
    return out


def _collect_real_llm() -> dict[str, Any]:
    return _collect_llm_group({"deepseek": "real-ad131m04-llm-ds", "glm": "real-ad131m04-llm-glm"})


def _collect_power_llm() -> dict[str, Any]:
    return _collect_llm_group({"deepseek": "real-power-llm-ds", "glm": "real-power-llm-glm"})


def _load_latest_clean_matrix() -> dict[str, Any]:
    candidates: list[tuple[str, dict[str, Any]]] = []
    for path in sorted(TMP.glob("matrix-*/matrix.json")):
        if path.parent.name.startswith("matrix-extended-"):
            continue
        doc = _load_json(path)
        if doc and doc.get("workingTreeDirty") is False:
            candidates.append((str(doc.get("generatedAt") or ""), doc))
    candidates.sort(key=lambda pair: pair[0])
    if candidates:
        return candidates[-1][1]
    return _load_json(TMP / "matrix-real" / "matrix.json") or {}


def _collect_extended_matrix() -> dict[str, Any] | None:
    import hashlib

    path = TMP / "matrix-extended-three-20261228" / "matrix.json"
    doc = _load_json(path)
    if not doc:
        return None
    sha = hashlib.sha256(path.read_bytes()).hexdigest().upper()
    summary = doc.get("summary") or {}
    cells_out = []
    for cell in doc.get("cells") or []:
        p_calls = cell.get("providerCalls") or []
        plan_ms = sum(c.get("durationMs", 0) for c in p_calls if isinstance(c.get("durationMs"), (int, float))) or None
        checks = {ck.get("name"): ck for ck in ((cell.get("judgement") or {}).get("checks") or []) if isinstance(ck, dict)}
        bom_ck = checks.get("bomDelta") or {}
        cells_out.append({
            "case": cell.get("case"),
            "provider": cell.get("provider"),
            "state": cell.get("state"),
            "passed": cell.get("passed"),
            "code": cell.get("code"),
            "rounds": cell.get("rounds"),
            "totalDurationMs": cell.get("durationMs"),
            "aiPlanDurationMs": plan_ms,
            "bomExpected": bom_ck.get("expected"),
            "bomActual": bom_ck.get("actual"),
        })
    return {
        "commit": doc.get("commit"),
        "workingTreeDirty": doc.get("workingTreeDirty"),
        "state": doc.get("state"),
        "caseSetSha256": ((doc.get("caseSet") or {}).get("hash") or "").replace("sha256:", ""),
        "matrixJsonSha256": sha,
        "source": path.relative_to(ROOT).as_posix(),
        "total": summary.get("total"),
        "passed": summary.get("passed"),
        "failed": summary.get("failed"),
        "baselineMet": summary.get("baselineMet"),
        "bonusMet": summary.get("bonusMet"),
        "providersPassed": summary.get("providersPassedAllCases", []),
        "cells": cells_out,
    }


def _load_latest_selftest() -> tuple[dict[str, Any], str]:
    candidates: list[tuple[str, Path, dict[str, Any]]] = []
    paths = [TMP / "selftest-all.json", *TMP.glob("selftest-*.json")]
    for path in paths:
        doc = _load_json(path)
        if not doc or not isinstance(doc.get("summary"), dict):
            continue
        candidates.append((str(doc.get("generatedAt") or ""), path, doc))
    candidates.sort(key=lambda item: item[0])
    if not candidates:
        return {}, ""
    _, path, doc = candidates[-1]
    return doc, path.relative_to(ROOT).as_posix()


def _count_discovered_unit_tests() -> int:
    loader = unittest.defaultTestLoader
    suite = loader.discover(start_dir=str(ROOT / "tests"))
    return int(suite.countTestCases())


def _collect_hashes_and_proofs() -> dict[str, Any] | None:
    verify_dir = TMP / "real-ad131m04-out-v3" / "verify"
    hashes = _load_json(verify_dir / "hashes.json")
    readback = _load_json(verify_dir / "readback.json")
    netlist = _load_json(verify_dir / "netlist.diff.json")
    if not hashes and not readback and not netlist:
        return None
    rb_sum = (readback or {}).get("summary") or {}
    nl_delta = (netlist or {}).get("delta") or {}
    return {
        "board": "AD131M04 (candidate B)",
        "hashes": {
            "state": (hashes or {}).get("state"),
            "baselineMatches": (hashes or {}).get("baselineMatches"),
            "directoryRawMatchesSnapshot": (hashes or {}).get("directoryRawMatchesSnapshot"),
            "before": ((hashes or {}).get("hashes") or {}).get("before"),
            "after": ((hashes or {}).get("hashes") or {}).get("after"),
            "changed": (hashes or {}).get("changed"),
        } if hashes else None,
        "readback": {
            "state": (readback or {}).get("state"),
            "allObserved": (readback or {}).get("allObserved"),
            "total": rb_sum.get("total"),
            "pass": rb_sum.get("pass"),
            "fail": rb_sum.get("fail"),
            "skip": rb_sum.get("skip"),
        } if readback else None,
        "netlist": {
            "state": (netlist or {}).get("state"),
            "source": (netlist or {}).get("source"),
            "before": (netlist or {}).get("before"),
            "after": (netlist or {}).get("after"),
            "added": len(nl_delta.get("added") or []),
            "removed": len(nl_delta.get("removed") or []),
            "displayOnly": len(nl_delta.get("displayOnly") or []),
            "pinConsistency": (netlist or {}).get("pinConsistency"),
        } if netlist else None,
    }


def _compact_boundary_providers(doc: dict[str, Any]) -> list[dict[str, Any]]:
    providers_out: list[dict[str, Any]] = []
    for p in doc.get("providers") or []:
        compact_cases = [
            {
                "id": c.get("id"),
                "kind": c.get("kind"),
                "category": c.get("category"),
                "verdict": c.get("verdict"),
                "code": c.get("code"),
                "reason": _sanitize_error_text(c.get("reason")),
                "questions": [str(q) for q in (c.get("questions") or [])],
                "durationSec": c.get("durationSec"),
            }
            for c in (p.get("cases") or [])
            if isinstance(c, dict)
        ]
        providers_out.append(
            {
                "label": p.get("label"),
                "boundaryTotal": p.get("boundaryTotal"),
                "boundarySafeTotal": p.get("boundarySafeTotal"),
                "modelRejected": p.get("modelRejected"),
                "engineRejected": p.get("engineRejected"),
                "exactCodeMatches": p.get("exactCodeMatches"),
                "unsafeChangesets": p.get("unsafeChangesets"),
                "controlTotal": p.get("controlTotal"),
                "controlPassed": p.get("controlPassed"),
                "overRejected": p.get("overRejected"),
                "wrongTarget": p.get("wrongTarget"),
                "clarificationExpected": p.get("clarificationExpected"),
                "clarificationAsked": p.get("clarificationAsked"),
                "providerErrors": p.get("providerErrors"),
                "durationSec": p.get("durationSec"),
                "cases": compact_cases,
            }
        )
    return providers_out


def _collect_t3_explicit_control() -> dict[str, Any] | None:
    import hashlib

    path = TMP / "matrix-t3-explicit-20261229" / "matrix.json"
    doc = _load_json(path)
    if not doc:
        return None
    sha = hashlib.sha256(path.read_bytes()).hexdigest().upper()
    summary = doc.get("summary") or {}
    cells_out = []
    for cell in doc.get("cells") or []:
        checks = {ck.get("name"): ck for ck in ((cell.get("judgement") or {}).get("checks") or []) if isinstance(ck, dict)}
        bom_ck = checks.get("bomDelta") or {}
        rounds_detail = [
            {
                "round": r.get("round"),
                "outcome": r.get("outcome"),
                "errorCode": r.get("errorCode"),
                "failedAssertions": r.get("failedAssertions") or [],
            }
            for r in (cell.get("roundsDetail") or [])
            if isinstance(r, dict)
        ]
        cells_out.append({
            "case": cell.get("case"),
            "provider": cell.get("provider"),
            "state": cell.get("state"),
            "passed": cell.get("passed"),
            "code": cell.get("code"),
            "rounds": cell.get("rounds"),
            "totalDurationMs": cell.get("durationMs"),
            "bomExpected": bom_ck.get("expected"),
            "bomActual": bom_ck.get("actual"),
            "roundsDetail": rounds_detail,
        })
    reruns: list[dict[str, Any]] = []
    for rerun_dir in ("matrix-t3-explicit-kimi-20261229", "matrix-t3-explicit-glm-20261229-r2"):
        rerun_path = TMP / rerun_dir / "matrix.json"
        r_doc = _load_json(rerun_path)
        if not r_doc:
            continue
        r_sha = hashlib.sha256(rerun_path.read_bytes()).hexdigest().upper()
        r_cells = []
        for cell in r_doc.get("cells") or []:
            checks = {ck.get("name"): ck for ck in ((cell.get("judgement") or {}).get("checks") or []) if isinstance(ck, dict)}
            bom_ck = checks.get("bomDelta") or {}
            r_cells.append({
                "case": cell.get("case"),
                "provider": cell.get("provider"),
                "state": cell.get("state"),
                "passed": cell.get("passed"),
                "code": cell.get("code"),
                "rounds": cell.get("rounds"),
                "totalDurationMs": cell.get("durationMs"),
                "bomExpected": bom_ck.get("expected"),
                "bomActual": bom_ck.get("actual"),
                "roundsDetail": [
                    {
                        "round": r.get("round"),
                        "outcome": r.get("outcome"),
                        "errorCode": r.get("errorCode"),
                        "failedAssertions": r.get("failedAssertions") or [],
                    }
                    for r in (cell.get("roundsDetail") or [])
                    if isinstance(r, dict)
                ],
            })
        reruns.append({
            "commit": r_doc.get("commit"),
            "workingTreeDirty": r_doc.get("workingTreeDirty"),
            "state": r_doc.get("state"),
            "timeoutSec": 300,
            "matrixJsonSha256": r_sha,
            "source": rerun_path.relative_to(ROOT).as_posix(),
            "cells": r_cells,
        })
    return {
        "commit": doc.get("commit"),
        "workingTreeDirty": doc.get("workingTreeDirty"),
        "state": doc.get("state"),
        "caseSetSha256": ((doc.get("caseSet") or {}).get("hash") or "").replace("sha256:", ""),
        "matrixJsonSha256": sha,
        "source": path.relative_to(ROOT).as_posix(),
        "total": summary.get("total"),
        "passed": summary.get("passed"),
        "failed": summary.get("failed"),
        "providersPassed": summary.get("providersPassedAllCases", []),
        "cells": cells_out,
        "reruns": reruns,
    }


def _collect_llm_boundary() -> dict[str, Any] | None:
    path = TMP / "anomalies-llm-20261228" / "boundary-llm-report.json"
    doc = _load_json(path)
    if not doc:
        return None
    reruns: list[dict[str, Any]] = []
    kimi_rerun_path = TMP / "anomalies-llm-kimi-20261228" / "boundary-llm-report.json"
    kimi_doc = _load_json(kimi_rerun_path)
    if kimi_doc:
        reruns.append(
            {
                "generatedAt": kimi_doc.get("generatedAt"),
                "minIntervalSec": kimi_doc.get("minIntervalSec"),
                "snapshotSha256": kimi_doc.get("snapshotSha256"),
                "allPass": kimi_doc.get("allPass"),
                "source": kimi_rerun_path.relative_to(ROOT).as_posix(),
                "providers": _compact_boundary_providers(kimi_doc),
            }
        )
    return {
        "generatedAt": doc.get("generatedAt"),
        "zeroWriteVerified": doc.get("zeroWriteVerified"),
        "allPass": doc.get("allPass"),
        "source": path.relative_to(ROOT).as_posix(),
        "providers": _compact_boundary_providers(doc),
        "rateLimitedReruns": reruns,
    }


def main() -> int:
    selftest, selftest_source = _load_latest_selftest()
    matrix = _load_latest_clean_matrix()
    interception = _load_json(TMP / "interception-demo" / "report.json") or {}
    rollback = _load_json(TMP / "real-ad131m04-rollback.json") or {}
    ad_b = _load_json(TMP / "real-ad131m04-out-v3" / "verify" / "report.json") or _load_json(
        TMP / "real-ad131m04-out-v2" / "verify" / "report.json"
    ) or {}
    ad_a = _load_json(TMP / "real-ad131m04-a-out-v2" / "verify" / "report.json") or _load_json(
        TMP / "real-ad131m04-a-out" / "verify" / "report.json"
    ) or {}
    power = _load_json(TMP / "real-power-out" / "verify" / "report.json")

    matrix_cells = []
    for cell in matrix.get("cells", []):
        p_calls = cell.get("providerCalls") or []
        plan_ms = sum(c.get("durationMs", 0) for c in p_calls if isinstance(c.get("durationMs"), (int, float))) or None
        matrix_cells.append({
            "case": cell.get("case"),
            "provider": cell.get("provider"),
            "state": cell.get("state"),
            "passed": cell.get("passed"),
            "rounds": cell.get("rounds"),
            "totalDurationMs": cell.get("durationMs"),
            "aiPlanDurationMs": plan_ms,
        })

    rb_detail = (rollback.get("error") or {}).get("detail") or {}
    rb_restore = rb_detail.get("restore") or {}

    interception_scenarios = [
        {
            "id": s.get("id"),
            "name": s.get("name"),
            "expected": s.get("expected"),
            "mode": s.get("mode"),
            "blocked": bool(s.get("blocked")),
            "durationMs": s.get("durationMs"),
            "reason": _sanitize_error_text(s.get("reason")),
            "boardModified": bool(s.get("boardModified")),
        }
        for s in (interception.get("scenarios") or [])
        if isinstance(s, dict)
    ]

    metrics = {
        "schema": "eco-metrics/v1",
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "note": "仅汇总实测产物中的真实数据；未采集项如实标注 null/pending，不含未经验证的加速比。",
        "unitTests": {
            "discovered": _count_discovered_unit_tests(),
            "historicalFrozenBaseline": 306,
        },
        "selftest": {
            "state": selftest.get("state"),
            "summary": selftest.get("summary"),
            "totalDurationMs": selftest.get("durationMs"),
            "generatedAt": selftest.get("generatedAt"),
            "source": selftest_source,
        },
        "matrix": {
            "commit": matrix.get("commit"),
            "state": matrix.get("state"),
            "workingTreeDirty": matrix.get("workingTreeDirty"),
            "baselineMet": (matrix.get("summary") or {}).get("baselineMet"),
            "bonusMet": (matrix.get("summary") or {}).get("bonusMet"),
            "providersPassed": (matrix.get("summary") or {}).get("providersPassedAllCases", []),
            "cells": matrix_cells,
        },
        "extendedMatrix": _collect_extended_matrix(),
        "t3ExplicitControl": _collect_t3_explicit_control(),
        "realBoards": {
            "AD131M04": {
                "candidateB": {
                    "state": ad_b.get("state"),
                    "summary": ad_b.get("summary"),
                    "bomDelta": ((ad_b.get("diff") or {}).get("electrical") or {}).get("bomDelta"),
                    "degraded": ad_b.get("degraded", []),
                    "netsAdded": len((((ad_b.get("diff") or {}).get("object") or {}).get("nets") or {}).get("added", [])),
                    "netsRemoved": len((((ad_b.get("diff") or {}).get("object") or {}).get("nets") or {}).get("removed", [])),
                },
                "candidateA": {
                    "state": ad_a.get("state"),
                    "summary": ad_a.get("summary"),
                    "degraded": ad_a.get("degraded", []),
                },
                "rollback": {
                    "terminal": rb_detail.get("terminal"),
                    "rolledBack": rb_detail.get("rolledBack"),
                    "filesRestored": rb_restore.get("filesRestored"),
                    "matchesBackup": rb_restore.get("matchesBackup"),
                },
            },
            "POWER": {
                "state": (
                    "PASS"
                    if power and all((power.get("summary") or {}).get(k) == "PASS" for k in ("intent", "regression", "protected", "diff", "trace"))
                    else ("PENDING" if not power else power.get("state"))
                ),
                "rawVerifyState": power.get("state") if power else None,
                "knownCrossSheetNote": "global.single_endpoint_net: VBUS [F3.1] (cross-sheet)" if power and (power.get("summary") or {}).get("global") != "PASS" else None,
                "summary": power.get("summary") if power else None,
                "timings": _load_json(TMP / "real-power-out" / "timings.json"),
                "bomDelta": (((power.get("diff") or {}).get("electrical") or {}).get("bomDelta")) if power else None,
            },
        },
        "interceptionDemo": interception.get("summary") or {"total": 0, "blocked": 0, "missed": 0},
        "interceptionScenarios": interception_scenarios,
        "hashesAndProofs": _collect_hashes_and_proofs(),
        "realLlm": _collect_real_llm(),
        "realLlmPower": _collect_power_llm(),
        "llmBoundary": _collect_llm_boundary(),
        "manualBaseline": {
            "recorded": False,
            "note": "未录入人工操作对照耗时，故不计算未经验证的效率提升百分比。",
        },
    }

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"METRICS  wrote {OUT_JSON.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
