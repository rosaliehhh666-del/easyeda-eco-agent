import http.client
import importlib.util
import json
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "delta_local_bridge.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("delta_local_bridge", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeLocateOps:
    def __init__(self, pages):
        self.calls = []
        self.pages = pages
        self.active = None

    def open_page(self, page):
        self.calls.append(("open_page", page))
        self.active = page
        return {"ok": True}

    def select_and_count(self, ref):
        self.calls.append(("select", ref))
        return {"ok": True, "selected": 1 if ref in self.pages.get(self.active, set()) else 0}

    def zoom_to_selected(self):
        self.calls.append(("zoom_to_selected",))
        return {"ok": True, "zoomed": True}

    def get_status(self):
        return {"project": {"name": "Mock/BMS"}}


class FakeActions:
    def __init__(self):
        self.calls = []

    def run(self, name):
        self.calls.append(name)
        if name == "audit":
            return {"ok": True, "action": "audit", "exitCode": 0, "durationMs": 3, "stdoutTail": "ok", "stderrTail": "", "result": {"projectName": "Mock/BMS", "components": 1}}
        if name == "fix_preview":
            return {"ok": True, "action": "fix_preview", "exitCode": 0, "durationMs": 3, "stdoutTail": "ok", "stderrTail": "", "result": {"counts": {"totalItems": 1}}}
        return {"ok": True, "action": name, "exitCode": 0, "durationMs": 3, "stdoutTail": "ok", "stderrTail": "", "result": {"zipPath": "x.zip", "zipSha256": "ABC"}}

    def command_for(self, name):  # used by /api/action only via run(); kept for parity
        return [name]


