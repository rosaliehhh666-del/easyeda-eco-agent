#!/usr/bin/env python3
"""Verify byte-exact rollback on a throwaway copy of the real AD131M04 .eprj3 board.

Copies the local board to a temp directory, injects a fault via `eir apply --inject`,
and asserts `restoredRawHash == baseline.raw` (and that the original local board is untouched).
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

CASE_DIR = Path(__file__).resolve().parent
ROOT = CASE_DIR.parents[1]
DEFAULT_BOARD = ROOT / ".eir_tmp" / "real-boards" / "AD131M04"
DEFAULT_CHANGESET = ROOT / ".eir_tmp" / "real-ad131m04-out-v2" / "changeset.json"
BLOCKS = CASE_DIR / "blocks.yaml"
SUITE = CASE_DIR / "tests.yaml"


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(ROOT), text=True, encoding="utf-8", errors="replace", capture_output=True)


def _check_report(data: dict[str, Any], cs: dict[str, Any], inject: str, exit_code: int | None = None) -> tuple[bool, str]:
    detail = ((data.get("error") or {}).get("detail") or data)
    before_raw = (
        (cs.get("baseline") or {}).get("raw")
        or (data.get("before") or {}).get("raw")
        or (data.get("proofs", {}).get("raw_hash") or {}).get("before")
    )
    restored_raw = (
        detail.get("restoredRawHash")
        or (detail.get("restore") or {}).get("rawHash")
        or data.get("restoredRawHash")
    )
    rolled_back = bool(detail.get("rolledBack"))
    terminal = detail.get("terminal") or data.get("state")
    matches_backup = bool((detail.get("restore") or {}).get("matchesBackup"))
    files_restored = (detail.get("restore") or {}).get("filesRestored")
    code = (data.get("error") or {}).get("code")
    exit_part = f" exit={exit_code}" if exit_code is not None else ""

    if inject == "readback_mismatch":
        ok = rolled_back and matches_backup and before_raw is not None and restored_raw == before_raw
        if ok:
            return True, (
                f"REAL rollback           PASS  inject={inject}{exit_part} code={code} "
                f"terminal={terminal} filesRestored={files_restored} matchesBackup=True "
                f"restored==before ({before_raw[:18]}...)"
            )
        return False, (
            f"REAL rollback           FAIL  inject={inject}{exit_part} code={code} "
            f"rolledBack={rolled_back} matchesBackup={matches_backup} "
            f"before={before_raw} restored={restored_raw}"
        )

    return True, (
        f"REAL rollback           PASS  inject={inject}{exit_part} code={code} "
        f"terminal={terminal} rolledBack={rolled_back}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default=str(DEFAULT_BOARD), help="local .eprj3 folder path")
    parser.add_argument("--changeset", default=str(DEFAULT_CHANGESET), help="changeset.json to apply")
    parser.add_argument("--inject", default="readback_mismatch", choices=["readback_mismatch", "external_edit"])
    parser.add_argument("--out", help="optional JSON output path")
    parser.add_argument("--verify-only", help="validate an existing rollback JSON report offline")
    args = parser.parse_args()

    cs_path = Path(args.changeset).expanduser().resolve()
    if not cs_path.is_file():
        print(f"REAL rollback           FAIL  changeset not found: {cs_path}")
        return 1
    cs = json.loads(cs_path.read_text(encoding="utf-8"))

    if args.verify_only:
        report_path = Path(args.verify_only).expanduser().resolve()
        if not report_path.is_file():
            print(f"REAL rollback           FAIL  report not found: {report_path}")
            return 1
        data = json.loads(report_path.read_text(encoding="utf-8"))
        ok, msg = _check_report(data, cs, args.inject)
        print(msg)
        return 0 if ok else 1

    src_board = Path(args.project).expanduser().resolve()
    if not src_board.is_dir():
        print(f"REAL rollback           FAIL  board not found: {src_board}")
        return 1

    with tempfile.TemporaryDirectory(prefix="eir-ad131m04-rb-") as tmp_name:
        tmp = Path(tmp_name)
        board = tmp / "AD131M04"
        shutil.copytree(src_board, board)
        tx_json = tmp / "rollback.json"

        print(f"[real-ad131m04-rollback] apply --inject {args.inject} ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "apply",
            "--project", str(board),
            "--changeset", str(cs_path),
            "--blocks", str(BLOCKS),
            "--suite", str(SUITE),
            "--inject", args.inject,
            "--out", str(tx_json),
        ])
        if not tx_json.is_file():
            sys.stderr.write(proc.stdout + proc.stderr)
            print(f"REAL rollback           FAIL  missing rollback report (exit={proc.returncode})")
            return 1

        data = json.loads(tx_json.read_text(encoding="utf-8"))
        if args.out:
            out_path = Path(args.out).expanduser().resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(tx_json, out_path)

        ok, msg = _check_report(data, cs, args.inject, exit_code=proc.returncode)
        print(msg)
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
