"""Changes from another device need the access token; viewing does not.

The route walk runs a fresh ACP the way the Docker image starts it: bound to
every interface, no ACP_API_TOKEN, the bundled Target Scheduler extension
loaded, plus a small extension of its own. It goes through app.url_map, so a
route added later is covered without anyone remembering to list it here. Each
view is replaced by a marker, so "refused" means the view never ran.
"""
from __future__ import annotations

import contextlib
import http.client
import json
import logging
import os
import re
import shlex
import shutil
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import waitress
from waitress.adjustments import Adjustments

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as app_module  # noqa: E402
import launcher  # noqa: E402
from app import app  # noqa: E402
from test_launcher import free_port  # noqa: E402
from test_settings import run_python  # noqa: E402

LAN = {"REMOTE_ADDR": "192.0.2.50"}
TOKEN = "made-token-for-tests-0123456789"
OWNER_TOKEN = "owner-token-for-tests-0123456789"
BEARER = {"Authorization": "Bearer " + TOKEN}

# Every route that answers another device without the token, and why.
OPEN_ROUTES = {
    "POST /login": "signing in is how a device gets its cookie",
    "POST /api/visibility/panels": "works out when panels are up, saves nothing",
    "POST /api/visibility/panels/batch": "the same for several plans at once",
}

EXTENSION = '''
from flask import request

def register(app):
    app.probe_seen = []

    @app.before_request
    def probe_hook():
        app.probe_seen.append(request.method + " " + request.path)

    @app.route("/ext-page-write", methods=["POST", "PATCH"])
    def probe_ext_write():
        return "ok"

    @app.route("/ext-page-both", methods=["GET", "POST"])
    def probe_ext_both():
        return "ok"
'''

