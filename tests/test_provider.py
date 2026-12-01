# -*- coding: utf-8 -*-
# PLMaker - testy provider.py (dane syntetyczne: example.invalid / testuser / testpass)
from __future__ import annotations

import gzip
import http.server
import json
import os
import threading
import types

import pytest

from conftest import TEST_BASE, TEST_PASS, TEST_USER, FakeHttp, data_path
from PLMaker import log, provider
from PLMaker.model import (AuthError, CancelledError, Category, FetchError, KIND_EPISODE, KIND_LIVE,
                           KIND_VOD, Options, ParseError, SeriesInfo, SourceError, SourceInfo)


# ====================================================================== detect_source

def test_detect_get_php_mpegts(secrets):
    s = provider.detect_source("http://example.invalid:8080/get.php?username=testuser&password=testpass"
                               "&type=m3u_plus&output=mpegts")
    assert s.kind == "xtream"
    assert s.base_url == "http://example.invalid:8080"
    assert s.host == "example.invalid"
    assert (s.username, s.password) == (TEST_USER, TEST_PASS)
    assert s.output == "ts"


def test_detect_get_php_hls():
    s = provider.detect_source("http://example.invalid:8080/get.php?username=testuser&password=testpass&output=hls")
    assert s.output == "m3u8"


def test_detect_player_api():
    s = provider.detect_source("https://example.invalid/player_api.php?username=testuser&password=testpass")
    assert s.kind == "xtream"
    assert s.base_url == "https://example.invalid"
    assert s.username == TEST_USER


def test_detect_host_with_login():
    s = provider.detect_source("http://example.invalid:8080/", TEST_USER, TEST_PASS)
    assert s.kind == "xtream" and s.base_url == "http://example.invalid:8080"
    assert s.password == TEST_PASS


def test_detect_host_without_login_is_error():
    with pytest.raises(SourceError):
        provider.detect_source("http://example.invalid:8080")


def test_detect_host_user_pass_path():
    s = provider.detect_source("http://example.invalid:8080/testuser/testpass")
    assert s.kind == "xtream"
    assert (s.username, s.password) == (TEST_USER, TEST_PASS)


def test_args_override_link_credentials():
    s = provider.detect_source("http://example.invalid/get.php?username=old&password=oldpw", "testuser", "testpass")
    assert (s.username, s.password) == (TEST_USER, TEST_PASS)


def test_detect_local_file(tmp_path):
    p = tmp_path / "lista.m3u"
    p.write_text("#EXTM3U\n", encoding="utf-8")
    s = provider.detect_source(str(p))
    assert s.kind == "m3u_file" and s.file_path == str(p)
    s2 = provider.detect_source(p.as_uri())
    assert s2.kind == "m3u_file" and os.path.samefile(s2.file_path, str(p))


def test_detect_missing_local_file(tmp_path):
    with pytest.raises(SourceError):
        provider.detect_source(str(tmp_path / "brak.m3u"))


def test_detect_m3u_url():
    s = provider.detect_source("https://lists.example.invalid/moja/lista.m3u")
    assert s.kind == "m3u_url"
    assert s.m3u_url == "https://lists.example.invalid/moja/lista.m3u"
    assert s.hidden_xtream is False


def test_detect_without_scheme():
    s = provider.detect_source("example.invalid:8080/get.php?username=testuser&password=testpass")
    assert s.kind == "xtream" and s.base_url == "http://example.invalid:8080"


@pytest.mark.parametrize("bad", ["", "   ", "ala ma kota", "http://", "javascript:alert(1)", "http://exa mple/x",
                                 "http://example.invalid:99999/get.php", "mailto:someone@example.invalid"])
def test_detect_garbage(bad):
    with pytest.raises(SourceError):
        provider.detect_source(bad)


def test_detect_registers_secrets():
    log.clear_secrets()
    try:
        provider.detect_source("http://example.invalid:8080", "panelusr", "S3cr3t!x")
        assert "S3cr3t!x" not in log.mask("blad: S3cr3t!x panelusr")
        assert "panelusr" not in log.mask("blad: S3cr3t!x panelusr")
    finally:
        log.clear_secrets()


def test_source_repr_masked():
    s = provider.detect_source("http://example.invalid:8080", TEST_USER, TEST_PASS)
    text = repr(s) + s.masked()
    assert TEST_PASS not in text and TEST_USER not in text


# ====================================================================== URL-e

