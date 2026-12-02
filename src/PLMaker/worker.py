# -*- coding: utf-8 -*-
# PLMaker - orkiestracja aktualizacji w watku, postep, anulowanie, blokada i most do GUI.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# run_pipeline() jest czysta funkcja (bez GUI) wykonywana w watku roboczym. Worker pilnuje, zeby
# naraz trwala najwyzej jedna aktualizacja, a GuiBridge przenosi postep i wynik do watku GUI
# (eTimer co 200 ms). W watku GUI wykonujemy tylko: przeladowanie bukietow, start importu EPG i popup.
from __future__ import annotations

import copy
import hashlib
import inspect
import json
import os
import queue
import re
import threading
import time
import traceback
import zlib
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set, Tuple

from . import bouquet, cleaner, compat, epg, log, picons, provider, streamtest
from .model import (KIND_EPISODE, KIND_LIVE, KIND_VOD, AuthError, BouquetPlan, BuildError, BuildResult,
                    BusyError, CancelledError, Category, Channel, FetchError, Options, ParseError,
                    PLMakerError, Progress, SeriesInfo, SourceConfig, SourceError)

logger = log.get_logger(__name__)

STAGES = ("detect", "account", "live", "clean", "vod", "series", "refs", "epg_index", "stage", "commit",
          "epg", "picons", "reload", "done")

STAGE_TEXT = {
    "detect": "Rozpoznawanie rodzaju linku",
    "account": "Sprawdzanie konta u dostawcy",
    "live": "Pobieranie listy kanałów",
    "clean": "Porządkowanie kanałów",
    "vod": "Pobieranie filmów (VOD)",
    "series": "Pobieranie seriali",
    "refs": "Wyliczanie identyfikatorów kanałów",
    "epg_index": "Pobieranie listy programu TV (EPG)",
    "stage": "Przygotowanie bukietów",
    "commit": "Zapis bukietów",
    "epg": "Zapis ustawień programu TV (EPG)",
    "picons": "Pobieranie logo kanałów (picony)",
    "reload": "Przeładowanie listy kanałów",
    "done": "Gotowe",
}

STAT_KEYS = ("live_in", "live_kept", "dup_removed", "adult_skipped", "ppv_skipped", "no_event_skipped",
             "markers_skipped", "non_pl_skipped", "vod_kept", "series_ok", "series_failed", "episodes_kept",
             "epg_mapped", "picons_new")

STATE_PATH = compat.DATA_DIR + "/state.json"          # zawsze przez compat.path()
OVERRIDES_PATH = compat.DATA_DIR + "/overrides.json"
CHANNELS_INDEX_PATH = compat.DATA_DIR + "/channels_index.json"
CHANNELS_INDEX_VERSION = 1
CATALOG_MAX_AGE_S = 3600        # kategorie / katalog live dla ekranow list (UX_SPEC S2: cache <= 1 h)
FAVOURITES_KEY = "ulubione"     # klucz planu wlasnego bukietu ulubionych (UX_SPEC 5.6)
_INDEX_DROP_KEYS = ("url", "stream_url", "logo", "logo_url", "link")
PROVIDER_EPG_DESCRIPTION = "PLMaker - dostawca"
MAX_SERIES_WARNINGS = 20
BRIDGE_INTERVAL_MS = 200
MAX_M3U_VOD = 60000             # limit pozycji VOD wczytanych z jednej listy M3U (pamiec dekodera)
MAX_M3U_EPISODES = 120000       # j.w. dla odcinkow
LIVE_SHRINK_RATIO = 0.3         # auto: nowa lista < 30% poprzedniej = podejrzana (obcieta odpowiedz)
LIVE_SHRINK_MIN = 50            # ...o ile poprzednia miala co najmniej tyle kanalow


SCOPE_ALL, SCOPE_CHANNELS, SCOPE_MEDIA = "all", "channels", "media"
MEDIA_STATE_KEY = "media_update"        # state.json: ostatnie odswiezenie filmow i seriali
MEDIA_IDLE_KEY = "media_idle"           # BuildResult.stats: automat nie mial czego odswiezac (bez popupu)


@dataclass(repr=False)
class UpdateRequest:
    mode: str                              # "manual" | "auto" | "preview" | "categories"
    options: Options
    source: SourceConfig = field(default_factory=SourceConfig)
    apply: bool = True                     # False = tylko zbuduj i zwroc PreviewDiff, potem apply_staged()
    # 2.0: "channels" = kanaly na zywo, program TV, logo (bukiety filmow/seriali zostaja nietkniete);
    # "media" = tylko bukiety filmow i seriali trybu zgodnosci (kanaly, EPG i logo nietkniete); "all" = wszystko
    scope: str = SCOPE_ALL

    def __repr__(self) -> str:             # bez sekretow
        return "UpdateRequest(mode=%r, scope=%r, apply=%r, source=%r)" % (self.mode, self.scope, self.apply,
                                                                          log.mask_link(self.source.link or ""))


class _Ctx(object):
    """Stan jednej aktualizacji potrzebny w fazie zapisu (takze po podgladzie)."""

    def __init__(self, req: UpdateRequest):
        self.req = req
        self.options = req.options
        self.source = None          # SourceInfo
        self.http = None            # HttpClient
        self.aliases = None         # AliasDB
        self.account = None         # AccountInfo
        self.live_channels = []     # type: List[Channel]
        self.keep_kinds = set()
        self.live_kept_old = False  # True = bukiety live z poprzedniej aktualizacji zostaly (brak nowych)
        # --- 1.1 (selection.json)
        self.selection = None       # model.Selection (None = interfejs 1.0)
        self.selection_raw = None   # tresc selection.json przy wczytaniu (None = nie sprawdzac zmian)
        self.selection_changed = False  # True = plik zmieniono w trakcie aktualizacji (nie nadpisywac)
        self.overrides = {}         # type: dict
        self.live_categories = []   # type: List[Tuple[str, str]]
        self.cat_counts = {}        # type: Dict[str, int]
        self.index_entries = None   # wpisy channels_index.json z cleaner.process_live
        self.live_source_categories = []  # type: List[str]
        self.epg_coverage = None    # type: Optional[dict]
        self.epg_names = {}         # zrodlo -> [(id, [nazwy])] (lista do recznego przypisania)
        self.report = _empty_report()
        self.cat_stats = {}         # cleaner: kategoria -> {count, kept, skipped: {powod: n}}
        self.live_titles = []       # type: List[str]  (dopisek " (filmy)"/" (seriale)" przy tej samej nazwie)
        self.all_live = []          # type: List[Channel]  (wszystkie kanaly live dostawcy - test strumieni)


# ---------------------------------------------------------------- pomocnicze

def _empty_stats() -> Dict[str, int]:
    return dict((k, 0) for k in STAT_KEYS)


def _check(cancel) -> None:
    if cancel is not None and cancel.is_set():
        raise CancelledError("Przerwano")


def _report(progress, stage: str, done: int = 0, total: int = 0, text: str = "") -> None:
    if progress is None:
        return
    try:
        progress(Progress(stage, done, total, log.mask(text or STAGE_TEXT.get(stage, stage))))
    except Exception as e:  # blad w callbacku nie moze przerwac aktualizacji
        logger.debug("Callback postepu: %s", log.mask(str(e)))


class _TrackedProgress:
    """Callback postepu, ktory pamieta ostatni etap - licznik MB pobierania doklada sie do jego tekstu
    (duza lista kanalow albo EPG: bez tego ekran stal bez zmian az do konca pobierania)."""

    def __init__(self, inner):
        self._inner = inner
        self.last = None

    @classmethod
    def wrap(cls, progress):
        if progress is None or isinstance(progress, cls):
            return progress
        return cls(progress)

    def __call__(self, p):
        self.last = p
        self._inner(p)

    def _base(self, p) -> str:
        text = getattr(p, "text", "") or STAGE_TEXT.get(p.stage, p.stage)
        return text.split(" – pobrano ")[0].split(" – wczytano ")[0]

    def bytes_cb(self):
        def cb(n):
            p = self.last
            if p is None:
                return
            self._inner(Progress(p.stage, p.done, p.total, "%s – pobrano %.1f MB" % (self._base(p), n / 1048576.0)))
        return cb

    def items_cb(self):
        """Licznik pozycji wczytywanych z duzej odpowiedzi JSON (provider.parse_json_bytes)."""
        def cb(n):
            p = self.last
            if p is None:
                return
            self._inner(Progress(p.stage, p.done, p.total, "%s – wczytano %d pozycji" % (self._base(p), n)))
        return cb


def _stage_progress(progress, stage: str):
    """Opakowanie callbacku postepu dla funkcji providera: wymusza etap i maskuje tekst."""
    if progress is None:
        return None

    def cb(p):
        try:
            _report(progress, stage, int(getattr(p, "done", 0) or 0), int(getattr(p, "total", 0) or 0),
                    getattr(p, "text", "") or STAGE_TEXT.get(stage, stage))
        except Exception:
            pass
    return cb


def _error_text(exc) -> str:
    """Czytelny, zamaskowany komunikat po polsku dla UI."""
    inner = getattr(exc, "value", None)          # twisted Failure
    if isinstance(inner, BaseException):
        exc = inner
    msg = log.mask(str(exc) or exc.__class__.__name__)
    if isinstance(exc, CancelledError):
        return "Przerwano"
    if isinstance(exc, BusyError):
        return msg or "Aktualizacja już trwa"
    if isinstance(exc, AuthError):
        return "Błąd logowania u dostawcy (sprawdź login, hasło i ważność konta): " + msg
    if isinstance(exc, FetchError):
        return "Błąd pobierania danych od dostawcy: " + msg
    if isinstance(exc, SourceError):
        return msg
    if isinstance(exc, ParseError):
        return "Nieprawidłowe dane od dostawcy: " + msg
    if isinstance(exc, BuildError):
        return "Błąd zapisu plików: " + msg
    if isinstance(exc, PLMakerError):
        return msg
    if isinstance(exc, MemoryError):
        return "Za mało pamięci – zmniejsz limity filmów i seriali w ustawieniach"
    if isinstance(exc, (IOError, OSError)):
        return "Błąd dostępu do pliku lub sieci: " + msg
    return "Nieoczekiwany błąd: " + msg


def _is_xtream(si) -> bool:
    return si is not None and (si.kind == "xtream" or bool(getattr(si, "hidden_xtream", False))) \
        and bool(si.base_url) and bool(si.username)


def _cache(options: Options):
    return provider.DiskCache(compat.cache_dir(options.cache_dir or "auto"), max(1, int(options.cache_ttl_h)) * 3600)


def _purge_cache(options: Options) -> None:
    """Sprzatanie cache (wygasle wpisy, znaczniki nieudanych piconow, *.tmp.*). Na flashu nizszy limit."""
    try:
        d = compat.cache_dir(options.cache_dir or "auto")
        ttl = max(max(1, int(options.cache_ttl_h)) * 3600, picons.FAIL_TTL)
        on_flash = os.path.normpath(d).startswith(os.path.normpath(compat.path(compat.DATA_DIR)))
        removed = provider.DiskCache(d, ttl).purge_expired(max_files=3000 if on_flash else 20000)
        if removed:
            logger.info("Cache: usunieto %d starych plikow", removed)
    except Exception as e:  # noqa: BLE001 - sprzatanie nigdy nie przerywa aktualizacji
        logger.debug("Sprzatanie cache: %s", log.mask(str(e)))


def _load_json(p: str) -> dict:
    raw = compat.read_text(compat.path(p), "")
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        logger.warning("Uszkodzony plik %s - pomijam", os.path.basename(p))
        return {}
    return data if isinstance(data, dict) else {}


def _plan_channels(plans: List[BouquetPlan], kind: str) -> List[Channel]:
    out, seen = [], set()
    for p in plans:
        if p.kind != kind:
            continue
        for e in p.entries:
            if isinstance(e, Channel) and id(e) not in seen:
                seen.add(id(e))
                out.append(e)
    return out


def _unique_refs(channels: List[Channel]) -> List[Channel]:
    """Kanaly z unikalnym ref (kopie z bukietu Ulubione liczone raz)."""
    out, seen = [], set()
    for c in channels:
        key = c.ref.base() if c.ref is not None else ("id", id(c))
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out


def _count_entries(plans: List[BouquetPlan], kind: str) -> int:
    return sum(1 for p in plans if p.kind == kind for e in p.entries if isinstance(e, Channel))


def _filter_categories(cats: List[Category], selected: List[str], only_pl: bool, adult_mode: str) -> List[Category]:
    wanted = set(str(x).strip() for x in (selected or []) if str(x).strip())
    out = []
    for c in cats:
        try:
            c.is_pl = c.is_pl or cleaner.is_pl_category(c.name)
            c.is_adult = c.is_adult or cleaner.is_adult(c.name, c.name)
        except Exception:
            pass
        if wanted:
            if str(c.category_id) not in wanted:
                continue
        elif only_pl and not c.is_pl and not (c.is_adult and adult_mode == "separate"):
            continue                                       # dorosli przy "separate" -> osobny bukiet
        if c.is_adult and adult_mode != "separate":
            continue
        out.append(c)
    return out


def _epg_source_enabled(key: str, options: Options) -> bool:
    if key == "iptvepg":
        return bool(options.epg_main)
    if key == "epgshare01":
        return bool(options.epg_backup)
    opt = getattr(epg, "SOURCE_OPTION", {}).get(key)
    if opt:                                 # 1.2: epg.ovh / open-epg tylko po wlaczeniu (zadnych zapytan inaczej)
        return bool(getattr(options, opt, False))
    return True


def _epg_descriptions(options: Options, si) -> List[str]:
    active = getattr(epg, "active_sources", None)
    if callable(active):
        try:
            return [s.description for s in active(options, si)]
        except Exception as e:
            logger.debug("epg.active_sources: %s", log.mask(str(e)))
    out = [s.description for s in epg.EPG_SOURCES if _epg_source_enabled(s.key, options)]
    if options.epg_provider and si is not None and si.kind == "xtream":
        out.append(PROVIDER_EPG_DESCRIPTION)
    return out


