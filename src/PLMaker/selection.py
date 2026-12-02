# -*- coding: utf-8 -*-
# PLMaker - wybor uzytkownika: /etc/enigma2/plmaker/selection.json (UX_SPEC 5.4, 5.5, 6.2).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Ktore kategorie dostawcy sa bukietami (live/vod/series), tematy ukladu tematycznego, miasta TVP3
# i wlasny bukiet ulubionych. Zapis atomowy, 0600. Plik nie zawiera sekretow.
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from typing import Dict, Iterable, List, Optional, Set, Tuple

from . import compat, log
from .model import (FAVOURITES_DEFAULT_NAME, MISSING_KEEP_DAYS, REGIONAL_CITIES, REGIONAL_KEYS, SIG_MAX,
                    SUCCESSOR_SIG_RATIO, THEMATIC_KEYS, THEMATIC_OFF_BY_DEFAULT, Favourites, Foreign,
                    ReconcileReport, SelGroup, Selection, SelItem)

SELECTION_PATH = "/etc/enigma2/plmaker/selection.json"   # przez compat.path
SELECTION_VERSION = 1
# Wersja domyslnej kolejnosci tematow: 2 = lista Bzyk83 (model.LIVE_CATEGORIES). Zapis bez tego pola (albo z 1)
# i bez recznie ustawionej kolejnosci jest jednorazowo przestawiany na nowa kolejnosc (_migrate_thematic_order).
THEMATIC_ORDER_VERSION = 2
RECONCILE_KINDS = ("live", "vod", "series")
FAV_POSITIONS = ("top", "bottom")
_PROVIDER_RE = re.compile(r"^[0-9a-f]{6,40}$")      # settings.provider_fingerprint

_log = log.get_logger(__name__)

# Zapasowa lista ulubionych (gdy cleaner.DEFAULT_FAVOURITES nie istnieje) - tylko dla migracji z 1.0.
_FALLBACK_DEFAULT_FAVOURITES = [
    "TVP 1", "TVP 2", "TVN", "Polsat", "TVN24", "TVP Info", "Polsat News", "TV4", "TV Puls", "TVN 7", "TTV",
    "Polsat Sport 1", "TVP Sport", "Eurosport 1", "Canal+ Sport", "HBO", "Canal+ Premium", "Discovery Channel",
    "National Geographic", "TVP ABC", "MiniMini+", "Cartoon Network",
]


# ---------------------------------------------------------------------------
# Pomocnicze: tekst
# ---------------------------------------------------------------------------
_FOLD_EXTRA = {"ł": "l", "Ł": "L", "ø": "o", "Ø": "O", "ß": "ss", "đ": "d", "Đ": "D"}


def fold(text: str) -> str:
    """Bez polskich i innych znakow diakrytycznych (l z kreska -> l)."""
    if not text:
        return ""
    s = "".join(_FOLD_EXTRA.get(ch, ch) for ch in str(text))
    s = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def _alnum_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", fold(text).lower())


# ---------------------------------------------------------------------------
# Miasta TVP3
# ---------------------------------------------------------------------------
_CITY_BY_KEY = {k: k for k in REGIONAL_KEYS}
for _k, _label in REGIONAL_CITIES:
    _CITY_BY_KEY[_alnum_key(_label)] = _k                 # "Gorzow Wlkp." -> gorzowwlkp
_CITY_BY_KEY.update({"gorzow": "gorzowwielkopolski", "gorzowwlkp": "gorzowwielkopolski",
                     "gorzowwielkopolski": "gorzowwielkopolski", "warsaw": "warszawa",
                     "cracow": "krakow"})


def city_key(name: str, allow_extra: bool = False) -> Optional[str]:
    """Nazwa miasta (dowolna pisownia) -> klucz z REGIONAL_CITIES albo None.

    'Rzeszow' -> 'rzeszow', 'Gorzow' / 'GORZÓW WLKP.' / 'Gorzow Wielkopolski' -> 'gorzowwielkopolski'.
    allow_extra=True (§15.2): miasto spoza 16 stalych (znalezione u dostawcy) -> klucz [a-z0-9] bez polskich znakow.
    """
    k = _alnum_key(name)
    if not k:
        return None
    if k in _CITY_BY_KEY:
        return _CITY_BY_KEY[k]
    if k.startswith("gorzow"):
        return "gorzowwielkopolski"
    if allow_extra and len(k) >= 3 and _EXTRA_CITY_RE.match(k):
        return k
    return None


