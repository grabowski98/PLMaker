# -*- coding: utf-8 -*-
# Przeglad 2.0 (2): worker / scheduler / watchdog - testy regresji znalezionych bledow (GPL-2.0-or-later)
from __future__ import annotations

import sys
import time
import types

import pytest

from PLMaker import compat, model, scheduler, settings, watchdog, worker
from PLMaker import player as pdata
from PLMaker.model import BusyError, Options, PLMakerError

from test_20_aj_watchdog import LIVE, Clock, Nav, Session


def _opts(**kw):
    o = Options.defaults()
    for k, v in kw.items():
        setattr(o, k, v)
    return o


class _Timers(object):
    def __init__(self):
        self.all = []

    def new(self, cb):
        t = compat.FakeTimer(cb)
        self.all.append(t)
        return t


class _W(object):
    def __init__(self):
        self.started = []

    def is_running(self):
        return False

    def start(self, req, progress, done):
        self.started.append(req.mode)


def _sched(monkeypatch, clock, opts, last_run):
    timers = _Timers()
    monkeypatch.setattr(compat, "new_timer", timers.new)
    monkeypatch.setitem(sys.modules, "Screens.Standby", types.SimpleNamespace(inStandby=object()))
    w = _W()
    monkeypatch.setattr(worker, "get_worker", lambda: w)
    monkeypatch.setattr(settings, "load_source", lambda: model.SourceConfig(link="http://example.invalid/x"))
    monkeypatch.setattr(scheduler.time, "time", lambda: clock["now"])
    s = scheduler.AutoUpdateScheduler()
    monkeypatch.setattr(s, "_options", lambda: opts, raising=False)
    monkeypatch.setattr(s, "_last_run", lambda: last_run["v"], raising=False)
    s._started = True
    return s, w


# ---------------------------------------------------------------- scheduler: skok zegara (start z 1970 -> NTP)

def test_clock_jump_after_ntp_does_not_trigger_unplanned_update(e2root, monkeypatch):
    """Dekoder startuje z zegarem 1970: termin liczony w 1970. Po synchronizacji NTP timer (max 1 h)
    przychodzi z 'now' w 2026 - nie wolno od razu uruchamiac aktualizacji, tylko przeliczyc termin."""
    opts = _opts(auto_update=True, auto_mode="time", auto_time=[4, 30], auto_missed=True)
    real = int(time.mktime((2026, 12, 1, 14, 0, 0, 0, 0, -1)))
    clock = {"now": 2 * 86400 + 3600}                      # 1970-01-03, przed NTP
    last_run = {"v": real - 3 * 3600}                      # dzisiejsza 04:30 juz wykonana (o 11:00)
    s, w = _sched(monkeypatch, clock, opts, last_run)
    s.reschedule()
    assert 0 < s._next < 10 * 86400                        # termin w 1970
    clock["now"] = real                                    # NTP ustawil zegar
    s._on_timer()
    assert w.started == []
    assert s._next == int(time.mktime((2026, 12, 2, 4, 30, 0, 0, 0, -1)))


def test_clock_jump_epg_timer_recomputes(e2root, monkeypatch):
    opts = _opts(auto_update=False, epg_enabled=True, epg_schedule="daily", epg_time=[5, 0])
    real = int(time.mktime((2026, 12, 1, 14, 0, 0, 0, 0, -1)))
    clock = {"now": 3600}
    s, _w = _sched(monkeypatch, clock, opts, {"v": 0})
    calls = []
    from PLMaker import epg
    monkeypatch.setattr(epg, "trigger_import", lambda: calls.append(1) or True)
    monkeypatch.setattr(epg, "sources_deselected", lambda: False)
    s.reschedule()
    assert 0 < s._epg_next < 10 * 86400
    clock["now"] = real
    s._on_epg_timer()
    assert calls == []
    assert s._epg_next == int(time.mktime((2026, 12, 2, 5, 0, 0, 0, 0, -1)))


def test_boot_epg_waits_for_clock_sync(e2root, monkeypatch):
    """Timer importu po starcie przyszedl, zanim NTP ustawil zegar (1970 < ostatni import) - ponow pozniej,
    zamiast zgubic import na cale uruchomienie."""
    opts = _opts(auto_update=False, epg_enabled=True, epg_schedule="daily")
    clock = {"now": 3600}
    s, _w = _sched(monkeypatch, clock, opts, {"v": 0})
    calls = []
    from PLMaker import epg
    monkeypatch.setattr(epg, "trigger_import", lambda: calls.append(1) or True)
    monkeypatch.setattr(epg, "has_enabled_sources", lambda: True)
    real = int(time.mktime((2026, 12, 1, 14, 0, 0, 0, 0, -1)))
    monkeypatch.setattr(scheduler, "epg_last_import", lambda: real - 2 * 86400)
    s._arm_boot_epg()
    clock["now"] += 3600
    s._boot_timer.fire()                                   # nadal 1970
    assert calls == [] and s._boot_timer.isActive()
    clock["now"] = real
    s._boot_timer.fire()
    assert calls == [1]


