"""``changeset/v1`` protocol: validation, preconditions, block updates, protected state.

Schema (docs/03 §3)::

    {
      "schema": "changeset/v1",
      "changesetId": "CS-0001",
      "round": 1,
      "request": "...",
      "baseline": {"projectId", "raw", "semantic", "intent", "protected"},
      "preconditions": [...],
      "operations": [{"seq", "op", ...}],
      "protectedObjects": [...],
      "blockUpdates": [...],
      "postconditions": [...]
    }

Only the seven operations in :data:`OPS` are accepted.  Validation is pure
(no adapter / editor access) and raises :class:`EirError` with an explicit
error code; :func:`check_preconditions` performs the baseline-drift and
orphan checks before any write happens.
"""
from __future__ import annotations

import copy
import re
from typing import Any

from . import graph
from .errors import (
    E_BASELINE_DRIFT,
    E_BLOCK_UNKNOWN,
    E_CAPABILITY_UNAVAILABLE,
    E_CHANGESET_INVALID,
    E_OP_NOT_ALLOWED,
    E_ORPHAN_COMPONENT,
    E_PRECONDITION_FAILED,
    EXIT_BLOCKED,
    EXIT_INVALID_INPUT,
    EirError,
)
from .snapshot import HASH_KEYS, canonical_json, hash_canonical

SCHEMA = "changeset/v1"

# Seven operations; anything else is E_OP_NOT_ALLOWED (docs/03 §3.1).
OPS: tuple[str, ...] = (
    "ensure_component",
    "remove_component",
    "set_property",
    "replace_component",
    "ensure_net_label",
    "ensure_connection",
    "disconnect_pin",
)

BASELINE_HASH_KEYS: tuple[str, ...] = ("raw", "semantic", "intent", "protected")

PROTECTED_KINDS: tuple[str, ...] = ("footprint", "net", "no_connect", "board_outline")

PRECONDITION_TYPES: tuple[str, ...] = (
    "hashes_match",
    "editor_active",
    "components_absent",
    "components_present",
    "capability_available",
)

POSTCONDITION_TYPES: tuple[str, ...] = (
    "bom_delta",
    "nets_changed",
    "intent_pass",
    "regression_pass",
    "protected_unchanged",
    "diff_allowlist",
)

# Business properties that are owned by the symbol/device binding and must not
# be written through ``set_property`` / ``ensure_component.properties``.
RESERVED_PROPERTY_KEYS: frozenset[str] = frozenset(
    {
        "Symbol",
        "SymbolName",
        "Device",
        "DeviceName",
        "Devices",
        "Footprint",
        "FootprintName",
        "Footprints",
        "Unique ID",
        "Designator",
    }
)

_TOP_KEYS = frozenset(
    {
        "schema",
        "changesetId",
        "round",
        "request",
        "baseline",
        "preconditions",
        "operations",
        "protectedObjects",
        "blockUpdates",
        "postconditions",
    }
)
_BASELINE_KEYS = frozenset({"projectId", *BASELINE_HASH_KEYS})
_PIN_RE = re.compile(r"^[^\s.]+\.[^\s.]+$")


# ---------------------------------------------------------------------------
# validation helpers
# ---------------------------------------------------------------------------


def _invalid(path: str, message: str) -> EirError:
    return EirError(
        E_CHANGESET_INVALID,
        f"{path}: {message}",
        exit_code=EXIT_INVALID_INPUT,
        detail={"path": path},
    )


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_nonneg_int(value: Any) -> bool:
    return _is_int(value) and value >= 0


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_pin(value: Any) -> bool:
    return isinstance(value, str) and bool(_PIN_RE.match(value))


def _is_hash(value: Any) -> bool:
    return isinstance(value, str) and value.startswith("sha256:") and len(value) > len("sha256:")


def _check_unknown(path: str, obj: dict[str, Any], allowed: set[str] | frozenset[str]) -> None:
    extra = sorted(set(obj) - set(allowed))
    if extra:
        raise _invalid(path, f"unrecognized key(s): {extra}")


