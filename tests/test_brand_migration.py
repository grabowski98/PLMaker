# -*- coding: utf-8 -*-
# Migracja instalacji 1.0.x wydanej pod stara nazwa (PolIPTV) do PLMaker 1.1 (migrate_brand):
# katalog danych, config.plugins.poliptv.*, bukiety userbouquet.poliptv_*, pliki EPGImport i epgimport.conf.
# Licencja: GPL-2.0-or-later
from __future__ import annotations

import json
import os
import pickle
import shutil

import pytest

from conftest import TEST_BASE, TEST_PASS, TEST_USER

from PLMaker import compat
from PLMaker.model import SourceConfig

settings = pytest.importorskip("PLMaker.settings")
selection = pytest.importorskip("PLMaker.selection")
migrate_brand = pytest.importorskip("PLMaker.migrate_brand")
epg = pytest.importorskip("PLMaker.epg")
bouquet = pytest.importorskip("PLMaker.bouquet")

LINK = "%s/get.php?username=%s&password=%s&type=m3u_plus" % (TEST_BASE, TEST_USER, TEST_PASS)
FOREIGN = '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.favourites.tv" ORDER BY bouquet'
OGOLNE = ("#NAME PolIPTV Ogolne\n"
          "#SERVICE 5002:0:1:2711:2B0F:1:504C0000:0:0:0:http%3a//example.invalid%3a8080/stream/10001.ts:TVP 1 HD\n"
          "#DESCRIPTION TVP 1 HD\n"
          "#SERVICE 5002:0:1:2712:2B0F:1:504C0000:0:0:0:http%3a//example.invalid%3a8080/stream/10002.ts:TVN HD\n"
          "#DESCRIPTION TVN HD\n")
SPORT = ("#NAME PolIPTV Sport\n"
         "#SERVICE 5002:0:1:2713:2B0F:1:504C0000:0:0:0:http%3a//example.invalid%3a8080/stream/10003.ts:Polsat Sport\n"
         "#DESCRIPTION Polsat Sport\n")
SOURCES_XML = ('<?xml version="1.0" encoding="utf-8"?>\n<sources>\n <sourcecat sourcecatname="PolIPTV">\n'
               '  <source type="gen_xmltv" nocheck="1" offset="+0000" '
               'channels="/etc/epgimport/poliptv.iptvepg.channels.xml">\n'
               '   <description>PolIPTV - Polska (iptv-epg.org)</description>\n'
               '   <url>https://iptv-epg.org/files/epg-pl.xml.gz</url>\n  </source>\n </sourcecat>\n</sources>\n')
CHANNELS_XML = ('<?xml version="1.0" encoding="utf-8"?>\n<channels>\n'
                ' <channel id="TVP1.pl">1:0:1:2711:2B0F:1:504C0000:0:0:0:http%3a//poliptv</channel> <!-- TVP 1 HD -->\n'
                '</channels>\n')


def _w(p, text, mode=0o644):
    p = compat.path(p)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.chmod(p, mode)
    return p


def _r(p):
    with open(compat.path(p), encoding="utf-8") as f:
        return f.read()


def _rb(p):
    with open(compat.path(p), "rb") as f:
        return f.read()


def _ex(p):
    return os.path.exists(compat.path(p))


