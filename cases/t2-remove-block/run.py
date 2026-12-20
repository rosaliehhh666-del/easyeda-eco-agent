#!/usr/bin/env python3
"""Run the T2 remove-block case on a throwaway copy of the baseline.

Request: "删掉蜂鸣器驱动电路，但测试点和丝印要保留。"

Flow: snapshot (before) -> plan (T2 template) -> apply (transaction) ->
verify --trace --out (reports + junit + three proofs).

Checks:
- changeset: 4 × remove_component(withWires=true) + disconnect_pin TP3.1 +
  blockUpdates [{block: BUZZER_DRIVER, removeBlock: true}] ;
- apply: COMMITTED, postconditions all PASS (bom_delta +0/-4, nets_changed +2/-5,
  intent_pass, regression_pass, protected_unchanged, diff_allowlist);
- verify: state PASS, intent 6/6 (remaining 3 blocks), regression 4/4
  (RG-LDO / RG-PROTECT / RG-INDICATOR / RG-TESTPOINT), protected 4/4
  (J1 + TP1/TP2/TP3 footprints), global rules 4/4 (no single-endpoint net),
  trace 3/3 (readback / hash / netlist);
- no-connect marking: sch_SourcePrimitiveAttribute.setNoConnect is BETA and is
  not called; the dangling net BUZZ_IN is deleted via disconnect_pin TP3.1 and
  the unavailable capability `set_no_connect` is recorded as degraded (not
  silent) in the verify report.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CASE_DIR = Path(__file__).resolve().parent
ROOT = CASE_DIR.parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eir.snapshot import raw_hash  # noqa: E402

BASELINE = ROOT / "cases" / "_baseline"
BLOCKS = BASELINE / "blocks.yaml"
SUITE = BASELINE / "tests.yaml"
BOARD = BASELINE / "board"
REQUEST = CASE_DIR / "request.md"
REMOVED = ["BZ1", "D2", "Q1", "R2"]


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(ROOT), text=True, encoding="utf-8", errors="replace", capture_output=True)


def fail(message: str) -> int:
    print(f"T2  remove-block        FAIL  {message}")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="optional directory to copy artifacts into")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="eir-t2-") as tmp_name:
        tmp = Path(tmp_name)
        board = tmp / "board"
        shutil.copytree(BOARD, board)
        before_raw = raw_hash(board)
        before_json = tmp / "before.json"
        cs_json = tmp / "changeset.json"
        tx_json = tmp / "tx.json"
        verify_out = tmp / "verify-out"

        # 1. snapshot before
        print("[t2] snapshot before ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "snapshot",
            "--project", str(board), "--blocks", str(BLOCKS), "--out", str(before_json),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("snapshot failed")
        before = json.loads(before_json.read_text(encoding="utf-8"))

        # 2. plan (T2 template)
        proc = run([
            sys.executable, "-m", "eir", "plan",
            "--snapshot", str(before_json), "--request-file", str(REQUEST), "--out", str(cs_json),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("plan failed")
        cs = json.loads(cs_json.read_text(encoding="utf-8"))
        removes = [op for op in cs["operations"] if op["op"] == "remove_component"]
        disconnects = [op for op in cs["operations"] if op["op"] == "disconnect_pin"]
        if [op["ref"] for op in removes] != REMOVED or not all(op.get("withWires") for op in removes):
            return fail(f"unexpected remove ops: {removes}")
        if [op["pin"] for op in disconnects] != ["TP3.1"]:
            return fail(f"unexpected disconnect ops: {disconnects}")
        if cs["blockUpdates"] != [{"block": "BUZZER_DRIVER", "removeBlock": True}]:
            return fail(f"unexpected blockUpdates: {cs['blockUpdates']}")

        # 3. apply (transaction with postconditions)
        print("[t2] apply (4 removes + disconnect + postconditions) ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "apply",
            "--project", str(board), "--changeset", str(cs_json),
            "--blocks", str(BLOCKS), "--suite", str(SUITE), "--out", str(tx_json),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("apply failed")
        tx = json.loads(tx_json.read_text(encoding="utf-8"))
        post = {p["type"]: p["state"] for p in tx.get("postconditions") or []}
        if tx.get("state") != "COMMITTED" or any(state != "PASS" for state in post.values()):
            return fail(f"unexpected transaction: state={tx.get('state')} postconditions={post}")
        expected_post = {"bom_delta", "nets_changed", "intent_pass", "regression_pass", "protected_unchanged", "diff_allowlist"}
        if set(post) != expected_post:
            return fail(f"postcondition set mismatch: {sorted(post)}")
        if tx["diff"]["components"]["removed"] != REMOVED:
            return fail(f"unexpected removed components: {tx['diff']['components']['removed']}")

        # 4. verify --trace with a capabilities note for the BETA setNoConnect API
        caps = {
            "schema": "capabilities/1",
            "capabilities": {
                "set_no_connect": {
                    "state": "unavailable",
                    "critical": False,
                    "reason": "sch_SourcePrimitiveAttribute.setNoConnect is BETA; dangling single-ended net deleted via disconnect_pin instead",
                }
            },
        }
        caps_json = tmp / "capabilities.json"
        caps_json.write_text(json.dumps(caps, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("[t2] verify --trace ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "verify",
            "--project", str(board), "--baseline", str(before_json), "--changeset", str(cs_json),
            "--blocks", str(BLOCKS), "--suite", str(SUITE), "--capabilities", str(caps_json),
            "--trace", "--out", str(verify_out),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout[-4000:] + proc.stderr)
            return fail("verify exited non-zero")
        report = json.loads(proc.stdout)
        summary = report.get("summary") or {}
        sections = report.get("sections") or {}
        checks = {
            "verify_PASS": report.get("state") == "PASS",
            "all_checks_PASS": all(state == "PASS" for state in summary.values()),
            "intent_6_6": sections.get("intent", {}).get("summary", {}).get("total") == 6
            and sections.get("intent", {}).get("summary", {}).get("pass") == 6,
            "intent_lint_ok": (sections.get("intent", {}).get("lint") or {}).get("ok") is True,
            "regression_4_4": sections.get("regression", {}).get("summary", {}).get("pass") == 4,
            "global_rules_PASS": sections.get("global", {}).get("state") == "PASS",
            "single_endpoint_none": next(
                r for r in sections.get("global", {}).get("results", []) if r.get("rule") == "single_endpoint_net"
            ).get("state") == "PASS",
            "protected_4_4": sections.get("protected", {}).get("declared") == 4
            and all(r.get("state") == "PASS" for r in sections.get("protected", {}).get("results", [])),
            "protected_refs": [r.get("object", {}).get("ref") for r in sections.get("protected", {}).get("results", [])]
            == ["J1", "TP1", "TP2", "TP3"],
            "trace_PASS": (report.get("trace") or {}).get("state") == "PASS",
            "readback_5_5": (report["trace"]["proofs"]["readback"].get("summary") or {}).get("pass") == 5,
            "degraded_set_no_connect": any(d.get("capability") == "set_no_connect" for d in report.get("degraded") or []),
            "bom_removed_4": (report.get("evidence", {}).get("bom", {}).get("delta") or {}).get("remove") == 4,
            "bom_total_12": report["evidence"]["bom"]["total"] == 12,
            "removed_matches": report["sections"]["diff"]["object"]["components"]["removed"] == REMOVED,
            "nets_delta": len(report["evidence"]["netlist"]["delta"]["added"]) == 2
            and len(report["evidence"]["netlist"]["delta"]["removed"]) == 5,
        }
        # test-point footprints unchanged (TP1..TP3)
        before_tp = {c["ref"]: c.get("footprint") for c in before["components"] if c["ref"].startswith("TP")}
        after_tp = {
            i["ref"]: i.get("footprint")
            for i in report["evidence"]["bom"]["items"]
            if str(i.get("ref", "")).startswith("TP")
        }
        checks["testpoints_kept"] = before_tp == after_tp and sorted(after_tp) == ["TP1", "TP2", "TP3"]
        failed = [name for name, ok in checks.items() if not ok]
        if failed:
            sys.stderr.write(json.dumps(report.get("summary"), ensure_ascii=False) + "\n")
            return fail(f"checks failed: {failed}")

        print("T2  remove-block        PASS  bom +0/-4  nets +2/-5  RG-LDO/RG-PROTECT/RG-INDICATOR/RG-TESTPOINT PASS")
        print("T2  dangling-net        PASS  TP3.1 disconnected; single_endpoint_net PASS; set_no_connect=SKIP (BETA, degraded noted)")
        print("T2  verify --trace      PASS  state=PASS  intent 6/6  regression 4/4  protected 4/4  trace 3/3")

        if args.out:
            target = Path(args.out).expanduser()
            target.mkdir(parents=True, exist_ok=True)
            for src, name in ((before_json, "before.json"), (cs_json, "changeset.json"), (tx_json, "tx.json"), (caps_json, "capabilities.json")):
                shutil.copy2(src, target / name)
            vdir = target / "verify"
            vdir.mkdir(exist_ok=True)
            for name in ("report.json", "report.md", "report.html", "junit.xml", "readback.json", "hashes.json", "netlist.diff.json"):
                src = verify_out / name
                if src.is_file():
                    shutil.copy2(src, vdir / name)
            (target / "summary.json").write_text(
                json.dumps(
                    {"txState": tx["state"], "postconditions": post, "verify": summary, "degraded": report.get("degraded")},
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            print(f"T2  artifacts           {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