@pytest.mark.parametrize("url,expected", [
    ("http://example.invalid:8080/live/testuser/testpass/123.ts", ("http://example.invalid:8080", 123, KIND_LIVE)),
    ("http://example.invalid:8080/movie/testuser/testpass/55.mkv", ("http://example.invalid:8080", 55, KIND_VOD)),
    ("http://example.invalid:8080/series/testuser/testpass/77.mp4",
     ("http://example.invalid:8080", 77, KIND_EPISODE)),
    ("http://example.invalid:8080/testuser/testpass/1001", ("http://example.invalid:8080", 1001, KIND_LIVE)),
])
def test_detect_hidden_xtream(url, expected):
    hx = provider.detect_hidden_xtream(url)
    assert hx is not None
    assert (hx[0], hx[3], hx[4]) == expected
    assert (hx[1], hx[2]) == (TEST_USER, TEST_PASS)


@pytest.mark.parametrize("url", ["http://cdn.example.invalid/hls/test/index.m3u8",
                                 "http://example.invalid/a/b/c/d/e.ts", "ftp://example.invalid/u/p/1",
                                 "http://example.invalid/vod/film.mp4", "nonsense"])
def test_detect_hidden_xtream_negative(url):
    assert provider.detect_hidden_xtream(url) is None


def test_make_url_encodes_special_chars():
    s = SourceInfo(kind="xtream", base_url="http://example.invalid:8080", host="example.invalid",
                   username="test user", password="p@ss/w:rd&x?#%")
    url = provider.make_url(s, KIND_LIVE, 5)
    assert url == "http://example.invalid:8080/live/test%20user/p%40ss%2Fw%3Ard%26x%3F%23%25/5.ts"
    assert provider.make_url(s, KIND_VOD, 7, "mkv").endswith("/movie/test%20user/p%40ss%2Fw%3Ard%26x%3F%23%25/7.mkv")
    assert "/series/" in provider.make_url(s, KIND_EPISODE, 9, ".mp4")
    assert provider.make_url(s, KIND_EPISODE, 9, ".mp4").endswith("/9.mp4")
    s.output = "m3u8"
    assert provider.make_url(s, KIND_LIVE, 5).endswith("/5.m3u8")


def test_api_xmltv_m3u_urls(xtream_source):
    u = provider.api_url(xtream_source, "get_series_info", series_id=3)
    assert u == ("http://example.invalid:8080/player_api.php?username=testuser&password=testpass"
                 "&action=get_series_info&series_id=3")
    assert provider.api_url(xtream_source).endswith("player_api.php?username=testuser&password=testpass")
    assert provider.xmltv_url(xtream_source).endswith("/xmltv.php?username=testuser&password=testpass")
    assert "type=m3u_plus" in provider.m3u_plus_url(xtream_source)


@pytest.mark.parametrize("url,group,name,kind", [
    ("http://h/series/u/p/1.mkv", "", "", KIND_EPISODE),
    ("http://h/movie/u/p/1.mp4", "", "", KIND_VOD),
    ("http://h/live/u/p/1.ts", "", "", KIND_LIVE),
    ("http://h/u/p/1", "", "", KIND_LIVE),
    ("http://h/stream/index.m3u8", "", "", KIND_LIVE),
    ("http://h/stream/manifest.mpd", "", "", KIND_LIVE),
    ("http://h/vod/film.mp4", "FILMY", "Film", KIND_VOD),
    ("http://h/vod/x.mkv", "SERIAL PL", "Cos", KIND_EPISODE),
    ("http://h/vod/x.avi", "", "Serial S01E02", KIND_EPISODE),
    ("http://h/radio", "", "", KIND_LIVE),
])
def test_classify_url(url, group, name, kind):
    assert provider.classify_url(url, group, name) == kind


# ====================================================================== M3U

def _sample_lines():
    with open(data_path("m3u_plus_sample.m3u"), "rb") as f:
        raw = f.read()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw
    return list(provider._iter_text_lines([raw]))


