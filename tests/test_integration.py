# -*- coding: utf-8 -*-
# PLMaker - test integracyjny calego toru: M3U -> provider -> cleaner -> bouquet + epg (GPL-2.0-or-later)
#
# Dane w 100% syntetyczne: host example.invalid, login testuser, haslo testpass.
# Nazwy kanalow wzorowane na audycie listy (RAW+HD, VIP, MAX PPV NO EVENT, WALKI PPV, FOR ADULTS,
# literowki, markery "### ... ###", kanaly obce). Zadnej sieci: indeks XMLTV z lokalnej atrapy HTTP.
from __future__ import annotations

import os
import random
import re
import threading
import xml.etree.ElementTree as ET

import pytest

from PLMaker import bouquet, cleaner, compat, epg, log, provider, worker
from PLMaker.model import (KIND_EPISODE, KIND_LIVE, KIND_VOD, Channel, FetchError, Marker, Options,
                           SeriesInfo, SourceConfig)

USER = "testuser"
PASS = "testpass"
BASE = "http://example.invalid:8080"

# (nazwa, grupa, id) - kanaly na zywo
LIVE = [
    ("### PL| INFORMACYJNE ###", "PL| INFORMACYJNE", 100),
    ("PL TVN24 HD", "PL| INFORMACYJNE", 101),
    ("PL TVN24 RAW", "PL| INFORMACYJNE", 102),
    ("PL VIP TVN24 HD", "PL| VIP", 103),
    ("PL POLSAT NEWS HD", "PL| INFORMACYJNE", 104),
    ("PL POLSAT NEWS RAW", "PL| INFORMACYJNE", 105),
    ("PL TVP INFO HD", "PL| INFORMACYJNE", 106),
    ("### PL| OGOLNE ###", "PL| OGOLNE", 110),
    ("PL TVP 1 HD", "PL| OGOLNE", 111),
    ("PL TVP 1 RAW", "PL| OGOLNE", 112),
    ("PL TVN HD", "PL| OGOLNE", 113),
    ("PL TVN RAW", "PL| OGOLNE", 114),
    ("PL POLSAT HD", "PL| OGOLNE", 115),
    ("PL POLSAT RAW", "PL| OGOLNE", 116),
    ("PL NA POLSAT HD", "PL| NA", 117),
    ("PL VIP AlLE INO+ RAW", "PL| VIP", 120),
    ("PL TVN FABUA HD", "PL| FILMY", 121),
    ("PL EUROSPORT 1 HD", "PL| SPORT", 130),
    ("PL EUROSPORT 1 RAW", "PL| SPORT", 131),
    ("PL CANAL+ SPORT HD", "PL| SPORT", 132),
    ("PL POLSAT SPORT 1 HD", "PL| SPORT", 133),
    ("PL POLSAT SPORT 2 HD", "PL| SPORT", 134),
    ("PL DISCOVERY CHANNEL HD", "PL| DOKUMENTALNE", 140),
    ("PL NATIONAL GEOGRAPHIC HD", "PL| DOKUMENTALNE", 141),
    ("PL CARTOON NETWORK HD", "PL| BAJKI", 150),
    ("PL MINIMINI+ HD", "PL| BAJKI", 151),
    ("PL POLO TV", "PL| MUZYKA", 160),
    ("PL ESKA TV HD", "PL| MUZYKA", 161),
    ("PL TVP3 RZESZOW", "PL| REGIONALNE", 170),
    ("PL TVP3 GDANSK", "PL| REGIONALNE", 171),
    ("PL| MAX PPV 01 NO EVENT STREAMING", "PL| MAX PPV", 180),
    ("PL| MAX PPV 02 NO EVENT STREAMING", "PL| MAX PPV", 181),
    ("PL| MAX PPV 03: KSW 99 MAIN CARD", "PL| MAX PPV", 182),
    ("PL| WALKI PPV 01", "PL| WALKI PPV", 183),
    ("ADULT DORCEL RAW", "FOR ADULTS", 190),
    ("XXX HUSTLER HD", "FOR ADULTS", 191),
    ("UK| BBC ONE HD", "UK| GENERAL", 200),
    ("DE: ZDF HD", "DE| GENERAL", 201),
]
RADIO = [("PL RMF FM", "PL| RADIO", 210)]
VOD = [
    ("Film Testowy (2021)", "VOD | PL LEKTOR", 5001, "mkv"),
    ("PL Film Testowy (2021) 4K", "VOD | PL LEKTOR", 5002, "mp4"),
    ("Inny Film (2019)", "VOD | PL LEKTOR", 5003, "mp4"),
    ("XXX Film Dla Doroslych", "VOD | FOR ADULTS", 5004, "mp4"),
    ("Foreign Movie (2020)", "VOD | EN MOVIES", 5005, "mp4"),
]
EPISODES = [
    ("Serial Testowy S01E02", "SERIALE | PL", 6002),
    ("Serial Testowy S02E01", "SERIALE | PL", 6003),
    ("Serial Testowy S01E01", "SERIALE | PL", 6001),
]