def _install_10x(cfg, values, epg_in_etc=True):
    """Uklad dysku i ustawien jak na dekoderze z PolIPTV 1.0.x."""
    lines = ["config.misc.firstrun=false"]
    lines += ["config.plugins.poliptv.%s=%s" % kv for kv in sorted(values.items())]
    lines.append("config.usage.setup_level=expert")
    _w("/etc/enigma2/settings", "\n".join(lines) + "\n")
    # katalog danych 1.0 (zapis przez settings trafia do nowego katalogu - przenosimy go pod stara nazwe)
    settings.save_source(SourceConfig(link=LINK, name="example.invalid"))
    settings.save_state({"last_run": 1764477060, "files": ["userbouquet.poliptv_live_ogolne.tv",
                                                           "userbouquet.poliptv_live_sport.tv"]})
    shutil.move(compat.path("/etc/enigma2/plmaker"), compat.path("/etc/enigma2/poliptv"))
    _w("/etc/enigma2/poliptv/cache/xmltv_index.pickle", "cache", 0o600)
    bk = "/etc/enigma2/poliptv/backup/20261101-120000"
    _w(bk + "/enigma2/bouquets.tv", "#NAME User - bouquets (TV)\n" + FOREIGN + "\n"
       '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.poliptv_live_ogolne.tv" ORDER BY bouquet\n', 0o600)
    _w(bk + "/enigma2/userbouquet.poliptv_live_ogolne.tv", OGOLNE, 0o600)
    _w(bk + "/epgimport/poliptv.sources.xml", SOURCES_XML, 0o600)
    # bukiety 1.0 w /etc/enigma2 (uzytkownik przestawil Sport nad cudzy bukiet)
    _w("/etc/enigma2/userbouquet.poliptv_live_ogolne.tv", OGOLNE, 0o600)
    _w("/etc/enigma2/userbouquet.poliptv_live_sport.tv", SPORT, 0o600)
    _w("/etc/enigma2/bouquets.tv",
       "#NAME User - bouquets (TV)\n"
       '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.poliptv_live_sport.tv" ORDER BY bouquet\n'
       + FOREIGN + "\n"
       '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.poliptv_live_ogolne.tv" ORDER BY bouquet\n')
    epg_dir = "/etc/epgimport" if epg_in_etc else migrate_brand.LEGACY_PREINST_EPG
    _w(epg_dir + "/poliptv.sources.xml", SOURCES_XML)
    _w(epg_dir + "/poliptv.iptvepg.channels.xml", CHANNELS_XML)
    conf = compat.path(epg.EPGIMPORT_CONF)
    with open(conf, "wb") as fh:
        pickle.dump({"sources": ["Inne zrodlo", "PolIPTV - Polska (iptv-epg.org)"]}, fh, 2)


@pytest.fixture
def e2(fake_enigma, e2root, secrets):
    return fake_enigma


def _conf_sources():
    with open(compat.path(epg.EPGIMPORT_CONF), "rb") as fh:
        return pickle.load(fh)["sources"]


def test_migration_from_10x_layout(e2):
    _install_10x(e2.config_module, {"bouquet_prefix": "PolIPTV", "show_quality_suffix": "true",
                                    "regional_mode": "selected", "regional_list": "Rzeszow,Krakow", "user_agent": "Test/1.0"})
    settings.init_config()

    # dane: kopia (stary katalog zostaje), bez cache; stary cache (odpowiedzi dostawcy) usuniety
    assert _ex("/etc/enigma2/poliptv/sources.json") and not _ex("/etc/enigma2/poliptv/cache")
    assert "cache" in json.loads(_r("/etc/enigma2/plmaker/" + migrate_brand.MARKER_NAME))["steps"]
    assert settings.load_source().link == LINK
    assert not _ex("/etc/enigma2/plmaker/cache/xmltv_index.pickle")
    if os.name == "posix":
        assert os.stat(compat.path("/etc/enigma2/plmaker/sources.json")).st_mode & 0o777 == 0o600
        assert os.stat(compat.path("/etc/enigma2/plmaker")).st_mode & 0o777 == 0o700

    # ustawienia: wartosci z config.plugins.poliptv.*, potem migracja 1.0 -> 1.1 na nich
    opts = settings.get_options()
    assert opts.user_agent == "Test/1.0"
    assert opts.bouquet_layout == "thematic" and opts.bouquet_prefix == "IPTV" and opts.show_quality_suffix is True
    assert sorted(selection.load().regional) == ["krakow", "rzeszow"]
    assert int(settings.section().config_version.value) == 2
    assert e2.configfile.saves >= 1
    migr = _r("/etc/enigma2/plmaker/migration_1_0.txt")
    assert "config.plugins.plmaker.regional_list=Rzeszow,Krakow" in migr
    # wiersze z pliku z oryginalnym przedrostkiem (do wklejenia przy powrocie do 1.0)
    assert "config.plugins.poliptv.regional_list=Rzeszow,Krakow" in migr

    # bukiety: nowe nazwy, ta sama tresc (te same ID uslug), kolejnosc i cudze wpisy bez zmian
    etc = sorted(os.listdir(compat.path("/etc/enigma2")))
    assert not [f for f in etc if f.startswith("userbouquet.poliptv_")]
    assert _r("/etc/enigma2/userbouquet.plmaker_live_ogolne.tv") == OGOLNE
    assert _r("/etc/enigma2/userbouquet.plmaker_live_sport.tv") == SPORT
    idx = _r("/etc/enigma2/bouquets.tv").splitlines()
    assert idx == ["#NAME User - bouquets (TV)",
                   '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.plmaker_live_sport.tv" ORDER BY bouquet',
                   FOREIGN,
                   '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.plmaker_live_ogolne.tv" ORDER BY bouquet']
    assert e2.db.reload_bouquets_calls == 1
    mig_root = compat.path("/etc/enigma2/plmaker/" + migrate_brand.MIGRATION_BACKUP_SUBDIR)
    (stamp,) = os.listdir(mig_root)
    assert "poliptv_live_sport" in _r(os.path.join(mig_root, stamp, "bouquets.tv"))
    assert json.loads(_r("/etc/enigma2/plmaker/state.json"))["files"] == [
        "userbouquet.plmaker_live_ogolne.tv", "userbouquet.plmaker_live_sport.tv"]

    # program TV: pliki plmaker.*, opisy i sciezki zmienione, zaznaczenie w epgimport.conf przeniesione
    assert not migrate_brand.legacy_epg_files()
    src = _r("/etc/epgimport/plmaker.sources.xml")
    assert "<description>PLMaker - Polska (iptv-epg.org)</description>" in src
    assert 'channels="/etc/epgimport/plmaker.iptvepg.channels.xml"' in src and 'sourcecatname="PLMaker"' in src
    ch = _r("/etc/epgimport/plmaker.iptvepg.channels.xml")
    assert "1:0:1:2711:2B0F:1:504C0000:0:0:0:http%3a//plmaker" in ch
    assert _conf_sources() == ["Inne zrodlo", "PLMaker - Polska (iptv-epg.org)"]
    assert epg.has_enabled_sources() and not epg.sources_deselected()

    # kopie zapasowe 1.x: nazwy plikow jak w 1.1, wiec "Przywroc" je widzi
    bk = "/etc/enigma2/plmaker/backup/20261101-120000"
    assert _ex(bk + "/enigma2/userbouquet.plmaker_live_ogolne.tv")
    assert "userbouquet.plmaker_live_ogolne.tv" in _r(bk + "/enigma2/bouquets.tv")
    assert "PLMaker - Polska" in _r(bk + "/epgimport/plmaker.sources.xml")
    assert [p for p, _ts, _n in bouquet.list_backups()]

    # drugie uruchomienie: nic sie nie zmienia (takze znacznik migracji - bez zapisu na flash)
    before = {n: _rb("/etc/enigma2/" + n) for n in os.listdir(compat.path("/etc/enigma2"))
              if os.path.isfile(compat.path("/etc/enigma2/" + n))}
    marker = _rb("/etc/enigma2/plmaker/" + migrate_brand.MARKER_NAME)
    settings.init_config()
    assert _rb("/etc/enigma2/plmaker/" + migrate_brand.MARKER_NAME) == marker
    after = {n: _rb("/etc/enigma2/" + n) for n in os.listdir(compat.path("/etc/enigma2"))
             if os.path.isfile(compat.path("/etc/enigma2/" + n))}
    assert before == after
    assert e2.db.reload_bouquets_calls == 1


