# -*- coding: utf-8 -*-
# Testy PLMaker.cleaner (grupa B). Tylko dane syntetyczne (host example.invalid, testuser/testpass).
from __future__ import annotations

import os
import sys

import pytest

_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
if _SRC not in sys.path:
    sys.path.insert(0, os.path.abspath(_SRC))

model = pytest.importorskip("PLMaker.model")
pytest.importorskip("PLMaker.log")
cleaner = pytest.importorskip("PLMaker.cleaner")

from PLMaker.model import (  # noqa: E402
    KIND_EPISODE, KIND_LIVE, KIND_VOD, BouquetPlan, Channel, Marker, Options, SeriesInfo,
)

HOST = "http://example.invalid:8080"


# ---------------------------------------------------------------- pomocnicze

@pytest.fixture(scope="module")
def aliases():
    db = cleaner.load_aliases()
    assert len(db) > 200
    return db


@pytest.fixture
def opts():
    o = Options.defaults()
    o.bouquet_prefix_on = False          # 1.1.2: domyslny przedrostek "IPTV" - testy sprawdzaja same nazwy
    return o


def _ascii(text):
    """Etykiety 1.1 maja polskie znaki ("Dorośli"); porownanie bez nich."""
    return text.replace("ś", "s").replace("Ś", "S")


_counter = {"n": 0}


def live(name, group="PL| OGOLNE", sid=None, radio=False):
    _counter["n"] += 1
    n = _counter["n"]
    sid = sid if sid is not None else 1000 + n
    return Channel(name=name, stream_url="%s/live/testuser/testpass/%d.ts" % (HOST, sid), stream_id=sid,
                   source_kind=KIND_LIVE, group=group, group_id=group, order=n, is_radio=radio)


def vod(name, group="PL | FILMY", sid=None, added=0, year=None, order=None):
    _counter["n"] += 1
    n = _counter["n"]
    sid = sid if sid is not None else 5000 + n
    return Channel(name=name, stream_url="%s/movie/testuser/testpass/%d.mkv" % (HOST, sid), stream_id=sid,
                   source_kind=KIND_VOD, group=group, group_id=group, order=order if order is not None else n,
                   added=added, container_ext="mkv", year=year)


def episode(series_id, sid, season, ep, title):
    return Channel(name=title, stream_url="%s/series/testuser/testpass/%d.mp4" % (HOST, sid), stream_id=sid,
                   source_kind=KIND_EPISODE, season=season, episode=ep, series_id=series_id, container_ext="mp4")


def plan_by_key(plans, key):
    for p in plans:
        if p.key == key:
            return p
    return None


def names(plan):
    return [e.clean_name for e in plan.entries if isinstance(e, Channel)]


def all_channels(plans):
    return [e for p in plans for e in p.entries if isinstance(e, Channel)]


# ---------------------------------------------------------------- norm i spolka

@pytest.mark.parametrize("raw,key", [
    ("PL TVN24 HD", "tvn24"),
    ("PL: POLSAT RAW", "polsat"),
    ("PL| TVP 1 FHD", "tvp1"),
    ("C+ SPORT 2 HD", "canalplussport2"),
    ("PL CANAL+ 4K ULTRA HD", "canalplus4kultra"),
    ("PL ELEVEN SPORTS 1 4K", "elevensports1"),
    ("|PL| TV PULS VIP", "tvpuls"),
    ("PL TVP INFO ◉", "tvpinfo"),
    ("PL TVN Fabuła (NA)", "tvnfabula"),
    ("", ""),
])
def test_norm_examples(raw, key):
    assert cleaner.norm(raw) == key


def test_legacy_snp():
    assert cleaner.legacy_snp("TVN24 HD") == "tvn24"
    assert cleaner.legacy_snp("TVN Fabuła") == "tvnfabua"
    assert cleaner.legacy_snp("Ale Kino+") == "alekinoplus"


def test_fix_typos_and_alias_lookup(aliases):
    key = cleaner.norm("PL VIP AlLE INO+ RAW")
    assert key == "alleinoplus"
    assert cleaner.fix_typos(key) == "alekinoplus"
    entry = aliases.lookup(key)
    assert entry is not None and entry.key == "alekinoplus" and entry.nazwa == "Ale Kino+"
    assert aliases.lookup("nieistniejacykanal") is None