XMLTV = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<tv generator-info-name="syntetyczny">\n'
    '<channel id="TVN24.pl"><display-name>TVN24</display-name></channel>\n'
    '<channel id="TVN24.HD.pl"><display-name>TVN24 HD</display-name></channel>\n'
    '<channel id="Polsat.pl"><display-name>Polsat</display-name></channel>\n'
    '<channel id="PolsatSport1.pl"><display-name>Polsat Sport 1</display-name></channel>\n'
    '<channel id="PolsatSport2.pl"><display-name>Polsat Sport 2</display-name></channel>\n'
    '<channel id="Eurosport1.pl"><display-name>Eurosport 1</display-name></channel>\n'
    '<programme start="20261130000000 +0000" stop="20261130010000 +0000" channel="TVN24.pl">'
    '<title>x</title></programme>\n'
    '</tv>\n'
)


def _m3u_text() -> str:
    out = ['#EXTM3U x-tvg-url="%s/xmltv.php?username=%s&password=%s"' % (BASE, USER, PASS)]
    for name, group, sid in LIVE:
        out.append('#EXTINF:-1 tvg-id="" tvg-name="%s" tvg-logo="" group-title="%s",%s' % (name, group, name))
        out.append("%s/live/%s/%s/%d.ts" % (BASE, USER, PASS, sid))
    for name, group, sid in RADIO:
        out.append('#EXTINF:-1 tvg-name="%s" group-title="%s" radio="true",%s' % (name, group, name))
        out.append("%s/live/%s/%s/%d.ts" % (BASE, USER, PASS, sid))
    for name, group, sid, ext in VOD:
        out.append('#EXTINF:-1 tvg-name="%s" group-title="%s",%s' % (name, group, name))
        out.append("%s/movie/%s/%s/%d.%s" % (BASE, USER, PASS, sid, ext))
    for name, group, sid in EPISODES:
        out.append('#EXTINF:-1 tvg-name="%s" group-title="%s",%s' % (name, group, name))
        out.append("%s/series/%s/%s/%d.mkv" % (BASE, USER, PASS, sid))
    return "\r\n".join(out) + "\r\n"


class LocalHttp(object):
    """Atrapa HttpClient bez sieci: kazdy URL XMLTV zwraca lokalny XMLTV, reszta -> FetchError."""

    def __init__(self, options=None, cancel=None):
        self.options = options or Options.defaults()
        self.cancel = cancel
        self.urls = []

    def iter_lines(self, url):
        self.urls.append(url)
        if "xml" in url.lower():
            for ln in XMLTV.splitlines():
                yield ln
            return
        raise FetchError("brak sieci w tescie", log.mask_url(url))

    def get_bytes(self, url, max_bytes=0):
        self.urls.append(url)
        raise FetchError("brak sieci w tescie", log.mask_url(url))

    def get_json(self, url, max_bytes=0):
        return self.get_bytes(url)

    def download_to_file(self, url, dest, max_bytes=0):
        return self.get_bytes(url)


