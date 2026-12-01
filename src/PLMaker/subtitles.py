# -*- coding: utf-8 -*-
# PLMaker - napisy z OpenSubtitles (REST API v1, api.opensubtitles.com): wyszukiwanie po tytule + roku
# (+ tmdb/imdb, sezon/odcinek dla seriali), pobranie .srt do cache i konwersja na UTF-8 (cp1250/ISO-8859-2).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# EKSPERYMENTALNE. Modul bez importow enigma2 - logika testowalna na PC (transport HTTP wstrzykiwany).
# Klucz API, haslo i token: log.register_secret (maskowane w logu), nigdy w komunikatach bledow.
#
# API dla Playera:
#   client = OpenSubtitles(config_from_options(opts))
#   subs = client.find_subtitles(item, info)     # w watku (compat.run_in_thread) - siec
#   path = client.download(subs[0]["id"])        # w watku; zwraca sciezke .srt w UTF-8
#   ref = subtitle_service_ref(refstr, path)      # 4097 + &suburi=file://... (patrz nizej)
#
# Co dziala na OpenATV 7.5 (sprawdzone w zrodlach enigma2/serviceapp):
#  * servicemp3 (4097, GStreamer) czyta "&suburi=<URI>" doklejone do adresu w referencji uslugi i ustawia
#    playbin.suburi - zewnetrzny .srt dziala takze dla strumienia http; napisy wybiera sie potem zwyklym
#    SUBTITLE (InfoBarSubtitleSupport). Wartosc idzie do GStreamera bez zmian, wiec musi byc URI (file:///...).
#  * ServiceApp (5002 exteplayer3 / 5001 gstplayer) szuka zewnetrznych napisow TYLKO na dysku obok pliku
#    (<nazwa>.srt, katalog Subs/, inne .srt w katalogu) - dla strumienia http nic nie znajdzie. Dla 5002
#    trzeba wiec przelaczyc odtwarzanie na 4097 z suburi (subtitle_service_ref robi to automatycznie)
#    albo zapisac .srt obok pobranego pliku (place_next_to - "Pobierz na dysk").
#  * Gdy ServiceApp zastepuje servicemp3 (ServiceApp: "servicemp3 replace" = tak), 4097 tez obsluguje
#    ServiceApp i suburi jest ignorowane - wtedy dziala tylko wariant z plikiem na dysku.
from __future__ import annotations

import json
import os
import re
import threading
import time
import zlib
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, quote_plus, urlencode

from . import __version__, compat, log

_log = log.get_logger(__name__)

API_HOST = "api.opensubtitles.com"
API_PATH = "/api/v1"
USER_AGENT = "PLMaker v%s" % __version__
CACHE_DIR = "/tmp/plmaker_subs"
CACHE_MAX_FILES = 40
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_SRT_BYTES = 2 * 1024 * 1024
TIMEOUT_S = 15
MIN_INTERVAL_S = 0.5           # API: max 5 zapytan/s z jednego IP - zostawiamy zapas
RETRY_429_MAX_S = 10
MAX_RESULTS = 30

# Klucze ustawien (do dopisania w settings._DEFS / LABELS) - patrz SETTINGS ponizej
SETTINGS = (
    # (klucz, rodzaj, domyslna, etykieta PL)
    ("subs_enabled", "yesno", False, "Napisy z OpenSubtitles"),
    ("subs_api_key", "text", "", "Klucz API OpenSubtitles"),
    ("subs_lang", "select", "pl", "Język napisów"),
    ("subs_fallback_en", "yesno", True, "Angielskie, gdy brak polskich"),
    ("subs_username", "text", "", "Login OpenSubtitles (opcjonalnie)"),
    ("subs_password", "text", "", "Hasło OpenSubtitles (opcjonalnie)"),
)
MENU_FIND = "Napisy z OpenSubtitles…"
MENU_OFF = "Wyłącz napisy zewnętrzne"

