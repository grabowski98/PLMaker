# -*- coding: utf-8 -*-
# PLMaker Player (UX_SPEC par. 16): dane, wznawianie, referencje uslug, nawigacja, odtwarzacz (GPL-2.0-or-later)
from __future__ import annotations

import json
import logging
import os
import sys

import pytest

from conftest import TEST_BASE, TEST_PASS, TEST_USER, FakeHttp, DEFAULT_ROUTES
from PLMaker import compat, provider
from PLMaker import player as pdata
from PLMaker.model import Options, SourceConfig

VOD_INFO = {"info": {"plot": "Opis filmu testowego.", "duration": "01:52:30", "genre": "Dramat",
                     "rating": "7.4", "releasedate": "2019-05-01", "director": "Ktoś"},
            "movie_data": {"stream_id": 2001, "name": "PL Testowy Film (2019)", "container_extension": "mkv"}}


def _routes():
    return [(r"action=get_vod_info", VOD_INFO)] + list(DEFAULT_ROUTES)


@pytest.fixture(autouse=True)
def _fresh_store():
    pdata.reset_store()
    yield
    pdata.reset_store()


@pytest.fixture
def client(e2root, xtream_source, secrets):
    http = FakeHttp(routes=_routes())
    return pdata.PlayerClient(xtream_source, http=http, options=Options.defaults())


# ====================================================================== dostepnosc i referencje

def test_is_available(xtream_source):
    assert pdata.is_available(xtream_source)
    assert not pdata.is_available(None)
    m3u = provider.detect_source("http://example.invalid/lista.m3u")
    assert not pdata.is_available(m3u)
    assert pdata.is_available(SourceConfig(link=TEST_BASE, username=TEST_USER, password=TEST_PASS))
    assert not pdata.is_available(SourceConfig(link=""))


def test_service_ref_vod_and_episode(xtream_source, secrets):
    opts = Options.defaults()
    ref = pdata.service_ref_string(xtream_source, {"kind": "vod", "id": 2001, "ext": "mkv",
                                                   "name": "Film: część 2"}, opts)
    assert ref.startswith("5002:0:1:0:0:0:0:0:0:0:http%3a//example.invalid%3a8080/movie/")
    assert ref.endswith("/2001.mkv:Film - część 2")
    assert ref.count(":") == 11                       # dwukropki w URL zakodowane jako %3a
    opts.service_type_series = 4097
    ep = {"kind": "episode", "id": 102, "ext": "mp4", "season": 1, "episode": 2, "title": "Drugi"}
    ref = pdata.service_ref_string(xtream_source, ep, opts)
    assert ref.startswith("4097:") and "/series/" in ref and ref.endswith(":S01E02 Drugi")


def test_service_type_falls_back_when_player_missing(monkeypatch):
    monkeypatch.setattr(compat, "available_service_types", lambda: [(4097, "gst")])
    assert pdata.service_type_for("vod", Options.defaults()) == 4097
    opts = Options.defaults()
    opts.service_type_vod = 1
    assert pdata.service_type_for("vod", opts) == 4097


# ====================================================================== klient

def test_client_categories_streams_and_cache(client):
    cats = client.get_vod_categories()
    assert [c["id"] for c in cats][:2] == ["10", "11"]
    films = client.get_vod_streams("10")
    f = films[0]
    assert f["kind"] == "vod" and f["id"] == 2001 and f["year"] == 2019 and f["rating"] == "7.1"
    assert f["ext"] == "mkv" and f["icon"].startswith("http://example.invalid/cover/")
    n = client.http.count()
    client.get_vod_streams("10")
    assert client.http.count() == n                   # pamiec
    other = pdata.PlayerClient(client.source, http=FakeHttp(routes=_routes()), options=client.options)
    other.get_vod_streams("10")
    assert other.http.count() == 0                    # DiskCache z TTL
    other.get_vod_streams("10", force=True)
    assert other.http.count() == 1


def test_client_vod_info(client):
    info = client.get_vod_info(2001)
    assert info["plot"] == "Opis filmu testowego."
    assert info["duration"] == 6750 and info["genre"] == "Dramat" and info["year"] == 2019
    assert "vod_id=2001" in client.http.calls[-1]


def test_client_series_info_sorted(client):
    series = client.get_series("20")
    assert series and series[0]["kind"] == "series"
    info = client.get_series_info(1)
    eps = info["episodes"]
    assert [(e["season"], e["episode"]) for e in eps] == sorted((e["season"], e["episode"]) for e in eps)
    assert [s["season"] for s in info["seasons"]] == sorted(s["season"] for s in info["seasons"])
    assert info["seasons"][0]["name"] == "Sezon 1"
    assert all(e["series_id"] == 1 and e["kind"] == "episode" for e in eps)


def test_panel_calls_go_through_throttle(e2root, xtream_source, secrets, monkeypatch):
    calls = []

    def fake_panel_call(fn, cancel=None):
        calls.append(True)
        return fn()

    monkeypatch.setattr(provider, "_panel_call", fake_panel_call)
    http = provider.HttpClient(Options.defaults())
    monkeypatch.setattr(http, "_get_buffer", lambda url, max_bytes: bytearray(b'[{"category_id":"1","category_name":"A"}]'))
    c = pdata.PlayerClient(xtream_source, http=http, options=Options.defaults(), cache=False)
    assert c.get_vod_categories(force=True)[0]["name"] == "A"
    assert calls == [True]


