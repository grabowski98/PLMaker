# -*- coding: utf-8 -*-
# PLMaker - EKSPERYMENTALNE: zrodlo zapasowe i automatyczne przelaczenie kanalu na zywo (failover).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# * Drugi link dostawcy w sources_backup.json (0600) - tak samo jak glowny sources.json, maskowany wszedzie.
# * Mapa: klucz kanalu (ten sam co cleaner.channel_key: alias albo norm) -> adres strumienia u zapasowego
#   dostawcy. Odswiezana przy zwyklej aktualizacji kanalow (refresh_map), zapis w failover_map.json (0600 -
#   adresy zawieraja login i haslo).
# * W trakcie ogladania: straznik (watchdog) po N nieudanych probach pyta on_primary_failed(ref) o ref
#   zapasowy (ta sama czesc identyfikujaca, ten sam typ uslugi, ta sama nazwa - inny adres). Po 10 min przy
#   ponownym wlaczeniu kanalu switch_back_check() kaze sprobowac glownego zrodla.
# W logu nigdy nie ma adresu strumienia ani loginu/hasla - tylko klucz kanalu.
from __future__ import annotations

import dataclasses
import json
import os
import time
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from . import compat, log
from .model import SourceConfig

_log = log.get_logger(__name__)

BACKUP_SOURCES_PATH = "/etc/enigma2/plmaker/sources_backup.json"
FAILOVER_MAP_PATH = "/etc/enigma2/plmaker/failover_map.json"
MAP_VERSION = 1
_SOURCES_VERSION = 1

FAIL_THRESHOLD = 2              # tyle nieudanych prob straznika, zanim przelaczymy na zapas
SWITCH_BACK_S = 10 * 60         # po tylu sekundach na zapasie ponowne wlaczenie kanalu probuje glownego
NOTICE = "Źródło zapasowe"
NOTICE_BACK = "Źródło główne"

# Proponowane klucze ustawien (config.plugins.plmaker.*) i polskie etykiety - do dopiecia w settings.py
SETTINGS_KEYS = {
    "failover_enabled": "Źródło zapasowe",
    "open_backup_source": "Link do źródła zapasowego ›",
    "failover_retries": "Przełącz na zapas po próbach",
}

# ---------------------------------------------------------------------------
# sources_backup.json
# ---------------------------------------------------------------------------


def _ensure_data_dir() -> str:
    d = compat.ensure_dir(compat.path(compat.DATA_DIR), 0o700)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _chmod(p: str, mode: int) -> None:
    try:
        os.chmod(p, mode)
    except OSError:
        pass


def _register(src: SourceConfig) -> None:
    for v in (src.username, src.password):
        if v and len(v) >= 2:
            log.register_secret(v)
    # login/haslo w sciezce linku (http://host/USER/PASS, /playlist/USER/PASS/m3u_plus)
    for v in log.link_path_credentials(src.link):
        log.register_secret(v)


def load_backup_source() -> SourceConfig:
    """Zapasowe zrodlo albo pusty SourceConfig (brak / uszkodzony plik - bez wyjatku)."""
    p = compat.path(BACKUP_SOURCES_PATH)
    if not os.path.exists(p):
        return SourceConfig()
    try:
        raw = compat.read_text(p, "")
        data = json.loads(raw) if raw.strip() else None
        if isinstance(data, dict) and isinstance(data.get("source"), dict):
            data = data["source"]
        if not isinstance(data, dict):
            raise ValueError("brak obiektu source")
        src = SourceConfig()
        for f in dataclasses.fields(SourceConfig):
            if f.name in data and data[f.name] is not None:
                setattr(src, f.name, str(data[f.name]))
        if not src.name:
            src.name = SourceConfig().name
    except Exception as exc:  # noqa: BLE001
        _log.warning("Plik zrodla zapasowego jest uszkodzony (%s) - pomijam", exc.__class__.__name__)
        return SourceConfig()
    _register(src)
    return src