MSG_NO_KEY = "Brak klucza API OpenSubtitles. Wpisz go w Zaawansowane → Funkcje eksperymentalne."
MSG_BAD_KEY = "OpenSubtitles odrzucił klucz API. Sprawdź go w Zaawansowane → Funkcje eksperymentalne."
MSG_LOGIN = "Nie udało się zalogować do OpenSubtitles (login lub hasło) – pobieram bez logowania."
MSG_QUOTA = "Wyczerpany dzienny limit pobrań napisów OpenSubtitles. Zaloguj się albo spróbuj jutro."
MSG_BUSY = "OpenSubtitles jest przeciążony (za dużo zapytań). Spróbuj za chwilę."
MSG_NET = "Brak połączenia z OpenSubtitles."
MSG_NONE = "Nie znaleziono napisów."
MSG_BAD_FILE = "Pobrany plik nie wygląda na napisy .srt."


class SubtitleError(Exception):
    """Blad z polskim komunikatem dla uzytkownika (bez klucza API i hasla)."""

    def __init__(self, msg: str, code: int = 0):
        Exception.__init__(self, msg)
        self.code = code


class SubtitleConfig(object):
    def __init__(self, api_key: str = "", lang: str = "pl", fallback_en: bool = True, username: str = "",
                 password: str = "", cache_dir: str = CACHE_DIR):
        self.api_key = str(api_key or "").strip()
        self.lang = (str(lang or "pl").strip().lower() or "pl")[:5]
        self.fallback_en = bool(fallback_en)
        self.username = str(username or "").strip()
        self.password = str(password or "")
        self.cache_dir = cache_dir
        for s in (self.api_key, self.password):
            if s:
                log.register_secret(s)

    def languages(self) -> List[str]:
        out = [self.lang]
        if self.fallback_en and "en" not in out:
            out.append("en")
        return out

    def __repr__(self):  # nigdy klucza ani hasla
        return "SubtitleConfig(lang=%r, fallback_en=%r, login=%s)" % (self.lang, self.fallback_en,
                                                                        bool(self.username))


_SECRET_KEYS = ("subs_api_key", "subs_username", "subs_password")


def _stored_secrets() -> dict:
    """Klucz API, login i haslo z extras.json (0600) - nigdy z /etc/enigma2/settings."""
    try:
        from . import notify_ext
        cfg = notify_ext.load_extras()
    except Exception:  # noqa: BLE001
        return {}
    return dict((k, str(cfg.get(k) or "")) for k in _SECRET_KEYS)


def config_from_options(opts, secrets: Optional[dict] = None) -> SubtitleConfig:
    """Options (settings.get_options()) -> SubtitleConfig. Jezyk i "angielskie zapasowo" z Options, klucz API,
    login i haslo z extras.json (secrets=None -> odczyt pliku); wartosc na opts (np. w testach) ma pierwszenstwo."""
    g = lambda k, d: getattr(opts, k, d)  # noqa: E731
    if secrets is None and not all(getattr(opts, k, "") for k in _SECRET_KEYS):
        secrets = _stored_secrets()
    sec = secrets or {}
    s = lambda k: g(k, "") or sec.get(k, "")  # noqa: E731
    return SubtitleConfig(s("subs_api_key"), g("subs_lang", "pl"), g("subs_fallback_en", True),
                          s("subs_username"), s("subs_password"))


# ---------------------------------------------------------------- transport i limit zapytan