def test_alias_od_resolves_to_canonical(aliases):
    entry = aliases.lookup("tvp3regionalna")
    assert entry is not None and entry.key == "tvp3" and entry.alias_od == "tvp3"


def test_alias_db_from_dict_handles_chain_and_loop():
    db = cleaner.AliasDB({"_meta": {}, "a": {"nazwa": "A", "kategoria": "sport"},
                          "b": {"alias_od": "a"}, "c": {"alias_od": "c", "nazwa": "C"}})
    assert len(db) == 3
    assert db.lookup("b").key == "a" and db.lookup("b").nazwa == "A"
    assert db.lookup("c").nazwa == "C"


@pytest.mark.parametrize("name,q", [
    ("PL TVN24 HD", "HD"), ("PL TVN24 RAW", "RAW"), ("PL CANAL+ 4K", "UHD"), ("X FHD", "FHD"),
    ("X 1080p", "FHD"), ("X SD", "SD"), ("TVN24", ""), ("SHD Channel", ""),
])
def test_detect_quality(name, q):
    assert cleaner.detect_quality(name) == q


def test_flags():
    assert cleaner.is_marker("### PL| INFORMACYJNE ###")
    assert cleaner.is_marker("=====")
    assert not cleaner.is_marker("PL TVN #1")
    assert cleaner.is_no_event("PL| MAX PPV 07 NO EVENT STREAMING")
    assert cleaner.is_no_event("Kanal offline")
    assert not cleaner.is_no_event("PL TVN24")
    assert cleaner.is_ppv("PL| MAX PPV 07")
    assert cleaner.is_ppv("Gala", "PL| WALKI PPV")
    assert not cleaner.is_ppv("PL HAPPY TV")
    assert cleaner.is_adult("ADULT DORCEL RAW")
    assert cleaner.is_adult("Kanal", "FOR ADULTS")
    assert cleaner.is_adult("Film 18+")
    assert cleaner.is_adult("PRIVATE TV")
    assert not cleaner.is_adult("Szeregowiec Ryan - Saving Private Ryan")
    assert not cleaner.is_adult("Adult Swim")
    assert not cleaner.is_adult("PL TVN 7")


def test_detect_country():
    assert cleaner.detect_country("PL TVN24 HD") == "PL"
    assert cleaner.detect_country("|PL| TV PULS") == "PL"
    assert cleaner.detect_country("UK| BBC ONE") == "UK"
    assert cleaner.detect_country("DE: ZDF") == "DE"
    assert cleaner.detect_country("Kanal", "POLSKA | INFO") == "PL"
    assert cleaner.detect_country("Some Channel") == ""
    assert cleaner.detect_country("PLAYSTATION TV") == ""


def test_detect_country_alias(aliases):
    cleaner.set_aliases(aliases)
    try:
        assert cleaner.detect_country("TVN24") == "PL"
    finally:
        cleaner.set_aliases(None)
    assert cleaner.detect_country("TVN24") == ""


@pytest.mark.parametrize("name,res", [
    ("PL", True), ("PL | FILMY", True), ("FILMY LEKTOR", True), ("POLSKIE FILMY", True), ("DUBBING", True),
    ("NAPISY PL", True), ("PLAYSTATION", False), ("EN | MOVIES", False), ("Polskie seriale", True),
])
def test_is_pl_category(name, res):
    assert cleaner.is_pl_category(name) is res


def test_clean_display_name(aliases):
    assert cleaner.clean_display_name("PL TVN24 HD", aliases.lookup("tvn24")) == "TVN24"
    assert cleaner.clean_display_name("PL| NOWY KANAL HD RAW", None) == "Nowy Kanal"
    assert cleaner.clean_display_name("PL: TVP3 RZESZÓW", None) == "TVP3 Rzeszów"
    assert cleaner.clean_display_name("PL HBO", None) == "HBO"
    assert cleaner.clean_display_name("PL Kanał • Info: \"X\"", None) == "Kanał Info X"


def test_norm_title_and_slug():
    assert cleaner.norm_title("PL - Diuna (2021) [4K]") == "diuna"
    assert cleaner.norm_title("Diuna HD") == "diuna"
    assert cleaner.slug("PL | Komedie & Romanse") == "pl_komedie_romanse"
    long = cleaner.slug("x" * 80, maxlen=40)
    assert len(long) <= 40 and "_" in long
    assert cleaner.slug("x" * 80) == long  # deterministyczne
    assert cleaner.slug("Żółć") == "zolc"
    assert cleaner.slug("???")  # niepusty


