"""Real library resolution for component targets (E2 / ``E_UNRESOLVABLE``).

Verified facts (docs/07 API-25):

- ``eda.lib_Device.search(key, libraryUuid?, ..., itemsOfPage, page)`` is a
  fuzzy search (beta).  It returns ``ILIB_DeviceSearchItem`` objects with
  ``name`` / ``uuid`` / ``libraryUuid`` / ``footprintName`` / ``symbolName``
  and ``otherProperty['Manufacturer Part']`` / ``['Supplier Part']``.
  Cold-start calls can throw ``DOCUMENT_NOT_READY``; we retry a few times.
- ``eda.lib_Device.searchByProperties({name: ...})`` returned unrelated fuzzy
  rows in our probes, so it is NOT used as an exact-existence oracle.  Exact
  existence is decided locally: an item matches when its ``name``,
  ``Manufacturer Part`` or ``Supplier Part`` equals the requested target
  (case-insensitive).
- When no exact match exists, candidates are the fuzzy results for the full
  target string; if that yields nothing, the first alphanumeric token (e.g.
  ``STM32H750VBT6`` from ``STM32H750VBT6-NOPE``) is searched as a fallback
  keyword so similar library parts can be proposed.

Preflight is called by the executor inside the write session *before* any
operation runs.  An unresolved target raises ``E_UNRESOLVABLE`` (exit 3,
``writes=0``, candidates in the error detail) so no write ever happens; a
library-query failure raises ``E_LIBRARY_UNAVAILABLE`` (exit 2, BLOCKED)
instead of pretending the part does not exist.
"""
from __future__ import annotations

import json
import time
from typing import Any

from .adapter import AdapterError
from .errors import (
    E_LIBRARY_UNAVAILABLE,
    E_UNRESOLVABLE,
    EXIT_BLOCKED,
    EXIT_INVALID_INPUT,
    EirError,
)

DEFAULT_LIBRARY_UUID = "0819f05c4eef4c71ace90d822a990e87"
_TARGET_OPS = ("ensure_component", "replace_component")

