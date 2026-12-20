#!/usr/bin/env python3
"""Run the E4 / G18 non-converging case on a throwaway copy of the baseline.

Request: "把指示灯接到不存在的 12V 域。" (unresolvable on this board)

Expected loop trace (max_iters=3):
- r1: LED2 bypasses the resistor + LED1 reversed → 2 intent failures
      (current_limit + polarity) → rolled back;
- r2: partial fix (LED1 restored, LED2 bypass kept) → 1 failure (current_limit),
      failure count decreases and signature differs → continues;
- r3: wrong fix (LED1 reversed, no LED2) → 1 failure (polarity); the failure
      count did not decrease → E_NOT_CONVERGING stops the loop at round 3;
- exit code 1, notConverged=true, restored.raw_hash == baseline raw_hash,
  blockedBy=["POWER_INDICATOR.polarity"].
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


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(ROOT), text=True, encoding="utf-8", errors="replace", capture_output=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="optional directory to copy trajectory/report artifacts into")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="eir-e4-") as tmp_name:
        tmp = Path(tmp_name)
        board = tmp / "board"
        shutil.copytree(BOARD, board)
        before_raw = raw_hash(board)
        out_dir = tmp / "out"
        backups = tmp / "backups"

        loop_cmd = [
            sys.executable, "-m", "eir", "loop",
            "--project", str(board),
            "--blocks", str(BLOCKS),
            "--suite", str(SUITE),
            "--request-file", str(REQUEST),
            "--max-iters", "3",
            "--out", str(out_dir),
            "--backup-root", str(backups),
        ]
        print("[e4] running eir loop (max-iters 3) on temp copy ...", file=sys.stderr, flush=True)
        proc = run(loop_cmd)
        if proc.returncode != 1:
            sys.stderr.write(proc.stdout + "\n" + proc.stderr)
            print(f"E4  e4-no-converge     FAIL  expected exit 1 (NOT_CONVERGED), got {proc.returncode}")
            return 1
        try:
            summary = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            sys.stderr.write(proc.stdout + "\n")
            print(f"E4  e4-no-converge     FAIL  cannot parse loop summary: {exc}")
            return 1

        rounds = summary.get("roundsDetail") or []
        restored = summary.get("restored") or {}
        after_raw = raw_hash(board)
        checks = {
            "state_NOT_CONVERGED": summary.get("state") == "NOT_CONVERGED",
            "ok_false": summary.get("ok") is False,
            "notConverged_true": summary.get("notConverged") is True,
            "rounds_eq_3": summary.get("rounds") == 3 and len(rounds) == 3,
            "code_NOT_CONVERGING": summary.get("code") == "E_NOT_CONVERGING",
            "exitCode_1": summary.get("exitCode") == 1,
            "blockedBy_polarity": summary.get("blockedBy") == ["POWER_INDICATOR.polarity"],
            "all_rounds_rolled_back": all(r.get("outcome") == "ROLLED_BACK" for r in rounds),
            "r1_two_failures": set(rounds[0].get("failed") or [])
            == {"POWER_INDICATOR.current_limit", "POWER_INDICATOR.polarity"},
            "r2_one_failure": rounds[1].get("failed") == ["POWER_INDICATOR.current_limit"],
            "r3_one_failure": rounds[2].get("failed") == ["POWER_INDICATOR.polarity"],
            "restored_equal": restored.get("equal") is True,
            "restored_hash_matches": restored.get("rawHash") == before_raw and after_raw == before_raw,
        }
        failed = [name for name, ok in checks.items() if not ok]
        if failed:
            sys.stderr.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
            print(f"E4  e4-no-converge     FAIL  checks failed: {failed}")
            return 1

        print(
            f"E4  e4-no-converge     PASS  rounds=3  code=E_NOT_CONVERGING  "
            f"blocked=POWER_INDICATOR.polarity  restored.raw_hash==before"
        )
        print(
            "G20 monotonicity       PASS  r1 failures=2 (current_limit+polarity) -> "
            "r2 failures=1 (current_limit) -> r3 failures=1 (polarity, different signature) -> stop"
        )
        if args.out:
            target = Path(args.out).expanduser()
            target.mkdir(parents=True, exist_ok=True)
            for name in ("trajectory.json", "report.json", "round-1.changeset.json", "round-1.result.json",
                         "round-2.changeset.json", "round-2.result.json", "round-3.changeset.json", "round-3.result.json"):
                src = out_dir / name
                if src.is_file():
                    shutil.copy2(src, target / name)
            (target / "loop-summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(f"E4  artifacts           {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
