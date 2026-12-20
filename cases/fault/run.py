#!/usr/bin/env python3
"""Fault-injection suite F1-F6 + E3/E5/E7 aliases on throwaway baseline copies.

Uses real `eir apply --inject ...` runs (one fresh copy per case):

- F1 readback_mismatch   : write observed mismatch -> rollback, raw_hash identical
- F2 persist_timeout     : barrier degraded -> degraded chapter + directory hash proof
- F3 netlist_export_fail : critical pre-write gate -> BLOCKED(2), zero write
- F4 external_edit_before: drift after snapshot -> E_BASELINE_DRIFT(3), zero write, edit kept
- F4 external_edit       : edit during apply -> E_CONCURRENT_MODIFICATION, no auto-restore, backup kept
- F5 rollback_fail       : rollback injected to fail -> exit 4, terminal=rollback_failed, backup kept
- F6 illegal op          : E_OP_NOT_ALLOWED(3), zero write (out_of_closure covered by cases/g20-closure)
- E3 natural rollback    : r1 postcondition failure -> rolled_back, restored raw_hash identical
"""
from __future__ import annotations

import argparse
import copy
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CASE_DIR = Path(__file__).resolve().parent
ROOT = CASE_DIR.parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eir.snapshot import file_manifest, raw_hash  # noqa: E402

BASELINE = ROOT / "cases" / "_baseline"
BLOCKS = BASELINE / "blocks.yaml"
SUITE = BASELINE / "tests.yaml"
BOARD = BASELINE / "board"
T1_REQUEST = ROOT / "cases" / "t1-indicator" / "request.md"


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(ROOT), text=True, encoding="utf-8", errors="replace", capture_output=True)


def _parse(proc: subprocess.CompletedProcess[str]) -> dict:
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"_raw": proc.stdout[-2000:], "_stderr": proc.stderr[-2000:]}
    return payload if isinstance(payload, dict) else {"_raw": str(payload)}


