# -*- coding: utf-8 -*-
# Testy ucinania nazw (name_strip_start / name_strip_end / name_strip_prefixes), kluczy "TVN 24" == "TVN24"
# i domyslnej listy ulubionych. Dane syntetyczne; test na prawdziwych nazwach (bez sekretow) z _research
# jest pomijany, gdy pliku nie ma.
from __future__ import annotations

import os
import sys

import pytest

_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
if _SRC not in sys.path:
    sys.path.insert(0, os.path.abspath(_SRC))

model = pytest.importorskip("PLMaker.model")
cleaner = pytest.importorskip("PLMaker.cleaner")

from PLMaker.model import KIND_EPISODE, KIND_LIVE, KIND_VOD, Channel, Options, SeriesInfo, ServiceRef  # noqa: E402

HOST = "http://example.invalid:8080"
_RESEARCH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_research")
PROVIDER_NAMES = os.path.join(_RESEARCH, "provider_names_2026-11-30.tsv")


@pytest.fixture(scope="module")
def aliases():
    return cleaner.load_aliases()


def opt(**kw):
    o = Options.defaults()
    for k, v in kw.items():
        setattr(o, k, v)
    return o


_n = {"n": 0}


def live(name, group="PL| OGOLNE", sid=None):
    _n["n"] += 1
    sid = sid if sid is not None else 2000 + _n["n"]
    return Channel(name=name, stream_url="%s/live/testuser/testpass/%d.ts" % (HOST, sid), stream_id=sid,
                   source_kind=KIND_LIVE, group=group, group_id=group, order=_n["n"])


def kept(res):
    return [e for p in res.plans if p.key != "ulubione" for e in p.entries if isinstance(e, Channel)]


# ---------------------------------------------------------------- apply_name_trim


@pytest.mark.parametrize("name,kw,expected", [
    ("PL TVN 24", {}, "PL TVN 24"),                                       # domyslnie bez zmian
    ("PL TVN 24", {"name_strip_start": 3}, "TVN 24"),
    ("TVN24 HD", {"name_strip_end": 3}, "TVN24"),
    ("PL TVN24 HD", {"name_strip_start": 3, "name_strip_end": 3}, "TVN24"),
    ("PL| TVN24 HD", {"name_strip_prefixes": "PL|"}, "TVN24 HD"),
    ("pl| TVN24 HD", {"name_strip_prefixes": "PL|"}, "TVN24 HD"),         # bez wzgledu na wielkosc liter
    ("|PL| TVN24", {"name_strip_prefixes": "PL ,PL|,|PL| "}, "TVN24"),
    ("PL: Polsat", {"name_strip_prefixes": "PL ,PL|,PL:"}, "Polsat"),
    ("PL TVN", {"name_strip_prefixes": "PL ,PL|"}, "TVN"),
    ("PLAY+ CANAL+", {"name_strip_prefixes": "PL"}, "PLAY+ CANAL+"),      # prefiks tylko na granicy slowa
    ("PL TVN", {"name_strip_prefixes": "PL"}, "TVN"),
    ("XX|PL| TVN", {"name_strip_start": 3, "name_strip_prefixes": "PL|"}, "TVN"),  # najpierw start, potem prefiks
    ("TVN", {"name_strip_start": 5}, "TVN"),                              # wiecej niz dlugosc -> oryginal
    ("TVN", {"name_strip_start": 3}, "TVN"),                              # dokladnie cala nazwa -> oryginal
    ("AB", {"name_strip_start": 1, "name_strip_end": 1}, "AB"),           # nic nie zostaje -> oryginal
    ("PL ", {"name_strip_prefixes": "PL "}, "PL "),                       # sam prefiks -> oryginal
    ("", {"name_strip_start": 3}, ""),
    ("ABCDEFGHI|KLMNOP", {"name_strip_start": 99}, "KLMNOP"),             # limit 10 znakow
    ("PLAY+ CANAL+ SPORT 2", {"name_strip_start": 3}, "PLAY+ CANAL+ SPORT 2"),  # nie tnie w srodku slowa
    ("Avatar", {"name_strip_start": 3}, "Avatar"),
    ("PL:TVN", {"name_strip_start": 3}, "TVN"),
    ("TVN24 RAW", {"name_strip_end": 3}, "TVN24"),                        # granica przed "RAW"
    ("Polsat News", {"name_strip_end": 3}, "Polsat News"),               # "Polsat Ne|ws" - bez zmian
    ("İPL TVN", {"name_strip_prefixes": "İPL "}, "TVN"),
    ("İPL TVN", {"name_strip_prefixes": "i̇pl "}, "İPL TVN"),  # dawniej ucinalo "VN"
    ("PL Łódź TV", {"name_strip_start": 3}, "Łódź TV"),  # NFD -> NFC przed cieciem
    ("ABCDEF", {"name_strip_start": -3}, "ABCDEF"),
    ("ABCDEF", {"name_strip_start": "x"}, "ABCDEF"),
])
def test_apply_name_trim(name, kw, expected):
    assert cleaner.apply_name_trim(name, opt(**kw)) == expected


