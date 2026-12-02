# -*- coding: utf-8 -*-
# EPG 2.1.7 (BACKLOG 8, 9): pusty cache EPG po migracji obrazu, polecenie "plmaker epg", import tylko w watku GUI.
# Bez importu PLMaker.ui (atrapy okien w tests/test_exp_box_fixes.py).
from __future__ import annotations

import io
import os
import sys
import threading
import types

import pytest

from PLMaker import cli, compat, epg, remote, scheduler, settings, worker
from PLMaker.model import Channel, KIND_LIVE, Options, ServiceRef


def _opts(**kw):
    o = Options.defaults()
    for k, v in kw.items():
        setattr(o, k, v)
    return o


def _write_channels(n=3, key="iptvepg"):
    chans = []
    for i in range(1, n + 1):
        ch = Channel(name="Kanal %d" % i, stream_id=i, source_kind=KIND_LIVE,
                     stream_url="http://example.invalid/live/%d.ts" % i)
        ch.ref = ServiceRef(5002, 0x1000 + i, 0x1b, 0x3d29, 0x504C0000)
        ch.epg_ids[key] = "Kanal%d.pl" % i
        chans.append(ch)
    p = os.path.join(compat.path(compat.EPGIMPORT_DIR), epg.channels_filename(key))
    compat.atomic_write_text(p, epg.render_channels_xml(chans, key))
    return [c.ref.epg_ref() for c in chans]


# ------------------------------------------------------------------ odczyt refow z channels.xml

def test_mapped_refs_and_sample(e2root):
    assert epg.mapped_refs() == set()
    refs = _write_channels(20)
    assert epg.mapped_refs() == set(refs)
    sample = epg.sample_mapped_refs(5)
    assert len(sample) == 5 and set(sample) <= set(refs) and len(set(sample)) == 5
    assert epg.sample_mapped_refs(50) == sorted(refs)


# ------------------------------------------------------------------ compat.epg_cache_has_events

class _Cache(object):
    def __init__(self, events=None, broken=False):
        self.events = events or {}
        self.broken = broken
        self.queries = []

    def lookupEvent(self, query):
        if self.broken:
            raise TypeError("inne API")
        self.queries.append(query)
        ref = query[1][0]
        n = self.events.get(ref, 0)
        return [(100 + i,) for i in range(n)]

    def lookupEventTime(self, ref, when):
        raise TypeError("inne API")


def _fake_enigma(monkeypatch, cache):
    mod = types.ModuleType("enigma")
    mod.eEPGCache = types.SimpleNamespace(getInstance=lambda: cache)
    mod.eServiceReference = lambda s: s
    monkeypatch.setitem(sys.modules, "enigma", mod)


def test_epg_cache_has_events(monkeypatch):
    refs = ["5002:0:1:1:1b:3d29:504c0000:0:0:0:x", "5002:0:1:2:1b:3d29:504c0000:0:0:0:x"]
    _fake_enigma(monkeypatch, _Cache())
    assert compat.epg_cache_has_events(refs) is False
    _fake_enigma(monkeypatch, _Cache({refs[1]: 3}))
    assert compat.epg_cache_has_events(refs) is True
    _fake_enigma(monkeypatch, _Cache(broken=True))
    assert compat.epg_cache_has_events(refs) is None          # API nie odpowiada - nie wiadomo
    assert compat.epg_cache_has_events([]) is None
    monkeypatch.setitem(sys.modules, "enigma", None)
    assert compat.epg_cache_has_events(refs) is None          # PC / brak Enigmy


# ------------------------------------------------------------------ import po starcie przy pustym cache

class _Timers(object):
    def __init__(self):
        self.all = []

    def new(self, cb):
        t = compat.FakeTimer(cb)
        self.all.append(t)
        return t


@pytest.fixture
def boot(e2root, monkeypatch):
    calls = []
    monkeypatch.setattr(compat, "new_timer", _Timers().new)
    monkeypatch.setattr(epg, "trigger_import", lambda: calls.append(1) or True)
    monkeypatch.setattr(epg, "has_enabled_sources", lambda: True)
    monkeypatch.setattr(epg, "import_status", lambda: (False, ""))
    clock = {"now": 2000000000}
    monkeypatch.setattr(scheduler.time, "time", lambda: clock["now"])
    state = {"cache": False}
    monkeypatch.setattr(compat, "epg_cache_has_events", lambda refs: state["cache"])
    _write_channels(3)
    settings.save_state({scheduler.EPG_STATE_KEY: clock["now"] - 3600})   # swiezy znacznik z kopii state.json

    def run(opts):
        s = scheduler.AutoUpdateScheduler()
        monkeypatch.setattr(s, "_options", lambda: opts, raising=False)
        s.start()
        clock["now"] += 3600
        s._boot_timer.fire()
        s.stop()
        return s

    return types.SimpleNamespace(calls=calls, clock=clock, state=state, run=run)


