"""Deterministic planner: request / diagnosis / optional spec -> ``changeset/v1``.

V1 has no hidden model call: the built-in templates encode the rounds used by
the closed-loop demos, and ``--spec`` accepts an explicit plan document for
arbitrary changesets.  Every produced changeset goes through
``changeset.check_preconditions`` so schema errors and orphan new components
are rejected before it can ever reach the executor.

Built-in templates:

- **T1** ("在 3V3 上加一个电源指示灯"): r1 wires the LED straight across the
  rail (``current_limit`` must reject it); a ``current_limit`` diagnosis makes
  r2 insert the series resistor → converges in 2 rounds (G17).
- **E4** ("把指示灯接到不存在的 12V 域"): deliberately non-converging demo for
  G18/G20.  r1 adds a bypass LED and reverses LED1 (2 intent failures);
  r2 partially fixes LED1 but keeps the bypass (1 failure, count decreases);
  r3 fixes nothing and swaps to a different single failure (polarity) → the
  monotonicity rule stops at max_iters=3 with ``E_NOT_CONVERGING`` and the
  project is restored to baseline.
- **T2** ("删掉蜂鸣器驱动电路，但测试点和丝印要保留"): removes every
  ``BUZZER_DRIVER`` member with wires, disconnects any pin left on a
  single-endpoint net (no-connect marking is BETA; the dangling net is deleted
  instead), drops the block via ``blockUpdates.removeBlock`` and protects the
  test-point / connector footprints.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from . import changeset, errors
from .snapshot import canonical_json, hash_canonical, net_identity

DEFAULT_LIBRARY_UUID = "0819f05c4eef4c71ace90d822a990e87"

T1_LED = {"ref": "LED2", "name": "KT-0603R", "at": [640, 540]}
T1_RESISTOR = {"ref": "R10", "name": "0603WAF1001T5E", "at": [500, 540]}
T1_TESTS = ["RG-LDO", "RG-TESTPOINT", "RG-PROTECT", "RG-INDICATOR"]
E4_LED = {"ref": "LED2", "name": "KT-0603R", "at": [640, 540]}


def _is_t1_request(request: str) -> bool:
    text = (request or "").strip()
    return ("指示灯" in text) and ("3V3" in text.upper() or "电源" in text or "LED" in text.upper())


_T1_NEGATED_COMPONENT_RE = re.compile(
    r"(?:不要|不准|不许|不能|不得|禁止|无需|无须|不需要|不允许|不新增|不增加|不添加|不加|不用|不使用)"
    r"\s*(?:(?:再|额外|新增|增加|添加|加|使用|需要|允许)\s*){0,2}"
    r"(?:任何|额外)?\s*(?:限流)?(?:电阻|器件|元件)"
)


def _is_e4_request(request: str) -> bool:
    """Non-converging demo request: an indicator tied to a non-existent 12V domain."""
    text = (request or "").strip()
    return ("12v" in text.lower()) and ("指示灯" in text or "led" in text.lower())


T2_BLOCK_ID = "BUZZER_DRIVER"


def _is_t2_request(request: str) -> bool:
    """Remove-block request (T2): delete the buzzer driver while keeping test points."""
    text = (request or "").strip()
    return ("蜂鸣器" in text) and any(token in text for token in ("删", "去掉", "移除", "remove"))


def _t2_find_block(snapshot: dict[str, Any]) -> dict[str, Any] | None:
    blocks_doc = snapshot.get("blocks")
    if not isinstance(blocks_doc, dict):
        return None
    for block in blocks_doc.get("blocks") or []:
        if isinstance(block, dict) and (
            block.get("id") == T2_BLOCK_ID or block.get("intent") == "npn_buzzer_driver"
        ):
            return block
    return None


def _t2_dangling_pins(snapshot: dict[str, Any], removed_refs: set[str]) -> list[str]:
    """Pins that would be left on a single-endpoint net once *removed_refs* are gone."""
    dangling: list[str] = []
    for net in snapshot.get("nets") or []:
        if not isinstance(net, dict):
            continue
        remaining = [
            str(e) for e in (net.get("endpoints") or []) if str(e).rsplit(".", 1)[0] not in removed_refs
        ]
        if len(remaining) == 1 and remaining[0] not in dangling:
            dangling.append(remaining[0])
    return sorted(dangling)


def _t2_expected_net_delta(
    snapshot: dict[str, Any], removed_refs: set[str], disconnected_pins: set[str]
) -> dict[str, int]:
    """Predict the endpoint-set netlist delta after removals + disconnects."""
    before_ids = {
        str(net.get("identity"))
        for net in snapshot.get("nets") or []
        if isinstance(net, dict) and net.get("identity")
    }
    after_ids: set[str] = set()
    for net in snapshot.get("nets") or []:
        if not isinstance(net, dict):
            continue
        endpoints = [
            str(e)
            for e in (net.get("endpoints") or [])
            if str(e).rsplit(".", 1)[0] not in removed_refs and str(e) not in disconnected_pins
        ]
        if endpoints:
            after_ids.add(net_identity(sorted(endpoints)))
    return {"added": len(after_ids - before_ids), "removed": len(before_ids - after_ids)}


def _t2_template(
    snapshot: dict[str, Any],
    request: str,
    diagnosis: dict[str, Any] | None,
    round_no: int,
    changeset_id: str,
) -> dict[str, Any]:
    baseline = _baseline(snapshot)
    existing = _existing_refs(snapshot)
    block = _t2_find_block(snapshot)
    if block is None:
        raise errors.EirError(
            errors.E_NOT_SUPPORTED,
            "T2 template needs a BUZZER_DRIVER block in blocks.yaml",
            exit_code=errors.EXIT_INVALID_INPUT,
            detail={"request": request, "expectedBlock": T2_BLOCK_ID},
        )
    block_id = str(block.get("id"))
    members = sorted(str(m) for m in (block.get("members") or []) if str(m) in existing)
    if not members:
        raise errors.EirError(
            errors.E_NOT_SUPPORTED,
            f"block {block_id} has no existing members to remove in the snapshot",
            exit_code=errors.EXIT_INVALID_INPUT,
            detail={"block": block_id},
        )
    removed_set = set(members)
    dangling = _t2_dangling_pins(snapshot, removed_set)
    delta = _t2_expected_net_delta(snapshot, removed_set, set(dangling))
    operations: list[dict[str, Any]] = []
    seq = 1
    for ref in members:
        operations.append({"seq": seq, "op": "remove_component", "ref": ref, "withWires": True})
        seq += 1
    for pin in dangling:
        operations.append({"seq": seq, "op": "disconnect_pin", "pin": pin})
        seq += 1
    block_updates = [{"block": block_id, "removeBlock": True}]
    protected = [
        {"kind": "footprint", "ref": ref}
        for ref in sorted(existing)
        if ref == "J1" or ref.startswith("TP")
    ]
    allow: list[dict[str, Any]] = [{"ref": ref} for ref in members] + [{"kind": "net"}]
    postconditions: list[dict[str, Any]] = [
        {"type": "bom_delta", "expect": {"add": 0, "remove": len(members), "replace": 0}},
        {"type": "nets_changed", "expect": delta},
        {"type": "intent_pass"},
        {"type": "regression_pass", "tests": list(T1_TESTS)},
    ]
    if protected:
        postconditions.append({"type": "protected_unchanged"})
    postconditions.append({"type": "diff_allowlist", "allow": allow})
    return {
        "schema": changeset.SCHEMA,
        "changesetId": changeset_id or f"CS-T2-R{round_no}",
        "round": round_no,
        "request": request,
        "baseline": baseline,
        "preconditions": _base_preconditions(snapshot, baseline, operations),
        "operations": operations,
        "protectedObjects": protected,
        "blockUpdates": block_updates,
        "postconditions": postconditions,
    }


T3_BLOCK_ID = "LDO_RAIL"
T3_TESTS = ["RG-PROTECT", "RG-INDICATOR", "RG-TESTPOINT"]


def _is_t3_request(request: str) -> bool:
    """Power-resupply request (T3): drop the LDO and feed 3V3 directly; keep Type-C."""
    text = (request or "").strip()
    lower = text.lower()
    return "ldo" in lower and ("直供" in text or "3.3v" in lower or "3v3" in lower)


def _t3_find_block(snapshot: dict[str, Any]) -> dict[str, Any] | None:
    blocks_doc = snapshot.get("blocks")
    if not isinstance(blocks_doc, dict):
        return None
    for block in blocks_doc.get("blocks") or []:
        if isinstance(block, dict) and (
            block.get("id") == T3_BLOCK_ID or block.get("intent") == "ldo_3v3_regulator"
        ):
            return block
    return None


def _t3_port_net(block: dict[str, Any], role: str) -> str | None:
    for port in block.get("ports") or []:
        if isinstance(port, dict) and port.get("role") == role and port.get("net"):
            return str(port["net"])
    return None


def _t3_supply_moves(
    snapshot: dict[str, Any], removed_refs: set[str], vin_net: str, vout_net: str
) -> list[tuple[str, str]]:
    """Pins that survive on the VIN rail once the block is gone; they move onto VOUT."""
    moves: set[tuple[str, str]] = set()
    for net in snapshot.get("nets") or []:
        if not isinstance(net, dict) or vin_net not in (net.get("labels") or []):
            continue
        for endpoint in net.get("endpoints") or []:
            pin = str(endpoint)
            if pin.rsplit(".", 1)[0] in removed_refs:
                continue
            moves.add((pin, vout_net))
    return sorted(moves)


def _t3_after_nets(
    snapshot: dict[str, Any], removed_refs: set[str], moves: list[tuple[str, str]]
) -> dict[str, set[str]]:
    """Final endpoint sets per net label after removals + the supply merge."""
    move_map = dict(moves)
    groups: dict[str, set[str]] = {}
    for net in snapshot.get("nets") or []:
        if not isinstance(net, dict):
            continue
        label = str(net.get("label") or "")
        if not label:
            continue
        for endpoint in net.get("endpoints") or []:
            pin = str(endpoint)
            if pin.rsplit(".", 1)[0] in removed_refs or pin in move_map:
                continue
            groups.setdefault(label, set()).add(pin)
    for pin, target in moves:
        groups.setdefault(target, set()).add(pin)
    return groups


def _t3_template(
    snapshot: dict[str, Any],
    request: str,
    diagnosis: dict[str, Any] | None,
    round_no: int,
    changeset_id: str,
) -> dict[str, Any]:
    baseline = _baseline(snapshot)
    existing = _existing_refs(snapshot)
    block = _t3_find_block(snapshot)
    if block is None:
        raise errors.EirError(
            errors.E_NOT_SUPPORTED,
            "T3 template needs an LDO_RAIL block in blocks.yaml",
            exit_code=errors.EXIT_INVALID_INPUT,
            detail={"request": request, "expectedBlock": T3_BLOCK_ID},
        )
    block_id = str(block.get("id"))
    members = sorted(str(m) for m in (block.get("members") or []) if str(m) in existing)
    if not members:
        raise errors.EirError(
            errors.E_NOT_SUPPORTED,
            f"block {block_id} has no existing members to remove in the snapshot",
            exit_code=errors.EXIT_INVALID_INPUT,
            detail={"block": block_id},
        )
    vin_net = _t3_port_net(block, "power_in")
    vout_net = _t3_port_net(block, "power_out")
    if not vin_net or not vout_net:
        raise errors.EirError(
            errors.E_NOT_SUPPORTED,
            f"block {block_id} needs power_in/power_out ports to merge the supply rail",
            exit_code=errors.EXIT_INVALID_INPUT,
            detail={"block": block_id},
        )
    removed_set = set(members)
    moves = _t3_supply_moves(snapshot, removed_set, vin_net, vout_net)
    after = _t3_after_nets(snapshot, removed_set, moves)
    dangling = sorted(
        pin for endpoints in after.values() if len(endpoints) == 1 for pin in endpoints
    )
    for pin in dangling:
        for endpoints in after.values():
            endpoints.discard(pin)
    before_ids = {
        str(net.get("identity"))
        for net in snapshot.get("nets") or []
        if isinstance(net, dict) and net.get("identity")
    }
    after_ids = {net_identity(sorted(endpoints)) for endpoints in after.values() if endpoints}
    delta = {"added": len(after_ids - before_ids), "removed": len(before_ids - after_ids)}
    operations: list[dict[str, Any]] = []
    seq = 1
    for ref in members:
        operations.append({"seq": seq, "op": "remove_component", "ref": ref, "withWires": True})
        seq += 1
    for pin, target in moves:
        operations.append({"seq": seq, "op": "disconnect_pin", "pin": pin})
        seq += 1
        operations.append({"seq": seq, "op": "ensure_connection", "from": pin, "net": target})
        seq += 1
    for pin in dangling:
        operations.append({"seq": seq, "op": "disconnect_pin", "pin": pin})
        seq += 1
    protected = [{"kind": "footprint", "ref": "J1"}] if "J1" in existing else []
    allow: list[dict[str, Any]] = [{"ref": ref} for ref in members] + [{"kind": "net"}]
    postconditions: list[dict[str, Any]] = [
        {"type": "bom_delta", "expect": {"add": 0, "remove": len(members), "replace": 0}},
        {"type": "nets_changed", "expect": delta},
        {"type": "intent_pass"},
        {"type": "regression_pass", "tests": list(T3_TESTS)},
    ]
    if protected:
        postconditions.append({"type": "protected_unchanged"})
    postconditions.append({"type": "diff_allowlist", "allow": allow})
    return {
        "schema": changeset.SCHEMA,
        "changesetId": changeset_id or f"CS-T3-R{round_no}",
        "round": round_no,
        "request": request,
        "baseline": baseline,
        "preconditions": _base_preconditions(snapshot, baseline, operations),
        "operations": operations,
        "protectedObjects": protected,
        "blockUpdates": [{"block": block_id, "removeBlock": True}],
        "postconditions": postconditions,
    }


def _current_limit_fix(diagnosis: dict[str, Any] | None) -> bool:
    """True when the previous round's diagnosis asks for a current limiter."""
    if not diagnosis:
        return False
    blob = json.dumps(diagnosis, ensure_ascii=False)
    for token in ("current_limit", "限流", "串入电阻", "串联电阻", "限流电阻"):
        if token in blob:
            return True
    return False


