#!/usr/bin/env python3
"""Offline anomaly cases E1 (out-of-scope) and E6 (orphan component).

Both use the real baseline snapshot (taken from a throwaway copy) and the CLI
`eir plan`, which must reject the request with exit code 3 and produce no
changeset file (zero write to the project).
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
BOARD = BASELINE / "board"


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(ROOT), text=True, encoding="utf-8", errors="replace", capture_output=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="optional directory to copy artifacts into")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="eir-e1-e6-") as tmp_name:
        tmp = Path(tmp_name)
        board = tmp / "board"
        shutil.copytree(BOARD, board)
        before_raw = raw_hash(board)
        snap_path = tmp / "snapshot.json"
        print("[anomalies] snapshot baseline copy ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "snapshot",
            "--project", str(board), "--blocks", str(BLOCKS), "--out", str(snap_path),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            print("E1/E6 anomalies         FAIL  snapshot failed")
            return 1

        cases = [
            ("E1", "把这块板改成四层板，并重新布局", "E_NOT_SUPPORTED", "out-of-scope request"),
            ("E6", "在 3V3 上加一个电源指示灯（不声明块）", "E_ORPHAN_COMPONENT", "orphan new component"),
        ]
        artifacts: dict[str, dict] = {}
        for cid, request, expected_code, label in cases:
            out_cs = tmp / f"{cid.lower()}-changeset.json"
            proc = run([
                sys.executable, "-m", "eir", "plan",
                "--snapshot", str(snap_path), "--request", request, "--out", str(out_cs),
            ])
            try:
                payload = json.loads(proc.stdout)
            except json.JSONDecodeError:
                sys.stderr.write(proc.stdout + proc.stderr)
                print(f"{cid}  {label:<20} FAIL  cannot parse plan output")
                return 1
            err = payload.get("error") or {}
            checks = {
                "exit_3": proc.returncode == 3,
                "code": err.get("code") == expected_code,
                "no_changeset": not out_cs.exists(),
                "zero_write": raw_hash(board) == before_raw,
            }
            failed = [name for name, ok in checks.items() if not ok]
            if failed:
                sys.stderr.write(proc.stdout + proc.stderr)
                print(f"{cid}  {label:<20} FAIL  checks failed: {failed}")
                return 1
            artifacts[cid] = {"request": request, "exitCode": proc.returncode, "error": err}
            print(f"{cid}  {label:<20} PASS  {expected_code} (exit 3, operations=[], zero write)")

        if args.out:
            target = Path(args.out).expanduser()
            target.mkdir(parents=True, exist_ok=True)
            (target / "anomalies.json").write_text(json.dumps(artifacts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"E1/E6 artifacts         {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
