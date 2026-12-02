# -*- coding: utf-8 -*-
# 2.0 (test wlasciciela na dekoderze 01.12.2026): podglad w "Kontynuuj ogladanie", straznik nie przeszkadza
# w przewijaniu (Player i bukiety), wirtualne przewijanie archiwum TV, przerwany strumien w Playerze
# (GPL-2.0-or-later)
from __future__ import annotations

import base64
import time

import pytest

from conftest import TEST_PASS, TEST_USER
from PLMaker import provider, watchdog
from PLMaker import player as pdata
from test_20_aj_watchdog import DVB, LIVE, MOVIE, Nav, Session, Clock, _run  # noqa: F401
from test_player import _open_detail, _press, _select, ui  # noqa: F401

CATCHUP_REF = ("5002:0:1:0:0:0:0:0:0:0:http%3a//example.invalid%3a8080/timeshift/testuser/testpass/30/"
               "2026-11-30%3a19-00/1001.ts:TVP 1 – Fakty")


class FakeClock(object):
    def __init__(self, t=100.0):
        self.t = t

    def __call__(self):
        return self.t


# ====================================================================== 1. podglad "Kontynuuj ogladanie"

def test_resume_preview_text():
    item = {"kind": "vod", "id": 7, "name": "Shrek", "title_clean": "Shrek", "pos": 2050, "dur": 5520}
    facts, plot = pdata.resume_preview(item, {"year": 2001, "plot": "Ogr i osioł.", "genre": "Animacja"})
    lines = facts.split("\n")
    assert lines[0] == "Shrek"
    assert lines[1] == "2001 · 1:32:00"
    assert lines[2] == "37% · zostało 58 min"
    assert plot == "Ogr i osioł."
    # bez danych od dostawcy: tytul i postep, bez roku
    facts, plot = pdata.resume_preview(item)
    assert facts.split("\n")[1] == "1:32:00" and plot == ""
    # czas trwania nieznany w zapisie - z opisu dostawcy
    facts, _ = pdata.resume_preview(dict(item, dur=0), {"duration": 5520})
    assert "37% · zostało 58 min" in facts
    assert pdata.left_text(0, 0) == "" and pdata.left_text(5519, 5520) == "zostało 1 min"


def test_fetch_preview_episode_uses_episode_then_series_data():
    class Client(object):
        calls = []

        def get_series_info(self, sid, name=""):
            self.calls.append(sid)
            return {"info": {"plot": "Opis serialu", "year": 2010, "icon": "http://x/s.jpg"},
                    "episodes": [{"id": 5, "plot": "", "duration": 2700, "icon": "http://x/e.jpg"}]}

        def get_vod_info(self, vid):
            raise AssertionError("nie dla odcinka")

    c = Client()
    out = pdata.fetch_preview(c, {"kind": "episode", "id": 5, "series_id": 9, "series_name": "Ranczo"})
    assert c.calls == [9]
    assert out == {"plot": "Opis serialu", "year": 2010, "duration": 2700, "icon": "http://x/e.jpg"}
    assert pdata.fetch_preview(c, {"kind": "live", "id": 1}) == {}


def _resume(store, vid, name, pos=2050, dur=5520, icon="http://example.invalid/p%d.jpg"):
    store.set_resume({"kind": "vod", "id": vid, "name": name, "title_clean": name,
                      "icon": icon % vid if icon else ""}, pos, dur)
    store.save()


