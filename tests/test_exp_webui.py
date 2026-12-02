# -*- coding: utf-8 -*-
# PLMaker (eksperymentalne) - panel WWW i API dla Home Assistant: PIN, sesja, CSRF, filtr IP, JSON, maskowanie.
from __future__ import annotations

import html
import http.client
import json
import sys
import time
import types

import pytest

from PLMaker import compat, log, notify_ext, settings, webui, worker
from PLMaker.model import SourceConfig

LINK = "http://prov.example.invalid:8080/get.php?username=sekretnyuser&password=sekretnehaslo&type=m3u_plus"
PANEL = "http://panel.example.invalid:8080"
SECRETS = ("sekretnyuser", "sekretnehaslo", LINK, "username=sekret")
LAN = "192.168.1.20"
PIN = "482913"


@pytest.fixture
def env(e2root, sync_threads, monkeypatch):
    settings.save_source(SourceConfig(link=LINK, name="prov.example.invalid:8080"))
    webui._jobs.update(test=None, update=None)
    notify_ext.remove_watchdog_hook()
    yield e2root
    webui.stop()
    notify_ext.remove_watchdog_hook()
    sys.modules.pop("PLMaker.relay", None)


def req(method, path, ip=LAN, body=None, cookie="", headers=None, query=""):
    h = dict(headers or {})
    if cookie:
        h["Cookie"] = "%s=%s" % (webui.COOKIE, cookie)
    data = b""
    if body is not None:
        from urllib.parse import urlencode
        data = urlencode(body).encode("utf-8")
        h["Content-Type"] = "application/x-www-form-urlencoded"
    return webui.Request(method, path, query, h, data, ip)


def login(panel, ip=LAN):
    r = panel.handle(req("POST", "/login", ip, {"pin": PIN}))
    assert r.status == 303
    sid = r.header("Set-Cookie").split(";", 1)[0].split("=", 1)[1]
    return sid, panel.sessions[sid]["csrf"]


def assert_clean(resp):
    blob = resp.body.decode("utf-8", "replace") + "\n".join("%s: %s" % kv for kv in resp.headers)
    blob += "\n" + html.unescape(blob)
    for s in SECRETS:
        assert s not in blob, (s, blob[max(0, blob.find(s) - 150):blob.find(s) + 40])


# ---------------------------------------------------------------- adresy

@pytest.mark.parametrize("ip,ok", [
    ("192.168.1.5", True), ("10.1.2.3", True), ("172.16.0.1", True), ("172.31.255.1", True), ("127.0.0.1", True),
    ("169.254.3.3", True), ("::1", True), ("fd00::1", True), ("fe80::1%eth0", True), ("::ffff:192.168.0.9", True),
    ("8.8.8.8", False), ("172.32.0.1", False), ("100.64.0.1", False), ("2001:db8::1", False),
    ("::ffff:8.8.8.8", False), ("", False), ("garbage", False), ("0.0.0.0", False),
])
def test_lan_filter(ip, ok):
    assert webui.is_lan_address(ip) is ok


def test_public_ip_refused_everywhere(env):
    p = webui.Panel(PIN)
    for path, method in (("/", "GET"), ("/login", "POST"), ("/api/status", "GET")):
        r = p.handle(req(method, path, ip="8.8.8.8", body={"pin": PIN} if method == "POST" else None))
        assert r.status == 403
    assert not p.sessions


# ---------------------------------------------------------------- PIN i sesja

def test_login_page_and_security_headers(env):
    r = webui.Panel(PIN).handle(req("GET", "/"))
    assert r.status == 200
    body = r.body.decode("utf-8")
    assert 'action="/login"' in body and "PIN" in body and PIN not in body
    assert "script-src" not in r.header("Content-Security-Policy")       # default-src 'none' -> brak skryptow
    assert "default-src 'none'" in r.header("Content-Security-Policy")
    assert r.header("X-Frame-Options") == "DENY" and r.header("Cache-Control") == "no-store"


