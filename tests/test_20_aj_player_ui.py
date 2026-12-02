# -*- coding: utf-8 -*-
# 2.0 (UX_SPEC 17.2, 17.5, 17.6, 17.9 + uwagi wlasciciela o wygodzie): cache list, przewijanie cyframi i
# kursorem, znaczniki wersji, archiwum TV w PLMaker Player, przyciski (GPL-2.0-or-later)
from __future__ import annotations

import os
import time

import pytest

from conftest import TEST_PASS, FakeHttp
from PLMaker import compat, provider
from PLMaker import player as pdata
from PLMaker.model import Options
from test_player import _open_detail, _open_film, _press, _routes, _select, ui  # noqa: F401

NOW = int(time.time())


# ====================================================================== cache list (17.5)

def test_cache_ttl_setting():
    assert pdata.cache_ttl_seconds(None) == 12 * 3600
    assert pdata.cache_ttl_seconds(type("O", (), {"player_cache_h": 2})()) == 2 * 3600
    assert pdata.cache_ttl_seconds(type("O", (), {"player_cache_h": "x"})()) == 12 * 3600
    # 2.0: waznosc wynika z "Odświeżanie filmów i seriali"
    assert pdata.cache_ttl_seconds(Options.defaults()) == 25 * 3600          # codziennie o 03:30
    assert pdata.cache_ttl_seconds(type("O", (), {"media_auto": "12"})()) == 12 * 3600
    assert pdata.cache_ttl_seconds(type("O", (), {"media_auto": "off"})()) == 14 * 24 * 3600


def test_stale_cache_shown_instantly_and_refreshed_in_background(e2root, xtream_source, secrets, sync_threads,
                                                                 monkeypatch):
    opts = Options.defaults()
    opts.media_auto = "12"                                    # "co 12 h"
    c1 = pdata.PlayerClient(xtream_source, http=FakeHttp(routes=_routes()), options=opts)
    c1.get_vod_categories()
    # kopia na dysku sprzed 13 h (TTL 12 h)
    monkeypatch.setattr(provider, "_now", lambda: time.time() + 13 * 3600)
    http = FakeHttp(routes=_routes())
    c2 = pdata.PlayerClient(xtream_source, http=http, options=opts)
    cats = c2.get_vod_categories()
    assert cats                                           # od razu z kopii
    assert http.count("get_vod_categories") == 1          # i odswiezenie w tle (tu synchronicznie)
    c2.get_vod_categories()
    assert http.count("get_vod_categories") == 1


def test_disk_cache_get_with_age(tmp_path):
    dc = provider.DiskCache(str(tmp_path), 10)
    assert dc.get_with_age("k") == (None, 0)
    dc.put("k", [1])
    v, age = dc.get_with_age("k")
    assert v == [1] and age < 5


# ====================================================================== przewijanie (17.6)

def test_jump_digits_and_cursor_model():
    assert pdata.jump_for_digit(0) == 10 and pdata.jump_for_digit(1) == 60 and pdata.jump_for_digit(9) == 540
    assert pdata.jump_label(10) == "10 s" and pdata.jump_label(180) == "3 min"
    cur = pdata.SeekCursor(600, 3600, 60)
    cur.move(3)
    assert cur.target == 780 and cur.delta == 180
    cur.move(-100)
    assert cur.target == 0
    cur.move(1000)
    assert cur.target == 3595
    assert "Skocz do" in cur.text() and "OK – skocz" in cur.text()
    assert pdata.remaining_text(600, 3600) == "Pozostało 50:00"
    assert pdata.remaining_text(1, 0) == ""


def _open_film_player(ui):
    _start, _films, det = _open_detail(ui)
    _press(det, "green")
    return det, ui.session.top()


def test_player_digit_jump_cursor_and_remaining(ui, monkeypatch):
    monkeypatch.setattr(pdata, "_active", [0])
    films, pl = _open_film_player(ui)
    assert pdata.player_active()
    ui.nav.pos = 600
    pl["pm_actions"].actions["3"]()                        # skok 3 min
    assert "Skok: 3 min" in pl["pm_seek"].text
    pl["pm_actions"].actions["right"]()
    assert ui.nav.pos == 780
    assert "Pozostało" in pl["pm_seek"].text
    pl["pm_actions"].actions["0"]()
    pl.seekBack()
    assert ui.nav.pos == 770
    # tryb kursora: strzalki przesuwaja znacznik, OK skacze, EXIT anuluje
    pl["pm_actions"].actions["up"]()
    assert pl["pm_cursor_actions"].enabled
    acts = pl["pm_cursor_actions"].actions
    acts["right"]()
    acts["right"]()
    assert ui.nav.pos == 770                               # jeszcze bez skoku
    acts["ok"]()
    assert ui.nav.pos == 790 and not pl["pm_cursor_actions"].enabled
    pl["pm_actions"].actions["down"]()
    acts["left"]()
    acts["cancel"]()
    assert ui.nav.pos == 790 and pl._pmCursor is None
    pl.leavePlayerOnExit()
    assert not pdata.player_active()


# ====================================================================== znaczniki i przyciski

def test_badges():
    assert pdata.badges({"lang": ["PL", "LEKTOR", "NAPISY"]}) == "PL lektor · napisy"
    assert pdata.badges({"lang": ["MULTI"]}) == "MULTI"
    assert pdata.badges({"lang": ["PL", "MULTI"]}) == "PL · multi"
    assert pdata.badges({}) == ""