def test_start_continue_row_shows_poster_plot_and_progress(ui, monkeypatch):
    st = pdata.get_store()
    _resume(st, 2001, "Shrek")
    start = ui.mod.open_player(ui.session)
    posters = []
    monkeypatch.setattr(start.ctx.client, "poster_path",
                        lambda url, cancel=None: posters.append(url) or "")
    # na pozycji "Kontynuuj ogladanie ›" (nie wznowienie) - podglad ukryty
    assert start.entries[0]["key"] == "continue"
    assert not start["pv_poster_ph"].visible and start["pv_facts"].text == ""
    before = ui.http.count("get_vod_info")
    _select(start, lambda r: r["key"] == "resume")
    # od razu: tytul i postep z zapisu, zaslepka okladki, bez sieci (opis po 400 ms)
    assert start["pv_poster_ph"].visible and start["pv_poster_ph"].text.startswith("Okładka")
    assert start["pv_facts"].text.startswith("Testowy") or start["pv_facts"].text.startswith("Shrek")
    assert "37% · zostało 58 min" in start["pv_facts"].text
    assert start["facts"].text == ""
    assert ui.http.count("get_vod_info") == before
    assert start._pvTimer.isActive() and start._pvTimer.interval == 400
    start._pvTimer.fire()
    assert ui.http.count("get_vod_info") == before + 1
    assert start["plot"].text == "Opis filmu testowego."
    assert "2019" in start["pv_facts"].text and "37% · zostało 58 min" in start["pv_facts"].text
    start._pvPoster.timer.fire()                          # okladka w tle (ta sama pamiec co szczegoly)
    assert posters == ["http://example.invalid/p2001.jpg"]
    # zejscie z pozycji: pobieranie przerwane, zaslepka schowana, zwykly opis menu
    ev = start._pvPoster.cancel_event
    _select(start, lambda r: r["key"] == "vod")
    assert ev.is_set() and not start["pv_poster_ph"].visible and start["pv_facts"].text == ""
    assert start["facts"].text.startswith("Filmy")
    # powrot: opis z pamieci, bez kolejnego zapytania
    _select(start, lambda r: r["key"] == "resume")
    start._pvTimer.fire()
    assert ui.http.count("get_vod_info") == before + 1
    assert start["plot"].text == "Opis filmu testowego."
    _press(start, "cancel")


def test_start_preview_debounced_and_never_blocks(ui, monkeypatch):
    st = pdata.get_store()
    _resume(st, 2001, "Shrek")
    _resume(st, 2002, "Film B")
    start = ui.mod.open_player(ui.session)
    monkeypatch.setattr(start.ctx.client, "poster_path", lambda url, cancel=None: "")
    before = ui.http.count("get_vod_info")
    rows = [i for i, r in enumerate(start.entries) if r["key"] == "resume"]
    for _ in range(3):                                    # szybkie przewijanie po wierszach
        for i in rows:
            start._goto(i)
    assert ui.http.count("get_vod_info") == before        # nic w trakcie ruchu
    start._pvTimer.fire()
    assert ui.http.count("get_vod_info") == before + 1    # jedno zapytanie - dla pozycji, na ktorej stoimy
    _press(start, "cancel")
    assert not start._pvTimer.isActive() and start._pvPoster.closed


# ====================================================================== 2. straznik a przewijanie

@pytest.fixture
def mon(e2root, secrets, monkeypatch):
    monkeypatch.setattr(pdata, "_active", [0])
    pdata.reset_store()
    nav = Nav()
    clock = Clock()
    m = watchdog.SessionMonitor(Session(nav), options_getter=lambda: None, clock=clock, notify=lambda t: None)
    assert m.start()
    yield type("M", (), {"m": m, "nav": nav, "clock": clock})
    m.stop()
    pdata.reset_store()


def test_watchdog_ignores_player_vod_and_catchup(mon):
    pdata.set_player_active(True)
    try:
        for ref in (MOVIE, CATCHUP_REF):
            mon.nav.zap(ref)
            assert mon.m.info["kind"] in ("vod", "catchup")
            mon.nav.pts = 100
            _run(mon, 4, pts_step=2)
            mon.nav.pts = 3000                         # przewiniecie w archiwum (nowy strumien od minuty)
            _run(mon, 60, pts_step=0)                  # pauza / buforowanie
            mon.nav.fire(mon.m.ev["evEOF"])
            assert "stop" not in mon.nav.calls and not mon.m.restarting
    finally:
        pdata.set_player_active(False)


def test_watchdog_live_unchanged_even_with_player_flag(mon):
    pdata.set_player_active(True)
    try:
        mon.nav.zap(LIVE)
        mon.nav.pts = 50
        _run(mon, 4, pts_step=2)
        _run(mon, 12, pts_step=0)
        assert mon.nav.calls[0] == "stop"
    finally:
        pdata.set_player_active(False)


