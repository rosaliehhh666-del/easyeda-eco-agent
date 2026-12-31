#!/usr/bin/env python3
"""Read-only cloud project audit via easyeda-gateway (V2 Scheme A).

Reads the Protel2 netlist of the currently active schematic page (live via
`bridge.mjs call eda_check get_netlist`; empirically page-scoped, NOT whole project)
or offline from a saved JSON/text file, parses it into a `snapshot/v1`-compatible
read-only snapshot WITHOUT switching tabs or writing to the cloud project, and
flags basic cross-layer footprint/3D-model/supplier-footprint desync candidates.
Multi-page coverage requires per-page iteration (open_page) and is not implemented yet.

Zero modifications to frozen `src/eir/` core files.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

DEFAULT_BRIDGE = Path.home() / ".easyeda-gateway" / "bridge.mjs"
_GENERIC_LABELS = {"", "-", "--", "SMD", "THT", "DIP", "插件", "贴片"}
_SIZE_CODE_RE = re.compile(r"(?<!\d)(0201|0402|0603|0805|1206|1210|2010|2512)(?!\d)")


def _net_identity(endpoints: list[str]) -> str:
    payload = "\n".join(sorted(endpoints)).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def parse_protel2_netlist(
    netlist_text: str,
    *,
    project_name: str = "cloud-project",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Parse an EasyEDA Pro Protel2 netlist into (snapshot/v1 dict, desync_candidates)."""
    lines = [line.strip() for line in netlist_text.splitlines()]
    components: list[dict[str, Any]] = []
    comp_map: dict[str, dict[str, Any]] = {}
    desync_candidates: list[dict[str, Any]] = []
    nets: list[dict[str, Any]] = []

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if line == "[":
            i += 1
            props: dict[str, str] = {}
            while i < n and lines[i] != "]":
                key = lines[i]
                if not key or key == "*":
                    i += 1
                    continue
                val = lines[i + 1] if i + 1 < n and lines[i + 1] != "]" else ""
                props.setdefault(key, val)
                i += 2
            ref = (props.get("DESIGNATOR") or props.get("Designator") or "").strip()
            if ref:
                footprint = (props.get("FOOTPRINT") or "").strip()
                parttype = (props.get("PARTTYPE") or "").strip()
                value = (props.get("Value") or parttype or "").strip()
                mpn = (props.get("Manufacturer Part") or "").strip()
                supplier_part = (props.get("Supplier Part") or "").strip()
                supplier_fp = (props.get("Supplier Footprint") or "").strip()
                model3d = (props.get("3D Model Title") or "").strip()
                comp = {
                    "ref": ref,
                    "device": (props.get("Device") or "").strip(),
                    "symbol": (props.get("Symbol") or "").strip(),
                    "footprint": footprint,
                    "footprintName": footprint,
                    "value": value,
                    "manufacturerPart": mpn,
                    "supplierPart": supplier_part,
                    "pinNumbers": [],
                    "cloudMeta": {
                        "source": "easyeda-gateway-readonly",
                        "supplierFootprint": supplier_fp,
                        "model3DTitle": model3d,
                    },
                }
                components.append(comp)
                comp_map[ref] = comp

                # Conservative 4-layer SMD size-code desync check (e.g. C0603 vs C0805_...)
                fp_codes = set(_SIZE_CODE_RE.findall(footprint))
                m3d_codes = set(_SIZE_CODE_RE.findall(model3d))
                sfp_codes = (
                    set(_SIZE_CODE_RE.findall(supplier_fp))
                    if supplier_fp not in _GENERIC_LABELS
                    else set()
                )
                all_codes = fp_codes | m3d_codes | sfp_codes
                if len(all_codes) > 1:
                    desync_candidates.append(
                        {
                            "ref": ref,
                            "value": value,
                            "manufacturerPart": mpn,
                            "supplierPart": supplier_part,
                            "footprint": footprint,
                            "model3DTitle": model3d,
                            "supplierFootprint": supplier_fp,
                            "sizeCodesFound": sorted(all_codes),
                            "status": "needs_review",
                        }
                    )
        elif line == "(":
            i += 1
            if i >= n:
                break
            net_name = lines[i]
            i += 1
            endpoints: list[str] = []
            while i < n and lines[i] != ")":
                entry = lines[i]
                if entry:
                    token = entry.split()[0]
                    if "-" in token:
                        ref_part, pin_part = token.rsplit("-", 1)
                        ep = f"{ref_part}.{pin_part}"
                        endpoints.append(ep)
                        if ref_part in comp_map:
                            pins = comp_map[ref_part]["pinNumbers"]
                            if pin_part not in pins:
                                pins.append(pin_part)
                i += 1
            if endpoints:
                nets.append(
                    {
                        "label": net_name,
                        "labels": [net_name] if net_name else [],
                        "endpoints": sorted(set(endpoints)),
                        "identity": _net_identity(sorted(set(endpoints))),
                    }
                )
        i += 1

    for comp in components:
        comp["pinNumbers"].sort()

    snapshot = {
        "schema": "snapshot/v1",
        "source": "easyeda-gateway-readonly",
        "readOnly": True,
        "project": {"name": project_name},
        "components": sorted(components, key=lambda c: c["ref"]),
        "nets": sorted(nets, key=lambda x: x["label"]),
    }
    return snapshot, sorted(desync_candidates, key=lambda d: d["ref"])


