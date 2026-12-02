# -*- coding: utf-8 -*-
# Postep pobierania duzych list: licznik MB w tekscie biezacego etapu (2.1.2).
from __future__ import annotations

import pytest

provider = pytest.importorskip("PLMaker.provider")
worker = pytest.importorskip("PLMaker.worker")
from PLMaker.model import Progress  # noqa: E402


def test_counting_chunks_reports_and_closes():
    seen, closed = [], []

    class Src:
        def __iter__(self):
            return iter([b"x" * 200000] * 5)

        def close(self):
            closed.append(True)

    w = provider._CountingChunks(Src(), seen.append)
    assert b"".join(w) == b"x" * 1000000
    assert seen and seen[-1] <= 1000000 and seen == sorted(seen)
    w.close()
    assert closed == [True]


def test_tracked_progress_appends_megabytes_to_last_stage():
    got = []
    tp = worker._TrackedProgress.wrap(got.append)
    assert worker._TrackedProgress.wrap(tp) is tp
    tp(Progress("live", 0, 0, "Pobieranie listy kanałów"))
    cb = tp.bytes_cb()
    cb(5 * 1048576)
    cb(6 * 1048576)
    assert got[-1].stage == "live" and got[-1].text == "Pobieranie listy kanałów – pobrano 6.0 MB"


def test_bytes_before_any_stage_are_ignored():
    got = []
    worker._TrackedProgress.wrap(got.append).bytes_cb()(1048576)
    assert got == []


def test_epg_import_status_from_epgimport(monkeypatch):
    import sys
    import types
    epg = pytest.importorskip("PLMaker.epg")

    class Imp:
        source = types.SimpleNamespace(description="Polska (EPG)")
        eventCount = 12345
        sources = [1, 2]

        def isImportRunning(self):
            return True

    plugin = types.SimpleNamespace(epgimport=Imp())
    pkg = types.ModuleType("Plugins.Extensions.EPGImport")
    pkg.plugin = plugin
    for name, mod in (("Plugins", types.ModuleType("Plugins")), ("Plugins.Extensions", types.ModuleType("Plugins.Extensions")),
                      ("Plugins.Extensions.EPGImport", pkg), ("Plugins.Extensions.EPGImport.plugin", plugin)):
        monkeypatch.setitem(sys.modules, name, mod)
    sys.modules["Plugins"].Extensions = sys.modules["Plugins.Extensions"]
    sys.modules["Plugins.Extensions"].EPGImport = pkg
    running, text = epg.import_status()
    assert running is True
    assert text == "Źródło: Polska (EPG)\nZapisano audycji: 12 345\nPozostało źródeł: 2"


def test_epg_import_status_without_epgimport(monkeypatch):
    import sys
    epg = pytest.importorskip("PLMaker.epg")
    monkeypatch.setitem(sys.modules, "Plugins.Extensions.EPGImport", None)
    assert epg.import_status() == (False, "")


def test_epg_import_retried_after_running_one_finishes(monkeypatch):
    epg = pytest.importorskip("PLMaker.epg")
    state = {"running": True}
    calls = []
    monkeypatch.setattr(epg, "import_status", lambda: (state["running"], ""))
    monkeypatch.setattr(epg, "_retry", {"timer": None, "polls": 0})
    real = epg.trigger_import
    monkeypatch.setattr(epg, "trigger_import", lambda: calls.append(1) or True)
    epg._queue_retry()
    t = epg._retry["timer"]
    assert t.isActive()
    t.fire()
    assert calls == [] and t.isActive()          # nadal trwa - czekamy
    state["running"] = False
    t.fire()
    assert calls == [1] and not t.isActive()     # jeden ponowny import
    assert callable(real)
