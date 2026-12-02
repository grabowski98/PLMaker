# -*- coding: utf-8 -*-
# Testy migracji 1.0.x -> 1.1 (UX_SPEC 6.1, 7; testy T1-T4) oraz eksportu/importu konfiguracji (11.4, T28).
#
# Instalacja 1.0 jest symulowana tak jak na dekoderze: wartosci zapisane w /etc/enigma2/settings trafiaja
# do elementow config.plugins.plmaker.* przy ich definiowaniu (atrapa Components.config z conftest,
# stored_values), a w /etc/enigma2/plmaker sa sources.json i state.json z 1.0. Migracja ma ruszyc
# sama w settings.init_config().
from __future__ import annotations

from PLMaker import model as _m  # noqa: E402
import json
import os

import pytest

from conftest import TEST_BASE, TEST_PASS, TEST_USER

from PLMaker import compat
from PLMaker.model import Options, SourceConfig

settings = pytest.importorskip("PLMaker.settings")
selection = pytest.importorskip("PLMaker.selection")

ALL_CITIES = ["bialystok", "bydgoszcz", "gdansk", "gorzowwielkopolski", "katowice", "kielce", "krakow",
              "lublin", "lodz", "olsztyn", "opole", "poznan", "rzeszow", "szczecin", "warszawa", "wroclaw"]
LEGACY = ("live_enabled", "ppv_mode", "regional_mode", "regional_list", "favourites", "favourites_default",
          "radio_enabled", "holiday_enabled", "vod_only_pl", "series_only_pl", "vod_categories",
          "series_categories", "epg_run_after_update")
LINK = "%s/get.php?username=%s&password=%s&type=m3u_plus" % (TEST_BASE, TEST_USER, TEST_PASS)


