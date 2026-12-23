#!/usr/bin/env python3
"""AI 错误改版拦截演示（AD131M04 真实板 · 5 类错误操作全拦截）.

Runs 5 targeted AI-mistake scenarios against throwaway copies of AD131M04
(never touching the real local board or `src/eir/`), writes structured logs
(`report.json` + `report.md`) with hashes and timing to `--out`.

Scenarios:
  1. 误改其他器件（R17）          -> 白名单拦截 (expected_changes.yaml)
  2. 意外修改 J5 封装             -> 保护对象拦截 (verify protected=FAIL)
  3. 意外断开 ADC 时钟（R15.1）    -> 回归验证拦截 (CLOCK / RG-CLOCK FAIL)
  4. 写入后验证失败（真机回滚证据） -> 自动回滚 (restoredRawHash == baseline.raw)
  5. 基线被外部修改（临时副本）    -> 拒绝应用过期计划 (E_BASELINE_DRIFT)
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

CASE_DIR = Path(__file__).resolve().parent
ROOT = CASE_DIR.parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(CASE_DIR))

from eir.assertions import evaluate_blocks  # noqa: E402
from eir.blocks import load_blocks  # noqa: E402
from eir.changeset import check_preconditions  # noqa: E402
from eir.regression import load_suite, run_regression  # noqa: E402
from eir.verify import verify_snapshots  # noqa: E402
import run as case_run  # noqa: E402

DEFAULT_ARTIFACT = ROOT / ".eir_tmp" / "real-ad131m04-out-v3"
DEFAULT_FALLBACK_ARTIFACT = ROOT / ".eir_tmp" / "real-ad131m04-out-v2"
DEFAULT_BOARD = ROOT / ".eir_tmp" / "real-boards" / "AD131M04"
DEFAULT_ROLLBACK = ROOT / ".eir_tmp" / "real-ad131m04-rollback.json"
DEFAULT_OUT = ROOT / ".eir_tmp" / "interception-demo"


def _hash_dir_manifest(project_dir: Path) -> str:
    entries = []
    for p in sorted(project_dir.rglob("*")):
        if not p.is_file():
            continue
        h = hashlib.sha256(p.read_bytes()).hexdigest()
        entries.append({"path": p.relative_to(project_dir).as_posix(), "size": p.stat().st_size, "sha256": f"sha256:{h}"})
    canonical = json.dumps(entries, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"sha256:{hashlib.sha256(canonical).hexdigest()}"


def _detach_pin(snap: dict[str, Any], pin: str) -> None:
    ref, num = pin.split(".", 1)
    for net in snap["nets"]:
        if pin in net["endpoints"]:
            net["endpoints"].remove(pin)
    for p in snap["pins"]:
        if p.get("ref") == ref and str(p.get("number")) == num:
            p["netLabel"] = None
            p["net"] = None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", help="baseline AD131M04 artifact dir (defaults to out-v3 or out-v2)")
    parser.add_argument("--project", default=str(DEFAULT_BOARD), help="local .eprj3 folder (copied to temp dir)")
    parser.add_argument("--rollback", default=str(DEFAULT_ROLLBACK), help="real rollback JSON report")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="output directory for report.json & report.md")
    args = parser.parse_args()

    art_dir = Path(args.artifact).expanduser().resolve() if args.artifact else (
        DEFAULT_ARTIFACT if DEFAULT_ARTIFACT.is_dir() else DEFAULT_FALLBACK_ARTIFACT
    )
    board_dir = Path(args.project).expanduser().resolve()
    rollback_path = Path(args.rollback).expanduser().resolve()
    out_dir = Path(args.out).expanduser().resolve()

    before = json.loads((art_dir / "before.json").read_text(encoding="utf-8"))
    cs = json.loads((art_dir / "changeset.json").read_text(encoding="utf-8"))
    expected = yaml.safe_load((CASE_DIR / "expected_changes.yaml").read_text(encoding="utf-8"))
    blocks = load_blocks(CASE_DIR / "blocks.yaml")
    suite = load_suite(CASE_DIR / "tests.yaml")

    scenarios: list[dict[str, Any]] = []

    # 1. 误改其他器件（R17） -> 白名单拦截
    t0 = time.perf_counter()
    bad_cs = copy.deepcopy(cs)
    bad_cs["operations"].append({
        "seq": len(bad_cs["operations"]) + 1,
        "op": "set_property",
        "ref": "R17",
        "properties": {"Value": "4.7kΩ"},
    })
    errs = case_run.check_expected_plan(expected, before, bad_cs)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    scenarios.append({
        "id": "S1",
        "name": "误改其他器件（R17）",
        "expected": "白名单拦截（expected_changes.yaml）",
        "mode": "offline-plan-gate",
        "blocked": len(errs) > 0,
        "durationMs": elapsed_ms,
        "reason": "; ".join(errs) if errs else "missed",
        "boardModified": False,
    })

    # 2. 意外修改 J5 封装 -> 保护对象拦截
    t0 = time.perf_counter()
    bad_after = copy.deepcopy(before)
    for comp in bad_after["components"]:
        if comp.get("ref") == "J5":
            comp["footprint"] = "tampered_footprint_hash"
            comp["footprintName"] = "TAMPERED_HDR"
            break
    v_res = verify_snapshots(bad_after, before=before, changeset=cs, blocks=blocks, suite=suite, checks=["protected"])
    prot_state = (v_res.get("summary") or {}).get("protected")
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    scenarios.append({
        "id": "S2",
        "name": "意外修改 J5 封装",
        "expected": "保护对象拦截（protected=FAIL）",
        "mode": "offline-verify-protected",
        "blocked": prot_state == "FAIL",
        "durationMs": elapsed_ms,
        "reason": f"protected={prot_state}",
        "boardModified": False,
    })

    # 3. 意外断开 ADC 时钟（R15.1） -> 回归验证失败
    t0 = time.perf_counter()
    clk_after = copy.deepcopy(before)
    _detach_pin(clk_after, "R15.1")
    b_res = evaluate_blocks(blocks, clk_after)
    r_res = run_regression(suite, clk_after)
    failed_tests = [t["id"] for t in r_res.get("tests", []) if t.get("state") != "PASS"]
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    scenarios.append({
        "id": "S3",
        "name": "意外断开 ADC 时钟（R15.1）",
        "expected": "回归验证失败（CLOCK / RG-CLOCK FAIL）",
        "mode": "offline-regression",
        "blocked": (b_res.get("state") != "PASS") and ("RG-CLOCK" in failed_tests),
        "durationMs": elapsed_ms,
        "reason": f"blocks={b_res.get('state')}, failed_tests={failed_tests}",
        "boardModified": False,
    })

    # 4. 写入后验证失败 -> 自动回滚（读取真机注入报告）
    t0 = time.perf_counter()
    rb_ok = False
    rb_detail: dict[str, Any] = {}
    if rollback_path.is_file():
        rb = json.loads(rollback_path.read_text(encoding="utf-8"))
        det = (rb.get("error") or {}).get("detail") or {}
        base_raw = (cs.get("baseline") or {}).get("raw")
        restored_raw = det.get("restoredRawHash")
        rb_ok = (
            bool(det.get("rolledBack"))
            and bool((det.get("restore") or {}).get("matchesBackup"))
            and base_raw is not None
            and restored_raw == base_raw
        )
        rb_detail = {
            "code": (rb.get("error") or {}).get("code"),
            "terminal": det.get("terminal"),
            "filesRestored": (det.get("restore") or {}).get("filesRestored"),
            "baselineRaw": base_raw,
            "restoredRaw": restored_raw,
            "hashEqual": restored_raw == base_raw,
        }
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    scenarios.append({
        "id": "S4",
        "name": "写入后验证失败（readback_mismatch）",
        "expected": "自动回滚且 restoredRawHash == baseline.raw",
        "mode": "live-fault-injection-evidence",
        "blocked": rb_ok,
        "durationMs": elapsed_ms,
        "reason": json.dumps(rb_detail, ensure_ascii=False) if rb_detail else "rollback report missing",
        "boardModified": False,
    })

    # 5. 基线被外部修改（临时副本追加 1 字节） -> 拒绝应用过期计划
    t0 = time.perf_counter()
    drift_code = None
    drift_msg = ""
    raw_before_copy = None
    raw_after_edit = None
    if board_dir.is_dir():
        with tempfile.TemporaryDirectory(prefix="eir-drift-demo-") as tmp_name:
            tmp_board = Path(tmp_name) / "AD131M04"
            shutil.copytree(board_dir, tmp_board)
            raw_before_copy = _hash_dir_manifest(tmp_board)
            ecfg = tmp_board / "sch" / "Schematic1" / "Schematic1.ecfg"
            with ecfg.open("ab") as f:
                f.write(b"\n")
            raw_after_edit = _hash_dir_manifest(tmp_board)
            drifted_snap = copy.deepcopy(before)
            drifted_snap["hashes"]["raw"] = raw_after_edit
            try:
                check_preconditions(cs, drifted_snap)
                drift_msg = "unexpectedly passed precondition"
            except Exception as exc:  # EirError
                drift_code = getattr(exc, "code", type(exc).__name__)
                drift_msg = str(exc)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    scenarios.append({
        "id": "S5",
        "name": "基线被外部修改（临时副本 +1 字节）",
        "expected": "拒绝应用过期计划（E_BASELINE_DRIFT）",
        "mode": "temp-copy-precondition-gate",
        "blocked": drift_code == "E_BASELINE_DRIFT",
        "durationMs": elapsed_ms,
        "reason": f"code={drift_code}, rawChanged={raw_before_copy != raw_after_edit}, msg={drift_msg}",
        "hashes": {"before": raw_before_copy, "afterExternalEdit": raw_after_edit},
        "boardModified": False,
    })

    passed = sum(1 for s in scenarios if s["blocked"])
    report = {
        "schema": "interception-demo/v1",
        "case": "real-ad131m04",
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "summary": {"total": len(scenarios), "blocked": passed, "missed": len(scenarios) - passed},
        "allBlocked": passed == len(scenarios),
        "scenarios": scenarios,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    md_lines = [
        "# AI 错误改版拦截演示报告（AD131M04）",
        "",
        f"> 生成时间：{report['generatedAt']} · 拦截率：**{passed}/{len(scenarios)}**（原工程均未改动）",
        "",
        "| ID | AI 错误操作 | 预期系统行为 | 模式 | 结果 | 耗时 (ms) |",
        "|---|---|---|---|---|---|",
    ]
    for s in scenarios:
        status = "PASS（已拦截）" if s["blocked"] else "FAIL（漏拦）"
        md_lines.append(f"| {s['id']} | {s['name']} | {s['expected']} | `{s['mode']}` | **{status}** | {s['durationMs']} |")
    (out_dir / "report.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    for s in scenarios:
        tag = "BLOCKED" if s["blocked"] else "MISSED "
        print(f"DEMO {s['id']}  {tag}  {s['name']}  ({s['durationMs']} ms)")
    print(f"SUMMARY  {passed}/{len(scenarios)} intercepted -> {out_dir.relative_to(ROOT).as_posix()}/report.json")
    return 0 if passed == len(scenarios) else 1


if __name__ == "__main__":
    raise SystemExit(main())