PROBE = r'''
import json, logging, os, re, stat, urllib.error, urllib.request
lines = []
class Keep(logging.Handler):
    def emit(self, record):
        lines.append(record.getMessage())
logging.getLogger().addHandler(Keep())
logging.getLogger().setLevel(logging.INFO)

def offline(*a, **k):
    raise urllib.error.URLError("no network in tests")
urllib.request.urlopen = offline

import app as m
m._run_catalogue_fetch = lambda: None
LAN = {"REMOTE_ADDR": "192.0.2.50"}
EVIL = {"Origin": "https://other.example"}
token_file = m.data_path("access_token")
token = token_file.read_text(encoding="utf-8").strip()
bearer = {"Authorization": "Bearer " + token}

def url(rule):
    return re.sub(r"<[^>]+>", "x", re.sub(r"<int:[^>]+>", "1", rule))

writes, reads, heads, saving = [], [], [], set()
for rule in m.app.url_map.iter_rules():
    for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
        (reads if method == "GET" else writes).append((method, rule.rule))
    if "HEAD" in rule.methods:
        heads.append(("HEAD", rule.rule))
        if rule.methods - {"GET", "HEAD", "OPTIONS"}:
            saving.add("HEAD " + rule.rule)

def walk(routes, headers=None, client=None, **kw):
    out = {}
    for method, rule in routes:
        c = client or m.app.test_client()
        r = c.open(url(rule), method=method, headers=headers, **kw)
        body = r.get_json(silent=True)
        out[method + " " + rule] = [r.status_code, (body or {}).get("code") if isinstance(body, dict) else None,
                                    r.headers.get("X-Reached") == "1"]
    return out

signed_in = m.app.test_client()
login = signed_in.post("/login", data={"token": token, "next": "/"}, environ_base=LAN)

# The real views first: what they say, and whether any of them says the token.
leaks = []
def check(label, r):
    if token in r.get_data(as_text=True) or token in str(r.headers):
        leaks.append(label)
check("sign-in reply", login)
anon = m.app.test_client()
for method, rule in reads:
    if "<" in rule:
        continue
    for who, c, kw in (("local", anon, {}), ("lan", anon, {"environ_base": LAN}),
                       ("signed in", signed_in, {"environ_base": LAN})):
        check(who + " " + rule, c.get(rule, **kw))
real = {}
for method, rule in writes:
    r = anon.open(url(rule), method=method, json={}, headers=bearer, environ_base=LAN)
    check("write " + rule, r)
    check("refused " + rule, anon.open(url(rule), method=method, json={}, environ_base=LAN))
    real[method + " " + rule] = [r.status_code, (r.get_json(silent=True) or {}).get("error")
                                 if isinstance(r.get_json(silent=True), dict) else None]

def marker(**kwargs):
    return m.app.response_class("reached", headers={"X-Reached": "1"})
for endpoint in list(m.app.view_functions):
    m.app.view_functions[endpoint] = marker

out = {
    "token": token, "mode": stat.S_IMODE(os.stat(token_file).st_mode),
    "real": real, "leaks": leaks,
    "local": walk(writes),
    "lan": walk(writes, environ_base=LAN),
    "lan_wrong_token": walk(writes, {"Authorization": "Bearer not-" + token}, environ_base=LAN),
    "lan_bearer": walk(writes, bearer, environ_base=LAN),
    "lan_cookie": walk(writes, client=signed_in, environ_base=LAN),
    "lan_reads": walk(reads, environ_base=LAN),
    "other_site": walk(writes, EVIL),
    "other_site_signed_in": walk(writes, EVIL, client=signed_in, environ_base=LAN),
    "unknown": m.app.test_client().post("/no/such/route", environ_base=LAN).status_code,
    "saving": sorted(saving),
    "head_local": walk(heads),
    "head_lan": walk(heads, environ_base=LAN),
    "head_lan_bearer": walk(heads, bearer, environ_base=LAN),
}
m.app.probe_seen.clear()
walk(writes, environ_base=LAN)
walk(writes, EVIL)
walk(writes, {"Host": "rebound.example"})
out["hook_saw"] = sorted(set(m.app.probe_seen))
os.environ["ACP_ALLOWED_HOSTS"] = "acp.example"
out["listed_name"] = walk(writes, {"Host": "acp.example"})
owner = "owner-token-for-tests-0123456789"
os.environ["ACP_API_TOKEN"] = owner
out["owner_none"] = walk(writes + reads, environ_base=LAN)
out["owner_made_token"] = walk(writes, bearer, environ_base=LAN)
out["owner_bearer"] = walk(writes, {"Authorization": "Bearer " + owner, **EVIL}, environ_base=LAN)
out["head_owner_none"] = walk(heads, environ_base=LAN)
out["head_owner_bearer"] = walk(heads, {"Authorization": "Bearer " + owner}, environ_base=LAN)
out["token_log_lines"] = [l for l in lines if token in l]
print(json.dumps(out))
'''

