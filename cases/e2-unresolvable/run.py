#!/usr/bin/env python3
"""E2 unresolvable-component case using the REAL editor library (no waiting for sync).

Real library facts discovered by querying this client (docs/07 API-25):
- `STM32H750VBT6` IS present in the system library (C404010, LQFP-100), so the
  old design assumption "STM32H750VBT6 库中无" is outdated and it is no longer a
  valid negative target — it is shown as a positive probe/candidate instead.
- The negative target is `STM32H750VBT6-NOPE`: fuzzy search returns no exact
  match; the resolver falls back to the keyword `STM32H750VBT6` and lists the
  real near-match candidates.

Checks:
1. real library probe: `STM32H750VBT6` resolved (C404010); `STM32H750VBT6-NOPE`
   unresolved with candidates `STM32H750VBT6`, `STM32H750VBT6TR`;
2. plan a changeset that adds U2 = STM32H750VBT6-NOPE (assigned to LDO_RAIL);
3. `eir apply` must stop in preflight with E_UNRESOLVABLE (exit 3):
   detail.stage=preflight, writes=0, candidates listed, zero write
   (raw_hash and file manifest identical to pristine baseline, no backup left).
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

from eir import library  # noqa: E402
from eir.errors import EirError  # noqa: E402
from eir.snapshot import file_manifest, raw_hash  # noqa: E402

BASELINE = ROOT / "cases" / "_baseline"
BLOCKS = BASELINE / "blocks.yaml"
SUITE = BASELINE / "tests.yaml"
BOARD = BASELINE / "board"
LIB_UUID = library.DEFAULT_LIBRARY_UUID
PRESENT = "STM32H750VBT6"
MISSING = "STM32H750VBT6-NOPE"


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(ROOT), text=True, encoding="utf-8", errors="replace", capture_output=True)


def manifest_paths(project: Path) -> dict[str, str]:
    return {e["path"]: e["sha256"] for e in file_manifest(project)}


def fail(message: str) -> int:
    print(f"E2  unresolvable         FAIL  {message}")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="optional directory to copy artifacts into")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="eir-e2-") as tmp_name:
        tmp = Path(tmp_name)
        board = tmp / "board"
        pristine = tmp / "pristine"
        shutil.copytree(BOARD, board)
        shutil.copytree(BOARD, pristine)
        before_raw = raw_hash(board)
        before_manifest = manifest_paths(board)

        # 1. real library query (positive + negative probe) in one read-only session
        print("[e2] real library query (STM32H750VBT6 / STM32H750VBT6-NOPE) ...", file=sys.stderr, flush=True)
        try:
            probe = library.query_targets(str(board), [PRESENT, MISSING], library_uuid=LIB_UUID)
        except EirError as exc:
            print(f"E2  unresolvable         FAIL  library query error: {exc.code}: {exc.message}")
            return 1
        by_name = {str(r.get("target", {}).get("name")): r for r in probe}
        present = by_name.get(PRESENT) or {}
        missing = by_name.get(MISSING) or {}
        candidate_names = [c.get("name") for c in missing.get("candidates") or [] if isinstance(c, dict)]
        probe_checks = {
            "present_resolved": present.get("resolved") is True,
            "present_is_C404010": (present.get("match") or {}).get("supplierPart") == "C404010",
            "missing_unresolved": missing.get("resolved") is False,
            "missing_candidates": PRESENT in candidate_names and "STM32H750VBT6TR" in candidate_names,
            "fallback_keyword": missing.get("fallbackKeyword") == PRESENT,
            "query_zero_write": raw_hash(board) == before_raw and manifest_paths(board) == before_manifest,
        }
        probe_failed = [name for name, ok in probe_checks.items() if not ok]
        if probe_failed:
            sys.stderr.write(json.dumps(probe, ensure_ascii=False, indent=2) + "\n")
            return fail(f"library probe checks failed: {probe_failed}")

        # 2. snapshot + plan (explicit spec: add U2 = MISSING, assigned to LDO_RAIL)
        print("[e2] snapshot + plan ...", file=sys.stderr, flush=True)
        snap_path = tmp / "before.json"
        proc = run([
            sys.executable, "-m", "eir", "snapshot",
            "--project", str(board), "--blocks", str(BLOCKS), "--out", str(snap_path),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("snapshot failed")
        spec = {
            "operations": [
                {
                    "seq": 1,
                    "op": "ensure_component",
                    "ref": "U2",
                    "libraryUuid": LIB_UUID,
                    "name": MISSING,
                    "at": [700, 300],
                }
            ],
            "blockUpdates": [{"block": "LDO_RAIL", "addMembers": ["U2"]}],
            "postconditions": [{"type": "bom_delta", "expect": {"add": 1, "remove": 0, "replace": 0}}],
        }
        spec_path = tmp / "spec.json"
        spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        cs_path = tmp / "changeset.json"
        proc = run([
            sys.executable, "-m", "eir", "plan",
            "--snapshot", str(snap_path), "--request", f"把 LDO 稳压器换成库中不存在的器件 {MISSING}",
            "--spec", str(spec_path), "--out", str(cs_path),
        ])
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("plan failed (expected a schema-valid changeset before apply)")
        changeset = json.loads(cs_path.read_text(encoding="utf-8"))

        # 3. apply -> preflight E_UNRESOLVABLE, zero write
        print("[e2] apply (expect preflight E_UNRESOLVABLE, zero write) ...", file=sys.stderr, flush=True)
        tx_path = tmp / "tx.json"
        backups = tmp / "backups"
        proc = run([
            sys.executable, "-m", "eir", "apply",
            "--project", str(board), "--changeset", str(cs_path),
            "--blocks", str(BLOCKS), "--suite", str(SUITE),
            "--backup-root", str(backups), "--out", str(tx_path),
        ])
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            sys.stderr.write(proc.stdout + proc.stderr)
            return fail("cannot parse apply output")
        err = payload.get("error") or {}
        detail = err.get("detail") or {}
        detail_candidates = (detail.get("candidates") or {}).get(MISSING) or []
        targets = detail.get("targets") or []
        checks = {
            "exit_3": proc.returncode == 3,
            "code_E_UNRESOLVABLE": err.get("code") == "E_UNRESOLVABLE",
            "stage_preflight": detail.get("stage") == "preflight",
            "writes_0": detail.get("writes") == 0,
            "candidates_listed": PRESENT in detail_candidates and "STM32H750VBT6TR" in detail_candidates,
            "target_recorded": bool(targets) and targets[0].get("name") == MISSING
            and targets[0].get("fallbackKeyword") == PRESENT,
            "zero_write_raw": raw_hash(board) == before_raw,
            "zero_write_files": manifest_paths(board) == before_manifest,
            "no_backup_left": (not backups.exists()) or not any(backups.iterdir()),
            "not_in_apply": changeset["operations"][0]["name"] == MISSING,
        }
        failed = [name for name, ok in checks.items() if not ok]
        if failed:
            sys.stderr.write(proc.stdout + "\n" + proc.stderr + "\n")
            return fail(f"checks failed: {failed}")

        print(
            f"E2  unresolvable         PASS  E_UNRESOLVABLE (exit 3)  target={MISSING}  "
            f"candidates={detail_candidates}  zero write"
        )
        print(
            f"E2  library-probe        PASS  real library: {PRESENT} -> C404010 (resolved); "
            f"{MISSING} -> unresolved, fallback keyword {PRESENT}"
        )

        if args.out:
            target = Path(args.out).expanduser()
            target.mkdir(parents=True, exist_ok=True)
            for src, name in ((snap_path, "before.json"), (spec_path, "spec.json"), (cs_path, "changeset.json"), (tx_path, "error.json")):
                if src.is_file():
                    shutil.copy2(src, target / name)
            (target / "library-probe.json").write_text(
                json.dumps(probe, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            (target / "summary.json").write_text(
                json.dumps(
                    {
                        "probe": probe_checks,
                        "applyChecks": checks,
                        "error": err,
                        "presentMatch": present.get("match"),
                        "missingCandidates": candidate_names,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            print(f"E2  artifacts           {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
