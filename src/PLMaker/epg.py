# -*- coding: utf-8 -*-
# PLMaker - EPG: indeks XMLTV, mapowanie kanalow, pliki EPGImport (sources/channels), epgimport.conf.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
from __future__ import annotations

import difflib
import hashlib
import io
import os
import pickle
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple
from xml.sax.saxutils import escape, quoteattr

from . import compat
from . import log
from .model import KIND_LIVE, BuildError, CancelledError, Channel, ParseError

LOG = log.get_logger(__name__)


@dataclass(frozen=True)
class EpgSource:
    key: str
    description: str
    url: str
    alias_field: str
    offset: str


EPG_SOURCES = [
    EpgSource("iptvepg", "PLMaker - Polska (iptv-epg.org)", "https://iptv-epg.org/files/epg-pl.xml.gz", "epg_id", "+0000"),
    EpgSource("epgshare01", "PLMaker - Polska zapas (epgshare01)",
              "https://epgshare01.online/epgshare01/epg_ripper_PL1.xml.gz", "epg_id_epgshare01", "+0000"),
    # 1.1.2 (UX_SPEC §15.4): awaryjne, domyslnie wylaczone (_research/epg_priority.md: polandN.xml.gz);
    # bez pola w aliasach - dopasowanie tylko po indeksie display-name
    EpgSource("openepg1", "PLMaker - Polska awaryjne 1 (open-epg.com)",
              "https://www.open-epg.com/files/poland1.xml.gz", "", "+0000"),
    EpgSource("openepg2", "PLMaker - Polska awaryjne 2 (open-epg.com)",
              "https://www.open-epg.com/files/poland2.xml.gz", "", "+0000"),
    # 1.2 (UX_SPEC §12 D18): epg.ovh - drugie polskie zrodlo, tylko po recznym wlaczeniu (epg_ovh)
    EpgSource("epgovh", "PLMaker - Polska (epg.ovh)", "https://epg.ovh/pltv.gz", "epg_id_epgovh", "+0000"),
]
# domyslne pierwszenstwo (S8a): glowne, epg.ovh, zapas, awaryjne, dostawca
DEFAULT_ORDER = ["iptvepg", "epgovh", "epgshare01", "openepg1", "openepg2"]
# klucz zrodla -> pole Options wlaczajace zrodlo
SOURCE_OPTION = {"iptvepg": "epg_main", "epgshare01": "epg_backup", "openepg1": "epg_openepg1",
                 "openepg2": "epg_openepg2", "epgovh": "epg_ovh", "provider": "epg_provider"}
# pl_aliases.json "epg_zrodlo" (pomiar offline: zrodlo z najlepszymi danymi kanalu) -> klucz zrodla
HINT_SOURCES = {"iptv-epg.org": "iptvepg", "iptvepg": "iptvepg", "epgshare01": "epgshare01",
                "epgshare01_pl1": "epgshare01", "epg.ovh": "epgovh", "epgovh": "epgovh"}
_SOURCE_DEFAULT_ON = {"iptvepg": True, "epgshare01": True}
PROVIDER_KEY = "provider"
PROVIDER_DESCRIPTION = "PLMaker - dostawca"
DESCRIPTION_PREFIX = "PLMaker - "
SOURCES_FILE = "plmaker.sources.xml"
DEVICE_EPGIMPORT_DIR = "/etc/epgimport"          # sciezka zapisywana W PLIKU (czytana przez EPGImport na dekoderze)
EPGIMPORT_CONF = "/etc/enigma2/epgimport.conf"
FUZZY_CUTOFF = 0.88
MAX_INDEX_CHANNELS = 20000
CANDIDATES_FILE = "epg_candidates.json"      # w DATA_DIR: id + nazwy kanalow XMLTV (reczne przypisanie)
CANDIDATES_VERSION = 1
MAX_CANDIDATE_NAMES = 4                      # tyle nazw wyswietlanych na kanal XMLTV zapamietujemy
MAX_MISSING = 5000                           # limit nazw "kanaly bez programu" w state.json (INFO kanalu
                                             # szuka nazwy w pelnej liscie; ekrany pokrycia tna do 200)
MANUAL_KEY = "manual"                        # znacznik przypisania recznego (statystyki, indeks kanalow)
_TRAIL_DIGITS = re.compile(r"(\d+)$")
_XML_DECL = re.compile(r"^\s*(﻿)?<\?xml[^>]*\?>")


def _opt(options, name: str, default):
    value = getattr(options, name, default)
    return default if value is None else value


def _source_by_key(key: str) -> Optional[EpgSource]:
    for s in EPG_SOURCES:
        if s.key == key:
            return s
    return None


def channels_filename(key: str) -> str:
    return "plmaker.%s.channels.xml" % key


def source_order(options) -> List[str]:
    """Klucze zrodel w kolejnosci pierwszenstwa: options.epg_order (klucze po przecinku), brakujace w
    kolejnosci domyslnej (DEFAULT_ORDER, potem dostawca). epg_priority = "provider" (§12 S8): dostawca
    na poczatku."""
    default = list(DEFAULT_ORDER) + [s.key for s in EPG_SOURCES if s.key not in DEFAULT_ORDER] + [PROVIDER_KEY]
    raw = _opt(options, "epg_order", "") or ""
    wanted = [k.strip() for k in str(raw).split(",") if k.strip() in default]
    wanted = list(dict.fromkeys(wanted))
    out = wanted + [k for k in default if k not in wanted]
    if _opt(options, "epg_priority", "auto") == "provider":
        out.remove(PROVIDER_KEY)
        out.insert(0, PROVIDER_KEY)
    return out


def hint_source(alias) -> str:
    """Zrodlo wskazane dla kanalu w pl_aliases.json (epg_zrodlo) jako klucz zrodla albo ""."""
    raw = str(getattr(alias, "epg_zrodlo", "") or "").strip().lower()
    return HINT_SOURCES.get(raw, "")