def test_watchdog_cancels_pending_restart_when_player_takes_over(mon):
    mon.nav.zap(MOVIE)
    mon.nav.pts = 10
    _run(mon, 2, pts_step=1)
    _run(mon, 12)
    assert mon.m.restarting
    pdata.set_player_active(True)
    try:
        mon.m.restart_timer.fire()
        assert not any(isinstance(c, tuple) and c[0] == "play" for c in mon.nav.calls)
        assert not mon.m.restarting
    finally:
        pdata.set_player_active(False)


def test_bouquet_vod_seek_jump_is_not_a_freeze(mon):
    mon.nav.zap(MOVIE)
    mon.nav.length = 6000
    mon.nav.pts = 600
    _run(mon, 4, pts_step=2)
    mon.nav.pts = 1500                                 # uzytkownik przewinal o 15 min
    _run(mon, 2)
    _run(mon, 12)                                      # strumien buforuje sie po skoku - pozycja stoi
    assert "stop" not in mon.nav.calls
    _run(mon, 14, pts_step=2)                          # gra dalej
    assert "stop" not in mon.nav.calls
    _run(mon, 12)                                      # prawdziwe zaciecie w stanie "odtwarzanie"
    assert "stop" in mon.nav.calls


def test_bouquet_vod_backward_seek_is_not_a_freeze(mon):
    mon.nav.zap(MOVIE)
    mon.nav.length = 6000
    mon.nav.pts = 3000
    _run(mon, 4, pts_step=2)
    mon.nav.pts = 100
    _run(mon, 2)
    _run(mon, 10)
    assert "stop" not in mon.nav.calls


# ====================================================================== 3. archiwum TV - wirtualne przewijanie

def test_shift_start_str_and_timeline():
    assert pdata.shift_start_str("2026-11-30:23-45", 30) == "2026-12-01:00-15"
    assert pdata.shift_start_str("2026-11-30:19-00", 0) == "2026-11-30:19-00"
    assert pdata.shift_start_str("zly", 5) == "zly"
    clock = FakeClock()
    item = {"kind": "catchup", "id": 1001, "start_ts": 1000, "stop_ts": 1000 + 1800,
            "start_str": "2026-11-30:19-00", "duration_min": 30}
    cu = pdata.CatchupTimeline(item, clock)
    assert cu.length == 1800 and cu.position() == 0
    clock.t += 125
    assert cu.position() == 125 and cu.text() == "02:05 / 30:00"
    assert cu.offset_for(155, 1) == 180                 # naprzod: w gore do pelnej minuty
    assert cu.offset_for(95, -1) == 60                  # wstecz: w dol
    assert cu.offset_for(99999, 1) == 1740              # nie za koniec audycji
    it = cu.item_at(180)
    assert it["start_str"] == "2026-11-30:19-03" and it["duration_min"] == 27 and it["cu_offset"] == 180
    cu.opened(180)
    clock.t += 30
    assert cu.position() == 210
    assert cu.pause() == 210
    clock.t += 500
    assert cu.position() == 210 and cu.paused
    cu.opened(180)
    assert not cu.paused and cu.position() == 180
    assert cu.near_end(1750) and not cu.near_end(1000)


def _play_catchup(ui, monkeypatch):
    start_ts = int(time.time()) - 3600
    ui.http.add(r"get_simple_data_table", {"epg_listings": [
        {"title": base64.b64encode("Fakty".encode()).decode(), "start": "2026-11-30 19:00:00",
         "start_timestamp": str(start_ts), "stop_timestamp": str(start_ts + 1800), "has_archive": 1}]})
    monkeypatch.setattr(provider, "probe_url", lambda url, options=None, opener=None: {"ok": True, "status": 200})
    monkeypatch.setattr(pdata, "_active", [0])
    start = ui.mod.open_player(ui.session)
    _select(start, lambda r: r["key"] == "archive")
    _press(start, "ok")
    _press(ui.session.top(), "ok")
    _press(ui.session.top(), "ok")
    pl = ui.session.top()
    assert pl._pmCu is not None
    clock = FakeClock()
    pl._pmCu.clock = clock
    pl._pmCu.opened(0)
    return pl, clock


