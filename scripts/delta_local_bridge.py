#!/usr/bin/env python3
"""Delta local bridge (V2.2): token-paired localhost helper for:
  1. "report -> canvas locate" buttons on read-only HTML reports
     (`open_page` -> highlight/select designator -> zoom_to_selected), and
  2. EasyEDA extension menu actions (audit / fix_preview / signoff / rules market).

Security model:
- Binds 127.0.0.1 only; random one-time 6-digit pairing code printed to the
  terminal (TTL, attempt limit, lockout); every API call needs a paired session.
- Browser sessions use HttpOnly + SameSite=Strict cookie + X-Delta-CSRF header +
  strict Origin check. Extension sessions use Authorization: Bearer + X-Delta-CSRF.
- Host header must be 127.0.0.1:<port> or localhost:<port> (DNS-rebinding guard).
- Reports served over the bridge get `/static/locate.js` injected; reports opened
  directly from disk keep working unchanged (no buttons).
- Zero data writes: only `eda_project open_page/get_status`, `eda_script`
  (select/highlight via sch_SelectControl.doCrossProbeSelect) and `eda_view
  zoom_to_selected` are used for locate. Menu actions only run the repo's
  read-only / preview / signoff scripts. No eda_order, no save_document, no modify.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BRIDGE = Path.home() / ".easyeda-gateway" / "bridge.mjs"
DEFAULT_PORT = 49810
DEFAULT_AUDIT = ROOT / ".eir_tmp" / "cloud-audit-latest"
DEFAULT_FIX = ROOT / ".eir_tmp" / "cloud-fix-preview"
DEFAULT_SIGNOFF = ROOT / ".eir_tmp" / "signoff-packs"
SERVICE = "delta-local-bridge"
VERSION = "1.0"
REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,23}$")
PAGE_RE = re.compile(r"^[^\x00-\x1f/\\]{1,64}$")
SESSION_COOKIE = "delta_session"
ALLOWED_ACTIONS = {"audit", "fix_preview", "signoff"}


class BridgeError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def validate_ref(ref: Any) -> str:
    if not isinstance(ref, str) or not REF_RE.fullmatch(ref.strip()):
        raise BridgeError(400, "invalid designator (allowed: letters/digits/_ . -, max 24 chars)")
    return ref.strip()


def validate_page(page: Any) -> str | None:
    if page is None or page == "":
        return None
    if not isinstance(page, str) or not PAGE_RE.fullmatch(page.strip()):
        raise BridgeError(400, "invalid page name")
    return page.strip()


class GatewayLocateOps:
    """View-only gateway operations for locate (no data writes)."""

    def __init__(self, bridge: Path = DEFAULT_BRIDGE, timeout: int = 120) -> None:
        self.bridge = Path(bridge)
        self.timeout = timeout
        self.calls: list[str] = []

    def _call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(tool)
        cmd = ["node", str(self.bridge), "call", tool, json.dumps(args, ensure_ascii=False)]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            raise BridgeError(504, f"gateway {tool} timed out") from exc
        if res.returncode != 0:
            raise BridgeError(502, f"gateway {tool} failed (exit {res.returncode}): {(res.stderr or res.stdout).strip()[:300]}")
        try:
            data = json.loads(res.stdout)
        except Exception as exc:  # noqa: BLE001
            raise BridgeError(502, f"gateway {tool} returned non-JSON") from exc
        if isinstance(data, dict) and data.get("status") == "error":
            raise BridgeError(502, f"gateway {tool} error: {data.get('error')}")
        return data if isinstance(data, dict) else {}

    def open_page(self, page: str) -> dict[str, Any]:
        return self._call("eda_project", {"action": "open_page", "page": page})

    def select_and_count(self, ref: str) -> dict[str, Any]:
        code = (
            f"const ok = eda.sch_SelectControl.doCrossProbeSelect([{json.dumps(ref)}], undefined, undefined, true, true);\n"
            "await new Promise(res => setTimeout(res, 250));\n"
            "let ids = [];\n"
            "try { ids = await eda.sch_SelectControl.getAllSelectedPrimitives_PrimitiveId(); } catch (e) {}\n"
            "return { ok: !!ok, selected: ids ? ids.length : 0 };\n"
        )
        data = self._call("eda_script", {"code": code, "intent": f"delta locate highlight {ref} (view only)"})
        if "selected" in data:
            return data
        inner = data.get("result")
        return inner if isinstance(inner, dict) else {"selected": 0}

    def zoom_to_selected(self) -> dict[str, Any]:
        return self._call("eda_view", {"action": "zoom_to_selected"})

    def get_status(self) -> dict[str, Any]:
        return self._call("eda_project", {"action": "get_status"})


class LocateService:
    """Report -> canvas locate: optional page switch, highlight/select, zoom."""

    def __init__(self, ops: Any, pages: list[str] | None = None, max_pages: int = 40) -> None:
        self.ops = ops
        self.pages = [p for p in (pages or []) if isinstance(p, str) and PAGE_RE.fullmatch(p.strip())]
        self.max_pages = max_pages

    def locate(self, ref: str, page: str | None = None) -> dict[str, Any]:
        ref = validate_ref(ref)
        page = validate_page(page)
        candidates: list[str | None] = []
        if page:
            candidates.append(page)
        for p in self.pages:
            if p not in candidates:
                candidates.append(p)
        if not candidates:
            candidates = [None]
        candidates = candidates[: self.max_pages]
        tried: list[dict[str, Any]] = []
        for p in candidates:
            if p is not None:
                self.ops.open_page(p)
            r = self.ops.select_and_count(ref) or {}
            try:
                selected = int(r.get("selected") or 0)
            except Exception:  # noqa: BLE001
                selected = 0
            tried.append({"page": p, "selected": selected})
            if selected > 0:
                zoom_info: dict[str, Any] = {"zoomed": False}
                try:
                    zoom_info = self.ops.zoom_to_selected() or {}
                except Exception as exc:  # noqa: BLE001 - selection already succeeded; report zoom failure
                    zoom_info = {"zoomed": False, "error": str(exc)}
                return {
                    "ok": True,
                    "found": True,
                    "ref": ref,
                    "page": p,
                    "selected": selected,
                    "highlighted": True,
                    "zoomed": bool(zoom_info.get("zoomed", True)),
                    "tried": tried,
                    "cloudWrites": 0,
                }
        return {
            "ok": False,
            "found": False,
            "ref": ref,
            "error": "component not found on the pages tried (page switch/highlight only; no data written)",
            "tried": tried,
            "cloudWrites": 0,
        }


class LocalActions:
    """Run repo read-only / preview / signoff scripts for extension menu actions."""

    def __init__(
        self,
        *,
        python_exe: str | None = None,
        runner: Callable[..., Any] | None = None,
        timeout: int = 600,
        root: Path = ROOT,
        bridge: Path = DEFAULT_BRIDGE,
        audit_dir: Path = DEFAULT_AUDIT,
        fix_dir: Path = DEFAULT_FIX,
        signoff_dir: Path = DEFAULT_SIGNOFF,
    ) -> None:
        self.python_exe = python_exe or sys.executable
        self.runner = runner or subprocess.run
        self.timeout = timeout
        self.root = root
        self.bridge = bridge
        self.audit_dir = audit_dir
        self.fix_dir = fix_dir
        self.signoff_dir = signoff_dir
        self.lock = threading.Lock()

    def command_for(self, name: str) -> list[str]:
        if name not in ALLOWED_ACTIONS:
            raise BridgeError(400, f"unknown action '{name}'")
        if name == "audit":
            return [
                self.python_exe,
                "scripts/cloud_readonly_audit.py",
                "--live",
                "--all-pages",
                "--out",
                str(self.audit_dir),
            ]
        if not (self.audit_dir / "audit_summary.json").is_file():
            raise BridgeError(409, "no audit result yet: run '一键只读体检' first")
        if name == "fix_preview":
            return [
                self.python_exe,
                "scripts/cloud_fix_preview.py",
                "--audit-dir",
                str(self.audit_dir),
                "--out",
                str(self.fix_dir),
                "--library-search",
                "3",
                "--max-queries",
                "15",
            ]
        return [
            self.python_exe,
            "scripts/signoff_pack.py",
            "--audit-dir",
            str(self.audit_dir),
            "--out-dir",
            str(self.signoff_dir),
            "--bridge",
            str(self.bridge),
        ]

    def _summarize(self, name: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        try:
            if name == "audit":
                summary = json.loads((self.audit_dir / "audit_summary.json").read_text(encoding="utf-8"))
                out = {
                    "projectName": summary.get("projectName"),
                    "scope": summary.get("scope"),
                    "pagesAudited": summary.get("pagesAudited"),
                    "schematicDocsAudited": summary.get("schematicDocsAudited"),
                    "components": summary.get("components"),
                    "nets": summary.get("nets"),
                    "cloudWrites": summary.get("cloudWrites"),
                    "desyncCandidates": summary.get("desyncCandidatesCount"),
                    "mpnValueCandidates": summary.get("mpnValueCandidatesCount"),
                    "missingProcurement": summary.get("missingProcurementCount"),
                }
            elif name == "fix_preview":
                preview = json.loads((self.fix_dir / "fix_preview.json").read_text(encoding="utf-8"))
                out = {"projectName": preview.get("projectName"), "counts": preview.get("counts")}
            elif name == "signoff":
                zips = sorted(self.signoff_dir.glob("signoff-*.zip"), key=lambda p: p.stat().st_mtime)
                if zips:
                    zip_path = zips[-1]
                    side = zip_path.with_name(zip_path.name + ".sha256")
                    sha = side.read_text(encoding="utf-8").split()[0] if side.is_file() else None
                    out = {"zipPath": str(zip_path), "zipSha256": sha}
        except Exception as exc:  # noqa: BLE001
            out = {"summaryError": str(exc)}
        return out

    def run(self, name: str) -> dict[str, Any]:
        if name not in ALLOWED_ACTIONS:
            raise BridgeError(400, f"unknown action '{name}'")
        with self.lock:
            cmd = self.command_for(name)
            started = time.time()
            try:
                proc = self.runner(
                    cmd,
                    cwd=str(self.root),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=self.timeout,
                )
                rc = int(getattr(proc, "returncode", 1))
                stdout = str(getattr(proc, "stdout", "") or "")
                stderr = str(getattr(proc, "stderr", "") or "")
            except subprocess.TimeoutExpired:
                rc, stdout, stderr = 124, "", f"action timed out after {self.timeout}s"
            except BridgeError:
                raise
            except Exception as exc:  # noqa: BLE001
                rc, stdout, stderr = 1, "", str(exc)
            duration_ms = int((time.time() - started) * 1000)
            ok = rc == 0
            result: dict[str, Any] = {}
            if ok:
                result = self._summarize(name)
            return {
                "ok": ok,
                "action": name,
                "exitCode": rc,
                "durationMs": duration_ms,
                "stdoutTail": stdout[-1500:],
                "stderrTail": stderr[-1500:],
                "result": result,
            }


class BridgeState:
    def __init__(
        self,
        *,
        audit_dir: Path = DEFAULT_AUDIT,
        fix_dir: Path = DEFAULT_FIX,
        signoff_dir: Path = DEFAULT_SIGNOFF,
        locate: LocateService | None = None,
        actions: LocalActions | None = None,
        pages: list[str] | None = None,
        pairing_ttl: int = 600,
        session_ttl: int = 3600,
        max_attempts: int = 5,
        market_path: Path = ROOT / "docs" / "rules-market.html",
    ) -> None:
        self.audit_dir = Path(audit_dir)
        self.fix_dir = Path(fix_dir)
        self.signoff_dir = Path(signoff_dir)
        self.market_path = Path(market_path)
        self.locate = locate or LocateService(GatewayLocateOps(), pages or _pages_from_audit(self.audit_dir))
        self.actions = actions or LocalActions(audit_dir=self.audit_dir, fix_dir=self.fix_dir, signoff_dir=self.signoff_dir)
        self.pairing_ttl = pairing_ttl
        self.session_ttl = session_ttl
        self.max_attempts = max_attempts
        self.port = 0
        self.origin = ""
        self._lock = threading.RLock()
        self.sessions: dict[str, dict[str, Any]] = {}
        self.tickets: dict[str, dict[str, Any]] = {}
        self.pairing_code: str | None = None
        self.code_created = 0.0
        self.attempts = 0
        self.locked = False
        self.issue_pairing_code()

    def issue_pairing_code(self) -> str:
        with self._lock:
            self.pairing_code = f"{secrets.randbelow(1_000_000):06d}"
            self.code_created = time.time()
            self.attempts = 0
            self.locked = False
            return self.pairing_code

    def _prune(self) -> None:
        now = time.time()
        for sid in [k for k, v in self.sessions.items() if now - v["created"] > self.session_ttl]:
            self.sessions.pop(sid, None)
        for t in [k for k, v in self.tickets.items() if v["exp"] < now or v["used"]]:
            self.tickets.pop(t, None)

    def pair(self, code: Any, client: str = "browser") -> dict[str, Any]:
        if client not in ("browser", "extension"):
            raise BridgeError(400, "client must be 'browser' or 'extension'")
        with self._lock:
            self._prune()
            if self.locked:
                raise BridgeError(423, "too many invalid attempts; restart the bridge")
            if self.pairing_code is None:
                raise BridgeError(409, "pairing code already used; restart the bridge to pair another client")
            if time.time() - self.code_created > self.pairing_ttl:
                raise BridgeError(410, "pairing code expired; restart the bridge")
            if not isinstance(code, str) or not secrets.compare_digest(code.strip(), self.pairing_code):
                self.attempts += 1
                if self.attempts >= self.max_attempts:
                    self.locked = True
                    raise BridgeError(423, f"invalid pairing code; locked after {self.max_attempts} attempts")
                raise BridgeError(401, f"invalid pairing code ({self.max_attempts - self.attempts} attempts left)")
            sid = secrets.token_urlsafe(24)
            csrf = secrets.token_urlsafe(16)
            self.sessions[sid] = {
                "csrf": csrf,
                "client": client,
                "auth": "cookie" if client == "browser" else "bearer",
                "created": time.time(),
            }
            self.pairing_code = None
            payload: dict[str, Any] = {"ok": True, "client": client, "csrf": csrf, "reportUrl": "/report"}
            if client == "extension":
                payload["token"] = sid
            else:
                payload["_cookie"] = sid
            return payload

    def new_session_cookie(self, client: str = "browser-ticket") -> tuple[str, str]:
        with self._lock:
            sid = secrets.token_urlsafe(24)
            csrf = secrets.token_urlsafe(16)
            self.sessions[sid] = {"csrf": csrf, "client": client, "auth": "cookie", "created": time.time()}
            return sid, csrf

    def auth(self, headers: Any) -> tuple[str, dict[str, Any]] | None:
        with self._lock:
            self._prune()
            auth_header = headers.get("Authorization") or ""
            sid = ""
            if auth_header.startswith("Bearer "):
                sid = auth_header[7:].strip()
            else:
                raw = headers.get("Cookie") or ""
                if raw:
                    jar = SimpleCookie()
                    try:
                        jar.load(raw)
                    except Exception:  # noqa: BLE001
                        jar = SimpleCookie()
                    if SESSION_COOKIE in jar:
                        sid = jar[SESSION_COOKIE].value
            sess = self.sessions.get(sid)
            if not sess:
                return None
            return sid, sess

    def new_ticket(self, kind: str, ttl: int = 120) -> str:
        with self._lock:
            token = secrets.token_urlsafe(18)
            self.tickets[token] = {"kind": kind, "exp": time.time() + ttl, "used": False}
            return token

    def consume_ticket(self, token: str, kind: str) -> bool:
        with self._lock:
            self._prune()
            rec = self.tickets.get(token)
            if not rec or rec["kind"] != kind or rec["used"] or rec["exp"] < time.time():
                return False
            rec["used"] = True
            self.tickets.pop(token, None)
            return True


def _pages_from_audit(audit_dir: Path) -> list[str]:
    try:
        data = json.loads((audit_dir / "audit_summary.json").read_text(encoding="utf-8"))
        doc_pages = data.get("docPages") or {}
        if isinstance(doc_pages, dict):
            return [str(k) for k in doc_pages.keys()]
    except Exception:  # noqa: BLE001
        pass
    return []


PAIR_PAGE_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Delta 本地桥配对</title>
<style>
body{margin:0;background:#0f172a;color:#f8fafc;font:15px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
main{max-width:460px;margin:12vh auto;padding:24px;background:#1e293b;border:1px solid #334155;border-radius:12px}
h1{font-size:20px;margin:0 0 8px} p{color:#94a3b8;font-size:13.5px} input{width:100%;box-sizing:border-box;padding:10px 12px;font-size:20px;letter-spacing:6px;text-align:center;border-radius:8px;border:1px solid #475569;background:#0f172a;color:#f8fafc}
button{margin-top:12px;width:100%;padding:10px;border-radius:8px;border:0;background:#0ea5e9;color:#082f49;font-weight:700;font-size:15px;cursor:pointer}
#msg{margin-top:10px;font-size:13px;min-height:20px;color:#fbbf24}
</style></head><body><main>
<h1>Delta 本地桥 · 配对</h1>
<p>请输入运行 <code>delta_local_bridge.py</code> 的终端里显示的 <strong>6 位配对码</strong>（一次性，默认 10 分钟内有效，最多 5 次尝试）。配对后仅本机 loopback 可访问。</p>
<input id="code" inputmode="numeric" maxlength="6" autocomplete="off" placeholder="000000"/>
<button id="go" type="button">配对并打开体检报告</button>
<p id="msg"></p>
</main><script src="/static/pair.js"></script></body></html>"""

