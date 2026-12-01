# -*- coding: utf-8 -*-
# PLMaker (eksperymentalne) - powiadomienia o nowych odcinkach ulubionych seriali. Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Raz dziennie (po automatycznym odswiezeniu filmow i seriali) dla seriali z ulubionych PLMaker Player:
# get_series_info i porownanie numerow odcinkow z zapisanymi w /etc/enigma2/plmaker/episodes.json. Pierwsze
# sprawdzenie serialu tylko zapamietuje stan (bez powiadomien). Wynik: lista tekstow "Nowy odcinek: <serial>
# S02E05" (wywolujacy pokazuje popup albo wysyla na Telegram) i lista "Nowe odcinki" na ekran startowy Playera.
# W pliku tylko numery i tytuly - zadnych adresow ani sekretow.
from __future__ import annotations

import json
import threading
import time
from typing import List, Optional

from . import compat, log
from . import player as pdata
from .model import KIND_EPISODE

_log = log.get_logger(__name__)

STORE_PATH = compat.DATA_DIR + "/episodes.json"
CHECK_EVERY_S = 20 * 3600          # "raz dziennie" z zapasem na przesuniecie godziny odswiezania
MAX_NEW = 50
NEW_TTL_S = 30 * 86400
MAX_NOTICES_PER_SERIES = 3
SETTING_KEY = "episodes_notify"
SETTING_LABEL = "Powiadomienia o nowych odcinkach (ulubione seriale)"
ROW_KEY = "new_episodes"
ROW_LABEL = "Nowe odcinki ›"
ROW_HINT = "Nowe odcinki ulubionych seriali. OK – odtwórz, MENU – usuń z listy."


def _sxe(ep) -> str:
    return "S%02dE%02d" % (int(ep.get("season") or 0), int(ep.get("episode") or 0))


def series_title(fav: dict) -> str:
    return str(fav.get("title_clean") or fav.get("name") or ("Serial %s" % fav.get("id")))


def notice_texts(title: str, new_eps: List[dict]) -> List[str]:
    """'Nowy odcinek: Serial S02E05' (najwyzej 3 na serial; wiecej - jedno zbiorcze)."""
    eps = sorted(new_eps, key=lambda e: (e.get("season") or 0, e.get("episode") or 0))
    if len(eps) <= MAX_NOTICES_PER_SERIES:
        return ["Nowy odcinek: %s %s" % (title, _sxe(e)) for e in eps]
    return ["Nowe odcinki: %s %s–%s (%d)" % (title, _sxe(eps[0]), _sxe(eps[-1]), len(eps))]


def diff(known_ids, episodes) -> List[dict]:
    """Odcinki, ktorych id nie ma w known_ids (known_ids None = pierwsze sprawdzenie -> brak nowych)."""
    if known_ids is None:
        return []
    known = set(int(i) for i in known_ids)
    return [e for e in episodes if e.get("id") is not None and int(e["id"]) not in known]