def _add_warning(res: BuildResult, text: str) -> None:
    text = log.mask(text)
    logger.warning(text)
    res.warnings.append(text)


# ---------------------------------------------------------------- VOD / seriale

class _EmptyFromProvider(FetchError):
    """Dostawca zwrocil pusta liste (czesty objaw przeciazonego panelu) - stare bukiety zostaja."""


def _series_pairs(gen, res: BuildResult, failed_names: List[str], counters: Optional[dict] = None):
    """Przepuszcza poprawne pary (SeriesInfo, [Channel]); bledy liczy i zapamietuje nazwy.
    counters["with_episodes"] = liczba seriali z co najmniej jednym odcinkiem."""
    for info, payload in gen:
        if isinstance(payload, BaseException):
            if isinstance(payload, CancelledError):
                raise payload
            res.stats["series_failed"] += 1
            failed_names.append("%s (%s)" % (getattr(info, "name", "?"), log.mask(str(payload) or
                                                                                  payload.__class__.__name__)))
            continue
        res.stats["series_ok"] += 1
        if counters is not None and payload:
            counters["with_episodes"] = counters.get("with_episodes", 0) + 1
        yield info, payload


def _counting(items, counter: dict, key: str):
    for it in items:
        counter[key] = counter.get(key, 0) + 1
        yield it


def _build_series(pairs, opts: Options, res: BuildResult, ctx: Optional["_Ctx"] = None) -> List[BouquetPlan]:
    """cleaner.build_series_plans; ostrzezenia (np. pominiete czesci) gdy cleaner przyjmuje argument warnings.
    1.1 (ctx z wyborem): kolejnosc i nazwy kategorii z selection.series, dopisek przy nazwie bukietu live."""
    fn = cleaner.build_series_plans
    kw = {}
    if ctx is not None and ctx.selection is not None and _accepts(fn, "selection"):
        kw["selection"] = ctx.selection
        if _accepts(fn, "live_titles"):
            kw["live_titles"] = list(ctx.live_titles)
    if not _accepts(fn, "warnings"):
        return list(fn(pairs, opts, **kw))
    extra = []  # type: List[str]
    plans = list(fn(pairs, opts, warnings=extra, **kw))
    for w in extra:
        _add_warning(res, w)
    return plans


def _report_failed_series(res: BuildResult, failed_names: List[str]) -> None:
    for name in failed_names[:MAX_SERIES_WARNINGS]:
        _add_warning(res, "Serial pominięty: " + name)
    if len(failed_names) > MAX_SERIES_WARNINGS:
        _add_warning(res, "Pominięto jeszcze %d seriali (szczegóły w /tmp/plmaker.log)"
                     % (len(failed_names) - MAX_SERIES_WARNINGS))


def _xtream_vod(client, opts: Options, cancel, progress, res: BuildResult) -> List[BouquetPlan]:
    """Pusta odpowiedz dostawcy (0 kategorii albo 0 filmow we wszystkich wybranych kategoriach)
    -> _EmptyFromProvider (stare bukiety VOD zostaja). Pusto PO filtrach uzytkownika = usuniecie."""
    _report(progress, "vod", text="Pobieranie kategorii filmów")
    raw = client.vod_categories()
    if not raw:
        raise _EmptyFromProvider("dostawca zwrócił pustą listę kategorii filmów")
    cats = _filter_categories(raw, getattr(opts, "vod_categories", []), getattr(opts, "vod_only_pl", True),
                              opts.adult_mode)
    if not cats:
        _add_warning(res, "Filmy: brak kategorii pasujących do filtrów")
        return []
    counter = {}  # type: Dict[str, int]
    items = provider.fetch_vod(client, cats, cancel=cancel, progress=_stage_progress(progress, "vod"))
    plans = list(cleaner.process_vod(_counting(items, counter, "items"), opts))
    if not counter.get("items"):
        raise _EmptyFromProvider("dostawca zwrócił puste listy filmów w %d kategoriach" % len(cats))
    return plans


def _xtream_series(client, opts: Options, cancel, progress, res: BuildResult) -> List[BouquetPlan]:
    _report(progress, "series", text="Pobieranie kategorii seriali")
    raw = client.series_categories()
    if not raw:
        raise _EmptyFromProvider("dostawca zwrócił pustą listę kategorii seriali")
    cats = _filter_categories(raw, getattr(opts, "series_categories", []), getattr(opts, "series_only_pl", True),
                              opts.adult_mode)
    if not cats:
        _add_warning(res, "Seriale: brak kategorii pasujących do filtrów")
        return []
    catalog = provider.fetch_series_catalog(client, cats, cancel=cancel)
    _check(cancel)
    if not catalog:
        raise _EmptyFromProvider("dostawca zwrócił pusty katalog seriali w %d kategoriach" % len(cats))
    selected = list(cleaner.select_series(list(catalog), opts))
    del catalog
    if not selected:
        _add_warning(res, "Seriale: brak seriali pasujących do filtrów")
        return []
    _report(progress, "series", 0, len(selected), "Pobieranie odcinków: %d seriali" % len(selected))
    gen = provider.fetch_series_episodes(client, selected, _cache(opts), threads=int(opts.series_threads),
                                         pause_ms=int(opts.series_pause_ms), cancel=cancel,
                                         progress=_stage_progress(progress, "series"))
    failed = []  # type: List[str]
    counters = {}  # type: Dict[str, int]
    try:
        plans = _build_series(_series_pairs(gen, res, failed, counters), opts, res)
    finally:
        _report_failed_series(res, failed)
    if not counters.get("with_episodes"):
        # wszystkie seriale z bledem albo bez odcinkow - to awaria panelu, nie "brak seriali"
        raise _EmptyFromProvider("żaden z %d seriali nie miał odcinków (błędy: %d)"
                                 % (len(selected), res.stats.get("series_failed", 0)))
    return plans


def _m3u_series_pairs(episodes: List[Channel], opts: Options, sel=None):
    """Grupuje odcinki z M3U w seriale (nazwa + grupa) i zwraca pary jak provider.fetch_series_episodes."""
    groups = OrderedDict()
    for ch in episodes:
        name = (ch.series_name or ch.name or "").strip()
        if not name:
            continue
        key = (name.lower(), ch.group or "")
        groups.setdefault(key, (name, []))[1].append(ch)
    infos, by_id = [], {}
    for (lname, group), (name, eps) in groups.items():
        sid = zlib.crc32(("%s|%s" % (lname, group)).encode("utf-8", "replace")) & 0x7FFFFFFF
        while sid in by_id:
            sid = (sid + 1) & 0x7FFFFFFF
        info = SeriesInfo(series_id=sid, name=name, group=group, group_id=eps[0].group_id or group,
                          added=max([e.added or 0 for e in eps] or [0]))
        infos.append(info)
        by_id[sid] = eps
    if sel is not None and _accepts(cleaner.select_series, "selection"):
        chosen = cleaner.select_series(infos, opts, selection=sel)
    else:
        chosen = cleaner.select_series(infos, opts)
    for info in chosen:
        eps = sorted(by_id.get(info.series_id, []),
                     key=lambda c: (c.season or 0, c.episode or 0, c.order, c.name))
        for e in eps:
            if e.series_id is None:
                e.series_id = info.series_id
            if not e.series_name:
                e.series_name = info.name
        yield info, eps


def _m3u_extras(si, http, opts: Options, cancel, progress, res: BuildResult):
    """VOD i seriale z listy M3U (jedno przejscie, wczesne odrzucanie przez cleaner.make_accept)."""
    base_accept = cleaner.make_accept(opts)
    seen = {KIND_VOD: 0, KIND_EPISODE: 0}          # wszystkie pozycje danego rodzaju na liscie
    taken = {KIND_VOD: 0, KIND_EPISODE: 0}         # przyjete (po filtrach) - z limitem pamieci
    limits = {KIND_VOD: MAX_M3U_VOD, KIND_EPISODE: MAX_M3U_EPISODES}

    def accept(kind, group):
        if kind == KIND_LIVE:
            return False
        if kind in seen:
            seen[kind] += 1
        if not base_accept(kind, group):
            return False
        if kind in taken:
            if taken[kind] >= limits[kind]:
                return False
            taken[kind] += 1
        return True

    _report(progress, "vod", text="Pobieranie filmów i seriali z listy M3U")
    data = provider.fetch_m3u(si, http, accept, cancel=cancel, progress=_stage_progress(progress, "vod"))
    for kind, label in ((KIND_VOD, "filmów"), (KIND_EPISODE, "odcinków")):
        if taken[kind] >= limits[kind]:
            _add_warning(res, "Lista M3U: wczytano tylko pierwsze %d %s (limit pamięci) – zawęź kategorie"
                         % (limits[kind], label))
    vplans, splans = None, None
    if opts.vod_enabled:
        if seen[KIND_VOD]:
            vplans = list(cleaner.process_vod(data.get(KIND_VOD) or data.get("vod") or [], opts))
        else:
            _add_warning(res, "Lista M3U nie zawiera filmów (VOD) – zachowano poprzednie bukiety filmów")
    if opts.series_enabled:
        if seen[KIND_EPISODE]:
            _report(progress, "series", text="Porządkowanie seriali")
            eps = data.get(KIND_EPISODE) or data.get("episode") or []
            failed = []  # type: List[str]
            splans = _build_series(_series_pairs(_m3u_series_pairs(eps, opts), res, failed), opts, res)
        else:
            _add_warning(res, "Lista M3U nie zawiera seriali – zachowano poprzednie bukiety seriali")
    data.clear()
    return vplans, splans       # None = rodzaj bez danych na liscie -> stare bukiety zostaja


# ---------------------------------------------------------------- 1.1: wybor kategorii (selection.json)

def _accepts(fn, name: str) -> bool:
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def _selection_module():
    try:
        from . import selection as selmod  # noqa: WPS433 - modul 1.1 (WP1)
    except ImportError:
        return None
    return selmod


def uses_selection() -> bool:
    """True = budowanie wg selection.json (1.1): jest modul selection i cleaner.process_live przyjmuje
    wybor. False = interfejs 1.0 (stare Options: *_categories, live_enabled)."""
    return _selection_module() is not None and _accepts(cleaner.process_live, "selection")


def _empty_report() -> dict:
    """Szczegoly dla podgladu (S18) i komunikatu po automatycznej aktualizacji."""
    return {"new": {"live": [], "vod": [], "series": []}, "renamed": [], "missing": [], "removed": [],
            "skipped": [], "notes": []}


def _int_dict(value) -> Dict[str, int]:
    """{klucz: liczba} (np. excluded_reasons z cleanera) - tylko liczby calkowite."""
    out = {}  # type: Dict[str, int]
    for k, v in (value or {}).items():
        if isinstance(v, bool):
            continue
        try:
            out[str(k)] = int(v)
        except (TypeError, ValueError):
            continue
    return out


def _layout(opts) -> str:
    return "thematic" if getattr(opts, "bouquet_layout", "provider") == "thematic" else "provider"


def _text_item(value) -> str:
    """Pozycja listy 'Pominiete' z cleanera: napis, (nazwa, powod) albo dict -> jeden wiersz tekstu."""
    if isinstance(value, dict):
        if value.get("text"):
            return log.mask(str(value["text"]))
        name = value.get("name") or value.get("title") or value.get("id") or "?"
        why = value.get("reason") or value.get("why") or ""
        return log.mask("%s – %s" % (name, why) if why else str(name))
    if isinstance(value, (list, tuple)):
        parts = [str(v) for v in value if v not in (None, "")]
        return log.mask(" – ".join(parts[:2]))
    return log.mask(str(value))


def keys_by_category(channels) -> Dict[str, Set[str]]:
    """Klucze kanalow (cleaner.channel_key) per kategoria live - do wykrywania nastepcy kategorii
    (selection.reconcile, prog 60%). Uzywane tez przez ekrany list przed aktualizacja."""
    fn = getattr(cleaner, "channel_key", None)
    out = {}  # type: Dict[str, Set[str]]
    for ch in channels or []:
        if getattr(ch, "source_kind", KIND_LIVE) != KIND_LIVE:
            continue
        try:
            key = fn(ch) if callable(fn) else cleaner.norm(ch.name or "")
        except Exception:  # noqa: BLE001 - jeden dziwny wpis nie moze zatrzymac aktualizacji
            key = ""
        if key:
            out.setdefault(str(ch.group_id or ""), set()).add(key)
    return out


def _names_of(group) -> Dict[str, str]:
    out = {}
    for it in getattr(group, "items", None) or []:
        out[str(it.id)] = it.name or it.provider_name or str(it.id)
    return out


def _preselect_media(group, pairs: List[Tuple[str, str]]) -> None:
    """Pierwsze pobranie kategorii filmow/seriali (albo migracja z pusta lista): zaznacz polskie bez 18+
    (UX_SPEC S9, 6.2 preselect_pending). Niczego nie odznacza."""
    names = dict(pairs)
    for it in group.items:
        name = names.get(str(it.id)) or it.provider_name or ""
        try:
            ok = cleaner.is_pl_category(name) and not cleaner.is_adult(name, name)
        except Exception:  # noqa: BLE001
            ok = False
        if ok:
            it.on = True
    group.preselect_pending = False


def _provider_fp(source) -> str:
    """Skrot serwera dostawcy (settings.provider_fingerprint) albo "" (brak linku / modulu)."""
    try:
        from . import settings
        return settings.provider_fingerprint(getattr(source, "link", "") or "")
    except Exception:  # noqa: BLE001
        return ""


def _selection_stale(ctx: "_Ctx") -> bool:
    """True gdy w trakcie aktualizacji zapisano link do innego serwera: wybor uzgodniony ze starym
    serwerem nie moze nadpisac wyczyszczonego selection.json."""
    try:
        from . import settings
        now_fp = settings.provider_fingerprint(settings.load_source().link)
    except Exception:  # noqa: BLE001
        return False
    run_fp = _provider_fp(ctx.req.source)
    if now_fp and run_fp and now_fp != run_fp:
        logger.warning("Zmieniono serwer dostawcy w trakcie aktualizacji - nie zapisuje starego wyboru bukietów")
        return True
    return False


