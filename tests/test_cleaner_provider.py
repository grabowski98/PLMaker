# -*- coding: utf-8 -*-
# Testy ukladu "jak u dostawcy" w cleaner.py (UX_SPEC 1.1: 5.1-5.4, 5.6, 6.3; testy T7-T14, T27 czesc cleanera).
# Dane: prawdziwe nazwy z tests/data/provider_names_2026-11-30.tsv (20 kategorii, 833 pozycje, bez sekretow),
# sparsowane prawdziwym provider.XtreamClient na atrapie HTTP (ID kategorii 1..20, stream_id 10001+).
from __future__ import annotations

import collections
import copy
import json

import pytest

from conftest import tsv_categories, tsv_category_id, tsv_live_channels, tsv_rows, TSV_STREAM_BASE

from PLMaker.model import BouquetPlan, Channel, Options

cleaner = pytest.importorskip("PLMaker.cleaner")
model = pytest.importorskip("PLMaker.model")
selection_mod = pytest.importorskip("PLMaker.selection")
bouquet = pytest.importorskip("PLMaker.bouquet")

ALL_CITIES = [k for k, _l in getattr(model, "REGIONAL_CITIES", [])]
OGOLNE = "PL| OGÓLNOTEMATYCZNE HD/RAW"
NA = "PL| KANAŁY (NA) RAW"
UHD = "PL| KANAŁY TVN PLAYER UHD"
INFO = "PL| INFORMACYJNE HD/RAW"


# ------------------------------------------------------------------ pomocnicze

def _opts(**kw):
    o = Options.defaults()
    base = dict(bouquet_layout="provider", dup_scope="once", quality_pref="hd_first", show_quality_suffix=True,
                bouquet_prefix="", bouquet_name_clean=True, name_autoclean=True, sort_live="provider",
                only_pl=True, adult_mode="skip", new_categories="notify")
    base.update(kw)
    for k, v in base.items():
        setattr(o, k, v)
    return o


def _selection(off=(), regional=None, order=None, names=None):
    """Wszystkie kategorie z TSV; zaznaczone polskie bez PPV (5.4) poza `off` (nazwy u dostawcy)."""
    sel = selection_mod.default_selection()
    cats = tsv_categories()
    if order:
        pos = dict((n, i) for i, n in enumerate(order))
        cats = sorted(cats, key=lambda c: pos.get(c[1], 1000 + int(c[0])))
    sel.live.items = [model.SelItem(id=cid, provider_name=name, name=(names or {}).get(name),
                                    on=(not cleaner.is_ppv_category(name) and name not in off))
                      for cid, name in cats]
    sel.live.known = [cid for cid, _n in cats]
    sel.live.custom_order = bool(order)
    sel.regional = list(ALL_CITIES if regional is None else regional)
    return sel


@pytest.fixture(scope="module")
def raw_channels():
    return tsv_live_channels()


def _run(raw_channels, options=None, sel=None, overrides=None):
    chans = copy.deepcopy(raw_channels)
    out = cleaner.process_live(chans, tsv_categories(), options or _opts(), sel or _selection(),
                               overrides or {})
    assert isinstance(out, tuple) and len(out) == 3
    plans, stats, index = out
    assert all(isinstance(p, BouquetPlan) for p in plans)
    assert isinstance(stats, dict) and isinstance(index, list)
    return plans, stats, index


def _chs(plan):
    return [e for e in plan.entries if isinstance(e, Channel)]


def _plan(plans, title):
    hits = [p for p in plans if p.title == title]
    return hits[0] if hits else None


def _live(plans):
    return [p for p in plans if p.kind == "live" and p.key != "ulubione"]


def _sid(raw_name, cat=None):
    for i, (c, n) in enumerate(tsv_rows()):
        if n == raw_name and (cat is None or c == cat):
            return TSV_STREAM_BASE + i
    raise KeyError(raw_name)


def _key(name):
    return cleaner.channel_key(name)


# ------------------------------------------------------------------ fixture TSV

def test_tsv_fixture_shape(raw_channels):
    cats = tsv_categories()
    assert len(cats) == 20 and len(tsv_rows()) == 833
    assert cats[0] == ("1", OGOLNE)
    assert len(raw_channels) == 833
    assert {c.group_id for c in raw_channels} == {cid for cid, _n in cats}
    assert all(c.stream_url.startswith("http://example.invalid:8080/") for c in raw_channels)


