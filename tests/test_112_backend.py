# -*- coding: utf-8 -*-
# Testy backendu PLMaker 1.1.2 (UX_SPEC §13a, §14, §15): nazwy bukietow, dup_scope, rozbicie odrzuconych,
# przedrostek, kolejnosc wg ukladu, TVP3 (miasta dynamiczne i lokalne w Ogolnych), EPG w tle, auto-aktualizacja
# przy ogladaniu, dodatkowe zrodla EPG, usuwanie wszystkich bukietow (kopia, przywracanie).
from __future__ import annotations

import copy
import os
import sys
import time
import types

import pytest

from conftest import tsv_categories, tsv_live_channels

from PLMaker import bouquet, cleaner, compat, epg, model, scheduler, settings, worker
from PLMaker.model import BuildResult, Channel, Options

selection_mod = pytest.importorskip("PLMaker.selection")

ALL_CITIES = [k for k, _l in model.REGIONAL_CITIES]


# ------------------------------------------------------------------ pomocnicze

def _opts(**kw):
    o = Options.defaults()
    for k, v in kw.items():
        setattr(o, k, v)
    return o


def _selection(regional=None, off=()):
    sel = selection_mod.default_selection()
    cats = tsv_categories()
    sel.live.items = [model.SelItem(id=cid, provider_name=name,
                                    on=(not cleaner.is_ppv_category(name) and name not in off))
                      for cid, name in cats]
    sel.live.known = [cid for cid, _n in cats]
    sel.regional = list(ALL_CITIES if regional is None else regional)
    return sel


@pytest.fixture(scope="module")
def raw_channels():
    return tsv_live_channels()


def _run(raw, options, sel=None):
    return cleaner.process_live(copy.deepcopy(raw), tsv_categories(), options, sel or _selection(), {})


def _chs(plan):
    return [e for e in plan.entries if isinstance(e, Channel)]


# ------------------------------------------------------------------ 1. nazwy bukietow

@pytest.mark.parametrize("raw,expected", [
    ("OGÓLNOTEMATYCZNE /", "OGÓLNOTEMATYCZNE"), ("PL| OGÓLNOTEMATYCZNE /", "OGÓLNOTEMATYCZNE"),
    ("/ SPORT |", "SPORT"), ("PL: - FILMY :", "FILMY"), ("PL| NA ŚWIĄTECZNIE 24/7 HD/RAW", "NA ŚWIĄTECZNIE 24/7 HD/RAW"),
])
def test_title_orphan_separators(raw, expected):
    assert cleaner.clean_bouquet_title(raw) == expected
    assert cleaner.strip_orphan_separators("A / B -") == "A / B"


# ------------------------------------------------------------------ 2. dup_scope

@pytest.fixture
def e2(fake_enigma, e2root, secrets):
    cfg = fake_enigma.config_module

    def install(values=None):
        with open(compat.path("/etc/enigma2/settings"), "w", encoding="utf-8", newline="\n") as f:
            for key, val in sorted((values or {}).items()):
                cfg.stored_values["config.plugins.plmaker.%s" % key] = val
                f.write("config.plugins.plmaker.%s=%s\n" % (key, val))
        selection_mod.save(selection_mod.default_selection())     # instalacja 1.1.x (juz po migracji 1.0)
        settings.save_state({"last_run": 1})

    return types.SimpleNamespace(install=install, cfg=cfg)


def _val(key):
    return getattr(settings.section(), key).value


def test_dup_scope_defaults_and_label():
    assert Options().dup_scope == "each"
    assert dict(settings.CHOICES["dup_scope"])["once"] == \
        "tylko raz – w pierwszym bukiecie (kanał może zniknąć z innych)"


def test_migration_provider_once_becomes_each_once(e2):
    e2.install({"config_version": "2", "dup_scope": "once", "bouquet_prefix": "Moje", "auto_update": "false"})
    settings.init_config()
    assert _val("dup_scope") == "each"
    assert _val("bouquet_prefix") == "Moje" and _val("bouquet_prefix_on") is True   # wlasny przedrostek zostaje
    assert settings.load_state().get(settings.MIGRATION_112_KEY)
    settings.section().dup_scope.value = "once"              # uzytkownik wybiera ponownie "tylko raz"
    settings.migrate_112()
    assert _val("dup_scope") == "once"                       # migracja tylko raz


