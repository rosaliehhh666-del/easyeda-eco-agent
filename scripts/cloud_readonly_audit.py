#!/usr/bin/env python3
"""Read-only cloud project audit via easyeda-gateway (V2 Scheme A).

Scope & guarantees:
  * default (active page): reads the netlist of the currently active schematic page
    via `bridge.mjs call eda_check get_netlist` (empirically page-scoped, NOT whole project).
  * `--all-pages`: iterates every schematic page via `eda_project open_page` +
    `eda_check get_netlist`, then restores the originally active page. Editor tabs are
    switched temporarily (`tabSwitches` in summary); ZERO project writes are performed.
  * `--netlist-file`: offline mode (no gateway, no API key).
Outputs: cloud_snapshot.json (snapshot/v1 compatible, readOnly), audit_summary.json,
audit_report.html, optional audit_diff.json when --baseline is supplied.
Never modifies the cloud project; `src/eir/` frozen core is untouched.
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
_VALUE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([a-zA-ZΩωµμ]*)\s*$")
_COMPARE_FIELDS = ("value", "valueNorm", "manufacturerPart", "supplierPart", "footprint")


def _net_identity(endpoints: list[str]) -> str:
    payload = "\n".join(sorted(endpoints)).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _trim_num(x: float) -> str:
    s = f"{x:.6f}".rstrip("0").rstrip(".")
    return s or "0"


def normalize_value(text: str) -> str:
    """Deterministic value normalization: 0.1uF == 100nF, 4.7k == 4.7kΩ, 10R == 10Ω.

    Unparseable values are returned stripped (never raises).
    """
    s = (text or "").strip()
    if not s:
        return ""
    s = s.replace("µ", "u").replace("μ", "u").replace("Ω", "ohm").replace("ω", "ohm")
    m = _VALUE_RE.match(s)
    if not m:
        return s
    num = float(m.group(1))
    unit = (m.group(2) or "").lower()
    if unit == "":
        return s
    # Capacitance
    if "f" in unit:
        scale = {"pf": 1e-12, "nf": 1e-9, "uf": 1e-6, "mf": 1e-3, "f": 1.0}.get(unit)
        if scale is None:
            return s
        farad = num * scale
        if farad >= 1e-6:
            return f"{_trim_num(farad / 1e-6)}uF"
        if farad >= 1e-9:
            return f"{_trim_num(farad / 1e-9)}nF"
        return f"{_trim_num(farad / 1e-12)}pF"
    # Resistance
    ohm_unit = unit.replace("ohms", "ohm")
    if ohm_unit in ("ohm", "r"):
        scale = 1.0
    elif ohm_unit in ("k", "kohm"):
        scale = 1e3
    elif ohm_unit in ("m", "mohm"):
        scale = 1e6
    else:
        return s
    ohm = num * scale
    if ohm >= 1e6:
        return f"{_trim_num(ohm / 1e6)}MΩ"
    if ohm >= 1e3:
        return f"{_trim_num(ohm / 1e3)}kΩ"
    return f"{_trim_num(ohm)}Ω"


def _size_codes(text: str) -> set[str]:
    return set(_SIZE_CODE_RE.findall((text or "").upper()))


def parse_protel2_netlist(
    netlist_text: str,
    *,
    project_name: str = "cloud-project",
    page: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Parse an EasyEDA Pro Protel2 netlist page into (snapshot/v1 dict, desync_candidates)."""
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
                    "valueNorm": normalize_value(value),
                    "manufacturerPart": mpn,
                    "supplierPart": supplier_part,
                    "pinNumbers": [],
                    "cloudMeta": {
                        "source": "easyeda-gateway-readonly",
                        "supplierFootprint": supplier_fp,
                        "model3DTitle": model3d,
                    },
                }
                if page:
                    comp["page"] = page
                components.append(comp)
                comp_map[ref] = comp

                # Conservative 4-layer SMD size-code desync check (e.g. C0603 vs C0805_...)
                all_codes = _size_codes(footprint) | _size_codes(model3d)
                if supplier_fp not in _GENERIC_LABELS:
                    all_codes |= _size_codes(supplier_fp)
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
                net = {
                    "label": net_name,
                    "labels": [net_name] if net_name else [],
                    "endpoints": sorted(set(endpoints)),
                    "identity": _net_identity(sorted(set(endpoints))),
                }
                if page:
                    net["page"] = page
                nets.append(net)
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


