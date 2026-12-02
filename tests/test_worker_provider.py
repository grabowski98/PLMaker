# -*- coding: utf-8 -*-
# Testy aktualizacji 1.1 na prawdziwych modulach (UX_SPEC 1.1: 6.3, 6.4, 7; testy T15-T19, T27 czesc workera).
# Dane: prawdziwe nazwy z tests/data/provider_names_2026-11-30.tsv podane przez atrape panelu Xtream
# (host example.invalid, uzytkownik testuser/testpass). Bez sieci: XMLTV z tests/data/epg_coverage_*.xml.
# tests/data/refs_1_0_tsv.json wygenerowano kodem PLMaker 1.0.1 na tych samych danych (uklad tematyczny,
# domyslne 1.0) - to "fixture z 1.0" dla T16.
from __future__ import annotations

import json
import os
import re
import threading
import time

import pytest

from conftest import (FakeHttp, TEST_BASE, TEST_PASS, TEST_USER, data_path, tsv_categories,
                      tsv_category_id, tsv_routes)

from PLMaker import compat, log
from PLMaker.model import Channel, Options, SourceConfig

worker = pytest.importorskip("PLMaker.worker")
bouquet = pytest.importorskip("PLMaker.bouquet")
cleaner = pytest.importorskip("PLMaker.cleaner")
epg = pytest.importorskip("PLMaker.epg")
settings = pytest.importorskip("PLMaker.settings")
selection = pytest.importorskip("PLMaker.selection")
scheduler = pytest.importorskip("PLMaker.scheduler")

INDEX = "/etc/enigma2/plmaker/channels_index.json"
OGOLNE = "PL| OGÓLNOTEMATYCZNE HD/RAW"
EPG_ROUTES = [(r"iptv-epg\.org", "epg_coverage_iptvepg.xml"), (r"epgshare01", "epg_coverage_epgshare01.xml")]
THEMES = ("ulubione", "ogolne", "informacyjne", "filmy_seriale", "sport", "dokumentalne", "dzieci", "muzyka",
          "regionalne", "swiateczne", "radio", "inne", "ppv", "dorosli")


# ------------------------------------------------------------------ fixture'y

@pytest.fixture
def root(e2root, monkeypatch, secrets):
    monkeypatch.setattr(compat, "IS_ENIGMA", False, raising=False)
    monkeypatch.setattr(compat, "SYNC_THREADS", True, raising=False)
    os.makedirs(compat.path("/etc/enigma2/plmaker"), exist_ok=True)
    return e2root


@pytest.fixture
def http(root, monkeypatch):
    h = FakeHttp(routes=EPG_ROUTES + tsv_routes())
    monkeypatch.setattr(worker.provider, "HttpClient", lambda options, cancel=None: h)
    return h


def _opts(**kw):
    o = Options.defaults()
    o.epg_enabled = False
    o.picons_enabled = False
    o.bouquet_prefix_on = False              # 1.1.2: domyslny przedrostek "IPTV" - testy sprawdzaja same nazwy
    for k, v in kw.items():
        setattr(o, k, v)
    return o


def _source():
    return SourceConfig(link=TEST_BASE, username=TEST_USER, password=TEST_PASS)


def _run(opts, apply=True, mode="manual"):
    req = worker.UpdateRequest(mode=mode, options=opts, source=_source(), apply=apply)
    res, staged = worker.run_pipeline(req, lambda p: None, threading.Event())
    assert res.ok, res.error
    return res, staged


def _live_refs(res):
    out = {}
    for p in res.plans:
        if p.kind != "live":
            continue
        for e in p.entries:
            if isinstance(e, Channel) and e.ref is not None:
                out[e.stream_id] = e.ref.base()
    return out


def _etc_files():
    d = compat.path("/etc/enigma2")
    return sorted(f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)))


def _read(rel):
    with open(compat.path(rel), encoding="utf-8") as f:
        return f.read()


def _all_files_under(path):
    out = []
    for dp, _dn, fn in os.walk(path):
        out += [os.path.join(dp, f) for f in fn]
    return out


# ------------------------------------------------------------------ uklad dostawcy end-to-end

