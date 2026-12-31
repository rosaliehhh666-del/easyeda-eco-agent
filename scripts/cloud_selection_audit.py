#!/usr/bin/env python3
"""Delta V2.1 selection-scoped read-only audit ("选中即查").

Reads the current EasyEDA canvas selection via `eda_context` (or explicit
`--refs`) and checks only the selected components against the read-only
document netlist: footprint / 3D model / MPN / supplier part / voltage hint /
optional read-only library candidates.

Safety:
- Zero writes: only `eda_context`, read-only `eda_script(getNetlistFile)` and
  optional `eda_library search_devices` are called. It never switches pages,
  never saves, never opens dialogs.
- If the selection carries no designators (e.g. type=Region), the tool exits 3
  instead of guessing; use explicit `--refs` or select components on canvas.
- "basicLibrary" is reported as `not_verified`: the gateway does not expose a
  verified basic-library flag. Library candidates are read-only suggestions and
  never mean electrical equivalence.
"""
from __future__ import annotations

import argparse
import html
import importlib.util
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BRIDGE = Path.home() / ".easyeda-gateway" / "bridge.mjs"
SCHEMA = "selection-audit/v1"
VOLTAGE_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*V(?![a-zA-Z])")
DNP_SENTINELS = {"dnp", "nc", "n/a", "na", "-"}


class SelectionError(RuntimeError):
    def __init__(self, message: str, code: int = 3) -> None:
        super().__init__(message)
        self.code = code


def _load_audit_mod():
    script = ROOT / "scripts" / "cloud_readonly_audit.py"
    spec = importlib.util.spec_from_file_location("cloud_readonly_audit_for_selection", script)
    if spec is None or spec.loader is None:
        raise SelectionError(f"cannot load {script}", 2)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_bridge(bridge: Path, tool: str, args: dict[str, Any], timeout: int = 180) -> Any:
    cmd = ["node", str(bridge), "call", tool, json.dumps(args, ensure_ascii=False)]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    if res.returncode != 0:
        raise SelectionError(f"bridge call {tool} failed (exit {res.returncode}): {res.stderr or res.stdout}", 2)
    try:
        data = json.loads(res.stdout)
    except Exception as exc:  # noqa: BLE001
        raise SelectionError(f"bridge call {tool} returned non-JSON: {exc}", 2) from exc
    if isinstance(data, dict) and data.get("status") == "error":
        raise SelectionError(f"bridge call {tool} error: {data.get('error')}", 2)
    return data


def refs_from_selection(context: dict[str, Any]) -> list[str]:
    """Extract component designators from an eda_context payload (best effort)."""
    raw = context.get("selection")
    items = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
    refs: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        designator = item.get("designator") or item.get("Designator")
        if isinstance(designator, str) and designator.strip():
            refs.append(designator.strip())
            continue
        # only trust `name` when the selection entry is explicitly a component/part
        typ = str(item.get("type") or "").lower()
        name = item.get("name")
        if isinstance(name, str) and name.strip() and ("component" in typ or "part" in typ):
            refs.append(name.strip())
    out: list[str] = []
    for r in refs:
        if r not in out:
            out.append(r)
    return out


def normalize_refs(refs: list[str]) -> list[str]:
    out: list[str] = []
    for r in refs:
        for part in str(r).replace("，", ",").split(","):
            p = part.strip()
            if p and p not in out:
                out.append(p)
    return out


def _is_dnp(value: str) -> bool:
    text = value.strip().lower()
    return text in DNP_SENTINELS or text.startswith("dnp")


def voltage_hint(component: dict[str, Any]) -> dict[str, Any]:
    """Extract a voltage token from the nominal value; informational only."""
    value = str(component.get("value") or "")
    match = VOLTAGE_RE.search(value)
    return {"raw": value or None, "voltage": (match.group(1) + "V") if match else None, "informationalOnly": True}