# ---------------------------------------------------------------- scheduler: timer w oknie przed terminem

def test_early_fire_in_window_does_not_run_twice(e2root, monkeypatch):
    """Timer przyszedl 40 s przed terminem (okno +-60 s), aktualizacja skonczyla sie przed terminem:
    kolejny termin to jutro, a nie ta sama 04:30 za kilka sekund."""
    opts = _opts(auto_update=True, auto_mode="time", auto_time=[4, 30], auto_missed=True)
    slot = int(time.mktime((2026, 12, 1, 4, 30, 0, 0, 0, -1)))
    clock = {"now": slot - 40}
    last_run = {"v": slot - 86400}
    s, w = _sched(monkeypatch, clock, opts, last_run)
    s._next = slot
    s._on_timer()
    assert w.started == ["auto"]
    clock["now"] = slot - 15
    last_run["v"] = slot - 15                              # worker zapisal last_run
    s._on_done(None)
    tomorrow = int(time.mktime((2026, 12, 2, 4, 30, 0, 0, 0, -1)))
    assert s._next == tomorrow


# ---------------------------------------------------------------- worker: start w trakcie zamykania Enigmy

def test_launch_during_shutdown_does_not_leak_lock(e2root, monkeypatch):
    """compat.run_in_thread w trakcie zamykania Enigmy po cichu pomija zadanie - blokada aktualizacji i timer
    mostu GUI nie moga zostac na zawsze (is_running() == True, timer co 200 ms)."""
    timers = _Timers()
    monkeypatch.setattr(compat, "new_timer", timers.new)
    monkeypatch.setattr(compat, "IS_ENIGMA", True)
    monkeypatch.setattr(compat, "SYNC_THREADS", False)
    compat.mark_shutting_down(True)
    w = worker.Worker()
    req = worker.UpdateRequest(mode="auto", options=_opts(), source=model.SourceConfig(link="http://example.invalid/x"))
    with pytest.raises(PLMakerError):
        w.start(req, None, lambda res: None)
    assert not w.is_running()
    assert not any(t.isActive() for t in timers.all)


def test_thread_start_failure_stops_bridge_timer(e2root, monkeypatch):
    timers = _Timers()
    monkeypatch.setattr(compat, "new_timer", timers.new)
    monkeypatch.setattr(compat, "IS_ENIGMA", True)
    monkeypatch.setattr(compat, "SYNC_THREADS", False)

    def boom(*a, **kw):
        raise RuntimeError("brak watkow")
    monkeypatch.setattr(compat, "run_in_thread", boom)
    w = worker.Worker()
    req = worker.UpdateRequest(mode="manual", options=_opts(), source=model.SourceConfig(link="http://example.invalid/x"))
    with pytest.raises(PLMakerError):
        w.start(req, None, None)
    assert not w.is_running()
    assert timers.all and not any(t.isActive() for t in timers.all)


# ---------------------------------------------------------------- watchdog: czuwanie w trakcie przerwy przed proba

@pytest.fixture
def mon(e2root, secrets, monkeypatch):
    monkeypatch.setattr(pdata, "_active", [0])
    pdata.reset_store()
    nav = Nav()
    m = watchdog.SessionMonitor(Session(nav), options_getter=lambda: None, clock=Clock(), notify=lambda t: None)
    assert m.start()
    yield type("M", (), {"m": m, "nav": nav})
    m.stop()
    pdata.reset_store()


def test_no_restart_play_when_box_went_to_standby(mon, monkeypatch):
    """Strumien sie urwal (EOF), watchdog zatrzymal usluge i czeka 3 s; w tym czasie uzytkownik wlaczyl
    czuwanie - po uplywie przerwy NIE wolno uruchamiac kanalu (dekoder gralby w czuwaniu)."""
    standby = types.ModuleType("Screens.Standby")
    standby.inStandby = None
    standby.inTryQuitMainloop = False
    monkeypatch.setitem(sys.modules, "Screens.Standby", standby)
    mon.nav.zap(LIVE)
    mon.nav.fire(mon.m.ev["evEOF"])
    assert mon.m.restarting
    standby.inStandby = object()                   # Power -> czuwanie
    mon.m.restart_timer.fire()
    assert not any(isinstance(c, tuple) and c[0] == "play" for c in mon.nav.calls)
    assert not mon.m.restarting