def test_epg_from_preinst_copy_when_old_prerm_removed_files(e2):
    _install_10x(e2.config_module, {}, epg_in_etc=False)
    settings.init_config()
    assert _ex("/etc/epgimport/plmaker.sources.xml") and _ex("/etc/epgimport/plmaker.iptvepg.channels.xml")
    assert _conf_sources() == ["Inne zrodlo", "PLMaker - Polska (iptv-epg.org)"]
    assert _r("/etc/enigma2/plmaker/selection.json")


def test_selection_kept_without_epg_files(e2):
    """prerm 1.0 usunal pliki, a kopii z preinst nie ma: zaznaczenie przechodzi na nowa nazwe, wiec pierwsza
    aktualizacja zapisze pliki plmaker.* i EPGImport ich nie pominie."""
    _install_10x(e2.config_module, {}, epg_in_etc=False)
    shutil.rmtree(compat.path(migrate_brand.LEGACY_PREINST_EPG))
    settings.init_config()
    assert _conf_sources() == ["Inne zrodlo", "PLMaker - Polska (iptv-epg.org)"]
    assert not epg.sources_deselected()
    # opkg usuwa zastepowany pakiet (prerm "remove") przed preinst nowego: pliki z najnowszej kopii zapasowej
    src = _r("/etc/epgimport/plmaker.sources.xml")
    assert "<description>PLMaker - Polska (iptv-epg.org)</description>" in src
    assert "epg" in json.loads(_r("/etc/enigma2/plmaker/" + migrate_brand.MARKER_NAME))["steps"]


def test_preinst_copy_removed_after_success(e2):
    _install_10x(e2.config_module, {}, epg_in_etc=False)
    settings.init_config()
    assert _ex("/etc/epgimport/plmaker.sources.xml")
    assert not _ex(migrate_brand.LEGACY_PREINST_EPG)          # sources.xml moze zawierac link dostawcy


