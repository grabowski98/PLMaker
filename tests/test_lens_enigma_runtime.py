# -*- coding: utf-8 -*-
# Audyt lens-enigma-runtime (2.1.7): pobieranie przy zamykaniu Enigmy, timery po pytaniu TryQuitMainloop
# (GPL-2.0-or-later). Bez importu PLMaker.ui.
from __future__ import annotations

import importlib
import os
import sys
import time
import types

import pytest

from PLMaker import compat
from PLMaker.model import Options

FILM = {"kind": "vod", "id": 2001, "name": "PL - Matrix (1999)", "title_clean": "Matrix", "year": 1999,
        "ext": "mkv"}


class _EndlessResp(object):
    """Odpowiedz serwera, ktora nie konczy sie sama (duzy film): dane co 10 ms."""

    def __init__(self):
        self.closed = False

    def read(self, n):
        time.sleep(0.01)
        return b"\x00" * 1024

    def close(self):
        self.closed = True


def _mods():
    """Moduly z sys.modules w chwili testu (inne testy przeladowuja PLMaker)."""
    return (importlib.import_module("PLMaker.downloads"), importlib.import_module("PLMaker.plugin"),
            importlib.import_module("PLMaker.compat"))


@pytest.fixture
def threaded_mgr(e2root, secrets, monkeypatch):
    downloads, _plugin, cmp = _mods()
    monkeypatch.setattr(cmp, "IS_ENIGMA", False)
    monkeypatch.setattr(cmp, "SYNC_THREADS", False)
    downloads.reset_manager()
    m = downloads.get_manager(url_for=lambda item: "http://example.invalid/movie/x/y/%s.mkv" % item["id"],
                              options=Options.defaults())
    m.opener = lambda url, start: (_EndlessResp(), 10 ** 10, False)
    m.notify = lambda text: None
    m.options.download_path = "/media/hdd/movie"
    yield m
    for j in m.snapshot():
        m.cancel(j)
    downloads.reset_manager()


def _wait(pred, timeout=2.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def test_shutdown_cancels_running_download(threaded_mgr):
    downloads, plugin, _cmp = _mods()
    job, _text = threaded_mgr.add(FILM)
    second, _t2 = threaded_mgr.add(dict(FILM, id=2002, title_clean="Matrix 2"))
    assert _wait(lambda: job.status == downloads.RUNNING and job.done > 0)
    plugin._on_shutdown()
    assert _wait(lambda: job.status == downloads.CANCELLED, 1.0)
    assert second.status == downloads.CANCELLED          # kolejka tez: zaden nowy watek po zamknieciu
    assert os.path.isfile(job.part)                      # .part zostaje do wznowienia


def test_kick_does_not_start_job_after_final_shutdown(threaded_mgr):
    downloads, _plugin, cmp = _mods()
    cmp.mark_shutting_down(True)
    job, _text = threaded_mgr.add(FILM)
    assert job.status == downloads.QUEUED and threaded_mgr.active() is None


def test_shutdown_does_not_import_downloads(monkeypatch):
    _downloads, plugin, _cmp = _mods()
    monkeypatch.delitem(sys.modules, "PLMaker.downloads", raising=False)
    plugin._stop_downloads()
    assert "PLMaker.downloads" not in sys.modules


def test_shutdown_downloads_loaded_without_manager():
    downloads, plugin, _cmp = _mods()
    downloads.reset_manager()
    plugin._stop_downloads()                             # modul zaladowany przez rejestrator - bez bledu


# ---------------------------------------------------------------- pytanie TryQuitMainloop -> "Nie"

@pytest.fixture
def try_quit(monkeypatch):
    standby = types.ModuleType("Screens.Standby")
    standby.inTryQuitMainloop = True
    standby.inStandby = None
    monkeypatch.setitem(sys.modules, "Screens.Standby", standby)
    return standby


def test_trigger_watcher_survives_try_quit_no(e2root, try_quit, monkeypatch):
    from PLMaker import remote
    taken = []
    monkeypatch.setattr(remote.TriggerWatcher, "check", lambda self: taken.append(1) or None)
    w = remote.TriggerWatcher()
    w.start()
    try:
        w.timer.fire()                                   # takt w trakcie pytania
        assert w.timer.isActive() and taken == []
        try_quit.inTryQuitMainloop = False               # "Nie"
        w.timer.fire()
        assert taken == [1] and w.timer.isActive()
    finally:
        w.stop()


def test_trigger_watcher_not_rearmed_on_final_shutdown(e2root):
    from PLMaker import remote
    w = remote.TriggerWatcher()
    w.start()
    compat.mark_shutting_down(True)
    w.timer.fire()
    assert not w.timer.isActive()
    w.stop()


def test_background_survives_try_quit_no(try_quit, monkeypatch):
    from PLMaker import plugin
    bg = plugin._Background()
    ran = []
    monkeypatch.setattr(bg, "check_expiry", lambda: ran.append(1))
    monkeypatch.setattr(bg, "refresh_player_cache", lambda: None)
    bg.start()
    bg.timer.fire()
    assert bg.timer.isActive() and ran == []
    compat.mark_shutting_down(True)
    bg.timer.fire()
    assert not bg.timer.isActive()


def test_scheduler_survives_try_quit_no(try_quit):
    from PLMaker import scheduler
    sch = scheduler.AutoUpdateScheduler()
    sch._started = True
    sch._next = int(time.time()) + 3600
    sch._epg_next = int(time.time()) + 7200
    sch._boot_epg_at = int(time.time()) + 600
    sch._arm(10)
    sch._arm_epg(10)
    sch._boot_timer = compat.new_timer(sch._on_boot_epg_timer)
    sch._boot_timer.startLongTimer(10)
    nxt, epg_nxt = sch._next, sch._epg_next
    for t in (sch._timer, sch._epg_timer, sch._boot_timer):
        t.fire()
        assert t.isActive() and t.interval == scheduler.RETRY_S * 1000
    assert (sch._next, sch._epg_next) == (nxt, epg_nxt)
    compat.mark_shutting_down(True)
    for t in (sch._timer, sch._epg_timer, sch._boot_timer):
        t.fire()
        assert not t.isActive()


def test_recorder_loop_survives_try_quit_no(e2root, try_quit):
    from PLMaker import recorder as rmod
    r = rmod.Recorder(path=os.path.join(e2root, "rec.json"), notify=lambda t: None)
    r.start()
    r.timer.fire()
    assert r.timer.isActive()
    compat.mark_shutting_down(True)
    r.timer.fire()
    assert not r.timer.isActive()


def test_startup_prompt_survives_try_quit_no(try_quit):
    from PLMaker import startup
    p = startup.StartupPrompt()
    p.start()
    p.timer.fire()
    assert p.timer.isActive()
    compat.mark_shutting_down(True)
    p.timer.fire()
    assert not p.timer.isActive()


def test_watchdog_keeps_rec_timer_during_try_quit(e2root, secrets, try_quit, monkeypatch):
    from PLMaker import player as pdata
    from PLMaker import watchdog
    from test_20_aj_watchdog import LIVE, Nav, Session
    monkeypatch.setattr(pdata, "_active", [0])
    nav = Nav()
    m = watchdog.SessionMonitor(Session(nav), options_getter=lambda: None, notify=lambda t: None)
    assert m.start()
    try:
        nav.zap(LIVE)
        nav.fire(m.ev["evEOF"])
        m.tick()
        assert m.rec_timer.isActive() and not m.restarting
        compat.mark_shutting_down(True)
        nav.fire(m.ev["evEOF"])
        assert not m.rec_timer.isActive()
    finally:
        m.stop()