def test_parse_m3u_sample():
    items = list(provider.parse_m3u_lines(_sample_lines()))
    by_name = {c.name: c for c in items}
    # BOM i CRLF nie psuja pierwszej pozycji
    assert items[0].name == "### PL| INFORMACYJNE ###"
    tvn = by_name["PL TVN24 HD"]
    assert tvn.epg_id == "TVN24.pl" and tvn.group == "PL| INFORMACYJNE" and tvn.stream_id == 1001
    assert tvn.logo_url == "http://example.invalid/logo/tvn24.png" and tvn.tv_archive == 1
    assert not tvn.stream_url.endswith("\r")
    # przecinek w group-title i w nazwie; logo data: odrzucone
    polsat = by_name["PL POLSAT, HD"]
    assert polsat.group == "PL| OGOLNE, HD" and polsat.logo_url == ""
    # fallback na tvg-name
    assert "PL VIP AlLE INO+ RAW" in by_name
    # #EXTGRP
    assert by_name["PL TVP3 RZESZOW"].group == "PL| REGIONALNE"
    assert by_name["PL RMF FM"].is_radio is True
    # VOD
    film = by_name["Film, ktory ma przecinek (2019)"]
    assert film.source_kind == KIND_VOD and film.year == 2019 and film.container_ext == "mp4"
    assert film.group == "VOD | PL LEKTOR" and film.stream_id == 2001
    assert by_name["Film Z CDN (2020)"].source_kind == KIND_VOD
    # odcinki
    e2 = by_name["Serial Testowy S01 E02"]
    assert e2.source_kind == KIND_EPISODE and (e2.season, e2.episode) == (1, 2)
    assert e2.series_name == "Serial Testowy" and e2.series_id is None
    inny = by_name["Inny Serial - S02E05 - Finał"]
    assert inny.source_kind == KIND_EPISODE and (inny.season, inny.episode) == (2, 5)
    assert inny.series_name == "Inny Serial" and inny.stream_id is None
    hls = by_name["PL TEST HLS"]
    assert hls.source_kind == KIND_LIVE and hls.stream_id is None
    # kolejnosc i licznik
    assert [c.order for c in items] == list(range(len(items)))
    assert len(items) == 19


def test_parse_m3u_is_generator_and_accept_rejects_before_creation(monkeypatch):
    created = []
    real = provider.Channel

    def counting(*a, **k):
        ch = real(*a, **k)
        created.append(ch)
        return ch

    monkeypatch.setattr(provider, "Channel", counting)
    calls = []

    def accept(kind, group):
        calls.append((kind, group))
        return kind == KIND_VOD

    gen = provider.parse_m3u_lines(_sample_lines(), accept)
    assert isinstance(gen, types.GeneratorType)
    assert created == []          # nic nie przetworzono przed iteracja
    out = list(gen)
    assert len(out) == 3 and all(c.source_kind == KIND_VOD for c in out)
    assert len(created) == 3      # odrzucone wpisy nie tworza Channel
    assert len(calls) == 19
    assert [c.order for c in out] == [0, 1, 2]


def test_parse_m3u_edge_cases():
    lines = [
        "#EXTM3U",
        '#EXTINF:-1 tvg-name="Fallback",',
        "",
        "http://h/live/u/p/1.ts",
        "http://h/bez/extinf.ts",
        '#EXTINF:-1,Bez atrybutow, z przecinkiem',
        "#EXTVLCOPT:network-caching=1000",
        "http://h/live/u/p/2.ts",
        '#EXTINF:-1 tvg-name="",',
        "http://h/live/u/p/3.ts",
        '#EXTINF:0 group-title="G",Ostatni bez URL',
    ]
    out = list(provider.parse_m3u_lines(lines))
    assert [c.name for c in out] == ["Fallback", "Bez atrybutow, z przecinkiem"]
    assert out[1].stream_id == 2


def test_iter_text_lines_gzip_and_split_chunks():
    payload = "﻿#EXTM3U\r\nlinia ąę\r\nostatnia".encode("utf-8")
    gz = gzip.compress(payload)
    chunks = [gz[i:i + 3] for i in range(0, len(gz), 3)]
    assert list(provider._iter_text_lines(chunks)) == ["#EXTM3U", "linia ąę", "ostatnia"]
    raw_chunks = [payload[i:i + 1] for i in range(len(payload))]
    assert list(provider._iter_text_lines(raw_chunks)) == ["#EXTM3U", "linia ąę", "ostatnia"]


# ====================================================================== Xtream

def test_account_ok(fake_http, xtream_source):
    acc = provider.XtreamClient(xtream_source, fake_http).account_info()
    assert acc.auth is True and acc.status == "Active"
    assert acc.exp_date == 1893456000 and acc.max_connections == 2 and acc.active_cons == 0


def test_account_expired(fake_http, xtream_source):
    fake_http.add(r"player_api\.php\?username=[^&]*&password=[^&]*$", "xtream_account_expired.json")
    with pytest.raises(AuthError) as ei:
        provider.XtreamClient(xtream_source, fake_http).account_info()
    assert "wygaslo" in str(ei.value)


