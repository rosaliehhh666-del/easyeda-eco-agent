#!/usr/bin/env python3
"""Run the T1 indicator convergence case on a throwaway copy of the baseline.

1. copy cases/_baseline/board to a temp path (repo baseline is never modified);
2. run `eir loop` with the ambiguous request (no resistor mentioned);
3. assert r1 is rejected by POWER_INDICATOR.current_limit and r2 commits;
4. reset the same temp project path to baseline files and run `eir replay`.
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
SUITE = BASELINE / "tests.yaml"
BOARD = BASELINE / "board"
REQUEST = CASE_DIR / "request.md"


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(ROOT), text=True, encoding="utf-8", errors="replace", capture_output=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="optional directory to copy trajectory/report/replay artifacts into")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="eir-t1-") as tmp_name:
        tmp = Path(tmp_name)
        board = tmp / "board"
        shutil.copytree(BOARD, board)
        out_dir = tmp / "out"
        backups = tmp / "backups"

        loop_cmd = [
            sys.executable, "-m", "eir", "loop",
            "--project", str(board),
            "--blocks", str(BLOCKS),
            "--suite", str(SUITE),
            "--request-file", str(REQUEST),
            "--max-iters", "5",
            "--out", str(out_dir),
            "--backup-root", str(backups),
        ]
        print("[t1] running eir loop on temp copy (headless editor opens can take ~30s each) ...", file=sys.stderr, flush=True)
        proc = run(loop_cmd)
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + "\n" + proc.stderr)
            print("T1  indicator-loop      FAIL  loop exited non-zero")
            return 1
        try:
            summary = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            sys.stderr.write(proc.stdout + "\n")
            print(f"T1  indicator-loop      FAIL  cannot parse loop summary: {exc}")
            return 1
        rounds = summary.get("roundsDetail") or []
        if not (
            summary.get("state") == "PASSED"
            and summary.get("ok") is True
            and summary.get("rounds", 0) >= 2
            and len(rounds) >= 2
            and rounds[0].get("outcome") == "ROLLED_BACK"
            and "POWER_INDICATOR.current_limit" in (rounds[0].get("failed") or [])
            and rounds[1].get("outcome") == "COMMITTED"
            and "current_limit" in json.dumps(rounds[0].get("failed") or [], ensure_ascii=False)
        ):
            sys.stderr.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
            print("T1  indicator-loop      FAIL  unexpected loop result")
            return 1
        print(
            f"T1  indicator-loop      PASS  rounds={summary['rounds']}  "
            "r1:POWER_INDICATOR.current_limit-FAIL  r2:COMMITTED"
        )

        # Reset the SAME path to baseline files (keeps the local projectId) and replay.
        shutil.rmtree(board)
        shutil.copytree(BOARD, board)
        replay_out = tmp / "replay.json"
        replay_cmd = [
            sys.executable, "-m", "eir", "replay",
            "--project", str(board),
            "--trajectory", str(out_dir / "trajectory.json"),
            "--backup-root", str(backups),
            "--out", str(replay_out),
        ]
        print("[t1] reset temp copy to baseline and running eir replay ...", file=sys.stderr, flush=True)
        proc = run(replay_cmd)
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + "\n" + proc.stderr)
            print("T1  replay              FAIL  replay exited non-zero")
            return 1
        replay = json.loads(proc.stdout)
        if not (
            replay.get("ok") is True
            and replay.get("rounds") == 2
            and all(r.get("ok") for r in replay.get("results") or [])
        ):
            sys.stderr.write(proc.stdout + "\n")
            print("T1  replay              FAIL  unexpected replay result")
            return 1
        # Keep the trajectory/summary identical by reusing loop summary.
        print(
            f"T1  replay              PASS  rounds={replay['rounds']}  "
            "r1:ROLLED_BACK(run+diagnosis hash)  r2:COMMITTED(semantic+postconditions)"
        )

        if args.out:
            target = Path(args.out).expanduser()
            target.mkdir(parents=True, exist_ok=True)
            for name in ("trajectory.json", "report.json", "round-1.changeset.json", "round-1.result.json",
                         "round-2.changeset.json", "round-2.result.json"):
                src = out_dir / name
                if src.is_file():
                    shutil.copy2(src, target / name)
            shutil.copy2(replay_out, target / "replay.json")
            (target / "loop-summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(f"T1  artifacts           {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
