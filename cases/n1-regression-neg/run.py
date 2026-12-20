#!/usr/bin/env python3
"""N1 / G13 regression negative test (offline after one snapshot).

1. snapshot a throwaway copy of the baseline (control state);
2. run the regression suite: must be 4/4 PASS (control);
3. remove C2 (LDO output 10uF) from the snapshot and recompute net identities;
4. run the regression suite again: RG-LDO must FAIL (and only RG-LDO), proving
   the suite is not "always green".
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

from eir.snapshot import net_identity  # noqa: E402

BASELINE = ROOT / "cases" / "_baseline"
BLOCKS = BASELINE / "blocks.yaml"
SUITE = BASELINE / "tests.yaml"
BOARD = BASELINE / "board"


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(ROOT), text=True, encoding="utf-8", errors="replace", capture_output=True)


def remove_component(snap: dict, ref: str) -> dict:
    """Return a copy of *snap* without *ref*; rebuild nets by endpoint set."""
    mutated = copy.deepcopy(snap)
    mutated["components"] = [c for c in mutated.get("components") or [] if c.get("ref") != ref]
    mutated["pins"] = [p for p in mutated.get("pins") or [] if p.get("ref") != ref]
    grouped: dict[str, list[str]] = {}
    for pin in mutated["pins"]:
        label = pin.get("netLabel")
        if label:
            grouped.setdefault(str(label), []).append(f"{pin['ref']}.{pin['number']}")
    nets = []
    id_by_label: dict[str, str] = {}
    for label, endpoints in sorted(grouped.items()):
        ident = net_identity(sorted(endpoints))
        id_by_label[label] = ident
        nets.append({"identity": ident, "label": label, "labels": [label], "endpoints": sorted(endpoints)})
    for pin in mutated["pins"]:
        label = pin.get("netLabel")
        pin["net"] = id_by_label.get(str(label)) if label else None
    mutated["nets"] = nets
    return mutated


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="optional directory to copy artifacts into")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="eir-n1-") as tmp_name:
        tmp = Path(tmp_name)
        board = tmp / "board"
        shutil.copytree(BOARD, board)
        snap_path = tmp / "snapshot.json"
        print("[n1] snapshot baseline copy ...", file=sys.stderr, flush=True)
        proc = run([
            sys.executable, "-m", "eir", "snapshot",
            "--project", str(board), "--blocks", str(BLOCKS), "--out", str(snap_path),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            print("N1  regression-neg      FAIL  snapshot failed")
            return 1
        snap = json.loads(snap_path.read_text(encoding="utf-8"))

        # control run: baseline must be 4/4 PASS
        control = run([
            sys.executable, "-m", "eir", "regression", "run",
            "--suite", str(SUITE), "--after", str(snap_path),
        ])
        if control.returncode != 0:
            sys.stderr.write(control.stdout + control.stderr)
            print("N1  regression-neg      FAIL  control run was not PASS (suite is broken)")
            return 1
        control_report = json.loads(control.stdout)
        if control_report.get("summary", {}).get("pass") != 4:
            print(f"N1  regression-neg      FAIL  expected 4/4 PASS on baseline, got {control_report.get('summary')}")
            return 1

        # negative run: remove C2 (LDO output capacitor)
        mutated = remove_component(snap, "C2")
        mutated_path = tmp / "snapshot-no-c2.json"
        mutated_path.write_text(json.dumps(mutated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        negative = run([
            sys.executable, "-m", "eir", "regression", "run",
            "--suite", str(SUITE), "--after", str(mutated_path),
        ])
        try:
            negative_report = json.loads(negative.stdout)
        except json.JSONDecodeError:
            sys.stderr.write(negative.stdout + negative.stderr)
            print("N1  regression-neg      FAIL  cannot parse regression report")
            return 1
        tests = {t["id"]: t["state"] for t in negative_report.get("tests") or []}
        checks = {
            "exit_1": negative.returncode == 1,
            "overall_FAIL": negative_report.get("state") == "FAIL" and negative_report.get("ok") is False,
            "RG_LDO_FAIL": tests.get("RG-LDO") == "FAIL",
            "others_PASS": all(tests.get(tid) == "PASS" for tid in ("RG-PROTECT", "RG-INDICATOR", "RG-TESTPOINT")),
            "one_failure": negative_report.get("summary", {}).get("fail") == 1,
        }
        failed = [name for name, ok in checks.items() if not ok]
        if failed:
            sys.stderr.write(negative.stdout + "\n")
            print(f"N1  regression-neg      FAIL  checks failed: {failed}")
            return 1

        print("N1  regression-neg      PASS  control 4/4 PASS; C2 removed -> RG-LDO correctly FAIL (1/4 fail, not a fake suite)")
        if args.out:
            target = Path(args.out).expanduser()
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy2(snap_path, target / "snapshot.json")
            shutil.copy2(mutated_path, target / "snapshot-no-c2.json")
            (target / "control-report.json").write_text(json.dumps(control_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            (target / "negative-report.json").write_text(json.dumps(negative_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"N1  artifacts           {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