def test_provider_layout_end_to_end(http):
    res, _ = _run(_opts())
    files = _etc_files()
    live = [f for f in files if f.startswith("userbouquet.plmaker_live_")]
    assert live and all(re.match(r"userbouquet\.plmaker_live_c[0-9a-z_]+\.tv$", f) for f in live), live
    assert len(live) == len([p for p in res.plans if p.kind == "live"])
    assert len(live) == 18                                  # 1.1.2 "w kazdym bukiecie": zaden bukiet nie znika
    assert "KANAŁY TVN PLAYER UHD" in [p.title for p in res.plans]    # 1.1.2: nie znika (dawniej "tylko raz")
    sel = selection.load()                                  # worker zapisal wstepne zaznaczenie
    assert sum(1 for it in sel.live.items if it.on) == 18
    assert sorted(it.provider_name for it in sel.live.items if not it.on) == ["PL| MAX PPV", "PL| WALKI PPV"]
    idx = _read("/etc/enigma2/bouquets.tv")
    assert "userbouquet.favourites.tv" in idx                # cudzy bukiet zostaje
    first = bouquet.bouquet_filename([p for p in res.plans if p.kind == "live"][0])
    assert first in idx
    titles = [p.title for p in res.plans if p.kind == "live"]
    assert titles[0] == "OGÓLNOTEMATYCZNE HD/RAW"
    state = settings.load_state()
    cats = state.get("live_source_categories")
    assert isinstance(cats, list) and tsv_category_id(OGOLNE) in [str(c) for c in cats]
    assert tsv_category_id("PL| MAX PPV") not in [str(c) for c in cats]


def test_provider_layout_follows_selection_order_and_names(http):
    _run(_opts())
    sel = selection.load()
    sport = [it for it in sel.live.items if it.provider_name == "PL| SPORTOWE HD/RAW"][0]
    sport.name = "Moje sportowe"
    sel.live.items.remove(sport)
    sel.live.items.insert(0, sport)
    sel.live.custom_order = True
    for it in sel.live.items:
        if it.provider_name == "PL| INFORMACYJNE HD/RAW":
            it.on = False
    selection.save(sel)
    res, _ = _run(_opts())
    titles = [p.title for p in res.plans if p.kind == "live"]
    assert titles[0] == "Moje sportowe" and titles[1] == "OGÓLNOTEMATYCZNE HD/RAW"
    assert "INFORMACYJNE HD/RAW" not in titles
    assert selection.load().live.custom_order is True        # aktualizacja nie kasuje wlasnej kolejnosci


# ------------------------------------------------------------------ T15-T17

def test_t15_same_ref_in_thematic_and_provider_layout(http):
    res_t, _ = _run(_opts(bouquet_layout="thematic"), apply=False)
    res_p, _ = _run(_opts(bouquet_layout="provider"), apply=False)
    t, p = _live_refs(res_t), _live_refs(res_p)
    common = set(t) & set(p)
    assert len(common) > 200
    for sid in common:
        assert t[sid] == p[sid], sid
    tvn = [e for pl in res_p.plans for e in pl.entries if isinstance(e, Channel) and e.name == "PL TVN HD"][0]
    assert tvn.ref.base() == bouquet.make_ref(tvn, 5002, "example.invalid").base()


def test_t16_migrated_10_thematic_keeps_10_refs(http, fake_enigma):
    with open(data_path("refs_1_0_tsv.json"), encoding="utf-8") as f:
        fixture = json.load(f)
    # instalacja 1.0 z domyslnymi ustawieniami: tylko sources.json i state.json
    settings.save_source(_source())
    settings.save_state({"last_run": 1764477060})
    settings.init_config()
    opts = settings.get_options()
    assert opts.bouquet_layout == "thematic"
    opts.epg_enabled = False
    opts.picons_enabled = False
    res, _ = _run(opts)
    # dane wzorcowe 1.0 mialy tylko wybrane miasta TVP3; teraz domyslnie wszystkie - pozostale miasta pomijamy
    extra_regional = {e.ref.base() for p in res.plans if p.key == "regionalne" for e in p.entries
                      if isinstance(e, Channel) and e.ref is not None}
    got = set(_live_refs(res).values()) - (extra_regional - set(fixture["refs"].values()))
    want = set(fixture["refs"].values())
    # 1.2 (§14.5): temat z wzorcowej listy (order_pl.json) - kilka powtorzen z dwoch tematow trafia do jednego
    # i zostaje jedna wersja; zaden kanal nie dostaje nowego refu
    assert got <= want, sorted(got - want)[:5]
    assert len(want - got) <= 5, sorted(want - got)[:5]
    assert {p.key for p in res.plans if p.kind == "live"} == set(fixture["bouquets"])
    for key in fixture["bouquets"]:
        assert "userbouquet.plmaker_live_%s.tv" % key in _etc_files(), key     # te same pliki co w 1.0
    titles = [p.title for p in res.plans if p.kind == "live"]
    assert not any(t.startswith("PLMaker") for t in titles)                    # D2: bez przedrostka


