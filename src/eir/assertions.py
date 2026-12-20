"""Deterministic assertion evaluation with PASS/FAIL/SKIP (docs/03 §4, §5).

Frozen V1 semantics (docs/07 API-17):

- Tri-state: ``PASS`` / ``FAIL`` / ``SKIP``. A missing capability only yields
  ``SKIP`` (never ``PASS``); a ``critical`` SKIP is reported by the caller.
- ``all``: FAIL if any FAIL, else SKIP if any SKIP, else PASS.
- ``any``: PASS if any PASS, else SKIP if any SKIP, else FAIL.
- ``path_matches``: simple path from ``from`` to ``to`` whose component sequence
  is exactly ``through`` (in order, block scope when ``block`` is given).
- ``no_bypass_path``: every simple path inside scope from ``from`` to ``to``
  must traverse ``must_pass_through`` in order; zero paths is FAIL.
- ``pin_connected``: ``pin`` (``REF.PIN``) lies on ``net`` / ``port`` / ``identity``.
- ``net_equivalent`` / ``nets_not_equivalent``: compare two net expressions by
  endpoint-set identity (display names are irrelevant).
- ``diff_allowlist``: compare ``before`` snapshot with current snapshot; every
  diff object must be covered by an ``allow`` entry. Without ``before`` → SKIP.
"""
from __future__ import annotations

from typing import Any

from . import diff as diff_mod
from . import graph

PASS = "PASS"
FAIL = "FAIL"
SKIP = "SKIP"


def _result(
    state: str,
    assertion: Any,
    evidence: dict[str, Any],
    *,
    atype: str | None = None,
    capability: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "state": state,
        "type": atype if atype is not None else (assertion.get("type") if isinstance(assertion, dict) else None),
        "assertion": assertion,
        "evidence": evidence,
    }
    if capability is not None:
        out["capability"] = capability
    return out


def _net_detail(snapshot: dict[str, Any], identity: str | None) -> dict[str, Any] | None:
    if not identity:
        return None
    return {"identity": identity, "label": graph.net_label_of(snapshot, identity)}


def _step_detail(snapshot: dict[str, Any], step: dict[str, Any]) -> dict[str, Any]:
    return {
        "ref": step.get("ref"),
        "kind": step.get("kind"),
        "from": _net_detail(snapshot, step.get("from_net")),
        "to": _net_detail(snapshot, step.get("to_net")),
        "entry_pin": step.get("entry_pin"),
        "entry_role": step.get("entry_role"),
        "exit_pin": step.get("exit_pin"),
    }


def _capability_state(capabilities: dict[str, Any] | None, name: str) -> str:
    if not isinstance(capabilities, dict):
        return "unknown"
    table = capabilities.get("capabilities")
    if not isinstance(table, dict):
        table = capabilities
    entry = table.get(name)
    if isinstance(entry, dict):
        return str(entry.get("state") or "unknown")
    if isinstance(entry, str):
        return entry
    return "unknown"


def _allow_matches(allow: list[Any], obj: dict[str, Any]) -> bool:
    for entry in allow:
        if not isinstance(entry, dict):
            continue
        if obj.get("kind") == "component":
            if "ref" in entry and str(entry["ref"]) == obj.get("ref"):
                return True
            if entry.get("kind") == "component" and "ref" not in entry:
                return True
        elif obj.get("kind") == "net":
            endpoints = entry.get("endpoints", entry.get("net"))
            if isinstance(endpoints, list) and sorted(str(e) for e in endpoints) == sorted(
                str(e) for e in (obj.get("endpoints") or [])
            ):
                return True
            if entry.get("kind") == "net" and endpoints is None:
                return True
    return False


