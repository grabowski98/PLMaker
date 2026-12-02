# -*- coding: utf-8 -*-
# Audyt relay-watchdog (02.12.2026): konto z 1 połączeniem, nagrywanie przez przekaźnik (B13) a film po „Tak”,
# strażnik czekający na własne połączenie przekaźnika, przejęcie bezczynnej sesji, wyścig z potwierdzonym zapem,
# wpis timera Enigmy po restarcie. Dane syntetyczne (example.invalid, 127.0.0.1:9). GPL-2.0-or-later
from __future__ import annotations

import json
import os
import sys
import threading
import time
import types

import pytest

from PLMaker import compat, relay
from PLMaker import recorder as rmod
from test_exp_box_fixes2 import LIVE, OTHER, Nav, Ref, fake_enigma, lone_relay  # noqa: F401 - fikstury
from test_review2_watchdog_max1 import _make, _plays, _wait

U1001 = "http://127.0.0.1:9/live/u/p/1001.ts"
U1002 = "http://127.0.0.1:9/live/u/p/1002.ts"
VOD = OTHER.replace("/live/", "/movie/").replace("1002.ts", "77.mkv")


# ====================================================================== film po „Tak” zwalnia połączenie nagrania

def test_vod_after_yes_preempts_recording_session(fake_enigma, monkeypatch, tmp_path):  # noqa: F811
    nav = Nav(None)
    monkeypatch.setattr(relay, "_defer", lambda fn: fn())
    monkeypatch.setattr(relay, "_confirm", lambda s, text, cb: cb(True))
    monkeypatch.setattr(relay, "_max_conn", lambda: 1)
    try:
        r = relay.start(port=0, session=types.SimpleNamespace(nav=nav))
        r._ensure_ring()
        url = "http://example.invalid:8080/live/testuser/testpass/1001.ts"
        tok = r.register(url)
        sess = relay._Session(r, tok, url)
        r._session = sess
        cancel = threading.Event()
        out = []
        th = threading.Thread(target=lambda: out.append(
            r.tee_download(tok, str(tmp_path / "a.ts"), time.time() + 60, cancel, fallback=None)), daemon=True)
        th.start()
        deadline = time.time() + 3
        while not relay._has_sinks(sess) and time.time() < deadline:
            time.sleep(0.02)
        assert r.recording_url() is not None
        nav.playService(Ref(VOD))                                                  # film, odpowiedź „Tak”
        assert nav.played and nav.played[-1][0] == VOD
        th.join(3.0)
        assert not th.is_alive()                                                   # nagranie przerwane
        assert sess.stopped and r._session is None and r.recording_url() is None
        assert r.tee_token(1001, url, take_idle=True) is None                      # bez nowego połączenia
        cancel.set()
    finally:
        relay.stop()


def test_preempted_tee_download_skips_fallback(lone_relay, tmp_path):  # noqa: F811
    lone_relay._ensure_ring()
    tok = lone_relay.register(U1001)
    sess = relay._Session(lone_relay, tok, U1001)
    lone_relay._session = sess
    used = []
    cancel = threading.Event()
    th = threading.Thread(target=lambda: lone_relay.tee_download(
        tok, str(tmp_path / "a.ts"), time.time() + 60, cancel,
        fallback=lambda p, s, c: used.append(1) or 0), daemon=True)
    th.start()
    deadline = time.time() + 3
    while not relay._has_sinks(sess) and time.time() < deadline:
        time.sleep(0.02)
    assert lone_relay.preempt_recording()
    th.join(3.0)
    assert not th.is_alive() and used == [] and lone_relay._session is None
    cancel.set()