def test_account_auth_zero(fake_http, xtream_source):
    fake_http.add(r"player_api\.php\?username=[^&]*&password=[^&]*$", {"user_info": {"auth": 0}})
    with pytest.raises(AuthError):
        provider.XtreamClient(xtream_source, fake_http).account_info()


def test_account_not_xtream(fake_http, xtream_source):
    fake_http.add(r"player_api\.php\?username=[^&]*&password=[^&]*$", {"hello": "world"})
    with pytest.raises(ParseError):
        provider.XtreamClient(xtream_source, fake_http).account_info()


def test_live_streams_missing_fields_and_radio(fake_http, xtream_source, secrets):
    client = provider.XtreamClient(xtream_source, fake_http)
    chans = client.live_streams()
    names = [c.name for c in chans]
    assert "PL BEZ ID" not in names and "PL ZLE ID" not in names and "" not in names
    assert "PL TVP INFO HD" in names and "PL CANAL+ SPORT HD" in names
    assert len(chans) == 14
    by = {c.name: c for c in chans}
    assert by["PL TVP INFO HD"].stream_id == 1012 and by["PL TVP INFO HD"].group == ""
    assert by["PL CANAL+ SPORT HD"].group == "PL| SPORT"      # z category_ids
    assert by["PL RMF FM"].is_radio is True and by["PL TVN24 HD"].is_radio is False
    assert by["PL TVN24 HD"].group == "PL| INFORMACYJNE" and by["PL TVN24 HD"].epg_id == "TVN24.pl"
    assert by["PL POLSAT HD"].custom_sid == ":0:1:1A:2B:3C:0:0:0:0:"
    assert by["PL TVN24 HD"].stream_url == "http://example.invalid:8080/live/testuser/testpass/1001.ts"
    assert [c.order for c in chans] == list(range(14))
    assert TEST_PASS not in repr(chans)
    assert fake_http.count("get_live_categories") == 1


def test_vod_streams(fake_http, xtream_source):
    client = provider.XtreamClient(xtream_source, fake_http)
    cats = client.vod_categories()
    assert [c.category_id for c in cats] == ["10", "11", "12", "13"] and cats[0].kind == KIND_VOD
    items = client.vod_streams("10")
    assert [c.stream_id for c in items] == [2001, 2002, 2003]
    by = {c.stream_id: c for c in items}
    assert by[2001].container_ext == "mkv" and by[2001].year == 2019 and by[2001].added == 1700000100
    assert by[2003].year == 2021 and by[2003].container_ext == "avi"
    assert by[2001].group == "PL| FILMY LEKTOR" and by[2001].source_kind == KIND_VOD
    assert by[2001].stream_url.endswith("/movie/testuser/testpass/2001.mkv")
    k = client.vod_streams("11")
    assert [c.container_ext for c in k] == ["mp4", "mp4"]       # brak rozszerzenia -> mp4


def test_series_list_and_info(fake_http, xtream_source):
    client = provider.XtreamClient(xtream_source, fake_http)
    cats = client.series_categories()
    assert cats[0].kind == "series"
    lst = client.series_list("20")
    assert [s.series_id for s in lst] == [1, 2, 3]
    assert lst[0].group == "PL| SERIALE" and lst[0].year == 2020 and lst[0].added == 1700000500
    assert lst[1].year == 2021 and lst[2].year == 2019
    eps = client.series_info(1)                        # episodes jako dict
    assert [(e.season, e.episode, e.stream_id) for e in eps] == [(1, 1, 101), (1, 2, 102), (2, 1, 201)]
    assert all(e.source_kind == KIND_EPISODE and e.series_id == 1 for e in eps)
    assert eps[0].series_name == "Serial Pierwszy" and eps[0].container_ext == "mkv"
    assert eps[0].stream_url == "http://example.invalid:8080/series/testuser/testpass/101.mkv"
    eps2 = client.series_info(2)                       # episodes jako lista
    assert [(e.season, e.episode, e.stream_id) for e in eps2] == [(1, 1, 301), (1, 2, 302)]
    assert eps2[0].container_ext == "mp4"
    with pytest.raises(ParseError):
        client.series_info(3)


def test_parse_series_info_variants(xtream_source):
    assert provider.parse_series_info([], xtream_source, 5) == []
    assert provider.parse_series_info({"info": {}, "episodes": None}, xtream_source, 5) == []
    eps = provider.parse_series_info({"episodes": [[{"id": 9, "title": "X S03E04"}]]}, xtream_source, 5, "X")
    assert (eps[0].season, eps[0].episode) == (3, 4)
    with pytest.raises(ParseError):
        provider.parse_series_info("zle", xtream_source, 5)


# ====================================================================== fetch_*

