# -*- coding: utf-8 -*-
# PLMaker Player 2.0 - przeprojektowanie po uwagach wlasciciela z dekodera (30.11): ekran startowy bez sieci,
# filtr jezyka (Polskie / Wszystkie / Obce), wyszukiwanie, sortowanie, strona szczegolow z jedna leniwa
# okladka, sezony i odcinki, stronicowanie list, naglowek z logo (GPL-2.0-or-later)
from __future__ import annotations

import json
import time

import pytest

from conftest import TEST_PASS, TEST_USER, FakeHttp
from PLMaker import compat
from PLMaker import player as pdata
from PLMaker.model import Options
from test_player import _entry_texts, _open_detail, _open_film, _open_series_detail, _press, _select, ui  # noqa: F401

NOW = int(time.time())
_RealClient = pdata.PlayerClient


@pytest.fixture(autouse=True)
def _fresh_store():
    pdata.reset_store()
    yield
    pdata.reset_store()


# ====================================================================== jezyk: kategorie dostawcy

@pytest.mark.parametrize("name,country", [
    ("PL| FILMY LEKTOR", "pl"),
    ("PL | KOMEDIE", "pl"),
    ("POLSKIE SERIALE", "pl"),
    ("FILMY LEKTOR", "pl"),
    ("BAJKI DUBBING", "pl"),
    ("FILMY NAPISY", "pl"),
    ("|PL| VOD 4K", "pl"),
    ("NL | Films", "foreign"),
    ("NL| ACTIE", "foreign"),
    ("NL: Kinderfilms", "foreign"),
    ("DE: Action", "foreign"),
    ("DE | KINO 2024", "foreign"),
    ("EN| MOVIES", "foreign"),
    ("UK | DRAMA", "foreign"),
    ("US - Comedy", "foreign"),
    ("|FR| CINEMA", "foreign"),
    ("IT: Film Italiani", "foreign"),
    ("ES | Peliculas", "foreign"),
    ("TR: Diziler", "foreign"),
    ("AR - Aflam", "foreign"),
    ("EX-YU FILMOVI", "foreign"),
    ("[RU] Кино", "foreign"),
    ("DUTCH MOVIES", "foreign"),
    ("NETHERLANDS 4K", "foreign"),
    ("TURKISH SERIES", "foreign"),
    ("VOD [DE]", "foreign"),
    ("FILMY | NL", "foreign"),
    ("FILMY AKCJA", ""),
    ("NETFLIX", ""),
    ("4K UHD", ""),
    ("KINO NOWOSCI", ""),
])
def test_category_country(name, country):
    assert pdata.category_country(name) == country


@pytest.mark.parametrize("name,title", [
    ("PL| FILMY LEKTOR", "FILMY LEKTOR"), ("NL | Films", "Films"), ("DE: Action", "Action"),
    ("|FR| CINEMA", "CINEMA"), ("KINO", "KINO"), ("PL|", "PL|"),
])
def test_category_title_strips_country_prefix(name, title):
    assert pdata.category_title(name) == title


# ====================================================================== jezyk: tytuly + kategoria

@pytest.mark.parametrize("title,cat,cls,clean", [
    ("PL - Matrix (1999)", "", "pl", "Matrix"),
    ("Matrix [PL]", "EN| MOVIES", "pl", "Matrix"),                 # polski znacznik w tytule wygrywa
    ("Matrix LEKTOR", "NL | Films", "pl", "Matrix"),
    ("NL - De Aanslag", "", "foreign", "De Aanslag"),
    ("DE: Der Untergang", "", "foreign", "Der Untergang"),
    ("EN - The Matrix (1999)", "PL| FILMY", "foreign", "The Matrix"),
    ("Film (DE)", "", "foreign", "Film (DE)"),
    ("Some Film", "NL | Films", "foreign", "Some Film"),           # z kategorii dostawcy
    ("Some Film", "DE: Action", "foreign", "Some Film"),
    ("Jakis Film", "PL| KOMEDIE", "pl", "Jakis Film"),
    ("Jakis Film", "KINO", "", "Jakis Film"),
    ("IT (2017)", "", "", "IT"),                                   # tytul, nie kod kraju
    ("Pol Pot", "", "", "Pol Pot"),
    ("ES | Pelicula", "", "foreign", "Pelicula"),
])
def test_item_lang_class(title, cat, cls, clean):
    it = pdata._with_title({"name": title, "category_id": "1"}, {"1": cat})
    assert it["lang_class"] == cls and it["title_clean"] == clean


