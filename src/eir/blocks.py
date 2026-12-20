"""``blocks/v1``: explicit design intent, typed ports, lint (docs/03 §4)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from . import graph

SCHEMA = "blocks/v1"

# The six deterministic assertion types (docs/03 §4). ``property_in_range`` is V2.
ASSERTION_TYPES: tuple[str, ...] = (
    "path_matches",
    "no_bypass_path",
    "pin_connected",
    "net_equivalent",
    "nets_not_equivalent",
    "diff_allowlist",
)

COMBINATORS: tuple[str, ...] = ("all", "any")

_EXPR_KEYS = ("port", "pin", "net", "identity")
_SELECTOR_KEYS = ("ref", "kind", "role", "pin_role")


def load_blocks(path: str | Path) -> dict[str, Any]:
    """Parse ``blocks.yaml`` into a canonical dict (minimal structure checks)."""
    import yaml  # declared dependency; imported lazily to keep CLI start fast

    file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise FileNotFoundError(f"blocks file not found: {file_path}")
    doc = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    if doc is None:
        doc = {}
    if not isinstance(doc, dict):
        raise ValueError(f"blocks file must be a mapping, got {type(doc).__name__}")
    version = doc.get("version")
    if version is not None and str(version) != "1":
        raise ValueError(f"unsupported blocks version: {version!r} (expected 1)")
    blocks = doc.get("blocks", [])
    if not isinstance(blocks, list):
        raise ValueError("blocks must be a list")
    for index, block in enumerate(blocks):
        if not isinstance(block, dict):
            raise ValueError(f"blocks[{index}] must be a mapping")
        if not block.get("id"):
            raise ValueError(f"blocks[{index}] is missing 'id'")
    return doc


def lint_ok(issues: list[dict[str, Any]]) -> bool:
    return not any(item.get("severity") == "error" for item in issues)


def _issue(
    issues: list[dict[str, Any]],
    severity: str,
    code: str,
    message: str,
    *,
    block: str | None = None,
    path: str | None = None,
) -> None:
    item: dict[str, Any] = {"severity": severity, "code": code, "message": message}
    if block is not None:
        item["block"] = block
    if path is not None:
        item["path"] = path
    issues.append(item)


def _snapshot_sets(snapshot: dict[str, Any]) -> tuple[set[str], set[str], set[str]]:
    refs = {str(c.get("ref")) for c in snapshot.get("components") or [] if isinstance(c, dict)}
    pins = {
        f"{p.get('ref')}.{p.get('number')}"
        for p in snapshot.get("pins") or []
        if isinstance(p, dict)
    }
    labels: set[str] = set()
    for net in snapshot.get("nets") or []:
        if not isinstance(net, dict):
            continue
        for label in net.get("labels") or [net.get("label")]:
            if label is not None:
                labels.add(str(label))
    return refs, pins, labels


def _check_expr(
    expr: Any,
    *,
    block_id: str,
    port_ids: set[str],
    snapshot: dict[str, Any],
    issues: list[dict[str, Any]],
    path: str,
) -> None:
    _, pins, labels = _snapshot_sets(snapshot)
    if not isinstance(expr, dict):
        _issue(issues, "error", "E_ASSERT_INVALID", f"expression must be a mapping, got {type(expr).__name__}", block=block_id, path=path)
        return
    keys = [key for key in _EXPR_KEYS if key in expr]
    extra = sorted(set(expr) - set(_EXPR_KEYS))
    if extra:
        _issue(issues, "error", "E_ASSERT_INVALID", f"unrecognized expression key(s): {extra}", block=block_id, path=path)
    if len(keys) != 1:
        _issue(issues, "error", "E_ASSERT_INVALID", f"expression needs exactly one of {list(_EXPR_KEYS)}, got {keys}", block=block_id, path=path)
        return
    key = keys[0]
    value = expr[key]
    if key == "port":
        if str(value) not in port_ids:
            _issue(issues, "error", "E_ASSERT_PORT_UNKNOWN", f"port {value!r} is not declared in block {block_id}", block=block_id, path=path)
    elif key == "pin":
        if str(value) not in pins:
            _issue(issues, "error", "E_ASSERT_PIN_UNKNOWN", f"pin {value!r} does not exist in snapshot", block=block_id, path=path)
        elif graph.get_net_of_pin(snapshot, str(value)) is None:
            _issue(issues, "error", "E_ASSERT_PIN_UNCONNECTED", f"pin {value!r} is not connected to any net", block=block_id, path=path)
    elif key == "net":
        if str(value) not in labels:
            _issue(issues, "error", "E_ASSERT_NET_UNKNOWN", f"net label {value!r} does not exist in snapshot", block=block_id, path=path)
    elif key == "identity":
        identities = {
            str(n.get("identity"))
            for n in snapshot.get("nets") or []
            if isinstance(n, dict) and n.get("identity")
        }
        if str(value) not in identities:
            _issue(issues, "error", "E_ASSERT_NET_UNKNOWN", f"net identity {value!r} does not exist in snapshot", block=block_id, path=path)


def _check_selector(
    selector: Any,
    *,
    block_id: str,
    member_refs: set[str],
    issues: list[dict[str, Any]],
    path: str,
) -> None:
    if not isinstance(selector, dict) or not selector:
        _issue(issues, "error", "E_ASSERT_INVALID", "selector must be a non-empty mapping", block=block_id, path=path)
        return
    unknown = sorted(set(selector) - set(_SELECTOR_KEYS))
    if unknown:
        _issue(issues, "error", "E_ASSERT_INVALID", f"unrecognized selector key(s): {unknown}", block=block_id, path=path)
    if not any(key in selector for key in _SELECTOR_KEYS):
        _issue(issues, "error", "E_ASSERT_INVALID", f"selector needs one of {list(_SELECTOR_KEYS)}", block=block_id, path=path)
        return
    if "ref" in selector and str(selector["ref"]) not in member_refs:
        _issue(
            issues,
            "error",
            "E_ASSERT_REF_NOT_MEMBER",
            f"selector ref {selector['ref']!r} is not a member of block {block_id}",
            block=block_id,
            path=path,
        )
    for key in ("kind", "role"):
        if key in selector:
            value = selector[key]
            if not isinstance(value, str) or not value:
                _issue(issues, "error", "E_ASSERT_INVALID", f"selector {key} must be a non-empty string", block=block_id, path=path)
            elif value.lower() not in graph.KNOWN_KINDS:
                _issue(
                    issues,
                    "warning",
                    "W_ASSERT_KIND_UNKNOWN",
                    f"selector {key}={value!r} is not a known component kind",
                    block=block_id,
                    path=path,
                )
    if "pin_role" in selector and graph.normalize_role(selector["pin_role"]) is None:
        _issue(
            issues,
            "error",
            "E_ASSERT_PIN_ROLE_UNKNOWN",
            f"unknown pin_role {selector['pin_role']!r}; expected one of {list(graph.PIN_ROLES)}",
            block=block_id,
            path=path,
        )


def _check_selectors(
    selectors: Any,
    *,
    block_id: str,
    member_refs: set[str],
    issues: list[dict[str, Any]],
    path: str,
    required: bool = False,
) -> None:
    if selectors is None:
        if required:
            _issue(issues, "error", "E_ASSERT_INVALID", "missing selector list", block=block_id, path=path)
        return
    if not isinstance(selectors, list):
        _issue(issues, "error", "E_ASSERT_INVALID", "selector list must be a list", block=block_id, path=path)
        return
    if required and not selectors:
        _issue(issues, "error", "E_ASSERT_INVALID", "selector list must not be empty", block=block_id, path=path)
    for index, selector in enumerate(selectors):
        _check_selector(selector, block_id=block_id, member_refs=member_refs, issues=issues, path=f"{path}[{index}]")


def _check_assert(
    assertion: Any,
    *,
    block_id: str,
    member_refs: set[str],
    port_ids: set[str],
    snapshot: dict[str, Any],
    issues: list[dict[str, Any]],
    path: str,
) -> None:
    if not isinstance(assertion, dict) or not assertion:
        _issue(issues, "error", "E_ASSERT_INVALID", "assert must be a non-empty mapping", block=block_id, path=path)
        return
    combinators = [key for key in COMBINATORS if key in assertion]
    if combinators:
        if len(combinators) > 1:
            _issue(issues, "error", "E_ASSERT_INVALID", "use either 'all' or 'any', not both", block=block_id, path=path)
        for key in combinators:
            subs = assertion.get(key)
            if not isinstance(subs, list) or not subs:
                _issue(issues, "error", "E_ASSERT_INVALID", f"combinator '{key}' must be a non-empty list", block=block_id, path=f"{path}.{key}")
                continue
            for index, sub in enumerate(subs):
                _check_assert(
                    sub,
                    block_id=block_id,
                    member_refs=member_refs,
                    port_ids=port_ids,
                    snapshot=snapshot,
                    issues=issues,
                    path=f"{path}.{key}[{index}]",
                )
        return

    atype = assertion.get("type")
    if not isinstance(atype, str) or not atype:
        _issue(issues, "error", "E_ASSERT_MISSING_TYPE", "assertion is missing 'type'", block=block_id, path=path)
        return
    if atype not in ASSERTION_TYPES:
        _issue(
            issues,
            "error",
            "E_ASSERT_UNKNOWN_TYPE",
            f"unknown assertion type {atype!r}; expected one of {list(ASSERTION_TYPES)}",
            block=block_id,
            path=path,
        )
        return

    def expr(key: str, *, required: bool = True) -> None:
        if key not in assertion:
            if required:
                _issue(issues, "error", "E_ASSERT_INVALID", f"{atype} requires '{key}'", block=block_id, path=path)
            return
        _check_expr(assertion[key], block_id=block_id, port_ids=port_ids, snapshot=snapshot, issues=issues, path=f"{path}.{key}")

    if atype == "path_matches":
        expr("from")
        expr("to")
        _check_selectors(
            assertion.get("through"),
            block_id=block_id,
            member_refs=member_refs,
            issues=issues,
            path=f"{path}.through",
            required=False,
        )
    elif atype == "no_bypass_path":
        expr("from")
        expr("to")
        _check_selectors(
            assertion.get("must_pass_through"),
            block_id=block_id,
            member_refs=member_refs,
            issues=issues,
            path=f"{path}.must_pass_through",
            required=True,
        )
    elif atype == "pin_connected":
        pin = assertion.get("pin")
        _, pins, labels = _snapshot_sets(snapshot)
        if not isinstance(pin, str) or not pin:
            _issue(issues, "error", "E_ASSERT_INVALID", "pin_connected requires a non-empty 'pin'", block=block_id, path=f"{path}.pin")
        elif pin not in pins:
            _issue(issues, "error", "E_ASSERT_PIN_UNKNOWN", f"pin {pin!r} does not exist in snapshot", block=block_id, path=f"{path}.pin")
        elif graph.get_net_of_pin(snapshot, pin) is None:
            _issue(issues, "error", "E_ASSERT_PIN_UNCONNECTED", f"pin {pin!r} is not connected to any net", block=block_id, path=f"{path}.pin")
        targets = [key for key in ("port", "net", "identity") if key in assertion]
        if len(targets) != 1:
            _issue(issues, "error", "E_ASSERT_INVALID", "pin_connected needs exactly one target of port/net/identity", block=block_id, path=path)
        else:
            key = targets[0]
            if key == "port" and str(assertion[key]) not in port_ids:
                _issue(issues, "error", "E_ASSERT_PORT_UNKNOWN", f"port {assertion[key]!r} is not declared in block {block_id}", block=block_id, path=f"{path}.port")
            elif key == "net" and str(assertion[key]) not in labels:
                _issue(issues, "error", "E_ASSERT_NET_UNKNOWN", f"net label {assertion[key]!r} does not exist in snapshot", block=block_id, path=f"{path}.net")
            elif key == "identity":
                identities = {str(n.get("identity")) for n in snapshot.get("nets") or [] if isinstance(n, dict)}
                if str(assertion[key]) not in identities:
                    _issue(issues, "error", "E_ASSERT_NET_UNKNOWN", f"net identity {assertion[key]!r} does not exist in snapshot", block=block_id, path=f"{path}.identity")
    elif atype in ("net_equivalent", "nets_not_equivalent"):
        expr("a")
        expr("b")
    elif atype == "diff_allowlist":
        allow = assertion.get("allow")
        if not isinstance(allow, list):
            _issue(issues, "error", "E_ASSERT_INVALID", "diff_allowlist requires 'allow' list", block=block_id, path=f"{path}.allow")
        else:
            for index, entry in enumerate(allow):
                if not isinstance(entry, dict) or not entry:
                    _issue(issues, "error", "E_ASSERT_INVALID", "allowlist entry must be a non-empty mapping", block=block_id, path=f"{path}.allow[{index}]")
                    continue
                if "ref" in entry:
                    if not isinstance(entry["ref"], str) or not entry["ref"]:
                        _issue(issues, "error", "E_ASSERT_INVALID", "allowlist ref must be a non-empty string", block=block_id, path=f"{path}.allow[{index}]")
                elif "endpoints" in entry or "net" in entry:
                    endpoints = entry.get("endpoints", entry.get("net"))
                    if not isinstance(endpoints, list) or not all(isinstance(x, str) for x in endpoints):
                        _issue(issues, "error", "E_ASSERT_INVALID", "allowlist net endpoints must be a list of 'REF.PIN' strings", block=block_id, path=f"{path}.allow[{index}]")
                elif entry.get("kind") in ("component", "net"):
                    pass  # wildcard for that object kind
                else:
                    _issue(issues, "error", "E_ASSERT_INVALID", "allowlist entry needs ref, endpoints/net, or kind=component|net", block=block_id, path=f"{path}.allow[{index}]")


def lint_blocks(blocks: dict[str, Any], snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate ``blocks/v1`` against a snapshot.

    Checks: unique block ids, members exist in snapshot, no duplicate membership
    (within or across blocks), ports resolve to existing net labels, require ids
    are unique per block, and every assertion has a known type with resolvable
    expressions / selectors / allowlist entries.

    Returns a list of ``{severity, code, message, block?, path?}``; an empty list
    means the declaration is clean. Errors block evaluation; warnings do not.
    """
    issues: list[dict[str, Any]] = []
    refs, _, labels = _snapshot_sets(snapshot)
    blocks_list = blocks.get("blocks") if isinstance(blocks, dict) else None
    if not isinstance(blocks_list, list) or not blocks_list:
        _issue(issues, "error", "E_BLOCKS_EMPTY", "blocks document has no blocks")
        return issues

    seen_block_ids: set[str] = set()
    member_owner: dict[str, str] = {}
    for b_index, block in enumerate(blocks_list):
        if not isinstance(block, dict):
            _issue(issues, "error", "E_BLOCK_INVALID", f"blocks[{b_index}] must be a mapping", path=f"blocks[{b_index}]")
            continue
        block_id = str(block.get("id") or "")
        base = f"blocks[{b_index}]"
        if not block_id:
            _issue(issues, "error", "E_BLOCK_INVALID", "block is missing 'id'", path=base)
            continue
        if block_id in seen_block_ids:
            _issue(issues, "error", "E_BLOCK_ID_DUP", f"duplicate block id {block_id!r}", block=block_id, path=base)
        seen_block_ids.add(block_id)

        if not block.get("intent"):
            _issue(issues, "warning", "W_BLOCK_NO_INTENT", f"block {block_id} has no intent", block=block_id, path=base)

        members = block.get("members")
        member_refs: set[str] = set()
        if not isinstance(members, list) or not members:
            _issue(issues, "error", "E_BLOCK_NO_MEMBERS", f"block {block_id} needs a non-empty 'members' list", block=block_id, path=f"{base}.members")
        else:
            for m_index, member in enumerate(members):
                ref = str(member)
                if ref in member_refs:
                    _issue(issues, "error", "E_MEMBER_DUP", f"member {ref!r} is listed twice in block {block_id}", block=block_id, path=f"{base}.members[{m_index}]")
                    continue
                if ref in member_owner and member_owner[ref] != block_id:
                    _issue(
                        issues,
                        "error",
                        "E_MEMBER_CROSS_BLOCK_DUP",
                        f"member {ref!r} already belongs to block {member_owner[ref]}",
                        block=block_id,
                        path=f"{base}.members[{m_index}]",
                    )
                member_refs.add(ref)
                member_owner.setdefault(ref, block_id)
                if ref not in refs:
                    _issue(issues, "error", "E_MEMBER_UNKNOWN", f"member {ref!r} does not exist in snapshot", block=block_id, path=f"{base}.members[{m_index}]")

        ports = block.get("ports") or []
        port_ids: set[str] = set()
        if not isinstance(ports, list):
            _issue(issues, "error", "E_PORT_INVALID", "ports must be a list", block=block_id, path=f"{base}.ports")
            ports = []
        for p_index, port in enumerate(ports):
            ppath = f"{base}.ports[{p_index}]"
            if not isinstance(port, dict):
                _issue(issues, "error", "E_PORT_INVALID", "port must be a mapping", block=block_id, path=ppath)
                continue
            pid = port.get("id")
            if not isinstance(pid, str) or not pid:
                _issue(issues, "error", "E_PORT_INVALID", "port missing 'id'", block=block_id, path=ppath)
                continue
            if pid in port_ids:
                _issue(issues, "error", "E_PORT_ID_DUP", f"duplicate port id {pid!r} in block {block_id}", block=block_id, path=ppath)
            port_ids.add(pid)
            if "net" not in port or port.get("net") in (None, ""):
                _issue(issues, "error", "E_PORT_INVALID", f"port {pid!r} missing 'net'", block=block_id, path=ppath)
            elif str(port.get("net")) not in labels:
                _issue(issues, "error", "E_PORT_UNRESOLVED", f"port {pid!r} net label {port.get('net')!r} does not exist in snapshot", block=block_id, path=ppath)
            if not port.get("role"):
                _issue(issues, "warning", "W_PORT_NO_ROLE", f"port {pid!r} has no role", block=block_id, path=ppath)

        requires = block.get("requires") or []
        if not isinstance(requires, list):
            _issue(issues, "error", "E_REQUIRE_INVALID", "requires must be a list", block=block_id, path=f"{base}.requires")
            requires = []
        seen_requires: set[str] = set()
        for r_index, req in enumerate(requires):
            rpath = f"{base}.requires[{r_index}]"
            if not isinstance(req, dict):
                _issue(issues, "error", "E_REQUIRE_INVALID", "require must be a mapping", block=block_id, path=rpath)
                continue
            rid = req.get("id")
            if not isinstance(rid, str) or not rid:
                _issue(issues, "error", "E_REQUIRE_INVALID", "require missing 'id'", block=block_id, path=rpath)
                rid = f"#{r_index}"
            elif rid in seen_requires:
                _issue(issues, "error", "E_REQUIRE_ID_DUP", f"duplicate require id {rid!r} in block {block_id}", block=block_id, path=rpath)
            seen_requires.add(str(rid))
            if "assert" not in req:
                _issue(issues, "error", "E_REQUIRE_INVALID", f"require {rid!r} missing 'assert'", block=block_id, path=rpath)
                continue
            _check_assert(
                req.get("assert"),
                block_id=block_id,
                member_refs=member_refs,
                port_ids=port_ids,
                snapshot=snapshot,
                issues=issues,
                path=f"{rpath}.assert",
            )
    return issues
