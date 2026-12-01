# -*- coding: utf-8 -*-
# Ponowny test kompilacji eksperymentalnej na dekoderze (Zgemma H11.S, 01.12.2026): B7 (zapas bufora),
# B10 (wybudzenie z czuwania), B13 (nagrywanie oglądanego kanału na koncie z 1 połączeniem).
# Dane syntetyczne (example.invalid, testuser/testpass). GPL-2.0-or-later
from __future__ import annotations

import os
import random
import socket
import sys
import threading
import time
import types

import pytest

from PLMaker import compat, relay, watchdog
from PLMaker import player as pdata
from PLMaker import recorder as rmod

LIVE = "5002:0:1:1:0:0:0:0:0:0:http%3a//example.invalid%3a8080/live/testuser/testpass/1001.ts:TVP 1 HD"
OTHER = "5002:0:1:2:0:0:0:0:0:0:http%3a//example.invalid%3a8080/live/testuser/testpass/1002.ts:TVN 24"
DVB = "1:0:19:1:1:1:C00000:0:0:0:"


class Ref(object):
    def __init__(self, s):
        self.s = s

    def toString(self):
        return self.s


@pytest.fixture
def fake_enigma(monkeypatch):
    mod = types.ModuleType("enigma")
    mod.eServiceReference = Ref
    monkeypatch.setitem(sys.modules, "enigma", mod)
    return mod


class Nav(object):
    def __init__(self, cur=None):
        self.cur = Ref(cur) if cur else None
        self.played = []

    def getCurrentlyPlayingServiceReference(self):
        return self.cur

    def playService(self, ref, checkParentalControl=True, forceRestart=False):
        self.played.append((ref.toString(), forceRestart))
        self.cur = ref


class Clock(object):
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def lone_relay():
    r = relay.Relay(port=0, buffer_bytes=1024 * 1024)
    assert r.start()
    yield r
    r.stop()


# ====================================================================== B7: zapas w pierscieniu

def _simulate(seconds=180.0, rate=500_000, prefill=4.0, seed=1, hiccup_every=15.0, hiccup_s=0.8):
    """Sztuczny czas: dostawca w tempie `rate` z rozrzutem +-40%, na poczatku oddaje 2 s zaleglych danych,
    co 15 s przycina sie na 0.8 s i potem nadrabia. Odtwarzacz bierze wszystko, co dostanie (najgorszy
    przypadek dla zapasu). Zwraca (sredni zapas w s, najmniejszy zapas, najmniejszy bufor odtwarzacza)."""
    rnd = random.Random(seed)
    dt = 0.02
    t = 0.0
    meter = relay.RateMeter(t)
    pacer = relay.Pacer(prefill)
    committed = pos = sent = 0
    need = prefill
    play_t0 = None
    owed = 2.0 * rate
    reserve = []
    min_player = float("inf")
    while t < seconds:
        t += dt
        if hiccup_every and (t % hiccup_every) > hiccup_every - hiccup_s:
            owed += rate * dt
            n = 0
        else:
            extra = min(owed, rate * dt * 1.5)
            owed -= extra
            n = int(rate * dt * (1 + rnd.uniform(-0.4, 0.4)) + extra)
        if n:
            committed += n
            meter.add(n, t)
        avail = committed - pos
        if need is not None:
            if avail >= need * meter.start_rate() or t >= need + 2:
                need = None
                pacer.start(t, meter.rate())
            continue
        k = pacer.allow(t, avail, meter.rate())
        if k:
            pacer.sent(k)
            pos += k
            sent += k
            if play_t0 is None:
                play_t0 = t
        if play_t0 is not None and t > play_t0 + 1:
            min_player = min(min_player, sent / float(rate) - (t - play_t0))
        if t > 60:
            reserve.append((committed - pos) / float(rate))
    return sum(reserve) / len(reserve), min(reserve), min_player


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_b7_steady_reserve_reaches_target_without_starving_player(seed):
    target = relay.Pacer(4.0).reserve_s
    assert abs(target - 2.4) < 1e-9
    avg, low, player = _simulate(seed=seed)
    # dotad (na dekoderze i w tej symulacji): 0.6-1.4 s; teraz cel ~2.4 s
    assert 0.85 * target <= avg <= 1.3 * target, avg
    assert low > 0.5, low                       # przyciecie 0.8 s nie oproznia pierscienia
    assert player > 0.5, player                 # odtwarzacz ma zawsze dane (nie glodzi)


