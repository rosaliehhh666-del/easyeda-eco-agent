#!/usr/bin/env python3
"""Delta V2.1 read-only signoff pack ("一键签核包", read-only orchestration).

Collects an existing audit directory (`cloud_readonly_audit.py` output) plus
optional live read-only gateway reads (full Protel2 netlist via read-only
`eda_script`, current-document BOM via read-only `getBomFile`, schematic DRC via
`eda_check run_drc`) into a timestamped `signoff-YYYYMMDD-HHMMSS.zip` with
manifest SHA-256, rule evaluation, an exceptions/signoff sheet and a README.

Safety boundaries:
- Zero writes: only `eda_context` (optional), read-only `eda_script`, and
  `eda_check run_drc` are called. Never `eda_export` / `eda_view` (desktop
  write-path returned SAVE_FAILED in probing), never `eda_order`, never any
  `save_document` / modify / delete / import call. No page switching.
- `signoff_pack.py` never claims to produce Gerber/PDF/screenshots when the
  gateway desktop save path cannot write files; those items are recorded as
  `skipped` with the reason in manifest.json.
- Candidates (desync / MPN multiple values / missing procurement / rule
  findings) are written to the exceptions sheet as **pending confirmation**;
  no signoff is fabricated.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import shutil
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BRIDGE = Path.home() / ".easyeda-gateway" / "bridge.mjs"
DEFAULT_RULES = ROOT / "templates" / "rules" / "official"
DEFAULT_OUT = ROOT / ".eir_tmp" / "signoff-packs"
PACK_SCHEMA = "signoff-pack/v1"
ALLOWED_GATEWAY_TOOLS = {"eda_context", "eda_script", "eda_check", "eda_project"}


class SignoffError(RuntimeError):
    pass


def _load_script(name: str, filename: str):
    script = ROOT / "scripts" / filename
    spec = importlib.util.spec_from_file_location(name, script)
    if spec is None or spec.loader is None:
        raise SignoffError(f"cannot load {script}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class BridgeSignoffOps:
    """Read-only gateway operations used by the signoff pack (no writes)."""

    def __init__(self, bridge: Path = DEFAULT_BRIDGE, timeout: int = 180) -> None:
        self.bridge = Path(bridge)
        self.timeout = timeout
        self.calls: list[str] = []
        self._audit_mod = _load_script("cloud_readonly_audit_for_signoff", "cloud_readonly_audit.py")

    def _call(self, tool: str, args: dict[str, Any]) -> Any:
        if tool not in ALLOWED_GATEWAY_TOOLS:
            raise SignoffError(f"tool '{tool}' is not allowed in read-only signoff pack")
        self.calls.append(tool)
        import subprocess

        cmd = ["node", str(self.bridge), "call", tool, json.dumps(args, ensure_ascii=False)]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=self.timeout)
        if res.returncode != 0:
            raise SignoffError(f"gateway {tool} failed (exit {res.returncode}): {res.stderr or res.stdout}")
        data = json.loads(res.stdout)
        if isinstance(data, dict) and data.get("status") == "error":
            raise SignoffError(f"gateway {tool} error: {data.get('error')}")
        return data

    def _script_text(self, code: str, intent: str) -> str:
        self.calls.append("eda_script")
        import subprocess

        cmd = [
            "node",
            str(self.bridge),
            "call",
            "eda_script",
            json.dumps({"code": code, "intent": intent}, ensure_ascii=False),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=self.timeout)
        if res.returncode != 0:
            raise SignoffError(f"gateway eda_script failed (exit {res.returncode}): {res.stderr or res.stdout}")
        out = res.stdout
        stripped = out.lstrip()
        if stripped.startswith("{"):
            payload = json.loads(stripped)
            if isinstance(payload, dict) and payload.get("__largeResult"):
                raw = Path(payload["path"]).read_text(encoding="utf-8")
                value = json.loads(raw)
                if not isinstance(value, str):
                    raise SignoffError("unexpected large-result payload type")
                return value
            if isinstance(payload, dict) and payload.get("status") == "error":
                raise SignoffError(str(payload.get("error")))
            for key in ("result", "text", "netlist"):
                if isinstance(payload.get(key), str):
                    return payload[key]
        return out

    def get_context(self) -> dict[str, Any]:
        data = self._call("eda_context", {})
        return data if isinstance(data, dict) else {}

    def get_project_status(self) -> dict[str, Any]:
        # Read-only: hardcoded get_status action only (never save_document / open_page).
        data = self._call("eda_project", {"action": "get_status"})
        return data if isinstance(data, dict) else {}

    def get_netlist(self) -> str:
        return self._script_text(
            "const f = await eda.sch_ManufactureData.getNetlistFile('delta_signoff', 'Protel2');\n"
            "if (!f) { throw new Error('empty netlist file'); }\n"
            "const text = await f.text();\n"
            "if (!text) { throw new Error('empty netlist text'); }\n"
            "return text;\n",
            "V2.1 signoff read-only netlist fetch",
        )

    def get_bom(self) -> str:
        return self._script_text(
            "const f = await eda.sch_ManufactureData.getBomFile('delta_signoff', 'csv');\n"
            "if (!f) { throw new Error('empty bom file'); }\n"
            "const text = await f.text();\n"
            "if (!text) { throw new Error('empty bom text'); }\n"
            "return text;\n",
            "V2.1 signoff read-only BOM fetch",
        )

    def run_schematic_drc(self) -> dict[str, Any]:
        data = self._call("eda_check", {"action": "run_drc", "target": "schematic"})
        return data if isinstance(data, dict) else {}


def _stamp(now: datetime) -> str:
    return now.strftime("%Y%m%d-%H%M%S")


def _write_csv_from_snapshot(snapshot: dict[str, Any], target: Path) -> int:
    comps = snapshot.get("components") or []
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["Designator", "Value", "Footprint", "Manufacturer Part", "Supplier Part", "Page"])
        for c in comps:
            writer.writerow(
                [
                    c.get("ref") or "",
                    c.get("value") or "",
                    c.get("footprint") or "",
                    c.get("manufacturerPart") or "",
                    c.get("supplierPart") or "",
                    c.get("page") or "",
                ]
            )
    return len(comps)


def _build_exceptions_md(
    summary: dict[str, Any], rule_eval: dict[str, Any], project_name: str, stamp: str, scope_mismatch: dict[str, Any] | None = None
) -> str:
    lines: list[str] = []
    lines.append(f"# 发版前异常确认单（签核包） · {project_name}")
    lines.append("")
    if scope_mismatch and scope_mismatch.get("detected"):
        lines.append(
            f"> **范围不一致警告（已人工允许）**：体检目录来自 `{scope_mismatch.get('auditProject')}`，"
            f"实时读取来自 `{scope_mismatch.get('liveProject')}`；本包不能作为单一工程的签核依据。"
        )
        lines.append("")
    lines.append(f"- 生成时间：{stamp}")
    lines.append(f"- 体检模式：{summary.get('mode')} ｜ 范围：{summary.get('scope')} ｜ 页数：{summary.get('pagesAudited', 1)} ｜ 文档数：{summary.get('schematicDocsAudited', 1)}")
    lines.append(f"- 只读：{summary.get('readOnly')} ｜ cloudWrites：{summary.get('cloudWrites')}")
    lines.append("- 说明：以下均为**待人工确认**的候选/发现，不构成自动改版或替代料结论；确认栏留空由工程师/签核人填写。")
    lines.append("")
    lines.append("## 1. 规则包评估")
    lines.append("")
    overall = rule_eval.get("overall") or {}
    counts = rule_eval.get("counts") or {}
    lines.append(f"- 结论：`{overall.get('status')}`（ok={overall.get('ok')}）；规则 {counts.get('rulesTotal')} 条：通过 {counts.get('pass')}、红线失败 {counts.get('gateFailed')}、复核命中 {counts.get('findingsReview')}、不适用 {counts.get('notApplicable')}。")
    for rule in rule_eval.get("rules") or []:
        lines.append(f"  - `{rule['id']}` [{rule['level']}/{rule['severity']}] → **{rule['status']}**（observed={rule.get('observed')}，期望 {rule.get('expected')}）")
    lines.append("")
    lines.append("## 2. 跨层封装/3D/供应商尺寸码失步候选")
    lines.append("")
    desync = summary.get("desyncCandidates") or []
    if desync:
        lines.append("| 位号 | 页 | 封装 | 3D 模型 | 供应商封装 | 确认（通过/整改/忽略） | 备注 |")
        lines.append("|---|---|---|---|---|---|---|")
        for d in desync[:200]:
            lines.append(
                f"| {d.get('ref','')} | {d.get('page','')} | {d.get('footprint','')} | {d.get('model3DTitle','')} | {d.get('supplierFootprint','')} |  |  |"
            )
        if len(desync) > 200:
            lines.append("")
            lines.append(f"（仅列出前 200 条，共 {len(desync)} 条；完整数据见 audit_summary.json）")
    else:
        lines.append("无。")
    lines.append("")
    lines.append("## 3. 同 MPN 多标称值候选")
    lines.append("")
    mpn = summary.get("mpnValueCandidates") or []
    if mpn:
        lines.append("| 制造商料号 | 位号 | 标称值 | 确认 | 备注 |")
        lines.append("|---|---|---|---|---|")
        for m in mpn:
            lines.append(
                f"| {m.get('manufacturerPart','')} | {', '.join(m.get('refs') or [])} | {', '.join(m.get('values') or [])} |  |  |"
            )
    else:
        lines.append("无。")
    lines.append("")
    lines.append("## 4. 缺采购字段器件")
    lines.append("")
    missing = summary.get("missingProcurementFields") or []
    if missing:
        lines.append(f"共 {len(missing)} 项；前 100 项：")
        lines.append("")
        lines.append("| 位号 | 页 | 值 | 封装 | 缺失字段 | 确认 | 备注 |")
        lines.append("|---|---|---|---|---|---|---|")
        for m in missing[:100]:
            lines.append(
                f"| {m.get('ref','')} | {m.get('page','')} | {m.get('value','')} | {m.get('footprint','')} | {', '.join(m.get('missing') or [])} |  |  |"
            )
    else:
        lines.append("无。")
    lines.append("")
    lines.append("## 5. 跨文档重名位号")
    lines.append("")
    dups = summary.get("duplicateRefs") or []
    lines.append(", ".join(str(x) for x in dups) if dups else "无。")
    lines.append("")
    lines.append("## 6. 签核")
    lines.append("")
    lines.append("- 工程师确认人 / 日期：____________________")
    lines.append("- 评审 / 批准人 / 日期：____________________")
    lines.append("- 遗留风险与备注：________________________________________")
    lines.append("")
    lines.append("> 红线：本签核包为只读产出；不得据此宣称云端事务/回滚；候选需人工复核；修复预览（如有）不自动执行。")
    lines.append("")
    return "\n".join(lines) + "\n"


def _build_readme(manifest: dict[str, Any], summary: dict[str, Any]) -> str:
    lines = [
        f"Delta 发版前签核包 · {manifest['projectName']}",
        f"生成时间：{manifest['generatedAt']} ｜ 包名：{manifest['packName']}",
        "",
        "内容：",
        "  - audit_summary.json / audit_report.html / cloud_snapshot.json（只读体检）",
        "  - audit_diff.json（若体检时提供基线）",
        "  - rule_evaluation.json（官方只读规则包评估）",
        "  - exceptions.md（异常确认单，待人工确认，未填签核）",
        "  - bom/（live：EDA 只读 getBomFile 当前文档 BOM；offline：由只读快照派生）",
        "  - netlist.protel2.txt / drc/schematic_drc.json（live 模式只读获取）",
        "  - manifest.json（逐文件 SHA-256、来源、状态、限制）",
        "",
        f"体检摘要：scope={summary.get('scope')} pagesAudited={summary.get('pagesAudited', 1)} "
        f"schematicDocsAudited={summary.get('schematicDocsAudited', 1)} components={summary.get('components')} nets={summary.get('nets')} "
        f"cloudWrites={summary.get('cloudWrites')}",
        "",
        "未包含/降级项（详见 manifest.json）：",
    ]
    for item in manifest.get("items") or []:
        if item.get("status") != "included":
            lines.append(f"  - {item.get('file') or item.get('key')}: {item.get('status')} · {item.get('note') or item.get('reason') or ''}")
    mismatch = manifest.get("scopeMismatch") or {}
    if mismatch.get("detected"):
        lines.append("")
        lines.append(
            f"!! 范围不一致警告：体检来自 {mismatch.get('auditProject')}；实时读取来自 {mismatch.get('liveProject')}；"
            "本包仅供排查，不能作为单一工程签核依据。"
        )
    lines.append("")
    lines.append("红线：只读产出；不提供云端事务/回滚；候选与规则命中均为待人工确认；不自动下单、不自动写入、不做 PCB 同步。")
    lines.append("")
    return "\n".join(lines) + "\n"


def _extract_project_name(status: Any) -> str:
    if isinstance(status, dict):
        proj = status.get("project")
        if isinstance(proj, dict):
            return str(proj.get("name") or proj.get("friendlyName") or "").strip()
    return ""


def build_signoff_pack(
    audit_dir: Path,
    out_dir: Path = DEFAULT_OUT,
    *,
    project_name: str | None = None,
    ops: Any = None,
    now: datetime | None = None,
    rules_path: Path = DEFAULT_RULES,
    allow_project_mismatch: bool = False,
) -> dict[str, Any]:
    audit_dir = Path(audit_dir)
    out_dir = Path(out_dir)
    summary_path = audit_dir / "audit_summary.json"
    if not summary_path.is_file():
        raise SignoffError(f"audit_summary.json not found in {audit_dir}; run cloud_readonly_audit.py first")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    if not isinstance(summary, dict) or summary.get("schema") != "cloud-readonly-audit/v1":
        raise SignoffError("audit_summary.json is not cloud-readonly-audit/v1")
    if summary.get("readOnly") is not True or summary.get("cloudWrites") != 0:
        raise SignoffError("audit summary violates read-only red line (readOnly must be true, cloudWrites must be 0)")

    # Live signoff must refer to the same cloud project as the audit summary (fail closed).
    scope_mismatch: dict[str, Any] = {
        "detected": False,
        "auditProject": summary.get("projectName"),
        "liveProject": None,
        "allowed": bool(allow_project_mismatch),
    }
    if ops is not None:
        try:
            status = ops.get_project_status()
        except Exception as exc:  # noqa: BLE001
            raise SignoffError(f"cannot verify live project identity (get_status failed): {exc}") from exc
        live_project = _extract_project_name(status)
        scope_mismatch["liveProject"] = live_project
        audit_project = str(summary.get("projectName") or "").strip()
        if not live_project:
            raise SignoffError("cannot determine active cloud project name from gateway get_status; refusing to build a live signoff pack")
        if audit_project and live_project != audit_project:
            scope_mismatch["detected"] = True
            if not allow_project_mismatch:
                raise SignoffError(
                    f"live project '{live_project}' differs from audit summary project '{audit_project}'; "
                    "run the read-only audit on the active project first, or pass --allow-project-mismatch"
                )

    when = now or datetime.now(timezone.utc)
    stamp = _stamp(when)
    pack_name = f"signoff-{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    staging = out_dir / pack_name
    suffix = 2
    while staging.exists():
        staging = out_dir / f"{pack_name}-{suffix}"
        pack_name = f"signoff-{stamp}-{suffix}"
        suffix += 1
    staging.mkdir(parents=True)

    proj = project_name or str(summary.get("projectName") or "cloud-project")
    items: list[dict[str, Any]] = []
    tools_called: list[str] = []

    def record(file_rel: str | None, status: str, source: str, note: str = "", key: str | None = None) -> None:
        entry: dict[str, Any] = {"file": file_rel, "status": status, "source": source, "note": note}
        if key:
            entry["key"] = key
        if file_rel and status == "included":
            fp = staging / file_rel
            entry["sha256"] = _sha256_file(fp)
            entry["bytes"] = fp.stat().st_size
        items.append(entry)

    # 1) copy audit artifacts
    for name in ("audit_summary.json", "audit_report.html", "cloud_snapshot.json", "audit_diff.json"):
        src = audit_dir / name
        if src.is_file():
            shutil.copy2(src, staging / name)
            record(name, "included", "audit", "copied from read-only audit output")
        elif name == "audit_report.html":
            record(name, "failed", "audit", "missing audit_report.html in audit dir")
    snapshot_path = staging / "cloud_snapshot.json"
    snapshot: dict[str, Any] = {}
    if snapshot_path.is_file():
        try:
            snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            snapshot = {}

    # 2) rule pack evaluation
    rule_eval: dict[str, Any] = {}
    try:
        rule_pack = _load_script("rule_pack_for_signoff", "rule_pack.py")
        packs, errors, _files = rule_pack.load_packs(rules_path)
        if errors:
            record("rule_evaluation.json", "failed", "rule_pack", "; ".join(errors))
        else:
            rule_eval = rule_pack.evaluate(summary, packs)
            (staging / "rule_evaluation.json").write_text(
                json.dumps(rule_eval, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            record("rule_evaluation.json", "included", "rule_pack", "official read-only rule packs")
    except Exception as exc:  # noqa: BLE001
        record("rule_evaluation.json", "failed", "rule_pack", f"rule evaluation failed: {exc}")

    # 3) live read-only gateway components (netlist / BOM / schematic DRC)
    drc_summary: dict[str, Any] = {"included": False, "passed": None, "errorCount": None, "warningCount": None, "total": None}
    if ops is not None:
        try:
            netlist_text = ops.get_netlist()
            (staging / "netlist.protel2.txt").write_text(netlist_text, encoding="utf-8")
            record("netlist.protel2.txt", "included", "gateway:eda_script(getNetlistFile)", "read-only full Protel2 netlist (document-level)")
        except Exception as exc:  # noqa: BLE001
            record("netlist.protel2.txt", "failed", "gateway:eda_script(getNetlistFile)", str(exc), key="netlist")
        try:
            bom_text = ops.get_bom()
            bom_dir = staging / "bom"
            bom_dir.mkdir(exist_ok=True)
            (bom_dir / "bom_from_eda.csv").write_text(bom_text, encoding="utf-8")
            record("bom/bom_from_eda.csv", "included", "gateway:eda_script(getBomFile)", "read-only current-document BOM (not a full-project manufacture BOM)")
        except Exception as exc:  # noqa: BLE001
            record("bom/bom_from_eda.csv", "failed", "gateway:eda_script(getBomFile)", str(exc), key="bom_from_eda")
        try:
            drc = ops.run_schematic_drc()
            drc_dir = staging / "drc"
            drc_dir.mkdir(exist_ok=True)
            (drc_dir / "schematic_drc.json").write_text(
                json.dumps(drc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            record("drc/schematic_drc.json", "included", "gateway:eda_check(run_drc schematic)", "read-only schematic DRC")
            drc_summary = {
                "included": True,
                "passed": bool(drc.get("passed")) if "passed" in drc else None,
                "errorCount": drc.get("errorCount"),
                "warningCount": drc.get("warningCount"),
                "total": drc.get("total"),
            }
        except Exception as exc:  # noqa: BLE001
            record("drc/schematic_drc.json", "failed", "gateway:eda_check(run_drc schematic)", str(exc), key="schematic_drc")
        tools_called = sorted(set(getattr(ops, "calls", []) or []))
    else:
        record("netlist.protel2.txt", "skipped", "offline", "live mode not requested (--offline)", key="netlist")
        record("bom/bom_from_eda.csv", "skipped", "offline", "live mode not requested (--offline)", key="bom_from_eda")
        record("drc/schematic_drc.json", "skipped", "offline", "live mode not requested (--offline)", key="schematic_drc")

    # 3b) snapshot-derived BOM fallback (always available when snapshot has components)
    if snapshot.get("components"):
        count = _write_csv_from_snapshot(snapshot, staging / "bom" / "bom_from_snapshot.csv")
        record("bom/bom_from_snapshot.csv", "included", "audit:cloud_snapshot.json", f"derived read-only BOM from snapshot ({count} components)")
    else:
        record("bom/bom_from_snapshot.csv", "skipped", "audit:cloud_snapshot.json", "cloud_snapshot.json has no components", key="bom_from_snapshot")

    # 3c) explicitly not attempted in v1 (honest skip + reason)
    record("preview/screenshot_2d.png", "skipped", "gateway:eda_view", "not attempted: desktop save path returned SAVE_FAILED in probe; screenshots may exist from manual capture", key="screenshot_2d")
    record("preview/screenshot_3d.png", "skipped", "gateway:eda_view", "not attempted: desktop save path returned SAVE_FAILED in probe; 3D preview may switch view", key="screenshot_3d")
    record("manufacturing/gerber.zip", "skipped", "gateway:eda_export", "not attempted in v1: desktop export path returned SAVE_FAILED in probe; requires PCB document active", key="gerber")
    record("manufacturing/pick_place.csv", "skipped", "gateway:eda_export", "not attempted in v1: requires PCB document active; desktop export path returned SAVE_FAILED in probe", key="pick_place")
    record("manufacturing/schematic.pdf", "skipped", "gateway:eda_export", "not attempted in v1: desktop export path returned SAVE_FAILED in probe", key="pdf")

    # 4) exceptions sheet
    exceptions_md = _build_exceptions_md(summary, rule_eval, proj, stamp, scope_mismatch)
    (staging / "exceptions.md").write_text(exceptions_md, encoding="utf-8")
    record("exceptions.md", "included", "generated", "pending-confirmation sheet; signoff fields left blank")

    # 5) manifest (written last; does not include its own hash)
    manifest: dict[str, Any] = {
        "schema": PACK_SCHEMA,
        "generatedAt": when.isoformat(timespec="seconds"),
        "packName": pack_name,
        "projectName": proj,
        "readOnly": True,
        "cloudWrites": 0,
        "mode": "live" if ops is not None else "offline",
        "scopeMismatch": scope_mismatch,
        "source": {
            "auditSchema": summary.get("schema"),
            "auditMode": summary.get("mode"),
            "scope": summary.get("scope"),
            "pagesAudited": summary.get("pagesAudited", 1),
            "schematicDocsAudited": summary.get("schematicDocsAudited", 1),
            "components": summary.get("components"),
            "nets": summary.get("nets"),
            "netlistSha256": summary.get("netlistSha256"),
        },
        "ruleEvaluation": {
            "overall": (rule_eval.get("overall") or {}).get("status"),
            "ok": (rule_eval.get("overall") or {}).get("ok"),
            "counts": rule_eval.get("counts") or {},
        },
        "drc": drc_summary,
        "gateway": {"toolsCalled": tools_called, "writeToolsCalled": 0, "allowedTools": sorted(ALLOWED_GATEWAY_TOOLS)},
        "items": items,
        "limits": [
            "Read-only orchestration; no cloud transaction and no byte-level rollback.",
            "Gerber/pick-place/PDF/screenshots are not generated when the gateway desktop save path cannot write files (probe returned SAVE_FAILED).",
            "BOM from EDA is current-document level; use snapshot-derived BOM and netlist for cross-checks.",
            "All candidates/rule findings are pending human confirmation; the signoff sheet is not pre-filled.",
        ],
    }
    readme = _build_readme(manifest, summary)
    (staging / "README.txt").write_text(readme, encoding="utf-8")
    record("README.txt", "included", "generated", "pack summary")
    items.append(
        {
            "file": "manifest.json",
            "status": "included",
            "source": "generated",
            "note": "manifest (self hash omitted; verify via zip sha256 or external hashing)",
        }
    )
    manifest_path = staging / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    manifest_sha = _sha256_file(manifest_path)

    # 6) zip
    zip_path = out_dir / f"{pack_name}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file in sorted(staging.rglob("*")):
            if file.is_file():
                rel = file.relative_to(staging).as_posix()
                zf.write(file, arcname=f"{pack_name}/{rel}")
    zip_sha = _sha256_file(zip_path)
    (out_dir / f"{pack_name}.zip.sha256").write_text(f"{zip_sha}  {pack_name}.zip\n", encoding="utf-8")
    manifest_path = staging / "manifest.json"
    ok = all(i["status"] != "failed" for i in items if i.get("key") not in ("screenshot_2d", "screenshot_3d", "gerber", "pick_place", "pdf"))
    return {
        "zipPath": str(zip_path),
        "zipSha256": zip_sha,
        "stagingDir": str(staging),
        "manifest": manifest,
        "manifestPath": str(manifest_path),
        "manifestSha256": manifest_sha,
        "included": sum(1 for i in items if i["status"] == "included"),
        "skipped": sum(1 for i in items if i["status"] == "skipped"),
        "failed": sum(1 for i in items if i["status"] == "failed"),
        "ok": ok,
    }


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    parser = argparse.ArgumentParser(description="Delta V2.1 read-only signoff pack builder.")
    parser.add_argument("--audit-dir", type=Path, required=True, help="directory produced by cloud_readonly_audit.py")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--project", default=None)
    parser.add_argument("--offline", action="store_true", help="do not call gateway; use only the audit dir")
    parser.add_argument("--allow-project-mismatch", action="store_true", help="diagnostic only: allow live project != audit project (marks the pack invalid for signoff)")
    parser.add_argument("--bridge", type=Path, default=DEFAULT_BRIDGE)
    args = parser.parse_args(argv)
    try:
        ops = None if args.offline else BridgeSignoffOps(args.bridge)
        result = build_signoff_pack(
            args.audit_dir,
            args.out_dir,
            project_name=args.project,
            ops=ops,
            allow_project_mismatch=bool(args.allow_project_mismatch),
        )
        m = result["manifest"]
        print(
            f"SIGNOFF-PACK OK zip={result['zipPath']} sha256={result['zipSha256'][:16]} "
            f"included={result['included']} skipped={result['skipped']} failed={result['failed']} "
            f"rules={m['ruleEvaluation']['overall']} drc_passed={m['drc']['passed']} cloud_writes=0"
        )
        if not result["ok"]:
            print("SIGNOFF-PACK WARNING: some non-degradable item failed; see manifest.json", file=sys.stderr)
            return 1
        return 0
    except SignoffError as exc:
        print(f"SIGNOFF-PACK ERROR {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
