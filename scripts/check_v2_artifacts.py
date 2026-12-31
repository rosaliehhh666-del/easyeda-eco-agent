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
    for num, title_kw in (
        ("27", "双引擎"),
        ("28", "分发"),
        ("29", "规则模板市场"),
        ("30", "写入执行器"),
        ("31", "签核包"),
        ("32", "定位"),
    ):
        matches = sorted((root / "docs").glob(f"{num}-*.md"))
        if not matches:
            problems.append(f"docs/{num}-*.md missing")
            continue
        if matches[0].name not in readme_text:
            problems.append(f"README index does not list {matches[0].name}")
        if title_kw not in matches[0].name:
            problems.append(f"docs/{num} filename should mention {title_kw}")
    return _check("docs-index", not problems, "; ".join(problems) or "README indexes docs/27–docs/32")


def _check_rules_market(root: Path) -> dict[str, Any]:
    problems: list[str] = []
    index_path = root / "templates" / "rules" / "market" / "index.json"
    rules_dir = root / "templates" / "rules"
    script = root / "scripts" / "rule_market.py"
    page = root / "docs" / "rules-market.html"
    for path, label in ((index_path, "templates/rules/market/index.json"), (script, "scripts/rule_market.py"), (page, "docs/rules-market.html")):
        if not path.is_file():
            problems.append(f"{label} missing")
    if index_path.is_file():
        try:
            registry = json.loads(_read(index_path))
        except Exception as exc:  # noqa: BLE001
            registry = {}
            problems.append(f"market index invalid JSON: {exc}")
        if registry.get("schema") != "delta-rule-registry/v1":
            problems.append("market index schema != delta-rule-registry/v1")
        packs = registry.get("packs") or []
        if not packs:
            problems.append("market index has no packs")
        for pack in packs:
            pack_path = rules_dir / str(pack.get("path") or "")
            if not pack_path.is_file():
                problems.append(f"pack file missing: {pack.get('path')}")
                continue
            import hashlib

            actual = hashlib.sha256(pack_path.read_bytes()).hexdigest()
            if actual != str(pack.get("sha256") or "").lower():
                problems.append(f"sha256 mismatch for {pack.get('id')} (re-run rule_market.py build-index)")
            if page.is_file() and str(pack.get("id")) not in _read(page):
                problems.append(f"static market page does not list {pack.get('id')}")
    return _check("rules-market", not problems, "; ".join(problems) or "registry, checksum, installer and static page ok")


def _check_write_executor(root: Path) -> dict[str, Any]:
    script = root / "scripts" / "cloud_write_executor.py"
    tests = root / "tests" / "test_cloud_write_executor.py"
    doc = root / "docs" / "30-写入执行器与整体升级说明.md"
    problems: list[str] = []
    if not script.is_file():
        problems.append("scripts/cloud_write_executor.py missing")
    else:
        text = _read(script)
        for needle in ("delta-temp-", "property_level_restore_only", "notATransaction", "--allow-write"):
            if needle not in text:
                problems.append(f"executor missing safeguard marker '{needle}'")
    if not tests.is_file():
        problems.append("tests/test_cloud_write_executor.py missing")
    if not doc.is_file() or "未执行" not in _read(doc):
        problems.append("docs/30 missing or does not state real write is unverified")
    return _check(
        "write-executor",
        not problems,
        "; ".join(problems) or "executor present with guardrails; docs state real cloud write unverified (disabled by default)",
    )


def _check_signoff_pack(root: Path) -> dict[str, Any]:
    script = root / "scripts" / "signoff_pack.py"
    ps1 = root / "scripts" / "signoff.ps1"
    tests = root / "tests" / "test_signoff_pack.py"
    problems: list[str] = []
    if not script.is_file():
        problems.append("scripts/signoff_pack.py missing")
    else:
        text = _read(script)
        for needle in (
            'ALLOWED_GATEWAY_TOOLS = {"eda_context", "eda_script", "eda_check", "eda_project"}',
            '"writeToolsCalled": 0',
            '"cloudWrites": 0',
            "skipped",
        ):
            if needle not in text:
                problems.append(f"signoff_pack.py missing marker {needle!r}")
    if not ps1.is_file():
        problems.append("scripts/signoff.ps1 missing")
    if not tests.is_file():
        problems.append("tests/test_signoff_pack.py missing")
    return _check(
        "signoff-pack",
        not problems,
        "; ".join(problems) or "read-only signoff pack present with gateway tool allowlist and honest skipped items",
    )


def _check_selection_audit(root: Path) -> dict[str, Any]:
    script = root / "scripts" / "cloud_selection_audit.py"
    tests = root / "tests" / "test_selection_audit.py"
    problems: list[str] = []
    if not script.is_file():
        problems.append("scripts/cloud_selection_audit.py missing")
    else:
        text = _read(script)
        for needle in ('"cloudWrites": 0', '"basicLibrary": "not_verified"', "no guessing", "no designators"):
            if needle not in text:
                problems.append(f"cloud_selection_audit.py missing marker {needle!r}")
    if not tests.is_file():
        problems.append("tests/test_selection_audit.py missing")
    return _check(
        "selection-audit",
        not problems,
        "; ".join(problems) or "selection audit present with zero-write boundary, not_verified basic library and no-guess selection handling",
    )