def test_fetch_live_xtream(fake_http, xtream_source):
    progress = []
    chans = provider.fetch_live(xtream_source, fake_http, progress=progress.append)
    assert len(chans) == 14
    assert fake_http.count(r"player_api\.php\?username=[^&]*&password=[^&]*$") == 1   # account_info
    assert progress and progress[-1].stage == "live"


def test_fetch_live_stream_format_option(fake_http, xtream_source):
    fake_http.options.stream_format = "m3u8"
    chans = provider.fetch_live(xtream_source, fake_http)
    assert chans[0].stream_url.endswith(".m3u8")


def test_fetch_live_m3u_hidden_xtream_switches_to_api(fake_http):
    src = provider.detect_source("http://lists.example.invalid/playlist.m3u")
    fake_http.add(r"lists\.example\.invalid/playlist\.m3u", "m3u_plus_sample.m3u")
    chans = provider.fetch_live(src, fake_http)
    assert src.hidden_xtream is True
    assert src.base_url == "http://example.invalid:8080" and src.username == TEST_USER
    assert len(chans) == 14                        # z API, nie z M3U
    assert fake_http.count("get_live_streams") == 1


def test_fetch_live_m3u_hidden_xtream_api_fails_falls_back(fake_http):
    src = provider.detect_source("http://lists.example.invalid/playlist.m3u")
    fake_http.add(r"lists\.example\.invalid/playlist\.m3u", "m3u_plus_sample.m3u")
    fake_http.add(r"player_api\.php", FetchError("Serwer nie ma takiego zasobu (HTTP 404).", "", 404))
    chans = provider.fetch_live(src, fake_http)
    assert src.hidden_xtream is False
    assert all(c.source_kind == KIND_LIVE for c in chans)
    assert len(chans) == 13
    assert fake_http.count(r"playlist\.m3u") == 2


def test_fetch_live_m3u_file(tmp_path, fake_http):
    p = tmp_path / "l.m3u.gz"
    with open(data_path("m3u_plus_sample.m3u"), "rb") as f:
        p.write_bytes(gzip.compress(f.read()))
    src = provider.detect_source(str(p))
    chans = provider.fetch_live(src, fake_http)
    assert len(chans) == 13 and fake_http.request_count == 0


def test_fetch_m3u_one_pass(fake_http):
    src = provider.detect_source("http://lists.example.invalid/playlist.m3u")
    fake_http.add(r"lists\.example\.invalid/playlist\.m3u", "m3u_plus_sample.m3u")
    res = provider.fetch_m3u(src, fake_http, lambda kind, group: True)
    assert (len(res["live"]), len(res["vod"]), len(res["episode"])) == (13, 3, 3)
    res2 = provider.fetch_m3u(src, fake_http, lambda kind, group: kind != KIND_LIVE)
    assert res2["live"] == []


def test_fetch_m3u_cancel(fake_http):
    src = provider.detect_source("http://lists.example.invalid/playlist.m3u")
    fake_http.add(r"lists\.example\.invalid/playlist\.m3u", "m3u_plus_sample.m3u")
    ev = threading.Event()
    ev.set()
    with pytest.raises(CancelledError):
        provider.fetch_m3u(src, fake_http, lambda k, g: True, cancel=ev)


def test_fetch_vod_skips_failed_category(fake_http, xtream_source):
    client = provider.XtreamClient(xtream_source, fake_http)
    fake_http.add(r"get_vod_streams&category_id=11", FetchError("Serwer zwrocil blad HTTP 500.", "", 500))
    cats = [Category("10", "PL| FILMY LEKTOR", KIND_VOD), Category("11", "PL| KOMEDIE", KIND_VOD)]
    gen = provider.fetch_vod(client, cats)
    assert isinstance(gen, types.GeneratorType)
    items = list(gen)
    assert [c.stream_id for c in items] == [2001, 2002, 2003]


def test_fetch_vod_all_failed_raises(fake_http, xtream_source):
    client = provider.XtreamClient(xtream_source, fake_http)
    fake_http.add(r"get_vod_streams", FetchError("Serwer zwrocil blad HTTP 500.", "", 500))
    with pytest.raises(FetchError):
        list(provider.fetch_vod(client, [Category("10", "A", KIND_VOD)]))


def test_fetch_series_catalog(fake_http, xtream_source):
    client = provider.XtreamClient(xtream_source, fake_http)
    cats = client.series_categories()
    lst = provider.fetch_series_catalog(client, cats)
    assert [s.series_id for s in lst] == [1, 2, 3, 4]
    assert lst[3].group == "EN| SERIES"


