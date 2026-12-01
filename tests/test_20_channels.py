# -*- coding: utf-8 -*-
# Testy PLMaker 2.0 - funkcje kanalow: kanaly zagraniczne (§15.5), wydarzenia na zywo (§14.10), kolejnosc
# jakosci i test strumieni (§14.6), kompletne "Ogolne" (§14.5), priorytety EPG (§12), tryb zgodnosci
# VOD/seriali (§16.3), przedrostek z cleanera i miasta TVP3 od dostawcy.
from __future__ import annotations

import copy
import types

import pytest

from conftest import FakeSession, TEST_PASS, TEST_USER, tsv_categories, tsv_live_channels

from PLMaker import cleaner, compat, epg, model, settings, streamtest
from PLMaker.model import Channel, Options, SelItem

selection_mod = pytest.importorskip("PLMaker.selection")

ALL_CITIES = [k for k, _l in model.REGIONAL_CITIES]


def _opts(**kw):
    o = Options.defaults()
    for k, v in kw.items():
        setattr(o, k, v)
    return o


def _chs(plan):
    return [e for e in plan.entries if isinstance(e, Channel)]


@pytest.fixture(scope="module")
def raw_channels():
    return tsv_live_channels()


def _tsv_selection():
    sel = selection_mod.default_selection()
    sel.live.items = [SelItem(id=cid, provider_name=name, on=not cleaner.is_ppv_category(name))
                      for cid, name in tsv_categories()]
    sel.regional = list(ALL_CITIES)
    return sel


# ------------------------------------------------------------------ dane syntetyczne: kanaly zagraniczne

CATS = [("1", "PL| OGÓLNE"), ("2", "FR| FRANCE"), ("3", "IT| ITALIA"), ("4", "UK| MUSIC")]


def _ch(sid, name, cid, order):
    return Channel(name=name, stream_id=sid, stream_url="http://example.invalid/live/%s/%s/%d.ts"
                   % (TEST_USER, TEST_PASS, sid), group=dict(CATS)[cid], group_id=cid, order=order)


def _foreign_chans():
    rows = [(1, "PL TVN HD", "1"), (2, "PL TVP 1 HD", "1"), (3, "FR| TRACE URBAN HD", "2"),
            (4, "FR| TRACE URBAN SD", "2"), (5, "FR| TF1 HD", "2"), (6, "IT| RAI 1 HD", "3"),
            (7, "IT| RAI 2", "3"), (8, "UK| MTV HITS", "4"), (9, "FR| NO EVENT", "2"), (10, "##### FR #####", "2")]
    return [_ch(sid, n, cid, i) for i, (sid, n, cid) in enumerate(rows)]


def _foreign_sel(countries=(), categories=(), keys=()):
    sel = selection_mod.default_selection()
    sel.live.items = [SelItem(id="1", provider_name=CATS[0][1], on=True)] + \
        [SelItem(id=c, provider_name=n, on=False) for c, n in CATS[1:]]
    sel.foreign = model.Foreign(countries=list(countries), categories=list(categories), keys=list(keys))
    return sel


def _run_foreign(sel, **kw):
    o = _opts(foreign_enabled=True, bouquet_prefix_on=False, **kw)
    return cleaner.process_live(_foreign_chans(), CATS, o, sel, {})


# ------------------------------------------------------------------ 1. kanaly zagraniczne

def test_foreign_by_country_independent_of_only_pl():
    plans, stats, index = _run_foreign(_foreign_sel(countries=["FR"]))
    fr = [p for p in plans if p.key == "zagraniczne"]
    assert len(fr) == 1 and fr[0].title == "Zagraniczne"
    names = [c.clean_name for c in _chs(fr[0])]
    assert names == ["Trace Urban", "TF1"]                          # bez NO EVENT, naglowka i drugiej wersji
    assert _chs(fr[0])[0].stream_id == 3                            # HD wygrywa z SD
    # filtr "tylko polskie" dalej dziala w zwyklych bukietach
    others = [c for p in plans if p.key != "zagraniczne" for c in _chs(p)]
    assert all(c.country == "PL" for c in others)
    assert stats["foreign"] == 2
    assert any(e.get("cc") == "FR" for e in index)                  # kraj w indeksie (lista S10f)