def test_colour_buttons_consistent(ui):
    """Czerwony = wstecz, zielony = akcja/sortowanie, zolty = szukaj, niebieski = jezyk - zawsze podpisane."""
    start = ui.mod.open_player(ui.session)
    assert start["key_red"].text == "Wstecz" and start["key_yellow"].text == "Szukaj"
    assert start["key_blue"].text == "Język: Polskie" and start["key_green"].text == "Otwórz"
    _start, films = _open_film(ui)
    assert films["key_red"].text == "Wstecz" and films["key_green"].text == "Sortuj: Najnowsze"
    assert films["key_yellow"].text == "Szukaj" and films["key_blue"].text == "Język: Polskie"
    _press(films, "ok")
    det = ui.session.top()
    assert det["key_red"].text == "Wstecz" and det["key_green"].text == "Odtwórz"
    assert det["key_yellow"].text == "Szukaj"
    det.run(next(r for r in det.rows if r[1] == "fav"))
    assert pdata.get_store().is_favourite(det.item)
    assert any(r[0] == "Usuń z ulubionych" for r in det.rows)


def test_continue_row_on_top_only_when_needed(ui):
    start = ui.mod.open_player(ui.session)
    assert start.entries[0]["key"] == "search"
    _press(start, "cancel")
    st = pdata.get_store()
    st.set_resume({"kind": "vod", "id": 2001, "name": "Film"}, 300, 6000)
    start = ui.mod.open_player(ui.session)
    assert start.entries[0]["key"] == "continue" and start.entries[0]["right"] == "1"
    assert start.entries[1]["key"] == "resume" and start.entries[1]["item"]["id"] == 2001


def test_menu_offers_download_and_favourites(ui):
    _start, films = _open_film(ui)
    _press(films, "menu")
    labels = [e[0] for e in ui.session.top().fs_args[1]["list"]]
    assert labels[0] == "Szczegóły ›" and "Dodaj do ulubionych" in labels and "Pobierz na dysk" in labels
    assert any(l.startswith("Sortowanie:") for l in labels) and any(l.startswith("Język:") for l in labels)
    ui.session.answer(None)


def test_list_error_is_plain_polish(ui):
    from PLMaker.model import FetchError
    ui.http.add(r"get_vod_categories", FetchError("HTTP 500 http://example.invalid/x?password=testpass", "x", 500))
    start = ui.mod.open_player(ui.session)
    _select(start, lambda r: r["key"] == "vod")
    _press(start, "ok")
    cats = ui.session.top()
    assert cats["description"].text.startswith("Nie udało się pobrać listy od dostawcy. Sprawdź internet")
    assert TEST_PASS not in cats["description"].text


# ====================================================================== archiwum TV w Playerze (17.2)

def test_gui_archive_flow(ui, monkeypatch):
    import base64
    start_ts = NOW - 3600
    ui.http.add(r"get_simple_data_table", {"epg_listings": [
        {"title": base64.b64encode("Fakty".encode()).decode(), "start": "2026-11-30 19:00:00",
         "start_timestamp": str(start_ts), "stop_timestamp": str(start_ts + 1800), "has_archive": 1}]})
    monkeypatch.setattr(provider, "probe_url", lambda url, options=None, opener=None: {"ok": True, "status": 200})
    start = ui.mod.open_player(ui.session)
    _select(start, lambda r: r["key"] == "archive")
    _press(start, "ok")
    chans = ui.session.top()
    assert chans.mode == "archive" and len(chans.entries) == 1
    assert "archiwum" in chans["list"].list[0][2].kwargs.get("text", "")
    _press(chans, "ok")
    progs = ui.session.top()
    assert progs.mode == "archive_epg" and progs.entries[0]["name"] == "Fakty"
    assert progs["key_green"].text == "Odtwórz"
    _press(progs, "ok")
    pl = ui.session.top()
    played = ui.nav.playing.toString()
    assert "/timeshift/" in played and "/30/2026-11-30%3a19-00/" in played
    pl.leavePlayerOnExit()
    assert pdata.get_store().continue_items() == []


def test_poster_lru(tmp_path):
    d = str(tmp_path)
    for i in range(5):
        p = os.path.join(d, "%d.jpg" % i)
        with open(p, "wb") as f:
            f.write(b"x" * 100)
        os.utime(p, (1000 + i, 1000 + i))
    assert pdata.prune_posters(d, 250) == 3
    assert sorted(os.listdir(d)) == ["3.jpg", "4.jpg"]


def test_preview_fetch_one_at_a_time(ui, monkeypatch):
    """Audyt lens-gui-blocking: szybkie przewijanie listy filmow nie ustawia w kolejce panelu (1 zapytanie/s)
    zapytania o opis kazdej mijanej pozycji - najwyzej jedno naraz, potem tylko biezaca pozycja."""
    _start, films = _open_film(ui)
    films.entries = [{"kind": "vod", "id": 7000 + i, "name": "Film %d" % i, "ext": "mkv"} for i in range(6)]
    jobs = []
    monkeypatch.setattr(compat, "run_in_thread",
                        lambda fn, *a, on_done=None, on_error=None, **k: jobs.append((fn, a, on_done)))
    for i in range(6):
        films._goto(i)
        films._pvFocus()
        films._pvFetch()                                     # timer 400 ms po zatrzymaniu
    assert [(fn, a[1]["id"]) for fn, a, _d in jobs] == [(pdata.fetch_preview, 7000)]
    jobs[0][2]({})                                           # opis pierwszej przyszedl
    assert len(jobs) == 1 and films._pvTimer.isActive()      # pozycje 1-4 pominiete, start po opoznieniu
    films._pvTimer.fire()
    assert [a[1]["id"] for _fn, a, _d in jobs] == [7000, 7005]
    films._pvFetch()                                         # ten sam tytul w toku - bez duplikatu
    assert len(jobs) == 2
    films._markClosed()
    jobs[1][2]({})
    assert len(jobs) == 2 and not films._pvTimer.isActive()
