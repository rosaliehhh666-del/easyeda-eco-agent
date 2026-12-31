#!/usr/bin/env python3
"""Read-only fix preview for cloud audit findings (V2 Stage 2, PREVIEW ONLY).

Reads the artifacts produced by `scripts/cloud_readonly_audit.py`
(`cloud_snapshot.json` + `audit_summary.json`) and produces:
  * fix_preview.json  - grouped, human-reviewable fix candidates
  * fix_preview.html  - self-contained HTML preview
  * fix_plan.json     - machine-readable plan requiring explicit human confirmation

Optional `--library-search N` queries the EasyEDA system library (read-only via
easyeda-gateway `eda_library search_devices`) for candidate parts on missing
procurement fields. NO cloud project writes are performed here; an apply/execute
step is intentionally NOT included until a disposable-project write probe passes.
"""
from __future__ import annotations

import argparse
import html
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

DEFAULT_BRIDGE = Path.home() / ".easyeda-gateway" / "bridge.mjs"


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _call_library_search(bridge: Path, query: str, limit: int) -> list[dict[str, Any]]:
    """Read-only `eda_library search_devices` (system scope). Returns simplified candidates."""
    cmd = [
        "node", str(bridge), "call", "eda_library",
        json.dumps({"action": "search_devices", "query": query, "scope": "system", "limit": limit}, ensure_ascii=False),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=90)
    if res.returncode != 0:
        raise RuntimeError(f"library search failed: {(res.stderr or res.stdout)[:200]}")
    data = json.loads(res.stdout)
    out: list[dict[str, Any]] = []
    for d in (data.get("devices") or [])[:limit]:
        out.append(
            {
                "name": d.get("name"),
                "supplierId": d.get("supplierId"),
                "description": d.get("description"),
                "footprint": (d.get("footprint") or {}).get("name") if isinstance(d.get("footprint"), dict) else None,
                "libraryUuid": d.get("libraryUuid"),
            }
        )
    return out


def _is_dnp(value: str) -> bool:
    return "DNP" in (value or "").upper()


