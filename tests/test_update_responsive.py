# -*- coding: utf-8 -*-
# 2.1.7: "Aktualizuj kanały" nie zamraza GUI Enigmy (slaby dekoder 02.12: pusty pasek, kolko zajetosci).
# Duze odpowiedzi JSON dekodowane i parsowane kawalkami (bez jednego json.loads/json.dumps dziesiatek MB
# trzymajacego GIL), postep "wczytano N pozycji" i postep porzadkowania kanalow.
# Dane wylacznie syntetyczne: host example.invalid, user testuser, haslo testpass.
from __future__ import annotations

import copy
import gzip
import json
import threading

import pytest

from conftest import TEST_BASE, TEST_PASS, TEST_USER
from PLMaker import cleaner, provider, worker
from PLMaker.model import KIND_LIVE, Channel, Options, ParseError, SourceConfig

# ---------------------------------------------------------------- parse_json_bytes po kawalkach

CASES = [
    b"", b"   \n", b"\xef\xbb\xbf", b"\xef\xbb", b"[]", b" [ ] ", b"[1]", b"[-2.5, 1e5, 12345678901234567890]",
    b"[1,]", b"[,1]", b"[1 2]", b"[1]x", b"[1] \n", b"[1]\xc2\xa0", b"\xc2\xa0[1]", b"[\xc2\xa01]",
    b"\xef\xbb\xbf[1]", b"\xef\xbb\xbf\xef\xbb\xbf[1]", b'"x"', b"{}", b'{"user_info": {"auth": 1}}', b"null",
    b'[{"a": "},{"}, {"b": [{"c": 1}, {"d": 2}]}, {"e": "x\\"},{"}]',
    b'[{"name": "TVN 24 \\ud83d"}, {"ok": "Film \\ud83c\\udfac"}, "\xff\xfe"]',
    b'[{"a": 1}, {"b": 2}, ]', b'[{"a": 1}, {"b": 2}] , [3]', b'[{"a": 1},\n {"b": 2}\n]', b"[[1], [2], 3]",
    b'[{"a": 1}, {"a": 2', b"[true, false, null, \"\xc5\xbc\xc3\xb3\xc5\x82\xc4\x87\"]", b"[" * 5000,
    json.dumps([{"num": i, "name": "PL: Kanał %d" % i, "ids": [i, {"x": "},"}]} for i in range(300)]).encode(),
]


def _ref(data):
    """Dotychczasowa semantyka: decode utf-8-sig/replace, strip, json.loads."""
    text = data.decode("utf-8-sig", errors="replace").strip()
    if not text:
        return ("empty",)
    try:
        return ("ok", json.loads(text))
    except (ValueError, RecursionError):
        return ("bad",)


def _mine(data, on_items=None):
    try:
        return ("ok", provider.parse_json_bytes(data, on_items))
    except ParseError as e:
        return ("empty",) if "Pusta" in str(e) else ("bad",)


@pytest.mark.parametrize("piece", [1, 2, 3, 7, 64, 256 * 1024])
def test_parse_json_pieces_same_as_json_loads(monkeypatch, piece):
    monkeypatch.setattr(provider, "JSON_PIECE", piece)
    for data in CASES:
        assert _mine(data) == _ref(data), data[:80]


def test_big_array_parsed_in_short_c_calls(monkeypatch):
    items = [{"num": i, "name": "PL: Kanał %d ż" % i, "stream_id": 1000 + i, "category_id": str(i % 40),
              "stream_icon": "http://example.invalid/logo/%d.png" % i} for i in range(20000)]
    data = json.dumps(items).encode("utf-8")
    real_loads, real_dec = json.loads, provider._JSON_DECODER
    whole = []
    scans = []

    def loads(s, *a, **k):
        whole.append(len(s))
        return real_loads(s, *a, **k)

    class Spy(object):
        def raw_decode(self, s, idx=0):
            scans.append(len(s) - idx)
            return real_dec.raw_decode(s, idx)

    monkeypatch.setattr(provider.json, "loads", loads)
    monkeypatch.setattr(provider, "_JSON_DECODER", Spy())
    seen = []
    out = provider.parse_json_bytes(data, seen.append)
    assert out == items
    assert not whole                                      # bez json.loads calego tekstu
    assert len(data) > 10 * provider.JSON_PIECE and max(scans) < 3 * provider.JSON_PIECE
    assert len(seen) > 3 and seen[0] >= provider.JSON_YIELD_ITEMS and seen[-1] == len(items)
    assert seen == sorted(set(seen))                      # licznik rosnie paczkami, bez powtorzen
    assert next(iter(out[0])) is next(iter(out[1]))       # klucze wspolne jak w json.loads (pamiec)