SELECTION_CHANGED_TEXT = "Wybór bukietów zmieniono w trakcie aktualizacji – zostanie uwzględniony przy następnej"


def _selection_raw(selmod) -> Optional[str]:
    """Obecna tresc selection.json ("" = brak pliku); None = modul bez selection_path (nie sprawdzac)."""
    fn = getattr(selmod, "selection_path", None)
    if not callable(fn):
        return None
    try:
        return compat.read_text(fn(), "")
    except Exception:  # noqa: BLE001
        return None


def _selection_changed(ctx: "_Ctx", res: BuildResult) -> bool:
    """True gdy selection.json zmieniono w trakcie aktualizacji (ekran S2/S7/S10f/S12, panel WWW): wybor
    wczytany na starcie nie moze go nadpisac. Nowy wybor wejdzie przy nastepnej aktualizacji."""
    raw = getattr(ctx, "selection_raw", None)
    if raw is None:
        return False
    now = _selection_raw(_selection_module())
    if now is None or now == raw:
        return False
    ctx.selection_changed = True
    logger.warning("Wybór bukietów zmieniono w trakcie aktualizacji - nie nadpisuje go, wejdzie przy następnej")
    _add_warning(res, SELECTION_CHANGED_TEXT)
    return True


def _reconcile(ctx: "_Ctx", kind: str, pairs: List[Tuple[str, str]], keys, now: int) -> None:
    """selection.reconcile (+ wstepne zaznaczenie przy pierwszym pobraniu) i wpisy do podgladu."""
    selmod = _selection_module()
    sel = ctx.selection
    opts = ctx.options
    group = getattr(sel, kind)
    before = _names_of(group)
    first = not group.items and not group.known
    if kind == "live" and first and pairs and not getattr(group, "all_off", False) \
            and not getattr(group, "ppv_pending", False):
        # pierwsze pobranie (5.4); migracja z flagami all_off/ppv_pending zostaje dla reconcile
        selmod.preselect_live(sel, pairs, opts)
    rep = selmod.reconcile(sel, kind, pairs, keys, opts, now, provider=_provider_fp(ctx.req.source))
    if kind != "live" and pairs and getattr(group, "preselect_pending", False):
        _preselect_media(group, pairs)          # reconcile nie obsluzyl flagi migracji - zaznacz polskie
    now_names = dict(before)
    now_names.update(dict(pairs))
    report = ctx.report
    for cid in getattr(rep, "added", None) or []:
        report["new"][kind].append(log.mask(now_names.get(str(cid), str(cid))))
    for pair in getattr(rep, "renamed", None) or []:
        try:
            old, new = pair
        except (TypeError, ValueError):
            continue
        report["renamed"].append((log.mask(before.get(str(old), str(old))),
                                  log.mask(now_names.get(str(new), str(new)))))
    for cid in getattr(rep, "missing", None) or []:
        report["missing"].append(log.mask(before.get(str(cid), now_names.get(str(cid), str(cid)))))
    for cid in getattr(rep, "removed", None) or []:
        report["removed"].append(log.mask(before.get(str(cid), str(cid))))


def _selected_ids(group) -> List[str]:
    return [str(it.id) for it in getattr(group, "items", None) or [] if it.on]


def _live_selected(sel, layout: str) -> bool:
    fav = getattr(sel, "favourites", None)
    if fav is not None and fav.on and fav.keys:
        return True
    if layout == "thematic":
        return any(it.on for it in sel.thematic.items)
    return any(it.on and not it.missing_since for it in sel.live.items)


def _unpack_live(result):
    """cleaner.process_live (1.1) -> (plany, statystyki, wpisy indeksu)."""
    if isinstance(result, tuple):
        parts = list(result) + [None, None, None]
        return list(parts[0] or []), dict(parts[1] or {}), parts[2]
    return (list(getattr(result, "plans", None) or []), dict(getattr(result, "stats", None) or {}),
            getattr(result, "index", None))


_PLAN_KEY_RE = re.compile(r"^c[a-z0-9_]+$")


def _normalize_live_keys(plans: List[BouquetPlan], pairs: List[Tuple[str, str]]) -> None:
    """Uklad 'jak u dostawcy': plik bukietu = userbouquet.plmaker_live_c<id>.tv (UX_SPEC 6.4).
    Plan z kluczem rownym surowemu id kategorii (albo z atrybutem category_id) dostaje klucz
    bouquet.live_category_key(id) - nazwa pliku nigdy nie zalezy od nazwy wyswietlanej."""
    ids = set(cid for cid, _n in pairs)
    for p in plans:
        if p.key == FAVOURITES_KEY:
            continue
        cid = getattr(p, "category_id", None)
        if cid is not None and str(cid) in ids:
            p.key = bouquet.live_category_key(str(cid))
        elif p.key in ids and not _PLAN_KEY_RE.match(p.key):
            p.key = bouquet.live_category_key(p.key)


def _order_favourites(plans: List[BouquetPlan], sel) -> None:
    fav = getattr(sel, "favourites", None)
    idx = [i for i, p in enumerate(plans) if p.key == FAVOURITES_KEY]
    if fav is None or not idx:
        return
    plan = plans.pop(idx[0])
    if getattr(fav, "position", "top") == "bottom":
        plans.append(plan)
    else:
        plans.insert(0, plan)


def _check_shrink(req: UpdateRequest, live: List[Channel]) -> None:
    if req.mode != "auto":
        return
    state = _load_json(STATE_PATH)
    try:
        prev_in = int((state.get("stats") or {}).get("live_in") or 0)
    except (TypeError, ValueError, AttributeError):
        prev_in = 0
    # Statystyki innego dostawcy (zmiana linku) nie sa miara "obcietej" listy nowego. Stan sprzed
    # stats_provider: zastepczo skrot dostawcy z wyboru kategorii live (reconcile).
    saved = str(state.get("stats_provider") or "")
    if not saved:
        selmod = _selection_module()
        try:
            if selmod is not None and selmod.exists():
                saved = str(getattr(selmod.load().live, "provider", "") or "")
        except Exception:  # noqa: BLE001 - brak wyboru = dotychczasowa ochrona
            saved = ""
    cur = _provider_fp(req.source)
    if saved and cur and saved != cur:
        return
    if prev_in >= LIVE_SHRINK_MIN and len(live) < prev_in * LIVE_SHRINK_RATIO:
        raise ParseError("dostawca zwrócił tylko %d z ok. %d kanałów (obcięta odpowiedź?) – "
                         "bukiety pozostawiono bez zmian; uruchom aktualizację ręcznie, "
                         "jeśli lista naprawdę się zmniejszyła" % (len(live), prev_in))


def _setup_aliases(ctx: "_Ctx"):
    if ctx.aliases is None:
        ctx.aliases = cleaner.load_aliases()
        setter = getattr(cleaner, "set_aliases", None)
        if callable(setter):
            setter(ctx.aliases)
    return ctx.aliases


def _live_v11(ctx: "_Ctx", si, http, cancel, progress, res: BuildResult, plans: List[BouquetPlan],
              keep_kinds: set) -> None:
    """Kanaly na zywo wg selection.json: kategorie dostawcy przy kazdej aktualizacji, reconcile,
    cleaner.process_live, klucze plikow c<id>, kolejnosc z wyboru. Blad pobrania = blad krytyczny."""
    req, opts, sel = ctx.req, ctx.options, ctx.selection
    _check(cancel)
    _report(progress, "live")
    cats, live = provider.fetch_live_catalog(si, http, cancel=cancel, progress=_stage_progress(progress, "live"))
    live = list(live or [])
    if not live:
        raise ParseError("lista kanałów na żywo jest pusta – nic nie zmieniono")
    _check_shrink(req, live)
    pairs = [(str(c.category_id), c.name or "") for c in cats or []]
    ctx.live_categories = pairs
    _check(cancel)
    _report(progress, "clean")
    _setup_aliases(ctx)
    counts = {}  # type: Dict[str, int]
    for ch in live:
        gid = str(ch.group_id or "")
        counts[gid] = counts.get(gid, 0) + 1
    ctx.cat_counts = counts
    _reconcile(ctx, "live", pairs, keys_by_category(live), int(time.time()))
    _set_stream_scores(opts)
    ctx.all_live = live
    if _accepts(cleaner.process_live, "progress"):
        def clean_cb(done, total):
            _report(progress, "clean", done, total, "Porządkowanie kanałów: %d z %d" % (done, total))
        result = cleaner.process_live(live, pairs, opts, sel, ctx.overrides, progress=clean_cb)
    else:
        result = cleaner.process_live(live, pairs, opts, sel, ctx.overrides)
    live_plans, stats, entries = _unpack_live(result)
    ctx.index_entries = entries if isinstance(entries, list) else None
    for k, v in stats.items():
        if isinstance(v, bool):
            continue
        if isinstance(v, int):
            res.stats[k] = v
        elif isinstance(v, (list, tuple)) and k in ("skipped", "pominiete"):
            ctx.report["skipped"].extend(_text_item(x) for x in v)
        elif k == "favourites_missing" and isinstance(v, (list, tuple)) and v:
            ctx.report["notes"].append("Własny bukiet ulubionych: brak u dostawcy – %s"
                                       % ", ".join(log.mask(str(x)) for x in v[:20]))
        elif k == "categories" and isinstance(v, dict):
            ctx.cat_stats = v
        elif k == "source_categories" and isinstance(v, (list, tuple)):
            ctx.live_source_categories = [str(x) for x in v]
        elif k == "excluded_reasons" and isinstance(v, dict):
            res.excluded_reasons = _int_dict(v)
    if not res.stats.get("live_in"):
        res.stats["live_in"] = len(live)
    live_plans = [p for p in live_plans if p.entries]
    if _layout(opts) == "provider":
        _normalize_live_keys(live_plans, pairs)
    _order_favourites(live_plans, sel)
    for p in live_plans:
        p.service_type = int(opts.service_type_live)
    if live_plans:
        plans.extend(live_plans)
    elif not _live_selected(sel, _layout(opts)):
        ctx.report["notes"].append("Nie wybrano żadnego bukietu kanałów – bukiety kanałów zostaną usunięte.")
    else:
        keep_kinds.add("live")
        ctx.live_kept_old = True
        _add_warning(res, "Po filtrach nie został żaden kanał na żywo – zachowano dotychczasowe bukiety kanałów")
    res.stats["live_kept"] = _count_entries(live_plans, KIND_LIVE)
    ctx.live_titles = [p.title for p in live_plans]
    if "source_categories" not in stats:
        src_cats = set()
        for p in live_plans:
            if p.key == FAVOURITES_KEY:
                continue
            for e in p.entries:
                if isinstance(e, Channel) and e.group_id:
                    src_cats.add(str(e.group_id))
        ctx.live_source_categories = [cid for cid, _n in pairs if cid in src_cats]
    _remember_categories(ctx.req.source, "live", pairs)


def _media_categories(ctx: "_Ctx", kind: str, raw: List[Category]) -> List[Category]:
    """Kategorie filmow/seriali po reconcile, w kolejnosci wyboru, bez 18+ przy 'ukryte'."""
    pairs = [(str(c.category_id), c.name or "") for c in raw]
    _reconcile(ctx, kind, pairs, None, int(time.time()))
    _remember_categories(ctx.req.source, kind, pairs)
    by_id = dict((str(c.category_id), c) for c in raw)
    adult_sep = getattr(ctx.options, "adult_mode", "skip") == "separate"
    out = []
    for cid in _selected_ids(getattr(ctx.selection, kind)):
        c = by_id.get(cid)
        if c is None:
            continue
        try:
            c.is_pl = c.is_pl or cleaner.is_pl_category(c.name)
            c.is_adult = c.is_adult or cleaner.is_adult(c.name, c.name)
        except Exception:  # noqa: BLE001
            pass
        if c.is_adult and not adult_sep:
            continue
        out.append(c)
    return out


def _with_categories(opts: Options, name: str, ids: List[str]) -> Options:
    """Kopia opcji z jawna lista kategorii dla funkcji cleanera bez parametru selection
    (inaczej filtr 'tylko polskie' 1.0 odrzucilby pozycje z kategorii wybranych przez uzytkownika)."""
    o = copy.copy(opts)
    try:
        setattr(o, name, list(ids))
    except AttributeError:
        pass
    return o


def _process_vod(items, opts: Options, sel, ids: List[str], live_titles=None) -> List[BouquetPlan]:
    fn = cleaner.process_vod
    if _accepts(fn, "selection"):
        if _accepts(fn, "live_titles"):
            return list(fn(items, opts, selection=sel, live_titles=list(live_titles or [])))
        return list(fn(items, opts, selection=sel))
    return list(fn(items, _with_categories(opts, "vod_categories", ids)))


def _select_series(series, opts: Options, sel, ids: List[str]):
    fn = cleaner.select_series
    if _accepts(fn, "selection"):
        return list(fn(series, opts, selection=sel))
    return list(fn(series, _with_categories(opts, "series_categories", ids)))


def _xtream_vod_v11(ctx: "_Ctx", client, cancel, progress, res: BuildResult) -> List[BouquetPlan]:
    opts = ctx.options
    _report(progress, "vod", text="Pobieranie kategorii filmów")
    raw = client.vod_categories()
    if not raw:
        raise _EmptyFromProvider("dostawca zwrócił pustą listę kategorii filmów")
    cats = _media_categories(ctx, "vod", raw)
    if not cats:
        ctx.report["notes"].append("Filmy: nie wybrano żadnej kategorii – bukiety filmów zostaną usunięte.")
        return []
    counter = {}  # type: Dict[str, int]
    items = provider.fetch_vod(client, cats, cancel=cancel, progress=_stage_progress(progress, "vod"))
    plans = _process_vod(_counting(items, counter, "items"), opts, ctx.selection,
                         [str(c.category_id) for c in cats], ctx.live_titles)
    if not counter.get("items"):
        raise _EmptyFromProvider("dostawca zwrócił puste listy filmów w %d kategoriach" % len(cats))
    return plans