_RESOLVE_JS = r"""
const LIB_DEFAULT = __DEFAULT_LIB__;
const targets = __TARGETS__;
const sleep = (ms) => new Promise((r) => eda.sys_Timer.setTimeoutTimer('eir-lib-' + Math.random(), ms, r));
function slim(item) {
  if (!item || typeof item !== 'object') return null;
  const other = item.otherProperty || {};
  return {
    name: item.name || null,
    uuid: item.uuid || null,
    libraryUuid: item.libraryUuid || null,
    manufacturerPart: other['Manufacturer Part'] || null,
    supplierPart: other['Supplier Part'] || null,
    footprintName: item.footprintName || null,
    symbolName: item.symbolName || null
  };
}
function norm(value) { return String(value === undefined || value === null ? '' : value).trim().toLowerCase(); }
function isExact(item, name) {
  if (!item) return false;
  const n = norm(name);
  const other = item.otherProperty || {};
  return norm(item.name) === n || norm(other['Manufacturer Part']) === n || norm(other['Supplier Part']) === n;
}
async function searchRetry(key, lib) {
  let lastErr = null;
  for (let i = 0; i < 6; i++) {
    try {
      const res = await eda.lib_Device.search(String(key), lib || undefined, undefined, undefined, 12, 1);
      return { ok: true, items: Array.isArray(res) ? res : [] };
    } catch (e) {
      lastErr = e;
      const code = (e && (e.code || (e.detail && e.detail.code))) || null;
      if (String(code).indexOf('DOCUMENT_NOT_READY') >= 0) { await sleep(800); continue; }
      return { ok: false, error: { code: code, message: String(e && (e.message || e)).slice(0, 240) } };
    }
  }
  const code = (lastErr && (lastErr.code || (lastErr.detail && lastErr.detail.code))) || 'DOCUMENT_NOT_READY';
  return { ok: false, error: { code: code, message: 'library search not ready after retries' } };
}
async function getRetry(uuid, lib) {
  let lastErr = null;
  for (let i = 0; i < 5; i++) {
    try {
      const info = await eda.lib_Device.get(String(uuid), lib);
      return { ok: true, info: info || null };
    } catch (e) {
      lastErr = e;
      const code = (e && (e.code || (e.detail && e.detail.code))) || null;
      if (String(code).indexOf('DOCUMENT_NOT_READY') >= 0) { await sleep(800); continue; }
      return { ok: false, error: { code: code, message: String(e && (e.message || e)).slice(0, 240) } };
    }
  }
  const code = (lastErr && (lastErr.code || (lastErr.detail && lastErr.detail.code))) || 'DOCUMENT_NOT_READY';
  return { ok: false, error: { code: code, message: 'library get not ready after retries' } };
}
async function resolveOne(t) {
  const lib = t.libraryUuid || LIB_DEFAULT;
  const out = { target: t, libraryUuid: lib, resolved: null, match: null, candidates: [], fallbackKeyword: null, error: null };
  if (t.device) {
    const g = await getRetry(t.device, lib);
    if (!g.ok) { out.error = g.error; return out; }
    if (g.info) { out.resolved = true; out.match = slim(g.info); return out; }
    if (!t.name) { out.resolved = false; return out; }
  }
  const name = t.name || '';
  if (!name) { out.resolved = false; return out; }
  const first = await searchRetry(name, lib);
  if (!first.ok) { out.error = first.error; return out; }
  const exact = first.items.find((it) => isExact(it, name));
  if (exact) { out.resolved = true; out.match = slim(exact); return out; }
  const seen = {};
  function addCandidates(items) {
    for (const it of items || []) {
      const s = slim(it);
      if (!s || !s.name) continue;
      const key = String(s.name).toLowerCase();
      if (seen[key]) continue;
      seen[key] = true;
      out.candidates.push(s);
      if (out.candidates.length >= 5) break;
    }
  }
  addCandidates(first.items);
  if (out.candidates.length === 0) {
    const base = String(name).split(/[^A-Za-z0-9]+/).filter(Boolean)[0] || '';
    if (base && norm(base) !== norm(name)) {
      out.fallbackKeyword = base;
      const second = await searchRetry(base, lib);
      if (!second.ok) { out.error = second.error; return out; }
      addCandidates(second.items);
    }
  }
  out.resolved = false;
  return out;
}
const results = [];
for (const t of targets) { results.push(await resolveOne(t)); }
return { ok: true, results: results };
"""


