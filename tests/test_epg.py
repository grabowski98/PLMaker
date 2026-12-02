# -*- coding: utf-8 -*-
# Testy epg.py (grupa C). Dane wylacznie syntetyczne: host example.invalid, testuser/testpass.
from __future__ import annotations

import importlib.util
import os
import pickle
import sys
import threading
import types
import xml.etree.ElementTree as ET

import pytest

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if importlib.util.find_spec("PLMaker") is None:
    sys.path.insert(0, _SRC)

compat = pytest.importorskip("PLMaker.compat")
model = pytest.importorskip("PLMaker.model")
pytest.importorskip("PLMaker.log")
epg = pytest.importorskip("PLMaker.epg")

from PLMaker.model import Channel, ServiceRef, SourceInfo  # noqa: E402

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
XMLTV = os.path.join(DATA, "epg_xmltv_sample.xml")
POSIX = os.name == "posix"


@pytest.fixture
def root(tmp_path):
    compat.set_root(str(tmp_path))
    (tmp_path / "etc" / "enigma2").mkdir(parents=True)
    (tmp_path / "etc" / "epgimport").mkdir(parents=True)
    try:
        yield tmp_path
    finally:
        compat.set_root("")


@pytest.fixture
def opts():
    return model.Options.defaults()


def xtream_source():
    return SourceInfo(kind="xtream", base_url="http://example.invalid:8080", host="example.invalid",
                      username="testuser", password="testpass")


def chan(sid, key, name=None, kind="live", **kw):
    ch = Channel(name=name or key, stream_url="http://example.invalid:8080/live/testuser/testpass/%d.ts" % sid,
                 stream_id=sid, source_kind=kind, clean_name=name or key, norm_key=key, **kw)
    ch.ref = ServiceRef(5002, sid, 1, 0x1234, 0x504C0000)
    return ch


class FakeHttp:
    def __init__(self, path):
        self.path = path
        self.calls = 0
        self.lines_read = 0

    def iter_lines(self, url):
        self.calls += 1
        with open(self.path, encoding="utf-8") as fh:
            for line in fh:
                self.lines_read += 1
                yield line.rstrip("\r\n")


class DictCache:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def put(self, key, value):
        self.data[key] = value


class FakeAliases:
    def __init__(self, data):
        self.data = data

    def lookup(self, key):
        d = self.data.get(key)
        return types.SimpleNamespace(**d) if d else None


# ------------------------------------------------------------------ channels.xml / sources.xml


def test_render_channels_xml():
    a = chan(10, "tvn24", "TVN24 -- B&B")
    a.epg_ids["iptvepg"] = "TVN24&Co.pl"
    b = chan(11, "tvp1", "TVP 1")
    b.epg_ids["iptvepg"] = "TVP1.pl"
    c = chan(12, "brak", "Bez EPG")
    text = epg.render_channels_xml([b, a, c, b], "iptvepg")
    assert text.startswith('<?xml version="1.0" encoding="utf-8"?>\n<channels>\n')
    root = ET.fromstring(text.encode("utf-8"))
    items = root.findall("channel")
    assert [i.get("id") for i in items] == ["TVN24&Co.pl", "TVP1.pl"]     # posortowane, bez duplikatow
    assert all(i.text.endswith(":http%3a//plmaker") for i in items)
    assert "&amp;" in text and "testpass" not in text and "testuser" not in text
    assert "TVN24 - B&amp;B" in text
    assert epg.render_channels_xml([b, a, c], "iptvepg") == text


def test_render_channels_xml_skips_vod():
    v = chan(20, "film", kind="vod")
    v.epg_ids["iptvepg"] = "Film.pl"
    root = ET.fromstring(epg.render_channels_xml([v], "iptvepg"))
    assert root.findall("channel") == []