def city_keys(names: Iterable[str], allow_extra: bool = False) -> List[str]:
    """Lista nazw miast -> klucze (bez duplikatow, w kolejnosci wejscia); nieznane pomijane z ostrzezeniem
    (allow_extra=True: miasta spoza stalej listy zostaja, jak miasta TVP3 znalezione u dostawcy)."""
    out = []  # type: List[str]
    for name in names or []:
        k = city_key(name, allow_extra)
        if k is None:
            _log.warning("Nieznane miasto TVP3 %r - pomijam", str(name)[:40])
            continue
        if k not in out:
            out.append(k)
    return out


_EXTRA_CITY_RE = re.compile(r"^[a-z0-9]{2,40}$")


def regional_clean(keys) -> List[str]:
    """Wybor miast do zapisu (§15.2): stale miasta w kolejnosci listy wojewodzkiej, potem miasta dopisane
    z danych dostawcy (klucze [a-z0-9], bez powtorzen). Inne wartosci sa pomijane."""
    raw = _as_str_list(keys)
    have = set(raw)
    out = [k for k in REGIONAL_KEYS if k in have]
    for k in raw:
        if k not in out and k not in REGIONAL_KEYS and _EXTRA_CITY_RE.match(k):
            out.append(k)
    return out


def regional_label(key: str) -> str:
    for k, label in REGIONAL_CITIES:
        if k == key:
            return label
    return str(key or "").capitalize()     # miasto od dostawcy (klucz bez polskich znakow)


# ---------------------------------------------------------------------------
# Klasyfikacja kategorii (cleaner, z bezpiecznym zapasem gdy funkcji jeszcze nie ma)
# ---------------------------------------------------------------------------
def _cleaner():
    try:
        from . import cleaner
        return cleaner
    except Exception:  # pragma: no cover - cleaner niezaladowalny
        return None


_COUNTRY_PREFIX_RE = re.compile(r"^\s*[\[|(]?\s*[A-Za-z]{2,3}\s*[\]|):\-–▎]+\s*")
_QUALITY_TOKENS = {"hd", "fhd", "uhd", "4k", "8k", "raw", "sd", "hevc", "h265", "h264", "50fps", "60fps"}
_PL_WORDS_RE = re.compile(r"(^|[^a-z])(pl|pol|polska|polskie|polski|lektor|dubbing|napisy)([^a-z]|$)")
_PPV_RE = re.compile(r"(^|[^a-z])ppv([^a-z]|$)")
_ADULT_RE = re.compile(r"(^|[^a-z])(xxx|adult|adults|18\+|dla doroslych|porn)", re.I)


def _local_match_key(name: str) -> str:
    s = _COUNTRY_PREFIX_RE.sub("", str(name or ""), count=1)
    s = fold(s).lower()
    tokens = [t for t in re.split(r"[^a-z0-9]+", s) if t and t not in _QUALITY_TOKENS]
    return "".join(tokens)


def category_match_key(name: str) -> str:
    c = _cleaner()
    fn = getattr(c, "category_match_key", None) if c is not None else None
    if fn is not None:
        try:
            return fn(name) or ""
        except Exception as exc:
            _log.warning("category_match_key: %s", log.mask(str(exc)))
    return _local_match_key(name)


def is_pl_category(name: str) -> bool:
    c = _cleaner()
    fn = getattr(c, "is_pl_category", None) if c is not None else None
    if fn is not None:
        try:
            return bool(fn(name))
        except Exception:
            pass
    return bool(_PL_WORDS_RE.search(fold(name).lower()))


def is_ppv_category(name: str) -> bool:
    c = _cleaner()
    if c is not None:
        for attr in ("is_ppv_category", "is_ppv"):
            fn = getattr(c, attr, None)
            if fn is not None:
                try:
                    return bool(fn(name))
                except Exception:
                    continue
    return bool(_PPV_RE.search(fold(name).lower()))


def is_adult_category(name: str) -> bool:
    c = _cleaner()
    fn = getattr(c, "is_adult", None) if c is not None else None
    if fn is not None:
        try:
            return bool(fn(name))
        except Exception:
            pass
    return bool(_ADULT_RE.search(fold(name)))


def _opt(options, name: str, default):
    value = getattr(options, name, default) if options is not None else default
    return default if value is None else value


# ---------------------------------------------------------------------------
# Domyslne, serializacja
# ---------------------------------------------------------------------------
def default_thematic() -> SelGroup:
    return SelGroup(items=[SelItem(id=k, on=k not in THEMATIC_OFF_BY_DEFAULT) for k in THEMATIC_KEYS])


def default_selection() -> Selection:
    """Stan "nigdy nie wybierano": puste listy kategorii, wszystkie tematy poza PPV i 18+, 16 miast."""
    return Selection(live=SelGroup(), thematic=default_thematic(), vod=SelGroup(), series=SelGroup(),
                     regional=list(REGIONAL_KEYS), favourites=Favourites())