def test_t17_layout_change_thematic_to_provider(http):
    _run(_opts(bouquet_layout="thematic"))
    before = _etc_files()
    themed = [f for f in before if f.startswith("userbouquet.plmaker_live_")]
    assert "userbouquet.plmaker_live_ogolne.tv" in themed
    res, _ = _run(_opts(bouquet_layout="provider"))
    after = _etc_files()
    for f in themed:
        if f != "userbouquet.plmaker_live_ulubione.tv":
            assert f not in after, f
    live = [f for f in after if f.startswith("userbouquet.plmaker_live_")]
    assert live and all(re.match(r"userbouquet\.plmaker_live_c[0-9a-z_]+\.tv$", f) for f in live), live
    # kopia sprzed zmiany ukladu
    assert res.backup_dir
    backup_files = {os.path.basename(p) for p in _all_files_under(res.backup_dir)}
    assert "userbouquet.plmaker_live_ogolne.tv" in backup_files
    # bouquets.tv: bez duplikatow, bez martwych wpisow, cudzy bukiet zostaje
    lines = [ln for ln in _read("/etc/enigma2/bouquets.tv").splitlines() if ln.startswith("#SERVICE")]
    assert len(lines) == len(set(lines))
    for ln in lines:
        m = re.search(r'FROM BOUQUET "([^"]+)"', ln)
        assert m and m.group(1) in after, ln
    assert any("userbouquet.favourites.tv" in ln for ln in lines)


# ------------------------------------------------------------------ T18: channels_index.json

def test_t18_channels_index_without_secrets(http):
    log.register_secret(TEST_USER)
    _run(_opts(), apply=False)                              # indeks powstaje tez w trybie podgladu
    p = compat.path(INDEX)
    assert os.path.isfile(p)
    with open(p, "rb") as f:
        raw = f.read()
    for bad in (b"http", b"username", b"password", TEST_USER.encode(), TEST_PASS.encode()):
        assert bad not in raw, bad
    data = json.loads(raw.decode("utf-8"))
    assert data["version"] == 1 and int(data["built"]) > 0
    assert set(data["categories"]) == {cid for cid, _n in tsv_categories()}     # takze niezaznaczone
    assert data["categories"][tsv_category_id(OGOLNE)]["name"] == OGOLNE
    tvn = [c for c in data["channels"] if c["raw"] == "PL TVN HD" and c["cat"] == tsv_category_id(OGOLNE)]
    assert tvn and tvn[0]["kept"] is True
    assert settings.load_channels_index() == data
    if os.name == "posix":
        assert os.stat(p).st_mode & 0o777 == 0o644


# ------------------------------------------------------------------ T19: harmonogram EPG

class _Timers(object):
    def __init__(self):
        self.all = []

    def new(self, cb):
        t = compat.FakeTimer(cb)
        self.all.append(t)
        return t

    def fire_active(self):
        for t in [t for t in self.all if t.isActive()]:
            t.fire()


def _local(h, m, day_offset=0):
    d = time.localtime(time.time() + 86400 * day_offset)
    return int(time.mktime((d.tm_year, d.tm_mon, d.tm_mday, h, m, 0, 0, 0, -1)))


def test_t19_daily_epg_timer(root, monkeypatch):
    opts = _opts(epg_enabled=True, epg_schedule="daily", epg_time=[5, 0], auto_update=False)
    calls = []
    timers = _Timers()
    monkeypatch.setattr(compat, "new_timer", timers.new)
    monkeypatch.setattr(epg, "trigger_import", lambda *a, **k: calls.append(1) or True)
    monkeypatch.setattr(settings, "get_options", lambda: opts)
    clock = {"now": _local(3, 0, 1)}
    monkeypatch.setattr(scheduler.time, "time", lambda: clock["now"])
    s = scheduler.AutoUpdateScheduler()
    monkeypatch.setattr(s, "_options", lambda: opts, raising=False)
    s.start()
    assert any(t.isActive() for t in timers.all)            # drugi timer (program TV) uzbrojony
    timers.fire_active()                                    # 03:00 - za wczesnie
    assert calls == []
    clock["now"] = _local(5, 0, 1) + 5
    timers.fire_active()
    assert calls == [1]                                     # o 05:00 epg.trigger_import()
    assert any(t.isActive() for t in timers.all)            # i kolejny termin nazajutrz
    s.stop()