def _check_point(path: str, obj: dict[str, Any], *, allow_xy_alias: bool = True) -> None:
    """Validate ``at: [x, y]`` or (if allowed) ``x`` + ``y``."""
    if "at" in obj:
        at = obj["at"]
        if (
            not isinstance(at, list)
            or len(at) != 2
            or not all(_is_number(v) for v in at)
        ):
            raise _invalid(f"{path}.at", "must be [x, y] numbers")
        return
    if allow_xy_alias and "x" in obj and "y" in obj:
        if not (_is_number(obj["x"]) and _is_number(obj["y"])):
            raise _invalid(path, "x and y must be numbers")
        return
    raise _invalid(path, "requires 'at': [x, y]")


def _check_properties(path: str, props: Any, *, required: bool = False) -> None:
    if props is None:
        if required:
            raise _invalid(path, "requires a non-empty properties mapping")
        return
    if not isinstance(props, dict) or not props:
        raise _invalid(path, "properties must be a non-empty mapping")
    for key, value in props.items():
        if not isinstance(key, str) or not key:
            raise _invalid(path, "property key must be a non-empty string")
        if key in RESERVED_PROPERTY_KEYS:
            raise _invalid(f"{path}.{key}", "reserved device/symbol property cannot be set")
        if not isinstance(value, (str, int, float, bool)) or value is None:
            raise _invalid(f"{path}.{key}", "property value must be string/number/bool")


def _check_allowlist(path: str, allow: Any) -> None:
    if not isinstance(allow, list):
        raise _invalid(path, "'allow' must be a list")
    for index, entry in enumerate(allow):
        epath = f"{path}[{index}]"
        if not isinstance(entry, dict) or not entry:
            raise _invalid(epath, "allow entry must be a non-empty mapping")
        if "ref" in entry:
            if not _is_text(entry["ref"]):
                raise _invalid(f"{epath}.ref", "must be a non-empty designator string")
            _check_unknown(epath, entry, {"ref"})
        elif "endpoints" in entry or "net" in entry:
            endpoints = entry.get("endpoints", entry.get("net"))
            if (
                not isinstance(endpoints, list)
                or not endpoints
                or not all(_is_pin(x) for x in endpoints)
            ):
                raise _invalid(f"{epath}", "endpoints must be a non-empty list of 'REF.PIN' strings")
            _check_unknown(epath, entry, {"endpoints", "net"})
        elif entry.get("kind") in ("component", "net"):
            _check_unknown(epath, entry, {"kind"})
        else:
            raise _invalid(epath, "allow entry needs ref, endpoints/net, or kind=component|net")


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------