@pytest.fixture
def m3u_path(tmp_path):
    p = tmp_path / "lista_integracyjna.m3u"
    p.write_bytes(("﻿" + _m3u_text()).encode("utf-8"))
    return str(p)


@pytest.fixture
def opts():
    o = Options.defaults()
    o.picons_enabled = False
    o.vod_enabled = True
    o.series_enabled = True
    o.service_type_live = 5002
    o.service_type_vod = 5002
    o.service_type_series = 5002
    return o


def _our_files(root):
    e2 = os.path.join(root, "etc", "enigma2")
    return sorted(f for f in os.listdir(e2) if f.startswith("userbouquet.plmaker_"))


def _snapshot(root):
    snap = {}
    for d in (os.path.join(root, "etc", "enigma2"), os.path.join(root, "etc", "epgimport")):
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            p = os.path.join(d, f)
            if os.path.isfile(p):
                with open(p, "rb") as fh:
                    snap[os.path.relpath(p, root)] = fh.read()
    return snap


def _run_modules(m3u_path, o, shuffle_seed=None):
    """Tor modul po module (bez workera): zwraca (plans, live_channels, source_info)."""
    si = provider.detect_source(m3u_path)
    assert si.kind == "m3u_file"
    http = LocalHttp(o)
    live = provider.fetch_live(si, http)
    if shuffle_seed is not None:
        random.Random(shuffle_seed).shuffle(live)
    aliases = cleaner.load_aliases()
    cleaner.set_aliases(aliases)
    cr = cleaner.process_live(live, o, aliases, {})
    plans = [p for p in cr.plans if p.entries]

    accept = cleaner.make_accept(o)
    extra = provider.fetch_m3u(si, http, lambda k, g: k != KIND_LIVE and accept(k, g))
    plans += cleaner.process_vod(extra[KIND_VOD], o)
    eps = extra[KIND_EPISODE]
    info = SeriesInfo(series_id=1, name="Serial Testowy", group="SERIALE | PL", group_id="SERIALE | PL")
    sel = cleaner.select_series([info], o)
    plans += cleaner.build_series_plans([(s, eps) for s in sel], o)
    for p in plans:
        p.service_type = {"live": o.service_type_live, "vod": o.service_type_vod}.get(p.kind, o.service_type_series)

    warnings = bouquet.assign_refs(plans, si.host, o)
    assert warnings == []
    live_ch = [e for p in plans if p.kind == "live" for e in p.entries if isinstance(e, Channel)]
    idx = {}
    for es in epg.active_sources(o, si):
        idx[es.key] = epg.build_xmltv_index(es.url, http, None)
    epg.map_channels(live_ch, aliases, o, idx)
    return plans, live_ch, si, cr


def _service_lines(root):
    out = []
    for f in _our_files(root):
        with open(os.path.join(root, "etc", "enigma2", f), encoding="utf-8") as fh:
            out.extend(fh.read().splitlines())
    return out


# ------------------------------------------------------------------ testy