def test_foreign_categories_keys_and_split():
    rai2 = cleaner.fix_typos(cleaner.norm("RAI 2"))
    plans, _s, _i = _run_foreign(_foreign_sel(countries=["FR"], categories=["4"], keys=["itrai2", rai2]),
                                 foreign_split="country")
    keys = {p.key: p for p in plans if p.key.startswith("zagraniczne")}
    assert set(keys) == {"zagraniczne_fr", "zagraniczne_uk", "zagraniczne_it"}
    assert keys["zagraniczne_fr"].title == "Zagraniczne – Francja"
    assert [c.clean_name for c in _chs(keys["zagraniczne_it"])] == ["RAI 2"]   # pojedynczy kanal, bez RAI 1
    assert all(c.category == p.key for p in keys.values() for c in _chs(p))


def test_foreign_disabled_or_empty_gives_no_plan():
    sel = _foreign_sel(countries=["FR"])
    plans, _s, _i = cleaner.process_live(_foreign_chans(), CATS, _opts(), sel, {})
    assert not [p for p in plans if p.key.startswith("zagraniczne")]
    plans, _s, _i = _run_foreign(_foreign_sel())
    assert not [p for p in plans if p.key.startswith("zagraniczne")]


def test_foreign_does_not_touch_shared_channels():
    """Kanal w zagranicznych to kopia - oryginal (np. w ulubionych/innym bukiecie) zachowuje kategorie."""
    chans = _foreign_chans()
    o = _opts(foreign_enabled=True, only_pl=False)
    plans, _s, _i = cleaner.process_live(chans, CATS, o, _foreign_sel(countries=["FR"]), {})
    fr = [p for p in plans if p.key == "zagraniczne"][0]
    assert all(c is not o2 for c in _chs(fr) for o2 in chans)


def test_foreign_thematic_layout():
    o = _opts(foreign_enabled=True, bouquet_layout="thematic")
    plans, _s, _i = cleaner.process_live(_foreign_chans(), CATS, o, _foreign_sel(countries=["IT"]), {})
    it = [p for p in plans if p.key == "zagraniczne"][0]
    assert it.title == "IPTV Zagraniczne" and [c.clean_name for c in _chs(it)] == ["RAI 1", "RAI 2"]


def test_foreign_selection_roundtrip(e2root):
    sel = selection_mod.default_selection()
    sel.foreign = model.Foreign(countries=["fr", "IT", "fr", "x1!"], categories=["4"], keys=["tracevurban"])
    selection_mod.save(sel)
    got = selection_mod.load()
    assert got.foreign.countries == ["FR", "IT"] and got.foreign.categories == ["4"]
    assert got.foreign.keys == ["tracevurban"]
    assert selection_mod.from_dict({"version": 1}).foreign.empty()


def test_bouquet_keys_are_valid_files():
    plans, _s, _i = _run_foreign(_foreign_sel(countries=["FR", "UK"]), foreign_split="country")
    from PLMaker import bouquet
    for p in plans:
        assert bouquet._KEY_RE.match(p.key), p.key


# ------------------------------------------------------------------ 2. wydarzenia na zywo

def test_live_events_bouquet_from_tsv(raw_channels):
    o = _opts(live_events=True, bouquet_prefix_on=False)
    plans, stats, _i = cleaner.process_live(copy.deepcopy(raw_channels), tsv_categories(), o, _tsv_selection(), {})
    ev = [p for p in plans if p.key == "wydarzenia"]
    assert len(ev) == 1 and ev[0].title == "Wydarzenia na żywo"
    names = [c.clean_name for c in _chs(ev[0])]
    assert not any("NO EVENT" in n.upper() for n in names)
    nxt = [n for n in names if n.startswith("NEXT")]
    assert len(nxt) == 9                                            # MAX PPV: tylko pozycje NEXT
    assert any("KSW" in n for n in names)                          # WALKI PPV: nazwy gal (brak LIVE/NEXT)
    assert not any("#####" in n for n in names)
    assert not any("PLAY+ EVENT" in n.upper() for n in names)       # kategoria nie-PPV
    assert stats["live_events"] == len(names)
    # wylaczone = brak bukietu
    plans, _s, _i = cleaner.process_live(copy.deepcopy(raw_channels), tsv_categories(), _opts(),
                                         _tsv_selection(), {})
    assert not [p for p in plans if p.key == "wydarzenia"]