def test_http_get_json_reports_items(monkeypatch):
    http = provider.HttpClient(Options.defaults())
    data = json.dumps([{"a": i} for i in range(5000)]).encode("utf-8")
    monkeypatch.setattr(http, "_get_buffer", lambda url, max_bytes: bytearray(data))
    seen = []
    http.on_items = seen.append
    assert len(http.get_json("http://example.invalid/lista.json")) == 5000
    assert seen and seen[0] >= provider.JSON_YIELD_ITEMS and seen[-1] == 5000


def test_cache_put_big_list_in_batches(tmp_path, monkeypatch):
    value = [{"name": "Film %d ł" % i, "id": i, "ok": None} for i in range(3000)]
    cache = provider.DiskCache(str(tmp_path), 3600)
    monkeypatch.setattr(provider, "_now", lambda: 1000.0)
    real = json.dumps
    expected = real({"k": "klucz", "t": 1000, "v": value}, ensure_ascii=False, separators=(",", ":"))
    big = []

    def dumps(obj, *a, **k):
        v = obj.get("v") if isinstance(obj, dict) else obj
        if isinstance(v, list) and len(v) > provider.JSON_DUMP_ITEMS:
            big.append(len(v))
        return real(obj, *a, **k)

    monkeypatch.setattr(provider.json, "dumps", dumps)
    cache.put("klucz", value)
    assert not big                                        # bez json.dumps calej listy naraz
    with open(cache._path("klucz"), "rb") as f:
        assert gzip.decompress(f.read()) == expected.encode("utf-8")      # ten sam plik co dotad
    assert cache.get("klucz") == value


# ---------------------------------------------------------------- postep porzadkowania i etapow

def _live(n):
    return [Channel(name="PL: Kanał %d HD" % i, stream_id=i + 1, source_kind=KIND_LIVE, group_id="1",
                    group="PL| Ogólne", order=i) for i in range(n)]


def _shape(result):
    plans = result[0]
    return [(p.key, p.title, [(c.clean_name, c.stream_id) for c in p.entries]) for p in plans]


def test_process_live_reports_progress_same_result():
    chans = _live(1200)
    calls = []
    a = cleaner.process_live(copy.deepcopy(chans), [("1", "PL| Ogólne")], Options.defaults(), None, None)
    b = cleaner.process_live(chans, [("1", "PL| Ogólne")], Options.defaults(), None, None,
                             progress=lambda d, t: calls.append((d, t)))
    assert calls == [(500, 1200), (1000, 1200)]
    assert _shape(a) == _shape(b) and _shape(b)


def test_tracked_progress_items_text():
    got = []
    tp = worker._TrackedProgress(got.append)
    worker._report(tp, "live", text="Pobieranie listy kanałów")
    tp.bytes_cb()(3 * 1048576)
    tp.items_cb()(2000)
    tp.items_cb()(4000)
    tp.bytes_cb()(1048576)
    assert [p.text for p in got[1:]] == ["Pobieranie listy kanałów – pobrano 3.0 MB",
                                         "Pobieranie listy kanałów – wczytano 2000 pozycji",
                                         "Pobieranie listy kanałów – wczytano 4000 pozycji",
                                         "Pobieranie listy kanałów – pobrano 1.0 MB"]


def test_channels_update_progress_texts(e2root, sync_threads, monkeypatch):
    """Prawdziwy HttpClient (podmienione tylko gniazdo): tekst etapu przed pierwszymi bajtami, licznik
    wczytanych pozycji, postep porzadkowania i zapis listy kanalow."""
    streams = [{"num": i + 1, "name": "PL: Kanał %d HD" % i, "stream_type": "live", "stream_id": 5000 + i,
                "stream_icon": "", "epg_channel_id": "", "added": "1764460800", "category_id": "1",
                "tv_archive": 0} for i in range(1200)]
    routes = {"get_live_categories": [{"category_id": "1", "category_name": "PL| Ogólne", "parent_id": 0}],
              "get_live_streams": streams}
    account = {"user_info": {"auth": 1, "status": "Active", "exp_date": "1999999999"}, "server_info": {}}

    def fake_open(self, url):
        body = account
        for key, value in routes.items():
            if "action=" + key in url:
                body = value
        data = json.dumps(body).encode("utf-8")
        self._local.ctype = "application/json"
        return iter([data[i:i + 4096] for i in range(0, len(data), 4096)])

    monkeypatch.setattr(provider.HttpClient, "_open_requests", fake_open)
    monkeypatch.setattr(provider.HttpClient, "_open_urllib", fake_open)
    monkeypatch.setattr(provider, "JSON_YIELD_ITEMS", 500)
    o = Options.defaults()
    o.epg_enabled = False
    o.picons_enabled = False
    req = worker.UpdateRequest(mode="manual", options=o, scope=worker.SCOPE_CHANNELS,
                               source=SourceConfig(link=TEST_BASE, username=TEST_USER, password=TEST_PASS))
    got = []
    res, _staged = worker.run_pipeline(req, got.append, threading.Event())
    assert res.ok, res.error
    texts = [p.text for p in got]
    assert got[0].stage == "detect" and got[-1].stage == "done"
    first_live = texts.index("Pobieranie listy kanałów")
    assert "Pobieranie listy kanałów – wczytano 1200 pozycji" in texts[first_live:]
    assert "Porządkowanie kanałów: 500 z 1200" in texts and "Porządkowanie kanałów: 1000 z 1200" in texts
    assert texts.index("Zapis wyboru i listy kanałów") < texts.index("Przygotowanie bukietów")
    assert TEST_PASS not in repr(texts)