# ------------------------------------------------------------------ T7: nazwy bukietow

def test_t7_clean_bouquet_title_real_names():
    names = [n for _cid, n in tsv_categories()]
    assert len(names) == 20
    for name in names:
        assert name.startswith("PL| ")
        assert cleaner.clean_bouquet_title(name) == name[4:], name
    assert cleaner.clean_bouquet_title("PL| NA ŚWIĄTECZNIE 24/7 HD/RAW") == "NA ŚWIĄTECZNIE 24/7 HD/RAW"
    assert cleaner.clean_bouquet_title("PL| KANAŁY (NA) RAW") == "KANAŁY (NA) RAW"


@pytest.mark.parametrize("raw,expected", [
    ("PL: SPORTOWE", "SPORTOWE"), ("PL - Sportowe HD", "Sportowe HD"), ("|PL| SPORT", "SPORT"),
    ("[PL] Filmy", "Filmy"), ("PL ▎ BAJKI", "BAJKI"), ("UK| NEWS", "NEWS"), ("DE: Sport", "Sport"),
    ("SPORTOWE HD/RAW", "SPORTOWE HD/RAW"), ("XYZ| COS", "XYZ| COS"), ("4K| UHD", "4K| UHD"),
])
def test_t7_clean_bouquet_title_variants(raw, expected):
    assert cleaner.clean_bouquet_title(raw) == expected


def test_category_match_key_and_ppv():
    k = cleaner.category_match_key
    assert k(OGOLNE) == "ogolnotematyczne"
    assert k("PL| SPORTOWE HD/RAW") == k("PL: Sportowe FHD") == k("[PL] SPORTOWE (RAW)")
    assert k("PL| SPORTOWE HD/RAW") != k("PL| FILMOWE HD/RAW")
    assert k("PL| KANAŁY TVN PLAYER HD") == k("PL| KANALY TVN PLAYER UHD")
    ppv = [n for _cid, n in tsv_categories() if cleaner.is_ppv_category(n)]
    assert sorted(ppv) == ["PL| MAX PPV", "PL| WALKI PPV"]


def test_regional_city_key():
    r = cleaner.regional_city_key
    assert r("PL TVP3 RZESZOW RAW") == "rzeszow"
    assert r("PL TVP3 GORZOW RAW") == "gorzowwielkopolski"
    assert r("TVP3 Gorzów Wlkp.") == "gorzowwielkopolski"
    assert r("TVP3 GORZOW WIELKOPOLSKI") == "gorzowwielkopolski"
    assert r("TVP3 Łódź") == "lodz"
    assert r("PL TVP3 WROCLAW HD (NA)") == "wroclaw"
    assert r("PL TVP 3") == ""
    assert r("PL TVN 24") is None
    found = {r(n) for c, n in tsv_rows() if c == "PL| REGIONALNE HD/RAW"} - {None}
    assert found == set(ALL_CITIES) - {"wroclaw"}                       # Wroclaw jest tylko w KANAŁY (NA)


def test_titles_are_provider_names_without_prefix(raw_channels):
    plans, _stats, _idx = _run(raw_channels)
    on = [n for _cid, n in tsv_categories() if not cleaner.is_ppv_category(n)]
    titles = [p.title for p in _live(plans)]
    assert titles[0] == "OGÓLNOTEMATYCZNE HD/RAW"
    for t in titles:
        assert not t.startswith("PL|") and not t.startswith("PLMaker"), t
        assert "PL| " + t in on, t
    assert titles == [n[4:] for n in on if n[4:] in titles]              # kolejnosc jak u dostawcy


def test_prefix_custom_name_and_order(raw_channels):
    sel = _selection(order=["PL| SPORTOWE HD/RAW", OGOLNE], names={"PL| SPORTOWE HD/RAW": "Moje sportowe"})
    plans, _s, _i = _run(raw_channels, _opts(bouquet_prefix="IPTV"), sel)
    titles = [p.title for p in _live(plans)]
    assert titles[:2] == ["IPTV Moje sportowe", "IPTV OGÓLNOTEMATYCZNE HD/RAW"]
    plans2, _s, _i = _run(raw_channels, _opts(bouquet_name_clean=False))
    assert _live(plans2)[0].title == OGOLNE
    # nazwa pliku nie zalezy od nazwy wyswietlanej (6.4)
    sport_a = [p for p in _live(plans) if p.title == "IPTV Moje sportowe"][0]
    plans3, _s, _i = _run(raw_channels)
    sport_b = _plan(plans3, "SPORTOWE HD/RAW")
    assert bouquet.bouquet_filename(sport_a) == bouquet.bouquet_filename(sport_b)
    fname = bouquet.bouquet_filename(sport_b)
    assert fname.startswith("userbouquet.plmaker_live_c") and fname.endswith(".tv")
    assert "sport" not in fname.lower()