@pytest.mark.parametrize("name,active", [
    ("NEXT | A - B | Wed 25 Nov 2000 CET (PL) | 8K EXCLUSIVE | PL MAX PPV 1", True),
    ("LIVE: KSW 99", True), ("PPV 3 | 20:30 Gala", True), ("UFC 300 25.11", True),
    ("NO EVENT STREAMING - | PL MAX PPV 4", False), ("PL WALKI 1 (LIVE EVENT ONLY)", False), ("PL KSW", False),
])
def test_active_event_patterns(name, active):
    assert cleaner.is_active_event(name) is active


# ------------------------------------------------------------------ 3. kolejnosc jakosci i test strumieni

def test_parse_quality_order():
    assert cleaner.parse_quality_order("") == ["FHD", "HD", "UHD", "SD", "RAW"]
    assert cleaner.parse_quality_order("raw, 4k,HD,raw,xx") == ["RAW", "UHD", "HD", "FHD", "SD"]
    assert cleaner.parse_quality_order("uhd_first") == ["UHD", "FHD", "HD", "RAW", "SD"]
    assert cleaner.quality_order_value(["SD", "RAW"]) == "SD,RAW,FHD,HD,UHD"


def _variants():
    names = [(1, "PL TVN RAW"), (2, "PL TVN HD"), (3, "PL TVN FHD"), (4, "PL TVN 4K")]
    return [_ch(sid, n, "1", i) for i, (sid, n) in enumerate(names)]


def _kept_sid(options):
    sel = _foreign_sel()
    plans, _s, _i = cleaner.process_live(_variants(), CATS, options, sel, {})
    chs = [c for p in plans for c in _chs(p)]
    assert len(chs) == 1
    return chs[0].stream_id


def test_default_order_highest_without_raw():
    assert Options().quality_pref == "order" and Options().quality_order == "FHD,HD,UHD,SD,RAW"
    assert _kept_sid(_opts()) == 3                                 # FHD
    assert _kept_sid(_opts(quality_order="RAW,FHD")) == 1
    assert _kept_sid(_opts(quality_order="UHD,FHD")) == 4
    assert _kept_sid(_opts(quality_pref="hd_first")) == 2          # wartosc 1.1 dziala jak dawniej


def test_unlabelled_version_sits_after_sd_like_11():
    qo = cleaner.quality_pref(_opts(quality_order=cleaner.LEGACY_QUALITY_ORDERS["hd_first"]))
    assert list(qo) == ["HD", "FHD", "UHD", "RAW", "SD", ""] == cleaner._QUALITY_ORDER["hd_first"]


def test_auto_test_prefers_best_tested_variant():
    try:
        cleaner.set_stream_scores({"3": 0, 2: 50.0, 1: 900.0})          # FHD nie dziala, RAW najlepszy
        assert _kept_sid(_opts(quality_pref="auto_test")) == 1
        assert _kept_sid(_opts(quality_pref="order")) == 3              # bez trybu testu - kolejnosc
        cleaner.set_stream_scores({})
        assert _kept_sid(_opts(quality_pref="auto_test")) == 3          # brak wynikow -> kolejnosc
    finally:
        cleaner.set_stream_scores({})


def test_quality_migration_values():
    assert settings.quality_migration("hd_first", "FHD,HD,UHD,SD,RAW", False) == ("order", "HD,FHD,UHD,RAW,SD")
    assert settings.quality_migration("raw_first", "SD,HD", True) == ("order", "SD,HD")
    assert settings.quality_migration("keep_all", "X", False) == ("keep_all", "X")
    assert settings.quality_migration("order", "FHD", True) == ("order", "FHD")


@pytest.fixture
def e2(fake_enigma, e2root, secrets):
    cfg = fake_enigma.config_module

    def install(values=None):
        with open(compat.path("/etc/enigma2/settings"), "w", encoding="utf-8", newline="\n") as f:
            for key, val in sorted((values or {}).items()):
                cfg.stored_values["config.plugins.plmaker.%s" % key] = val
                f.write("config.plugins.plmaker.%s=%s\n" % (key, val))
        selection_mod.save(selection_mod.default_selection())
        settings.save_state({"last_run": 1})

    return types.SimpleNamespace(install=install)