def test_search_whole_catalogue_once(client):
    res = client.search("testowy film")
    assert res and all("Testowy Film" in r["title_clean"] for r in res)
    assert client.http.count("action=get_vod_streams(?!&category_id)") == 1    # caly katalog, bez kategorii
    n = client.http.count()
    res = client.search("SERIAL drugi")
    assert res and res[0]["kind"] == "series"
    assert client.http.count() == n                    # drugi raz z pamieci podrecznej
    assert client.search("   ") == []


# ---------------------------------------------------------------- tytuly i jezyk (wymaganie wlasciciela 30.11)

@pytest.mark.parametrize("raw,clean,tags,year", [
    ("PL - Matrix (1999)", "Matrix", ["PL"], 1999),
    ("The Matrix [PL]", "The Matrix", ["PL"], None),
    ("Matrix (PL) LEKTOR", "Matrix", ["PL", "LEKTOR"], None),
    ("PL: Matrix", "Matrix", ["PL"], None),
    ("PL Matrix", "Matrix", ["PL"], None),
    ("pl - matrix", "matrix", ["PL"], None),
    ("|PL| Matrix 1999", "Matrix", ["PL"], 1999),
    ("Matrix - PL", "Matrix", ["PL"], None),
    ("Matrix PL", "Matrix", ["PL"], None),
    ("Matrix | PL |", "Matrix", ["PL"], None),
    ("Matrix [PL SUB]", "Matrix", ["NAPISY"], None),
    ("Matrix PL SUB", "Matrix", ["NAPISY"], None),
    ("Matrix (2023) PL NAPISY", "Matrix", ["NAPISY"], 2023),
    ("Matrix NAPISY", "Matrix", ["NAPISY"], None),
    ("Matrix DUBBING PL", "Matrix", ["PL", "DUBBING"], None),
    ("PL | Ząbki (2020) [Dubbing]", "Ząbki", ["PL", "DUBBING"], 2020),
    ("Zielona mila 1999 PL Lektor", "Zielona mila", ["LEKTOR"], 1999),
    ("Matrix [POL]", "Matrix", ["PL"], None),
    ("Matrix (PL/EN)", "Matrix", ["PL", "EN"], None),
    ("EN - The Matrix (1999)", "The Matrix", ["EN"], 1999),
    ("Matrix ENG", "Matrix", ["EN"], None),
    ("Matrix MULTI", "Matrix", ["MULTI"], None),
    ("Men in Black ENG SUB", "Men in Black", ["EN", "SUB"], None),
    ("Plan B (2010)", "Plan B", [], 2010),
    ("Planeta Singli", "Planeta Singli", [], None),
    ("Pol Pot", "Pol Pot", [], None),
    ("Ten", "Ten", [], None),
    ("1917 (2019)", "1917", [], 2019),
    ("2012", "2012", [], None),
    ("Gra o tron", "Gra o tron", [], None),
])
def test_parse_title_variants(raw, clean, tags, year):
    assert pdata.parse_title(raw) == (clean, tags, year)


@pytest.mark.parametrize("title", ["PL - Matrix (1999)", "The Matrix [PL]", "Matrix (PL) LEKTOR",
                                   "|PL| MATRIX 1999", "Matrix: Reaktywacja PL"])
def test_title_matches_matrix(title):
    item = pdata._with_title({"name": title})
    assert pdata.title_matches(item, "matrix")
    assert pdata.title_matches(item, "MATRIX")
    assert pdata.title_matches(item, "pl matrix")              # 2.0: znaczniki PL w zapytaniu sa pomijane
    assert pdata.title_matches(item, "matr")                   # fragment slowa
    assert not pdata.title_matches(item, "matrix titanic")


def test_title_matches_diacritics_and_words():
    item = pdata._with_title({"name": "PL - Ząbki i Łódź nocą (2020) [LEKTOR]"})
    assert pdata.title_matches(item, "zabki")
    assert pdata.title_matches(item, "lodz zabki")               # wszystkie slowa, dowolna kolejnosc
    assert pdata.title_matches(item, "Łódź NOCĄ")
    assert not pdata.title_matches(item, "zabki warszawa")


def test_lang_labels_and_filter():
    mk = lambda name, cat="": pdata._with_title({"name": name, "category_id": "1"}, {"1": cat})  # noqa: E731
    lektor, napisy, en, plain = mk("Matrix PL LEKTOR"), mk("Matrix [PL SUB]"), mk("EN - Matrix"), mk("Matrix")
    assert [pdata.lang_label(i) for i in (lektor, napisy, en, plain)] == ["PL lektor", "PL napisy", "EN", ""]
    assert pdata.lang_label(mk("Matrix", "PL| FILMY DUBBING")) == "PL dubbing"   # jezyk z kategorii dostawcy
    items = [lektor, napisy, en, plain]
    # 2.0: "Polskie" ukrywa tylko wyraznie zagraniczne; bez oznaczenia zostaje
    assert [i for i in items if pdata.lang_filter_match(i, "pl")] == [lektor, napisy, plain]
    assert [i for i in items if pdata.lang_filter_match(i, "foreign")] == [en]
    nl = mk("Some Film", "NL | Films")
    assert pdata.lang_class(nl) == "foreign" and pdata.lang_label(nl) == "NL"
    assert not pdata.lang_filter_match(nl, "pl")
    assert all(pdata.lang_filter_match(i, "all") for i in items)


