# -*- coding: utf-8 -*-
# Testy 2.0: „najlepsze polskie picony” (UX_SPEC §12, _research/picons_pl.md) w picons.py:
# mapa data/picons_pl.json, tryby picons_source, odrzucanie zlego logo dostawcy, limity GitHuba.
import importlib.util
import json
import os
import struct
import sys
import threading
import time
import types
import zlib

import pytest

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if importlib.util.find_spec("PLMaker") is None:
    sys.path.insert(0, _SRC)

from PLMaker import cleaner, compat, picons  # noqa: E402
from PLMaker.model import Channel, FetchError, KIND_LIVE, Options, ServiceRef  # noqa: E402

GH = "https://raw.githubusercontent.com/"
TVL = picons.PL_BASES["tvlogos"]
PU = picons.PL_BASES["piconupdater"]


def make_png(w=4, h=2, color=(255, 0, 0, 255)):
    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes(color) * w for _ in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


class FakeHttp(object):
    def __init__(self, mapping, delay=0.0):
        self.mapping = dict(mapping)
        self.calls = []
        self.delay = delay
        self.active = 0
        self.max_gh = 0
        self.lock = threading.Lock()

    def get_bytes(self, url, max_bytes=64 * 1024 * 1024):
        gh = url.startswith(GH)
        with self.lock:
            self.calls.append(url)
            if gh:
                self.active += 1
                self.max_gh = max(self.max_gh, self.active)
        try:
            if self.delay:
                time.sleep(self.delay)
            val = self.mapping.get(url)
            if isinstance(val, int):
                raise FetchError("HTTP %d" % val, url_masked=url, status=val)
            if val is None:
                raise FetchError("HTTP 404", url_masked=url, status=404)
            return val
        finally:
            if gh:
                with self.lock:
                    self.active -= 1


