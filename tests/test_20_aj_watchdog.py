# -*- coding: utf-8 -*-
# 2.0 (UX_SPEC 17.1, 17.9): straznik zamrozonego strumienia i wznawianie VOD z bukietow (GPL-2.0-or-later)
from __future__ import annotations

import logging

import pytest

from conftest import TEST_PASS, TEST_USER
from PLMaker import compat, watchdog
from PLMaker import player as pdata

LIVE = "5002:0:1:1:0:0:0:0:0:0:http%3a//example.invalid%3a8080/live/testuser/testpass/1001.ts:TVP 1 HD"
LIVE2 = "4097:0:1:2:0:0:0:0:0:0:http%3a//example.invalid%3a8080/live/testuser/testpass/1002.ts:Polsat"
MOVIE = "5002:0:1:3:0:0:0:0:0:0:http%3a//example.invalid%3a8080/movie/testuser/testpass/2001.mkv:Film"
DVB = "1:0:19:1:1:1:C00000:0:0:0:"


class Ref(object):
    def __init__(self, s):
        self.s = s

    def toString(self):
        return self.s


class Seek(object):
    def __init__(self, nav):
        self.nav = nav

    def getPlayPosition(self):
        return [0, self.nav.pts * 90000] if self.nav.pts is not None else [1, 0]

    def getLength(self):
        return [0, self.nav.length * 90000]

    def seekTo(self, pts):
        self.nav.seeks.append(pts // 90000)
        self.nav.pts = pts // 90000


class Service(object):
    def __init__(self, nav):
        self.nav = nav

    def seek(self):
        return Seek(self.nav)

    def info(self):
        return None


class Nav(object):
    def __init__(self, ref=None):
        self.event = []
        self.ref = Ref(ref) if ref else None
        self.pts = 0
        self.length = 0
        self.seeks = []
        self.calls = []

    def getCurrentlyPlayingServiceReference(self):
        return self.ref

    def getCurrentService(self):
        return Service(self) if self.ref is not None else None

    def stopService(self):
        self.calls.append("stop")
        old, self.ref = self.ref, None
        self._stopped = old
        self.fire(1)

    def playService(self, ref, forceRestart=False):
        self.calls.append(("play", ref.toString() if ref is not None else None, forceRestart))
        self.ref = ref
        self.pts = 0
        self.fire(0)

    def fire(self, ev):
        for cb in list(self.event):
            cb(ev)

    def zap(self, refstr):
        self.ref = Ref(refstr) if refstr else None
        self.pts = 0
        self.fire(0)


class Clock(object):
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Session(object):
    def __init__(self, nav):
        self.nav = nav


@pytest.fixture
def mon(e2root, secrets, monkeypatch):
    monkeypatch.setattr(pdata, "_active", [0])
    pdata.reset_store()
    nav = Nav()
    clock = Clock()
    notes = []
    m = watchdog.SessionMonitor(Session(nav), options_getter=lambda: None, clock=clock, notify=notes.append)
    assert m.start()
    yield type("M", (), {"m": m, "nav": nav, "clock": clock, "notes": notes})
    m.stop()
    pdata.reset_store()


def _run(t, seconds, pts_step=0):
    """Symulacja: takt co 2 s przez `seconds`, pozycja rosnie o pts_step na takt."""
    for _ in range(int(seconds // 2)):
        t.clock.t += 2
        if t.nav.pts is not None:
            t.nav.pts += pts_step
        t.m.tick()


def test_timer_only_for_iptv(mon):
    mon.nav.zap(DVB)
    assert not mon.m.timer.isActive()
    mon.nav.zap(LIVE)
    assert mon.m.timer.isActive() and mon.m.timer.interval == 2000
    mon.nav.zap(None)
    assert not mon.m.timer.isActive()


def test_healthy_stream_no_restart(mon):
    mon.nav.zap(LIVE)
    mon.nav.pts = 50
    _run(mon, 60, pts_step=2)
    assert "stop" not in mon.nav.calls


def test_frozen_live_restarts_same_service(mon, caplog):
    caplog.set_level(logging.INFO)
    mon.nav.zap(LIVE)
    mon.nav.pts = 50
    _run(mon, 4, pts_step=2)
    _run(mon, 12, pts_step=0)                 # zamrozony obraz: brak postepu PTS
    assert mon.nav.calls[0] == "stop"
    assert mon.m.restarting
    mon.m.restart_timer.fire()                # po 400 ms: ponowne uruchomienie tej samej uslugi
    assert mon.nav.calls[1] == ("play", LIVE, True)
    assert not mon.m.restarting and mon.m.refstr == LIVE and mon.m.timer.isActive()
    text = caplog.text
    assert "wznowienie za 10 s" in text and "proba 1" in text
    assert TEST_PASS not in text and TEST_USER not in text and "example.invalid" not in text


def test_restart_limit_three_per_two_minutes(mon):
    """Film (konto bez limitu 1 polaczenia): krotka seria - 3 proby na 2 minuty."""
    mon.nav.zap(MOVIE)
    mon.nav.pts = 10
    _run(mon, 2, pts_step=1)
    restarts = 0
    for _ in range(6):
        _run(mon, 12)
        if mon.m.restarting:
            restarts += 1
            mon.m.restart_timer.fire()
            mon.nav.pts = 10
            _run(mon, 2, pts_step=1)          # po restarcie znow pozycja, potem znow zamarza
    assert restarts == 3
    mon.clock.t += 130                         # okno 2 min minelo - kolejna proba dozwolona
    _run(mon, 12)
    assert mon.m.restarting


def test_paused_player_is_not_restarted(mon, monkeypatch):
    mon.nav.zap(LIVE)
    mon.nav.pts = 10
    _run(mon, 2, pts_step=1)
    monkeypatch.setattr(mon.m, "_paused", lambda: True)
    _run(mon, 30)
    assert "stop" not in mon.nav.calls


def test_disabled_by_setting(mon):
    mon.m._options_getter = lambda: type("O", (), {"watchdog_enabled": False, "watchdog_seconds": 10})()
    mon.nav.zap(LIVE)
    mon.nav.pts = 10
    _run(mon, 2, pts_step=1)
    _run(mon, 30)
    assert "stop" not in mon.nav.calls


def test_seconds_setting(mon):
    mon.m._options_getter = lambda: type("O", (), {"watchdog_seconds": 20})()
    mon.nav.zap(LIVE)
    mon.nav.pts = 10
    _run(mon, 2, pts_step=1)
    _run(mon, 14)
    assert "stop" not in mon.nav.calls
    _run(mon, 8)
    assert "stop" in mon.nav.calls


def test_unknown_position_does_not_restart(mon):
    mon.nav.zap(LIVE)
    mon.nav.pts = None                         # dekoder nie podaje pozycji ani informacji o obrazie
    _run(mon, 40)
    assert "stop" not in mon.nav.calls


def test_live_eof_restarts(mon):
    mon.nav.zap(LIVE)
    mon.nav.fire(mon.m.ev["evEOF"])
    assert mon.nav.calls == ["stop"]


def test_vod_restart_returns_to_position(mon):
    mon.nav.zap(MOVIE)
    mon.nav.length = 6000
    mon.nav.pts = 600
    _run(mon, 4, pts_step=2)
    _run(mon, 12)
    assert mon.nav.calls[0] == "stop"
    mon.m.restart_timer.fire()
    mon.m.tick()                               # film znow da sie przewinac -> powrot na pozycje
    assert mon.nav.seeks == [604]


def test_zap_resets_attempts(mon):
    mon.nav.zap(LIVE)
    mon.m.restarts = [mon.clock.t] * 3
    mon.nav.zap(LIVE2)
    assert mon.m.restarts == []


def test_bouquet_vod_resume_saved_and_restored(mon):
    mon.nav.zap(MOVIE)
    mon.nav.length = 6000
    mon.nav.pts = 1200
    _run(mon, 6, pts_step=2)
    mon.nav.zap(DVB)                           # wyjscie z filmu (przelaczenie na kanal)
    store = pdata.get_store()
    assert store.get_resume({"kind": "vod", "id": 2001}) == 1206
    raw = open(compat.path(pdata.STORE_PATH), encoding="utf-8").read()
    assert TEST_PASS not in raw and "example.invalid" not in raw
    mon.nav.zap(MOVIE)                         # ponowne wlaczenie z bukietu: wznowienie
    mon.nav.length = 6000
    mon.m.tick()
    assert mon.nav.seeks == [1206]
    assert mon.notes == ["Wznowiono od 20:06."]


def test_bouquet_resume_cleared_at_end(mon):
    store = pdata.get_store()
    store.set_resume({"kind": "vod", "id": 2001}, 500, 6000)
    mon.nav.zap(MOVIE)
    mon.nav.fire(mon.m.ev["evEOF"])
    assert store.get_resume({"kind": "vod", "id": 2001}) == 0


def test_no_bouquet_resume_inside_plmaker_player(mon):
    pdata.set_player_active(True)
    try:
        mon.nav.zap(MOVIE)
        assert mon.m.resume_item is None
    finally:
        pdata.set_player_active(False)


def test_parse_iptv_ref():
    info = pdata.parse_iptv_ref(MOVIE)
    assert info["kind"] == "vod" and info["id"] == 2001 and info["ext"] == "mkv" and info["stype"] == 5002
    assert pdata.parse_iptv_ref(LIVE)["kind"] == "live"
    assert pdata.parse_iptv_ref(DVB) is None
    assert pdata.parse_iptv_ref("5002:0:1:0:0:0:0:0:0:0:/media/hdd/a.ts:x") is None
    ep = pdata.resume_item_from_ref(MOVIE.replace("/movie/", "/series/"))
    assert ep == {"kind": "episode", "id": 2001, "ext": "mkv", "name": "Film"}


def test_start_is_noop_on_pc():
    assert watchdog.start(None) is None
    assert watchdog.SessionMonitor(object()).start() is False


def test_plugin_sessionstart_starts_watchdog(gui, monkeypatch):
    from PLMaker import plugin
    nav = Nav()
    watchdog.stop()
    plugin.sessionstart(0, session=Session(nav))
    try:
        assert watchdog.get_monitor() is not None and len(nav.event) == 1
    finally:
        plugin.sessionstart(1)
    assert watchdog.get_monitor() is None and nav.event == []


# ---------------------------------------------------------------- backoff i zerowanie licznika (test na dekoderze)

def test_live_eof_backoff_between_tries(mon):
    """Test na dekoderze (max_connections=1): szybkie proby dostawaly od razu EOF. Teraz 10, 15, 20, 30... s
    przez 5 minut od pierwszego urwania, potem koniec prob."""
    mon.nav.zap(LIVE)
    delays = []
    for _ in range(30):
        mon.nav.fire(mon.m.ev["evEOF"])
        if not mon.m.restarting:
            break
        mon.nav.fire(mon.m.ev["evEOF"])             # EOF w trakcie czekania - ignorowany
        delays.append(mon.m.restart_timer.interval)
        mon.clock.t += mon.m.restart_timer.interval / 1000.0
        mon.m.restart_timer.fire()
        mon.clock.t += 1
    assert delays[:5] == [10000, 15000, 20000, 30000, 30000]
    assert set(delays[3:]) == {30000}
    assert sum(d / 1000.0 + 1 for d in delays) <= 5 * 60 + len(delays)
    assert mon.m.gave_up and not mon.m.restarting
    assert mon.nav.calls.count("stop") == len(delays)


def test_good_playback_resets_attempts(mon):
    mon.nav.zap(LIVE)
    mon.nav.fire(mon.m.ev["evEOF"])
    mon.m.restart_timer.fire()
    mon.nav.fire(mon.m.ev["evEOF"])
    mon.m.restart_timer.fire()
    assert mon.m.attempt == 2
    mon.nav.pts = 10
    _run(mon, 30, pts_step=1)
    assert mon.m.attempt == 2                      # 30 s to za malo
    _run(mon, 34, pts_step=1)
    assert mon.m.attempt == 0 and mon.m.outage_start is None
    mon.nav.fire(mon.m.ev["evEOF"])
    assert mon.m.restart_timer.interval == 10000   # znow od pierwszej przerwy


def test_zap_during_backoff_cancels_restart(mon):
    mon.nav.zap(LIVE)
    mon.nav.fire(mon.m.ev["evEOF"])
    assert mon.m.restarting
    mon.nav.zap(LIVE2)                             # uzytkownik przelaczyl kanal w trakcie czekania
    assert not mon.m.restarting and not mon.m.restart_timer.isActive()
    assert mon.m.refstr == LIVE2
    assert ("play", LIVE, True) not in mon.nav.calls


def test_no_restart_after_monitor_stopped(mon):
    mon.nav.zap(LIVE)
    mon.nav.fire(mon.m.ev["evEOF"])
    mon.m.stop()
    mon.m.restart_timer.fire()                     # zalegly timer przy zamykaniu Enigmy
    assert not any(isinstance(c, tuple) and c[0] == "play" for c in mon.nav.calls)


# ---------------------------------------------------------------- zamykanie Enigmy (assert ebase.cpp:155)

def test_shutdown_hook_idempotent_and_stops_everything(gui, monkeypatch):
    from PLMaker import plugin, scheduler, worker
    nav = Nav()
    watchdog.stop()
    plugin.sessionstart(0, session=Session(nav))
    calls = []
    monkeypatch.setattr(worker.get_worker(), "shutdown", lambda: calls.append("worker"))
    sch = scheduler.get_scheduler()
    plugin._on_shutdown()
    plugin._on_shutdown()                          # hak reaktora + reason=1: drugi raz nic nie robi
    plugin.sessionstart(1)
    assert calls == ["worker"]
    assert compat.is_shutting_down()
    assert watchdog.get_monitor() is None and nav.event == []
    assert not sch._started and plugin._background.stopped
    assert not plugin._background.timer.isActive()
    plugin._background.tick()                      # zalegly takt: bez nowego terminu
    assert not plugin._background.timer.isActive()


def test_watchdog_never_plays_during_shutdown(mon, monkeypatch):
    mon.nav.zap(LIVE)
    mon.nav.fire(mon.m.ev["evEOF"])
    assert mon.m.restarting
    compat.mark_shutting_down(True)
    mon.m.restart_timer.fire()
    mon.nav.fire(mon.m.ev["evEOF"])
    mon.m.tick()
    assert not any(isinstance(c, tuple) and c[0] == "play" for c in mon.nav.calls)
    assert not mon.m.timer.isActive() and not mon.m.restarting


def test_try_quit_mainloop_blocks_restart(mon, monkeypatch):
    import sys
    import types
    standby = types.ModuleType("Screens.Standby")
    standby.inTryQuitMainloop = True
    monkeypatch.setitem(sys.modules, "Screens.Standby", standby)
    mon.nav.zap(LIVE)
    mon.nav.fire(mon.m.ev["evEOF"])
    assert "stop" not in mon.nav.calls and not mon.m.restarting


def test_no_new_notifiers_during_shutdown(monkeypatch):
    from PLMaker import epg, updater
    compat.mark_shutting_down(True)
    assert epg.trigger_import() is False
    out = []
    assert updater.run_console("true", lambda rc, txt: out.append(rc)) is None
    assert out == [1]
    monkeypatch.setattr(compat, "IS_ENIGMA", True)
    monkeypatch.setattr(compat, "SYNC_THREADS", False)
    ran = []
    compat.run_in_thread(lambda: ran.append(1), on_done=lambda r: ran.append(2))
    assert ran == []