def test_migration_thematic_keeps_value(e2):
    e2.install({"config_version": "2", "bouquet_layout": "thematic"})
    settings.init_config()
    assert _val("dup_scope") == "once"                       # dotychczasowa (niezapisana) domyslna
    assert _val("auto_update") is True and _val("epg_schedule") == "daily"   # niezapisane = nowe domyslne
    assert _val("bouquet_prefix") == "IPTV"


def test_fresh_install_only_marks(e2):
    settings.init_config()
    assert _val("dup_scope") == "each" and settings.load_state().get(settings.MIGRATION_112_KEY)


# ------------------------------------------------------------------ 3. rozbicie odrzuconych

@pytest.mark.parametrize("layout,scope", [("provider", "once"), ("provider", "each"), ("thematic", "each")])
def test_excluded_reasons_sum(raw_channels, layout, scope):
    sel = _selection(regional=["rzeszow"], off=("PL| FILMOWE HD/RAW",))
    plans, stats, _idx = _run(raw_channels, _opts(bouquet_layout=layout, dup_scope=scope), sel)
    ex = stats["excluded_reasons"]
    assert set(ex) == set(cleaner.EXCLUDED_REASON_KEYS) == set(cleaner.EXCLUDED_REASON_LABELS)
    kept = stats["live_kept"] if layout == "provider" else sum(1 for _ in _idx if _.get("kept"))
    assert sum(ex.values()) + kept == stats["live_total"] == len(raw_channels)
    assert ex["category_unchecked"] > 0 and ex["tvp3_city_unselected"] > 0 and ex["header"] > 0
    if scope == "once":
        assert ex["dup_other_bouquet"] > 0
    else:
        assert ex["dup_other_bouquet"] == 0 and ex["worse_version"] > 0


def test_worker_copies_excluded_reasons():
    res = BuildResult(ok=True, excluded_reasons={"adult": 3})
    assert worker._light(res).excluded_reasons == {"adult": 3}
    assert worker._int_dict({"a": "2", "b": True, "c": "x"}) == {"a": 2}


# ------------------------------------------------------------------ 4. przedrostek

def test_prefix_toggle(raw_channels):
    on, _s, _i = _run(raw_channels, _opts())
    assert all(p.title.startswith("IPTV ") for p in on if p.key != "ulubione")
    off, _s, _i = _run(raw_channels, _opts(bouquet_prefix_on=False))
    assert not any(p.title.startswith("IPTV ") for p in off)
    assert cleaner.bouquet_prefix(_opts(bouquet_prefix=" Moje ")) == "Moje"
    assert cleaner.bouquet_prefix(_opts(bouquet_prefix_on=False)) == ""


def test_prefix_rows_in_pages():
    rows = [r[0] for r in settings.PAGES["S10a"]]
    assert rows.index("bouquet_prefix_on") + 1 == rows.index("bouquet_prefix")
    cond = dict((r[0], r[3]) for r in settings.PAGES["S10a"])["bouquet_prefix"]
    assert settings.row_visible(cond, {"bouquet_prefix_on": True}.get)
    assert not settings.row_visible(cond, {"bouquet_prefix_on": False}.get)
    assert settings.label("bouquet_prefix_on") and settings.description("bouquet_prefix_on")
    assert "bouquet_prefix_on" in settings.RESET_KEYS["S10a"]


# ------------------------------------------------------------------ 5. kolejnosc wg ukladu

def test_effective_sort():
    assert Options().sort_live == "auto"
    assert cleaner.effective_sort(_opts()) == "provider"
    assert cleaner.effective_sort(_opts(bouquet_layout="thematic")) == "canonical"
    assert cleaner.effective_sort(_opts(bouquet_layout="thematic", sort_live="alpha")) == "alpha"
    assert "auto" in dict(settings.CHOICES["sort_live"])
    assert os.path.isfile(os.path.join(os.path.dirname(cleaner.__file__), "data", "order_pl.json"))


def test_popularity_rank():
    r = cleaner.popularity_rank
    assert r("TVP 1") < r("TVP 2") < r("TVN") < r("Polsat") < r("TVP 3") < r("TVN 24")   # kolejnosc Bzyk83
    assert r("Play+ Canal+ Extra 3 Ultra") == r("Canal+ Extra 3")
    assert r("Nieznany kanal XYZ") == cleaner._ORDER_BIG