@pytest.fixture
def e2(fake_enigma, e2root, secrets):
    """Srodowisko z atrapa configu; install_10(values) przygotowuje instalacje 1.0."""
    cfg = fake_enigma.config_module

    def install_10(values=None, files=True):
        values = dict(values or {})
        lines = ["config.misc.firstrun=false"]
        for key, val in sorted(values.items()):
            full = "config.plugins.plmaker.%s" % key
            cfg.stored_values[full] = val
            lines.append("%s=%s" % (full, val))
        lines.append("config.usage.setup_level=expert")
        with open(compat.path("/etc/enigma2/settings"), "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        if files:
            settings.save_source(SourceConfig(link=LINK, name="example.invalid"))
            settings.save_state({"last_run": 1764477060, "last_update": 1764477060})
        return lines

    return type("E2", (), {"install_10": staticmethod(install_10), "fake": fake_enigma, "cfg": cfg})


def _sect():
    s = settings.section()
    assert s is not None
    return s


def _val(key):
    el = getattr(_sect(), key, None)
    assert el is not None, "brak config.plugins.plmaker.%s" % key
    return el.value


def _theme(sel, key):
    for it in sel.thematic.items:
        if it.id == key:
            return it.on
    raise AssertionError("brak tematu %r w selection.thematic" % key)


def _migrated(e2, values=None, files=True):
    e2.install_10(values, files=files)
    settings.init_config()
    return selection.load()


# ------------------------------------------------------------------ nowa instalacja

def _install_sh_first_run(state):
    """Jak install.sh z linkiem: settings bez wierszy plmaker, sources.json i state.json (cli link --first-run)."""
    with open(compat.path("/etc/enigma2/settings"), "w", encoding="utf-8", newline="\n") as f:
        f.write("config.misc.firstrun=false\n")
    settings.save_source(SourceConfig(link=LINK, name="example.invalid"))
    settings.save_state(state)


def test_install_sh_link_first_run_is_fresh_install(e2):
    _install_sh_first_run({"first_run_autoupdate": True})
    settings.init_config()
    assert _val("bouquet_layout") == "provider"
    assert _val("epg_schedule") == "daily"
    assert _val("dup_scope") == "each"
    assert _val("quality_order") == settings.section().quality_order.default
    assert selection.load().favourites.on is False
    assert not os.path.exists(compat.path(settings.MIGRATION_BACKUP_PATH))
    assert settings.load_state().get("first_run_autoupdate") is True


def test_state_after_update_without_lines_is_still_upgrade(e2):
    _install_sh_first_run({"last_run": 1})
    settings.init_config()
    assert _val("bouquet_layout") == "thematic"
    assert os.path.exists(compat.path(settings.MIGRATION_BACKUP_PATH))


def test_fresh_install_gets_new_defaults(e2):
    settings.init_config()
    assert int(_val("config_version")) == 2
    assert _val("bouquet_layout") == "provider"
    assert _val("bouquet_prefix") == "IPTV" and _val("bouquet_prefix_on") is True     # 1.1.2
    assert _val("show_quality_suffix") is False          # 2.1.1: domyslnie Nie
    assert _val("sort_live") == "auto"
    assert _val("dup_scope") == "each"
    assert _val("new_categories") == "notify"
    assert _val("bouquet_name_clean") is True
    assert _val("name_autoclean") is True
    assert _val("epg_schedule") == "daily"
    assert _val("auto_update") is True
    assert _val("quality_pref") == "order" and _val("quality_order") == "FHD,HD,UHD,SD,RAW"   # 1.2 (§14.6)
    assert not os.path.exists(compat.path("/etc/enigma2/plmaker/migration_1_0.txt"))
    opts = settings.get_options()
    assert opts.bouquet_layout == "provider" and opts.bouquet_prefix == "IPTV"


def test_options_have_no_legacy_fields():
    names = set(Options.field_names())
    for key in LEGACY:
        assert key not in names, key
    for key in ("bouquet_layout", "layout_asked", "dup_scope", "new_categories", "bouquet_name_clean",
                "name_autoclean", "epg_schedule", "epg_time", "config_version"):
        assert key in names, key
    o = Options.defaults()
    assert (o.bouquet_layout, o.dup_scope, o.new_categories, o.epg_schedule) == (
        "provider", "each", "notify", "daily")
    assert o.epg_time == [5, 0] and o.config_version == 2
    assert o.bouquet_prefix == "IPTV" and o.bouquet_prefix_on is True and o.show_quality_suffix is False and o.sort_live == "auto"


# ------------------------------------------------------------------ T1: kazdy klucz z tabeli 7

def test_t1_untouched_10_install_keeps_10_behaviour(e2):
    sel = _migrated(e2, {})                    # 1.0 z samymi domyslnymi (nic w settings poza linkiem)
    assert int(_val("config_version")) == 2
    assert _val("bouquet_layout") == "thematic" and _val("layout_asked") is False
    assert _val("bouquet_prefix") == "IPTV"                 # 1.1.2: "PolIPTV" (przedrostek 1.0) -> domyslny "IPTV"
    assert _val("show_quality_suffix") is False             # jawnie zapisana wartosc 1.0
    assert _val("sort_live") == "canonical"
    assert _val("epg_schedule") == "after_update"
    assert sorted(sel.regional) == sorted(_m.REGIONAL_KEYS)   # domyslnie wszystkie miasta TVP3
    assert sel.favourites.on is True and len(sel.favourites.keys) >= 10   # domyslne ulubione zostaja
    assert _theme(sel, "radio") is True and _theme(sel, "swiateczne") is True
    assert _theme(sel, "ppv") is False
    opts = settings.get_options()
    assert opts.bouquet_layout == "thematic" and opts.show_quality_suffix is False


def test_t1_full_table(e2):
    lines = e2.install_10({
        "bouquet_prefix": "PolIPTV", "show_quality_suffix": "true", "sort_live": "alpha",
        "quality_pref": "uhd_first", "regional_mode": "all", "radio_enabled": "false",
        "holiday_enabled": "false", "ppv_mode": "separate", "adult_mode": "separate",
        "only_pl": "false", "extra_countries": "UK,DE", "vod_enabled": "true", "series_enabled": "true",
        "vod_categories": "5,7", "series_categories": "", "epg_run_after_update": "false",
        "favourites": "", "favourites_default": "false"})
    settings.init_config()
    sel = selection.load()
    assert int(_val("config_version")) == 2
    assert _val("bouquet_layout") == "thematic" and _val("layout_asked") is False
    assert _val("bouquet_prefix") == "IPTV"
    assert _val("show_quality_suffix") is True
    assert _val("sort_live") == "alpha"
    # 1.2 (§14.6): wartosc 1.0/1.1 -> rownowazna kolejnosc jakosci
    assert _val("quality_pref") == "order" and _val("quality_order") == "UHD,FHD,HD,RAW,SD"
    assert _val("adult_mode") == "separate"
    assert _val("only_pl") is False and _val("extra_countries") == "UK,DE"
    assert _val("vod_enabled") is True and _val("series_enabled") is True
    assert _val("epg_schedule") == "epgimport"
    assert sorted(sel.regional) == sorted(ALL_CITIES)
    assert _theme(sel, "radio") is False and _theme(sel, "swiateczne") is False
    assert _theme(sel, "ppv") is True and sel.live.ppv_pending is True
    assert _theme(sel, "dorosli") is True
    assert sorted((it.id, it.on) for it in sel.vod.items) == [("5", True), ("7", True)]
    assert sel.vod.preselect_pending is False
    assert sel.series.preselect_pending is True                 # seriale wl. bez kategorii
    assert sel.favourites.on is False
    # pola legacy wracaja do domyslnych (Enigma usunie je z /etc/enigma2/settings)
    for key in LEGACY:
        el = getattr(_sect(), key, None)
        if el is not None:
            assert el.value == el.default, key
    assert e2.fake.configfile.saves >= 1
    assert os.path.isfile(compat.path("/etc/enigma2/plmaker/selection.json"))
    # kopia ustawien 1.0 (tylko wiersze config.plugins.plmaker.*)
    backup = compat.path("/etc/enigma2/plmaker/migration_1_0.txt")
    with open(backup, encoding="utf-8") as f:
        text = f.read()
    for line in lines:
        if line.startswith("config.plugins.plmaker."):
            assert line in text, line
    assert "config.misc.firstrun" not in text and "config.usage" not in text


def test_t1_live_disabled_and_regional_none(e2):
    sel = _migrated(e2, {"live_enabled": "false", "regional_mode": "none", "ppv_mode": "skip"})
    assert sel.live.items == [] and sel.live.all_off is True
    assert not any(it.on for it in sel.thematic.items)
    assert sel.regional == []
    assert sel.live.ppv_pending is False


def test_t1_vod_enabled_without_categories_preselect(e2):
    sel = _migrated(e2, {"vod_enabled": "true", "vod_categories": ""})
    assert sel.vod.items == [] and sel.vod.preselect_pending is True
    assert sel.series.preselect_pending is False                # seriale wylaczone


def test_t1_migration_runs_once(e2):
    _migrated(e2, {"bouquet_prefix": "Moje"})
    sect = _sect()
    sect.bouquet_layout.value = "provider"                      # uzytkownik przelaczyl uklad (S20)
    settings.migrate()                                          # ponowne wywolanie nic nie psuje
    settings.init_config()
    assert _val("bouquet_layout") == "provider"
    assert _val("bouquet_prefix") == "Moje"


# ------------------------------------------------------------------ T2-T4

@pytest.mark.parametrize("stored,expected", [("PolIPTV", "IPTV"), ("Moje", "Moje")])
def test_t2_prefix(e2, stored, expected):
    _migrated(e2, {"bouquet_prefix": stored})
    assert _val("bouquet_prefix") == expected


def test_t3_regional_list(e2):
    sel = _migrated(e2, {"regional_mode": "selected", "regional_list": "Rzeszow,Lublin,Gorzow"})
    assert sorted(sel.regional) == sorted(["rzeszow", "lublin", "gorzowwielkopolski"])


def test_t3_regional_list_polish_letters(e2):
    sel = _migrated(e2, {"regional_mode": "selected", "regional_list": "Łódź, Wrocław ,Gorzów Wlkp."})
    assert sorted(sel.regional) == ["gorzowwielkopolski", "lodz", "wroclaw"]


def test_t4_favourites_list(e2):
    sel = _migrated(e2, {"favourites": "TVN 24,TVP 1,Polsat", "favourites_default": "true"})
    fav = sel.favourites
    assert fav.on is True and fav.name == "Ulubione"
    assert fav.keys == ["tvn24", "tvp1", "polsat"]


def test_t4_favourites_default(e2):
    from PLMaker import cleaner
    sel = _migrated(e2, {"favourites": "", "favourites_default": "true"})
    fav = sel.favourites
    assert fav.on is True
    assert len(fav.keys) == len(cleaner.DEFAULT_FAVOURITES)
    assert "tvn" in fav.keys and "tvp1" in fav.keys and "polsat" in fav.keys
    assert all(k == k.lower() and " " not in k for k in fav.keys)


def test_t4_favourites_none(e2):
    sel = _migrated(e2, {"favourites": "", "favourites_default": "false"})
    assert sel.favourites.on is False


# ------------------------------------------------------------------ T28: eksport / import

def _write_overrides(data):
    p = compat.path(settings.OVERRIDES_PATH)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f)