class EpisodesWatch(object):
    def __init__(self, path: Optional[str] = None, clock=time.time):
        self.path = path or compat.path(STORE_PATH)
        self.clock = clock
        self._lock = threading.RLock()
        self.data = {"version": 1, "series": {}, "new": [], "last_check": 0}
        self.load()

    # ------------------------------------------------------------ plik
    def load(self) -> None:
        raw = compat.read_text(self.path, "")
        try:
            d = json.loads(raw) if raw.strip() else {}
        except ValueError:
            _log.warning("Nowe odcinki: uszkodzony episodes.json - od zera")
            d = {}
        if not isinstance(d, dict):
            d = {}
        series = d.get("series") if isinstance(d.get("series"), dict) else {}
        new = [x for x in d.get("new", []) if isinstance(x, dict)] if isinstance(d.get("new"), list) else []
        with self._lock:
            self.data = {"version": 1, "series": series, "new": new,
                         "last_check": int(d.get("last_check") or 0)}

    def save(self) -> bool:
        with self._lock:
            text = json.dumps(self.data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
        try:
            compat.ensure_dir(compat.path(compat.DATA_DIR))
            compat.atomic_write_text(self.path, text, 0o600)
            return True
        except OSError as exc:
            _log.warning("Nowe odcinki: zapis nieudany: %s", log.mask(str(exc)))
            return False

    # ------------------------------------------------------------ sprawdzanie
    def due(self, now: Optional[float] = None) -> bool:
        now = self.clock() if now is None else now
        return now - self.data.get("last_check", 0) >= CHECK_EVERY_S

    def check(self, client, favourites, now: Optional[float] = None, cancel=None) -> List[str]:
        """Watek roboczy: porownanie odcinkow ulubionych seriali. Zwraca teksty powiadomien."""
        now = int(self.clock() if now is None else now)
        favs = [f for f in favourites or () if f.get("kind") == pdata.KIND_SERIES and f.get("id") is not None]
        notices = []
        fresh = []
        seen_keys = set()
        for fav in favs:
            if cancel is not None and cancel.is_set():
                break
            key = str(fav["id"])
            seen_keys.add(key)
            title = series_title(fav)
            try:
                info = client.get_series_info(fav["id"], fav.get("name", ""), force=True)
            except Exception as exc:  # noqa: BLE001 - jeden serial nie psuje reszty
                _log.info("Nowe odcinki: serial %s niedostepny: %s", key, log.mask(str(exc)))
                continue
            eps = info.get("episodes") or []
            if not eps:
                continue
            with self._lock:
                prev = self.data["series"].get(key)
            known = prev.get("ids") if isinstance(prev, dict) else None
            new_eps = diff(known, eps)
            if new_eps:
                notices += notice_texts(title, new_eps)
                for e in new_eps:
                    rec = pdata.safe_item(e)
                    rec.update({"title": e.get("title", ""), "series_name": title, "t": now})
                    fresh.append(rec)
            with self._lock:
                self.data["series"][key] = {"name": title, "count": len(eps),
                                            "ids": sorted(int(e["id"]) for e in eps if e.get("id") is not None),
                                            "t": now}
        with self._lock:
            if cancel is None or not cancel.is_set():
                for k in [k for k in self.data["series"] if k not in seen_keys]:
                    self.data["series"].pop(k, None)            # usuniety z ulubionych
            keys = set(pdata.item_key(r) for r in fresh)
            old = [r for r in self.data["new"] if pdata.item_key(r) not in keys and now - r.get("t", 0) < NEW_TTL_S]
            self.data["new"] = (fresh + old)[:MAX_NEW]
            self.data["last_check"] = now
        self.save()
        if notices:
            _log.info("Nowe odcinki: %d powiadomien", len(notices))
        return notices

    def run_daily(self, client, favourites, now=None, cancel=None) -> List[str]:
        if not self.due(now):
            return []
        return self.check(client, favourites, now, cancel)

    # ------------------------------------------------------------ lista "Nowe odcinki"
    def new_items(self, store=None) -> List[dict]:
        """Nowe odcinki (najnowsze najpierw), bez obejrzanych."""
        with self._lock:
            items = [dict(r) for r in self.data["new"]]
        if store is not None:
            items = [r for r in items if not store.is_watched(r)]
        return items

    def dismiss(self, item) -> None:
        key = pdata.item_key(item)
        with self._lock:
            self.data["new"] = [r for r in self.data["new"] if pdata.item_key(r) != key]
        self.save()

    def clear_new(self) -> None:
        with self._lock:
            self.data["new"] = []
        self.save()


def start_row(watch: "EpisodesWatch", store=None) -> Optional[dict]:
    """Wiersz ekranu startowego Playera (format ui_player.start_rows) albo None, gdy pusto."""
    items = watch.new_items(store)
    if not items:
        return None
    return {"key": ROW_KEY, "label": ROW_LABEL, "right": str(len(items)), "hint": ROW_HINT}


def row_items(watch: "EpisodesWatch", store=None) -> List[dict]:
    """Pozycje listy 'Nowe odcinki' - odcinki gotowe dla ui_player.play_episode."""
    return [dict(r, kind=KIND_EPISODE) for r in watch.new_items(store)]


_watch = None
_watch_lock = threading.Lock()


def get_watch() -> EpisodesWatch:
    global _watch
    with _watch_lock:
        if _watch is None or _watch.path != compat.path(STORE_PATH):
            _watch = EpisodesWatch()
        return _watch


def reset_watch() -> None:
    global _watch
    with _watch_lock:
        _watch = None


def after_media_update(notify=None, client=None, now=None) -> List[str]:
    """Hak po automatycznym odswiezeniu filmow i seriali (watek roboczy). notify(teksty) - np. popup albo
    Telegram; domyslnie popup w watku GUI. Zwraca teksty powiadomien."""
    opts = pdata.load_options()
    if not bool(getattr(opts, SETTING_KEY, True)):
        return []
    store = pdata.get_store()
    favs = [f for f in store.favourites() if f.get("kind") == pdata.KIND_SERIES]
    if not favs:
        return []
    if client is None:
        source = pdata.load_source()
        if source is None:
            return []
        client = pdata.PlayerClient(source, options=opts)
    notices = get_watch().run_daily(client, favs, now)
    if notices:
        if notify is None:
            from . import uisafe
            text = "\n".join(notices[:8]) + ("\n…" if len(notices) > 8 else "")
            uisafe.call_in_main(compat.add_popup, text, "info", 15)
        else:
            notify(notices)
    return notices