def merge_page_snapshots(parsed: list[tuple[str, dict[str, Any], list[dict[str, Any]]]], doc_pages: dict[str, list[str]] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """Merge per-schematic-document snapshots (deduped: pages sharing one netlist document merged once)."""
    comps: list[dict[str, Any]] = []
    nets: list[dict[str, Any]] = []
    desync: list[dict[str, Any]] = []
    seen: dict[str, str] = {}
    duplicates: list[str] = []
    for page_name, snap, page_desync in parsed:
        for c in snap["components"]:
            if c["ref"] in seen:
                duplicates.append(f"{c['ref']} ({seen[c['ref']]} / {page_name})")
            else:
                seen[c["ref"]] = page_name
            comps.append(c)
        nets.extend(snap["nets"])
        for d in page_desync:
            row = dict(d)
            row["page"] = page_name
            desync.append(row)
    snapshot = {
        "schema": "snapshot/v1",
        "source": "easyeda-gateway-readonly",
        "readOnly": True,
        "project": parsed[0][1].get("project") if parsed else {"name": "cloud-project"},
        "scope": "all_schematic_pages",
        "pages": [p for p, _, _ in parsed],
        "docPages": doc_pages or {},
        "components": sorted(comps, key=lambda c: (c.get("page", ""), c["ref"])),
        "nets": sorted(nets, key=lambda x: (x.get("page", ""), x["label"])),
        "duplicateRefs": sorted(duplicates),
        "crossPageNetsMerged": False,
    }
    return snapshot, sorted(desync, key=lambda d: (d.get("page", ""), d["ref"])), sorted(duplicates)


def _run_bridge_cli(bridge: Path, tool: str, args: dict[str, Any], timeout: int = 180) -> tuple[int, str, str]:
    cmd = ["node", str(bridge), "call", tool, json.dumps(args, ensure_ascii=False)]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    return res.returncode, res.stdout, res.stderr


def _call_bridge(bridge: Path, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    rc, out, err = _run_bridge_cli(bridge, tool, args)
    if rc != 0:
        raise RuntimeError(f"bridge call {tool} failed (exit {rc}): {err or out}")
    data = json.loads(out)
    if not isinstance(data, dict):
        raise RuntimeError(f"unexpected bridge response for {tool}")
    return data


_FULL_NETLIST_SCRIPT = (
    "const f = await eda.sch_ManufactureData.getNetlistFile('delta_audit', 'Protel2');\n"
    "if (!f) { throw new Error('empty netlist file'); }\n"
    "const text = await f.text();\n"
    "if (!text) { throw new Error('empty netlist text'); }\n"
    "return text;\n"
)


def _fetch_full_netlist(bridge: Path) -> str:
    """Read the full Protel2 netlist via a read-only eda_script (evita gateway 截断).

    `eda_check get_netlist` truncates results over ~64KB with a marker, which drops all
    net sections on large pages. `sch_ManufactureData.getNetlistFile` returns the full text;
    when the result exceeds 256KB the gateway spills it to a blob JSON string we read here.
    The script only calls the read-only getNetlistFile API — zero writes, zero tab switches.
    """
    rc, out, err = _run_bridge_cli(bridge, "eda_script", {"code": _FULL_NETLIST_SCRIPT, "intent": "V2 read-only full netlist fetch"})
    if rc != 0:
        raise RuntimeError(f"full netlist fetch failed (exit {rc}): {err or out}")
    stripped = out.lstrip()
    if stripped.startswith("{"):
        try:
            payload = json.loads(stripped)
        except Exception:
            return out
        if isinstance(payload, dict) and payload.get("__largeResult"):
            raw = Path(payload["path"]).read_text(encoding="utf-8")
            value = json.loads(raw)
            if not isinstance(value, str):
                raise RuntimeError("unexpected large-result payload type")
            return value
        if isinstance(payload, dict) and payload.get("status") == "error":
            raise RuntimeError(str(payload.get("error")))
        for key in ("result", "text", "netlist"):
            if isinstance(payload.get(key), str):
                return payload[key]
    return out


def _extract_netlist_text(raw_text: str) -> str:
    stripped = raw_text.lstrip()
    if stripped.startswith("{"):
        payload = json.loads(raw_text)
        if not isinstance(payload, dict) or "netlist" not in payload:
            raise ValueError("JSON netlist file must contain a 'netlist' field")
        return str(payload["netlist"])
    return raw_text


def _effective_value(c: dict[str, Any]) -> str:
    return normalize_value(str(c.get("value") or "")) or str(c.get("valueNorm") or c.get("value") or "").strip()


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
                    "page": c.get("page"),
                    "missing": missing,
                }
            )
        if mpn:
            by_mpn[mpn].append(c)

    mpn_value_candidates: list[dict[str, Any]] = []
    for mpn, items in sorted(by_mpn.items()):
        values = sorted({_effective_value(x) for x in items if _effective_value(x)})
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