def active_sources(options, source=None) -> List[EpgSource]:
    """Zrodla EPG wlaczone w opcjach, w kolejnosci pierwszenstwa (provider tylko dla Xtream i epg_provider)."""
    if not _opt(options, "epg_enabled", True):
        return []
    out: List[EpgSource] = []
    for key in source_order(options):
        if not _opt(options, SOURCE_OPTION[key], _SOURCE_DEFAULT_ON.get(key, False)):
            continue
        if key == PROVIDER_KEY:
            if source is not None and getattr(source, "kind", "") == "xtream":
                from . import provider
                out.append(EpgSource(PROVIDER_KEY, PROVIDER_DESCRIPTION, provider.xmltv_url(source), "", "+0000"))
            continue
        out.append(_source_by_key(key))
    return out


# ---------------------------------------------------------------- indeks XMLTV


def _cache_key(url: str) -> str:
    for s in EPG_SOURCES:
        if s.url == url:
            return "xmltv_index:" + s.key
    digest = hashlib.sha1(log.mask(url).encode("utf-8", "replace")).hexdigest()[:16]
    return "xmltv_index:url:" + digest


def _prefer(existing: str, new: str) -> bool:
    """True gdy nowe id jest lepsze od istniejacego (preferuj id bez '.HD.')."""
    e_hd = ".hd." in existing.lower()
    n_hd = ".hd." in new.lower()
    return e_hd and not n_hd


def _id_key(xid: str) -> str:
    base = re.sub(r"\.[a-z]{2}$", "", xid.strip(), flags=re.I)
    return base.replace(".", " ")


def _add_key(index: Dict[str, str], key: str, xid: str) -> None:
    if not key:
        return
    cur = index.get(key)
    if cur is None or _prefer(cur, xid):
        index[key] = xid


def _cached_names(cache, ckey: str) -> Optional[List[Tuple[str, List[str]]]]:
    try:
        raw = cache.get(ckey + ":names")
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(raw, list):
        return None
    out = []
    for row in raw:
        if isinstance(row, (list, tuple)) and len(row) == 2 and isinstance(row[1], (list, tuple)):
            out.append((str(row[0]), [str(n) for n in row[1]]))
    return out


def build_xmltv_index(url: str, http, cache, cancel=None, names: Optional[list] = None) -> Dict[str, str]:
    """Indeks klucz norm() -> id XMLTV. names (lista) dostaje [(id, [nazwy wyswietlane])] w kolejnosci
    pliku - do recznego przypisania programu (save_candidates / list_candidates)."""
    from .cleaner import norm
    ckey = _cache_key(url)
    if cache is not None:
        try:
            cached = cache.get(ckey)
        except Exception:  # noqa: BLE001 - uszkodzony cache nie moze przerwac aktualizacji
            cached = None
        cached_names = _cached_names(cache, ckey) if (names is not None and isinstance(cached, dict)) else None
        if isinstance(cached, dict) and cached and (names is None or cached_names):
            if names is not None:
                names.extend(cached_names)
            return {str(k): str(v) for k, v in cached.items()}
    index: Dict[str, str] = {}
    found_names: List[Tuple[str, List[str]]] = []
    id_keys: Dict[str, str] = {}
    parser = ET.XMLPullParser(events=("start", "end"))
    seen_channels = 0
    finished = False
    first = True
    lines = http.iter_lines(url)
    try:
        for n, line in enumerate(lines):
            if cancel is not None and n % 500 == 0 and cancel.is_set():
                raise CancelledError("Przerwano")
            if first:
                line = _XML_DECL.sub("", line.lstrip("﻿"))
                if not line.strip():
                    continue
                first = False
            try:
                parser.feed((line + "\n").encode("utf-8", "replace"))
                for event, elem in parser.read_events():
                    if event == "start" and elem.tag == "programme":
                        finished = True
                        break
                    if event == "end" and elem.tag == "channel":
                        xid = (elem.get("id") or "").strip()
                        if xid:
                            seen_channels += 1
                            shown: List[str] = []
                            for dn in elem.findall("display-name"):
                                _add_key(index, norm(dn.text or ""), xid)
                                t = " ".join((dn.text or "").split())
                                if t and t not in shown and len(shown) < MAX_CANDIDATE_NAMES:
                                    shown.append(t)
                            _add_key(id_keys, norm(_id_key(xid)), xid)
                            found_names.append((xid, shown))
                        elem.clear()
            except ET.ParseError as exc:
                if seen_channels:
                    LOG.warning("XMLTV: blad skladni po %d kanalach (%s) - uzywam tego, co wczytano",
                                seen_channels, exc)
                    finished = True
                else:
                    raise ParseError("Nieprawidłowy plik XMLTV: %s" % exc)
            if finished or seen_channels >= MAX_INDEX_CHANNELS:
                break
    finally:
        close = getattr(lines, "close", None)
        if close is not None:
            try:
                close()
            except Exception:  # noqa: BLE001
                pass
    for k, v in id_keys.items():       # klucze z samych id - tylko gdy display-name ich nie dal
        if k not in index:
            index[k] = v
    if not seen_channels:
        raise ParseError("Plik XMLTV nie zawiera kanalow")
    if cache is not None and index:
        try:
            cache.put(ckey, index)
            if names is not None:           # lista nazw tylko na zyczenie (reczne przypisanie programu)
                cache.put(ckey + ":names", [[x, n] for x, n in found_names])
        except Exception as exc:  # noqa: BLE001
            LOG.warning(log.mask("Nie zapisano indeksu XMLTV w cache: %s" % exc))
    if names is not None:
        names.extend(found_names)
    LOG.info("Indeks XMLTV %s: %d kanalow, %d kluczy", ckey.split(":", 1)[1], seen_channels, len(index))
    return index


# ---------------------------------------------------------------- mapowanie


def _trail(k: str) -> str:
    m = _TRAIL_DIGITS.search(k)
    return m.group(1) if m else ""


def _channel_key(ch: Channel) -> str:
    if ch.norm_key:
        return ch.norm_key
    from .cleaner import norm
    return norm(ch.clean_name or ch.name)


_ALIASES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "pl_aliases.json")
_EPG_KEYS_SECTION = "_epg_klucze"
_epg_keys_cache: Optional[Dict[str, str]] = None
_RES_TAIL = re.compile(r"(?<=[a-z0-9])\d{3,4}p$")
_ULTRA_TAIL = re.compile(r"(?<=\d)ultra$")
_CANAL_NOPLUS = re.compile(r"^canal(?!plus)(?=[a-z0-9])")