def test_apply_name_trim_longest_prefix_wins():
    o = opt(name_strip_prefixes="PL,PL|,PL| VIP ")
    assert cleaner.apply_name_trim("PL| VIP TVN", o) == "TVN"


def test_apply_name_trim_is_pure():
    o = opt(name_strip_start=3)
    ch = live("PL TVN 24")
    assert cleaner.apply_name_trim(ch.name, o) == "TVN 24"
    assert ch.name == "PL TVN 24"
    assert cleaner.apply_name_trim("PL TVN 24", object()) == "PL TVN 24"   # brak opcji -> bez zmian


def test_parse_strip_prefixes():
    assert cleaner.parse_strip_prefixes("PL ,PL|, PL:,,|PL| ") == ["|PL| ", "PL ", "PL|", "PL:"]
    assert cleaner.parse_strip_prefixes("") == []
    assert cleaner.parse_strip_prefixes(None) == []


def test_options_clamp():
    o = Options(name_strip_start=25, name_strip_end="2")
    assert o.name_strip_start == 10 and o.name_strip_end == 2
    assert Options(name_strip_start="abc").name_strip_start == 0
    d = Options.defaults()
    assert (d.name_strip_start, d.name_strip_end, d.name_strip_prefixes) == (0, 0, "")
    assert not hasattr(d, "favourites_default")           # 1.1: ulubione sa w selection.json (UX_SPEC 6.1)


# ---------------------------------------------------------------- klucze "TVN 24" == "TVN24"


@pytest.mark.parametrize("a,b", [
    ("TVN 24", "TVN24"),
    ("PL TVN 24 HD", "PL TVN24 HD"),
    ("TVN 24 BiS", "TVN24 BIS"),
    ("Polsat Sport 1", "POLSAT SPORT1"),
    ("TVP 1", "TVP1"),
])
def test_norm_ignores_spaces_between_letters_and_digits(a, b):
    assert cleaner.norm(a) == cleaner.norm(b)


def test_norm_title_ignores_spaces():
    assert cleaner.norm_title("Film 2 (2020)") == cleaner.norm_title("Film2 (2020)")


def test_tvn_24_and_tvn24_are_duplicates(aliases):
    res = cleaner.process_live([live("PL TVN 24 RAW", sid=1), live("PL TVN24 HD", sid=2)], opt(), aliases)
    chans = kept(res)
    assert len(chans) == 1 and chans[0].stream_id == 2 and res.stats["dup_removed"] == 1


# ---------------------------------------------------------------- process_live z ucinaniem


def test_strip3_tvn_24_matches_alias(aliases):
    res = cleaner.process_live([live("PL TVN 24")], opt(name_strip_start=3), aliases)
    ch = kept(res)[0]
    assert ch.norm_key == "tvn24" and ch.alias_key == "tvn24"
    assert ch.clean_name == "TVN24" and ch.category == "informacyjne"
    assert ch.name == "PL TVN 24"                  # oryginal zostaje (ref, logi)


def test_prefix_pl_pipe_tvn24_hd(aliases):
    res = cleaner.process_live([live("PL| TVN24 HD")], opt(name_strip_prefixes="PL|"), aliases)
    ch = kept(res)[0]
    assert ch.alias_key == "tvn24" and ch.quality == "HD" and ch.country == "PL"


def test_strip_too_long_keeps_original(aliases):
    res = cleaner.process_live([live("TVN", sid=7)], opt(name_strip_start=10), aliases)
    ch = kept(res)[0]
    assert ch.norm_key == "tvn" and ch.clean_name == "TVN"