def test_thematic_general_starts_with_lcn(raw_channels):
    plans, _s, _i = _run(raw_channels, _opts(bouquet_layout="thematic", bouquet_prefix_on=False))
    general = [p for p in plans if p.key == "ogolne"][0]
    keys = [c.alias_key or c.norm_key for c in _chs(general)][:4]
    assert keys == ["tvp1", "tvp2", "tvn", "polsat"]                 # kolejnosc Bzyk83


# ------------------------------------------------------------------ 6. TVP3

def test_tvp3_cities_generic():
    names = ["PL TVP3 RZESZOW RAW", "TVP 3 Łódź HD", "PL| TVP3 Nowy Sącz FHD", "PL TVP 3", "TVN", "TVP3 LUBLIN"]
    assert cleaner.tvp3_cities(names) == [("lublin", "Lublin"), ("lodz", "Łódź"), ("rzeszow", "Rzeszów"),
                                          ("nowysacz", "Nowy Sącz")]
    chans = [Channel(name=n) for n in names]
    assert cleaner.tvp3_cities(chans) == cleaner.tvp3_cities(names)


def test_dynamic_city_selected_only_with_all():
    assert cleaner._city_selected("nowysacz", set(ALL_CITIES))
    assert not cleaner._city_selected("nowysacz", {"rzeszow"})
    assert cleaner._local_cities(None, set(ALL_CITIES)) == []
    assert cleaner._local_cities(None, {"rzeszow", "lublin"}) == ["lublin", "rzeszow"]
    assert cleaner._local_cities({"regional_local": ["Rzeszów"]}, set(ALL_CITIES)) == ["rzeszow"]


@pytest.mark.parametrize("layout", ["provider", "thematic"])
def test_local_city_after_tvp3(raw_channels, layout):
    plans, stats, _i = _run(raw_channels, _opts(bouquet_layout=layout), _selection(regional=["rzeszow"]))
    assert stats["regional_local"] == 1
    for p in plans:
        chs = _chs(p)
        nat = [i for i, c in enumerate(chs) if cleaner.regional_city_key(c.name) == ""]
        if nat:
            assert cleaner.regional_city_key(chs[nat[0] + 1].name) == "rzeszow"
            break
    else:
        raise AssertionError("brak TVP 3")
    # domyslnie (wszystkie miasta) nic nie trafia do bukietu ogolnego
    _p, stats_all, _i = _run(raw_channels, _opts(bouquet_layout=layout))
    assert stats_all["regional_local"] == 0


# ------------------------------------------------------------------ 7-8. harmonogram

class _Timers(object):
    def __init__(self):
        self.all = []

    def new(self, cb):
        t = compat.FakeTimer(cb)
        self.all.append(t)
        return t


def test_epg_due_after_boot_pure():
    o = _opts()
    assert scheduler.epg_import_due_after_boot(100000, o, 0)
    assert not scheduler.epg_import_due_after_boot(100000, o, 100000 - 3600)
    assert not scheduler.epg_import_due_after_boot(100000, _opts(epg_schedule="epgimport"), 0)
    assert not scheduler.epg_import_due_after_boot(100000, _opts(epg_enabled=False), 0)


def test_boot_epg_import_when_stale(e2root, monkeypatch):
    opts = _opts(auto_update=False)
    timers = _Timers()
    calls = []
    monkeypatch.setattr(compat, "new_timer", timers.new)
    monkeypatch.setattr(epg, "trigger_import", lambda: calls.append(1) or True)
    monkeypatch.setattr(epg, "has_enabled_sources", lambda: True)
    clock = {"now": 2000000000}
    monkeypatch.setattr(scheduler.time, "time", lambda: clock["now"])
    s = scheduler.AutoUpdateScheduler()
    monkeypatch.setattr(s, "_options", lambda: opts, raising=False)
    s.start()
    boot = s._boot_timer
    assert boot is not None and boot.isActive()
    boot.fire()                                              # za wczesnie
    assert calls == []
    clock["now"] += 3600
    boot.fire()
    assert calls == [1] and scheduler.epg_last_import() == clock["now"]
    s.stop()
    s2 = scheduler.AutoUpdateScheduler()                     # kolejny start: dane swieze -> bez importu
    monkeypatch.setattr(s2, "_options", lambda: opts, raising=False)
    s2.start()
    clock["now"] += 3600
    s2._boot_timer.fire()
    assert calls == [1]
    s2.stop()