def test_lang_filter_modes_and_cycle():
    pl = pdata._with_title({"name": "Matrix PL"})
    nl = pdata._with_title({"name": "x", "category_id": "1"}, {"1": "NL | Films"})
    unk = pdata._with_title({"name": "Kino"})
    items = [pl, nl, unk]
    assert [i for i in items if pdata.lang_filter_match(i, "pl")] == [pl, unk]
    assert [i for i in items if pdata.lang_filter_match(i, "foreign")] == [nl]
    assert [i for i in items if pdata.lang_filter_match(i, "all")] == items
    assert [pdata.next_lang_filter(m) for m in ("pl", "all", "foreign")] == ["all", "foreign", "pl"]
    assert pdata.lang_filter_label("pl") == "Polskie"


def test_order_categories_polish_first_foreign_hidden():
    cats = [{"id": "1", "name": "NL | Films"}, {"id": "2", "name": "KINO"}, {"id": "3", "name": "PL| FILMY"},
            {"id": "4", "name": "DE: Action"}, {"id": "5", "name": "XXX Adult"}, {"id": "6", "name": "POLSKIE"}]
    assert [c["id"] for c in pdata.order_categories(cats, "pl")] == ["3", "6", "2", "5"]
    assert [c["id"] for c in pdata.order_categories(cats, "all")] == ["3", "6", "2", "1", "4", "5"]
    assert [c["id"] for c in pdata.order_categories(cats, "foreign")] == ["2", "1", "4", "5"]


def test_store_default_polish_and_migration_from_v1(e2root):
    st = pdata.get_store()
    assert st.lang_filter == "pl" and st.sort == "new"
    p = compat.path(pdata.STORE_PATH)
    compat.ensure_dir(compat.path(compat.DATA_DIR))
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "lang_filter": "all", "resume": {}}, f)
    pdata.reset_store()
    assert pdata.get_store().lang_filter == "pl"                  # stare "Wszystkie" -> "Polskie"
    st = pdata.get_store()
    st.set_lang_filter("all")
    st.save()
    pdata.reset_store()
    assert pdata.get_store().lang_filter == "all"                 # swiadomy wybor w 2.0 zostaje


# ====================================================================== wyszukiwanie

def _search_client(xtream_source, vod, series=(), cats=None):
    routes = [(r"action=get_vod_streams", list(vod)),
              (r"action=get_vod_categories", cats or [{"category_id": "1", "category_name": "KINO"},
                                                      {"category_id": "2", "category_name": "NL | Films"}]),
              (r"action=get_series_categories", []), (r"action=get_series", list(series))]
    return pdata.PlayerClient(xtream_source, http=FakeHttp(routes=routes), options=Options.defaults(), cache=False)


def _v(i, name, cat="1", year=None):
    d = {"stream_id": i, "name": name, "category_id": cat, "container_extension": "mkv"}
    if year:
        d["year"] = year
    return d


def test_search_ignores_tags_diacritics_case_and_partial_words(e2root, xtream_source, secrets):
    c = _search_client(xtream_source, [_v(1, "PL - Ząbki i Łódź nocą (2020) [LEKTOR]"), _v(2, "Inny")])
    for q in ("zabki", "ZĄBKI", "pl zabki", "zab lod", "Łódź NOCĄ lektor", "noc"):
        assert [r["id"] for r in c.search(q)] == [1], q
    assert c.search("zabki warszawa") == []
    assert c.search("  ") == []


def test_search_ranks_polish_versions_first(e2root, xtream_source, secrets):
    c = _search_client(xtream_source, [
        _v(1, "EN - Matrix", year=1999), _v(2, "Matrix", cat="2"), _v(3, "Matrix [PL]"), _v(4, "Matrix"),
        _v(5, "Matrix Reaktywacja PL"), _v(6, "The Matrix PL")],
        series=[{"series_id": 9, "name": "Matrix: Serial PL", "category_id": "5"}])
    res = c.search("matrix", "all")
    ids = [(r["kind"], r["id"]) for r in res]
    assert ids[:2] == [("vod", 3), ("vod", 4)]                    # dokladne: polskie, potem bez oznaczenia
    assert set(ids[2:4]) == {("vod", 1), ("vod", 2)}              # dokladne zagraniczne po polskich
    assert ("series", 9) in ids and ("vod", 6) == ids[-1]         # seriale tez; fragment na koncu
    assert {r["id"] for r in c.search("matrix", "pl")} == {3, 4, 5, 6, 9}


