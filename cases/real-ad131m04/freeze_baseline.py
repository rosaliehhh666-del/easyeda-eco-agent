#!/usr/bin/env python3
"""Freeze baseline provenance hashes for real-ad131m04 without committing the board files.

Generates cases/real-ad131m04/baseline/manifest.json containing:
- Source .epro2 file name, byte size, and SHA-256 (logical label only, no personal local paths)
- Converted .eprj3 raw hash and per-file hashes (relative paths)
- Snapshot hashes from before.json (if present)
- Case config file hashes (blocks.yaml, tests.yaml, spec*, expected_changes*)
- eir package version (from pyproject.toml) and LCEDA Pro client version
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

CASE_DIR = Path(__file__).resolve().parent
ROOT = CASE_DIR.parents[1]
DEFAULT_BOARD = ROOT / ".eir_tmp" / "real-boards" / "AD131M04"
DEFAULT_BEFORE = ROOT / ".eir_tmp" / "real-ad131m04-out-v2" / "before.json"
DEFAULT_OUT = CASE_DIR / "baseline" / "manifest.json"
CASE_FILES = [
    "request.md",
    "blocks.yaml",
    "tests.yaml",
    "spec.json",
    "expected_changes.yaml",
    "spec-candidate-a.json",
    "expected_changes_a.yaml",
    "run.py",
    "verify_negative.py",
    "verify_rollback.py",
    "freeze_baseline.py",
    "run_llm.py",
    "request-llm.md",
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return f"sha256:{h.hexdigest()}"


def hash_project_dir(project_dir: Path) -> tuple[str, list[dict[str, object]]]:
    files: list[dict[str, object]] = []
    for p in sorted(project_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(project_dir).as_posix()
        files.append({
            "path": rel,
            "size": p.stat().st_size,
            "sha256": sha256_file(p),
        })
    canonical = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    raw_hash = f"sha256:{hashlib.sha256(canonical).hexdigest()}"
    return raw_hash, files


def read_eir_version() -> str:
    pyproject = ROOT / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    return str(data.get("project", {}).get("version", "unknown"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, help="path to source AD131M04.epro2 (not recorded verbatim)")
    parser.add_argument("--project", default=str(DEFAULT_BOARD), help="path to local .eprj3 folder")
    parser.add_argument("--before", default=str(DEFAULT_BEFORE), help="path to baseline before.json snapshot")
    parser.add_argument("--client-version", default="4.1.128", help="LCEDA Pro client version")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="output manifest.json path")
    args = parser.parse_args()

    src_epro2 = Path(args.source).expanduser().resolve()
    board_dir = Path(args.project).expanduser().resolve()
    before_path = Path(args.before).expanduser().resolve()
    out_path = Path(args.out).expanduser().resolve()

    if not src_epro2.is_file():
        print(f"ERROR: source .epro2 not found: {src_epro2}", file=sys.stderr)
        return 1
    if not board_dir.is_dir():
        print(f"ERROR: local .eprj3 folder not found: {board_dir}", file=sys.stderr)
        return 1

    dir_raw_hash, dir_files = hash_project_dir(board_dir)
    snapshot_info: dict[str, object] = {}
    if before_path.is_file():
        before = json.loads(before_path.read_text(encoding="utf-8"))
        snapshot_info = {
            "hashes": before.get("hashes", {}),
            "components": len(before.get("components", [])),
            "pins": len(before.get("pins", [])),
            "nets": len(before.get("nets", [])),
            "warnings": len((before.get("provenance") or {}).get("warnings") or []),
            "capturedAt": (before.get("provenance") or {}).get("capturedAt"),
            "files": before.get("files", []),
        }

    case_hashes: dict[str, str] = {}
    for name in CASE_FILES:
        p = CASE_DIR / name
        if p.is_file():
            case_hashes[name] = sha256_file(p)

    manifest = {
        "schema": "baseline-manifest/v1",
        "case": "real-ad131m04",
        "frozenAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "eirVersion": read_eir_version(),
        "clientVersion": args.client_version,
        "boardCommittedToGit": False,
        "sourceEpro2": {
            "logicalPath": f"<LOCAL_PCB_DIR>/{src_epro2.name}",
            "name": src_epro2.name,
            "size": src_epro2.stat().st_size,
            "sha256": sha256_file(src_epro2),
        },
        "convertedProject": {
            "logicalPath": ".eir_tmp/real-boards/AD131M04",
            "manifestRawSha256": dir_raw_hash,
            "fileCount": len(dir_files),
            "files": dir_files,
        },
        "snapshot": snapshot_info,
        "caseFiles": case_hashes,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"FROZEN {out_path.relative_to(ROOT).as_posix()}  files={len(dir_files)} case_files={len(case_hashes)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
