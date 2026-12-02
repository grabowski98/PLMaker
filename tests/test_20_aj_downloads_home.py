# -*- coding: utf-8 -*-
# 2.0 (UX_SPEC 17.10): pobieranie VOD z PLMaker Player (GPL-2.0-or-later). Rzedy plakatow usuniete (30.11).
from __future__ import annotations

import io
import logging
import os
import sys

import pytest

from conftest import TEST_PASS, TEST_USER, FakeHttp
from PLMaker import compat, downloads
from PLMaker import player as pdata
from PLMaker.model import FetchError, Options
from test_player import _open_film, _routes, ui  # noqa: F401

DATA = bytes(range(256)) * 40          # 10240 B


class Resp(io.BytesIO):
    status = 200


def _opener(calls, data=DATA, support_range=True, fail_at=None):
    def opener(url, start):
        calls.append((url, start))
        body = data[start:] if (start and support_range) else data
        if fail_at is not None and not start:
            body = data[:fail_at]
        return Resp(body), len(data), bool(start and support_range)
    return opener


@pytest.fixture
def mgr(e2root, secrets, sync_threads):
    notes = []
    m = downloads.DownloadManager(url_for=lambda item: "http://example.invalid/movie/testuser/testpass/%s.mkv"
                                  % item["id"], options=Options.defaults(), notify=notes.append,
                                  sleep=lambda s: None)
    m.notes = notes
    downloads.reset_manager()
    yield m
    downloads.reset_manager()


FILM = {"kind": "vod", "id": 2001, "name": "PL - Matrix (1999) [LEKTOR]", "title_clean": "Matrix", "year": 1999,
        "ext": "mkv"}


def test_safe_filename_no_secrets(secrets):
    assert downloads.safe_filename(FILM) == "Matrix (1999).mkv"
    ep = {"kind": "episode", "id": 5, "series_name": "Ranczo", "season": 1, "episode": 2, "title": "Wybory",
          "ext": "mp4"}
    assert downloads.safe_filename(ep) == "Ranczo S01E02 Wybory.mp4"
    bad = {"kind": "vod", "id": 1, "name": "A/B: testpass?", "ext": "../x"}
    name = downloads.safe_filename(bad)
    assert TEST_PASS not in name and "/" not in name and ":" not in name and name.endswith(".x")


def test_download_one_at_a_time_and_done(mgr, caplog):
    caplog.set_level(logging.INFO)
    calls = []
    mgr.opener = _opener(calls)
    mgr.options.download_path = "/media/hdd/movie"
    job, text = mgr.add(FILM)
    assert text.startswith("Pobieranie rozpoczęte: Matrix (1999).mkv")
    assert job.status == "done" and job.percent == 100
    path = compat.path("/media/hdd/movie/Matrix (1999).mkv")
    assert open(path, "rb").read() == DATA
    assert mgr.notes[-1] == "Pobrano: Matrix (1999).mkv"
    job2, text2 = mgr.add(FILM)
    assert job2 is None and "już pobrany" in text2
    assert TEST_PASS not in caplog.text and TEST_USER not in caplog.text


def test_queue_sequential(mgr, monkeypatch):
    order = []
    monkeypatch.setattr(compat, "SYNC_THREADS", False)
    started = []
    monkeypatch.setattr(compat, "run_in_thread", lambda fn, *a, on_done=None, on_error=None, **k:
                        started.append((fn, a, on_done)))
    mgr.opener = _opener(order)
    j1, _t = mgr.add(FILM)
    j2, t2 = mgr.add(dict(FILM, id=2002, title_clean="Inny"))
    assert "kolejki" in t2 and len(started) == 1 and j2.status == "queued"
    fn, args, done = started[0]
    fn(*args)
    done(None)                                          # pierwszy skonczony -> startuje drugi
    assert len(started) == 2 and j2.status == "running"


def test_resume_with_range(mgr):
    calls = []
    job = downloads.Job(FILM, mgr.path)
    os.makedirs(mgr.path, exist_ok=True)
    with open(job.part, "wb") as f:
        f.write(DATA[:4000])
    mgr.opener = _opener(calls)
    j, _ = mgr.add(FILM)
    assert calls[0][1] == 4000 and j.status == "done"
    assert open(j.dest, "rb").read() == DATA


def test_two_versions_same_title_never_mix_or_overwrite(mgr, monkeypatch):
    # Audyt player: 4K i FHD tego samego filmu maja te sama nazwe - .part nie jest wspolny, plik nie nadpisany
    film_b = dict(FILM, id=2002, name="FHD-PL - Matrix (1999) [LEKTOR]")
    data_b = bytes(reversed(DATA))
    os.makedirs(mgr.path, exist_ok=True)
    with open(downloads.Job(FILM, mgr.path).part, "wb") as f:    # przerwana wersja A
        f.write(b"AAAA")
    calls = []
    mgr.opener = _opener(calls, data=data_b)
    jb, _ = mgr.add(film_b)
    assert calls[0][1] == 0 and jb.status == "done"
    assert open(jb.dest, "rb").read() == data_b
    # obie wersje naraz w kolejce: dwa pliki, nic nie nadpisane
    os.remove(jb.dest)
    monkeypatch.setattr(compat, "SYNC_THREADS", False)
    started = []
    monkeypatch.setattr(compat, "run_in_thread", lambda fn, *a, on_done=None, on_error=None, **k:
                        started.append((fn, a, on_done)))
    mgr.opener = lambda url, start: (Resp(DATA if url.endswith("2001.mkv") else data_b),
                                     len(DATA), False)
    ja, _t = mgr.add(dict(FILM, id=2001))
    jb2, _t = mgr.add(film_b)
    for _ in range(2):
        fn, args, done = started.pop(0)
        fn(*args)
        done(None)
    assert ja.status == jb2.status == "done" and ja.dest != jb2.dest
    assert jb2.filename == "Matrix (1999) (2).mkv"
    assert open(ja.dest, "rb").read() == DATA and open(jb2.dest, "rb").read() == data_b
    assert mgr.notes[-1] == "Pobrano: Matrix (1999) (2).mkv"


