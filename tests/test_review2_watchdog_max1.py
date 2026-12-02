# -*- coding: utf-8 -*-
# 2.0: test na dekoderze - konto z max_connections=1, urwany kanal na zywo (GPL-2.0-or-later)
# Panel liczy jeszcze stare polaczenie, wiec szybkie proby dostaja od razu EOF. Straznik czeka 10, 15, 20, 30... s
# przez 5 minut, przy max=1 pyta panel o active_cons (raz na probe), komunikaty bez przejmowania pilota.
from __future__ import annotations

import json
import logging
import os
import sys
import types

import pytest

from conftest import TEST_PASS, TEST_USER
from PLMaker import compat, downloads, streamtest, watchdog
from PLMaker import player as pdata
from test_20_aj_watchdog import DVB, LIVE, LIVE2, MOVIE, Clock, Nav, Session, _run


def _make(e2root, monkeypatch, max_conn=None, cons=None, opts=None):
    monkeypatch.setattr(pdata, "_active", [0])
    pdata.reset_store()
    nav = Nav()
    clock = Clock()
    notes = []
    checks = []

    def cons_check(options):
        checks.append(options)
        return cons.pop(0) if cons else None

    m = watchdog.SessionMonitor(Session(nav), options_getter=lambda: opts, clock=clock, notify=notes.append,
                                max_conn_getter=lambda: max_conn, cons_check=cons_check)
    assert m.start()
    return type("M", (), {"m": m, "nav": nav, "clock": clock, "notes": notes, "checks": checks})


@pytest.fixture
def make(e2root, secrets, monkeypatch, sync_threads):
    made = []

    def _f(**kw):
        t = _make(e2root, monkeypatch, **kw)
        made.append(t)
        return t
    yield _f
    for t in made:
        t.m.stop()
    pdata.reset_store()


def _plays(t):
    return [c for c in t.nav.calls if isinstance(c, tuple) and c[0] == "play"]


def _wait(t):
    """Uplyw przerwy przed proba i wywolanie timera."""
    t.clock.t += t.m.restart_timer.interval / 1000.0
    t.m.restart_timer.fire()


def test_delay_schedule_fake_clock(make):
    t = make()
    assert [t.m.live_delay_s(n) for n in range(1, 8)] == [10, 15, 20, 30, 30, 30, 30]
    t.m._options_getter = lambda: type("O", (), {"watchdog_first_delay": 20, "watchdog_max_minutes": 2})()
    t.m._loadOptions()
    assert [t.m.live_delay_s(n) for n in range(1, 5)] == [20, 20, 20, 30]
    assert t.m.max_minutes == 2


def test_first_retry_after_10s_not_immediately(make):
    t = make()
    t.nav.zap(LIVE)
    t.nav.fire(t.m.ev["evEOF"])
    assert t.m.restarting and t.m.restart_timer.isActive()
    assert t.m.restart_timer.interval == 10000
    assert _plays(t) == []
    assert t.notes == ["Strumień przerwany – wznawiam za 10 s…"]


def test_gives_up_after_max_minutes_and_says_so(make, caplog):
    caplog.set_level(logging.INFO)
    t = make(opts=type("O", (), {"watchdog_max_minutes": 1})())
    t.nav.zap(LIVE)
    start = t.clock.t
    for _ in range(20):
        t.nav.fire(t.m.ev["evEOF"])               # kazda proba od razu EOF (panel liczy stare polaczenie)
        if not t.m.restarting:
            break
        _wait(t)
    assert t.m.gave_up and not t.m.restarting
    assert t.clock.t - start <= 60
    assert len(_plays(t)) == 3                    # 10 + 15 + 20 = 45 s; nastepna (30 s) przekroczylaby minute
    assert t.notes[-1].startswith("Nie udało się wznowić")
    t.nav.fire(t.m.ev["evEOF"])
    assert not t.m.restarting                     # po rezygnacji nic wiecej
    text = caplog.text
    assert "koniec prob" in text
    assert TEST_PASS not in text and TEST_USER not in text and "example.invalid" not in text


def test_user_retunes_after_give_up_starts_new_series(make):
    t = make(opts=type("O", (), {"watchdog_max_minutes": 1})())
    t.nav.zap(LIVE)
    for _ in range(20):
        t.nav.fire(t.m.ev["evEOF"])
        if not t.m.restarting:
            break
        _wait(t)
    assert t.m.gave_up
    t.nav.zap(LIVE)                               # uzytkownik sam wlacza ten sam kanal
    assert not t.m.gave_up
    t.nav.fire(t.m.ev["evEOF"])
    assert t.m.restarting and t.m.restart_timer.interval == 10000