def epg_key_map() -> Dict[str, str]:
    """Sekcja '_epg_klucze' z pl_aliases.json: klucz norm() kanalu -> klucz kanalu w EPG/aliasach.
    Uzywana TYLKO do EPG (nie zmienia nazw, kategorii ani duplikatow w bukietach)."""
    global _epg_keys_cache
    if _epg_keys_cache is None:
        out: Dict[str, str] = {}
        try:
            import json
            with open(_ALIASES_FILE, "r", encoding="utf-8") as fh:
                sec = json.load(fh).get(_EPG_KEYS_SECTION) or {}
            for k, v in sec.items():
                if isinstance(k, str) and isinstance(v, str) and k and v and not k.startswith("_"):
                    out[k] = v
        except (OSError, ValueError, AttributeError) as exc:
            LOG.warning("EPG: nie wczytano %s z pl_aliases.json: %s", _EPG_KEYS_SECTION, exc)
        _epg_keys_cache = out
    return _epg_keys_cache


def epg_key_variants(key: str) -> List[str]:
    """Alternatywne klucze kanalu do szukania EPG (bez klucza wyjsciowego), od najpewniejszych.
    Reguly sa waskie - kazdy wariant musi potem trafic DOKLADNIE w alias albo indeks XMLTV:
    - jawna mapa '_epg_klucze' (np. domoplus -> canalplusdomo),
    - doklejony znacznik dostawcy: 'vip'/'playplus' na poczatku (VIPTVP 3, PLAY+ CANAL+ EXTRA 1),
    - 'canal' bez plusa -> 'canalplus' (PLAY+ CANAL SPORT),
    - rozdzielczosc na koncu (ELEVEN SPORTS 1 4K 3840P), 'ultra' po numerze (CANAL+ EXTRA 1 ULTRA),
    - 'polsat' na koncu -> na poczatku (VIASAT EXPLORE POLSAT -> Polsat Viasat Explore),
    - 'tv' na koncu: bez niego albo na poczatku (ANTENA TV -> Antena, TRWAM TV -> TV Trwam)."""
    if not key:
        return []
    kmap = epg_key_map()
    out: List[str] = []
    seen = {key}
    todo = [key]
    for _ in range(3):                      # reguly skladaja sie (PLAY+ CANAL SPORT -> canalplussport)
        nxt: List[str] = []
        for k in todo:
            cands = []
            if k in kmap:
                cands.append(kmap[k])
            for pre in ("vip", "playplus"):
                if k.startswith(pre) and len(k) > len(pre) + 1:
                    cands.append(k[len(pre):])
            if _CANAL_NOPLUS.match(k):
                cands.append("canalplus" + k[5:])
            for rx in (_RES_TAIL, _ULTRA_TAIL):
                s = rx.sub("", k)
                if s != k and len(s) >= 3:
                    cands.append(s)
            if k.endswith("polsat") and len(k) > 8:
                cands.append("polsat" + k[:-6])
            if k.endswith("tv") and len(k) > 5:
                cands.append(k[:-2])
                cands.append("tv" + k[:-2])
            for c in cands:
                if c and c not in seen:
                    seen.add(c)
                    out.append(c)
                    nxt.append(c)
        todo = nxt
        if not todo:
            break
    return out


def _fuzzy(key: str, keys: List[str]) -> Optional[str]:
    if len(key) < 4:
        return None
    t = _trail(key)
    candidates = [k for k in keys if _trail(k) == t]
    if not candidates:
        return None
    hit = difflib.get_close_matches(key, candidates, n=1, cutoff=FUZZY_CUTOFF)
    return hit[0] if hit else None


def _variant_id(key: str, src: Optional[EpgSource], aliases, index: Dict[str, str]) -> str:
    """Id XMLTV dla wariantow klucza (epg_key_variants): najpierw alias, potem dokladne trafienie w indeksie."""
    for v in epg_key_variants(key):
        if src is not None and aliases is not None:
            alias = aliases.lookup(v)
            if alias is not None:
                xid = (getattr(alias, src.alias_field, "") or "").strip()
                if xid:
                    return xid
        xid = index.get(v, "")
        if xid:
            return xid
    return ""


# ---------------------------------------------------------------- reczne przypisanie (overrides.epg_id)


def _override_keys(ch: Channel) -> List[str]:
    """Klucze overrides.json, pod ktorymi moze byc wpis kanalu (jak w cleaner: id strumienia,
    klucz aliasu, klucz norm)."""
    out = []
    if ch.stream_id is not None:
        try:
            out.append("live:%d" % int(ch.stream_id))
        except (TypeError, ValueError):
            pass
    for k in (ch.alias_key, _channel_key(ch)):
        if k and ("live:" + k) not in out:
            out.append("live:" + k)
    return out


def manual_ids(overrides) -> Dict[str, str]:
    """overrides.json -> {'live:<klucz>': epg_id}. Pusty napis = kanal swiadomie bez programu TV.
    Wpis bez pola epg_id (albo z null) = przypisanie automatyczne."""
    out: Dict[str, str] = {}
    if not isinstance(overrides, dict):
        return out
    for raw_key, val in overrides.items():
        if not isinstance(raw_key, str) or not isinstance(val, dict) or "epg_id" not in val:
            continue
        xid = val.get("epg_id")
        if not isinstance(xid, str):
            continue
        key = raw_key.strip()
        if not key.lower().startswith("live:"):
            continue
        rest = key[5:].strip()
        if rest.isdigit():
            rest = str(int(rest))
        if not rest:
            continue
        out["live:" + rest] = xid.strip()
        if not rest.isdigit():
            try:
                from .cleaner import fix_typos, norm
                alt = fix_typos(norm(rest))
            except Exception:  # noqa: BLE001
                alt = ""
            if alt and ("live:" + alt) not in out:
                out["live:" + alt] = xid.strip()
    return out


def manual_id_for(ch: Channel, manual: Dict[str, str]) -> Optional[str]:
    """Reczne id XMLTV kanalu: None = brak wpisu (automatycznie), "" = bez programu TV."""
    if not manual:
        return None
    for k in _override_keys(ch):
        if k in manual:
            return manual[k]
    return None


