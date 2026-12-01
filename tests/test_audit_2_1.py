# -*- coding: utf-8 -*-
# Audyt 2.1 (gałąź eksperymentalne): każdy test odpowiada jednemu błędowi z _research/audit_2_1.md.
# Najpierw test (czerwony), potem poprawka. GPL-2.0-or-later
from __future__ import annotations

import gzip
import io
import json
import os
import re
import threading
import time

import pytest

from conftest import TEST_BASE, TEST_PASS, TEST_USER
from PLMaker import compat, experimental, notify_ext, parental, relay, settings, webui
from PLMaker import player as pdata
from PLMaker import recorder as rmod
from PLMaker import subtitles as S
from PLMaker.model import Options

ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))


# ====================================================================== A1 relay: wyścig przy przełączaniu

def test_a1_relay_switch_is_serialized_no_orphan_session(monkeypatch):
    r = relay.Relay(port=0, buffer_bytes=4096)
    created = []

    class FakeSess(object):
        def __init__(self, relay_, token, url):
            self.token, self.dead, self.closed, self.client = token, False, False, None
            self.thread = type("T", (), {"start": lambda s: None, "is_alive": lambda s: False})()
            created.append(self)

        def close_upstream(self):
            self.closed = True

    monkeypatch.setattr(relay, "_Session", FakeSess)
    tx, ty, tz = r.register("http://a/1"), r.register("http://a/2"), r.register("http://a/3")
    old = FakeSess(r, tx, "")
    r._session = old
    gate = threading.Event()
    orig = r._end_session

    def slow_end(sess, join_s=3.0):
        if sess is old:
            gate.wait(5)              # stare polaczenie zamyka sie dlugo (timeout dostawcy)
        orig(sess, join_s)

    monkeypatch.setattr(r, "_end_session", slow_end)
    a = threading.Thread(target=r._session_for, args=(ty,))
    a.start()
    time.sleep(0.1)
    b = threading.Thread(target=r._session_for, args=(tz,))
    b.start()
    time.sleep(0.1)
    gate.set()
    a.join(5)
    b.join(5)
    alive = [s for s in created if not s.closed]
    assert alive == [r._session] and r._session.token == tz


# ====================================================================== A2-A5 panel WWW

def _req(method, path, body=None, cookie="", ip="192.168.1.20"):
    from urllib.parse import urlencode
    h = {}
    if cookie:
        h["Cookie"] = "%s=%s" % (webui.COOKIE, cookie)
    data = urlencode(body).encode("utf-8") if body is not None else b""
    if body is not None:
        h["Content-Type"] = "application/x-www-form-urlencoded"
    return webui.Request(method, path, "", h, data, ip)


def test_a2_webui_pin_change_does_not_restart_server(monkeypatch, e2root):
    calls = []
    panel = webui.Panel("111111")
    monkeypatch.setattr(webui, "start", lambda *a, **k: calls.append("start") or 0)
    monkeypatch.setattr(webui, "stop", lambda *a, **k: calls.append("stop"))
    monkeypatch.setitem(webui._server, "handle", object())
    monkeypatch.setitem(webui._server, "panel", panel)
    monkeypatch.setitem(webui._server, "port", 8780)
    before = {"flags": {"webui": True}, "webui_port": 8780, "webui_pin": "111111"}
    after = {"flags": {"webui": True}, "webui_port": 8780, "webui_pin": "222222"}
    notices = experimental.apply_changes(before, after, session=object(), options=Options.defaults())
    assert calls == [] and not notices
    assert webui.current_pin() == "222222"


def test_a3_stopped_panel_refuses_open_connections(e2root, monkeypatch):
    panel = webui.Panel("123456")
    r = panel.handle(_req("POST", "/login", {"pin": "123456"}))
    sid = r.header("Set-Cookie").split(";", 1)[0].split("=", 1)[1]
    assert panel.handle(_req("GET", "/", cookie=sid)).status == 200

    class H(object):
        def shutdown(self):
            pass

        def server_close(self):
            pass

    webui._server.update(kind="stdlib", port=1, handle=H(), panel=panel)
    webui.stop()
    assert panel.handle(_req("GET", "/", cookie=sid)).status == 503