def test_resumed_notice_after_stable_picture(make):
    t = make()
    t.nav.zap(LIVE)
    t.nav.fire(t.m.ev["evEOF"])
    _wait(t)
    assert _plays(t) == [("play", LIVE, True)]
    t.nav.pts = 10
    _run(t, 8, pts_step=2)
    assert t.notes[-1] == "Wznowiono"
    assert t.notes.count("Wznowiono") == 1
    _run(t, 10, pts_step=2)
    assert t.notes.count("Wznowiono") == 1


def test_eof_soon_after_resume_continues_series(make):
    """Urwanie w ciagu minuty po wznowieniu - dalej ta sama seria (dluzsza przerwa), bez nieskonczonej petli."""
    t = make()
    t.nav.zap(LIVE)
    t.nav.fire(t.m.ev["evEOF"])
    _wait(t)
    t.nav.pts = 10
    _run(t, 8, pts_step=2)
    t.nav.fire(t.m.ev["evEOF"])
    assert t.m.restart_timer.interval == 15000


def test_zap_during_wait_cancels_immediately(make):
    t = make()
    t.nav.zap(LIVE)
    t.nav.fire(t.m.ev["evEOF"])
    _wait(t)
    t.nav.fire(t.m.ev["evEOF"])
    assert t.m.restarting
    t.nav.zap(LIVE2)
    assert not t.m.restarting and not t.m.restart_timer.isActive()
    assert t.m.attempt == 0 and t.m.refstr == LIVE2
    t.m.restart_timer.fire()                      # zalegly timer - nic nie robi
    assert _plays(t) == [("play", LIVE, True)]


def test_other_service_opened_during_wait_cancels(make):
    t = make()
    t.nav.zap(LIVE)
    t.nav.fire(t.m.ev["evEOF"])
    t.nav.zap(DVB)                                # np. kanal satelitarny albo inny odtwarzacz
    assert not t.m.restarting
    t.m.restart_timer.fire()
    assert _plays(t) == []


def test_max1_movie_uses_long_series(make):
    t = make(max_conn=1)
    t.nav.zap(MOVIE)
    t.nav.length = 6000
    t.nav.pts = 600
    _run(t, 4, pts_step=2)
    _run(t, 12)
    assert t.m.restarting and t.m.restart_timer.interval == 10000


def test_max1_checks_active_cons_once_per_try_and_waits_longer(make, caplog):
    caplog.set_level(logging.INFO)
    t = make(max_conn=1, cons=[(1, 1), (0, 1)])
    t.nav.zap(LIVE)
    t.nav.fire(t.m.ev["evEOF"])
    _wait(t)                                      # panel: 1 z 1 - nie gramy, czekamy na wolne miejsce
    assert len(t.checks) == 1 and _plays(t) == []
    # B10 (01.12.2026): czekanie na wolne polaczenie nie zuzywa proby - ponowne pytanie po SLOT_WAIT_S
    assert t.m.restarting and t.m.restart_timer.interval == watchdog.SLOT_WAIT_S * 1000
    assert t.m.attempt == 1
    _wait(t)                                      # panel: 0 z 1 - gramy
    assert len(t.checks) == 2
    assert _plays(t) == [("play", LIVE, True)]
    assert "na wolne miejsce" in caplog.text


def test_max1_check_failure_still_plays(make):
    t = make(max_conn=1, cons=[])
    t.nav.zap(LIVE)
    t.nav.fire(t.m.ev["evEOF"])
    _wait(t)
    assert len(t.checks) == 1 and _plays(t) == [("play", LIVE, True)]


def test_max1_check_never_answers_still_plays_after_timeout(make, monkeypatch):
    """30.11.2026 na dekoderze: watek sprawdzenia nie wrocil - straznik czekal bez konca z czarnym ekranem."""
    t = make(max_conn=1)
    pending = []
    monkeypatch.setattr(compat, "run_in_thread",
                        lambda fn, *a, on_done=None, on_error=None, **kw: pending.append(on_done))
    t.nav.zap(LIVE)
    t.nav.fire(t.m.ev["evEOF"])
    _wait(t)                                      # przerwa 10 s -> pytanie panelu (bez odpowiedzi)
    assert len(pending) == 1 and _plays(t) == []
    assert t.m.restart_timer.isActive() and t.m.restart_timer.interval == watchdog.CONS_TIMEOUT_S * 1000
    _wait(t)                                      # limit czasu odpowiedzi - gramy mimo braku odpowiedzi
    assert _plays(t) == [("play", LIVE, True)]
    pending[0]((1, 1))                            # spozniona odpowiedz niczego juz nie zmienia
    assert _plays(t) == [("play", LIVE, True)]


