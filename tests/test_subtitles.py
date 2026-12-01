# -*- coding: utf-8 -*-
# Copyright (C) 2026 Grabowski98
# Napisy z OpenSubtitles (src/PLMaker/subtitles.py) z atrapa warstwy HTTP: parametry wyszukiwania,
# kodowanie (cp1250 / ISO-8859-2 / UTF-8), cache, limit zapytan, brak klucza API w logu.
import json
import logging
import os
from urllib.parse import parse_qsl, urlsplit

import pytest

from PLMaker import compat, log, subtitles as S

API_KEY = "SekretnyKluczApi123"
SRT_PL = "1\n00:00:01,000 --> 00:00:03,000\nZażółć gęślą jaźń. Świetnie, Łukasz!\n\n"


class FakeHttp(object):
    def __init__(self, routes):
        self.routes = routes          # [(method, fragment, (status, headers, body))] albo callable
        self.calls = []

    def __call__(self, method, url, headers, body, timeout, max_bytes):
        self.calls.append({"method": method, "url": url, "headers": dict(headers),
                           "body": json.loads(body.decode("utf-8")) if body else None})
        for i, (m, frag, resp) in enumerate(self.routes):
            if m == method and frag in url:
                if isinstance(resp, list):
                    r = resp.pop(0)
                    if not resp:
                        self.routes[i] = (m, frag, r)
                    return r
                return resp
        return 404, {}, b"{}"


class NoWait(S.RateLimiter):
    def __init__(self):
        S.RateLimiter.__init__(self, 0)
        self.n = 0

    def wait(self):
        self.n += 1


def _search_body(*subs):
    data = []
    for fid, lang, dl in subs:
        data.append({"id": str(fid * 10), "type": "subtitle",
                     "attributes": {"language": lang, "download_count": dl, "release": "Rel.%s" % fid,
                                    "from_trusted": False, "files": [{"file_id": fid, "file_name": "f%s.srt" % fid}]}})
    return json.dumps({"total_count": len(data), "data": data}).encode("utf-8")


def _client(routes, tmp_path, **cfg):
    http = FakeHttp(routes)
    conf = S.SubtitleConfig(cfg.pop("api_key", API_KEY), cache_dir=str(tmp_path / "subs"), **cfg)
    return S.OpenSubtitles(conf, transport=http, limiter=NoWait(), sleep=lambda s: None), http


def _query(url):
    return dict(parse_qsl(urlsplit(url).query))


# ---------------------------------------------------------------- parametry

def test_search_params_movie_title_year():
    p = S.search_params({"kind": "vod", "name": "PL - Matrix (1999) [LEKTOR]"}, {}, ("pl", "en"))
    assert p == {"languages": "en,pl", "query": "matrix", "type": "movie", "year": "1999"}
    assert list(p) == sorted(p)


def test_search_params_movie_ids_from_raw_info():
    raw = {"info": {"tmdb_id": "603", "imdb_id": "tt0133093"}}
    p = S.search_params({"kind": "vod", "name": "Matrix", "year": 1999}, raw, ("pl",))
    assert p == {"languages": "pl", "tmdb_id": "603", "type": "movie"}
    p = S.search_params({"kind": "vod", "name": "Matrix"}, {"imdb_id": "tt0133093"}, ("pl",))
    assert p["imdb_id"] == "133093" and "query" not in p
    assert S.ids_from_info({"tmdb_url": "https://www.themoviedb.org/movie/603-matrix"}) == {"tmdb_id": 603}


def test_search_params_episode():
    ep = {"kind": "episode", "series_name": "PL - Wiedźmin (2019)", "season": 2, "episode": 5, "name": "x"}
    p = S.search_params(ep, {}, ("pl",))
    assert p == {"episode_number": "5", "languages": "pl", "query": "wiedźmin", "season_number": "2",
                 "type": "episode"}
    p = S.search_params(ep, {"tmdb_id": 71912}, ("pl",))
    assert p["parent_tmdb_id"] == "71912" and "query" not in p


