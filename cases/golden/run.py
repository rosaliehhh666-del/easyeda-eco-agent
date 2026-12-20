#!/usr/bin/env python3
"""Golden round-trip case (G22) on a throwaway copy of the baseline.

Runs `eir golden --project <copy> --blocks blocks.yaml --out <dir>`: read
snapshot -> write every component back unchanged -> re-read -> semantic_hash
must stay identical (raw_hash may change and is reported per file).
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
BASELINE = ROOT / "cases" / "_baseline"
BLOCKS = BASELINE / "blocks.yaml"
BOARD = BASELINE / "board"


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(ROOT), text=True, encoding="utf-8", errors="replace", capture_output=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="optional directory to copy golden.json/golden.md into")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="eir-golden-case-") as tmp_name:
        tmp = Path(tmp_name)
        board = tmp / "board"
        shutil.copytree(BOARD, board)
        out_dir = tmp / "out"
        print("[golden] running golden round-trip on temp copy ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "golden",
            "--project", str(board), "--blocks", str(BLOCKS), "--out", str(out_dir),
        ])
        try:
            report = json.loads(proc.stdout)
        except json.JSONDecodeError:
            sys.stderr.write(proc.stdout + proc.stderr)
            print("G   golden              FAIL  cannot parse golden report")
            return 1
        actions = report.get("writtenBack") or {}
        checks = {
            "exit_0": proc.returncode == 0,
            "ok": report.get("ok") is True and report.get("state") == "PASS",
            "semantic_equal": report.get("semanticEqual") is True,
            "intent_equal": (report.get("hashEquality") or {}).get("intent") is True,
            "protected_equal": (report.get("hashEquality") or {}).get("protected") is True,
            "written_all": actions.get("ok") is True and actions.get("written") == actions.get("requested") and actions.get("requested", 0) > 0,
            "save_ok": actions.get("saveOk") is True,
        }
        failed = [name for name, ok in checks.items() if not ok]
        if failed:
            sys.stderr.write(proc.stdout + "\n")
            print(f"G   golden              FAIL  checks failed: {failed}")
            return 1
        raw_files = ((report.get("rawFileDiff") or {}).get("files") or {}).get("changed") or []
        print(
            f"G   golden              PASS  semantic_hash unchanged  written={actions.get('written')}/{actions.get('requested')}  "
            f"rawEqual={report.get('rawEqual')}  rawChanged={raw_files}"
        )
        if args.out:
            target = Path(args.out).expanduser()
            target.mkdir(parents=True, exist_ok=True)
            for name in ("golden.json", "golden.md"):
                src = out_dir / name
                if src.is_file():
                    shutil.copy2(src, target / name)
            print(f"G   artifacts           {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
