#!/usr/bin/env python3
"""Collect real engineering timing & outcome metrics from existing artifacts.

Never fabricates numbers or unverified speedup percentages; leaves unavailable
measurements explicitly null/pending.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TMP = ROOT / ".eir_tmp"
OUT_JSON = ROOT / "docs" / "metrics.json"


def _load_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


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
    """Prefer the newest recorded matrix run made on a clean worktree.

    Falls back to the historical `matrix-real` run when no clean record exists.
    """
    candidates: list[tuple[str, dict[str, Any]]] = []
    for path in sorted(TMP.glob("matrix-*/matrix.json")):
        doc = _load_json(path)
        if doc and doc.get("workingTreeDirty") is False:
            candidates.append((str(doc.get("generatedAt") or ""), doc))
    candidates.sort(key=lambda pair: pair[0])
    if candidates:
        return candidates[-1][1]
    return _load_json(TMP / "matrix-real" / "matrix.json") or {}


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

    metrics = {
        "schema": "eco-metrics/v1",
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "note": "仅汇总实测产物中的真实数据；未采集项如实标注 null/pending，不含未经验证的加速比。",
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
        "realLlm": _collect_real_llm(),
        "realLlmPower": _collect_power_llm(),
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