def test_target_category(aliases):
    ch = live("PL EUROSPORT 1 RAW")
    ch.norm_key = cleaner.norm(ch.name)
    ch.country = "PL"
    assert cleaner.target_category(ch, aliases.lookup(ch.norm_key)) == "sport"
    r = live("RMF FM", group="PL | RADIO", radio=True)
    assert cleaner.target_category(r, None) == "radio"
    x = live("PL SWIETA TV")
    x.country = "PL"
    assert cleaner.target_category(x, None) == "swiateczne"
    k = live("PL BAJKOWO", group="PL | BAJKI")
    k.country = "PL"
    assert cleaner.target_category(k, None) == "dzieci"
    u = live("Nieznany", group="Inne")
    assert cleaner.target_category(u, None) == "inne"
    u.country = "PL"
    assert cleaner.target_category(u, None) == "ogolne"


# ---------------------------------------------------------------- make_accept

def test_make_accept(opts):
    acc = cleaner.make_accept(opts)
    assert acc(KIND_LIVE, "cokolwiek") is True
    assert acc(KIND_VOD, "PL | FILMY") is False  # VOD domyslnie wylaczone
    opts.vod_enabled = True
    opts.series_enabled = True
    acc = cleaner.make_accept(opts)
    assert acc(KIND_VOD, "PL | FILMY") is True
    assert acc(KIND_VOD, "EN | MOVIES") is False
    assert acc(KIND_VOD, "PL | XXX") is False  # dorosli: skip
    assert acc(KIND_EPISODE, "SERIALE LEKTOR") is True
    opts.vod_categories = ["EN | MOVIES"]
    opts.adult_mode = "separate"
    acc = cleaner.make_accept(opts)
    assert acc(KIND_VOD, "EN | MOVIES") is True
    assert acc(KIND_VOD, "PL | FILMY") is False
    opts.live_enabled = False
    assert cleaner.make_accept(opts)(KIND_LIVE, "x") is False


# ---------------------------------------------------------------- process_live

def _audit_channels():
    return [
        live("### PL| INFORMACYJNE ###", group="PL| INFORMACYJNE"),
        live("PL TVN24 HD", group="PL| INFORMACYJNE", sid=101),
        live("PL TVN24 RAW", group="PL| INFORMACYJNE", sid=102),
        live("PL VIP AlLE INO+ RAW", group="PL| VIP", sid=103),
        live("PL EUROSPORT 1 RAW", group="PL| SPORT", sid=104),
        live("ADULT DORCEL RAW", group="FOR ADULTS", sid=105),
        live("PL| MAX PPV 07 NO EVENT STREAMING", group="PL| MAX PPV", sid=106),
        live("PL| MAX PPV 08", group="PL| MAX PPV", sid=107),
        live("UK| BBC ONE", group="UK| GENERAL", sid=108),
        live("PL TVP3 Rzeszów", group="PL| REGIONALNE", sid=109),
        live("PL TVP3 Gdańsk", group="PL| REGIONALNE", sid=110),
        live("PL TVP 1 HD", group="PL| OGOLNE", sid=111),
        live("PL POLSAT HD", group="PL| OGOLNE", sid=112),
        live("RMF FM", group="PL| RADIO", sid=113),
    ]