def test_a4_non_ascii_digit_pin_is_401_not_500(e2root):
    panel = webui.Panel("123456")
    resp = panel.handle(_req("POST", "/login", {"pin": "١٢٣٤٥٦"}))
    assert resp.status == 401
    assert not webui.valid_pin("١٢٣٤٥٦")


def test_a6_stdlib_panel_start_skips_reverse_dns(e2root, monkeypatch):
    import socket as _s
    monkeypatch.setattr(_s, "getfqdn", lambda *a: pytest.fail("getfqdn w watku GUI"))
    try:
        assert webui.start(port=0, interface="127.0.0.1", pin="123456", use_twisted=False)
    finally:
        webui.stop()


def test_a5_webui_off_removes_watchdog_hook(monkeypatch):
    notify_ext.install_watchdog_hook()
    assert notify_ext._hook is not None
    monkeypatch.setattr(webui, "stop", lambda: None)
    monkeypatch.setattr(webui, "is_running", lambda: False)
    try:
        experimental._stop_one("webui")
        assert notify_ext._hook is None
    finally:
        notify_ext.remove_watchdog_hook()


# ====================================================================== B1/B2 blokada rodzicielska

@pytest.fixture
def pin_set(e2root, monkeypatch):
    monkeypatch.setattr(parental, "PBKDF2_ROUNDS", 10)
    parental.relock()
    parental.set_pin("1234")
    parental.set_options(enabled=True)
    yield
    parental.relock()


def test_b1_disabling_parental_needs_pin(gui, pin_set, monkeypatch):
    import importlib
    from test_exp_integration import _open_sx
    settings.init_config()
    settings.section().parental_enabled.value = True
    asked = []
    monkeypatch.setattr(parental, "require_pin", lambda session, on_ok, *a, **k: asked.append(on_ok) or False)
    page = _open_sx(gui)
    page._els["parental_enabled"].value = False
    page.keySave()
    assert asked, "wyłączenie blokady bez PIN-u"
    assert parental.config()["enabled"] is True
    asked[0]()                                       # poprawny PIN -> zapis
    assert parental.config()["enabled"] is False
    importlib.import_module("PLMaker.ui_experimental")


def test_b1_bouquet_pick_needs_pin(gui, pin_set, monkeypatch):
    from test_exp_integration import _open_sx
    settings.init_config()
    settings.section().parental_enabled.value = True
    asked = []
    monkeypatch.setattr(parental, "require_pin", lambda session, on_ok, *a, **k: asked.append(on_ok) or False)
    monkeypatch.setattr(experimental, "our_bouquet_files", lambda: ["userbouquet.plmaker_live_dorosli.tv"])
    page = _open_sx(gui)
    n = len(gui.session.stack) if hasattr(gui.session, "stack") else None
    page._pickBouquets()
    assert asked
    if n is not None:
        assert len(gui.session.stack) == n         # lista bukietow dopiero po PIN-ie


def test_b2_search_hides_locked_categories(e2root, xtream_source, secrets, pin_set):
    from conftest import FakeHttp, DEFAULT_ROUTES
    c = pdata.PlayerClient(xtream_source, http=FakeHttp(routes=list(DEFAULT_ROUTES)), options=Options.defaults())
    opts = Options.defaults()
    opts.parental_enabled = True
    assert any("Doroslych" in i["name"] for i in c.search("film"))
    hidden = experimental.parental_hidden(opts)
    names = [i["name"] for i in c.search("film", hidden_category=hidden)]
    assert names and not any("Doroslych" in n for n in names)
    off = Options.defaults()
    assert experimental.parental_hidden(off) is None


def test_b2_run_search_passes_parental_filter(e2root, xtream_source, secrets, pin_set, monkeypatch):
    from conftest import FakeHttp, DEFAULT_ROUTES
    from PLMaker import ui_player, uisafe
    opts = Options.defaults()
    opts.parental_enabled = True
    client = pdata.PlayerClient(xtream_source, http=FakeHttp(routes=list(DEFAULT_ROUTES)), options=opts)
    got = []
    monkeypatch.setattr(uisafe, "open_screen", lambda *a, **k: got.append(a))
    ctx = type("Ctx", (), {"client": client, "options": opts, "store": pdata.get_store()})()
    screen = type("S", (), {"ctx": ctx, "session": object(), "crumbs": ()})()
    ui_player.run_search(screen, "film")
    loader = got[0][7]
    assert not any("Doroslych" in i["name"] for i in loader())