def test_max1_check_result_after_zap_is_ignored(make, monkeypatch):
    t = make(max_conn=1)
    pending = []
    monkeypatch.setattr(compat, "run_in_thread",
                        lambda fn, *a, on_done=None, on_error=None, **kw: pending.append(on_done))
    t.nav.zap(LIVE)
    t.nav.fire(t.m.ev["evEOF"])
    _wait(t)
    assert len(pending) == 1
    t.nav.zap(LIVE2)
    pending[0]((0, 1))                            # odpowiedz panelu po zmianie kanalu
    assert _plays(t) == []


def test_no_check_without_max1(make):
    t = make(max_conn=3)
    t.nav.zap(LIVE)
    t.nav.fire(t.m.ev["evEOF"])
    _wait(t)
    assert t.checks == [] and _plays(t) == [("play", LIVE, True)]


def test_vod_without_max1_keeps_short_series(make):
    t = make(max_conn=None)
    t.nav.zap(MOVIE)
    t.nav.length = 6000
    t.nav.pts = 600
    _run(t, 4, pts_step=2)
    _run(t, 12)
    assert t.m.restart_timer.interval == 3000


# ---------------------------------------------------------------- komunikat bez przejmowania pilota

def test_toast_is_non_modal_dialog(monkeypatch):
    calls = []

    class MessageBox(object):
        TYPE_INFO = 1

    class Dlg(object):
        def show(self):
            calls.append("show")

        def hide(self):
            calls.append("hide")

    class Sess(object):
        def instantiateDialog(self, cls, **kw):
            calls.append(("inst", cls, kw))
            return Dlg()

        def deleteDialog(self, dlg):
            calls.append("delete")

        def open(self, *a, **kw):                  # modalne okno - nie wolno
            raise AssertionError("session.open")

    mod = types.ModuleType("Screens.MessageBox")
    mod.MessageBox = MessageBox
    monkeypatch.setitem(sys.modules, "Screens.MessageBox", mod)
    toast = watchdog._Toast(Sess())
    toast("Strumień przerwany – wznawiam za 10 s…")
    inst = calls[0]
    assert inst[0] == "inst" and inst[2]["enable_input"] is False and inst[2]["timeout"] == -1
    assert calls[1] == "show" and toast.timer.isActive()
    toast.timer.fire()
    assert calls[-2:] == ["hide", "delete"] and toast.dlg is None


def test_default_notify_is_toast():
    m = watchdog.SessionMonitor(Session(Nav()))
    assert isinstance(m._notify, watchdog._Toast)


# ---------------------------------------------------------------- drugie polaczenie przy max=1