def test_search_request_url_and_headers(tmp_path):
    c, http = _client([("GET", "/subtitles", (200, {}, _search_body((1, "pl", 5))))], tmp_path)
    res = c.find_subtitles({"kind": "vod", "name": "Pan Tadeusz (1999)"})
    assert res[0]["id"] == 1
    call = http.calls[0]
    assert call["url"].startswith("https://api.opensubtitles.com/api/v1/subtitles?")
    assert "languages=en,pl" in call["url"] and "query=pan+tadeusz" in call["url"]
    assert _query(call["url"]) == {"languages": "en,pl", "query": "pan tadeusz", "type": "movie", "year": "1999"}
    assert call["headers"]["Api-Key"] == API_KEY
    assert call["headers"]["User-Agent"].startswith("PLMaker v")


def test_language_fallback_and_order(tmp_path):
    body = _search_body((1, "en", 900), (2, "pl", 10), (3, "pl", 500))
    c, _h = _client([("GET", "/subtitles", (200, {}, body))], tmp_path)
    assert [s["id"] for s in c.find_subtitles({"name": "X"})] == [3, 2]          # tylko pl, wg pobran
    body = _search_body((1, "en", 900), (4, "en", 1000))
    c, _h = _client([("GET", "/subtitles", (200, {}, body))], tmp_path)
    assert [s["id"] for s in c.find_subtitles({"name": "X"})] == [4, 1]          # fallback en
    c, _h = _client([("GET", "/subtitles", (200, {}, body))], tmp_path, fallback_en=False)
    assert c.find_subtitles({"name": "X"}) == []
    assert "en" in S.result_label({"language": "en", "release": "R", "downloads": 3}).lower()


def test_no_api_key(tmp_path):
    c, http = _client([], tmp_path, api_key="")
    with pytest.raises(S.SubtitleError) as e:
        c.find_subtitles({"name": "X"})
    assert str(e.value) == S.MSG_NO_KEY and not http.calls


def test_bad_key_and_rate_limit_retry(tmp_path):
    c, _h = _client([("GET", "/subtitles", (401, {}, b"{}"))], tmp_path)
    with pytest.raises(S.SubtitleError) as e:
        c.find_subtitles({"name": "X"})
    assert str(e.value) == S.MSG_BAD_KEY
    slept = []
    c, http = _client([("GET", "/subtitles", [(429, {"retry-after": "2"}, b""),
                                              (200, {}, _search_body((7, "pl", 1)))])], tmp_path)
    c.sleep = slept.append
    assert c.find_subtitles({"name": "X"})[0]["id"] == 7
    assert slept == [2] and len(http.calls) == 2 and c.limiter.n == 2


def test_rate_limiter_spacing():
    t = [100.0]
    slept = []

    def sleep(s):
        slept.append(round(s, 3))
        t[0] += s
    lim = S.RateLimiter(0.5, clock=lambda: t[0], sleep=sleep)
    lim.wait()
    lim.wait()
    t[0] += 1.0
    lim.wait()
    assert slept == [0.5]


# ---------------------------------------------------------------- kodowanie

def test_to_utf8_cp1250_iso_utf8():
    assert S.to_utf8(SRT_PL.encode("cp1250")) == SRT_PL
    assert S.to_utf8(SRT_PL.encode("iso8859_2")) == SRT_PL
    assert S.to_utf8(SRT_PL.encode("utf-8")) == SRT_PL
    assert S.to_utf8(b"\xef\xbb\xbf" + SRT_PL.encode("utf-8")) == SRT_PL
    assert S.to_utf8(SRT_PL.encode("utf-16")) == SRT_PL
    assert S.to_utf8(SRT_PL.replace("\n", "\r\n").encode("cp1250")) == SRT_PL
    en = "1\n00:00:01,000 --> 00:00:02,000\nCafé déjà vu\n"
    assert S.to_utf8(en.encode("cp1252"), "en") == en


# ---------------------------------------------------------------- pobieranie i cache

def _dl_routes(srt_bytes, remaining=4):
    link = "https://www.opensubtitles.com/download/abc/sub.srt"
    return [("POST", "/download", (200, {}, json.dumps({"link": link, "remaining": remaining}).encode())),
            ("GET", "/download/abc/", (200, {}, srt_bytes))]


def test_download_converts_and_caches(tmp_path):
    c, http = _client(_dl_routes(SRT_PL.encode("cp1250")), tmp_path)
    c._lang[42] = "pl"
    p = c.download(42)
    assert os.path.basename(p) == "os_42.pl.srt"
    with open(p, "rb") as f:
        assert f.read().decode("utf-8") == SRT_PL
    assert http.calls[0]["body"] == {"file_id": 42} and c.remaining == 4
    assert "Api-Key" not in http.calls[1]["headers"]          # klucz tylko do API, nie do linku pliku
    n = len(http.calls)
    assert c.download("42") == p                                # z cache: bez zapytan
    assert len(http.calls) == n