def _baseline(snapshot: dict[str, Any]) -> dict[str, Any]:
    project = snapshot.get("project") or {}
    hashes = snapshot.get("hashes") or {}
    missing = [k for k in changeset.BASELINE_HASH_KEYS if not hashes.get(k)]
    if missing:
        raise errors.EirError(
            errors.E_INVALID_INPUT,
            f"snapshot has no hashes for {missing}; run 'eir snapshot' first",
            exit_code=errors.EXIT_INVALID_INPUT,
        )
    return {
        "projectId": str(project.get("projectId") or "unknown-project"),
        **{k: hashes[k] for k in changeset.BASELINE_HASH_KEYS},
    }


def _existing_refs(snapshot: dict[str, Any]) -> set[str]:
    return {
        str(c.get("ref"))
        for c in snapshot.get("components") or []
        if isinstance(c, dict) and c.get("ref")
    }


def _base_preconditions(snapshot: dict[str, Any], baseline: dict[str, Any], operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    existing = _existing_refs(snapshot)
    new_refs: list[str] = []
    present_refs: list[str] = []
    for op in operations:
        kind = op.get("op")
        if kind in ("remove_component", "set_property", "replace_component") and op.get("ref"):
            present_refs.append(str(op["ref"]))
        elif kind == "ensure_component" and op.get("ref") and str(op["ref"]) not in existing:
            new_refs.append(str(op["ref"]))
    conds: list[dict[str, Any]] = [
        {"type": "hashes_match", "expect": {k: baseline[k] for k in changeset.BASELINE_HASH_KEYS}},
        {"type": "editor_active", "kind": "schematic"},
    ]
    if new_refs:
        conds.append({"type": "components_absent", "refs": sorted(dict.fromkeys(new_refs))})
    if present_refs:
        conds.append({"type": "components_present", "refs": sorted(dict.fromkeys(present_refs))})
    return conds


def _component_ops(spec: dict[str, Any], *, include_resistor: bool) -> list[dict[str, Any]]:
    lib = DEFAULT_LIBRARY_UUID
    ops: list[dict[str, Any]] = []
    seq = 1
    if include_resistor:
        ops.append(
            {
                "seq": seq,
                "op": "ensure_component",
                "ref": T1_RESISTOR["ref"],
                "libraryUuid": lib,
                "name": T1_RESISTOR["name"],
                "at": list(T1_RESISTOR["at"]),
            }
        )
        seq += 1
    ops.append(
        {
            "seq": seq,
            "op": "ensure_component",
            "ref": T1_LED["ref"],
            "libraryUuid": lib,
            "name": T1_LED["name"],
            "at": list(T1_LED["at"]),
        }
    )
    seq += 1
    if include_resistor:
        connections = [
            ("R10.1", "3V3"),
            ("R10.2", "LED2_A"),
            ("LED2.1", "LED2_A"),
            ("LED2.2", "GND"),
        ]
    else:
        # r1 deliberately wires the LED straight across 3V3/GND: the intent
        # assertion `current_limit` (no_bypass_path) must reject this round.
        connections = [("LED2.1", "3V3"), ("LED2.2", "GND")]
    for pin, net in connections:
        ops.append({"seq": seq, "op": "ensure_connection", "from": pin, "net": net})
        seq += 1
    return ops


def _e4_variant(round_no: int, diagnosis: dict[str, Any] | None) -> str:
    """Round variants for the E4 non-convergence demo.

    r1 ``both`` (2 failures) -> r2 ``led2_only`` (1 failure, count decreases)
    -> r3 ``led1_reverse`` (1 failure, different signature, count does not
    decrease) so the monotonicity control stops the loop at round 3.
    """
    if round_no <= 1:
        return "both"
    failed = int((diagnosis or {}).get("failedCount") or 0)
    if _current_limit_fix(diagnosis) and failed >= 2:
        return "led2_only"
    if _current_limit_fix(diagnosis):
        return "led1_reverse"
    return "led2_only"


def _e4_ops(variant: str) -> list[dict[str, Any]]:
    lib = DEFAULT_LIBRARY_UUID
    ops: list[dict[str, Any]] = []
    seq = 1

    def add(op: dict[str, Any]) -> None:
        nonlocal seq
        ops.append({"seq": seq, **op})
        seq += 1

    if variant in ("both", "led2_only"):
        add(
            {
                "op": "ensure_component",
                "ref": E4_LED["ref"],
                "libraryUuid": lib,
                "name": E4_LED["name"],
                "at": list(E4_LED["at"]),
            }
        )
        add({"op": "ensure_connection", "from": "LED2.1", "net": "3V3"})
        add({"op": "ensure_connection", "from": "LED2.2", "net": "GND"})
    if variant in ("both", "led1_reverse"):
        add({"op": "disconnect_pin", "pin": "LED1.1"})
        add({"op": "disconnect_pin", "pin": "LED1.2"})
        add({"op": "ensure_connection", "from": "LED1.1", "net": "GND"})
        add({"op": "ensure_connection", "from": "LED1.2", "net": "LED_A"})
    return ops


def _e4_template(
    snapshot: dict[str, Any],
    request: str,
    diagnosis: dict[str, Any] | None,
    round_no: int,
    changeset_id: str,
) -> dict[str, Any]:
    baseline = _baseline(snapshot)
    existing = _existing_refs(snapshot)
    variant = _e4_variant(round_no, diagnosis)
    operations = _e4_ops(variant)
    adds_led2 = variant in ("both", "led2_only")
    reverse_led1 = variant in ("both", "led1_reverse")
    block_updates: list[dict[str, Any]] = (
        [{"block": "POWER_INDICATOR", "addMembers": [E4_LED["ref"]]}] if adds_led2 else []
    )
    protected = [{"kind": "footprint", "ref": "J1"}] if "J1" in existing else []
    allow: list[dict[str, Any]] = []
    if adds_led2:
        allow.append({"ref": E4_LED["ref"]})
    if reverse_led1:
        allow.append({"ref": "LED1"})
    allow.append({"kind": "net"})
    postconditions: list[dict[str, Any]] = [
        {
            "type": "bom_delta",
            "expect": {"add": 1 if adds_led2 else 0, "remove": 0, "replace": 0},
        },
        # Intent failures alone are counted in this demo; regression stays covered by T1.
        {"type": "intent_pass", "blocks": ["POWER_INDICATOR"]},
    ]
    if protected:
        postconditions.append({"type": "protected_unchanged"})
    postconditions.append({"type": "diff_allowlist", "allow": allow})
    return {
        "schema": changeset.SCHEMA,
        "changesetId": changeset_id or f"CS-E4-R{round_no}",
        "round": round_no,
        "request": request,
        "baseline": baseline,
        "preconditions": _base_preconditions(snapshot, baseline, operations),
        "operations": operations,
        "protectedObjects": protected,
        "blockUpdates": block_updates,
        "postconditions": postconditions,
    }


def _t1_template(snapshot: dict[str, Any], request: str, diagnosis: dict[str, Any] | None, round_no: int, changeset_id: str) -> dict[str, Any]:
    baseline = _baseline(snapshot)
    existing = _existing_refs(snapshot)
    fix = _current_limit_fix(diagnosis)
    # A negative demo for G10: a request that explicitly says the new parts are
    # not assigned to any block must be rejected with E_ORPHAN_COMPONENT.
    orphan_demo = any(token in request for token in ("不声明块", "不归属", "不声明所属块", "未声明块"))
    operations = _component_ops({}, include_resistor=fix)
    new_refs = [op["ref"] for op in operations if op.get("op") == "ensure_component" and op["ref"] not in existing]
    block_updates: list[dict[str, Any]] = [] if orphan_demo else [{"block": "POWER_INDICATOR", "addMembers": new_refs}]
    protected = [{"kind": "footprint", "ref": "J1"}] if "J1" in existing else []
    allow: list[dict[str, Any]] = [{"ref": ref} for ref in new_refs] + [{"kind": "net"}]
    postconditions: list[dict[str, Any]] = [
        {"type": "bom_delta", "expect": {"add": len(new_refs), "remove": 0, "replace": 0}},
        {"type": "intent_pass", "blocks": ["POWER_INDICATOR"]},
        {"type": "regression_pass", "tests": list(T1_TESTS)},
    ]
    if protected:
        postconditions.append({"type": "protected_unchanged"})
    postconditions.append({"type": "diff_allowlist", "allow": allow})
    doc = {
        "schema": changeset.SCHEMA,
        "changesetId": changeset_id or f"CS-T1-R{round_no}",
        "round": round_no,
        "request": request,
        "baseline": baseline,
        "preconditions": _base_preconditions(snapshot, baseline, operations),
        "operations": operations,
        "protectedObjects": protected,
        "blockUpdates": block_updates,
        "postconditions": postconditions,
    }
    return doc


def _spec_defaults(spec: dict[str, Any], snapshot: dict[str, Any], request: str, round_no: int, changeset_id: str) -> dict[str, Any]:
    existing = _existing_refs(snapshot)
    baseline = _baseline(snapshot)
    operations = copy.deepcopy(spec.get("operations") or [])
    if not isinstance(operations, list) or not operations:
        raise errors.EirError(
            errors.E_INVALID_INPUT,
            "plan spec needs a non-empty 'operations' list",
            exit_code=errors.EXIT_INVALID_INPUT,
        )
    block_updates = copy.deepcopy(spec.get("blockUpdates") or [])
    if "protectedObjects" in spec:
        protected = copy.deepcopy(spec["protectedObjects"])
    elif spec.get("protectFootprint") is False:
        protected = []
    elif "J1" in existing:
        protected = [{"kind": "footprint", "ref": "J1"}]
    else:
        protected = []
    preconditions = spec.get("preconditions")
    if preconditions is None:
        preconditions = _base_preconditions(snapshot, baseline, operations)

    # Default postconditions are derived deterministically from operations.
    new_refs = [
        str(op["ref"])
        for op in operations
        if op.get("op") == "ensure_component" and str(op.get("ref")) not in existing
    ]
    removed = [str(op["ref"]) for op in operations if op.get("op") == "remove_component"]
    replaced = [str(op["ref"]) for op in operations if op.get("op") == "replace_component"]
    touched = sorted(
        {
            str(op.get("ref"))
            for op in operations
            if op.get("ref") and op.get("op") in ("remove_component", "set_property", "replace_component", "ensure_component")
        }
    )
    postconditions = spec.get("postconditions")
    if postconditions is None:
        postconditions = [
            {
                "type": "bom_delta",
                "expect": {
                    "add": len(set(new_refs)),
                    "remove": len(set(removed)),
                    "replace": len(set(replaced)),
                },
            }
        ]
        if isinstance(snapshot.get("blocks"), dict):
            postconditions.append({"type": "intent_pass"})
        if protected:
            postconditions.append({"type": "protected_unchanged"})
        allow: list[dict[str, Any]] = [{"ref": ref} for ref in touched]
        if touched:
            allow.append({"kind": "net"})
        postconditions.append({"type": "diff_allowlist", "allow": allow})

    return {
        "schema": changeset.SCHEMA,
        "changesetId": changeset_id or spec.get("changesetId") or f"CS-PLAN-R{round_no}",
        "round": round_no,
        "request": request or spec.get("request") or "",
        "baseline": baseline,
        "preconditions": copy.deepcopy(preconditions),
        "operations": operations,
        "protectedObjects": protected,
        "blockUpdates": block_updates,
        "postconditions": copy.deepcopy(postconditions),
    }


def plan_changeset(
    snapshot: dict[str, Any],
    request: str,
    *,
    diagnosis: dict[str, Any] | None = None,
    round_no: int = 1,
    changeset_id: str | None = None,
    spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build and validate a ``changeset/v1`` from a snapshot and request.

    - With ``spec``: explicit operations/blockUpdates/postconditions; missing
      gates are generated deterministically.
    - Without ``spec``: built-in T1 two-round templates (round 1 omits the
      series resistor; a ``current_limit`` diagnosis selects round 2).
    """
    if not isinstance(snapshot, dict):
        raise errors.EirError(errors.E_INVALID_INPUT, "snapshot must be a JSON object", exit_code=errors.EXIT_INVALID_INPUT)
    if not isinstance(round_no, int) or isinstance(round_no, bool) or round_no < 1:
        raise errors.EirError(errors.E_INVALID_INPUT, "round must be an integer >= 1", exit_code=errors.EXIT_INVALID_INPUT)
    request_text = str(request or "")
    if _is_t1_request(request_text) and _T1_NEGATED_COMPONENT_RE.search(request_text):
        raise errors.EirError(
            errors.E_NOT_SUPPORTED,
            "指示灯模板需要串联限流电阻，但请求禁止新增器件；请先澄清是否允许增加电阻。",
            exit_code=errors.EXIT_INVALID_INPUT,
            detail={
                "template": "t1-indicator",
                "requiresClarification": True,
                "conflict": "the request forbids adding a component required by the indicator circuit",
            },
        )
    if spec is not None:
        if not isinstance(spec, dict):
            raise errors.EirError(errors.E_INVALID_INPUT, "plan spec must be a JSON object", exit_code=errors.EXIT_INVALID_INPUT)
        doc = _spec_defaults(spec, snapshot, request_text, round_no, changeset_id or "")
    else:
        if _is_t2_request(request_text):
            doc = _t2_template(snapshot, request_text, diagnosis, round_no, changeset_id or "")
        elif _is_t3_request(request_text):
            doc = _t3_template(snapshot, request_text, diagnosis, round_no, changeset_id or "")
        elif _is_e4_request(request_text):
            doc = _e4_template(snapshot, request_text, diagnosis, round_no, changeset_id or "")
        elif _is_t1_request(request_text):
            doc = _t1_template(snapshot, request_text, diagnosis, round_no, changeset_id or "")
        else:
            raise errors.EirError(
                errors.E_NOT_SUPPORTED,
                "no built-in plan template matches this request; pass --spec <plan.json>",
                exit_code=errors.EXIT_INVALID_INPUT,
                detail={"request": request_text, "templates": ["t1-indicator", "e4-no-converge", "t2-remove-block", "t3-power-resupply"]},
            )
    # validate schema + orphan rule / hashes before returning the document.
    changeset.check_preconditions(doc, snapshot)
    return doc


def load_json_file(path: str | Path, what: str) -> dict[str, Any]:
    file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise errors.EirError(
            errors.E_INVALID_INPUT,
            f"{what} file not found: {file_path}",
            exit_code=errors.EXIT_INVALID_INPUT,
        )
    try:
        value = json.loads(file_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise errors.EirError(
            errors.E_INVALID_INPUT,
            f"invalid {what} JSON: {exc}",
            exit_code=errors.EXIT_INVALID_INPUT,
        ) from exc
    if not isinstance(value, dict):
        raise errors.EirError(
            errors.E_INVALID_INPUT,
            f"{what} must be a JSON object",
            exit_code=errors.EXIT_INVALID_INPUT,
        )
    return value


def changeset_hash(doc: dict[str, Any]) -> str:
    return hash_canonical(doc)