def build_preview(
    snapshot: dict[str, Any],
    summary: dict[str, Any],
    *,
    library_search: int = 0,
    max_queries: int = 15,
    bridge: Path = DEFAULT_BRIDGE,
    search_fn=None,
) -> dict[str, Any]:
    """Build read-only fix preview/plan. `search_fn(bridge, query, limit)` is injectable for tests."""
    comps_by_key = {(c.get("page"), c["ref"]): c for c in snapshot.get("components", [])}
    items: list[dict[str, Any]] = []
    warnings: list[str] = []
    search_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
    queries_used = 0
    search_fn = search_fn or _call_library_search

    # 1) Missing procurement fields -> candidate fix (fill MPN / LCSC part)
    for miss in summary.get("missingProcurementFields") or []:
        ref = miss.get("ref")
        page = miss.get("page")
        comp = comps_by_key.get((page, ref)) or {}
        value = str(comp.get("value") or miss.get("value") or "").strip()
        footprint = str(comp.get("footprint") or miss.get("footprint") or "").strip()
        missing = list(miss.get("missing") or [])
        item: dict[str, Any] = {
            "kind": "missing_procurement",
            "ref": ref,
            "page": page,
            "value": value,
            "footprint": footprint,
            "missingFields": missing,
            "status": "needs_manual_input",
            "autoCandidate": False,
            "candidates": [],
        }
        if _is_dnp(value):
            item.update(status="skipped", reason="DNP value — 不自动补料")
        elif not value or not footprint:
            item.update(status="skipped", reason="value/footprint 为空，无法自动检索")
        else:
            query = f"{value} {footprint}".strip()
            if library_search > 0:
                key = (value, footprint)
                if key not in search_cache and queries_used < max_queries:
                    try:
                        search_cache[key] = search_fn(bridge, query, library_search)
                        queries_used += 1
                    except Exception as exc:  # read-only search failure must not abort preview
                        warnings.append(f"library search failed for {value} {footprint}: {exc}")
                        search_cache[key] = []
                cands = search_cache.get(key, [])
                item["candidates"] = cands
                item["query"] = query
                if cands:
                    item["status"] = "candidate_found"
                    item["suggested"] = {
                        "supplierPart": cands[0].get("supplierId"),
                        "manufacturerPart": cands[0].get("name"),
                        "footprint": cands[0].get("footprint"),
                    }
                    item["autoCandidate"] = sorted(missing) == ["supplierPart"] or sorted(missing) == ["manufacturerPart"]
        items.append(item)

    # 2) Same MPN with multiple normalized values -> manual review (do not auto rewrite values)
    for cand in summary.get("mpnValueCandidates") or []:
        items.append(
            {
                "kind": "mpn_value_mismatch",
                "manufacturerPart": cand.get("manufacturerPart"),
                "refs": cand.get("refs") or [],
                "values": cand.get("values") or [],
                "status": "manual_review",
                "autoCandidate": False,
                "reason": "同一 MPN 出现多个标称值（已按单位规范化比较）；需人工判定是改值未改料号还是复制遗留。",
            }
        )

    # 3) Footprint / 3D model / supplier footprint size-code desync -> manual review, grouped
    groups: dict[tuple[str, str, str, str], list[str]] = {}
    for d in summary.get("desyncCandidates") or []:
        key = (d.get("page") or "", d.get("footprint") or "", d.get("model3DTitle") or "", d.get("supplierFootprint") or "")
        groups.setdefault(key, []).append(d.get("ref") or "")
    for (page, footprint, model3d, sfp), refs in sorted(groups.items()):
        items.append(
            {
                "kind": "footprint_desync",
                "page": page,
                "footprint": footprint,
                "model3DTitle": model3d,
                "supplierFootprint": sfp,
                "refs": sorted(refs),
                "count": len(refs),
                "status": "manual_review",
                "autoCandidate": False,
                "reason": "封装 / 3D 模型 / 供应商封装尺寸码不一致（属工艺与料号选择问题，不自动改）。",
            }
        )

    counts = {
        "totalItems": len(items),
        "candidateFound": sum(1 for i in items if i["status"] == "candidate_found"),
        "autoCandidates": sum(1 for i in items if i.get("autoCandidate")),
        "manualReview": sum(1 for i in items if i["status"] == "manual_review"),
        "needsManualInput": sum(1 for i in items if i["status"] == "needs_manual_input"),
        "skipped": sum(1 for i in items if i["status"] == "skipped"),
        "libraryQueries": queries_used,
    }
    plan_items = []
    for i in items:
        if i["status"] == "candidate_found" and i.get("autoCandidate"):
            sug = i.get("suggested") or {}
            changes = {}
            for field in i.get("missingFields") or []:
                if field == "supplierPart" and sug.get("supplierPart"):
                    changes["supplierPart"] = sug["supplierPart"]
                if field == "manufacturerPart" and sug.get("manufacturerPart"):
                    changes["manufacturerPart"] = sug["manufacturerPart"]
            if changes:
                plan_items.append({"ref": i["ref"], "page": i["page"], "kind": i["kind"], "changes": changes, "candidate": sug})
    plan = {
        "schema": "cloud-fix-plan/v1",
        "readOnlyPreview": True,
        "requiresHumanConfirmation": True,
        "executed": False,
        "projectName": summary.get("projectName"),
        "note": "预览计划：本脚本不执行写入；执行前须在临时工程/副本验证并由人工确认。",
        "counts": counts,
        "items": plan_items,
    }
    preview = {
        "schema": "cloud-fix-preview/v1",
        "readOnlyPreview": True,
        "projectName": summary.get("projectName"),
        "librarySearch": library_search,
        "counts": counts,
        "warnings": warnings,
        "items": items,
    }
    return {"preview": preview, "plan": plan}