def test_login_cookie_flags_and_main_page(env):
    p = webui.Panel(PIN)
    assert p.handle(req("POST", "/login", body={"pin": "000000"})).status == 401
    r = p.handle(req("POST", "/login", body={"pin": PIN}))
    assert r.status == 303
    cookie = r.header("Set-Cookie")
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Path=/" in cookie
    sid = cookie.split(";", 1)[0].split("=", 1)[1]
    page = p.handle(req("GET", "/", cookie=sid))
    text = page.body.decode("utf-8")
    assert page.status == 200
    for s in ("Aktualizuj kanały", "Aktualizuj filmy i seriale", "Test połączenia", "Źródło", "Log (ostatnie 200"):
        assert s in text
    assert_clean(page)
    assert p.handle(req("GET", "/", cookie="nieznana")).body.decode("utf-8").count('action="/login"') == 1


def test_pin_rate_limit_per_ip(env):
    p = webui.Panel(PIN)
    for _ in range(webui.FAIL_MAX_PER_IP):
        assert p.handle(req("POST", "/login", body={"pin": "111111"})).status == 401
    r = p.handle(req("POST", "/login", body={"pin": PIN}))
    assert r.status == 429 and not p.sessions                          # nawet dobry PIN zablokowany
    assert p.handle(req("POST", "/login", ip="192.168.1.21", body={"pin": PIN})).status == 303