def test_process_live_defaults(opts, aliases):
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    st = res.stats
    assert st["live_in"] == 14
    assert st["markers_skipped"] == 1
    assert st["no_event_skipped"] == 1
    assert st["ppv_skipped"] == 1
    assert st["adult_skipped"] == 1
    assert st["non_pl_skipped"] == 1
    assert st["dup_removed"] == 1
    assert st["regional_skipped"] == 0          # domyslnie wszystkie miasta TVP3

    info = plan_by_key(res.plans, "informacyjne")
    assert info is not None and info.title == "Informacyjne" and info.kind == "live"   # 1.1: przedrostek domyslnie pusty
    assert info.service_type == 5002
    tvn = [c for c in info.entries if c.norm_key == "tvn24"]
    assert len(tvn) == 1 and tvn[0].stream_id == 101 and tvn[0].quality == "HD"
    # 1.1: "Dopisuj jakosc do nazwy" domyslnie Tak (UX_SPEC D5)
    assert tvn[0].country == "PL" and tvn[0].clean_name == "TVN24 HD" and tvn[0].alias_key == "tvn24"

    films = plan_by_key(res.plans, "filmy_seriale")
    ale = [c for c in films.entries if c.alias_key == "alekinoplus"]
    assert ale and ale[0].clean_name == "Ale Kino+" and ale[0].norm_key == "alekinoplus"

    sport = plan_by_key(res.plans, "sport")
    assert any(c.stream_id == 104 for c in sport.entries)

    reg = plan_by_key(res.plans, "regionalne")
    assert sorted(c.stream_id for c in reg.entries) == [109, 110]   # domyslnie wszystkie miasta TVP3

    assert plan_by_key(res.plans, "dorosli") is None
    assert plan_by_key(res.plans, "ppv") is None
    assert plan_by_key(res.plans, "radio") is not None
    # pusta lista ulubionych + favourites_default=True -> domyslna lista (TVP 1, Polsat, TVN24, Eurosport 1)
    fav = plan_by_key(res.plans, "ulubione")
    assert fav is not None and [c.stream_id for c in fav.entries] == [111, 112, 101, 104]
    assert res.plans[0].key == "ulubione"
    res.plans = [p for p in res.plans if p.key != "ulubione"]
    ids ={c.stream_id for c in all_channels(res.plans)}
    assert 108 not in ids and 106 not in ids and 105 not in ids
    # kolejnosc planow = LIVE_CATEGORIES
    order = [k for k, _ in model.LIVE_CATEGORIES]
    assert [p.key for p in res.plans] == sorted([p.key for p in res.plans], key=order.index)
    # kolejnosc canonical: TVP 1 przed Polsatem (kolejnosc w pl_aliases.json)
    og = plan_by_key(res.plans, "ogolne")
    assert [c.alias_key for c in og.entries][:2] == ["tvp1", "polsat"]
    assert len(res.duplicates) == 1 and res.duplicates[0][0].stream_id == 101


def test_process_live_raw_first(opts, aliases):
    opts.quality_pref = "raw_first"
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    info = plan_by_key(res.plans, "informacyjne")
    assert [c.stream_id for c in info.entries if c.norm_key == "tvn24"] == [102]


def test_process_live_keep_all(opts, aliases):
    opts.quality_pref = "keep_all"
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    info = plan_by_key(res.plans, "informacyjne")
    assert sorted(names(info)) == ["TVN24 HD", "TVN24 RAW"]
    assert res.stats["dup_removed"] == 0


def test_process_live_separate_adult_ppv(opts, aliases):
    opts.adult_mode = "separate"
    opts.ppv_mode = "separate"
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    adult = plan_by_key(res.plans, "dorosli")
    assert adult is not None and [c.stream_id for c in adult.entries] == [105]
    assert adult.entries[0].is_adult and adult.title == "Dorośli"
    ppv = plan_by_key(res.plans, "ppv")
    assert [c.stream_id for c in ppv.entries] == [107]
    assert res.plans[-1].key == "dorosli" and res.plans[-2].key == "ppv"
    # NO EVENT zawsze pomijane
    assert 106 not in {c.stream_id for c in all_channels(res.plans)}


def test_process_live_regional_modes(opts, aliases):
    opts.regional_mode = "all"
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    assert sorted(c.stream_id for c in plan_by_key(res.plans, "regionalne").entries) == [109, 110]
    opts.regional_mode = "none"
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    assert plan_by_key(res.plans, "regionalne") is None
    opts.regional_mode = "selected"
    opts.regional_list = ["Gdańsk"]
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    assert [c.stream_id for c in plan_by_key(res.plans, "regionalne").entries] == [110]


def test_process_live_only_pl_off_and_extra(opts, aliases):
    opts.extra_countries = "UK"
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    assert 108 in {c.stream_id for c in all_channels(res.plans)}
    opts.extra_countries = ""
    opts.only_pl = False
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    bbc = [c for c in all_channels(res.plans) if c.stream_id == 108]
    assert bbc and bbc[0].category == "inne" and bbc[0].country == "UK"


def test_favourites(opts, aliases):
    opts.favourites = ["Polsat", "TVN24", "Nie ma takiego"]
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    fav = res.plans[0]
    assert fav.key == "ulubione" and fav.title == "Ulubione"
    assert [c.stream_id for c in fav.entries] == [112, 101]
    # kopia, nie ten sam obiekt; ten sam URL
    info = plan_by_key(res.plans, "informacyjne")
    orig = [c for c in info.entries if c.stream_id == 101][0]
    assert fav.entries[1] is not orig and fav.entries[1].stream_url == orig.stream_url
    assert res.stats["live_kept"] == len(res.kept)
    assert all(c.category != "ulubione" for c in res.kept)