def validate(changeset: dict[str, Any]) -> None:
    """Validate a ``changeset/v1`` document; raise :class:`EirError` on errors."""
    if not isinstance(changeset, dict):
        raise _invalid("$", "changeset must be a mapping")
    _check_unknown("$", changeset, _TOP_KEYS)
    if changeset.get("schema") != SCHEMA:
        raise _invalid("schema", f"expected {SCHEMA!r}, got {changeset.get('schema')!r}")
    if not _is_text(changeset.get("changesetId")):
        raise _invalid("changesetId", "must be a non-empty string")
    if not _is_int(changeset.get("round")) or changeset["round"] < 1:
        raise _invalid("round", "must be an integer >= 1")
    if "request" in changeset and changeset["request"] is not None and not isinstance(changeset["request"], str):
        raise _invalid("request", "must be a string when present")

    # ---- baseline -------------------------------------------------------
    baseline = changeset.get("baseline")
    if not isinstance(baseline, dict):
        raise _invalid("baseline", "must be a mapping")
    _check_unknown("baseline", baseline, _BASELINE_KEYS)
    if not _is_text(baseline.get("projectId")):
        raise _invalid("baseline.projectId", "must be a non-empty string")
    for key in BASELINE_HASH_KEYS:
        if not _is_hash(baseline.get(key)):
            raise _invalid(f"baseline.{key}", "must be a 'sha256:<digest>' string")

    # ---- preconditions --------------------------------------------------
    preconditions = changeset.get("preconditions")
    if not isinstance(preconditions, list):
        raise _invalid("preconditions", "must be a list")
    for index, cond in enumerate(preconditions):
        path = f"preconditions[{index}]"
        if not isinstance(cond, dict):
            raise _invalid(path, "must be a mapping")
        ctype = cond.get("type")
        if ctype not in PRECONDITION_TYPES:
            raise _invalid(f"{path}.type", f"unknown precondition type {ctype!r}")
        if ctype == "hashes_match":
            _check_unknown(path, cond, {"type", "expect"})
            expect = cond.get("expect", {})
            if not isinstance(expect, dict) or not expect:
                raise _invalid(f"{path}.expect", "hashes_match requires a non-empty expect mapping")
            _check_unknown(f"{path}.expect", expect, set(HASH_KEYS))
            for key, value in expect.items():
                if not _is_hash(value):
                    raise _invalid(f"{path}.expect.{key}", "must be a 'sha256:<digest>' string")
        elif ctype == "editor_active":
            _check_unknown(path, cond, {"type", "kind"})
            kind = cond.get("kind", "schematic")
            if kind != "schematic":
                raise _invalid(f"{path}.kind", "V1 supports only kind='schematic'")
        elif ctype in ("components_absent", "components_present"):
            _check_unknown(path, cond, {"type", "refs"})
            refs = cond.get("refs")
            if not isinstance(refs, list) or not refs or not all(_is_text(r) for r in refs):
                raise _invalid(f"{path}.refs", "must be a non-empty list of designators")
        elif ctype == "capability_available":
            _check_unknown(path, cond, {"type", "name"})
            if not _is_text(cond.get("name")):
                raise _invalid(f"{path}.name", "must be a capability name")

    # ---- operations -----------------------------------------------------
    operations = changeset.get("operations")
    if not isinstance(operations, list) or not operations:
        raise _invalid("operations", "must be a non-empty list")
    seen_seq: set[int] = set()
    for index, op in enumerate(operations):
        path = f"operations[{index}]"
        if not isinstance(op, dict) or not op:
            raise _invalid(path, "operation must be a non-empty mapping")
        seq = op.get("seq")
        if not _is_int(seq) or seq < 1:
            raise _invalid(f"{path}.seq", "must be an integer >= 1")
        if seq in seen_seq:
            raise _invalid(f"{path}.seq", f"duplicate seq {seq}")
        seen_seq.add(seq)
        kind = op.get("op")
        if kind not in OPS:
            raise EirError(
                E_OP_NOT_ALLOWED,
                f"{path}.op: {kind!r} is not one of the seven allowed operations",
                exit_code=EXIT_INVALID_INPUT,
                detail={"path": f"{path}.op", "allowed": list(OPS)},
            )
        if kind == "ensure_component":
            _check_unknown(path, op, {"seq", "op", "ref", "name", "device", "libraryUuid", "at", "x", "y", "rotation", "mirror", "subPartName", "properties"})
            if not _is_text(op.get("ref")):
                raise _invalid(f"{path}.ref", "must be a non-empty designator")
            if not _is_text(op.get("name")) and not _is_text(op.get("device")):
                raise _invalid(path, "ensure_component requires 'name' (or a device UUID in 'device')")
            if "libraryUuid" in op and not _is_text(op["libraryUuid"]):
                raise _invalid(f"{path}.libraryUuid", "must be a non-empty string")
            _check_point(path, op)
            if "rotation" in op and not _is_number(op["rotation"]):
                raise _invalid(f"{path}.rotation", "must be a number")
            if "mirror" in op and not isinstance(op["mirror"], bool):
                raise _invalid(f"{path}.mirror", "must be a boolean")
            if "subPartName" in op and not _is_text(op["subPartName"]):
                raise _invalid(f"{path}.subPartName", "must be a non-empty string")
            _check_properties(f"{path}.properties", op.get("properties"))
        elif kind == "remove_component":
            _check_unknown(path, op, {"seq", "op", "ref", "withWires"})
            if not _is_text(op.get("ref")):
                raise _invalid(f"{path}.ref", "must be a non-empty designator")
            if "withWires" in op and not isinstance(op["withWires"], bool):
                raise _invalid(f"{path}.withWires", "must be a boolean")
        elif kind == "set_property":
            _check_unknown(path, op, {"seq", "op", "ref", "properties"})
            if not _is_text(op.get("ref")):
                raise _invalid(f"{path}.ref", "must be a non-empty designator")
            _check_properties(f"{path}.properties", op.get("properties"), required=True)
        elif kind == "replace_component":
            _check_unknown(path, op, {"seq", "op", "ref", "name", "device", "libraryUuid"})
            if not _is_text(op.get("ref")):
                raise _invalid(f"{path}.ref", "must be a non-empty designator")
            if not _is_text(op.get("name")) and not _is_text(op.get("device")):
                raise _invalid(path, "replace_component requires 'name' (or a device UUID in 'device')")
            if "libraryUuid" in op and not _is_text(op["libraryUuid"]):
                raise _invalid(f"{path}.libraryUuid", "must be a non-empty string")
        elif kind == "ensure_net_label":
            _check_unknown(path, op, {"seq", "op", "net", "at", "x", "y", "rotation", "mirror"})
            if not _is_text(op.get("net")):
                raise _invalid(f"{path}.net", "must be a non-empty network name")
            _check_point(path, op)
            if "rotation" in op and not _is_number(op["rotation"]):
                raise _invalid(f"{path}.rotation", "must be a number")
            if "mirror" in op and not isinstance(op["mirror"], bool):
                raise _invalid(f"{path}.mirror", "must be a boolean")
        elif kind == "ensure_connection":
            _check_unknown(path, op, {"seq", "op", "from", "to", "net"})
            if not _is_pin(op.get("from")):
                raise _invalid(f"{path}.from", "must be a pin 'REF.PIN'")
            if "to" not in op and "net" not in op:
                raise _invalid(path, "ensure_connection needs 'net' or 'to'")
            if "to" in op and not _is_pin(op["to"]):
                raise _invalid(f"{path}.to", "must be a pin 'REF.PIN'")
            if "net" in op and not _is_text(op["net"]):
                raise _invalid(f"{path}.net", "must be a non-empty network name")
            if op.get("to") == op.get("from"):
                raise _invalid(path, "from and to must be different pins")
        elif kind == "disconnect_pin":
            _check_unknown(path, op, {"seq", "op", "pin"})
            if not _is_pin(op.get("pin")):
                raise _invalid(f"{path}.pin", "must be a pin 'REF.PIN'")

    # ---- protected objects ---------------------------------------------
    protected = changeset.get("protectedObjects")
    if not isinstance(protected, list):
        raise _invalid("protectedObjects", "must be a list")
    for index, obj in enumerate(protected):
        path = f"protectedObjects[{index}]"
        if not isinstance(obj, dict) or not obj:
            raise _invalid(path, "must be a non-empty mapping")
        kind = obj.get("kind")
        if kind not in PROTECTED_KINDS:
            raise _invalid(f"{path}.kind", f"unknown protected kind {kind!r}")
        if kind == "footprint":
            _check_unknown(path, obj, {"kind", "ref"})
            if not _is_text(obj.get("ref")):
                raise _invalid(f"{path}.ref", "must be a non-empty designator")
        elif kind == "net":
            _check_unknown(path, obj, {"kind", "anchor"})
            if not _is_pin(obj.get("anchor")):
                raise _invalid(f"{path}.anchor", "must be a pin 'REF.PIN'")
        else:
            _check_unknown(path, obj, {"kind"})

    # ---- block updates --------------------------------------------------
    block_updates = changeset.get("blockUpdates")
    if not isinstance(block_updates, list):
        raise _invalid("blockUpdates", "must be a list")
    for index, upd in enumerate(block_updates):
        path = f"blockUpdates[{index}]"
        if not isinstance(upd, dict) or not upd:
            raise _invalid(path, "must be a non-empty mapping")
        _check_unknown(path, upd, {"block", "addMembers", "removeMembers", "removeBlock"})
        if not _is_text(upd.get("block")):
            raise _invalid(f"{path}.block", "must be a non-empty block id")
        present = False
        for key in ("addMembers", "removeMembers"):
            if key in upd:
                members = upd[key]
                if not isinstance(members, list) or not members or not all(_is_text(m) for m in members):
                    raise _invalid(f"{path}.{key}", "must be a non-empty list of designators")
                if len(set(members)) != len(members):
                    raise _invalid(f"{path}.{key}", "contains duplicate designators")
                present = True
        if "removeBlock" in upd:
            if not isinstance(upd["removeBlock"], bool):
                raise _invalid(f"{path}.removeBlock", "must be a boolean")
            present = True
        if not present:
            raise _invalid(path, "needs addMembers, removeMembers or removeBlock")

    # ---- postconditions -------------------------------------------------
    postconditions = changeset.get("postconditions")
    if not isinstance(postconditions, list):
        raise _invalid("postconditions", "must be a list")
    for index, cond in enumerate(postconditions):
        path = f"postconditions[{index}]"
        if not isinstance(cond, dict):
            raise _invalid(path, "must be a mapping")
        ctype = cond.get("type")
        if ctype not in POSTCONDITION_TYPES:
            raise _invalid(f"{path}.type", f"unknown postcondition type {ctype!r}")
        if ctype == "bom_delta":
            _check_unknown(path, cond, {"type", "expect"})
            expect = cond.get("expect")
            if not isinstance(expect, dict):
                raise _invalid(f"{path}.expect", "must be a mapping")
            _check_unknown(f"{path}.expect", expect, {"add", "remove", "replace"})
            for key in ("add", "remove", "replace"):
                if not _is_nonneg_int(expect.get(key)):
                    raise _invalid(f"{path}.expect.{key}", "must be an integer >= 0")
        elif ctype == "nets_changed":
            _check_unknown(path, cond, {"type", "expect"})
            expect = cond.get("expect")
            if not isinstance(expect, dict):
                raise _invalid(f"{path}.expect", "must be a mapping")
            _check_unknown(f"{path}.expect", expect, {"added", "removed"})
            for key in ("added", "removed"):
                if not _is_nonneg_int(expect.get(key)):
                    raise _invalid(f"{path}.expect.{key}", "must be an integer >= 0")
        elif ctype in ("intent_pass", "regression_pass"):
            key = "blocks" if ctype == "intent_pass" else "tests"
            _check_unknown(path, cond, {"type", key})
            if key in cond:
                items = cond[key]
                if not isinstance(items, list) or not items or not all(_is_text(x) for x in items):
                    raise _invalid(f"{path}.{key}", "must be a non-empty list of ids")
        elif ctype == "protected_unchanged":
            _check_unknown(path, cond, {"type"})
        elif ctype == "diff_allowlist":
            _check_unknown(path, cond, {"type", "allow"})
            _check_allowlist(f"{path}.allow", cond.get("allow"))