def test_full_chain_modules(e2root, m3u_path, opts):
    log.clear_secrets()
    plans, live_ch, si, cr = _run_modules(m3u_path, opts)

    # --- duplikaty RAW/HD: kazdy kanal tylko raz w bukietach kategorii (bez Ulubionych)
    keys = [c.alias_key or c.norm_key for p in plans if p.kind == "live" and p.key != "ulubione"
            for c in p.entries if isinstance(c, Channel)]
    assert len(keys) == len(set(keys)), sorted(k for k in keys if keys.count(k) > 1)
    # bukiet kategorii: TVN24 dokladnie raz; Ulubione (lista domyslna) maja wlasna kopie tego samego strumienia
    tvn24 = [c for p in plans if p.kind == "live" and p.key != "ulubione" for c in p.entries
             if isinstance(c, Channel) and (c.alias_key or c.norm_key) == "tvn24"]
    fav = [p for p in plans if p.kind == "live" and p.key == "ulubione"]
    assert fav and [c.stream_id for c in fav[0].entries
                    if isinstance(c, Channel) and (c.alias_key or c.norm_key) == "tvn24"] == [tvn24[0].stream_id]
    assert len(tvn24) == 1 and tvn24[0].stream_id in (101, 103) and tvn24[0].quality != "RAW"
    assert cr.stats.get("dup_removed", 0) >= 6

    # --- PPV / NO EVENT / markery / obce
    names = " | ".join(c.name for c in live_ch)
    assert "PPV" not in names and "NO EVENT" not in names and "###" not in names
    assert not any(p.key == "ppv" for p in plans)
    assert "BBC" not in names and "ZDF" not in names
    assert cr.stats.get("no_event_skipped", 0) >= 2
    assert cr.stats.get("ppv_skipped", 0) + cr.stats.get("no_event_skipped", 0) >= 4

    # --- dorosli (skip): ani kanal, ani VOD
    assert not any(p.key == "dorosli" for p in plans)
    assert "DORCEL" not in names and "HUSTLER" not in names
    vod_titles = [c.clean_name for p in plans if p.kind == "vod" for c in p.entries if isinstance(c, Channel)]
    assert not any("Doroslych" in t for t in vod_titles)

    # --- literowki i regionalne
    clean = set(c.clean_name for c in live_ch)
    assert "Ale Kino+" in clean
    assert any("Rzesz" in n for n in clean) and any("Gda" in n for n in clean)   # domyslnie wszystkie miasta

    # --- VOD: dedup tytul+rok, tylko PL; seriale w kolejnosci S01E01 < S01E02 < S02E01 z markerem
    assert sum(1 for t in vod_titles if t.startswith("Film Testowy")) == 1
    assert not any("Foreign" in t for t in vod_titles)
    sp = [p for p in plans if p.kind == "series"]
    assert len(sp) == 1
    assert isinstance(sp[0].entries[0], Marker)
    ep_ids = [c.stream_id for c in sp[0].entries if isinstance(c, Channel)]
    assert ep_ids == [6001, 6002, 6003]

    # --- zapis
    staged = bouquet.stage(plans, opts)
    res = bouquet.commit(staged, opts)
    assert res.ok and res.changed, res.error
    written = epg.write_files(live_ch, opts, si)
    assert written

    files = _our_files(e2root)
    assert any(f.startswith("userbouquet.plmaker_live_") for f in files)
    assert any(f.startswith("userbouquet.plmaker_vod_") for f in files)
    assert any(f.startswith("userbouquet.plmaker_series_") for f in files)

    # --- format bukietow i typ 5002
    svc_re = re.compile(r"^#SERVICE 5002:0:1:[0-9a-f]+:[0-9a-f]+:[0-9a-f]+:[0-9a-f]+:0:0:0:http%3a//"
                        r"example\.invalid%3a8080/(live|movie|series)/.+:.+$")
    marker_re = re.compile(r"^#SERVICE 1:64:[0-9a-f]+:0:0:0:0:0:0:0::.+$")
    for f in files:
        with open(os.path.join(e2root, "etc", "enigma2", f), "rb") as fh:
            raw = fh.read()
        assert b"\r" not in raw and raw.endswith(b"\n")
        lines = raw.decode("utf-8").splitlines()
        assert lines[0].startswith("#NAME ") and not lines[0].startswith("#NAME PLMaker")   # 1.1: bez przedrostka
        body = lines[1:]
        assert len(body) % 2 == 0 and body
        for svc, desc in zip(body[0::2], body[1::2]):
            assert svc_re.match(svc) or marker_re.match(svc), svc
            assert desc.startswith("#DESCRIPTION ") and svc.endswith(":" + desc[len("#DESCRIPTION "):])
    with open(os.path.join(e2root, "etc", "enigma2", "bouquets.tv"), encoding="utf-8") as fh:
        idx = fh.read()
    assert idx.startswith("#NAME ")
    assert 'FROM BOUQUET "userbouquet.favourites.tv"' in idx
    for f in files:
        assert '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "%s" ORDER BY bouquet' % f in idx

    # --- EPG: channels.xml i sources.xml poprawne, bez sekretow
    epgdir = os.path.join(e2root, "etc", "epgimport")
    chx = os.path.join(epgdir, "plmaker.iptvepg.channels.xml")
    root_el = ET.parse(chx).getroot()
    assert root_el.tag == "channels"
    refs = [(c.get("id"), c.text) for c in root_el.findall("channel")]
    assert refs and all(t.startswith("5002:0:1:") and t.endswith(":http%3a//plmaker") for _i, t in refs)
    ids = set(i for i, _t in refs)
    assert "TVN24.pl" in ids
    assert "PolsatSport1.pl" in ids and "PolsatSport2.pl" in ids
    src_el = ET.parse(os.path.join(epgdir, "plmaker.sources.xml")).getroot()
    descs = [d.text for d in src_el.iter("description")]
    assert len(descs) == len(set(descs)) and descs
    for name in os.listdir(epgdir):
        with open(os.path.join(epgdir, name), "rb") as fh:
            data = fh.read()
        assert PASS.encode() not in data and USER.encode() not in data, name