def _render_html(preview: dict[str, Any]) -> str:
    esc = lambda v: html.escape(str(v), quote=True)
    c = preview["counts"]
    rows = []
    for i in preview["items"]:
        if i["kind"] == "missing_procurement":
            cand = i.get("candidates") or []
            cand_txt = "; ".join(f"{x.get('name')} / {x.get('supplierId')} / {x.get('footprint')}" for x in cand[:3]) or "—"
            rows.append(
                f"<tr data-ref=\"{esc(i.get('ref'))}\" data-page=\"{esc(i.get('page'))}\"><td><code>{esc(i.get('ref'))}</code></td><td>{esc(i.get('page'))}</td>"
                f"<td>{esc(i.get('value'))}</td><td>{esc(i.get('footprint'))}</td>"
                f"<td>缺 {esc(', '.join(i.get('missingFields') or []))}</td>"
                f"<td>{esc(i.get('status'))}</td><td>{esc(cand_txt)}</td></tr>"
            )
        elif i["kind"] == "mpn_value_mismatch":
            rows.append(
                f"<tr data-refs=\"{esc(' '.join((i.get('refs') or [])[:24]))}\"><td><code>{esc(i.get('manufacturerPart'))}</code></td><td>—</td><td>"
                f"{esc(', '.join(i.get('values') or []))}</td><td>—</td>"
                f"<td>同 MPN 多值（{len(i.get('refs') or [])} 个位号）</td>"
                f"<td>{esc(i.get('status'))}</td><td>{esc(i.get('reason'))}</td></tr>"
            )
        else:
            rows.append(
                f"<tr data-refs=\"{esc(' '.join((i.get('refs') or [])[:24]))}\" data-page=\"{esc(i.get('page'))}\"><td><code>{esc(', '.join((i.get('refs') or [])[:8]))}{'…' if (i.get('count') or 0) > 8 else ''}</code></td>"
                f"<td>{esc(i.get('page'))}</td><td>—</td><td>{esc(i.get('footprint'))}</td>"
                f"<td>失步候选 {esc(i.get('count'))} : vs 3D {esc(i.get('model3DTitle'))} / supplier {esc(i.get('supplierFootprint'))}</td>"
                f"<td>{esc(i.get('status'))}</td><td>{esc(i.get('reason'))}</td></tr>"
            )
    body = "\n".join(rows) or "<tr><td colspan='7' class='ok'>没有需要处理的项。</td></tr>"
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Delta · 云端修复预览 · {esc(preview.get('projectName'))}</title>
<style>
 body{{margin:0;padding:28px;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;background:#0f172a;color:#f8fafc}}
 .wrap{{max-width:1180px;margin:0 auto}}
 h1{{margin:0 0 6px;font-size:22px}} .sub{{color:#94a3b8;font-size:13px;margin-bottom:18px}}
 .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:18px}}
 .card{{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:12px}}
 .lbl{{font-size:12px;color:#94a3b8}} .val{{font-size:20px;font-weight:700;color:#38bdf8}}
 table{{width:100%;border-collapse:collapse;font-size:12.5px;background:#1e293b;border:1px solid #334155;border-radius:10px;overflow:hidden}}
 th,td{{text-align:left;padding:7px 9px;border-bottom:1px solid #334155;vertical-align:top}} th{{color:#94a3b8;font-size:12px}}
 .ok{{color:#22c55e}} code{{font-family:ui-monospace,Consolas,monospace}}
 footer{{color:#94a3b8;font-size:12px;margin-top:14px}}
</style></head><body><div class="wrap">
<h1>Delta · 云端修复预览（只读，不写入）</h1>
<p class="sub">工程：<strong>{esc(preview.get('projectName'))}</strong> ｜ 预览项：{esc(c['totalItems'])} ｜ 候选可用：{esc(c['candidateFound'])} ｜ 可自动项：{esc(c['autoCandidates'])} ｜ 需人工：{esc(c['manualReview'] + c['needsManualInput'])} ｜ 跳过：{esc(c['skipped'])} ｜ 库查询：{esc(c['libraryQueries'])}</p>
<div class="grid">
 <div class="card"><div class="lbl">缺采购字段</div><div class="val">{esc(sum(1 for i in preview['items'] if i['kind']=='missing_procurement'))}</div></div>
 <div class="card"><div class="lbl">同 MPN 多值</div><div class="val">{esc(sum(1 for i in preview['items'] if i['kind']=='mpn_value_mismatch'))}</div></div>
 <div class="card"><div class="lbl">封装元数据失步组</div><div class="val">{esc(sum(1 for i in preview['items'] if i['kind']=='footprint_desync'))}</div></div>
</div>
<table><thead><tr><th>位号 / 料号</th><th>页</th><th>值</th><th>封装</th><th>问题</th><th>状态</th><th>候选 / 说明</th></tr></thead><tbody>{body}</tbody></table>
<footer>说明：本页只是修复预览（零写入）。候选料号来自只读库检索，必须由工程师确认；写入执行器尚未启用，需先在临时工程/副本验证回读与恢复。</footer>
</div></body></html>
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--audit-dir", type=Path, required=True, help="directory produced by cloud_readonly_audit.py")
    parser.add_argument("--out", type=Path, required=True, help="output directory for preview artifacts")
    parser.add_argument("--library-search", type=int, default=0, help="top N candidates per missing-procurement item from system library (0=off, read-only)")
    parser.add_argument("--max-queries", type=int, default=15, help="max distinct library queries (avoid flooding; default 15)")
    parser.add_argument("--bridge", type=Path, default=DEFAULT_BRIDGE, help="path to easyeda-gateway bridge.mjs")
    args = parser.parse_args(argv)

    audit_dir = args.audit_dir.resolve()
    snapshot = _load_json(audit_dir / "cloud_snapshot.json")
    summary = _load_json(audit_dir / "audit_summary.json")
    result = build_preview(
        snapshot,
        summary,
        library_search=args.library_search,
        max_queries=args.max_queries,
        bridge=args.bridge,
    )
    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "fix_preview.json").write_text(json.dumps(result["preview"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "fix_plan.json").write_text(json.dumps(result["plan"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "fix_preview.html").write_text(_render_html(result["preview"]), encoding="utf-8")
    c = result["preview"]["counts"]
    print(
        f"CLOUD-FIX-PREVIEW OK items={c['totalItems']} candidate_found={c['candidateFound']} "
        f"auto_candidates={c['autoCandidates']} manual_review={c['manualReview']} "
        f"needs_manual_input={c['needsManualInput']} skipped={c['skipped']} "
        f"library_queries={c['libraryQueries']} cloud_writes=0 out={out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