def test_boot_import_when_epg_cache_empty_despite_fresh_marker(boot):
    boot.run(_opts(auto_update=False))                          # "codziennie": znacznik < 24 h, cache pusty
    assert boot.calls == [1]
    assert scheduler.epg_last_import() == boot.clock["now"]


def test_boot_no_import_when_cache_has_events_or_unknown(boot):
    boot.state["cache"] = True
    boot.run(_opts(auto_update=False))
    boot.state["cache"] = None                                  # brak API (PC, inny obraz)
    boot.run(_opts(auto_update=False))
    assert boot.calls == []


def test_boot_cache_check_respects_schedule_and_running_import(boot, monkeypatch):
    boot.run(_opts(auto_update=False, epg_schedule="epgimport"))   # import robi sam EPGImport
    boot.run(_opts(auto_update=False, epg_enabled=False))
    monkeypatch.setattr(epg, "import_status", lambda: (True, ""))
    boot.run(_opts(auto_update=False))                          # import juz trwa
    assert boot.calls == []
    monkeypatch.setattr(epg, "import_status", lambda: (False, ""))
    boot.run(_opts(auto_update=False, epg_schedule="after_update"))
    assert boot.calls == [1]


def test_boot_no_cache_check_after_import_in_this_session(boot, monkeypatch):
    s = scheduler.AutoUpdateScheduler()
    monkeypatch.setattr(s, "_options", lambda: _opts(auto_update=False), raising=False)
    s.start()
    boot.clock["now"] += 60
    scheduler.note_epg_import(boot.clock["now"])               # np. import po aktualizacji kanalow
    boot.clock["now"] += 3600
    s._boot_timer.fire()
    s.stop()
    assert boot.calls == []


# ------------------------------------------------------------------ import tylko w watku GUI (2.1.7 _queue_retry)

def test_trigger_import_from_worker_thread_goes_to_gui(monkeypatch):
    handed = []
    monkeypatch.setattr(compat, "in_gui_thread", lambda: False)
    monkeypatch.setattr(compat, "call_in_gui", lambda fn: handed.append(fn) or True)
    monkeypatch.setattr(epg, "_queue_retry", lambda: pytest.fail("eTimer poza watkiem GUI"))
    monkeypatch.setattr(compat, "get_session", lambda: pytest.fail("import poza watkiem GUI"))
    assert epg.trigger_import() is False
    assert handed == [epg.trigger_import]


def test_in_gui_thread(monkeypatch):
    assert compat.in_gui_thread() is True                       # PC/testy
    monkeypatch.setattr(compat, "IS_ENIGMA", True)
    assert compat.in_gui_thread() is True
    out = []
    th = threading.Thread(target=lambda: out.append(compat.in_gui_thread()))
    th.start()
    th.join()
    assert out == [False]


# ------------------------------------------------------------------ plmaker epg + zlecenie "epg"

class _IO(cli.IO):
    def __init__(self):
        self.buf = io.StringIO()
        cli.IO.__init__(self, out=self.buf, err=self.buf, stdin=io.StringIO(""))

    @property
    def text(self):
        return self.buf.getvalue()


def _clear_trigger():
    for p in (remote.trigger_path(), remote.trigger_path() + ".work"):
        try:
            os.remove(p)
        except OSError:
            pass


def test_cli_epg_writes_trigger_and_help(e2root):
    _clear_trigger()
    fio = _IO()
    assert cli.main(["epg"], fio) == 0
    with open(remote.trigger_path(), "rb") as f:
        assert remote.parse_trigger(f.read()) == "epg"
    _clear_trigger()
    assert cli.main(["epg", "xyz"], _IO()) == 2
    assert not os.path.exists(remote.trigger_path())
    fio = _IO()
    assert cli.main(["help"], fio) == 0 and "plmaker epg" in fio.text


def test_cli_epg_reports_pickup(e2root):
    _clear_trigger()
    fio = _IO()
    assert cli.cmd_epg(fio, [], wait_s=2, sleep=lambda _s: remote.take_trigger()) == 0
    assert "przyjął zlecenie" in fio.text


@pytest.fixture
def epg_watch(e2root, monkeypatch):
    _clear_trigger()
    popups, imports = [], []
    monkeypatch.setattr(compat, "add_popup", lambda text, t="info", timeout=10: popups.append(text))
    monkeypatch.setattr(remote, "start_update", lambda scope, on_done=None: pytest.fail("to nie aktualizacja"))
    monkeypatch.setattr(epg, "has_enabled_sources", lambda: True)
    monkeypatch.setattr(epg, "import_status", lambda: (False, ""))
    monkeypatch.setattr(epg, "trigger_import", lambda retry_if_running=True: imports.append(1) or True)
    w = remote.TriggerWatcher()
    w.start()
    yield types.SimpleNamespace(w=w, popups=popups, imports=imports)
    w.stop()
    _clear_trigger()


