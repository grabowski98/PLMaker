# -*- coding: utf-8 -*-
# Przeglad 2.0 (provider.py, cleaner.py): testy regresji znalezionych bledow. Dane syntetyczne.
from __future__ import annotations

import socket
import threading
import time

import pytest

from conftest import TEST_PASS, TEST_USER, FakeHttp
from PLMaker import cleaner, provider
from PLMaker.model import AuthError, Channel, KIND_VOD, Options, ParseError, PLMakerError


# ---------------------------------------------------------------- provider: HTTP

class _CtypeHttp(provider.HttpClient):
    """HttpClient bez sieci: _open zwraca podane bajty i ustawia Content-Type."""

    def __init__(self, ctype, payload):
        super().__init__(Options.defaults())
        self._ctype = ctype
        self._payload = payload

    def _open(self, url):
        self._local.ctype = self._ctype
        return iter([self._payload])


@pytest.mark.parametrize("ctype", ["audio/x-mpegurl", "audio/mpegurl; charset=utf-8",
                                   "application/vnd.apple.mpegurl", "audio/x-mpegURL"])
def test_iter_lines_accepts_m3u_mime_types(ctype):
    """Content-Type listy M3U (audio/x-mpegurl - Apache, GitHub Pages) nie moze byc brany za strumien."""
    http = _CtypeHttp(ctype, b"#EXTM3U\n#EXTINF:-1,TVN\nhttp://example.invalid/1.ts\n")
    assert list(http.iter_lines("http://example.invalid/lista.m3u")) == [
        "#EXTM3U", "#EXTINF:-1,TVN", "http://example.invalid/1.ts"]


def test_iter_lines_still_rejects_real_stream():
    http = _CtypeHttp("video/mp2t", b"\x47" * 400)
    with pytest.raises(ParseError):
        list(http.iter_lines("http://example.invalid/1.ts"))


class _FakeResp(object):
    def __init__(self, chunks, headers=None, status=200):
        self._chunks = list(chunks)
        self.headers = headers or {}
        self.status = status
        self.closed = False

    def read(self, n=-1):
        if not self._chunks:
            return b""
        c = self._chunks.pop(0)
        if isinstance(c, BaseException):
            raise c
        return c

    def close(self):
        self.closed = True


def test_urllib_bad_deflate_is_parse_error(monkeypatch):
    """Uszkodzony deflate (urllib, bez python3-requests): ParseError zamiast surowego zlib.error."""
    resp = _FakeResp([b"\x00\x01garbage-not-deflate" * 4], {"Content-Encoding": "deflate"})
    monkeypatch.setattr(provider.urllib.request, "urlopen", lambda *a, **k: resp)
    http = provider.HttpClient(Options.defaults())
    with pytest.raises(PLMakerError):
        list(http._open_urllib("http://example.invalid/player_api.php"))
    assert resp.closed


def test_parse_json_deeply_nested_is_parse_error():
    with pytest.raises(ParseError):
        provider.parse_json_bytes(b"[" * 200000)


# ---------------------------------------------------------------- provider: Xtream

def test_account_expired_with_absurd_exp_date(xtream_source):
    """exp_date poza zakresem time_t (np. w milisekundach) przy koncie Expired - AuthError, nie OSError."""
    http = FakeHttp()
    http.add(r"player_api\.php\?username=[^&]*&password=[^&]*$",
             {"user_info": {"auth": 1, "status": "Expired", "exp_date": str(10 ** 15)}})
    with pytest.raises(AuthError) as ei:
        provider.XtreamClient(xtream_source, http).account_info()
    assert "wygaslo" in str(ei.value)


def test_panel_throttle_spaces_concurrent_threads(monkeypatch):
    """Odstep miedzy zapytaniami do panelu dziala takze dla watkow rownoleglych (seriale: 4 watki)."""
    monkeypatch.setattr(provider, "PANEL_MIN_INTERVAL_S", 0.25)
    monkeypatch.setattr(provider, "_panel_last", [0.0])
    starts = []
    lock = threading.Lock()
    barrier = threading.Barrier(4)

    def fn():
        with lock:
            starts.append(time.monotonic())
        return b"{}"

    def worker():
        barrier.wait()
        provider._panel_call(fn)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    starts.sort()
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert len(starts) == 4
    assert min(gaps) >= 0.2, gaps


# ---------------------------------------------------------------- provider: M3U

def test_parse_m3u_huge_numeric_stream_id_does_not_crash():
    """Sciezka /U/P/<tysiace cyfr> - int() > 4300 cyfr rzuca ValueError (Python 3.11+), lista nie moze pasc."""
    lines = ["#EXTM3U",
             "#EXTINF:-1,Dziwny",
             "http://example.invalid/a/b/%s.ts" % ("9" * 5000),
             "#EXTINF:-1,TVN",
             "http://example.invalid/live/%s/%s/12.ts" % (TEST_USER, TEST_PASS)]
    chans = list(provider.parse_m3u_lines(lines))
    assert [c.name for c in chans] == ["Dziwny", "TVN"]
    assert chans[1].stream_id == 12