def _check_local_bridge(root: Path) -> dict[str, Any]:
    script = root / "scripts" / "delta_local_bridge.py"
    tests = root / "tests" / "test_delta_local_bridge.py"
    problems: list[str] = []
    if not script.is_file():
        problems.append("scripts/delta_local_bridge.py missing")
    else:
        text = _read(script)
        for needle in (
            "127.0.0.1",
            "secrets.compare_digest",
            "HttpOnly",
            "SameSite=Strict",
            "X-Delta-CSRF",
            "ALLOWED_ACTIONS = {\"audit\", \"fix_preview\", \"signoff\"}",
            "doCrossProbeSelect",
            "zoom_to_selected",
        ):
            if needle not in text:
                problems.append(f"delta_local_bridge.py missing marker {needle!r}")
    if not tests.is_file():
        problems.append("tests/test_delta_local_bridge.py missing")
    audit_script = root / "scripts" / "cloud_readonly_audit.py"
    fix_script = root / "scripts" / "cloud_fix_preview.py"
    if not audit_script.is_file() or "data-ref=" not in _read(audit_script):
        problems.append("cloud_readonly_audit.py lacks data-ref locate attributes")
    if not fix_script.is_file() or "data-ref=" not in _read(fix_script):
        problems.append("cloud_fix_preview.py lacks data-ref locate attributes")
    return _check(
        "local-bridge",
        not problems,
        "; ".join(problems) or "paired loopback bridge present (cookie+CSRF+Origin / bearer+CSRF) with view-only locate markers",
    )


def _check_extension_package(root: Path) -> dict[str, Any]:
    import hashlib
    import re

    ext_dir = root / "easyeda-extension"
    problems: list[str] = []
    manifest_path = ext_dir / "extension.json"
    src_path = ext_dir / "src" / "index.ts"
    release = ext_dir / "release" / "delta-eco-agent_v0.1.0.eext"
    sums = ext_dir / "release" / "SHA256SUMS"
    readme = ext_dir / "README.md"
    for path, label in (
        (manifest_path, "easyeda-extension/extension.json"),
        (src_path, "easyeda-extension/src/index.ts"),
        (ext_dir / "images" / "logo.png", "easyeda-extension/images/logo.png"),
        (release, "easyeda-extension/release/delta-eco-agent_v0.1.0.eext"),
        (sums, "easyeda-extension/release/SHA256SUMS"),
        (readme, "easyeda-extension/README.md"),
    ):
        if not path.is_file():
            problems.append(f"{label} missing")
    if manifest_path.is_file() and src_path.is_file():
        try:
            manifest = json.loads(_read(manifest_path))
        except Exception as exc:  # noqa: BLE001
            manifest = {}
            problems.append(f"extension.json invalid JSON: {exc}")
        src = _read(src_path)
        if manifest.get("name") != "delta-eco-agent":
            problems.append("extension name must be delta-eco-agent")
        if not re.fullmatch(r"[0-9a-f]{32}", str(manifest.get("uuid") or "")):
            problems.append("extension uuid must be 32 lowercase hex chars")
        for page in ("home", "sch"):
            groups = [m for m in (manifest.get("headerMenus") or {}).get(page, []) if m.get("title") == "Delta"]
            if not groups:
                problems.append(f"headerMenus.{page} lacks Delta menu")
                continue
            for item in groups[0].get("menuItems") or []:
                fn = str(item.get("registerFn") or "")
                if not re.search(rf"export (async )?function {re.escape(fn)}\(", src):
                    problems.append(f"menu handler '{fn}' is not exported in src/index.ts")
    if release.is_file() and sums.is_file():
        expected = _read(sums).split()[0] if _read(sums).split() else ""
        actual = hashlib.sha256(release.read_bytes()).hexdigest()
        if expected != actual:
            problems.append("extension .eext SHA-256 does not match SHA256SUMS")
    if readme.is_file():
        text = _read(readme)
        if "尚未在 EDA 扩展管理器中人工导入加载验证" not in text:
            problems.append("extension README must state in-EDA import is not yet verified")
        if "不调用 `eda_order`" not in text:
            problems.append("extension README must keep the eda_order red line")
    return _check(
        "extension-package",
        not problems,
        "; ".join(problems) or "extension manifest/handlers/.eext checksum ok; README states in-EDA import is unverified",
    )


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
    missing = [
        kw
        for kw in (
            "cloud_readonly_audit.py",
            "cloud_fix_preview.py",
            "rule_pack.py",
            "rule_market.py",
            "cloud_write_executor.py",
            "signoff_pack.py",
            "cloud_selection_audit.py",
            "delta_local_bridge.py",
            "easyeda-extension",
            "check_v2_artifacts.py",
            "红线",
        )
        if kw not in text
    ]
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
        _check_rules_market(base),
        _check_write_executor(base),
        _check_signoff_pack(base),
        _check_selection_audit(base),
        _check_local_bridge(base),
        _check_extension_package(base),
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
