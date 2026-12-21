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

* any real provider id (``deepseek`` / ``glm`` / ``openai`` / ``anthropic`` /
  ``generic``) — call an OpenAI-compatible (or Anthropic Messages) endpoint and
  ask the model to emit a changeset/v1 JSON.  Credentials are read from the
  environment, never hard-coded (see :func:`_provider_config` for the exact
  variable names).  The returned document is still validated by ``eir`` before
  it can reach the executor.

Environment variables (provider-specific, all optional unless the endpoint
requires them):

    deepseek  : EIR_DEEPSEEK_API_KEY, EIR_DEEPSEEK_BASE_URL (default https://api.deepseek.com/v1)
    glm       : EIR_GLM_API_KEY,      EIR_GLM_BASE_URL      (default https://open.bigmodel.cn/api/paas/v4)
    openai    : EIR_OPENAI_API_KEY,   EIR_OPENAI_BASE_URL   (default https://api.openai.com/v1)
    anthropic : EIR_ANTHROPIC_API_KEY (default https://api.anthropic.com)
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

# OpenAI-compatible defaults per provider id.
_DEFAULT_BASE_URL = {
    "deepseek": "https://api.deepseek.com/v1",
    "glm": "https://open.bigmodel.cn/api/paas/v4",
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
}
# Default model ids per provider (recorded in changeset as provenance only).
_DEFAULT_MODEL = {
    "deepseek": "deepseek-chat",
    "glm": "glm-4.7-flash",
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
        "openai": "EIR_OPENAI_API_KEY",
        "anthropic": "EIR_ANTHROPIC_API_KEY",
    }.get(provider)
    base_env = {
        "deepseek": "EIR_DEEPSEEK_BASE_URL",
        "glm": "EIR_GLM_BASE_URL",
        "openai": "EIR_OPENAI_BASE_URL",
        "anthropic": "EIR_ANTHROPIC_BASE_URL",
    }.get(provider)
    return {
        "base_url": os.environ.get(base_env) or _DEFAULT_BASE_URL[provider],
        "api_key": os.environ.get(key_env),
        "model": _DEFAULT_MODEL[provider],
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


def _build_user_prompt(snapshot: dict[str, Any], request: str, diagnosis: dict[str, Any] | None, round_no: int) -> str:
    """Assemble the prompt sent to a real model for one planning round."""
    components = snapshot.get("components") or []
    nets = snapshot.get("nets") or []
    blocks = snapshot.get("blocks") or {}
    context = {
        "request": request,
        "round": round_no,
        "components": components,
        "nets": nets,
        "blocks": blocks,
        "baseline_hashes": snapshot.get("hashes"),
    }
    if diagnosis:
        context["diagnosis"] = diagnosis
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
        "Context JSON:\n"
        + json.dumps(context, ensure_ascii=False, indent=2)
    )


def _post_openai(base_url: str, api_key: str, model: str, system: str, user: str) -> str:
    """Minimal OpenAI-compatible chat call using only the stdlib (no third-party deps)."""
    import urllib.error
    import urllib.request

    url = base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0.2,
        "stream": False,
    }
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
        with urllib.request.urlopen(req, timeout=120) as resp:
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
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"unexpected response shape from {url}: {data!r}") from exc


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
        with urllib.request.urlopen(req, timeout=120) as resp:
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


def _plan_real(provider: str, snapshot: dict[str, Any], request: str, diagnosis: dict[str, Any] | None, round_no: int) -> dict[str, Any]:
    cfg = _provider_config(provider)
    system = (
        "You output a single changeset/v1 JSON object for an EDA agent. Be conservative and "
        "minimal: only touch what the request asks. Follow the schema exactly."
    )
    user = _build_user_prompt(snapshot, request, diagnosis, round_no)
    if provider == "anthropic":
        text = _post_anthropic(cfg["base_url"], cfg["api_key"], cfg["model"], system, user)
    else:
        text = _post_openai(cfg["base_url"], cfg["api_key"], cfg["model"], system, user)
    return _extract_json(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="command provider adapter for eir matrix")
    parser.add_argument("--provider", default=os.environ.get("EIR_LLM_PROVIDER", "builtin"),
                        help="builtin | deepseek | glm | openai | anthropic | generic")
    parser.add_argument("--model", help="override the default model id for the provider")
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
                doc = _plan_real(provider, snapshot, request, diagnosis, args.round)
                # Re-run the engine's own preconditions so an invalid model output
                # fails loudly here instead of reaching the executor silently.
                from . import changeset
                changeset.check_preconditions(doc, snapshot)
                doc.setdefault("round", args.round)
                doc.setdefault("changesetId", args.changeset_id)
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