def test_t19_no_epg_timer_for_other_modes(root, monkeypatch):
    for mode in ("after_update", "epgimport"):
        opts = _opts(epg_enabled=True, epg_schedule=mode, epg_time=[5, 0], auto_update=False)
        calls = []
        timers = _Timers()
        monkeypatch.setattr(compat, "new_timer", timers.new)
        monkeypatch.setattr(epg, "trigger_import", lambda *a, **k: calls.append(1) or True)
        monkeypatch.setattr(settings, "get_options", lambda: opts)
        clock = {"now": _local(5, 0, 1) + 5}
        monkeypatch.setattr(scheduler.time, "time", lambda: clock["now"])
        s = scheduler.AutoUpdateScheduler()
        monkeypatch.setattr(s, "_options", lambda: opts, raising=False)
        s.start()
        timers.fire_active()
        assert calls == [], mode
        s.stop()


@pytest.mark.parametrize("mode,expected", [("after_update", 1), ("daily", 0), ("epgimport", 0)])
def test_epg_import_after_update_only_in_after_update_mode(root, monkeypatch, mode, expected):
    calls = []
    monkeypatch.setattr(epg, "trigger_import", lambda *a, **k: calls.append(1) or True)
    monkeypatch.setattr(epg, "has_enabled_sources", lambda: True)
    monkeypatch.setattr(bouquet, "reload_enigma", lambda *a, **k: True)
    opts = _opts(epg_enabled=True, epg_schedule=mode)
    bridge = worker.GuiBridge("manual", opts, True, None, None, use_timer=False)
    from PLMaker.model import BouquetPlan, BuildResult
    res = BuildResult(ok=True, changed=True, plans=[BouquetPlan(key="c1", title="X", kind="live")],
                      files_written=["userbouquet.plmaker_live_c1.tv"])
    bridge.done(res)
    assert len(calls) == expected


# ------------------------------------------------------------------ T27: reczne EPG

def _epg_map():
    """{ref_base: [id XMLTV]} ze wszystkich plikow kanalow PLMaker w /etc/epgimport."""
    out = {}
    d = compat.path(compat.EPGIMPORT_DIR)
    for f in os.listdir(d):
        if not f.startswith("plmaker") or not f.endswith(".channels.xml"):
            continue
        with open(os.path.join(d, f), encoding="utf-8") as fh:
            for xid, ref in re.findall(r'<channel id="([^"]+)">([^<]+)</channel>', fh.read()):
                base = ref.split(":http")[0].rstrip(":")
                out.setdefault(base, []).append(xid)
    return out


def _ref_of(res, raw_name, cat=OGOLNE):
    for p in res.plans:
        for e in p.entries:
            if isinstance(e, Channel) and e.name == raw_name and e.group == cat:
                return e.ref.base()
    raise AssertionError(raw_name)


def _write_overrides(data):
    p = compat.path(settings.OVERRIDES_PATH)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f)


def test_t27_manual_epg_wins_and_survives_update(http, monkeypatch):
    monkeypatch.setattr(epg, "enable_in_epgimport", lambda *a, **k: True)
    tvn, tvp1 = cleaner.channel_key("TVN"), cleaner.channel_key("TVP 1")
    _write_overrides({"live:" + tvn: {"epg_id": "TVN24.pl"}, "live:" + tvp1: {"epg_id": ""}})
    opts = _opts(epg_enabled=True, epg_main=True, epg_backup=True)
    for _round in range(2):                                  # przetrwa kolejna aktualizacje
        res, _ = _run(opts)
        m = _epg_map()
        assert m.get(_ref_of(res, "PL TVN HD")) and set(m[_ref_of(res, "PL TVN HD")]) == {"TVN24.pl"}
        tvp1_refs = [e.ref.base() for p in res.plans for e in p.entries
                     if isinstance(e, Channel) and cleaner.channel_key(e) == tvp1]
        assert tvp1_refs and not any(r in m for r in tvp1_refs)          # swiadomie bez programu
        assert m.get(_ref_of(res, "PL TVN 7 HD"))                        # automat dziala dalej
    state = settings.load_state()
    cov = state.get("epg_coverage")
    assert isinstance(cov, dict) and cov["total"] > 0 and 0 < cov["matched"] <= cov["total"]
    assert set(cov.get("by_source", {})) <= {"iptvepg", "epgshare01", "openepg1", "openepg2", "epgovh", "provider"}
    assert len(cov.get("missing", [])) <= 200