def _call_bridge(bridge: Path, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    cmd = ["node", str(bridge), "call", tool, json.dumps(args, ensure_ascii=False)]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=60)
    if res.returncode != 0:
        raise RuntimeError(f"bridge call {tool} failed (exit {res.returncode}): {res.stderr or res.stdout}")
    data = json.loads(res.stdout)
    if not isinstance(data, dict):
        raise RuntimeError(f"unexpected bridge response for {tool}")
    return data


def _extract_netlist_text(raw_text: str) -> str:
    stripped = raw_text.lstrip()
    if stripped.startswith("{"):
        payload = json.loads(raw_text)
        if not isinstance(payload, dict) or "netlist" not in payload:
            raise ValueError("JSON netlist file must contain a 'netlist' field")
        return str(payload["netlist"])
    return raw_text


def _build_html_report(summary: dict[str, Any]) -> str:
    esc = lambda v: html.escape(str(v), quote=True)
    desync_rows = "\n".join(
        f"<tr><td><code>{esc(d['ref'])}</code></td><td>{esc(d['value'])}</td>"
        f"<td>{esc(d['footprint'])}</td><td>{esc(d['model3DTitle'])}</td>"
        f"<td>{esc(d['supplierFootprint'])}</td>"
        f"<td><span class='badge warn'>{esc(', '.join(d['sizeCodesFound']))}</span></td></tr>"
        for d in summary.get("desyncCandidates") or []
    ) or "<tr><td colspan='6' class='ok'>未发现贴片尺寸码跨层失步候选。</td></tr>"

    mpn_rows = "\n".join(
        f"<tr><td><code>{esc(m['manufacturerPart'])}</code></td>"
        f"<td>{esc(m['count'])}</td>"
        f"<td>{esc(', '.join(m['refs'][:12]))}{'…' if len(m['refs']) > 12 else ''}</td>"
        f"<td>{esc(', '.join(m['values']))}</td></tr>"
        for m in summary.get("mpnValueCandidates") or []
    ) or "<tr><td colspan='4' class='ok'>未发现同一 MPN 对应多个标称值的候选。</td></tr>"

    miss_rows = "\n".join(
        f"<tr><td><code>{esc(x['ref'])}</code></td><td>{esc(x['value'])}</td>"
        f"<td>{esc(x['footprint'])}</td><td>{esc(', '.join(x['missing']))}</td></tr>"
        for x in summary.get("missingProcurementFields") or []
    ) or "<tr><td colspan='4' class='ok'>全部器件均包含 MPN 与立创料号。</td></tr>"

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Delta · 云端只读体检报告 · {esc(summary['projectName'])}</title>
<style>
  body{{margin:0;padding:28px;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;background:#0f172a;color:#f8fafc;line-height:1.5}}
  .wrap{{max-width:1080px;margin:0 auto}}
  h1{{margin:0 0 6px;font-size:24px}} .sub{{color:#94a3b8;font-size:13px;margin:0 0 20px}}
  .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-bottom:20px}}
  .card{{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:14px}}
  .lbl{{font-size:12px;color:#94a3b8}} .val{{font-size:22px;font-weight:700;color:#38bdf8}}
  section{{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:16px 18px;margin-bottom:16px}}
  h2{{margin:0 0 10px;font-size:16px}}
  table{{width:100%;border-collapse:collapse;font-size:13px}}
  th,td{{text-align:left;padding:7px 9px;border-bottom:1px solid #334155;vertical-align:top}}
  th{{color:#94a3b8;font-weight:600;font-size:12px}}
  .badge{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}}
  .warn{{background:rgba(245,158,11,.18);color:#f59e0b}} .ok{{color:#22c55e}}
  code{{font-family:ui-monospace,Consolas,monospace;font-size:12px}}
  footer{{color:#94a3b8;font-size:12px;margin-top:16px}}
</style></head><body><div class="wrap">
<h1>Delta · 云端原理图只读体检报告</h1>
<p class="sub">工程：<strong>{esc(summary['projectName'])}</strong> ｜ 模式：{esc(summary['mode'])} ｜ 写入次数：<strong>{esc(summary['cloudWrites'])}</strong> ｜ 网表 SHA-256：<code>{esc(summary['netlistSha256'][:16])}…</code></p>
<div class="grid">
  <div class="card"><div class="lbl">器件总数</div><div class="val">{esc(summary['components'])}</div></div>
  <div class="card"><div class="lbl">网络总数</div><div class="val">{esc(summary['nets'])}</div></div>
  <div class="card"><div class="lbl">跨层封装失步候选</div><div class="val">{esc(summary['desyncCandidatesCount'])}</div></div>
  <div class="card"><div class="lbl">同 MPN 多值候选</div><div class="val">{esc(summary['mpnValueCandidatesCount'])}</div></div>
  <div class="card"><div class="lbl">缺采购字段器件</div><div class="val">{esc(summary['missingProcurementCount'])}</div></div>
</div>
<section><h2>1. 跨层封装失步候选（FOOTPRINT vs 3D 模型 vs 封装标注）</h2>
<table><thead><tr><th>位号</th><th>值</th><th>PCB/原理图封装</th><th>3D 模型</th><th>供应商封装</th><th>冲突尺寸码</th></tr></thead><tbody>{desync_rows}</tbody></table></section>
<section><h2>2. 同一 MPN 对应多个标称值候选（防“复制改值未改料号”）</h2>
<table><thead><tr><th>MPN</th><th>数量</th><th>位号（前 12 个）</th><th>出现的标称值</th></tr></thead><tbody>{mpn_rows}</tbody></table></section>
<section><h2>3. 缺失采购字段（MPN / 立创料号）</h2>
<table><thead><tr><th>位号</th><th>值</th><th>封装</th><th>缺失字段</th></tr></thead><tbody>{miss_rows}</tbody></table></section>
<footer>说明：本报告由 <code>scripts/cloud_readonly_audit.py</code> 只读生成（零云端写入、零切页签）。<strong>覆盖范围：当前激活原理图页</strong>（实测 <code>get_netlist</code> 按活动页返回，非全工程 7 页；跨页全工程覆盖需后续逐页迭代）。所有候选项均需工程师复核确认，不代表自动判定电气等效或替代料可用性。</footer>
</div></body></html>
"""


def _analyze_consistency(components: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_mpn: dict[str, list[dict[str, Any]]] = defaultdict(list)
    missing_procurement: list[dict[str, Any]] = []
    for c in components:
        mpn = (c.get("manufacturerPart") or "").strip()
        spn = (c.get("supplierPart") or "").strip()
        missing = []
        if not mpn:
            missing.append("manufacturerPart")
        if not spn:
            missing.append("supplierPart")
        if missing:
            missing_procurement.append(
                {
                    "ref": c["ref"],
                    "value": c.get("value") or "",
                    "footprint": c.get("footprint") or "",
                    "missing": missing,
                }
            )
        if mpn:
            by_mpn[mpn].append(c)

    mpn_value_candidates: list[dict[str, Any]] = []
    for mpn, items in sorted(by_mpn.items()):
        values = sorted({str(x.get("value") or "").strip() for x in items if str(x.get("value") or "").strip()})
        if len(values) > 1:
            mpn_value_candidates.append(
                {
                    "manufacturerPart": mpn,
                    "count": len(items),
                    "refs": sorted(x["ref"] for x in items),
                    "values": values,
                    "status": "needs_review",
                }
            )
    return mpn_value_candidates, sorted(missing_procurement, key=lambda x: x["ref"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--live", action="store_true", help="read from connected EasyEDA Pro via easyeda-gateway")
    src.add_argument("--netlist-file", type=Path, help="saved get_netlist JSON or raw Protel2 netlist file")
    parser.add_argument("--bridge", type=Path, default=DEFAULT_BRIDGE, help="path to easyeda-gateway bridge.mjs")
    parser.add_argument("--project-name", default=None, help="override project name in output snapshot")
    parser.add_argument("--out", required=True, type=Path, help="output directory for read-only audit artifacts")
    args = parser.parse_args(argv)

    project_name = args.project_name or "cloud-project"
    pages_summary: list[dict[str, Any]] = []
    if args.live:
        status = _call_bridge(args.bridge, "eda_project", {"action": "get_status"})
        if not args.project_name:
            project_name = str((status.get("project") or {}).get("name") or project_name)
        pages_summary = status.get("pages") or []
        netlist_resp = _call_bridge(args.bridge, "eda_check", {"action": "get_netlist"})
        netlist_text = str(netlist_resp.get("netlist") or "")
        if not netlist_text:
            print("cloud-readonly-audit: empty netlist returned", file=sys.stderr)
            return 2
    else:
        netlist_text = _extract_netlist_text(args.netlist_file.read_text(encoding="utf-8"))

    snapshot, desync_candidates = parse_protel2_netlist(netlist_text, project_name=project_name)
    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    snap_path = out_dir / "cloud_snapshot.json"
    summary_path = out_dir / "audit_summary.json"
    snap_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    mpn_value_candidates, missing_procurement = _analyze_consistency(snapshot["components"])
    summary = {
        "schema": "cloud-readonly-audit/v1",
        "mode": "live" if args.live else "offline_file",
        "readOnly": True,
        "cloudWrites": 0,
        "projectName": project_name,
        "pagesCount": len(pages_summary),
        "scope": "active_schematic_page",
        "schematicPages": sum(1 for p in pages_summary if p.get("type") == "sch"),
        "pcbDocs": sum(1 for p in pages_summary if p.get("type") == "pcb"),
        "components": len(snapshot["components"]),
        "nets": len(snapshot["nets"]),
        "netlistSha256": hashlib.sha256(netlist_text.encode("utf-8")).hexdigest(),
        "desyncCandidatesCount": len(desync_candidates),
        "desyncCandidates": desync_candidates,
        "mpnValueCandidatesCount": len(mpn_value_candidates),
        "mpnValueCandidates": mpn_value_candidates,
        "missingProcurementCount": len(missing_procurement),
        "missingProcurementFields": missing_procurement,
    }
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    html_path = out_dir / "audit_report.html"
    html_path.write_text(_build_html_report(summary), encoding="utf-8")
    print(
        f"CLOUD-READONLY-AUDIT OK scope=active_schematic_page components={summary['components']} "
        f"nets={summary['nets']} desync_candidates={summary['desyncCandidatesCount']} "
        f"mpn_value_candidates={summary['mpnValueCandidatesCount']} "
        f"missing_procurement={summary['missingProcurementCount']} out={out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