# The stored files themselves, with the real views. Every path that both reads
# and saves has a body here that would change its file if it were saved.
STORES = r'''
import json, os
import app as m
LAN = {"REMOTE_ADDR": "192.0.2.50"}
OWNER = "owner-token-for-tests-0123456789"

def plan(pid, name):
    return {"id": pid, "project_name": name,
            "target": {"name": name, "center_ra_deg": 100.0, "center_dec_deg": -30.0}}
chip = next(iter(m.activity.DEFAULT_CHIPS))
bodies = {
    "/api/plans": plan("two", "Two"),
    "/api/plans/<plan_id>": plan("one", "Renamed"),
    "/api/gear": {"telescopes": [{"id": "t2", "name": "Two", "focal_length_mm": 500.0}], "cameras": []},
    "/api/sites": {"sites": [{"id": "s2", "name": "Two", "lat": 1, "lon": 2}]},
    "/api/destinations": {"destinations": [
        {"id": "d2", "label": "Two", "kind": "shared_file", "export_path": "/data/archive/two.zip"}]},
    "/api/saved-searches": {"name": "Two", "source_id": "s"},
    "/api/target-overrides": {"target_id": "7", "finished": True},
    "/api/hidden": {"kind": "targets", "key": "7", "hidden": True},
    "/api/activity/prefs": {"chips": {chip: not m.activity.DEFAULT_CHIPS[chip]}},
}
both = {r.rule: sorted(r.methods - {"GET", "HEAD", "OPTIONS"}) for r in m.app.url_map.iter_rules()
        if "GET" in r.methods and r.methods - {"GET", "HEAD", "OPTIONS"} and r.rule != "/login"}

def stored():
    files = {p.name: p.read_text(encoding="utf-8") for p in m.data_path("").glob("*.json")}
    return {**files, "prefs": m.activity.get_prefs()}

def send(method, rule, **kw):
    return m.app.test_client().open(rule.replace("<plan_id>", "one"), method=method, **kw)

def head_all():
    got = {}
    for rule in both:
        for who, kw in (("local", {}), ("lan", {"environ_base": LAN}),
                        ("owner", {"environ_base": LAN, "headers": {"Authorization": "Bearer " + OWNER}})):
            if who == "owner":
                os.environ["ACP_API_TOKEN"] = OWNER
            got[who + " " + rule] = [send("HEAD", rule, **kw).status_code,
                                     send("HEAD", rule, json=bodies.get(rule), **kw).status_code]
            os.environ.pop("ACP_API_TOKEN", None)
    return got

assert send("POST", "/api/plans", json=plan("one", "One")).status_code == 201
for rule in both:
    send("GET", rule)
before = stored()
out = {"both": sorted(both), "bodies": sorted(bodies), "guarded": head_all()}
out["same_when_guarded"] = stored() == before
guard, m._write_guard = m._write_guard, lambda: None
out["unguarded"] = head_all()
out["same_when_unguarded"] = stored() == before
m._write_guard = guard
out["saved"] = {}
for rule, methods in both.items():
    was = stored()
    send("PUT" if "PUT" in methods else "POST", rule, json=bodies.get(rule))
    out["saved"][rule] = stored() != was
print(json.dumps(out))
'''