def _state(e2root, max_conn):
    p = compat.path(compat.DATA_DIR + "/state.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"account": {"max_connections": max_conn, "active_cons": 0}}, f)


def test_cached_max_connections_from_state(e2root):
    assert watchdog.cached_max_connections() is None
    _state(e2root, 1)
    assert watchdog.cached_max_connections() == 1
    _state(e2root, "2")
    assert watchdog.cached_max_connections() == 2


def test_single_connection_busy_only_when_playing(e2root, monkeypatch):
    _state(e2root, 1)
    monkeypatch.setattr(watchdog, "_monitor", None)
    assert not watchdog.single_connection_busy()
    monkeypatch.setattr(watchdog, "_monitor", type("M", (), {"info": {"kind": "live"}})())
    assert watchdog.single_connection_busy()
    _state(e2root, 2)
    assert not watchdog.single_connection_busy()


def test_streamtest_does_not_open_stream_when_single_connection_busy():
    probes = []
    ch = type("C", (), {"stream_url": "http://x/live/u/p/1.ts", "stream_id": 1})()
    state = streamtest.run([[ch, ch]], None, {}, probe_fn=lambda h, u: probes.append(u) or {"ok": True},
                           busy=lambda: True)
    assert probes == [] and state[streamtest.STATE_KEY]["tested"] == 0
    streamtest._cancel.clear()
    state = streamtest.run([[ch]], None, {}, probe_fn=lambda h, u: probes.append(u) or {"ok": True},
                           busy=lambda: False)
    assert len(probes) == 1


def test_streamtest_skips_during_iptv_recording_on_single_connection(e2root, monkeypatch):
    # Audyt provider: nic nie gra (czuwanie / satelita), ale trwa nagrywanie IPTV - test strumieni otwieral
    # kilkadziesiat polaczen na koncie z 1 polaczeniem (urwane nagranie albo wersje "nie dziala")
    _state(e2root, 1)
    monkeypatch.setattr(watchdog, "_monitor", None)
    rel = type("R", (), {"running": True, "url": "http://h/live/u/p/1.ts",
                         "recording_url": lambda self: self.url})()
    monkeypatch.setitem(sys.modules, "PLMaker.relay", types.SimpleNamespace(get_relay=lambda: rel))
    probes = []
    ch = type("C", (), {"stream_url": "http://x/live/u/p/1.ts", "stream_id": 1})()
    streamtest._cancel.clear()
    state = streamtest.run([[ch, ch]], None, {}, probe_fn=lambda h, u: probes.append(u) or {"ok": True})
    assert probes == [] and state[streamtest.STATE_KEY]["tested"] == 0
    streamtest._cancel.clear()
    rel.url = None                                            # nagranie sie skonczylo
    assert not watchdog.single_connection_busy()
    # rejestrator PLMaker (wlasne polaczenie) w trakcie nagrania
    rec = types.SimpleNamespace(RECORDING="recording",
                                _recorder=types.SimpleNamespace(list=lambda: [{"status": "recording"}]))
    monkeypatch.setitem(sys.modules, "PLMaker.recorder", rec)
    assert watchdog.single_connection_busy()
    _state(e2root, 2)
    assert not watchdog.single_connection_busy()               # konto z 2 polaczeniami - test moze isc


def test_native_iptv_recording_flag_set_in_gui_tick(e2root, monkeypatch):
    # Audyt provider: timer nagrywania Enigmy czytany tylko w watku GUI (eTimer), watek testu czyta flage
    _state(e2root, 1)
    monkeypatch.setattr(watchdog, "_monitor", None)
    monkeypatch.setitem(sys.modules, "PLMaker.relay", None)
    monkeypatch.setitem(sys.modules, "PLMaker.recorder", None)
    entry = types.SimpleNamespace(state=2, service_ref=LIVE)
    nav = Nav()
    nav.RecordTimer = types.SimpleNamespace(timer_list=[entry])
    m = watchdog.SessionMonitor(Session(nav), options_getter=lambda: None, clock=Clock(), notify=lambda t: None)
    try:
        assert m.start() and m.rec_timer.isActive()
        assert watchdog.iptv_recording() and watchdog.single_connection_busy()
        entry.service_ref = DVB                                # nagrywanie satelity - nie zajmuje konta IPTV
        m.rec_timer.fire()
        assert not watchdog.iptv_recording()
        entry.service_ref, entry.state = LIVE, 0               # timer IPTV dopiero czeka
        m.rec_timer.fire()
        assert not watchdog.iptv_recording()
        entry.state = 2
        m.rec_timer.fire()
        assert watchdog.iptv_recording()
    finally:
        m.stop()
    assert not watchdog.iptv_recording() and not m.rec_timer.isActive()


def test_native_recording_flag_survives_zap_to_dvb_and_standby(e2root, monkeypatch):
    # Audyt przeglad: _evaluate przy kanale spoza IPTV (DVB, czuwanie = brak uslugi) wola _stopTimers - rec_timer
    # tez stawal i flaga zostawala na stale (test strumieni w tle mylil sie do restartu Enigmy)
    _state(e2root, 1)
    monkeypatch.setattr(watchdog, "_monitor", None)
    monkeypatch.setitem(sys.modules, "PLMaker.relay", None)
    monkeypatch.setitem(sys.modules, "PLMaker.recorder", None)
    entry = types.SimpleNamespace(state=0, service_ref=LIVE)
    nav = Nav(LIVE2)
    nav.RecordTimer = types.SimpleNamespace(timer_list=[entry])
    m = watchdog.SessionMonitor(Session(nav), options_getter=lambda: None, clock=Clock(), notify=lambda t: None)
    try:
        assert m.start() and m.rec_timer.isActive()
        nav.zap(DVB)                                           # przejscie na satelite
        nav.zap(None)                                          # czuwanie: nic nie gra
        assert m.rec_timer.isActive()
        entry.state = 2                                        # timer Enigmy zaczyna nagrywac IPTV w tle
        m.rec_timer.fire()
        assert watchdog.iptv_recording() and watchdog.single_connection_busy()
        entry.state = 3                                        # koniec nagrania
        m.rec_timer.fire()
        assert not watchdog.iptv_recording()
    finally:
        m.stop()
    assert not m.rec_timer.isActive()


def test_download_warns_on_single_connection(e2root, monkeypatch):
    _state(e2root, 1)
    dest = compat.path("/media/hdd/movie")
    os.makedirs(dest, exist_ok=True)
    monkeypatch.setattr(compat, "media_mounted", lambda p: True)
    monkeypatch.setattr(watchdog, "_monitor", type("M", (), {"info": {"kind": "live"}})())
    mgr = downloads.DownloadManager(url_for=None, options=None, notify=lambda t: None)
    monkeypatch.setattr(mgr, "_kick", lambda: None)
    job, text = mgr.add({"kind": "vod", "id": 7, "name": "Film", "ext": "mkv"})
    assert job is not None
    assert "Twoje konto pozwala na 1 połączenie – pobieranie przerwie oglądanie" in text
    _state(e2root, 3)
    job, text = mgr.add({"kind": "vod", "id": 8, "name": "Film 2", "ext": "mkv"})
    assert "1 połączenie" not in text