def save_backup_source(src: SourceConfig) -> None:
    _ensure_data_dir()
    _register(src)
    payload = {"version": _SOURCES_VERSION, "source": dataclasses.asdict(src)}
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    p = compat.path(BACKUP_SOURCES_PATH)
    compat.atomic_write_text(p, text, 0o600)
    _chmod(p, 0o600)
    _log.info("Zapisano zrodlo zapasowe: %s", mask_backup(src))


def clear_backup_source() -> None:
    """Usuwa zrodlo zapasowe i mape (wylaczenie funkcji)."""
    for rel in (BACKUP_SOURCES_PATH, FAILOVER_MAP_PATH):
        compat.remove_file(compat.path(rel))
    reset_runtime()


def has_backup(src: Optional[SourceConfig] = None) -> bool:
    src = src if src is not None else load_backup_source()
    return bool((src.link or "").strip())


def mask_backup(src: SourceConfig) -> dict:
    _register(src)
    return {"link": log.mask_link(src.link) if src.link else "",
            "username": "***" if src.username else "",
            "password": "***" if src.password else ""}


def backup_summary(src: Optional[SourceConfig] = None) -> str:
    """Tekst do wiersza ustawien: host zapasowego dostawcy albo 'brak linku' (bez sekretow)."""
    src = src if src is not None else load_backup_source()
    if not has_backup(src):
        return "brak linku"
    try:
        from .settings import host_from_link
        host = host_from_link(src.link)
    except Exception:  # noqa: BLE001
        host = ""
    return host or "ustawiony"


# ---------------------------------------------------------------------------
# Mapa klucz kanalu -> adres zapasowy
# ---------------------------------------------------------------------------


def canonical_key(name: str, group: str = "", aliases=None) -> str:
    """Klucz kanalu jak w channels_index.json ('key' = alias_key or norm_key): prefiksy PL, jakosc
    (HD/FHD/4K...) i znaki specjalne usuwa cleaner.norm, literowki fix_typos, warianty nazw aliasy."""
    from . import cleaner
    key = cleaner.fix_typos(cleaner.norm(name or ""))
    if not key:
        return ""
    if cleaner.is_adult(name or "", group or "") or cleaner.is_ppv(name or "", group or ""):
        return key                       # cleaner nie szuka aliasow dla 18+ i PPV
    if aliases is None:
        try:
            aliases = cleaner.default_aliases()
        except Exception:  # noqa: BLE001
            aliases = None
    if aliases is not None:
        entry = aliases.lookup(key)
        if entry is not None:
            return entry.key
    return key


def _quality_rank(name: str, order: List[str]) -> int:
    from . import cleaner
    q = cleaner.detect_quality(name or "")
    return order.index(q) if q in order else len(order)


def build_map(channels: Iterable, aliases=None, quality_order=None) -> Dict[str, str]:
    """Kanaly zapasowego dostawcy (Channel z stream_url) -> {klucz: adres}. Kilka wariantow jednego kanalu
    (HD/FHD/SD) - wygrywa jakosc wg kolejnosci uzytkownika (domyslnie FHD, HD, 4K, SD, potem RAW)."""
    from . import cleaner
    order = list(quality_order) if quality_order else cleaner.parse_quality_order(None)
    if "" not in order:
        order.insert(order.index("SD") + 1 if "SD" in order else len(order), "")   # bez oznaczenia: za SD
    best = {}  # type: Dict[str, Tuple[int, int, str]]
    for n, ch in enumerate(channels or ()):
        url = getattr(ch, "stream_url", "") or ""
        name = getattr(ch, "name", "") or ""
        if not url or not name or getattr(ch, "is_radio", False):
            continue
        key = canonical_key(name, getattr(ch, "group", "") or "", aliases)
        if not key:
            continue
        rank = (_quality_rank(name, order), n)
        cur = best.get(key)
        if cur is None or rank < cur[:2]:
            best[key] = (rank[0], rank[1], url)
    return dict((k, v[2]) for k, v in best.items())