def _item_to_dict(it: SelItem, with_sig: bool) -> dict:
    d = {"id": it.id, "provider_name": it.provider_name, "name": it.name, "on": bool(it.on),
         "new": bool(it.new), "missing_since": it.missing_since}
    if with_sig:
        d["sig"] = list(it.sig[:SIG_MAX])
    return d


def _group_to_dict(g: SelGroup, kind: str) -> dict:
    if kind == "thematic":
        return {"items": [{"id": it.id, "name": it.name, "on": bool(it.on)} for it in g.items],
                "custom_order": bool(g.custom_order), "order_version": THEMATIC_ORDER_VERSION,
                "reorder_pending": bool(getattr(g, "reorder_pending", False))}
    d = {"custom_order": bool(g.custom_order),
         "items": [_item_to_dict(it, kind == "live") for it in g.items],
         "known": list(g.known)}
    if kind == "live":
        d["ppv_pending"] = bool(g.ppv_pending)
        d["all_off"] = bool(g.all_off)
    d["preselect_pending"] = bool(g.preselect_pending)
    d["preselect_mode"] = g.preselect_mode if g.preselect_mode in ("pl", "all") else "pl"
    if _PROVIDER_RE.match(g.provider or ""):
        d["provider"] = g.provider
    return d


def to_dict(sel: Selection) -> dict:
    fav = sel.favourites
    return {
        "version": SELECTION_VERSION,
        "live": _group_to_dict(sel.live, "live"),
        "thematic": _group_to_dict(sel.thematic, "thematic"),
        "vod": _group_to_dict(sel.vod, "vod"),
        "series": _group_to_dict(sel.series, "series"),
        "regional": regional_clean(sel.regional),
        "favourites": {"on": bool(fav.on), "name": fav.name or FAVOURITES_DEFAULT_NAME,
                       "position": fav.position if fav.position in FAV_POSITIONS else "top",
                       "keys": [str(k) for k in fav.keys if str(k).strip()]},
        "foreign": foreign_to_dict(getattr(sel, "foreign", None)),
        "players": players_clean(getattr(sel, "players", None)),
    }


PLAYER_TYPES = (5002, 4097, 5001, 1)
_PLAN_KEY_RE = re.compile(r"^[a-z0-9_]{1,60}$")


def players_clean(value) -> Dict[str, int]:
    """Odtwarzacz per bukiet (§17.4): {klucz bukietu: typ uslugi}; nieznane typy i klucze pomijane."""
    out = {}  # type: Dict[str, int]
    if not isinstance(value, dict):
        return out
    for k, v in value.items():
        try:
            t = int(v)
        except (TypeError, ValueError):
            continue
        if t in PLAYER_TYPES and isinstance(k, str) and _PLAN_KEY_RE.match(k):
            out[k] = t
    return out


_COUNTRY_RE = re.compile(r"^[A-Z]{2,4}$")


def foreign_to_dict(fr) -> dict:
    """Kanaly zagraniczne (§15.5): kody krajow wielkimi literami, ID kategorii i klucze kanalow."""
    if fr is None:
        return {"countries": [], "categories": [], "keys": []}
    countries = [c for c in (str(x).strip().upper() for x in getattr(fr, "countries", []) or [])
                 if _COUNTRY_RE.match(c)]
    return {"countries": list(dict.fromkeys(countries)),
            "categories": _as_str_list(list(getattr(fr, "categories", []) or [])),
            "keys": _as_str_list(list(getattr(fr, "keys", []) or []))}


def foreign_from_dict(d) -> Foreign:
    if not isinstance(d, dict):
        return Foreign()
    clean = foreign_to_dict(Foreign(countries=_as_str_list(d.get("countries")),
                                    categories=_as_str_list(d.get("categories")),
                                    keys=_as_str_list(d.get("keys"))))
    return Foreign(**clean)


def _as_bool(v, default=False) -> bool:
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return bool(v)
    return str(v).strip().lower() in ("1", "true", "yes", "tak", "on")


def _as_int_or_none(v) -> Optional[int]:
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _as_str_list(v) -> List[str]:
    if not isinstance(v, (list, tuple)):
        return []
    out = []
    for x in v:
        if x is None or isinstance(x, (dict, list)):
            continue
        s = str(x).strip()
        if s and s not in out:
            out.append(s)
    return out