PAIR_JS = """(function () {
  var btn = document.getElementById('go');
  var input = document.getElementById('code');
  var msg = document.getElementById('msg');
  async function submit() {
    msg.textContent = '';
    var code = (input.value || '').trim();
    if (!/^\\d{6}$/.test(code)) { msg.textContent = '请输入 6 位数字配对码'; return; }
    btn.disabled = true;
    try {
      var r = await fetch('/api/pair', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code: code, client: 'browser' }) });
      var d = await r.json();
      if (d.ok) { window.location.href = '/report'; return; }
      msg.textContent = d.error || '配对失败';
    } catch (e) { msg.textContent = '无法连接本地桥：' + e; }
    btn.disabled = false;
  }
  btn.addEventListener('click', submit);
  input.addEventListener('keydown', function (ev) { if (ev.key === 'Enter') submit(); });
  input.focus();
})();"""

LOCATE_JS = """(function () {
  var meta = document.querySelector('meta[name="delta-csrf"]');
  var csrf = meta ? meta.getAttribute('content') : '';
  var toastEl = null;
  function toast(text, ok) {
    if (!toastEl) {
      toastEl = document.createElement('div');
      toastEl.style.cssText = 'position:fixed;left:50%;bottom:22px;transform:translateX(-50%);padding:9px 14px;border-radius:8px;font-size:13px;z-index:9999;box-shadow:0 6px 20px rgba(0,0,0,.35);max-width:80vw';
      document.body.appendChild(toastEl);
    }
    toastEl.style.background = ok ? '#065f46' : '#7f1d1d';
    toastEl.style.color = '#f8fafc';
    toastEl.textContent = text;
    toastEl.style.display = 'block';
    clearTimeout(toastEl._t);
    toastEl._t = setTimeout(function () { toastEl.style.display = 'none'; }, 3200);
  }
  function makeBtn(label, ref, page) {
    var b = document.createElement('button');
    b.type = 'button'; b.className = 'delta-locate'; b.textContent = label;
    b.style.cssText = 'margin-left:6px;padding:1px 6px;font-size:11px;line-height:1.5;cursor:pointer;border-radius:4px;border:1px solid #38bdf8;background:#0c4a6e;color:#e0f2fe;white-space:nowrap';
    b.addEventListener('click', async function (ev) {
      ev.preventDefault(); ev.stopPropagation();
      var old = b.textContent; b.disabled = true; b.textContent = '定位中…';
      try {
        var r = await fetch('/api/locate', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Delta-CSRF': csrf }, body: JSON.stringify({ ref: ref, page: page || undefined }) });
        var d = await r.json();
        if (d.ok) { b.textContent = '已定位'; toast('已定位 ' + ref + (d.page ? ' @ ' + d.page : '') + '（高亮 + 缩放）', true); }
        else { b.textContent = old; toast('未找到 ' + ref + '：' + (d.error || '不在已扫描页面'), false); }
      } catch (e) { b.textContent = old; toast('定位失败：' + e, false); }
      setTimeout(function () { b.disabled = false; if (b.textContent === '已定位') b.textContent = old; }, 2200);
    });
    return b;
  }
  function addButtons() {
    document.querySelectorAll('tr[data-ref]').forEach(function (tr) {
      if (tr.querySelector('.delta-locate')) return;
      var ref = tr.getAttribute('data-ref'); var page = tr.getAttribute('data-page') || '';
      var cell = tr.querySelector('td'); if (!ref || !cell) return;
      cell.appendChild(makeBtn('在 EDA 中定位', ref, page));
    });
    document.querySelectorAll('tr[data-refs]').forEach(function (tr) {
      if (tr.querySelector('.delta-locate')) return;
      var refs = (tr.getAttribute('data-refs') || '').split(/\\s+/).filter(Boolean).slice(0, 6);
      var page = tr.getAttribute('data-page') || '';
      var cell = tr.querySelector('td'); if (!refs.length || !cell) return;
      refs.forEach(function (ref) { cell.appendChild(makeBtn('定位 ' + ref, ref, page)); });
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', addButtons); else addButtons();
})();"""