class TestEveryWriteRoute(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        tmp = Path(tempfile.mkdtemp(prefix="acp-network-"))
        cls.addClassCleanup(shutil.rmtree, tmp, ignore_errors=True)
        ext = tmp / "extensions"
        ext.mkdir()
        (ext / "probe_ext.py").write_text(EXTENSION, encoding="utf-8")
        cls.out = json.loads(run_python(PROBE, {
            "HOST": "0.0.0.0", "ACP_DATA_DIR": str(tmp / "data"), "ACP_HOME": str(tmp / "home"),
            "ACP_ACTIVITY_DB": str(tmp / "activity.sqlite"), "ACP_UPDATE_CHECK": "0",
            "ACP_DISABLE_BUNDLED_EXTENSIONS": "", "ACP_EXTENSIONS_DIR": str(ext),
            "ACP_EXTENSIONS_CONFIG_DIR": str(tmp / "ext-config"),
            "ACP_TS_UPLOAD_DIR": str(tmp / "uploads"),
            "ACP_TS_DB_PATH": str(tmp / "none.sqlite")}))

    def reached(self, case):
        return {route for route, (_, _, reached) in self.out[case].items() if reached}

    def test_the_walk_sees_core_and_extension_routes(self):
        for route in ("POST /api/plans", "DELETE /api/plans/<plan_id>", "PUT /api/settings",
                      "POST /api/gear", "POST /api/gear/seed", "POST /ext-page-write",
                      "PATCH /ext-page-write", "POST /api/ext/nina-ts-sync/sync",
                      "POST /api/ext/nina-ts-sync/import/apply",
                      "POST /api/ext/nina-ts-sync/sync-acquired",
                      "POST /api/ext/nina-ts-sync/import/resolve"):
            self.assertIn(route, self.out["lan"])
        self.assertTrue(any("nina-ts-sync/config" in r for r in self.out["lan"]))

    def test_the_same_computer_reaches_every_write(self):
        self.assertEqual(self.reached("local"), set(self.out["local"]))

    def test_another_device_reaches_none_but_the_named_routes(self):
        for case in ("lan", "lan_wrong_token", "listed_name"):
            self.assertEqual(self.reached(case), set(OPEN_ROUTES), case)
            for route, (status, code, reached) in self.out[case].items():
                if not reached:
                    self.assertEqual((status, code), (403, "sign_in_needed"), (case, route))

    def test_a_path_with_no_route_is_refused_too(self):
        self.assertEqual(self.out["unknown"], 403)

    def test_the_made_token_or_its_cookie_reaches_every_write(self):
        for case in ("lan_bearer", "lan_cookie"):
            self.assertEqual(self.reached(case), set(self.out[case]), case)

    def test_no_view_refuses_the_made_token_by_itself(self):
        """A route with its own check, such as the settings, activity and upload
        ones, must accept the made token as well."""
        refused = {r: got for r, got in self.out["real"].items()
                   if got[0] in (401, 403) and r != "POST /login"}  # sent with no token typed
        self.assertEqual(refused, {})

    def test_another_device_still_reaches_every_read(self):
        self.assertEqual(self.reached("lan_reads"), set(self.out["lan_reads"]))

    def test_another_website_reaches_no_write_even_when_signed_in(self):
        for case in ("other_site", "other_site_signed_in"):
            self.assertEqual(self.reached(case), set(), case)
            self.assertEqual({got[0] for got in self.out[case].values()}, {403}, case)

    def test_only_routes_that_cannot_save_answer_every_reading_method(self):
        saving = set(self.out["saving"])
        self.assertIn("HEAD /api/plans/<plan_id>", saving)
        self.assertIn("HEAD /ext-page-both", saving)
        for case in ("head_local", "head_lan", "head_lan_bearer", "head_owner_bearer"):
            self.assertEqual(self.reached(case), set(self.out[case]) - saving, case)
            self.assertEqual({self.out[case][r][0] for r in saving}, {405}, case)
        self.assertEqual(self.reached("head_owner_none"), set())

    def test_an_extension_hook_sees_only_requests_that_passed(self):
        """The cross-site and wrong-name walks add nothing to what it saw."""
        self.assertEqual(set(self.out["hook_saw"]), set(OPEN_ROUTES))

    def test_an_owner_token_still_covers_every_request(self):
        self.assertEqual(self.reached("owner_none"), {"GET /login", "POST /login"})
        others = {got[0] for r, got in self.out["owner_none"].items() if not r.endswith(" /login")}
        self.assertEqual(others, {401})
        self.assertEqual(self.reached("owner_bearer"), set(self.out["owner_bearer"]))

    def test_an_owner_token_replaces_the_made_one(self):
        self.assertEqual(self.reached("owner_made_token"), {"POST /login"})

    def test_the_token_is_in_no_response(self):
        self.assertEqual(self.out["leaks"], [])

    def test_the_log_has_the_token_once_however_many_requests_are_refused(self):
        self.assertEqual(len(self.out["token_log_lines"]), 1)

    @unittest.skipIf(os.name == "nt", "Windows has no owner-only mode bits")
    def test_only_the_owner_can_read_the_file(self):
        self.assertEqual(self.out["mode"], 0o600)


class TestReadingLeavesTheStoredFilesAlone(unittest.TestCase):

    def test_reading_methods_never_reach_the_code_that_saves(self):
        tmp = Path(tempfile.mkdtemp(prefix="acp-stores-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        out = json.loads(run_python(STORES, {
            "ACP_DATA_DIR": str(tmp / "data"), "ACP_HOME": str(tmp / "home"),
            "ACP_ACTIVITY_DB": str(tmp / "activity.sqlite")}))
        self.assertEqual(out["both"], out["bodies"], "a new route that reads and saves needs a body here")
        self.assertEqual({s for got in out["guarded"].values() for s in got}, {405})
        self.assertTrue(out["same_when_guarded"])
        # Without the check in front, each view still treats it as reading.
        self.assertEqual({s for got in out["unguarded"].values() for s in got}, {200})
        self.assertTrue(out["same_when_unguarded"])
        # The same bodies do change every file when they are really saved.
        self.assertEqual({r for r, changed in out["saved"].items() if not changed}, set())