def test_country_pl_detected_on_original_after_strip(aliases):
    # grupa bez PL, nazwa spoza bazy aliasow - kraj PL tylko z prefiksu "PL " w ORYGINALNEJ nazwie
    chans = [live("PL Telewizja Testowa Lokalna", group="SPORT EXTRA", sid=31),
             live("PL TVN 24", group="NEWS", sid=32)]
    res = cleaner.process_live(chans, opt(name_strip_start=3), aliases)
    got = {c.stream_id: c for c in kept(res)}
    assert set(got) == {31, 32}
    assert got[31].country == "PL" and got[31].clean_name == "Telewizja Testowa Lokalna"
    assert got[32].country == "PL" and got[32].alias_key == "tvn24"
    assert res.stats["non_pl_skipped"] == 0


def test_country_from_trimmed_name_when_original_unknown(aliases):
    # "XX" nie jest kodem kraju; po ucieciu 3 znakow zostaje "PL TVP 1"
    res = cleaner.process_live([live("XX PL TVP 1 HD", group="KANALY")], opt(name_strip_start=3), aliases)
    ch = kept(res)[0]
    assert ch.country == "PL" and ch.alias_key == "tvp1"


def test_markers_and_filters_after_strip(aliases):
    chans = [live("XX ### SPORT ###", sid=41), live("XX PL TVN 24", sid=42), live("XX NO EVENT", sid=43)]
    res = cleaner.process_live(chans, opt(name_strip_start=3), aliases)
    assert [c.stream_id for c in kept(res)] == [42]
    assert res.stats["markers_skipped"] == 1 and res.stats["no_event_skipped"] == 1


def test_strip_end_keeps_quality_from_original(aliases):
    res = cleaner.process_live([live("PL TVN24 HD"), live("PL TVN24 RAW")], opt(name_strip_end=3), aliases)
    chans = kept(res)
    # "PL TVN24 HD" -> "PL TVN24" (jakosc z oryginalu: HD); "PL TVN24 RAW" -> "PL TVN24 " -> RAW z oryginalu
    assert len(chans) == 1 and chans[0].quality == "HD"


def test_epg_maps_trimmed_name(aliases):
    epg = pytest.importorskip("PLMaker.epg")
    res = cleaner.process_live([live("XY|Telewizja 24 Testowa")], opt(name_strip_prefixes="XY|"), aliases)
    ch = kept(res)[0]
    ch.ref = ServiceRef(5002, 1, 1, 0x504C, 0x504C0000)
    skey = epg.EPG_SOURCES[0].key
    index = {cleaner.norm("Telewizja24 Testowa HD"): "telewizja24.test"}
    epg.map_channels([ch], None, opt(), {skey: index})
    assert ch.epg_ids.get(skey) == "telewizja24.test"


# ---------------------------------------------------------------- ulubione


def test_default_favourites_bouquet(aliases):
    chans = [live("PL TVN 24 HD", sid=51), live("PL POLSAT HD", sid=52), live("PL TVP 1 HD", sid=53),
             live("PL KANAL NIEZNANY", sid=54)]
    res = cleaner.process_live(chans, opt(), aliases)
    fav = res.plans[0]
    assert fav.key == "ulubione"
    assert [c.stream_id for c in fav.entries] == [53, 52, 51]      # kolejnosc domyslnej listy
    assert all(c.category == "ulubione" for c in fav.entries)


def test_default_favourites_off_or_no_matches(aliases):
    chans = [live("PL TVN 24 HD", sid=61)]
    res = cleaner.process_live(chans, opt(favourites_default=False), aliases)
    assert all(p.key != "ulubione" for p in res.plans)
    res = cleaner.process_live([live("PL KANAL NIEZNANY", sid=62)], opt(), aliases)
    assert all(p.key != "ulubione" for p in res.plans)


def test_favourites_match_with_spaces_and_alias(aliases):
    res = cleaner.process_live([live("PL TVN24 HD", sid=71)], opt(favourites=["TVN 24"]), aliases)
    assert [c.stream_id for c in res.plans[0].entries] == [71]


def test_favourite_names():
    assert cleaner.favourite_names(opt()) == cleaner.DEFAULT_FAVOURITES
    assert cleaner.favourite_names(opt(favourites=["TVN"])) == ["TVN"]
    assert cleaner.favourite_names(opt(favourites_default=False)) == []
    assert len(cleaner.DEFAULT_FAVOURITES) == 22


