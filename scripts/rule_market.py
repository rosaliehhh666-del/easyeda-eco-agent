#!/usr/bin/env python3
"""Delta rule template market (v1): build a machine-readable registry,
list / search / inspect / install rule packs with SHA-256 verification,
and render a self-contained static market page.

Design boundaries:
- The "market" is a static registry JSON shipped in this repository (and
  servable from any URL, e.g. GitHub raw). No hosted service is required.
- Installing a pack only writes the YAML file plus `installed.json` into
  the caller-chosen `--dest` directory; it never modifies the repository.
- Every pack is validated with `scripts/rule_pack.py` and checksum-verified
  before installation; a checksum mismatch aborts the install.
- Rule packs only declare predicates over existing `audit_summary.json`
  fields; they cannot execute code or introduce new checks.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import importlib.util
import json
import sys
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parents[1]
RULES_DIR = ROOT / "templates" / "rules"
DEFAULT_REGISTRY = RULES_DIR / "market" / "index.json"
DEFAULT_BASE_URL = "https://raw.githubusercontent.com/rosaliehhh666-del/easyeda-eco-agent/main/templates/rules/"
REGISTRY_SCHEMA = "delta-rule-registry/v1"
INSTALLED_SCHEMA = "delta-rule-installed/v1"


class RuleMarketError(RuntimeError):
    pass


def _load_rule_pack():
    script = ROOT / "scripts" / "rule_pack.py"
    spec = importlib.util.spec_from_file_location("rule_pack_for_market", script)
    if spec is None or spec.loader is None:
        raise RuleMarketError(f"cannot load {script}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_url(value: str) -> bool:
    return value.startswith("http://") or value.startswith("https://")


def _pack_files(rules_dir: Path) -> list[Path]:
    files = []
    for pattern in ("*.yaml", "*.yml"):
        files.extend(rules_dir.rglob(pattern))
    result = []
    for p in files:
        rel_parts = p.relative_to(rules_dir).parts
        if "market" in rel_parts or "installed" in rel_parts:
            continue
        result.append(p)
    return sorted(set(result))


def build_index(rules_dir: Path = RULES_DIR, base_url: str = DEFAULT_BASE_URL, updated: str | None = None) -> dict[str, Any]:
    rule_pack = _load_rule_pack()
    packs: list[dict[str, Any]] = []
    for file in _pack_files(rules_dir):
        raw = file.read_bytes()
        try:
            import yaml

            parsed = yaml.safe_load(raw.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise RuleMarketError(f"{file}: YAML parse error: {exc}") from exc
        errors = rule_pack.validate_pack(parsed, str(file))
        if errors:
            raise RuleMarketError("; ".join(errors))
        rel = file.relative_to(rules_dir).as_posix()
        tags = sorted({str(t) for rule in parsed["rules"] for t in (rule.get("tags") or [])})
        packs.append(
            {
                "id": parsed["id"],
                "version": str(parsed["version"]),
                "title": parsed["title"],
                "description": str(parsed.get("description") or ""),
                "path": rel,
                "sha256": _sha256_hex(raw),
                "rulesCount": len(parsed["rules"]),
                "engines": list(parsed.get("engines") or []),
                "requiresSchema": parsed.get("requires_schema"),
                "license": parsed.get("license"),
                "maintainers": list(parsed.get("maintainers") or []),
                "tags": tags,
            }
        )
    ids = [p["id"] for p in packs]
    if len(ids) != len(set(ids)):
        raise RuleMarketError("duplicate pack id in registry source directory")
    return {
        "schema": REGISTRY_SCHEMA,
        "updated": updated or date.today().isoformat(),
        "baseUrl": base_url,
        "packs": sorted(packs, key=lambda p: p["id"]),
    }


def load_registry(registry: str | Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (registry, context) where context has base_url or base_dir."""
    ref = str(registry)
    if is_url(ref):
        try:
            with urllib.request.urlopen(ref, timeout=15) as resp:  # noqa: S310 - explicit http(s) registry
                body = resp.read().decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            raise RuleMarketError(f"cannot fetch registry {ref}: {exc}") from exc
        ctx: dict[str, Any] = {"url": ref, "base": None}
    else:
        path = Path(registry)
        if not path.is_file():
            raise RuleMarketError(f"registry not found: {path}")
        body = path.read_text(encoding="utf-8")
        ctx = {"url": None, "base": path}
    try:
        data = json.loads(body)
    except Exception as exc:  # noqa: BLE001
        raise RuleMarketError(f"registry is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != REGISTRY_SCHEMA:
        raise RuleMarketError(f"registry schema must be '{REGISTRY_SCHEMA}'")
    if not isinstance(data.get("packs"), list):
        raise RuleMarketError("registry.packs must be a list")
    if ctx["url"] is None:
        base_path: Path = ctx["base"]
        ctx["rules_dir"] = base_path.parent.parent if base_path.parent.name == "market" else base_path.parent
    return data, ctx


def _fetch_pack_bytes(pack: dict[str, Any], registry: dict[str, Any], ctx: dict[str, Any]) -> bytes:
    if ctx.get("url"):
        base = registry.get("baseUrl") or urljoin(ctx["url"], ".")
        src = urljoin(base, str(pack["path"]))
        try:
            with urllib.request.urlopen(src, timeout=20) as resp:  # noqa: S310 - explicit http(s) pack source
                return resp.read()
        except Exception as exc:  # noqa: BLE001
            raise RuleMarketError(f"cannot fetch pack {pack['id']} from {src}: {exc}") from exc
    src_path = Path(ctx["rules_dir"]) / str(pack["path"])
    if not src_path.is_file():
        raise RuleMarketError(f"pack file not found for {pack['id']}: {src_path}")
    return src_path.read_bytes()


def _find_pack(registry: dict[str, Any], pack_id: str) -> dict[str, Any]:
    for pack in registry.get("packs", []):
        if pack.get("id") == pack_id:
            return pack
    raise RuleMarketError(f"pack not found in registry: {pack_id}")


def verify_and_read_pack(pack: dict[str, Any], registry: dict[str, Any], ctx: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    raw = _fetch_pack_bytes(pack, registry, ctx)
    actual = _sha256_hex(raw)
    expected = str(pack.get("sha256") or "").lower()
    if actual != expected:
        raise RuleMarketError(
            f"checksum mismatch for {pack['id']}: registry={expected[:16]}… actual={actual[:16]}…"
        )
    import yaml

    parsed = yaml.safe_load(raw.decode("utf-8"))
    rule_pack = _load_rule_pack()
    errors = rule_pack.validate_pack(parsed, f"registry:{pack['id']}")
    if errors:
        raise RuleMarketError("; ".join(errors))
    if parsed.get("id") != pack.get("id"):
        raise RuleMarketError(f"pack id mismatch: registry={pack.get('id')} file={parsed.get('id')}")
    if str(parsed.get("version")) != str(pack.get("version")):
        raise RuleMarketError(
            f"pack version mismatch: registry={pack.get('version')} file={parsed.get('version')}"
        )
    return raw, parsed


def selected_packs(registry: dict[str, Any], query: str | None = None) -> list[dict[str, Any]]:
    packs = list(registry.get("packs") or [])
    if query:
        q = query.lower()
        packs = [
            p
            for p in packs
            if q in str(p.get("id", "")).lower()
            or q in str(p.get("title", "")).lower()
            or q in str(p.get("description", "")).lower()
            or any(q in str(t).lower() for t in (p.get("tags") or []))
        ]
    return sorted(packs, key=lambda p: p["id"])


def install_pack(
    registry_ref: str | Path,
    pack_id: str,
    dest: Path,
    force: bool = False,
    now: str | None = None,
) -> dict[str, Any]:
    registry, ctx = load_registry(registry_ref)
    pack = _find_pack(registry, pack_id)
    raw, _parsed = verify_and_read_pack(pack, registry, ctx)
    digest = _sha256_hex(raw)
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / f"{pack_id}.yaml"
    meta_path = dest / "installed.json"
    meta: dict[str, Any] = {"schema": INSTALLED_SCHEMA, "installed": {}}
    if meta_path.is_file():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("installed"), dict):
                meta = loaded
                meta["schema"] = INSTALLED_SCHEMA
        except Exception:  # noqa: BLE001 - rebuild broken metadata
            pass
    existing = meta["installed"].get(pack_id)
    if target.exists():
        existing_bytes = target.read_bytes()
        if _sha256_hex(existing_bytes) == digest:
            meta["installed"][pack_id] = {
                "version": str(pack["version"]),
                "sha256": digest,
                "installedAt": (existing or {}).get("installedAt") or now or datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "source": str(registry_ref),
            }
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return {"id": pack_id, "version": str(pack["version"]), "sha256": digest, "path": str(target), "status": "unchanged"}
        if not force:
            raise RuleMarketError(
                f"{target} already exists with different content; pass --force to overwrite"
            )
    target.write_bytes(raw)
    meta["installed"][pack_id] = {
        "version": str(pack["version"]),
        "sha256": digest,
        "installedAt": now or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": str(registry_ref),
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"id": pack_id, "version": str(pack["version"]), "sha256": digest, "path": str(target), "status": "installed"}


def render_market_page(registry: dict[str, Any]) -> str:
    esc = html.escape
    cards = []
    for p in selected_packs(registry):
        tags = "".join(f'<span class="tag">{esc(str(t))}</span>' for t in (p.get("tags") or []))
        install_cmd = f"python scripts/rule_market.py install {p['id']} --dest .eir_tmp/rules-installed"
        cards.append(
            f"""<section class="card">
  <div class="head"><h2>{esc(str(p.get('title') or p['id']))}</h2><span class="ver">v{esc(str(p.get('version')))}</span></div>
  <p class="id"><code>{esc(str(p['id']))}</code> · {int(p.get('rulesCount') or 0)} 条规则 · {esc(str(p.get('license') or '未标注'))}</p>
  <p class="desc">{esc(str(p.get('description') or ''))}</p>
  <div class="tags">{tags}</div>
  <p class="meta">引擎：{esc(', '.join(p.get('engines') or []) or '—')} ｜ 依赖摘要：<code>{esc(str(p.get('requiresSchema') or '—'))}</code></p>
  <p class="meta">SHA-256：<code>{esc(str(p.get('sha256') or '')[:16])}…</code>（安装时校验完整值）</p>
  <pre>{esc(install_cmd)}</pre>
</section>"""
        )
    body = "\n".join(cards) or "<p>暂无规则包。</p>"
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Delta · 规则模板市场（只读规则包）</title>
<style>
:root {{ --bg:#f6f7f9; --card:#ffffff; --ink:#1c2430; --muted:#5b6777; --line:#dde2ea; --acc:#0b63c5; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--ink); font:15px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif; }}
main {{ max-width:920px; margin:0 auto; padding:32px 20px 48px; }}
h1 {{ margin:0 0 6px; font-size:26px; }}
.sub {{ color:var(--muted); margin:0 0 22px; }}
.banner {{ background:#fff8e6; border:1px solid #ecd9a6; border-radius:8px; padding:10px 14px; color:#5a4716; margin-bottom:22px; font-size:13.5px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px 18px; margin-bottom:14px; }}
.head {{ display:flex; justify-content:space-between; gap:12px; align-items:baseline; }}
h2 {{ margin:0; font-size:18px; }}
.ver {{ color:var(--acc); font-weight:600; }}
.id {{ color:var(--muted); margin:4px 0 8px; font-size:13.5px; }}
.desc {{ margin:0 0 10px; }}
.tags {{ display:flex; flex-wrap:wrap; gap:6px; margin-bottom:8px; }}
.tag {{ background:#eef4fc; color:#0b4f9c; border-radius:999px; padding:2px 9px; font-size:12px; }}
.meta {{ color:var(--muted); font-size:13px; margin:4px 0; }}
pre {{ background:#0f1720; color:#dbe7f3; border-radius:8px; padding:10px 12px; overflow-x:auto; font-size:12.5px; margin:10px 0 0; }}
code {{ font-family:Consolas,"SFMono-Regular",monospace; }}
footer {{ color:var(--muted); font-size:12.5px; margin-top:24px; border-top:1px solid var(--line); padding-top:12px; }}
</style>
</head>
<body>
<main>
  <h1>Delta · 规则模板市场</h1>
  <p class="sub">声明式只读规则包索引 ｜ 更新日期：{esc(str(registry.get('updated') or ''))} ｜ 共 {len(registry.get('packs') or [])} 个包</p>
  <div class="banner">规则包只对 <code>audit_summary.json</code> 已有字段做确定性谓词判断，不执行代码、不写入工程、不新增检查算法；所有候选均需工程师人工确认。索引为静态 JSON（<code>templates/rules/market/index.json</code>），可经 GitHub raw / 任意静态托管在线读取；本页自包含、无外链脚本。</div>
  {body}
  <footer>由 <code>scripts/rule_market.py build-page</code> 生成 ｜ 校验：<code>python scripts/rule_market.py list --json</code> ｜ 边界：云端只读链不提供云端事务/回滚；写入执行器默认禁用。</footer>
</main>
</body>
</html>
"""


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    parser = argparse.ArgumentParser(description="Delta rule template market (registry / install / static page).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build-index", help="scan rule packs and write registry JSON")
    p_build.add_argument("--rules-dir", type=Path, default=RULES_DIR)
    p_build.add_argument("--out", type=Path, default=DEFAULT_REGISTRY)
    p_build.add_argument("--base-url", default=DEFAULT_BASE_URL)
    p_build.add_argument("--updated", default=None)

    p_list = sub.add_parser("list", help="list packs in a registry")
    p_list.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    p_list.add_argument("--query", default=None)
    p_list.add_argument("--json", action="store_true")

    p_search = sub.add_parser("search", help="search packs by id/title/description/tag")
    p_search.add_argument("query")
    p_search.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    p_search.add_argument("--json", action="store_true")

    p_info = sub.add_parser("info", help="show one pack entry")
    p_info.add_argument("pack_id")
    p_info.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    p_info.add_argument("--json", action="store_true")

    p_install = sub.add_parser("install", help="verify and install a pack into --dest")
    p_install.add_argument("pack_id")
    p_install.add_argument("--dest", type=Path, required=True)
    p_install.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    p_install.add_argument("--force", action="store_true")
    p_install.add_argument("--json", action="store_true")

    p_page = sub.add_parser("build-page", help="render the self-contained static market page")
    p_page.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    p_page.add_argument("--out", type=Path, default=ROOT / "docs" / "rules-market.html")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "build-index":
            registry = build_index(args.rules_dir, args.base_url, args.updated)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"RULE-MARKET INDEX OK packs={len(registry['packs'])} out={args.out}")
            return 0
        if args.cmd in ("list", "search"):
            registry, _ctx = load_registry(args.registry)
            packs = selected_packs(registry, args.query)
            if args.json:
                _print_json({"schema": registry["schema"], "updated": registry.get("updated"), "packs": packs})
            else:
                print(f"RULE-MARKET packs={len(packs)} updated={registry.get('updated')}")
                for p in packs:
                    print(f"  {p['id']}  v{p['version']}  rules={p.get('rulesCount')}  tags={','.join(p.get('tags') or [])}  {p['title']}")
            return 0
        if args.cmd == "info":
            registry, _ctx = load_registry(args.registry)
            pack = _find_pack(registry, args.pack_id)
            if args.json:
                _print_json(pack)
            else:
                for key in ("id", "version", "title", "description", "rulesCount", "engines", "requiresSchema", "license", "tags", "sha256", "path", "maintainers"):
                    print(f"{key}: {pack.get(key)}")
            return 0
        if args.cmd == "install":
            result = install_pack(args.registry, args.pack_id, args.dest, force=args.force)
            if args.json:
                _print_json(result)
            else:
                print(f"RULE-MARKET {result['status'].upper()} id={result['id']} version={result['version']} sha256={result['sha256'][:16]} path={result['path']}")
            return 0
        if args.cmd == "build-page":
            registry, _ctx = load_registry(args.registry)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(render_market_page(registry), encoding="utf-8")
            print(f"RULE-MARKET PAGE OK packs={len(registry.get('packs') or [])} out={args.out}")
            return 0
    except RuleMarketError as exc:
        print(f"RULE-MARKET ERROR {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