def _manual_source(xid: str, order: List[str], indexes: Dict[str, Dict[str, str]],
                   values: Dict[str, set]) -> str:
    """Zrodlo dla recznego id: to, ktorego indeks zawiera id; gdy zaden (np. indeks niedostepny) -
    dostawca, jesli aktywny, a w ostatecznosci pierwsze aktywne zrodlo."""
    for skey in order:
        if xid in values.get(skey, ()):
            return skey
    names = _candidate_ids()
    for skey in order:
        if xid in names.get(skey, ()):
            return skey
    if PROVIDER_KEY in indexes:
        return PROVIDER_KEY
    return order[0] if order else ""


def map_channels(channels: List[Channel], aliases, options, indexes: Dict[str, Dict[str, str]],
                 manual: Optional[Dict[str, str]] = None) -> Dict[str, int]:
    """Przypisanie id XMLTV kanalom. manual = manual_ids(overrides): reczne przypisanie ma
    pierwszenstwo przed aliasami i dopasowaniem automatycznym ("" = kanal bez programu TV)."""
    fuzzy = bool(_opt(options, "epg_fuzzy", True))
    # §17.8: kanal z "EPG i logo z innego kanalu" ma program dawcy (ten sam identyfikator) - nie mapujemy go
    eligible = [ch for ch in channels
                if ch.source_kind == KIND_LIVE and not ch.is_ppv and not ch.is_no_event and ch.ref is not None
                and not getattr(ch, "ref_from", "")]
    counts: Dict[str, int] = {}
    # Kolejnosc jawna: glowne -> zapas -> dostawca. Zrodlo dalsze dostaje tylko kanaly, ktorych
    # wczesniejsze zrodlo (z poprawnie pobranym indeksem) nie pokrywa - EPGImport importuje zrodla
    # po kolei, a nakladajace sie zdarzenia z pozniejszego zrodla nadpisalyby EPG glowne.
    priority = source_order(options)
    order =[k for k in priority if k in indexes] + sorted(k for k in indexes if k not in priority)
    covered = set()   # id(ch) pokrytych przez zrodlo o wyzszym priorytecie albo recznie
    manual_set = set()
    if manual and order:
        values = dict((k, set((indexes.get(k) or {}).values())) for k in order)
        for ch in eligible:
            xid = manual_id_for(ch, manual)
            if xid is None:
                continue
            ch.epg_ids.clear()
            covered.add(id(ch))
            manual_set.add(id(ch))
            if xid:
                skey = _manual_source(xid, order, indexes, values)
                if skey:
                    ch.epg_ids[skey] = xid
                    counts[MANUAL_KEY] = counts.get(MANUAL_KEY, 0) + 1
    # §12.6: "auto" (i "dostawca najpierw") honoruje wskazowke epg_zrodlo z aliasow - np. TVP World ma w
    # iptv-epg.org identyfikator bez audycji, wiec bierze program z epgshare01; "pl" = scisle wg kolejnosci
    hints = {}  # type: Dict[int, int]
    if _opt(options, "epg_priority", "auto") != "pl" and aliases is not None:
        for ch in eligible:
            alias = aliases.lookup(ch.alias_key or _channel_key(ch))
            hs = hint_source(alias) if alias is not None else ""
            if hs and hs in order and indexes.get(hs) and hs != order[0]:
                src_h = _source_by_key(hs)
                if src_h is not None and (getattr(alias, src_h.alias_field, "") or "").strip():
                    hints[id(ch)] = order.index(hs)
    for pos, skey in enumerate(order):
        index = indexes.get(skey) or {}
        src = _source_by_key(skey)
        keys = sorted(index)
        count = 0
        earlier = sum(1 for ch in eligible if id(ch) in covered)
        for ch in eligible:
            if id(ch) in covered:
                if id(ch) not in manual_set:
                    ch.epg_ids.pop(skey, None)
                continue
            if hints.get(id(ch), -1) > pos and skey != PROVIDER_KEY:
                ch.epg_ids.pop(skey, None)     # wskazane zrodlo jest dalej - to pomijamy
                continue
            xid = ""
            if skey == PROVIDER_KEY:
                xid = (ch.epg_id or "").strip()
            else:
                if src is not None and aliases is not None:
                    alias = aliases.lookup(ch.alias_key or _channel_key(ch))
                    if alias is not None:
                        xid = (getattr(alias, src.alias_field, "") or "").strip()
                k = _channel_key(ch)
                if not xid and k:
                    xid = index.get(k, "")
                if not xid and k:
                    xid = _variant_id(k, src, aliases, index)
                if not xid and fuzzy and k:
                    hit = _fuzzy(k, keys)
                    if hit:
                        xid = index[hit]
            if xid:
                ch.epg_ids[skey] = xid
                count += 1
                if index or skey == PROVIDER_KEY:
                    covered.add(id(ch))   # pusty indeks = zrodlo niedostepne -> zapas tez mapujemy
            else:
                ch.epg_ids.pop(skey, None)
        counts[skey] = count
        # zrodlo dalsze szuka tylko kanalow bez programu z wczesniejszych zrodel - 0 tutaj to nie awaria
        LOG.info("EPG %s: zmapowano %d z %d kanalow (juz z wczesniejszych zrodel/recznie: %d, szukano: %d)",
                 skey, count, len(eligible), earlier, len(eligible) - earlier)
    for ch in eligible:
        try:
            ch.epg_manual = id(ch) in manual_set       # dla indeksu kanalow / INFO (S3)
        except AttributeError:
            pass
    if manual_set:
        LOG.info("EPG: reczne przypisanie dla %d kanalow", len(manual_set))
    return counts


def epg_status(ch: Channel) -> Tuple[str, str, str]:
    """(zrodlo, id XMLTV, sposob) dla kanalu po map_channels; sposob: 'manual' | 'auto' | 'none'."""
    for skey in [s.key for s in EPG_SOURCES] + [PROVIDER_KEY] + sorted(ch.epg_ids):
        xid = (ch.epg_ids.get(skey) or "").strip()
        if xid:
            return skey, xid, (MANUAL_KEY if getattr(ch, "epg_manual", False) else "auto")
    return "", "", (MANUAL_KEY if getattr(ch, "epg_manual", False) else "none")