def test_b7_reserve_follows_relay_prefill_s():
    for prefill in (2.0, 8.0):
        target = relay.Pacer(prefill).reserve_s
        avg, _low, player = _simulate(prefill=prefill, hiccup_every=0)
        assert 0.85 * target <= avg <= 1.3 * target, (prefill, avg)
        assert player > 0


def test_b7_rate_meter_ignores_reconnect_burst_and_pacer_feedback():
    m = relay.RateMeter(0.0)
    m.add(3_000_000, 0.5)          # zalegle dane po polaczeniu
    m.add(10, 1.0)
    for i in range(2, 30):
        m.add(500_000, float(i))
    assert abs(m.rate() - 500_000) < 50_000
    m.restart(30.0)
    m.add(5_000_000, 31.0)         # nadrabianie po zerwaniu nie podbija tempa wysylki
    assert abs(m.rate() - 500_000) < 50_000
    p = relay.Pacer(4.0)
    assert p.gain(0, 1000) == relay.PACE_MIN
    assert p.gain(2.4 * 1000, 1000) == pytest.approx(1.0)
    assert p.gain(100_000, 1000) == relay.PACE_MAX


# ====================================================================== B10: wybudzenie z czuwania

def _wake(r, nav, answers=None, maxc=1, last=""):
    clock = Clock()
    asked = []

    def cons():
        asked.append(clock.t)
        return answers.pop(0) if answers else None
    w = relay.WakeRezap(r, types.SimpleNamespace(nav=nav), clock=clock, max_conn_getter=lambda: maxc,
                        cons_check=cons, last_service_getter=lambda: last)
    return w, clock, asked


def _run_wake(w, clock, limit=60):
    while w.active and clock.t - w.t0 < limit:
        clock.t += w.timer.interval / 1000.0
        w.timer.fire()


def test_b10_wake_rezaps_after_panel_frees_slot(lone_relay, sync_threads, fake_enigma):
    nav = Nav(relay.make_relay_ref(LIVE, lone_relay))
    w, clock, asked = _wake(lone_relay, nav, answers=[(1, 1), (1, 1), (0, 1)])
    w.start()
    assert w.timer.interval == relay.WAKE_FIRST_S * 1000 and nav.played == []
    _run_wake(w, clock)
    assert len(nav.played) == 1 and nav.played[0][1] is True       # jeden raz, forceRestart
    assert "127.0.0.1" in nav.played[0][0]
    assert clock.t - w.t0 <= 15                                     # obraz w <= 15-20 s (prefill ~4 s)
    assert len(asked) == 3 and not w.active


def test_b10_wake_gives_up_waiting_after_30_s(lone_relay, sync_threads, fake_enigma):
    nav = Nav(relay.make_relay_ref(LIVE, lone_relay))
    w, clock, asked = _wake(lone_relay, nav, answers=[(1, 1)] * 50)
    w.start()
    _run_wake(w, clock)
    assert len(nav.played) == 1
    assert relay.WAKE_MAX_WAIT_S <= clock.t - w.t0 <= relay.WAKE_MAX_WAIT_S + relay.WAKE_POLL_S
    assert all(b - a >= 3 for a, b in zip(asked, asked[1:]))        # pytanie panelu co 3-5 s


def test_b10_wake_without_panel_answer_still_rezaps(lone_relay, fake_enigma):
    nav = Nav(relay.make_relay_ref(LIVE, lone_relay))
    clock = Clock()
    w = relay.WakeRezap(lone_relay, types.SimpleNamespace(nav=nav), clock=clock, max_conn_getter=lambda: 1,
                        cons_check=lambda: None, last_service_getter=lambda: "")
    # watek panelu nie wraca nigdy (zawieszony) - limit czasu i tak wlacza kanal
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(compat, "run_in_thread", lambda *a, **k: None)
        w.start()
        _run_wake(w, clock)
    assert len(nav.played) == 1