def test_download_quota_and_bad_file(tmp_path):
    c, _h = _client([("POST", "/download", (406, {}, b'{"message":"limit"}'))], tmp_path)
    with pytest.raises(S.SubtitleError) as e:
        c.download(1)
    assert str(e.value) == S.MSG_QUOTA
    c, _h = _client(_dl_routes(b"<html>nie srt</html>"), tmp_path)
    with pytest.raises(S.SubtitleError):
        c.download(2)
    assert not c.cached_path(2)


def test_login_used_for_download(tmp_path):
    routes = [("POST", "/login", (200, {}, json.dumps({"token": "TOKEN-xyz",
                                                      "base_url": "vip-api.opensubtitles.com"}).encode()))]
    routes += _dl_routes(SRT_PL.encode("utf-8"))
    c, http = _client(routes, tmp_path, username="jan", password="Haslo!234")
    c.download(5)
    assert http.calls[0]["body"] == {"username": "jan", "password": "Haslo!234"}
    assert http.calls[1]["url"].startswith("https://vip-api.opensubtitles.com/api/v1/download")
    assert http.calls[1]["headers"]["Authorization"] == "Bearer TOKEN-xyz"


def test_login_failure_falls_back_to_anonymous(tmp_path):
    routes = [("POST", "/login", (401, {}, b"{}"))] + _dl_routes(SRT_PL.encode("utf-8"))
    c, http = _client(routes, tmp_path, username="jan", password="zle")
    assert os.path.isfile(c.download(6))
    assert "Authorization" not in http.calls[1]["headers"]


def test_prune_cache(tmp_path):
    d = tmp_path / "c"
    d.mkdir()
    for i in range(5):
        p = d / ("os_%d.pl.srt" % i)
        p.write_text("x")
        os.utime(str(p), (1000 + i, 1000 + i))
    assert S.prune_cache(str(d), 2) == 3
    assert sorted(os.listdir(str(d))) == ["os_3.pl.srt", "os_4.pl.srt"]


def test_api_key_never_logged(tmp_path, caplog):
    c, _h = _client([("GET", "/subtitles", (500, {}, b"err"))], tmp_path)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(S.SubtitleError) as e:
            c.find_subtitles({"name": "X"})
    assert API_KEY not in str(e.value) and API_KEY not in caplog.text
    assert API_KEY not in repr(c.config)
    assert API_KEY not in log.mask("klucz=%s" % API_KEY)


# ---------------------------------------------------------------- integracja z odtwarzaczem

def test_subtitle_service_ref():
    ref = "5002:0:1:0:0:0:0:0:0:0:http%3a//h%3a8080/movie/U/P/12.mkv:Matrix"
    out = S.subtitle_service_ref(ref, "/tmp/plmaker_subs/os_1.pl.srt")
    parts = out.split(":")
    assert parts[0] == "4097" and parts[-1] == "Matrix" and len(parts) == len(ref.split(":"))
    assert parts[10] == "http%3a//h%3a8080/movie/U/P/12.mkv&suburi=file%3a///tmp/plmaker_subs/os_1.pl.srt"
    again = S.subtitle_service_ref(out, "/tmp/plmaker_subs/os_2.pl.srt")
    assert again.count("&suburi=") == 1
    with pytest.raises(S.SubtitleError):
        S.subtitle_service_ref("zla", "/x.srt")


def test_place_next_to(tmp_path):
    srt = tmp_path / "a.srt"
    srt.write_bytes(SRT_PL.encode("utf-8"))
    movie = tmp_path / "Matrix (1999).mkv"
    assert S.place_next_to(str(srt), str(movie)) == str(tmp_path / "Matrix (1999).srt")
    assert (tmp_path / "Matrix (1999).srt").read_bytes() == SRT_PL.encode("utf-8")


def test_config_from_options_defaults():
    class O(object):
        subs_api_key = "k"
    cfg = S.config_from_options(O())
    assert cfg.api_key == "k" and cfg.languages() == ["pl", "en"] and cfg.cache_dir == S.CACHE_DIR