# kanaly, dla ktorych zrodla XMLTV z zalozenia nie maja programu: petle 24/7, VOD, strumienie muzyczne,
# kanaly wydarzen - w pokryciu liczone osobno od "nie dopasowano" (nie sa falszywym alarmem)
# (bez "WYDARZENIA"/"LIVE"/"NOW" w nazwie - to tez zwykle kanaly: Wydarzenia 24, Canal+ Now, MTV Live)
_NO_EPG_NAME = re.compile(r"(?<![A-Z0-9])(?:24\s*/\s*7|VOD|VEVO|DANCE\s*TV|UEFA|PDC|TNT|PPV|EVENTS?)(?![A-Z0-9])")


def no_epg_by_design(ch: Channel) -> bool:
    """True dla kanalu bez programu z zalozenia (24/7, VOD, Vevo/Dance TV, wydarzenia) albo recznie ustawionego
    "Bez programu TV". Dotyczy tylko kanalow bez dopasowania - nie zmienia mapowania."""
    if ch.epg_ids:
        return False
    if getattr(ch, "epg_manual", False):
        return True
    names = [n for n in (ch.name, ch.clean_name) if n]
    if any(_NO_EPG_NAME.search(n.upper()) for n in names) or _NO_EPG_NAME.search((ch.group or "").upper()):
        return True
    try:
        from .cleaner import is_ppv_like_category
    except ImportError:
        return False
    return is_ppv_like_category(ch.group or "")


def coverage(channels: Iterable[Channel], max_missing: int = MAX_MISSING) -> dict:
    """Pokrycie programem TV (state.json 'epg_coverage', UX_SPEC 6.4): kanaly TV (bez radia, PPV,
    NO EVENT) liczone raz na ref. by_source = zrodlo, z ktorego kanal ma program (pierwszenstwo).
    missing = nie dopasowano; expected / expected_names = bez programu z zalozenia (no_epg_by_design)."""
    seen = set()
    total = matched = expected = 0
    by_source: Dict[str, int] = dict((s.key, 0) for s in EPG_SOURCES)
    by_source[PROVIDER_KEY] = 0
    missing: List[str] = []
    expected_names: List[str] = []
    seen_missing: set = set()
    seen_expected: set = set()   # zbiory zamiast "name not in dest" - lista ma tysiace nazw (O(n^2) na ARM)
    for ch in channels:
        # §17.8: kanal z ref_from ma program dawcy - pomijany jak w map_channels (nie "brak programu")
        if ch.source_kind != KIND_LIVE or ch.is_radio or ch.is_ppv or ch.is_no_event or ch.ref is None \
                or getattr(ch, "ref_from", ""):
            continue
        key = ch.ref.base()
        if key in seen:
            continue
        seen.add(key)
        total += 1
        skey, _xid, _how = epg_status(ch)
        if skey:
            matched += 1
            by_source[skey] = by_source.get(skey, 0) + 1
        else:
            name = log.mask(ch.clean_name or ch.name or "")
            dest, seen_d = missing, seen_missing
            if no_epg_by_design(ch):
                expected += 1
                dest, seen_d = expected_names, seen_expected
            if name and name not in seen_d and len(dest) < max_missing:
                seen_d.add(name)
                dest.append(name)
    missing.sort(key=lambda n: n.lower())
    expected_names.sort(key=lambda n: n.lower())
    return {"matched": matched, "total": total, "by_source": by_source, "missing": missing,
            "expected": expected, "expected_names": expected_names}


# ---------------------------------------------------------------- kandydaci do recznego przypisania


def _candidates_path() -> str:
    return os.path.join(compat.path(compat.DATA_DIR), CANDIDATES_FILE)


def save_candidates(names_by_source: Dict[str, List[Tuple[str, List[str]]]]) -> bool:
    """Zapis listy kanalow XMLTV (id + nazwy) ze zrodel publicznych - BEZ zrodla dostawcy (jego adres
    zawiera login i haslo). Zrodlo bez nowej listy (blad pobierania) zachowuje poprzednia."""
    old = _load_candidates()
    sources: Dict[str, list] = {}
    for s in EPG_SOURCES:
        rows = names_by_source.get(s.key)
        if rows:
            sources[s.key] = [[str(x), [str(n) for n in (nm or [])]] for x, nm in rows if x]
        elif old.get(s.key):
            sources[s.key] = old[s.key]
    if not sources:
        return False
    import json
    import time
    data = {"version": CANDIDATES_VERSION, "built": int(time.time()), "sources": sources}
    try:
        compat.ensure_dir(compat.path(compat.DATA_DIR), 0o700)
        compat.atomic_write_text(_candidates_path(), json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n",
                                 0o644)
    except OSError as exc:
        LOG.warning(log.mask("Nie zapisano listy kanalow programu TV: %s" % exc))
        return False
    return True


def _load_candidates() -> Dict[str, list]:
    import json
    raw = compat.read_text(_candidates_path(), "")
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        LOG.warning("Uszkodzony %s - pomijam", CANDIDATES_FILE)
        return {}
    src = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(src, dict):
        return {}
    out: Dict[str, list] = {}
    for key, rows in src.items():
        if not isinstance(rows, list):
            continue
        good = []
        for row in rows:
            if isinstance(row, (list, tuple)) and len(row) == 2 and isinstance(row[0], str) and row[0] \
                    and isinstance(row[1], (list, tuple)):
                good.append([row[0], [str(n) for n in row[1] if isinstance(n, str)]])
        out[str(key)] = good
    return out


def _candidate_ids() -> Dict[str, set]:
    return dict((k, set(r[0] for r in rows)) for k, rows in _load_candidates().items())


def candidates_available() -> bool:
    """False = brak listy (UI: 'Najpierw zrob aktualizacje, zeby pobrac liste programow TV.')."""
    return any(_load_candidates().values())