def test_recorder_max1_waits_instead_of_own_connection_while_relay_busy(e2root, xtream_source, monkeypatch,
                                                                        secrets, lone_relay):  # noqa: F811
    calls = []
    monkeypatch.setattr(compat, "run_in_thread", lambda fn, *a, **kw: calls.append(fn))     # bez prawdziwego zapisu
    lone_relay._preempt_until = time.monotonic() + 30                              # film po „Tak”
    now = [int(time.time())]
    rec = rmod.Recorder(path=os.path.join(e2root, "rec.json"), url_for=lambda rr: U1001,
                        downloader=lambda u, p, s, c: calls.append(u) or 0, clock=lambda: now[0],
                        free_bytes_fn=lambda p: 100 * 1024 ** 3, max_conn_getter=lambda: 1,
                        playing_getter=lambda: None, notify=lambda t: None, source_getter=lambda: xtream_source,
                        directory=os.path.join(e2root, "movie"), relay_getter=lambda: lone_relay)
    item = rec.schedule(LIVE, now[0] + 120, now[0] + 900, "N")
    now[0] += 120
    rec.tick()
    assert calls == [] and rec.get(item["id"])["status"] == rmod.SCHEDULED


# ====================================================================== strażnik: połączenie trzyma przekaźnik

@pytest.fixture
def wd(e2root, secrets, monkeypatch, sync_threads, lone_relay):  # noqa: F811
    monkeypatch.setattr(relay, "_relay", lone_relay)
    monkeypatch.setitem(sys.modules, "PLMaker.relay", relay)    # wczesniejsze testy potrafia przeladowac modul
    lone_relay._ensure_ring()
    made = []

    def f(rec_url, cons_side=None, **kw):
        url = "http://example.invalid:8080/live/testuser/testpass/1001.ts"
        sess = relay._Session(lone_relay, lone_relay.register(rec_url), rec_url)
        sink = sess.add_sink()
        made.append((sess, sink))
        if cons_side is None:
            lone_relay._session = sess
        t = _make(e2root, monkeypatch, max_conn=1, cons=[(1, 1)] * 50, **kw)
        if cons_side is not None:
            inner = t.m._cons_check

            def cc(o):
                lone_relay._session = sess                 # przekaźnik połączył się w trakcie zapytania
                return inner(o)
            t.m._cons_check = cc
        t.nav.zap(relay.make_relay_ref(LIVE, lone_relay))
        assert t.m.info and t.m.info.get("relay") and url == t.m.info["url"]
        made.append(t)
        return t
    yield f
    for x in made:
        if isinstance(x, tuple):
            x[0].remove_sink(x[1])
        else:
            x.m.stop()
    lone_relay._session = None


def test_watchdog_replays_at_once_when_relay_records_same_channel(wd):
    t = wd("http://other.invalid/live/testuser/testpass/1001.m2ts")
    t.nav.fire(t.m.ev["evEOF"])
    _wait(t)
    assert len(_plays(t)) == 1 and t.checks == [] and not t.m.gave_up


def test_watchdog_replays_when_relay_connects_during_cons_query(wd):
    t = wd("http://example.invalid:8080/live/testuser/testpass/1001.ts", cons_side=True)
    t.nav.fire(t.m.ev["evEOF"])
    _wait(t)
    assert len(t.checks) == 1 and len(_plays(t)) == 1 and not t.m.gave_up


def test_watchdog_still_waits_when_relay_records_other_channel(wd):
    t = wd("http://example.invalid:8080/live/testuser/testpass/1002.ts")
    t.nav.fire(t.m.ev["evEOF"])
    _wait(t)
    assert len(t.checks) == 1 and _plays(t) == []


# ====================================================================== bezczynna sesja innego kanału

def test_tee_takes_idle_session_only_on_single_connection(lone_relay):  # noqa: F811
    lone_relay._ensure_ring()
    idle = relay._Session(lone_relay, lone_relay.register(U1001), U1001)
    lone_relay._session = idle
    try:
        assert lone_relay.tee_token(1002, U1002) is None                           # kilka połączeń: jak dotąd
        tok = lone_relay.tee_token(1002, U1002, take_idle=True)
        assert tok
        assert lone_relay._tee_session(tok) == (None, True)
        sess, taken = lone_relay._tee_session(tok, take_idle=True)
        assert sess is not None and not taken and idle.stopped
        assert lone_relay._session is sess and relay.same_stream(sess.url, U1002)
    finally:
        lone_relay._session = None