def test_render_sources_xml_default(opts):
    text = epg.render_sources_xml(opts, xtream_source())
    root = ET.fromstring(text.encode("utf-8"))
    srcs = root.findall("./sourcecat/source")
    descs = [s.findtext("description") for s in srcs]
    assert descs == ["PLMaker - Polska (iptv-epg.org)", "PLMaker - Polska zapas (epgshare01)"]
    assert len(set(descs)) == len(descs)
    assert srcs[0].get("channels") == "/etc/epgimport/plmaker.iptvepg.channels.xml"
    assert srcs[0].get("type") == "gen_xmltv" and srcs[0].get("offset") == "+0000"
    assert root.find("sourcecat").get("sourcecatname") == "PLMaker"
    assert "testpass" not in text


def test_render_sources_xml_provider(opts):
    pytest.importorskip("PLMaker.provider")
    opts.epg_provider = True
    text = epg.render_sources_xml(opts, xtream_source())
    root = ET.fromstring(text.encode("utf-8"))
    descs = [s.findtext("description") for s in root.iter("source")]
    assert "PLMaker - dostawca" in descs
    m3u = SourceInfo(kind="m3u_url", m3u_url="http://example.invalid/list.m3u", host="example.invalid")
    descs2 = [s.findtext("description") for s in ET.fromstring(epg.render_sources_xml(opts, m3u)).iter("source")]
    assert "PLMaker - dostawca" not in descs2


def test_write_files_and_modes(root, opts):
    pytest.importorskip("PLMaker.provider")
    a = chan(10, "tvp1", "TVP 1")
    a.epg_ids.update({"iptvepg": "TVP1.pl", "epgshare01": "TVP.1.pl", "provider": "tvp1.pl"})
    d = root / "etc" / "epgimport"
    (d / "plmaker.stare.channels.xml").write_text("<channels/>", encoding="utf-8")
    (d / "obcy.sources.xml").write_text("<sources/>", encoding="utf-8")
    changed = epg.write_files([a], opts, xtream_source())
    names = sorted(os.path.basename(p) for p in changed)
    assert "plmaker.sources.xml" in names and "plmaker.iptvepg.channels.xml" in names
    assert not (d / "plmaker.stare.channels.xml").exists()
    assert (d / "obcy.sources.xml").exists()
    if POSIX:
        assert ((d / "plmaker.sources.xml").stat().st_mode & 0o777) == 0o644
    assert epg.write_files([a], opts, xtream_source()) == []          # idempotentne
    opts.epg_provider = True
    epg.write_files([a], opts, xtream_source())
    assert (d / "plmaker.provider.channels.xml").exists()
    if POSIX:
        assert ((d / "plmaker.sources.xml").stat().st_mode & 0o777) == 0o600
    for p in d.glob("plmaker.*.channels.xml"):
        assert "testpass" not in p.read_text(encoding="utf-8")
    opts.epg_enabled = False
    removed = epg.write_files([a], opts, xtream_source())
    assert removed and not list(d.glob("plmaker.*")) and (d / "obcy.sources.xml").exists()


def test_remove_files(root):
    d = root / "etc" / "epgimport"
    (d / "plmaker.sources.xml").write_text("x", encoding="utf-8")
    (d / "rytec.sources.xml").write_text("x", encoding="utf-8")
    assert [os.path.basename(p) for p in epg.remove_files()] == ["plmaker.sources.xml"]
    assert (d / "rytec.sources.xml").exists()


# ------------------------------------------------------------------ indeks XMLTV


def test_build_xmltv_index_stops_at_programme():
    pytest.importorskip("PLMaker.cleaner")
    http = FakeHttp(XMLTV)
    cache = DictCache()
    idx = epg.build_xmltv_index(epg.EPG_SOURCES[1].url, http, cache)
    assert idx["tvp1"] == "TVP.1.pl"                 # kolizja: preferuj id bez .HD.
    assert idx["tvn24"] == "TVN.24.pl"
    assert idx["polsatsportpremium1"] == "Polsat.Sport.Premium.1.pl"
    assert "poprogramie" not in idx                  # kanal po <programme> nie jest czytany
    with open(XMLTV, encoding="utf-8") as fh:
        total = sum(1 for _ in fh)
    assert http.lines_read < total                   # strumien przerwany wczesnie
    assert cache.data == {"xmltv_index:epgshare01": idx}
    http2 = FakeHttp(XMLTV)
    assert epg.build_xmltv_index(epg.EPG_SOURCES[1].url, http2, cache) == idx
    assert http2.calls == 0                          # cache hit bez zapytania