def _playing(ui):
    return ui.nav.playing.toString() if ui.nav.playing is not None else ""


def test_catchup_seek_reopens_once_after_debounce(ui, monkeypatch, caplog):
    import logging
    caplog.set_level(logging.INFO)
    pl, clock = _play_catchup(ui, monkeypatch)
    assert "/30/2026-11-30%3a19-00/" in _playing(ui)
    n = len(ui.nav.played)
    clock.t += 20
    for _ in range(3):                                   # 3 x -> (+30 s) - jedna proba otwarcia
        pl["pm_actions"].actions["right"]()
    assert len(ui.nav.played) == n
    assert "Archiwum: skok do 01:50 / 30:00" in pl["pm_seek"].text
    assert pl._pmCuSeekTimer.isActive() and pl._pmCuSeekTimer.interval == 800
    pl._pmCuSeekTimer.fire()
    assert len(ui.nav.played) == n + 1
    assert "/28/2026-11-30%3a19-02/1001.ts" in _playing(ui)   # 01:50 -> w gore do 2 min, zostaje 28 min
    assert pl._pmReadPos() == (120, 1800)
    clock.t += 65
    assert pl._pmReadPos() == (185, 1800)                # pozycja wirtualna: poczatek + czas od otwarcia
    # |<< (5 min wstecz) -> w dol do pelnej minuty
    pl.pmSkipLongBack()
    pl._pmCuSeekTimer.fire()
    assert "/30/2026-11-30%3a19-00/" in _playing(ui)     # 185 - 300 < 0 -> poczatek audycji
    assert TEST_PASS not in caplog.text and TEST_USER not in caplog.text
    assert "otwarcie od 02:00 (przewijanie" in caplog.text
    pl.leavePlayerOnExit()
    assert not pdata.player_active()


def test_catchup_cursor_jumps_to_minute(ui, monkeypatch):
    pl, clock = _play_catchup(ui, monkeypatch)
    pl["pm_actions"].actions["5"]()                      # skok 5 min
    pl["pm_actions"].actions["up"]()
    acts = pl["pm_cursor_actions"].actions
    acts["right"]()
    acts["right"]()
    acts["ok"]()
    assert "/20/2026-11-30%3a19-10/" in _playing(ui)
    assert pl._pmReadPos()[0] == 600
    pl.leavePlayerOnExit()


def test_catchup_pause_stops_and_resume_reopens(ui, monkeypatch):
    pl, clock = _play_catchup(ui, monkeypatch)
    clock.t += 200
    pl.playpauseService()
    assert ui.nav.playing is None and pl._pmCu.paused
    assert "Pauza – 03:20 / 30:00" in pl["pm_seek"].text
    clock.t += 600                                       # w pauzie pozycja stoi
    assert pl._pmReadPos()[0] == 200
    pl.doEofInternal(True)                               # zalegly EOF po zatrzymaniu - bez reakcji
    assert ui.session.top() is pl
    pl.playpauseService()
    assert "/27/2026-11-30%3a19-03/" in _playing(ui) and not pl._pmCu.paused
    pl.pauseService()
    pl.unPauseService()
    assert not pl._pmCu.paused
    pl.leavePlayerOnExit()


def test_catchup_eof_before_end_retries_once_then_asks(ui, monkeypatch):
    pl, clock = _play_catchup(ui, monkeypatch)
    clock.t += 400
    pl.doEofInternal(True)
    assert ui.nav.playing is None                        # zatrzymane, czekamy 5 s
    assert pl._pmCuRetryTimer.isActive() and pl._pmCuRetryTimer.interval == 5000
    assert "wznawiam od 06:40 za 5 s" in pl["pm_seek"].text
    pl._pmCuRetryTimer.fire()
    assert "/24/2026-11-30%3a19-06/" in _playing(ui)
    clock.t += 30
    pl.doEofInternal(True)                               # znowu przerwane - pytanie zamiast petli
    box = ui.session.top()
    assert type(box).__name__ == "ChoiceBox"
    ui.session.choose("Spróbuj ponownie")
    assert ui.session.top() is pl and "2026-11-30%3a19-06" in _playing(ui)
    clock.t += 1700                                      # koniec audycji - zwykle wyjscie
    pl.doEofInternal(True)
    assert ui.session.top() is not pl