def _xtream_series_v11(ctx: "_Ctx", client, cancel, progress, res: BuildResult) -> List[BouquetPlan]:
    opts = ctx.options
    _report(progress, "series", text="Pobieranie kategorii seriali")
    raw = client.series_categories()
    if not raw:
        raise _EmptyFromProvider("dostawca zwrócił pustą listę kategorii seriali")
    cats = _media_categories(ctx, "series", raw)
    if not cats:
        ctx.report["notes"].append("Seriale: nie wybrano żadnej kategorii – bukiety seriali zostaną usunięte.")
        return []
    ids = [str(c.category_id) for c in cats]
    catalog = provider.fetch_series_catalog(client, cats, cancel=cancel)
    _check(cancel)
    if not catalog:
        raise _EmptyFromProvider("dostawca zwrócił pusty katalog seriali w %d kategoriach" % len(cats))
    selected = _select_series(list(catalog), opts, ctx.selection, ids)
    del catalog
    if not selected:
        _add_warning(res, "Seriale: w wybranych kategoriach nie ma seriali")
        return []
    _report(progress, "series", 0, len(selected), "Pobieranie odcinków: %d seriali" % len(selected))
    gen = provider.fetch_series_episodes(client, selected, _cache(opts), threads=int(opts.series_threads),
                                         pause_ms=int(opts.series_pause_ms), cancel=cancel,
                                         progress=_stage_progress(progress, "series"))
    failed = []  # type: List[str]
    counters = {}  # type: Dict[str, int]
    try:
        plans = _build_series(_series_pairs(gen, res, failed, counters), opts, res, ctx)
    finally:
        _report_failed_series(res, failed)
    if not counters.get("with_episodes"):
        raise _EmptyFromProvider("żaden z %d seriali nie miał odcinków (błędy: %d)"
                                 % (len(selected), res.stats.get("series_failed", 0)))
    return plans


def _m3u_extras_v11(ctx: "_Ctx", si, http, cancel, progress, res: BuildResult):
    """Filmy i seriale z listy M3U wg selection.json. Kategorie = group-title (id g<hex8>).
    Kategoria wybrana przed aktualizacja albo (pierwsze pobranie) polska bez 18+ jest wczytywana;
    po reconcile zostaja tylko pozycje z kategorii zaznaczonych."""
    opts, sel = ctx.options, ctx.selection
    adult_sep = getattr(opts, "adult_mode", "skip") == "separate"
    want = {}
    groups = {KIND_VOD: OrderedDict(), KIND_EPISODE: OrderedDict()}
    seen = {KIND_VOD: 0, KIND_EPISODE: 0}
    taken = {KIND_VOD: 0, KIND_EPISODE: 0}
    limits = {KIND_VOD: MAX_M3U_VOD, KIND_EPISODE: MAX_M3U_EPISODES}
    sel_kind = {KIND_VOD: "vod", KIND_EPISODE: "series"}
    enabled = {KIND_VOD: bool(opts.vod_enabled), KIND_EPISODE: bool(opts.series_enabled)}
    for kind, name in sel_kind.items():
        g = getattr(sel, name)
        want[kind] = (set(_selected_ids(g)), (not g.items and not g.known) or bool(g.preselect_pending))
    verdict = {}  # (kind, group) -> bool

    def accept(kind, group):
        if kind not in seen or not enabled[kind]:
            return False
        seen[kind] += 1
        key = (kind, group)
        ok = verdict.get(key)
        if ok is None:
            cid = provider.m3u_category_id(group)
            if cid not in groups[kind]:
                groups[kind][cid] = group or provider.NO_CATEGORY_NAME
            try:
                adult = cleaner.is_adult(group, group)
                pl = cleaner.is_pl_category(group)
            except Exception:  # noqa: BLE001
                adult, pl = False, False
            ids, first = want[kind]
            ok = (cid in ids or (first and pl)) and (adult_sep or not adult)
            verdict[key] = ok
        if not ok:
            return False
        if taken[kind] >= limits[kind]:
            return False
        taken[kind] += 1
        return True

    _report(progress, "vod", text="Pobieranie filmów i seriali z listy M3U")
    data = provider.fetch_m3u(si, http, accept, cancel=cancel, progress=_stage_progress(progress, "vod"))
    for kind, label in ((KIND_VOD, "filmów"), (KIND_EPISODE, "odcinków")):
        if taken[kind] >= limits[kind]:
            _add_warning(res, "Lista M3U: wczytano tylko pierwsze %d %s (limit pamięci) – zawęź kategorie"
                         % (limits[kind], label))
    result = {}
    for kind in (KIND_VOD, KIND_EPISODE):
        if not enabled[kind]:
            continue
        if not seen[kind]:
            what = "filmów" if kind == KIND_VOD else "seriali"
            _add_warning(res, "Lista M3U nie zawiera %s – zachowano poprzednie bukiety" % what)
            result[kind] = None
            continue
        name = sel_kind[kind]
        pairs = list(groups[kind].items())
        _reconcile(ctx, name, pairs, None, int(time.time()))
        _remember_categories(ctx.req.source, name, pairs)
        ids = _selected_ids(getattr(sel, name))
        allowed = set(ids)
        items = [c for c in (data.get(kind) or []) if str(c.group_id) in allowed]
        if not allowed:
            ctx.report["notes"].append("%s: nie wybrano żadnej kategorii – bukiety zostaną usunięte."
                                       % ("Filmy" if kind == KIND_VOD else "Seriale"))
        if kind == KIND_VOD:
            order = dict((cid, i) for i, cid in enumerate(ids))
            items.sort(key=lambda c: (order.get(str(c.group_id), 0), c.order))
            result[kind] = _process_vod(items, opts, sel, ids, ctx.live_titles) if items else []
        else:
            _report(progress, "series", text="Porządkowanie seriali")
            failed = []  # type: List[str]
            o2 = opts if _accepts(cleaner.select_series, "selection") else \
                _with_categories(opts, "series_categories", ids)
            result[kind] = _build_series(_series_pairs(_m3u_series_pairs(items, o2, sel), res, failed), opts,
                                         res, ctx) if items else []
    data.clear()
    return result.get(KIND_VOD), result.get(KIND_EPISODE)


def _media_v11(ctx: "_Ctx", client, si, http, cancel, progress, res: BuildResult, plans: List[BouquetPlan],
               keep_kinds: set) -> None:
    opts = ctx.options
    if not (opts.vod_enabled or opts.series_enabled):
        return
    if client is not None:
        if opts.vod_enabled:
            try:
                plans.extend(_xtream_vod_v11(ctx, client, cancel, progress, res))
            except CancelledError:
                raise
            except Exception as e:
                keep_kinds.add("vod")
                _add_warning(res, "Filmy niedostępne, zachowano poprzednie bukiety filmów: " + _error_text(e))
        if opts.series_enabled:
            try:
                splans = _xtream_series_v11(ctx, client, cancel, progress, res)
                if res.stats["series_failed"] and not res.stats["series_ok"]:
                    keep_kinds.add("series")
                    splans = []
                    _add_warning(res, "Nie udało się pobrać żadnego serialu – zachowano poprzednie bukiety seriali")
                plans.extend(splans)
            except CancelledError:
                raise
            except Exception as e:
                keep_kinds.add("series")
                _add_warning(res, "Seriale niedostępne, zachowano poprzednie bukiety seriali: " + _error_text(e))
        return
    try:
        vplans, splans = _m3u_extras_v11(ctx, si, http, cancel, progress, res)
    except CancelledError:
        raise
    except Exception as e:
        if opts.vod_enabled:
            keep_kinds.add("vod")
        if opts.series_enabled:
            keep_kinds.add("series")
        _add_warning(res, "Filmy i seriale z listy M3U niedostępne, zachowano poprzednie bukiety: "
                     + _error_text(e))
        return
    if opts.vod_enabled:
        if vplans is None:
            keep_kinds.add("vod")
        else:
            plans.extend(vplans)
    if opts.series_enabled:
        if splans is None:
            keep_kinds.add("series")
        else:
            plans.extend(splans)


# ---------------------------------------------------------------- 1.1: channels_index.json

def _safe_value(value):
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        v = log.mask(value)
        return "" if "://" in v else v
    if isinstance(value, (list, tuple)):
        return [_safe_value(v) for v in value]
    return _safe_value(str(value))


def _safe_entry(entry: dict) -> dict:
    """Wpis indeksu bez URL-i i sekretow (T18): pola z adresami pomijane, napisy maskowane."""
    out = {}
    for k, v in entry.items():
        k = str(k)
        if k in _INDEX_DROP_KEYS:
            continue
        out[k] = _safe_value(v)
    return out


def _entry_channel(entry: dict, by_sid: dict, by_name: dict):
    sid = entry.get("sid")
    if sid is not None:
        try:
            ch = by_sid.get(int(sid))
        except (TypeError, ValueError):
            ch = None
        if ch is not None:
            return ch
    return by_name.get((str(entry.get("cat", "")), str(entry.get("raw", ""))))


def build_channels_index(ctx: "_Ctx") -> Optional[dict]:
    """channels_index.json (UX_SPEC 6.3) + dane do INFO (S3): ref uslugi, program TV (zrodlo, id,
    'manual'/'auto'/'none'), nazwa pliku logo. Bez URL-i i sekretow."""
    if ctx.index_entries is None:
        return None
    by_sid, by_name = {}, {}
    for ch in ctx.live_channels:
        if ch.ref is None:
            continue
        if ch.stream_id is not None:
            by_sid.setdefault(int(ch.stream_id), ch)
        by_name.setdefault((str(ch.group_id or ""), ch.name or ""), ch)
    mode = getattr(ctx.options, "picons_mode", "srp") or "srp"
    epg_done = ctx.epg_coverage is not None
    kept_counts = {}  # type: Dict[str, int]
    rows = []
    for e in ctx.index_entries:
        if not isinstance(e, dict):
            continue
        d = _safe_entry(e)
        if d.get("kept"):
            cat = str(d.get("cat", ""))
            kept_counts[cat] = kept_counts.get(cat, 0) + 1
            ch = _entry_channel(e, by_sid, by_name)
            if ch is not None:
                d["ref"] = ch.ref.base()
                if epg_done:
                    skey, xid, how = epg.epg_status(ch)
                    d["epg"] = how
                    d["epg_src"] = skey
                    d["epg_id"] = _safe_value(xid)
                try:
                    names = picons.picon_filenames(ch, mode)
                except Exception:  # noqa: BLE001
                    names = []
                d["picon"] = names[0] if names else ""
        rows.append(d)
    cats = OrderedDict()
    for cid, name in ctx.live_categories:
        row = {"name": _safe_value(name), "count": int(ctx.cat_counts.get(cid, 0)),
               "kept": int(kept_counts.get(cid, 0))}
        extra = ctx.cat_stats.get(cid) if isinstance(ctx.cat_stats, dict) else None
        if isinstance(extra, dict) and isinstance(extra.get("skipped"), dict):
            # powody odfiltrowania (INFO na bukiecie w S2): {"dup": 6, "foreign": 1, ...}
            row["skipped"] = dict((str(k), int(v)) for k, v in extra["skipped"].items()
                                  if isinstance(v, int) and not isinstance(v, bool))
        cats[cid] = row
    return {"version": CHANNELS_INDEX_VERSION, "built": int(time.time()), "categories": cats, "channels": rows}