def _item_from_dict(d) -> Optional[SelItem]:
    if not isinstance(d, dict) or d.get("id") in (None, ""):
        return None
    name = d.get("name")
    name = None if name is None or not str(name).strip() else str(name)
    return SelItem(id=str(d["id"]), provider_name=str(d.get("provider_name") or ""), name=name,
                   on=_as_bool(d.get("on")), new=_as_bool(d.get("new")),
                   missing_since=_as_int_or_none(d.get("missing_since")),
                   sig=_as_str_list(d.get("sig"))[:SIG_MAX])


def _group_from_dict(d, kind: str) -> SelGroup:
    if not isinstance(d, dict):
        return default_thematic() if kind == "thematic" else SelGroup()
    items, seen = [], set()
    for raw in d.get("items") or []:
        it = _item_from_dict(raw)
        if it is None or it.id in seen:
            continue
        seen.add(it.id)
        items.append(it)
    mode = str(d.get("preselect_mode") or "pl")
    g = SelGroup(items=items, known=_as_str_list(d.get("known")), custom_order=_as_bool(d.get("custom_order")),
                 preselect_pending=_as_bool(d.get("preselect_pending")),
                 ppv_pending=_as_bool(d.get("ppv_pending")), all_off=_as_bool(d.get("all_off")),
                 preselect_mode=mode if mode in ("pl", "all") else "pl")
    if kind != "thematic" and _PROVIDER_RE.match(str(d.get("provider") or "")):
        g.provider = str(d["provider"])
    if kind == "thematic":
        _normalize_thematic(g)
        g.reorder_pending = _as_bool(d.get("reorder_pending"))
        version = _as_int_or_none(d.get("order_version")) or 1
        if version < THEMATIC_ORDER_VERSION:
            _migrate_thematic_order(g)
    return g


def thematic_default_order(g: SelGroup) -> None:
    """Tematy w kolejnosci domyslnej (THEMATIC_KEYS); zaznaczenie i nazwy bez zmian."""
    rank = dict((k, i) for i, k in enumerate(THEMATIC_KEYS))
    g.items = sorted(g.items, key=lambda it: rank.get(it.id, len(rank)))


def _migrate_thematic_order(g: SelGroup) -> None:
    """Jednorazowo (zapis sprzed listy Bzyk83): gdy uzytkownik nigdy nie przestawial tematow recznie,
    obowiazuje nowa domyslna kolejnosc - na liscie i (przez reorder_pending) w bouquets.tv."""
    if g.custom_order:
        return
    thematic_default_order(g)
    g.reorder_pending = True


def _normalize_thematic(g: SelGroup) -> None:
    """Tylko znane tematy; brakujace dopisane z wartosciami domyslnymi (zachowuje kolejnosc uzytkownika)."""
    known = set(THEMATIC_KEYS)
    items = [it for it in g.items if it.id in known]
    have = {it.id for it in items}
    for k in THEMATIC_KEYS:
        if k not in have:
            pos = THEMATIC_KEYS.index(k)
            items.insert(min(pos, len(items)), SelItem(id=k, on=k not in THEMATIC_OFF_BY_DEFAULT))
    for it in items:
        it.provider_name, it.new, it.missing_since, it.sig = "", False, None, []
    g.items = items
    g.known = []


def from_dict(data) -> Selection:
    """dict (z selection.json) -> Selection. Brakujace sekcje = domyslne. Rzuca ValueError na zlym formacie."""
    if not isinstance(data, dict):
        raise ValueError("selection.json: oczekiwano obiektu")
    ver = data.get("version", SELECTION_VERSION)
    try:
        ver = int(ver)
    except (TypeError, ValueError):
        raise ValueError("selection.json: zla wersja")
    if ver > SELECTION_VERSION:
        _log.warning("selection.json w nowszej wersji (%d) - wczytuje znane pola", ver)
    sel = default_selection()
    sel.live = _group_from_dict(data.get("live"), "live")
    sel.thematic = _group_from_dict(data.get("thematic"), "thematic")
    sel.vod = _group_from_dict(data.get("vod"), "vod")
    sel.series = _group_from_dict(data.get("series"), "series")
    if "regional" in data:
        reg = data.get("regional")
        sel.regional = regional_clean(reg) if isinstance(reg, list) else list(REGIONAL_KEYS)
    fav = data.get("favourites")
    if isinstance(fav, dict):
        pos = str(fav.get("position") or "top")
        name = str(fav.get("name") or "").strip() or FAVOURITES_DEFAULT_NAME
        sel.favourites = Favourites(on=_as_bool(fav.get("on")), name=name,
                                    position=pos if pos in FAV_POSITIONS else "top",
                                    keys=_as_str_list(fav.get("keys")))
    sel.foreign = foreign_from_dict(data.get("foreign"))
    sel.players = players_clean(data.get("players"))
    return sel


