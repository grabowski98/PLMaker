# -*- coding: utf-8 -*-
# PLMaker - picony SRP/SNP: planowanie, pobieranie, manifest wlasnych plikow.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Zasady:
#  - picony tylko dla kanalow live z wyliczonym ref (VOD/seriale nie dostaja piconow);
#  - nadpisujemy/usuwamy WYLACZNIE pliki z naszego manifestu (DATA_DIR/picons.json, {plik: sha1}),
#    i tylko gdy ich zawartosc nadal zgadza sie z sha1 z manifestu (uzytkownik mogl podmienic plik);
#  - PIL jest opcjonalny (import wewnatrz convert); bez niego PNG zapisujemy bez zmian, JPEG pomijamy.
from __future__ import annotations

import glob
import hashlib
import io
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, Optional
import dataclasses
import ipaddress
import time
from urllib.parse import quote, urlsplit

from . import cleaner, compat, log, provider
from .model import KIND_LIVE, CancelledError, Channel, FetchError, Options, PLMakerError, Progress

logger = log.get_logger(__name__)

TVLOGOS_URL = "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/poland/{plik}"
PICONSORG_URL = "https://raw.githubusercontent.com/picons/picons/master/build-source/logos/{logo}.{wariant}.png"
PICONSORG_VARIANTS = ("default", "light")

# --- "najlepsze polskie picony" (UX_SPEC §12, _research/picons_pl.md §3): tylko te dwa adresy bazowe ---
PL_BASES = {
    "tvlogos": "https://raw.githubusercontent.com/tv-logo/tv-logos/main/",
    "piconupdater": "https://raw.githubusercontent.com/oe-alliance/PiconUpdater/main/picon_all/",
}
PL_DATA_FILE = "picons_pl.json"                              # <wtyczka>/data/, mapa klucz -> sciezka (bez obrazow)
GITHUB_HOST = "raw.githubusercontent.com"
GITHUB_MAX_PARALLEL = 2                                      # picons_pl.md §3: najwyzej 2 rownolegle pobrania
GITHUB_LIMIT_STATUSES = (403, 429)                           # limit GitHuba -> przerwanie pobierania wzorcowych
# picons_source: provider = tylko dostawca (zadnych zapytan do GitHuba), pl_first = najpierw wzorcowe polskie,
# pl_fallback = dostawca, a wzorcowe polskie gdy logo dostawcy brak albo jest zle (domyslnie)
SOURCE_PROVIDER, SOURCE_PL_FIRST, SOURCE_PL_FALLBACK = "provider", "pl_first", "pl_fallback"
PICON_SOURCES = (SOURCE_PROVIDER, SOURCE_PL_FIRST, SOURCE_PL_FALLBACK)
DEFAULT_SOURCE = SOURCE_PL_FALLBACK
MIN_PROVIDER_SIDE = 100                                      # logo dostawcy o dluzszym boku < 100 px = "zle"

MANIFEST_PATH = compat.DATA_DIR + "/picons.json"          # zawsze przez compat.path()
FAIL_TTL = 7 * 24 * 3600                                     # nieudane URL-e pamietamy 7 dni
EXTRA_PICON_DIRS = ("/usr/share/enigma2/picon",)             # dodatkowe miejsca piconow z feedu
MEDIA_PICON_GLOB = "/media/*/picon"

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_manifest_lock = threading.Lock()

MAX_PIXELS = 4096 * 4096                                     # wieksze obrazy odrzucamy przed dekodowaniem
DOWNLOAD_DEADLINE_S = 10 * 60                                # cala faza piconow najwyzej 10 min
PICON_TIMEOUT_CONNECT = 5
PICON_TIMEOUT_READ = 10
_PERMANENT_STATUSES = (400, 401, 403, 404, 410)


class PiconsUnavailable(PLMakerError):
    """Katalog piconow lezy na niezamontowanym dysku - picony pomijamy."""


class PiconTask(object):
    """Jedno zadanie: kanal, pliki docelowe (same nazwy, bez katalogu) i URL-e w kolejnosci prob."""

    __slots__ = ("channel", "filenames", "urls", "checked")

    def __init__(self, channel: Channel, filenames: List[str], urls: List[str], checked=None):
        self.channel = channel
        self.filenames = list(filenames)
        self.urls = list(urls)
        # URL-e logo dostawcy, ktore odrzucamy, gdy obraz jest za maly (dalej w kolejce jest wzorcowe polskie)
        self.checked = set(checked or ())

    def __repr__(self) -> str:
        # URL-e logo dostawcy moga zawierac dane dostepowe - pokazujemy tylko liczbe
        return "PiconTask(%r, files=%r, urls=%d)" % (self.channel, self.filenames, len(self.urls))


