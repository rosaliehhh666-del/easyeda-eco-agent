#!/usr/bin/env python3
"""Controlled cloud write executor for Delta V2 fix plans (experimental).

Status: CODE COMPLETE, UNIT-TESTED WITH MOCKED OPS, **DISABLED BY DEFAULT** and
**NOT YET VERIFIED ON A REAL CLOUD PROJECT**. Real execution requires an
explicit temporary project (`delta-temp-*`), `--execute --allow-write` and the
exact per-plan confirmation token. It never targets the original project name
recorded in the plan, and it only touches `missing_procurement` items whose
changes are limited to `supplierPart` / `manufacturerPart`.

Safety model (not a cloud transaction, not byte-level rollback):
  1. Gate: plan schema, unexecuted plan, temp-project prefix, target project
     differs from plan.projectName, exact confirmation token.
  2. Read-only preflight: every changed field must currently be empty; an
     already-equal value is skipped; any conflicting non-empty value aborts
     the whole run with zero writes.
  3. Write: modify -> save -> read back verify, one item at a time.
  4. On any failure: best-effort property-level restore of original values in
     reverse order and read-back check; the report records whether restore
     succeeded. This is NOT a byte-level rollback and NOT a cloud transaction.
     The cloud gateway has no history/backup/rollback API.

The EasyEDA API field names used by the real bridge ops (`sch_PrimitiveComponent
.modify` / `getAll`) must be validated on a temporary cloud project before this
executor may be advertised as enabled.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BRIDGE = Path.home() / ".easyeda-gateway" / "bridge.mjs"
PLAN_SCHEMA = "cloud-fix-plan/v1"
REPORT_SCHEMA = "cloud-write-execution/v1"
TEMP_PREFIX = "delta-temp-"
ALLOWED_KINDS = {"missing_procurement"}
ALLOWED_FIELDS = {"supplierPart", "manufacturerPart"}
EXISTING_SENTINELS = {"", "-", "none", "null", "n/a", "na", "unknown"}
# EasyEDA attribute keys verified on a disposable temporary project (docs/07 API-57):
# manufacturerId / supplierId. The mapping itself is unit-tested; the executor as a
# whole has not yet been run end-to-end against a real gateway write path.
_EDA_WRITE_FIELD_MAP = {"supplierPart": "supplierId", "manufacturerPart": "manufacturerId"}


def map_changes_to_eda_fields(changes: dict[str, str]) -> dict[str, str]:
    return {_EDA_WRITE_FIELD_MAP.get(k, k): v for k, v in changes.items()}

WriteFn = Callable[[str], None]


class ExecutorError(RuntimeError):
    pass


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    text = str(value).strip().lower()
    return text in EXISTING_SENTINELS


def plan_fingerprint(plan: dict[str, Any], project_name: str) -> str:
    """Deterministic short fingerprint binding the plan items to the target project."""
    items = []
    for item in plan.get("items") or []:
        items.append(
            {
                "ref": item.get("ref"),
                "page": item.get("page"),
                "kind": item.get("kind"),
                "changes": dict(sorted((item.get("changes") or {}).items())),
            }
        )
    canonical = json.dumps(
        {"projectName": project_name, "planProject": plan.get("projectName"), "items": items},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12].upper()


def confirmation_token(plan: dict[str, Any], project_name: str) -> str:
    return f"EXECUTE {plan_fingerprint(plan, project_name)}"


def normalize_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Validate the fix plan structure; raise ExecutorError on any violation."""
    if not isinstance(plan, dict):
        raise ExecutorError("plan must be a JSON object")
    if plan.get("schema") != PLAN_SCHEMA:
        raise ExecutorError(f"plan schema must be '{PLAN_SCHEMA}'")
    if plan.get("executed") is not False:
        raise ExecutorError("plan must come from read-only preview with executed=false")
    if plan.get("requiresHumanConfirmation") is not True:
        raise ExecutorError("plan must declare requiresHumanConfirmation=true")
    items = plan.get("items")
    if not isinstance(items, list) or not items:
        raise ExecutorError("plan has no executable items")
    seen: set[tuple[str, str]] = set()
    normalized = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ExecutorError(f"items[{idx}] must be an object")
        ref = str(item.get("ref") or "").strip()
        page = str(item.get("page") or "").strip()
        if not ref or not page:
            raise ExecutorError(f"items[{idx}] requires ref and page")
        kind = item.get("kind")
        if kind not in ALLOWED_KINDS:
            raise ExecutorError(f"items[{idx}] kind '{kind}' is not allowed for auto-write (only missing_procurement)")
        changes = item.get("changes")
        if not isinstance(changes, dict) or not changes:
            raise ExecutorError(f"items[{idx}] has no changes")
        cleaned: dict[str, str] = {}
        for field, value in changes.items():
            if field not in ALLOWED_FIELDS:
                raise ExecutorError(f"items[{idx}] field '{field}' is not in allowed write fields {sorted(ALLOWED_FIELDS)}")
            if _is_empty(value):
                raise ExecutorError(f"items[{idx}] field '{field}' has empty target value")
            cleaned[field] = str(value).strip()
        key = (page, ref)
        if key in seen:
            raise ExecutorError(f"duplicate plan item for {page}/{ref}")
        seen.add(key)
        normalized.append({"ref": ref, "page": page, "kind": kind, "changes": cleaned})
    return {"projectName": plan.get("projectName"), "items": normalized}