def save_map(mapping: Dict[str, str], source_host: str = "") -> None:
    _ensure_data_dir()
    payload = {"version": MAP_VERSION, "built": int(time.time()), "host": source_host or "",
               "channels": dict(mapping or {})}
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    p = compat.path(FAILOVER_MAP_PATH)
    compat.atomic_write_text(p, text, 0o600)
    _chmod(p, 0o600)
    global _map_cache
    _map_cache = None


_map_cache = None  # type: Optional[Tuple[float, Dict[str, str]]]


def load_map() -> Dict[str, str]:
    """{klucz: adres} z failover_map.json (pamiec podreczna wg mtime). Brak/uszkodzony -> {}."""
    global _map_cache
    p = compat.path(FAILOVER_MAP_PATH)
    try:
        mtime = os.path.getmtime(p)
    except OSError:
        _map_cache = None
        return {}
    if _map_cache is not None and _map_cache[0] == mtime:
        return _map_cache[1]
    try:
        data = json.loads(compat.read_text(p, "") or "{}")
        chans = data.get("channels") if isinstance(data, dict) else None
        if not isinstance(chans, dict) or int(data.get("version", 0)) != MAP_VERSION:
            raise ValueError("format")
        mapping = dict((str(k), str(v)) for k, v in chans.items() if k and isinstance(v, str) and v)
    except Exception as exc:  # noqa: BLE001
        _log.warning("Mapa zrodla zapasowego nieczytelna (%s) - pomijam", exc.__class__.__name__)
        mapping = {}
    _map_cache = (mtime, mapping)
    return mapping


def refresh_map(options=None, cancel=None, fetch: Optional[Callable] = None) -> int:
    """Wolane przy aktualizacji kanalow (watek tla). Pobiera liste na zywo zapasowego dostawcy i zapisuje
    mape. Zwraca liczbe kanalow w mapie; 0 gdy brak zrodla zapasowego (mapa usunieta). Blad sieci - stara
    mapa zostaje, wyjatek nie wychodzi (aktualizacja glowna nie moze przez to padac).
    `fetch(source_info, options, cancel) -> [Channel]` - do testow; domyslnie provider.fetch_live."""
    src = load_backup_source()
    if not has_backup(src):
        compat.remove_file(compat.path(FAILOVER_MAP_PATH))
        return 0
    if options is None:
        try:
            from . import settings
            options = settings.get_options()
        except Exception:  # noqa: BLE001
            options = None
    if options is None:
        from .model import Options
        options = Options.defaults()
    try:
        from . import provider
        info = provider.detect_source(src.link, src.username, src.password)
        if fetch is None:
            http = provider.HttpClient(options, cancel)
            channels = provider.fetch_live(info, http, cancel)
        else:
            channels = fetch(info, options, cancel)
        from . import cleaner
        order = cleaner.parse_quality_order(getattr(options, "quality_order", None))
        mapping = build_map(channels, quality_order=order)
        save_map(mapping, getattr(info, "host", "") or "")
    except Exception as exc:  # noqa: BLE001
        _log.warning("Zrodlo zapasowe: nie odswiezono mapy kanalow: %s", log.mask(str(exc)))
        return -1
    _log.info("Zrodlo zapasowe: mapa %d kanalow", len(mapping))
    return len(mapping)


# ---------------------------------------------------------------------------
# Refy uslug
# ---------------------------------------------------------------------------


def split_ref(ref_str: str) -> Tuple[str, str, str]:
    """'4097:0:1:SID:TSID:ONID:NS:0:0:0:http%3a//...:Nazwa' -> (czesc identyfikujaca, adres zakodowany, nazwa).
    Adres w refie ma ':' zakodowane jako %3a, wiec pole 11 to adres, reszta (z ':') - nazwa."""
    parts = (ref_str or "").split(":")
    base = ":".join(parts[:10])
    url = parts[10] if len(parts) > 10 else ""
    name = ":".join(parts[11:]) if len(parts) > 11 else ""
    return base, url, name


def _norm_base(base: str) -> str:
    return ":".join(p.strip().lower() for p in (base or "").split(":")[:10])