# ---------------------------------------------------------------- nazwy plikow

def _safe_filename(name: str) -> bool:
    return bool(name) and "/" not in name and "\\" not in name and ".." not in name and not name.startswith(".")


def picon_filenames(ch: Channel, mode: str) -> List[str]:
    """Nazwy plikow piconu dla kanalu: "srp" | "snp" | "both" (kolejnosc: SRP, potem SNP)."""
    names = []  # type: List[str]
    if mode in ("srp", "both") and ch.ref is not None:
        names.append(ch.ref.picon_srp() + ".png")
    if mode in ("snp", "both"):
        snp = cleaner.legacy_snp(ch.clean_name or ch.name)
        if snp:
            names.append(snp + ".png")
    out = []  # type: List[str]
    for n in names:
        if _safe_filename(n) and n not in out:
            out.append(n)
    return out


# ---------------------------------------------------------------- formaty obrazow

def is_png(data: bytes) -> bool:
    return bool(data) and data[:8] == _PNG_MAGIC


def is_jpeg(data: bytes) -> bool:
    return bool(data) and len(data) >= 3 and data[:3] == b"\xff\xd8\xff"


def png_size(data: bytes):
    """(szerokosc, wysokosc) z naglowka IHDR PNG albo None (bez PIL)."""
    if not is_png(data) or len(data) < 24 or data[12:16] != b"IHDR":
        return None
    w = int.from_bytes(data[16:20], "big")
    h = int.from_bytes(data[20:24], "big")
    return (w, h) if w > 0 and h > 0 else None


def image_size(data: bytes):
    """Wymiary obrazu: PNG z naglowka, inne formaty przez PIL (gdy jest). None = nie wiadomo."""
    size = png_size(data)
    if size is not None:
        return size
    try:
        from PIL import Image  # opcjonalne
        img = Image.open(io.BytesIO(data))           # leniwe - tylko naglowek
        return tuple(img.size)
    except Exception:  # noqa: BLE001 - brak PIL albo nieznany format
        return None


def provider_logo_bad(data: bytes) -> bool:
    """Logo dostawcy "zle": dluzszy bok < MIN_PROVIDER_SIDE px (np. ikonka 40x40). Nieznany rozmiar = dobre."""
    size = image_size(data)
    return bool(size) and max(size) < MIN_PROVIDER_SIDE


# ---------------------------------------------------------------- wzorcowe polskie picony (dane)

_pl_cache = {"data": None}
_pl_lock = threading.Lock()


def _data_dir() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def _valid_rel(path: str) -> bool:
    """Sciezka wzgledna w repozytorium: bez '..', bez schematu, bez znakow sterujacych, konczy sie .png."""
    if not isinstance(path, str) or not path or len(path) > 200:
        return False
    if ".." in path or path.startswith("/") or "\\" in path or ":" in path or "?" in path or "#" in path:
        return False
    if any(ord(c) < 0x21 for c in path):
        return False
    return path.lower().endswith(".png")


def load_pl_map(path: Optional[str] = None) -> Dict[str, dict]:
    """Mapa {klucz kanalu: {"tvlogos": sciezka, "piconupdater": plik, "pierwsze"?}} z data/picons_pl.json.
    Wpisy z niepoprawnymi sciezkami sa pomijane. Brak/uszkodzony plik = pusta mapa."""
    if path is None:
        with _pl_lock:
            if _pl_cache["data"] is not None:
                return _pl_cache["data"]
    p = path or os.path.join(_data_dir(), PL_DATA_FILE)
    out = {}  # type: Dict[str, dict]
    try:
        with open(p, "r", encoding="utf-8") as f:
            raw = json.load(f)
        chans = raw.get("kanaly") if isinstance(raw, dict) else None
        for key, entry in (chans or {}).items():
            if not isinstance(entry, dict) or not isinstance(key, str) or not key:
                continue
            clean = dict((src, entry[src]) for src in PL_BASES if _valid_rel(entry.get(src)))
            if not clean:
                continue
            if entry.get("pierwsze") in clean:
                clean["pierwsze"] = entry["pierwsze"]
            out[key] = clean
    except (IOError, OSError, ValueError, AttributeError) as e:
        logger.warning("Mapa polskich piconow niedostepna: %s", log.mask(str(e)))
        out = {}
    if path is None:
        with _pl_lock:
            _pl_cache["data"] = out
    return out