def _series(ids):
    return [SeriesInfo(series_id=i, name="Serial %d" % i, group="PL| SERIALE", group_id="20") for i in ids]


def test_fetch_series_episodes_error_isolated(fake_http, xtream_source, tmp_path):
    client = provider.XtreamClient(xtream_source, fake_http)
    cache = provider.DiskCache(str(tmp_path / "cache"), 3600)
    progress = []
    out = list(provider.fetch_series_episodes(client, _series([1, 3, 2]), cache, threads=3, pause_ms=0,
                                              progress=progress.append))
    assert [info.series_id for info, _r in out] == [1, 3, 2]        # kolejnosc wejscia
    assert isinstance(out[0][1], list) and len(out[0][1]) == 3
    assert isinstance(out[1][1], ParseError)
    assert isinstance(out[2][1], list) and [e.stream_id for e in out[2][1]] == [301, 302]
    assert out[0][1][0].series_name == "Serial 1" and out[0][1][0].group == "PL| SERIALE"
    assert progress[-1].done == 3 and progress[-1].total == 3


def test_fetch_series_episodes_cache_hit_and_ttl(fake_http, xtream_source, tmp_path, monkeypatch):
    client = provider.XtreamClient(xtream_source, fake_http)
    cache = provider.DiskCache(str(tmp_path / "cache"), 3600)
    list(provider.fetch_series_episodes(client, _series([1, 2]), cache, threads=2, pause_ms=0))
    assert fake_http.count("get_series_info") == 2
    # cache hit -> brak zapytan
    again = list(provider.fetch_series_episodes(client, _series([1, 2]), cache, threads=2, pause_ms=0))
    assert fake_http.count("get_series_info") == 2
    assert len(again[0][1]) == 3
    # klucze cache bez loginu/hasla
    for name in os.listdir(str(tmp_path / "cache")):
        with open(os.path.join(str(tmp_path / "cache"), name), "rb") as f:
            payload = gzip.decompress(f.read()).decode("utf-8")
        key = json.loads(payload)["k"]
        assert key.startswith("series_info:example.invalid:")
        assert TEST_USER not in key and TEST_PASS not in key
    # TTL wygasa
    real_now = provider._now()
    monkeypatch.setattr(provider, "_now", lambda: real_now + 7200)
    list(provider.fetch_series_episodes(client, _series([1]), cache, threads=1, pause_ms=0))
    assert fake_http.count("get_series_info") == 3


def test_fetch_series_episodes_cancel(fake_http, xtream_source, tmp_path):
    client = provider.XtreamClient(xtream_source, fake_http)
    ev = threading.Event()
    gen = provider.fetch_series_episodes(client, _series([1, 2, 1, 2]), None, threads=1, pause_ms=0, cancel=ev)
    first = next(gen)
    assert first[0].series_id == 1
    ev.set()
    with pytest.raises(CancelledError):
        list(gen)


def test_fetch_series_episodes_pause(fake_http, xtream_source, monkeypatch):
    waits = []
    monkeypatch.setattr(provider, "_backoff_wait", lambda cancel, s: waits.append(s))
    client = provider.XtreamClient(xtream_source, fake_http)
    list(provider.fetch_series_episodes(client, _series([1, 2]), None, threads=2, pause_ms=250))
    assert waits == [0.25, 0.25]


# ====================================================================== DiskCache

def test_disk_cache_roundtrip(tmp_path, monkeypatch):
    c = provider.DiskCache(str(tmp_path / "c"), 60)
    assert c.get("k1") is None
    c.put("k1", {"a": [1, 2, "ą"]})
    assert c.get("k1") == {"a": [1, 2, "ą"]}
    files = os.listdir(str(tmp_path / "c"))
    assert len(files) == 1 and files[0].endswith(".json.gz") and "k1" not in files[0]
    if os.name == "posix":
        assert os.stat(str(tmp_path / "c" / files[0])).st_mode & 0o777 == 0o600
    # uszkodzony plik -> None
    with open(str(tmp_path / "c" / files[0]), "wb") as f:
        f.write(b"not gzip")
    assert c.get("k1") is None
    c.put("k2", 1)
    c.put("k3", 2)
    real_now = provider._now()
    monkeypatch.setattr(provider, "_now", lambda: real_now + 3600)
    assert c.get("k2") is None
    assert c.purge_expired() == 2
    monkeypatch.setattr(provider, "_now", lambda: real_now)
    c.put("k4", 4)
    c.put("k5", 5)
    assert c.purge_expired(max_files=1) == 1
    assert c.clear() == 1