def list_candidates(channel_name: str, limit: int = 200) -> List[Tuple[str, str, str, float]]:
    """Kanaly XMLTV z ostatniej aktualizacji do recznego przypisania programu: [(epg_id, nazwa
    wyswietlana, klucz zrodla, podobienstwo 0..1)], od najbardziej podobnych do nazwy kanalu.
    Ten sam id w kilku zrodlach wystepuje raz (zrodlo o wyzszym pierwszenstwie)."""
    from .cleaner import norm
    data = _load_candidates()
    if not data:
        return []
    key = norm(channel_name or "")
    variants = [key] + epg_key_variants(key) if key else []
    order = [s.key for s in EPG_SOURCES] + sorted(k for k in data if _source_by_key(k) is None)
    seen = set()
    rows: List[Tuple[float, int, str, str, str]] = []
    n = 0
    for skey in order:
        for xid, names in data.get(skey) or []:
            n += 1
            if xid in seen:
                continue
            seen.add(xid)
            shown = names[0] if names else xid
            score = 0.0
            if variants:
                cands = [norm(x) for x in names] + [norm(_id_key(xid))]
                for v in variants:
                    for c in cands:
                        if not c:
                            continue
                        if c == v:
                            r = 1.0
                        else:
                            r = difflib.SequenceMatcher(None, v, c).ratio()
                            if c.startswith(v) or v.startswith(c):
                                r = max(r, 0.75 + 0.2 * min(len(v), len(c)) / max(len(v), len(c)))
                            if _trail(v) != _trail(c):
                                r *= 0.8          # inny numer kanalu (TVP 1 vs TVP 2) - nizej
                        if r > score:
                            score = r
            rows.append((score, n, xid, shown, skey))
    rows.sort(key=lambda r: (-r[0], r[3].lower(), r[1]))
    limit = max(1, int(limit or 200))
    return [(xid, shown, skey, round(score, 3)) for score, _n, xid, shown, skey in rows[:limit]]


# ---------------------------------------------------------------- pliki EPGImport


def _comment_text(name: str) -> str:
    s = "".join(c for c in (name or "") if ord(c) >= 32)
    while "--" in s:
        s = s.replace("--", "-")
    s = s.strip().rstrip("-").strip()
    return escape(s)


def render_channels_xml(channels: List[Channel], source_key: str) -> str:
    rows = {}
    for ch in channels:
        if ch.ref is None or ch.source_kind != KIND_LIVE:
            continue
        xid = (ch.epg_ids.get(source_key) or "").strip()
        if not xid:
            continue
        ref = ch.ref.epg_ref()
        if (xid, ref) not in rows:
            rows[(xid, ref)] = ch.clean_name or ch.name
    out = ['<?xml version="1.0" encoding="utf-8"?>', "<channels>"]
    for (xid, ref) in sorted(rows):
        out.append(" <channel id=%s>%s</channel> <!-- %s -->" % (quoteattr(xid), escape(ref), _comment_text(rows[(xid, ref)])))
    out.append("</channels>")
    return "\n".join(out) + "\n"


def render_sources_xml(options, source) -> str:
    out = ['<?xml version="1.0" encoding="utf-8"?>', "<sources>", ' <sourcecat sourcecatname="PLMaker">']
    seen = set()
    for s in active_sources(options, source):
        if s.description in seen:
            continue
        seen.add(s.description)
        channels = "%s/%s" % (DEVICE_EPGIMPORT_DIR, channels_filename(s.key))
        out.append('  <source type="gen_xmltv" nocheck="1" offset=%s channels=%s>' % (quoteattr(s.offset), quoteattr(channels)))
        out.append("   <description>%s</description>" % escape(s.description))
        out.append("   <url>%s</url>" % escape(s.url))
        out.append("  </source>")
    out.append(" </sourcecat>")
    out.append("</sources>")
    return "\n".join(out) + "\n"


def _chmod(p: str, mode: int) -> None:
    try:
        os.chmod(p, mode)
    except OSError:
        pass


def write_files(channels: List[Channel], options, source) -> List[str]:
    sources = active_sources(options, source)
    if not sources:
        return remove_files()
    d = compat.path(compat.EPGIMPORT_DIR)
    changed: List[str] = []
    try:
        compat.ensure_dir(d, 0o755)
        wanted = set()
        for s in sources:
            name = channels_filename(s.key)
            wanted.add(name)
            p = os.path.join(d, name)
            if compat.atomic_write_text(p, render_channels_xml(channels, s.key), 0o644):
                changed.append(p)
        for name in sorted(os.listdir(d)):
            if name.startswith("plmaker.") and name.endswith(".channels.xml") and name not in wanted:
                os.remove(os.path.join(d, name))
                changed.append(os.path.join(d, name))
        has_provider = any(s.key == PROVIDER_KEY for s in sources)
        mode = 0o600 if has_provider else 0o644
        p = os.path.join(d, SOURCES_FILE)
        if compat.atomic_write_text(p, render_sources_xml(options, source), mode):
            changed.append(p)
        else:
            _chmod(p, mode)
    except OSError as exc:
        raise BuildError(log.mask("Błąd zapisu plików EPG: %s" % exc))
    if changed:
        LOG.info("EPG: zmienione pliki: %s", ", ".join(os.path.basename(x) for x in changed))
    return changed


class _SafeUnpickler(pickle.Unpickler):
    def find_class(self, module, name):  # tylko typy wbudowane (dict/list/str) - bez obiektow
        raise pickle.UnpicklingError("niedozwolony typ w epgimport.conf: %s.%s" % (module, name))


def _load_conf(p: str):
    with open(p, "rb") as fh:
        data = fh.read()
    if not data:
        return {"sources": []}
    obj = _SafeUnpickler(io.BytesIO(data)).load()
    if not isinstance(obj, dict):
        raise ValueError("nieoczekiwany format")
    src = obj.get("sources")
    if src is None:
        obj["sources"] = []
    elif not isinstance(src, list):
        obj["sources"] = list(src)
    return obj