def test_auto_update_postponed_while_watching(e2root, monkeypatch):
    opts = _opts()
    assert opts.auto_update is True and list(opts.auto_time) == [4, 30]
    timers = _Timers()
    monkeypatch.setattr(compat, "new_timer", timers.new)
    monkeypatch.setitem(sys.modules, "Screens.Standby", types.SimpleNamespace(inStandby=None))
    started = []

    class _W(object):
        def is_running(self):
            return False

        def start(self, req, progress, done):
            started.append(req.mode)

    monkeypatch.setattr(worker, "get_worker", lambda: _W())
    monkeypatch.setattr(settings, "load_source", lambda: model.SourceConfig(link="http://example.invalid/x"))
    clock = {"now": int(time.mktime((2026, 12, 1, 4, 30, 5, 0, 0, -1)))}
    monkeypatch.setattr(scheduler.time, "time", lambda: clock["now"])
    s = scheduler.AutoUpdateScheduler()
    monkeypatch.setattr(s, "_options", lambda: opts, raising=False)
    monkeypatch.setattr(s, "_last_run", lambda: clock["now"] - 60, raising=False)
    s._started = True
    for i in range(3):
        s._next = clock["now"]
        s._on_timer()
        assert started == [] and s._next == clock["now"] + scheduler.WATCH_RETRY_S
        clock["now"] += scheduler.WATCH_RETRY_S
    s._on_timer()                                            # czwarty raz - mimo ogladania
    assert started == ["auto"]
    # w czuwaniu - od razu
    started[:] = []
    s._running = False
    sys.modules["Screens.Standby"].inStandby = object()
    s._next = clock["now"]
    s._on_timer()
    assert started == ["auto"]


# ------------------------------------------------------------------ 9. zrodla EPG

def test_extra_epg_sources_off_by_default_and_ordered():
    o = _opts()
    assert [s.key for s in epg.active_sources(o)] == ["iptvepg", "epgshare01"]
    o.epg_openepg1 = o.epg_openepg2 = True
    o.epg_order = "openepg2,iptvepg"
    keys = [s.key for s in epg.active_sources(o)]
    assert keys == ["openepg2", "iptvepg", "epgshare01", "openepg1"]
    urls = dict((s.key, s.url) for s in epg.EPG_SOURCES)
    assert urls["openepg1"] == "https://www.open-epg.com/files/poland1.xml.gz"
    assert urls["openepg2"] == "https://www.open-epg.com/files/poland2.xml.gz"
    assert [k for _c, k in settings.epg_source_order("openepg2,bad")][:2] == ["openepg2", "iptvepg"]
    assert settings.epg_order_value(["provider", "x", "iptvepg"]) == "provider,iptvepg"
    assert all(settings.label(c) != c for c, _k in settings.EPG_SOURCES)


# ------------------------------------------------------------------ 10. usuwanie wszystkich bukietow