def test_recent_searches_kept_and_capped(e2root):
    st = pdata.get_store()
    for i in range(15):
        st.add_search("film %d" % i)
    st.add_search("FILM 3")
    assert st.recent_searches()[0] == "FILM 3" and len(st.recent_searches()) == pdata.MAX_SEARCHES
    st.save()
    pdata.reset_store()
    assert pdata.get_store().recent_searches()[0] == "FILM 3"


def test_gui_search_home_recent_and_clear(ui):
    st = pdata.get_store()
    st.add_search("testowy")
    start = ui.mod.open_player(ui.session)
    _select(start, lambda r: r["key"] == "search")
    _press(start, "ok")
    home = ui.session.top()
    assert home.mode == "search_home" and home.title == "Player › Szukaj"
    assert [r["label"] for r in home.entries] == ["Nowe wyszukiwanie…", "„testowy”"]
    home._goto(1)
    _press(home, "ok")
    res = ui.session.top()
    assert res.mode == "search" and res.entries and res.title == "Player › Szukaj › „testowy”"
    _press(res, "cancel")
    _press(home, "menu")
    ui.session.choose("Wyczyść ostatnie wyszukiwania")
    assert [r["key"] for r in home.entries] == ["new"]
    _press(home, "ok")
    assert type(ui.session.top()).__name__ == "VirtualKeyBoard"
    ui.session.answer("nieistniejacy tytul")
    empty = ui.session.top()
    assert empty.entries == [] and "Nic nie znaleziono" in empty["description"].text


def test_yellow_search_from_every_screen(ui):
    _start, films, det = _open_detail(ui)
    for scr in (films, det):
        _press(scr, "yellow")
        assert type(ui.session.top()).__name__ == "VirtualKeyBoard"
        ui.session.answer(None)


# ====================================================================== sortowanie

def test_sort_items_modes():
    items = [{"name": "B", "added": 1, "rating": "8"}, {"name": "a", "added": 3, "rating": ""},
             {"name": "C", "added": 2, "rating": "9.1"}]
    assert [i["name"] for i in pdata.sort_items(items, "new")] == ["a", "C", "B"]
    assert [i["name"] for i in pdata.sort_items(items, "az")] == ["a", "B", "C"]
    assert [i["name"] for i in pdata.sort_items(items, "rating")] == ["C", "B", "a"]
    assert [pdata.next_sort(m) for m in ("new", "az", "rating")] == ["az", "rating", "new"]


def test_gui_green_cycles_sort(ui):
    _start, films = _open_film(ui)
    assert [f["id"] for f in films.entries] == [2003, 2002, 2001]      # najnowsze najpierw
    _press(films, "green")
    assert films["key_green"].text == "Sortuj: A–Z" and "Sortowanie: A–Z" in films["status"].text
    assert [f["title_clean"] for f in films.entries] == sorted(f["title_clean"] for f in films.entries)
    assert pdata.get_store().sort == "az"
    _press(films, "green")
    _press(films, "green")
    assert pdata.get_store().sort == "new"


# ====================================================================== ekran startowy i wydajnosc

def _save_account(exp):
    from PLMaker import settings
    settings.save_state({"account": {"auth": True, "status": "Active", "exp_date": exp, "max_connections": 1}})


def test_start_screen_no_network_before_first_render(ui):
    _save_account(NOW + 200 * 86400)
    n = ui.http.count()
    start = ui.mod.open_player(ui.session)
    assert ui.http.count() == n                                   # zero zapytan do dostawcy
    status = start["status"].text
    assert status.startswith("Źródło: exa***.invalid") and "Konto ważne do %s" % pdata._date(NOW + 200 * 86400) \
        in status and "Język: Polskie" in status
    assert TEST_USER not in status and TEST_PASS not in status
    labels = [r["label"] for r in start.entries]
    assert labels == ["Szukaj…", "Filmy ›", "Seriale ›", "Archiwum TV ›", "Ulubione ›", "Pobrane ›"]


def test_start_screen_checks_account_in_background_when_unknown(ui, monkeypatch):
    seen = []
    real = ui.mod.PlayerScreen._render

    def spy(self, keep_index=None):
        seen.append(ui.http.count("player_api.php\\?username=[^&]*&password=[^&]*$"))
        return real(self, keep_index)

    monkeypatch.setattr(ui.mod.PlayerScreen, "_render", spy)
    start = ui.mod.open_player(ui.session)
    assert seen[0] == 0                                           # pierwsze rysowanie przed zapytaniem
    assert ui.http.count("player_api.php\\?username=[^&]*&password=[^&]*$") == 1
    assert "Konto" in start["status"].text and "sprawdzam" not in start["status"].text