# ---------------------------------------------------------------------------
# Plik
# ---------------------------------------------------------------------------
def selection_path() -> str:
    return compat.path(SELECTION_PATH)


def exists() -> bool:
    return os.path.isfile(selection_path())


def load() -> Selection:
    """selection.json -> Selection. Brak pliku: domyslne. Uszkodzony: przemianowany na .bad + domyslne."""
    p = selection_path()
    if not os.path.exists(p):
        return default_selection()
    try:
        raw = compat.read_text(p, "")
        return from_dict(json.loads(raw))
    except Exception as exc:
        bad = p + ".bad"
        try:
            os.replace(p, bad)
        except OSError as exc2:
            _log.warning("Nie mozna przemianowac %s: %s", p, exc2.__class__.__name__)
        _log.warning("Plik %s jest uszkodzony (%s) - zapisano jako %s, obowiazuje wybor domyslny",
                     p, exc.__class__.__name__, os.path.basename(bad))
        return default_selection()


def dumps(sel: Selection) -> str:
    return json.dumps(to_dict(sel), ensure_ascii=False, indent=1, sort_keys=False) + "\n"


def save(sel: Selection) -> None:
    """Zapis atomowy selection.json (0600)."""
    d = compat.ensure_dir(compat.path(compat.DATA_DIR), 0o700)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    p = selection_path()
    compat.atomic_write_text(p, dumps(sel), 0o600)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Wstepne zaznaczenie (5.4) i reconcile (5.5)
# ---------------------------------------------------------------------------
def _preselect_on(kind: str, name: str, options, mode: str = "pl", ppv: bool = False) -> bool:
    """Czy kategoria ma byc zaznaczona przy pierwszym pobraniu.

    live: polskie bez PPV i 18+ (mode "all": wszystkie bez PPV, 18+ tylko przy adult_mode=separate);
    PPV gdy ppv=True (migracja ppv_mode=separate). vod/series: polskie (albo wszystkie) bez 18+.
    """
    adult = is_adult_category(name)
    if kind == "live":
        if is_ppv_category(name):
            return bool(ppv)
        if adult:
            return mode == "all" and _opt(options, "adult_mode", "skip") == "separate"
        return True if mode == "all" else is_pl_category(name)
    if adult:
        return False
    return True if mode == "all" else is_pl_category(name)


def _norm_categories(categories) -> List[Tuple[str, str]]:
    out, seen = [], set()
    for entry in categories or []:
        try:
            cid, name = entry[0], entry[1]
        except (TypeError, IndexError, KeyError):
            continue
        if cid is None or str(cid) == "":
            continue
        cid = str(cid)
        if cid in seen:
            continue
        seen.add(cid)
        out.append((cid, str(name or "")))
    return out


def _make_sig(keys) -> List[str]:
    if not keys:
        return []
    return sorted({str(k) for k in keys if k})[:SIG_MAX]


def _add_known(g: SelGroup, ids: Iterable[str]) -> None:
    have = set(g.known)
    for cid in ids:
        if cid not in have:
            g.known.append(cid)
            have.add(cid)


def _order_like_provider(g: SelGroup, order: List[str]) -> None:
    """Pozycje obecne u dostawcy w jego kolejnosci; zniknione zostaja na swoich dotychczasowych indeksach."""
    pos = {cid: i for i, cid in enumerate(order)}
    present = [it for it in g.items if it.id in pos]
    present.sort(key=lambda it: pos[it.id])
    result = list(present)
    for idx, it in enumerate(g.items):
        if it.id not in pos:
            result.insert(min(idx, len(result)), it)
    g.items = result


def preselect_live(sel: Selection, categories: List[Tuple[str, str]], options) -> None:
    """Wstepne zaznaczenie kategorii live (5.4): polskie bez PPV i 18+; reszta odznaczona.

    Dopisuje brakujace kategorie (bez znacznika NOWA) i nadpisuje `on` wszystkich podanych. Wywolywac
    tylko przy pierwszym pobraniu (albo swiadomie, np. S20 bez danych z 1.0) - kasuje wybor uzytkownika.
    """
    g = sel.live
    cats = _norm_categories(categories)
    by_id = g.by_id()
    for cid, name in cats:
        it = by_id.get(cid)
        if it is None:
            it = SelItem(id=cid, provider_name=name)
            g.items.append(it)
            by_id[cid] = it
        elif name:
            it.provider_name = name
        it.on = _preselect_on("live", it.provider_name, options)
        it.new = False
        it.missing_since = None
    _add_known(g, [cid for cid, _n in cats])
    if not g.custom_order:
        _order_like_provider(g, [cid for cid, _n in cats])
    g.all_off = False
    g.preselect_pending = False