# ---------------------------------------------------------------- DiskCache: koperta {"k","t","v"} po kawalkach

def _cache_items(n):
    return [{"stream_id": i, "name": "PL: Film %d ż \"cytat\"" % i, "category_id": str(i % 40),
             "info": {"x": "},{", "ids": [i, i + 1]}} for i in range(n)]


@pytest.mark.parametrize("small", [0, 1024 * 1024])
def test_disk_cache_envelope_same_as_json_loads(tmp_path, monkeypatch, small):
    """Odczyt cache kawalkami daje to samo co dawne json.loads calego pliku (tez stare pliki ze spacjami)."""
    monkeypatch.setattr(provider, "_CACHE_SMALL", small)
    c = provider.DiskCache(str(tmp_path), 3600)
    keys = ["plplayer|h|abc|get_vod_streams|", 'klucz "z" cudzysłowem \\ i ąę', "k[1]"]
    values = [[], [1], _cache_items(499), _cache_items(501), {"a": [1, 2]}, "x", None]
    for key in keys:
        for v in values:
            c.put(key, v)
            assert c.get_with_age(key)[0] == v and c.get(key) == v
            raw = gzip.decompress(open(c._path(key), "rb").read())
            assert provider._cache_load(raw) == json.loads(raw.decode("utf-8"))
    old = json.dumps({"k": keys[0], "t": provider._now(), "v": _cache_items(600)}).encode("utf-8")   # spacje
    with open(c._path(keys[0]), "wb") as f:
        f.write(gzip.compress(old))
    assert c.get_with_age(keys[0])[0] == _cache_items(600)
    other = json.dumps({"t": provider._now(), "v": [1, 2], "k": keys[0]}).encode("utf-8")       # inna kolejnosc
    with open(c._path(keys[0]), "wb") as f:
        f.write(gzip.compress(other))
    assert c.get(keys[0]) == [1, 2]


@pytest.mark.parametrize("tail", [b"]x}", b"]", b"]}}", b"] } x", b"]}]"])
def test_disk_cache_broken_tail(tmp_path, monkeypatch, tail):
    monkeypatch.setattr(provider, "_CACHE_SMALL", 0)
    c = provider.DiskCache(str(tmp_path), 3600)
    c.put("k", _cache_items(600))
    raw = gzip.decompress(open(c._path("k"), "rb").read())
    assert raw.endswith(b"]}")
    with open(c._path("k"), "wb") as f:
        f.write(gzip.compress(raw[:-2] + tail))
    assert c.get_with_age("k") == (None, 0)
    assert c.get("k") is None


def test_disk_cache_big_catalogue_without_whole_json_loads(tmp_path, monkeypatch):
    """Caly katalog (88 tys. filmow) z cache bez jednego json.loads/raw_decode > 1 MB - GIL dla GUI."""
    items = [{"num": i, "name": "PL: Film %d" % i, "stream_id": 5000 + i, "category_id": str(i % 90),
              "stream_icon": "http://example.invalid/p/%d.jpg" % i, "rating": "7.1"} for i in range(88000)]
    c = provider.DiskCache(str(tmp_path), 3600)
    c.put("vod", items)
    real_loads, real_dec = json.loads, provider._JSON_DECODER

    def loads(s, *a, **k):
        assert len(s) <= 1048576, len(s)
        return real_loads(s, *a, **k)

    class Guard(object):
        def raw_decode(self, s, idx=0):
            assert len(s) - idx <= 1048576, len(s) - idx
            return real_dec.raw_decode(s, idx)

    monkeypatch.setattr(provider.json, "loads", loads)
    monkeypatch.setattr(provider, "_JSON_DECODER", Guard())
    val, age = c.get_with_age("vod")
    assert age < 60 and len(val) == 88000 and val[-1] == items[-1]
    assert c.get("vod")[0] == items[0]