def gate_plan(
    plan: dict[str, Any],
    project_name: str,
    *,
    execute: bool = False,
    allow_write: bool = False,
    confirm: str = "",
) -> dict[str, Any]:
    """Return a gate decision; raises ExecutorError when the request is refused."""
    normalized = normalize_plan(plan)
    project_name = str(project_name or "").strip()
    if not project_name.startswith(TEMP_PREFIX):
        raise ExecutorError(
            f"target project must start with '{TEMP_PREFIX}' (temporary project only); got '{project_name}'"
        )
    if project_name == str(plan.get("projectName") or ""):
        raise ExecutorError("target project must differ from the source project recorded in the plan")
    token = confirmation_token(plan, project_name)
    if execute:
        if not allow_write:
            raise ExecutorError("--execute requires --allow-write")
        if str(confirm).strip() != token:
            raise ExecutorError(f"confirmation token mismatch; required: '{token}'")
    return {
        "plan": normalized,
        "projectName": project_name,
        "fingerprint": plan_fingerprint(plan, project_name),
        "requiredToken": token,
        "execute": bool(execute),
        "allowWrite": bool(allow_write),
        "items": len(normalized["items"]),
    }


class BridgeGatewayOps:
    """Real gateway operations. API parameter names require temporary-project validation."""

    def __init__(self, bridge: Path = DEFAULT_BRIDGE, timeout: int = 180) -> None:
        self.bridge = Path(bridge)
        self.timeout = timeout
        self.call_log: list[dict[str, Any]] = []

    def _call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        self.call_log.append({"tool": tool, "args": args})
        cmd = ["node", str(self.bridge), "call", tool, json.dumps(args, ensure_ascii=False)]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=self.timeout)
        if res.returncode != 0:
            raise ExecutorError(f"gateway {tool} failed (exit {res.returncode}): {res.stderr or res.stdout}")
        data = json.loads(res.stdout)
        if isinstance(data, dict) and data.get("status") == "error":
            err = data.get("error")
            raise ExecutorError(f"gateway {tool} error: {err}")
        return data if isinstance(data, dict) else {"result": data}

    def _script(self, code: str, intent: str) -> dict[str, Any]:
        return self._call("eda_script", {"code": code, "intent": intent})

    def open_page(self, page: str) -> dict[str, Any]:
        return self._call("eda_project", {"action": "open_page", "page": page})

    def read_component(self, page: str, ref: str) -> dict[str, Any]:
        code = (
            "const comps = await eda.sch_PrimitiveComponent.getAll();\n"
            f"const ref = {json.dumps(ref)};\n"
            "const c = (comps || []).find(x => (x.designator || x.Designator) === ref);\n"
            "if (!c) { return { found: false }; }\n"
            "const pick = {};\n"
            "for (const k of ['supplierPart','supplierId','manufacturerPart','manufacturerId','footprint','Footprint','value','Value']) {\n"
            "  if (c[k] !== undefined) { pick[k] = c[k]; }\n"
            "}\n"
            "return { found: true, primitiveId: c.primitiveId || c.primitive_id || null, props: pick };\n"
        )
        data = self._script(code, f"delta write executor read {page}/{ref}")
        result = data.get("result") if isinstance(data.get("result"), dict) else data
        return result if isinstance(result, dict) else {"found": False}

    def modify_component(self, page: str, ref: str, primitive_id: str, changes: dict[str, str]) -> dict[str, Any]:
        mapped = map_changes_to_eda_fields(changes)
        code = (
            "const result = await eda.sch_PrimitiveComponent.modify("
            f"{json.dumps(primitive_id)}, {json.dumps(mapped, ensure_ascii=False)});\n"
            "return { ok: result !== false, result: result === undefined ? null : result };\n"
        )
        return self._script(code, f"delta write executor modify {page}/{ref}")

    def save_document(self, page: str) -> dict[str, Any]:
        return self._call("eda_project", {"action": "save_document"})