def _inject_locate(page_html: str, csrf: str) -> str:
    inject = (
        f'<meta name="delta-csrf" content="{html.escape(csrf, quote=True)}"/>\n'
        '<script src="/static/locate.js" defer></script>\n'
    )
    marker = "</body>"
    idx = page_html.lower().rfind(marker)
    if idx == -1:
        return page_html + "\n" + inject
    return page_html[:idx] + inject + page_html[idx:]


def make_handler(state: BridgeState):
    class Handler(BaseHTTPRequestHandler):
        server_version = "DeltaLocalBridge/1.0"
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:  # noqa: D401 - silence default noisy logs (no tokens in URLs)
            return

        # ---- helpers -------------------------------------------------
        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").strip().lower()
            return host in (f"127.0.0.1:{state.port}", f"localhost:{state.port}")

        def _send(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None, cookie: str | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: dict[str, Any], cookie: str | None = None) -> None:
            self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", cookie=cookie)

        def _html(self, status: int, text: str, cookie: str | None = None) -> None:
            self._send(
                status,
                text.encode("utf-8"),
                "text/html; charset=utf-8",
                extra={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; img-src 'self' data:"},
                cookie=cookie,
            )

        def _redirect(self, location: str) -> None:
            self._send(302, b"", "text/plain; charset=utf-8", extra={"Location": location})

        def _cookie_value(self, sid: str) -> str:
            return f"{SESSION_COOKIE}={sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age={state.session_ttl}"

        def _cookie_session(self) -> tuple[str, dict[str, Any]] | None:
            auth = state.auth(self.headers)
            if not auth:
                return None
            sid, sess = auth
            if sess.get("auth") != "cookie":
                return None
            return sid, sess

        def _require_post_auth(self) -> tuple[str, dict[str, Any]]:
            auth = state.auth(self.headers)
            if not auth:
                raise BridgeError(401, "pairing required")
            sid, sess = auth
            csrf = self.headers.get("X-Delta-CSRF") or ""
            if not csrf or not secrets.compare_digest(csrf, sess["csrf"]):
                raise BridgeError(403, "invalid or missing X-Delta-CSRF")
            if sess.get("auth") == "cookie":
                origin = (self.headers.get("Origin") or "").strip()
                if origin != state.origin:
                    raise BridgeError(403, "origin mismatch")
            return sid, sess

        def _read_json(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise BridgeError(400, "invalid Content-Length")
            if length < 0 or length > 65536:
                raise BridgeError(413, "request body too large")
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                raise BridgeError(400, f"invalid JSON body: {exc}") from exc
            if not isinstance(data, dict):
                raise BridgeError(400, "JSON body must be an object")
            return data

        def _serve_report(self, path: Path, kind: str, ticket: str | None, cookie_needed: bool, csrf_override: str | None = None) -> None:
            cookie = None
            csrf = csrf_override
            if ticket:
                if not state.consume_ticket(ticket, kind):
                    raise BridgeError(403, "invalid or expired ticket")
                sid, csrf = state.new_session_cookie(f"browser-ticket-{kind}")
                cookie = self._cookie_value(sid)
            elif cookie_needed:
                sess_info = self._cookie_session()
                if not sess_info:
                    self._redirect("/")
                    return
                csrf = sess_info[1]["csrf"]
            if not path.is_file():
                self._html(404, f"<!doctype html><meta charset='utf-8'><title>Delta</title><body style='font-family:sans-serif;padding:24px'><h2>尚未生成 {html.escape(kind)} 页面</h2><p>请先在扩展菜单或终端运行对应只读命令。</p><p><code>{html.escape(str(path))}</code></p></body>", cookie=cookie)
                return
            page = path.read_text(encoding="utf-8")
            if kind in ("report", "preview"):
                page = _inject_locate(page, csrf or "")
            self._html(200, page, cookie=cookie)

        # ---- GET -----------------------------------------------------
        def do_GET(self) -> None:  # noqa: N802
            try:
                if not self._host_ok():
                    raise BridgeError(403, "invalid Host header (loopback only)")
                parsed = urlparse(self.path)
                route = parsed.path
                query = parse_qs(parsed.query)
                if route in ("/health", "/api/health"):
                    self._json(200, {"ok": True, "service": SERVICE, "version": VERSION})
                    return
                if route == "/static/pair.js":
                    self._send(200, PAIR_JS.encode("utf-8"), "application/javascript; charset=utf-8")
                    return
                if route == "/static/locate.js":
                    self._send(200, LOCATE_JS.encode("utf-8"), "application/javascript; charset=utf-8")
                    return
                if route == "/":
                    if self._cookie_session():
                        self._redirect("/report")
                        return
                    self._html(200, PAIR_PAGE_HTML)
                    return
                if route == "/report":
                    ticket = (query.get("ticket") or [None])[0]
                    self._serve_report(state.audit_dir / "audit_report.html", "report", ticket, cookie_needed=True)
                    return
                if route == "/preview":
                    ticket = (query.get("ticket") or [None])[0]
                    self._serve_report(state.fix_dir / "fix_preview.html", "preview", ticket, cookie_needed=True)
                    return
                if route == "/market":
                    if not state.market_path.is_file():
                        raise BridgeError(404, "rules market page not generated yet")
                    self._html(200, state.market_path.read_text(encoding="utf-8"))
                    return
                raise BridgeError(404, "not found")
            except BridgeError as exc:
                self._json(exc.status, {"ok": False, "error": exc.message})
            except Exception as exc:  # noqa: BLE001
                self._json(500, {"ok": False, "error": f"internal error: {exc}"})

        # ---- POST ----------------------------------------------------
        def do_POST(self) -> None:  # noqa: N802
            try:
                if not self._host_ok():
                    raise BridgeError(403, "invalid Host header (loopback only)")
                route = urlparse(self.path).path
                body = self._read_json()
                if route == "/api/pair":
                    payload = state.pair(body.get("code"), str(body.get("client") or "browser"))
                    sid = payload.pop("_cookie", None)
                    self._json(200, payload, cookie=self._cookie_value(sid) if sid else None)
                    return
                if route == "/api/locate":
                    self._require_post_auth()
                    result = state.locate.locate(body.get("ref"), body.get("page"))
                    self._json(200 if result.get("ok") else 404, result)
                    return
                if route == "/api/action":
                    self._require_post_auth()
                    name = str(body.get("action") or "")
                    if name not in ALLOWED_ACTIONS:
                        raise BridgeError(400, "unknown action (allowed: audit, fix_preview, signoff)")
                    res = state.actions.run(name)
                    res["marketUrl"] = f"{state.origin}/market"
                    if res.get("ok"):
                        if name == "audit":
                            res["reportUrl"] = f"{state.origin}/report?ticket={state.new_ticket('report')}"
                        elif name == "fix_preview":
                            res["previewUrl"] = f"{state.origin}/preview?ticket={state.new_ticket('preview')}"
                    self._json(200, res)
                    return
                if route == "/api/shutdown":
                    self._require_post_auth()
                    self._json(200, {"ok": True, "message": "shutting down"})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                raise BridgeError(404, "not found")
            except BridgeError as exc:
                self._json(exc.status, {"ok": False, "error": exc.message})
            except Exception as exc:  # noqa: BLE001
                self._json(500, {"ok": False, "error": f"internal error: {exc}"})

    return Handler


def create_server(
    *,
    port: int = DEFAULT_PORT,
    state: BridgeState | None = None,
    audit_dir: Path = DEFAULT_AUDIT,
    fix_dir: Path = DEFAULT_FIX,
    signoff_dir: Path = DEFAULT_SIGNOFF,
    locate: LocateService | None = None,
    actions: LocalActions | None = None,
    pages: list[str] | None = None,
    pairing_ttl: int = 600,
    session_ttl: int = 3600,
    max_attempts: int = 5,
    market_path: Path | None = None,
) -> tuple[ThreadingHTTPServer, BridgeState]:
    if state is None:
        state = BridgeState(
            audit_dir=audit_dir,
            fix_dir=fix_dir,
            signoff_dir=signoff_dir,
            locate=locate,
            actions=actions,
            pages=pages,
            pairing_ttl=pairing_ttl,
            session_ttl=session_ttl,
            max_attempts=max_attempts,
            market_path=market_path or (ROOT / "docs" / "rules-market.html"),
        )
    handler = make_handler(state)
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    state.port = int(server.server_address[1])
    state.origin = f"http://127.0.0.1:{state.port}"
    return server, state


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    parser = argparse.ArgumentParser(description="Delta local bridge: report->canvas locate + extension menu actions (loopback only).")
    parser.add_argument("--audit-dir", type=Path, default=DEFAULT_AUDIT)
    parser.add_argument("--fix-dir", type=Path, default=DEFAULT_FIX)
    parser.add_argument("--signoff-dir", type=Path, default=DEFAULT_SIGNOFF)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="loopback port (default 49810, matching the extension)")
    parser.add_argument("--bridge", type=Path, default=DEFAULT_BRIDGE)
    parser.add_argument("--pairing-ttl", type=int, default=600)
    parser.add_argument("--max-attempts", type=int, default=5)
    parser.add_argument("--open", action="store_true", help="open the pairing page in the default browser")
    parser.add_argument("--no-actions", action="store_true", help="disable extension menu actions (locate only)")
    args = parser.parse_args(argv)
    pages = _pages_from_audit(args.audit_dir)
    locate = LocateService(GatewayLocateOps(args.bridge), pages)
    actions = None
    if not args.no_actions:
        actions = LocalActions(bridge=args.bridge, audit_dir=args.audit_dir, fix_dir=args.fix_dir, signoff_dir=args.signoff_dir)
    try:
        server, state = create_server(
            port=args.port,
            audit_dir=args.audit_dir,
            fix_dir=args.fix_dir,
            signoff_dir=args.signoff_dir,
            locate=locate,
            actions=actions,
            pages=pages,
            pairing_ttl=args.pairing_ttl,
            max_attempts=args.max_attempts,
        )
    except OSError as exc:
        print(f"DELTA-BRIDGE ERROR cannot bind 127.0.0.1:{args.port}: {exc}", file=sys.stderr)
        return 2
    print(f"DELTA-BRIDGE listening at {state.origin} (loopback only, pid={os.getpid()})")
    print(f"PAIRING CODE: {state.pairing_code}  (one-time, valid {args.pairing_ttl}s, max {args.max_attempts} attempts)")
    print(f"OPEN IN BROWSER: {state.origin}/")
    print(f"EXTENSION BASE URL: {state.origin}")
    if actions is None:
        print("ACTIONS: disabled (--no-actions); locate only")
    sys.stdout.flush()
    if args.open:
        try:
            webbrowser.open(state.origin + "/")
        except Exception:  # noqa: BLE001
            pass
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    print("DELTA-BRIDGE stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