RUN_AS_SCRIPT = r'''
import logging, runpy
import flask
lines = []
class Keep(logging.Handler):
    def emit(self, record):
        lines.append(record.getMessage())
logging.getLogger().addHandler(Keep())
logging.getLogger().setLevel(logging.INFO)
# Serving stands still while an extension imports the app by name.
flask.Flask.run = lambda self, **kwargs: __import__("app")
runpy.run_module("app", run_name="__main__", alter_sys=True)
print(sum("Access token for changes" in line for line in lines))
'''


class TestMakingTheToken(unittest.TestCase):

    def test_python_app_py_logs_it_once_when_an_extension_imports_app(self):
        # The data folder cannot be written, so a second copy would log another token.
        blocked = self.tmp / "blocked"
        blocked.write_text("a file where the folder would go", encoding="utf-8")
        self.assertEqual(run_python(RUN_AS_SCRIPT, {
            "HOST": "0.0.0.0", "ACP_DATA_DIR": str(blocked), "ACP_HOME": str(self.tmp / "home"),
            "ACP_ACTIVITY_DB": str(self.tmp / "activity.sqlite")}), "1")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="acp-token-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        patcher = mock.patch.dict(os.environ, {"ACP_DATA_DIR": str(self.tmp / "data")})
        patcher.start()
        self.addCleanup(patcher.stop)
        for var in ("ACP_API_TOKEN", "ACP_ALLOWED_HOSTS", "ACP_PACKAGED", "HOST", "ACP_BIND_HOST"):
            os.environ.pop(var, None)
        self.addCleanup(setattr, app_module, "_made_token", app_module._made_token)
        self.file = self.tmp / "data" / "access_token"

    def start(self, **env):
        with mock.patch.dict(os.environ, env):
            app_module.prepare_made_token()
        return app_module._made_token

    def test_acp_on_this_computer_only_makes_nothing(self):
        for env in ({}, {"HOST": "127.0.0.1"}, {"HOST": "localhost"}, {"HOST": "::1"},
                    {"HOST": "0.0.0.0", "ACP_BIND_HOST": "127.0.0.1"},
                    {"HOST": "0.0.0.0", "ACP_ALLOWED_HOSTS": "acp.example", "ACP_PACKAGED": "1"}):
            self.assertEqual(self.start(**env), "", env)
            self.assertFalse(self.file.exists(), env)

    def test_an_owner_token_means_none_is_made(self):
        self.assertEqual(self.start(HOST="0.0.0.0", ACP_API_TOKEN=OWNER_TOKEN), "")
        self.assertFalse(self.file.exists())

    def test_a_listed_name_is_enough_to_need_one(self):
        """ACP behind a proxy listens on this computer only."""
        self.assertTrue(self.start(ACP_ALLOWED_HOSTS="acp.example"))

    def test_a_restart_keeps_the_token(self):
        first = self.start(HOST="0.0.0.0")
        self.assertGreaterEqual(len(first), 32)
        self.assertEqual(self.file.read_text(encoding="utf-8").strip(), first)
        self.assertEqual(self.start(HOST="0.0.0.0"), first)
        self.assertEqual([p.name for p in self.file.parent.iterdir()], ["access_token"])

    def test_a_blank_or_cut_short_file_is_replaced(self):
        self.file.parent.mkdir()
        wait = mock.patch.object(app_module, "_TOKEN_WAIT_S", 0.05)
        wait.start()
        self.addCleanup(wait.stop)
        for content in (b"", b"abc\n", b"\xff\xfe\x00bad bytes in here"):
            self.file.write_bytes(content)
            token = self.start(HOST="0.0.0.0")
            self.assertGreaterEqual(len(token), 32, content)
            self.assertEqual(self.file.read_text(encoding="utf-8").strip(), token)

    def test_copies_starting_together_agree_on_one_token(self):
        for round_no in range(20):
            path = self.tmp / f"round-{round_no}" / "access_token"
            together = threading.Barrier(8)

            def start(_):
                together.wait(10)
                return app_module.load_or_make_token(path)

            with ThreadPoolExecutor(8) as pool:
                tokens = set(pool.map(start, range(8)))
            self.assertEqual(tokens, {path.read_text(encoding="utf-8").strip()})

    def test_a_copy_waits_for_the_file_another_has_only_just_made(self):
        self.file.parent.mkdir()
        self.file.write_bytes(b"")
        with mock.patch.object(app_module, "_TOKEN_WAIT_S", 10), \
                mock.patch.object(app_module.time, "sleep",
                                  side_effect=lambda s: self.file.write_text(TOKEN, encoding="utf-8")):
            self.assertEqual(self.start(HOST="0.0.0.0"), TOKEN)

    def test_a_folder_acp_cannot_write_to_still_gets_a_token_and_a_warning(self):
        (self.tmp / "data").write_text("a file where the folder would go", encoding="utf-8")
        with self.assertLogs(level="WARNING") as logged:
            self.assertTrue(self.start(HOST="0.0.0.0"))
        self.assertIn("could not save the access token", "\n".join(logged.output))