def test_parse_extinf_long_token_is_linear():
    """Dluga linia #EXTINF bez '=' (uszkodzona lista) - regex atrybutow nie moze byc kwadratowy."""
    line = '#EXTINF:-1 tvg-id="a" ' + "x" * 60000 + ',Nazwa'
    t0 = time.monotonic()
    attrs, name = provider._parse_extinf(line)
    assert time.monotonic() - t0 < 1.0
    assert attrs == {"tvg-id": "a"} and name == "Nazwa"


def test_parse_extinf_attrs_unchanged():
    attrs, name = provider._parse_extinf(
        '#EXTINF:-1 tvg-id="TVN.pl" tvg-name="TVN, HD" group-title="PL | Ogolne",PL: TVN HD')
    assert attrs == {"tvg-id": "TVN.pl", "tvg-name": "TVN, HD", "group-title": "PL | Ogolne"}
    assert name == "PL: TVN HD"


def test_iter_text_lines_utf16_bom():
    """Plik M3U zapisany w Notatniku jako "Unicode" (UTF-16 z BOM) - kanaly zamiast pustej listy."""
    text = "#EXTM3U\r\n#EXTINF:-1,Łódź TV\r\nhttp://example.invalid/1.ts\r\n"
    for enc in ("utf-16-le", "utf-16-be"):
        bom = b"\xff\xfe" if enc.endswith("le") else b"\xfe\xff"
        raw = bom + text.encode(enc)
        chunks = [raw[i:i + 7] for i in range(0, len(raw), 7)]
        assert list(provider._iter_text_lines(chunks)) == [
            "#EXTM3U", "#EXTINF:-1,Łódź TV", "http://example.invalid/1.ts"]


def test_detect_source_bad_file_url_is_source_error():
    from PLMaker.model import SourceError
    with pytest.raises(SourceError):
        provider.detect_source("file://[zle/lista.m3u")


# ---------------------------------------------------------------- provider: sonda URL

def test_probe_url_read_timeout_returns_dict():
    """Timeout przy czytaniu pierwszych bajtow - wynik {ok: False}, nie wyjatek (archiwum TV w odtwarzaczu)."""
    resp = _FakeResp([socket.timeout("timed out")])
    res = provider.probe_url("http://example.invalid/timeshift/u/p/60/2026-11-30:20-00/1.ts",
                             opener=lambda u: resp)
    assert res["ok"] is False and res["status"] == 200 and res["error"]
    assert resp.closed


# ---------------------------------------------------------------- cleaner

@pytest.mark.parametrize("name", ["#" * 1500 + "x", "=" * 1500 + "x", "~~" + "~" * 1500 + " a"])
def test_is_marker_linear_on_long_decor(name):
    t0 = time.monotonic()
    assert cleaner.is_marker(name) is False
    assert time.monotonic() - t0 < 0.5


@pytest.mark.parametrize("name,expected", [
    ("#### SPORT ####", True), ("##SPORT##", True), ("####", True), ("== FILMY ==", True),
    ("**** PPV ****", True), ("--- x ---", True), ("=-= x =-=", False), ("## SPORT", False),
    ("# SPORT #", False), ("TVN", False), ("  ##  a  ##  ", True), ("== a\nb ==", False),
    ("###", True), ("=*", True), ("", False),
])
def test_is_marker_semantics(name, expected):
    assert cleaner.is_marker(name) is expected


def test_vod_dedup_respects_quality_order():
    """Deduplikacja VOD wg ustawionej kolejnosci jakosci (quality_order), a nie domyslnej."""
    def ch(name, order):
        return Channel(name=name, stream_url="http://example.invalid/movie/u/p/%d.mp4" % order,
                       stream_id=order, source_kind=KIND_VOD, group="PL | FILMY", group_id="1", order=order)

    opts = Options.defaults()
    opts.quality_pref = "order"
    opts.quality_order = "UHD,FHD,HD,SD,RAW"
    plans = cleaner.process_vod([ch("Film (2020) FHD", 1), ch("Film (2020) 4K", 2)], opts)
    assert [e.stream_id for p in plans for e in p.entries] == [2]
    sel = {"vod": {"items": [{"id": "1", "on": True}]}}
    plans = cleaner.process_vod([ch("Film (2020) FHD", 1), ch("Film (2020) 4K", 2)], opts, selection=sel)
    assert [e.stream_id for p in plans for e in p.entries] == [2]