def test_t28_export_has_no_secrets(e2, tmp_path):
    settings.init_config()
    settings.save_source(SourceConfig(link=LINK, username=TEST_USER, password=TEST_PASS, name="example.invalid"))
    sel = selection.default_selection()
    sel.regional = ["rzeszow"]
    sel.favourites.on = True
    sel.favourites.keys = ["tvn24"]
    selection.save(sel)
    _write_overrides({"live:tvn": {"epg_id": "TVN.pl"}, "live:tvp1": {"hidden": True}})
    _sect().dup_scope.value = "each"
    out = str(tmp_path / "plmaker-config-test.json")
    settings.export_config(out)
    with open(out, encoding="utf-8") as f:
        text = f.read()
    for secret in (TEST_USER, TEST_PASS, "get.php", "password", "username="):
        assert secret not in text, secret
    data = json.loads(text)                                      # poprawny JSON
    assert "TVN.pl" in text and "tvn24" in text and "rzeszow" in text
    assert data


def test_t28_import_dry_run_then_apply(e2, tmp_path):
    settings.init_config()
    settings.save_source(SourceConfig(link=LINK, name="example.invalid"))
    sel = selection.default_selection()
    sel.regional = ["rzeszow", "lublin"]
    selection.save(sel)
    _write_overrides({"live:tvn": {"name": "TVN Moje"}})
    _sect().dup_scope.value = "each"
    out = str(tmp_path / "plmaker-config-test.json")
    settings.export_config(out)
    exported_sel = selection.load()

    # zmiany na "drugim dekoderze"
    other = selection.default_selection()
    other.regional = ["wroclaw"]
    selection.save(other)
    _write_overrides({})
    _sect().dup_scope.value = "once"

    diff = settings.import_config(out, dry_run=True)
    assert diff                                                  # podglad pokazuje roznice
    assert selection.load().regional == ["wroclaw"]              # dry_run niczego nie zapisuje
    assert settings.load_overrides() == {}
    assert _val("dup_scope") == "once"

    settings.import_config(out, dry_run=False)
    assert selection.load() == exported_sel
    assert settings.load_overrides() == {"live:tvn": {"name": "TVN Moje"}}
    assert _val("dup_scope") == "each"
    assert settings.load_source().link == LINK                   # link na dekoderze bez zmian
