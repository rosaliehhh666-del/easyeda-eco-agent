#!/usr/bin/env python3
"""Run the T3 power-resupply case on a throwaway copy of the baseline.

Request: "5V 输入改 3.3V 直供，去掉 LDO；Type-C 封装不许改。"

Flow: snapshot (before) -> plan (T3 template) -> apply (transaction) ->
verify --trace --out (reports + junit + three proofs).

Checks:
- changeset: 4 × remove_component(withWires=true) for the LDO_RAIL members
  (C1/C2/C3/U1) + re-wire the surviving 5V-rail pins onto 3V3
  (disconnect_pin F1.2 / TP1.1 then ensure_connection net=3V3 each);
  blockUpdates [{block: LDO_RAIL, removeBlock: true}] (the block's
  no_reverse / input_cap / output_cap assertions explicitly die with it);
  protectedObjects [footprint J1] (Type-C footprint must not change);
- blocks: case-level blocks.yaml — POWER_INPUT.RAIL re-declared onto 3V3
  (blockUpdates cannot change port nets), LDO_RAIL kept for the explicit
  removeBlock; the intent hash therefore differs from the baseline snapshot
  by exactly this declared change;
- apply: COMMITTED, postconditions all PASS (bom_delta +0/-4, nets identity
  delta +2/-3: old GND/3V3/5V out, merged GND/3V3 in, intent_pass with the
  remaining 3 blocks / 5 asserts, regression_pass on the T3 suite,
  protected_unchanged, diff_allowlist);
- verify: state PASS, intent 5/5 (POWER_INPUT / POWER_INDICATOR /
  BUZZER_DRIVER), regression 3/3 (RG-PROTECT / RG-INDICATOR / RG-TESTPOINT,
  RG-LDO removed with the block), protected 1/1 (footprint J1), global rules
  PASS (no single-endpoint net), trace 3/3 (readback / hash / netlist);
- degraded == [] (no capability downgrade: 5V vanishes by re-wiring, no
  no-connect marking needed);
- footprints: J1 and TP1/TP2/TP3 unchanged after the transaction.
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
BOARD = BASELINE / "board"
# T3 carries a case-level intent document: POWER_INPUT.RAIL re-declared onto 3V3
# (blockUpdates cannot change port nets), LDO_RAIL kept for the explicit removeBlock.
BLOCKS = CASE_DIR / "blocks.yaml"
REQUEST = CASE_DIR / "request.md"
SUITE = CASE_DIR / "tests.yaml"
REMOVED = ["C1", "C2", "C3", "U1"]
MOVED = ["F1.2", "TP1.1"]


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(ROOT), text=True, encoding="utf-8", errors="replace", capture_output=True)


def fail(message: str) -> int:
    print(f"T3  power-resupply      FAIL  {message}")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="optional directory to copy artifacts into")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="eir-t3-") as tmp_name:
        tmp = Path(tmp_name)
        board = tmp / "board"
        shutil.copytree(BOARD, board)
        before_raw = raw_hash(board)
        before_json = tmp / "before.json"
        cs_json = tmp / "changeset.json"
        tx_json = tmp / "tx.json"
        verify_out = tmp / "verify-out"

        # 1. snapshot before
        print("[t3] snapshot before ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "snapshot",
            "--project", str(board), "--blocks", str(BLOCKS), "--out", str(before_json),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("snapshot failed")
        before = json.loads(before_json.read_text(encoding="utf-8"))

        # 2. plan (T3 template)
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
        conns = [op for op in cs["operations"] if op["op"] == "ensure_connection"]
        if [op["ref"] for op in removes] != REMOVED or not all(op.get("withWires") for op in removes):
            return fail(f"unexpected remove ops: {removes}")
        if [op["pin"] for op in disconnects] != MOVED:
            return fail(f"unexpected disconnect ops: {disconnects}")
        if [(op["from"], op.get("net")) for op in conns] != [(pin, "3V3") for pin in MOVED]:
            return fail(f"unexpected ensure_connection ops: {conns}")
        if cs["blockUpdates"] != [{"block": "LDO_RAIL", "removeBlock": True}]:
            return fail(f"unexpected blockUpdates: {cs['blockUpdates']}")
        if cs.get("protectedObjects") != [{"kind": "footprint", "ref": "J1"}]:
            return fail(f"unexpected protectedObjects: {cs.get('protectedObjects')}")
        before_net_ids = {net["identity"] for net in before["nets"]}

        # 3. apply (transaction with postconditions)
        print("[t3] apply (4 removes + supply merge + postconditions) ...", file=sys.stderr, flush=True)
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

        # 4. verify --trace (no capability downgrade expected)
        print("[t3] verify --trace ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "verify",
            "--project", str(board), "--baseline", str(before_json), "--changeset", str(cs_json),
            "--blocks", str(BLOCKS), "--suite", str(SUITE),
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
            "intent_5_5": sections.get("intent", {}).get("summary", {}).get("total") == 5
            and sections.get("intent", {}).get("summary", {}).get("pass") == 5,
            "intent_lint_ok": (sections.get("intent", {}).get("lint") or {}).get("ok") is True,
            "regression_3_3": sections.get("regression", {}).get("summary", {}).get("pass") == 3,
            "regression_ids": [t.get("id") for t in sections.get("regression", {}).get("tests", [])]
            == ["RG-PROTECT", "RG-INDICATOR", "RG-TESTPOINT"],
            "global_rules_PASS": sections.get("global", {}).get("state") == "PASS",
            "single_endpoint_none": next(
                r for r in sections.get("global", {}).get("results", []) if r.get("rule") == "single_endpoint_net"
            ).get("state") == "PASS",
            "protected_1_1": sections.get("protected", {}).get("declared") == 1
            and [r.get("object", {}).get("ref") for r in sections.get("protected", {}).get("results", [])] == ["J1"]
            and all(r.get("state") == "PASS" for r in sections.get("protected", {}).get("results", [])),
            "trace_PASS": (report.get("trace") or {}).get("state") == "PASS",
            "degraded_empty": not (report.get("degraded") or []),
            "bom_removed_4": (report.get("evidence", {}).get("bom", {}).get("delta") or {}).get("remove") == 4,
            "bom_total_12": report["evidence"]["bom"]["total"] == 12,
            "removed_matches": report["sections"]["diff"]["object"]["components"]["removed"] == REMOVED,
            "nets_delta": len(report["evidence"]["netlist"]["delta"]["added"]) == 2
            and len(report["evidence"]["netlist"]["delta"]["removed"]) == 3,
        }
        # Type-C footprint + test-point footprints unchanged
        before_fp = {c["ref"]: c.get("footprint") for c in before["components"] if c["ref"] in {"J1", "TP1", "TP2", "TP3"}}
        after_fp = {
            i["ref"]: i.get("footprint")
            for i in report["evidence"]["bom"]["items"]
            if str(i.get("ref", "")) in before_fp
        }
        checks["footprints_kept"] = before_fp == after_fp and sorted(after_fp) == ["J1", "TP1", "TP2", "TP3"]
        # TP1 on the merged 3V3 rail is proven by RG-TESTPOINT (pin_connected TP1.1 net 3V3) inside regression_3_3
        failed = [name for name, ok in checks.items() if ok is not True]
        if failed:
            sys.stderr.write(json.dumps(report.get("summary"), ensure_ascii=False) + "\n")
            return fail(f"checks failed: {failed}")

        print("T3  power-resupply      PASS  bom +0/-4  nets +2/-3  RG-PROTECT/RG-INDICATOR/RG-TESTPOINT PASS")
        print("T3  supply-merge        PASS  F1.2/TP1.1 -> 3V3 direct; net 5V gone; LDO_RAIL removeBlock declared")
        print("T3  protected           PASS  footprint J1 unchanged; degraded=[] (no capability downgrade)")
        print("T3  verify --trace      PASS  state=PASS  intent 5/5  regression 3/3  protected 1/1  trace 3/3")

        if args.out:
            target = Path(args.out).expanduser()
            target.mkdir(parents=True, exist_ok=True)
            for src, name in ((before_json, "before.json"), (cs_json, "changeset.json"), (tx_json, "tx.json")):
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
            print(f"T3  artifacts           {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