def is_first_fetch(sel: Selection, kind: str) -> bool:
    """True gdy lista danego rodzaju jeszcze nigdy nie byla uzgadniana z dostawca."""
    g = sel.group(kind)
    return not g.items and not g.known


def _find_successor(old: SelItem, candidates: List[Tuple[str, str]], keys_by_cat, kind: str,
                    taken: Set[str]) -> Optional[Tuple[str, str]]:
    old_key = category_match_key(old.provider_name)
    if old_key:
        for cid, name in candidates:
            if cid not in taken and category_match_key(name) == old_key:
                return cid, name
    if kind == "live" and old.sig and keys_by_cat:
        sig = set(old.sig)
        best, best_ratio = None, 0.0
        for cid, name in candidates:
            if cid in taken:
                continue
            keys = keys_by_cat.get(cid)
            if not keys:
                continue
            ratio = len(sig & set(keys)) / float(len(sig))
            if ratio >= SUCCESSOR_SIG_RATIO and ratio > best_ratio:
                best, best_ratio = (cid, name), ratio
        return best
    return None


def drop_unchecked_missing(g) -> int:
    """Odznaczona kategoria "brak u dostawcy" znika od razu przy zapisie (nie czeka do pobrania)."""
    before = len(g.items)
    g.items = [it for it in g.items if it.on or not it.missing_since]
    return before - len(g.items)


OTHER_LIST_MIN = 3       # przy 1-2 kategoriach znikniecie wszystkich to raczej przerwa niz inna lista


def _is_other_list(g, cats, keys_by_cat, kind) -> bool:
    """True gdy zapamietane kategorie nie maja nic wspolnego z obecnymi u dostawcy: ani ID, ani nazwy,
    ani nastepcy po kanalach (podpis). Wtedy to inna lista (np. nowe konto), a nie chwilowy brak."""
    if len(g.items) < OTHER_LIST_MIN or len(cats) < OTHER_LIST_MIN:
        return False
    ids = {cid for cid, _n in cats}
    if any(it.id in ids for it in g.items):
        return False
    names = {category_match_key(n) for _c, n in cats} - {""}
    if any(category_match_key(it.provider_name) in names for it in g.items if it.provider_name):
        return False
    return not any(_find_successor(it, list(cats), keys_by_cat, kind, set()) for it in g.items if it.on)


def _same_list(g, cur: Dict[str, str]) -> bool:
    """Inny host, ale ta sama lista (np. druga domena tego samego panelu): co najmniej polowa pozycji
    ma u dostawcy to samo ID z ta sama nazwa. Przy innym dostawcy ID bywaja te same ("1", "2"...), ale
    nazwy nie."""
    named = [it for it in g.items if it.provider_name]
    if not named:
        return False
    same = sum(1 for it in named if it.id in cur
               and category_match_key(cur[it.id]) == category_match_key(it.provider_name))
    return same > 0 and 2 * same >= len(named)


def _drop_switch_leftovers(g, cur: Dict[str, str]) -> List[str]:
    """Jednorazowo dla listy bez zapamietanego serwera (zapis sprzed 2.1.7): kategorie starego dostawcy,
    ktore zostaly jako "brak u dostawcy" po zmianie serwera. Znak: co najmniej OTHER_LIST_MIN zaznaczonych
    zniklo w tej samej chwili i to co najmniej 1/3 zaznaczonych, a lista ma tez pozycje obecne. Chwilowy
    brak jednej czy dwoch kategorii zostaje. Progi licza sie bez kategorii wydarzen (PPV): dostawca ukrywa
    je razem, gdy nie ma wydarzen, wiec sama paczka PPV nie jest dowodem zmiany serwera."""
    on = [it for it in g.items if it.on]
    if not any(it.id in cur for it in g.items):
        return []
    batches = {}  # type: Dict[int, List[SelItem]]
    for it in on:
        if it.missing_since is not None and it.id not in cur:
            batches.setdefault(int(it.missing_since), []).append(it)
    drop = set()  # type: Set[str]
    for batch in batches.values():
        core = [it for it in batch if not is_ppv_category(it.provider_name or "")]
        if len(core) >= OTHER_LIST_MIN and 3 * len(core) >= len(on):
            drop.update(it.id for it in batch)
    if not drop:
        return []
    out = [it.provider_name or it.id for it in g.items if it.id in drop]
    g.items = [it for it in g.items if it.id not in drop]
    g.known = [cid for cid in g.known if cid not in drop]
    return out


