"""Device-net bipartite graph: kinds, pin roles, path queries (docs/03 §1, §4).

Semantics frozen for V1 (recorded in docs/07 API-17):

- A component connects every pair of distinct nets present on its pins. Traversing
  one component is a *step* ``net_from -> component -> net_to`` and records the
  entry pin and exit pin. ``pin_role`` selectors constrain the **entry** pin.
- ``path_matches`` requires a **simple path whose component sequence is exactly
  the ``through`` list** (in order). No unlisted components are allowed between
  listed ones. This keeps ``input_cap`` meaning "a capacitor directly across
  VIN–GND" instead of being satisfied through unrelated paths.
- Block assertions are evaluated on the **block scope**: only the block's
  ``members`` (plus the block's port nets) participate. That is what makes
  ``no_bypass_path`` meaningful on a board with other components on the same rail.
- ``no_bypass_path`` enumerates simple paths inside the scope; every path from
  ``from`` to ``to`` must traverse ``must_pass_through`` selectors in order as a
  subsequence. Zero paths is a FAIL (nothing to verify / open circuit).

Component ``kind`` is a deterministic heuristic: reference prefix first
(``R``/``C``/``L``/``D``/``Q``/``U``/``J``/``BZ``/``TP``/``F`` ...), then keyword
hints from ``lcscPartName``/``deviceName``/``manufacturerPart``. It never guesses
from values or coordinates.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

KNOWN_KINDS: tuple[str, ...] = (
    "resistor",
    "capacitor",
    "inductor",
    "diode",
    "led",
    "transistor",
    "ic",
    "connector",
    "buzzer",
    "fuse",
    "testpoint",
    "switch",
    "crystal",
    "other",
)

PIN_ROLES: tuple[str, ...] = (
    "anode",
    "cathode",
    "base",
    "collector",
    "emitter",
    "gate",
    "drain",
    "source",
)

# Longest-prefix first so LED1 -> led, CN1 -> connector, BZ1 -> buzzer, TP1 -> testpoint.
_PREFIX_KIND: tuple[tuple[str, str], ...] = tuple(
    sorted(
        (
            ("LED", "led"),
            ("BEEP", "buzzer"),
            ("BZ", "buzzer"),
            ("TP", "testpoint"),
            ("SW", "switch"),
            ("CN", "connector"),
            ("CON", "connector"),
            ("J", "connector"),
            ("F", "fuse"),
            ("U", "ic"),
            ("Q", "transistor"),
            ("D", "diode"),
            ("L", "inductor"),
            ("C", "capacitor"),
            ("R", "resistor"),
            ("Y", "crystal"),
            ("X", "crystal"),
        ),
        key=lambda item: -len(item[0]),
    )
)

_KIND_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("电阻", "resistor"), "resistor"),
    (("电容", "capacitor"), "capacitor"),
    (("电感", "inductor"), "inductor"),
    (("发光", "led"), "led"),
    (("二极管", "1n4148", "diode", "tvs", "esd", "稳压"), "diode"),
    (("三极管", "晶体管", "npn", "pnp", "mmbt", "s8050", "3904", "transistor"), "transistor"),
    (("保险", "ptc", "fuse"), "fuse"),
    (("蜂鸣", "buzzer"), "buzzer"),
    (("测试点", "testpoint", "test point"), "testpoint"),
    (("type-c", "usb", "connector", "连接器", "插座"), "connector"),
)

_SINGLE_CHAR_ROLE: dict[str, str] = {
    "A": "anode",
    "K": "cathode",
    "B": "base",
    "E": "emitter",
    "C": "collector",
    "G": "gate",
    "D": "drain",
    "S": "source",
    "+": "anode",
    "-": "cathode",
}

_ROLE_WORDS: dict[str, str] = {role: role for role in PIN_ROLES}
_ROLE_WORDS.update({role.upper(): role for role in PIN_ROLES})
_ROLE_WORDS.update({"+": "anode", "-": "cathode"})


def component_kind(component: dict[str, Any]) -> str:
    """Deterministic component kind from reference prefix, then keyword hints."""
    ref = str(component.get("ref") or "").strip().upper()
    for prefix, kind in _PREFIX_KIND:
        if ref.startswith(prefix) and (len(ref) == len(prefix) or not ref[len(prefix)].isalpha()):
            return kind
    text = " ".join(
        str(component.get(key) or "")
        for key in ("lcscPartName", "deviceName", "manufacturerPart", "value")
    ).lower()
    for keywords, kind in _KIND_HINTS:
        if any(word in text for word in keywords):
            return kind
    return "other"


def normalize_role(value: Any) -> str | None:
    """Normalize a requested pin role (``anode`` / ``A`` / ``+`` ...)."""
    if value is None:
        return None
    token = str(value).strip()
    return _ROLE_WORDS.get(token) or _ROLE_WORDS.get(token.upper()) or _SINGLE_CHAR_ROLE.get(token.upper())


def pin_role_of(pin_name: Any) -> str | None:
    """Map a symbol pin name (``A`` / ``K`` / ``B`` / ``E`` / ``+`` ...) to a role."""
    if pin_name is None:
        return None
    token = str(pin_name).strip().upper()
    return _SINGLE_CHAR_ROLE.get(token) or _ROLE_WORDS.get(token)


def net_identity(endpoints: list[str] | set[str]) -> str:
    """Same canonical endpoint-set hash as ``snapshot.net_identity``."""
    payload = json.dumps(sorted({str(e) for e in endpoints}), ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _nets_index(snapshot: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """Return (label->identity, identity->label); derives from pins if nets is empty."""
    label_to_identity: dict[str, str] = {}
    identity_to_label: dict[str, str] = {}
    for net in snapshot.get("nets") or []:
        if not isinstance(net, dict) or not net.get("identity"):
            continue
        identity = str(net["identity"])
        labels = net.get("labels") or ([net.get("label")] if net.get("label") else [])
        for label in labels:
            if label is not None:
                label_to_identity.setdefault(str(label), identity)
        identity_to_label[identity] = str(net.get("label") or (labels[0] if labels else identity))
    if not identity_to_label:
        groups: dict[str, set[str]] = {}
        for pin in snapshot.get("pins") or []:
            if pin.get("net") and pin.get("netLabel"):
                groups.setdefault(str(pin["netLabel"]), set()).add(f"{pin['ref']}.{pin['number']}")
        for label, endpoints in groups.items():
            identity = net_identity(sorted(endpoints))
            label_to_identity.setdefault(label, identity)
            identity_to_label.setdefault(identity, label)
    return label_to_identity, identity_to_label


def net_label_of(snapshot: dict[str, Any], identity: str | None) -> str | None:
    if not identity:
        return None
    _, identity_to_label = _nets_index(snapshot)
    return identity_to_label.get(str(identity))


def net_ref(snapshot: dict[str, Any], identity: str | None) -> dict[str, Any] | None:
    if not identity:
        return None
    return {"identity": identity, "label": net_label_of(snapshot, identity)}


def get_net_of_pin(snapshot: dict[str, Any], pin: str) -> str | None:
    """Resolve ``REF.PIN`` to its net identity (endpoint-set hash, never the name)."""
    if not isinstance(pin, str) or "." not in pin:
        return None
    ref, number = pin.rsplit(".", 1)
    for item in snapshot.get("pins") or []:
        if str(item.get("ref")) == ref and str(item.get("number")) == number:
            value = item.get("net")
            return str(value) if value else None
    return None


def has_pin(snapshot: dict[str, Any], pin: str) -> bool:
    if not isinstance(pin, str) or "." not in pin:
        return False
    ref, number = pin.rsplit(".", 1)
    return any(
        str(item.get("ref")) == ref and str(item.get("number")) == number
        for item in snapshot.get("pins") or []
    )


def resolve_net_expr(
    snapshot: dict[str, Any],
    expr: Any,
    *,
    block: dict[str, Any] | None = None,
) -> tuple[str | None, str | None]:
    """Resolve ``{port}`` / ``{pin}`` / ``{net}`` / ``{identity}`` to a net identity.

    Returns ``(identity, error)``; exactly one of them is non-None.
    """
    if isinstance(expr, str):
        expr = {"net": expr}
    if not isinstance(expr, dict):
        return None, f"invalid net expression: {expr!r}"
    label_to_identity, identity_to_label = _nets_index(snapshot)
    if "port" in expr:
        port_id = expr.get("port")
        if not block:
            return None, f"port {port_id!r} referenced without block context"
        port = next(
            (p for p in (block.get("ports") or []) if isinstance(p, dict) and p.get("id") == port_id),
            None,
        )
        if port is None:
            return None, f"block {block.get('id')} has no port {port_id!r}"
        label = port.get("net")
        identity = label_to_identity.get(str(label)) if label is not None else None
        if identity is None:
            return None, f"port {port_id!r} net label {label!r} not found in snapshot nets"
        return identity, None
    if "pin" in expr:
        pin = expr.get("pin")
        if not has_pin(snapshot, str(pin)):
            return None, f"pin {pin!r} not found in snapshot"
        identity = get_net_of_pin(snapshot, str(pin))
        if identity is None:
            return None, f"pin {pin!r} is not connected to any net"
        return identity, None
    if "net" in expr:
        label = expr.get("net")
        identity = label_to_identity.get(str(label))
        if identity is None:
            return None, f"net label {label!r} not found in snapshot"
        return identity, None
    if "identity" in expr:
        identity = str(expr.get("identity"))
        if identity not in identity_to_label:
            return None, f"net identity {identity!r} not found in snapshot"
        return identity, None
    return None, f"unrecognized net expression: {expr!r}"


def scope_components(snapshot: dict[str, Any], block: dict[str, Any] | None) -> list[dict[str, Any]]:
    components = [c for c in (snapshot.get("components") or []) if isinstance(c, dict)]
    if block is None:
        return components
    members = {str(m) for m in (block.get("members") or [])}
    return [c for c in components if str(c.get("ref")) in members]


def _pins_by_ref(snapshot: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    index: dict[str, list[dict[str, Any]]] = {}
    for pin in snapshot.get("pins") or []:
        if not isinstance(pin, dict):
            continue
        index.setdefault(str(pin.get("ref")), []).append(pin)
    for pins in index.values():
        pins.sort(key=lambda p: str(p.get("number")))
    return index


def build_transitions(
    snapshot: dict[str, Any],
    block: dict[str, Any] | None,
) -> dict[str, list[dict[str, Any]]]:
    """Adjacency ``net_from -> [step, ...]`` where a step traverses one component."""
    components = scope_components(snapshot, block)
    pins_by_ref = _pins_by_ref(snapshot)
    transitions: dict[str, list[dict[str, Any]]] = {}
    for component in components:
        ref = str(component.get("ref"))
        kind = component_kind(component)
        connected = [p for p in pins_by_ref.get(ref, []) if p.get("net")]
        by_net: dict[str, list[dict[str, Any]]] = {}
        for pin in connected:
            by_net.setdefault(str(pin["net"]), []).append(pin)
        nets = sorted(by_net)
        for net_from in nets:
            for net_to in nets:
                if net_to == net_from:
                    continue
                exit_pin = sorted(by_net[net_to], key=lambda p: str(p.get("number")))[0]
                for entry in sorted(by_net[net_from], key=lambda p: str(p.get("number"))):
                    step = {
                        "ref": ref,
                        "kind": kind,
                        "from_net": net_from,
                        "to_net": net_to,
                        "entry_pin": f"{ref}.{entry.get('number')}",
                        "entry_role": pin_role_of(entry.get("name")),
                        "exit_pin": f"{ref}.{exit_pin.get('number')}",
                        "exit_role": pin_role_of(exit_pin.get("name")),
                    }
                    transitions.setdefault(net_from, []).append(step)
    return transitions


def selector_matches(selector: Any, step: dict[str, Any]) -> bool:
    """Match one ``through`` selector against a path step (pin_role = entry pin)."""
    if not isinstance(selector, dict) or not selector:
        return False
    matched = False
    if "ref" in selector:
        matched = True
        if str(selector["ref"]) != step.get("ref"):
            return False
    if "kind" in selector:
        matched = True
        if str(selector["kind"]).lower() != step.get("kind"):
            return False
    if "role" in selector:
        matched = True
        if str(selector["role"]).lower() != step.get("kind"):
            return False
    if "pin_role" in selector:
        matched = True
        want = normalize_role(selector["pin_role"])
        if want is None or want != step.get("entry_role"):
            return False
    return matched


def path_contains_sequence(path: list[dict[str, Any]], selectors: list[Any]) -> bool:
    """True when ``selectors`` appear in order as a subsequence of ``path`` steps."""
    index = 0
    for step in path:
        if index < len(selectors) and selector_matches(selectors[index], step):
            index += 1
    return index == len(selectors)


def _as_identity(snapshot: dict[str, Any], expr: Any, block: dict[str, Any] | None) -> str | None:
    if isinstance(expr, str):
        if expr.startswith("sha256:"):
            return expr
        identity, _ = resolve_net_expr(snapshot, {"net": expr}, block=block)
        return identity
    identity, _ = resolve_net_expr(snapshot, expr, block=block)
    return identity


def find_path(
    snapshot: dict[str, Any],
    start: Any,
    end: Any,
    *,
    through: list[Any] | None = None,
    block: dict[str, Any] | None = None,
) -> list[dict[str, Any]] | None:
    """Find a simple path from ``start`` to ``end`` matching ``through`` exactly."""
    source = _as_identity(snapshot, start, block)
    target = _as_identity(snapshot, end, block)
    if source is None or target is None:
        return None
    transitions = build_transitions(snapshot, block)
    selectors = list(through or [])
    if not selectors:
        if source == target:
            return []

        def walk_any(net: str, used_refs: set[str], used_nets: set[str], path: list[dict[str, Any]]):
            for step in transitions.get(net, []):
                ref = step["ref"]
                if ref in used_refs:
                    continue
                nxt = step["to_net"]
                if nxt == target:
                    return path + [step]
                if nxt in used_nets:
                    continue
                found = walk_any(nxt, used_refs | {ref}, used_nets | {nxt}, path + [step])
                if found is not None:
                    return found
            return None

        return walk_any(source, set(), {source}, [])

    def walk_exact(net: str, index: int, used_refs: set[str], path: list[dict[str, Any]]):
        if index == len(selectors):
            return path if net == target else None
        selector = selectors[index]
        for step in transitions.get(net, []):
            ref = step["ref"]
            if ref in used_refs or not selector_matches(selector, step):
                continue
            found = walk_exact(step["to_net"], index + 1, used_refs | {ref}, path + [step])
            if found is not None:
                return found
        return None

    return walk_exact(source, 0, set(), [])


def enumerate_simple_paths(
    snapshot: dict[str, Any],
    start: Any,
    end: Any,
    *,
    block: dict[str, Any] | None = None,
    max_paths: int = 500,
) -> tuple[list[list[dict[str, Any]]], bool]:
    """Enumerate simple paths from ``start`` to ``end`` (components and nets simple)."""
    source = _as_identity(snapshot, start, block)
    target = _as_identity(snapshot, end, block)
    if source is None or target is None:
        return [], False
    transitions = build_transitions(snapshot, block)
    if source == target:
        return [[]], False
    paths: list[list[dict[str, Any]]] = []
    truncated = False

    def walk(net: str, used_refs: set[str], used_nets: set[str], path: list[dict[str, Any]]) -> None:
        nonlocal truncated
        if truncated:
            return
        for step in transitions.get(net, []):
            ref = step["ref"]
            if ref in used_refs:
                continue
            nxt = step["to_net"]
            if nxt == target:
                paths.append(path + [step])
                if len(paths) >= max_paths:
                    truncated = True
                    return
                continue
            if nxt in used_nets:
                continue
            walk(nxt, used_refs | {ref}, used_nets | {nxt}, path + [step])
            if truncated:
                return

    walk(source, set(), {source}, [])
    return paths, truncated