class BridgeHarness:
    def __init__(self, **state_kwargs):
        self.mod = _load_mod()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        audit = self.root / "audit"
        fix = self.root / "fix"
        signoff = self.root / "signoff"
        audit.mkdir()
        fix.mkdir()
        signoff.mkdir()
        (audit / "audit_report.html").write_text(
            '<!doctype html><html><body><table><tr data-ref="C8" data-page="BMS"><td>C8</td></tr></table></body></html>',
            encoding="utf-8",
        )
        (fix / "fix_preview.html").write_text(
            '<!doctype html><html><body><table><tr data-ref="C8" data-page="BMS"><td>C8</td></tr></table></body></html>',
            encoding="utf-8",
        )
        market = self.root / "market.html"
        market.write_text("<html><body>Delta market</body></html>", encoding="utf-8")
        self.ops = FakeLocateOps({"P1": set(), "BMS": {"C8", "C9"}})
        self.actions = FakeActions()
        self.locate = self.mod.LocateService(self.ops, pages=["P1", "BMS"])
        self.server, self.state = self.mod.create_server(
            port=0,
            audit_dir=audit,
            fix_dir=fix,
            signoff_dir=signoff,
            locate=self.locate,
            actions=self.actions,
            pages=["P1", "BMS"],
            pairing_ttl=600,
            max_attempts=3,
            market_path=market,
            **state_kwargs,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    @property
    def port(self):
        return self.state.port

    @property
    def origin(self):
        return self.state.origin

    def request(self, method, path, body=None, headers=None, cookie=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        if cookie:
            hdrs["Cookie"] = cookie
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        out_headers = {k.lower(): v for k, v in resp.getheaders()}
        status = resp.status
        conn.close()
        return status, out_headers, raw

    def pair_browser(self):
        status, headers, raw = self.request("POST", "/api/pair", {"code": self.state.pairing_code, "client": "browser"})
        assert status == 200, raw
        data = json.loads(raw)
        cookie = headers["set-cookie"].split(";")[0]
        return data, cookie

    def pair_extension(self):
        status, headers, raw = self.request("POST", "/api/pair", {"code": self.state.pairing_code, "client": "extension"})
        assert status == 200, raw
        data = json.loads(raw)
        return data

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()


class DeltaLocalBridgeTest(unittest.TestCase):
    def setUp(self):
        self.h = BridgeHarness()

    def tearDown(self):
        self.h.close()

    def test_health_host_guard_and_unpaired_report_redirect(self):
        status, _, raw = self.h.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["ok"])
        # DNS-rebinding guard: wrong Host header rejected
        conn = http.client.HTTPConnection("127.0.0.1", self.h.port, timeout=10)
        conn.putrequest("GET", "/health", skip_host=True)
        conn.putheader("Host", "evil.example")
        conn.endheaders()
        resp = conn.getresponse()
        resp.read()
        self.assertEqual(resp.status, 403)
        conn.close()
        # unpaired report access redirects to pairing page
        status, headers, _ = self.h.request("GET", "/report")
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("location"), "/")
        # pairing page is served and CSP-restricted, script external
        status, headers, raw = self.h.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Delta", raw)
        self.assertIn("script-src 'self'", headers.get("content-security-policy", ""))

    def test_browser_pairing_cookies_csrf_origin_and_report_injection(self):
        status, _, raw = self.h.request("POST", "/api/pair", {"code": "000000" if self.h.state.pairing_code != "000000" else "111111", "client": "browser"})
        self.assertEqual(status, 401)
        self.assertIn("attempts left", json.loads(raw)["error"])
        data, cookie = self.h.pair_browser()
        self.assertTrue(data["ok"])
        self.assertNotIn("token", data)  # browser sessions use HttpOnly cookie, not bearer tokens
        csrf = data["csrf"]
        status, headers, raw = self.h.request("GET", "/report", cookie=cookie)
        self.assertEqual(status, 200)
        page = raw.decode("utf-8")
        self.assertIn('name="delta-csrf"', page)
        self.assertIn('/static/locate.js', page)
        self.assertIn('data-ref="C8"', page)
        status, _, js = self.h.request("GET", "/static/locate.js")
        self.assertEqual(status, 200)
        self.assertIn("/api/locate", js.decode("utf-8"))
        # missing csrf -> 403
        status, _, _ = self.h.request("POST", "/api/locate", {"ref": "C8", "page": "BMS"}, headers={"Origin": self.h.origin}, cookie=cookie)
        self.assertEqual(status, 403)
        # wrong origin -> 403
        status, _, _ = self.h.request("POST", "/api/locate", {"ref": "C8", "page": "BMS"}, headers={"Origin": "http://evil.example", "X-Delta-CSRF": csrf}, cookie=cookie)
        self.assertEqual(status, 403)
        # valid cookie + csrf + origin -> locate across pages, highlight + zoom
        status, _, raw = self.h.request("POST", "/api/locate", {"ref": "C8", "page": "BMS"}, headers={"Origin": self.h.origin, "X-Delta-CSRF": csrf}, cookie=cookie)
        self.assertEqual(status, 200)
        result = json.loads(raw)
        self.assertTrue(result["ok"])
        self.assertEqual(result["page"], "BMS")
        self.assertTrue(result["highlighted"])
        self.assertTrue(result["zoomed"])
        self.assertEqual(result["cloudWrites"], 0)
        self.assertIn(("zoom_to_selected",), self.h.ops.calls)
        # invalid ref -> 400
        status, _, _ = self.h.request("POST", "/api/locate", {"ref": "../etc"}, headers={"Origin": self.h.origin, "X-Delta-CSRF": csrf}, cookie=cookie)
        self.assertEqual(status, 400)

    def test_pairing_lockout_after_max_attempts(self):
        wrong = "000000" if self.h.state.pairing_code != "000000" else "111111"
        for i in range(2):
            status, _, raw = self.h.request("POST", "/api/pair", {"code": wrong, "client": "browser"})
            self.assertEqual(status, 401)
        status, _, _ = self.h.request("POST", "/api/pair", {"code": wrong, "client": "browser"})
        self.assertEqual(status, 423)
        # even the right code is refused once locked
        status, _, _ = self.h.request("POST", "/api/pair", {"code": self.h.state.pairing_code or "123456", "client": "browser"})
        self.assertEqual(status, 423)

    def test_extension_pairing_bearer_locate_and_tickets(self):
        data = self.h.pair_extension()
        token, csrf = data["token"], data["csrf"]
        headers = {"Authorization": f"Bearer {token}", "X-Delta-CSRF": csrf}
        # bearer session does not need Origin, but csrf is mandatory
        status, _, raw = self.h.request("POST", "/api/locate", {"ref": "C8"}, headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["page"], "BMS")  # searched P1 then BMS
        # locate not found -> 404 with tried list
        status, _, raw = self.h.request("POST", "/api/locate", {"ref": "ZZ9"}, headers=headers)
        self.assertEqual(status, 404)
        self.assertFalse(json.loads(raw)["found"])
        self.assertEqual(len(json.loads(raw)["tried"]), 2)
        # action audit returns one-time report ticket URL
        status, _, raw = self.h.request("POST", "/api/action", {"action": "audit"}, headers=headers)
        self.assertEqual(status, 200)
        res = json.loads(raw)
        self.assertTrue(res["ok"])
        self.assertIn("/report?ticket=", res["reportUrl"])
        self.assertIn("/market", res["marketUrl"])
        ticket_url = res["reportUrl"].replace(self.h.origin, "")
        status, headers_out, page = self.h.request("GET", ticket_url)
        self.assertEqual(status, 200)
        self.assertTrue(headers_out.get("set-cookie"))
        self.assertIn("data-ref=\"C8\"", page.decode("utf-8"))
        # ticket is one-time
        status, _, _ = self.h.request("GET", ticket_url)
        self.assertEqual(status, 403)
        # unknown action rejected
        status, _, _ = self.h.request("POST", "/api/action", {"action": "export_gerber"}, headers=headers)
        self.assertEqual(status, 400)
        # public market page
        status, _, raw = self.h.request("GET", "/market")
        self.assertEqual(status, 200)
        self.assertIn(b"Delta market", raw)
        # shutdown requires auth
        status, _, _ = self.h.request("POST", "/api/shutdown", {})
        self.assertEqual(status, 401)

    def test_local_actions_commands_summary_and_unknown_action(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            audit = root / "audit"
            fix = root / "fix"
            signoff = root / "signoff"
            signoff.mkdir()
            commands = []

            class Proc:
                def __init__(self, rc=0, out="", err=""):
                    self.returncode, self.stdout, self.stderr = rc, out, err

            def fake_runner(cmd, **kwargs):
                commands.append(cmd)
                name = Path(cmd[1]).name
                if name == "cloud_readonly_audit.py":
                    self.assertIn("--live", cmd)
                    self.assertIn("--all-pages", cmd)
                    audit.mkdir(parents=True, exist_ok=True)
                    (audit / "audit_summary.json").write_text(
                        json.dumps({"projectName": "Mock/BMS", "scope": "all_schematic_pages", "pagesAudited": 7, "schematicDocsAudited": 2, "components": 266, "nets": 171, "cloudWrites": 0, "desyncCandidatesCount": 152, "mpnValueCandidatesCount": 3, "missingProcurementCount": 116}),
                        encoding="utf-8",
                    )
                elif name == "cloud_fix_preview.py":
                    fix.mkdir(parents=True, exist_ok=True)
                    (fix / "fix_preview.json").write_text(json.dumps({"projectName": "Mock/BMS", "counts": {"totalItems": 124}}), encoding="utf-8")
                elif name == "signoff_pack.py":
                    z = signoff / "signoff-20261231-120000.zip"
                    z.write_bytes(b"PK")
                    z.with_name(z.name + ".sha256").write_text("ABCDEF  signoff-20261231-120000.zip\n", encoding="utf-8")
                return Proc(0, "ok", "")

            actions = mod.LocalActions(
                python_exe="python",
                runner=fake_runner,
                root=root,
                bridge=root / "bridge.mjs",
                audit_dir=audit,
                fix_dir=fix,
                signoff_dir=signoff,
            )
            # fix_preview before audit -> 409
            with self.assertRaises(mod.BridgeError) as cm:
                actions.run("fix_preview")
            self.assertEqual(cm.exception.status, 409)
            res = actions.run("audit")
            self.assertTrue(res["ok"])
            self.assertEqual(res["result"]["components"], 266)
            res2 = actions.run("fix_preview")
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["result"]["counts"]["totalItems"], 124)
            res3 = actions.run("signoff")
            self.assertEqual(res3["result"]["zipSha256"], "ABCDEF")
            self.assertIn("--library-search", commands[2 - 1])  # fix_preview command has --library-search
            self.assertNotIn("--execute", " ".join(" ".join(c) for c in commands))
            with self.assertRaises(mod.BridgeError) as cm2:
                actions.run("rm -rf")
            self.assertEqual(cm2.exception.status, 400)


if __name__ == "__main__":
    unittest.main()