def test_watcher_epg_starts_import(epg_watch):
    remote.write_trigger("epg")
    assert epg_watch.w.tick() == "epg"
    assert epg_watch.imports == [1] and "programu TV" in epg_watch.popups[0]
    assert scheduler.epg_last_import() > 0
    assert not os.path.exists(remote.trigger_path())


def test_watcher_epg_refused(epg_watch, monkeypatch):
    monkeypatch.setattr(epg, "has_enabled_sources", lambda: False)
    remote.write_trigger("epg")
    assert epg_watch.w.tick() is None
    assert epg_watch.imports == [] and "źródeł" in epg_watch.popups[0]
    monkeypatch.setattr(epg, "has_enabled_sources", lambda: True)
    monkeypatch.setattr(worker.get_worker(), "is_running", lambda: True)
    remote.write_trigger("epg")
    assert epg_watch.w.tick() is None and epg_watch.imports == []


# ------------------------------------------------------------------ "pobierz teraz" w trakcie importu: bez drugiego przebiegu

@pytest.fixture
def fake_epgimport(monkeypatch):
    runs = []
    imp = types.SimpleNamespace(source=None, isImportRunning=lambda: imp.source is not None)

    class Timer(object):
        def runImport(self):
            runs.append(1)
            imp.source = types.SimpleNamespace(description="iptvepg")
    pkg = types.ModuleType("Plugins")
    ext = types.ModuleType("Plugins.Extensions")
    epgpkg = types.ModuleType("Plugins.Extensions.EPGImport")
    cfg = types.ModuleType("Plugins.Extensions.EPGImport.EPGConfig")
    cfg.channelCache = {}
    plug = types.ModuleType("Plugins.Extensions.EPGImport.plugin")
    plug.autoStartTimer = Timer()
    plug.epgimport = imp
    epgpkg.EPGConfig, epgpkg.plugin, pkg.Extensions, ext.EPGImport = cfg, plug, ext, epgpkg
    for name, mod in (("Plugins", pkg), ("Plugins.Extensions", ext), ("Plugins.Extensions.EPGImport", epgpkg),
                      ("Plugins.Extensions.EPGImport.EPGConfig", cfg), ("Plugins.Extensions.EPGImport.plugin", plug)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(compat, "get_session", lambda: object())
    monkeypatch.setattr(compat, "new_timer", compat.FakeTimer)
    monkeypatch.setitem(epg._retry, "timer", None)
    monkeypatch.setitem(epg._retry, "polls", 0)
    return types.SimpleNamespace(imp=imp, runs=runs)


def test_import_now_while_running_does_not_queue_second_import(fake_epgimport):
    assert epg.trigger_import() is True
    assert epg.trigger_import(retry_if_running=False) is False
    assert epg._retry["timer"] is None or not epg._retry["timer"].isActive()
    fake_epgimport.imp.source = None
    if epg._retry["timer"] is not None:
        epg._retry["timer"].fire()
    assert fake_epgimport.runs == [1]


def test_running_import_still_retried_after_channels_change(fake_epgimport):
    # regresja BACKLOG 10: po zapisie nowych channels.xml (domyslne wywolanie) ponowienie zostaje
    assert epg.trigger_import() is True
    assert epg.trigger_import() is False
    assert epg._retry["timer"].isActive()
    fake_epgimport.imp.source = None
    epg._retry["timer"].fire()
    assert fake_epgimport.runs == [1, 1]


def test_trigger_import_without_retry_from_worker_thread_keeps_flag(monkeypatch):
    handed = []
    monkeypatch.setattr(compat, "in_gui_thread", lambda: False)
    monkeypatch.setattr(compat, "call_in_gui", lambda fn: handed.append(fn) or True)
    assert epg.trigger_import(retry_if_running=False) is False
    got = []
    monkeypatch.setattr(epg, "trigger_import", lambda retry_if_running=True: got.append(retry_if_running))
    handed[0]()
    assert got == [False]


def test_remote_start_epg_while_running_does_not_queue_retry(e2root, monkeypatch):
    monkeypatch.setattr(epg, "has_enabled_sources", lambda: True)
    monkeypatch.setattr(epg, "import_status", lambda: (True, ""))
    monkeypatch.setattr(epg, "trigger_import", lambda retry_if_running=True: pytest.fail("drugi import"))
    ok, text = remote.start_epg()
    assert ok is True and "już trwa" in text and "kolejny" not in text
    calls = []
    monkeypatch.setattr(epg, "import_status", lambda: (False, ""))
    monkeypatch.setattr(epg, "trigger_import", lambda retry_if_running=True: calls.append(retry_if_running) or True)
    assert remote.start_epg()[0] is True and calls == [False]
