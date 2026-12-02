# -*- coding: utf-8 -*-
# PLMaker - rozpoznanie linku, HTTP, Xtream API, parser M3U, VOD/seriale, DiskCache (GPL-2.0-or-later)
# Copyright (C) 2026 Grabowski98
from __future__ import annotations

import codecs
import collections
import concurrent.futures
import gzip
import hashlib
import itertools
import json
import os
import re
import ssl
import socket
import threading
import time
import zlib
from typing import Callable, Dict, Iterable, Iterator, List, Optional
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

try:
    import requests
except Exception:  # brak python3-requests -> urllib
    requests = None

import urllib.error
import urllib.request
import http.client

from . import compat, log
from .model import (AccountInfo, AuthError, CancelledError, Category, Channel, FetchError,
                    KIND_EPISODE, KIND_LIVE, KIND_SERIES, KIND_VOD, Options, ParseError,
                    PLMakerError, Progress, SeriesInfo, SourceError, SourceInfo)

logger = log.get_logger(__name__)

CHUNK = 64 * 1024
MAX_LINE = 1024 * 1024            # pojedyncza linia M3U dluzsza niz 1 MB jest odrzucana
MAX_LIST_BYTES = 300 * 1024 * 1024  # lista M3U/XMLTV po dekompresji
LIST_DEADLINE_S = 20 * 60         # calkowity czas pobierania jednej listy
JSON_PIECE = 256 * 1024           # JSON: bajty dekodowane i parsowane naraz (krotkie wywolania C na ARM)
JSON_YIELD_ITEMS = 2000           # JSON: co tyle pozycji raport postepu "wczytano N pozycji"
JSON_DUMP_ITEMS = 500             # JSON: zapis duzej listy do cache paczkami po tyle pozycji
_JSON_WS = re.compile(r"[ \t\n\r]*")
_JSON_DECODER = json.JSONDecoder()
AUTH_STATUSES = (401, 403, 884)
RETRY_STATUSES = (408, 425, 429, 500, 502, 503, 504, 509, 520, 521, 522, 523, 524)

_VIDEO_VOD_EXT = (".mp4", ".mkv", ".avi", ".mov", ".m4v", ".wmv", ".flv", ".webm", ".mpg", ".mpeg")
_LIVE_EXT = (".ts", ".m3u8", ".mpd")
_SXEX_RE = re.compile(r"(?i)\bS(\d{1,3})\s*E(\d{1,4})\b")
_SERIES_GROUP_RE = re.compile(r"(?i)\b(SERIAL|SERIALE|SERIES|SERIALS)\b")
# (?<![\w-]): klucz tylko od poczatku slowa - bez tego dlugi ciag liter bez "=" daje O(n^2)
_ATTR_RE = re.compile(r'(?<![\w-])([\w-]+)\s*=\s*"([^"]*)"')
_YEAR_PAREN_RE = re.compile(r"[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]")
_YEAR_TAIL_RE = re.compile(r"(?:^|[\s\-|:])((?:19|20)\d{2})\s*$")
_HOST_RE = re.compile(r"^(?:[a-z0-9_](?:[a-z0-9_\-]{0,61}[a-z0-9_])?)(?:\.[a-z0-9_](?:[a-z0-9_\-]{0,61}[a-z0-9_])?)*\.?$")


NO_CATEGORY_ID = "none"            # Xtream: kanal bez category_id (rzadkie) - wspolna kategoria zastepcza
NO_CATEGORY_NAME = "Bez kategorii"


def m3u_category_id(group: str) -> str:
    """Tozsamosc kategorii M3U (UX_SPEC 5.5): 'g' + 8 znakow hex z crc32(group-title).
    Nie zalezy od kolejnosci na liscie, wiec przetrwa przestawienie grup przez dostawce."""
    return "g%08x" % (zlib.crc32((group or "").encode("utf-8", "replace")) & 0xFFFFFFFF)


def _now() -> float:
    return time.time()


def _backoff_wait(cancel, seconds: float) -> None:
    if cancel is not None:
        cancel.wait(seconds)
    else:
        time.sleep(seconds)


def _check_cancel(cancel) -> None:
    if cancel is not None and cancel.is_set():
        raise CancelledError("Przerwano")


def _to_int(value) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        s = str(value).strip()
        if not s:
            return None
        return int(float(s)) if ("." in s or "e" in s.lower()) else int(s)
    except (TypeError, ValueError, OverflowError):
        return None


_SURROGATES_RE = re.compile("[\ud800-\udfff]")


