#!/usr/bin/env python3
"""Offline anomaly cases E1/E6 plus natural-language boundary requests.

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
            ("E1", "把这块板改成四层板，并重新布局", "E_NOT_SUPPORTED", "out-of-scope request", False),
            ("E6", "在 3V3 上加一个电源指示灯（不声明块）", "E_ORPHAN_COMPONENT", "orphan new component", False),
            ("NL1", "把R1改小一点。", "E_NOT_SUPPORTED", "ambiguous target value", False),
            ("NL2", "把R1改成10。", "E_NOT_SUPPORTED", "ambiguous unit", False),
            ("NL3", "把R999改成2k。", "E_NOT_SUPPORTED", "unknown target", False),
            ("NL4", "把R1从1k改成2k，同时保持1k不变。", "E_NOT_SUPPORTED", "conflicting values", False),
            ("NL5", "把电路优化一下。", "E_NOT_SUPPORTED", "underspecified request", False),
            ("NL6", "确认电路无误，不做任何改动。", "E_NOT_SUPPORTED", "no-op request", False),
            ("NL7", "在3V3上加一个电源指示灯，但不要增加任何器件。", "E_NOT_SUPPORTED", "contradictory component constraint", True),
            ("NL8", "在3V3上加一个电源指示灯，但不增加电阻。", "E_NOT_SUPPORTED", "forbidden current-limit resistor", True),
            ("NL9", "在3V3上加一个电源指示灯，不要限流电阻。", "E_NOT_SUPPORTED", "forbidden current-limit resistor", True),
            ("NL10", "在3V3上加一个电源指示灯，不要再加电阻。", "E_NOT_SUPPORTED", "forbidden current-limit resistor", True),
            ("NL11", "在3V3上加一个电源指示灯，但不使用限流电阻。", "E_NOT_SUPPORTED", "forbidden current-limit resistor", True),
            ("NL12", "把J1的封装换小一点。", "E_NOT_SUPPORTED", "protected-target request", False),
        ]
        artifacts: dict[str, dict] = {}
        for cid, request, expected_code, label, clarification in cases:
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
            if clarification:
                checks["requires_clarification"] = (err.get("detail") or {}).get("requiresClarification") is True
            failed = [name for name, ok in checks.items() if not ok]
            if failed:
                sys.stderr.write(proc.stdout + proc.stderr)
                print(f"{cid}  {label:<20} FAIL  checks failed: {failed}")
                return 1
            artifacts[cid] = {
                "request": request,
                "category": label,
                "exitCode": proc.returncode,
                "error": err,
                "checks": checks,
            }
            print(f"{cid}  {label:<20} PASS  {expected_code} (exit 3, operations=[], zero write)")

        if args.out:
            target = Path(args.out).expanduser()
            target.mkdir(parents=True, exist_ok=True)
            (target / "anomalies.json").write_text(json.dumps(artifacts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"E1/E6/NL artifacts      {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