@pytest.mark.parametrize("seed", [1, 7])
def test_ids_stable_between_runs_and_orders(e2root, m3u_path, opts, seed):
    plans1, live1, _si, _cr = _run_modules(m3u_path, opts)
    refs1 = dict((c.stream_id, c.ref.base()) for p in plans1 for c in p.entries if isinstance(c, Channel))
    staged = bouquet.stage(plans1, opts)
    assert bouquet.commit(staged, opts).changed
    snap1 = _snapshot(e2root)

    plans2, _live2, _si2, _cr2 = _run_modules(m3u_path, opts, shuffle_seed=seed)
    refs2 = dict((c.stream_id, c.ref.base()) for p in plans2 for c in p.entries if isinstance(c, Channel))
    assert refs1 == refs2
    # zmiana typu uslugi nie zmienia SID:TSID:ONID:NS
    o2 = Options.from_dict(dict((k, getattr(opts, k)) for k in Options.field_names()))
    o2.service_type_live = 4097
    plans3, _l3, _s3, _c3 = _run_modules(m3u_path, o2)
    for p in plans3:
        for c in p.entries:
            if isinstance(c, Channel) and p.kind == "live":
                assert c.ref.base().split(":", 1)[1] == refs1[c.stream_id].split(":", 1)[1]
    staged2 = bouquet.stage(plans2, opts)
    assert staged2.changed is False
    res2 = bouquet.commit(staged2, opts)
    assert res2.ok and res2.changed is False and not res2.backup_dir
    assert _snapshot(e2root) == snap1


def test_adult_separate_and_ppv_separate(e2root, m3u_path, opts):
    opts.adult_mode = "separate"
    opts.ppv_mode = "separate"
    plans, live_ch, _si, _cr = _run_modules(m3u_path, opts)
    by_key = dict((p.key, p) for p in plans)
    assert "dorosli" in by_key
    adult = [c.name for c in by_key["dorosli"].entries if isinstance(c, Channel)]
    assert any("DORCEL" in n for n in adult) and any("HUSTLER" in n for n in adult)
    assert "ppv" in by_key
    ppv = [c.name for c in by_key["ppv"].entries if isinstance(c, Channel)]
    assert ppv and not any("NO EVENT" in n for n in ppv)       # NO EVENT zawsze pomijane
    others = [c.name for p in plans if p.key not in ("dorosli",) for c in p.entries if isinstance(c, Channel)]
    assert not any("DORCEL" in n for n in others)
    vod_adult = [c for p in plans if p.kind == "vod" for c in p.entries
                 if isinstance(c, Channel) and "Doroslych" in (c.clean_name or c.name)]
    assert vod_adult, "VOD dla doroslych powinny trafic do osobnego bukietu przy separate"
    # seriale dla doroslych: separate -> przechodza filtr PL, skip -> odrzucone
    adult_series = SeriesInfo(series_id=9, name="XXX Serial", group="FOR ADULTS")
    assert cleaner.select_series([adult_series], opts)
    o_skip = Options.defaults()
    assert cleaner.select_series([SeriesInfo(series_id=9, name="XXX Serial", group="FOR ADULTS")], o_skip) == []
    assert cleaner.make_accept(opts)(KIND_VOD, "FOR ADULTS") is True
    o_skip.vod_enabled = True
    assert cleaner.make_accept(o_skip)(KIND_VOD, "FOR ADULTS") is False
    # EPG nie dostaje PPV
    epg_names = [c.name for c in live_ch if c.epg_ids]
    assert not any("PPV" in n for n in epg_names)