def enable_in_epgimport(descriptions: List[str]) -> bool:
    """Zaznacza nasze zrodla w epgimport.conf. True = sukces (zapisano albo bylo aktualne)."""
    p = compat.path(EPGIMPORT_CONF)
    conf = {"sources": []}
    if os.path.exists(p):
        try:
            conf = _load_conf(p)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("epgimport.conf nieczytelny (%s) - kopia w epgimport.conf.plmaker-bad, tworze nowy", exc)
            try:
                with open(p, "rb") as fh:
                    compat.atomic_write_bytes(p + ".plmaker-bad", fh.read(), 0o644)
            except OSError:
                pass
            conf = {"sources": []}
    wanted: List[str] = []
    for d in descriptions or []:
        if d and d not in wanted:
            wanted.append(d)
    new_sources = []
    for s in conf["sources"]:
        if isinstance(s, str) and s.startswith(DESCRIPTION_PREFIX) and s not in wanted:
            continue
        if s in new_sources:
            continue
        new_sources.append(s)
    for d in wanted:
        if d not in new_sources:
            new_sources.append(d)
    if new_sources == conf["sources"] and os.path.exists(p):
        return True
    conf["sources"] = new_sources
    try:
        compat.ensure_dir(os.path.dirname(p), 0o755)
        compat.atomic_write_bytes(p, pickle.dumps(conf, protocol=2), 0o644)
    except OSError as exc:
        LOG.error(log.mask("Nie udalo sie zapisac epgimport.conf: %s" % exc))
        return False
    LOG.info("epgimport.conf: zaznaczone zrodla PLMaker: %d", len(wanted))
    return True


def has_enabled_sources() -> bool:
    """True gdy epgimport.conf ma zaznaczone co najmniej jedno zrodlo PLMaker (inaczej EPGImport
    pokazalby popup 'No source file found !')."""
    p = compat.path(EPGIMPORT_CONF)
    try:
        conf = _load_conf(p)
    except Exception:  # noqa: BLE001 - brak/uszkodzony plik
        return False
    return any(isinstance(s, str) and s.startswith(DESCRIPTION_PREFIX) for s in conf.get("sources") or [])


def sources_deselected() -> bool:
    """True tylko gdy epgimport.conf istnieje, da sie go odczytac i NIE ma w nim zaznaczonego zadnego
    zrodla PLMaker (uzytkownik je odznaczyl) - wtedy import wg harmonogramu nie ma sensu. Brak pliku
    albo blad odczytu = False (decyzje zostawiamy EPGImport)."""
    p = compat.path(EPGIMPORT_CONF)
    if not os.path.exists(p):
        return False
    try:
        conf = _load_conf(p)
    except Exception:  # noqa: BLE001
        return False
    return not any(isinstance(s, str) and s.startswith(DESCRIPTION_PREFIX) for s in conf.get("sources") or [])


def mapped_refs() -> set:
    """Refy kanalow z plikow plmaker.*.channels.xml na dysku (to, dla czego EPGImport zapisze program)."""
    d = compat.path(compat.EPGIMPORT_DIR)
    out = set()
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out
    for name in names:
        if not (name.startswith("plmaker.") and name.endswith(".channels.xml")):
            continue
        try:
            root = ET.parse(os.path.join(d, name)).getroot()
        except (OSError, ET.ParseError):
            continue
        for el in root.iter("channel"):
            ref = (el.text or "").strip()
            if ref:
                out.add(ref)
    return out


def sample_mapped_refs(limit: int = 8) -> List[str]:
    """Kilka refow rozlozonych po calej liscie (sprawdzenie cache EPG po starcie)."""
    refs = sorted(mapped_refs())
    if len(refs) <= limit:
        return refs
    step = len(refs) / float(limit)
    return [refs[int(i * step)] for i in range(limit)]


def pending_changes(channels: List[Channel], options, source) -> bool:
    """True gdy write_files zmienilby pliki EPG (do decyzji o kopii zapasowej przed zapisem)."""
    sources = active_sources(options, source)
    d = compat.path(compat.EPGIMPORT_DIR)
    try:
        existing = set(n for n in os.listdir(d) if n.startswith("plmaker."))
    except OSError:
        existing = set()
    if not sources:
        return bool(existing)
    wanted = {channels_filename(s.key): render_channels_xml(channels, s.key) for s in sources}
    wanted[SOURCES_FILE] = render_sources_xml(options, source)
    for name in existing:
        if name.endswith(".channels.xml") and name not in wanted:
            return True
    for name, text in wanted.items():
        if compat.read_text(os.path.join(d, name), None) != text:
            return True
    return False


def _run_import_direct(epgplugin, EPGConfig, session) -> str:
    """Odtworzenie AutoStartTimer.runImport() bez tworzenia drugiej instancji timera (gdy autostart
    EPGImport jeszcze nie powolal globalnego autoStartTimer): zrodla z epgimport.conf -> startImport()."""
    worker = getattr(epgplugin, "epgimport", None)
    start = getattr(epgplugin, "startImport", None)
    if worker is None or not callable(start) or EPGConfig is None:
        return ""
    if getattr(epgplugin, "_session", None) is None:
        epgplugin._session = session        # doneImport() uzywa _session (pytanie o restart, deep standby)
    conf_dir = getattr(epgplugin, "CONFIG_PATH", None) or DEVICE_EPGIMPORT_DIR
    cfg = EPGConfig.loadUserSettings()
    sources = list(EPGConfig.enumSources(conf_dir, filter=cfg["sources"]))
    if not sources:
        LOG.info("EPG: EPGImport nie widzi zaznaczonych zrodel - import pominiety")
        return "brak-zrodel"
    sources.reverse()                        # jak w runImport(): zrodla zdejmowane od konca listy
    worker.sources = sources
    start()
    return "plugin.startImport() (%d zrodel)" % len(sources)


def _start_epgimport(epgplugin, EPGConfig, session) -> str:
    """Uruchamia import wersja-zaleznie. Zwraca opis uzytej sciezki ('' = brak mozliwosci)."""
    # 1) globalna instancja tworzona przez autostart EPGImport (OpenPLi 'autoStartTimer = AutoStartTimer(session)',
    #    oe-alliance 'AutoStartTimer.forSession(session)') - to samo, co robi przycisk "Uruchom import".
    timer = getattr(epgplugin, "autoStartTimer", None)
    if timer is not None and callable(getattr(timer, "runImport", None)):
        timer.runImport()
        return "plugin.autoStartTimer.runImport()"
    # 2) nowsze oe-alliance: klasa ma fabryke forSession (tworzy/zwraca globalna instancje)
    cls = getattr(epgplugin, "AutoStartTimer", None)
    factory = getattr(cls, "forSession", None) if cls is not None else None
    if callable(factory):
        factory(session).runImport()
        return "AutoStartTimer.forSession(session).runImport()"
    # 3) brak instancji timera (np. EPGImport 1.1 bez forSession, autostart jeszcze nie przeszedl)
    return _run_import_direct(epgplugin, EPGConfig, session)