def test_search_matrix_variants_and_lang_filter(e2root, xtream_source, secrets):
    vod = [{"stream_id": i + 1, "name": n, "category_id": "1", "container_extension": "mkv"}
           for i, n in enumerate(["PL - Matrix (1999)", "The Matrix [PL]", "Matrix (PL) LEKTOR",
                                  "EN - The Matrix Reloaded (2003)", "Matrix Rewolucje PL NAPISY", "Szeregowiec Ryan"])]
    routes = [(r"action=get_vod_streams", vod), (r"action=get_vod_categories", [{"category_id": "1",
              "category_name": "FILMY"}]), (r"action=get_series_categories", []),
              (r"action=get_series", [{"series_id": 5, "name": "PL - Matrix: serial", "category_id": "2"}])]
    c = pdata.PlayerClient(xtream_source, http=FakeHttp(routes=routes), options=Options.defaults(), cache=False)
    names = [r["name"] for r in c.search("matrix")]
    assert len(names) == 6 and "Szeregowiec Ryan" not in names
    assert names[0] in ("PL - Matrix (1999)", "Matrix (PL) LEKTOR")    # dokladne trafienie najpierw
    pl = c.search("MATRIX", "pl")
    assert {r["id"] for r in pl} == {1, 2, 3, 5, 5} and all(r["kind"] in ("vod", "series") for r in pl)
    obce = c.search("matrix", "foreign")
    assert [r["name"] for r in obce] == ["EN - The Matrix Reloaded (2003)"]


def test_lang_filter_persisted(e2root):
    st = pdata.get_store()
    assert st.lang_filter == "pl"                              # 2.0: domyslnie "Polskie"
    st.set_lang_filter("foreign")
    st.save()
    pdata.reset_store()
    assert pdata.get_store().lang_filter == "foreign"
    pdata.get_store().set_lang_filter("bzdura")
    assert pdata.get_store().lang_filter == "pl"


def test_no_secrets_in_logs(client, caplog):
    caplog.set_level(logging.DEBUG)
    client.get_vod_categories()
    client.get_vod_info(2001)
    client.service_ref({"kind": "vod", "id": 2001, "ext": "mkv", "name": "x"})
    text = caplog.text
    assert TEST_PASS not in text and TEST_USER not in text


# ====================================================================== magazyn i logika odtwarzania

def test_store_resume_thresholds_and_file(e2root):
    st = pdata.get_store()
    item = {"kind": "vod", "id": 2001, "name": "Film", "ext": "mkv", "icon": "http://h/%s.jpg" % TEST_PASS}
    assert st.set_resume(item, 10, 6000) == 0                 # za wczesnie
    assert st.set_resume(item, 754, 6000) == 754
    assert st.set_resume({"kind": "vod", "id": 5}, 5950, 6000) == 0    # obejrzane
    st.add_recent(item)
    assert st.toggle_favourite(item) is True
    assert st.save()
    p = compat.path("/etc/enigma2/plmaker/player.json")
    raw = open(p, encoding="utf-8").read()
    data = json.loads(raw)
    assert data["resume"]["vod:2001"]["pos"] == 754
    assert "/movie/" not in raw
    pdata.reset_store()
    st2 = pdata.get_store()
    assert st2.get_resume(item) == 754 and st2.is_favourite(item)
    assert st2.toggle_favourite(item) is False
    assert [r["id"] for r in st2.recent_items()] == [2001]
    assert st2.continue_items()[0]["id"] == 2001


def test_store_strips_secret_icons(secrets):
    safe = pdata.safe_item({"kind": "vod", "id": 1, "icon": "http://h/%s/%s/1.jpg" % (TEST_USER, TEST_PASS),
                            "plot": "x"})
    assert "icon" not in safe and "plot" not in safe


def test_controller_stop_eof_next(e2root):
    eps = [{"kind": "episode", "id": i, "season": 1, "episode": i, "series_id": 9} for i in (1, 2)]
    c = pdata.PlaybackController(eps, 0)
    c.started()
    assert c.stop(600, 2700) == 600
    assert c.store.get_resume(eps[0]) == 600
    nxt = c.eof()
    assert nxt["id"] == 2 and c.store.get_resume(eps[0]) == 0
    assert c.advance()["id"] == 2 and c.next_item() is None
    film = pdata.PlaybackController([{"kind": "vod", "id": 7}], 0)
    assert film.eof() is None


def test_controller_pending_resume_seek_keeps_position(e2root):
    # Audyt player: wyjscie przed skokiem "Wznow od" nie kasuje zapamietanej pozycji
    item = {"kind": "vod", "id": 77}
    c = pdata.PlaybackController([item], 0)
    c.store.set_resume(item, 3600, 8160)
    c.started()
    c.expect_seek(3600)
    c.update(2, 0)
    c.update(None, None)
    assert c.stop() == 3600 and c.store.get_resume(item) == 3600
    c.seek_done()
    c.update(3700, 8160)
    assert c.stop() == 3700 and c.store.get_resume(item) == 3700
    c.expect_seek(0)                             # start od poczatku: dotychczasowe zachowanie
    c.update(2)
    assert c.stop() == 0 and c.store.get_resume(item) == 0