def test_build_xmltv_index_cache_key_has_no_secrets():
    pytest.importorskip("PLMaker.cleaner")
    cache = DictCache()
    epg.build_xmltv_index("http://example.invalid:8080/xmltv.php?username=testuser&password=testpass",
                          FakeHttp(XMLTV), cache)
    (key,) = cache.data
    assert key.startswith("xmltv_index:") and "testpass" not in key and "testuser" not in key


def test_build_xmltv_index_bad_xml(tmp_path):
    pytest.importorskip("PLMaker.cleaner")
    p = tmp_path / "bad.xml"
    p.write_text("to nie jest xml <<<", encoding="utf-8")
    with pytest.raises(model.ParseError):
        epg.build_xmltv_index("http://example.invalid/bad.xml", FakeHttp(str(p)), None)


def test_build_xmltv_index_cancel():
    pytest.importorskip("PLMaker.cleaner")
    ev = threading.Event()
    ev.set()
    with pytest.raises(model.CancelledError):
        epg.build_xmltv_index("http://example.invalid/x.xml", FakeHttp(XMLTV), None, cancel=ev)


# ------------------------------------------------------------------ mapowanie


def test_map_channels_priorities(opts):
    aliases = FakeAliases({"tvp1": {"epg_id": "TVP1.pl", "epg_id_epgshare01": "TVP.1.pl"}})
    index = {"tvp1": "TVP.1.zly.pl", "tvn24": "TVN24.pl", "polsatsportpremium1": "PSP1.pl", "polsatsport1": "PS1.pl"}
    tvp = chan(1, "tvp1", "TVP 1")
    tvn = chan(2, "tvn24", "TVN24", epg_id="prov.tvn24")
    fuzzy = chan(3, "polsatsportpremum1", "Polsat Sport Premum 1")
    ps2 = chan(4, "polsatsport2", "Polsat Sport 2", epg_id="prov.ps2")
    ppv = chan(5, "tvn24", "TVN24 PPV", is_ppv=True)
    noev = chan(6, "tvn24", "NO EVENT", is_no_event=True)
    vod = chan(7, "tvn24", "Film", kind="vod")
    noref = chan(8, "tvn24", "Bez refa")
    noref.ref = None
    chans = [tvp, tvn, fuzzy, ps2, ppv, noev, vod, noref]
    counts = epg.map_channels(chans, aliases, opts, {"iptvepg": index, "provider": {}})
    assert tvp.epg_ids["iptvepg"] == "TVP1.pl"                 # alias > indeks
    assert tvn.epg_ids["iptvepg"] == "TVN24.pl"                # indeks
    assert fuzzy.epg_ids["iptvepg"] == "PSP1.pl"               # fuzzy
    assert "iptvepg" not in ps2.epg_ids                        # polsatsport2 != polsatsport1
    for ch in (ppv, noev, vod, noref):
        assert ch.epg_ids == {}
    # dostawca tylko jako uzupelnienie: TVN24 ma juz EPG z glownego zrodla, Polsat Sport 2 nie
    assert "provider" not in tvn.epg_ids
    assert ps2.epg_ids == {"provider": "prov.ps2"}
    assert counts == {"iptvepg": 3, "provider": 1}


def test_map_channels_with_real_aliases(opts):
    cleaner = pytest.importorskip("PLMaker.cleaner")
    aliases = cleaner.load_aliases()
    ch = chan(1, "tvp1", "TVP 1")
    epg.map_channels([ch], aliases, opts, {"iptvepg": {}, "epgshare01": {}})
    assert ch.epg_ids == {"iptvepg": "TVP1.pl", "epgshare01": "TVP.1.pl"}