def build_selection_audit(
    netlist_text: str,
    refs: list[str],
    *,
    source: str,
    project_name: str = "cloud-project",
    page: str | None = None,
    library_search: int = 0,
    max_queries: int = 6,
    search_fn: Callable[[str, int], list[dict[str, Any]]] | None = None,
    audit_mod: Any = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    mod = audit_mod or _load_audit_mod()
    wanted = normalize_refs(refs)
    if not wanted:
        raise SelectionError("no designators to audit; select components or pass --refs", 3)
    snapshot, desync_all = mod.parse_protel2_netlist(netlist_text, project_name=project_name, page=page)
    by_ref = {c["ref"]: c for c in snapshot.get("components") or []}
    found_refs = [r for r in wanted if r in by_ref]
    missing_refs = [r for r in wanted if r not in by_ref]
    if not found_refs:
        raise SelectionError(
            "none of the requested designators were found in the read-only netlist: " + ", ".join(wanted),
            4,
        )
    selected = [by_ref[r] for r in found_refs]
    desync_refs = {d.get("ref") for d in desync_all}
    mpn_candidates, missing_proc = mod._analyze_consistency(selected)
    mpn_refs: dict[str, list[str]] = {}
    for cand in mpn_candidates:
        for ref in cand.get("refs") or []:
            mpn_refs.setdefault(ref, []).append(str(cand.get("manufacturerPart") or ""))
    missing_by_ref = {m["ref"]: m for m in missing_proc}
    nets = snapshot.get("nets") or []

    # Optional read-only library candidates for selected components missing procurement fields.
    candidates: list[dict[str, Any]] = []
    queries: list[str] = []
    search_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
    if library_search > 0 and search_fn is not None:
        for comp in selected:
            miss = missing_by_ref.get(comp["ref"])
            if not miss:
                continue
            value = str(comp.get("value") or "").strip()
            footprint = str(comp.get("footprint") or "").strip()
            if _is_dnp(value) or not value:
                candidates.append({"ref": comp["ref"], "status": "skipped", "reason": "DNP/empty value"})
                continue
            if len(queries) >= max_queries:
                candidates.append({"ref": comp["ref"], "status": "needs_manual_input", "reason": "max_queries reached"})
                continue
            key = (value, footprint)
            if key not in search_cache:
                query = f"{value} {footprint}".strip()
                try:
                    search_cache[key] = search_fn(query, library_search) or []
                    queries.append(query)
                except Exception as exc:  # noqa: BLE001 - read-only search must not abort audit
                    search_cache[key] = []
                    candidates.append({"ref": comp["ref"], "status": "search_failed", "reason": str(exc)})
                    continue
            cands = search_cache[key]
            picked = []
            for c in cands[:library_search]:
                picked.append(
                    {
                        "supplierPart": c.get("supplierId") or c.get("supplierPart"),
                        "manufacturerPart": c.get("name") or c.get("manufacturerPart"),
                        "footprint": c.get("footprint"),
                        "description": c.get("description"),
                    }
                )
            candidates.append(
                {
                    "ref": comp["ref"],
                    "query": f"{value} {footprint}".strip(),
                    "status": "candidate_found" if picked else "needs_manual_input",
                    "candidates": picked,
                    "note": "read-only library suggestion; human confirmation required; not an equivalence claim",
                }
            )

    rows: list[dict[str, Any]] = []
    for comp in selected:
        ref = comp["ref"]
        meta = comp.get("cloudMeta") or {}
        missing = missing_by_ref.get(ref)
        findings: list[str] = []
        if ref in desync_refs:
            findings.append("footprint_desync_candidate")
        if not (comp.get("manufacturerPart") or "").strip():
            findings.append("missing_manufacturer_part")
        if not (comp.get("supplierPart") or "").strip():
            findings.append("missing_supplier_part")
        if not (meta.get("model3DTitle") or "").strip():
            findings.append("missing_3d_model")
        if ref in mpn_refs:
            findings.append("mpn_multi_value_in_selection")
        pin_nets = [n.get("label") for n in nets if any(str(ep).startswith(ref + ".") for ep in (n.get("endpoints") or []))]
        rows.append(
            {
                "ref": ref,
                "page": comp.get("page"),
                "value": comp.get("value"),
                "valueNorm": comp.get("valueNorm"),
                "footprint": comp.get("footprint"),
                "manufacturerPart": comp.get("manufacturerPart"),
                "supplierPart": comp.get("supplierPart"),
                "model3DTitle": meta.get("model3DTitle"),
                "supplierFootprint": meta.get("supplierFootprint"),
                "voltageHint": voltage_hint(comp),
                "nets": pin_nets,
                "checks": {
                    "footprint": "candidate_desync" if ref in desync_refs else "ok",
                    "model3d": "present" if (meta.get("model3DTitle") or "").strip() else "missing",
                    "mpn": "missing" if not (comp.get("manufacturerPart") or "").strip() else "present",
                    "supplierPart": "missing" if not (comp.get("supplierPart") or "").strip() else "present",
                    "basicLibrary": "not_verified",
                    "missingFields": (missing or {}).get("missing", []),
                },
                "findings": findings,
            }
        )
    count = lambda key, value: sum(1 for r in rows if r["checks"].get(key) == value)  # noqa: E731
    return {
        "schema": SCHEMA,
        "generatedAt": generated_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "readOnly": True,
        "cloudWrites": 0,
        "mode": "live" if source == "eda_context" else "explicit_refs",
        "selectionSource": source,
        "scope": "selected_refs_current_document",
        "projectName": snapshot.get("project", {}).get("name") or project_name,
        "requestedRefs": wanted,
        "foundRefs": found_refs,
        "missingRefs": missing_refs,
        "summary": {
            "selected": len(rows),
            "found": len(found_refs),
            "missing": len(missing_refs),
            "missingMpn": count("mpn", "missing"),
            "missingSupplierPart": count("supplierPart", "missing"),
            "missing3d": count("model3d", "missing"),
            "footprintDesync": count("footprint", "candidate_desync"),
            "mpnMultiValue": sum(1 for r in rows if "mpn_multi_value_in_selection" in r["findings"]),
            "libraryQueries": len(queries),
            "libraryCandidates": sum(1 for c in candidates if c.get("status") == "candidate_found"),
            "basicLibraryVerified": 0,
        },
        "components": rows,
        "libraryCandidates": candidates,
        "warnings": [
            "Checks are read-only candidates for engineer review; not an electrical equivalence or basic-library verdict.",
            "basicLibrary is reported as not_verified: the gateway returns no verified basic-library flag.",
            "MPN multi-value is evaluated within the selected components only.",
        ],
    }


def render_html(report: dict[str, Any]) -> str:
    esc = html.escape
    rows = []
    for r in report.get("components") or []:
        findings = ", ".join(r.get("findings") or []) or "—"
        rows.append(
            "<tr>"
            f"<td><strong>{esc(str(r['ref']))}</strong></td>"
            f"<td>{esc(str(r.get('page') or ''))}</td>"
            f"<td>{esc(str(r.get('value') or ''))}</td>"
            f"<td>{esc(str(r.get('footprint') or ''))}</td>"
            f"<td>{esc(str(r.get('manufacturerPart') or '—'))}</td>"
            f"<td>{esc(str(r.get('supplierPart') or '—'))}</td>"
            f"<td>{esc(str(r.get('model3DTitle') or '—'))}</td>"
            f"<td>{esc(str((r.get('voltageHint') or {}).get('voltage') or '—'))}</td>"
            f"<td>{esc(findings)}</td>"
            "</tr>"
        )
    s = report.get("summary") or {}
    cards = "".join(
        f'<div class="card"><div class="lbl">{esc(str(k))}</div><div class="val">{esc(str(v))}</div></div>'
        for k, v in (
            ("选中器件", s.get("selected", 0)),
            ("未找到", s.get("missing", 0)),
            ("缺 MPN", s.get("missingMpn", 0)),
            ("缺立创料号", s.get("missingSupplierPart", 0)),
            ("缺 3D 模型", s.get("missing3d", 0)),
            ("封装失步候选", s.get("footprintDesync", 0)),
            ("库候选", s.get("libraryCandidates", 0)),
        )
    )
    cand_rows = "".join(
        f"<tr><td>{esc(str(c.get('ref')))}</td><td>{esc(str(c.get('status')))}</td>"
        f"<td>{esc(str(c.get('query') or ''))}</td>"
        f"<td>{esc(', '.join(str(x.get('supplierPart') or '') for x in (c.get('candidates') or [])) or '—')}</td></tr>"
        for c in report.get("libraryCandidates") or []
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Delta · 选中即查 · {esc(str(report.get('projectName') or ''))}</title>
<style>
body{{font:14px/1.55 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;margin:0;background:#f6f7f9;color:#1c2430}}
main{{max-width:1100px;margin:0 auto;padding:24px 18px 40px}}
h1{{font-size:22px;margin:0 0 4px}} .sub{{color:#5b6777;margin:0 0 16px}}
.cards{{display:flex;flex-wrap:wrap;gap:10px;margin-bottom:16px}}
.card{{background:#fff;border:1px solid #dde2ea;border-radius:8px;padding:10px 14px;min-width:110px}}
.lbl{{color:#5b6777;font-size:12px}} .val{{font-size:20px;font-weight:600}}
table{{width:100%;border-collapse:collapse;background:#fff;border:1px solid #dde2ea;border-radius:8px;overflow:hidden;margin-bottom:16px}}
th,td{{text-align:left;padding:8px 10px;border-bottom:1px solid #e9edf3;font-size:13px;vertical-align:top}}
th{{background:#eef2f7}} footer{{color:#5b6777;font-size:12.5px;border-top:1px solid #dde2ea;padding-top:10px}}
</style></head><body><main>
<h1>Delta · 选中即查（只读）</h1>
<p class="sub">项目：{esc(str(report.get('projectName') or ''))} ｜ 来源：{esc(str(report.get('selectionSource')))} ｜ 范围：当前文档选中位号 ｜ 写入次数：<strong>{esc(str(report.get('cloudWrites', 0)))}</strong></p>
<div class="cards">{cards}</div>
<h2>选中器件</h2>
<table><thead><tr><th>位号</th><th>页</th><th>标称值</th><th>封装</th><th>MPN</th><th>立创料号</th><th>3D 模型</th><th>耐压（解析）</th><th>发现</th></tr></thead>
<tbody>{''.join(rows) or '<tr><td colspan="9">无</td></tr>'}</tbody></table>
<h2>库检索候选（只读）</h2>
<table><thead><tr><th>位号</th><th>状态</th><th>查询</th><th>候选立创料号</th></tr></thead>
<tbody>{cand_rows or '<tr><td colspan="4">未启用或无需检索</td></tr>'}</tbody></table>
<footer>只读检查候选，需工程师人工复核；不代表替代料电气等效。立创基础库标记未验证（not_verified）。JSON：<code>selection_audit.json</code>。生成时间：{esc(str(report.get('generatedAt')))}</footer>
</main></body></html>
"""


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    parser = argparse.ArgumentParser(description="Delta V2.1 selection-scoped read-only audit (选中即查).")
    parser.add_argument("--live", action="store_true", help="read canvas selection via eda_context and netlist via read-only eda_script")
    parser.add_argument("--refs", default="", help="explicit designators, e.g. C8,C9,R52 (required for offline mode)")
    parser.add_argument("--netlist-file", type=Path, default=None, help="offline: raw Protel2 netlist or JSON with a 'netlist' field")
    parser.add_argument("--project", default="cloud-project")
    parser.add_argument("--page", default=None)
    parser.add_argument("--library-search", type=int, default=0, help="read-only library search limit per missing component (0 = off)")
    parser.add_argument("--max-queries", type=int, default=6)
    parser.add_argument("--out", type=Path, default=ROOT / ".eir_tmp" / "cloud-selection-audit" / "selection_audit.json")
    parser.add_argument("--html", type=Path, default=None, help="HTML report path (default: alongside --out)")
    parser.add_argument("--bridge", type=Path, default=DEFAULT_BRIDGE)
    args = parser.parse_args(argv)
    try:
        audit_mod = _load_audit_mod()
        source = "explicit_refs"
        refs = normalize_refs([args.refs]) if args.refs else []
        search_fn = None
        if args.live:
            ctx = _run_bridge(args.bridge, "eda_context", {})
            if isinstance(ctx, dict):
                ctx_refs = refs_from_selection(ctx)
                if ctx_refs:
                    refs = ctx_refs
                    source = "eda_context"
                elif not refs:
                    sel = ctx.get("selection")
                    raise SelectionError(
                        "current canvas selection has no designator (e.g. type=Region); "
                        "select component(s) on canvas or pass --refs explicitly (no guessing)",
                        3,
                    )
            netlist_text = audit_mod._fetch_full_netlist(args.bridge)
            def search_fn(query: str, limit: int) -> list[dict[str, Any]]:  # noqa: E306
                data = _run_bridge(
                    args.bridge,
                    "eda_library",
                    {"action": "search_devices", "query": query, "scope": "system", "limit": limit},
                )
                items = data.get("results") or data.get("devices") or data.get("items") or []
                out = []
                for d in items if isinstance(items, list) else []:
                    if isinstance(d, dict):
                        fp = d.get("footprint")
                        out.append(
                            {
                                "name": d.get("name"),
                                "supplierId": d.get("supplierId"),
                                "description": d.get("description"),
                                "footprint": fp.get("name") if isinstance(fp, dict) else fp,
                            }
                        )
                return out
        else:
            if not args.netlist_file:
                raise SelectionError("offline mode requires --netlist-file and --refs, or use --live", 2)
            if not refs:
                raise SelectionError("offline mode requires --refs", 2)
            raw = args.netlist_file.read_text(encoding="utf-8")
            stripped = raw.lstrip()
            if stripped.startswith("{"):
                payload = json.loads(raw)
                netlist_text = str(payload.get("netlist") or "")
            else:
                netlist_text = raw
        report = build_selection_audit(
            netlist_text,
            refs,
            source=source,
            project_name=args.project,
            page=args.page,
            library_search=max(0, args.library_search),
            max_queries=max(0, args.max_queries),
            search_fn=search_fn,
            audit_mod=audit_mod,
        )
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        html_path = args.html or (args.out.parent / "selection_report.html")
        html_path.write_text(render_html(report), encoding="utf-8")
        s = report["summary"]
        print(
            f"SELECTION-AUDIT OK source={report['selectionSource']} selected={s['selected']} missing={s['missing']} "
            f"missing_mpn={s['missingMpn']} missing_supplier={s['missingSupplierPart']} missing_3d={s['missing3d']} "
            f"desync={s['footprintDesync']} mpn_multi={s['mpnMultiValue']} library_candidates={s['libraryCandidates']} "
            f"cloud_writes=0 out={args.out}"
        )
        return 0
    except SelectionError as exc:
        print(f"SELECTION-AUDIT ERROR {exc}", file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    raise SystemExit(main())