def make_backup_ref(ref_str: str, url: str) -> str:
    """Ten sam typ uslugi i identyfikatory (program TV i logo zostaja), ta sama nazwa - inny adres."""
    from .bouquet import encode_url
    base, _old, name = split_ref(ref_str)
    out = "%s:%s" % (base, encode_url(url))
    if name:
        out += ":" + name
    return out


def key_for_ref(ref_str: str, index: Optional[dict] = None) -> str:
    """Klucz kanalu z channels_index.json po czesci identyfikujacej refa ('' gdy brak)."""
    if index is None:
        try:
            from . import settings
            index = settings.load_channels_index()
        except Exception:  # noqa: BLE001
            index = None
    want = _norm_base(split_ref(ref_str)[0])
    if not want or not isinstance(index, dict):
        return ""
    for row in index.get("channels") or ():
        if isinstance(row, dict) and row.get("ref") and _norm_base(str(row["ref"])) == want:
            return str(row.get("key") or "")
    return ""


# ---------------------------------------------------------------------------
# Stan w trakcie ogladania
# ---------------------------------------------------------------------------

_clock = time.monotonic
_active = {}  # type: Dict[str, Tuple[str, str, float]]   # base -> (ref glowny, ref zapasowy, od kiedy)


def reset_runtime() -> None:
    _active.clear()


def is_backup_ref(ref_str: str) -> bool:
    base = _norm_base(split_ref(ref_str)[0])
    rec = _active.get(base)
    return bool(rec) and rec[1] == ref_str


def on_primary_failed(service_ref_str: str, failures: Optional[int] = None, index: Optional[dict] = None,
                      mapping: Optional[Dict[str, str]] = None) -> Optional[str]:
    """Straznik: glowne zrodlo nie wstalo po `failures` probach. Zwraca ref z adresem zapasowym albo None
    (za malo prob, brak zrodla zapasowego, kanal bez odpowiednika, juz gramy z zapasu)."""
    if not service_ref_str:
        return None
    if failures is not None and failures < FAIL_THRESHOLD:
        return None
    base = _norm_base(split_ref(service_ref_str)[0])
    rec = _active.get(base)
    if rec is not None and rec[1] == service_ref_str:
        return None                      # zapas tez nie dziala - nie krecimy sie w kolko
    key = key_for_ref(service_ref_str, index)
    if not key:
        _log.info("Zrodlo zapasowe: kanal spoza indeksu - brak przelaczenia")
        return None
    mapping = load_map() if mapping is None else mapping
    url = mapping.get(key)
    if not url:
        _log.info("Zrodlo zapasowe: brak kanalu %s u zapasowego dostawcy", key)
        return None
    new_ref = make_backup_ref(service_ref_str, url)
    _active[base] = (service_ref_str, new_ref, _clock())
    _log.info("Zrodlo zapasowe: kanal %s przelaczony po %s probach", key,
              failures if failures is not None else "?")
    return new_ref


def notice_text() -> str:
    """Komunikat bez blokowania pilota (wywolujacy pokazuje go np. w rogu ekranu jak straznik)."""
    return NOTICE


def switch_back_check(service_ref_str: str) -> Optional[str]:
    """Przy (ponownym) wlaczeniu kanalu. Zwraca ref do odtworzenia zamiast podanego albo None (graj podany):
    - kanal niedawno (< 10 min) przelaczony na zapas, uzytkownik wlacza glowny -> ref zapasowy (glowny pewnie
      dalej lezy);
    - po 10 min: zapomina przelaczenie; gdy wlaczany jest ref zapasowy (np. z historii) -> ref glowny."""
    base = _norm_base(split_ref(service_ref_str)[0])
    rec = _active.get(base)
    if rec is None:
        return None
    primary, backup, since = rec
    if _clock() - since < SWITCH_BACK_S:
        return backup if service_ref_str != backup else None
    del _active[base]
    _log.info("Zrodlo zapasowe: minelo %d min - proba zrodla glownego", SWITCH_BACK_S // 60)
    return primary if service_ref_str == backup else None
