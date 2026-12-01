# -*- coding: utf-8 -*-
# PLMaker - polskie opisy filmow i seriali z TMDB (themoviedb.org).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Dostawca IPTV czesto podaje opis po angielsku, ale razem z numerem TMDB (tmdb_id). Gdy w ustawieniach jest
# klucz API TMDB (darmowy, konto na themoviedb.org -> Ustawienia -> API), PLMaker pobiera opis po polsku
# (language=pl-PL). Brak polskiego tlumaczenia albo blad sieci = zostaje opis od dostawcy.
# Wynik w pamieci i w pliku cache (30 dni; brak tlumaczenia 7 dni). Tylko watki robocze (siec).
from __future__ import annotations

import json
import os
import threading
import time
from typing import Callable, Dict, Optional

from . import compat, log

_log = log.get_logger(__name__)

API = "https://api.themoviedb.org/3/%s/%d?language=pl-PL"
TIMEOUT_S = 6
TTL_OK = 30 * 86400
TTL_EMPTY = 7 * 86400
CACHE_NAME = "tmdb_pl.json"
MAX_ENTRIES = 5000

_lock = threading.Lock()
_mem = {}  # type: Dict[str, dict]
_loaded = False


def api_key() -> str:
    try:
        from . import notify_ext
        return str(notify_ext.load_extras().get("tmdb_api_key") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _cache_path() -> str:
    try:
        return os.path.join(compat.cache_dir("auto"), CACHE_NAME)
    except Exception:  # noqa: BLE001
        return ""


def _load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    p = _cache_path()
    if p and os.path.isfile(p):
        try:
            data = json.loads(compat.read_text(p, "") or "{}")
            if isinstance(data, dict):
                _mem.update(dict((k, v) for k, v in data.items() if isinstance(v, dict)))
        except Exception as exc:  # noqa: BLE001
            _log.debug("TMDB cache: %s", exc.__class__.__name__)


def _save() -> None:
    p = _cache_path()
    if not p:
        return
    try:
        items = sorted(_mem.items(), key=lambda kv: kv[1].get("t", 0))[-MAX_ENTRIES:]
        compat.atomic_write_text(p, json.dumps(dict(items), ensure_ascii=False) + "\n", 0o600)
    except Exception as exc:  # noqa: BLE001
        _log.debug("TMDB cache zapis: %s", exc.__class__.__name__)


def _http_get(url: str, key: str) -> dict:
    from urllib.request import Request, urlopen
    if len(key) > 40:                         # token v4 ("Read Access Token")
        req = Request(url, headers={"Authorization": "Bearer " + key, "Accept": "application/json"})
    else:                                     # klucz v3
        req = Request(url + "&api_key=" + key, headers={"Accept": "application/json"})
    with urlopen(req, timeout=TIMEOUT_S) as r:  # noqa: S310 - stały adres https TMDB
        return json.loads(r.read().decode("utf-8", "replace"))


def overview(kind: str, tmdb_id, key: Optional[str] = None, get: Optional[Callable[[str, str], dict]] = None,
             now: Optional[float] = None) -> str:
    """Polski opis ("movie" | "tv") albo "" (brak klucza, brak tlumaczenia, blad)."""
    try:
        tid = int(tmdb_id or 0)
    except (TypeError, ValueError):
        return ""
    if tid <= 0 or kind not in ("movie", "tv"):
        return ""
    key = (key if key is not None else api_key()).strip()
    if not key:
        return ""
    log.register_secret(key)
    now = float(now if now is not None else time.time())
    ck = "%s:%d" % (kind, tid)
    with _lock:
        _load()
        hit = _mem.get(ck)
        if hit is not None:
            ttl = TTL_OK if hit.get("o") else TTL_EMPTY
            if now - float(hit.get("t", 0)) < ttl:
                return str(hit.get("o") or "")
    try:
        data = (get or _http_get)(API % (kind, tid), key)
        text = str((data or {}).get("overview") or "").strip()
    except Exception as exc:  # noqa: BLE001 - siec/klucz: zostaje opis dostawcy
        _log.info("TMDB: brak opisu %s (%s)", ck, exc.__class__.__name__)
        return ""
    with _lock:
        _mem[ck] = {"t": int(now), "o": text}
        _save()
    return text


def polish_plot(info: dict, kind: str) -> dict:
    """info z norm_vod_info / norm_series_info["info"]: podmienia "plot" na polski, gdy jest klucz i tmdb_id."""
    if not isinstance(info, dict) or not info.get("tmdb_id"):
        return info
    pl = overview(kind, info.get("tmdb_id"))
    if pl:
        info["plot"] = pl
    return info