def test_catchup_eof_waits_longer_with_single_connection(ui, monkeypatch):
    monkeypatch.setattr(watchdog, "cached_max_connections", lambda: 1)
    pl, clock = _play_catchup(ui, monkeypatch)
    clock.t += 100
    pl.doEofInternal(True)
    assert pl._pmCuRetryTimer.interval == 10000
    pl.leavePlayerOnExit()


# ====================================================================== przerwany film w Playerze

def test_vod_eof_mid_film_offers_retry_and_keeps_position(ui, monkeypatch):
    monkeypatch.setattr(pdata, "_active", [0])
    _start, _films, det = _open_detail(ui)
    _press(det, "green")
    pl = ui.session.top()
    ui.nav.pos = 1200
    pl.doEofInternal(True)
    box = ui.session.top()
    assert type(box).__name__ == "ChoiceBox"
    ui.session.choose("Spróbuj ponownie (od 20:00)")
    assert ui.session.top() is pl and ui.nav.playing is not None
    ui.session.run_timers(rounds=3)
    assert ui.nav.seeks[-1] == 1200
    store = pdata.get_store()
    assert not store.is_watched({"kind": "vod", "id": 2001})
    ui.nav.pos = 1500
    pl.doEofInternal(True)
    ui.session.choose("Wróć do listy")
    assert ui.session.top() is det
    assert store.get_resume({"kind": "vod", "id": 2001}) == 1500
    assert not store.is_watched({"kind": "vod", "id": 2001})


def test_vod_exit_before_resume_seek_keeps_position(ui, monkeypatch):
    # Audyt player: EXIT / "Wroc do listy" zanim strumien da sie przewinac nie kasuje "Wznow od"
    monkeypatch.setattr(pdata, "_active", [0])
    film = {"kind": "vod", "id": 2001}
    _start, films, det = _open_detail(ui)
    _press(det, "green")
    ui.nav.pos = 3600
    ui.session.top().leavePlayerOnExit()
    store = pdata.get_store()
    assert store.get_resume(film) == 3600
    _press(det, "cancel")
    _press(films, "ok")
    det = ui.session.top()
    _press(det, "green")                                     # Wznow od 1:00:00
    pl = ui.session.top()
    ui.nav.length = 0                                        # IPTV jeszcze nie podal dlugosci
    ui.nav.pos = 2
    ui.session.run_timers(rounds=3)
    assert ui.nav.seeks == []
    pl.leavePlayerOnExit()
    assert ui.session.top() is det
    assert store.get_resume(film) == 3600
    _press(det, "green")
    pl = ui.session.top()
    ui.nav.length = 0
    ui.nav.pos = 3
    pl.doEofInternal(True)                                   # przerwany start: proba od zapamietanej pozycji
    assert ui.session.top().__class__.__name__ == "ChoiceBox"
    ui.session.choose("Spróbuj ponownie (od 1:00:00)")
    ui.nav.length = 6000
    ui.session.run_timers(rounds=3)
    assert ui.nav.seeks[-1] == 3600
    ui.nav.pos = 3700
    ui.session.run_timers(rounds=3)
    pl.leavePlayerOnExit()
    assert store.get_resume(film) == 3700


def test_vod_eof_at_end_still_marks_watched(ui, monkeypatch):
    monkeypatch.setattr(pdata, "_active", [0])
    _start, _films, det = _open_detail(ui)
    _press(det, "green")
    pl = ui.session.top()
    ui.nav.pos = ui.nav.length - 10
    pl.doEofInternal(True)
    assert ui.session.top() is det
    assert pdata.get_store().is_watched({"kind": "vod", "id": 2001})


def test_seekinfo_has_progress_widget():
    from PLMaker import ui_player
    assert 'name="progress"' in ui_player._SEEKINFO_FHD
