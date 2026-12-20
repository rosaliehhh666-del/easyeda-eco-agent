"""Report writers: report.json / report.md / self-contained report.html / junit.xml.

``write_report`` dispatches on ``result["schema"]``:

- ``verify/v1`` -> ``report.json`` + ``report.md`` + ``report.html`` + ``junit.xml``
  plus the three G15 evidence files (``readback.json`` / ``hashes.json`` /
  ``netlist.diff.json``) whenever a trace section is present;
- ``golden/v1`` -> ``golden.json`` + ``golden.md``;
- ``matrix/v1`` -> ``matrix.json`` + ``matrix.md`` + ``matrix.html``.

The HTML output is fully self-contained (inline CSS, no scripts, no external
assets) so a report can be archived or submitted as a single file.
"""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Iterable, Sequence
from xml.sax.saxutils import escape as xml_escape

_STATE_CLASS = {"PASS": "pass", "PASSED": "pass", "FAIL": "fail", "FAILED": "fail", "BLOCKED": "blocked", "SKIP": "skip", "NOT_CONVERGED": "fail", "INVALID": "fail", "ROLLBACK_FAILED": "fail"}


# ---------------------------------------------------------------------------
# generic helpers
# ---------------------------------------------------------------------------


def _dump_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _md(value: Any) -> str:
    if value is None:
        return "—"
    text = str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")
    return text if text else "—"


