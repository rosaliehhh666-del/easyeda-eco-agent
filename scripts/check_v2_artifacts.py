#!/usr/bin/env python3
"""Offline checks for Delta V2 artifacts: licenses, dual-engine claims,
rule packs, distribution templates, docs index and release manifest.

Read-only and offline (no network, no EasyEDA connection). Exit code 0 when
every check passes, 1 otherwise. Output: `V2-ARTIFACTS OK checks=N failed=0`.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "v2-artifacts-check/v1"

FORBIDDEN_CLAIMS = [
    "支持云端事务",
    "云端事务回滚",
    "云端逐字节回滚",
    "一键自动修复",
]

NEGATION_MARKERS = ("不要", "不得", "不提供", "不能", "禁止", "避免", "不是", "不写", "未出现")
NEGATED_SECTION_MARKERS = ("不要写", "不可用", "禁止", "避开")

DISTRIBUTION_TEMPLATES = [
    "release-notes-v2.md",
    "submission-update.md",
    "community-post.md",
    "rule-pack-proposal.md",
    "media-kit.md",
]

DUAL_ENGINE_TEMPLATES = [
    "engine-capabilities.yaml",
    "audit-summary.schema.json",
    "reconcile-report.md",
]


def _load_rule_pack(root: Path):
    script = root / "scripts" / "rule_pack.py"
    spec = importlib.util.spec_from_file_location("rule_pack_for_check", script)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {script}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _check(cid: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"id": cid, "ok": bool(ok), "detail": detail}


def _check_license(root: Path) -> dict[str, Any]:
    lic = root / "LICENSE"
    notice = root / "NOTICE"
    problems = []
    if not lic.is_file():
        problems.append("LICENSE missing")
    else:
        text = _read(lic)
        if "Apache License" not in text or "Version 2.0, January 2004" not in text:
            problems.append("LICENSE does not contain Apache-2.0 text")
    if not notice.is_file() or "easyeda-eco-agent" not in _read(notice):
        problems.append("NOTICE missing or does not mention easyeda-eco-agent")
    return _check("license-and-notice", not problems, "; ".join(problems) or "Apache-2.0 LICENSE + NOTICE present")


def _check_contributing(root: Path) -> dict[str, Any]:
    path = root / "CONTRIBUTING.md"
    if not path.is_file():
        return _check("contributing", False, "CONTRIBUTING.md missing")
    text = _read(path)
    missing = [kw for kw in ("Apache-2.0", "rule_pack.py", "check_v2_artifacts.py") if kw not in text]
    return _check("contributing", not missing, "missing: " + ", ".join(missing) if missing else "CONTRIBUTING.md present")


def _check_dual_engine(root: Path) -> dict[str, Any]:
    problems: list[str] = []
    base = root / "templates" / "dual-engine"
    for name in DUAL_ENGINE_TEMPLATES:
        if not (base / name).is_file():
            problems.append(f"missing templates/dual-engine/{name}")
    caps_path = base / "engine-capabilities.yaml"
    if caps_path.is_file():
        try:
            caps = yaml.safe_load(_read(caps_path)) or {}
        except Exception as exc:  # noqa: BLE001
            caps = {}
            problems.append(f"engine-capabilities.yaml parse error: {exc}")
        if caps.get("schema") != "delta-dual-engine/v1":
            problems.append("schema != delta-dual-engine/v1")
        engines = caps.get("engines") or {}
        local = (engines.get("local-eprj3-tx") or {}).get("capabilities") or {}
        cloud = (engines.get("cloud-gateway-readonly") or {}).get("capabilities") or {}
        for key in ("write_transaction", "three_proofs", "byte_rollback", "offline_replay"):
            if local.get(key) is not True:
                problems.append(f"local.{key} must be true")
        for key in ("read_snapshot", "all_schematic_pages", "baseline_diff", "protected_refs", "fix_preview"):
            if cloud.get(key) is not True:
                problems.append(f"cloud.{key} must be true")
        for key in ("write_transaction", "three_proofs", "byte_rollback", "offline_replay", "cloud_write"):
            if cloud.get(key) is not False:
                problems.append(f"cloud.{key} must be false")
        cloud_writes = (engines.get("cloud-gateway-readonly") or {}).get("writes") or {}
        if cloud_writes.get("write_executor_enabled") is not False:
            problems.append("cloud.writes.write_executor_enabled must be false")
        forbidden = (caps.get("claims") or {}).get("forbidden") or []
        if not forbidden:
            problems.append("claims.forbidden must be non-empty")
    doc26 = root / "docs" / "26-云端工程网关接入升级说明.md"
    if not doc26.is_file() or "不提供云端事务" not in _read(doc26).replace("*", "").replace("`", ""):
        problems.append("docs/26 missing or lacks the no-cloud-transaction boundary sentence")
    return _check("dual-engine-capabilities", not problems, "; ".join(problems) or "capability matrix + schema + docs/26 boundary consistent")


def _check_audit_schema(root: Path) -> dict[str, Any]:
    path = root / "templates" / "dual-engine" / "audit-summary.schema.json"
    if not path.is_file():
        return _check("audit-summary-schema", False, "schema file missing")
    try:
        data = json.loads(_read(path))
    except Exception as exc:  # noqa: BLE001
        return _check("audit-summary-schema", False, f"invalid JSON: {exc}")
    required = set(data.get("required") or [])
    need = {"schema", "mode", "scope", "readOnly", "cloudWrites", "components", "nets"}
    missing = sorted(need - required)
    consts_ok = (data.get("properties") or {}).get("cloudWrites", {}).get("const") == 0
    return _check(
        "audit-summary-schema",
        not missing and consts_ok,
        ("missing required: " + ", ".join(missing)) if missing else ("cloudWrites const != 0" if not consts_ok else "schema ok"),
    )


def _check_rule_pack(root: Path) -> dict[str, Any]:
    try:
        mod = _load_rule_pack(root)
        packs, errors, files = mod.load_packs(root / "templates" / "rules" / "official")
    except Exception as exc:  # noqa: BLE001
        return _check("rule-pack", False, f"rule_pack load error: {exc}")
    if errors:
        return _check("rule-pack", False, "; ".join(errors))
    total = sum(len(p.get("rules") or []) for p in packs)
    return _check("rule-pack", bool(packs) and total >= 8, f"packs={len(packs)} rules={total} files={len(files)}")


def _forbidden_hits(text: str) -> list[str]:
    """Return forbidden claim phrases used affirmatively.

    Lines inside "不要写 / 不可用" sections, or lines carrying a negation
    marker, are boundary statements rather than claims and are ignored.
    """
    hits: list[str] = []
    skip_section = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            skip_section = any(marker in stripped for marker in NEGATED_SECTION_MARKERS)
            continue
        if skip_section:
            continue
        if any(marker in line for marker in NEGATION_MARKERS):
            continue
        for phrase in FORBIDDEN_CLAIMS:
            if phrase in line:
                hits.append(phrase)
    return sorted(set(hits))


def _check_distribution(root: Path) -> dict[str, Any]:
    base = root / "templates" / "distribution"
    problems: list[str] = []
    found = 0
    for name in DISTRIBUTION_TEMPLATES:
        path = base / name
        if not path.is_file() or path.stat().st_size < 200:
            problems.append(f"missing/short templates/distribution/{name}")
            continue
        found += 1
        for phrase in _forbidden_hits(_read(path)):
            problems.append(f"{name} contains forbidden claim '{phrase}'")
    return _check("distribution-templates", not problems, "; ".join(problems) or f"{found} templates present, no forbidden claims")


def _check_docs_index(root: Path) -> dict[str, Any]:
    readme = root / "README.md"
    problems: list[str] = []
    if not readme.is_file():
        return _check("docs-index", False, "README.md missing")
    readme_text = _read(readme)
    for num, title_kw in (("27", "双引擎"), ("28", "分发")):
        matches = sorted((root / "docs").glob(f"{num}-*.md"))
        if not matches:
            problems.append(f"docs/{num}-*.md missing")
            continue
        if matches[0].name not in readme_text:
            problems.append(f"README index does not list {matches[0].name}")
        if title_kw not in matches[0].name:
            problems.append(f"docs/{num} filename should mention {title_kw}")
    return _check("docs-index", not problems, "; ".join(problems) or "README indexes docs/27 and docs/28")


def _check_manifest_videos(root: Path) -> dict[str, Any]:
    path = root / "docs" / "release-manifest.json"
    if not path.is_file():
        return _check("manifest-videos", False, "docs/release-manifest.json missing")
    try:
        data = json.loads(_read(path))
    except Exception as exc:  # noqa: BLE001
        return _check("manifest-videos", False, f"invalid JSON: {exc}")
    videos = data.get("videos") or []
    problems: list[str] = []
    if len(videos) < 4:
        problems.append(f"expected >=4 registered videos, got {len(videos)}")
    for v in videos:
        sha = str(v.get("sha256") or "")
        if not re.fullmatch(r"[0-9A-Fa-f]{64}", sha):
            problems.append(f"bad sha256 for {v.get('file')}")
        if v.get("uploaded") not in (True, False):
            problems.append(f"uploaded flag missing for {v.get('file')}")
    return _check(
        "manifest-videos",
        not problems,
        "; ".join(problems) or f"videos={len(videos)} sha256 format ok (final_tag={data.get('final_tag')})",
    )


def _check_release_checklist(root: Path) -> dict[str, Any]:
    path = root / "templates" / "release-checklist.md"
    if not path.is_file():
        return _check("release-checklist", False, "templates/release-checklist.md missing")
    text = _read(path)
    missing = [kw for kw in ("cloud_readonly_audit.py", "cloud_fix_preview.py", "rule_pack.py", "check_v2_artifacts.py", "红线") if kw not in text]
    return _check("release-checklist", not missing, "missing: " + ", ".join(missing) if missing else "checklist covers V1+V2 commands and red lines")


def run_checks(root: Path | None = None) -> dict[str, Any]:
    base = Path(root) if root else ROOT
    checks = [
        _check_license(base),
        _check_contributing(base),
        _check_dual_engine(base),
        _check_audit_schema(base),
        _check_rule_pack(base),
        _check_distribution(base),
        _check_docs_index(base),
        _check_manifest_videos(base),
        _check_release_checklist(base),
    ]
    failed = [c for c in checks if not c["ok"]]
    return {
        "schema": SCHEMA,
        "readOnlyCheck": True,
        "ok": not failed,
        "counts": {"checks": len(checks), "passed": len(checks) - len(failed), "failed": len(failed)},
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline validation for Delta V2 templates and distribution materials.")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, default=None, help="write JSON report to this path")
    parser.add_argument("--json", action="store_true", help="print JSON instead of the one-line summary")
    args = parser.parse_args(argv)
    report = run_checks(args.root)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    c = report["counts"]
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report["ok"]:
        print(f"V2-ARTIFACTS OK checks={c['checks']} failed=0" + (f" out={args.out}" if args.out else ""))
    else:
        for item in report["checks"]:
            if not item["ok"]:
                print(f"V2-ARTIFACTS FAIL {item['id']}: {item['detail']}", file=sys.stderr)
        print(f"V2-ARTIFACTS FAILED checks={c['checks']} failed={c['failed']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