def reconcile(sel: Selection, kind: str, categories: List[Tuple[str, str]],
              keys_by_cat: Optional[Dict[str, Set[str]]], options, now: int,
              provider: Optional[str] = None) -> ReconcileReport:
    """Uzgadnia liste `kind` (live/vod/series) z kategoriami dostawcy (5.5). Modyfikuje `sel` w miejscu.

    categories: [(id, nazwa)] w kolejnosci dostawcy. keys_by_cat: {id: klucze kanalow} (tylko live; do
    wykrywania nastepcy i aktualizacji `sig`). now: unix ts. Raport zawiera nazwy u dostawcy.
    provider: settings.provider_fingerprint(link) - lista uzgodniona z innym serwerem zaczyna sie od nowa
    (niezaleznie od tego, ktora droga zmieniono link i czy cos zapisalo potem stary wybor).
    """
    if kind not in RECONCILE_KINDS:
        raise ValueError("reconcile: nieznany rodzaj %r" % (kind,))
    report = ReconcileReport()
    g = sel.group(kind)
    cats = _norm_categories(categories)
    if not cats:
        # pusta odpowiedz dostawcy (blad, przerwa) nie moze skasowac wyboru
        return report
    now = int(now if now is not None else time.time())
    keys_by_cat = keys_by_cat if (kind == "live" and keys_by_cat) else None
    cur = dict(cats)
    order = [cid for cid, _n in cats]
    if provider:
        if g.provider and g.provider != provider and not _same_list(g, cur):
            _log.info("Lista %s: inny serwer dostawcy - wybor kategorii od nowa", kind)
            report.removed.extend(it.provider_name or it.id for it in g.items)
            g.items = []
            g.known = []
            g.custom_order = False  # jak dawne SelGroup() przy zmianie linku: nowa lista idzie za dostawca
        elif not g.provider:
            gone = _drop_switch_leftovers(g, cur)
            if gone:
                _log.info("Lista %s: usunieto %d kategorii starego serwera (brak u dostawcy)", kind, len(gone))
                report.removed.extend(gone)
        g.provider = provider
    if _is_other_list(g, cats, keys_by_cat if kind == "live" else None, kind):
        # zadne ID ani nazwa kategorii nie pasuje - to inna lista (nowe konto u tego samego dostawcy),
        # a nie chwilowy brak: stary wybor nie moze wisiec 30 dni jako "brak u dostawcy" (i stare bukiety)
        _log.info("Lista %s: zadna kategoria nie pasuje do poprzedniej - inna lista, wybor od nowa", kind)
        for it in g.items:
            report.removed.append(it.provider_name or it.id)
        g.items = []
        g.known = []
    first = is_first_fetch(sel, kind)
    pending = g.preselect_pending
    all_off = g.all_off
    ppv_pending = g.ppv_pending if kind == "live" else False
    mode = g.preselect_mode if g.preselect_mode in ("pl", "all") else "pl"

    # 1) istniejace pozycje obecne u dostawcy: nazwa, powrot, podpis
    by_id = g.by_id()
    for it in g.items:
        if it.id in cur:
            name = cur[it.id]
            if name and name != it.provider_name:
                it.provider_name = name                    # wlasna nazwa (it.name) zostaje
            it.missing_since = None
            if keys_by_cat is not None and it.id in keys_by_cat:
                it.sig = _make_sig(keys_by_cat[it.id])

    # 2) nowe ID (nieobecne na liscie)
    fresh = [(cid, name) for cid, name in cats if cid not in by_id]

    # 3) nastepcy zaznaczonych kategorii, ktore zniknely (takze wczesniej oznaczonych jako brak u dostawcy)
    taken = set()  # type: Set[str]
    replaced = {}  # type: Dict[str, SelItem]   # stare id -> nowa pozycja
    for it in list(g.items):
        if it.id in cur or not it.on:
            continue
        succ = _find_successor(it, fresh, keys_by_cat, kind, taken)
        if succ is None:
            continue
        cid, name = succ
        taken.add(cid)
        new_item = SelItem(id=cid, provider_name=name, name=it.name, on=it.on, new=False,
                           missing_since=None,
                           sig=_make_sig(keys_by_cat.get(cid)) if keys_by_cat and cid in keys_by_cat else [])
        replaced[it.id] = new_item
        report.renamed.append((it.provider_name or it.id, name or cid))
        _log.info("Kategoria %s zmienila nazwe/ID: %r -> %r (wybor przeniesiony)", kind,
                  it.provider_name, name)
    if replaced:
        g.items = [replaced.get(it.id, it) for it in g.items]

    # 4) zniknione bez nastepcy
    keep_s = MISSING_KEEP_DAYS * 86400
    items = []
    for it in g.items:
        if it.id in cur or it.id in taken:
            items.append(it)
            continue
        label = it.provider_name or it.id
        if not it.on:
            report.removed.append(label)                   # odznaczona - nie ma czego pilnowac
            continue
        if it.missing_since is None:
            it.missing_since = now
            it.new = False
            report.missing.append(label)
            items.append(it)
        elif now - int(it.missing_since) >= keep_s:
            report.removed.append(label)
            _log.info("Kategoria %s %r usunieta z listy po %d dniach nieobecnosci", kind, label,
                      MISSING_KEEP_DAYS)
        else:
            items.append(it)
    g.items = items

    # 5) dopisanie nowych
    add_new = _opt(options, "new_categories", "notify") == "add"
    for cid, name in fresh:
        if cid in taken:
            continue
        it = SelItem(id=cid, provider_name=name)
        if all_off:
            it.on = False                                  # migracja: wszystko odznaczone, bez NOWA
        elif first or pending:
            it.on = _preselect_on(kind, name, options, mode=mode if pending else "pl", ppv=ppv_pending)
        else:
            it.new = True
            if kind == "live" and add_new:
                it.on = (is_pl_category(name) and not is_ppv_category(name) and not is_adult_category(name))
            report.added.append(name or cid)
        if kind == "live" and keys_by_cat is not None and cid in keys_by_cat:
            it.sig = _make_sig(keys_by_cat[cid])
        g.items.append(it)

    # 6) flagi jednorazowe
    if ppv_pending:
        if not (first or pending):
            for it in g.items:
                if it.id in cur and is_ppv_category(it.provider_name):
                    it.on = True
        g.ppv_pending = False
    if pending:
        g.preselect_pending = False
    if all_off:
        g.all_off = False

    # 7) kolejnosc i znane ID
    if not g.custom_order:
        _order_like_provider(g, order)
    _add_known(g, order)
    if report.changed():
        _log.info("Kategorie %s: nowe %d, zmiana nazwy %d, zniknely %d, usuniete %d", kind,
                  len(report.added), len(report.renamed), len(report.missing), len(report.removed))
    return report