def test_map_channels_backup_only_fills_gaps(opts):
    main = {"tvp1": "TVP1.pl"}
    backup = {"tvp1": "TVP.1.pl", "tvn24": "TVN.24.pl"}
    tvp, tvn = chan(1, "tvp1", "TVP 1"), chan(2, "tvn24", "TVN24")
    epg.map_channels([tvp, tvn], None, opts, {"epgshare01": backup, "iptvepg": main})
    assert tvp.epg_ids == {"iptvepg": "TVP1.pl"}          # zapas nie nadpisuje glownego
    assert tvn.epg_ids == {"epgshare01": "TVN.24.pl"}     # ...tylko uzupelnia braki


def test_map_channels_no_fuzzy(opts):
    opts.epg_fuzzy = False
    ch = chan(3, "polsatsportpremum1")
    epg.map_channels([ch], None, opts, {"epgshare01": {"polsatsportpremium1": "PSP1.pl"}})
    assert ch.epg_ids == {}


# ------------------------------------------------------------------ epgimport.conf


def _conf(root):
    return root / "etc" / "enigma2" / "epgimport.conf"


def test_enable_in_epgimport(root):
    p = _conf(root)
    with open(p, "wb") as fh:
        pickle.dump({"sources": ["Polska - Podstawowy", "PLMaker - stare zrodlo"], "inne": 1}, fh, 4)
    descs = ["PLMaker - Polska (iptv-epg.org)", "PLMaker - Polska zapas (epgshare01)"]
    assert epg.enable_in_epgimport(descs) is True
    with open(p, "rb") as fh:
        raw = fh.read()
    assert raw[:2] == b"\x80\x02"                       # protokol 2
    conf = pickle.loads(raw)
    assert conf["sources"] == ["Polska - Podstawowy"] + descs
    assert conf["inne"] == 1
    assert epg.enable_in_epgimport(descs + descs[:1]) is True
    with open(p, "rb") as fh:
        assert pickle.load(fh)["sources"] == ["Polska - Podstawowy"] + descs
    epg.enable_in_epgimport([])
    with open(p, "rb") as fh:
        assert pickle.load(fh)["sources"] == ["Polska - Podstawowy"]


def test_enable_in_epgimport_creates_file(root):
    assert epg.enable_in_epgimport(["PLMaker - dostawca"]) is True
    with open(_conf(root), "rb") as fh:
        assert pickle.load(fh) == {"sources": ["PLMaker - dostawca"]}


def test_enable_in_epgimport_rejects_objects(root):
    with open(_conf(root), "wb") as fh:
        pickle.dump({"sources": [threading.Event]}, fh, 2)       # odwolanie do klasy -> odrzucone
    assert epg.enable_in_epgimport(["PLMaker - dostawca"]) is True
    with open(_conf(root), "rb") as fh:
        assert pickle.load(fh) == {"sources": ["PLMaker - dostawca"]}
    assert (root / "etc" / "enigma2" / "epgimport.conf.plmaker-bad").exists()


# ------------------------------------------------------------------ trigger_import


def test_trigger_import_without_session(monkeypatch):
    monkeypatch.setattr(compat, "get_session", lambda: None)
    assert epg.trigger_import() is False