def test_unselected_category_has_no_plan(raw_channels):
    plans, _s, _i = _run(raw_channels, sel=_selection(off=[INFO]))
    assert _plan(plans, "INFORMACYJNE HD/RAW") is None
    assert _plan(plans, "OGÓLNOTEMATYCZNE HD/RAW") is not None


# ------------------------------------------------------------------ T8-T11: wersje kanalu

def test_t8_once_hd_first_tvn_once_in_ogolne(raw_channels):
    plans, _stats, _idx = _run(raw_channels)
    tvn = _key("TVN")
    hits = [(p.title, c) for p in _live(plans) for c in _chs(p) if cleaner.channel_key(c) == tvn]
    assert len(hits) == 1, [(t, c.name) for t, c in hits]
    title, ch = hits[0]
    assert title == "OGÓLNOTEMATYCZNE HD/RAW"
    assert ch.name == "PL TVN HD" and ch.stream_id == _sid("PL TVN HD", OGOLNE)
    assert ch.clean_name == "TVN HD"
    keys = collections.Counter((cleaner.channel_key(c), c.is_radio) for p in _live(plans) for c in _chs(p))
    dup = [k for k, n in keys.items() if n > 1]
    assert not dup, dup


def test_t8_no_markers_ppv_or_no_event(raw_channels):
    plans, _s, _i = _run(raw_channels)
    for p in _live(plans):
        for c in _chs(p):
            assert not cleaner.is_marker(c.name), c.name
            assert "NO EVENT" not in c.name.upper()
            assert c.group not in ("PL| MAX PPV", "PL| WALKI PPV")


def test_t9_each_scope_one_version_per_bouquet(raw_channels):
    plans, _s, _i = _run(raw_channels, _opts(dup_scope="each"))
    tvn = _key("TVN")
    with_tvn = []
    for p in _live(plans):
        keys = collections.Counter((cleaner.channel_key(c), c.is_radio) for c in _chs(p))
        dup = [k for k, n in keys.items() if n > 1]
        assert not dup, (p.title, dup)
        if (tvn, False) in keys:
            with_tvn.append(p.title)
    assert {"OGÓLNOTEMATYCZNE HD/RAW", "KANAŁY TVN PLAYER HD", "KANAŁY TVN PLAYER UHD",
            "POLSKIE RAW VIP", "KANAŁY (NA) RAW"} <= set(with_tvn)
    uhd = _plan(plans, "KANAŁY TVN PLAYER UHD")
    assert uhd is not None and len(_chs(uhd)) >= 20


def test_t10_keep_all_versions_with_quality(raw_channels):
    plans, _s, _i = _run(raw_channels, _opts(quality_pref="keep_all", show_quality_suffix=False))
    sids = {c.stream_id for p in _live(plans) for c in _chs(p)}
    for raw, cat in (("PL TVN RAW", OGOLNE), ("PL TVN HD", OGOLNE), ("PL TVN HD ◉", "PL| KANAŁY TVN PLAYER HD"),
                     ("PL TVN UHD", UHD), ("PL VIP TVN RAW", "PL| POLSKIE RAW VIP"), ("PL TVN HD (NA)", NA)):
        assert _sid(raw, cat) in sids, raw
    label = {"UHD": "4K"}
    for p in _live(plans):
        for c in _chs(p):
            if c.quality in ("HD", "FHD", "UHD", "RAW", "SD"):
                # "Love Nature 4K+": oznaczenie juz w nazwie, bez podwojnego "4K+ 4K"
                assert c.clean_name.split()[-1].upper().rstrip("+") == label.get(c.quality, c.quality), \
                    (c.name, c.clean_name)
    ogolne = _plan(plans, "OGÓLNOTEMATYCZNE HD/RAW")
    names = [c.clean_name for c in _chs(ogolne)]
    assert "TVN RAW" in names and "TVN HD" in names