RETRY_POLL_S = 30
RETRY_MAX_POLLS = 240            # 2 h czekania na koniec trwajacego importu
_retry = {"timer": None, "polls": 0}


def _queue_retry() -> None:
    """Jeden ponowny import po zakonczeniu trwajacego (sprawdzane co 30 s, watek GUI)."""
    _retry["polls"] = 0
    if _retry["timer"] is None:
        _retry["timer"] = compat.new_timer(_retry_tick)
    try:
        if not _retry["timer"].isActive():
            _retry["timer"].start(RETRY_POLL_S * 1000, False)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("EPG: nie udalo sie zaplanowac ponowienia importu: %s", exc.__class__.__name__)


def _retry_tick() -> None:
    _retry["polls"] += 1
    running, _text = import_status()
    if running and _retry["polls"] < RETRY_MAX_POLLS:
        return
    try:
        _retry["timer"].stop()
    except Exception:  # noqa: BLE001
        pass
    if not running:
        LOG.info("EPG: poprzedni import zakonczony - uruchamiam ponowny dla nowych kanalow")
        trigger_import()


def trigger_import(retry_if_running: bool = True) -> bool:
    """Uruchamia import EPGImport (TYLKO watek GUI). False gdy brak pluginu, sesji lub import juz trwa.
    retry_if_running: po zmianie channels.xml ponow import po trwajacym; False = samo "pobierz teraz"
    (trwajacy import wystarczy, bez drugiego pelnego przebiegu).
    Nigdy nie rzuca wyjatku (blad cudzego pluginu nie moze wywrocic GUI)."""
    if not compat.in_gui_thread():
        # eTimer (ponowienie) i gniazda EPGImport tylko w watku GUI - przekazanie do petli Enigmy
        fn = trigger_import if retry_if_running else (lambda: trigger_import(False))
        if compat.call_in_gui(fn):
            LOG.info("EPG: import zlecony z watku roboczego - przekazany do watku GUI")
        return False
    if compat.is_shutting_down():          # EPGImport otwiera gniazda Twisted - nie w trakcie zamykania
        LOG.info("EPG: zamykanie Enigmy - import EPG pominiety")
        return False
    try:
        session = compat.get_session()
    except Exception:  # noqa: BLE001
        session = None
    if session is None:
        LOG.info("EPG: brak sesji - import EPG pominiety")
        return False
    try:
        from Plugins.Extensions.EPGImport import plugin as epgplugin  # type: ignore
    except Exception as exc:  # noqa: BLE001 - ImportError albo blad importu cudzego modulu
        LOG.info("EPG: EPGImport nie jest dostepny (%s) - import EPG pominiety", exc.__class__.__name__)
        return False
    try:
        from Plugins.Extensions.EPGImport import EPGConfig  # type: ignore
    except Exception:  # noqa: BLE001
        EPGConfig = getattr(epgplugin, "EPGConfig", None)
    try:
        running = getattr(epgplugin, "epgimport", None)
        if running is not None and running.isImportRunning():
            if not retry_if_running:
                LOG.info("EPG: import EPGImport juz trwa - bez ponowienia")
                return False
            # trwajacy import ma stare channels.xml - nowe kanaly dostana EPG dopiero z kolejnego
            LOG.info("EPG: import EPGImport juz trwa - ponowie po jego zakonczeniu")
            _queue_retry()
            return False
        if EPGConfig is not None:
            EPGConfig.channelCache = {}     # nowe refy w channels.xml - wymus ponowne wczytanie
        how = _start_epgimport(epgplugin, EPGConfig, session)
    except Exception as exc:  # noqa: BLE001 - blad cudzego pluginu nie moze wywrocic GUI
        LOG.error(log.mask("EPG: blad uruchamiania importu: %s: %s" % (exc.__class__.__name__, exc)))
        return False
    if not how:
        LOG.warning("EPG: nieznana wersja EPGImport (brak autoStartTimer/forSession/startImport) - "
                    "uruchom import recznie z menu EPGImport")
        return False
    if how == "brak-zrodel":
        return False
    LOG.info("EPG: uruchomiono import EPGImport przez %s", how)
    return True


def import_sources_left():
    """Ile zrodel EPGImport czeka jeszcze w kolejce (bez biezacego); None = nie wiadomo."""
    try:
        from Plugins.Extensions.EPGImport import plugin as epgplugin  # type: ignore
        left = getattr(getattr(epgplugin, "epgimport", None), "sources", None)
        return len(left) if isinstance(left, list) else None
    except Exception:  # noqa: BLE001
        return None


def import_status():
    """(trwa, tekst) importu EPGImport do okna postepu. Nigdy nie rzuca (cudzy plugin, rozne wersje)."""
    try:
        from Plugins.Extensions.EPGImport import plugin as epgplugin  # type: ignore
        imp = getattr(epgplugin, "epgimport", None)
        if imp is None:
            return False, ""
        running = bool(imp.isImportRunning())
        lines = []
        src = getattr(imp, "source", None)
        desc = getattr(src, "description", "") if src is not None else ""
        if desc:
            lines.append("Źródło: %s" % desc)
        try:
            n = int(getattr(imp, "eventCount", 0) or 0)
            if n:
                lines.append("Zapisano audycji: %s" % format(n, ",").replace(",", " "))
        except (TypeError, ValueError):
            pass
        left = getattr(imp, "sources", None)
        if isinstance(left, list) and running:
            lines.append("Pozostało źródeł: %d" % len(left))
        return running, "\n".join(lines)
    except Exception:  # noqa: BLE001
        return False, ""


def remove_files() -> List[str]:
    d = compat.path(compat.EPGIMPORT_DIR)
    removed: List[str] = []
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return removed
    for name in names:
        p = os.path.join(d, name)
        if name.startswith("plmaker.") and os.path.isfile(p):
            try:
                os.remove(p)
                removed.append(p)
            except OSError as exc:
                LOG.warning(log.mask("Nie usunieto %s: %s" % (name, exc)))
    return removed