def _val(key):
    return getattr(settings.section(), key).value


def test_migrate_120_explicit_value_becomes_order(e2):
    e2.install({"config_version": "2", "quality_pref": "uhd_first"})
    settings.init_config()
    assert _val("quality_pref") == "order" and _val("quality_order") == "UHD,FHD,HD,RAW,SD"
    assert _val("stream_test") is False and _val("foreign_enabled") is False and _val("live_events") is False


def test_migrate_120_default_and_keep_all(e2):
    e2.install({"config_version": "2", "quality_pref": "keep_all"})
    settings.init_config()
    assert _val("quality_pref") == "keep_all"


def test_stream_scores_and_state_without_urls():
    now = 1764500000
    state = {}
    groups = [_variants()[:2], _variants()[2:]]

    def fake_probe(http, url):
        assert TEST_PASS in url                                    # adres trafia tylko do sondy
        return {"ok": not url.endswith("/1.ts"), "ttfb": 300, "kb": 700}

    calls = []
    streamtest.run(groups, object(), state, throttle=lambda fn: calls.append(1) or fn(), now=now,
                   probe_fn=fake_probe)
    res = state[streamtest.STATE_KEY]["results"]
    assert set(res) == {"1", "2", "3", "4"} and len(calls) == 4
    text = repr(state)
    assert "http" not in text and TEST_PASS not in text and TEST_USER not in text
    sc = streamtest.scores(state, now=now)
    assert sc[1] == 0.0 and sc[2] == 700.0
    assert streamtest.scores(state, now=now + 30 * 86400) == {}     # stare wyniki nie dzialaja
    assert streamtest.score({"ok": True, "kb": 100, "ttfb": 3000}) == 80.0


def test_stream_groups_and_pick():
    chans = _variants()
    index = [{"sid": 1, "key": "tvn", "kept": False, "why": "dup"}, {"sid": 3, "key": "tvn", "kept": True},
             {"sid": 2, "key": "tvn", "kept": False, "why": "off"}, {"sid": 4, "key": "polsat", "kept": True}]
    groups = streamtest.variant_groups(chans, index)
    assert [[c.stream_id for c in g] for g in groups] == [[1, 3]]
    state = {streamtest.STATE_KEY: {"results": {"1": {"t": 5}, "3": {"t": 5}}}}
    g2 = [[chans[1], chans[3]]]
    assert streamtest.pick_groups(groups + g2, state, 1) == g2     # nigdy nietestowane najpierw


class _Chunks(object):
    def __init__(self, parts):
        self.parts = list(parts)
        self.closed = False

    def __iter__(self):
        return iter(self.parts)

    def close(self):
        self.closed = True


def test_probe_measures_ttfb_and_bytes():
    t = [0.0]

    def clock():
        t[0] += 0.5
        return t[0]

    chunks = _Chunks([b"x" * 4096] * 20)
    http = types.SimpleNamespace(_open=lambda url: chunks)
    r = streamtest.probe(http, "http://example.invalid/x.ts", seconds=3.0, clock=clock)
    assert r["ok"] and r["ttfb"] == 500 and 0 < r["kb"] <= 80 and chunks.closed

    def boom(url):
        raise OSError("connect failed http://u:p@h")
    r = streamtest.probe(types.SimpleNamespace(_open=boom), "http://example.invalid/x.ts")
    assert r == {"ok": False, "ttfb": 0, "kb": 0}


def test_worker_sets_scores_only_in_auto_mode(e2root, monkeypatch):
    from PLMaker import worker
    seen = []
    monkeypatch.setattr(cleaner, "set_stream_scores", lambda s: seen.append(dict(s)))
    worker._write_state({streamtest.STATE_KEY: {"results": {"7": {"ok": True, "kb": 10, "ttfb": 0,
                                                                 "t": 4102444800}}}})
    monkeypatch.setattr(streamtest, "time", types.SimpleNamespace(time=lambda: 4102444800))
    worker._set_stream_scores(_opts(quality_pref="auto_test"))
    worker._set_stream_scores(_opts())
    assert seen == [{7: 10.0}, {}]