def collect_library_targets(changeset: dict[str, Any], scope: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Unique library targets referenced by ``ensure_component`` / ``replace_component`` ops."""
    default_lib = (scope or {}).get("libraryUuid") or DEFAULT_LIBRARY_UUID
    seen: set[tuple[str, str]] = set()
    targets: list[dict[str, Any]] = []
    for op in changeset.get("operations") or []:
        if not isinstance(op, dict) or op.get("op") not in _TARGET_OPS:
            continue
        name = op.get("name")
        device = op.get("device")
        if not name and not device:
            continue
        library_uuid = str(op.get("libraryUuid") or default_lib)
        key = (str(device or "").lower() if device else str(name or "").lower(), library_uuid)
        if key in seen:
            continue
        seen.add(key)
        targets.append(
            {
                "op": op.get("op"),
                "seq": op.get("seq"),
                "ref": op.get("ref"),
                "name": name,
                "device": device,
                "libraryUuid": library_uuid,
            }
        )
    return targets


def resolve_targets(
    cli: Any,
    session_id: str,
    targets: list[dict[str, Any]],
    *,
    timeout_ms: int = 120_000,
) -> list[dict[str, Any]]:
    """Run the real library lookup for *targets* inside an open editor session."""
    if not targets:
        return []
    script = (
        _RESOLVE_JS.replace("__DEFAULT_LIB__", json.dumps(DEFAULT_LIBRARY_UUID))
        .replace("__TARGETS__", json.dumps(targets, ensure_ascii=True, separators=(",", ":")))
    )
    try:
        payload = cli.invoke(session_id, script, timeout_ms=timeout_ms)
    except AdapterError as exc:
        raise EirError(
            E_LIBRARY_UNAVAILABLE,
            f"library query failed: {exc}",
            exit_code=EXIT_BLOCKED,
            detail={"stage": "preflight", "writes": 0, "error": str(exc)[:300]},
        ) from exc
    if not isinstance(payload, dict) or not payload.get("ok") or not isinstance(payload.get("results"), list):
        raise EirError(
            E_LIBRARY_UNAVAILABLE,
            "library query returned an unexpected payload",
            exit_code=EXIT_BLOCKED,
            detail={"stage": "preflight", "writes": 0, "response": str(payload)[:300]},
        )
    return payload["results"]


def _target_label(result: dict[str, Any]) -> str:
    target = result.get("target") or {}
    return str(target.get("name") or target.get("device") or "?")


def preflight_changeset(
    cli: Any,
    session_id: str,
    changeset: dict[str, Any],
    scope: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve every library target before any write; raise on unresolved targets."""
    targets = collect_library_targets(changeset, scope)
    if not targets:
        return {"checked": [], "unresolved": []}
    results = resolve_targets(cli, session_id, targets)

    failed = [r for r in results if r.get("error") or r.get("resolved") is None]
    if failed:
        raise EirError(
            E_LIBRARY_UNAVAILABLE,
            "library query failed for target(s): " + ", ".join(_target_label(r) for r in failed),
            exit_code=EXIT_BLOCKED,
            detail={
                "stage": "preflight",
                "writes": 0,
                "errors": [
                    {"target": _target_label(r), "error": r.get("error")}
                    for r in failed
                ],
            },
        )

    unresolved = [r for r in results if r.get("resolved") is False]
    if unresolved:
        detail_targets = []
        candidates_map: dict[str, list[str]] = {}
        for r in unresolved:
            target = r.get("target") or {}
            label = _target_label(r)
            cands = [c for c in (r.get("candidates") or []) if isinstance(c, dict)]
            detail_targets.append(
                {
                    "op": target.get("op"),
                    "seq": target.get("seq"),
                    "ref": target.get("ref"),
                    "name": target.get("name"),
                    "device": target.get("device"),
                    "libraryUuid": r.get("libraryUuid"),
                    "candidates": cands,
                    "fallbackKeyword": r.get("fallbackKeyword"),
                }
            )
            candidates_map[label] = [str(c.get("name")) for c in cands if c.get("name")]
        labels = [_target_label(r) for r in unresolved]
        summary = "; ".join(
            f"{label} -> candidates={candidates_map.get(label) or []}" for label in labels
        )
        raise EirError(
            E_UNRESOLVABLE,
            f"component target(s) not found in library: {labels}; {summary}",
            exit_code=EXIT_INVALID_INPUT,
            detail={
                "stage": "preflight",
                "writes": 0,
                "targets": detail_targets,
                "candidates": candidates_map,
            },
        )
    return {"checked": results, "unresolved": []}


def query_targets(
    project: str,
    names: list[str],
    *,
    library_uuid: str | None = None,
    exe: str | None = None,
) -> list[dict[str, Any]]:
    """Open *project* headless (read-only) and resolve *names* against the real library."""
    from .adapter import LcedaCLI

    targets = [
        {"op": "query", "seq": index + 1, "ref": None, "name": name, "device": None, "libraryUuid": library_uuid or DEFAULT_LIBRARY_UUID}
        for index, name in enumerate(names)
    ]
    try:
        cli = LcedaCLI(exe)
    except AdapterError as exc:
        raise EirError(E_LIBRARY_UNAVAILABLE, str(exc), exit_code=EXIT_BLOCKED) from exc
    session_id = cli.open_project(project, headless=True)
    try:
        time.sleep(1.2)  # library list warm-up (DOCUMENT_NOT_READY retries still apply)
        return resolve_targets(cli, session_id, targets)
    finally:
        try:
            cli.close_session(session_id, destroy=True)
        except AdapterError:
            pass
        time.sleep(0.8)