def test_b10_wake_multi_connection_rezaps_at_once_and_uses_last_service(lone_relay, sync_threads, fake_enigma):
    nav = Nav(None)                                   # po czuwaniu nic nie gra
    w, clock, asked = _wake(lone_relay, nav, maxc=None, last=LIVE)
    w.start()
    _run_wake(w, clock)
    assert asked == [] and len(nav.played) == 1 and nav.played[0][0] == LIVE
    assert clock.t - w.t0 == relay.WAKE_FIRST_S


def test_b10_wake_skips_when_picture_is_back_or_not_iptv(lone_relay, sync_threads, fake_enigma):
    nav = Nav(DVB)
    w, clock, _ = _wake(lone_relay, nav, maxc=None)
    w.start()
    _run_wake(w, clock)
    assert nav.played == [] and not w.active          # DVB - nie nasza sprawa
    # Enigma sama wlaczyla kanal: odtwarzacz podlaczony, dane plyna -> bez ponownego wlaczania
    nav = Nav(relay.make_relay_ref(LIVE, lone_relay))
    tok = relay.token_of(relay.unquote(nav.cur.toString().split(":")[10]))
    lone_relay._ensure_ring()
    sess = relay._Session(lone_relay, tok, "http://example.invalid/live/u/p/1001.ts")
    sess.client = relay._Client(None, 0)
    sess.last_data = time.monotonic()
    lone_relay._session = sess
    try:
        w, clock, _ = _wake(lone_relay, nav, answers=[(0, 1)])
        w.start()
        _run_wake(w, clock)
        assert nav.played == []
    finally:
        lone_relay._session = None


def test_b10_resume_reports_closed_session_and_standby_leave_starts_rezap(fake_enigma, monkeypatch):
    nav = Nav(None)
    try:
        r = relay.start(port=0, session=types.SimpleNamespace(nav=nav))
        assert r is not None
        assert r.resume() is False                     # nic nie bylo zamkniete
        r._suspended, r._closed_in_standby = True, True
        relay.on_standby_leave()
        assert relay.wake_pending()
        assert not r._suspended
    finally:
        relay.stop()
    assert not relay.wake_pending()


def test_b10_watchdog_does_not_race_wake_rezap(e2root, secrets, monkeypatch, lone_relay):
    from test_20_aj_watchdog import Clock as WClock, Nav as WNav, Session as WSession
    monkeypatch.setattr(pdata, "_active", [0])
    pdata.reset_store()
    nav = WNav()
    clock = WClock()
    m = watchdog.SessionMonitor(WSession(nav), options_getter=lambda: None, clock=clock, notify=lambda t: None,
                                max_conn_getter=lambda: 1, cons_check=False)
    assert m.start()
    fake = types.SimpleNamespace(active=True)
    monkeypatch.setattr(relay, "_wake", fake)
    try:
        nav.zap(LIVE)
        nav.pts = 5                                    # pozycja stoi = brak postepu
        for _ in range(100):                           # 200 s bez postepu
            clock.t += 2
            m.tick()
        nav.fire(m.ev["evEOF"])
        assert "stop" not in nav.calls and not m.restarting
        fake.active = False                            # przekaznik skonczyl - straznik znowu pilnuje
        for _ in range(10):
            clock.t += 2
            m.tick()
        assert "stop" in nav.calls
    finally:
        m.stop()


# ====================================================================== B13: nagrywanie na jednym polaczeniu