def _append_trace(trace: list[dict[str, Any]], action: str, page: str, ref: str, ok: bool, detail: str = "") -> None:
    trace.append(
        {
            "seq": len(trace) + 1,
            "action": action,
            "page": page,
            "ref": ref,
            "ok": ok,
            "detail": detail,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    )


def _current_value(props: dict[str, Any], field: str) -> str:
    # accept either supplierPart or supplierId style keys from the bridge
    aliases = {
        "supplierPart": ("supplierPart", "supplierId"),
        "manufacturerPart": ("manufacturerPart", "manufacturerId", "manufacturerPartNumber"),
    }
    for key in aliases.get(field, (field,)):
        if key in props and props[key] is not None:
            return str(props[key]).strip()
    return ""


def _restore_item(ops: Any, page: str, ref: str, primitive_id: str, originals: dict[str, str], trace: list[dict[str, Any]]) -> tuple[bool, int]:
    """Best-effort property-level restore; returns (verified, save_count)."""
    if not originals:
        return True, 0
    try:
        ops.modify_component(page, ref, primitive_id, originals)
        ops.save_document(page)
        after = ops.read_component(page, ref)
        props = after.get("props") if isinstance(after, dict) else {}
        ok = all(_current_value(props or {}, key) == value for key, value in originals.items())
        _append_trace(trace, "restore", page, ref, ok, "property-level restore" + ("" if ok else " mismatch"))
        return ok, 1
    except Exception as exc:  # noqa: BLE001 - restore failure must be reported, never hidden
        _append_trace(trace, "restore", page, ref, False, f"restore failed: {exc}")
        return False, 0


def execute_plan(
    plan: dict[str, Any],
    project_name: str,
    *,
    ops: Any,
    execute: bool = False,
    allow_write: bool = False,
    confirm: str = "",
) -> dict[str, Any]:
    """Validate the gate, optionally preflight, and (only if execute) write item by item."""
    decision = gate_plan(plan, project_name, execute=execute, allow_write=allow_write, confirm=confirm)
    items = decision["plan"]["items"]
    report: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "dryRun": not decision["execute"],
        "executed": False,
        "aborted": False,
        "abortReason": None,
        "projectName": decision["projectName"],
        "sourceProject": plan.get("projectName"),
        "planFingerprint": decision["fingerprint"],
        "requiredToken": decision["requiredToken"],
        "cloudWrites": 0,
        "preflightDone": False,
        "notATransaction": True,
        "rollbackKind": "property_level_restore_only",
        "counts": {"total": len(items), "planned": 0, "alreadyApplied": 0, "skippedConflict": 0, "verified": 0, "restored": 0, "writeCalls": 0, "saves": 0},
        "items": [],
        "trace": [],
        "warnings": [
            "Real cloud writes are NOT enabled/verified on a real temporary project yet; gateway has no history/backup/rollback API.",
            "Restore is best-effort property-level restore, not byte-level rollback and not a cloud transaction.",
        ],
    }
    trace: list[dict[str, Any]] = report["trace"]

    if ops is None:
        # Gate-only dry run: no gateway calls, no filesystem or cloud writes.
        for item in items:
            report["items"].append(
                {
                    "ref": item["ref"],
                    "page": item["page"],
                    "kind": item["kind"],
                    "changes": item["changes"],
                    "before": {},
                    "status": "planned",
                    "verified": False,
                }
            )
        report["counts"]["planned"] = len(items)
        return report

    report["preflightDone"] = True
    # Read-only preflight (runs for dry-run/preflight and execute): fail closed on any conflict.
    opened_pages: set[str] = set()
    preflight: list[dict[str, Any]] = []
    try:
        for item in items:
            page, ref = item["page"], item["ref"]
            if page not in opened_pages:
                ops.open_page(page)
                opened_pages.add(page)
                _append_trace(trace, "open_page", page, "", True, "preflight")
            before = ops.read_component(page, ref)
            if not before.get("found"):
                report["aborted"] = True
                report["abortReason"] = f"component not found in preflight: {page}/{ref}"
                _append_trace(trace, "preflight", page, ref, False, report["abortReason"])
                return report
            props = before.get("props") or {}
            primitive_id = before.get("primitiveId")
            if not primitive_id:
                report["aborted"] = True
                report["abortReason"] = f"primitiveId missing in preflight: {page}/{ref}"
                _append_trace(trace, "preflight", page, ref, False, report["abortReason"])
                return report
            originals: dict[str, str] = {}
            conflicts: list[str] = []
            already = True
            for field, target in item["changes"].items():
                current = _current_value(props, field)
                originals[field] = current
                if current == target:
                    continue
                already = False
                if not _is_empty(current):
                    conflicts.append(f"{field} already '{current}' != target '{target}'")
            preflight.append({"item": item, "primitiveId": primitive_id, "originals": originals, "already": already, "conflicts": conflicts})
            _append_trace(trace, "preflight", page, ref, not conflicts, "; ".join(conflicts) or ("already applied" if already else "ready"))
        if any(p["conflicts"] for p in preflight):
            report["aborted"] = True
            report["abortReason"] = "preflight conflict; zero writes performed"
            report["counts"]["skippedConflict"] = sum(1 for p in preflight if p["conflicts"])
            return report
    except Exception as exc:  # noqa: BLE001
        report["aborted"] = True
        report["abortReason"] = f"preflight failed: {exc}"
        _append_trace(trace, "preflight", "", "", False, str(exc))
        return report

    for entry in preflight:
        row = {
            "ref": entry["item"]["ref"],
            "page": entry["item"]["page"],
            "kind": entry["item"]["kind"],
            "changes": entry["item"]["changes"],
            "before": entry["originals"],
            "status": "planned",
            "verified": False,
        }
        if entry["already"]:
            row["status"] = "already_applied"
            report["counts"]["alreadyApplied"] += 1
        else:
            report["counts"]["planned"] += 1
        report["items"].append(row)

    if not decision["execute"]:
        return report

    # Execute: write -> save -> verify, item by item. On failure restore in reverse order.
    applied: list[tuple[dict[str, Any], dict[str, Any]]] = []
    try:
        for entry, row in zip(preflight, report["items"]):
            if entry["already"]:
                row["verified"] = True
                row["status"] = "already_applied"
                report["counts"]["verified"] += 1
                continue
            item = entry["item"]
            page, ref, primitive_id = item["page"], item["ref"], entry["primitiveId"]
            ops.modify_component(page, ref, primitive_id, item["changes"])
            report["cloudWrites"] += 1
            report["counts"]["writeCalls"] += 1
            _append_trace(trace, "modify", page, ref, True, json.dumps(item["changes"], ensure_ascii=False))
            applied.append((entry, row))
            ops.save_document(page)
            report["cloudWrites"] += 1
            report["counts"]["saves"] += 1
            _append_trace(trace, "save", page, ref, True, "")
            after = ops.read_component(page, ref)
            props = after.get("props") or {}
            ok = all(_current_value(props, field) == target for field, target in item["changes"].items())
            row["verified"] = ok
            if not ok:
                raise ExecutorError(f"readback mismatch for {page}/{ref}")
            row["status"] = "verified"
            report["counts"]["verified"] += 1
            _append_trace(trace, "verify", page, ref, True, "readback matched")
        report["executed"] = True
        return report
    except Exception as exc:  # noqa: BLE001 - failure path must restore and report
        report["abortReason"] = f"write/verify failed: {exc}"
        _append_trace(trace, "error", "", "", False, str(exc))
        all_restored = True
        for entry, row in reversed(applied):
            item = entry["item"]
            originals = dict(entry["originals"])
            # best effort: restore every touched field to its recorded value (including empty)
            restored, saves = _restore_item(ops, item["page"], item["ref"], entry["primitiveId"], originals, trace)
            report["cloudWrites"] += 1 + saves
            report["counts"]["writeCalls"] += 1
            report["counts"]["saves"] += saves
            row["status"] = "restored" if restored else "restore_failed"
            if restored:
                report["counts"]["restored"] += 1
            else:
                all_restored = False
        report["rollback"] = {"attempted": bool(applied), "allRestored": all_restored}
        return report