def test_favourites_default_off(opts, aliases):
    opts.favourites_default = False
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    assert plan_by_key(res.plans, "ulubione") is None  # brak ulubionych


def test_favourites_user_list_overrides_default(opts, aliases):
    opts.favourites = ["Polsat"]
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    assert [c.stream_id for c in plan_by_key(res.plans, "ulubione").entries] == [112]


def test_radio_disabled_and_holiday(opts, aliases):
    opts.radio_enabled = False
    chans = _audit_channels() + [live("PL SWIETA HD", group="PL| OGOLNE", sid=150)]
    res = cleaner.process_live(chans, opts, aliases)
    assert plan_by_key(res.plans, "radio") is None
    assert res.stats["radio_skipped"] == 1
    assert [c.stream_id for c in plan_by_key(res.plans, "swiateczne").entries] == [150]
    opts.holiday_enabled = False
    res = cleaner.process_live(_audit_channels() + [live("PL SWIETA HD", group="PL| OGOLNE", sid=150)],
                               opts, aliases)
    assert plan_by_key(res.plans, "swiateczne") is None
    assert 150 in {c.stream_id for c in all_channels(res.plans)}


def test_markers_and_sort_modes(opts, aliases):
    opts.markers_enabled = True
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    og = plan_by_key(res.plans, "ogolne")
    assert isinstance(og.entries[0], Marker) and og.entries[0].text == "Ogolne"
    opts.markers_enabled = False
    opts.sort_live = "alpha"
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    og = plan_by_key(res.plans, "ogolne")
    assert names(og) == sorted(names(og), key=lambda s: s.casefold())
    opts.sort_live = "provider"
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    og = plan_by_key(res.plans, "ogolne")
    orders = [c.order for c in og.entries]
    assert orders == sorted(orders)


def test_show_quality_suffix(opts, aliases):
    opts.show_quality_suffix = True
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    info = plan_by_key(res.plans, "informacyjne")
    assert "TVN24 HD" in names(info)


def test_overrides(opts, aliases):
    opts.show_quality_suffix = False                      # 1.1: domyslnie Tak - tu sprawdzamy sama nazwe wlasna
    ov = {"live:101": {"name": "Moje TVN24", "category": "sport"},
          "live:PL POLSAT HD": {"hidden": True},
          "live:tvp1": {"epg_id": "TVP1.pl"}}
    res = cleaner.process_live(_audit_channels(), opts, aliases, overrides=ov)
    sport = plan_by_key(res.plans, "sport")
    assert "Moje TVN24" in names(sport)
    assert 112 not in {c.stream_id for c in all_channels(res.plans)}
    assert res.stats["hidden"] == 1
    tvp = [c for c in all_channels(res.plans) if c.stream_id == 111][0]
    assert tvp.epg_id == "TVP1.pl"
    chans = [live("PL TVN24 HD", sid=7)]
    chans[0].norm_key = "tvn24"
    cleaner.apply_overrides(chans, {"live:7": {"hidden": True}})
    assert chans == []


def _plan_signature(plans):
    out = []
    for p in plans:
        out.append((p.key, p.title, p.kind, p.service_type,
                    [(type(e).__name__, getattr(e, "clean_name", getattr(e, "text", "")),
                      getattr(e, "stream_url", "")) for e in p.entries]))
    return out


def test_determinism(opts, aliases):
    opts.favourites = ["TVN24"]
    a = cleaner.process_live(_audit_channels(), opts, aliases)
    b = cleaner.process_live(_audit_channels(), opts, aliases)
    # stream_url rozne licznikiem? nie - stream_id ustalone jawnie, wiec identyczne
    assert _plan_signature(a.plans) == _plan_signature(b.plans)
    rev = list(reversed(_audit_channels()))
    for i, ch in enumerate(reversed(rev)):
        ch.order = i
    c = cleaner.process_live(rev, opts, aliases)
    assert [p.key for p in c.plans] == [p.key for p in a.plans]


def test_repr_has_no_secrets(opts, aliases):
    res = cleaner.process_live(_audit_channels(), opts, aliases)
    text = repr(res.plans) + repr(res.kept)
    assert "testpass" not in text