def _save_channels_index(data: dict) -> None:
    from . import settings
    fn = getattr(settings, "save_channels_index", None)
    if callable(fn):
        fn(data)
        return
    compat.ensure_dir(compat.path(compat.DATA_DIR), 0o700)
    compat.atomic_write_text(compat.path(CHANNELS_INDEX_PATH),
                             json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n", 0o644)


def _finish_v11(ctx: "_Ctx", res: BuildResult, cancel=None, save_selection: bool = True) -> None:
    """Po zbudowaniu (takze w podgladzie): zapis selection.json, channels_index.json i listy
    kanalow programu TV. Bledy tylko jako ostrzezenia - nie blokuja zapisu bukietow.
    save_selection=False: selection.json zmieniono w trakcie aktualizacji - zostaje jak jest."""
    selmod = _selection_module()
    try:
        if save_selection:
            selmod.save(ctx.selection)
    except Exception as e:  # noqa: BLE001
        _add_warning(res, "Nie zapisano wyboru bukietów (selection.json): " + _error_text(e))
    try:
        data = build_channels_index(ctx)
        if data is not None:
            _save_channels_index(data)
    except Exception as e:  # noqa: BLE001
        _add_warning(res, "Nie zapisano listy kanałów (channels_index.json): " + _error_text(e))
    if ctx.epg_names:
        try:
            epg.save_candidates(ctx.epg_names)
        except Exception as e:  # noqa: BLE001
            logger.warning("Lista kanałów programu TV: %s", log.mask(str(e)))
    ctx.epg_names = {}
    if getattr(ctx.options, "failover_enabled", False):
        try:   # eksperymentalne: mapa kanalow zapasowego dostawcy (blad nie psuje aktualizacji)
            from . import experimental
            experimental.failover_refresh(ctx.options, cancel)
        except Exception as e:  # noqa: BLE001
            logger.warning("Źródło zapasowe: %s", log.mask(str(e)))


# ---------------------------------------------------------------- 1.1: dane dla ekranow list

_catalog_lock = threading.Lock()
_catalog = {"fp": "", "cats": {}, "live": None}     # tylko w pamieci, nigdy na dysku


def _fingerprint(source: SourceConfig) -> str:
    raw = "\x00".join((source.link or "", source.username or "", source.password or ""))
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()


def _remember_categories(source: Optional[SourceConfig], kind: str, pairs: List[Tuple[str, str]]) -> None:
    if source is None:
        return
    fp = _fingerprint(source)
    with _catalog_lock:
        if _catalog["fp"] != fp:
            _catalog.update(fp=fp, cats={}, live=None)
        _catalog["cats"][kind] = (time.time(), list(pairs))


def invalidate_catalog() -> None:
    """Np. po zmianie linku: nastepne fetch_categories / fetch_live_catalog pobiora od nowa."""
    with _catalog_lock:
        _catalog.update(fp="", cats={}, live=None)


def _light_channel(ch: Channel) -> Channel:
    """Kopia kanalu do pamieci podrecznej ekranow: bez adresu strumienia (sekrety) i logo."""
    c = copy.copy(ch)
    c.stream_url = ""
    c.logo_url = ""
    c.epg_ids = {}
    return c


def _current_source_and_options():
    from . import settings
    return settings.load_source(), settings.get_options()


def fetch_live_catalog(max_age_s: int = CATALOG_MAX_AGE_S, cancel=None):
    """(kategorie live [(id, nazwa)], kanaly) od dostawcy - dla ekranow S2/S3 przed aktualizacja.
    Blokujace (siec): wywolywac w watku (compat.run_in_thread). Wynik trzymany w pamieci max_age_s;
    kanaly bez adresow strumieni."""
    source, options = _current_source_and_options()
    fp = _fingerprint(source)
    with _catalog_lock:
        live = _catalog.get("live")
        if _catalog["fp"] == fp and live is not None and time.time() - live[0] <= max(0, int(max_age_s)):
            return list(live[1]), list(live[2])
    si, http = _open_source(source, options, cancel)
    if si.kind == "xtream":
        provider.XtreamClient(si, http).account_info()
    cats, chans = provider.fetch_live_catalog(si, http, cancel=cancel)
    pairs = [(str(c.category_id), c.name or "") for c in cats or []]
    light = [_light_channel(c) for c in chans or []]
    now = time.time()
    with _catalog_lock:
        if _catalog["fp"] != fp:
            _catalog.update(fp=fp, cats={}, live=None)
        _catalog["live"] = (now, pairs, light)
        _catalog["cats"]["live"] = (now, list(pairs))
    logger.info("Katalog live: %d kategorii, %d kanałów", len(pairs), len(light))
    return list(pairs), list(light)


def fetch_categories(kind: str, max_age_s: int = CATALOG_MAX_AGE_S, cancel=None) -> List[Tuple[str, str]]:
    """Kategorie dostawcy [(id, nazwa)] danego rodzaju ('live' | 'vod' | 'series') w kolejnosci
    dostawcy. Blokujace (siec) - wywolywac w watku. Pamiec podreczna max_age_s (domyslnie 1 h),
    uzupelniana tez przez kazda aktualizacje."""
    if kind not in ("live", "vod", "series"):
        raise SourceError("Nieznany rodzaj kategorii: %s" % kind)
    source, options = _current_source_and_options()
    fp = _fingerprint(source)
    with _catalog_lock:
        hit = _catalog["cats"].get(kind) if _catalog["fp"] == fp else None
        if hit is not None and time.time() - hit[0] <= max(0, int(max_age_s)):
            return list(hit[1])
    cats = _fetch_categories_job(source, options, kind, cancel)
    pairs = [(str(c.category_id), c.name or "") for c in cats]
    _remember_categories(source, kind, pairs)
    return pairs


# ---------------------------------------------------------------- 1.1: usuniecie wszystkiego

def remove_everything(options: Options, remove_picons: bool = False) -> dict:
    """'Usuń bukiety' (S1): bukiety PLMaker (z kopia przed usunieciem), pliki programu TV, wpisy
    w EPGImport i (na zyczenie) wlasne logo kanalow. Inne bukiety zostaja. Wykonywac przez
    Worker.run_exclusive (w watku, pod blokada aktualizacji). Zwraca podsumowanie (bez sekretow)."""
    out = {"ok": True, "backup_dir": "", "bouquets_removed": 0, "epg_removed": 0, "picons_removed": 0,
           "errors": []}
    res = bouquet.remove_all()
    if not res.ok:
        out["ok"] = False
        out["errors"].append(log.mask(res.error or "nie udało się usunąć bukietów"))
        return out
    out["backup_dir"] = res.backup_dir or ""
    out["bouquets_removed"] = len([p for p in res.files_removed if os.path.basename(p).startswith("userbouquet.")])
    try:
        out["epg_removed"] = len(epg.remove_files() or [])
    except Exception as e:  # noqa: BLE001
        out["errors"].append("Program TV: " + _error_text(e))
    try:
        epg.enable_in_epgimport([])
    except Exception as e:  # noqa: BLE001
        out["errors"].append("EPGImport: " + _error_text(e))
    if remove_picons:
        try:
            out["picons_removed"] = int(picons.remove_own(options) or 0)
        except Exception as e:  # noqa: BLE001
            out["errors"].append("Logo kanałów: " + _error_text(e))
    try:
        state = _load_json(STATE_PATH)
        state["files"] = []
        state.pop("epg_coverage", None)
        state["live_source_categories"] = []
        compat.ensure_dir(compat.path(compat.DATA_DIR), 0o700)
        compat.atomic_write_text(compat.path(STATE_PATH), json.dumps(state, indent=1, sort_keys=True) + "\n",
                                 0o600)
    except Exception as e:  # noqa: BLE001
        logger.warning("state.json po usunięciu: %s", log.mask(str(e)))
    logger.info("Usunięto bukiety PLMaker: %d, program TV: %d plików, logo: %d", out["bouquets_removed"],
                out["epg_removed"], out["picons_removed"])
    return out


# ---------------------------------------------------------------- pipeline

def _load_overrides() -> dict:
    return _load_json(OVERRIDES_PATH)


def _save_state(ctx: _Ctx, res: BuildResult) -> None:
    """state.json (0600): ostatnia proba/aktualizacja, statystyki, konto, nasze pliki. Bez sekretow."""
    try:
        state = _load_json(STATE_PATH)
        now = int(time.time())
        state["version"] = 1
        state["last_run"] = now
        state["last_mode"] = ctx.req.mode
        state["last_ok"] = bool(res.ok)
        state["last_error"] = log.mask(res.error or "")
        state["warnings"] = [log.mask(w) for w in res.warnings[:50]]
        if res.ok:
            state["last_update"] = now
            state["last_success"] = now
            state["changed"] = bool(res.changed)
            state["stats"] = dict((k, int(v)) for k, v in sorted(res.stats.items()))
            if "live_in" in res.stats:
                state["stats_provider"] = _provider_fp(ctx.req.source)
            if res.backup_dir:
                state["last_backup"] = res.backup_dir
            if ctx.epg_coverage is not None:
                state["epg_coverage"] = ctx.epg_coverage
            elif not getattr(ctx.options, "epg_enabled", True):
                state.pop("epg_coverage", None)
            if ctx.selection is not None and "live" not in ctx.keep_kinds:
                state["live_source_categories"] = list(ctx.live_source_categories)
        if ctx.source is not None:
            state["source_kind"] = ctx.source.kind
        acc = ctx.account
        if acc is not None:
            state["account"] = {"auth": bool(acc.auth), "status": acc.status or "", "exp_date": acc.exp_date,
                                "max_connections": acc.max_connections, "active_cons": acc.active_cons,
                                "is_trial": bool(getattr(acc, "is_trial", False)), "checked": now}
        etc = compat.path(compat.ETC_E2)
        try:
            state["files"] = sorted(f for f in os.listdir(etc)
                                    if f.startswith("userbouquet.plmaker_") and f.endswith(".tv"))
        except OSError:
            pass
        compat.ensure_dir(compat.path(compat.DATA_DIR), 0o700)
        compat.atomic_write_text(compat.path(STATE_PATH), json.dumps(state, indent=1, sort_keys=True) + "\n", 0o600)
    except Exception as e:
        logger.warning("Zapis state.json nieudany: %s", log.mask(str(e)))


def _fail(res: BuildResult, exc: BaseException) -> BuildResult:
    res.ok = False
    res.error = _error_text(exc)
    if isinstance(exc, CancelledError):
        logger.info("Aktualizacja przerwana przez uzytkownika")
    elif isinstance(exc, PLMakerError):
        logger.error("Aktualizacja nieudana: %s", res.error)
    else:
        logger.error("Aktualizacja nieudana: %s\n%s", res.error, log.mask(traceback.format_exc()))
    return res


def _build(req: UpdateRequest, progress, cancel, ctx: _Ctx, res: BuildResult):
    """Pobranie, czyszczenie i przygotowanie zapisu. Zwraca StagedBuild. Niczego nie zapisuje."""
    opts = req.options
    streamtest.cancel()                 # test strumieni z poprzedniej aktualizacji nie konkuruje z ta
    _check(cancel)
    _report(progress, "detect")
    src = req.source
    if not (src.link or "").strip():
        raise SourceError("Nie podano linku do listy IPTV – uzupełnij go w ustawieniach (Dostawca).")
    for s in (src.username, src.password):
        if s and len(s) >= 2:
            log.register_secret(s)
    si = provider.detect_source(src.link, src.username, src.password)
    ctx.source = si
    logger.info("Aktualizacja (%s): %s", req.mode, log.mask(si.masked()))
    http = provider.HttpClient(opts, cancel)
    progress = _TrackedProgress.wrap(progress)
    if progress is not None:
        try:
            http.on_bytes = progress.bytes_cb()
            http.on_items = progress.items_cb()
        except AttributeError:      # atrapa klienta w testach
            pass
    ctx.http = http
    _purge_cache(opts)

    client = None
    if si.kind == "xtream":
        _check(cancel)
        _report(progress, "account")
        client = provider.XtreamClient(si, http)
        ctx.account = client.account_info()

    if uses_selection():
        return _build_v11(req, progress, cancel, ctx, res, si, http, client)

    scope = _scope(req)
    if scope == SCOPE_ALL and not (getattr(opts, "live_enabled", True) or opts.vod_enabled or opts.series_enabled):
        raise SourceError("Wszystkie rodzaje pozycji (kanały, filmy, seriale) są wyłączone w ustawieniach.")

    # ---- live (blad = blad krytyczny)
    live = []  # type: List[Channel]
    keep_kinds = set()
    if scope == SCOPE_MEDIA:
        keep_kinds.add("live")
        ctx.live_kept_old = True
    if getattr(opts, "live_enabled", True) and scope != SCOPE_MEDIA:
        _check(cancel)
        _report(progress, "live")
        live = list(provider.fetch_live(si, http, cancel=cancel, progress=_stage_progress(progress, "live")) or [])
        if not live:
            raise ParseError("lista kanałów na żywo jest pusta – nic nie zmieniono")
        _check_shrink(req, live)
    if client is None and _is_xtream(si):
        client = provider.XtreamClient(si, http)        # M3U wskazujacy na panel Xtream

    _check(cancel)
    _report(progress, "clean")
    aliases = _setup_aliases(ctx)
    plans = []  # type: List[BouquetPlan]
    if live:
        cr = cleaner.process_live(live, opts, aliases, _load_overrides())
        for k, v in (cr.stats or {}).items():
            try:
                res.stats[k] = int(v)
            except (TypeError, ValueError):
                pass
        if not res.stats.get("live_in"):
            res.stats["live_in"] = len(live)
        live_plans = [p for p in cr.plans if p.entries]
        for p in live_plans:
            p.service_type = int(opts.service_type_live)
        if live_plans:
            plans.extend(live_plans)
        else:
            keep_kinds.add("live")
            ctx.live_kept_old = True
            _add_warning(res, "Po filtrach nie został żaden kanał na żywo – zachowano dotychczasowe bukiety kanałów")
        res.stats["live_kept"] = _count_entries(live_plans, "live") if live_plans else 0
        del cr
    del live

    # ---- VOD i seriale (blad = ostrzezenie, stare bukiety tego rodzaju zostaja)
    if scope == SCOPE_CHANNELS:
        keep_kinds.update(("vod", "series"))
    elif opts.vod_enabled or opts.series_enabled:
        if client is not None:
            if opts.vod_enabled:
                try:
                    vplans = _xtream_vod(client, opts, cancel, progress, res)
                    plans.extend(vplans)
                except CancelledError:
                    raise
                except Exception as e:
                    keep_kinds.add("vod")
                    _add_warning(res, "Filmy (VOD) niedostępne, zachowano poprzednie bukiety filmów: " + _error_text(e))
            if opts.series_enabled:
                try:
                    splans = _xtream_series(client, opts, cancel, progress, res)
                    if res.stats["series_failed"] and not res.stats["series_ok"]:
                        keep_kinds.add("series")
                        splans = []
                        _add_warning(res, "Nie udało się pobrać żadnego serialu – zachowano poprzednie bukiety seriali")
                    plans.extend(splans)
                except CancelledError:
                    raise
                except Exception as e:
                    keep_kinds.add("series")
                    _add_warning(res, "Seriale niedostępne, zachowano poprzednie bukiety seriali: " + _error_text(e))
        else:
            try:
                vplans, splans = _m3u_extras(si, http, opts, cancel, progress, res)
                if vplans is None:
                    if opts.vod_enabled:
                        keep_kinds.add("vod")
                else:
                    plans.extend(vplans)
                if splans is None:
                    if opts.series_enabled:
                        keep_kinds.add("series")
                else:
                    plans.extend(splans)
            except CancelledError:
                raise
            except Exception as e:
                if opts.vod_enabled:
                    keep_kinds.add("vod")
                if opts.series_enabled:
                    keep_kinds.add("series")
                _add_warning(res, "Filmy i seriale z listy M3U niedostępne, zachowano poprzednie bukiety: "
                             + _error_text(e))
    return _finish_build(req, progress, cancel, ctx, res, si, http, plans, keep_kinds)


def _build_v11(req: UpdateRequest, progress, cancel, ctx: _Ctx, res: BuildResult, si, http, client):
    """Budowanie 1.1: kategorie dostawcy + selection.json (UX_SPEC 5, 6)."""
    selmod = _selection_module()
    ctx.selection = selmod.load()
    ctx.selection_raw = _selection_raw(selmod)   # po load: uszkodzony plik jest juz przemianowany na .bad
    ctx.overrides = _load_overrides()
    plans = []  # type: List[BouquetPlan]
    keep_kinds = set()
    scope = _scope(req)
    if scope == SCOPE_MEDIA:                 # 2.0: kanaly na zywo zostaja jak sa
        keep_kinds.add("live")
        ctx.live_kept_old = True
    else:
        _live_v11(ctx, si, http, cancel, progress, res, plans, keep_kinds)
    if client is None and _is_xtream(si):
        client = provider.XtreamClient(si, http)        # M3U wskazujacy na panel Xtream
    if scope == SCOPE_CHANNELS:              # 2.0: filmy i seriale ma "Aktualizuj filmy i seriale"
        keep_kinds.update(("vod", "series"))
    else:
        _media_v11(ctx, client, si, http, cancel, progress, res, plans, keep_kinds)
    return _finish_build(req, progress, cancel, ctx, res, si, http, plans, keep_kinds)


def _scope(req) -> str:
    s = getattr(req, "scope", SCOPE_ALL)
    return s if s in (SCOPE_ALL, SCOPE_CHANNELS, SCOPE_MEDIA) else SCOPE_ALL


def _given_order(ctx: _Ctx) -> bool:
    """Kolejnosc bukietow w bouquets.tv z wyboru PLMaker. W ukladzie tematycznym bez wlasnej kolejnosci
    zostaje kolejnosc ustawiona w Enigmie (jak w 1.0)."""
    sel = ctx.selection
    if sel is None:
        return False
    if _layout(ctx.options) == "provider":
        return True
    if getattr(sel.thematic, "custom_order", False):
        return True
    return bool(getattr(sel.thematic, "reorder_pending", False)) and _scope(ctx.req) != SCOPE_MEDIA


def _clear_reorder(ctx: _Ctx) -> None:
    """Po zapisie bukietow w nowej kolejnosci tematow - jednorazowy znacznik nie jest juz potrzebny."""
    sel = ctx.selection
    if sel is None or not getattr(getattr(sel, "thematic", None), "reorder_pending", False):
        return
    if _layout(ctx.options) != "thematic" or _scope(ctx.req) == SCOPE_MEDIA:
        return
    fn = getattr(_selection_module(), "clear_thematic_reorder", None)
    if callable(fn) and not getattr(ctx, "selection_changed", False):   # nowy wybor z ekranu moze znow prosic o kolejnosc
        fn()
    sel.thematic.reorder_pending = False


def _map_epg(ctx: _Ctx, cancel, progress, res: BuildResult, si, http) -> None:
    opts = ctx.options
    _check(cancel)
    _report(progress, "epg_index")
    indexes = {}  # type: Dict[str, Dict[str, str]]
    cache = None
    try:
        cache = _cache(opts)
    except Exception as e:
        _add_warning(res, "Program TV: brak katalogu pamięci podręcznej: " + _error_text(e))
    with_names = ctx.selection is not None and _accepts(epg.build_xmltv_index, "names")
    for es in epg.EPG_SOURCES:
        if not _epg_source_enabled(es.key, opts):
            continue
        _check(cancel)
        _report(progress, "epg_index", text="Program TV (EPG): " + es.description)
        try:
            if with_names:
                names = []  # type: list
                indexes[es.key] = epg.build_xmltv_index(es.url, http, cache, cancel=cancel, names=names)
                ctx.epg_names[es.key] = names
            else:
                indexes[es.key] = epg.build_xmltv_index(es.url, http, cache, cancel=cancel)
        except CancelledError:
            raise
        except Exception as e:
            indexes[es.key] = {}       # dopasowanie po aliasach dziala tez bez indeksu
            _add_warning(res, "Program TV: źródło „%s” niedostępne (tylko dopasowanie po aliasach): %s"
                         % (es.description, _error_text(e)))
    if opts.epg_provider and si.kind == "xtream":
        indexes["provider"] = {}
    _report(progress, "epg_index", text="Dopasowanie programu TV do kanałów")
    try:
        if ctx.selection is not None and _accepts(epg.map_channels, "manual"):
            overrides = ctx.overrides if ctx.overrides else _load_overrides()
            epg.map_channels(ctx.live_channels, ctx.aliases, opts, indexes, manual=epg.manual_ids(overrides))
        else:
            epg.map_channels(ctx.live_channels, ctx.aliases, opts, indexes)
    except CancelledError:
        raise
    except Exception as e:
        _add_warning(res, "Program TV: błąd dopasowania kanałów: " + _error_text(e))
    uniq = _unique_refs(ctx.live_channels)
    res.stats["epg_mapped"] = sum(1 for c in uniq if c.epg_ids)
    res.stats["epg_checked"] = len(uniq)   # dla podgladu: EPG bylo dopasowywane
    cov = getattr(epg, "coverage", None)
    if callable(cov):
        try:
            ctx.epg_coverage = cov(ctx.live_channels)
        except Exception as e:  # noqa: BLE001
            logger.debug("Pokrycie programu TV: %s", log.mask(str(e)))


def _finish_build(req: UpdateRequest, progress, cancel, ctx: _Ctx, res: BuildResult, si, http,
                  plans: List[BouquetPlan], keep_kinds: set):
    opts = req.options
    for p in plans:
        if p.kind == "vod":
            p.service_type = int(opts.service_type_vod)
        elif p.kind == "series":
            p.service_type = int(opts.service_type_series)
    res.stats["vod_kept"] = _count_entries(plans, "vod")
    res.stats["episodes_kept"] = _count_entries(plans, "series")
    # 2.0 (§17.4): odtwarzacz wybrany dla pojedynczego bukietu
    if ctx.selection is not None:
        bouquet.apply_players(plans, getattr(ctx.selection, "players", None))

    # ---- referencje
    _check(cancel)
    _report(progress, "refs")
    for w in bouquet.assign_refs(plans, si.host or "", opts) or []:
        _add_warning(res, w)
    ctx.live_channels = [c for c in _plan_channels(plans, "live") if c.ref is not None]
    ctx.keep_kinds = keep_kinds

    # ---- EPG: indeksy i mapowanie (blad = ostrzezenie)
    if opts.epg_enabled and ctx.live_channels:
        _map_epg(ctx, cancel, progress, res, si, http)

    # ---- 1.1: wybor, indeks kanalow, lista programow TV (takze w podgladzie)
    if ctx.selection is not None and _selection_stale(ctx):
        pass
    elif ctx.selection is not None and _selection_changed(ctx, res):
        if _scope(req) != SCOPE_MEDIA:       # indeks kanalow i lista programu TV - tak, selection.json - nie
            _report(progress, "stage", text="Zapis listy kanałów")
            _finish_v11(ctx, res, cancel, save_selection=False)
    elif ctx.selection is not None and _scope(req) == SCOPE_MEDIA:
        try:                                 # 2.0: tylko wybor kategorii filmow/seriali - indeks kanalow zostaje
            _selection_module().save(ctx.selection)
        except Exception as e:  # noqa: BLE001
            _add_warning(res, "Nie zapisano wyboru bukietów (selection.json): " + _error_text(e))
    elif ctx.selection is not None:
        _report(progress, "stage", text="Zapis wyboru i listy kanałów")
        _finish_v11(ctx, res, cancel)

    # ---- przygotowanie zapisu (nic nie zapisuje)
    _check(cancel)
    _report(progress, "stage")
    if ctx.selection is not None and _accepts(bouquet.stage, "given_order"):
        staged = bouquet.stage(plans, opts, keep_kinds=tuple(sorted(keep_kinds)), given_order=_given_order(ctx))
    else:
        staged = bouquet.stage(plans, opts, keep_kinds=tuple(sorted(keep_kinds)))
    res.plans = plans
    res.preview = bouquet.preview(staged)
    res.changed = bool(staged.changed)
    try:
        res.report = ctx.report            # szczegoly podgladu 1.1 (preview_details)
    except AttributeError:
        pass
    return staged


def _epg_would_change(ctx: _Ctx, opts: Options) -> bool:
    fn = getattr(epg, "pending_changes", None)
    if not callable(fn):
        return False
    try:
        return bool(fn(ctx.live_channels, opts, ctx.source))
    except Exception:  # noqa: BLE001
        return False


def _epg_refs() -> set:
    fn = getattr(epg, "mapped_refs", None)
    if not callable(fn):
        return set()
    try:
        return set(fn())
    except Exception:  # noqa: BLE001
        return set()


def _apply(ctx: _Ctx, staged, progress, cancel, res: BuildResult) -> BuildResult:
    """Zapis bukietow, EPG i piconow. Po commit przerwanie nie cofa juz zapisu bukietow."""
    opts = ctx.options
    _check(cancel)
    _report(progress, "commit")
    cres = bouquet.commit(staged, opts)
    if cres is not None:
        if not cres.ok:
            raise BuildError(cres.error or "zapis bukietów nieudany")
        _clear_reorder(ctx)
        res.files_written.extend(cres.files_written or [])
        res.files_removed.extend(cres.files_removed or [])
        res.backup_dir = cres.backup_dir or res.backup_dir
        for w in cres.warnings or []:
            _add_warning(res, w)
        res.changed = bool(cres.changed) or bool(staged.changed)
    else:
        res.changed = bool(staged.changed)
        _clear_reorder(ctx)

    if _scope(ctx.req) == SCOPE_MEDIA:      # 2.0: filmy i seriale nie ruszaja programu TV ani logo kanalow
        res.ok = True
        res.error = ""
        _report(progress, "done", text="Gotowe" if res.changed else "Gotowe – bez zmian")
        logger.info("Bukiety filmow i seriali zapisane: zmiany=%s", res.changed)
        return res

    # ---- EPG (blad = ostrzezenie)
    _report(progress, "epg")
    try:
        if opts.epg_enabled and ctx.live_channels:
            if not res.backup_dir and _epg_would_change(ctx, opts):
                try:                        # bukiety bez zmian, ale EPG sie zmieni - tez chcemy kopie
                    res.backup_dir = bouquet.backup_now()
                    bouquet.rotate_backups(int(opts.backups_keep))
                except Exception as e:  # noqa: BLE001
                    _add_warning(res, "Nie udało się utworzyć kopii przed zapisem programu TV: " + _error_text(e))
            old_refs = _epg_refs()
            written = epg.write_files(ctx.live_channels, opts, ctx.source) or []
            if written:                     # nowe kanaly w channels.xml - import takze przy "codziennie"
                res.stats["epg_new_refs"] = len(_epg_refs() - old_refs)
            res.files_written.extend(written)
            res.changed = res.changed or bool(written)
            if opts.epg_autoselect:
                epg.enable_in_epgimport(_epg_descriptions(opts, ctx.source))
        elif not opts.epg_enabled or not getattr(opts, "live_enabled", True) \
                or (ctx.selection is not None and not ctx.live_channels and "live" not in ctx.keep_kinds):
            removed = epg.remove_files() or []
            res.files_removed.extend(removed)
            res.changed = res.changed or bool(removed)
            epg.enable_in_epgimport([])
    except Exception as e:
        _add_warning(res, "Program TV: nie udało się zapisać ustawień: " + _error_text(e))

    # ---- picony (blad = ostrzezenie)
    if opts.picons_enabled and ctx.live_channels:
        _report(progress, "picons")
        try:
            # §17.8: kanal z logo innego kanalu ma jego identyfikatory - nie pobieramy dla niego logo
            own = [c for c in ctx.live_channels if not getattr(c, "ref_from", "")]
            tasks = picons.plan(own, ctx.aliases, opts)
            if tasks:
                counts = picons.download(tasks, opts, ctx.http, cancel=cancel,
                                         progress=_stage_progress(progress, "picons"))
                res.stats["picons_new"] = int(counts.get("new", 0)) + int(counts.get("copied", 0))
                if counts.get("failed"):
                    logger.info("Picony nieudane: %d", counts["failed"])
            prune = getattr(picons, "prune_own", None)
            if callable(prune) and not ctx.live_kept_old and "live" not in ctx.keep_kinds:
                keep = set()
                for ch in ctx.live_channels:
                    keep.update(picons.picon_filenames(ch, opts.picons_mode or "srp"))
                prune(keep, opts)
        except CancelledError:
            _add_warning(res, "Przerwano pobieranie logo kanałów (bukiety zostały zapisane)")
        except Exception as e:
            _add_warning(res, "Logo kanałów (picony): " + _error_text(e))
    res.ok = True
    res.error = ""
    _report(progress, "done", text="Gotowe" if res.changed else "Gotowe – bez zmian")
    logger.info("Aktualizacja zakonczona: zmiany=%s, statystyki=%s", res.changed,
                ", ".join("%s=%d" % (k, v) for k, v in sorted(res.stats.items())))
    return res


def _run(req: UpdateRequest, progress, cancel):
    """Zwraca (BuildResult, StagedBuild|None, _Ctx)."""
    res = BuildResult(ok=False)
    res.stats = _empty_stats()
    ctx = _Ctx(req)
    staged = None
    try:
        staged = _build(req, progress, cancel, ctx, res)
        if not req.apply:
            res.ok = True
            _report(progress, "done", text="Podgląd gotowy")
            return res, staged, ctx
        _apply(ctx, staged, progress, cancel, res)
    except BaseException as e:  # noqa - KeyboardInterrupt/SystemExit przepuszczamy nizej
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
        _fail(res, e)
        staged = None
    if req.apply and _scope(req) != SCOPE_MEDIA:     # stan bukietow filmow zapisuje run_media
        _save_state(ctx, res)
        _maybe_stream_test(ctx, res)
    return res, staged, ctx


# ---------------------------------------------------------------- 2.0: "Aktualizuj filmy i seriale"

MEDIA_LIB_KEYS = ("lib_vod_categories", "lib_vod_items", "lib_series_categories", "lib_series_items")


def media_bouquets_wanted(options) -> bool:
    """Bukiety filmow/seriali trybu zgodnosci: wlaczone - odswiezamy; wylaczone, ale stare pliki zostaly
    (np. po zmianie ustawienia) - jedno przejscie je usuwa. Inaczej bukietow w ogole nie ruszamy."""
    if getattr(options, "vod_enabled", False) or getattr(options, "series_enabled", False):
        return True
    try:
        names = bouquet._list_our_files()
        return any(n.endswith(".tv") and bouquet._file_kind(n) in ("vod", "series") for n in names)
    except Exception:  # noqa: BLE001
        return False


def _save_media_state(res: BuildResult, bouquets: bool) -> None:
    try:
        state = _load_json(STATE_PATH)
        now = int(time.time())
        rec = dict(state.get(MEDIA_STATE_KEY) or {})
        rec.update({"last_run": now, "ok": bool(res.ok), "error": log.mask(res.error or ""),
                    "bouquets": bool(bouquets),
                    "stats": dict((k, int(res.stats.get(k, 0) or 0))
                                  for k in MEDIA_LIB_KEYS + ("vod_kept", "episodes_kept"))})
        if res.ok:
            rec["last_success"] = now
        state[MEDIA_STATE_KEY] = rec
        compat.ensure_dir(compat.path(compat.DATA_DIR), 0o700)
        compat.atomic_write_text(compat.path(STATE_PATH), json.dumps(state, indent=1, sort_keys=True) + "\n", 0o600)
    except Exception as e:  # noqa: BLE001
        logger.warning("Zapis stanu filmow i seriali nieudany: %s", log.mask(str(e)))


def run_media(req: UpdateRequest, progress, cancel) -> BuildResult:
    """CZYSTA funkcja watku: (1) biblioteka PLMaker Player - kategorie i wszystkie pozycje filmow i seriali,
    (2) tylko gdy wlaczony tryb zgodnosci - bukiety filmow i seriali (scope "media": kanaly, program TV
    i logo zostaja nietkniete). Wynik zapisany w state.json pod MEDIA_STATE_KEY."""
    res = BuildResult(ok=False)
    res.stats = _empty_stats()
    for k in MEDIA_LIB_KEYS:
        res.stats[k] = 0
    errors = []
    library = False
    try:
        from . import player
        si = player._source_info(req.source)
        if si is not None and player.is_available(si):
            client = player.PlayerClient(si, options=req.options)

            def prog(kind, done, total, text):
                _report(progress, "vod" if kind == "vod" else "series", done, total, text)

            lib = client.refresh_library(progress=prog, cancel=cancel)
            for kind in ("vod", "series"):
                res.stats["lib_%s_categories" % kind] = int((lib.get(kind) or {}).get("categories") or 0)
                res.stats["lib_%s_items" % kind] = int((lib.get(kind) or {}).get("items") or 0)
            library = True
    except CancelledError as e:
        _fail(res, e)
        _save_media_state(res, False)
        return res
    except Exception as e:  # noqa: BLE001
        errors.append("Lista filmów i seriali: " + _error_text(e))
        logger.warning("Biblioteka filmow i seriali: %s", log.mask(str(e)))
    bouquets = media_bouquets_wanted(req.options)
    if bouquets:
        sub = UpdateRequest(mode=req.mode, options=req.options, source=req.source, apply=True, scope=SCOPE_MEDIA)
        bres, _staged, _ctx = _run(sub, progress, cancel)
        for k in ("vod_kept", "episodes_kept", "series_ok", "series_failed"):
            res.stats[k] = int((bres.stats or {}).get(k, 0) or 0)
        res.changed = bool(bres.changed)
        res.warnings.extend(bres.warnings or [])
        res.files_written.extend(bres.files_written or [])
        res.files_removed.extend(bres.files_removed or [])
        res.backup_dir = bres.backup_dir or res.backup_dir
        if not bres.ok:
            errors.append("Bukiety filmów i seriali: " + (bres.error or "błąd"))
    idle = False
    if not library and not bouquets:
        if req.mode == "auto" and not errors:
            # zrodlo bez Playera (M3U) i bukiety wylaczone: nie ma czego odswiezac - to nie blad
            # (inaczej ponowienie co godzine i popup "nieudane")
            idle = True
            logger.info("Filmy i seriale: brak filmow do odswiezenia (zrodlo bez Playera, bukiety wylaczone)")
        else:
            errors.append("Filmy i seriale są dostępne dla panelu Xtream (PLMaker Player) albo w trybie "
                          "zgodności (Ustawienia → Filmy i seriale).")
    res.stats[MEDIA_IDLE_KEY] = int(idle)
    res.ok = not errors or (library and not bouquets)
    if errors:
        res.error = "; ".join(errors)
        if res.ok:
            for e in errors:
                _add_warning(res, e)
            res.error = ""
    _report(progress, "done", text="Gotowe" if res.ok else "Nieudane")
    logger.info("Filmy i seriale: ok=%s, biblioteka=%s, bukiety=%s, statystyki=%s", res.ok, library, bouquets,
                ", ".join("%s=%d" % (k, res.stats.get(k, 0)) for k in MEDIA_LIB_KEYS + ("vod_kept", "episodes_kept")))
    _save_media_state(res, bouquets)
    return res


def media_summary_text(res: BuildResult) -> str:
    """Podsumowanie 'Aktualizuj filmy i seriale' po polsku (okno po recznym, popup po automatycznym)."""
    if not res.ok:
        return "PLMaker: odświeżanie filmów i seriali nieudane – %s" % log.mask(res.error or "nieznany błąd")
    s = res.stats or {}
    lines = ["PLMaker: filmy i seriale odświeżone."]
    if s.get("lib_vod_categories") or s.get("lib_series_categories"):
        lines.append("PLMaker Player: filmy %d (%d %s), seriale %d (%d %s)." % (
            s.get("lib_vod_items", 0), s.get("lib_vod_categories", 0),
            _plural(s.get("lib_vod_categories", 0), "kategoria", "kategorie", "kategorii"),
            s.get("lib_series_items", 0), s.get("lib_series_categories", 0),
            _plural(s.get("lib_series_categories", 0), "kategoria", "kategorie", "kategorii")))
    if s.get("vod_kept") or s.get("episodes_kept"):
        lines.append("Bukiety (tryb zgodności): filmy %d, odcinki %d." % (s.get("vod_kept", 0),
                                                                          s.get("episodes_kept", 0)))
    if res.warnings:
        lines.append("Ostrzeżenia: %d" % len(res.warnings))
    return "\n".join(lines)


def run_pipeline(req: UpdateRequest, progress: Callable[[Progress], None], cancel: "threading.Event") -> tuple:
    """CZYSTA funkcja wykonywana w watku: zwraca (BuildResult, Optional[StagedBuild])."""
    res, staged, _ctx = _run(req, progress, cancel)
    return res, staged


def _entry_name(ch: Channel) -> str:
    return log.mask(ch.clean_name or ch.name or "?")


def preview_details(res: Optional[BuildResult], max_names: int = 8, max_no_epg: int = 15) -> dict:
    """Szczegoly do ekranu podgladu (czysta funkcja, bez URL-i):
    bouquets: [(tytul, rodzaj, liczba, [pierwsze nazwy])], other: [wszystkie nazwy z bukietu "Inne"],
    epg_checked: czy EPG bylo dopasowywane, no_epg_count / no_epg: kanaly TV bez EPG (pierwsze nazwy)."""
    out = {"bouquets": [], "other": [], "other_title": "", "epg_checked": False,
           "no_epg_count": 0, "no_epg": [], "no_epg_expected": 0, "report": _empty_report()}
    if res is None:
        return out
    rep_ = getattr(res, "report", None)
    if isinstance(rep_, dict):
        out["report"] = rep_
    plans = list(getattr(res, "plans", None) or [])
    for p in plans:
        chans = [e for e in (p.entries or []) if isinstance(e, Channel)]
        out["bouquets"].append((p.title, p.kind, len(chans), [_entry_name(c) for c in chans[:max_names]]))
        if p.kind == KIND_LIVE and p.key == "inne":
            out["other_title"] = p.title
            out["other"] = [_entry_name(c) for c in chans]
    stats = getattr(res, "stats", None) or {}
    if stats.get("epg_checked"):
        out["epg_checked"] = True
        missing = [c for c in _unique_refs(_plan_channels(plans, KIND_LIVE))
                   if c.ref is not None and not c.epg_ids and not c.is_radio
                   and not getattr(c, "ref_from", "")]   # §17.8: program dawcy
        expected = [c for c in missing if epg.no_epg_by_design(c)]   # 24/7, VOD, wydarzenia - osobno
        missing = [c for c in missing if not epg.no_epg_by_design(c)]
        out["no_epg_expected"] = len(expected)
        out["no_epg_count"] = len(missing)
        out["no_epg"] = [_entry_name(c) for c in missing[:max_no_epg]]
    return out


def _apply_pending(pending, progress, cancel) -> BuildResult:
    req, staged, ctx, prev = pending
    res = BuildResult(ok=False, plans=prev.plans, stats=dict(prev.stats), warnings=list(prev.warnings),
                      preview=prev.preview, changed=prev.changed,
                      excluded_reasons=dict(getattr(prev, "excluded_reasons", None) or {}))
    if getattr(prev, "report", None) is not None:
        res.report = prev.report
    try:
        _apply(ctx, staged, progress, cancel, res)
    except BaseException as e:
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
        _fail(res, e)
    _save_state(ctx, res)
    _maybe_stream_test(ctx, res)
    return res


# ---------------------------------------------------------------- test strumieni (UX_SPEC §14.6)

def _set_stream_scores(opts) -> None:
    """Wyniki testu strumieni dla cleanera - tylko przy "Wersje kanalu: wg testu"."""
    fn = getattr(cleaner, "set_stream_scores", None)
    if not callable(fn):
        return
    if getattr(opts, "quality_pref", "") == "auto_test":
        fn(streamtest.scores(_load_json(STATE_PATH)))
    else:
        fn({})


def _write_state(state: dict) -> None:
    compat.ensure_dir(compat.path(compat.DATA_DIR), 0o700)
    compat.atomic_write_text(compat.path(STATE_PATH), json.dumps(state, indent=1, sort_keys=True) + "\n", 0o600)


def _maybe_stream_test(ctx: _Ctx, res: BuildResult) -> bool:
    """Po udanej aktualizacji: test strumieni w tle (opcja "Test strumieni"), najwyzej stream_test_max grup,
    przez dlawik zapytan panelu. Nic nie blokuje - wynik zadziala przy nastepnej aktualizacji."""
    opts = ctx.options
    if not res.ok or not getattr(opts, "stream_test", False) or ctx.http is None:
        return False
    try:
        groups = streamtest.variant_groups(ctx.all_live, ctx.index_entries)
        groups = streamtest.pick_groups(groups, _load_json(STATE_PATH), int(getattr(opts, "stream_test_max", 30)))
        if not groups:
            return False
        http = provider.HttpClient(opts, None)          # bez ponowien: test ma byc krotki
        http.retries = 0
        throttle = lambda fn: provider._panel_call(fn, None)  # noqa: E731 - odstep miedzy zapytaniami
        return streamtest.start_background(groups, http, lambda: _load_json(STATE_PATH), _write_state, throttle,
                                           sync=bool(compat.SYNC_THREADS))
    except Exception as e:  # noqa: BLE001
        logger.warning("Test strumieni: %s", log.mask(str(e)))
        return False


# ---------------------------------------------------------------- most do GUI

def _touches_bouquets(res: BuildResult) -> bool:
    for p in list(res.files_written) + list(res.files_removed):
        b = os.path.basename(str(p))
        if b == "bouquets.tv" or b.startswith("userbouquet."):
            return True
    return False


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n == 1:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def new_categories_text(res: Optional[BuildResult], mode: str = "notify") -> str:
    """Komunikat o nowych kategoriach od dostawcy (UX_SPEC 5.5) albo ''."""
    rep_ = getattr(res, "report", None) if res is not None else None
    if not isinstance(rep_, dict):
        return ""
    new = rep_.get("new") or {}
    live_n = len(new.get("live") or [])
    media_n = len(new.get("vod") or []) + len(new.get("series") or [])
    lines = []
    if live_n:
        what = "%d %s" % (live_n, _plural(live_n, "nową kategorię", "nowe kategorie", "nowych kategorii"))
        if mode == "add":
            lines.append("Dostawca dodał %s kanałów – dodano je do bukietów." % what)
        else:
            lines.append("Dostawca dodał %s kanałów. Włącz %s w „Bukiety kanałów”."
                         % (what, "ją" if live_n == 1 else "je"))
    if media_n:
        what = "%d %s" % (media_n, _plural(media_n, "nową kategorię", "nowe kategorie", "nowych kategorii"))
        lines.append("Dostawca dodał %s filmów lub seriali. Włącz %s w „Filmy i seriale”."
                     % (what, "ją" if media_n == 1 else "je"))
    return "\n".join(lines)


def summary_text(res: BuildResult) -> str:
    """Krotkie podsumowanie po polsku (popup po auto-aktualizacji, status w UI)."""
    if not res.ok:
        return "PLMaker: aktualizacja nieudana – %s" % log.mask(res.error or "nieznany błąd")
    s = res.stats or {}
    parts = ["kanały %d" % s.get("live_kept", 0)]
    if s.get("vod_kept"):
        parts.append("filmy %d" % s.get("vod_kept", 0))
    if s.get("episodes_kept"):
        parts.append("odcinki %d" % s.get("episodes_kept", 0))
    head = "PLMaker: zaktualizowano" if res.changed else "PLMaker: bez zmian"
    text = "%s (%s)" % (head, ", ".join(parts))
    if res.warnings:
        text += "\nOstrzeżenia: %d" % len(res.warnings)
    return text


def _epg_after_update(options: Options) -> bool:
    from . import scheduler
    return scheduler.epg_schedule(options) == "after_update"


def _epg_import_after_update(options: Options, res: BuildResult) -> bool:
    """Import EPG po aktualizacji kanalow: "po aktualizacji" zawsze; "codziennie" i "wg EPGImport" tylko, gdy
    do channels.xml doszly kanaly, ktorych tam nie bylo (inaczej bez programu do nastepnego terminu)."""
    if _epg_after_update(options):
        return True
    try:
        new = int((res.stats or {}).get("epg_new_refs") or 0)
    except (TypeError, ValueError):
        new = 0
    if new:
        logger.info("EPG: %d nowych kanalow w plikach EPGImport - import mimo harmonogramu", new)
    return new > 0


class GuiBridge(object):
    """Kolejka wypelniana z watku roboczego; timer (200 ms) oproznia ja w watku GUI.
    Bez Enigmy (PC/testy) zdarzenia sa dostarczane od razu."""

    def __init__(self, mode: str, options: Options, apply: bool,
                 on_progress: Optional[Callable[[Progress], None]],
                 on_done: Optional[Callable[[BuildResult], None]], use_timer: Optional[bool] = None,
                 scope: str = SCOPE_ALL):
        self.mode = mode
        self.scope = scope
        self.options = options
        self.apply = apply
        self._on_progress = on_progress
        self._on_done = on_done
        self._queue = queue.Queue()
        self._finished = False
        if use_timer is None:
            use_timer = bool(compat.IS_ENIGMA) and not bool(compat.SYNC_THREADS)
        self._timer = None
        if use_timer:
            self._timer = compat.new_timer(self.drain)
            self._timer.start(BRIDGE_INTERVAL_MS, False)

    # --- watek roboczy
    def progress(self, p: Progress) -> None:
        self._post(("progress", p))

    def done(self, res: BuildResult) -> None:
        self._post(("done", res))

    def _post(self, item) -> None:
        if self._timer is not None:
            self._queue.put(item)
        else:
            self._deliver(item)

    # --- watek GUI
    def drain(self) -> None:
        last_progress = None
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item[0] == "progress":
                last_progress = item       # w GUI liczy sie tylko najnowszy postep
                continue
            if last_progress is not None:
                self._deliver(last_progress)
                last_progress = None
            self._deliver(item)
        if last_progress is not None:
            self._deliver(last_progress)

    def _deliver(self, item) -> None:
        kind, payload = item
        if kind == "progress":
            if self._on_progress is not None and not self._finished:
                try:
                    self._on_progress(payload)
                except Exception as e:
                    logger.debug("on_progress: %s", log.mask(str(e)))
            return
        if self._finished:
            return
        self._finished = True
        if self._timer is not None:
            try:
                self._timer.stop()
            except Exception:
                pass
        self._finish(payload)

    def _finish(self, res: BuildResult) -> None:
        if self.apply and res.ok:
            if _touches_bouquets(res):
                if self._on_progress is not None:
                    try:
                        self._on_progress(Progress("reload", 0, 0, STAGE_TEXT["reload"]))
                    except Exception:
                        pass
                try:
                    bouquet.reload_enigma()
                except Exception as e:
                    _add_warning(res, "Nie udało się przeładować listy kanałów: " + _error_text(e))
                if getattr(self.options, "parental_enabled", False):
                    try:   # eksperymentalne: nowe bukiety -> lista blokad rodzicielskich Enigmy
                        from . import experimental
                        experimental.after_bouquets_reloaded(self.options)
                    except Exception as e:  # noqa: BLE001
                        logger.warning("Blokada rodzicielska: %s", log.mask(str(e)))
            if self.scope != SCOPE_MEDIA and self.options.epg_enabled and _epg_import_after_update(self.options, res):
                try:
                    has = getattr(epg, "has_enabled_sources", None)
                    if callable(has) and not has():
                        # bez zaznaczonych zrodel EPGImport pokazalby tylko "No source file found !"
                        logger.info("EPG: brak zaznaczonych zrodel PLMaker w EPGImport - import pominiety")
                    elif epg.trigger_import():
                        from . import scheduler
                        scheduler.note_epg_import()
                except Exception as e:
                    logger.warning("Start importu EPG nieudany: %s", log.mask(str(e)))
        idle = self.scope == SCOPE_MEDIA and res.ok and bool((res.stats or {}).get(MEDIA_IDLE_KEY))
        if self.mode == "auto" and self.options.auto_notify and not idle:
            try:
                text = media_summary_text(res) if self.scope == SCOPE_MEDIA else summary_text(res)
                extra = new_categories_text(res, getattr(self.options, "new_categories", "notify")) \
                    if res.ok and self.scope != SCOPE_MEDIA else ""
                if extra:
                    text += "\n" + extra
                compat.add_popup(text, "info" if res.ok else "error", 10)
            except Exception as e:
                logger.debug("Popup: %s", log.mask(str(e)))
        if self._on_done is not None:
            try:
                self._on_done(res)
            except Exception as e:
                logger.error("on_done: %s\n%s", log.mask(str(e)), log.mask(traceback.format_exc()))


# ---------------------------------------------------------------- Worker

def _light(res: Optional[BuildResult]) -> Optional[BuildResult]:
    """Kopia wyniku bez list kanalow/VOD/odcinkow (nie trzymamy dziesiatek MB w procesie enigma2)."""
    if res is None:
        return None
    try:
        out = BuildResult(ok=res.ok, changed=res.changed, stats=dict(res.stats or {}),
                          warnings=list(res.warnings or []), error=res.error, backup_dir=res.backup_dir,
                          files_written=list(res.files_written or []),
                          files_removed=list(res.files_removed or []),
                          excluded_reasons=dict(getattr(res, "excluded_reasons", None) or {}))
        if isinstance(getattr(res, "report", None), dict):
            out.report = res.report
        return out
    except Exception:  # noqa: BLE001
        return None


class Worker(object):
    def __init__(self):
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._cats_events = set()     # Eventy anulowania trwajacych pobran kategorii / testow polaczenia
        self._pending = None          # (req, staged, ctx, BuildResult) po trybie apply=False
        self._bridge = None
        self.last_result = None       # type: Optional[BuildResult]  (lekka kopia: bez plans/preview)

    def is_running(self) -> bool:
        return self._lock.locked()

    def has_staged(self) -> bool:
        return self._pending is not None

    def cancel(self) -> None:
        self._cancel.set()

    def cancel_categories(self) -> None:
        for ev in list(self._cats_events):
            ev.set()

    def shutdown(self) -> None:
        """Zamykanie Enigmy: przerwij wszystko, co dziala w tle (watki puli reaktora sa joinowane)."""
        self._cancel.set()
        self.cancel_categories()
        self._pending = None

    def run_exclusive(self, fn, *args, on_done=None, on_error=None) -> None:
        """Operacja na plikach (usuwanie, przywracanie kopii, czyszczenie cache) pod ta sama blokada co
        aktualizacja - nie moga sie przeplatac z zapisem bukietow. BusyError gdy blokada zajeta."""
        if not self._lock.acquire(False):
            raise BusyError("Trwa aktualizacja – poczekaj na jej zakończenie.")

        def body():
            try:
                return fn(*args)
            finally:
                self._lock.release()

        try:
            compat.run_in_thread(body, on_done=on_done, on_error=on_error)
        except Exception:
            if self._lock.locked():
                try:
                    self._lock.release()
                except RuntimeError:
                    pass
            raise

    def _launch(self, job, mode: str, options: Options, apply: bool, on_progress, on_done,
                scope: str = SCOPE_ALL) -> None:
        """Wspolny start w tle; zaklada, ze blokada jest juz wzieta."""
        if compat.IS_ENIGMA and not compat.SYNC_THREADS and compat.is_shutting_down():
            # compat.run_in_thread po cichu pominalby zadanie - blokada zostalaby wzieta na zawsze
            self._lock.release()
            raise PLMakerError("Zamykanie Enigmy – aktualizacja nie zostanie uruchomiona.")
        self._cancel = threading.Event()
        cancel = self._cancel
        try:
            bridge = GuiBridge(mode, options, apply, on_progress, on_done, scope=scope)
        except Exception:
            self._lock.release()
            raise
        self._bridge = bridge

        def body():
            res = None
            try:
                res = job(bridge.progress, cancel)
            except BaseException as e:
                if isinstance(e, (KeyboardInterrupt, SystemExit)):
                    raise
                res = _fail(BuildResult(ok=False, stats=_empty_stats()), e)
            finally:
                self.last_result = _light(res)
                self._lock.release()
            bridge.done(res)
            return None

        def on_error(err):  # tylko gdy samo uruchomienie watku zawiodlo po starcie
            logger.error("Watek aktualizacji: %s", _error_text(err))

        try:
            compat.run_in_thread(body, on_error=on_error)
        except Exception as e:
            if bridge._timer is not None:            # inaczej timer mostu GUI krecilby sie co 200 ms na zawsze
                try:
                    bridge._timer.stop()
                except Exception:  # noqa: BLE001
                    pass
            if self._lock.locked():
                try:
                    self._lock.release()
                except RuntimeError:
                    pass
            raise PLMakerError("Nie można uruchomić aktualizacji w tle: " + _error_text(e))

    def start(self, req: UpdateRequest, on_progress: Callable[[Progress], None],
              on_done: Callable[[BuildResult], None]) -> None:
        if not self._lock.acquire(False):
            raise BusyError("Aktualizacja już trwa – poczekaj na jej zakończenie.")
        if req.apply:
            self._pending = None

        def job(progress, cancel):
            res, staged, ctx = _run(req, progress, cancel)
            if not req.apply:
                self._pending = (req, staged, ctx, res) if (res.ok and staged is not None) else None
            return res

        self._launch(job, req.mode, req.options, req.apply, on_progress, on_done, scope=_scope(req))

    def start_media(self, req: UpdateRequest, on_progress, on_done) -> None:
        """2.0 "Aktualizuj filmy i seriale": biblioteka PLMaker Player + (tryb zgodnosci) bukiety filmow i
        seriali, pod ta sama blokada co aktualizacja kanalow. BusyError gdy cos juz trwa."""
        if not self._lock.acquire(False):
            raise BusyError("Aktualizacja już trwa – poczekaj na jej zakończenie.")

        def job(progress, cancel):
            return run_media(req, progress, cancel)

        self._launch(job, req.mode, req.options, True, on_progress, on_done, scope=SCOPE_MEDIA)

    def apply_staged(self, on_progress, on_done) -> None:
        if not self._lock.acquire(False):
            raise BusyError("Aktualizacja już trwa – poczekaj na jej zakończenie.")
        pending = self._pending
        self._pending = None
        if pending is None:
            self._lock.release()
            res = BuildResult(ok=False, stats=_empty_stats(),
                              error="Brak przygotowanych zmian – uruchom podgląd ponownie.")
            if on_done is not None:
                on_done(res)
            return
        req = pending[0]

        def job(progress, cancel):
            return _apply_pending(pending, progress, cancel)

        self._launch(job, "manual" if req.mode in ("preview", "categories") else req.mode, req.options, True,
                     on_progress, on_done, scope=_scope(req))

    def discard_staged(self) -> None:
        self._pending = None

    def fetch_categories(self, source: SourceConfig, options: Options, kind: str,
                         on_done: Callable[[List[Category]], None],
                         on_error: Callable[[str], None]) -> "threading.Event":
        def done(result):
            if on_done is not None:
                on_done(result)

        def error(err):
            if on_error is not None:
                on_error(_error_text(err))

        ev = threading.Event()
        self._cats_events.add(ev)

        def done_ev(result):
            self._cats_events.discard(ev)
            done(result)

        def error_ev(err):
            self._cats_events.discard(ev)
            error(err)

        compat.run_in_thread(_fetch_categories_job, source, options, kind, ev, on_done=done_ev, on_error=error_ev)
        return ev                                  # ekran ustawia go przy zamknieciu (przerwanie pobierania)


def _open_source(source: SourceConfig, options: Options, cancel=None):
    if not (source.link or "").strip():
        raise SourceError("Nie podano linku do listy IPTV.")
    for s in (source.username, source.password):
        if s and len(s) >= 2:
            log.register_secret(s)
    si = provider.detect_source(source.link, source.username, source.password)
    return si, provider.HttpClient(options, cancel)


def _fetch_categories_job(source: SourceConfig, options: Options, kind: str, cancel=None) -> List[Category]:
    """W watku: kategorie danego rodzaju ("live" | "vod" | "series"); dla Xtream sprawdza tez konto.
    M3U: id kategorii = provider.m3u_category_id(group-title).
    cancel: threading.Event ustawiany przy zamknieciu ekranu albo Enigmy."""
    if kind not in ("live", "vod", "series"):
        raise SourceError("Nieznany rodzaj kategorii: %s" % kind)
    si, http = _open_source(source, options, cancel)
    if si.kind == "xtream":
        client = provider.XtreamClient(si, http)
        client.account_info()
        if kind == "live":
            cats = client.live_categories()
        elif kind == "vod":
            cats = client.vod_categories()
        else:
            cats = client.series_categories()
    else:
        target = {"live": KIND_LIVE, "vod": KIND_VOD, "series": KIND_EPISODE}[kind]
        seen = OrderedDict()

        def accept(k, group):
            if k == target and group and group not in seen:
                seen[group] = True
            return False                                   # nic nie tworzymy - tylko zbieramy grupy

        lines = provider._cancel_lines(provider._m3u_lines(si, http, cancel), cancel, None)  # gzip jak przy aktualizacji
        for _ch in provider.parse_m3u_lines(lines, accept, si):
            pass
        cats = [Category(category_id=provider.m3u_category_id(g), name=g, kind=kind) for g in seen]
    for c in cats:
        try:
            c.is_pl = c.is_pl or cleaner.is_pl_category(c.name)
            c.is_adult = c.is_adult or cleaner.is_adult(c.name, c.name)
        except Exception:
            pass
    logger.info("Kategorie %s: %d", kind, len(cats))
    return list(cats)


_worker = None
_worker_lock = threading.Lock()


def get_worker() -> Worker:
    global _worker
    with _worker_lock:
        if _worker is None:
            _worker = Worker()
        return _worker