def _counting_upstream(rate_bps):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    srv.settimeout(0.2)
    state = {"stop": False, "conns": 0}
    pkt = bytes([0x47, 0x40, 0x00, 0x10]) + b"\xaa" * 184

    def serve(c):
        try:
            req = b""
            while b"\r\n\r\n" not in req:
                d = c.recv(4096)
                if not d:
                    return
                req += d
            state["conns"] += 1
            c.sendall(b"HTTP/1.0 200 OK\r\n\r\n")
            chunk = pkt * max(1, int(rate_bps * 0.02 / 188))
            while not state["stop"]:
                c.sendall(chunk)
                time.sleep(0.02)
        except OSError:
            pass
        finally:
            c.close()

    def loop():
        while not state["stop"]:
            try:
                c, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=serve, args=(c,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()

    def close():
        state["stop"] = True
        srv.close()
    return "http://127.0.0.1:%d/live/u/p/1003.ts" % srv.getsockname()[1], state, close


def _player(url, out, stop):
    p = url.split("/", 3)
    host, port = p[2].split(":")
    s = socket.create_connection((host, int(port)), timeout=5)
    s.sendall(("GET /%s HTTP/1.0\r\n\r\n" % p[3]).encode())
    s.settimeout(0.2)
    while not stop.is_set():
        try:
            d = s.recv(65536)
        except socket.timeout:
            continue
        if not d:
            break
        out.append(len(d))
    s.close()


def test_b13_record_watched_channel_uses_one_upstream_connection(e2root, xtream_source, secrets):
    from conftest import TEST_BASE, TEST_PASS, TEST_USER
    url, up, close = _counting_upstream(300_000)
    r = relay.Relay(port=0, buffer_bytes=4 * 1024 * 1024, prefill_s=0.5, idle_close_s=0.5, null_keepalive_s=0)
    assert r.start()
    stop = threading.Event()
    got = []
    try:
        tok = r.register(url)
        t = threading.Thread(target=_player, args=(r.url_for(tok), got, stop), daemon=True)
        t.start()
        time.sleep(1.0)
        assert up["conns"] == 1

        def forbidden(*a):
            raise AssertionError("drugie polaczenie do dostawcy")
        opts = types.SimpleNamespace(recorder_pad_before=0, recorder_pad_after=0, recorder_backend="plmaker")
        rec = rmod.Recorder(path=os.path.join(e2root, "rec.json"), options=opts, url_for=lambda rr: url,
                            downloader=forbidden, free_bytes_fn=lambda p: 100 * 1024 ** 3,
                            max_conn_getter=lambda: 1, playing_getter=lambda: 1003, notify=lambda t: None,
                            source_getter=lambda: xtream_source, directory=os.path.join(e2root, "movie"),
                            relay_getter=lambda: r)
        ref = "5002:0:1:0:0:0:0:0:0:0:%s:TVP Info" % (
            "%s/live/%s/%s/1003.ts" % (TEST_BASE, TEST_USER, TEST_PASS)).replace(":", "%3a")
        now = int(time.time())
        item = rec.schedule(ref, now - 10, now + 3, "Audycja")
        deadline = time.monotonic() + 15
        while rec.get(item["id"])["status"] == rmod.RECORDING and time.monotonic() < deadline:
            time.sleep(0.1)
        done = rec.get(item["id"])
        assert done["status"] == rmod.DONE, done
        assert os.path.getsize(done["file"]) > 50_000
        assert up["conns"] == 1                        # jedno polaczenie przez caly czas ogladania i nagrywania
        n0 = sum(got)
        time.sleep(0.5)
        assert sum(got) > n0                           # odtwarzacz dalej dostaje obraz
    finally:
        stop.set()
        r.stop()
        close()


def test_b13_recording_session_survives_player_leaving_and_standby(lone_relay):
    lone_relay._ensure_ring()
    tok = lone_relay.register("http://example.invalid/live/u/p/1001.ts")
    sess = relay._Session(lone_relay, tok, "http://example.invalid/live/u/p/1001.ts")
    lone_relay._session = sess
    sink = sess.add_sink()
    try:
        sess.idle_since = time.monotonic() - 100
        lone_relay._idle_check()
        assert lone_relay._session is sess               # brak odtwarzacza, ale trwa nagrywanie
        assert lone_relay.suspend() is False and lone_relay._session is sess
        # odtwarzacz z bukietu (inny adres tego samego kanalu) dolacza do tego samego polaczenia
        tok2 = lone_relay.register("http://other.invalid:80/live/u/p/1001.m2ts")
        assert lone_relay._session_for(tok2) is sess
    finally:
        sess.remove_sink(sink)
        lone_relay._session = None


def test_b13_zap_warning_logic(lone_relay):
    lone_relay._ensure_ring()
    url = "http://example.invalid:8080/live/testuser/testpass/1001.ts"
    tok = lone_relay.register(url)
    sess = relay._Session(lone_relay, tok, url)
    lone_relay._session = sess
    try:
        assert not relay.zap_breaks_recording(OTHER, lone_relay, max_conn=1)      # nie nagrywa
        sink = sess.add_sink()
        assert relay.zap_breaks_recording(OTHER, lone_relay, max_conn=1)
        assert relay.zap_breaks_recording(relay.make_relay_ref(OTHER, lone_relay), lone_relay, max_conn=1)
        assert not relay.zap_breaks_recording(OTHER, lone_relay, max_conn=2)      # konto z kilkoma polaczeniami
        assert not relay.zap_breaks_recording(LIVE, lone_relay, max_conn=1)       # ten sam kanal
        assert not relay.zap_breaks_recording(relay.make_relay_ref(LIVE, lone_relay), lone_relay, max_conn=1)
        assert not relay.zap_breaks_recording(DVB, lone_relay, max_conn=1)        # DVB nie zajmuje konta
        vod = OTHER.replace("/live/", "/movie/").replace("1002.ts", "77.mkv")
        assert relay.zap_breaks_recording(vod, lone_relay, max_conn=1)            # film = drugie polaczenie
        sess.remove_sink(sink)
        assert not relay.zap_breaks_recording(OTHER, lone_relay, max_conn=1)
    finally:
        lone_relay._session = None


def test_b13_zap_hook_asks_before_breaking_recording(fake_enigma, monkeypatch):
    nav = Nav(None)
    answers = []
    texts = []
    monkeypatch.setattr(relay, "_defer", lambda fn: fn())
    monkeypatch.setattr(relay, "_confirm", lambda s, text, cb: (texts.append(text), cb(answers.pop(0))))
    monkeypatch.setattr(relay, "_max_conn", lambda: 1)
    try:
        r = relay.start(port=0, session=types.SimpleNamespace(nav=nav))
        r._ensure_ring()
        url = "http://example.invalid:8080/live/testuser/testpass/1001.ts"
        sess = relay._Session(r, r.register(url), url)
        r._session = sess
        sink = sess.add_sink()
        answers.append(False)
        nav.playService(Ref(OTHER))
        assert nav.played == [] and texts == [relay.ZAP_WARN]                     # NIE: zostaje nagrywany kanal
        assert "konto ma 1 połączenie" in relay.ZAP_WARN
        nav.playService(Ref(LIVE))                                                 # ten sam kanal - bez pytania
        assert len(nav.played) == 1 and len(texts) == 1
        answers.append(True)
        nav.playService(Ref(OTHER))                                                # TAK: przelacza
        assert len(nav.played) == 2 and "127.0.0.1" in nav.played[1][0] and len(texts) == 2
        nav.playService(Ref(DVB))
        assert nav.played[-1][0] == DVB and len(texts) == 2
        sess.remove_sink(sink)
        r._session = None
    finally:
        relay.stop()


def test_b13_recorder_without_relay_or_other_channel_unchanged(e2root, xtream_source, sync_threads, secrets,
                                                               lone_relay):
    calls = []

    def down(u, p, s, c):
        calls.append(u)
        return 0
    rec = rmod.Recorder(path=os.path.join(e2root, "rec.json"), url_for=lambda rr: "http://x.invalid/live/u/p/7.ts",
                        downloader=down, free_bytes_fn=lambda p: 100 * 1024 ** 3, max_conn_getter=lambda: 2,
                        playing_getter=lambda: None, notify=lambda t: None, source_getter=lambda: xtream_source,
                        directory=os.path.join(e2root, "movie"), relay_getter=lambda: None)
    item = {"sid": 7, "file": os.path.join(e2root, "movie", "a.ts")}
    assert rec._relay_tee(item, "http://x.invalid/live/u/p/7.ts", 2, down) is None     # bez przekaznika
    lone_relay._ensure_ring()
    lone_relay._session = relay._Session(lone_relay, lone_relay.register("http://x.invalid/live/u/p/8.ts"),
                                         "http://x.invalid/live/u/p/8.ts")
    try:
        rec.relay_getter = lambda: lone_relay
        # przekaznikiem gra inny kanal: konto z kilkoma polaczeniami - wlasne polaczenie, jak dotad
        assert rec._relay_tee(item, "http://x.invalid/live/u/p/7.ts", 2, down) is None
        lone_relay._session = None
        # nic nie gra przez przekaznik - nagrywanie przez przekaznik (potem odtwarzacz dolaczy)
        assert rec._relay_tee(item, "http://x.invalid/live/u/p/7.ts", 1, down) is not None
    finally:
        lone_relay._session = None