def _md_table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    lines = ["| " + " | ".join(_md(h) for h in headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(_md(cell) for cell in row) + " |")
    return "\n".join(lines)


def _h(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _badge(state: Any) -> str:
    text = "" if state is None else str(state)
    css = _STATE_CLASS.get(text, "unknown")
    return f'<span class="badge {css}">{_h(text or "—")}</span>'


def _html_table(headers: Sequence[str], rows: Iterable[Sequence[str]], *, raw: bool = False) -> str:
    head = "".join(f"<th>{_h(h)}</th>" for h in headers)
    body_rows: list[str] = []
    for row in rows:
        cells = "".join(f"<td>{cell if raw else _h(cell)}</td>" for cell in row)
        body_rows.append(f"<tr>{cells}</tr>")
    if not body_rows:
        body_rows.append(f'<tr><td colspan="{len(headers)}" class="empty">（无）</td></tr>')
    return f'<table><thead><tr>{head}</tr></thead><tbody>{"".join(body_rows)}</tbody></table>'


def _html_page(title: str, subtitle: str, state: str, body: str) -> str:
    css = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { margin: 0; padding: 32px 24px 64px; background: #f5f6f8; color: #1f2329;
  font: 14px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif; }
main { max-width: 1120px; margin: 0 auto; }
header.hero { background: #ffffff; border: 1px solid #e3e6eb; border-radius: 10px; padding: 22px 26px; margin-bottom: 18px; }
header.hero h1 { margin: 0 0 6px; font-size: 22px; font-weight: 650; letter-spacing: .2px; }
header.hero p { margin: 0; color: #5b6470; font-size: 13px; }
header.hero .state-line { margin-top: 12px; display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
section { background: #ffffff; border: 1px solid #e3e6eb; border-radius: 10px; padding: 18px 22px; margin-bottom: 16px; }
section h2 { margin: 0 0 12px; font-size: 16px; font-weight: 650; border-left: 3px solid #3b6cf6; padding-left: 9px; }
section h3 { margin: 16px 0 8px; font-size: 14px; font-weight: 600; color: #333a45; }
table { width: 100%; border-collapse: collapse; font-size: 13px; margin: 4px 0 8px; }
th, td { border: 1px solid #e3e6eb; padding: 6px 9px; text-align: left; vertical-align: top; word-break: break-word; }
th { background: #f0f2f5; font-weight: 600; }
td.empty { color: #8a93a0; text-align: center; }
.badge { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 12px; font-weight: 600; letter-spacing: .3px; }
.badge.pass { background: #e6f6ec; color: #1a7f45; border: 1px solid #b8e3c9; }
.badge.fail { background: #fdecec; color: #b42318; border: 1px solid #f5c2be; }
.badge.skip, .badge.blocked { background: #fff5e0; color: #8a5a00; border: 1px solid #f2d59b; }
.badge.unknown { background: #eef0f3; color: #5b6470; border: 1px solid #dfe3e8; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 10px; }
.card { border: 1px solid #e3e6eb; border-radius: 8px; padding: 10px 12px; background: #fafbfc; }
.card .k { font-size: 12px; color: #6b7480; }
.card .v { font-size: 15px; font-weight: 600; margin-top: 2px; word-break: break-all; }
code, pre { font-family: ui-monospace, SFMono-Regular, Consolas, "Liberation Mono", monospace; font-size: 12px; }
pre { background: #f6f7f9; border: 1px solid #e3e6eb; border-radius: 8px; padding: 10px 12px; overflow-x: auto; margin: 6px 0; }
ul.plain { margin: 4px 0 8px; padding-left: 20px; }
.muted { color: #6b7480; }
footer { color: #8a93a0; font-size: 12px; text-align: center; margin-top: 20px; }
@media print { body { background: #fff; padding: 0; } section, header.hero { border: 1px solid #ccc; break-inside: avoid; } }
"""
    return (
        "<!DOCTYPE html>\n<html lang=\"zh-CN\">\n<head>\n<meta charset=\"utf-8\">\n"
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_h(title)}</title>\n<style>{css}</style>\n</head>\n<body>\n<main>\n"
        f'<header class="hero"><h1>{_h(title)}</h1><p>{_h(subtitle)}</p>'
        f'<div class="state-line">{_badge(state)}</div></header>\n{body}\n'
        '<footer>Generated by Delta · easyeda-eco-agent (eir). Self-contained report.</footer>\n'
        "</main>\n</body>\n</html>\n"
    )


# ---------------------------------------------------------------------------
# verify/v1 — markdown
# ---------------------------------------------------------------------------


def render_verify_markdown(report: dict[str, Any]) -> str:
    out: list[str] = []
    state = report.get("state")
    out.append(f"# eir verify 报告 — {state}")
    out.append("")
    meta_rows = [
        ("项目", (report.get("project") or {}).get("friendlyName") or (report.get("project") or {}).get("name")),
        ("原理图", f"{(report.get('schematic') or {}).get('name')}:{(report.get('schematic') or {}).get('page')}"),
        ("变更单", report.get("changesetId")),
        ("需求", report.get("request")),
        ("退出码", report.get("exitCode")),
        ("生成时间", report.get("generatedAt")),
    ]
    out.append(_md_table(["项", "值"], meta_rows))
    out.append("")
    out.append("## 检查结论")
    out.append("")
    summary = report.get("summary") or {}
    if summary:
        out.append(_md_table(["检查", "状态"], [(k, v) for k, v in summary.items()]))
    else:
        out.append("（无检查项）")
    out.append("")
    if report.get("degraded"):
        out.append("## 降级")
        out.append("")
        out.append(
            _md_table(
                ["能力", "状态", "critical", "原因"],
                [
                    (d.get("capability"), d.get("state"), "yes" if d.get("critical") else "no", d.get("reason"))
                    for d in report["degraded"]
                ],
            )
        )
        out.append("")
    blocked = report.get("blockedBy") or {}
    if blocked.get("criticalCapabilities") or blocked.get("criticalSkips"):
        out.append("## 阻塞项")
        out.append("")
        if blocked.get("criticalCapabilities"):
            out.append(f"- critical 能力不可用：{', '.join(map(str, blocked['criticalCapabilities']))}")
        for item in blocked.get("criticalSkips") or []:
            out.append(f"- critical SKIP：{item.get('where')}（{item.get('capability')}）{item.get('reason') or ''}")
        out.append("")

    sections = report.get("sections") or {}
    intent = sections.get("intent")
    if intent is not None:
        out.append("## 意图断言")
        out.append("")
        out.append(f"状态：{intent.get('state')}；{intent.get('reason') or ''}")
        if intent.get("summary"):
            s = intent["summary"]
            out.append("")
            out.append(f"共 {s.get('total', 0)} 条：PASS {s.get('pass', 0)} / FAIL {s.get('fail', 0)} / SKIP {s.get('skip', 0)}")
        if intent.get("results"):
            out.append("")
            out.append(
                _md_table(
                    ["块", "require", "类型", "状态"],
                    [(r.get("block"), r.get("require"), r.get("type"), r.get("state")) for r in intent["results"]],
                )
            )
        if intent.get("lint") and intent["lint"].get("issues"):
            out.append("")
            out.append(_md_table(["级别", "代码", "位置", "消息"], [(i.get("severity"), i.get("code"), i.get("path"), i.get("message")) for i in intent["lint"]["issues"]]))
        out.append("")

    regression = sections.get("regression")
    if regression is not None:
        out.append("## 回归测试")
        out.append("")
        out.append(f"状态：{regression.get('state')}；{regression.get('reason') or ''}")
        if regression.get("tests"):
            out.append("")
            out.append(_md_table(["测试", "说明", "状态"], [(t.get("id"), t.get("description"), t.get("state")) for t in regression["tests"]]))
        out.append("")

    glob = sections.get("global")
    if glob is not None:
        out.append("## 全局规则")
        out.append("")
        out.append(_md_table(["规则", "状态", "证据摘要"], [(r.get("rule"), r.get("state"), json.dumps(r.get("evidence"), ensure_ascii=False)) for r in glob.get("results") or []]))
        out.append("")

    protected = sections.get("protected")
    if protected is not None:
        out.append("## 保护对象")
        out.append("")
        out.append(f"状态：{protected.get('state')}；声明 {protected.get('declared', 0)} 项；{protected.get('reason') or ''}")
        if protected.get("results"):
            out.append("")
            out.append(
                _md_table(
                    ["类型", "对象", "状态", "改前", "改后"],
                    [
                        (r.get("kind"), json.dumps(r.get("object"), ensure_ascii=False), r.get("state"), json.dumps(r.get("before"), ensure_ascii=False), json.dumps(r.get("after"), ensure_ascii=False))
                        for r in protected["results"]
                    ],
                )
            )
        hashes = (protected.get("protectedHash") or {})
        out.append("")
        out.append(f"- selected protected_hash 改前=改后：{(hashes.get('selected') or {}).get('equal')}（before `{(hashes.get('selected') or {}).get('before')}` / after `{(hashes.get('selected') or {}).get('after')}`）")
        out.append(f"- snapshot protected_hash 改前=改后：{(hashes.get('snapshot') or {}).get('equal')}")
        out.append("")

    diff = sections.get("diff")
    if diff is not None:
        out.append("## 四层差异")
        out.append("")
        file_layer = diff.get("file") or {}
        out.append("### 文件层")
        out.append("")
        raw = file_layer.get("raw") or {}
        out.append(f"- raw_hash 相等：{raw.get('equal')}（before `{raw.get('before')}` / after `{raw.get('after')}`）")
        files = file_layer.get("files")
        if files:
            out.append(f"- 新增：{', '.join(files.get('added') or []) or '无'}")
            out.append(f"- 删除：{', '.join(files.get('removed') or []) or '无'}")
            out.append(f"- 变更：{', '.join(files.get('changed') or []) or '无'}")
            out.append(f"- 未变：{', '.join(files.get('unchanged') or []) or '无'}")
        out.append("")
        obj = diff.get("object") or {}
        out.append("### 对象层")
        out.append("")
        comps = obj.get("components") or {}
        out.append(f"- 器件新增：{comps.get('added') or []}；删除：{comps.get('removed') or []}；字段变更：{comps.get('changed') or []}")
        nets = obj.get("nets") or {}
        out.append(f"- 网络新增：{[n.get('label') for n in nets.get('added') or []]}；网络删除：{[n.get('label') for n in nets.get('removed') or []]}")
        out.append(f"- 仅显示名变化：{obj.get('display_only') or []}")
        out.append("")
        electrical = diff.get("electrical") or {}
        out.append("### 电气层")
        out.append("")
        sem = electrical.get("semanticHash") or {}
        out.append(f"- semantic_hash 相等：{sem.get('equal')}（before `{sem.get('before')}` / after `{sem.get('after')}`）")
        delta = electrical.get("bomDelta") or {}
        out.append(f"- BOM 差异：+{delta.get('add', 0)} / -{delta.get('remove', 0)} / ~{delta.get('replace', 0)}（changed={len(delta.get('changed') or [])}）")
        out.append("")
        intent_layer = diff.get("intent") or {}
        out.append("### 意图层")
        out.append("")
        ih = intent_layer.get("intentHash") or {}
        out.append(f"- intent_hash 相等：{ih.get('equal')}")
        out.append(f"- 块集合：before={intent_layer.get('blocksBefore')} → after={intent_layer.get('blocksAfter')}")
        out.append(f"- 意图断言状态：before={((intent_layer.get('states') or {}).get('before'))} → after={((intent_layer.get('states') or {}).get('after'))}")
        if intent_layer.get("changedRequires"):
            out.append("")
            out.append(_md_table(["require", "改前", "改后"], [(c.get("require"), c.get("before"), c.get("after")) for c in intent_layer["changedRequires"]]))
        out.append("")

    trace = sections.get("trace") or report.get("trace")
    if trace:
        out.append("## 三证（trace）")
        out.append("")
        out.append(f"状态：{trace.get('state')}")
        files = trace.get("files") or {}
        out.append("")
        out.append(
            _md_table(
                ["证据", "状态", "文件"],
                [
                    ("readback", (trace.get("proofs") or {}).get("readback", {}).get("state"), files.get("readback")),
                    ("hash", (trace.get("proofs") or {}).get("hash", {}).get("state"), files.get("hash")),
                    ("netlist", (trace.get("proofs") or {}).get("netlist", {}).get("state"), files.get("netlist")),
                ],
            )
        )
        readback = (trace.get("proofs") or {}).get("readback") or {}
        if readback.get("operations"):
            out.append("")
            out.append(_md_table(["seq", "op", "状态", "说明"], [(op.get("seq"), op.get("op"), op.get("state"), op.get("reason") or "ok") for op in readback["operations"]]))
        hash_proof = (trace.get("proofs") or {}).get("hash") or {}
        out.append("")
        out.append(f"- baseline 哈希一致：{hash_proof.get('baselineMatches')}；目录 raw 与快照一致：{hash_proof.get('directoryRawMatchesSnapshot')}；变化：{hash_proof.get('changed')}")
        net_proof = (trace.get("proofs") or {}).get("netlist") or {}
        delta_net = net_proof.get("delta") or {}
        out.append(f"- 网表：{net_proof.get('before')} → {net_proof.get('after')}；新增网络 {[n.get('label') for n in delta_net.get('added') or []]}，删除网络 {[n.get('label') for n in delta_net.get('removed') or []]}")
        out.append("")

    evidence = report.get("evidence") or {}
    out.append("## 四段证据")
    out.append("")
    bom = evidence.get("bom") or {}
    out.append(f"- **BOM**：{bom.get('total', 0)} 个器件（来源：{bom.get('source')}）；差异 {bom.get('delta')}")
    net_ev = evidence.get("netlist") or {}
    out.append(f"- **网表**：{net_ev.get('after')}（来源：{net_ev.get('source')}）")
    intent_ev = evidence.get("intent") or {}
    out.append(f"- **意图**：{intent_ev.get('state')}，summary={intent_ev.get('summary')}")
    reg_ev = evidence.get("regression") or {}
    out.append(f"- **回归**：{reg_ev.get('state')}，summary={reg_ev.get('summary')}")
    out.append("")
    if bom.get("grouped"):
        out.append("### BOM 行")
        out.append("")
        out.append(_md_table(["料号 / 器件", "值", "封装", "数量"], [(g.get("manufacturerPart"), g.get("value"), g.get("footprint"), g.get("quantity")) for g in bom["grouped"]]))
        out.append("")

    caps = report.get("capabilities") or {}
    if caps.get("provided"):
        out.append("## 能力清单")
        out.append("")
        out.append(
            _md_table(
                ["能力", "状态", "critical"],
                [(name, (entry or {}).get("state"), "yes" if (entry or {}).get("critical") else "no") for name, entry in sorted((caps.get("table") or {}).items())],
            )
        )
        out.append("")
    return "\n".join(out).rstrip() + "\n"


# ---------------------------------------------------------------------------
# verify/v1 — HTML
# ---------------------------------------------------------------------------


def _cards(items: Sequence[tuple[str, Any]]) -> str:
    cards = "".join(f'<div class="card"><div class="k">{_h(k)}</div><div class="v">{_h(v)}</div></div>' for k, v in items)
    return f'<div class="grid">{cards}</div>'


def render_verify_html(report: dict[str, Any]) -> str:
    state = report.get("state") or ""
    body: list[str] = []
    sections = report.get("sections") or {}
    project = report.get("project") or {}
    summary = report.get("summary") or {}

    # overview
    body.append("<section><h2>结论</h2>")
    body.append(
        _cards(
            [
                ("状态", state),
                ("退出码", report.get("exitCode")),
                ("项目", project.get("friendlyName") or project.get("name")),
                ("变更单", report.get("changesetId")),
                ("检查项", ", ".join(report.get("checks") or [])),
                ("生成时间", report.get("generatedAt")),
            ]
        )
    )
    if summary:
        body.append("<h3>检查明细</h3>")
        body.append(_html_table(["检查", "状态"], [[_h(k), _badge(v)] for k, v in summary.items()], raw=True))
    if report.get("request"):
        body.append(f"<p class=\"muted\">需求：{_h(report.get('request'))}</p>")
    body.append("</section>")

    # degraded / blocked
    if report.get("degraded") or (report.get("blockedBy") or {}).get("criticalCapabilities") or (report.get("blockedBy") or {}).get("criticalSkips"):
        body.append("<section><h2>降级与阻塞</h2>")
        if report.get("degraded"):
            body.append(
                _html_table(
                    ["能力", "状态", "critical", "原因"],
                    [[_h(d.get("capability")), _badge(d.get("state")), _h("yes" if d.get("critical") else "no"), _h(d.get("reason"))] for d in report["degraded"]],
                    raw=True,
                )
            )
        blocked = report.get("blockedBy") or {}
        if blocked.get("criticalCapabilities"):
            body.append(f"<p><strong>critical 能力不可用：</strong>{_h(', '.join(map(str, blocked['criticalCapabilities'])))}</p>")
        for item in blocked.get("criticalSkips") or []:
            body.append(f"<p><strong>critical SKIP：</strong>{_h(item.get('where'))}（{_h(item.get('capability'))}）{_h(item.get('reason') or '')}</p>")
        body.append("</section>")

    # intent
    intent = sections.get("intent")
    if intent is not None:
        body.append(f"<section><h2>意图断言 {_badge(intent.get('state'))}</h2>")
        if intent.get("reason"):
            body.append(f"<p class=\"muted\">{_h(intent.get('reason'))}</p>")
        s = intent.get("summary") or {}
        body.append(
            _cards(
                [
                    ("require 总数", s.get("total", 0)),
                    ("PASS", s.get("pass", 0)),
                    ("FAIL", s.get("fail", 0)),
                    ("SKIP", s.get("skip", 0)),
                ]
            )
        )
        rows = intent.get("results") or []
        if rows:
            body.append(
                _html_table(
                    ["块", "require", "断言类型", "状态", "证据摘要"],
                    [
                        [
                            _h(r.get("block")),
                            _h(r.get("require")),
                            _h(r.get("type")),
                            _badge(r.get("state")),
                            _h(json.dumps(r.get("evidence"), ensure_ascii=False)[:400]),
                        ]
                        for r in rows
                    ],
                    raw=True,
                )
            )
        if intent.get("lint") and intent["lint"].get("issues"):
            body.append("<h3>Lint 问题</h3>")
            body.append(
                _html_table(
                    ["级别", "代码", "位置", "消息"],
                    [[_h(i.get("severity")), _h(i.get("code")), _h(i.get("path")), _h(i.get("message"))] for i in intent["lint"]["issues"]],
                )
            )
        body.append("</section>")

    # regression
    regression = sections.get("regression")
    if regression is not None:
        body.append(f"<section><h2>回归测试 {_badge(regression.get('state'))}</h2>")
        if regression.get("reason"):
            body.append(f"<p class=\"muted\">{_h(regression.get('reason'))}</p>")
        if regression.get("tests"):
            body.append(
                _html_table(
                    ["测试", "说明", "状态"],
                    [[_h(t.get("id")), _h(t.get("description")), _badge(t.get("state"))] for t in regression["tests"]],
                    raw=True,
                )
            )
        body.append("</section>")

    # global rules
    glob = sections.get("global")
    if glob is not None:
        body.append(f"<section><h2>全局规则 {_badge(glob.get('state'))}</h2>")
        body.append(
            _html_table(
                ["规则", "状态", "证据摘要"],
                [[_h(r.get("rule")), _badge(r.get("state")), _h(json.dumps(r.get("evidence"), ensure_ascii=False)[:500])] for r in glob.get("results") or []],
                raw=True,
            )
        )
        body.append("</section>")

    # protected
    protected = sections.get("protected")
    if protected is not None:
        body.append(f"<section><h2>保护对象 {_badge(protected.get('state'))}</h2>")
        if protected.get("reason"):
            body.append(f"<p class=\"muted\">{_h(protected.get('reason'))}</p>")
        if protected.get("results"):
            body.append(
                _html_table(
                    ["类型", "对象", "状态", "改前", "改后"],
                    [
                        [
                            _h(r.get("kind")),
                            _h(json.dumps(r.get("object"), ensure_ascii=False)),
                            _badge(r.get("state")),
                            _h(json.dumps(r.get("before"), ensure_ascii=False)),
                            _h(json.dumps(r.get("after"), ensure_ascii=False)),
                        ]
                        for r in protected["results"]
                    ],
                    raw=True,
                )
            )
        h = protected.get("protectedHash") or {}
        sel = h.get("selected") or {}
        snap_h = h.get("snapshot") or {}
        body.append(
            _cards(
                [
                    ("selected protected_hash before", sel.get("before")),
                    ("selected protected_hash after", sel.get("after")),
                    ("selected 相等", sel.get("equal")),
                    ("snapshot protected_hash 改前=改后", snap_h.get("equal")),
                ]
            )
        )
        body.append("</section>")

    # four-layer diff
    diff = sections.get("diff")
    if diff is not None:
        body.append("<section><h2>四层差异</h2>")
        file_layer = diff.get("file") or {}
        raw = file_layer.get("raw") or {}
        files = file_layer.get("files")
        body.append("<h3>文件层</h3>")
        body.append(_cards([("raw_hash 相等", raw.get("equal")), ("raw before", raw.get("before")), ("raw after", raw.get("after"))]))
        if files:
            body.append(
                _html_table(
                    ["状态", "文件"],
                    [["added", _h(p)] for p in files.get("added") or []]
                    + [["removed", _h(p)] for p in files.get("removed") or []]
                    + [["changed", _h(p)] for p in files.get("changed") or []]
                    + [["unchanged", _h(p)] for p in files.get("unchanged") or []],
                    raw=True,
                )
            )
        obj = diff.get("object") or {}
        comps = obj.get("components") or {}
        nets = obj.get("nets") or {}
        body.append("<h3>对象层</h3>")
        body.append(
            _html_table(
                ["类别", "新增", "删除", "变更"],
                [
                    ["器件", _h(comps.get("added")), _h(comps.get("removed")), _h(json.dumps(comps.get("changed"), ensure_ascii=False))],
                    ["网络", _h([n.get("label") for n in nets.get("added") or []]), _h([n.get("label") for n in nets.get("removed") or []]), _h(json.dumps(obj.get("display_only"), ensure_ascii=False))],
                ],
                raw=True,
            )
        )
        electrical = diff.get("electrical") or {}
        sem = electrical.get("semanticHash") or {}
        delta = electrical.get("bomDelta") or {}
        body.append("<h3>电气层</h3>")
        body.append(
            _cards(
                [
                    ("semantic_hash 相等", sem.get("equal")),
                    ("BOM + / - / ~", f"+{delta.get('add', 0)} / -{delta.get('remove', 0)} / ~{delta.get('replace', 0)}"),
                ]
            )
        )
        intent_layer = diff.get("intent") or {}
        body.append("<h3>意图层</h3>")
        body.append(
            _cards(
                [
                    ("intent_hash 相等", (intent_layer.get("intentHash") or {}).get("equal")),
                    ("块 before", ", ".join(intent_layer.get("blocksBefore") or []) or "—"),
                    ("块 after", ", ".join(intent_layer.get("blocksAfter") or []) or "—"),
                    ("断言状态 before → after", f"{(intent_layer.get('states') or {}).get('before')} → {(intent_layer.get('states') or {}).get('after')}"),
                ]
            )
        )
        if intent_layer.get("changedRequires"):
            body.append(
                _html_table(
                    ["require", "改前", "改后"],
                    [[_h(c.get("require")), _badge(c.get("before")), _badge(c.get("after"))] for c in intent_layer["changedRequires"]],
                    raw=True,
                )
            )
        body.append("</section>")

    # trace
    trace = sections.get("trace") or report.get("trace")
    if trace:
        body.append(f"<section><h2>三证（trace） {_badge(trace.get('state'))}</h2>")
        files = trace.get("files") or {}
        proofs = trace.get("proofs") or {}
        body.append(
            _html_table(
                ["证据", "状态", "文件", "摘要"],
                [
                    [
                        "readback",
                        _badge((proofs.get("readback") or {}).get("state")),
                        _h(files.get("readback")),
                        _h(f"{(proofs.get('readback') or {}).get('summary')}"),
                    ],
                    [
                        "hash",
                        _badge((proofs.get("hash") or {}).get("state")),
                        _h(files.get("hash")),
                        _h(f"baselineMatches={(proofs.get('hash') or {}).get('baselineMatches')}, directoryRawMatchesSnapshot={(proofs.get('hash') or {}).get('directoryRawMatchesSnapshot')}"),
                    ],
                    [
                        "netlist",
                        _badge((proofs.get("netlist") or {}).get("state")),
                        _h(files.get("netlist")),
                        _h(f"{(proofs.get('netlist') or {}).get('before')} → {(proofs.get('netlist') or {}).get('after')}"),
                    ],
                ],
                raw=True,
            )
        )
        ops = (proofs.get("readback") or {}).get("operations") or []
        if ops:
            body.append(
                _html_table(
                    ["seq", "op", "状态", "说明"],
                    [[_h(op.get("seq")), _h(op.get("op")), _badge(op.get("state")), _h(op.get("reason") or "ok")] for op in ops],
                    raw=True,
                )
            )
        body.append("</section>")

    # evidence
    evidence = report.get("evidence") or {}
    bom = evidence.get("bom") or {}
    net_ev = evidence.get("netlist") or {}
    body.append("<section><h2>四段证据</h2>")
    body.append(
        _html_table(
            ["证据", "摘要"],
            [
                ["BOM", _h(f"{bom.get('total', 0)} 个器件；delta={json.dumps(bom.get('delta'), ensure_ascii=False)}")],
                ["网表", _h(f"{net_ev.get('after')}；delta={json.dumps((net_ev.get('delta') or {}), ensure_ascii=False)[:500]}")],
                ["意图", _h(f"{(evidence.get('intent') or {}).get('state')}；{(evidence.get('intent') or {}).get('summary')}")],
                ["回归", _h(f"{(evidence.get('regression') or {}).get('state')}；{(evidence.get('regression') or {}).get('summary')}")],
            ],
            raw=True,
        )
    )
    if bom.get("grouped"):
        body.append("<h3>BOM 行</h3>")
        body.append(
            _html_table(
                ["料号 / 器件", "值", "封装", "数量"],
                [[_h(g.get("manufacturerPart")), _h(g.get("value")), _h(g.get("footprint")), _h(g.get("quantity"))] for g in bom["grouped"]],
            )
        )
    body.append("</section>")

    # capabilities
    caps = report.get("capabilities") or {}
    if caps.get("provided"):
        body.append("<section><h2>能力清单</h2>")
        body.append(
            _html_table(
                ["能力", "状态", "critical"],
                [[_h(name), _badge((entry or {}).get("state")), _h("yes" if (entry or {}).get("critical") else "no")] for name, entry in sorted((caps.get("table") or {}).items())],
                raw=True,
            )
        )
        body.append("</section>")

    title = f"eir verify — {state}"
    subtitle = (
        f"项目 {project.get('friendlyName') or project.get('name') or '—'} · "
        f"检查 {', '.join(report.get('checks') or []) or '—'} · 生成于 {report.get('generatedAt') or '—'}"
    )
    return _html_page(title, subtitle, state, "\n".join(body))


# ---------------------------------------------------------------------------
# verify/v1 — junit.xml
# ---------------------------------------------------------------------------


def _xml_attr(value: Any) -> str:
    return xml_escape("" if value is None else str(value)).replace('"', "&quot;")


def render_verify_junit(report: dict[str, Any]) -> str:
    """JUnit XML with one testcase per intent require / regression test / rule / proof."""
    cases: list[tuple[str, str, str, str]] = []  # (classname, name, state, message)
    sections = report.get("sections") or {}
    summary_text = json.dumps(report.get("summary") or {}, ensure_ascii=False)

    intent = sections.get("intent")
    if intent is not None:
        if intent.get("results"):
            for r in intent["results"]:
                message = r.get("reason") or json.dumps(r.get("evidence"), ensure_ascii=False)[:500]
                cases.append((f"intent.{r.get('block')}", str(r.get("require")), str(r.get("state")), str(message or "")))
        elif intent.get("state") != "PASS":
            cases.append(("intent", "lint", str(intent.get("state")), str(intent.get("reason") or "blocks lint failed")))

    regression = sections.get("regression")
    if regression is not None:
        if regression.get("tests"):
            for t in regression["tests"]:
                detail = [
                    f"{c.get('kind')}:{c.get('state')}"
                    for c in t.get("checks") or []
                    if c.get("state") != "PASS"
                ]
                cases.append(("regression", str(t.get("id")), str(t.get("state")), "; ".join(detail)))
        elif regression.get("state") != "PASS":
            cases.append(("regression", "suite", str(regression.get("state")), str(regression.get("reason") or "")))

    glob = sections.get("global")
    if glob is not None:
        for r in glob.get("results") or []:
            cases.append(("global", str(r.get("rule")), str(r.get("state")), json.dumps(r.get("evidence"), ensure_ascii=False)[:500]))

    protected = sections.get("protected")
    if protected is not None:
        if protected.get("results"):
            for r in protected["results"]:
                obj = r.get("object") or {}
                label = obj.get("ref") or obj.get("anchor") or obj.get("kind") or "object"
                cases.append((f"protected.{r.get('kind')}", str(label), str(r.get("state")), str(r.get("reason") or "")))
        elif protected.get("state") != "PASS":
            cases.append(("protected", "protected", str(protected.get("state")), str(protected.get("reason") or "")))

    trace = sections.get("trace")
    if trace:
        for name, proof in (trace.get("proofs") or {}).items():
            cases.append((f"trace", str(name), str(proof.get("state")), str(proof.get("reason") or "")))

    if not cases:
        cases.append(("verify", "overall", str(report.get("state")), summary_text))

    failures = sum(1 for c in cases if c[2] == "FAIL")
    skipped = sum(1 for c in cases if c[2] in ("SKIP", "BLOCKED"))
    lines = ['<?xml version="1.0" encoding="UTF-8"?>']
    lines.append(
        f'<testsuites name="eir-verify" tests="{len(cases)}" failures="{failures}" skipped="{skipped}">'
    )
    lines.append(
        f'  <testsuite name="eir-verify" tests="{len(cases)}" failures="{failures}" skipped="{skipped}" '
        f'timestamp="{_xml_attr(report.get("generatedAt") or "")}">'
    )
    for classname, name, state, message in cases:
        lines.append(f'    <testcase classname="{_xml_attr(classname)}" name="{_xml_attr(name)}">')
        if state == "FAIL":
            lines.append(f'      <failure message="{_xml_attr(message[:900])}">{xml_escape(message)}</failure>')
        elif state in ("SKIP", "BLOCKED"):
            lines.append(f'      <skipped message="{_xml_attr(message[:900] or state)}"/>')
        lines.append("    </testcase>")
    lines.append("  </testsuite>")
    lines.append("</testsuites>")
    return "\n".join(lines) + "\n"


def write_verify_report(report: dict[str, Any], out_dir: str | Path) -> dict[str, str]:
    """Write report.{json,md,html} + junit.xml (+ trace evidence files) into *out_dir*."""
    out = Path(out_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    paths: dict[str, str] = {}
    trace = report.get("trace")
    if isinstance(trace, dict) and isinstance(trace.get("proofs"), dict):
        proofs = trace["proofs"]
        files = {"readback": "readback.json", "hash": "hashes.json", "netlist": "netlist.diff.json"}
        for key, filename in files.items():
            if key in proofs:
                _dump_json(out / filename, proofs[key])
                paths[f"trace.{key}"] = str(out / filename)
        trace["files"] = files
        trace["outDir"] = str(out)
    _dump_json(out / "report.json", report)
    (out / "report.md").write_text(render_verify_markdown(report), encoding="utf-8")
    (out / "report.html").write_text(render_verify_html(report), encoding="utf-8")
    (out / "junit.xml").write_text(render_verify_junit(report), encoding="utf-8")
    paths.update(
        {
            "json": str(out / "report.json"),
            "md": str(out / "report.md"),
            "html": str(out / "report.html"),
            "junit": str(out / "junit.xml"),
        }
    )
    report["reports"] = {k: Path(v).name for k, v in paths.items() if not k.startswith("trace.")}
    report["outDir"] = str(out)
    return paths


# ---------------------------------------------------------------------------
# golden/v1
# ---------------------------------------------------------------------------


def render_golden_markdown(report: dict[str, Any]) -> str:
    out: list[str] = []
    out.append(f"# eir golden 报告 — {report.get('state')}")
    out.append("")
    out.append(
        _md_table(
            ["项", "值"],
            [
                ("工程", report.get("project")),
                ("semantic_hash 不变", report.get("semanticEqual")),
                ("raw_hash 不变", report.get("rawEqual")),
                ("写回器件数", (report.get("writtenBack") or {}).get("written")),
                ("save()", (report.get("writtenBack") or {}).get("saveOk")),
                ("persist", json.dumps((report.get("writtenBack") or {}).get("persist"), ensure_ascii=False)[:200]),
                ("生成时间", report.get("generatedAt")),
            ],
        )
    )
    out.append("")
    hashes = report.get("hashes") or {}
    out.append("## 四哈希")
    out.append("")
    out.append(
        _md_table(
            ["哈希", "改前", "改后", "一致"],
            [
                (key, (hashes.get("before") or {}).get(key), (hashes.get("after") or {}).get(key), (report.get("hashEquality") or {}).get(key))
                for key in ("raw", "semantic", "intent", "protected")
            ],
        )
    )
    out.append("")
    if report.get("reason"):
        out.append(f"**原因**：{report.get('reason')}")
        out.append("")
    diffs = report.get("differences") or []
    out.append("## 语义差异")
    out.append("")
    if diffs:
        out.append(_md_table(["类别", "对象", "说明"], [(d.get("kind"), d.get("ref") or d.get("label"), json.dumps({k: v for k, v in d.items() if k not in ("kind", "ref", "label")}, ensure_ascii=False)) for d in diffs]))
    else:
        out.append("无（semantic_hash 改前=改后）")
    out.append("")
    raw_changes = (report.get("rawFileDiff") or {}).get("files")
    if raw_changes:
        out.append("## 文件层 raw 差异（允许）")
        out.append("")
        out.append(f"- 新增：{raw_changes.get('added') or []}")
        out.append(f"- 删除：{raw_changes.get('removed') or []}")
        out.append(f"- 变更：{raw_changes.get('changed') or []}")
        out.append("")
    if report.get("restored"):
        out.append("## 失败后的恢复")
        out.append("")
        out.append(f"- 已将工程恢复到 golden 前备份：{json.dumps(report.get('restored'), ensure_ascii=False)[:400]}")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def write_golden_report(report: dict[str, Any], out_dir: str | Path) -> dict[str, str]:
    out = Path(out_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    _dump_json(out / "golden.json", report)
    (out / "golden.md").write_text(render_golden_markdown(report), encoding="utf-8")
    return {"json": str(out / "golden.json"), "md": str(out / "golden.md")}


# ---------------------------------------------------------------------------
# matrix/v1
# ---------------------------------------------------------------------------


def render_matrix_markdown(report: dict[str, Any]) -> str:
    out: list[str] = []
    summary = report.get("summary") or {}
    out.append(f"# eir matrix 报告 — {report.get('state')}")
    out.append("")
    out.append(
        _md_table(
            ["项", "值"],
            [
                ("commit", report.get("commit")),
                ("工作区未提交改动", report.get("workingTreeDirty")),
                ("案例集哈希", (report.get("caseSet") or {}).get("hash")),
                ("生成时间", report.get("generatedAt")),
                ("记录日志", report.get("recorded")),
                ("通过单元", f"{summary.get('passed', 0)}/{summary.get('total', 0)}"),
                ("全部案例通过的厂商", ", ".join(summary.get("providersPassedAllCases") or []) or "—"),
                ("M1 底线（≥{} 家）".format(summary.get("minProviders", 2)), summary.get("baselineMet")),
                ("加分（≥3 家）", summary.get("bonusMet")),
            ],
        )
    )
    out.append("")
    out.append("## 矩阵")
    out.append("")
    out.append(
        _md_table(
            ["案例", "厂商 / 模型", "版本", "类型", "状态", "期望", "通过", "轮次", "退出码", "耗时(ms)"],
            [
                (
                    c.get("case"),
                    f"{c.get('providerName')} ({c.get('provider')})",
                    c.get("providerVersion"),
                    c.get("kind"),
                    c.get("state"),
                    json.dumps(c.get("expected"), ensure_ascii=False),
                    c.get("passed"),
                    c.get("rounds"),
                    c.get("exitCode"),
                    c.get("durationMs"),
                )
                for c in report.get("cells") or []
            ],
        )
    )
    out.append("")
    out.append("## 厂商配置")
    out.append("")
    out.append(
        _md_table(
            ["id", "名称", "版本", "kind", "type", "命令"],
            [
                (
                    p.get("id"),
                    p.get("name"),
                    p.get("version"),
                    p.get("kind"),
                    p.get("type"),
                    " ".join(map(str, p.get("command") or [])) or "(builtin-template)",
                )
                for p in report.get("providers") or []
            ],
        )
    )
    out.append("")
    if report.get("logs"):
        out.append("## 日志")
        out.append("")
        for c in report.get("cells") or []:
            if c.get("log"):
                out.append(f"- `{c.get('case')}` × `{c.get('provider')}`：`{c.get('log')}`")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def render_matrix_html(report: dict[str, Any]) -> str:
    state = report.get("state") or ""
    summary = report.get("summary") or {}
    body: list[str] = []
    body.append("<section><h2>汇总</h2>")
    body.append(
        _cards(
            [
                ("状态", state),
                ("commit", (report.get("commit") or "—")[:12]),
                ("工作区未提交改动", report.get("workingTreeDirty")),
                ("通过单元", f"{summary.get('passed', 0)}/{summary.get('total', 0)}"),
                ("全部案例通过的厂商", ", ".join(summary.get("providersPassedAllCases") or []) or "—"),
                (f"M1 底线（≥{summary.get('minProviders', 2)} 家）", summary.get("baselineMet")),
                ("加分（≥3 家）", summary.get("bonusMet")),
                ("记录日志", report.get("recorded")),
            ]
        )
    )
    body.append("</section>")
    body.append("<section><h2>矩阵</h2>")
    body.append(
        _html_table(
            ["案例", "厂商", "版本", "类型", "状态", "期望", "通过", "轮次", "退出码", "耗时(ms)"],
            [
                [
                    _h(c.get("case")),
                    _h(f"{c.get('providerName')} ({c.get('provider')})"),
                    _h(c.get("providerVersion")),
                    _h(c.get("kind")),
                    _badge(c.get("state")),
                    _h(json.dumps(c.get("expected"), ensure_ascii=False)),
                    _h(c.get("passed")),
                    _h(c.get("rounds")),
                    _h(c.get("exitCode")),
                    _h(c.get("durationMs")),
                ]
                for c in report.get("cells") or []
            ],
            raw=True,
        )
    )
    body.append("</section>")
    body.append("<section><h2>厂商配置</h2>")
    body.append(
        _html_table(
            ["id", "名称", "版本", "kind", "type", "命令"],
            [
                [
                    _h(p.get("id")),
                    _h(p.get("name")),
                    _h(p.get("version")),
                    _h(p.get("kind")),
                    _h(p.get("type")),
                    _h(" ".join(map(str, p.get("command") or [])) or "(builtin-template)"),
                ]
                for p in report.get("providers") or []
            ],
        )
    )
    body.append("</section>")
    if report.get("logs"):
        body.append("<section><h2>日志</h2>")
        body.append(
            _html_table(
                ["案例", "厂商", "日志文件"],
                [[_h(c.get("case")), _h(c.get("provider")), _h(c.get("log"))] for c in report.get("cells") or [] if c.get("log")],
            )
        )
        body.append("</section>")
    title = f"eir matrix — {state}"
    subtitle = f"commit {report.get('commit') or '—'} · 生成于 {report.get('generatedAt') or '—'}"
    return _html_page(title, subtitle, state, "\n".join(body))


def write_matrix_report(report: dict[str, Any], out_dir: str | Path) -> dict[str, str]:
    out = Path(out_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    _dump_json(out / "matrix.json", report)
    (out / "matrix.md").write_text(render_matrix_markdown(report), encoding="utf-8")
    (out / "matrix.html").write_text(render_matrix_html(report), encoding="utf-8")
    return {"json": str(out / "matrix.json"), "md": str(out / "matrix.md"), "html": str(out / "matrix.html")}


# ---------------------------------------------------------------------------
# dispatcher
# ---------------------------------------------------------------------------


def write_report(result: dict[str, Any], out_dir: str | Path) -> dict[str, str]:
    """Write the right report bundle for ``result["schema"]``; return file paths."""
    schema = result.get("schema") if isinstance(result, dict) else None
    if schema == "verify/v1":
        return write_verify_report(result, out_dir)
    if schema == "golden/v1":
        return write_golden_report(result, out_dir)
    if schema == "matrix/v1":
        return write_matrix_report(result, out_dir)
    raise ValueError(f"unsupported report schema: {schema!r}")