def test_worker_stream_test_off_by_default():
    from PLMaker import worker
    ctx = types.SimpleNamespace(options=_opts(), http=object(), all_live=[], index_entries=[])
    assert worker._maybe_stream_test(ctx, types.SimpleNamespace(ok=True)) is False


# ------------------------------------------------------------------ 4. kompletne "Ogolne"

def test_thematic_general_is_complete(raw_channels):
    o = _opts(bouquet_layout="thematic", bouquet_prefix_on=False, show_quality_suffix=True)
    plans, _s, _i = cleaner.process_live(copy.deepcopy(raw_channels), tsv_categories(), o, _tsv_selection(), {})
    by = dict((p.key, p) for p in plans)
    general = [c.clean_name for c in _chs(by["ogolne"])]
    assert general[:5] == ["TVP 1 HD", "TVP 2 HD", "TVN HD", "Polsat HD", "TV Puls HD"]   # kolejnosc Bzyk83
    for name in ("TVP Rozrywka", "Polsat Play HD", "Polsat Rodzina HD", "Polsat Cafe HD", "TVC"):
        assert name in general, name
    for name in ("Paramount Channel", "National Geo", "BBC Cbeebies", "Lubelska TV HD"):
        assert name not in general, name                           # kanaly tematyczne nie w Ogolnych
    ranks = [cleaner.popularity_rank(c) for c in _chs(by["ogolne"])]
    known = [r for r in ranks if r < 1000000]
    assert known == sorted(known) and len(known) >= len(ranks) - 2


def test_order_theme_mapping():
    assert cleaner.order_theme("Polsat Play") == "ogolne"
    assert cleaner.order_theme("TVP Rozrywka") == "ogolne"           # naziemny, grupa_tematyczna rozrywka
    assert cleaner.order_theme("Eska TV") == "muzyka"
    assert cleaner.order_theme("TVN Style") == "dokumentalne"        # lifestyle -> Dokumentalne i styl
    assert cleaner.order_theme("Nieznany Kanal 77") == ""
    assert cleaner.popularity_rank("TVP Wilno") < 1000000           # dopisany do order_pl.json


# ------------------------------------------------------------------ 5. EPG: priorytety i epg.ovh

def test_epg_source_order_and_priority():
    assert epg.source_order(_opts()) == ["iptvepg", "epgovh", "epgshare01", "openepg1", "openepg2", "provider"]
    assert epg.source_order(_opts(epg_priority="provider"))[0] == "provider"
    keys = [s.key for s in epg.active_sources(_opts())]
    assert "epgovh" not in keys                                      # D18: domyslnie wylaczone
    assert [s.key for s in epg.active_sources(_opts(epg_ovh=True))][:2] == ["iptvepg", "epgovh"]
    assert dict(settings.CHOICES["epg_priority"])["auto"].startswith("automatycznie")


def _epg_chan(key, name):
    ch = Channel(name=name, stream_id=1, norm_key=key, alias_key=key)
    ch.ref = model.ServiceRef(5002, 1, 1, 1, 1)
    return ch


def test_epg_hint_moves_tvp_world_to_backup():
    aliases = cleaner.load_aliases()
    idx = {"iptvepg": {"tvpworld": "TVP.World.pl"}, "epgshare01": {"tvpworld": "TVP.World.pl"}}
    world, tvp1 = _epg_chan("tvpworld", "TVP World"), _epg_chan("tvp1", "TVP 1")
    epg.map_channels([world, tvp1], aliases, _opts(), copy.deepcopy(idx))
    assert world.epg_ids == {"epgshare01": "TVP.World.pl"}           # auto: wskazowka epg_zrodlo
    assert list(tvp1.epg_ids) == ["iptvepg"]
    world2 = _epg_chan("tvpworld", "TVP World")
    epg.map_channels([world2], aliases, _opts(epg_priority="pl"), copy.deepcopy(idx))
    assert list(world2.epg_ids) == ["iptvepg"]                       # "polskie najpierw": scisle kolejnosc