# ---------------------------------------------------------------------------
# preconditions / orphan rule
# ---------------------------------------------------------------------------


def _components_by_ref(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(c.get("ref")): c
        for c in snapshot.get("components") or []
        if isinstance(c, dict) and c.get("ref")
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


def _drift(message: str, detail: dict[str, Any]) -> EirError:
    return EirError(
        E_BASELINE_DRIFT,
        message,
        exit_code=EXIT_INVALID_INPUT,
        detail=detail,
    )


def check_preconditions(
    changeset: dict[str, Any],
    snapshot: dict[str, Any],
    capabilities: dict[str, Any] | None = None,
) -> None:
    """Check baseline hashes, declared preconditions and the orphan rule.

    Raises ``E_BASELINE_DRIFT`` (exit 3) on any baseline hash / project id
    mismatch, ``E_PRECONDITION_FAILED`` for failed object preconditions,
    ``E_ORPHAN_COMPONENT`` when a newly added component is not assigned to a
    block via ``blockUpdates.addMembers``, and ``E_CAPABILITY_UNAVAILABLE``
    (exit 2) for a missing required capability.  Nothing is written here.
    """
    validate(changeset)

    baseline = changeset["baseline"]
    hashes = snapshot.get("hashes") or {}
    # ``baseline.projectId`` is kept for traceability only: for local folder
    # projects the editor derives projectId from the absolute path, so copied /
    # cloned projects have the same content hashes but a different projectId.
    # Content identity is proven by the four hashes below; do not reject a
    # portable changeset solely because its path-derived id changed.
    mismatched: dict[str, Any] = {}
    for key in HASH_KEYS:
        actual = hashes.get(key)
        if baseline.get(key) != actual:
            mismatched[key] = {"expected": baseline.get(key), "actual": actual}
    if mismatched:
        raise _drift(
            "baseline hashes do not match the current project snapshot",
            {"mismatched": mismatched},
        )

    refs = set(_components_by_ref(snapshot))
    for index, cond in enumerate(changeset["preconditions"]):
        ctype = cond["type"]
        if ctype == "hashes_match":
            expect = cond.get("expect") or {k: baseline[k] for k in HASH_KEYS}
            bad = {
                key: {"expected": value, "actual": hashes.get(key)}
                for key, value in expect.items()
                if hashes.get(key) != value
            }
            if bad:
                raise _drift(
                    f"preconditions[{index}].hashes_match failed",
                    {"mismatched": bad},
                )
        elif ctype == "editor_active":
            schematic = snapshot.get("schematic") or {}
            if not schematic.get("name") or not schematic.get("page"):
                raise EirError(
                    E_PRECONDITION_FAILED,
                    "preconditions[{index}]: schematic editor/page is not available in snapshot".format(index=index),
                    exit_code=EXIT_BLOCKED,
                )
        elif ctype == "components_absent":
            present = sorted(ref for ref in cond["refs"] if ref in refs)
            if present:
                raise EirError(
                    E_PRECONDITION_FAILED,
                    f"preconditions[{index}].components_absent: already present: {present}",
                    exit_code=EXIT_INVALID_INPUT,
                    detail={"condition": "components_absent", "present": present},
                )
        elif ctype == "components_present":
            missing = sorted(ref for ref in cond["refs"] if ref not in refs)
            if missing:
                raise EirError(
                    E_PRECONDITION_FAILED,
                    f"preconditions[{index}].components_present: missing: {missing}",
                    exit_code=EXIT_INVALID_INPUT,
                    detail={"condition": "components_present", "missing": missing},
                )
        elif ctype == "capability_available":
            name = cond["name"]
            state = _capability_state(capabilities, name)
            if state != "available":
                raise EirError(
                    E_CAPABILITY_UNAVAILABLE,
                    f"preconditions[{index}].capability_available: {name} state={state}",
                    exit_code=EXIT_BLOCKED,
                    detail={"capability": name, "state": state},
                )

    # Newly added components must be assigned to a block (docs/03 §3).
    added_members: set[str] = set()
    for upd in changeset["blockUpdates"]:
        added_members.update(upd.get("addMembers") or [])
    new_refs = [
        str(op["ref"])
        for op in changeset["operations"]
        if op.get("op") == "ensure_component" and str(op["ref"]) not in refs
    ]
    orphans = [ref for ref in new_refs if ref not in added_members]
    if orphans:
        raise EirError(
            E_ORPHAN_COMPONENT,
            f"new component(s) not assigned to any block via blockUpdates.addMembers: {orphans}",
            exit_code=EXIT_INVALID_INPUT,
            detail={"orphans": orphans, "blockUpdates": changeset["blockUpdates"]},
        )

    # Block updates must target a declared block when a blocks document exists.
    updates = changeset["blockUpdates"]
    if updates:
        blocks_doc = snapshot.get("blocks")
        if not isinstance(blocks_doc, dict):
            raise EirError(
                E_BLOCK_UNKNOWN,
                "blockUpdates require a blocks/v1 document in the snapshot (pass --blocks to snapshot)",
                exit_code=EXIT_INVALID_INPUT,
            )
        known_blocks = {
            str(b.get("id"))
            for b in (blocks_doc.get("blocks") or [])
            if isinstance(b, dict) and b.get("id")
        }
        unknown = sorted({str(u["block"]) for u in updates if str(u["block"]) not in known_blocks})
        if unknown:
            raise EirError(
                E_BLOCK_UNKNOWN,
                f"blockUpdates reference unknown block(s): {unknown}",
                exit_code=EXIT_INVALID_INPUT,
                detail={"unknown": unknown, "known": sorted(known_blocks)},
            )


# ---------------------------------------------------------------------------
# block updates and protected selection
# ---------------------------------------------------------------------------


def apply_block_updates(
    blocks: dict[str, Any] | None,
    updates: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Return a copy of *blocks* with ``changeset.blockUpdates`` applied.

    ``blockUpdates`` are the changeset's ephemeral declaration updates (e.g.
    new indicator members).  Unknown block ids raise ``E_BLOCK_UNKNOWN``;
    ``removeBlock: true`` removes a block entirely (T2).
    """
    if not updates:
        return copy.deepcopy(blocks) if isinstance(blocks, dict) else blocks
    if not isinstance(blocks, dict) or not isinstance(blocks.get("blocks"), list):
        raise EirError(
            E_BLOCK_UNKNOWN,
            "cannot apply blockUpdates without a blocks/v1 document",
            exit_code=EXIT_INVALID_INPUT,
        )
    doc = copy.deepcopy(blocks)
    block_list: list[dict[str, Any]] = doc["blocks"]
    for index, upd in enumerate(updates):
        block_id = str(upd["block"])
        match = next(
            (b for b in block_list if isinstance(b, dict) and str(b.get("id")) == block_id),
            None,
        )
        if match is None:
            raise EirError(
                E_BLOCK_UNKNOWN,
                f"blockUpdates[{index}]: unknown block {block_id!r}",
                exit_code=EXIT_INVALID_INPUT,
            )
        if upd.get("removeBlock"):
            block_list = [b for b in block_list if b is not match]
            continue
        members = [str(m) for m in (match.get("members") or [])]
        for ref in upd.get("addMembers") or []:
            if str(ref) not in members:
                members.append(str(ref))
        for ref in upd.get("removeMembers") or []:
            members = [m for m in members if m != str(ref)]
        match["members"] = members
    doc["blocks"] = block_list
    return doc


def protected_state(
    snapshot: dict[str, Any],
    protected_objects: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Deterministic state of ``protectedObjects`` in *snapshot*.

    - ``footprint`` + ``ref``: footprint id/name of that component;
    - ``net`` + ``anchor``: endpoint-set identity/endpoints of the net at that
      pin (display names excluded);
    - ``no_connect``: sorted unconnected pin endpoints;
    - ``board_outline``: recorded as unavailable (PCB source API is alpha).
    """
    comps = _components_by_ref(snapshot)
    pins = snapshot.get("pins") or []
    nets = snapshot.get("nets") or []
    records: list[dict[str, Any]] = []
    for obj in protected_objects or []:
        kind = obj.get("kind")
        if kind == "footprint":
            ref = str(obj["ref"])
            comp = comps.get(ref)
            if comp is None:
                records.append({"kind": "footprint", "ref": ref, "missing": True})
            else:
                records.append(
                    {
                        "kind": "footprint",
                        "ref": ref,
                        "footprint": comp.get("footprint"),
                        "footprintName": comp.get("footprintName"),
                    }
                )
        elif kind == "net":
            anchor = str(obj["anchor"])
            identity = graph.get_net_of_pin(snapshot, anchor)
            if not identity:
                records.append({"kind": "net", "anchor": anchor, "identity": None})
            else:
                net = next(
                    (n for n in nets if isinstance(n, dict) and n.get("identity") == identity),
                    {},
                )
                records.append(
                    {
                        "kind": "net",
                        "anchor": anchor,
                        "identity": identity,
                        "endpoints": sorted(str(e) for e in (net.get("endpoints") or [])),
                    }
                )
        elif kind == "no_connect":
            unconnected = sorted(
                f"{p.get('ref')}.{p.get('number')}"
                for p in pins
                if isinstance(p, dict) and p.get("net") is None
            )
            records.append({"kind": "no_connect", "pins": unconnected})
        elif kind == "board_outline":
            records.append({"kind": "board_outline", "available": False})
    records.sort(key=canonical_json)
    return records


def protected_hash(snapshot: dict[str, Any], protected_objects: list[dict[str, Any]] | None) -> str:
    return hash_canonical(protected_state(snapshot, protected_objects))