def test_tee_download_takes_idle_only_before_first_attach(lone_relay, tmp_path):  # noqa: F811
    calls = []

    class FS(object):
        stopped, dead = True, False

        def add_sink(self):
            return object()

        def feed_sink(self, *a):
            return 0

        def remove_sink(self, k):
            pass

    answers = [(FS(), False), (None, True)]

    def ts(token, take_idle=False):
        calls.append(take_idle)
        return answers.pop(0)
    lone_relay._tee_session = ts
    lone_relay.tee_download("t", str(tmp_path / "a.ts"), time.time() + 60, threading.Event(), take_idle=True)
    assert calls == [True, False]


def test_recorder_max1_uses_relay_despite_idle_other_session(e2root, xtream_source, secrets,
                                                             lone_relay):  # noqa: F811
    rec = rmod.Recorder(path=os.path.join(e2root, "rec.json"), url_for=lambda rr: U1002,
                        downloader=lambda u, p, s, c: 0, free_bytes_fn=lambda p: 100 * 1024 ** 3,
                        max_conn_getter=lambda: 1, playing_getter=lambda: None, notify=lambda t: None,
                        source_getter=lambda: xtream_source, directory=os.path.join(e2root, "movie"),
                        relay_getter=lambda: lone_relay)
    lone_relay._ensure_ring()
    lone_relay._session = relay._Session(lone_relay, lone_relay.register(U1001), U1001)
    try:
        item = {"sid": 1002, "file": os.path.join(e2root, "movie", "a.ts")}
        assert rec._relay_tee(item, U1002, 1, None) is not None
        assert rec._relay_tee(item, U1002, 2, None) is None                       # kilka połączeń: bez zmian
    finally:
        lone_relay._session = None


# ====================================================================== wyścig: nagranie nie zamyka nowego kanału

def test_sink_never_closes_live_session_of_other_channel(lone_relay):  # noqa: F811
    lone_relay._ensure_ring()
    z = relay._Session(lone_relay, lone_relay.register(U1002), U1002)
    z.client = relay._Client(None, 0)
    lone_relay._session = z
    try:
        assert lone_relay._session_for(lone_relay.register(U1001), for_sink=True) is None
        assert lone_relay._session is z and not z.stopped
        assert lone_relay._tee_session(lone_relay.register(U1001)) == (None, True)
        lone_relay._session = None
        sess = lone_relay._session_for(lone_relay.register(U1001), for_sink=True)
        assert sess is not None and relay.same_stream(sess.url, U1001)
    finally:
        lone_relay._session = None


# ====================================================================== timer Enigmy po restarcie

class _Native(object):
    def __init__(self):
        self.st = "running"

    def state(self, r):
        return self.st


def test_native_recording_not_stuck_interrupted_after_restart(e2root):
    t0 = 1764500000
    path = os.path.join(e2root, "rec.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "recordings": [
            {"id": "n1", "backend": "native", "status": "recording", "start": t0, "end": t0 + 600, "sid": 7,
             "name": "N", "channel": "C", "file": os.path.join(e2root, "movie", "n.ts")},
            {"id": "n2", "backend": "native", "status": "interrupted", "start": t0, "end": t0 + 600, "sid": 8,
             "name": "M", "channel": "C", "file": os.path.join(e2root, "movie", "m.ts")}]}, f)
    nat = _Native()
    now = [t0 + 60]
    rec = rmod.Recorder(path=path, native=nat, clock=lambda: now[0], free_bytes_fn=lambda p: 100 * 1024 ** 3,
                        max_conn_getter=lambda: 1, playing_getter=lambda: None, notify=lambda t: None,
                        directory=os.path.join(e2root, "movie"), relay_getter=lambda: None)
    rec.tick(now[0])
    assert rec.get("n1")["status"] == rmod.RECORDING
    assert rec.get("n2")["status"] == rmod.RECORDING                               # wpis ze starszej wersji
    nat.st = "done"
    now[0] = t0 + 700
    rec.tick(now[0])
    assert rec.get("n1")["status"] == rmod.DONE and rec.get("n2")["status"] == rmod.DONE