@pytest.fixture
def root(tmp_path):
    compat.set_root(str(tmp_path))
    for d in ("etc/enigma2/plmaker", "media/hdd/picon", "etc/epgimport"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    yield tmp_path
    compat.set_root("")


@pytest.fixture
def opts():
    o = Options.defaults()
    o.picons_threads = 2
    o.picons_scale = False
    return o


def chan(name="TVP 1", sid=0x1A, logo=""):
    ch = Channel(name="PL " + name + " HD", stream_url="http://example.invalid/live/u/p/%d.ts" % sid,
                 stream_id=sid, source_kind=KIND_LIVE, logo_url=logo)
    ch.clean_name = name
    ch.norm_key = cleaner.norm(name)
    ch.alias_key = ch.norm_key
    ch.ref = ServiceRef(5002, sid, 1, 0x1234, 0x504C0000)
    return ch


def pdir(root):
    return os.path.join(str(root), "media", "hdd", "picon")


# ------------------------------------------------------------------ dane

def test_data_file_in_package_and_only_documented_urls():
    m = picons.load_pl_map()
    assert len(m) >= 200
    assert "tvp1" in m and "kino" in m and "tvn24" in m              # „Kino Polska” -> klucz norm()
    for key, entry in m.items():
        for src in ("tvlogos", "piconupdater"):
            if src in entry:
                url = picons.PL_BASES[src] + entry[src]
                assert url.startswith(GH) and ".." not in url and url.endswith(".png")
    with open(os.path.join(_SRC, "PLMaker", "data", picons.PL_DATA_FILE), encoding="utf-8") as f:
        text = f.read()
    assert "imgur" not in text and "iptv-org" not in text              # iptv-org nigdy automatycznie
    assert set(picons.PL_BASES.values()) == {"https://raw.githubusercontent.com/tv-logo/tv-logos/main/",
                                             "https://raw.githubusercontent.com/oe-alliance/PiconUpdater/main/"
                                             "picon_all/"}


def test_load_pl_map_drops_bad_paths(tmp_path):
    p = tmp_path / "m.json"
    p.write_text(json.dumps({"kanaly": {
        "ok": {"tvlogos": "countries/poland/ok-pl.png", "piconupdater": "ok.png", "pierwsze": "piconupdater"},
        "zle": {"tvlogos": "../etc/passwd.png", "piconupdater": "https://evil.example/x.png"},
        "bezpng": {"tvlogos": "countries/poland/x.svg"},
        "inne": {"pierwsze": "tvlogos"}}}), encoding="utf-8")
    m = picons.load_pl_map(str(p))
    assert list(m) == ["ok"] and m["ok"]["pierwsze"] == "piconupdater"
    assert picons.load_pl_map(str(tmp_path / "brak.json")) == {}


def test_pl_urls_order_and_lookup():
    m = {"tvp1": {"tvlogos": "countries/poland/tvp1-pl.png", "piconupdater": "tvp%201.png"},
         "eurosport1": {"tvlogos": "countries/international/e1.png", "piconupdater": "e1.png",
                        "pierwsze": "piconupdater"}}
    assert picons.pl_urls(chan("TVP 1"), m) == [TVL + "countries/poland/tvp1-pl.png", PU + "tvp%201.png"]
    assert picons.pl_urls(chan("Eurosport 1"), m)[0] == PU + "e1.png"
    assert picons.pl_urls(chan("Nieznany Kanał"), m) == []


def test_picons_source_setting_default_and_invalid():
    o = types.SimpleNamespace()
    assert picons.picons_source(o) == "pl_fallback"
    o.picons_source = "cos"
    assert picons.picons_source(o) == "pl_fallback"
    for v in ("provider", "pl_first", "pl_fallback"):
        o.picons_source = v
        assert picons.picons_source(o) == v


# ------------------------------------------------------------------ plan: tryby

LOGO = "http://example.invalid/logos/tvp1.png"


def _urls(root, opts, source, logo=LOGO, aliases=None):
    if source is not None:
        opts.picons_source = source
    tasks = picons.plan([chan(logo=logo)], aliases, opts)
    assert len(tasks) == 1
    return tasks[0]


def test_plan_pl_fallback_is_default(root, opts):
    t = _urls(root, opts, None)
    assert t.urls[0] == LOGO and t.urls[1].startswith(GH) and len(t.urls) == 3
    assert t.checked == {LOGO}                                        # male logo dostawcy -> wzorcowe


def test_plan_pl_first(root, opts):
    t = _urls(root, opts, "pl_first")
    assert t.urls[0].startswith(TVL) and t.urls[-1] == LOGO and not t.checked


def test_plan_provider_never_github(root, opts):
    alias = types.SimpleNamespace(picon_tvlogos="tvp1-pl.png", picon_piconsorg="tvp1", picon_snp="")

    class A(object):
        def lookup(self, k):
            return alias

    t = _urls(root, opts, "provider", aliases=A())
    assert t.urls == [LOGO]
    opts.picons_source = "provider"
    assert picons.plan([chan(logo="")], A(), opts) == []               # brak logo dostawcy = brak zadania


def test_plan_fallback_without_provider_logo(root, opts):
    t = _urls(root, opts, "pl_fallback", logo="")
    assert all(u.startswith(GH) for u in t.urls) and not t.checked


# ------------------------------------------------------------------ download

def _task(url_list, checked=(), sid=1, name="TVP 1"):
    ch = chan(name, sid=sid)
    return picons.PiconTask(ch, [ch.ref.picon_srp() + ".png"], url_list, checked)


def _read(root, task):
    with open(os.path.join(pdir(root), task.filenames[0]), "rb") as f:
        return f.read()


def test_small_provider_logo_replaced_by_reference(root, opts):
    small, good = make_png(40, 40), make_png(512, 200)
    gh = TVL + "countries/poland/tvp1-pl.png"
    t = _task([LOGO, gh], checked={LOGO})
    http = FakeHttp({LOGO: small, gh: good})
    counts = picons.download([t], opts, http)
    assert counts["new"] == 1 and _read(root, t) == good


def test_small_provider_logo_kept_when_reference_missing(root, opts):
    small = make_png(40, 40)
    gh = TVL + "countries/poland/tvp1-pl.png"
    t = _task([LOGO, gh], checked={LOGO})
    counts = picons.download([t], opts, FakeHttp({LOGO: small}))
    assert counts["new"] == 1 and _read(root, t) == small


def test_big_provider_logo_used_first(root, opts):
    big = make_png(400, 200)
    gh = TVL + "countries/poland/tvp1-pl.png"
    t = _task([LOGO, gh], checked={LOGO})
    http = FakeHttp({LOGO: big, gh: make_png(512, 200)})
    picons.download([t], opts, http)
    assert _read(root, t) == big and gh not in http.calls


def test_github_rate_limit_stops_reference_and_is_not_remembered(root, opts):
    gh1, gh2 = TVL + "a.png", TVL + "b.png"
    t1 = _task([gh1], sid=1)
    t2 = _task([gh2], sid=2, name="TVP 2")
    opts.picons_threads = 1
    http = FakeHttp({gh1: 429, gh2: make_png(300, 100)})
    counts = picons.download([t1, t2], opts, http)
    assert http.calls == [gh1]                                        # po 429 koniec zapytan do GitHuba
    assert counts["new"] == 0
    http2 = FakeHttp({gh1: make_png(300, 100), gh2: make_png(300, 100)})
    picons.download([_task([gh1], sid=1), _task([gh2], sid=2, name="TVP 2")], opts, http2)
    assert gh1 in http2.calls                                         # 429 nie trafia do pamieci nieudanych


def test_github_rate_limit_falls_back_to_provider(root, opts):
    gh = TVL + "a.png"
    logo = make_png(300, 100)
    t = _task([gh, LOGO])
    counts = picons.download([t], opts, FakeHttp({gh: 403, LOGO: logo}))
    assert counts["new"] == 1 and _read(root, t) == logo


def test_github_max_two_parallel(root, opts):
    opts.picons_threads = 8
    tasks, mapping = [], {}
    for i in range(10):
        u = PU + "k%d.png" % i
        mapping[u] = make_png(220, 132)
        tasks.append(_task([u], sid=100 + i, name="Kanal %d" % i))
    http = FakeHttp(mapping, delay=0.02)
    counts = picons.download(tasks, opts, http)
    assert counts["new"] == 10
    assert 1 <= http.max_gh <= picons.GITHUB_MAX_PARALLEL


def test_size_limit_applies_to_reference(root, opts):
    opts.picons_max_kb = 1
    gh = TVL + "big.png"
    t = _task([gh])
    counts = picons.download([t], opts, FakeHttp({gh: make_png(512, 200) + b"\x00" * 4096}))
    assert counts["new"] == 0


def test_png_size_and_bad_logo():
    assert picons.png_size(make_png(40, 30)) == (40, 30)
    assert picons.png_size(b"nie png") is None
    assert picons.provider_logo_bad(make_png(40, 40)) is True
    assert picons.provider_logo_bad(make_png(220, 132)) is False
    assert picons.provider_logo_bad(b"\xff\xd8\xff" + b"\x00" * 10) is False     # nieznany rozmiar = dobre