def test_interrupted_reports_and_keeps_part(mgr):
    calls = []
    mgr.opener = _opener(calls, fail_at=3000)
    j, _ = mgr.add(FILM)
    assert j.status == "failed" and "Sprawdź internet" in j.error
    assert os.path.getsize(j.part) == 3000
    assert mgr.notes[-1].startswith("Nie udało się pobrać")


def test_free_space_check(mgr, monkeypatch):
    monkeypatch.setattr(downloads, "free_bytes", lambda p: 1000)
    mgr.opener = _opener([])
    j, _ = mgr.add(FILM)
    assert j.status == "failed" and "Za mało miejsca" in j.error
    assert not os.path.exists(j.dest)


def test_cancel(mgr):
    calls = []

    def opener(url, start):
        calls.append(start)
        j = mgr.find(FILM)
        mgr.cancel(j)
        return Resp(DATA), len(DATA), False

    mgr.opener = opener
    j, _ = mgr.add(FILM)
    assert j.status == "cancelled" and not os.path.exists(j.dest)


def test_throttle_sleeps(mgr):
    slept = []
    mgr.sleep = slept.append
    mgr.options.download_max_kbps = 1             # 1 KB/s -> wyraznie czeka
    mgr.opener = _opener([])
    mgr.add(FILM)
    assert slept


def test_not_downloadable(mgr):
    assert mgr.add({"kind": "series", "id": 1})[0] is None


def test_gui_download_from_menu(ui, monkeypatch):
    sys.modules.pop("PLMaker.downloads", None)
    from PLMaker import downloads as dl
    monkeypatch.setattr(dl.DownloadManager, "_run", lambda self, job: setattr(job, "status", "done"))
    start, films = _open_film(ui)
    films["actions"].actions["menu"]()
    ui.session.choose("Pobierz na dysk")
    from conftest import dialog_kind
    assert dialog_kind(ui.session.top()) == "MessageBox"   # 2.1.6: potwierdzenie w oknie (popup bywal niewidoczny)
    ui.session.answer(True)
    assert ui.session.top() is films
    mgr = dl.get_manager()
    assert mgr.snapshot() and mgr.snapshot()[0].status == "done"
    films["actions"].actions["cancel"]()
    rows = [r["key"] for r in start.entries]
    assert "downloads" in rows
    dl.reset_manager()


# ====================================================================== kategorie startowe

def test_pick_categories_pl_first_no_adult_no_foreign():
    cats = [{"id": "1", "name": "EN| ACTION"}, {"id": "2", "name": "PL| FILMY LEKTOR"},
            {"id": "3", "name": "XXX Adult"}, {"id": "4", "name": "PL| BAJKI"}, {"id": "5", "name": "KINO"}]
    assert [c["id"] for c in pdata.pick_categories(cats)] == ["2", "4", "5"]


def test_progress_of():
    assert pdata.progress_of({"pos": 300, "dur": 6000}) == 5
    assert pdata.progress_of({}) == 0


def test_no_poster_rows_left(ui):
    """Rzedy plakatow usuniete calkowicie (wolne na dekoderze)."""
    for name in ("RowsModel", "home_rows", "HOME_COLS"):
        assert not hasattr(pdata, name)
    for name in ("HomeScreen", "PosterLoader", "rows_supported"):
        assert not hasattr(ui.mod, name)


def test_leaving_player_while_downloading_asks_on_single_connection(ui, monkeypatch):
    """2.1.6: konto z 1 polaczeniem - wyjscie z Playera nie przerywa pobierania bez pytania."""
    from PLMaker import downloads as dl
    from PLMaker import watchdog
    mod = ui.mod
    monkeypatch.setattr(watchdog, "cached_max_connections", lambda: 1)

    class Job:
        filename, total, percent = "Split.mkv", 100, 40
    cancelled, results = [], []

    class Mgr:
        def active(self):
            return Job()

        def cancel(self, job):
            cancelled.append(job)
    monkeypatch.setattr(dl, "_manager", Mgr())
    mod.ask_leave_while_downloading(ui.session, None, results.append)
    ui.session.choose(mod.LEAVE_KEEP)
    assert results == [False] and cancelled == []
    mod.ask_leave_while_downloading(ui.session, None, results.append)
    ui.session.choose(mod.LEAVE_TV)
    assert results == [False, True] and len(cancelled) == 1
    monkeypatch.setattr(watchdog, "cached_max_connections", lambda: 3)
    mod.ask_leave_while_downloading(ui.session, None, results.append)
    assert results == [False, True, True]                 # wiecej polaczen - bez pytania