def test_account_line_and_masked_host():
    assert pdata.masked_host("line.example.com:8080") == "lin***.exa***.com"
    assert pdata.masked_host("http://10.1.2.3:80/") == "10.1.*.*"
    assert pdata.account_line({"auth": True, "status": "Active", "exp_date": NOW + 100 * 86400}, NOW) \
        .startswith("Konto ważne do ")
    assert "zostało 3 dni" in pdata.account_line({"auth": True, "exp_date": NOW + 3 * 86400 + 60}, NOW)
    assert pdata.account_line({"auth": True, "status": "Active", "exp_date": None}) == "Konto ważne bez terminu"
    assert pdata.account_line({"status": "Expired", "exp_date": NOW - 86400}, NOW).startswith("Konto wygasło")
    assert pdata.account_line({"http_ok": False, "error": "network"}) == "Konto: serwer nie odpowiada"
    assert pdata.account_line(None) == ""


def test_list_renders_only_visible_page(ui):
    big = [{"stream_id": 5000 + i, "name": "PL Film %03d" % i, "category_id": "10", "added": 2000000000 - i,
            "container_extension": "mp4"} for i in range(40)]
    ui.http.add(r"action=get_vod_streams&category_id=10", big)
    start = ui.mod.open_player(ui.session)
    _select(start, lambda r: r["key"] == "vod")
    _press(start, "ok")
    _press(ui.session.top(), "ok")
    films = ui.session.top()
    page = ui.mod.PAGE
    assert len(films.entries) == 40 and len(films["list"].list) == page
    assert "1–%d z 40" % page in films["status"].text
    _press(films, "pageDown")
    assert films._index == page and films["list"].list[0][0][0] == page
    assert "%d–%d z 40" % (page + 1, 2 * page) in films["status"].text
    _press(films, "up")
    assert films._index == page - 1 and films["list"].list[0][0][0] == 0


def test_empty_states_explain_what_to_do(ui):
    start = ui.mod.open_player(ui.session)
    _select(start, lambda r: r["key"] == "favourites")
    _press(start, "ok")
    fav = ui.session.top()
    assert fav.title == "Player › Ulubione" and "Dodaj do ulubionych" in fav["description"].text
    _press(fav, "cancel")
    _press(start, "menu")
    ui.session.choose("Kontynuuj oglądanie – cała lista")
    assert "Gdy wyjdziesz z filmu w trakcie" in ui.session.top()["description"].text


def test_header_has_logo_author_and_fallback(ui, monkeypatch):
    skin = ui.mod._list_skin()
    assert 'ePixmap pixmap="' in skin and "logo_60.png" in skin and 'alphatest="blend"' in skin
    assert "by Grabowski98" in skin and 'size="164,60"' in skin
    assert "by Grabowski98" in ui.mod._detail_skin()
    monkeypatch.setattr(ui.mod, "logo_path", lambda: "")
    skin = ui.mod._list_skin()
    assert "ePixmap" not in skin and 'text="PLMaker"' in skin and "by Grabowski98" in skin


# ====================================================================== okladki tylko na ekranie szczegolow

@pytest.fixture
def posters(ui, monkeypatch):
    calls = []

    def fake(self, url, cancel=None):
        calls.append((url, cancel))
        return ""

    monkeypatch.setattr(_RealClient, "poster_path", fake)
    return calls


def test_lists_never_download_posters(ui, posters):
    start, films = _open_film(ui)
    for _ in range(3):
        _press(films, "down")
    _press(films, "blue")
    ui.session.run_timers(rounds=5)
    assert posters == []
    assert ui.http.count("get_vod_info") == 0                     # bez szczegolow przy przewijaniu


def test_detail_loads_one_poster_lazily(ui, posters):
    _start, films, det = _open_detail(ui)
    assert posters == [] and det["poster_ph"].text == ui.mod.POSTER_LOADING   # zaslepka od razu
    ui.session.run_timers(rounds=3)
    assert len(posters) == 1 and posters[0][0].startswith("http://example.invalid/cover/")
    assert det["poster_ph"].text == ui.mod.POSTER_NONE            # pobranie nieudane - napis zamiast okladki
    cancel = posters[0][1]
    _press(det, "cancel")
    assert cancel.is_set()                                        # wyjscie przerywa pobieranie


def test_leaving_detail_before_delay_downloads_nothing(ui, posters):
    _start, films, det = _open_detail(ui)
    _press(det, "cancel")
    ui.session.run_timers(rounds=3)
    assert posters == []