def evaluate_assertion(
    assertion: dict[str, Any],
    snapshot: dict[str, Any],
    *,
    block: dict[str, Any] | None = None,
    capabilities: dict[str, Any] | None = None,
    before: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate one assertion (one of six types or ``all``/``any``) on a snapshot."""
    if not isinstance(assertion, dict) or not assertion:
        return _result(FAIL, assertion, {"reason": "assertion must be a non-empty mapping"})

    # ---- combinators -----------------------------------------------------
    if "all" in assertion or "any" in assertion:
        key = "all" if "all" in assertion else "any"
        subs = assertion.get(key)
        if not isinstance(subs, list) or not subs:
            return _result(FAIL, assertion, {"reason": f"combinator '{key}' needs a non-empty list"}, atype=key)
        results = [
            evaluate_assertion(sub, snapshot, block=block, capabilities=capabilities, before=before)
            for sub in subs
        ]
        states = [item["state"] for item in results]
        if key == "all":
            state = FAIL if FAIL in states else (SKIP if SKIP in states else PASS)
        else:
            state = PASS if PASS in states else (SKIP if SKIP in states else FAIL)
        return _result(state, assertion, {"results": results}, atype=key)

    atype = assertion.get("type")
    if not isinstance(atype, str) or not atype:
        return _result(FAIL, assertion, {"reason": "assertion is missing 'type'"}, atype=None)

    # ---- capability gate (never degrade to PASS) -------------------------
    capability = assertion.get("capability")
    if capability:
        cap_name = str(capability)
        cap_state = _capability_state(capabilities, cap_name)
        if cap_state != "available":
            return _result(
                SKIP,
                assertion,
                {"reason": f"capability {cap_name} state={cap_state}"},
                atype=atype,
                capability=cap_name,
            )

    if atype == "path_matches":
        return _eval_path_matches(assertion, snapshot, block)
    if atype == "no_bypass_path":
        return _eval_no_bypass_path(assertion, snapshot, block)
    if atype == "pin_connected":
        return _eval_pin_connected(assertion, snapshot, block)
    if atype in ("net_equivalent", "nets_not_equivalent"):
        return _eval_net_compare(assertion, snapshot, block, atype)
    if atype == "diff_allowlist":
        return _eval_diff_allowlist(assertion, snapshot, before)
    return _result(FAIL, assertion, {"reason": f"unknown assertion type {atype!r}"}, atype=atype)


def _eval_path_matches(
    assertion: dict[str, Any],
    snapshot: dict[str, Any],
    block: dict[str, Any] | None,
) -> dict[str, Any]:
    through = assertion.get("through") or []
    if not isinstance(through, list):
        return _result(FAIL, assertion, {"reason": "'through' must be a list"}, atype="path_matches")
    a_id, a_err = graph.resolve_net_expr(snapshot, assertion.get("from"), block=block)
    b_id, b_err = graph.resolve_net_expr(snapshot, assertion.get("to"), block=block)
    if a_err or b_err:
        return _result(
            FAIL,
            assertion,
            {"reason": a_err or b_err, "from": assertion.get("from"), "to": assertion.get("to")},
            atype="path_matches",
        )
    path = graph.find_path(
        snapshot,
        {"identity": a_id},
        {"identity": b_id},
        through=through,
        block=block,
    )
    evidence: dict[str, Any] = {
        "from": _net_detail(snapshot, a_id),
        "to": _net_detail(snapshot, b_id),
        "through": through,
        "scope": f"block:{block.get('id')}" if block else "snapshot",
    }
    if path is None:
        evidence["reason"] = "no path matching through sequence"
        return _result(FAIL, assertion, evidence, atype="path_matches")
    evidence["path"] = [_step_detail(snapshot, step) for step in path]
    return _result(PASS, assertion, evidence, atype="path_matches")


def _eval_no_bypass_path(
    assertion: dict[str, Any],
    snapshot: dict[str, Any],
    block: dict[str, Any] | None,
) -> dict[str, Any]:
    must = assertion.get("must_pass_through")
    if not isinstance(must, list) or not must:
        return _result(
            FAIL,
            assertion,
            {"reason": "must_pass_through must be a non-empty list"},
            atype="no_bypass_path",
        )
    a_id, a_err = graph.resolve_net_expr(snapshot, assertion.get("from"), block=block)
    b_id, b_err = graph.resolve_net_expr(snapshot, assertion.get("to"), block=block)
    if a_err or b_err:
        return _result(
            FAIL,
            assertion,
            {"reason": a_err or b_err, "from": assertion.get("from"), "to": assertion.get("to")},
            atype="no_bypass_path",
        )
    paths, truncated = graph.enumerate_simple_paths(
        snapshot,
        {"identity": a_id},
        {"identity": b_id},
        block=block,
    )
    evidence: dict[str, Any] = {
        "from": _net_detail(snapshot, a_id),
        "to": _net_detail(snapshot, b_id),
        "must_pass_through": must,
        "scope": f"block:{block.get('id')}" if block else "snapshot",
        "paths_checked": len(paths),
        "truncated": truncated,
    }
    violating = next((p for p in paths if not graph.path_contains_sequence(p, must)), None)
    if violating is not None:
        evidence["violating_path"] = [_step_detail(snapshot, step) for step in violating]
        evidence["reason"] = "a path avoids the required element(s)"
        return _result(FAIL, assertion, evidence, atype="no_bypass_path")
    if truncated:
        evidence["reason"] = "path enumeration truncated; bypass cannot be ruled out"
        return _result(SKIP, assertion, evidence, atype="no_bypass_path")
    if not paths:
        evidence["reason"] = "no path between from and to in scope"
        return _result(FAIL, assertion, evidence, atype="no_bypass_path")
    evidence["path_refs"] = [[step["ref"] for step in path] for path in paths]
    return _result(PASS, assertion, evidence, atype="no_bypass_path")


def _eval_pin_connected(
    assertion: dict[str, Any],
    snapshot: dict[str, Any],
    block: dict[str, Any] | None,
) -> dict[str, Any]:
    pin = assertion.get("pin")
    if not isinstance(pin, str) or not pin:
        return _result(FAIL, assertion, {"reason": "pin_connected needs a non-empty 'pin'"}, atype="pin_connected")
    if not graph.has_pin(snapshot, pin):
        return _result(FAIL, assertion, {"reason": f"pin {pin!r} not found in snapshot"}, atype="pin_connected")
    pin_net = graph.get_net_of_pin(snapshot, pin)
    if pin_net is None:
        return _result(FAIL, assertion, {"reason": f"pin {pin!r} is not connected"}, atype="pin_connected")
    targets = [key for key in ("port", "net", "identity") if key in assertion]
    if len(targets) != 1:
        return _result(
            FAIL,
            assertion,
            {"reason": "pin_connected needs exactly one target of port/net/identity"},
            atype="pin_connected",
        )
    key = targets[0]
    target_expr = {key: assertion[key]}
    t_id, t_err = graph.resolve_net_expr(snapshot, target_expr, block=block)
    if t_err or not t_id:
        return _result(
            FAIL,
            assertion,
            {"pin": pin, "reason": t_err or "target unresolved", "target": target_expr},
            atype="pin_connected",
        )
    state = PASS if pin_net == t_id else FAIL
    evidence = {
        "pin": pin,
        "pin_net": _net_detail(snapshot, pin_net),
        "target": {**target_expr, **_net_detail(snapshot, t_id)},
        "matches": pin_net == t_id,
    }
    return _result(state, assertion, evidence, atype="pin_connected")


def _eval_net_compare(
    assertion: dict[str, Any],
    snapshot: dict[str, Any],
    block: dict[str, Any] | None,
    atype: str,
) -> dict[str, Any]:
    a_id, a_err = graph.resolve_net_expr(snapshot, assertion.get("a"), block=block)
    b_id, b_err = graph.resolve_net_expr(snapshot, assertion.get("b"), block=block)
    if a_err or b_err:
        return _result(
            FAIL,
            assertion,
            {"reason": a_err or b_err, "a": assertion.get("a"), "b": assertion.get("b")},
            atype=atype,
        )
    equivalent = a_id == b_id
    state = PASS if (equivalent if atype == "net_equivalent" else not equivalent) else FAIL
    evidence = {
        "a": _net_detail(snapshot, a_id),
        "b": _net_detail(snapshot, b_id),
        "equivalent": equivalent,
    }
    return _result(state, assertion, evidence, atype=atype)


def _eval_diff_allowlist(
    assertion: dict[str, Any],
    snapshot: dict[str, Any],
    before: dict[str, Any] | None,
) -> dict[str, Any]:
    if before is None:
        return _result(
            SKIP,
            assertion,
            {"reason": "before snapshot not provided"},
            atype="diff_allowlist",
            capability="diff.before",
        )
    allow = assertion.get("allow") or []
    if not isinstance(allow, list):
        return _result(FAIL, assertion, {"reason": "'allow' must be a list"}, atype="diff_allowlist")
    changes = diff_mod.diff_snapshots(before, snapshot)
    objects = changes.get("objects") or []
    covered = [obj for obj in objects if _allow_matches(allow, obj)]
    uncovered = [obj for obj in objects if not _allow_matches(allow, obj)]
    state = PASS if not uncovered else FAIL
    evidence = {
        "objects": objects,
        "covered": covered,
        "uncovered": uncovered,
        "allow": allow,
        "display_only": changes.get("display_only") or [],
    }
    return _result(state, assertion, evidence, atype="diff_allowlist")


def compile_assertions(blocks: dict[str, Any], snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Resolve block context into concrete net identities and member kinds.

    Each returned plan entry is one ``requires`` item with its block's port map
    (display net label → endpoint-set identity) and member list (ref → kind).
    Evaluation still takes the block itself for port-role scoping; the plan is
    the auditable "compiled" form used by reports and tests.
    """
    plan: list[dict[str, Any]] = []
    for block in blocks.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        ports: dict[str, dict[str, Any]] = {}
        for port in block.get("ports") or []:
            if not isinstance(port, dict) or not port.get("id"):
                continue
            label = port.get("net")
            identity, error = graph.resolve_net_expr(snapshot, {"net": label}, block=block)
            ports[str(port["id"])] = {"net": label, "identity": identity, "error": error}
        members = [
            {"ref": c.get("ref"), "kind": graph.component_kind(c)}
            for c in graph.scope_components(snapshot, block)
        ]
        for req in block.get("requires") or []:
            if not isinstance(req, dict):
                continue
            plan.append(
                {
                    "block": block.get("id"),
                    "intent": block.get("intent"),
                    "require": req.get("id"),
                    "assert": req.get("assert"),
                    "resolved": {"ports": ports, "members": members},
                }
            )
    return plan


def evaluate_blocks(
    blocks: dict[str, Any],
    snapshot: dict[str, Any],
    *,
    capabilities: dict[str, Any] | None = None,
    before: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate every ``requires`` of every block in ``blocks.yaml``."""
    blocks_by_id = {
        str(b.get("id")): b
        for b in (blocks.get("blocks") or [])
        if isinstance(b, dict) and b.get("id")
    }
    results: list[dict[str, Any]] = []
    for block in blocks.get("blocks") or []:
        if not isinstance(block, dict) or not block.get("id"):
            continue
        block_id = str(block.get("id"))
        for req in block.get("requires") or []:
            if not isinstance(req, dict):
                continue
            res = evaluate_assertion(
                req.get("assert") or {},
                snapshot,
                block=blocks_by_id.get(block_id),
                capabilities=capabilities,
                before=before,
            )
            entry = {
                "block": block_id,
                "require": req.get("id"),
                "state": res["state"],
                "type": res.get("type"),
                "assertion": req.get("assert"),
                "evidence": res.get("evidence"),
            }
            if res.get("capability"):
                entry["capability"] = res["capability"]
            results.append(entry)
    counts = {
        "total": len(results),
        "pass": sum(1 for r in results if r["state"] == PASS),
        "fail": sum(1 for r in results if r["state"] == FAIL),
        "skip": sum(1 for r in results if r["state"] == SKIP),
    }
    if counts["fail"]:
        state = FAIL
    elif counts["skip"] or not results:
        state = SKIP
    else:
        state = PASS
    return {
        "schema": "intent/v1",
        "state": state,
        "passed": state == PASS,
        "summary": counts,
        "results": results,
    }