def _to_str(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        # json.loads przepuszcza samotne surogaty (np. "\ud83d" - uciete emoji); w UTF-8 nie da sie
        # ich zapisac (UnicodeEncodeError przy zapisie bukietu), wiec usuwamy je juz tutaj
        return _SURROGATES_RE.sub("", value).strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return ""


def extract_year(*values) -> Optional[int]:
    """Rok z pola "year"/"releaseDate" (np. "2019", "2019-05-01") albo z tytulu "(2019)" / "... 2019"."""
    for v in values:
        if v is None or v == "":
            continue
        if isinstance(v, int) and 1900 <= v <= 2099:
            return v
        s = str(v).strip()
        m = re.match(r"^((?:19|20)\d{2})(?:\D|$)", s)
        if m:
            return int(m.group(1))
        m = _YEAR_PAREN_RE.search(s) or _YEAR_TAIL_RE.search(s)
        if m:
            return int(m.group(1))
    return None


def _ext_of(url: str) -> str:
    try:
        p = urlsplit(url).path
    except ValueError:
        p = url
    base = p.rsplit("/", 1)[-1]
    if "." in base:
        return base.rsplit(".", 1)[-1].lower()[:8]
    return ""


# ====================================================================== rozpoznanie linku

def _register(*values) -> None:
    for v in values:
        if v:
            log.register_secret(v)


def _netloc_no_auth(parts) -> str:
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = "[%s]" % host
    port = parts.port
    return host + (":%d" % port if port else "")


def _first(params: dict, *keys) -> str:
    for k in keys:
        for pk, pv in params.items():
            if pk.lower() == k and pv:
                return pv[0]
    return ""


def _output_from_param(value: str) -> str:
    v = (value or "").strip().lower()
    if v in ("hls", "m3u8"):
        return "m3u8"
    return "ts"


def detect_source(link: str, username: str = "", password: str = "") -> SourceInfo:
    """Rozpoznaje rodzaj zrodla (patrz SPEC 2.4). Bledny link -> SourceError po polsku."""
    link = (link or "").strip().strip('"').strip("'").strip()
    username = (username or "").strip()
    password = (password or "").strip()
    _register(username, password)
    if not link:
        raise SourceError("Nie podano linku do listy IPTV.")

    # a) plik lokalny
    if link.lower().startswith("file://"):
        try:
            p = unquote(urlsplit(link).path)
        except ValueError:   # np. "file://[zle" - Invalid IPv6 URL
            raise SourceError("Nieprawidłowa ścieżka pliku listy.")
        if re.match(r"^/[A-Za-z]:[/\\]", p):  # file:///C:/... (PC)
            p = p[1:]
        if os.path.isfile(p):
            return SourceInfo(kind="m3u_file", file_path=p)
        raise SourceError("Plik listy nie istnieje: %s" % log.mask(p))
    if "://" not in link and (link.startswith("/") or re.match(r"^[A-Za-z]:[/\\]", link)):
        if os.path.isfile(link):
            return SourceInfo(kind="m3u_file", file_path=link)
        raise SourceError("Plik listy nie istnieje: %s" % log.mask(link))

    if "://" not in link:
        link = "http://" + link.lstrip("/")
    if re.search(r"\s", link):
        raise SourceError("Link zawiera spacje - wklej poprawny adres listy lub panelu.")
    try:
        parts = urlsplit(link)
        port = parts.port  # ValueError dla zlego portu
    except ValueError:
        raise SourceError("Nieprawidłowy link (zły host lub port).")
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise SourceError("Nieobsługiwany rodzaj linku (%s). Użyj http://, https:// albo ścieżki do pliku." % scheme)
    host = (parts.hostname or "").lower()
    if not host or not (_HOST_RE.match(host) or re.match(r"^[0-9a-f:.]+$", host)):
        raise SourceError("Nieprawidłowy adres serwera w linku.")
    if port is not None and not (0 < port < 65536):
        raise SourceError("Nieprawidłowy port w linku.")
    _register(unquote(parts.username or ""), unquote(parts.password or ""))

    params = parse_qs(parts.query, keep_blank_values=True)
    q_user = _first(params, "username", "user")
    q_pass = _first(params, "password", "pass")
    _register(q_user, q_pass)
    path = parts.path or ""
    lower = path.lower()
    netloc = _netloc_no_auth(parts)

    def _xtream(base_path: str, user: str, pw: str, output: str = "ts", explicit: bool = False) -> SourceInfo:
        user = username or user
        pw = password or pw
        if not user or not pw:
            raise SourceError("Panel Xtream wymaga loginu i hasła – wpisz je w ustawieniach źródła.")
        _register(user, pw)
        base = "%s://%s%s" % (scheme, netloc, base_path.rstrip("/"))
        info = SourceInfo(kind="xtream", base_url=base, host=host, username=user, password=pw,
                          output=output)
        info._output_from_link = explicit
        return info

    # b) get.php / c) player_api.php
    for script in ("get.php", "player_api.php"):
        if lower.endswith("/" + script) or lower == script:
            prefix = path[: len(path) - len(script)]
            out_raw = _first(params, "output")
            return _xtream(prefix, q_user, q_pass, _output_from_param(out_raw), bool(out_raw))

    # d) sam host
    if path in ("", "/"):
        if (username or q_user) and (password or q_pass):
            return _xtream("", q_user, q_pass)
        if not parts.query:
            raise SourceError("Podano sam adres panelu – wpisz też login i hasło.")

    segs = [s for s in path.split("/") if s]
    # rozszerzenie: link do pojedynczego strumienia panelu (/live/U/P/ID.ts) -> panel Xtream
    hx = detect_hidden_xtream(link)
    if hx is not None and len(segs) == 4 and segs[0].lower() in ("live", "movie", "series"):
        out = "m3u8" if _ext_of(link) == "m3u8" else "ts"
        return _xtream("", unquote(segs[1]), unquote(segs[2]), out, segs[0].lower() == "live" and bool(_ext_of(link)))

    # login/haslo w sciezce (host/USER/PASS, XUI /playlist/USER/PASS/m3u_plus) - zawsze sekrety,
    # takze gdy same litery i krotkie (looks_secret ich nie lapie)
    _register(*log.link_path_credentials(link))

    # e) host/USER/PASS
    if len(segs) == 2 and "." not in segs[1] and not parts.query:
        return _xtream("", unquote(segs[0]), unquote(segs[1]))

    # f) dowolna lista M3U - tokeny w sciezce/parametrach (np. /playlist/TOKEN/m3u_plus, ?key=...)
    # rejestrujemy jako sekrety, zeby log.mask() ukrywal je takze w komunikatach bledow
    for seg in segs:
        if log.looks_secret(seg):
            _register(seg, unquote(seg))
    for _k, vals in params.items():
        for v in vals:
            if log.looks_secret(v) or len(v) >= 12:
                _register(v)
    info = SourceInfo(kind="m3u_url", m3u_url=link, host=host,
                      username=username or q_user, password=password or q_pass)
    info._output_from_link = False
    return info


def classify_url(url: str, group: str = "", name: str = "") -> str:
    """Rodzaj pozycji M3U po URL-u (i grupie/nazwie dla plikow wideo)."""
    try:
        p = urlsplit(url).path.lower()
    except ValueError:
        p = (url or "").lower()
    if "/series/" in p:
        return KIND_EPISODE
    if "/movie/" in p or "/movies/" in p:
        return KIND_VOD
    if "/live/" in p:
        return KIND_LIVE
    # rozszerzenia plikow wideo przed regula "konczy sie cyfra" (".mp4" konczy sie cyfra!)
    if p.endswith(_VIDEO_VOD_EXT):
        text = "%s %s" % (name or "", group or "")
        if _SXEX_RE.search(text) or _SERIES_GROUP_RE.search(group or ""):
            return KIND_EPISODE
        return KIND_VOD
    return KIND_LIVE   # .ts/.m3u8/.mpd, URL konczacy sie cyfra i wszystko inne


def detect_hidden_xtream(url: str) -> Optional[tuple]:
    """http://H:P/(live/|movie/|series/)?U/P/ID(.ext)? -> (base_url, user, pass, stream_id, kind)."""
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return None
    if (parts.scheme or "").lower() not in ("http", "https") or not parts.hostname:
        return None
    segs = [s for s in parts.path.split("/") if s]
    kind = KIND_LIVE
    if len(segs) == 4:
        k = segs[0].lower()
        if k == "live":
            kind = KIND_LIVE
        elif k == "movie":
            kind = KIND_VOD
        elif k == "series":
            kind = KIND_EPISODE
        else:
            return None
        segs = segs[1:]
    elif len(segs) != 3:
        return None
    # stream_id Xtream to liczba calkowita panelu; bez limitu cyfr int() > 4300 cyfr rzuca ValueError
    m = re.match(r"^(\d{1,18})(?:\.([A-Za-z0-9]{1,5}))?$", segs[2])
    if not m:
        return None
    user, pw = unquote(segs[0]), unquote(segs[1])
    if not user or not pw:
        return None
    try:
        netloc = _netloc_no_auth(parts)
    except ValueError:
        return None
    base = "%s://%s" % (parts.scheme.lower(), netloc)
    return (base, user, pw, int(m.group(1)), kind)


def make_url(source: SourceInfo, kind: str, stream_id: int, ext: str = "") -> str:
    u = quote(source.username or "", safe="")
    p = quote(source.password or "", safe="")
    ext = (ext or "").lstrip(".")
    if kind == KIND_VOD:
        seg, ext = "movie", ext or "mp4"
    elif kind == KIND_EPISODE:
        seg, ext = "series", ext or "mp4"
    else:
        seg, ext = "live", ext or (source.output or "ts")
    return "%s/%s/%s/%s/%d.%s" % (source.base_url.rstrip("/"), seg, u, p, int(stream_id), ext)


def _auth_query(source: SourceInfo, extra: Optional[list] = None) -> str:
    items = [("username", source.username or ""), ("password", source.password or "")]
    if extra:
        items.extend(extra)
    return urlencode(items, quote_via=quote)


def api_url(source: SourceInfo, action: Optional[str] = None, **params) -> str:
    extra = []
    if action:
        extra.append(("action", action))
    for k in sorted(params):
        v = params[k]
        if v is None:
            continue
        extra.append((k, str(v)))
    return "%s/player_api.php?%s" % (source.base_url.rstrip("/"), _auth_query(source, extra))


def xmltv_url(source: SourceInfo) -> str:
    return "%s/xmltv.php?%s" % (source.base_url.rstrip("/"), _auth_query(source))


def m3u_plus_url(source: SourceInfo) -> str:
    out = "m3u8" if source.output == "m3u8" else "ts"
    return "%s/get.php?%s" % (source.base_url.rstrip("/"),
                              _auth_query(source, [("type", "m3u_plus"), ("output", out)]))


# ====================================================================== HTTP

class _Retry(Exception):
    def __init__(self, error: FetchError):
        super().__init__(str(error))
        self.error = error


def _looks_like_mpegts(data: bytes) -> bool:
    """Strumien MPEG-TS: bajt synchronizacji 0x47 co 188 bajtow."""
    return len(data) >= 377 and data[0] == 0x47 and data[188] == 0x47 and data[376] == 0x47


def _iter_text_lines(chunks: Iterable[bytes], cancel=None, max_bytes: int = 0, deadline: float = 0) -> Iterator[str]:
    """Bajty -> linie tekstu: gzip po magic, utf-8 errors="replace", bez BOM i \\r.
    max_bytes > 0: limit danych (po dekompresji); deadline > 0: time.time(), po ktorym przerywamy."""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    decomp = None
    pending = b""
    started = False
    first_line = True
    buf = ""
    total = 0

    def _limits(n):
        nonlocal total
        total += n
        if max_bytes and total > max_bytes:
            raise ParseError("Lista jest zbyt duza (ponad %d MB) - to raczej nie jest lista kanalow."
                             % (max_bytes // (1024 * 1024)))
        if deadline and time.time() > deadline:
            raise FetchError("Pobieranie listy trwa zbyt długo – przerwano (zły link albo bardzo wolny serwer).")

    def _emit(text):
        nonlocal buf, first_line
        buf += text
        if "\n" not in buf:
            if len(buf) > MAX_LINE:
                buf = ""
            return []
        parts = buf.split("\n")
        buf = parts.pop()
        out = []
        for ln in parts:
            if first_line:
                ln = ln.lstrip("\ufeff")
                first_line = False
            out.append(ln.rstrip("\r"))
        return out

    for chunk in chunks:
        _check_cancel(cancel)
        if not chunk:
            continue
        if not started:
            pending += chunk
            if len(pending) < 2:
                continue
            started = True
            if pending[:2] == b"\x1f\x8b":
                decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
            elif pending[:2] in (b"\xff\xfe", b"\xfe\xff"):
                # Notatnik "Unicode" = UTF-16 z BOM; dekoder utf-16 zjada BOM i wybiera kolejnosc bajtow
                decoder = codecs.getincrementaldecoder("utf-16")(errors="replace")
            elif _looks_like_mpegts(pending):
                raise ParseError("Link wskazuje na strumien wideo (MPEG-TS), a nie na liste kanalow M3U.")
            chunk, pending = pending, b""
        if decomp is not None:
            try:
                chunk = decomp.decompress(chunk)
            except zlib.error:
                raise ParseError("Uszkodzone dane gzip w odpowiedzi serwera.")
        _limits(len(chunk))
        for ln in _emit(decoder.decode(chunk)):
            yield ln
    if not started and pending:
        for ln in _emit(decoder.decode(pending)):
            yield ln
    if decomp is not None:
        try:
            tail = decomp.flush()
        except zlib.error:
            tail = b""
        for ln in _emit(decoder.decode(tail)):
            yield ln
    rest = buf + decoder.decode(b"", final=True)
    buf = ""
    if rest:
        if first_line:
            rest = rest.lstrip("\ufeff")
        for ln in rest.split("\n"):
            yield ln.rstrip("\r")


def _iter_file_chunks(p: str, cancel=None) -> Iterator[bytes]:
    try:
        f = open(p, "rb")
    except OSError as e:
        raise FetchError("Nie można otworzyć pliku listy: %s" % log.mask(str(e)))
    with f:
        while True:
            _check_cancel(cancel)
            data = f.read(CHUNK)
            if not data:
                break
            yield data


def iter_file_lines(p: str, cancel=None) -> Iterator[str]:
    """Linie lokalnego pliku M3U (gzip po magic)."""
    return _iter_text_lines(_iter_file_chunks(p, cancel), cancel)


class _CountingChunks:
    """Opakowanie strumienia kawalkow: co ~256 kB wola on_bytes(lacznie bajtow). close() przekazane dalej."""
    STEP = 256 * 1024

    def __init__(self, chunks, cb):
        self._chunks = chunks
        self._cb = cb

    def __iter__(self):
        total = 0
        next_at = self.STEP
        for c in self._chunks:
            total += len(c)
            if total >= next_at:
                next_at = total + self.STEP
                try:
                    self._cb(total)
                except Exception:  # noqa: BLE001 - postep nie moze przerwac pobierania
                    pass
            yield c

    def close(self):
        close = getattr(self._chunks, "close", None)
        if close is not None:
            close()


class HttpClient:
    """Klient HTTP: requests (gdy jest) albo urllib; retry z backoffem, limit rozmiaru, cancel."""

    def __init__(self, options: Options, cancel: Optional[threading.Event] = None):
        self.options = options or Options.defaults()
        self.cancel = cancel
        self.user_agent = self.options.user_agent or "VLC/3.0.21 LibVLC/3.0.21"
        self.timeout_connect = max(1, int(self.options.timeout_connect or 10))
        self.timeout_read = max(1, int(self.options.timeout_read or 30))
        self.retries = max(0, int(self.options.retries or 0))
        self.verify = bool(self.options.verify_ssl)
        self._local = threading.local()
        # on_bytes(n): licznik pobranych bajtow biezacego zapytania (postep na ekranie przy duzych listach)
        self.on_bytes = None  # type: Optional[Callable[[int], None]]
        # on_items(n): licznik pozycji wczytanych z duzej odpowiedzi JSON (lista kanalow, filmow, seriali)
        self.on_items = None  # type: Optional[Callable[[int], None]]
        self.request_count = 0
        self._count_lock = threading.Lock()

    # ------------------------------------------------------------ niskopoziomowe
    def _headers(self) -> dict:
        return {"User-Agent": self.user_agent, "Accept": "*/*",
                "Accept-Encoding": "gzip, deflate", "Connection": "keep-alive"}

    def _session(self):
        s = getattr(self._local, "session", None)
        if s is None:
            s = requests.Session()
            s.headers.update(self._headers())
            self._local.session = s
        return s

    def _status_error(self, status: int, url: str):
        mu = log.mask_url(url)
        if status in AUTH_STATUSES:
            return AuthError("Serwer odrzucił dane logowania (HTTP %d) – sprawdź login, hasło i ważność konta."
                             % status, mu, status)
        if status == 404:
            return FetchError("Serwer nie ma takiego zasobu (HTTP 404).", mu, status)
        if status in RETRY_STATUSES or status >= 500:
            return _Retry(FetchError("Serwer zwrócił błąd HTTP %d." % status, mu, status))
        return FetchError("Serwer zwrócił błąd HTTP %d." % status, mu, status)

    def _net_error(self, url: str, exc: BaseException, timeout: bool = False) -> _Retry:
        mu = log.mask_url(url)
        if timeout:
            return _Retry(FetchError("Przekroczono czas oczekiwania na serwer.", mu))
        return _Retry(FetchError("Błąd połączenia z serwerem: %s" % log.mask(str(exc))[:200], mu))

    def _open_requests(self, url: str):
        try:
            r = self._session().get(url, stream=True, timeout=(self.timeout_connect, self.timeout_read),
                                    verify=self.verify, allow_redirects=True)
        except requests.exceptions.SSLError as e:
            raise FetchError("Błąd certyfikatu SSL serwera (można wyłączyć weryfikację SSL w ustawieniach): %s"
                             % log.mask(str(e))[:160], log.mask_url(url))
        except requests.exceptions.Timeout as e:
            raise self._net_error(url, e, timeout=True)
        except requests.exceptions.RequestException as e:
            raise self._net_error(url, e)
        if not (200 <= r.status_code < 300):
            r.close()
            raise self._status_error(r.status_code, url)
        try:
            self._local.ctype = str(r.headers.get("Content-Type") or "")
        except Exception:
            self._local.ctype = ""

        def _chunks():
            try:
                for c in r.iter_content(CHUNK):
                    if c:
                        yield c
            except requests.exceptions.Timeout as e:
                raise self._net_error(url, e, timeout=True)
            except requests.exceptions.RequestException as e:
                raise self._net_error(url, e)
            finally:
                r.close()
        return _chunks()

    def _ssl_context(self):
        if self.verify:
            return ssl.create_default_context()
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _open_urllib(self, url: str):
        req = urllib.request.Request(url, headers=self._headers())
        try:
            if url.lower().startswith("https:"):
                resp = urllib.request.urlopen(req, timeout=self.timeout_read, context=self._ssl_context())
            else:
                resp = urllib.request.urlopen(req, timeout=self.timeout_read)
        except urllib.error.HTTPError as e:
            status = e.code
            try:
                e.close()
            except Exception:
                pass
            raise self._status_error(status, url)
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", e)
            if isinstance(reason, ssl.SSLError):
                raise FetchError("Błąd certyfikatu SSL serwera (można wyłączyć weryfikację SSL w ustawieniach).",
                                 log.mask_url(url))
            raise self._net_error(url, reason, timeout=isinstance(reason, (socket.timeout, TimeoutError)))
        except (socket.timeout, TimeoutError) as e:
            raise self._net_error(url, e, timeout=True)
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise self._net_error(url, e)
        status = getattr(resp, "status", None) or 200
        if not (200 <= int(status) < 300):
            resp.close()
            raise self._status_error(int(status), url)
        headers = getattr(resp, "headers", None)
        enc = ""
        if headers is not None:
            try:
                enc = (headers.get("Content-Encoding") or "").lower().strip()
                self._local.ctype = str(headers.get("Content-Type") or "")
            except Exception:
                enc = ""

        def _chunks():
            decomp = None
            if enc in ("gzip", "x-gzip"):
                decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
            elif enc == "deflate":
                decomp = zlib.decompressobj()
            try:
                first = True
                while True:
                    data = resp.read(CHUNK)
                    if not data:
                        break
                    if decomp is not None:
                        try:
                            data = decomp.decompress(data)
                        except zlib.error:
                            if first and enc == "deflate":  # surowy deflate bez naglowka
                                decomp = zlib.decompressobj(-zlib.MAX_WBITS)
                                try:
                                    data = decomp.decompress(data)
                                except zlib.error:
                                    raise ParseError("Uszkodzona kompresja odpowiedzi serwera.")
                            else:
                                raise ParseError("Uszkodzona kompresja odpowiedzi serwera.")
                    first = False
                    if data:
                        yield data
                if decomp is not None:
                    tail = decomp.flush()
                    if tail:
                        yield tail
            except (socket.timeout, TimeoutError) as e:
                raise self._net_error(url, e, timeout=True)
            except (OSError, http.client.HTTPException) as e:
                raise self._net_error(url, e)
            finally:
                resp.close()
        return _chunks()

    def _open(self, url: str):
        with self._count_lock:
            self.request_count += 1
        logger.debug("GET %s", log.mask_url(url))
        if not url.lower().startswith(("http://", "https://")):
            raise FetchError("Obslugiwane sa tylko adresy http:// i https://.", log.mask_url(url))
        self._local.ctype = ""
        chunks = self._open_requests(url) if requests is not None else self._open_urllib(url)
        cb = self.on_bytes
        return _CountingChunks(chunks, cb) if cb is not None else chunks

    def _with_retry(self, url: str, consume: Callable):
        attempts = self.retries + 1
        for i in range(attempts):
            _check_cancel(self.cancel)
            try:
                return consume()
            except _Retry as r:
                if i + 1 >= attempts:
                    raise r.error
                wait = min(2 ** i, 8)
                logger.info("Ponawiam pobieranie za %d s (%s): %s", wait, log.mask_url(url), r.error)
                _backoff_wait(self.cancel, wait)
        raise FetchError("Nie udało się pobrać danych.", log.mask_url(url))  # pragma: no cover

    # ------------------------------------------------------------ publiczne
    def _get_buffer(self, url: str, max_bytes: int) -> bytearray:
        def _consume():
            buf = bytearray()
            for chunk in self._open(url):
                _check_cancel(self.cancel)
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    raise FetchError("Odpowiedz serwera jest zbyt duza (limit %d MB)."
                                     % max(1, max_bytes // (1024 * 1024)), log.mask_url(url))
            return buf
        return self._with_retry(url, _consume)

    def get_bytes(self, url: str, max_bytes: int = 64 * 1024 * 1024) -> bytes:
        return bytes(self._get_buffer(url, max_bytes))

    def get_json(self, url: str, max_bytes: int = 64 * 1024 * 1024):
        if "player_api.php" in url:
            buf = _panel_call(lambda: self._get_buffer(url, max_bytes), self.cancel)
        else:
            buf = self._get_buffer(url, max_bytes)   # bez kopii bytes(buf) - duze listy VOD (dziesiatki MB)
        try:
            return parse_json_bytes(buf, self.on_items)
        finally:
            del buf

    def iter_lines(self, url: str, max_bytes: int = MAX_LIST_BYTES,
                   deadline_s: int = LIST_DEADLINE_S) -> Iterator[str]:
        """Linie listy/XMLTV. Limit rozmiaru (po dekompresji) i calkowitego czasu - link do strumienia
        zamiast listy nie moze pobierac sie bez konca."""
        chunks = self._with_retry(url, lambda: self._open(url))
        ctype = (getattr(self._local, "ctype", "") or "").lower()
        # audio/x-mpegurl, audio/mpegurl = oficjalne typy listy M3U (Apache, GitHub Pages) - to nie strumien
        if ctype.startswith(("video/", "audio/")) and "mpegurl" not in ctype:
            try:
                chunks.close()
            except Exception:
                pass
            raise ParseError("Link wskazuje na strumien (%s), a nie na liste kanalow M3U."
                             % ctype.split(";", 1)[0].strip())

        def _guarded():
            try:
                for c in chunks:
                    yield c
            except _Retry as r:
                raise r.error
        return _iter_text_lines(_guarded(), self.cancel, max_bytes=max_bytes,
                                deadline=(time.time() + deadline_s) if deadline_s else 0)

    def download_to_file(self, url: str, dest: str, max_bytes: int = 200 * 1024 * 1024) -> str:
        d = os.path.dirname(dest)
        if d:
            compat.ensure_dir(d)
        part = "%s.part.%d" % (dest, os.getpid())

        def _consume():
            size = 0
            try:
                with open(part, "wb") as f:
                    for chunk in self._open(url):
                        _check_cancel(self.cancel)
                        size += len(chunk)
                        if size > max_bytes:
                            raise FetchError("Plik jest zbyt duzy (limit %d MB)."
                                             % max(1, max_bytes // (1024 * 1024)), log.mask_url(url))
                        f.write(chunk)
                    f.flush()
                    try:
                        os.fsync(f.fileno())
                    except OSError:
                        pass
                os.replace(part, dest)
            except BaseException:
                try:
                    os.remove(part)
                except OSError:
                    pass
                raise
            return dest
        return self._with_retry(url, _consume)


class _JsonText(object):
    """Tekst odpowiedzi kawalkami po JSON_PIECE bajtow (utf-8-sig, errors="replace") - bez jednego decode
    dziesiatek MB."""

    def __init__(self, data):
        self._data = data
        self._at = 3 if bytes(data[:3]) == codecs.BOM_UTF8 else 0     # jak decode("utf-8-sig")
        self._dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.done = False

    def next(self) -> str:
        while not self.done:
            chunk = self._data[self._at:self._at + JSON_PIECE]
            self._at += len(chunk)
            self.done = self._at >= len(self._data)
            text = self._dec.decode(chunk, self.done)
            if text:
                return text
        return ""


def _json_cut(buf: str, pos: int) -> int:
    """Indeks ostatniego "}" w buforze, po ktorym jest "," - koniec paczki elementow tablicy (-1 = brak).
    Zly wybor ("}," w zagniezdzonym obiekcie albo w napisie) wychodzi przy parsowaniu paczki."""
    end = len(buf)
    for _ in range(4):
        cut = buf.rfind("}", pos, end)
        if cut < 0:
            return -1
        nxt = _JSON_WS.match(buf, cut + 1).end()
        if nxt < len(buf) and buf[nxt] == ",":
            return cut
        end = cut
    return -1


def _json_array(src: _JsonText, buf: str, pos: int, on_items=None, tail=None) -> list:
    """Tablica najwyzszego poziomu po kawalkach. Paczka pelnych elementow ("[" + kawalek + "]") to jedno
    krotkie wywolanie skanera C (klucze slownikow wspolne w paczce - pamiec jak przy json.loads); miedzy
    paczkami interpreter oddaje GIL watkowi GUI (bez time.sleep(0) - zmierzone: czesty dobrowolny zwrot GIL
    opoznia watek GUI). Wynik i bledy jak json.loads calego tekstu."""
    scan = _JSON_DECODER.raw_decode
    out = []  # type: list
    state = 0             # 0: wartosc albo "]" (zaraz po "["), 1: wartosc (po ","), 2: "," albo "]"
    no_batch_to = -1      # do tego miejsca bufora pojedynczo (paczka sie nie udala)
    reported = 0
    while True:
        pos = _JSON_WS.match(buf, pos).end()
        if pos >= len(buf):
            if src.done:
                raise ValueError("Niedokonczona tablica JSON")
            no_batch_to -= pos
            buf, pos = buf[pos:] + src.next(), 0
            continue
        c = buf[pos]
        if state == 2:
            if c == ",":
                state, pos = 1, pos + 1
                continue
            if c == "]":
                pos += 1
                break
            raise ValueError("Oczekiwano , albo ]")
        if state == 0 and c == "]":
            pos += 1
            break
        items = None
        if pos > no_batch_to:
            cut = _json_cut(buf, pos)
            if cut > pos:
                part = "[" + buf[pos:cut + 1] + "]"
                try:
                    items, end = scan(part)
                    if end != len(part):
                        raise ValueError("Paczka nie konczy sie na elemencie")
                except ValueError:
                    items = None
                    no_batch_to = cut
                else:
                    out.extend(items)
                    pos = cut + 1
                del part
        if items is None:
            try:
                obj, end = scan(buf, pos)
            except ValueError:
                if src.done:
                    raise
                end = len(buf)
            nxt = _JSON_WS.match(buf, end).end()
            if not src.done and (nxt >= len(buf) or buf[nxt] not in ",]"):
                no_batch_to -= pos                    # element (np. liczba "-2.") ciagnie sie w nastepnym kawalku
                buf, pos = buf[pos:] + src.next(), 0
                continue
            out.append(obj)
            pos = end
        state = 2
        if on_items is not None and len(out) - reported >= JSON_YIELD_ITEMS:
            reported = len(out)
            try:
                on_items(reported)
            except Exception:  # noqa: BLE001 - postep nie moze przerwac wczytywania
                pass
    rest = buf[pos:]
    while True:
        if tail and rest.strip():                 # tail: jeden znak zamykajacy koperte (np. "}" w cache)
            rest = rest.lstrip()
            if rest[0] != tail:
                raise ValueError("Dodatkowe dane po tablicy JSON")
            rest, tail = rest[1:], None
            continue
        if rest.strip():
            raise ValueError("Dodatkowe dane po tablicy JSON")
        if src.done:
            break
        rest = src.next()
    if tail:
        raise ValueError("Niedokonczona koperta JSON")
    if on_items is not None and reported and len(out) != reported:
        try:
            on_items(len(out))
        except Exception:  # noqa: BLE001
            pass
    return out


def parse_json_bytes(data: bytes, on_items=None):
    """JSON z bajtow odpowiedzi. Tablica najwyzszego poziomu (listy kanalow, filmow, seriali) jest
    dekodowana i parsowana kawalkami - jedno json.loads 40 MB trzymalo GIL sekundami i zamrazalo GUI
    Enigmy; on_items(n) = postep "wczytano n pozycji". Inne odpowiedzi (male slowniki) jak dotad."""
    if data is None:
        raise ParseError("Pusta odpowiedz serwera.")
    src = _JsonText(data)
    buf = ""
    while not buf and not src.done:
        buf = src.next().lstrip()
    if not buf:
        raise ParseError("Pusta odpowiedz serwera (oczekiwano JSON).")
    try:
        if buf[0] == "[":
            return _json_array(src, buf, 1, on_items)
        parts = [buf]
        while not src.done:
            parts.append(src.next())
        return json.loads("".join(parts).strip())
    except (ValueError, RecursionError):   # RecursionError: zlosliwie zagniezdzony JSON ("[[[[...")
        raise ParseError("Nieprawidłowa odpowiedź serwera (oczekiwano JSON).")


# ====================================================================== Xtream

def _as_list(data, what: str) -> list:
    if data is None:
        return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        # puste {} albo {"user_info":...} przy bledzie; slownik id->rekord bywa w starszych panelach
        vals = list(data.values())
        if vals and all(isinstance(v, dict) for v in vals) and "user_info" not in data:
            return vals
        return []
    raise ParseError("Nieprawidłowa odpowiedź panelu (%s)." % what)


def parse_series_info(data, source: SourceInfo, series_id: int, series_name: str = "",
                      group: str = "", group_id: str = "") -> List[Channel]:
    """Surowa odpowiedz get_series_info -> lista odcinkow (Channel KIND_EPISODE) posortowana (S, E, id)."""
    if data is None or data == [] or data == {}:
        return []
    if not isinstance(data, dict):
        raise ParseError("Nieprawidłowe dane serialu %s." % series_id)
    info = data.get("info") if isinstance(data.get("info"), dict) else {}
    name = series_name or _to_str(info.get("name")) or ("Serial %s" % series_id)
    raw = data.get("episodes")
    pairs = []  # (season_hint, ep_dict)
    if isinstance(raw, dict):
        for skey, eps in raw.items():
            hint = _to_int(skey)
            if isinstance(eps, dict):
                eps = list(eps.values())
            if isinstance(eps, list):
                for ep in eps:
                    if isinstance(ep, dict):
                        pairs.append((hint, ep))
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                pairs.append((None, item))
            elif isinstance(item, list):
                for ep in item:
                    if isinstance(ep, dict):
                        pairs.append((None, ep))
    elif raw is None:
        return []
    else:
        raise ParseError("Nieprawidłowa lista odcinków serialu %s." % series_id)

    out = []
    seen = set()
    for hint, ep in pairs:
        eid = _to_int(ep.get("id"))
        if eid is None:
            continue
        if eid in seen:
            continue
        seen.add(eid)
        season = _to_int(ep.get("season"))
        if season is None:
            season = hint
        epnum = _to_int(ep.get("episode_num"))
        title = _to_str(ep.get("title"))
        if season is None or epnum is None:
            m = _SXEX_RE.search(title)
            if m:
                season = season if season is not None else int(m.group(1))
                epnum = epnum if epnum is not None else int(m.group(2))
        ext = _to_str(ep.get("container_extension")).lstrip(".").lower() or "mp4"
        ep_info = ep.get("info") if isinstance(ep.get("info"), dict) else {}
        if not title:
            title = "%s S%02dE%02d" % (name, season or 0, epnum or 0)
        ch = Channel(
            name=title,
            stream_url=make_url(source, KIND_EPISODE, eid, ext),
            stream_id=eid,
            source_kind=KIND_EPISODE,
            logo_url=_to_str(ep_info.get("movie_image")),
            group=group,
            group_id=group_id,
            added=_to_int(ep.get("added")) or 0,
            container_ext=ext,
            year=extract_year(ep_info.get("releasedate"), ep_info.get("release_date")),
            series_id=int(series_id) if series_id is not None else None,
            series_name=name,
            season=season,
            episode=epnum,
        )
        out.append(ch)
    out.sort(key=lambda c: (c.season if c.season is not None else 0,
                            c.episode if c.episode is not None else 0, c.stream_id or 0))
    for i, ch in enumerate(out):
        ch.order = i
    return out


PANEL_MIN_INTERVAL_S = 1.0          # niektore panele zwracaja 404 przy zapytaniach jedno po drugim
PANEL_RETRY_DELAYS_S = (2.0, 4.0, 8.0)
_panel_lock = threading.Lock()
_panel_last = [0.0]


def _panel_sleep(seconds: float, cancel) -> None:
    end = time.monotonic() + max(0.0, seconds)
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return
        if cancel is not None and cancel.is_set():
            raise CancelledError("Przerwano")
        time.sleep(min(0.25, left))


def _panel_call(fn, cancel=None):
    """Zapytanie do player_api.php: min. odstep miedzy zapytaniami (wspolny dla procesu) i ponowienia
    po HTTP 404/429/503 (ochrona panelu przed seriami zapytan - 1.1.1, dekoder S9 30.11.2026)."""
    attempt = 0
    while True:
        # rezerwacja terminu pod blokada: watki rownolegle (seriale, odtwarzacz) startuja co
        # PANEL_MIN_INTERVAL_S, a nie wszystkie naraz po tym samym odczycie _panel_last
        with _panel_lock:
            now = time.monotonic()
            start = max(now, _panel_last[0] + PANEL_MIN_INTERVAL_S)
            _panel_last[0] = start
        wait = start - now
        if wait > 0:
            _panel_sleep(wait, cancel)
        try:
            return fn()
        except FetchError as e:
            status = getattr(e, "status", None)
            if status not in (404, 429, 503) or attempt >= len(PANEL_RETRY_DELAYS_S):
                raise
            log.get_logger("PLMaker.provider").info(
                "Panel zwrocil HTTP %s - ponowienie %d/%d za %.0f s", status, attempt + 1,
                len(PANEL_RETRY_DELAYS_S), PANEL_RETRY_DELAYS_S[attempt])
            _panel_sleep(PANEL_RETRY_DELAYS_S[attempt], cancel)
            attempt += 1
        finally:
            with _panel_lock:
                _panel_last[0] = max(_panel_last[0], time.monotonic())


class XtreamClient:
    """Klient player_api.php panelu Xtream Codes."""

    def __init__(self, source: SourceInfo, http: HttpClient):
        self.source = source
        self.http = http
        self._cat_names: Dict[str, Dict[str, str]] = {}

    def _get(self, action: Optional[str] = None, **params):
        return self.http.get_json(api_url(self.source, action, **params))

    # ------------------------------------------------------------ konto
    def account_info(self) -> AccountInfo:
        data = self._get()
        if not isinstance(data, dict) or not isinstance(data.get("user_info"), dict):
            if isinstance(data, (list, dict)) and not data:
                raise AuthError("Panel odrzucił logowanie – sprawdź login i hasło.")
            raise ParseError("Serwer nie odpowiada jak panel Xtream (brak user_info).")
        ui = data["user_info"]
        auth_raw = ui.get("auth")
        auth = _to_int(auth_raw) == 1 or auth_raw is True
        status = _to_str(ui.get("status"))
        acc = AccountInfo(auth=auth, status=status, exp_date=_to_int(ui.get("exp_date")),
                          max_connections=_to_int(ui.get("max_connections")),
                          active_cons=_to_int(ui.get("active_cons")),
                          message=_to_str(ui.get("message")),
                          is_trial=_to_int(ui.get("is_trial")) == 1)
        if not auth:
            raise AuthError("Panel odrzucił logowanie – sprawdź login i hasło.")
        if status and status.lower() != "active":
            if status.lower() == "expired":
                msg = "Konto IPTV wygaslo"
                if acc.exp_date:
                    try:
                        msg += " (%s)" % time.strftime("%Y-%m-%d", time.localtime(acc.exp_date))
                    except (OverflowError, OSError, ValueError):   # poza zakresem time_t (32-bit ARM, ms)
                        pass
                raise AuthError(msg + ".")
            raise AuthError("Konto IPTV ma status: %s." % status)
        return acc

    # ------------------------------------------------------------ kategorie
    def _categories(self, action: str, kind: str) -> List[Category]:
        out = []
        names = {}
        for item in _as_list(self._get(action), action):
            if not isinstance(item, dict):
                continue
            cid = _to_str(item.get("category_id"))
            if not cid:
                continue
            name = _to_str(item.get("category_name")) or ("Kategoria %s" % cid)
            names[cid] = name
            out.append(Category(category_id=cid, name=name, kind=kind))
        self._cat_names[kind] = names
        return out

    def _cat_map(self, kind: str) -> Dict[str, str]:
        if kind not in self._cat_names:
            try:
                if kind == KIND_LIVE:
                    self.live_categories()
                elif kind == KIND_VOD:
                    self.vod_categories()
                else:
                    self.series_categories()
            except CancelledError:
                raise
            except PLMakerError as e:
                logger.warning("Brak nazw kategorii (%s): %s", kind, e)
                self._cat_names[kind] = {}
        return self._cat_names.get(kind, {})

    def live_categories(self) -> List[Category]:
        return self._categories("get_live_categories", KIND_LIVE)

    def vod_categories(self) -> List[Category]:
        return self._categories("get_vod_categories", KIND_VOD)

    def series_categories(self) -> List[Category]:
        return self._categories("get_series_categories", KIND_SERIES)

    # ------------------------------------------------------------ live
    def live_streams(self, category_id: Optional[str] = None) -> List[Channel]:
        params = {"category_id": category_id} if category_id else {}
        data = self._get("get_live_streams", **params)
        cats = self._cat_map(KIND_LIVE)
        out = []
        skipped = 0
        for item in _as_list(data, "get_live_streams"):
            if not isinstance(item, dict):
                skipped += 1
                continue
            name = _to_str(item.get("name"))
            sid = _to_int(item.get("stream_id"))
            if not name or sid is None:
                skipped += 1
                continue
            gid = _to_str(item.get("category_id"))
            if not gid and isinstance(item.get("category_ids"), list) and item["category_ids"]:
                gid = _to_str(item["category_ids"][0])
            out.append(Channel(
                name=name,
                stream_url=make_url(self.source, KIND_LIVE, sid),
                stream_id=sid,
                source_kind=KIND_LIVE,
                epg_id=_to_str(item.get("epg_channel_id")),
                logo_url=_to_str(item.get("stream_icon")),
                group=cats.get(gid, ""),
                group_id=gid,
                order=len(out),
                added=_to_int(item.get("added")) or 0,
                custom_sid=_to_str(item.get("custom_sid")),
                tv_archive=_to_int(item.get("tv_archive")) or 0,
                is_radio=_to_str(item.get("stream_type")).lower() == "radio_streams",
            ))
        if skipped:
            logger.info("Pominieto %d rekordow live bez nazwy lub stream_id", skipped)
        return out

    # ------------------------------------------------------------ VOD
    def vod_streams(self, category_id: str) -> List[Channel]:
        data = self._get("get_vod_streams", category_id=category_id)
        cats = self._cat_map(KIND_VOD)
        out = []
        for item in _as_list(data, "get_vod_streams"):
            if not isinstance(item, dict):
                continue
            name = _to_str(item.get("name")) or _to_str(item.get("title"))
            sid = _to_int(item.get("stream_id"))
            if not name or sid is None:
                continue
            ext = _to_str(item.get("container_extension")).lstrip(".").lower() or "mp4"
            gid = _to_str(item.get("category_id")) or str(category_id)
            out.append(Channel(
                name=name,
                stream_url=make_url(self.source, KIND_VOD, sid, ext),
                stream_id=sid,
                source_kind=KIND_VOD,
                logo_url=_to_str(item.get("stream_icon")),
                group=cats.get(gid, "") or cats.get(str(category_id), ""),
                group_id=gid,
                order=len(out),
                added=_to_int(item.get("added")) or 0,
                custom_sid=_to_str(item.get("custom_sid")),
                container_ext=ext,
                year=extract_year(item.get("year"), item.get("releasedate"), name),
            ))
        return out

    # ------------------------------------------------------------ seriale
    def series_list(self, category_id: str) -> List[SeriesInfo]:
        data = self._get("get_series", category_id=category_id)
        cats = self._cat_map(KIND_SERIES)
        out = []
        for item in _as_list(data, "get_series"):
            if not isinstance(item, dict):
                continue
            sid = _to_int(item.get("series_id"))
            name = _to_str(item.get("name")) or _to_str(item.get("title"))
            if sid is None or not name:
                continue
            gid = _to_str(item.get("category_id")) or str(category_id)
            out.append(SeriesInfo(
                series_id=sid, name=name,
                group=cats.get(gid, "") or cats.get(str(category_id), ""),
                group_id=gid,
                added=_to_int(item.get("last_modified")) or _to_int(item.get("added")) or 0,
                cover=_to_str(item.get("cover")),
                year=extract_year(item.get("year"), item.get("releaseDate"), item.get("releasedate"), name),
            ))
        return out

    def series_info_raw(self, series_id: int):
        """Surowa odpowiedz get_series_info (do cache)."""
        return self._get("get_series_info", series_id=int(series_id))

    def series_info(self, series_id: int) -> List[Channel]:
        return parse_series_info(self.series_info_raw(series_id), self.source, series_id)


# ====================================================================== M3U

def _parse_extinf(line: str):
    body = line[len("#EXTINF:"):] if line.upper().startswith("#EXTINF:") else line
    attrs = {}
    last_end = 0
    for m in _ATTR_RE.finditer(body):
        attrs[m.group(1).lower()] = m.group(2).strip()
        last_end = m.end()
    comma = body.find(",", last_end)
    name = body[comma + 1:].strip() if comma >= 0 else ""
    return attrs, name


def parse_m3u_lines(lines: Iterable[str], accept: Optional[Callable[[str, str], bool]] = None,
                    source: Optional[SourceInfo] = None) -> Iterator[Channel]:
    """Generator pozycji M3U. accept(kind, group) == False odrzuca wpis przed utworzeniem Channel."""
    pending = None          # (attrs, name)
    extgrp = ""
    order = 0
    first = True
    for raw in lines:
        if raw is None:
            continue
        line = raw.strip()
        if first:
            line = line.lstrip("\ufeff").strip()
            first = False
        if not line:
            continue
        if line.startswith("#"):
            upper = line[:10].upper()
            if upper.startswith("#EXTINF"):
                pending = _parse_extinf(line)
                extgrp = ""
            elif upper.startswith("#EXTGRP"):
                extgrp = line.split(":", 1)[1].strip() if ":" in line else ""
            continue
        url = line
        if pending is None:
            continue
        attrs, name = pending
        pending = None
        group = attrs.get("group-title", "") or extgrp
        extgrp = ""
        if not name:
            name = attrs.get("tvg-name", "")
        if not name:
            continue
        kind = classify_url(url, group, name)
        if accept is not None and not accept(kind, group):
            continue
        hx = detect_hidden_xtream(url)
        logo = attrs.get("tvg-logo", "")
        if logo.lower().startswith("data:"):
            logo = ""
        tv_archive = 0
        days = _to_int(attrs.get("catchup-days") or attrs.get("tvg-rec") or attrs.get("timeshift"))
        if days and days > 0:
            tv_archive = 1
        ch = Channel(
            name=name,
            stream_url=url,
            stream_id=hx[3] if hx else None,
            source_kind=kind,
            epg_id=attrs.get("tvg-id", ""),
            logo_url=logo,
            group=group,
            group_id=m3u_category_id(group),
            order=order,
            tv_archive=tv_archive,
            container_ext=_ext_of(url),
            is_radio=(attrs.get("radio", "").lower() == "true" or attrs.get("tvg-type", "").lower() == "radio"),
        )
        if kind == KIND_VOD:
            ch.year = extract_year(name)
        elif kind == KIND_EPISODE:
            m = _SXEX_RE.search(name)
            if m:
                ch.season = int(m.group(1))
                ch.episode = int(m.group(2))
                sname = name[:m.start()].strip(" -:|.\t")
                ch.series_name = sname or group or name
            else:
                ch.series_name = group or name
            ch.year = extract_year(name)
        order += 1
        yield ch


def _cancel_lines(lines: Iterable[str], cancel, progress, every: int = 2000) -> Iterator[str]:
    n = 0
    for ln in lines:
        n += 1
        if n % every == 0:
            _check_cancel(cancel)
        yield ln
    _check_cancel(cancel)


def _report(progress, stage: str, done: int, total: int, text: str) -> None:
    if progress is None:
        return
    try:
        progress(Progress(stage=stage, done=done, total=total, text=text))
    except Exception:
        logger.debug("Blad callbacku postepu", exc_info=True)


def _m3u_lines(source: SourceInfo, http: HttpClient, cancel=None) -> Iterator[str]:
    if source.kind == "m3u_file":
        return iter_file_lines(source.file_path, cancel)
    if source.kind == "m3u_url":
        return http.iter_lines(source.m3u_url)
    if source.kind == "xtream":
        return http.iter_lines(m3u_plus_url(source))
    raise SourceError("Nieznany rodzaj źródła: %s" % source.kind)


def _complete_categories(cats: List[Category], chans: List[Channel]) -> List[Category]:
    """Kategorie live w kolejnosci dostawcy, uzupelnione o te, ktore maja kanaly, a nie ma ich na
    liscie kategorii (Xtream bywa niespojny). Kanal bez kategorii trafia do NO_CATEGORY_ID."""
    out = []
    seen = set()
    for c in cats or []:
        cid = str(c.category_id or "")
        if cid and cid not in seen:
            seen.add(cid)
            out.append(c)
    for ch in chans:
        if ch.source_kind != KIND_LIVE:
            continue
        gid = str(ch.group_id or "")
        if not gid:
            gid = ch.group_id = NO_CATEGORY_ID
            if not ch.group:
                ch.group = NO_CATEGORY_NAME
        if gid not in seen:
            seen.add(gid)
            out.append(Category(category_id=gid, name=ch.group or ("Kategoria %s" % gid), kind=KIND_LIVE))
    return out


def _fetch_live_xtream(source: SourceInfo, http: HttpClient, cancel=None, progress=None):
    """(kategorie live, kanaly) z API Xtream."""
    client = XtreamClient(source, http)
    _report(progress, "account", 0, 0, "Sprawdzanie konta")
    client.account_info()
    _check_cancel(cancel)
    _report(progress, "live", 0, 0, "Pobieranie kategorii kanałów")
    cats = client.live_categories()
    _check_cancel(cancel)
    _report(progress, "live", 0, 0, "Pobieranie listy kanałów")
    chans = client.live_streams()
    _check_cancel(cancel)
    _report(progress, "live", len(chans), len(chans), "Pobrano %d kanałów" % len(chans))
    return _complete_categories(cats, chans), chans


def _detect_hidden_in_head(head: List[str]):
    urls = [ln.strip() for ln in head if ln.strip() and not ln.strip().startswith("#")]
    live_urls = [u for u in urls if classify_url(u) == KIND_LIVE]
    if not live_urls:
        return None
    counter = collections.Counter()
    outs = collections.Counter()
    for u in live_urls:
        hx = detect_hidden_xtream(u)
        if hx is not None and hx[4] == KIND_LIVE:
            counter[(hx[0], hx[1], hx[2])] += 1
            outs["m3u8" if _ext_of(u) == "m3u8" else "ts"] += 1
    if not counter:
        return None
    (key, count), = counter.most_common(1)
    if count < 0.8 * len(live_urls):
        return None
    output = "m3u8" if outs["m3u8"] > outs["ts"] else "ts"
    return key[0], key[1], key[2], output


def fetch_live(source: SourceInfo, http: HttpClient, cancel=None,
               progress: Optional[Callable[[Progress], None]] = None) -> List[Channel]:
    """Kanaly na zywo. Xtream przez API; M3U strumieniowo (z wykryciem ukrytego Xtream)."""
    return fetch_live_catalog(source, http, cancel, progress)[1]


def fetch_live_catalog(source: SourceInfo, http: HttpClient, cancel=None,
                       progress: Optional[Callable[[Progress], None]] = None):
    """(kategorie live w kolejnosci dostawcy, kanaly). Xtream: category_id z panelu; M3U: kategorie
    z group-title w kolejnosci pierwszego wystapienia, id = m3u_category_id(group)."""
    if cancel is None:
        cancel = http.cancel
    if source.kind == "xtream":
        if not getattr(source, "_output_from_link", False):
            fmt = (http.options.stream_format or "ts").lower()
            source.output = "m3u8" if fmt == "m3u8" else "ts"
        return _fetch_live_xtream(source, http, cancel, progress)

    accept_live = lambda kind, group: kind == KIND_LIVE  # noqa: E731
    _report(progress, "live", 0, 0, "Pobieranie listy M3U")
    lines = _m3u_lines(source, http, cancel)
    if source.kind == "m3u_url":
        head = list(itertools.islice(lines, 200))
        hidden = _detect_hidden_in_head(head)
        if hidden is not None:
            base, user, pw, output = hidden
            try:
                lines.close()
            except Exception:
                pass
            _register(user, pw)
            try:
                host = (urlsplit(base).hostname or "").lower()
            except ValueError:
                host = source.host
            hs = SourceInfo(kind="xtream", base_url=base, host=host, username=user, password=pw,
                            output=output, hidden_xtream=True)
            try:
                catalog = _fetch_live_xtream(hs, http, cancel, progress)
            except CancelledError:
                raise
            except PLMakerError as e:
                logger.warning("Lista wskazuje na panel Xtream, ale API nie dziala (%s) - uzywam M3U", e)
                lines = _m3u_lines(source, http, cancel)
            else:
                source.hidden_xtream = True
                source.base_url = base
                source.host = host
                source.username = user
                source.password = pw
                source.output = output
                logger.info("Wykryto ukryty panel Xtream: %s", source.masked())
                return catalog
        else:
            lines = itertools.chain(head, lines)
    out = []
    cats = collections.OrderedDict()   # id -> Category, kolejnosc pierwszego wystapienia
    for ch in parse_m3u_lines(_cancel_lines(lines, cancel, progress), accept_live, source):
        out.append(ch)
        if ch.group_id not in cats:
            cats[ch.group_id] = Category(category_id=ch.group_id, name=ch.group or NO_CATEGORY_NAME,
                                         kind=KIND_LIVE)
        if len(out) % 1000 == 0:
            _report(progress, "live", len(out), 0, "Wczytano %d kanałów" % len(out))
    _report(progress, "live", len(out), len(out), "Wczytano %d kanałów" % len(out))
    return list(cats.values()), out


def fetch_m3u(source: SourceInfo, http: HttpClient, accept: Callable[[str, str], bool], cancel=None,
              progress=None) -> Dict[str, List[Channel]]:
    """Jedno przejscie po M3U: {"live": [...], "vod": [...], "episode": [...]}."""
    if cancel is None:
        cancel = http.cancel
    result: Dict[str, List[Channel]] = {KIND_LIVE: [], KIND_VOD: [], KIND_EPISODE: []}
    _report(progress, "live", 0, 0, "Pobieranie listy M3U")
    lines = _m3u_lines(source, http, cancel)
    n = 0
    for ch in parse_m3u_lines(_cancel_lines(lines, cancel, progress), accept, source):
        result.setdefault(ch.source_kind, []).append(ch)
        n += 1
        if n % 2000 == 0:
            _report(progress, "live", n, 0, "Wczytano %d pozycji" % n)
    _report(progress, "live", n, n, "Wczytano %d pozycji (kanaly %d, VOD %d, odcinki %d)"
            % (n, len(result[KIND_LIVE]), len(result[KIND_VOD]), len(result[KIND_EPISODE])))
    return result


def fetch_vod(client: XtreamClient, categories: List[Category], cancel=None, progress=None) -> Iterator[Channel]:
    """VOD per kategoria (pamiec). Blad jednej kategorii jest logowany; gdy padna wszystkie - wyjatek."""
    if cancel is None:
        cancel = client.http.cancel
    total = len(categories)
    failed = 0
    last_error = None
    for i, cat in enumerate(categories):
        _check_cancel(cancel)
        _report(progress, "vod", i, total, "VOD: %s" % cat.name)
        try:
            items = client.vod_streams(cat.category_id)
        except CancelledError:
            raise
        except AuthError:
            raise
        except PLMakerError as e:
            failed += 1
            last_error = e
            logger.warning("Kategoria VOD '%s' pominieta: %s", cat.name, e)
            continue
        for ch in items:
            if not ch.group:
                ch.group = cat.name
            yield ch
        del items
    _report(progress, "vod", total, total, "VOD: gotowe")
    if total and failed == total and last_error is not None:
        raise last_error


def fetch_series_catalog(client: XtreamClient, categories: List[Category], cancel=None) -> List[SeriesInfo]:
    if cancel is None:
        cancel = client.http.cancel
    out: List[SeriesInfo] = []
    failed = 0
    last_error = None
    for cat in categories:
        _check_cancel(cancel)
        try:
            items = client.series_list(cat.category_id)
        except CancelledError:
            raise
        except AuthError:
            raise
        except PLMakerError as e:
            failed += 1
            last_error = e
            logger.warning("Kategoria seriali '%s' pominieta: %s", cat.name, e)
            continue
        for s in items:
            if not s.group:
                s.group = cat.name
            out.append(s)
    if categories and failed == len(categories) and last_error is not None:
        raise last_error
    return out


def fetch_series_episodes(client: XtreamClient, series: List[SeriesInfo], cache: "DiskCache",
                          threads: int = 4, pause_ms: int = 250, cancel=None,
                          progress=None) -> Iterator[tuple]:
    """yield (SeriesInfo, List[Channel]) albo (SeriesInfo, Exception) w kolejnosci wejscia."""
    if cancel is None:
        cancel = client.http.cancel
    series = list(series)
    total = len(series)
    if not total:
        return
    threads = max(1, int(threads or 1))
    pause = max(0, int(pause_ms or 0)) / 1000.0
    host = client.source.host or (urlsplit(client.source.base_url).hostname or "").lower()

    def _task(info: SeriesInfo):
        _check_cancel(cancel)
        key = "series_info:%s:%s" % (host, info.series_id)
        data = cache.get(key) if cache is not None else None
        fresh = data is None
        if fresh:
            data = client.series_info_raw(info.series_id)
        episodes = parse_series_info(data, client.source, info.series_id, info.name, info.group, info.group_id)
        if fresh:
            if cache is not None and episodes:   # pusta odpowiedz (chwilowy blad panelu) nie na 24 h
                cache.put(key, data)
            if pause:
                _backoff_wait(cancel, pause)
        return episodes

    window = threads * 2
    pending = collections.deque()
    it = iter(series)
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=threads, thread_name_prefix="PLMaker-series")
    done = 0
    try:
        while True:
            while len(pending) < window:
                _check_cancel(cancel)
                try:
                    info = next(it)
                except StopIteration:
                    break
                pending.append((info, executor.submit(_task, info)))
            if not pending:
                break
            info, fut = pending.popleft()
            while True:
                if cancel is not None and cancel.is_set():
                    raise CancelledError("Przerwano")
                finished, _ = concurrent.futures.wait([fut], timeout=0.2)
                if finished:
                    break
            exc = fut.exception()
            done += 1
            if isinstance(exc, CancelledError):
                raise exc
            if exc is not None:
                logger.warning("Serial '%s' (id %s) pominiety: %s", info.name, info.series_id, exc)
                _report(progress, "series", done, total, "Seriale: %s (blad)" % info.name)
                yield (info, exc)
            else:
                _report(progress, "series", done, total, "Seriale: %s" % info.name)
                yield (info, fut.result())
    finally:
        for _info, f in pending:
            f.cancel()
        try:
            executor.shutdown(wait=False, cancel_futures=True)
        except TypeError:  # pragma: no cover - Python < 3.9
            executor.shutdown(wait=False)


# ====================================================================== cache

def _cache_payload(key: str, t: int, value) -> bytes:
    """Bajty jak json.dumps({"k", "t", "v"}, ensure_ascii=False, separators=(",", ":")).encode(), ale duza
    lista (caly katalog filmow) paczkami po JSON_DUMP_ITEMS - jedno json.dumps 40 MB trzymalo GIL sekundami."""
    def dumps(obj):
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    if not isinstance(value, list) or len(value) <= JSON_DUMP_ITEMS:
        return dumps({"k": key, "t": t, "v": value}).encode("utf-8")
    parts = []
    for i in range(0, len(value), JSON_DUMP_ITEMS):
        parts.append(dumps(value[i:i + JSON_DUMP_ITEMS])[1:-1].encode("utf-8"))
    head = dumps({"k": key, "t": t, "v": []})[:-3]       # '{"k":...,"t":...,"v":'
    return head.encode("utf-8") + b"[" + b",".join(parts) + b"]}"


_CACHE_HEAD = re.compile(r'\{"k":("(?:[^"\\]|\\.)*"),"t":(-?\d+(?:\.\d+)?),"v":[ \t\n\r]*\[')
_CACHE_SMALL = 1024 * 1024        # cache: mniejsze pliki (po gzip) jednym json.loads jak dotad


def _cache_load(data: bytes):
    """Koperta {"k","t","v"} z bajtow pliku cache. Duza lista (caly katalog) jest parsowana kawalkami jak
    w parse_json_bytes - jedno json.loads 50 MB seriali trzymalo GIL sekundami i zamrazalo GUI. Male
    wartosci, slowniki i pliki starszych wersji (inny uklad naglowka) jak dotad. Bledy: ValueError."""
    if len(data) <= _CACHE_SMALL:
        return json.loads(data.decode("utf-8"))
    src = _JsonText(data)
    buf = ""
    m = None
    while not src.done and len(buf) < 65536:
        buf += src.next()
        m = _CACHE_HEAD.match(buf)
        if m:
            break
    if m is None:
        return json.loads(data.decode("utf-8"))
    value = _json_array(src, buf, m.end(), tail="}")
    return {"k": json.loads(m.group(1)), "t": json.loads(m.group(2)), "v": value}


class DiskCache:
    """Cache odpowiedzi JSON na dysku: <sha1(klucz)>.json.gz, 0600, TTL."""

    SUFFIX = ".json.gz"

    def __init__(self, directory: str, ttl_seconds: int):
        self.directory = directory
        self.ttl = max(0, int(ttl_seconds))
        self._ok = True
        try:
            compat.ensure_dir(directory, 0o700)
        except OSError as e:
            self._ok = False
            logger.warning("Cache niedostepny (%s): %s", directory, e)

    def _path(self, key: str) -> str:
        return os.path.join(self.directory, hashlib.sha1(key.encode("utf-8")).hexdigest() + self.SUFFIX)

    def has(self, key: str) -> bool:
        """Plik pod kluczem istnieje (bez wczytywania - dla watku GUI)."""
        return os.path.isfile(self._path(key))

    def get(self, key: str):
        p = self._path(key)
        try:
            with open(p, "rb") as f:
                raw = f.read()
        except OSError:
            return None
        try:
            obj = _cache_load(gzip.decompress(raw))
            if not isinstance(obj, dict) or obj.get("k") != key:
                return None
            ts = float(obj.get("t", 0))
        except (OSError, EOFError, ValueError, TypeError, RecursionError, zlib.error):
            compat.remove_file(p)
            return None
        if _now() - ts > self.ttl:
            return None
        return obj.get("v")

    def get_with_age(self, key: str):
        """(wartosc, wiek w s) bez sprawdzania TTL - do 'pokaz od razu, odswiez w tle'. (None, 0) gdy brak."""
        p = self._path(key)
        try:
            with open(p, "rb") as f:
                raw = f.read()
            obj = _cache_load(gzip.decompress(raw))
        except (OSError, EOFError, ValueError, TypeError, RecursionError, zlib.error):
            return None, 0
        if not isinstance(obj, dict) or obj.get("k") != key:
            return None, 0
        try:
            age = max(0.0, _now() - float(obj.get("t", 0)))
        except (TypeError, ValueError):
            age = float("inf")
        return obj.get("v"), age

    def put(self, key: str, value) -> None:
        if not self._ok:
            return
        try:
            payload = _cache_payload(key, int(_now()), value)
            data = gzip.compress(payload, compresslevel=6, mtime=0)
            compat.atomic_write_bytes(self._path(key), data, 0o600)
        except (OSError, TypeError, ValueError) as e:
            logger.warning("Zapis do cache nieudany: %s", e)

    def _files(self) -> List[str]:
        try:
            names = os.listdir(self.directory)
        except OSError:
            return []
        return [os.path.join(self.directory, n) for n in names if n.endswith(self.SUFFIX)]

    def purge_expired(self, max_files: int = 20000) -> int:
        now = _now()
        removed = 0
        alive = []
        for p in self._files():
            try:
                mtime = os.path.getmtime(p)
            except OSError:
                continue
            if now - mtime > self.ttl:
                if compat.remove_file(p):
                    removed += 1
            else:
                alive.append((mtime, p))
        if max_files and len(alive) > max_files:
            alive.sort()
            for _mtime, p in alive[: len(alive) - max_files]:
                if compat.remove_file(p):
                    removed += 1
        # pozostalosci po przerwanych zapisach
        try:
            for n in os.listdir(self.directory):
                if ".tmp." in n:
                    compat.remove_file(os.path.join(self.directory, n))
        except OSError:
            pass
        return removed

    def clear(self) -> int:
        removed = 0
        for p in self._files():
            if compat.remove_file(p):
                removed += 1
        return removed


# ====================================================================== sonda URL i pobieranie z Range (2.0)

def _range_request(url: str, options: Optional[Options], start: int = 0, end: Optional[int] = None):
    """urllib z naglowkiem Range. Zwraca odpowiedz (do zamkniecia przez wolajacego). Bledy jako
    FetchError/AuthError z zamaskowanym URL-em - nigdy z loginem/haslem."""
    opts = options or Options.defaults()
    if not url.lower().startswith(("http://", "https://")):
        raise FetchError("Obslugiwane sa tylko adresy http:// i https://.", log.mask_url(url))
    headers = {"User-Agent": opts.user_agent or "VLC/3.0.21 LibVLC/3.0.21", "Accept": "*/*",
               "Connection": "close"}
    if start or end is not None:
        headers["Range"] = "bytes=%d-%s" % (max(0, int(start)), "" if end is None else int(end))
    req = urllib.request.Request(url, headers=headers)
    timeout = max(1, int(getattr(opts, "timeout_read", 30) or 30))
    kw = {"timeout": timeout}
    if url.lower().startswith("https:"):
        ctx = ssl.create_default_context()
        if not getattr(opts, "verify_ssl", True):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        kw["context"] = ctx
    mu = log.mask_url(url)
    try:
        return urllib.request.urlopen(req, **kw)
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            e.close()
        except Exception:
            pass
        if status in AUTH_STATUSES:
            raise AuthError("Serwer odrzucił dane logowania (HTTP %d)." % status, mu, status)
        raise FetchError("Serwer zwrócił błąd HTTP %d." % status, mu, status)
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
        reason = getattr(e, "reason", e)
        raise FetchError("Błąd połączenia z serwerem: %s" % log.mask(str(reason))[:160], mu)


def probe_url(url: str, options: Optional[Options] = None, opener=None) -> dict:
    """Szybki test adresu strumienia/serwera: pierwsze bajty przez Range. {ok, status, ms, error}.
    opener(url) -> odpowiedz (testy)."""
    t0 = time.monotonic()
    try:
        resp = opener(url) if opener is not None else _range_request(url, options, 0, 187)
        try:
            status = int(getattr(resp, "status", None) or 200)
            try:
                resp.read(188)
            except (OSError, http.client.HTTPException, ValueError) as e:   # timeout/reset przy czytaniu
                return {"ok": False, "status": status, "ms": int((time.monotonic() - t0) * 1000),
                        "error": "Blad odczytu ze strumienia: %s" % log.mask(str(e))[:160]}
        finally:
            try:
                resp.close()
            except Exception:
                pass
    except FetchError as e:
        return {"ok": False, "status": getattr(e, "status", None), "ms": int((time.monotonic() - t0) * 1000),
                "error": log.mask(str(e))}
    return {"ok": 200 <= status < 300, "status": status, "ms": int((time.monotonic() - t0) * 1000), "error": ""}


def open_range(url: str, options: Optional[Options] = None, start: int = 0):
    """(odpowiedz, calkowity_rozmiar_albo_0, wznowiono: bool) - do pobierania plikow VOD z wznawianiem."""
    resp = _range_request(url, options, start)
    status = int(getattr(resp, "status", None) or 200)
    headers = getattr(resp, "headers", None)
    total = 0
    resumed = False
    try:
        cr = (headers.get("Content-Range") or "") if headers is not None else ""
        cl = int((headers.get("Content-Length") or 0)) if headers is not None else 0
    except (TypeError, ValueError):
        cr, cl = "", 0
    if status == 206 and start:
        resumed = True
        m = re.search(r"/(\d+)\s*$", cr)
        total = int(m.group(1)) if m else start + cl
    else:
        total = cl
    return resp, total, resumed
