#!/usr/bin/env python3
"""G20 closure counterexample on a throwaway copy of the baseline.

- round 1 uses the built-in T1 template (LED2 straight across 3V3/GND) and is
  rejected by POWER_INDICATOR.current_limit → rolled back;
- round 2 supplies a schema-valid changeset that edits C1 (a component outside
  the failed assertion's dependency closure).  The loop must reject it with
  E_OUT_OF_CLOSURE *before* any write: exit code 3, state INVALID, rounds=2,
  round-2 changeset never applied, project raw hash identical to baseline.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

CASE_DIR = Path(__file__).resolve().parent
ROOT = CASE_DIR.parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eir import changeset as changeset_mod, errors, loop, planner, snapshot as snapshot_mod  # noqa: E402

BASELINE = ROOT / "cases" / "_baseline"
BLOCKS = BASELINE / "blocks.yaml"
SUITE = BASELINE / "tests.yaml"
BOARD = BASELINE / "board"
REQUEST = "在 3V3 上加一个电源指示灯。"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="optional directory to copy trajectory/report artifacts into")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="eir-g20-closure-") as tmp_name:
        tmp = Path(tmp_name)
        board = tmp / "board"
        shutil.copytree(BOARD, board)
        before_raw = snapshot_mod.raw_hash(board)
        out_dir = tmp / "out"
        backups = tmp / "backups"

        def plan_fn(base, request, *, diagnosis=None, round_no=1, changeset_id=None, **_kwargs):
            if round_no == 1:
                return planner.plan_changeset(
                    base, request, diagnosis=None, round_no=1, changeset_id=changeset_id
                )
            # Round 2: valid changeset, but C1 is outside the failing block closure.
            return {
                "schema": changeset_mod.SCHEMA,
                "changesetId": changeset_id or "CS-G20-R2",
                "round": 2,
                "request": request,
                "baseline": {
                    "projectId": base["project"]["projectId"],
                    **{k: base["hashes"][k] for k in changeset_mod.BASELINE_HASH_KEYS},
                },
                "preconditions": [{"type": "editor_active", "kind": "schematic"}],
                "operations": [
                    {"seq": 1, "op": "set_property", "ref": "C1", "properties": {"Value": "22uF"}}
                ],
                "protectedObjects": [],
                "blockUpdates": [],
                "postconditions": [],
            }

        print("[g20-closure] running loop (round 2 touches C1 outside closure) ...", file=sys.stderr, flush=True)
        report = loop.run_loop(
            board,
            REQUEST,
            blocks=str(BLOCKS),
            suite=str(SUITE),
            max_iters=3,
            plan_fn=plan_fn,
            out_dir=str(out_dir),
            backup_root=str(backups),
        )
        after_raw = snapshot_mod.raw_hash(board)
        rounds = report["trajectory"]["rounds"]
        restored = report.get("restored") or {}
        checks = {
            "exitCode_3": report.get("exitCode") == 3,
            "state_INVALID": report.get("state") == loop.INVALID,
            "code_OUT_OF_CLOSURE": report.get("code") == errors.E_OUT_OF_CLOSURE,
            "rounds_eq_2": report.get("rounds") == 2 and len(rounds) == 2,
            "r1_rolled_back": rounds[0].get("outcome", {}).get("state") == "ROLLED_BACK",
            "r2_invalid_closure": rounds[1].get("outcome", {}).get("state") == "INVALID"
            and rounds[1].get("outcome", {}).get("errorCode") == errors.E_OUT_OF_CLOSURE,
            "r2_never_applied": rounds[1].get("changeset") is None,
            "restored_equal": restored.get("equal") is True,
            "raw_unchanged": after_raw == before_raw,
        }
        failed = [name for name, ok in checks.items() if not ok]
        if failed:
            sys.stderr.write(json.dumps(report, ensure_ascii=False, indent=2, default=str)[:4000] + "\n")
            print(f"G20 closure            FAIL  checks failed: {failed}")
            return 1
        print(
            "G20 closure            PASS  r1 ROLLED_BACK -> r2 E_OUT_OF_CLOSURE rejected before apply "
            "(changeset=None, exit=3, zero write)"
        )
        if args.out:
            target = Path(args.out).expanduser()
            target.mkdir(parents=True, exist_ok=True)
            for name in ("trajectory.json", "report.json", "round-1.changeset.json", "round-1.result.json"):
                src = out_dir / name
                if src.is_file():
                    shutil.copy2(src, target / name)
            (target / "loop-summary.json").write_text(
                json.dumps(
                    {
                        "state": report.get("state"),
                        "code": report.get("code"),
                        "exitCode": report.get("exitCode"),
                        "rounds": report.get("rounds"),
                        "restored": restored,
                        "round2Outcome": rounds[1].get("outcome"),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            print(f"G20 artifacts          {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