def test_b6_parental_lockout_grows(pin_set, monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(parental, "_now", lambda: now[0])
    lengths = []
    for _cycle in range(3):
        for _ in range(parental.MAX_FAILS):
            parental.check_pin("9999")
        lengths.append(parental.lockout_remaining())
        now[0] += lengths[-1] + 1
    assert lengths[0] == parental.LOCKOUT_S and lengths[2] > lengths[1] > lengths[0]
    assert parental.check_pin("1234")[0], parental.check_pin("1234")
    for _ in range(parental.MAX_FAILS):
        parental.check_pin("9999")
    assert parental.lockout_remaining() == parental.LOCKOUT_S          # poprawny PIN zeruje eskalacje


# ====================================================================== B3-B6 nagrywanie

from test_exp_recorder import GB, NOW, _ref, mk  # noqa: E402,F401  (fixture)


def test_b3_recorder_waits_for_unmounted_disk(mk, monkeypatch):
    make, m = mk
    r = make()
    rec = r.schedule(_ref(), NOW + 600, NOW + 1200, "Później")
    monkeypatch.setattr(compat, "media_mounted", lambda p: False)       # dysk odpiety / jeszcze niezamontowany
    m["clock"].t = rec["start"] + 5
    r.tick()
    assert not m["calls"] and r.get(rec["id"])["status"] == rmod.SCHEDULED
    monkeypatch.setattr(compat, "media_mounted", lambda p: True)
    r.tick()
    assert m["calls"]


def test_b4_disk_write_error_is_not_reconnect(tmp_path, monkeypatch):
    class BadFile(object):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def write(self, data):
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(rmod, "open", lambda *a, **k: BadFile(), raising=False)
    t = [0.0]

    def clock():
        t[0] += 1
        return t[0]

    opens = []

    def opener(u):
        opens.append(u)
        return io.BytesIO(b"\x47" * 188 * 10)

    with pytest.raises(OSError):
        rmod.stream_download("http://x/1.ts", str(tmp_path / "a.ts"), 1000, threading.Event(), clock=clock,
                             opener=opener, wait=lambda s: None)
    assert len(opens) == 1


def test_b5_eventinfo_handlers_refuse_when_disabled(e2root, monkeypatch):
    from PLMaker import epg_catchup
    said = []
    monkeypatch.setattr(epg_catchup, "_info", lambda session, text, *a, **k: said.append(text))
    monkeypatch.setattr(rmod, "get_recorder", lambda *a, **k: pytest.fail("rejestrator mimo wyłączenia"))
    monkeypatch.setattr(pdata, "load_source", lambda: pytest.fail("archiwum mimo wyłączenia"))
    ev = {"begin": NOW, "duration": 600, "name": "X", "plot": ""}
    monkeypatch.setattr(epg_catchup, "event_info", lambda e: ev)
    rmod.eventinfo_handler(object(), _ref(), object())
    epg_catchup.eventinfo_handler(object(), _ref(), object())
    assert len(said) == 2 and all("wyłączon" in s for s in said)


def test_b6_single_connection_waits_instead_of_fighting(mk):
    make, m = mk
    r = make(maxc=1, playing=999)
    rec = r.schedule(_ref(), NOW - 60, NOW + 600, "Trwa")
    assert not m["calls"] and r.get(rec["id"])["status"] == rmod.SCHEDULED
    assert any("Przełącz na nagrywany kanał" in n for n in m["notes"])


def test_b6_finished_after_stop_does_not_overwrite_list(mk, xtream_source):
    make, m = mk
    old = make()
    rec = old.schedule(_ref(), NOW + 600, NOW + 1200, "A")
    old.stopped = True                                  # zmiana ustawien: stary rejestrator zatrzymany
    new = rmod.Recorder(path=old.path, clock=m["clock"], free_bytes_fn=lambda p: 100 * GB,
                        max_conn_getter=lambda: None, playing_getter=lambda: None, notify=lambda t: None,
                        url_for=lambda r: "http://x/1.ts", downloader=lambda *a: 0,
                        source_getter=lambda: xtream_source, directory=os.path.dirname(rec["file"]))
    rec_b = new.schedule(_ref(1004), NOW + 3600, NOW + 4000, "B")
    old._finished(dict(rec, status=rmod.RECORDING), 0, None)       # spozniony watek starego rejestratora
    with open(old.path, encoding="utf-8") as f:
        ids = [r["id"] for r in json.load(f)["recordings"]]
    assert rec_b["id"] in ids


# ====================================================================== C1 watchdog: próg 2 s przy starcie

def test_c1_watchdog_short_threshold_has_start_grace(e2root, secrets, monkeypatch):
    from test_20_aj_watchdog import LIVE, Clock, Nav, Session
    from PLMaker import watchdog

    class Info(object):
        def getInfo(self, what):
            return 0                                      # jeszcze brak obrazu

    class Svc(object):
        def seek(self):
            return None

        def info(self):
            return Info()

    monkeypatch.setattr(pdata, "_active", [0])
    pdata.reset_store()
    nav = Nav()
    nav.getCurrentService = lambda: Svc() if nav.ref is not None else None
    clock = Clock()
    opts = type("O", (), {"watchdog_seconds": 2, "watchdog_first_delay": 0})()
    m = watchdog.SessionMonitor(Session(nav), options_getter=lambda: opts, clock=clock, notify=lambda t: None)
    assert m.start()
    import sys
    import types
    monkeypatch.setitem(sys.modules, "enigma", types.SimpleNamespace(
        iServiceInformation=type("ISI", (), {"sVideoWidth": 1})))
    try:
        nav.zap(LIVE)
        for _ in range(2):                               # 4 s bez obrazu (start kanalu IPTV)
            clock.t += 2
            m.tick()
        assert "stop" not in nav.calls and not m.restarting
        for _ in range(5):
            clock.t += 2
            m.tick()
        assert "stop" in nav.calls or m.restarting       # po okresie startowym straznik dziala
    finally:
        m.stop()
        pdata.reset_store()


# ====================================================================== C2/C3 napisy

def test_c2_expired_token_is_refreshed_once(tmp_path):
    from test_subtitles import SRT_PL, _client
    link = "https://www.opensubtitles.com/download/abc/sub.srt"
    routes = [("POST", "/login", [(200, {}, json.dumps({"token": "A"}).encode()),
                                  (200, {}, json.dumps({"token": "B"}).encode())]),
              ("POST", "/download", [(401, {}, b"{}"),
                                     (200, {}, json.dumps({"link": link, "remaining": 3}).encode())]),
              ("GET", "/download/abc/", (200, {}, SRT_PL.encode("utf-8")))]
    c, http = _client(routes, tmp_path, username="jan", password="Haslo!234")
    c.login()
    assert c.token == "A"
    assert os.path.isfile(c.download(7))
    assert c.token == "B"


def test_c3_gzip_bomb_rejected():
    with pytest.raises(S.SubtitleError):
        S.to_utf8(gzip.compress(b"0" * (20 * 1024 * 1024)))
    assert S.to_utf8(gzip.compress("1\n00:00:01,000 --> 00:00:02,000\nA\n".encode("utf-8"))).startswith("1")


# ====================================================================== C4/C5 pakiet i workflow

def test_c4_feed_workflow_pins_pytest():
    with open(os.path.join(ROOT, ".github", "workflows", "feed.yml"), encoding="utf-8") as f:
        text = f.read()
    for line in re.findall(r"pip install[^\n]*", text):
        assert "==" in line or "-r " in line, line


def test_c5_prerm_removes_feed_conf():
    from PLMaker import feed
    with open(os.path.join(ROOT, "packaging", "CONTROL", "prerm"), encoding="utf-8") as f:
        text = f.read()
    assert feed.CONF_PATH in text