# ====================================================================== HttpClient (urllib, lokalny serwer)

class _Handler(http.server.BaseHTTPRequestHandler):
    routes = {}
    hits = {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path
        _Handler.hits[path] = _Handler.hits.get(path, 0) + 1
        self.headers_seen = dict(self.headers)
        route = _Handler.routes.get(path.split("?")[0])
        if route is None:
            self.send_response(404)
            self.end_headers()
            return
        status, headers, body = route(self) if callable(route) else route
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def http_server():
    _Handler.routes = {}
    _Handler.hits = {}
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    yield base, _Handler
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def urllib_client(monkeypatch):
    monkeypatch.setattr(provider, "requests", None)
    monkeypatch.setattr(provider, "_backoff_wait", lambda cancel, s: None)
    opts = Options.defaults()
    opts.timeout_connect, opts.timeout_read, opts.retries = 3, 5, 2
    return provider.HttpClient(opts)


def test_http_urllib_json_gzip(http_server, urllib_client):
    base, h = http_server
    body = gzip.compress(json.dumps({"ok": True, "txt": "ą"}).encode("utf-8"))
    h.routes["/player_api.php"] = (200, {"Content-Encoding": "gzip", "Content-Type": "application/json"}, body)
    data = urllib_client.get_json(base + "/player_api.php?username=testuser&password=testpass")
    assert data == {"ok": True, "txt": "ą"}


def test_http_urllib_user_agent(http_server, urllib_client):
    base, h = http_server
    seen = {}

    def route(handler):
        seen["ua"] = handler.headers.get("User-Agent")
        return 200, {}, b"[]"
    h.routes["/x"] = route
    urllib_client.get_bytes(base + "/x")
    assert seen["ua"] == "VLC/3.0.21 LibVLC/3.0.21"


def test_http_urllib_404_and_masking(http_server, urllib_client, secrets):
    base, h = http_server
    with pytest.raises(FetchError) as ei:
        urllib_client.get_bytes(base + "/live/testuser/testpass/1.ts")
    assert ei.value.status == 404
    assert TEST_PASS not in str(ei.value) and TEST_PASS not in ei.value.url_masked
    assert h.hits["/live/testuser/testpass/1.ts"] == 1          # 404 bez ponowien


def test_http_urllib_401_no_retry(http_server, urllib_client):
    base, h = http_server
    h.routes["/auth"] = (401, {}, b"no")
    with pytest.raises(AuthError):
        urllib_client.get_bytes(base + "/auth")
    assert h.hits["/auth"] == 1


def test_http_urllib_retry_5xx(http_server, urllib_client):
    base, h = http_server
    state = {"n": 0}

    def flaky(handler):
        state["n"] += 1
        if state["n"] < 3:
            return 503, {}, b"busy"
        return 200, {}, b"OK"
    h.routes["/flaky"] = flaky
    assert urllib_client.get_bytes(base + "/flaky") == b"OK"
    assert h.hits["/flaky"] == 3
    state["n"] = -10
    with pytest.raises(FetchError) as ei:
        urllib_client.get_bytes(base + "/flaky")
    assert ei.value.status == 503 and h.hits["/flaky"] == 6       # 1 + retries(2)


def test_http_urllib_max_bytes_and_parse_error(http_server, urllib_client):
    base, h = http_server
    h.routes["/big"] = (200, {}, b"x" * 5000)
    with pytest.raises(FetchError):
        urllib_client.get_bytes(base + "/big", max_bytes=1000)
    h.routes["/html"] = (200, {}, b"<html>blad</html>")
    with pytest.raises(ParseError):
        urllib_client.get_json(base + "/html")


def test_http_urllib_iter_lines_gz_magic(http_server, urllib_client):
    base, h = http_server
    with open(data_path("m3u_plus_sample.m3u"), "rb") as f:
        raw = f.read()
    h.routes["/list.m3u.gz"] = (200, {}, gzip.compress(raw))
    lines = list(urllib_client.iter_lines(base + "/list.m3u.gz"))
    assert lines[0].startswith("#EXTM3U") and not any(ln.endswith("\r") for ln in lines)
    items = list(provider.parse_m3u_lines(lines))
    assert len(items) == 19


def test_http_urllib_download_to_file(http_server, urllib_client, tmp_path):
    base, h = http_server
    h.routes["/f.bin"] = (200, {}, b"\x89PNG\r\n\x1a\n" + b"0" * 100)
    dest = str(tmp_path / "sub" / "f.bin")
    assert urllib_client.download_to_file(base + "/f.bin", dest) == dest
    with open(dest, "rb") as f:
        assert f.read().startswith(b"\x89PNG")
    with pytest.raises(FetchError):
        urllib_client.download_to_file(base + "/f.bin", str(tmp_path / "g.bin"), max_bytes=10)
    assert not os.path.exists(str(tmp_path / "g.bin"))
    assert not [n for n in os.listdir(str(tmp_path)) if ".part." in n]


def test_http_urllib_connection_refused(urllib_client):
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    with pytest.raises(FetchError) as ei:
        urllib_client.get_bytes("http://127.0.0.1:%d/live/testuser/testpass/1.ts" % port)
    assert "testpass" not in str(ei.value)


def test_http_cancel(http_server, urllib_client):
    base, h = http_server
    h.routes["/x"] = (200, {}, b"abc")
    ev = threading.Event()
    ev.set()
    urllib_client.cancel = ev
    with pytest.raises(CancelledError):
        urllib_client.get_bytes(base + "/x")


def test_xtream_end_to_end_over_urllib(http_server, urllib_client):
    """XtreamClient + prawdziwy HttpClient (urllib) na lokalnym serwerze."""
    base, h = http_server

    def api(handler):
        q = handler.path.split("?", 1)[1]
        if "action=get_live_categories" in q:
            name = "xtream_live_categories.json"
        elif "action=get_live_streams" in q:
            name = "xtream_live_streams.json"
        else:
            name = "xtream_account_ok.json"
        with open(data_path(name), "rb") as f:
            return 200, {"Content-Type": "application/json"}, f.read()
    h.routes["/player_api.php"] = api
    src = provider.detect_source(base, TEST_USER, TEST_PASS)
    chans = provider.fetch_live(src, urllib_client)
    assert len(chans) == 14
    assert chans[1].stream_url.startswith(base + "/live/testuser/testpass/")


def test_fake_http_counts(fake_http):
    assert isinstance(fake_http, FakeHttp)
    fake_http.get_bytes(TEST_BASE + "/player_api.php?username=testuser&password=testpass")
    assert fake_http.count() == 1


# ====================================================================== poprawki po przegladach

def test_to_str_strips_lone_surrogates():
    data = provider.parse_json_bytes(b'{"name": "TVN 24 \\ud83d", "ok": "Film \\ud83c\\udfac"}')
    assert provider._to_str(data["name"]) == "TVN 24"
    assert provider._to_str(data["ok"]) == "Film \U0001F3AC"           # poprawna para zostaje


def test_ftp_link_rejected():
    with pytest.raises(SourceError):
        provider.detect_source("ftp://example.invalid/lista.m3u")


def test_iter_text_lines_limits_and_stream_detection():
    with pytest.raises(ParseError):
        list(provider._iter_text_lines([b"#EXTM3U\n" + b"x" * 5000], max_bytes=1000))
    with pytest.raises(FetchError):
        list(provider._iter_text_lines([b"#EXTM3U\n", b"a\n"], deadline=1.0))       # termin juz minal
    ts = (b"\x47" + b"\x00" * 187) * 4
    with pytest.raises(ParseError):
        list(provider._iter_text_lines([ts]))


def test_m3u_link_token_masked():
    link = "http://example.invalid:8080/playlist/AbCd1234TokenXyz/m3u_plus?key=Sekret987654"
    s = provider.detect_source(link)
    assert s.kind == "m3u_url"
    shown = s.masked()
    assert "AbCd1234TokenXyz" not in shown and "Sekret987654" not in shown and "example.invalid" in shown
    msg = log.mask("Max retries exceeded with url: /playlist/AbCd1234TokenXyz/m3u_plus?key=Sekret987654 (x)")
    assert "AbCd1234TokenXyz" not in msg and "Sekret987654" not in msg
    assert log.mask_link("http://example.invalid/lista.m3u") == "http://example.invalid/lista.m3u"


def test_empty_series_info_not_cached(fake_http, xtream_source, tmp_path):
    fake_http.add(r"get_series_info", {})
    client = provider.XtreamClient(xtream_source, fake_http)
    cache = provider.DiskCache(str(tmp_path / "cache"), 3600)
    out = list(provider.fetch_series_episodes(client, _series([1]), cache, threads=1, pause_ms=0))
    assert out[0][1] == []
    list(provider.fetch_series_episodes(client, _series([1]), cache, threads=1, pause_ms=0))
    assert fake_http.count("get_series_info") == 2                    # pusta odpowiedz nie trafila do cache