def diff_snapshots(baseline: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Compare two read-only snapshots: components (ref+fields) and nets (page+label+endpoints)."""
    base_c = {c["ref"]: c for c in baseline.get("components", [])}
    cur_c = {c["ref"]: c for c in current.get("components", [])}
    added = sorted(set(cur_c) - set(base_c))
    removed = sorted(set(base_c) - set(cur_c))
    changed: list[dict[str, Any]] = []
    for ref in sorted(set(base_c) & set(cur_c)):
        b, c = base_c[ref], cur_c[ref]
        delta = {}
        for f in _COMPARE_FIELDS:
            bv, cv = b.get(f), c.get(f)
            if f == "valueNorm":
                bv = normalize_value(str(b.get("value") or "")) if bv is None else bv
                cv = normalize_value(str(c.get("value") or "")) if cv is None else cv
            if bv != cv:
                delta[f] = {"from": bv, "to": cv}
        if b.get("page") and c.get("page") and b.get("page") != c.get("page"):
            delta["page"] = {"from": b["page"], "to": c["page"]}
        if delta:
            changed.append({"ref": ref, "changes": delta})

    def _net_key(n: dict[str, Any]) -> tuple:
        return (n.get("page") or "", n.get("label") or "", tuple(n.get("endpoints") or []))

    base_n = {_net_key(n) for n in baseline.get("nets", [])}
    cur_n = {_net_key(n) for n in current.get("nets", [])}
    nets_added = [{"page": p, "label": l, "endpoints": list(e)} for p, l, e in sorted(cur_n - base_n)]
    nets_removed = [{"page": p, "label": l, "endpoints": list(e)} for p, l, e in sorted(base_n - cur_n)]
    return {
        "baselineScope": baseline.get("scope") or "active_schematic_page",
        "currentScope": current.get("scope") or "active_schematic_page",
        "componentsAdded": added,
        "componentsRemoved": removed,
        "componentsChanged": changed,
        "netsAdded": nets_added,
        "netsRemoved": nets_removed,
        "summary": {
            "componentsAdded": len(added),
            "componentsRemoved": len(removed),
            "componentsChanged": len(changed),
            "netsAdded": len(nets_added),
            "netsRemoved": len(nets_removed),
        },
    }


def check_protected_refs(protected_refs: list[str], baseline: dict[str, Any], current: dict[str, Any]) -> list[dict[str, Any]]:
    """Protected refs must keep the same fields and the same pin->net membership."""
    def _pins_nets(snap: dict[str, Any]) -> dict[str, dict[str, str]]:
        out: dict[str, dict[str, str]] = {}
        for n in snap.get("nets", []):
            for ep in n.get("endpoints") or []:
                if "." in ep:
                    ref, pin = ep.rsplit(".", 1)
                    out.setdefault(ref, {})[pin] = n.get("label") or ""
        return out

    base_c = {c["ref"]: c for c in baseline.get("components", [])}
    cur_c = {c["ref"]: c for c in current.get("components", [])}
    base_pn, cur_pn = _pins_nets(baseline), _pins_nets(current)
    violations: list[dict[str, Any]] = []
    for ref in protected_refs:
        if ref not in base_c or ref not in cur_c:
            violations.append({"ref": ref, "reason": "missing_in_baseline_or_current", "present": {"baseline": ref in base_c, "current": ref in cur_c}})
            continue
        field_changes = {}
        for f in _COMPARE_FIELDS:
            bv, cv = base_c[ref].get(f), cur_c[ref].get(f)
            if f == "valueNorm":
                bv = normalize_value(str(base_c[ref].get("value") or "")) if bv is None else bv
                cv = normalize_value(str(cur_c[ref].get("value") or "")) if cv is None else cv
            if bv != cv:
                field_changes[f] = {"from": bv, "to": cv}
        bpn, cpn = base_pn.get(ref, {}), cur_pn.get(ref, {})
        pin_changes = {}
        for pin in sorted(set(bpn) | set(cpn)):
            if bpn.get(pin) != cpn.get(pin):
                pin_changes[pin] = {"from": bpn.get(pin), "to": cpn.get(pin)}
        if field_changes or pin_changes:
            violations.append({"ref": ref, "fieldChanges": field_changes, "pinNetChanges": pin_changes})
    return violations


def _build_html_report(summary: dict[str, Any]) -> str:
    esc = lambda v: html.escape(str(v), quote=True)
    desync_rows = "\n".join(
        f"<tr data-ref=\"{esc(d['ref'])}\" data-page=\"{esc(d.get('page', ''))}\"><td><code>{esc(d['ref'])}</code></td><td>{esc(d['value'])}</td>"
        f"<td>{esc(d['footprint'])}</td><td>{esc(d['model3DTitle'])}</td>"
        f"<td>{esc(d['supplierFootprint'])}</td>"
        f"<td><span class='badge warn'>{esc(', '.join(d['sizeCodesFound']))}</span></td></tr>"
        for d in summary.get("desyncCandidates") or []
    ) or "<tr><td colspan='6' class='ok'>未发现贴片尺寸码跨层失步候选。</td></tr>"

    mpn_rows = "\n".join(
        f"<tr data-refs=\"{esc(' '.join(m['refs'][:24]))}\"><td><code>{esc(m['manufacturerPart'])}</code></td>"
        f"<td>{esc(m['count'])}</td>"
        f"<td>{esc(', '.join(m['refs'][:12]))}{'…' if len(m['refs']) > 12 else ''}</td>"
        f"<td>{esc(', '.join(m['values']))}</td></tr>"
        for m in summary.get("mpnValueCandidates") or []
    ) or "<tr><td colspan='4' class='ok'>未发现同一 MPN 对应多个标称值的候选。</td></tr>"

    miss_rows = "\n".join(
        f"<tr data-ref=\"{esc(x['ref'])}\" data-page=\"{esc(x.get('page', ''))}\"><td><code>{esc(x['ref'])}</code></td><td>{esc(x['value'])}</td>"
        f"<td>{esc(x['footprint'])}</td><td>{esc(', '.join(x['missing']))}</td></tr>"
        for x in summary.get("missingProcurementFields") or []
    ) or "<tr><td colspan='4' class='ok'>全部器件均包含 MPN 与立创料号。</td></tr>"

    diff = summary.get("diff")
    diff_html = ""
    if diff:
        ch_rows = "\n".join(
            f"<tr data-ref=\"{esc(x['ref'])}\"><td><code>{esc(x['ref'])}</code></td><td>"
            + esc("; ".join(f"{k}: {v.get('from')} → {v.get('to')}" for k, v in x["changes"].items()))
            + "</td></tr>"
            for x in diff.get("componentsChanged") or []
        ) or "<tr><td colspan='2' class='ok'>无字段变化。</td></tr>"
        net_add = "\n".join(
            f"<tr><td>{esc(n['page'])}</td><td>{esc(n['label'])}</td><td><code>{esc(', '.join(n['endpoints']))}</code></td></tr>"
            for n in diff.get("netsAdded") or []
        ) or "<tr><td colspan='3' class='ok'>无新增网络。</td></tr>"
        net_rem = "\n".join(
            f"<tr><td>{esc(n['page'])}</td><td>{esc(n['label'])}</td><td><code>{esc(', '.join(n['endpoints']))}</code></td></tr>"
            for n in diff.get("netsRemoved") or []
        ) or "<tr><td colspan='3' class='ok'>无移除网络。</td></tr>"
        prot = summary.get("protectedViolations") or []
        prot_html = (
            "<ul>" + "".join(f"<li><code>{esc(v['ref'])}</code>: {esc(json.dumps(v, ensure_ascii=False))}</li>" for v in prot) + "</ul>"
            if prot
            else "<p class='ok'>未发现受保护对象违例。</p>"
        )
        diff_html = f"""
<section><h2>4. 与基线对比（{esc(diff['baselineScope'])} → {esc(diff['currentScope'])}）</h2>
<p>器件新增 <strong>{esc(diff['summary']['componentsAdded'])}</strong>、移除 <strong>{esc(diff['summary']['componentsRemoved'])}</strong>、变更 <strong>{esc(diff['summary']['componentsChanged'])}</strong>；网络新增 <strong>{esc(diff['summary']['netsAdded'])}</strong>、移除 <strong>{esc(diff['summary']['netsRemoved'])}</strong>。</p>
<h3>变更器件</h3><table><thead><tr><th>位号</th><th>变化</th></tr></thead><tbody>{ch_rows}</tbody></table>
<h3>新增网络</h3><table><thead><tr><th>页</th><th>网络</th><th>端点</th></tr></thead><tbody>{net_add}</tbody></table>
<h3>移除网络</h3><table><thead><tr><th>页</th><th>网络</th><th>端点</th></tr></thead><tbody>{net_rem}</tbody></table>
<h3>受保护对象</h3>{prot_html}</section>"""

    scope = summary.get("scope", "active_schematic_page")
    scope_text = "全部原理图页" if scope == "all_schematic_pages" else "当前激活原理图页"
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
  h2{{margin:0 0 10px;font-size:16px}} h3{{margin:14px 0 6px;font-size:13px;color:#cbd5e1}}
  table{{width:100%;border-collapse:collapse;font-size:13px}}
  th,td{{text-align:left;padding:7px 9px;border-bottom:1px solid #334155;vertical-align:top}}
  th{{color:#94a3b8;font-weight:600;font-size:12px}}
  .badge{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}}
  .warn{{background:rgba(245,158,11,.18);color:#f59e0b}} .ok{{color:#22c55e}}
  code{{font-family:ui-monospace,Consolas,monospace;font-size:12px}}
  footer{{color:#94a3b8;font-size:12px;margin-top:16px}}
</style></head><body><div class="wrap">
<h1>Delta · 云端原理图只读体检报告</h1>
<p class="sub">工程：<strong>{esc(summary['projectName'])}</strong> ｜ 模式：{esc(summary['mode'])} ｜ 范围：{esc(scope_text)}（{esc(summary.get('pagesAudited', 1))} 页 / {esc(summary.get('schematicDocsAudited', 1))} 个原理图文档）｜ 写入次数：<strong>{esc(summary['cloudWrites'])}</strong> ｜ 网表 SHA-256：<code>{esc(summary['netlistSha256'][:16])}…</code></p>
<div class="grid">
  <div class="card"><div class="lbl">器件总数</div><div class="val">{esc(summary['components'])}</div></div>
  <div class="card"><div class="lbl">网络总数</div><div class="val">{esc(summary['nets'])}</div></div>
  <div class="card"><div class="lbl">跨层封装失步候选</div><div class="val">{esc(summary['desyncCandidatesCount'])}</div></div>
  <div class="card"><div class="lbl">同 MPN 多值候选</div><div class="val">{esc(summary['mpnValueCandidatesCount'])}</div></div>
  <div class="card"><div class="lbl">缺采购字段器件</div><div class="val">{esc(summary['missingProcurementCount'])}</div></div>
</div>
<section><h2>1. 跨层封装失步候选（FOOTPRINT vs 3D 模型 vs 封装标注）</h2>
<table><thead><tr><th>位号</th><th>值</th><th>PCB/原理图封装</th><th>3D 模型</th><th>供应商封装</th><th>冲突尺寸码</th></tr></thead><tbody>{desync_rows}</tbody></table></section>
<section><h2>2. 同一 MPN 对应多个标称值候选（防“复制改值未改料号”，已按单位规范化比较）</h2>
<table><thead><tr><th>MPN</th><th>数量</th><th>位号（前 12 个）</th><th>出现的标称值</th></tr></thead><tbody>{mpn_rows}</tbody></table></section>
<section><h2>3. 缺失采购字段（MPN / 立创料号）</h2>
<table><thead><tr><th>位号</th><th>值</th><th>封装</th><th>缺失字段</th></tr></thead><tbody>{miss_rows}</tbody></table></section>{diff_html}
<footer>说明：本报告由 <code>scripts/cloud_readonly_audit.py</code> 只读生成（零云端写入）。范围：{esc(scope_text)}（{esc(summary.get('pagesAudited', 1))} 页 / {esc(summary.get('schematicDocsAudited', 1))} 个原理图文档；本次切页 {esc(summary.get('tabSwitches', 0))} 次）。所有候选项均需工程师复核确认，不代表自动判定电气等效或替代料可用性。</footer>
</div></body></html>
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--live", action="store_true", help="read from connected EasyEDA Pro via easyeda-gateway")
    src.add_argument("--netlist-file", type=Path, help="saved get_netlist JSON or raw Protel2 netlist file")
    parser.add_argument("--all-pages", action="store_true", help="live only: iterate all schematic pages (temporarily switches tabs) and restore the original page")
    parser.add_argument("--bridge", type=Path, default=DEFAULT_BRIDGE, help="path to easyeda-gateway bridge.mjs")
    parser.add_argument("--project-name", default=None, help="override project name in output snapshot")
    parser.add_argument("--baseline", type=Path, default=None, help="baseline cloud_snapshot.json to diff against")
    parser.add_argument("--protected-refs", default="", help="comma-separated refs that must stay unchanged (fields and pin->net)")
    parser.add_argument("--out", required=True, type=Path, help="output directory for read-only audit artifacts")
    args = parser.parse_args(argv)

    if args.all_pages and not args.live:
        parser.error("--all-pages requires --live")

    project_name = args.project_name or "cloud-project"
    pages_summary: list[dict[str, Any]] = []
    page_errors: list[dict[str, Any]] = []
    tab_switches = 0
    pages_audited = 1
    docs_audited = 1
    duplicate_refs: list[str] = []
    scope = "active_schematic_page"
    netlist_text = ""

    if args.live:
        status = _call_bridge(args.bridge, "eda_project", {"action": "get_status"})
        if not args.project_name:
            project_name = str((status.get("project") or {}).get("name") or project_name)
        pages_summary = status.get("pages") or []
        if args.all_pages:
            sch_pages = [p for p in pages_summary if p.get("type") == "sch"]
            active_page = next(
                (d.get("uuid") for d in (status.get("documents") or []) if d.get("active") and d.get("type") == "sch"),
                None,
            )
            unique_docs: dict[str, dict[str, Any]] = {}
            page_names_visited: list[str] = []
            try:
                for p in sch_pages:
                    page_name = str(p.get("name") or p.get("uuid"))
                    page_names_visited.append(page_name)
                    try:
                        _call_bridge(args.bridge, "eda_project", {"action": "open_page", "uuid": p["uuid"]})
                        tab_switches += 1
                        text = _fetch_full_netlist(args.bridge)
                        if not text:
                            page_errors.append({"page": page_name, "uuid": p.get("uuid"), "error": "empty netlist"})
                            continue
                        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                        if digest in unique_docs:
                            # Multi-page schematic document: getNetlistFile returns the whole
                            # document netlist (identical hash for each of its pages) -> merge once.
                            unique_docs[digest]["pages"].append(page_name)
                            continue
                        snap, desync = parse_protel2_netlist(text, project_name=project_name, page=page_name)
                        unique_docs[digest] = {"pages": [page_name], "snapshot": snap, "desync": desync}
                    except Exception as exc:  # keep auditing other pages
                        page_errors.append({"page": page_name, "uuid": p.get("uuid"), "error": str(exc)})
            finally:
                if active_page:
                    try:
                        _call_bridge(args.bridge, "eda_project", {"action": "open_page", "uuid": active_page})
                        tab_switches += 1
                    except Exception as exc:
                        page_errors.append({"page": "__restore__", "uuid": active_page, "error": str(exc)})
            parsed: list[tuple[str, dict[str, Any], list[dict[str, Any]]]] = []
            doc_pages: dict[str, list[str]] = {}
            for digest, item in unique_docs.items():
                rep = item["pages"][0]
                parsed.append((rep, item["snapshot"], item["desync"]))
                doc_pages[rep] = item["pages"]
            snapshot, desync_candidates, duplicate_refs = merge_page_snapshots(parsed, doc_pages)
            netlist_sha = hashlib.sha256(";".join(sorted(unique_docs)).encode("utf-8")).hexdigest()
            pages_audited = len(page_names_visited)
            docs_audited = len(unique_docs)
            scope = "all_schematic_pages" if sch_pages else "active_schematic_page"
        else:
            netlist_text = _fetch_full_netlist(args.bridge)
            if not netlist_text:
                print("cloud-readonly-audit: empty netlist returned", file=sys.stderr)
                return 2
            snapshot, desync_candidates = parse_protel2_netlist(netlist_text, project_name=project_name)
            netlist_sha = hashlib.sha256(netlist_text.encode("utf-8")).hexdigest()
            pages_audited = 1
    else:
        netlist_text = _extract_netlist_text(args.netlist_file.read_text(encoding="utf-8"))
        snapshot, desync_candidates = parse_protel2_netlist(netlist_text, project_name=project_name)
        netlist_sha = hashlib.sha256(netlist_text.encode("utf-8")).hexdigest()
        pages_audited = 1

    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    snap_path = out_dir / "cloud_snapshot.json"
    summary_path = out_dir / "audit_summary.json"
    snap_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    mpn_value_candidates, missing_procurement = _analyze_consistency(snapshot["components"])

    diff_payload: dict[str, Any] | None = None
    protected_refs = [r.strip() for r in (args.protected_refs or "").split(",") if r.strip()]
    protected_violations: list[dict[str, Any]] = []
    if args.baseline:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        diff_payload = diff_snapshots(baseline, snapshot)
        diff_payload["baselineFile"] = str(args.baseline)
        if protected_refs:
            protected_violations = check_protected_refs(protected_refs, baseline, snapshot)
        (out_dir / "audit_diff.json").write_text(json.dumps(diff_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary: dict[str, Any] = {
        "schema": "cloud-readonly-audit/v1",
        "mode": "live" if args.live else "offline_file",
        "scope": scope,
        "readOnly": True,
        "cloudWrites": 0,
        "projectName": project_name,
        "pagesCount": len(pages_summary),
        "schematicPages": sum(1 for p in pages_summary if p.get("type") == "sch"),
        "pcbDocs": sum(1 for p in pages_summary if p.get("type") == "pcb"),
        "pagesAudited": pages_audited,
        "schematicDocsAudited": docs_audited,
        "docPages": (snapshot.get("docPages") if isinstance(snapshot, dict) else None) or {},
        "tabSwitches": tab_switches,
        "pageErrors": page_errors,
        "duplicateRefs": duplicate_refs,
        "crossPageNetsMerged": False,
        "components": len(snapshot["components"]),
        "nets": len(snapshot["nets"]),
        "netlistSha256": netlist_sha,
        "desyncCandidatesCount": len(desync_candidates),
        "desyncCandidates": desync_candidates,
        "mpnValueCandidatesCount": len(mpn_value_candidates),
        "mpnValueCandidates": mpn_value_candidates,
        "missingProcurementCount": len(missing_procurement),
        "missingProcurementFields": missing_procurement,
    }
    if diff_payload is not None:
        summary["diff"] = diff_payload
        summary["protectedRefs"] = protected_refs
        summary["protectedViolations"] = protected_violations
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    html_path = out_dir / "audit_report.html"
    html_path.write_text(_build_html_report(summary), encoding="utf-8")
    print(
        f"CLOUD-READONLY-AUDIT OK scope={scope} pages_audited={pages_audited} "
        f"components={summary['components']} nets={summary['nets']} "
        f"desync_candidates={summary['desyncCandidatesCount']} "
        f"mpn_value_candidates={summary['mpnValueCandidatesCount']} "
        f"missing_procurement={summary['missingProcurementCount']} "
        f"tab_switches={tab_switches} cloud_writes=0 out={out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