def reset_pl_map() -> None:
    with _pl_lock:
        _pl_cache["data"] = None


def _pl_keys(ch: Channel) -> List[str]:
    keys = []  # type: List[str]
    cands = [getattr(ch, "norm_key", ""), getattr(ch, "alias_key", "")]
    for name in (getattr(ch, "clean_name", ""), getattr(ch, "name", "")):
        if name:
            try:
                cands.append(cleaner.norm(name))
            except Exception:  # noqa: BLE001
                pass
    for k in cands:
        if k and k not in keys:
            keys.append(k)
    return keys


def pl_urls(ch: Channel, pl_map: Optional[Dict[str, dict]] = None) -> List[str]:
    """URL-e wzorcowych polskich logo kanalu (tylko raw.githubusercontent.com), lepsze pierwsze."""
    pl_map = load_pl_map() if pl_map is None else pl_map
    for key in _pl_keys(ch):
        entry = pl_map.get(key)
        if not entry:
            continue
        order = ["tvlogos", "piconupdater"]
        if entry.get("pierwsze") == "piconupdater":
            order.reverse()
        return [PL_BASES[src] + entry[src] for src in order if entry.get(src)]
    return []


def picons_source(options) -> str:
    val = str(getattr(options, "picons_source", DEFAULT_SOURCE) or DEFAULT_SOURCE)
    return val if val in PICON_SOURCES else DEFAULT_SOURCE


def is_github(url: str) -> bool:
    try:
        return (urlsplit(url).hostname or "").lower() == GITHUB_HOST
    except ValueError:
        return False


def _parse_size(size: str):
    try:
        w, h = str(size).lower().split("x", 1)
        w, h = int(w), int(h)
        if w > 0 and h > 0:
            return w, h
    except (ValueError, AttributeError):
        pass
    return 220, 132


