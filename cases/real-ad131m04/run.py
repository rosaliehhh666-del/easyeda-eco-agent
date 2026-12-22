#!/usr/bin/env python3
"""Run the real-board AD131M04 ECO case on a throwaway copy of the local .eprj3 board.

Request: "把 AD131M04 的 SPI 串阻 R9–R14 从 33Ω 统一调整为 22Ω；保护连接器 J5 及 SMA1–SMA4 的封装不被改动。"

Default board location (gitignored local conversion from D:/dpj/PCB/AD131M04.epro2):
    .eir_tmp/real-boards/AD131M04

Pass --project <path> to override.

Flow: snapshot (with blocks.yaml) -> plan (--spec spec.json) -> apply (transaction) ->
verify --trace --out (reports + junit + three proofs).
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
DEFAULT_BOARD = ROOT / ".eir_tmp" / "real-boards" / "AD131M04"
BLOCKS = CASE_DIR / "blocks.yaml"
REQUEST = CASE_DIR / "request.md"
SPEC = CASE_DIR / "spec.json"
SUITE = CASE_DIR / "tests.yaml"
TARGET_REFS = ["R9", "R10", "R11", "R12", "R13", "R14"]
PROTECTED_REFS = ["J5", "SMA1", "SMA2", "SMA3", "SMA4"]


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(ROOT), text=True, encoding="utf-8", errors="replace", capture_output=True)


def fail(message: str) -> int:
    print(f"REAL real-ad131m04      FAIL  {message}")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default=str(DEFAULT_BOARD), help="local .eprj3 folder path for AD131M04")
    parser.add_argument("--out", help="optional directory to copy artifacts into")
    args = parser.parse_args()

    src_board = Path(args.project).expanduser().resolve()
    if not src_board.exists():
        return fail(f"board not found: {src_board}")

    with tempfile.TemporaryDirectory(prefix="eir-ad131m04-") as tmp_name:
        tmp = Path(tmp_name)
        board = tmp / "AD131M04"
        shutil.copytree(src_board, board)
        before_json = tmp / "before.json"
        cs_json = tmp / "changeset.json"
        tx_json = tmp / "tx.json"
        verify_out = tmp / "verify-out"

        # 1. snapshot before (with blocks.yaml)
        print("[real-ad131m04] snapshot before ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "snapshot",
            "--project", str(board), "--blocks", str(BLOCKS), "--out", str(before_json),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("snapshot failed")
        before = json.loads(before_json.read_text(encoding="utf-8"))

        # 2. plan (explicit spec.json: R9-R14 33Ω -> 22Ω)
        print("[real-ad131m04] plan ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "plan",
            "--snapshot", str(before_json),
            "--request-file", str(REQUEST),
            "--spec", str(SPEC),
            "--changeset-id", "CS-REAL-AD131M04-R1",
            "--out", str(cs_json),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("plan failed")

        # 3. apply (transaction on throwaway copy)
        print("[real-ad131m04] apply (R9-R14: 33Ω -> 22Ω) ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "apply",
            "--project", str(board),
            "--changeset", str(cs_json),
            "--blocks", str(BLOCKS),
            "--suite", str(SUITE),
            "--out", str(tx_json),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("apply failed")
        tx = json.loads(tx_json.read_text(encoding="utf-8"))
        if tx.get("state") != "COMMITTED":
            return fail(f"unexpected tx state: {tx.get('state')}")

        # 4. verify --trace
        print("[real-ad131m04] verify --trace ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "verify",
            "--project", str(board),
            "--baseline", str(before_json),
            "--changeset", str(cs_json),
            "--blocks", str(BLOCKS),
            "--suite", str(SUITE),
            "--trace",
            "--out", str(verify_out),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("verify failed")
        report = json.loads((verify_out / "report.json").read_text(encoding="utf-8"))
        if report.get("state") != "PASS":
            return fail(f"unexpected verify state: {report.get('state')}")

        # 5. copy artifacts if requested
        if args.out:
            out_dir = Path(args.out).expanduser().resolve()
            out_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(before_json, out_dir / "before.json")
            shutil.copy2(cs_json, out_dir / "changeset.json")
            shutil.copy2(tx_json, out_dir / "tx.json")
            if (out_dir / "verify").exists():
                shutil.rmtree(out_dir / "verify")
            shutil.copytree(verify_out, out_dir / "verify")

        print(
            f"REAL real-ad131m04      PASS  comps={len(before.get('components', []))} "
            f"edited={','.join(TARGET_REFS)} protected={','.join(PROTECTED_REFS)} "
            f"tx={tx.get('state')} verify={report.get('state')}"
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
