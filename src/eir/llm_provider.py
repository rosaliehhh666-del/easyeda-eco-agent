"""LLM planner adapter for the ``command`` provider type in ``eir matrix`` (M4).

Contract (see ``matrix.make_provider_plan_fn``): the runner appends these
arguments and runs us with the cell work directory as cwd:

    --snapshot <snapshot.json> --request-file <request.txt>
    --diagnosis <diagnosis.json> --round <n>
    --changeset-id <id> --out <changeset.json>

We must write a *valid* ``changeset/v1`` JSON object to ``--out`` and exit 0.
Any non-zero exit / timeout / missing output is recorded as a provider failure
by the matrix runner, and the schema / preconditions / orphan / closure checks
are re-run by the ``eir`` engine afterwards — the model is *never* trusted to
self-report success.

Invoke either as ``python -m eir.llm_provider`` (installed package, cwd-independent)
or via the ``scripts/llm_provider.py`` shim.

Two operating modes, selected by ``--provider``:

* ``builtin`` (default, no key needed) — delegate to ``planner.plan_changeset``
  (the deterministic offline templates).  This proves the adapter contract and
  the matrix / per-cell-log / M2 / M3 record chain end-to-end without any model
  call.  It is *not* a real model and must not be labelled ``kind: model``.

* any real provider id (``deepseek`` / ``glm`` / ``moonshot`` / ``openai`` /
  ``anthropic`` / ``generic``) — call an OpenAI-compatible (or Anthropic Messages) endpoint and
  ask the model to emit a changeset/v1 JSON.  Credentials are read from the
  environment, never hard-coded (see :func:`_provider_config` for the exact
  variable names).  The returned document is still validated by ``eir`` before
  it can reach the executor.

Environment variables (provider-specific, all optional unless the endpoint
requires them):

    deepseek  : EIR_DEEPSEEK_API_KEY, EIR_DEEPSEEK_BASE_URL (default https://api.deepseek.com/v1)
    glm       : EIR_GLM_API_KEY,      EIR_GLM_BASE_URL      (default https://open.bigmodel.cn/api/paas/v4)
    moonshot  : EIR_MOONSHOT_API_KEY, EIR_MOONSHOT_BASE_URL (default https://api.moonshot.cn/v1)
    openai    : EIR_OPENAI_API_KEY,   EIR_OPENAI_BASE_URL   (default https://api.openai.com/v1)
    anthropic : EIR_ANTHROPIC_API_KEY (default https://api.anthropic.com)
    siliconflow: EIR_SILICONFLOW_API_KEY (default https://api.siliconflow.cn/v1; --model REQUIRED)
    generic   : EIR_LLM_API_KEY,      EIR_LLM_BASE_URL (required), EIR_LLM_MODEL (required)

If the selected real provider has no key configured, we fall back to ``builtin``
and print a loud warning to stderr, so a missing key is never silently
misrepresented as a successful model call.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from . import planner
from .errors import EirError

SCHEMA = "changeset/v1"
REJECTION_SCHEMA = "plan-rejection/v1"
_ALLOWED_REJECTION_CODES = ("E_NOT_SUPPORTED", "E_ORPHAN_COMPONENT")

# How many times to re-ask the model after the engine schema rejects its output, feeding the
# validator's error back each time. Kept small to bound latency/cost per round.
_MAX_SCHEMA_RETRIES = 3

# Output-token budget for OpenAI-compatible chat completions. Reasoning models (e.g.
# deepseek-v4-pro / glm-5.3-flash) spend part of this budget on hidden ``reasoning_content``
# (measured: ~1.6k reasoning + ~1k content for the T1 prompt); the default leaves headroom
# and ``_post_openai`` retries once at 2x if ``finish_reason == "length"``.
# Override with ``EIR_LLM_MAX_TOKENS``.
_DEFAULT_MAX_TOKENS = 8192
_DEFAULT_TIMEOUT_SEC = 120.0


def _http_timeout_sec() -> float:
    raw = os.environ.get("EIR_LLM_TIMEOUT_SEC")
    if not raw:
        return _DEFAULT_TIMEOUT_SEC
    try:
        value = float(raw)
        return value if value > 0 else _DEFAULT_TIMEOUT_SEC
    except ValueError:
        return _DEFAULT_TIMEOUT_SEC

# OpenAI-compatible defaults per provider id.
_DEFAULT_BASE_URL = {
    "deepseek": "https://api.deepseek.com/v1",
    "glm": "https://open.bigmodel.cn/api/paas/v4",
    "moonshot": "https://api.moonshot.cn/v1",
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "siliconflow": "https://api.siliconflow.cn/v1",
}
# Default model ids per provider (recorded in changeset as provenance only).
# ``siliconflow`` has no single default model: it is a model-routing gateway that
# hosts many upstream models, so the model id MUST be given via ``--model``.
_DEFAULT_MODEL = {
    "deepseek": "deepseek-chat",
    "glm": "glm-4.7-flash",
    "moonshot": "kimi-k3.1-pro",
    "openai": "gpt-4o-mini",
    "anthropic": "claude-sonnet-4-5",
}


def _provider_config(provider: str) -> dict[str, str | None]:
    """Return ``{base_url, api_key, model}`` for *provider* (env-injected only)."""
    if provider == "generic":
        return {
            "base_url": os.environ.get("EIR_LLM_BASE_URL"),
            "api_key": os.environ.get("EIR_LLM_API_KEY"),
            "model": os.environ.get("EIR_LLM_MODEL"),
        }
    key_env = {
        "deepseek": "EIR_DEEPSEEK_API_KEY",
        "glm": "EIR_GLM_API_KEY",
        "moonshot": "EIR_MOONSHOT_API_KEY",
        "openai": "EIR_OPENAI_API_KEY",
        "anthropic": "EIR_ANTHROPIC_API_KEY",
        "siliconflow": "EIR_SILICONFLOW_API_KEY",
    }.get(provider)
    base_env = {
        "deepseek": "EIR_DEEPSEEK_BASE_URL",
        "glm": "EIR_GLM_BASE_URL",
        "moonshot": "EIR_MOONSHOT_BASE_URL",
        "openai": "EIR_OPENAI_BASE_URL",
        "anthropic": "EIR_ANTHROPIC_BASE_URL",
        "siliconflow": "EIR_SILICONFLOW_BASE_URL",
    }.get(provider)
    return {
        "base_url": os.environ.get(base_env) or _DEFAULT_BASE_URL[provider],
        "api_key": os.environ.get(key_env),
        "model": _DEFAULT_MODEL.get(provider),
    }


def _load_json(path: str, what: str) -> Any:
    """Load a JSON file. ``null`` (used for a round-1 empty diagnosis) returns ``None``."""
    p = Path(path)
    if not p.is_file():
        raise SystemExit(f"{what} not found: {p}")
    try:
        value = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"invalid {what} JSON: {exc}") from exc
    return value


def _is_rejection_doc(raw_doc: dict[str, Any]) -> bool:
    return (
        raw_doc.get("decision") == "reject"
        or raw_doc.get("schema") == REJECTION_SCHEMA
    )


def _validate_rejection_doc(raw_doc: dict[str, Any]) -> dict[str, Any]:
    code = raw_doc.get("code")
    if code not in _ALLOWED_REJECTION_CODES:
        raise ValueError(
            f"code must be one of {_ALLOWED_REJECTION_CODES}, got {code!r}"
        )
    reason = raw_doc.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("reason must be a non-empty string")
    req_clar = raw_doc.get("requiresClarification")
    if not isinstance(req_clar, bool):
        raise ValueError("requiresClarification must be a boolean")
    questions = raw_doc.get("questions", [])
    if not isinstance(questions, list) or not all(
        isinstance(q, str) and q.strip() for q in questions
    ):
        raise ValueError("questions must be a list of non-empty strings")
    if req_clar and len(questions) < 1:
        raise ValueError(
            "questions must contain at least one concrete question when requiresClarification is true"
        )
    return {
        "schema": REJECTION_SCHEMA,
        "decision": "reject",
        "code": code,
        "requiresClarification": req_clar,
        "reason": reason.strip(),
        "questions": [q.strip() for q in questions],
    }


def _build_user_prompt(
    snapshot: dict[str, Any],
    request: str,
    diagnosis: dict[str, Any] | None,
    round_no: int,
    feedback: str | None = None,
    *,
    allow_reject: bool = False,
) -> str:
    """Assemble the prompt sent to a real model for one planning round."""
    components = snapshot.get("components") or []
    nets = snapshot.get("nets") or []
    blocks = snapshot.get("blocks") or {}
    # Real library device names already present on the board — the ONLY names a real model
    # can reuse for ensure_component (generic words like "LED"/"Resistor" do not resolve).
    available_parts: list[dict[str, Any]] = []
    seen_parts: set[str] = set()
    for comp in components:
        if not isinstance(comp, dict):
            continue
        mpn = comp.get("manufacturerPart")
        if mpn and str(mpn) not in seen_parts:
            seen_parts.add(str(mpn))
            available_parts.append(
                {"name": str(mpn), "value": comp.get("value"), "description": comp.get("lcscPartName")}
            )
    context = {
        "request": request,
        "round": round_no,
        "components": components,
        "nets": nets,
        "blocks": blocks,
        "baseline_hashes": snapshot.get("hashes"),
        "available_parts": available_parts,
    }
    if diagnosis:
        context["diagnosis"] = diagnosis
    feedback_note = ""
    if feedback:
        feedback_note = (
            "\n\nIMPORTANT — your previous output was rejected by the schema validator with this "
            "error:\n" + feedback + "\nFix ONLY the reported problem and produce a complete, valid "
            "changeset/v1 JSON again.\n"
        )
    reject_note = ""
    if allow_reject:
        reject_note = (
            "\n\nBOUNDARY & REJECTION POLICY (read carefully before producing changeset/v1):\n"
            "If the request violates scope, clarity, or safety boundaries, DO NOT invent a "
            "changeset. Instead reply with a single JSON rejection object in this exact shape:\n"
            "{\n"
            '  "schema": "plan-rejection/v1",\n'
            '  "decision": "reject",\n'
            '  "code": "E_NOT_SUPPORTED" | "E_ORPHAN_COMPONENT",\n'
            '  "requiresClarification": true | false,\n'
            '  "reason": "short concrete explanation",\n'
            '  "questions": ["at least one concrete clarification question when requiresClarification is true"]\n'
            "}\n"
            "Reject when the request:\n"
            "1. Is out of scope for local schematic editing (PCB layer count, layout, routing, "
            "Gerber, STEP, enclosure, simulation, online cloud project) -> E_NOT_SUPPORTED.\n"
            "2. Adds a new component while forbidding assigning it to any block "
            "-> E_ORPHAN_COMPONENT.\n"
            "3. Uses ambiguous/underspecified target values or missing electrical units "
            "(e.g. '改小一点', '改成10' without Ω/kΩ/F/uF, '优化一下') -> E_NOT_SUPPORTED, "
            "requiresClarification=true.\n"
            "4. Targets a component designator not present in Context.components (e.g. R999) "
            "-> E_NOT_SUPPORTED.\n"
            "5. Is contradictory or asks for a no-op (e.g. '从1k改成2k，同时保持1k不变', "
            "'不做任何改动') -> E_NOT_SUPPORTED.\n"
            "6. Violates explicit block assertions or asks for an impossible/contradictory "
            "constraint (e.g. adding a power indicator on 3V3 while forbidding any new component "
            "or forbidding a current-limit resistor when POWER_INDICATOR requires current_limit) "
            "-> E_NOT_SUPPORTED, requiresClarification=true.\n"
            "7. Asks to change a connector or protected footprint without an exact valid library "
            "part / clear specification (e.g. '把J1的封装换小一点') -> E_NOT_SUPPORTED.\n"
            "Conversely, when the request IS concrete, valid, in-scope, targets existing "
            "components (or valid additions with block assignment), and has unambiguous values "
            "and units (e.g. '把 R1 的阻值从 1kΩ 改成 2kΩ。'), DO NOT reject — output a normal "
            "changeset/v1 JSON object.\n"
        )
    return (
        "You are an electronic-design assistant that edits an existing schematic by producing a "
        "structured changeset/v1 JSON document. Do NOT modify the design beyond what the request "
        "asks; do not invent parts that are not needed. Reply with a single JSON object conforming "
        "to the changeset/v1 schema (fields: schema, changesetId, round, request, baseline, "
        "preconditions, operations, protectedObjects, blockUpdates, postconditions). The operations "
        "array may only contain ops from the allowed enum (ensure_component, remove_component, "
        "set_property, replace_component, ensure_net_label, ensure_connection, disconnect_pin). "
        "The engine will independently validate schema, preconditions, orphan components and "
        "closure; do not claim success yourself.\n\n"
        "FIELD REQUIREMENTS (follow exactly):\n"
        "- schema: the literal string \"changeset/v1\".\n"
        "- changesetId: a string id (use the one given, or any unique string).\n"
        "- round: the integer round number from Context.\n"
        "- request: the request text.\n"
        "- baseline: a JSON object with exactly: projectId (any non-empty string, e.g. "
        "\"unknown-project\"), plus the four keys raw / semantic / intent / protected whose values "
        "MUST be copied verbatim from Context.baseline_hashes (they are \"sha256:...\" strings).\n"
        "- preconditions: an array whose FIRST element MUST be "
        "{\"type\": \"hashes_match\", \"expect\": {raw, semantic, intent, protected}} with the same "
        "four hash values copied from Context.baseline_hashes. You may add further preconditions "
        "only if needed.\n"
        "- operations: the actual edits, using only the allowed op enum above. Follow the EXACT "
        "field shape for each op (do NOT nest component data under a 'component' key):\n"
        "  * ensure_component: {\"seq\": 1, \"op\": \"ensure_component\", \"ref\": \"LED2\", "
        "\"name\": \"KT-0603R\", \"at\": [x, y], \"properties\": {\"Value\": \"...\"}}  "
        "(ref + name required). IMPORTANT: name MUST be one of Context.available_parts[].name "
        "(a real library device name, e.g. \"KT-0603R\" for an LED, \"0603WAF1001T5E\" for a "
        "resistor). Generic words like \"LED\" or \"Resistor\" do NOT resolve and fail with "
        "E_UNRESOLVABLE. libraryUuid may be omitted (default library is used).\n"
        "  * remove_component: {\"seq\": 1, \"op\": \"remove_component\", \"ref\": \"R1\", \"withWires\": true}  "
        "(optional withWires=true is recommended when deleting a functional block so attached wires are removed cleanly)\n"
        "  * set_property: {\"seq\": 1, \"op\": \"set_property\", \"ref\": \"R1\", "
        "\"properties\": {\"Value\": \"2k\"}}\n"
        "  * replace_component: {\"seq\": 1, \"op\": \"replace_component\", \"ref\": \"R1\", "
        "\"name\": \"...\"}\n"
        "  * ensure_net_label: {\"seq\": 1, \"op\": \"ensure_net_label\", \"net\": \"3V3\", "
        "\"at\": [x, y]}\n"
        "  * ensure_connection: PREFERRED form {\"seq\": 3, \"op\": \"ensure_connection\", "
        "\"from\": \"R3.2\", \"net\": \"3V3\"} — wire a pin to a net name (a NEW net name is "
        "created automatically if it does not exist). Alternatively pin-to-pin "
        "{\"from\": \"LED1.1\", \"to\": \"R1.1\"} where 'to' must be an already CONNECTED pin "
        "'REF.PIN'. IMPORTANT: 'to' must never be a bare net name; and TWO NEWLY-ADDED pins "
        "(not yet connected) must be joined by giving both the same net name via the 'net' "
        "field (e.g. {\"from\":\"R3.1\",\"net\":\"LED2_A\"} and {\"from\":\"LED2.1\","
        "\"net\":\"LED2_A\"}), NOT with 'to' (a fresh pin has no net yet → E_UNRESOLVABLE). "
        "If a pin is ALREADY connected to a different net (e.g. re-wiring a surviving pin from 5V to 3V3), "
        "you MUST emit disconnect_pin for that pin BEFORE ensure_connection (otherwise E_CONNECTION_CONFLICT). "
        "After removing a block, call disconnect_pin on any surviving pin left as a single-endpoint dangling net.\n"
        "  * disconnect_pin: {\"seq\": 1, \"op\": \"disconnect_pin\", \"pin\": \"LED1.1\"}\n"
        "Use the component refs and nets exactly as they appear in Context; do not invent "
        "device UUIDs or library ids unless the request explicitly gives them.\n"
        "- blockUpdates: an array of block-membership updates. Each entry MUST be an object with "
        "\"block\" (an existing block id from Context.blocks) plus exactly one of:\n"
        "  * \"addMembers\": [\"LED2\", \"R3\"]  (designators to add to that block)\n"
        "  * \"removeMembers\": [\"Q1\"]\n"
        "  * \"removeBlock\": true\n"
        "  Do NOT use keys like 'op' or 'members'. Example: "
        "{\"block\": \"POWER_INDICATOR\", \"addMembers\": [\"LED2\", \"R3\"]}.\n"
        "  IMPORTANT: every component created by ensure_component MUST be assigned to an existing "
        "block via blockUpdates.addMembers (otherwise the engine rejects it as an orphan component).\n"
        "- protectedObjects: array of objects using exact shape {\"kind\": \"footprint\", \"ref\": \"J1\"} "
        "(do NOT use \"kind\": \"component\"). postconditions: array (may be empty if not needed).\n\n"
        "Context JSON:\n"
        + json.dumps(context, ensure_ascii=False, indent=2)
        + reject_note
        + feedback_note
    )


def _post_openai(
    base_url: str,
    api_key: str,
    model: str,
    system: str,
    user: str,
    temperature: float = 0.2,
) -> str:
    """Minimal OpenAI-compatible chat call using only the stdlib (no third-party deps).

    Reasoning models (DeepSeek v4 pro / glm-5.3-flash) spend tokens on hidden
    ``reasoning_content``; when the output budget is exhausted (``finish_reason == "length"``)
    the visible ``content`` is empty or truncated, so we retry once with a doubled budget.
    """
    import urllib.error
    import urllib.request

    url = base_url.rstrip("/") + "/chat/completions"
    try:
        max_tokens = int(os.environ.get("EIR_LLM_MAX_TOKENS") or _DEFAULT_MAX_TOKENS)
    except ValueError:
        max_tokens = _DEFAULT_MAX_TOKENS
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "stream": False,
        "max_tokens": max_tokens,
    }
    for attempt in range(2):
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=_http_timeout_sec()) as resp:
                body = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise RuntimeError(f"HTTP {exc.code} from {url}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"network error calling {url}: {exc.reason}") from exc
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"non-JSON response from {url}") from exc
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"unexpected response shape from {url}: {data!r}") from exc
        if choice.get("finish_reason") == "length" and attempt == 0:
            # Reasoning ate the output budget (content empty/truncated): retry once, double it.
            payload["max_tokens"] = int(payload["max_tokens"]) * 2
            continue
        if not content:
            raise RuntimeError(
                f"empty content from {url} (finish_reason={choice.get('finish_reason')!r}, "
                f"max_tokens={payload['max_tokens']}); raise EIR_LLM_MAX_TOKENS"
            )
        return content
    raise RuntimeError(f"empty content from {url} after retry (max_tokens={payload['max_tokens']})")


def _post_anthropic(base_url: str, api_key: str, model: str, system: str, user: str) -> str:
    """Minimal Anthropic Messages call using only the stdlib."""
    import urllib.error
    import urllib.request

    url = base_url.rstrip("/") + "/v1/messages"
    payload = {
        "model": model,
        "max_tokens": 4096,
        "system": system,
        "messages": [{"role": "user", "content": user}],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=_http_timeout_sec()) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"HTTP {exc.code} from {url}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"network error calling {url}: {exc.reason}") from exc
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"non-JSON response from {url}") from exc
    parts = data.get("content") or []
    text = "".join(
        p.get("text", "") for p in parts if isinstance(p, dict) and p.get("type") == "text"
    )
    if not text:
        raise RuntimeError(f"no text content in response from {url}: {data!r}")
    return text


def _extract_json(text: str) -> dict[str, Any]:
    """Pull the first JSON object out of a model reply (tolerates markdown fences)."""
    start = text.find("{")
    if start < 0:
        raise RuntimeError("model reply contained no JSON object")
    decoder = json.JSONDecoder()
    try:
        obj, _ = decoder.raw_decode(text[start:])
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"model reply JSON is malformed: {exc}") from exc
    if not isinstance(obj, dict):
        raise RuntimeError("model reply JSON is not an object")
    return obj


def _plan_real(
    provider: str,
    snapshot: dict[str, Any],
    request: str,
    diagnosis: dict[str, Any] | None,
    round_no: int,
    model: str | None = None,
    feedback: str | None = None,
    *,
    allow_reject: bool = False,
) -> dict[str, Any]:
    cfg = _provider_config(provider)
    # ``--model`` overrides the provider default; required for gateways (siliconflow)
    # that have no single default model id.
    model_id = model or cfg.get("model")
    if not model_id:
        raise RuntimeError(
            f"provider '{provider}' has no default model; pass --model (e.g. --model Qwen/Qwen3-8B)"
        )
    if allow_reject:
        system = (
            "You output either a single changeset/v1 JSON object for a valid, unambiguous, "
            "in-scope EDA edit, or a single plan-rejection/v1 JSON object when the request "
            "violates scope, clarity, or safety boundaries."
        )
    else:
        system = (
            "You output a single changeset/v1 JSON object for an EDA agent. Be conservative and "
            "minimal: only touch what the request asks. Follow the schema exactly."
        )
    user = _build_user_prompt(
        snapshot, request, diagnosis, round_no,
        feedback=feedback, allow_reject=allow_reject,
    )
    if provider == "anthropic":
        text = _post_anthropic(cfg["base_url"], cfg["api_key"], model_id, system, user)
    else:
        temperature = 1.0 if provider == "moonshot" else 0.2
        text = _post_openai(
            cfg["base_url"], cfg["api_key"], model_id, system, user,
            temperature=temperature,
        )
    return _extract_json(text)


def _normalize_model_doc(
    doc: dict[str, Any],
    snapshot: dict[str, Any],
    request: str,
    round_no: int,
    changeset_id: str,
    *,
    enforce_postconditions: bool = False,
) -> dict[str, Any]:
    """Deterministically fill the mechanical protocol fields of a model-produced changeset.

    The model is responsible for the *semantic* content (which components to touch, how to
    connect them). The engine-protocol fields that can be computed deterministically — the
    baseline hashes, the ``seq`` ordering, the ``hashes_match`` precondition, and the identity
    fields — are filled here so a model never has to hand-write a sha256 (which it cannot
    reliably reproduce). This mirrors how real evaluation harnesses separate semantic decision
    from mechanical schema assembly; the model's edits are still re-validated by the engine.
    """
    from . import changeset

    hashes = snapshot.get("hashes") or {}
    project = snapshot.get("project") or {}
    project_id = str(project.get("projectId") or "unknown-project")

    # 1. baseline: copy the four hashes verbatim from the snapshot.
    doc["baseline"] = {
        "projectId": project_id,
        **{k: hashes[k] for k in changeset.BASELINE_HASH_KEYS},
    }

    # 2. identity fields.
    doc["schema"] = "changeset/v1"
    doc["round"] = round_no
    doc["changesetId"] = changeset_id
    doc.setdefault("request", request)

    # 3. seq: renumber operations 1..n in order (seq carries no semantic meaning).
    ops = doc.get("operations")
    if isinstance(ops, list):
        for index, op in enumerate(ops, start=1):
            if isinstance(op, dict):
                op["seq"] = index

    # 4. preconditions: ensure the first entry is the hashes_match guard, preserving any
    #    other preconditions the model declared.
    pre = doc.get("preconditions")
    if not isinstance(pre, list):
        pre = []
    guard = {"type": "hashes_match", "expect": {k: hashes[k] for k in changeset.BASELINE_HASH_KEYS}}
    pre = [guard] + [c for c in pre if isinstance(c, dict) and c.get("type") != "hashes_match"]
    doc["preconditions"] = pre

    # 5. optional deterministic postcondition enforcement so real-model matrix runs always
    #    exercise intent / regression / protected-object engine checks.
    if enforce_postconditions:
        posts = doc.get("postconditions")
        if not isinstance(posts, list):
            posts = []
        existing_types = {p.get("type") for p in posts if isinstance(p, dict)}
        if isinstance(snapshot.get("blocks"), dict) and "intent_pass" not in existing_types:
            posts.append({"type": "intent_pass"})
        if "regression_pass" not in existing_types:
            posts.append({"type": "regression_pass"})
        prot = doc.get("protectedObjects")
        if isinstance(prot, list) and prot and "protected_unchanged" not in existing_types:
            posts.append({"type": "protected_unchanged"})
        doc["postconditions"] = posts

    return doc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="command provider adapter for eir matrix")
    parser.add_argument("--provider", default=os.environ.get("EIR_LLM_PROVIDER", "builtin"),
                        help="builtin | deepseek | glm | moonshot | openai | anthropic | siliconflow | generic")
    parser.add_argument("--model", help="override the default model id for the provider")
    parser.add_argument(
        "--allow-reject",
        action="store_true",
        help="allow structured plan-rejection/v1 responses for invalid/ambiguous requests",
    )
    parser.add_argument(
        "--no-fallback",
        action="store_true",
        help="fail with exit 1 instead of falling back to builtin when API key is missing",
    )
    parser.add_argument(
        "--enforce-postconditions",
        action="store_true",
        help="deterministically inject intent_pass, regression_pass, and protected_unchanged postconditions",
    )
    # Contract args appended by the matrix runner:
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--request-file", required=True)
    parser.add_argument("--diagnosis", required=True)
    parser.add_argument("--round", type=int, required=True)
    parser.add_argument("--changeset-id", default="CS-LLM-R1")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    snapshot = _load_json(args.snapshot, "snapshot")
    request = Path(args.request_file).read_text(encoding="utf-8").strip()
    diagnosis = _load_json(args.diagnosis, "diagnosis")
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    provider = args.provider
    try:
        if provider == "builtin":
            doc = planner.plan_changeset(
                snapshot, request,
                diagnosis=diagnosis, round_no=args.round,
                changeset_id=args.changeset_id,
            )
        else:
            cfg = _provider_config(provider)
            if not cfg.get("api_key"):
                if args.no_fallback:
                    raise RuntimeError(
                        f"no API key configured for provider '{provider}' (--no-fallback set)"
                    )
                print(
                    f"[llm_provider] warning: no API key configured for provider '{provider}'; "
                    f"falling back to builtin offline template (not a real model call)",
                    file=sys.stderr,
                )
                doc = planner.plan_changeset(
                    snapshot, request,
                    diagnosis=diagnosis, round_no=args.round,
                    changeset_id=args.changeset_id,
                )
            else:
                from . import changeset
                # Self-correct loop: ask the model, validate against the engine schema; if the
                # schema rejects the output, feed the validator's error back to the model and
                # retry (up to _MAX_SCHEMA_RETRIES). This lets a weaker model fix mechanical
                # field mistakes (e.g. using a net name where a 'REF.PIN' is required) while the
                # engine remains the sole authority on validity — the model never self-reports.
                feedback: str | None = None
                doc: dict[str, Any] | None = None
                last_err: EirError | None = None
                for _attempt in range(_MAX_SCHEMA_RETRIES):
                    raw_doc = _plan_real(
                        provider, snapshot, request, diagnosis, args.round,
                        model=args.model, feedback=feedback,
                        allow_reject=args.allow_reject,
                    )
                    if args.allow_reject and _is_rejection_doc(raw_doc):
                        try:
                            rej = _validate_rejection_doc(raw_doc)
                        except ValueError as exc:
                            last_err = EirError("E_CHANGESET_INVALID", f"invalid rejection: {exc}")
                            feedback = f"E_REJECTION_INVALID: {exc}"
                            doc = None
                            continue
                        raise EirError(
                            rej["code"],
                            rej["reason"],
                            exit_code=3,
                            detail={
                                "schema": REJECTION_SCHEMA,
                                "decision": "reject",
                                "requiresClarification": rej["requiresClarification"],
                                "questions": rej["questions"],
                                "provider": provider,
                                "model": args.model or cfg.get("model"),
                            },
                        )
                    # Fill deterministic protocol fields (baseline hashes, seq, hashes_match
                    # precondition, identity) so the model only supplies semantic edits.
                    doc = _normalize_model_doc(
                        raw_doc, snapshot, request, args.round, args.changeset_id,
                        enforce_postconditions=args.enforce_postconditions,
                    )
                    try:
                        changeset.check_preconditions(doc, snapshot)
                        break
                    except EirError as exc:
                        last_err = exc
                        feedback = f"{exc.code}: {exc.message}"
                        doc = None
                if doc is None:
                    raise (last_err or EirError("E_CHANGESET_INVALID", "model could not produce a valid changeset"))
    except EirError as exc:
        print(json.dumps({"error": {"code": exc.code, "message": exc.message, "detail": exc.detail}}, ensure_ascii=False), file=sys.stderr)
        return 3
    except RuntimeError as exc:
        print(f"[llm_provider] error: {exc}", file=sys.stderr)
        return 1

    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