def test_worker_does_not_query_disabled_sources():
    from PLMaker import worker
    o = _opts()
    assert worker._epg_source_enabled("epgovh", o) is False
    assert worker._epg_source_enabled("epgovh", _opts(epg_ovh=True)) is True
    assert worker._epg_source_enabled("iptvepg", o) is True


# ------------------------------------------------------------------ 6. ustawienia i teksty

def test_settings_rows_labels_and_compat_mode():
    for key in ("quality_order", "stream_test", "stream_test_max", "foreign_enabled", "foreign_split",
                "live_events", "epg_ovh", "epg_priority", "picons_source"):
        assert key in settings.CONFIG_KEYS, key
    assert Options().vod_enabled is False and Options().series_enabled is False
    assert settings.label("vod_enabled") == "Filmy jako kanały w bukietach (tryb zgodności)"
    assert settings.label("series_enabled") == "Seriale jako kanały w bukietach (tryb zgodności)"
    assert "PLMaker Player" in settings.description("vod_enabled")
    assert "PLMaker Player" in settings.description("series_enabled")
    s10 = dict((r[0], r) for r in settings.PAGES["S10c"])
    assert s10["open_quality_order"][2] == "S10q" and s10["open_foreign"][2] == "S10f"
    assert s10["open_foreign"][3] == "foreign_enabled"
    assert "RAW" in settings.description("quality_pref") and "surowy" in settings.description("quality_pref")
    assert len(settings.PAGES["S4"]) <= 12
    for key in ("stream_test", "foreign_enabled", "live_events", "open_quality_order", "open_foreign"):
        assert settings.label(key) != key and settings.description(key), key
    assert settings.CHOICES["picons_source"][2][0] == "pl_fallback"


# ------------------------------------------------------------------ 7. otwarte punkty: przedrostek, miasta

def test_ui_lists_prefix_uses_cleaner(gui):
    from PLMaker import ui_lists
    assert ui_lists.bouquet_prefix(_opts(bouquet_prefix_on=False, bouquet_prefix="IPTV")) == ""
    assert ui_lists.bouquet_prefix(_opts(bouquet_prefix="  Moje   TV ")) == "Moje TV"
    assert ui_lists.bouquet_prefix(None) == ""


def test_regional_summary_counts_provider_cities():
    assert selection_mod.regional_summary(["rzeszow", "nowysacz"]) == "Rzeszów, Nowysacz"
    assert selection_mod.regional_summary(ALL_CITIES + ["nowysacz"]) == "wszystkie"
    assert selection_mod.regional_summary([]) == "żadne"
    assert selection_mod.city_key("Nowy Sącz") is None
    assert selection_mod.city_key("Nowy Sącz", allow_extra=True) == "nowysacz"
    sel = selection_mod.from_dict({"regional": ["rzeszow", "nowysacz", "Zle!"]})
    assert sel.regional == ["rzeszow", "nowysacz"]


# ------------------------------------------------------------------ 8. ekrany (ui_lists)

def test_quality_order_screen_move_and_save(gui):
    from PLMaker import ui_lists
    gui.enigma.config_module  # noqa: B018 - config gotowy
    settings.init_config()
    session = gui.session
    got = []
    ui_lists.open_quality_order(session, lambda res=None, *a: got.append(res))
    scr = session.top()
    assert isinstance(scr, ui_lists.PLMakerQualityOrder)
    assert [r.id for r in scr.model.rows] == ["FHD", "HD", "UHD", "SD", "RAW"]
    assert scr["key_blue"].getText() == "Przywróć domyślne" and scr["key_red"].getText() == "Anuluj"
    scr._goto(4)                       # RAW
    scr._act_ok()                      # przesuwanie
    for _ in range(4):
        scr._act_up()
    scr._act_ok()                      # koniec
    assert [r.id for r in scr.model.rows][0] == "RAW"
    assert "surowy" in scr["description"].getText()
    scr._act_green()
    session.answer(False)              # "Zaktualizowac teraz?" - Nie
    assert _val("quality_order") == "RAW,FHD,HD,UHD,SD"
    assert got and got[0].extra["quality_order"] == "RAW,FHD,HD,UHD,SD"