def test_t11_bouquet_empty_after_once_is_skipped(raw_channels):
    plans, stats, _i = _run(raw_channels)
    assert _plan(plans, "KANAŁY TVN PLAYER UHD") is None
    assert _plan(plans, "KANAŁY TVN PLAYER HD") is not None
    text = json.dumps(stats, ensure_ascii=False, default=str)
    assert ("KANAŁY TVN PLAYER UHD" in text) or ('"%s"' % tsv_category_id(UHD) in text)
    assert "pomini" in text.lower()


def test_variant_override_wins(raw_channels):
    raw_sid = _sid("PL TVN RAW", OGOLNE)
    plans, _s, _i = _run(raw_channels, overrides={"live:%s" % _key("TVN"): {"variant": raw_sid}})
    hits = [c for p in _live(plans) for c in _chs(p) if cleaner.channel_key(c) == _key("TVN")]
    assert [c.stream_id for c in hits] == [raw_sid]
    # strumien, ktorego juz nie ma u dostawcy - wybor automatyczny
    plans, _s, _i = _run(raw_channels, overrides={"live:%s" % _key("TVN"): {"variant": 999999}})
    hits = [c for p in _live(plans) for c in _chs(p) if cleaner.channel_key(c) == _key("TVN")]
    assert [c.stream_id for c in hits] == [_sid("PL TVN HD", OGOLNE)]


def test_hidden_override_removes_everywhere(raw_channels):
    plans, _s, _i = _run(raw_channels, overrides={"live:%s" % _key("TVN 24"): {"hidden": True}})
    assert not [c for p in plans for c in _chs(p) if cleaner.channel_key(c) == _key("TVN 24")]


def test_t27_manual_epg_id_on_channel(raw_channels):
    """Reczne EPG (overrides.epg_id) trafia na kanal; "" = swiadomie bez programu (11.1)."""
    tvn, tvp1 = _key("TVN"), _key("TVP 1")
    plans, _s, _i = _run(raw_channels, overrides={"live:" + tvn: {"epg_id": "Reczne.TVN.pl"},
                                                  "live:" + tvp1: {"epg_id": ""}})
    by_key = dict((cleaner.channel_key(c), c) for p in _live(plans) for c in _chs(p))
    assert by_key[tvn].epg_id == "Reczne.TVN.pl"
    assert tvp1 in by_key                                       # kanal zostaje, tylko bez programu


# ------------------------------------------------------------------ T12-T13: miasta TVP3

def _cities(plans):
    out = collections.Counter()
    for p in _live(plans):
        for c in _chs(p):
            city = cleaner.regional_city_key(c.name)
            if city is not None:
                out[city] += 1
    return out


def test_t12_only_rzeszow(raw_channels):
    plans, _s, _i = _run(raw_channels, sel=_selection(regional=["rzeszow"]))
    cities = _cities(plans)
    assert cities["rzeszow"] == 2                                 # 1.1.2: Regionalne + kopia za TVP 3 (§14.4)
    assert cities[""] >= 1                                       # ogolnopolskie "TVP 3" zostaje zawsze
    assert set(cities) <= {"rzeszow", ""}
    assert "wroclaw" not in cities


def test_t13_all_cities_includes_wroclaw_from_na(raw_channels):
    plans, _s, _i = _run(raw_channels)
    cities = _cities(plans)
    assert set(ALL_CITIES) <= set(cities)
    wro = [c for p in _live(plans) for c in _chs(p) if cleaner.regional_city_key(c.name) == "wroclaw"]
    assert len(wro) == 1 and wro[0].group == NA
    plans, _s, _i = _run(raw_channels, sel=_selection(off=[NA]))
    assert "wroclaw" not in _cities(plans)                       # tylko gdy KANAŁY (NA) zaznaczone


def test_no_cities(raw_channels):
    plans, _s, _i = _run(raw_channels, sel=_selection(regional=[]))
    assert set(_cities(plans)) <= {""}


# ------------------------------------------------------------------ T14: przyklad nazwy

def test_t14_name_example():
    o = _opts(name_strip_start=3)
    assert cleaner.name_example("PL TVN 24 HD", o) == "TVN 24 HD"
    o = _opts(name_strip_start=3, name_autoclean=False)
    assert cleaner.name_example("PL TVN 24 HD", o) == "TVN 24 HD"
    assert cleaner.name_example("PL Tvn 24 hd", o) == "Tvn 24 hd"       # bez porzadkowania wielkosci liter
    assert cleaner.name_example("PL TVN 24 HD", _opts(show_quality_suffix=False)) == "TVN 24"