# ---------------------------------------------------------------------------
# Pomocnicze dla ekranow
# ---------------------------------------------------------------------------
def count_summary(g: SelGroup) -> str:
    """'18 z 20' (pozycje 'brak u dostawcy' nie sa liczone w mianowniku)."""
    present = [it for it in g.items if it.missing_since is None]
    return "%d z %d" % (sum(1 for it in present if it.on), len(present))


def regional_summary(keys: List[str]) -> str:
    """Podsumowanie miast TVP3 w S4: wszystkie / zadne / 1-3 nazwy / 'N miast'.

    §15.2: liczy tez miasta dopisane z danych dostawcy (spoza 16 stalych); "wszystkie" = wszystkie stale
    miasta (miasta od dostawcy sa wtedy wlaczone automatycznie)."""
    keys = regional_clean(list(keys or []))
    if set(REGIONAL_KEYS) <= set(keys):
        return "wszystkie"
    n = len(keys)
    if n == 0:
        return "żadne"
    if n <= 3:
        return ", ".join(regional_label(k) for k in keys)
    return "%d %s" % (n, "miasta" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "miast")


def favourites_summary(fav: Favourites) -> str:
    """'wyłączony' / 'Ulubione, 12 kanałów' (S10)."""
    if not fav.on:
        return "wyłączony"
    return "%s, %s" % (fav.name or FAVOURITES_DEFAULT_NAME, channels_word(len(fav.keys)))


def channels_word(n: int) -> str:
    if n == 1:
        return "1 kanał"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return "%d kanały" % n
    return "%d kanałów" % n


def clear_new_flags(g: SelGroup) -> None:
    """Znacznik NOWA znika przy pierwszym zapisie listy (S2)."""
    for it in g.items:
        it.new = False


def new_count(g: SelGroup) -> int:
    return sum(1 for it in g.items if it.new and it.missing_since is None)


def clear_thematic_reorder() -> bool:
    """Po zapisaniu bukietow w nowej kolejnosci: zdejmuje jednorazowy znacznik (wczytuje swiezy plik, zeby
    nie nadpisac zmian zrobionych w miedzyczasie na ekranie). True = zapisano."""
    try:
        if not os.path.exists(selection_path()):
            return False
        sel = load()
        if not sel.thematic.reorder_pending:
            return False
        sel.thematic.reorder_pending = False
        save(sel)
        return True
    except Exception as exc:  # noqa: BLE001
        _log.warning("Kolejnosc tematow: %s", exc.__class__.__name__)
        return False