def test_posters_setting_off(ui, posters, monkeypatch):
    monkeypatch.setattr(pdata, "posters_enabled", lambda options=None: False)
    _start, films, det = _open_detail(ui)
    ui.session.run_timers(rounds=3)
    assert posters == [] and det["poster_ph"].text == ui.mod.POSTER_NONE
    assert pdata.posters_enabled.__name__ == "<lambda>"


def test_posters_enabled_option():
    assert pdata.posters_enabled(None) is True
    assert pdata.posters_enabled(type("O", (), {"player_posters": False})()) is False
    assert pdata.posters_enabled(type("O", (), {"player_posters": "nie"})()) is False


def test_poster_path_cancel_and_cache(e2root, xtream_source, secrets, monkeypatch):
    import threading
    http = FakeHttp(routes=[(r"/cover/", b"\xff\xd8jpeg")])
    c = pdata.PlayerClient(xtream_source, http=http, options=Options.defaults())
    ev = threading.Event()
    ev.set()
    assert c.poster_path("http://example.invalid/cover/1.jpg", ev) == ""
    assert http.count() == 0                                      # przerwane przed pobraniem
    path = c.poster_path("http://example.invalid/cover/1.jpg", threading.Event())
    assert path and path.startswith(pdata.poster_dir())
    assert c.poster_path("http://example.invalid/cover/1.jpg") == path and http.count() == 1   # z pamieci


# ====================================================================== szczegoly: film i serial

def test_detail_shows_plot_year_duration_genre(ui):
    _start, films, det = _open_detail(ui)
    assert det["plot"].text == "Opis filmu testowego."
    meta = det["meta"].text
    assert "2019" in meta and "1:52:30" in meta and "PL lektor" in meta
    assert "Gatunek: Dramat" in det["extra"].text
    assert [r[0] for r in det.rows] == ["Odtwórz", "Dodaj do ulubionych", "Pobierz na dysk"]
    _press(det, "info")
    assert "Opis filmu testowego." in ui.session.top().text


def test_series_detail_season_switch_and_watched_marks(ui):
    series, det = _open_series_detail(ui)
    st = pdata.get_store()
    s1 = det.season_episodes()
    st.mark_watched(s1[0])
    det.refresh()
    ep_rows = [r for r in det.rows if r[1] == "ep"]
    assert ep_rows[0][0].startswith("✓") and not ep_rows[1][0].startswith("✓")
    assert det.rows[0][0].startswith("Odtwórz S01E02")            # nastepny po obejrzanym
    assert "← / → zmień sezon" in det["season"].text and "(1 z 2)" in det["season"].text
    _press(det, "right")
    assert det.season_idx == 1 and "(2 z 2)" in det["season"].text
    assert det["actions_list"].getSelectionIndex() == next(i for i, r in enumerate(det.rows) if r[1] == "ep")
    _press(det, "right")
    assert det.season_idx == 1
    _press(det, "left")
    assert det.season_idx == 0
    st.set_resume(dict(s1[1], name="x"), 120, 2700)
    det.refresh()
    assert det.rows[0][0] == "Wznów S01E02 od 02:00"
    assert det["key_green"].text == "Wznów S01E02 od 02:00"


def test_series_detail_continue_one_press(ui):
    series, det = _open_series_detail(ui)
    ep = det.season_episodes()[1]
    pdata.get_store().set_resume(ep, 120, 2700)
    det.refresh()
    _press(det, "green")
    pl = ui.session.top()
    ui.session.run_timers(rounds=3)
    assert ui.nav.seeks == [120] and pl.pm.current["id"] == ep["id"]
    assert len(pl.pm.playlist) == len(det.episodes)               # kolejne odcinki wlacza sie same


def test_info_on_list_opens_details(ui):
    _start, films = _open_film(ui)
    _press(films, "info")
    assert type(ui.session.top()).__name__ == "DetailScreen"


def test_breadcrumbs_everywhere(ui):
    start = ui.mod.open_player(ui.session)
    assert start.title == "Player"
    _select(start, lambda r: r["key"] == "series")
    _press(start, "ok")
    cats = ui.session.top()
    assert cats.title == "Player › Seriale"
    assert [c["name"] for c in cats.entries] == ["PL| SERIALE"]     # EN| SERIES ukryte (Polskie)
    _press(cats, "blue")
    assert [c["name"] for c in cats.entries] == ["PL| SERIALE", "EN| SERIES"]
    _press(cats, "ok")
    assert ui.session.top().title == "Player › Seriale › SERIALE"