def test_pipeline_end_to_end_no_secrets_in_log(e2root, m3u_path, opts, monkeypatch):
    """Pelny worker.run_pipeline na pliku M3U; EPG z atrapy HTTP; log i pliki bez sekretow."""
    log.clear_secrets()
    monkeypatch.setattr(worker.provider, "HttpClient", LocalHttp)
    lg = log.get_logger("PLMaker.test_integration")
    # celowo wrzucamy do logu URL z sekretami - filtr musi je zamaskowac
    lg.warning("test URL %s/live/%s/%s/101.ts oraz %s/get.php?username=%s&password=%s",
               BASE, USER, PASS, BASE, USER, PASS)
    req = worker.UpdateRequest(mode="manual", options=opts, source=SourceConfig(link=m3u_path))
    res, staged = worker.run_pipeline(req, lambda p: None, threading.Event())
    assert res.ok, res.error
    assert res.changed
    st = res.stats
    assert st["live_kept"] > 10 and st["dup_removed"] >= 6
    assert st["vod_kept"] >= 2 and st["episodes_kept"] == 3
    assert st["epg_mapped"] >= 3
    for p in res.plans:
        assert p.service_type == 5002
    snap1 = _snapshot(e2root)

    res2, _ = worker.run_pipeline(req, lambda p: None, threading.Event())
    assert res2.ok and res2.changed is False, res2.warnings
    assert _snapshot(e2root) == snap1

    log.flush()
    lp = log.log_path()
    assert lp and os.path.isfile(lp)
    with open(lp, "rb") as fh:
        text = fh.read()
    assert b"test URL" in text
    assert PASS.encode() not in text and USER.encode() not in text
    for w in res.warnings + res2.warnings:
        assert PASS not in w and USER not in w
    assert PASS not in repr(req) and PASS not in repr(res.plans[0].entries[0])
    # poza bukietami nigdzie nie ma sekretow
    for dirpath, _dirs, fnames in os.walk(e2root):
        for f in fnames:
            if f.startswith("userbouquet.plmaker_") or f == "sources.json" or f == os.path.basename(m3u_path):
                continue
            with open(os.path.join(dirpath, f), "rb") as fh:
                assert PASS.encode() not in fh.read(), os.path.join(dirpath, f)


def test_ui_and_plugin_import_with_fake_enigma(fake_enigma, e2root):
    """Smoke: ui/plugin importuja sie z atrapami Enigmy, Plugins() zwraca deskryptory, skiny to poprawny XML."""
    import importlib
    import sys
    for name in ("PLMaker.plugin", "PLMaker.ui", "PLMaker.settings"):
        sys.modules.pop(name, None)
    ui = importlib.import_module("PLMaker.ui")
    plugin = importlib.import_module("PLMaker.plugin")
    descs = plugin.Plugins()
    assert len(descs) >= 2
    for cls_name in ("PLMakerMainMenu", "PLMakerSettings", "PLMakerProgress", "PLMakerPreview",
                     "PLMakerCategoryPicker", "PLMakerBackups", "PLMakerAbout"):
        cls = getattr(ui, cls_name)
        for attr in ("SKIN_FHD", "SKIN_HD"):
            ET.fromstring(getattr(cls, attr))