def load_plan(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ExecutorError(f"cannot read plan {path}: {exc}") from exc
    return data


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    parser = argparse.ArgumentParser(description="Delta V2 controlled cloud write executor (disabled by default).")
    parser.add_argument("--plan", type=Path, required=True, help="fix_plan.json generated by cloud_fix_preview.py")
    parser.add_argument("--project", required=True, help="target TEMPORARY cloud project name (must start with delta-temp-)")
    parser.add_argument("--execute", action="store_true", help="actually write (requires --allow-write and --confirm)")
    parser.add_argument("--allow-write", action="store_true", help="explicit opt-in for cloud writes")
    parser.add_argument("--confirm", default="", help="exact token printed by a dry-run: 'EXECUTE <fingerprint>'")
    parser.add_argument("--out", type=Path, default=None, help="write execution report JSON to this path")
    parser.add_argument("--bridge", type=Path, default=DEFAULT_BRIDGE)
    parser.add_argument("--preflight-only", action="store_true", help="dry-run + read-only preflight via gateway (no writes)")
    args = parser.parse_args(argv)
    try:
        plan = load_plan(args.plan)
        gate = gate_plan(plan, args.project, execute=args.execute, allow_write=args.allow_write, confirm=args.confirm)
        if not args.execute and not args.preflight_only:
            report = execute_plan(plan, args.project, ops=None, execute=False)
        else:
            report = execute_plan(
                plan,
                args.project,
                ops=BridgeGatewayOps(args.bridge),
                execute=bool(args.execute),
                allow_write=args.allow_write,
                confirm=args.confirm,
            )
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        mode = "EXECUTE" if args.execute else ("PREFLIGHT" if args.preflight_only else "DRY-RUN")
        c = report["counts"]
        print(
            f"CLOUD-WRITE-EXECUTOR {mode} executed={report['executed']} aborted={report['aborted']} "
            f"items={c['total']} planned={c['planned']} already={c['alreadyApplied']} "
            f"verified={c['verified']} restored={c['restored']} cloud_writes={report['cloudWrites']} "
            f"token='{gate['requiredToken']}'"
            + (f" out={args.out}" if args.out else "")
        )
        if report["aborted"] and report["abortReason"]:
            print(f"ABORTED: {report['abortReason']}", file=sys.stderr)
        if args.execute and not report["executed"]:
            return 3
        if report["aborted"]:
            return 4
        return 0
    except ExecutorError as exc:
        print(f"CLOUD-WRITE-EXECUTOR REFUSED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