def _install_fake_epgimport(monkeypatch, plug, cfg=None):
    pkg = types.ModuleType("Plugins")
    ext = types.ModuleType("Plugins.Extensions")
    epgpkg = types.ModuleType("Plugins.Extensions.EPGImport")
    if cfg is None:
        cfg = types.ModuleType("Plugins.Extensions.EPGImport.EPGConfig")
        cfg.channelCache = {"x": 1}
    epgpkg.EPGConfig = cfg
    epgpkg.plugin = plug
    pkg.Extensions = ext
    ext.EPGImport = epgpkg
    for name, mod in (("Plugins", pkg), ("Plugins.Extensions", ext), ("Plugins.Extensions.EPGImport", epgpkg),
                      ("Plugins.Extensions.EPGImport.EPGConfig", cfg), ("Plugins.Extensions.EPGImport.plugin", plug)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(compat, "get_session", lambda: "SESJA")
    return cfg


def test_trigger_import_global_timer_without_forsession(monkeypatch):
    """EPGImport 1.1 na dekoderze: klasa AutoStartTimer BEZ forSession, instancja globalna autoStartTimer."""
    calls = []

    class Timer:                         # brak forSession - wywolanie forSession dawalo AttributeError
        def __init__(self, session):
            calls.append(("init", session))

        def runImport(self):
            calls.append("run")

    plug = types.ModuleType("Plugins.Extensions.EPGImport.plugin")
    plug.AutoStartTimer = Timer
    plug.autoStartTimer = Timer.__new__(Timer)
    plug.epgimport = types.SimpleNamespace(isImportRunning=lambda: False)
    cfg = _install_fake_epgimport(monkeypatch, plug)
    assert epg.trigger_import() is True
    assert calls == ["run"] and cfg.channelCache == {}       # bez tworzenia drugiego timera


def test_trigger_import_direct_start_without_timer(monkeypatch):
    """Brak instancji timera i forSession: zrodla z EPGConfig + plugin.startImport() (jak runImport)."""
    calls = []
    plug = types.ModuleType("Plugins.Extensions.EPGImport.plugin")
    plug.AutoStartTimer = type("AutoStartTimer", (), {})
    plug.autoStartTimer = None
    plug._session = None
    plug.CONFIG_PATH = "/etc/epgimport"
    plug.epgimport = types.SimpleNamespace(isImportRunning=lambda: False, sources=None)
    plug.startImport = lambda: calls.append(("start", list(plug.epgimport.sources)))
    cfg = types.ModuleType("Plugins.Extensions.EPGImport.EPGConfig")
    cfg.channelCache = {"x": 1}
    cfg.loadUserSettings = lambda: {"sources": ["PLMaker - Polska (iptv-epg.org)"]}

    def enum_sources(path, filter=None):
        calls.append(("enum", path, tuple(filter)))
        yield "A"
        yield "B"

    cfg.enumSources = enum_sources
    _install_fake_epgimport(monkeypatch, plug, cfg)
    assert epg.trigger_import() is True
    assert calls == [("enum", "/etc/epgimport", ("PLMaker - Polska (iptv-epg.org)",)), ("start", ["B", "A"])]
    assert plug._session == "SESJA" and cfg.channelCache == {}
    cfg.enumSources = lambda path, filter=None: iter(())           # brak zrodel -> bez startu, bez popupu
    calls.clear()
    assert epg.trigger_import() is False and calls == []


def test_trigger_import_unknown_version_and_errors(monkeypatch):
    plug = types.ModuleType("Plugins.Extensions.EPGImport.plugin")
    plug.epgimport = types.SimpleNamespace(isImportRunning=lambda: False)
    _install_fake_epgimport(monkeypatch, plug)
    assert epg.trigger_import() is False                           # nic do wywolania - tylko log

    class Boom:
        def runImport(self):
            raise RuntimeError("blad cudzego pluginu")

    plug.autoStartTimer = Boom()
    assert epg.trigger_import() is False                           # wyjatek nie wychodzi do GUI
    plug.epgimport = types.SimpleNamespace(isImportRunning=lambda: 1 / 0)
    assert epg.trigger_import() is False


def test_trigger_import_plugin_import_error(monkeypatch):
    monkeypatch.setattr(compat, "get_session", lambda: "SESJA")
    broken = types.ModuleType("Plugins.Extensions.EPGImport")
    monkeypatch.setitem(sys.modules, "Plugins", types.ModuleType("Plugins"))
    monkeypatch.setitem(sys.modules, "Plugins.Extensions", types.ModuleType("Plugins.Extensions"))
    monkeypatch.setitem(sys.modules, "Plugins.Extensions.EPGImport", broken)
    monkeypatch.setitem(sys.modules, "Plugins.Extensions.EPGImport.plugin", None)   # import -> ImportError
    assert epg.trigger_import() is False


# ------------------------------------------------------------------ warianty kluczy EPG / normalizacja


def test_epg_key_variants():
    v = epg.epg_key_variants
    assert "tvp3" in v("viptvp3")
    assert "canalplussport" in v("playpluscanalsport")
    assert "canalplusextra1" in v("playpluscanalplusextra1ultra")
    assert "elevensports14k" in v("elevensports14k3840p")
    assert "polsatviasatexplore" in v("viasatexplorepolsat")
    assert {"antena", "tvantena"} <= set(v("antenatv"))
    assert "tvtrwam" in v("trwamtv")
    assert v("domoplus")[0] == "canalplusdomo"                      # jawna mapa _epg_klucze
    assert v("") == [] and "tvp1" not in v("tvp1")


def test_epg_key_map_section_is_not_an_alias():
    cleaner = pytest.importorskip("PLMaker.cleaner")
    kmap = epg.epg_key_map()
    assert kmap["nationalgeo"] == "nationalgeographic" and "_opis" not in kmap
    db = cleaner.load_aliases()
    assert db.lookup("_epg_klucze") is None and db.lookup("domoplus") is None   # bukiety bez zmian


def test_variants_need_exact_hit(opts):
    ch = chan(1, "playplusevent1", "Play+ Event 1")
    ch2 = chan(2, "polsatsportextra1", "Polsat Sport Extra 1")
    epg.map_channels([ch, ch2], None, opts, {"iptvepg": {"canalplusevent": "X.pl", "polsatsportextra": "PSE.pl"}})
    assert ch.epg_ids == {} and ch2.epg_ids == {}


def test_variants_mapping(opts):
    aliases = FakeAliases({"tvtrwam": {"epg_id": "TVTrwam.pl", "epg_id_epgshare01": "TV.Trwam.pl"}})
    trwam = chan(1, "trwamtv", "Trwam TV")
    explore = chan(2, "viasatexplorepolsat", "Viasat Explore Polsat")
    epg.map_channels([trwam, explore], aliases, opts,
                     {"iptvepg": {"polsatviasatexplore": "PolsatViasatExplore.pl"}})
    assert trwam.epg_ids == {"iptvepg": "TVTrwam.pl"}              # wariant -> alias
    assert explore.epg_ids == {"iptvepg": "PolsatViasatExplore.pl"}  # wariant -> indeks


@pytest.mark.parametrize("a,b", [("TVN 24", "TVN24"), ("PL TVN 24 HD", "TVN24"), ("Polsat Sport 1", "PolsatSport1"),
                                 ("TVN24 BiS", "TVN24BiS"), ("CANAL+ Sport 2", "Canal+ Sport2")])
def test_norm_spaces_between_letters_and_digits(a, b):
    cleaner = pytest.importorskip("PLMaker.cleaner")
    assert cleaner.norm(a) == cleaner.norm(b)


def test_map_channels_tvn_24_with_space(opts):
    cleaner = pytest.importorskip("PLMaker.cleaner")
    ch = chan(1, cleaner.norm("PL TVN 24 HD"), "TVN 24")
    epg.map_channels([ch], cleaner.load_aliases(), opts, {"iptvepg": {}, "epgshare01": {}})
    assert ch.epg_ids["iptvepg"] == "TVN24.pl"


def test_trigger_import_with_fake_epgimport(monkeypatch):
    calls = []

    class Timer:
        @classmethod
        def forSession(cls, session):
            calls.append(("session", session))
            return cls()

        def runImport(self):
            calls.append("run")

    running = {"v": False}
    pkg = types.ModuleType("Plugins")
    ext = types.ModuleType("Plugins.Extensions")
    epgpkg = types.ModuleType("Plugins.Extensions.EPGImport")
    cfg = types.ModuleType("Plugins.Extensions.EPGImport.EPGConfig")
    cfg.channelCache = {"x": 1}
    plug = types.ModuleType("Plugins.Extensions.EPGImport.plugin")
    plug.AutoStartTimer = Timer
    plug.epgimport = types.SimpleNamespace(isImportRunning=lambda: running["v"])
    epgpkg.EPGConfig = cfg
    epgpkg.plugin = plug
    pkg.Extensions = ext
    ext.EPGImport = epgpkg
    for name, mod in (("Plugins", pkg), ("Plugins.Extensions", ext), ("Plugins.Extensions.EPGImport", epgpkg),
                      ("Plugins.Extensions.EPGImport.EPGConfig", cfg), ("Plugins.Extensions.EPGImport.plugin", plug)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(compat, "get_session", lambda: "SESJA")
    assert epg.trigger_import() is True
    assert calls == [("session", "SESJA"), "run"] and cfg.channelCache == {}
    running["v"] = True
    assert epg.trigger_import() is False


# ------------------------------------------------------------------ 2.1.7: zapas z 0 kanalow, "bez programu z zalozenia"

def test_backup_zero_is_logged_as_covered_by_earlier(opts, monkeypatch):
    # epgshare01 ma te same kanaly co zrodlo glowne: 0 nowych to nie awaria - log mowi, ile juz pokryto
    infos = []
    monkeypatch.setattr(epg, "LOG", types.SimpleNamespace(info=lambda msg, *a: infos.append(msg % a),
                                                          warning=lambda *a: None, debug=lambda *a: None))
    tvp, tvn, x = chan(1, "tvp1", "TVP 1"), chan(2, "tvn24", "TVN24"), chan(3, "kanalx", "Kanal X")
    counts = epg.map_channels([tvp, tvn, x], None, opts, {
        "iptvepg": {"tvp1": "TVP1.pl", "tvn24": "TVN24.pl"},
        "epgshare01": {"tvp1": "TVP.1.pl", "tvn24": "TVN.24.pl"}})
    assert counts == {"iptvepg": 2, "epgshare01": 0}
    line = [m for m in infos if m.startswith("EPG epgshare01")][0]
    assert "zmapowano 0 z 3" in line and "wczesniejszych zrodel/recznie: 2" in line and "szukano: 1" in line
    # samo epgshare01 (bez zrodla glownego) mapuje swoje kanaly - indeks dziala
    for ch in (tvp, tvn, x):
        ch.epg_ids.clear()
    assert epg.map_channels([tvp, tvn, x], None, opts, {"epgshare01": {"tvp1": "TVP.1.pl", "tvn24": "TVN.24.pl"}}) \
        == {"epgshare01": 2}


def test_xmltv_index_epgshare01_style_ids():
    # format epgshare01: id "Nazwa.Z.Kropkami.pl" + display-name; klucze z nazwy i z id
    xml = ['<?xml version="1.0" encoding="UTF-8" ?>', '<tv generator-info-name="none">',
           '<channel id="TVP.1.HD.pl"><display-name lang="pl">TVP 1 HD</display-name></channel>',
           '<channel id="Polsat.Seriale.HD.pl"><display-name lang="pl">Polsat Seriale HD</display-name></channel>',
           '<programme channel="TVP.1.HD.pl" start="20261202000000 +0000"></programme>', '</tv>']

    class Lines:
        def iter_lines(self, url):
            return iter(xml)
    index = epg.build_xmltv_index("https://example.invalid/epg.xml", Lines(), None)
    assert "TVP.1.HD.pl" in index.values() and "Polsat.Seriale.HD.pl" in index.values()


@pytest.mark.parametrize("name,group,expected", [
    ("24/7 Bajki Smerfy", "PL| BAJKI", True),
    ("Kolędy Góralskie", "PL| NA ŚWIĄTECZNIE 24/7 HD/RAW", True),
    ("Polsat VOD Komedia", "PL| VOD", True),
    ("PL VOD 205", "PL| FILMOWE", True),
    ("Vevo Pop", "PL| MUZYCZNE", True),
    ("Dance TV", "PL| MUZYCZNE", True),
    ("UEFA Champions League 3", "PL| SPORT", True),
    ("PDC Darts", "PL| SPORT", True),
    ("TNT Sports 2", "UK| SPORT", True),
    ("Play+ Event 1", "PL| CANAL+ ONLINE", True),
    ("Mecz 1", "PL| WYDARZENIA NA ZYWO", True),
    ("TV Mazowsze", "PL| REGIONALNE", False),          # zwykly kanal bez dopasowania - nadal "brak"
    ("TVP Fast", "PL| OGOLNE", False),
    ("Polsat Music", "PL| MUZYCZNE", False),
    ("Discovery", "PL| DOKUMENT", False),
    ("PL Wydarzenia 24", "PL| INFORMACYJNE HD/RAW", False),   # zwykle kanaly z "wydarzenia"/"live"/"now"
    ("PL CANAL+ NOW HD", "PL| SPORTOWE HD/RAW", False),
    ("PL MTV LIVE HD", "PL| MUZYCZNE HD/RAW", False),
])
def test_no_epg_by_design(name, group, expected):
    ch = chan(1, "x", name, group=group)
    assert epg.no_epg_by_design(ch) is expected
    ch.epg_ids["iptvepg"] = "X.pl"                     # dopasowany kanal nigdy nie jest "z zalozenia"
    assert epg.no_epg_by_design(ch) is False


def test_coverage_separates_by_design_from_unmatched():
    tvp = chan(1, "tvp1", "TVP 1")
    tvp.epg_ids["iptvepg"] = "TVP1.pl"
    bajki = chan(2, "x", "24/7 Bajki")
    vod = chan(3, "y", "Polsat VOD Akcja")
    regional = chan(4, "z", "TV Mazowsze")
    manual = chan(5, "w", "Kanal Wlasny")
    manual.epg_manual = True                           # recznie "Bez programu TV"
    cov = epg.coverage([tvp, bajki, vod, regional, manual])
    assert cov["matched"] == 1 and cov["total"] == 5
    assert cov["missing"] == ["TV Mazowsze"]
    assert cov["expected"] == 3
    assert cov["expected_names"] == ["24/7 Bajki", "Kanal Wlasny", "Polsat VOD Akcja"]


def test_coverage_skips_donor_channel_like_map_channels():
    # §17.8: kanal z "EPG i logo z innego kanalu" ma program dawcy - nie jest "brak programu"
    donor = chan(1, "tvnhd", "TVN HD", ref_from="1:0:19:3DCD:640:13E:820000:0:0:0:")
    tvp = chan(2, "tvp1", "TVP 1")
    tvp.epg_ids["iptvepg"] = "TVP1.pl"                 # donor zostaje bez epg_ids (map_channels go pomija)
    cov = epg.coverage([donor, tvp])
    assert "TVN HD" not in cov["missing"] and "TVN HD" not in cov["expected_names"]
    assert cov["total"] == cov["matched"] == 1


def test_coverage_keeps_all_names_over_200():
    # INFO kanalu szuka nazwy w expected_names/missing - lista ucieta na 200 dawala "automatycznie"
    chs = [chan(i, "b%d" % i, "24/7 Bajki %d" % i) for i in range(1, 251)]
    chs += [chan(300 + i, "x%d" % i, "Regionalna %d" % i) for i in range(1, 251)]
    chs.append(chan(999, "tvp1", "TVP 1"))
    chs[-1].epg_ids["iptvepg"] = "TVP1.pl"
    cov = epg.coverage(chs)
    assert cov["expected"] == 250 and len(cov["expected_names"]) == 250
    assert len(cov["missing"]) == 250 and "Regionalna 250" in cov["missing"]
    assert "24/7 Bajki 250" in cov["expected_names"] and "TVP 1" not in cov["missing"]