def test_quality_order_reset_to_default(gui):
    from PLMaker import ui_lists
    s = FakeSession()
    scr = ui_lists.PLMakerQualityOrder(s, ui_lists.quality_rows("RAW,SD"))
    assert [r.id for r in scr.model.rows][:2] == ["RAW", "SD"]
    scr._act_blue()
    assert [r.id for r in scr.model.rows] == ["FHD", "HD", "UHD", "SD", "RAW"] and scr.model.dirty


def _index():
    return {"categories": {"1": {"name": "PL| OGÓLNE", "count": 2}, "2": {"name": "FR| FRANCE", "count": 3},
                           "4": {"name": "UK| MUSIC", "count": 1}},
            "channels": [{"cat": "1", "sid": 1, "key": "tvn", "name": "TVN", "cc": "PL", "kept": True},
                         {"cat": "2", "sid": 3, "key": "frtraceurban", "name": "Trace Urban", "cc": "FR"},
                         {"cat": "2", "sid": 5, "key": "frtf1", "name": "TF1", "cc": "FR"},
                         {"cat": "2", "sid": 4, "key": "frtraceurban", "name": "Trace Urban SD", "cc": "FR"},
                         {"cat": "4", "sid": 8, "key": "ukmtvhits", "name": "MTV Hits", "cc": "UK"}]}


def test_foreign_rows_and_result(gui):
    from PLMaker import ui_lists
    fr = model.Foreign(countries=["DE"], categories=["4"])
    rows = ui_lists.foreign_rows(fr, _index(), _opts())
    ids = [r.id for r in rows]
    assert ids[:2] == ["cc:FR", "cc:UK"]                            # najwiecej kanalow najpierw
    assert "cc:DE" in ids and "cc:PL" not in ids
    de = rows[ids.index("cc:DE")]
    assert de.on and de.gray and "brak u dostawcy" in de.tags
    assert rows[0].label == "Francja (FR)" and rows[0].count == 3
    assert "cat:2" in ids and "cat:4" in ids and "cat:1" not in ids   # kategorie polskie pominiete
    assert rows[ids.index("cat:4")].on
    res = ui_lists.ChecklistResult(rows=rows)
    rows[0].on = True
    ui_lists.apply_foreign_result(fr, res)
    assert fr.countries == ["FR", "DE"] and fr.categories == ["4"]
    picks = ui_lists.foreign_picker_channels(_index())
    assert [p.key for p in picks] == ["frtraceurban", "frtf1", "ukmtvhits"]
    assert picks[0].category.startswith("FR")


def test_foreign_screen_search_pick_and_save(gui, monkeypatch):
    from PLMaker import ui_lists
    settings.init_config()
    monkeypatch.setattr(ui_lists, "load_index", _index)
    session = gui.session
    ui_lists.open_foreign(session)
    scr = session.top()
    assert scr.mode == "foreign" and scr["key_yellow"].getText() == "Zaznacz wszystkie"
    scr._act_text()                    # TEXT - szukaj (bez polskich znakow)
    session.answer("francja")
    assert [r.id for r in scr.model.visible()] == ["cc:FR"]
    scr._act_ok()
    scr._act_menu()
    session.choose("Pojedyncze kanały")
    picker = session.top()
    assert isinstance(picker, ui_lists.PLMakerChannelPicker)
    picker.model.set_query("mtv")
    picker.model.toggle(0)
    picker.close(picker.model.result())
    scr._act_green()
    session.answer(False)
    sel = selection_mod.load()
    assert sel.foreign.countries == ["FR"] and sel.foreign.keys == ["ukmtvhits"]
    assert _val("foreign_enabled") is True                          # wybor wlacza bukiet sam


def test_channel_info_uses_quality_order():
    from PLMaker import ui_lists
    variants = [{"sid": 1, "q": "RAW", "cat": "1"}, {"sid": 2, "q": "HD", "cat": "1"},
                {"sid": 3, "q": "FHD", "cat": "1"}]
    v, why = ui_lists.choose_variant(variants, cleaner.quality_pref(_opts()))
    assert v["sid"] == 3 and "kolejności jakości" in why
    v, _w = ui_lists.choose_variant(variants, cleaner.quality_pref(_opts(quality_order="RAW")))
    assert v["sid"] == 1
    v, _w = ui_lists.choose_variant(variants, "hd_first")
    assert v["sid"] == 2