# ---------------------------------------------------------------- VOD

def test_process_vod_dedup_limit_sort(opts):
    opts.vod_limit = 10
    items = [
        vod("PL - Diuna (2021)", added=100, sid=1),
        vod("PL - Diuna (2021) [4K]", added=200, sid=2),
        vod("Diuna (1984)", added=50, sid=3),
        vod("PL | Akcja HD", added=300, sid=4),
        vod("PL | Akcja", added=300, sid=5),
    ]
    items += [vod("Film %02d" % i, group="PL | KOMEDIE", added=1000 + i) for i in range(15)]
    plans = cleaner.process_vod(items, opts)
    assert [p.key for p in plans] == ["vod_pl_filmy", "vod_pl_komedie"]
    filmy, komedie = plans
    assert filmy.title.endswith("Filmy") and not filmy.title.startswith("PLMaker")
    assert filmy.kind == "vod" and filmy.service_type == 5002
    sids = [c.stream_id for c in filmy.entries]
    # hd_first: HD > FHD > UHD > RAW > SD > "" - wersja 4K wygrywa z wersja bez oznaczenia
    assert 2 in sids and 1 not in sids
    assert 3 in sids                            # inny rok = inny film
    assert 4 in sids and 5 not in sids          # HD wygrywa z wersja bez oznaczenia
    assert sids[0] == 4                         # added malejaco
    assert len(komedie.entries) == 10
    assert komedie.entries[0].clean_name == "Film 14"
    d = [c for c in filmy.entries if c.stream_id == 2][0]
    assert d.clean_name == "Diuna (2021)" and d.year == 2021 and d.norm_key == "diuna|2021"
    opts.quality_pref = "uhd_first"
    sids = [c.stream_id for c in cleaner.process_vod([vod("Y (2020)", sid=8), vod("Y (2020) HD", sid=9)],
                                                     opts)[0].entries]
    assert sids == [9]


def test_process_vod_options(opts):
    items = [vod("B film"), vod("A film"), vod("PL XXX film", group="PL | XXX")]
    opts.vod_sort = "alpha"
    plans = cleaner.process_vod(items, opts)
    assert len(plans) == 1 and names(plans[0]) == ["A film", "B film"]
    opts.adult_mode = "separate"
    plans = cleaner.process_vod([vod("B film"), vod("PL XXX film", group="PL | XXX")], opts)
    assert plans[-1].key == "vod_dorosli" and _ascii(plans[-1].title).endswith("Dorosli")
    assert not plans[-1].title.startswith("PLMaker")
    opts.vod_dedup = False
    plans = cleaner.process_vod([vod("X (2020)"), vod("X (2020) HD")], opts)
    assert len(plans[0].entries) == 2
    opts.service_type_vod = 4097
    opts.bouquet_prefix = "Moje"
    opts.bouquet_prefix_on = True
    plans = cleaner.process_vod([vod("X")], opts)
    assert plans[0].service_type == 4097 and plans[0].title == "Moje VOD - Filmy"


def test_process_vod_slug_collision(opts):
    plans = cleaner.process_vod([vod("A", group="PL | FILMY"), vod("B", group="PL-FILMY")], opts)
    keys = [p.key for p in plans]
    assert len(set(keys)) == 2 and all(k.startswith("vod_") for k in keys)


# ---------------------------------------------------------------- seriale

def _series(sid, name, group="PL | SERIALE", added=0):
    return SeriesInfo(series_id=sid, name=name, group=group, group_id=group, added=added)


def test_select_series(opts):
    items = [
        _series(1, "PL - Ranczo (2006)", added=10),
        _series(2, "Ranczo (2006)", added=20),
        _series(3, "Breaking Bad", group="EN | SERIES"),
        _series(4, "Alfa", added=5),
        _series(5, "XXX Story", group="PL | XXX"),
    ]
    out = cleaner.select_series(items, opts)
    assert [s.series_id for s in out] == [4, 2]
    assert out[1].clean_name == "Ranczo (2006)" and out[1].is_pl
    opts.series_sort = "added"
    opts.series_max = 1
    assert [s.series_id for s in cleaner.select_series(items, opts)] == [2]
    opts.series_max = 100
    opts.series_categories = ["EN | SERIES"]
    assert [s.series_id for s in cleaner.select_series(items, opts)] == [3]