def urllib_transport(method: str, url: str, headers: dict, body: Optional[bytes], timeout: int,
                     max_bytes: int) -> Tuple[int, dict, bytes]:
    """(status, naglowki z malymi literami, tresc). Bledy HTTP zwracane jako status, bledy sieci -> wyjatek."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        try:
            data = e.read(64 * 1024)
        except Exception:  # noqa: BLE001
            data = b""
        return int(e.code), dict((k.lower(), v) for k, v in (e.headers or {}).items()), data
    except Exception as e:  # noqa: BLE001 - DNS, timeout, SSL
        raise SubtitleError("%s (%s)" % (MSG_NET, type(e).__name__))
    with resp:
        data = resp.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise SubtitleError("Odpowiedź OpenSubtitles jest za duża.")
        return int(resp.status), dict((k.lower(), v) for k, v in resp.headers.items()), data


class RateLimiter(object):
    """Minimalny odstep miedzy zapytaniami (wspolny dla watkow)."""

    def __init__(self, min_interval: float = MIN_INTERVAL_S, clock: Callable = time.monotonic,
                 sleep: Callable = time.sleep):
        self.min_interval = float(min_interval)
        self.clock = clock
        self.sleep = sleep
        self._lock = threading.Lock()
        self._last = None

    def wait(self) -> None:
        with self._lock:
            now = self.clock()
            if self._last is not None:
                delay = self.min_interval - (now - self._last)
                if delay > 0:
                    self.sleep(delay)
                    now = self.clock()
            self._last = now


_LIMITER = RateLimiter()


# ---------------------------------------------------------------- kodowanie

_PL_CHARS = set("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")
_SUSPECT = set("±¶¼¡¦¬šťľŠŤĽ¥ˇ¹¿") | set(chr(c) for c in range(0x80, 0xA0))


def _score(text: str) -> int:
    good = sum(1 for ch in text if ch in _PL_CHARS)
    bad = sum(1 for ch in text if ch in _SUSPECT)
    return good - 3 * bad


def to_utf8(data: bytes, lang: str = "pl") -> str:
    """Tresc .srt (bytes) -> tekst. UTF-8 (z/bez BOM), UTF-16 z BOM, inaczej cp1250 / ISO-8859-2 / cp1252
    wg liczby polskich liter i znakow podejrzanych. Konce linii -> '\\n'."""
    if data[:2] == b"\x1f\x8b":
        # limit po rozpakowaniu: 2 MB gzipa z zerami to ~2 GB w pamieci dekodera (OOM-killer na enigma2)
        dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            data = dec.decompress(data, MAX_SRT_BYTES * 4)
        except zlib.error:
            raise SubtitleError(MSG_BAD_FILE)
        if dec.unconsumed_tail:
            raise SubtitleError(MSG_BAD_FILE)
    if data[:3] == b"\xef\xbb\xbf":
        text = data[3:].decode("utf-8", "replace")
    elif data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16", "replace")
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            cands = ("cp1250", "iso8859_2", "cp1252") if lang in ("pl", "cs", "sk", "hu") else \
                ("cp1252", "cp1250", "iso8859_2")
            best, best_score = None, None
            for enc in cands:
                t = data.decode(enc, "replace")
                s = _score(t) - 5 * t.count("�")
                if best_score is None or s > best_score:
                    best, best_score = t, s
            text = best
    return text.replace("\r\n", "\n").replace("\r", "\n")


_SRT_TIME_RE = re.compile(r"\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}\s*-->\s*\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}")


def looks_like_srt(text: str) -> bool:
    return bool(_SRT_TIME_RE.search(text[:20000]))


# ---------------------------------------------------------------- dane pozycji

def _int(v) -> Optional[int]:
    try:
        n = int(str(v).strip())
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def _imdb(v) -> Optional[int]:
    """'tt0133093' / '133093' / 'https://www.imdb.com/title/tt0133093/' -> 133093."""
    m = re.search(r"(?:tt)?(\d{3,10})", str(v or ""))
    return _int(m.group(1)) if m else None


def ids_from_info(*sources) -> Dict[str, int]:
    """tmdb_id/imdb_id z pozycji listy albo surowego get_vod_info (info.tmdb_id, info.imdb_id, tmdb_url...)."""
    out = {}
    for src in sources:
        if not isinstance(src, dict):
            continue
        for d in (src, src.get("info") if isinstance(src.get("info"), dict) else {}):
            if "tmdb_id" not in out:
                t = _int(d.get("tmdb_id")) or _int(d.get("tmdb"))
                if not t and d.get("tmdb_url"):
                    m = re.search(r"/(?:movie|tv)/(\d+)", str(d.get("tmdb_url")))
                    t = _int(m.group(1)) if m else None
                if t:
                    out["tmdb_id"] = t
            if "imdb_id" not in out:
                i = _imdb(d.get("imdb_id") or d.get("imdb") or d.get("imdb_url") or "")
                if i:
                    out["imdb_id"] = i
    return out


def _clean_title(raw) -> Tuple[str, Optional[int]]:
    try:
        from .player import parse_title
        title, _tags, year = parse_title(raw)
    except Exception:  # noqa: BLE001
        title, year = str(raw or ""), None
    title = re.sub(r"\s+", " ", title or "").strip()
    return title, year


def search_params(item: dict, info: Optional[dict] = None, languages=("pl",)) -> Dict[str, str]:
    """Parametry GET /subtitles: alfabetycznie, male litery (zalecenie API - bez przekierowan).
    Film: tmdb_id/imdb_id albo query+year. Odcinek: parent_tmdb_id/parent_imdb_id albo query (nazwa serialu)
    + season_number + episode_number."""
    item = item or {}
    info = info or {}
    ids = ids_from_info(info, item)
    kind = item.get("kind")
    p = {"languages": ",".join(sorted(set(l.lower() for l in languages if l)))}
    if kind == "episode" or item.get("series_name"):
        title, year = _clean_title(item.get("series_name") or info.get("name") or item.get("name"))
        season, episode = _int(item.get("season")), _int(item.get("episode"))
        p["type"] = "episode"
        if season:
            p["season_number"] = str(season)
        if episode:
            p["episode_number"] = str(episode)
        if ids.get("tmdb_id"):
            p["parent_tmdb_id"] = str(ids["tmdb_id"])
        elif ids.get("imdb_id"):
            p["parent_imdb_id"] = str(ids["imdb_id"])
        else:
            p["query"] = title.lower()
    else:
        title, year = _clean_title(item.get("name") or info.get("name"))
        year = _int(item.get("year")) or _int(info.get("year")) or year
        p["type"] = "movie"
        if ids.get("tmdb_id"):
            p["tmdb_id"] = str(ids["tmdb_id"])
        elif ids.get("imdb_id"):
            p["imdb_id"] = str(ids["imdb_id"])
        else:
            p["query"] = title.lower()
            if year:
                p["year"] = str(year)
    if "query" in p and not p["query"]:
        raise SubtitleError(MSG_NONE)
    return dict(sorted(p.items()))


def _norm_result(entry: dict) -> List[dict]:
    a = entry.get("attributes") if isinstance(entry, dict) else None
    if not isinstance(a, dict):
        return []
    out = []
    for f in a.get("files") or []:
        fid = _int((f or {}).get("file_id"))
        if not fid:
            continue
        out.append({
            "id": fid,
            "subtitle_id": str(entry.get("id") or a.get("subtitle_id") or ""),
            "language": str(a.get("language") or "").lower(),
            "release": str(a.get("release") or (f or {}).get("file_name") or ""),
            "file_name": str((f or {}).get("file_name") or ""),
            "downloads": _int(a.get("download_count")) or 0,
            "hearing_impaired": bool(a.get("hearing_impaired")),
            "trusted": bool(a.get("from_trusted")),
            "machine": bool(a.get("machine_translated") or a.get("ai_translated")),
            "fps": a.get("fps") or 0,
        })
    return out


def result_label(sub: dict) -> str:
    """Wiersz w ChoiceBox: 'PL · Matrix.1999.1080p.BluRay · 12345 pobrań'."""
    parts = [(sub.get("language") or "?").upper(), sub.get("release") or sub.get("file_name") or "napisy"]
    if sub.get("downloads"):
        parts.append("%d pobrań" % sub["downloads"])
    if sub.get("hearing_impaired"):
        parts.append("dla niesłyszących")
    if sub.get("machine"):
        parts.append("tłumaczenie maszynowe")
    return " · ".join(parts)


# ---------------------------------------------------------------- klient

class OpenSubtitles(object):
    def __init__(self, config: SubtitleConfig, transport: Optional[Callable] = None,
                 limiter: Optional[RateLimiter] = None, sleep: Callable = time.sleep):
        self.config = config
        self.transport = transport or urllib_transport
        self.limiter = limiter or _LIMITER
        self.sleep = sleep
        self.host = API_HOST
        self.token = ""
        self._login_failed = False
        self.remaining = None          # pozostale pobrania (z odpowiedzi /download)
        self._lang = {}                # file_id -> jezyk (nazwa pliku w cache)

    # --- HTTP
    def _headers(self, auth: bool = False) -> dict:
        if not self.config.api_key:
            raise SubtitleError(MSG_NO_KEY)
        h = {"Api-Key": self.config.api_key, "User-Agent": USER_AGENT, "Accept": "application/json"}
        if auth and self.token:
            h["Authorization"] = "Bearer " + self.token
        return h

    def _call(self, method: str, path: str, params: Optional[dict] = None, body: Optional[dict] = None,
              auth: bool = False) -> dict:
        url = "https://%s%s%s" % (self.host, API_PATH, path)
        if params:
            url += "?" + urlencode(params, quote_via=quote_plus, safe=",")
        headers = self._headers(auth)
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        for attempt in (0, 1):
            self.limiter.wait()
            status, rh, raw = self.transport(method, url, headers, data, TIMEOUT_S, MAX_JSON_BYTES)
            if status == 429 and attempt == 0:
                wait = _int((rh or {}).get("retry-after")) or 1
                if wait <= RETRY_429_MAX_S:
                    _log.info("OpenSubtitles: 429, ponowienie za %d s", wait)
                    self.sleep(wait)
                    continue
            break
        if status in (401, 403):
            raise SubtitleError(MSG_BAD_KEY, status)
        if status == 429:
            raise SubtitleError(MSG_BUSY, status)
        if status == 406 and path == "/download":
            raise SubtitleError(MSG_QUOTA, status)
        if status >= 400:
            _log.warning("OpenSubtitles %s %s: HTTP %d", method, path, status)
            raise SubtitleError("OpenSubtitles: błąd HTTP %d." % status, status)
        try:
            out = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            raise SubtitleError("Niepoprawna odpowiedź OpenSubtitles.")
        return out if isinstance(out, dict) else {}

    # --- logowanie (opcjonalne: wiekszy limit pobran)
    def login(self) -> bool:
        if self.token:
            return True
        if not self.config.username or not self.config.password or self._login_failed:
            return False
        try:
            res = self._call("POST", "/login", body={"username": self.config.username,
                                                     "password": self.config.password})
        except SubtitleError as e:
            if e.code in (401, 403):
                self._login_failed = True
                _log.warning("OpenSubtitles: logowanie nieudane")
                return False
            raise
        token = str(res.get("token") or "")
        if not token:
            self._login_failed = True
            return False
        log.register_secret(token)
        self.token = token
        base = str(res.get("base_url") or "").strip().rstrip("/")
        base = re.sub(r"^https?://", "", base).split("/")[0]
        if re.match(r"^[a-z0-9-]+\.opensubtitles\.com$", base):
            self.host = base           # konta VIP: vip-api.opensubtitles.com
        return True

    # --- wyszukiwanie
    def search(self, params: dict) -> List[dict]:
        res = self._call("GET", "/subtitles", params=params)
        out = []
        for entry in res.get("data") or []:
            out.extend(_norm_result(entry))
        return out

    def find_subtitles(self, item: dict, info: Optional[dict] = None) -> List[dict]:
        """Lista napisow (najpierw jezyk z ustawien, potem en, gdy wlaczone i brak w pierwszym jezyku),
        posortowana: zaufane, nie maszynowe, liczba pobran. Element: {id, language, release, downloads, ...};
        id przekazac do download()."""
        langs = self.config.languages()
        subs = self.search(search_params(item, info, langs))
        want = langs[0]
        primary = [s for s in subs if s["language"] == want or s["language"].startswith(want + "-")]
        chosen = primary or ([s for s in subs if s["language"] in langs[1:]] if len(langs) > 1 else [])
        chosen.sort(key=lambda s: (not s["trusted"], s["machine"], -s["downloads"]))
        for s in chosen:
            self._lang[s["id"]] = s["language"]
        return chosen[:MAX_RESULTS]

    # --- pobieranie
    def cache_dir(self) -> str:
        return compat.ensure_dir(compat.path(self.config.cache_dir), 0o700)

    def cached_path(self, sub_id) -> str:
        d = compat.path(self.config.cache_dir)
        prefix = "os_%d." % int(sub_id)
        try:
            for n in os.listdir(d):
                if n.startswith(prefix) and n.endswith(".srt"):
                    return os.path.join(d, n)
        except OSError:
            pass
        return ""

    def download(self, sub_id) -> str:
        """file_id -> sciezka .srt w UTF-8 (cache: drugi raz bez zapytan i bez zuzycia limitu)."""
        sub_id = _int(sub_id)
        if not sub_id:
            raise SubtitleError("Niepoprawny identyfikator napisów.")
        hit = self.cached_path(sub_id)
        if hit:
            os.utime(hit, None)
            return hit
        self.login()
        try:
            res = self._call("POST", "/download", body={"file_id": sub_id}, auth=True)
        except SubtitleError as e:
            if e.code != 401 or not self.token:
                raise
            # token logowania wygasl (24 h) - jedno ponowne logowanie, inaczej "zly klucz API" az do restartu
            self.token = ""
            self.login()
            res = self._call("POST", "/download", body={"file_id": sub_id}, auth=True)
        link = str(res.get("link") or "")
        if res.get("remaining") is not None:
            self.remaining = _int(res.get("remaining")) or 0
        if not link.startswith("https://"):
            raise SubtitleError(str(res.get("message") or MSG_QUOTA))
        self.limiter.wait()
        status, _h, raw = self.transport("GET", link, {"User-Agent": USER_AGENT}, None, TIMEOUT_S * 2,
                                         MAX_SRT_BYTES)
        if status >= 400:
            raise SubtitleError("Nie udało się pobrać pliku napisów (HTTP %d)." % status, status)
        lang = self._lang.get(sub_id) or self.config.lang
        text = to_utf8(raw, lang)
        if not looks_like_srt(text):
            raise SubtitleError(MSG_BAD_FILE)
        safe_lang = re.sub(r"[^a-z-]", "", lang.lower())[:5] or "und"
        dest = os.path.join(self.cache_dir(), "os_%d.%s.srt" % (sub_id, safe_lang))
        compat.atomic_write_text(dest, text, 0o644)
        prune_cache(self.cache_dir())
        return dest


def prune_cache(d: str, max_files: int = CACHE_MAX_FILES) -> int:
    """Zostawia max_files najnowszych .srt (po mtime). Zwraca liczbe usunietych."""
    try:
        files = [os.path.join(d, n) for n in os.listdir(d) if n.endswith(".srt")]
    except OSError:
        return 0
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    n = 0
    for p in files[max_files:]:
        try:
            os.remove(p)
            n += 1
        except OSError:
            pass
    return n


# ---------------------------------------------------------------- integracja z odtwarzaczem

_module_client = None
_module_lock = threading.Lock()


def _client() -> OpenSubtitles:
    global _module_client
    from . import settings
    cfg = config_from_options(settings.get_options())
    with _module_lock:
        c = _module_client
        if c is None or vars(c.config) != vars(cfg):
            c = _module_client = OpenSubtitles(cfg)
        return c


def find_subtitles(item: dict, info: Optional[dict] = None) -> List[dict]:
    """Wygodny wrapper z ustawieniami PLMaker (wolac w watku)."""
    return _client().find_subtitles(item, info)


def download(sub_id) -> str:
    """Wygodny wrapper z ustawieniami PLMaker (wolac w watku)."""
    return _client().download(sub_id)


def file_uri(p: str) -> str:
    p = str(p).replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + os.path.abspath(p).replace("\\", "/").lstrip("/")
    return "file://" + quote(p, safe="/:")


def subtitle_service_ref(refstr: str, srt_path: str) -> str:
    """'5002:0:1:...:http%3a//h/movie/1.mkv:Nazwa' -> '4097:0:1:...:http%3a//h/movie/1.mkv&suburi=file%3a///
    tmp/plmaker_subs/os_1.pl.srt:Nazwa'. Typ zmieniany na 4097 (servicemp3 obsluguje suburi, ServiceApp nie);
    istniejace &suburi= zastepowane. Ciag zawiera sekrety strumienia - nie logowac."""
    parts = str(refstr or "").split(":")
    if len(parts) < 11:
        raise SubtitleError("Niepoprawna referencja usługi.")
    url = re.sub(r"&suburi=.*$", "", parts[10])
    parts[0] = "4097"
    parts[10] = url + "&suburi=" + file_uri(srt_path).replace(":", "%3a")
    return ":".join(parts)


def place_next_to(srt_path: str, media_path: str, lang: str = "") -> str:
    """Kopia .srt obok pobranego pliku (<film>.srt albo <film>.<lang>.srt) - ServiceApp i servicemp3 same
    ja znajda przy odtwarzaniu z dysku. Zwraca sciezke kopii."""
    base = os.path.splitext(media_path)[0]
    dest = base + (".%s" % lang if lang else "") + ".srt"
    with open(srt_path, "rb") as f:
        compat.atomic_write_bytes(dest, f.read(), 0o644)
    return dest