def test_t27_epg_candidates_from_last_update(http, monkeypatch):
    assert epg.list_candidates("TVN 24") == []                # przed pierwsza aktualizacja: brak indeksu
    monkeypatch.setattr(epg, "enable_in_epgimport", lambda *a, **k: True)
    _run(_opts(epg_enabled=True, epg_main=True, epg_backup=True))
    cands = epg.list_candidates("TVN 24")
    assert cands and len(cands) <= 200
    xid, display, source, score = cands[0]
    assert xid == "TVN24.pl" and source == "iptvepg" and "TVN" in display.upper()
    scores = [c[3] for c in cands]
    assert scores == sorted(scores, reverse=True)
    assert len(epg.list_candidates("TVN", limit=3)) <= 3
    assert not any(TEST_PASS in repr(c) for c in cands)


# ------------------------------------------------------------------ zmiana serwera dostawcy

def _stale_bouquet(cid, title):
    name = "userbouquet.plmaker_live_%s.tv" % bouquet.live_category_key(cid)
    with open(compat.path("/etc/enigma2/" + name), "w", encoding="utf-8") as f:
        f.write("#NAME %s\n" % title)
    idx = compat.path("/etc/enigma2/bouquets.tv")
    with open(idx, "a", encoding="utf-8") as f:
        f.write('#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "%s" ORDER BY bouquet\n' % name)
    return name


def test_selection_from_other_server_is_dropped_with_its_bouquets(http):
    """Wybor uzgodniony z innym serwerem (np. zapisany po zmianie linku przez trwajaca aktualizacje):
    nastepna aktualizacja zaczyna wybor od nowa, a bukiety starych kategorii znikaja."""
    _run(_opts())
    sel = selection.load()
    assert sel.live.provider == settings.provider_fingerprint(TEST_BASE)
    sel.live.provider = "0123456789ab"                  # inny serwer
    for it in sel.live.items:
        it.provider_name = "STARY " + it.provider_name  # te same ID, inne kategorie
    stale = []
    for i, title in enumerate(("IPTV FILMY I SERIALE", "IPTV DZIECI", "IPTV SPORT")):
        cid = "990%d" % i
        sel.live.items.append(selection.SelItem(id=cid, provider_name=title, on=True, missing_since=int(time.time())))
        sel.live.known.append(cid)
        stale.append(_stale_bouquet(cid, title))
    selection.save(sel)
    _run(_opts())
    sel = selection.load()
    assert not any(it.missing_since for it in sel.live.items)
    assert not any(it.provider_name.startswith(("STARY", "IPTV")) for it in sel.live.items)
    assert sum(1 for it in sel.live.items if it.on) == 18          # jak pierwsze pobranie
    files = _etc_files()
    idx = _read("/etc/enigma2/bouquets.tv")
    for name in stale:
        assert name not in files and name not in idx


def test_legacy_mixed_selection_is_cleaned_with_bouquets(http):
    """selection.json sprzed 2.1.7 (bez skrotu serwera), juz pomieszany: zaznaczone kategorie starego
    serwera, ktore zniknely naraz, i ich bukiety znikaja przy pierwszej aktualizacji."""
    _run(_opts())
    sel = selection.load()
    sel.live.provider = ""
    on = sum(1 for it in sel.live.items if it.on)
    stale = []
    for i in range(on):                                 # tyle samo starych co nowych zaznaczonych (9 + 9 z dekodera)
        cid = "980%d" % i
        sel.live.items.append(selection.SelItem(id=cid, provider_name="IPTV STARA %d" % i, on=True,
                                                missing_since=int(time.time()) - 86400))
        sel.live.known.append(cid)
        stale.append(_stale_bouquet(cid, "IPTV STARA %d" % i))
    selection.save(sel)
    _run(_opts())
    sel = selection.load()
    assert not any(it.missing_since for it in sel.live.items)
    assert sum(1 for it in sel.live.items if it.on) == on
    assert sel.live.provider == settings.provider_fingerprint(TEST_BASE)
    files = _etc_files()
    for name in stale:
        assert name not in files


def test_update_started_before_link_change_does_not_save_old_selection(http):
    """Aktualizacja ze starym linkiem konczy sie po zapisaniu linku do innego serwera: nie nadpisuje
    wyczyszczonego wyboru."""
    settings.save_source(SourceConfig(link="http://inny.example.invalid:8080", username=TEST_USER,
                                      password=TEST_PASS))
    assert not os.path.exists(compat.path(selection.SELECTION_PATH))
    _run(_opts())                                       # req.source = stary serwer (TEST_BASE)
    assert not os.path.exists(compat.path(selection.SELECTION_PATH))