def test_default_favourites_resolve_in_alias_db(aliases):
    missing = [n for n in cleaner.DEFAULT_FAVOURITES if aliases.lookup(cleaner.fix_typos(cleaner.norm(n))) is None]
    assert missing == []


# ---------------------------------------------------------------- VOD i seriale


def test_vod_trim(aliases):
    items = [Channel(name="XY| Film Testowy (2020) HD", stream_id=1, source_kind=KIND_VOD, group="PL | FILMY",
                     order=1, stream_url="%s/movie/testuser/testpass/1.mkv" % HOST)]
    plans = cleaner.process_vod(items, opt(vod_enabled=True, name_strip_prefixes="XY|"))
    c = plans[0].entries[0]
    assert c.clean_name == "Film Testowy (2020)" and c.year == 2020 and c.quality == "HD"
    assert c.country == "PL"


def test_vod_country_from_original_prefix():
    items = [Channel(name="PL Film Testowy", stream_id=2, source_kind=KIND_VOD, group="FILMY", order=1)]
    plans = cleaner.process_vod(items, opt(vod_enabled=True, name_strip_start=3))
    c = plans[0].entries[0]
    assert c.clean_name == "Film Testowy" and c.country == "PL"


def test_series_trim():
    infos = [SeriesInfo(series_id=1, name="PL Serial Testowy", group="SERIALE")]
    o = opt(series_enabled=True, name_strip_start=3)
    chosen = cleaner.select_series(infos, o)
    assert len(chosen) == 1 and chosen[0].is_pl and chosen[0].clean_name == "Serial Testowy"
    eps = [Channel(name="PL Serial Testowy S01E01 Pilot", stream_id=11, source_kind=KIND_EPISODE, season=1,
                   episode=1, series_id=1)]
    plans = cleaner.build_series_plans([(chosen[0], eps)], o)
    names = [e.clean_name for p in plans for e in p.entries if isinstance(e, Channel)]
    assert names == ["Serial Testowy S01E01 Pilot"]


def test_series_build_trims_name_when_not_selected():
    info = SeriesInfo(series_id=2, name="XY|Inny Serial", group="PL SERIALE")
    eps = [Channel(name="XY|Inny Serial S01E02", stream_id=12, source_kind=KIND_EPISODE, season=1, episode=2,
                   series_id=2)]
    plans = cleaner.build_series_plans([(info, eps)], opt(series_enabled=True, name_strip_prefixes="XY|"))
    names = [e.clean_name for p in plans for e in p.entries if isinstance(e, Channel)]
    assert names == ["Inny Serial S01E02"]


# ---------------------------------------------------------------- prawdziwe nazwy dostawcy (bez sekretow)


def _provider_channels(transform=None):
    out = []
    with open(PROVIDER_NAMES, encoding="utf-8") as fh:
        for i, line in enumerate(fh):
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 2:
                continue
            name = transform(parts[1]) if transform else parts[1]
            out.append(Channel(name=name, group=parts[0], stream_id=i + 1, order=i, source_kind=KIND_LIVE))
    return out


def _snapshot(res):
    return [(p.key, c.clean_name, c.norm_key, c.alias_key, c.stream_id)
            for p in res.plans if p.key != "ulubione" for c in p.entries if isinstance(c, Channel)]


@pytest.mark.skipif(not os.path.exists(PROVIDER_NAMES), reason="brak _research/provider_names_*.tsv")
def test_real_names_strip_equivalent(aliases):
    base = cleaner.process_live(_provider_channels(), opt(), aliases)
    snap = _snapshot(base)
    assert len(snap) > 300
    # sztuczny 3-znakowy smiec na poczatku kazdej nazwy + strip 3 == wynik bez zmian
    stripped = cleaner.process_live(_provider_channels(lambda n: "XX " + n), opt(name_strip_start=3), aliases)
    assert _snapshot(stripped) == snap
    assert stripped.stats["dup_removed"] == base.stats["dup_removed"]
    # prefiksy PL - ten sam wynik (kraj z oryginalu)
    pref = cleaner.process_live(_provider_channels(), opt(name_strip_prefixes="PL ,PL|,PL:,|PL| "), aliases)
    assert _snapshot(pref) == snap
    fav = [p for p in base.plans if p.key == "ulubione"]
    assert fav and len(fav[0].entries) >= 15