def convert(data: bytes, size: str, scale: bool) -> Optional[bytes]:
    """PNG bez PIL -> bez zmian; z PIL i scale -> wpisanie w size z zachowaniem proporcji (RGBA PNG);
    JPEG tylko z PIL (konwersja do PNG), inaczej None. Nieznany format -> None."""
    png = is_png(data)
    jpeg = (not png) and is_jpeg(data)
    if not png and not jpeg:
        return None
    if png and not scale:
        return data
    try:
        from PIL import Image  # opcjonalne
    except ImportError:
        return data if png else None
    try:
        img = Image.open(io.BytesIO(data))           # leniwe - tylko naglowek
        iw, ih = img.size
        if iw <= 0 or ih <= 0 or iw * ih > MAX_PIXELS:
            logger.debug("Picon pominiety: za duze wymiary %dx%d", iw, ih)
            return None                               # maly PNG o ogromnych wymiarach = setki MB RAM
        img.load()
        img = img.convert("RGBA")
        if scale:
            w, h = _parse_size(size)
            if img.size != (w, h):
                ratio = min(float(w) / img.size[0], float(h) / img.size[1])
                nw = max(1, int(round(img.size[0] * ratio)))
                nh = max(1, int(round(img.size[1] * ratio)))
                resample = getattr(Image, "LANCZOS", None)
                if resample is None:  # bardzo stare Pillow
                    resample = getattr(Image, "ANTIALIAS", 1)
                img = img.resize((nw, nh), resample)
                canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                canvas.paste(img, ((w - nw) // 2, (h - nh) // 2), img)
                img = canvas
            elif png:
                return data  # juz ma docelowy rozmiar - bez ponownego kodowania (idempotencja)
        out = io.BytesIO()
        img.save(out, "PNG", optimize=True)
        return out.getvalue()
    except Exception as e:  # uszkodzony obraz
        logger.debug("Konwersja piconu nieudana: %s", log.mask(str(e)))
        return None


# ---------------------------------------------------------------- manifest

def _sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def _file_sha1(p: str) -> str:
    try:
        with open(p, "rb") as f:
            return _sha1(f.read())
    except (IOError, OSError):
        return ""


def _load_manifest() -> Dict[str, str]:
    raw = compat.read_text(compat.path(MANIFEST_PATH), "")
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        logger.warning("Uszkodzony manifest piconow - traktuje jako pusty")
        return {}
    if isinstance(data, dict) and isinstance(data.get("files"), dict):
        data = data["files"]
    if not isinstance(data, dict):
        return {}
    return dict((str(k), str(v)) for k, v in data.items() if _safe_filename(str(k)))


def _save_manifest(manifest: Dict[str, str]) -> None:
    compat.ensure_dir(compat.path(compat.DATA_DIR), 0o700)
    text = json.dumps(dict(sorted(manifest.items())), indent=1, sort_keys=True) + "\n"   # {plik: sha1}
    compat.atomic_write_text(compat.path(MANIFEST_PATH), text, 0o600)


def _is_own(path: str, fname: str, manifest: Dict[str, str]) -> bool:
    sha = manifest.get(fname)
    return bool(sha) and _file_sha1(path) == sha


def _picons_dir(options: Options) -> str:
    return compat.path(options.picons_path or "/media/hdd/picon")


# ---------------------------------------------------------------- planowanie

def _local_dirs(main_dir: str) -> List[str]:
    dirs = [main_dir]
    for d in EXTRA_PICON_DIRS:
        dirs.append(compat.path(d))
    try:
        dirs.extend(sorted(glob.glob(compat.path(MEDIA_PICON_GLOB))))
    except Exception:
        pass
    out = []  # type: List[str]
    for d in dirs:
        nd = os.path.normpath(d)
        if nd not in out and os.path.isdir(nd):
            out.append(nd)
    return out


def _file_url(p: str) -> str:
    return "file://" + p.replace("\\", "/")


def _lookup_alias(aliases, ch: Channel):
    if aliases is None:
        return None
    for key in (ch.alias_key, ch.norm_key):
        if not key:
            continue
        try:
            entry = aliases.lookup(key)
        except Exception:
            entry = None
        if entry is not None:
            return entry
    return None


def _alias_attr(entry, name: str) -> str:
    if entry is None:
        return ""
    val = getattr(entry, name, "")
    if val is None and isinstance(entry, dict):
        val = entry.get(name, "")
    return str(val or "").strip()


def _public_url(url: str) -> bool:
    """Logo od dostawcy nie moze wskazywac na siec lokalna/loopback (np. http://10.0.0.1/...).
    Sprawdzamy literalny adres IP i nazwy lokalne (bez rozwiazywania DNS)."""
    try:
        host = (urlsplit(url).hostname or "").strip("[]").lower()
    except ValueError:
        return False
    if not host or host == "localhost" or host.endswith((".local", ".localhost", ".lan", ".home", ".internal")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True                                   # nazwa hosta
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified)


def plan(channels: List[Channel], aliases, options: Options) -> List[PiconTask]:
    """Zadania pobrania piconow. Pomija kanaly, dla ktorych kazdy plik docelowy juz istnieje
    (cudzy albo nasz przy picons_overwrite=False).

    Kolejnosc URL-i: lokalny SNP z feedu, potem wg picons_source:
      provider    - logo dostawcy (zadnych zapytan do GitHuba);
      pl_first    - wzorcowe polskie (mapa, alias tv-logos, picons/picons), potem dostawca;
      pl_fallback - dostawca (male logo < 100 px odrzucane), potem wzorcowe polskie."""
    pdir = _picons_dir(options)
    manifest = _load_manifest()
    local_dirs = _local_dirs(pdir)
    mode = options.picons_mode or "srp"
    source = picons_source(options)
    pl_map = load_pl_map() if source != SOURCE_PROVIDER else {}
    claimed = set()  # pliki juz przypisane do wczesniejszego kanalu (ulubione = kopie tych samych kanalow)
    tasks = []  # type: List[PiconTask]
    for ch in channels:
        if getattr(ch, "source_kind", KIND_LIVE) != KIND_LIVE or ch.ref is None or getattr(ch, "is_marker", False):
            continue
        targets = []
        for fn in picon_filenames(ch, mode):
            if fn in claimed:
                continue
            claimed.add(fn)
            path = os.path.join(pdir, fn)
            if not os.path.exists(path):
                targets.append(fn)
            elif options.picons_overwrite and _is_own(path, fn, manifest):
                targets.append(fn)
        if not targets:
            continue
        alias = _lookup_alias(aliases, ch)
        urls = []  # type: List[str]
        # 1) lokalny SNP z feedu oe-alliance (nie bedacy plikiem docelowym)
        snp_names = []
        legacy = cleaner.legacy_snp(ch.clean_name or ch.name)
        for n in (legacy, _alias_attr(alias, "picon_snp")):
            if n and n not in snp_names:
                snp_names.append(n)
        found_local = ""
        for d in local_dirs:
            for n in snp_names:
                fn = n + ".png"
                if not _safe_filename(fn):
                    continue
                cand = os.path.join(d, fn)
                if os.path.normpath(d) == os.path.normpath(pdir) and fn in targets:
                    continue
                if os.path.isfile(cand):
                    found_local = cand
                    break
            if found_local:
                break
        if found_local:
            urls.append(_file_url(found_local))
        # 2) wzorcowe polskie: alias tv-logos, mapa (tv-logos / PiconUpdater), picons/picons
        reference = []  # type: List[str]
        if source != SOURCE_PROVIDER:
            tvl = _alias_attr(alias, "picon_tvlogos")
            if tvl:
                if not tvl.lower().endswith(".png"):
                    tvl += ".png"
                reference.append(TVLOGOS_URL.format(plik=quote(tvl)))
            reference.extend(pl_urls(ch, pl_map))
            porg = _alias_attr(alias, "picon_piconsorg")
            if porg:
                for wariant in PICONSORG_VARIANTS:
                    reference.append(PICONSORG_URL.format(logo=quote(porg), wariant=wariant))
        # 3) logo od dostawcy
        provider_urls = []  # type: List[str]
        logo = (ch.logo_url or "").strip()
        if logo.lower().startswith(("http://", "https://")) and _public_url(logo):
            provider_urls.append(logo)
        if source == SOURCE_PL_FALLBACK:
            ordered = provider_urls + reference
        else:
            ordered = reference + provider_urls
        for u in ordered:
            if u not in urls:
                urls.append(u)
        checked = set()
        if source == SOURCE_PL_FALLBACK and reference:
            checked = set(u for u in provider_urls if u not in reference)
        if urls:
            tasks.append(PiconTask(ch, targets, urls, checked))
    return tasks


# ---------------------------------------------------------------- pobieranie

def _fail_key(url: str) -> str:
    return "picon_fail:" + hashlib.sha1(url.encode("utf-8", "replace")).hexdigest()


def _read_local(url: str, max_bytes: int) -> bytes:
    p = url[len("file://"):]
    size = os.path.getsize(p)
    if size > max_bytes:
        raise ValueError("plik za duzy (%d B)" % size)
    with open(p, "rb") as f:
        return f.read()


def _make_fail_cache(options: Options):
    try:
        return provider.DiskCache(compat.cache_dir(getattr(options, "cache_dir", "auto") or "auto"), FAIL_TTL)
    except Exception as e:
        logger.warning("Brak cache nieudanych piconow: %s", log.mask(str(e)))
        return None


def _picon_http(http):
    """Osobny, 'lekki' klient dla piconow: bez ponowien i z krotkimi timeoutami (martwy host logo
    nie moze trzymac blokady aktualizacji godzinami). Atrapy z testow zwracamy bez zmian."""
    if not isinstance(http, provider.HttpClient):
        return http
    try:
        o = http.options
        light = dataclasses.replace(o, retries=0,
                                    timeout_connect=min(int(o.timeout_connect or 10), PICON_TIMEOUT_CONNECT),
                                    timeout_read=min(int(o.timeout_read or 30), PICON_TIMEOUT_READ))
        return provider.HttpClient(light, http.cancel)
    except Exception as e:  # noqa: BLE001
        logger.debug("Klient piconow: %s", log.mask(str(e)))
        return http


def prune_own(keep_filenames, options: Options) -> int:
    """Usuwa NASZE picony (manifest + zgodny sha1), ktorych nie ma juz w zbiorze keep_filenames
    (zmiana refa: inny host dostawcy, nowe stream_id, zmiana RAW/HD). Zwraca liczbe usunietych."""
    pdir = _picons_dir(options)
    if not compat.media_mounted(pdir) or not os.path.isdir(pdir):
        return 0
    keep = set(keep_filenames or ())
    removed = 0
    with _manifest_lock:
        manifest = _load_manifest()
        left = dict(manifest)
        for fn in sorted(manifest):
            if fn in keep:
                continue
            path = os.path.join(pdir, fn)
            if not os.path.isfile(path):
                left.pop(fn, None)
                continue
            if not _is_own(path, fn, manifest):
                left.pop(fn, None)             # podmieniony przez uzytkownika - juz nie nasz
                continue
            try:
                os.remove(path)
                left.pop(fn, None)
                removed += 1
            except OSError as e:
                logger.warning("Nie mozna usunac piconu %s: %s", fn, log.mask(str(e)))
        if left != manifest:
            _save_manifest(left)
    if removed:
        logger.info("Usunieto %d nieaktualnych wlasnych piconow", removed)
    return removed


def download(tasks: List[PiconTask], options: Options, http, cancel=None,
             progress: Optional[Callable[[Progress], None]] = None) -> Dict[str, int]:
    """Pobiera/kopiuje picony. Zwraca {"new","copied","failed","skipped"}. CancelledError gdy przerwano
    (manifest z tym, co juz zapisano, jest wtedy zachowany)."""
    counts = {"new": 0, "copied": 0, "failed": 0, "skipped": 0}
    total = len(tasks)
    if not tasks:
        return counts
    pdir = _picons_dir(options)
    if not compat.media_mounted(pdir):
        raise PiconsUnavailable("katalog %s nie jest na zamontowanym dysku - picony pominiete "
                                "(nie zapisujemy na pamiec flash)" % (options.picons_path or pdir))
    compat.ensure_dir(pdir, 0o755)
    http = _picon_http(http)
    deadline = time.time() + DOWNLOAD_DEADLINE_S
    max_bytes = max(1, int(options.picons_max_kb or 500)) * 1024
    fail_cache = _make_fail_cache(options)
    with _manifest_lock:
        manifest = _load_manifest()
    lock = threading.Lock()
    state = {"done": 0}
    gh_slots = threading.BoundedSemaphore(GITHUB_MAX_PARALLEL)
    gh_state = {"blocked": False}

    def cancelled() -> bool:
        return cancel is not None and cancel.is_set()

    def report():
        if progress is None:
            return
        try:
            progress(Progress("picons", state["done"], total, "Picony: %d z %d" % (state["done"], total)))
        except Exception:
            pass

    def is_failed(url: str) -> bool:
        if fail_cache is None or url.startswith("file://"):
            return False
        try:
            return fail_cache.get(_fail_key(url)) is not None
        except Exception:
            return False

    def mark_failed(url: str) -> None:
        if fail_cache is None or url.startswith("file://"):
            return
        try:
            fail_cache.put(_fail_key(url), {"failed": 1})
        except Exception:
            pass

    def fetch(url: str):
        """(obraz po konwersji albo None, czy to za male logo). Za male = tylko przy task.checked."""
        if url.startswith("file://"):
            data = _read_local(url, max_bytes)
        elif is_github(url):
            with gh_slots:                     # najwyzej GITHUB_MAX_PARALLEL naraz do raw.githubusercontent.com
                if gh_state["blocked"]:
                    return None
                data = http.get_bytes(url, max_bytes=max_bytes)
        else:
            data = http.get_bytes(url, max_bytes=max_bytes)
        if not data or len(data) > max_bytes:
            return None
        return data

    def store(task: PiconTask, data: bytes, url: str) -> str:
        sha = _sha1(data)
        wrote = False
        for fn in task.filenames:
            path = os.path.join(pdir, fn)
            with lock:
                if os.path.exists(path) and not _is_own(path, fn, manifest):
                    continue  # cudzy plik (np. pojawil sie w miedzyczasie) - nie ruszamy
                try:
                    changed = compat.atomic_write_bytes(path, data, 0o644)
                except (IOError, OSError) as e:
                    logger.warning("Zapis piconu %s nieudany: %s", fn, log.mask(str(e)))
                    continue
                manifest[fn] = sha
                wrote = wrote or bool(changed)
        if not wrote:
            return "skipped"
        return "copied" if url.startswith("file://") else "new"

    def work(task: PiconTask) -> str:
        if cancelled():
            return "cancelled"
        if time.time() > deadline:
            return "skipped"
        urls = [u for u in task.urls if not is_failed(u)]
        if not urls:
            return "skipped"
        checked = getattr(task, "checked", None) or ()
        spare = None                           # za male logo dostawcy - gdy wzorcowe zawioda, i tak je zapiszemy
        for url in urls:
            if cancelled():
                return "cancelled"
            if time.time() > deadline:
                break
            github = is_github(url)
            if github and gh_state["blocked"]:
                continue                       # limit GitHuba - dotychczasowe logo zostaja
            try:
                raw = fetch(url)
            except CancelledError:
                return "cancelled"
            except Exception as e:
                logger.debug("Picon %s: %s", task.filenames[0] if task.filenames else "?", log.mask_url(url) +
                             " -> " + log.mask(str(e)))
                status = getattr(e, "status", None) if isinstance(e, FetchError) else None
                if github and status in GITHUB_LIMIT_STATUSES:
                    with lock:
                        if not gh_state["blocked"]:
                            logger.warning("Serwer z logo (GitHub) ogranicza pobieranie (HTTP %s) - wzorcowe "
                                           "logo pominiete, sprobuj pozniej", status)
                        gh_state["blocked"] = True
                    continue                   # chwilowy limit - nie zapamietujemy jako trwale nieudany
                # na 7 dni zapamietujemy tylko bledy trwale (404 itp.), nie chwilowe (timeout, 5xx)
                if isinstance(e, FetchError) and status in _PERMANENT_STATUSES:
                    mark_failed(url)
                elif not isinstance(e, FetchError):
                    mark_failed(url)
                continue
            if raw is None and github and gh_state["blocked"]:
                continue
            small = bool(raw) and url in checked and provider_logo_bad(raw)
            data = convert(raw, options.picons_size, bool(options.picons_scale)) if raw else None
            if not data:
                mark_failed(url)               # pusty albo niepoprawny obraz
                continue
            if small:
                logger.debug("Logo dostawcy za male - probuje wzorcowe polskie")
                if spare is None:
                    spare = (data, url)
                continue
            return store(task, data, url)
        if spare is not None:
            return store(task, spare[0], spare[1])
        if time.time() > deadline:
            return "skipped"
        return "failed"

    def run(task: PiconTask):
        res = work(task)
        with lock:
            if res in counts:
                counts[res] += 1
            state["done"] += 1
        report()
        return res

    threads = max(1, min(16, int(options.picons_threads or 1)))
    report()
    try:
        with ThreadPoolExecutor(max_workers=threads) as pool:
            list(pool.map(run, tasks))
    finally:
        with _manifest_lock:
            current = _load_manifest()
            current.update(manifest)
            try:
                _save_manifest(current)
            except (IOError, OSError) as e:
                logger.warning("Zapis manifestu piconow nieudany: %s", log.mask(str(e)))
    if cancelled():
        raise CancelledError("Przerwano pobieranie piconow")
    if time.time() > deadline:
        logger.warning("Picony: przekroczono limit czasu %d min - reszta przy nastepnej aktualizacji",
                       DOWNLOAD_DEADLINE_S // 60)
    logger.info("Picony: nowe %d, skopiowane %d, nieudane %d, pominiete %d",
                counts["new"], counts["copied"], counts["failed"], counts["skipped"])
    return counts


def remove_own(options: Options) -> int:
    """Usuwa picony z manifestu, ktorych zawartosc nadal zgadza sie z zapisanym sha1. Zwraca liczbe usunietych."""
    pdir = _picons_dir(options)
    removed = 0
    if not compat.media_mounted(pdir) or not os.path.isdir(pdir):
        # dysk/pendrive odlaczony: pliki istnieja, tylko ich nie widac - manifest zostaje bez zmian
        # (inaczej po ponownym podlaczeniu nasze picony bylyby "cudze" i nigdy nieusuwane)
        logger.warning("Katalog piconow %s niedostepny - picony nieusuniete", options.picons_path or pdir)
        return 0
    with _manifest_lock:
        manifest = _load_manifest()
        left = {}  # type: Dict[str, str]
        for fn in sorted(manifest):
            path = os.path.join(pdir, fn)
            if os.path.isfile(path) and _is_own(path, fn, manifest):
                try:
                    os.remove(path)
                    removed += 1
                except OSError as e:
                    left[fn] = manifest[fn]  # nadal nasz - sprobujemy nastepnym razem
                    logger.warning("Nie mozna usunac piconu %s: %s", fn, log.mask(str(e)))
            # plik nieistniejacy albo podmieniony przez uzytkownika przestaje byc nasz
        _save_manifest(left)
    logger.info("Usunieto %d wlasnych piconow", removed)
    return removed