def plan_body(name):
    return {"id": name, "project_name": name,
            "target": {"name": name, "center_ra_deg": 100.0, "center_dec_deg": -30.0}}


class PlansCase(unittest.TestCase):
    """The real views and the stored file, not markers."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="acp-lan-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.plans = self.tmp / "plans.json"
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for var in ("ACP_API_TOKEN", "ACP_ALLOWED_HOSTS", "ACP_PACKAGED"):
            os.environ.pop(var, None)
        for name, value in (("PLANS_PATH", self.plans), ("_plans_cache", None),
                            ("_plans_cache_mtime", None), ("_made_token", TOKEN)):
            p = mock.patch.object(app_module, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.client = app.test_client()

    def names(self):
        if not self.plans.exists():
            return []
        return [p["project_name"] for p in json.loads(self.plans.read_text(encoding="utf-8"))["plans"]]


def docker_server(wsgi_app, port):
    """The server the image's own command line starts, on this computer only."""
    text = (Path(app_module.__file__).parent / "Dockerfile").read_text(encoding="utf-8")
    command = json.loads(re.search(r"(?m)^CMD (\[.*\])$", text).group(1))[2]
    argv = shlex.split(command.replace("$HOST", "127.0.0.1").replace("$PORT", str(port)))
    assert argv[0] == "waitress-serve" and argv[-1] == "app:app", argv
    options, _ = Adjustments.parse_args(argv[1:])
    return waitress.create_server(wsgi_app, **{k: v for k, v in options.items()
                                               if k not in ("help", "call")})