def _w(name, text):
    with open(compat.path("/etc/enigma2/" + name), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _r(name):
    with open(compat.path("/etc/enigma2/" + name), "rb") as f:
        return f.read()


def _line(name):
    return '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "%s" ORDER BY bouquet\n' % name


IPTV = "#SERVICE 4097:0:1:1:0:0:0:0:0:0:http%3a//example.invalid/1:Kanal 1\n"
DVB = "#SERVICE 1:0:19:3B1:B:1:C00000:0:0:0:\n"
MARK = "#SERVICE 1:64:0:0:0:0:0:0:0:0:\n#DESCRIPTION -- naglowek --\n"


@pytest.fixture
def bq_setup(e2root, monkeypatch):
    reloads = []
    monkeypatch.setattr(compat, "reload_bouquets", lambda: reloads.append(1) or True)
    _w("bouquets.tv", "#NAME User - bouquets (TV)\n" + "".join(_line(n) for n in (
        "userbouquet.favourites.tv", "userbouquet.bmx_sport.tv", "userbouquet.mixed.tv",
        "userbouquet.plmaker_live_c1.tv", "userbouquet.markers.tv")))
    _w("bouquets.radio", "#NAME User - bouquets (Radio)\n" + _line("userbouquet.radio_iptv.radio"))
    _w("userbouquet.favourites.tv", "#NAME Favourites (TV)\n" + DVB)
    _w("userbouquet.bmx_sport.tv", "#NAME BMX Sport\n" + MARK + IPTV + IPTV)
    _w("userbouquet.mixed.tv", "#NAME Mieszany\n" + IPTV + DVB)
    _w("userbouquet.plmaker_live_c1.tv", "#NAME IPTV Ogólne\n" + IPTV.replace("4097", "5002"))
    _w("userbouquet.markers.tv", "#NAME Same naglowki\n" + MARK)
    _w("userbouquet.radio_iptv.radio", "#NAME Radio IPTV\n" + IPTV)
    _w("lamedb", "eDVB services /4/\nend\n")
    return reloads


def test_list_all_bouquets(bq_setup):
    iptv = bouquet.list_all_bouquets(include_dvb=False)
    assert [b.file for b in iptv] == ["userbouquet.bmx_sport.tv", "userbouquet.plmaker_live_c1.tv",
                                      "userbouquet.radio_iptv.radio"]
    bmx = iptv[0]
    assert bmx.name == "BMX Sport" and bmx.channels == 2 == bmx.count and bmx.is_iptv_only and not bmx.is_plmaker
    assert iptv[1].is_plmaker and iptv[2].index == "bouquets.radio"
    every = bouquet.list_all_bouquets(include_dvb=True)
    assert len(every) == 6
    mixed = [b for b in every if b.file == "userbouquet.mixed.tv"][0]
    assert not mixed.is_iptv_only and mixed.has_dvb and mixed.channels == 2


def test_delete_and_restore_byte_for_byte(bq_setup):
    before = dict((n, _r(n)) for n in os.listdir(compat.path("/etc/enigma2"))
                  if os.path.isfile(compat.path("/etc/enigma2/" + n)))
    files = [b.file for b in bouquet.list_all_bouquets(include_dvb=False)]
    bdir = bouquet.delete_bouquets(files, "wszystkie")
    assert bq_setup == [1]                                   # reloadBouquets, bez restartu GUI
    assert os.path.basename(bdir).endswith("-wszystkie")
    assert os.path.dirname(bdir) == compat.path("/etc/enigma2/plmaker/backup")
    for f in files:
        assert not os.path.exists(compat.path("/etc/enigma2/" + f))
    idx = _r("bouquets.tv").decode("utf-8")
    assert "bmx_sport" not in idx and "plmaker_live_c1" not in idx and "userbouquet.mixed.tv" in idx
    assert "radio_iptv" not in _r("bouquets.radio").decode("utf-8")
    assert _r("lamedb") == before["lamedb"]
    assert any(p == bdir for p, _ts, _n in bouquet.list_backups())
    assert bouquet._is_protected(bdir)
    res = bouquet.restore_backup(bdir)
    assert res.ok, res.error
    after = dict((n, _r(n)) for n in before)
    assert after == before


@pytest.mark.parametrize("bad", ["../etc/passwd", "/tmp/userbouquet.x.tv", "userbouquet..tv", "lamedb",
                                 "bouquets.tv", "sub/userbouquet.x.tv"])
def test_delete_rejects_bad_paths(bq_setup, bad):
    before = _r("bouquets.tv")
    with pytest.raises(ValueError):
        bouquet.delete_bouquets(["userbouquet.bmx_sport.tv", bad], "wszystkie")
    assert _r("bouquets.tv") == before and os.path.exists(compat.path("/etc/enigma2/userbouquet.bmx_sport.tv"))
    assert bq_setup == []


def test_delete_accepts_absolute_etc_path(bq_setup):
    bouquet.delete_bouquets(["/etc/enigma2/userbouquet.bmx_sport.tv"], "wszystkie")
    assert not os.path.exists(compat.path("/etc/enigma2/userbouquet.bmx_sport.tv"))


def test_first_run_key_constant():
    assert settings.FIRST_RUN_BOUQUETS_KEY == "first_run_bouquets_asked"