def test_pin_rate_limit_expires_and_global(env):
    now = [1000.0]
    p = webui.Panel(PIN, clock=lambda: now[0])
    for i in range(webui.FAIL_MAX_GLOBAL):
        p.handle(req("POST", "/login", ip="10.0.%d.%d" % (i // 200, i % 200 + 1), body={"pin": "1"}))
    assert p.handle(req("POST", "/login", ip="10.9.9.9", body={"pin": PIN})).status == 429
    now[0] += webui.FAIL_WINDOW_S + 1
    assert p.handle(req("POST", "/login", ip="10.9.9.9", body={"pin": PIN})).status == 303


def test_session_expires(env):
    now = [1000.0]
    p = webui.Panel(PIN, clock=lambda: now[0])
    sid, _ = login(p)
    now[0] += webui.SESSION_IDLE_S + 1
    assert 'action="/login"' in p.handle(req("GET", "/", cookie=sid)).body.decode("utf-8")


def test_pin_from_extras_or_random(env):
    assert webui.valid_pin(webui.Panel().pin)
    assert webui.Panel("12ab56").pin != "12ab56"


# ---------------------------------------------------------------- CSRF / Origin

def test_csrf_required_on_post(env, monkeypatch):
    calls = []
    monkeypatch.setattr(webui, "start_update", lambda scope: (calls.append(scope) or True, "ok"))
    p = webui.Panel(PIN)
    sid, csrf = login(p)
    assert p.handle(req("POST", "/update/channels", body={}, cookie=sid)).status == 403
    assert p.handle(req("POST", "/update/channels", body={"csrf": "zly"}, cookie=sid)).status == 403
    assert p.handle(req("POST", "/update/channels", body={"csrf": csrf})).status == 303        # bez sesji -> /
    assert calls == []
    assert p.handle(req("POST", "/update/channels", body={"csrf": csrf}, cookie=sid)).status == 303
    assert p.handle(req("POST", "/update/media", body={"csrf": csrf}, cookie=sid)).status == 303
    assert calls == ["channels", "media"]


def test_origin_mismatch_refused(env):
    p = webui.Panel(PIN)
    sid, csrf = login(p)
    h = {"Origin": "http://evil.example", "Host": "192.168.1.10:8780"}
    assert p.handle(req("POST", "/logout", body={"csrf": csrf}, cookie=sid, headers=h)).status == 403
    h["Origin"] = "http://192.168.1.10:8780"
    assert p.handle(req("POST", "/logout", body={"csrf": csrf}, cookie=sid, headers=h)).status == 303
    assert sid not in p.sessions


def test_body_too_large(env):
    r = webui.Panel(PIN).handle(webui.Request("POST", "/login", "", {}, b"x" * (webui.MAX_BODY + 1), LAN))
    assert r.status == 413


# ---------------------------------------------------------------- zrodlo

def test_save_source_never_echoed(env):
    p = webui.Panel(PIN)
    sid, csrf = login(p)
    r = p.handle(req("POST", "/source", body={"csrf": csrf, "link": PANEL, "username": "sekretnyuser",
                                               "password": "sekretnehaslo"}, cookie=sid))
    assert r.status == 303
    src = settings.load_source()
    assert (src.link, src.username, src.password) == (PANEL, "sekretnyuser", "sekretnehaslo")
    page = p.handle(req("GET", "/", cookie=sid))
    text = page.body.decode("utf-8")
    assert "Zapisano źródło." in text and "login i hasło zapisane" in text
    assert_clean(page)
    # panel bez loginu -> blad, zrodlo bez zmian
    p.handle(req("POST", "/source", body={"csrf": csrf, "link": PANEL + "/"}, cookie=sid))
    assert "wymaga loginu" in p.handle(req("GET", "/", cookie=sid)).body.decode("utf-8")
    p.handle(req("POST", "/source", body={"csrf": csrf, "link": "ftp://x"}, cookie=sid))
    assert settings.load_source().username == "sekretnyuser"
    # link z danymi w adresie: login/haslo z formularza ignorowane
    p.handle(req("POST", "/source", body={"csrf": csrf, "link": LINK, "username": "x1", "password": "y1"},
                 cookie=sid))
    src = settings.load_source()
    assert (src.link, src.username, src.password) == (LINK, "", "")
    assert_clean(p.handle(req("GET", "/", cookie=sid)))


def test_connection_test_runs_saved_source(env, monkeypatch):
    seen = []

    def fake_test(src, options, cancel=None):
        seen.append(src.link)
        return {"ok": True, "text": "Połączenie działa. " + LINK}

    monkeypatch.setattr(webui, "_connection_test_fn", lambda: fake_test)
    p = webui.Panel(PIN)
    sid, csrf = login(p)
    p.handle(req("POST", "/test", body={"csrf": csrf}, cookie=sid))
    assert seen == [LINK]
    page = p.handle(req("GET", "/", cookie=sid))
    assert "Połączenie działa." in page.body.decode("utf-8")
    assert_clean(page)


# ---------------------------------------------------------------- aktualizacje (worker)

class _FakeWorker(object):
    def __init__(self, running=False):
        self.running = running
        self.calls = []

    def is_running(self):
        return self.running

    def start(self, req, on_progress, on_done):
        self.calls.append(("start", req.scope, req.mode, req.apply))
        on_done(types.SimpleNamespace(ok=True, error=""))

    def start_media(self, req, on_progress, on_done):
        self.calls.append(("media", req.scope, req.mode, req.apply))
        on_done(types.SimpleNamespace(ok=False, error="blad " + LINK))


def test_start_update_uses_worker(env, monkeypatch):
    fw = _FakeWorker()
    monkeypatch.setattr(worker, "get_worker", lambda: fw)
    monkeypatch.setattr(compat, "IS_ENIGMA", False)
    assert webui.start_update("channels")[0]
    assert webui._jobs["update"]["ok"] is True
    assert webui.start_update("media")[0]
    assert fw.calls == [("start", worker.SCOPE_CHANNELS, "auto", True), ("media", worker.SCOPE_MEDIA, "auto", True)]
    assert webui._jobs["update"]["ok"] is False and LINK not in webui._jobs["update"]["text"]
    fw.running = True
    ok, msg = webui.start_update("channels")
    assert not ok and "Trwa" in msg


def test_start_update_without_source(e2root, monkeypatch):
    monkeypatch.setattr(worker, "get_worker", lambda: _FakeWorker())
    ok, msg = webui.start_update("channels")
    assert not ok and "źródło" in msg


# ---------------------------------------------------------------- API

def _write_state(now):
    st = {"last_run": int(now) - 600, "last_ok": True, "last_success": int(now) - 600,
          "last_error": "", "stats": {"live_kept": 321},
          "account": {"auth": True, "status": "Active", "exp_date": int(now) + 5 * 86400 + 60,
                      "max_connections": 2, "active_cons": 1, "checked": int(now) - 600},
          "media_update": {"last_run": int(now) - 300, "ok": False, "error": "x"}}
    settings.save_state(st)


API_KEYS = {"version", "account_expiry_ts", "days_left", "max_connections", "active_connections",
            "last_update_ts", "last_update_ok", "channels", "watchdog_restarts_today", "relay", "playing",
            "standby", "next_auto_update_ts"}


def test_api_status_auth_and_shape(env):
    now = time.time()
    _write_state(now)
    p = webui.Panel(PIN)
    r = p.handle(req("GET", "/api/status"))
    assert r.status == 403 and json.loads(r.body)["error"] == "api_disabled"
    notify_ext.save_extras({"api_token": "tok-123456"})
    assert p.handle(req("GET", "/api/status", query="token=zly")).status == 401
    for kw in ({"query": "token=tok-123456"}, {"headers": {"X-PLMaker-Token": "tok-123456"}},
               {"headers": {"Authorization": "Bearer tok-123456"}}):
        r = p.handle(req("GET", "/api/status", **kw))
        assert r.status == 200 and r.header("Content-Type").startswith("application/json")
        data = json.loads(r.body)
        assert API_KEYS <= set(data)
        assert_clean(r)
    assert data["channels"] == 321 and data["days_left"] == 5 and data["max_connections"] == 2
    assert data["active_connections"] == 1 and data["last_update_ok"] is True
    assert data["media_last_update_ok"] is False
    assert data["relay"] is None or isinstance(data["relay"], dict)          # relay.stats() gdy modul jest
    assert data["playing"] is False and data["standby"] is False
    assert isinstance(data["watchdog_restarts_today"], int)
    assert "prov.example.invalid" not in r.body.decode("utf-8")


def test_api_token_bruteforce_limited(env):
    notify_ext.save_extras({"api_token": "tok-abcdef"})
    p = webui.Panel(PIN)
    for _ in range(webui.FAIL_MAX_PER_IP):
        p.handle(req("GET", "/api/status", query="token=x"))
    assert p.handle(req("GET", "/api/status", query="token=tok-abcdef")).status == 429


def test_api_relay_stats_scrubbed(env, monkeypatch):
    mod = types.ModuleType("PLMaker.relay")
    mod.stats = lambda: {"clients": 2, "url": LINK, "note": "z " + LINK, "nested": {"password": "x", "kb": 5}}
    monkeypatch.setitem(sys.modules, "PLMaker.relay", mod)
    notify_ext.save_extras({"api_token": "tok-1"})
    r = webui.Panel(PIN).handle(req("GET", "/api/status", query="token=tok-1"))
    relay = json.loads(r.body)["relay"]
    assert relay["clients"] == 2 and "url" not in relay and relay["nested"] == {"kb": 5}
    assert_clean(r)


def test_status_playing_and_standby(env, monkeypatch):
    class Nav(object):
        def getCurrentlyPlayingServiceReference(self):
            return object()

    monkeypatch.setattr(compat, "get_session", lambda: types.SimpleNamespace(nav=Nav()))
    assert webui.collect_status()["playing"] is True
    monkeypatch.setitem(sys.modules, "Screens.Standby", types.SimpleNamespace(inStandby=object()))
    st = webui.collect_status()
    assert st["standby"] is True and st["playing"] is False


# ---------------------------------------------------------------- maskowanie wszedzie

def test_link_never_in_any_response(env, monkeypatch):
    log.get_logger("PLMaker.test").info("Pobieram %s (login %s)", LINK, "sekretnyuser")
    settings.save_state({"last_run": int(time.time()), "last_ok": False,
                         "last_error": "blad pobierania %s" % LINK, "account": {"status": "Active"}})
    notify_ext.save_extras({"api_token": "tok-9"})
    monkeypatch.setattr(webui, "start_update", lambda scope: (False, "nie " + LINK))
    p = webui.Panel(PIN)
    sid, csrf = login(p)
    responses = [p.handle(req("GET", "/")), p.handle(req("GET", "/", cookie=sid)),
                 p.handle(req("GET", "/api/status", query="token=tok-9")),
                 p.handle(req("POST", "/update/channels", body={"csrf": csrf}, cookie=sid)),
                 p.handle(req("GET", "/", cookie=sid)), p.handle(req("GET", "/nieznane", cookie=sid))]
    for r in responses:
        assert_clean(r)
    assert "Pobieram" in responses[1].body.decode("utf-8")                     # log jest, ale zamaskowany


# ---------------------------------------------------------------- prawdziwy serwer na localhost

def test_real_server_localhost_roundtrip(env):
    port = webui.start(port=0, interface="127.0.0.1", pin=PIN, use_twisted=False)
    assert port and webui.is_running() and webui.current_pin() == PIN
    assert webui.start(port=port, pin=PIN, use_twisted=False) == port          # idempotentne
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("GET", "/")
    r = c.getresponse()
    assert r.status == 200 and b'action="/login"' in r.read()
    c.request("POST", "/login", body="pin=%s" % PIN, headers={"Content-Type": "application/x-www-form-urlencoded"})
    r = c.getresponse()
    r.read()
    assert r.status == 303
    cookie = r.getheader("Set-Cookie").split(";", 1)[0]
    c.request("GET", "/", headers={"Cookie": cookie})
    r = c.getresponse()
    body = r.read().decode("utf-8")
    assert r.status == 200 and "Aktualizuj kanały" in body
    for s in SECRETS:
        assert s not in body
    c.close()
    assert "PIN: %s" % PIN in webui.pin_text()
    webui.stop()
    webui.stop()
    assert not webui.is_running() and webui.pin_text() == "Panel WWW wyłączony."


def test_autostart_respects_setting(env):
    assert webui.autostart() == 0 and not webui.is_running()


# ---------------------------------------------------------------- staly PIN: oba wejscia (port i /plmaker)

PIN2 = "135790"


@pytest.fixture
def both(env, monkeypatch):
    """Osobny port + panel /plmaker juz utworzony (telefon wszedl przez OpenWebif)."""
    monkeypatch.setitem(webui._owif, "registered", True)
    monkeypatch.setitem(webui._owif, "panel", None)
    yield env
    webui.stop()


def _owif_login(panel, pin):
    r = panel.handle(req("POST", "/plmaker/login", body={"pin": pin}))
    assert r.status == 303 and panel.sessions


def test_set_pin_changes_openwebif_panel_too(both):
    notify_ext.save_extras({"webui_enabled": True, "webui_pin": PIN})
    assert webui.start(port=0, interface="127.0.0.1", use_twisted=False)
    owp = webui.owif_panel()
    _owif_login(owp, PIN)
    assert webui.set_pin(PIN2) is True
    assert webui._server["panel"].pin == PIN2 and owp.pin == PIN2
    assert owp.sessions == {}                               # stary PIN wylogowuje tez /plmaker


def test_set_pin_without_own_port_updates_openwebif(both):
    owp = webui.owif_panel()
    assert webui.set_pin(PIN2) is False and owp.pin == PIN2 and owp.fixed


def test_start_gives_fixed_pin_to_existing_openwebif_panel(both):
    owp = webui.owif_panel()                                # utworzony z losowym (brak stalego)
    assert not owp.fixed and owp.pin != PIN
    notify_ext.save_extras({"webui_enabled": True, "webui_pin": PIN})
    assert webui.start(port=0, interface="127.0.0.1", use_twisted=False)
    assert webui.current_pin() == PIN and owp.pin == PIN and owp.fixed


def test_owif_panel_takes_fixed_pin_from_extras(both):
    notify_ext.save_extras({"webui_enabled": True, "webui_pin": PIN})
    assert webui.current_pin() == PIN                       # przed pierwszym wejsciem z telefonu
    assert webui.owif_panel().pin == PIN


def test_fixed_pin_with_spaces_still_used(both):
    notify_ext.save_extras({"webui_enabled": True, "webui_pin": " %s " % PIN})
    assert notify_ext.load_extras()["webui_pin"] == PIN
    assert webui.configured_pin({"webui_pin": "\t%s\n" % PIN}) == PIN
    assert webui.start(port=0, interface="127.0.0.1", use_twisted=False)
    assert webui.current_pin() == PIN and webui.owif_panel().pin == PIN


def test_cleared_fixed_pin_not_reused_after_restart(both):
    notify_ext.save_extras({"webui_enabled": True, "webui_pin": PIN})
    assert webui.start(port=0, interface="127.0.0.1", use_twisted=False)
    owp = webui.owif_panel()
    notify_ext.save_extras({"webui_pin": ""})
    webui.stop()
    assert webui.start(port=0, interface="127.0.0.1", use_twisted=False)
    assert webui.current_pin() != PIN and owp.pin == webui.current_pin() and not owp.fixed


def test_sync_pin_applies_extras_to_both(both):
    assert webui.start(port=0, interface="127.0.0.1", use_twisted=False)
    owp = webui.owif_panel()
    notify_ext.save_extras({"webui_pin": PIN})
    webui.sync_pin()
    assert webui._server["panel"].pin == PIN and owp.pin == PIN
    notify_ext.save_extras({"webui_pin": ""})
    webui.sync_pin()
    rnd = webui._server["panel"].pin
    assert rnd != PIN and owp.pin == rnd


def test_new_session_pin_keeps_fixed_pin(both):
    notify_ext.save_extras({"webui_enabled": True, "webui_pin": PIN})
    assert webui.start(port=0, interface="127.0.0.1", use_twisted=False)
    owp = webui.owif_panel()
    _owif_login(owp, PIN)
    assert webui.new_session_pin() == PIN
    assert webui.current_pin() == PIN and owp.pin == PIN and owp.sessions == {}
    assert "PIN: %s (stały" % PIN in webui.pin_text()


def test_pin_change_with_port_off_reaches_openwebif(both):
    from PLMaker import experimental
    from PLMaker.model import Options
    owp = webui.owif_panel()
    notify_ext.save_extras({"webui_enabled": True, "webui_port_enabled": False, "webui_port": 8781,
                            "webui_pin": PIN2})
    before = {"flags": {"webui": True}, "webui_port": 8780, "webui_pin": PIN, "webui_port_enabled": False}
    after = {"flags": {"webui": True}, "webui_port": 8781, "webui_pin": PIN2, "webui_port_enabled": False}
    experimental.apply_changes(before, after, session=object(), options=Options.defaults())
    assert not webui.is_running() and owp.pin == PIN2


def _webui_snap(**kw):
    snap = {"flags": {"webui": True}, "webui_port": 8780, "webui_pin": PIN, "webui_port_enabled": True,
            "webui_openwebif": True}
    snap.update(kw)
    return snap


def _count_restarts(monkeypatch):
    calls = []
    real_stop, real_start = webui.stop, webui.start
    monkeypatch.setattr(webui, "stop", lambda: (calls.append("stop"), real_stop())[1])
    monkeypatch.setattr(webui, "start", lambda *a, **k: (calls.append("start"), real_start(*a, **k))[1])
    return calls


def test_openwebif_toggle_does_not_restart_port(both, monkeypatch):
    """Twisted zwalnia port w nastepnym obiegu reaktora - stop+start na tym samym porcie = "port zajety"."""
    from PLMaker import experimental
    from PLMaker.model import Options
    notify_ext.save_extras({"webui_enabled": True, "webui_pin": PIN, "webui_openwebif": False})
    assert webui.start(port=0, interface="127.0.0.1", use_twisted=False)
    handle = webui._server["handle"]
    calls = _count_restarts(monkeypatch)
    notes = experimental.apply_changes(_webui_snap(), _webui_snap(webui_openwebif=False), session=object(),
                                       options=Options.defaults())
    assert calls == [] and webui._server["handle"] is handle and webui.current_pin() == PIN
    assert not any("Panel WWW" in n for n in notes)


def test_pin_change_and_port_off_stops_port(both):
    from PLMaker import experimental
    from PLMaker.model import Options
    notify_ext.save_extras({"webui_enabled": True, "webui_pin": PIN})
    assert webui.start(port=0, interface="127.0.0.1", use_twisted=False)
    owp = webui.owif_panel()
    notify_ext.save_extras({"webui_pin": PIN2, "webui_port_enabled": False})
    experimental.apply_changes(_webui_snap(), _webui_snap(webui_pin=PIN2, webui_port_enabled=False),
                               session=object(), options=Options.defaults())
    assert not webui.is_running() and owp.pin == PIN2


def test_port_number_change_restarts(both, monkeypatch):
    from PLMaker import experimental
    from PLMaker.model import Options
    notify_ext.save_extras({"webui_enabled": True, "webui_pin": PIN, "webui_port": 0})
    assert webui.start(port=0, interface="127.0.0.1", use_twisted=False)
    calls = _count_restarts(monkeypatch)
    monkeypatch.setattr(webui, "start", lambda *a, **k: (calls.append("start"), 8781)[1])
    experimental.apply_changes(_webui_snap(webui_port=8780), _webui_snap(webui_port=8781), session=object(),
                               options=Options.defaults())
    assert calls == ["stop", "start"]


@pytest.mark.parametrize("base", ["", "/plmaker"])
def test_new_api_token_shown_after_redirect(env, base):
    """Nowy token nie moze byc zamaskowany: load_extras (OpenWebif przy kazdym zadaniu, tick powiadomien)
    rejestruje go jako sekret miedzy POST a GET."""
    p = webui.Panel(PIN, base=base)
    r = p.handle(req("POST", base + "/login", body={"pin": PIN}))
    sid = r.header("Set-Cookie").split(";", 1)[0].split("=", 1)[1]
    csrf = p.sessions[sid]["csrf"]
    notify_ext.load_extras()
    assert p.handle(req("POST", base + "/token", body={"csrf": csrf}, cookie=sid)).status == 303
    tok = notify_ext.load_extras()["api_token"]
    assert tok
    page = p.handle(req("GET", base + "/", cookie=sid))
    assert tok in html.unescape(page.body.decode("utf-8"))
    assert_clean(page)


# ---------------------------------------------------------------- extras.json: sekrety nie gina przy zapisie

def test_save_extras_refuses_when_file_unreadable(env, monkeypatch):
    import builtins
    notify_ext.save_extras({"webui_pin": PIN, "api_token": "tok-123456"})
    p = compat.path(notify_ext.EXTRAS_PATH)
    real_open = builtins.open

    def deny(path, *a, **k):
        if str(path) == p:
            raise PermissionError(13, "Permission denied")
        return real_open(path, *a, **k)

    monkeypatch.setattr(builtins, "open", deny)
    with pytest.raises(OSError):
        notify_ext.save_extras({"_last_expiry_day": "2026-12-02"})
    monkeypatch.setattr(builtins, "open", real_open)
    data = json.load(open(p, encoding="utf-8"))
    assert data["webui_pin"] == PIN and data["api_token"] == "tok-123456"


def test_save_extras_keeps_copy_of_corrupt_file(env):
    p = compat.path(notify_ext.EXTRAS_PATH)
    compat.ensure_dir(compat.path(compat.DATA_DIR), 0o700)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write('{"webui_pin": "%s", ' % PIN)                # ucieta kopia
    notify_ext.save_extras({"webui_enabled": True})
    with open(p + ".uszkodzony", encoding="utf-8") as fh:
        assert PIN in fh.read()
    assert notify_ext.load_extras()["webui_enabled"] is True


def test_postinst_tightens_extras_permissions():
    import os
    p = os.path.join(os.path.dirname(__file__), "..", "packaging", "CONTROL", "postinst")
    with open(p, encoding="utf-8") as fh:
        text = fh.read()
    assert "extras.json" in text and "chmod 600" in text