def test_countdown():
    ticks, done = [], []
    cd = pdata.Countdown(3, ticks.append, lambda: done.append(True))
    cd.start()
    for _ in range(5):
        if cd._timer.isActive():
            cd._timer.fire()
    assert ticks == [3, 2, 1] and done == [True]
    cd2 = pdata.Countdown(10, ticks.append, lambda: done.append("x"))
    cd2.start()
    cd2.cancel()
    assert not cd2._timer.isActive() and "x" not in done


def test_helpers():
    assert pdata.fmt_time(754) == "12:34" and pdata.fmt_time(3754) == "1:02:34"
    assert pdata.parse_duration("01:52:30") == 6750 and pdata.parse_duration("112 min") == 6720
    assert pdata.parse_duration("", None, 0) == 0
    assert pdata.fold("Łódź  Żółć") == "lodz zolc"


# ====================================================================== GUI na atrapie Enigmy

class _Seek(object):
    def __init__(self, nav):
        self.nav = nav

    def isCurrentlySeekable(self):
        return 1

    def getPlayPosition(self):
        return [0, self.nav.pos * 90000]

    def getLength(self):
        return [0, self.nav.length * 90000]

    def seekTo(self, pts):
        self.nav.seeks.append(pts // 90000)
        self.nav.pos = pts // 90000

    def seekRelative(self, direction, pts):
        self.nav.pos += direction * pts // 90000


class _Service(object):
    def __init__(self, nav):
        self._seek = _Seek(nav)

    def seek(self):
        return self._seek


class FakeNav(object):
    def __init__(self, playing=None):
        self.playing = playing
        self.played = []
        self.pos = 0
        self.length = 6000
        self.seeks = []

    def getCurrentlyPlayingServiceOrGroup(self):
        return self.playing

    def getCurrentService(self):
        return _Service(self) if self.playing is not None else None

    def playService(self, ref, *a, **k):
        self.played.append(ref)
        self.playing = ref
        self.pos = 0

    def stopService(self):
        self.playing = None


@pytest.fixture
def ui(gui, xtream_source, secrets, monkeypatch):
    from conftest import FakeSession  # noqa: F401
    Screen = sys.modules["Screens.Screen"].Screen

    class MoviePlayer(Screen):
        instance = None

        def __init__(self, session, service, slist=None, lastservice=None, fromMovieSelection=True):
            Screen.__init__(self, session)
            self.lastservice = lastservice or session.nav.getCurrentlyPlayingServiceOrGroup()
            self.shown = False
            session.nav.playService(service)
            MoviePlayer.instance = self
            self.onClose.append(self._mpClose)

        def _mpClose(self):
            MoviePlayer.instance = None
            self.session.nav.playService(self.lastservice)

        def doSeekRelative(self, pts):
            seek = self.session.nav.getCurrentService().seek()
            seek.seekRelative(1 if pts > 0 else -1, abs(pts))

    monkeypatch.setattr(gui.enigma.modules["Screens.InfoBar"], "MoviePlayer", MoviePlayer, raising=False)
    sys.modules.pop("PLMaker.ui_player", None)
    from PLMaker import ui_player
    ui_player.reset_player_class()
    prev = gui.enigma.enigma.eServiceReference("1:0:19:1:1:1:C00000:0:0:0:")
    gui.session.nav = FakeNav(prev)
    http = FakeHttp(routes=_routes())
    real = pdata.PlayerClient
    monkeypatch.setattr(pdata, "load_source", lambda: xtream_source)
    monkeypatch.setattr(pdata, "PlayerClient", lambda source, options=None: real(source, http=http, options=options))
    yield type("UI", (), {"mod": ui_player, "session": gui.session, "nav": gui.session.nav, "prev": prev,
                          "http": http, "MoviePlayer": MoviePlayer})
    ui_player.reset_player_class()
    sys.modules.pop("PLMaker.ui_player", None)


def _press(screen, key):
    return screen["actions"].actions[key]()


def _select(screen, pred):
    for i, it in enumerate(screen.entries):
        if pred(it):
            screen._goto(i)
            return it
    raise AssertionError("brak pozycji: %s" % [it.get("name") or it.get("label") for it in screen.entries])


def _entry_texts(screen, idx):
    """(tytul, prawa kolumna) wiersza listy o indeksie idx (lista rysuje tylko widoczna strone)."""
    for e in screen["list"].list:
        if e[0][0] == idx:
            return e[1].kwargs.get("text", ""), e[2].kwargs.get("text", "")
    raise AssertionError("wiersz %d nie jest na stronie" % idx)


def _open_film(ui, film_id=2001):
    start = ui.mod.open_player(ui.session)
    assert start.title == "Player"
    assert [r["key"] for r in start.entries] == ["search", "vod", "series", "archive", "favourites",
                                              "downloads"]   # "Kontynuuj" tylko gdy jest co wznowic
    _select(start, lambda r: r["key"] == "vod")
    _press(start, "ok")                                      # Filmy (VOD)
    cats = ui.session.top()
    assert cats.mode == "vod_cats" and cats.entries
    assert cats.title == "Player › Filmy"
    _press(cats, "ok")                                       # pierwsza kategoria (polska)
    films = ui.session.top()
    assert films.mode == "vod" and films.title == "Player › Filmy › FILMY LEKTOR"
    _select(films, lambda f: f["id"] == film_id)
    return start, films


def _open_detail(ui, film_id=2001):
    start, films = _open_film(ui, film_id)
    _press(films, "ok")
    det = ui.session.top()
    assert type(det).__name__ == "DetailScreen"
    return start, films, det


def test_gui_play_film_resume_and_restore_tv(ui):
    start, films, det = _open_detail(ui)
    assert det.title == "Player › Filmy › FILMY LEKTOR › Testowy Film"
    assert det["key_green"].text == "Odtwórz"
    _press(det, "green")
    pl = ui.session.top()
    assert type(pl).__name__ == "PLMakerMoviePlayer"
    assert "/movie/" in ui.nav.playing.toString() and ui.nav.playing.toString().startswith("5002:")
    ui.nav.pos = 754
    pl.seekFwd()                                             # -> = +30 s
    assert ui.nav.pos == 784
    pl.leavePlayerOnExit()                                   # EXIT wraca do szczegolow
    assert ui.session.top() is det
    assert ui.nav.playing is None                            # strumien zatrzymany, TV dopiero przy wyjsciu
    store = pdata.get_store()
    assert store.get_resume({"kind": "vod", "id": 2001}) == 784
    raw = open(compat.path("/etc/enigma2/plmaker/player.json"), encoding="utf-8").read()
    assert TEST_PASS not in raw and TEST_USER not in raw
    assert [r[0] for r in det.rows][:2] == ["Wznów od 13:04", "Od początku"]
    _press(det, "cancel")
    assert "▶ 13:04" in _entry_texts(films, films._index)[1]          # znacznik wznowienia na liscie
    _press(films, "ok")
    det = ui.session.top()
    _press(det, "green")                                     # Wznow - bez dodatkowego pytania
    pl = ui.session.top()
    ui.session.run_timers(rounds=3)
    assert ui.nav.seeks == [784]
    pl.leavePlayer()                                         # STOP
    while ui.session.top() is not None:
        _press(ui.session.top(), "cancel")
    assert ui.nav.playing is ui.prev
    assert ui.nav.played[-1] is ui.prev


def test_gui_exit_without_playback_keeps_tv(ui):
    start = ui.mod.open_player(ui.session)
    n = len(ui.nav.played)
    _press(start, "cancel")
    assert ui.nav.playing is ui.prev and len(ui.nav.played) == n


def _open_series_detail(ui, sid=1):
    start = ui.mod.open_player(ui.session)
    _select(start, lambda r: r["key"] == "series")
    _press(start, "ok")
    cats = ui.session.top()
    _press(cats, "ok")
    series = ui.session.top()
    assert series.mode == "series"
    _select(series, lambda s: s["id"] == sid)
    _press(series, "ok")
    det = ui.session.top()
    assert type(det).__name__ == "DetailScreen" and det.is_series
    return series, det


def test_gui_series_next_episode_autoplay(ui):
    series, det = _open_series_detail(ui)
    assert len(det.seasons) == 2 and det.season_idx == 0
    keys = [r[1] for r in det.rows]
    assert keys[:2] == ["next", "fav"] and keys[2] == "ep"
    det.run(("", "fav", None))
    assert pdata.get_store().is_favourite({"kind": "series", "id": 1})
    first_ep = keys.index("ep")
    det["actions_list"].moveToIndex(first_ep)
    first = det.rows[first_ep][2]
    _press(det, "ok")
    pl = ui.session.top()
    assert "/series/" in ui.nav.playing.toString()
    assert "/%d." % first["id"] in ui.nav.playing.toString()
    assert pl.pm.index == 0 and len(pl.pm.playlist) == len(det.episodes)
    ui.nav.pos = ui.nav.length                               # koniec odcinka (EOF w srodku = przerwanie)
    pl.doEofInternal(True)
    nxt = ui.session.top()
    assert type(nxt).__name__ == "NextEpisodeScreen"
    assert "Start za 10 s" in nxt["text"].text
    ui.session.run_timers(rounds=12)                         # odliczanie 10 s -> autoodtwarzanie
    assert ui.session.top() is pl
    assert pl.pm.index == 1
    assert "/%d." % pl.pm.current["id"] in ui.nav.playing.toString()
    ui.nav.pos = ui.nav.length
    if pl.pm.next_item() is not None:
        pl.doEofInternal(True)
        ui.session.top()["actions"].actions["cancel"]()     # EXIT w odliczaniu
    else:
        pl.doEofInternal(True)                               # ostatni odcinek - powrot
    assert ui.session.top() is det
    assert ui.nav.playing is None
    det["actions_list"].moveToIndex(0)
    det.refresh()
    assert det.rows[first_ep][0].startswith("✓")             # obejrzany odcinek oznaczony


def test_gui_continue_and_search(ui):
    st = pdata.get_store()
    st.set_resume({"kind": "vod", "id": 2002, "name": "Film B", "ext": "mp4"}, 300, 6000)
    st.save()
    start = ui.mod.open_player(ui.session)
    assert [r["key"] for r in start.entries][:2] == ["continue", "resume"]
    assert start.entries[0]["right"] == "1" and start.entries[1]["right"] == "5% · 05:00"
    _select(start, lambda r: r["key"] == "resume")
    assert start["key_green"].text == "Wznów"
    _press(start, "ok")                                      # jedno nacisniecie - od razu od 05:00
    pl = ui.session.top()
    ui.session.run_timers(rounds=3)
    assert ui.nav.seeks == [300]
    pl.leavePlayer()
    _select(start, lambda r: r["key"] == "continue")
    _press(start, "ok")
    cont = ui.session.top()
    assert cont.mode == "continue" and cont.entries[0]["id"] == 2002
    assert _entry_texts(cont, 0)[1] == "5%  05:00"
    _press(cont, "cancel")
    _press(start, "yellow")                                  # zolty = szukaj
    kb = ui.session.top()
    assert type(kb).__name__ == "VirtualKeyBoard"
    ui.session.answer("testowy")
    res = ui.session.top()
    assert res.mode == "search" and res.entries and all(i["kind"] == "vod" for i in res.entries)
    assert res.title == "Player › Szukaj › „testowy”"
    assert st.recent_searches() == ["testowy"]


def test_gui_lang_filter_blue(ui):
    start, films = _open_film(ui)
    item = films.current()
    assert pdata.lang_label(item) == "PL lektor"                      # kategoria „PL| FILMY LEKTOR”
    title, right = _entry_texts(films, films._index)
    assert title == "Testowy Film" and "PL lektor" in right           # tytul bez PL i roku, znacznik obok
    assert "Język: Polskie" in films["status"].text and films["key_blue"].text == "Język: Polskie"
    n = len(films.entries)
    _press(films, "blue")
    assert "Język: Wszystkie" in films["status"].text and len(films.entries) == n
    _press(films, "blue")
    assert films["key_blue"].text == "Język: Obce" and films.entries == []
    assert "Niebieski – zmień język" in films["description"].text   # pusty stan mowi, co zrobic
    assert pdata.get_store().lang_filter == "foreign"
    raw = open(compat.path("/etc/enigma2/plmaker/player.json"), encoding="utf-8").read()
    assert '"lang_filter": "foreign"' in raw
    _press(films, "blue")
    assert pdata.get_store().lang_filter == "pl" and len(films.entries) == n


def test_open_player_not_available(gui, monkeypatch):
    sys.modules.pop("PLMaker.ui_player", None)
    from PLMaker import ui_player
    monkeypatch.setattr(pdata, "load_source", lambda: None)
    assert ui_player.open_player(gui.session) is None
    assert "Xtream" in gui.session.top().text
    sys.modules.pop("PLMaker.ui_player", None)


# ====================================================================== eksperymentalne: Nowe odcinki od powiadomienia do odtworzenia (2.1)

def test_new_episodes_row_end_to_end(ui, monkeypatch):
    """Ulubiony serial → odswiezenie filmow (reczne: ekran postepu) → wiersz „Nowe odcinki ›” na starcie Playera
    → lista → OK odtwarza odcinek w odtwarzaczu → po obejrzeniu znika z listy."""
    from PLMaker import compat, settings
    from PLMaker import episodes_watch as ew
    opts = Options.defaults()
    opts.episodes_notify = True
    monkeypatch.setattr(settings, "get_options", lambda: opts)
    store = pdata.get_store()
    store.toggle_favourite({"kind": "series", "id": 1, "name": "Serial Pierwszy"})
    store.save()
    ew.reset_watch()
    w = ew.get_watch()
    w.data["series"]["1"] = {"name": "Serial Pierwszy", "count": 2, "ids": [101, 102], "t": 1764500000}
    w.data["last_check"] = 0
    popups = []
    monkeypatch.setattr(compat, "add_popup", lambda text, *a, **k: popups.append(text))
    ui_mod = sys.modules.get("PLMaker.ui") or __import__("PLMaker.ui", fromlist=["x"])
    progress = ui_mod.PLMakerProgress.__new__(ui_mod.PLMakerProgress)
    progress.__dict__.update(_media=True, _background=True, _closedFlag=False, _done=False)
    ui_mod.PLMakerProgress._onDone(progress, type("R", (), {"ok": True, "error": ""})())
    assert any("Nowy odcinek: Serial Pierwszy S02E01" in p for p in popups)

    start = ui.mod.open_player(ui.session)
    row = _select(start, lambda r: r.get("key") == "new_episodes")
    assert row["right"] == "1" and row["label"] == ew.ROW_LABEL
    _press(start, "ok")
    lst = ui.session.top()
    assert lst.mode == "new_episodes" and [e["id"] for e in lst.entries] == [201]
    _press(lst, "ok")
    ui.session.run_timers(rounds=3)
    played = [r.toString() if hasattr(r, "toString") else str(r) for r in ui.nav.played]
    assert any("/series/" in p and "/201.mkv" in p for p in played)
    store.mark_watched({"kind": "episode", "id": 201})            # obejrzany -> wiersz znika
    from PLMaker import experimental
    assert experimental.episodes_start_row(store) is None
    ew.reset_watch()


def test_new_episodes_row_hidden_when_disabled(ui, monkeypatch):
    from PLMaker import episodes_watch as ew
    from PLMaker import settings
    monkeypatch.setattr(settings, "get_options", lambda: Options.defaults())
    ew.reset_watch()
    w = ew.get_watch()
    w.data["new"] = [{"kind": "episode", "id": 201, "series_id": 1, "season": 2, "episode": 1, "t": 1764500000}]
    start = ui.mod.open_player(ui.session)
    assert not any(r.get("key") == "new_episodes" for r in start.entries)
    ew.reset_watch()


def test_warm_search_prepares_catalogue_and_index(client):
    """2.1.5: rozgrzewka po otwarciu Playera - szukanie potem bez sieci i bez ponownego liczenia tytulow."""
    assert client.catalog_cached() is False
    client.warm_search()
    assert client.catalog_cached() is True
    n = client.http.count()
    idx_before = client._index["vod"][1]
    assert client.search("testowy film")
    assert client.http.count() == n and client._index["vod"][1] is idx_before


def test_searching_text_does_not_read_catalogue_from_disk(ui, monkeypatch):
    """2.1.7: tekst "Szukam…" w watku GUI nie wczytuje katalogu z dysku (gzip + JSON dziesiatek MB)."""
    import types
    start = ui.mod.open_player(ui.session)
    c = start.ctx.client
    fresh = type(c)(c.source, http=c.http, options=c.options)
    assert fresh.catalog_known() is False
    c.warm_search()                                          # katalog na dysku
    fresh = type(c)(c.source, http=c.http, options=c.options)
    reads = []
    real = provider.DiskCache.get_with_age
    monkeypatch.setattr(provider.DiskCache, "get_with_age", lambda self, k: reads.append(k) or real(self, k))
    scr = types.SimpleNamespace(ctx=types.SimpleNamespace(client=fresh))
    assert ui.mod.PlayerScreen._searchingText(scr) == ui.mod.SEARCHING_LOCAL
    assert reads == [] and fresh._mem == {}


def test_gui_next_episode_resume_exit_keeps_position(ui):
    """2.1.7: EXIT na pytaniu o wznowienie nastepnego odcinka zamyka odtwarzacz i nie rusza jego pozycji."""
    series, det = _open_series_detail(ui)
    first_ep = [r[1] for r in det.rows].index("ep")
    second = det.episodes[1]
    store = pdata.get_store()
    store.set_resume(second, 754, 2700)
    store.save()
    det["actions_list"].moveToIndex(first_ep)
    _press(det, "ok")
    pl = ui.session.top()
    ui.nav.pos = ui.nav.length
    pl.doEofInternal(True)
    assert type(ui.session.top()).__name__ == "NextEpisodeScreen"
    ui.session.run_timers(rounds=12)                         # odliczanie -> pytanie o wznowienie
    box = ui.session.top()
    assert type(box).__name__ == "ChoiceBox"
    box.close(None)                                          # EXIT
    assert ui.session.top() is det                           # bez martwego odtwarzacza
    assert pl.pm.index == 0
    assert store.get_resume(second) == 754 and not store.is_watched(second)


# ====================================================================== audyt lens-gui-blocking: indeks wyszukiwania na dysku

def _big_catalogue():
    cats_v = [{"category_id": "1", "category_name": "PL| FILMY LEKTOR"},
              {"category_id": "2", "category_name": "EN| MOVIES"}, {"category_id": "3", "category_name": "KIDS"}]
    cats_s = [{"category_id": "11", "category_name": "PL| SERIALE"}, {"category_id": "12", "category_name": "DE| SERIEN"}]
    names = ["Matrix", "The Matrix Reloaded", "Matrix.Revolutions", "Mroczny_Rycerz", "Szybcy & Wściekli",
             "Łowcy Głów", "Przygoda"]
    tags = ["PL", "PL LEKTOR", "EN", "", "[DE]", "4K PL", "PL SUB"]
    vod, ser = [], []
    for i in range(1500):
        name = "%s %s %d (%d)" % (tags[i % 7], names[i % 7], i // 7, 1990 + i % 30)
        vod.append({"stream_id": 5000 + i, "name": name.strip(), "category_id": "123"[i % 3],
                    "container_extension": "mkv", "added": str(1700000000 + i)})
    for i in range(500):
        ser.append({"series_id": 9000 + i, "name": "%s %s serial %d" % (tags[i % 7], names[i % 5], i),
                    "category_id": ("11", "12")[i % 2], "last_modified": str(1700000000 + i)})
    return cats_v, vod, cats_s, ser


def _old_search(client, query, lang_filter="all", hidden_category=None):
    """Wyszukiwanie sprzed poprawki (normalizacja calego katalogu) - wzorzec wynikow."""
    q = pdata.clean_query(query).strip()
    words = q.split()
    items = client.all_vod() + client.all_series()
    names = {"vod": client._cat_names("get_vod_categories"), "series": client._cat_names("get_series_categories")}
    out, seen = [], set()
    for item in items:
        title = pdata.fold(item.get("title_clean") or pdata.parse_title(item.get("name"))[0])
        if q not in title and not all(w in title for w in words):
            continue
        key = pdata.item_key(item)
        if key in seen or not pdata.lang_filter_match(item, lang_filter):
            continue
        if hidden_category is not None and hidden_category(names[item["kind"]].get(item.get("category_id"), "")):
            continue
        seen.add(key)
        out.append(item)
    out.sort(key=lambda i: pdata.search_rank(i, query))
    return out[:pdata.SEARCH_LIMIT]


def test_search_index_shared_between_player_openings(e2root, xtream_source, secrets, monkeypatch):
    """Kolejne otwarcie Playera nie normalizuje calego katalogu (minuta CPU na H11S) - indeks z dysku,
    normalizowane tylko trafienia; wyniki takie same jak przed poprawka."""
    cats_v, vod, cats_s, ser = _big_catalogue()
    routes = [(r"action=get_vod_categories", cats_v), (r"action=get_series_categories", cats_s),
              (r"action=get_vod_streams", vod), (r"action=get_series", ser)] + list(DEFAULT_ROUTES)
    http = FakeHttp(routes=routes)
    pdata.PlayerClient(xtream_source, http=http, options=Options.defaults()).refresh_library()
    counted = []
    for name in ("norm_vod_streams", "norm_series_list"):
        real = getattr(pdata, name)
        monkeypatch.setattr(pdata, name, lambda data, *a, _r=real, **k: counted.append(len(data)) or _r(data, *a, **k))
    monkeypatch.setitem(pdata.PlayerClient._SEARCH_KINDS, "vod", pdata.PlayerClient._SEARCH_KINDS["vod"][:3]
                        + (pdata.norm_vod_streams,))
    monkeypatch.setitem(pdata.PlayerClient._SEARCH_KINDS, "series", pdata.PlayerClient._SEARCH_KINDS["series"][:3]
                        + (pdata.norm_series_list,))
    queries = ["matrix", "PL lektor matrix", "matrix 12", "lowcy glow", "szybcy wsciekli", "rycerz", "revolutions"]
    results = {}
    for _open in range(2):
        c = pdata.PlayerClient(xtream_source, http=http, options=Options.defaults())
        c.warm_search()
        for q in queries:
            got = c.search(q)
            results.setdefault(q, []).append([pdata.item_key(i) for i in got])
    assert sum(counted) == sum(len(r) for both in results.values() for r in both)   # tylko trafienia
    hidden = lambda cname: "DE" in cname        # noqa: E731
    c = pdata.PlayerClient(xtream_source, http=http, options=Options.defaults())
    for q in queries:
        old = [pdata.item_key(i) for i in _old_search(c, q)]
        assert old and results[q] == [old, old], q
        assert ([pdata.item_key(i) for i in c.search(q, "pl", hidden_category=hidden)]
                == [pdata.item_key(i) for i in _old_search(c, q, "pl", hidden)])
        assert ([pdata.item_key(i) for i in c.search(q, "foreign")]
                == [pdata.item_key(i) for i in _old_search(c, q, "foreign")])
    got = c.search("matrix")[0]
    assert got == [i for i in c.all_vod() + c.all_series() if pdata.item_key(i) == pdata.item_key(got)][0]


def test_search_index_rebuilt_after_catalogue_change(e2root, xtream_source, secrets):
    cats_v, vod, cats_s, ser = _big_catalogue()
    box = {"vod": vod}
    routes = [(r"action=get_vod_categories", cats_v), (r"action=get_series_categories", cats_s),
              (r"action=get_vod_streams", lambda url: box["vod"]), (r"action=get_series", ser)] + list(DEFAULT_ROUTES)
    http = FakeHttp(routes=routes)
    pdata.PlayerClient(xtream_source, http=http, options=Options.defaults()).refresh_library()
    c = pdata.PlayerClient(xtream_source, http=http, options=Options.defaults())
    assert not c.search("nowosc zupelna")
    box["vod"] = vod + [{"stream_id": 99999, "name": "PL Nowość Zupełna (2026)", "category_id": "1"}]
    pdata.PlayerClient(xtream_source, http=http, options=Options.defaults()).refresh_library()
    c = pdata.PlayerClient(xtream_source, http=http, options=Options.defaults())
    assert [pdata.item_key(i) for i in c.search("nowosc zupelna")] == ["vod:99999"]


def test_search_index_on_disk_is_chunkable_list(e2root, xtream_source, secrets):
    """Audyt przeglad: indeks zapisany jako slownik {"sig","rows"} szedl przez jedno json.dumps/json.loads
    kilku MB (GIL - zamrozony obraz przy otwarciu Playera). Lista [odcisk, wiersze...] - koperta "v":[ czytana
    kawalkami przez DiskCache."""
    import gzip
    from PLMaker import provider
    cats_v, vod, cats_s, ser = _big_catalogue()
    routes = [(r"action=get_vod_categories", cats_v), (r"action=get_series_categories", cats_s),
              (r"action=get_vod_streams", vod), (r"action=get_series", ser)] + list(DEFAULT_ROUTES)
    http = FakeHttp(routes=routes)
    c = pdata.PlayerClient(xtream_source, http=http, options=Options.defaults())
    c.refresh_library()
    for tag in ("vod", "series"):
        key = c._key("search_index", kind=tag)
        raw = gzip.decompress(open(c.cache._path(key), "rb").read()).decode("utf-8")
        assert provider._CACHE_HEAD.match(raw), raw[:80]
        got = c.cache.get(key)
        assert isinstance(got, list) and isinstance(got[0], str) and all(isinstance(r, list) for r in got[1:])
    c2 = pdata.PlayerClient(xtream_source, http=http, options=Options.defaults())
    assert [pdata.item_key(i) for i in c2.search("matrix")] == [pdata.item_key(i) for i in c.search("matrix")]