def _manifest_diff(pristine: Path, mutated: Path) -> dict[str, list[str]]:
    a = {e["path"]: e["sha256"] for e in file_manifest(pristine)}
    b = {e["path"]: e["sha256"] for e in file_manifest(mutated)}
    return {
        "added": sorted(set(b) - set(a)),
        "removed": sorted(set(a) - set(b)),
        "changed": sorted(p for p in set(a) & set(b) if a[p] != b[p]),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="optional directory to copy result records into")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="eir-fault-") as tmp_name:
        tmp = Path(tmp_name)
        base_copy = tmp / "base-copy"
        shutil.copytree(BOARD, base_copy)
        base_snap = tmp / "baseline.json"
        print("[fault] baseline snapshot for changesets ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "snapshot",
            "--project", str(base_copy), "--blocks", str(BLOCKS), "--out", str(base_snap),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            print("F   fault-suite         FAIL  baseline snapshot failed")
            return 1

        # changesets: T1 r1 (intent_pass fails naturally), T1 r2 (passes), illegal op (offline)
        cs_r1 = tmp / "cs-r1.json"
        cs_r2 = tmp / "cs-r2.json"
        diag = tmp / "diagnosis.json"
        diag.write_text(
            json.dumps(
                {
                    "rule": "current_limit",
                    "block": "POWER_INDICATOR",
                    "failedCount": 1,
                    "failures": [{"kind": "intent", "block": "POWER_INDICATOR", "require": "current_limit", "state": "FAIL"}],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        for extra, out in ((["--round", "1"], cs_r1), (["--diagnosis", str(diag), "--round", "2"], cs_r2)):
            proc = run([
                sys.executable, "-m", "eir", "plan",
                "--snapshot", str(base_snap), "--request-file", str(T1_REQUEST), *extra, "--out", str(out),
            ])
            if proc.returncode != 0:
                sys.stderr.write(proc.stdout + proc.stderr)
                print(f"F   fault-suite         FAIL  plan failed ({out.name})")
                return 1
        r2_doc = json.loads(cs_r2.read_text(encoding="utf-8"))
        bad_op_doc = copy.deepcopy(r2_doc)
        bad_op_doc["changesetId"] = "CS-F6-BAD-OP"
        bad_op_doc["operations"] = [{"seq": 1, "op": "redraw_board"}]
        cs_bad = tmp / "cs-bad-op.json"
        cs_bad.write_text(json.dumps(bad_op_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        def fresh(cid: str) -> tuple[Path, Path, str]:
            root = tmp / cid
            board = root / "board"
            shutil.copytree(BOARD, board)
            backups = root / "backups"
            return board, backups, raw_hash(board)

        def apply(board: Path, backups: Path, cs_path: Path, inject: str | None = None):
            cmd = [
                sys.executable, "-m", "eir", "apply",
                "--project", str(board), "--changeset", str(cs_path),
                "--blocks", str(BLOCKS), "--suite", str(SUITE), "--backup-root", str(backups),
            ]
            if inject:
                cmd += ["--inject", inject]
            proc = run(cmd)
            return proc.returncode, _parse(proc)

        records: dict[str, dict] = {}
        failures: list[str] = []
        lines: list[str] = []

        def record(cid: str, checks: dict[str, bool], payload: dict, ok_line: str) -> None:
            failed = [name for name, ok in checks.items() if not ok]
            records[cid] = {"ok": not failed, "failed": failed, "checks": checks, "payload": payload}
            if failed:
                failures.append(f"{cid}: {failed}")
                print(f"{cid:<4} fault case          FAIL  checks failed: {failed}")
            else:
                lines.append(ok_line)

        # ---- F6 illegal op (offline validation, zero write) ------------------
        board, backups, before_raw = fresh("F6")
        code, payload = apply(board, backups, cs_bad)
        err = payload.get("error") or {}
        record(
            "F6",
            {
                "exit_3": code == 3,
                "code": err.get("code") == "E_OP_NOT_ALLOWED",
                "zero_write": raw_hash(board) == before_raw,
                "no_ops": not (err.get("detail") or {}).get("operationsExecuted"),
            },
            payload,
            "F6  op-not-allowed      PASS  E_OP_NOT_ALLOWED  zero-write (out_of_closure: cases/g20-closure/run.py)",
        )

        # ---- F3 netlist_export_fail (pre-write gate, BLOCKED) ----------------
        board, backups, before_raw = fresh("F3")
        print("[fault] F3 netlist_export_fail ...", file=sys.stderr, flush=True)
        code, payload = apply(board, backups, cs_r2, inject="netlist_export_fail")
        err = payload.get("error") or {}
        detail = err.get("detail") or {}
        record(
            "F3",
            {
                "exit_2": code == 2,
                "code": err.get("code") == "E_NETLIST_UNAVAILABLE",
                "injected": detail.get("injected") == "netlist_export_fail",
                "zero_write": detail.get("writes") == 0 and raw_hash(board) == before_raw,
            },
            payload,
            "F3  netlist-fail        PASS  BLOCKED(2)  zero-write",
        )

        # ---- F4a external_edit_before (E5 baseline drift) ---------------------
        board, backups, before_raw = fresh("F4a")
        pristine = tmp / "F4a" / "pristine"
        shutil.copytree(BOARD, pristine)
        print("[fault] F4a external_edit_before (E5 baseline drift) ...", file=sys.stderr, flush=True)
        code, payload = apply(board, backups, cs_r2, inject="external_edit_before")
        err = payload.get("error") or {}
        detail = err.get("detail") or {}
        mdiff = _manifest_diff(pristine, board)
        record(
            "F4a",
            {
                "exit_3": code == 3,
                "code": err.get("code") == "E_BASELINE_DRIFT",
                "injected": detail.get("injected") == "external_edit_before",
                "writes_0": detail.get("writes") == 0,
                "only_marker_added": mdiff == {"added": ["external-edit.marker"], "removed": [], "changed": []},
            },
            payload,
            "F4  external-edit       PASS  drift=E_BASELINE_DRIFT / post-edit aborted, not overwritten  (also E5)",
        )

        # ---- F4b external_edit during apply (no auto-restore) ----------------
        board, backups, before_raw = fresh("F4b")
        print("[fault] F4b external_edit during apply ...", file=sys.stderr, flush=True)
        code, payload = apply(board, backups, cs_r2, inject="external_edit")
        err = payload.get("error") or {}
        detail = err.get("detail") or {}
        backup_dir = Path(str(detail.get("backupDir") or ""))
        external = detail.get("externalChanges") or {}
        record(
            "F4b",
            {
                "exit_1": code == 1,
                "code": err.get("code") == "E_CONCURRENT_MODIFICATION",
                "not_rolled_back": detail.get("rolledBack") is False,
                "terminal": detail.get("terminal") == "concurrent_modification",
                "marker_kept": (board / "external-edit.marker").is_file(),
                "backup_kept": bool(str(backup_dir)) and backup_dir.is_dir(),
                "edit_listed": "external-edit.marker" in (external.get("new") or []),
                "not_restored": raw_hash(board) != before_raw,
            },
            payload,
            "F4  external-edit(now)  PASS  E_CONCURRENT_MODIFICATION  aborted, not overwritten, backup kept",
        )

        # ---- F1 readback_mismatch --------------------------------------------
        board, backups, before_raw = fresh("F1")
        print("[fault] F1 readback_mismatch ...", file=sys.stderr, flush=True)
        code, payload = apply(board, backups, cs_r2, inject="readback_mismatch")
        err = payload.get("error") or {}
        detail = err.get("detail") or {}
        record(
            "F1",
            {
                "exit_1": code == 1,
                "code": err.get("code") == "E_READBACK_MISMATCH",
                "rolled_back": detail.get("rolledBack") is True and detail.get("terminal") == "rolled_back",
                "restored_raw": detail.get("restoredRawHash") == before_raw and raw_hash(board) == before_raw,
                "has_ops": bool(detail.get("operationsExecuted")),
            },
            payload,
            "F1  readback-mismatch   PASS  rolled_back  raw_hash identical",
        )

        # ---- E3 natural rollback on failed postconditions ---------------------
        board, backups, before_raw = fresh("E3")
        print("[fault] E3 natural rollback (T1 r1 intent_pass fails) ...", file=sys.stderr, flush=True)
        code, payload = apply(board, backups, cs_r1)
        err = payload.get("error") or {}
        detail = err.get("detail") or {}
        record(
            "E3",
            {
                "exit_1": code == 1,
                "code": err.get("code") == "E_POSTCONDITION_FAILED",
                "rolled_back": detail.get("rolledBack") is True and detail.get("terminal") == "rolled_back",
                "restored_raw": detail.get("restoredRawHash") == before_raw and raw_hash(board) == before_raw,
            },
            payload,
            "E3  rollback            PASS  restored raw_hash identical",
        )

        # ---- F5 rollback_fail (E7) -------------------------------------------
        board, backups, before_raw = fresh("F5")
        print("[fault] F5 rollback_fail (E7) ...", file=sys.stderr, flush=True)
        code, payload = apply(board, backups, cs_r1, inject="rollback_fail")
        err = payload.get("error") or {}
        detail = err.get("detail") or {}
        backup_dir = Path(str(detail.get("backupDir") or ""))
        record(
            "F5",
            {
                "exit_4": code == 4,
                "code": err.get("code") == "E_ROLLBACK_FAILED",
                "terminal": detail.get("terminal") == "rollback_failed",
                "injected": detail.get("injected") is True,
                "backup_kept": bool(str(backup_dir)) and backup_dir.is_dir() and any(backup_dir.iterdir()),
                "not_restored": raw_hash(board) != before_raw,
                "original_failure": (detail.get("changesetFailure") or {}).get("code") == "E_POSTCONDITION_FAILED",
            },
            payload,
            "F5  rollback-fail       PASS  exit=4  terminal=rollback_failed  backup kept  (also E7)",
        )

        # ---- F2 persist_timeout (degraded + directory hash proof) --------------
        board, backups, before_raw = fresh("F2")
        print("[fault] F2 persist_timeout ...", file=sys.stderr, flush=True)
        code, payload = apply(board, backups, cs_r2, inject="persist_timeout")
        degraded = payload.get("degraded") or []
        proofs = payload.get("proofs") or {}
        post = {p.get("type"): p.get("state") for p in payload.get("postconditions") or []}
        record(
            "F2",
            {
                "exit_0": code == 0,
                "committed": payload.get("ok") is True and payload.get("state") == "COMMITTED",
                "degraded_listed": any(d.get("capability") == "persist.barrier" and d.get("state") == "degraded" for d in degraded),
                "persist_degraded": (payload.get("persist") or {}).get("degraded") == "persist.barrier",
                "directory_hash_proof": (proofs.get("raw_hash") or {}).get("directoryMatchesSnapshot") is True,
                "postconditions_pass": bool(post) and all(state == "PASS" for state in post.values()),
                "changed": raw_hash(board) != before_raw,
            },
            payload,
            "F2  persist-timeout     PASS  degraded=persist.barrier  hash-verified",
        )

        if failures:
            print(f"F   fault-suite         FAIL  {len(failures)} case(s) failed: {failures}")
            return 1
        for line in lines:
            print(line)
        print(
            f"F   fault-suite         PASS  {len(records)} cases passed "
            "(F1/F2/F3/F4a/F4b/F5/F6 + E3/E5/E7 aliases)"
        )
        if args.out:
            target = Path(args.out).expanduser()
            target.mkdir(parents=True, exist_ok=True)
            (target / "fault-results.json").write_text(
                json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(f"F   artifacts           {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