class TestBehindAProxyOnTheSameComputer(PlansCase):
    """Over a real socket, through the servers ACP ships with, because they
    decide which of a proxy's headers the app gets to see."""

    PROXIED = {"X-Forwarded-For": "203.0.113.9", "X-Forwarded-Host": "acp.example",
               "X-Forwarded-Proto": "https"}

    def each_server(self):
        for make in (launcher.make_server, docker_server):
            self.port = free_port()
            server = make(app, self.port)

            def serve(running=server):
                # Closing the sockets from outside ends the loop with an error.
                with contextlib.suppress(OSError):
                    running.run()

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                yield make.__name__
            finally:
                launcher.close_server(server)
                thread.join(10)

    def send(self, path, body, headers, ctype="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("POST", path, body, {"Content-Type": ctype, **headers})
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read().decode("utf-8")
        finally:
            conn.close()

    def save_through(self, name, headers):
        return self.send("/api/plans", json.dumps(plan_body(name)), headers)

    def sign_in(self, headers):
        return self.send("/login", f"token={TOKEN}&next=/", headers,
                         "application/x-www-form-urlencoded")

    def test_a_visitor_the_proxy_passed_on_is_not_this_computer(self):
        for server in self.each_server():
            for name, value in {**self.PROXIED, "X-Real-IP": "203.0.113.9",
                                "Forwarded": "for=203.0.113.9"}.items():
                status, _, body = self.save_through("refused", {name: value})
                self.assertEqual((status, json.loads(body)["code"]), (403, "sign_in_needed"), name)
            self.assertNotIn("refused", self.names())
            # Someone really at this computer sends none of them.
            self.assertEqual(self.save_through(server, {})[0], 201)
            self.assertIn(server, self.names())

    def test_signing_in_works_when_the_proxy_sends_its_own_name(self):
        for server in self.each_server():
            headers = {**self.PROXIED, "Origin": "https://acp.example"}
            status, got, _ = self.sign_in(headers)
            self.assertEqual(status, 302)
            self.assertIn("Secure", got["Set-Cookie"])
            cookie = {"Cookie": got["Set-Cookie"].split(";")[0]}
            self.assertEqual(self.save_through(server, {**headers, **cookie})[0], 201)
            self.assertIn(server, self.names())

    def test_a_proxy_that_hides_its_name_gets_a_page_that_says_what_to_set(self):
        for _ in self.each_server():
            status, got, body = self.sign_in({"Origin": "https://acp.example"})
            self.assertEqual(status, 403)
            self.assertNotIn("Set-Cookie", got)
            self.assertIn("X-Forwarded-Host", body)
            self.assertIn('name="token"', body)


class TestChangingPlansFromAnotherDevice(PlansCase):

    def save(self, name, **kwargs):
        return self.client.post("/api/plans", json=plan_body(name), **kwargs)

    def test_a_refused_save_stores_nothing_and_says_what_to_do(self):
        self.assertEqual(self.save("first").status_code, 201)
        r = self.save("second", environ_base=LAN)
        self.assertEqual(r.status_code, 403)
        self.assertIn("/login", r.get_json()["error"])
        self.assertIn("NINA plugin", r.get_json()["error"])
        self.assertEqual(self.names(), ["first"])

    def test_the_bearer_header_saves(self):
        self.assertEqual(self.save("one", environ_base=LAN, headers=BEARER).status_code, 201)
        self.assertEqual(self.names(), ["one"])

    def test_signing_in_once_saves_from_then_on(self):
        r = self.client.post("/login", data={"token": TOKEN, "next": "/login"}, environ_base=LAN)
        self.assertEqual(r.status_code, 302)
        cookie = r.headers["Set-Cookie"]
        for part in ("HttpOnly", "SameSite=Strict", f"Max-Age={30 * 24 * 3600}"):
            self.assertIn(part, cookie)
        self.assertNotIn(TOKEN, cookie)
        page = self.client.get("/login", environ_base=LAN).get_data(as_text=True)
        self.assertIn("This device is signed in", page)
        self.assertEqual(self.save("one", environ_base=LAN).status_code, 201)
        self.assertEqual(self.names(), ["one"])

    def test_a_wrong_token_does_not_sign_in(self):
        r = self.client.post("/login", data={"token": "wrong", "next": "/"}, environ_base=LAN)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.save("one", environ_base=LAN).status_code, 403)
        self.assertEqual(self.names(), [])

    def test_viewing_needs_no_token_and_shows_no_sign_in_page(self):
        self.save("one")
        r = self.client.get("/api/plans", environ_base=LAN)
        self.assertEqual([p["project_name"] for p in r.get_json()["plans"]], ["one"])
        page = self.client.get("/?setup=skip", environ_base=LAN, headers={"Accept": "text/html"})
        self.assertEqual(page.status_code, 200)
        self.assertNotIn('name="token"', page.get_data(as_text=True))

    def test_the_host_check_still_comes_first(self):
        r = self.client.get("/api/plans", environ_base=LAN, headers={"Host": "192.0.2.10", **BEARER})
        self.assertEqual((r.status_code, r.get_json()), (400, {"error": "bad_host"}))

    def test_with_no_token_to_sign_in_with_the_message_says_to_set_one(self):
        with mock.patch.object(app_module, "_made_token", ""):
            r = self.save("one", environ_base=LAN)
        self.assertEqual((r.status_code, r.get_json()["code"]), (403, "no_token"))
        self.assertIn("ACP_API_TOKEN", r.get_json()["error"])
        self.assertEqual(self.names(), [])


if __name__ == "__main__":
    logging.basicConfig()
    unittest.main()