def _results():
    a = _series(10, "Alfa")
    a.clean_name = "Alfa"
    b = _series(20, "Beta")
    b.clean_name = "Beta"
    ea = [episode(10, 103, 2, 1, "Alfa S02E01 Powrot"), episode(10, 102, 1, 2, "Alfa S01E02"),
          episode(10, 101, 1, 1, "Alfa S01E01 Pilot")]
    eb = [episode(20, 201, 1, 1, "Beta - Start"), episode(20, 202, 1, 2, "Odcinek drugi")]
    bad = _series(30, "Zepsuty")
    return [(a, ea), (bad, RuntimeError("blad")), (b, eb)]


def test_build_series_per_category(opts):
    plans = cleaner.build_series_plans(_results(), opts)
    assert len(plans) == 1
    p = plans[0]
    assert p.kind == "series" and p.title.endswith("Seriale") and p.key == "series_seriale"
    assert not p.title.startswith("PLMaker")
    assert p.service_type == 5002
    texts = [e.text if isinstance(e, Marker) else e.clean_name for e in p.entries]
    assert texts == ["Alfa", "Alfa S01E01 Pilot", "Alfa S01E02", "Alfa S02E01 Powrot",
                     "Beta", "Beta S01E01 Start", "Beta S01E02 Odcinek drugi"]
    assert [e.stream_id for e in p.entries if isinstance(e, Channel)] == [101, 102, 103, 201, 202]


def test_build_series_split_parts(opts):
    opts.series_limit = 3
    warns = []
    plans = cleaner.build_series_plans(_results(), opts, warnings=warns)
    assert plans[0].title.endswith("Seriale") and not plans[0].title.startswith("PLMaker")
    assert [p.title for p in plans] == [plans[0].title, plans[0].title + " (2)"]
    assert len({p.key for p in plans}) == 2
    first = [e.series_id for e in plans[0].entries if isinstance(e, Channel)]
    second = [e.series_id for e in plans[1].entries if isinstance(e, Channel)]
    assert first == [10, 10, 10] and second == [20, 20]   # serial nie jest ciety w polowie
    assert isinstance(plans[1].entries[0], Marker) and plans[1].entries[0].text == "Beta"
    assert warns == []


def test_build_series_max_parts_warning(opts):
    opts.series_limit = 10
    results = []
    for i in range(7):
        s = _series(100 + i, "Serial %d" % i)
        s.clean_name = "Serial %d" % i
        results.append((s, [episode(100 + i, 1000 + i * 10 + j, 1, j + 1, "e") for j in range(8)]))
    warns = []
    plans = cleaner.build_series_plans(results, opts, warnings=warns)
    assert len(plans) == 5
    assert len(warns) == 2 and "Serial 5" in warns[0]
    for p in plans:
        assert sum(1 for e in p.entries if isinstance(e, Channel)) <= 10


def test_build_series_per_series(opts):
    opts.series_mode = "per_series"
    plans = cleaner.build_series_plans(_results(), opts)
    assert [p.title[-4:] for p in plans] == ["Alfa", "Beta"]
    assert not any(p.title.startswith("PLMaker") for p in plans)
    assert [p.key for p in plans] == ["series_alfa", "series_beta"]
    alfa = plans[0]
    assert isinstance(alfa.entries[0], Marker) and alfa.entries[0].text == "Sezon 1"
    assert any(isinstance(e, Marker) and e.text == "Sezon 2" for e in alfa.entries)
    assert not any(isinstance(e, Marker) for e in plans[1].entries)  # jeden sezon


def test_build_series_skips_adult_when_skip(opts):
    s = _series(40, "Cos", group="PL | XXX")
    s.is_adult = True
    plans = cleaner.build_series_plans([(s, [episode(40, 401, 1, 1, "x")])], opts)
    assert plans == []
    opts.adult_mode = "separate"
    plans = cleaner.build_series_plans([(s, [episode(40, 401, 1, 1, "x")])], opts)
    assert _ascii(plans[0].title).endswith("Dorosli") and not plans[0].title.startswith("PLMaker")


def test_large_vod_list_is_fast(opts):
    import time
    items = (vod("Film %d" % i, group="PL | G%d" % (i % 20), added=i) for i in range(30000))
    t = time.time()
    plans = cleaner.process_vod(items, opts)
    assert time.time() - t < 20
    assert len(plans) == 20 and all(len(p.entries) == 500 for p in plans)