def test_name_autoclean_off_in_process_live(raw_channels):
    plans, _s, _i = _run(raw_channels, _opts(name_autoclean=False, name_strip_start=3))
    ogolne = _plan(plans, "OGÓLNOTEMATYCZNE HD/RAW")
    names = [c.clean_name for c in _chs(ogolne)]
    assert "TVN HD" in names                                      # "PL TVN HD" po ucieciu 3 znakow
    assert "TVP 1 HD" in names or "TVP 1 RAW" in names


# ------------------------------------------------------------------ 5.6: wlasny bukiet ulubionych

def test_favourites_from_all_categories(raw_channels):
    sel = _selection(off=[INFO])
    sel.favourites = model.Favourites(on=True, name="Ulubione", position="top",
                                      keys=[_key("TVN 24"), _key("TVN"), "nieistniejacy"])
    plans, _s, _i = _run(raw_channels, _opts(bouquet_prefix="IPTV"), sel)
    assert plans[0].key == "ulubione" and plans[0].title == "Ulubione"       # bez przedrostka, na poczatku
    fav = _chs(plans[0])
    assert [cleaner.channel_key(c) for c in fav] == [_key("TVN 24"), _key("TVN")]
    assert fav[1].stream_id == _sid("PL TVN HD", OGOLNE)                     # najlepsza wersja
    assert bouquet.bouquet_filename(plans[0]) == "userbouquet.plmaker_live_ulubione.tv"
    sel.favourites.position = "bottom"
    plans, _s, _i = _run(raw_channels, _opts(), sel)
    assert plans[-1].key == "ulubione" or [p.key for p in plans if p.kind == "live"][-1] == "ulubione"
    sel.favourites.on = False
    plans, _s, _i = _run(raw_channels, _opts(), sel)
    assert not [p for p in plans if p.key == "ulubione"]


def test_favourites_skip_hidden(raw_channels):
    sel = _selection()
    sel.favourites = model.Favourites(on=True, keys=[_key("TVN"), _key("TVN 24")])
    plans, _s, _i = _run(raw_channels, sel=sel, overrides={"live:" + _key("TVN"): {"hidden": True}})
    fav = [p for p in plans if p.key == "ulubione"][0]
    assert [cleaner.channel_key(c) for c in _chs(fav)] == [_key("TVN 24")]


# ------------------------------------------------------------------ 6.3: wpisy indeksu

def test_index_entries(raw_channels):
    plans, _s, index = _run(raw_channels, sel=_selection(off=[INFO]))
    assert index and all(isinstance(e, dict) for e in index)
    for field in ("cat", "sid", "raw", "key", "name", "q", "kept", "city", "radio"):
        assert field in index[0], field
    text = json.dumps(index, ensure_ascii=False)
    assert "http" not in text and "testuser" not in text and "testpass" not in text
    info_id = tsv_category_id(INFO)
    info = [e for e in index if e["cat"] == info_id]
    assert info and not any(e["kept"] for e in info)               # niezaznaczona kategoria tez jest w indeksie
    tvn = [e for e in index if e["key"] == _key("TVN") and not e["radio"]]
    assert len(tvn) >= 5 and sum(1 for e in tvn if e["kept"]) == 1
    kept = [e for e in tvn if e["kept"]][0]
    assert kept["cat"] == tsv_category_id(OGOLNE) and kept["q"] == "HD" and kept["raw"] == "PL TVN HD"
    wro = [e for e in index if e["city"] == "wroclaw"]
    assert wro and wro[0]["cat"] == tsv_category_id(NA)
    n_kept = sum(1 for e in index if e["kept"])
    assert n_kept == sum(len(_chs(p)) for p in _live(plans))


def test_quality_suffix_not_doubled_when_already_in_name():
    """Integracja 1.1: "PL LOVE NATURE 4K+" -> "Love Nature 4K+", nie "Love Nature 4K+ 4K"."""
    assert cleaner._with_suffix("Love Nature 4K+", "UHD", False) == "Love Nature 4K+"
    assert cleaner._with_suffix("TVN", "HD", False) == "TVN HD"