def test_existing_new_bouquet_is_not_overwritten(e2):
    """Nowy plik juz jest (np. zapisal go harmonogram 1.0 zyjacy w pamieci po wymianie pakietu): nowy zostaje,
    stary trafia do kopii i znika, wpis w bouquets.tv wskazuje nowy plik - bez podwojnych bukietow."""
    _install_10x(e2.config_module, {})
    _w("/etc/enigma2/userbouquet.plmaker_live_sport.tv", "#NAME nowszy\n", 0o600)
    settings.init_config()
    assert _r("/etc/enigma2/userbouquet.plmaker_live_sport.tv") == "#NAME nowszy\n"
    assert not _ex("/etc/enigma2/userbouquet.poliptv_live_sport.tv")
    mig_root = compat.path("/etc/enigma2/plmaker/" + migrate_brand.MIGRATION_BACKUP_SUBDIR)
    (stamp,) = os.listdir(mig_root)
    assert _r(os.path.join(mig_root, stamp, "userbouquet.poliptv_live_sport.tv")) == SPORT
    idx = _r("/etc/enigma2/bouquets.tv")
    assert "poliptv" not in idx
    assert idx.count('"userbouquet.plmaker_live_sport.tv"') == 1 and '"userbouquet.plmaker_live_ogolne.tv"' in idx


def test_duplicate_entries_in_index_are_dropped(e2):
    _install_10x(e2.config_module, {})
    _w("/etc/enigma2/userbouquet.plmaker_live_sport.tv", SPORT, 0o600)
    p = compat.path("/etc/enigma2/bouquets.tv")
    with open(p, "ab") as fh:
        fh.write(b'#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.plmaker_live_sport.tv" ORDER BY bouquet\n')
    settings.init_config()
    idx = _r("/etc/enigma2/bouquets.tv")
    assert "poliptv" not in idx and idx.count("plmaker_live_sport") == 1 and FOREIGN in idx


def test_index_rewrite_keeps_foreign_bytes_and_bom(e2):
    _install_10x(e2.config_module, {})
    raw = (b"\xef\xbb\xbf#NAME Bukiety \xb3\xf3d\xbf (latin-2)\r\n"
           b'#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.poliptv_live_sport.tv" ORDER BY bouquet\r\n'
           + FOREIGN.encode() + b"\r\n")
    with open(compat.path("/etc/enigma2/bouquets.tv"), "wb") as fh:
        fh.write(raw)
    settings.init_config()
    assert _rb("/etc/enigma2/bouquets.tv") == raw.replace(b"poliptv_live_sport", b"plmaker_live_sport")


def test_legacy_runtime_is_stopped(e2, monkeypatch):
    import sys
    import types
    calls = []
    sch = types.ModuleType(migrate_brand.LEGACY_MODULE + ".scheduler")
    sch.get_scheduler = lambda: types.SimpleNamespace(stop=lambda: calls.append("stop"))
    wrk = types.ModuleType(migrate_brand.LEGACY_MODULE + ".worker")
    wrk.get_worker = lambda: types.SimpleNamespace(shutdown=lambda: calls.append("shutdown"))
    monkeypatch.setitem(sys.modules, sch.__name__, sch)
    monkeypatch.setitem(sys.modules, wrk.__name__, wrk)
    _install_10x(e2.config_module, {})
    res = migrate_brand.run()
    assert calls == ["stop", "shutdown"] and res["legacy_stopped"] is True


def test_10_0_without_favourites_bouquet_gets_no_favourites(e2):
    """1.0.0 nie budowal Ulubionych przy pustej liscie (brak klucza favourites_default) - po migracji tez nie."""
    _install_10x(e2.config_module, {})
    settings.init_config()
    assert selection.load().favourites.on is False


def test_10_1_with_favourites_bouquet_keeps_favourites(e2):
    _install_10x(e2.config_module, {})
    _w("/etc/enigma2/userbouquet.poliptv_live_ulubione.tv", "#NAME PolIPTV Ulubione\n", 0o600)
    settings.init_config()
    fav = selection.load().favourites
    assert fav.on is True and fav.keys


def test_fresh_install_without_legacy_does_nothing(e2):
    settings.init_config()
    assert not _ex("/etc/enigma2/plmaker/" + migrate_brand.MARKER_NAME)
    assert not _ex("/etc/enigma2/poliptv")
    assert e2.db.reload_bouquets_calls == 0
