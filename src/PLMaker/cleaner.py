# -*- coding: utf-8 -*-
# PLMaker - czyszczenie listy: normalizacja nazw, kanaly PL, filtry, deduplikacja,
# kategorie, literowki oraz plany bukietow live / VOD / seriali.
# Licencja: GPL-2.0-or-later. Kod napisany od zera dla PLMaker.
# Copyright (C) 2026 Grabowski98
#
# Modul nie importuje enigma2, twisted, settings, ui ani plugin. Nie wykonuje I/O
# sieciowego; odczyt plikow tylko data/pl_aliases.json (load_aliases) i data/order_pl.json (load_order).
from __future__ import annotations

import copy
import json
import os
import re
import unicodedata
import zlib
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from . import model as _model
from .model import (
    KIND_EPISODE,
    KIND_LIVE,
    KIND_SERIES,
    KIND_VOD,
    LIVE_CATEGORIES,
    BouquetPlan,
    Channel,
    Marker,
    Options,
    SeriesInfo,
)
from .log import get_logger

LOG = get_logger(__name__)

PROGRESS_EVERY = 500    # process_live: co tyle kanalow postep na ekranie (na ARM to sekundy pracy)

__all__ = [
    "QUAL_ANY", "QUAL_TAIL", "TYPO_FIXES", "KEEP_UPPER", "norm", "legacy_snp", "fix_typos",
    "AliasEntry", "AliasDB", "load_aliases", "set_aliases", "detect_quality", "is_marker", "is_ppv",
    "is_no_event", "is_adult", "detect_country", "is_pl_category", "clean_display_name",
    "target_category", "make_accept", "apply_overrides", "CleanResult", "process_live",
    "process_vod", "select_series", "build_series_plans", "norm_title", "slug",
    "apply_name_trim", "parse_strip_prefixes", "DEFAULT_FAVOURITES", "favourite_names",
    # 1.1 (UX_SPEC sekcja 5 i 8)
    "clean_bouquet_title", "category_match_key", "is_ppv_category", "regional_city_key", "channel_key",
    "name_example", "name_too_short", "m3u_category_id", "category_id_of", "preselect_category",
    "variant_reason", "SKIP_REASONS", "QUALITY_PREF_LABELS", "REGIONAL_KEYS", "default_aliases",
]

# ---------------------------------------------------------------------------
# Stale normalizacji
# ---------------------------------------------------------------------------

# tokeny technicznie opisujace strumien - usuwane z klucza w dowolnym miejscu
QUAL_ANY = {"raw", "vip", "na", "hevc", "h265", "h264", "fhd", "uhd", "backup", "alt", "50fps", "60fps",
            "fps", "lq", "hq", "multi", "orig", "ott", "pl", "polska", "poland"}
# tokeny jakosci usuwane tylko z konca nazwy (zostaje zawsze >= 1 token)
QUAL_TAIL = {"hd", "sd", "4k", "8k", "fullhd", "1080p", "720p", "hdr"}

# Literowki u dostawcow, po kluczu norm() -> poprawny klucz z pl_aliases.json
TYPO_FIXES = {
    "alleinoplus": "alekinoplus",       # "PL VIP AlLE INO+ RAW" (audyt)
    "allekinoplus": "alekinoplus",
    "alekinplus": "alekinoplus",
    "aleinoplus": "alekinoplus",
    "alekinoplu": "alekinoplus",
    "tvnfabua": "tvnfabula",            # "Fabuła" po legacy (zgubione "ł")
    "teletonplus": "teletoonplus",
    "teletoonplu": "teletoonplus",
    "nickelodean": "nickelodeon",
    "nickelodeom": "nickelodeon",
    "discoverychanel": "discoverychannel",
    "natinalgeographic": "nationalgeographic",
    "nationalgeografic": "nationalgeographic",
    "polsatsprot1": "polsatsport1",
    "polsatsprot2": "polsatsport2",
    "polstasport1": "polsatsport1",
    "eurosprot1": "eurosport1",
    "eurosprot2": "eurosport2",
    "cartonnetwork": "cartoonnetwork",
    "cartoonnetwrok": "cartoonnetwork",
    "tvpinf0": "tvpinfo",
    "tvn24bisd": "tvn24bis",
    "polsatcafee": "polsatcafe",
    "minimniplus": "miniminiplus",
    "minminiplus": "miniminiplus",
}

# slowa zachowujace wielkie litery przy tytulowaniu nazw pisanych CAPS LOCKIEM
KEEP_UPPER = {
    "TV", "TVN", "TVP", "HBO", "AXN", "BBC", "CNN", "MTV", "TLC", "HD", "FHD", "UHD", "SD", "4K", "ID", "FX",
    "AMC", "TNT", "CBS", "DTX", "HGTV", "ABC", "VOX", "NHL", "NBA", "NFL", "UFC", "KSW", "MMA", "F1", "ESPN",
    "ITV", "RTL", "ZDF", "ARD", "PL", "XD", "JR", "TVS", "TTV", "WP", "EWTN", "TBN", "VOD", "PPV", "RAW",
    "VIP", "USA", "UK", "CI", "NBC", "ATM", "TV4", "TV6", "TVR", "BCN", "WTK", "TVT", "TVK", "ESKA", "POLO",
    "DAZN", "MGM", "BET", "VH1", "CMT", "SBS", "PBS", "ORF", "SAT", "RAI", "ERT", "BTV", "RTP", "RTV",
}

_SMALL_WORDS = {"i", "w", "z", "na", "do", "od", "po", "o", "a", "u", "ze", "we", "the", "of", "and", "de", "la"}

# prefiksy kraju w nazwie live (z separatorem); spacja jako separator tylko dla PL
_COUNTRY_CODES = {
    "PL", "POL", "UK", "GB", "EN", "ENG", "US", "USA", "DE", "GER", "AT", "CH", "FR", "IT", "ES", "PT", "NL",
    "BE", "DK", "SE", "SW", "NO", "FI", "IE", "CZ", "CS", "SK", "HU", "RO", "BG", "GR", "TR", "RU", "UA",
    "BY", "LT", "LV", "EE", "HR", "SR", "RS", "BA", "SI", "MK", "AL", "ME", "PK", "AR", "AF", "CA", "MX",
    "BR", "AU", "NZ", "ZA", "YU", "EXYU", "ARA", "ARB", "AFR", "LAT", "KU", "KR", "JP", "CN", "HK", "TW",
    "PH", "TH", "VN", "MY", "IL", "IR", "IQ", "SA", "AE", "QA", "KZ", "AZ", "GE", "AM", "LU", "CY", "MT",
    "IND", "ITA", "FRA", "ESP", "NED", "SWE", "NOR", "DEN", "FIN", "CZE", "SVK", "HUN", "ROU", "RUS", "UKR",
    "TUR", "GRE", "POR", "BRA", "MEX", "CAN", "AUS", "LAM", "MENA", "ASIA", "INT",
}
_PL_WORDS = {"PL", "POL", "POLSKA", "POLAND", "POLSKIE", "POLSKI"}

_LIVE_KEYS = [k for k, _ in LIVE_CATEGORIES]
_LIVE_LABELS = dict(LIVE_CATEGORIES)

_TVP3_CITIES = [
    "bialystok", "bydgoszcz", "gdansk", "gorzowwielkopolski", "gorzow", "katowice", "kielce", "krakow",
    "lublin", "lodz", "olsztyn", "opole", "poznan", "rzeszow", "szczecin", "warszawa", "wroclaw",
]

# ---------------------------------------------------------------------------
# Wyrazenia regularne
# ---------------------------------------------------------------------------

_NORM_PREFIX_RE = re.compile(r"^\W*(?:pl|pol|polska|poland)\s*(?:[|:\-–▎\]]+\s*|\s+)", re.I)
_BRACKET_RE = re.compile(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_SPACES_RE = re.compile(r"\s+")
_MARKER_RE = re.compile(r"^\s*#{2,}.*#{2,}\s*$")
_MARKER_DECOR_RE = re.compile(r"^\s*([=*~\-])\1{1,}.*\1{2,}\s*$")
_ONLY_DECOR_RE = re.compile(r"^[\s#=\-*~_]+$")
_NO_EVENT_RE = re.compile(r"\bNO[\s_\-]*(?:EVENT|STREAM)|\bOFFLINE\b|\bBRAK\s+(?:TRANSMISJI|WYDARZENIA)\b")
_PPV_RE = re.compile(r"(?<![A-Z0-9])(?:PPV|PAY[\s\-]*PER[\s\-]*VIEW)(?![A-Z0-9])")
# 01.12.2026 (B6): "Adult Swim" to blok kreskowek (nie 18+) - wykluczony w kazdej pisowni (spacja, lacznik,
# podkreslenie); w nazwach wielowyrazowych lacznik i podkreslenie licza sie jak spacja.
_SEP = r"[\s\-_]+"
_ADULT_RE = re.compile(
    r"(?<![A-Z0-9])(?:XXX+|ADULTS?(?![\s\-_]*SWIM)|FOR{s}ADULTS|DOROSLI|DOROSLYCH|DLA{s}DOROSLYCH|EROTIC|EROTICA|"
    r"EROTYK|EROTYCZNE|EROTYCZNY|PORN|PORNO|DORCEL|HUSTLER|BRAZZERS|PLAYBOY|PENTHOUSE|REDLIGHT|EXTASY|"
    r"BABESTATION|EROX|EROXXX|PASSION{s}XXX|BLUE{s}HUSTLER|PRIVATE{s}(?:TV|SPICE|HD|SD|GOLD|BLUE|CHANNEL))"
    r"(?![A-Z0-9])"
    r"|(?<![0-9])18\s*\+|\+\s*18(?![0-9])"
    r"|(?<![A-Z0-9])PRIVATE\s*$".format(s=_SEP)
)
_PL_CAT_RE = re.compile(r"(?<![A-Z0-9])(?:PL|POL|POLSKA|POLSKIE|POLSKI|POLAND|LEKTOR|DUBBING|NAPISY)(?![A-Z0-9])")
_PREFIX_ANY_RE = re.compile(
    r"^[^A-Za-z0-9]*([A-Za-z]{2,4})[^A-Za-z0-9\s]*?\s*(?:[|:\-–▎\]\)]+)\s*")
_PREFIX_PL_SPACE_RE = re.compile(r"^[^A-Za-z0-9]*(PL|POL|POLSKA|POLAND)\s+", re.I)
_HOLIDAY_RE = re.compile(r"SWIETA|SWIATECZN|CHRISTMAS|XMAS|BOZE\s*NARODZENIE|WIGILI")
_REGIONAL_GROUP_RE = re.compile(r"REGIONAL|REGIONALN|LOKALN")
_RADIO_GROUP_RE = re.compile(r"(?<![A-Z0-9])(?:RADIO|RADIA|RADIOS|RADIOSTACJE)(?![A-Z0-9])")
_SXXEYY_RE = re.compile(r"\bS(\d{1,3})\s*[\.\-_ ]?\s*E(\d{1,4})\b", re.I)
_YEAR_PAREN_RE = re.compile(r"[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]")
_YEAR_TAIL_RE = re.compile(r"(?:\s+-\s*|\s+)((?:19|20)\d{2})\s*$")
_VOD_QUAL = {"4k", "uhd", "fhd", "hd", "sd", "1080p", "720p", "2160p", "480p", "576p", "hevc", "h265", "h264",
             "x265", "x264", "hdr", "hdr10", "raw", "vip", "fullhd", "multi", "lq", "hq", "8k", "dv"}

_QUAL_RULES = [
    ("RAW", re.compile(r"(?<![A-Z0-9])RAW(?![A-Z0-9])")),
    ("UHD", re.compile(r"(?<![A-Z0-9])(?:4K|8K|UHD|2160P?)(?![A-Z0-9])")),
    ("FHD", re.compile(r"(?<![A-Z0-9])(?:FHD|FULL\s*HD|1080[PI]?)(?![A-Z0-9])")),
    ("HD", re.compile(r"(?<![A-Z0-9])(?:HD|720P|HDR)(?![A-Z0-9])")),
    ("SD", re.compile(r"(?<![A-Z0-9])(?:SD|576P|480P|LQ)(?![A-Z0-9])")),
]

_QUALITY_ORDER = {
    "hd_first": ["HD", "FHD", "UHD", "RAW", "SD", ""],
    "uhd_first": ["UHD", "FHD", "HD", "RAW", "SD", ""],
    "raw_first": ["RAW", "HD", "FHD", "UHD", "SD", ""],
    "keep_all": ["HD", "FHD", "UHD", "RAW", "SD", ""],
}
_QUALITY_LABEL = {"UHD": "4K", "FHD": "FHD", "HD": "HD", "SD": "SD", "RAW": "RAW"}

# §14.6: kolejnosc preferencji jakosci ustawiana przez uzytkownika (lista przesuwana)
QUALITY_TOKENS = ("FHD", "HD", "UHD", "SD", "RAW")
DEFAULT_QUALITY_ORDER = "FHD,HD,UHD,SD,RAW"            # "najwyzsza dostepna bez RAW"
LEGACY_QUALITY_ORDERS = {                             # migracja wartosci 1.1 na rownowazne kolejnosci
    "hd_first": "HD,FHD,UHD,RAW,SD",
    "uhd_first": "UHD,FHD,HD,RAW,SD",
    "raw_first": "RAW,HD,FHD,UHD,SD",
}
QUALITY_ORDER_LABELS = {
    "FHD": "FHD (1080p)",
    "HD": "HD (720p)",
    "UHD": "UHD / 4K",
    "SD": "SD",
    "RAW": "RAW – surowy sygnał",
}
QUALITY_ORDER_HINTS = {
    "FHD": "Full HD, 1080 linii. Zwykle najlepszy wybór.",
    "HD": "HD, 720 linii. Mniej danych, rzadziej się zacina.",
    "UHD": "4K / UHD. Najostrzejszy obraz, ale potrzebuje szybkiego łącza i dekodera z HEVC.",
    "SD": "Niska rozdzielczość. Tylko gdy nie ma innej wersji.",
    "RAW": "RAW = surowy sygnał od nadawcy, bez przekodowania. Często najlepsza jakość, czasem mniej stabilny.",
}
_QUALITY_ALIASES = {"4K": "UHD", "8K": "UHD", "2160P": "UHD", "1080P": "FHD", "FULLHD": "FHD", "720P": "HD"}


class QualityOrder(tuple):
    """Kolejnosc jakosci (najlepsza pierwsza) z ustawienia quality_order; auto=True: najpierw wynik testu
    strumieni. "" (wersja bez oznaczenia) stoi tuz za SD - kolejnosc 1.1 przenosi sie 1:1."""
    auto = False


def parse_quality_order(value) -> List[str]:
    """'FHD, HD,4k' -> ['FHD', 'HD', 'UHD', 'SD', 'RAW']: znane tokeny bez powtorzen, brakujace dopisane
    w kolejnosci domyslnej. Wartosc 1.1 (hd_first...) -> rownowazna kolejnosc."""
    if isinstance(value, str) and value.strip() in LEGACY_QUALITY_ORDERS:
        value = LEGACY_QUALITY_ORDERS[value.strip()]
    out = []  # type: List[str]
    for raw in _as_list(value):
        t = raw.strip().upper().replace(" ", "")
        t = _QUALITY_ALIASES.get(t, t)
        if t in QUALITY_TOKENS and t not in out:
            out.append(t)
    for t in DEFAULT_QUALITY_ORDER.split(","):
        if t not in out:
            out.append(t)
    return out


def quality_order_value(tokens) -> str:
    """Lista tokenow (np. z listy przesuwanej) -> wartosc configu quality_order."""
    return ",".join(parse_quality_order(list(tokens or [])))


def quality_pref(options):
    """Ustawienie "Wersje kanalu" do porownan: "keep_all", klucz 1.1 (hd_first...) albo QualityOrder."""
    pref = str(_opt(options, "quality_pref", "order") or "order")
    if pref == "keep_all" or pref in _QUALITY_ORDER:
        return pref
    order = parse_quality_order(_opt(options, "quality_order", DEFAULT_QUALITY_ORDER))
    order.insert(order.index("SD") + 1, "")   # bez oznaczenia: tuz za SD (jak w 1.1)
    qo = QualityOrder(order)
    qo.auto = pref == "auto_test"
    return qo


# §14.6: wyniki testu strumieni {stream_id: punkty} (> 0 = dziala, 0 = nie dziala); ustawia worker
_STREAM_SCORES = {}  # type: Dict[int, float]


def set_stream_scores(scores) -> None:
    global _STREAM_SCORES
    out = {}
    for k, v in (scores or {}).items():
        try:
            out[int(k)] = float(v)
        except (TypeError, ValueError):
            continue
    _STREAM_SCORES = out


def _variant_rank(ch: Channel, pref) -> tuple:
    """(wynik testu, punkty, ranking jakosci) - mniejsze = lepsze. Test liczy sie tylko w trybie auto_test."""
    q = _quality_rank(ch.quality, pref)
    if getattr(pref, "auto", False) and _STREAM_SCORES and ch.stream_id is not None:
        s = _STREAM_SCORES.get(int(ch.stream_id))
        if s is None:
            return (1, 0.0, q)
        return (0, -s, q) if s > 0 else (2, 0.0, q)
    return (0, 0.0, q)

# slowa kluczowe kategorii (tekst po _fold().upper())
_CATEGORY_WORDS = [
    ("sport", re.compile(r"SPORT|(?<![A-Z])(?:NBA|NHL|NFL|UFC|KSW|MMA|F1|GOLF|BOKS|FIGHT)(?![A-Z])")),
    ("informacyjne", re.compile(r"INFO|NEWS|WIADOMOSCI")),
    ("filmy_seriale", re.compile(r"FILM|MOVIE|SERIAL|KINO|CINEMA|SERIES")),
    ("dokumentalne", re.compile(r"DOKU|DOCU|DISCOVERY|HISTORY|HISTORIA|NATURE|NATGEO|GEOGRAPHIC|LIFESTYLE|STYL|"
                                r"KUCHNIA|PODROZE|TRAVEL")),
    ("dzieci", re.compile(r"KIDS|BAJKI|DZIEC|JUNIOR|CARTOON|DISNEY|NICK|BABY|TOON")),
    ("muzyka", re.compile(r"MUZY|MUSIC|DISCO|(?<![A-Z])(?:MTV|POLO|VH1|HITS?)(?![A-Z])")),
    ("inne", re.compile(r"RELIGI|KATOLIC|TRWAM|EWTN")),
]

_ALIAS_CAT_MAP = {"lifestyle": "dokumentalne", "religijne": "inne"}

# ---------------------------------------------------------------------------
# Funkcje pomocnicze
# ---------------------------------------------------------------------------


def _fold(text: str) -> str:
    """Usuwa polskie i inne znaki diakrytyczne (l z kreska -> l)."""
    if not text:
        return ""
    s = text.replace("ł", "l").replace("Ł", "L")
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


def _up(text: str) -> str:
    return _fold(text or "").upper()


def _sort_text(text: str) -> str:
    return _fold(text or "").casefold().strip()


def _opt(options, name: str, default):
    value = getattr(options, name, default)
    return default if value is None else value


def _as_list(value) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = value.split(",")
    else:
        items = list(value)
    out = []
    for item in items:
        s = str(item).strip()
        if s:
            out.append(s)
    return out


def _crc6(text: str) -> str:
    return "%06x" % (zlib.crc32(text.encode("utf-8")) & 0xFFFFFF)


def _collapse(text: str) -> str:
    return _SPACES_RE.sub(" ", text or "").strip()


# ---------------------------------------------------------------------------
# Normalizacja nazw
# ---------------------------------------------------------------------------


def _bracket_repl(match) -> str:
    inner = match.group(1).strip().lower()
    if inner in QUAL_ANY or inner in QUAL_TAIL:
        return " "
    return " " + match.group(1) + " "


def norm(name: str) -> str:
    """Klucz kanalu live: bez prefiksu kraju, jakosci, znakow specjalnych i diakrytykow."""
    if not name:
        return ""
    s = _fold(name).strip()
    s = _NORM_PREFIX_RE.sub("", s, count=1)
    s = s.lower().replace("&", " and ").replace("+", " plus ")
    s = _BRACKET_RE.sub(_bracket_repl, s)
    tokens = [t for t in _NON_ALNUM_RE.split(s) if t and t not in QUAL_ANY]
    while len(tokens) > 1 and tokens[-1] in QUAL_TAIL:
        tokens.pop()
    key = "".join(tokens)
    if key.startswith("cplus"):
        key = "canalplus" + key[5:]
    return key


# ---------------------------------------------------------------------------
# Ucinanie nazw (opcje name_strip_*)
# ---------------------------------------------------------------------------


def parse_strip_prefixes(value) -> List[str]:
    """'PL ,PL|,PL:' -> ['PL ', 'PL|', 'PL:'] - od najdluzszego.

    Spacje na poczatku pozycji (po przecinku) sa pomijane, spacja na koncu zostaje
    (jest czescia prefiksu, np. "PL "). Puste pozycje sa pomijane.
    """
    if value is None:
        return []
    items = value.split(",") if isinstance(value, str) else [str(v) for v in value]
    out = []
    for item in items:
        p = item.lstrip()
        if p.strip() and p not in out:
            out.append(p)
    out.sort(key=lambda p: -len(p))
    return out


def _strip_count(options, name: str) -> int:
    try:
        n = int(_opt(options, name, 0))
    except (TypeError, ValueError):
        return 0
    return max(0, min(10, n))


def _cut_on_boundary(s: str, pos: int) -> bool:
    """True gdy ciecie na pozycji pos nie rozcina slowa: znak przed lub po cieciu nie jest litera/cyfra.

    "PL TVN" ciete po 3 -> tak (spacja); "PLAY+ CANAL" po 3 -> nie ("PLA|Y+"); "Avatar" po 3 -> nie.
    """
    if pos <= 0 or pos >= len(s):
        return True
    return not s[pos - 1].isalnum() or not s[pos].isalnum()


def apply_name_trim(name: str, options) -> str:
    """Ucina nazwe wg opcji: name_strip_start, name_strip_end, potem najdluzszy pasujacy prefiks
    z name_strip_prefixes (bez wzgledu na wielkosc liter), na koncu spacje. Czysta funkcja.

    Ucinanie N znakow dziala tylko na granicy slowa (np. "PL TVN 24" -> "TVN 24"), zeby nazwy bez
    prefiksu ("PLAY+ ...", tytuly VOD) nie byly okaleczane - wtedy nazwa zostaje bez zmian.

    Prefiks konczacy sie litera/cyfra pasuje tylko na granicy slowa ("PL" nie utnie "PLAY+").
    Gdy wynik bylby pusty - zwraca oryginal.
    """
    s = _trim_raw(name, options)
    return s if s else (name or "")


def _trim_raw(name: str, options) -> str:
    """Jak apply_name_trim, ale pusty wynik zostaje pusty (do wykrywania zbyt duzego uciecia)."""
    if not name:
        return name or ""
    start = _strip_count(options, "name_strip_start")
    end = _strip_count(options, "name_strip_end")
    prefixes = parse_strip_prefixes(_opt(options, "name_strip_prefixes", ""))
    if not start and not end and not prefixes:
        return name
    s = unicodedata.normalize("NFC", name)
    if start and _cut_on_boundary(s, start):
        s = s[start:]
    if end and (end >= len(s) or _cut_on_boundary(s, len(s) - end)):
        s = s[:-end] if end < len(s) else ""
    if prefixes and s:
        for p in prefixes:
            if s[:len(p)].casefold() != p.casefold():
                continue
            if p[-1].isalnum() and len(s) > len(p) and s[len(p)].isalnum():
                continue
            s = s[len(p):]
            break
    return s.strip()


# domyslna lista ulubionych (gdy uzytkownik nie podal wlasnej i favourites_default == True)
DEFAULT_FAVOURITES = [
    "TVP 1", "TVP 2", "TVN", "Polsat", "TVN24", "TVP Info", "Polsat News", "TV4", "TV Puls", "TVN 7", "TTV",
    "Polsat Sport 1", "TVP Sport", "Eurosport 1", "Canal+ Sport", "HBO", "Canal+ Premium", "Discovery Channel",
    "National Geographic", "TVP ABC", "MiniMini+", "Cartoon Network",
]


def favourite_names(options) -> List[str]:
    """Lista ulubionych uzytkownika; pusta + favourites_default -> DEFAULT_FAVOURITES."""
    names = _as_list(_opt(options, "favourites", []))
    if not names and bool(_opt(options, "favourites_default", True)):
        return list(DEFAULT_FAVOURITES)
    return names


def legacy_snp(name: str) -> str:
    """Nazwa SNP jak w OpenATV (Picon.py): NFKD, &->and, +->plus, *->star, tylko [a-z0-9]."""
    if not name:
        return ""
    s = unicodedata.normalize("NFKD", name).lower()
    s = s.replace("&", "and").replace("+", "plus").replace("*", "star")
    s = re.sub(r"[^a-z0-9]", "", s)
    return re.sub(r"(fhd|uhd|hd|sd|4k)$", "", s)


def fix_typos(key: str) -> str:
    if not key:
        return ""
    return TYPO_FIXES.get(key, key)


def norm_title(title: str) -> str:
    """Klucz tytulu VOD / serialu (bez prefiksu PL, roku w nawiasie i tokenow jakosci)."""
    if not title:
        return ""
    s = _fold(title).strip()
    s = _NORM_PREFIX_RE.sub("", s, count=1)
    s = _YEAR_PAREN_RE.sub(" ", s)
    s = s.lower().replace("&", " and ")
    tokens = [t for t in _NON_ALNUM_RE.split(s) if t]
    kept = [t for t in tokens if t not in _VOD_QUAL]
    if not kept:
        kept = tokens
    return "".join(kept)


def slug(text: str, maxlen: int = 40) -> str:
    """ASCII [a-z0-9_]; gdy obcieto - dopisuje '_' + crc32 (6 znakow hex)."""
    raw = text or ""
    s = _fold(raw).lower()
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    if not s:
        s = "x" + _crc6(raw)
    maxlen = max(int(maxlen), 8)
    if len(s) > maxlen:
        s = s[:maxlen - 7].rstrip("_") + "_" + _crc6(raw)
    return s


def _unique_slug(text: str, used: set, maxlen: int = 40, prefix: str = "") -> str:
    base = prefix + slug(text, maxlen)
    key = base
    if key in used:
        key = base + "_" + _crc6(text)
        n = 2
        while key in used:
            key = "%s_%s_%d" % (base, _crc6(text), n)
            n += 1
    used.add(key)
    return key


# ---------------------------------------------------------------------------
# Baza aliasow
# ---------------------------------------------------------------------------

_ALIAS_FIELDS = ("nazwa", "epg_id", "epg_id_epgshare01", "epg_id_epgovh", "epg_zrodlo", "picon_snp", "picon_tvlogos", "picon_piconsorg",
                 "kategoria", "alias_od")


@dataclass
class AliasEntry:
    key: str
    nazwa: str = ""
    epg_id: str = ""
    epg_id_epgshare01: str = ""
    epg_id_epgovh: str = ""                # §12: id w epg.ovh
    epg_zrodlo: str = ""                   # §12.6: zrodlo z najlepszymi danymi dla kanalu (pomiar offline)
    picon_snp: str = ""
    picon_tvlogos: str = ""
    picon_piconsorg: str = ""
    kategoria: str = ""
    alias_od: str = ""


def _s(value) -> str:
    return "" if value is None else str(value)


class AliasDB:
    """Odczyt pl_aliases.json. lookup() rozwiazuje alias_od i literowki (fix_typos)."""

    def __init__(self, data: dict):
        self._data = {}
        self._order = {}
        if not isinstance(data, dict):
            data = {}
        for key, rec in data.items():
            if not isinstance(key, str) or key.startswith("_") or not isinstance(rec, dict):
                continue
            self._data[key] = rec
        rank = 0
        for key, rec in self._data.items():
            if not _s(rec.get("alias_od")) or _s(rec.get("alias_od")) == key:
                self._order[key] = rank
                rank += 1
        self._cache = {}

    def __len__(self) -> int:
        return len(self._data)

    def __contains__(self, key) -> bool:
        return self.lookup(key) is not None

    def keys(self) -> List[str]:
        return list(self._data.keys())

    def rank(self, key: str) -> int:
        """Pozycja kanalu kanonicznego w pliku (sortowanie canonical); brak -> duza liczba."""
        return self._order.get(key, 1000000)

    def lookup(self, key: str) -> Optional[AliasEntry]:
        if not key:
            return None
        if key in self._cache:
            return self._cache[key]
        fixed = fix_typos(key)
        rec = self._data.get(fixed)
        if rec is None:
            self._cache[key] = None
            return None
        canonical = fixed
        seen = {fixed}
        chain = [rec]
        target = _s(rec.get("alias_od"))
        while target and target not in seen and target in self._data:
            seen.add(target)
            canonical = target
            nxt = self._data[target]
            chain.append(nxt)
            target = _s(nxt.get("alias_od"))
        values = {}
        for name in _ALIAS_FIELDS:
            if name == "alias_od":
                continue
            val = ""
            for r in chain:  # wpis aliasu ma pierwszenstwo, brakujace pola z kanonicznego
                val = _s(r.get(name))
                if val:
                    break
            values[name] = val
        entry = AliasEntry(key=canonical, alias_od=_s(rec.get("alias_od")), **values)
        self._cache[key] = entry
        return entry


def load_aliases(path: Optional[str] = None) -> AliasDB:
    if not path:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "pl_aliases.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        LOG.warning("Nie mozna wczytac aliasow %s: %s", os.path.basename(path), exc)
        data = {}
    db = AliasDB(data)
    LOG.debug("Aliasy kanalow: %d kluczy", len(db))
    return db


_GLOBAL_ALIASES = None  # type: Optional[AliasDB]


def set_aliases(db: Optional[AliasDB]) -> None:
    """Ustawia baze aliasow uzywana przez detect_country (bez argumentu aliases)."""
    global _GLOBAL_ALIASES
    _GLOBAL_ALIASES = db


_DEFAULT_ALIASES = None  # type: Optional[AliasDB]


def default_aliases() -> AliasDB:
    """Baza aliasow ustawiona przez set_aliases, a bez niej wczytana raz z data/pl_aliases.json."""
    global _DEFAULT_ALIASES
    if _GLOBAL_ALIASES is not None:
        return _GLOBAL_ALIASES
    if _DEFAULT_ALIASES is None:
        _DEFAULT_ALIASES = load_aliases()
    return _DEFAULT_ALIASES


# ---------------------------------------------------------------------------
# Rozpoznawanie cech nazwy
# ---------------------------------------------------------------------------


def detect_quality(name: str) -> str:
    text = _up(name)
    for label, rx in _QUAL_RULES:
        if rx.search(text):
            return label
    return ""


def is_marker(name: str) -> bool:
    if name is None:
        return False
    s = name.strip()
    if not s:
        return False
    # rownowaznik _MARKER_RE / _MARKER_DECOR_RE bez regexu: "##...##", "==...==", "**...**" itd.
    # (regex z ".*" miedzy powtorzeniami byl szescienny dla dlugich ciagow "####...x")
    c = s[0]
    if (len(s) >= 4 and c in "#=*~-" and s[1] == c and s[-1] == c and s[-2] == c
            and "\n" not in s[2:-2]):
        return True
    return bool(_ONLY_DECOR_RE.match(s))


def is_ppv(name: str, group: str = "") -> bool:
    return bool(_PPV_RE.search(_up(name)) or _PPV_RE.search(_up(group)))


def is_no_event(name: str) -> bool:
    return bool(_NO_EVENT_RE.search(_up(name)))


def is_adult(name: str, group: str = "") -> bool:
    return bool(_ADULT_RE.search(_up(name)) or _ADULT_RE.search(_up(group)))


# ---------------------------------------------------------------------------
# 2.0 (§17.7): czarna lista slow/kategorii uzytkownika (ustawienie "blacklist")
# ---------------------------------------------------------------------------
_BLACKLIST_CACHE = {}  # type: Dict[str, Any]


def blacklist_words(value) -> List[str]:
    """'backup, 8k ,,Arabic' -> ['BACKUP', '8K', 'ARABIC']: bez polskich znakow, wielkimi literami, bez powtorzen;
    slowa krotsze niz 2 znaki pomijane (pojedyncza litera ukrylaby pol listy)."""
    out = []  # type: List[str]
    for raw in _as_list(value):
        w = _collapse(_up(raw))
        if len(w.replace(" ", "")) >= 2 and w not in out:
            out.append(w)
    return out


def blacklist_regex(value):
    """Wyrazenie dla listy slow (cale slowa, takze wielowyrazowe) albo None, gdy lista pusta."""
    key = value if isinstance(value, str) else ",".join(_as_list(value))
    if key in _BLACKLIST_CACHE:
        return _BLACKLIST_CACHE[key]
    words = blacklist_words(value)
    rx = None
    if words:
        alts = "|".join(r"\s+".join(re.escape(t) for t in w.split()) for w in words)
        rx = re.compile(r"(?<![A-Z0-9])(?:%s)(?![A-Z0-9])" % alts)
    if len(_BLACKLIST_CACHE) > 50:
        _BLACKLIST_CACHE.clear()
    _BLACKLIST_CACHE[key] = rx
    return rx


def is_blacklisted(name: str, group: str = "", words=None, rx=None) -> bool:
    """Kanal ukryty przez czarna liste: slowo w nazwie kanalu albo w nazwie kategorii dostawcy."""
    if rx is None:
        rx = blacklist_regex(words or "")
    if rx is None:
        return False
    return bool(rx.search(_up(name or "")) or (group and rx.search(_up(group))))


def blacklist_count(names_groups, value) -> int:
    """Ile pozycji [(nazwa, kategoria)] ukryje lista `value` (podglad na ekranie czarnej listy)."""
    rx = blacklist_regex(value)
    if rx is None:
        return 0
    return sum(1 for n, g in names_groups if is_blacklisted(n, g, rx=rx))


def _name_prefix(name: str) -> Tuple[str, str]:
    """(kod_kraju, reszta) gdy nazwa ma prefiks kraju; inaczej ("", name)."""
    if not name:
        return "", ""
    m = _PREFIX_ANY_RE.match(name)
    if m:
        code = _up(m.group(1))
        if code in _COUNTRY_CODES or code in _PL_WORDS:
            rest = name[m.end():]
            if rest.strip():
                return ("PL" if code in _PL_WORDS else code), rest
    m = _PREFIX_PL_SPACE_RE.match(name)
    if m and name[m.end():].strip():
        return "PL", name[m.end():]
    return "", name


def _group_tokens(group: str) -> List[str]:
    return [t for t in re.split(r"[^A-Z0-9]+", _up(group)) if t]


def _detect_country(name: str, group: str, aliases: Optional[AliasDB]) -> str:
    code, _rest = _name_prefix(name)
    if code:
        return code
    tokens = _group_tokens(group)
    if any(t in _PL_WORDS for t in tokens):
        return "PL"
    if aliases is not None and len(aliases):
        if aliases.lookup(fix_typos(norm(name))) is not None:
            return "PL"
    gcode, _grest = _name_prefix(group or "")
    if gcode:
        return gcode
    return ""


def detect_country(name: str, group: str = "") -> str:
    return _detect_country(name, group, _GLOBAL_ALIASES)


def is_pl_category(name: str) -> bool:
    return bool(_PL_CAT_RE.search(_up(name)))


# ---------------------------------------------------------------------------
# Kategorie dostawcy (1.1): nazwy bukietow, tozsamosc, PPV, miasta TVP3
# ---------------------------------------------------------------------------

# UX_SPEC 5.1: jeden krajowy przedrostek z separatorem: "PL| ", "PL:", "PL - ", "|PL|", "[PL]", "PL ▎"
_BQ_PREFIX_RE = re.compile(r"^\s*[\[|(]?\s*([A-Z]{2,3})\s*[\]|):\-–▎]+\s*")

# tokeny jakosci / techniczne pomijane w kluczu dopasowania kategorii (bez "na", "pl" - to slowa)
_CAT_QUAL = {"hd", "fhd", "uhd", "sd", "4k", "8k", "raw", "vip", "hevc", "h265", "h264", "fullhd", "1080p",
             "720p", "2160p", "hdr", "lq", "hq", "50fps", "60fps", "fps", "backup", "alt", "ott", "multi"}

# klucze miast TVP3 (UX_SPEC 6.4 model.REGIONAL_CITIES); model jest zrodlem prawdy, gdy ma liste
_REGIONAL_FALLBACK = [
    ("bialystok", "Białystok"), ("bydgoszcz", "Bydgoszcz"), ("gdansk", "Gdańsk"),
    ("gorzowwielkopolski", "Gorzów Wlkp."), ("katowice", "Katowice"), ("kielce", "Kielce"),
    ("krakow", "Kraków"), ("lublin", "Lublin"), ("lodz", "Łódź"), ("olsztyn", "Olsztyn"), ("opole", "Opole"),
    ("poznan", "Poznań"), ("rzeszow", "Rzeszów"), ("szczecin", "Szczecin"), ("warszawa", "Warszawa"),
    ("wroclaw", "Wrocław"),
]


def _regional_cities() -> List[Tuple[str, str]]:
    cities = getattr(_model, "REGIONAL_CITIES", None)
    if cities:
        try:
            return [(str(k), str(v)) for k, v in cities]
        except (TypeError, ValueError):
            pass
    return list(_REGIONAL_FALLBACK)


REGIONAL_KEYS = [k for k, _label in _regional_cities()]

_TVP3_NATIONAL = ("tvp3", "tvp3regionalna", "tvpregionalna", "tvpregionalne", "tvp3regionalne")


def clean_bouquet_title(name: str, enabled: bool = True) -> str:
    """Nazwa bukietu z nazwy kategorii dostawcy (UX_SPEC 5.1).

    Usuwa z poczatku jeden krajowy przedrostek z separatorem ("PL| ", "PL:", "[PL]", "|PL|", "PL ▎"),
    tylko gdy kod jest krajem z listy cleanera. Wielkosc liter i dopiski ("HD/RAW") zostaja.
    enabled=False (opcja "Porzadkuj nazwy bukietow" = Nie) - nazwa bez zmian. Pusty wynik = oryginal.
    """
    raw = name or ""
    if not enabled:
        return raw.strip() or raw
    m = _BQ_PREFIX_RE.match(raw)
    if m and (m.group(1) in _COUNTRY_CODES or m.group(1) in _PL_WORDS):
        rest = strip_orphan_separators(raw[m.end():])
        if rest:
            return rest
    return strip_orphan_separators(raw) or raw.strip() or raw


# osierocone separatory na poczatku / koncu nazwy (np. "OGÓLNOTEMATYCZNE /" po wycieciu "HD/RAW")
_ORPHAN_SEP_RE = re.compile(r"^[\s/|:\-–—▎]+|[\s/|:\-–—▎]+$")


def bouquet_prefix(options, default: str = "") -> str:
    """Przedrostek nazw bukietow do uzycia (1.1.2): "" gdy bouquet_prefix_on = Nie albo tekst pusty."""
    if not bool(_opt(options, "bouquet_prefix_on", True)):
        return ""
    return _collapse(_s(_opt(options, "bouquet_prefix", default)))


def strip_orphan_separators(text: str) -> str:
    """'OGÓLNOTEMATYCZNE /' -> 'OGÓLNOTEMATYCZNE'; '| SPORT -' -> 'SPORT'; separatory w srodku zostaja."""
    return _ORPHAN_SEP_RE.sub("", text or "").strip()


def category_match_key(name: str) -> str:
    """Klucz do wykrywania nastepcy kategorii (UX_SPEC 5.5): nazwa bez przedrostka kraju, tokenow
    jakosci i znakow ozdobnych, male litery, bez polskich znakow, bez spacji.

    "PL| SPORTOWE HD/RAW" -> "sportowe"; "PL: Sportowe (RAW)" -> "sportowe".
    """
    s = _fold(clean_bouquet_title(name or ""))
    s = _NORM_PREFIX_RE.sub("", s, count=1).lower().replace("&", " and ").replace("+", " plus ")
    tokens = [t for t in _NON_ALNUM_RE.split(s) if t]
    kept = [t for t in tokens if t not in _CAT_QUAL]
    return "".join(kept or tokens)


def is_ppv_category(name: str) -> bool:
    """Kategoria PPV (np. "PL| MAX PPV", "PL| WALKI PPV") - kanaly tylko podczas wydarzen."""
    return bool(_PPV_RE.search(_up(name or "")))


def _tvp3_city(key: str) -> Optional[str]:
    """Miasto TVP3 z klucza norm: klucz z REGIONAL_KEYS, "" = TVP 3 bez miasta, None = nie TVP3."""
    if not key:
        return None
    if key in _TVP3_NATIONAL:
        return ""
    city = _regional_city(key)
    if city:
        return city
    return None


def regional_city_key(name: str) -> Optional[str]:
    """Klucz miasta TVP3 z nazwy kanalu (UX_SPEC S7).

    "PL TVP3 RZESZOW RAW" -> "rzeszow"; "TVP3 Gorzów Wlkp." -> "gorzowwielkopolski";
    "PL TVP 3" -> "" (ogolnopolskie TVP 3); "TVN" -> None.
    """
    return _tvp3_city(fix_typos(norm(name or "")))


_TVP3_LABEL_RE = re.compile(r"TVP\s*3\s*[:\-–|]?\s*(.+)$", re.I)


def _city_label(raw: str, key: str) -> str:
    """Etykieta miasta: z listy 16 miast albo z nazwy u dostawcy (polskie znaki zostaja, bez jakosci)."""
    for k, lab in _regional_cities():
        if k == key:
            return lab
    s = raw or ""
    _code, rest = _name_prefix(s)
    m = _TVP3_LABEL_RE.search(rest or s)
    text = _strip_quality_tokens(_collapse((m.group(1) if m else "").replace("|", " ")))
    text = strip_orphan_separators(text)
    return _smart_title(text) or key.capitalize()


def tvp3_cities(streams_or_names) -> List[Tuple[str, str]]:
    """Miasta TVP3 obecne u dostawcy (S7, UX_SPEC §15.2): [(klucz, etykieta)].

    Przyjmuje kanaly (Channel / obiekty z .name) albo same nazwy. Wykrywa kazde "TVP3 <miasto>" /
    "TVP 3 <miasto>" (z prefiksem kraju i dopiskami jakosci), klucz bez polskich znakow ("lodz"), etykieta
    z polskimi znakami ("Łódź"). Kolejnosc: miasta z listy 16 w kolejnosci REGIONAL_CITIES, potem nowe
    alfabetycznie. Ogolnopolskie TVP 3 (bez miasta) nie jest miastem."""
    found = {}  # type: Dict[str, str]
    for item in streams_or_names or []:
        raw = item if isinstance(item, str) else _s(getattr(item, "name", ""))
        if not raw:
            continue
        city = regional_city_key(raw)
        if city and city not in found:
            found[city] = _city_label(raw, city)
    known = [k for k, _l in _regional_cities()]
    out = [(k, found[k]) for k in known if k in found]
    extra = sorted((k for k in found if k not in known), key=lambda k: _sort_text(found[k]))
    return out + [(k, found[k]) for k in extra]


def _city_selected(city: str, regional: Set[str]) -> bool:
    """Miasto TVP3 wybrane: jest w wyborze albo wybrane sa wszystkie 16 miast (= "wszystkie", wtedy takze
    miasta spoza stalej listy, dopisane dynamicznie od dostawcy)."""
    if not city:
        return True
    if city in regional:
        return True
    return city not in REGIONAL_KEYS and set(REGIONAL_KEYS) <= set(regional)


def _local_cities(selection, regional: Set[str]) -> List[str]:
    """Miasta "lokalne" (UX_SPEC §14.4) - trafiaja TAKZE do bukietu Ogolne, za TVP3.

    selection.regional_local (lista kluczy), gdy jest; inaczej wybor S7 zawezony wzgledem "wszystkie"
    (domyslnie wszystkie miasta = zadne nie jest lokalne)."""
    explicit = _sg(selection, "regional_local", None)
    if explicit is not None:
        out = []
        for c in _as_list(explicit):
            k = fix_typos(norm(c))
            k = "gorzowwielkopolski" if k.startswith("gorzow") else k
            if k and k not in out:
                out.append(k)
        return out
    if not regional or set(REGIONAL_KEYS) <= set(regional):
        return []
    known = [k for k in REGIONAL_KEYS if k in regional]
    return known + sorted(k for k in regional if k not in known)


def _is_national_tvp3(ch) -> bool:
    return isinstance(ch, Channel) and _tvp3_city(ch.norm_key or fix_typos(norm(ch.name or ""))) == ""


def place_local_cities(plans: List[BouquetPlan], local: List[str], layout: str = "provider") -> int:
    """Kanaly TVP3 miast lokalnych dodatkowo w bukiecie ogolnym, zaraz za TVP3 (pozycja LCN 3).

    Bukiet docelowy: ten z ogolnopolskim TVP 3; przy ukladzie tematycznym bez TVP 3 - "Ogolne" (za TVP1/TVP2,
    a bez nich na 3. miejscu). Kanal juz obecny w bukiecie docelowym jest przesuwany, z innych bukietow -
    kopiowany (zostaje tez w Regionalnych). Zwraca liczbe wstawionych kanalow."""
    if not local or not plans:
        return 0
    live = [p for p in plans if p.kind == KIND_LIVE and p.key != "ulubione"]
    target = None
    at = 0
    for p in live:
        for i, e in enumerate(p.entries):
            if _is_national_tvp3(e):
                target, at = p, i + 1
                break
        if target is not None:
            break
    if target is None and layout == "thematic":
        target = next((p for p in live if p.key == "ogolne"), None)
        if target is not None:
            at = min(2, len(target.entries))
            for i, e in enumerate(target.entries):
                if isinstance(e, Channel) and (e.alias_key or e.norm_key) in ("tvp1", "tvp2"):
                    at = i + 1
    if target is None:
        return 0
    picked = {}  # type: Dict[str, Tuple[BouquetPlan, Channel]]
    for p in live:
        for e in p.entries:
            if not isinstance(e, Channel):
                continue
            city = _tvp3_city(e.norm_key or fix_typos(norm(e.name or "")))
            if city and city in local:
                if city not in picked or (picked[city][0] is not target and p is target):
                    picked[city] = (p, e)
    added = []
    for city in local:
        if city not in picked:
            continue
        p, ch = picked[city]
        if p is target:
            idx = next(i for i, e in enumerate(target.entries) if e is ch)
            del target.entries[idx]
            if idx < at:
                at -= 1
            added.append(ch)
        else:
            dup = copy.copy(ch)
            dup.epg_ids = dict(ch.epg_ids)
            dup.category = target.key
            added.append(dup)
    target.entries[at:at] = added
    if added:
        LOG.info("TVP3: %d miast lokalnych w bukiecie ogolnym", len(added))
    return len(added)


def effective_sort(options) -> str:
    """Kolejnosc kanalow do uzycia: sort_live, a "auto" (domyslne 1.1.2) = "provider" przy ukladzie dostawcy
    i "canonical" (wg popularnosci, data/order_pl.json) przy tematycznym."""
    mode = _opt(options, "sort_live", "auto")
    if mode in ("provider", "alpha", "canonical"):
        return mode
    return "canonical" if _opt(options, "bouquet_layout", "provider") == "thematic" else "provider"


_ORDER = None  # type: Optional[dict]
_ORDER_BIG = 1000000


def load_order(path: Optional[str] = None) -> dict:
    """data/order_pl.json -> {"rank": {klucz: poz}, "variants": {...}, "prefixes": [...], "suffixes": [...]}."""
    if not path:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "order_pl.json")
    out = {"rank": {}, "group": {}, "variants": {}, "prefixes": [], "suffixes": []}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        LOG.warning("Nie mozna wczytac kolejnosci %s: %s", os.path.basename(path), exc)
        return out
    if not isinstance(data, dict):
        return out
    for rec in data.get("kolejnosc") or []:
        if isinstance(rec, dict) and rec.get("klucz"):
            try:
                out["rank"].setdefault(str(rec["klucz"]), int(rec.get("poz")))
            except (TypeError, ValueError):
                continue
            theme = _order_theme(_s(rec.get("grupa")), _s(rec.get("grupa_tematyczna")))
            if theme:
                out["group"].setdefault(str(rec["klucz"]), theme)
    var = data.get("_warianty")
    if isinstance(var, dict):
        out["variants"] = dict((str(k), str(v)) for k, v in var.items() if isinstance(v, str))
    out["prefixes"] = [str(x) for x in (data.get("_prefiksy_wariantow") or []) if x]
    out["suffixes"] = sorted((str(x) for x in (data.get("_sufiksy_wariantow") or []) if x), key=len, reverse=True)
    return out


def _order() -> dict:
    global _ORDER
    if _ORDER is None:
        _ORDER = load_order()
    return _ORDER


# grupy order_pl.json -> tematy ukladu tematycznego (§14.5: "Ogolne" = naziemne ogolne + rozrywka)
_ORDER_THEME = {"rozrywka": "ogolne", "ogolne": "ogolne", "lifestyle": "dokumentalne", "religijne": "inne",
                "informacyjne": "informacyjne", "filmy_seriale": "filmy_seriale", "sport": "sport",
                "dokumentalne": "dokumentalne", "dzieci": "dzieci", "muzyka": "muzyka",
                "regionalne": "regionalne", "radio": "radio"}


def _order_theme(group: str, thematic: str = "") -> str:
    """Temat ukladu tematycznego z grupy order_pl.json (blok naziemny: grupa_tematyczna)."""
    if group == "naziemne":
        group = thematic
    return _ORDER_THEME.get(group or "", "")


def order_key(ch, aliases: Optional[AliasDB] = None) -> str:
    """Klucz kanalu w order_pl.json (pierwszy pasujacy) albo "" (spoza listy)."""
    order = _order()
    rank = order["rank"]
    if not rank:
        return ""
    if isinstance(ch, str):
        keys = [fix_typos(norm(ch))]
    else:
        keys = [_s(getattr(ch, "alias_key", "")), _s(getattr(ch, "norm_key", ""))]
    return _order_match(keys, aliases)


def order_theme(ch, aliases: Optional[AliasDB] = None) -> str:
    """Temat (klucz LIVE_CATEGORIES) kanalu wg grupy w order_pl.json; "" = brak danych."""
    k = order_key(ch, aliases)
    return _order()["group"].get(k, "") if k else ""


def popularity_rank(ch, aliases: Optional[AliasDB] = None) -> int:
    """Pozycja kanalu w polskiej kolejnosci (order_pl.json: naziemne LCN, potem grupy); spoza listy -> duza
    liczba (koniec bukietu, w kolejnosci dostawcy). Dopasowanie: klucz, _warianty, alias_od, zdjecie
    prefiksu (Play+) i jednego sufiksu (4K, Ultra...)."""
    k = order_key(ch, aliases)
    return _order()["rank"][k] if k else _ORDER_BIG


def _order_match(keys: List[str], aliases: Optional[AliasDB] = None) -> str:
    order = _order()
    rank = order["rank"]
    tried = set()

    def look(k: str) -> Optional[str]:
        if not k or k in tried:
            return None
        tried.add(k)
        for cand in (k, order["variants"].get(k, "")):
            if cand and cand in rank:
                return cand
        if aliases is not None:
            entry = aliases.lookup(k)
            if entry is not None and entry.key in rank:
                return entry.key
        return None

    for k in [k for k in keys if k]:
        hit = look(k)
        if hit is not None:
            return hit
        base = k
        for p in order["prefixes"]:
            if base.startswith(p) and len(base) > len(p):
                base = base[len(p):]
                break
        cands = [base]
        for s in order["suffixes"]:
            if base.endswith(s) and len(base) > len(s):
                cands.append(base[:-len(s)])
                break
        for c in cands:
            hit = look(c)
            if hit is not None:
                return hit
    return ""


# Rozbicie kanalow, ktore nie trafily do bukietow (UX_SPEC §13a) - stats["excluded_reasons"] /
# BuildResult.excluded_reasons
EXCLUDED_REASON_KEYS = ("dup_other_bouquet", "worse_version", "category_unchecked", "tvp3_city_unselected",
                        "adult", "no_event", "header", "blacklist", "other")
EXCLUDED_REASON_LABELS = {
    "dup_other_bouquet": "ten sam kanał w innym bukiecie",
    "worse_version": "gorsza wersja (RAW/HD/UHD)",
    "category_unchecked": "kategorie odznaczone",
    "tvp3_city_unselected": "miasta TVP3 spoza wyboru",
    "adult": "18+",
    "no_event": "NO EVENT",
    "header": "nagłówki",
    "blacklist": "czarna lista",
    "other": "inne (kraj, ukryte, PPV, radio, wyłączony temat)",
}
_WHY_TO_EXCLUDED = {"no_event": "no_event", "adult": "adult", "city": "tvp3_city_unselected", "blacklist": "blacklist",
                    "off": "category_unchecked"}


def _excluded_reasons(items, headers: int, selected) -> Dict[str, int]:
    """{powod: liczba} dla wariantow niezatrzymanych; kanal z kategorii niezaznaczonej = category_unchecked
    (bez wzgledu na inne cechy). Suma + zatrzymane + naglowki = kanaly live dostawcy."""
    out = dict((k, 0) for k in EXCLUDED_REASON_KEYS)
    out["header"] = int(headers or 0)
    for it in items:
        if it.kept:
            continue
        if it.cid not in selected or it.why == "off":
            key = "category_unchecked"
        elif it.why == "dup":
            key = "dup_other_bouquet" if it.dup_other else "worse_version"
        else:
            key = _WHY_TO_EXCLUDED.get(it.why, "other")
        out[key] += 1
    return out


def m3u_category_id(group: str) -> str:
    """Tozsamosc kategorii listy M3U: "g" + 8 znakow hex z crc32(group-title) (UX_SPEC 5.5)."""
    return "g%08x" % (zlib.crc32((group or "").encode("utf-8")) & 0xFFFFFFFF)


def category_id_of(group_id: str, group: str) -> str:
    """ID kategorii pozycji: category_id panelu Xtream albo id M3U z nazwy grupy.

    Parser M3U w 1.0 wpisuje do group_id sama nazwe grupy - wtedy liczy sie id "g<hex8>".
    """
    gid = _s(group_id).strip()
    if gid and gid != (group or ""):
        return gid
    return m3u_category_id(group or "")


def preselect_category(name: str, kind: str = KIND_LIVE) -> bool:
    """Wstepne zaznaczenie (UX_SPEC 5.4 i S9): kategoria polska, bez PPV i bez 18+."""
    if not is_pl_category(name or ""):
        return False
    if is_adult("", name or ""):
        return False
    if kind == KIND_LIVE and is_ppv_category(name):
        return False
    return True


def channel_key(ch) -> str:
    """Klucz kanalu 1.1 (ulubione, overrides, indeks): alias_key albo norm_key.

    Przyjmuje Channel (po process_live) albo sama nazwe. Klucz nie zalezy od jakosci ani VIP.
    """
    if ch is None:
        return ""
    if isinstance(ch, str):
        key = fix_typos(norm(ch))
    else:
        key = _s(getattr(ch, "alias_key", "")) or _s(getattr(ch, "norm_key", ""))
        if key:
            return key
        key = fix_typos(norm(_s(getattr(ch, "name", ""))))
    if key and _GLOBAL_ALIASES is not None:
        entry = _GLOBAL_ALIASES.lookup(key)
        if entry is not None:
            return entry.key
    return key


# ---------------------------------------------------------------------------
# Nazwy wyswietlane
# ---------------------------------------------------------------------------


def _title_word(word: str, first: bool) -> str:
    core = word.strip(".,;!?()[]{}'\"")
    if not core:
        return word
    if core.upper() in KEEP_UPPER or any(c.isdigit() for c in core):
        return word.upper()
    if not first and core.lower() in _SMALL_WORDS:
        return word.lower()
    parts = word.split("-")
    out = []
    for part in parts:
        low = part.lower()
        idx = next((i for i, c in enumerate(low) if c.isalpha()), None)
        if idx is None:
            out.append(part)
        else:
            out.append(low[:idx] + low[idx].upper() + low[idx + 1:])
    return "-".join(out)


def _smart_title(text: str) -> str:
    letters = [c for c in text if c.isalpha()]
    if len(text) <= 4 or not letters or any(c.islower() for c in letters):
        return text
    words = text.split(" ")
    return " ".join(_title_word(w, i == 0) for i, w in enumerate(words))


_STRIP_ANYWHERE = {"raw", "vip", "hevc", "h265", "h264", "fhd", "uhd", "backup", "50fps", "60fps", "fps",
                   "lq", "hq", "ott"}


def _strip_quality_tokens(text: str) -> str:
    def repl(m):
        inner = m.group(1).strip().lower()
        if inner in QUAL_ANY or inner in QUAL_TAIL or inner in _VOD_QUAL:
            return " "
        return m.group(0)

    s = _BRACKET_RE.sub(repl, text)
    words = [w for w in s.split() if w]
    kept = [w for w in words if _fold(w).strip(".,;:|-").lower() not in _STRIP_ANYWHERE]
    tail = QUAL_ANY | QUAL_TAIL
    while len(kept) > 1 and _fold(kept[-1]).strip(".,;:|-()[]").lower() in tail:
        kept.pop()
    if not kept:
        kept = words
    return " ".join(kept)


def clean_display_name(raw: str, alias: Optional[AliasEntry]) -> str:
    if alias is not None and alias.nazwa:
        return alias.nazwa
    s = raw or ""
    _code, rest = _name_prefix(s)
    s = rest
    for ch in (":", '"', "•", "◉", "|", "▎", "●"):
        s = s.replace(ch, " ")
    s = _collapse(s)
    s = _strip_quality_tokens(s)
    s = _collapse(s.strip(" -–"))
    s = _smart_title(s)
    return s or _collapse(raw or "")


def _clean_group_label(group: str) -> str:
    s = (group or "").strip()
    s = re.sub(r"^[#=*~\s]+|[#=*~\s]+$", "", s)
    _code, rest = _name_prefix(s)
    if rest.strip():
        s = rest
    s = _collapse(s.replace("|", " ").replace("▎", " ").strip(" -:–"))
    s = _smart_title(s)
    return s or _collapse(group or "") or "Inne"


# ---------------------------------------------------------------------------
# Kategorie
# ---------------------------------------------------------------------------


def _regional_city(key: str) -> Optional[str]:
    """Miasto TVP3 z klucza norm ("tvp3rzeszow" -> "rzeszow"); "" = regionalny bez miasta; None = nie."""
    if not key:
        return None
    if key in ("tvp3regionalna", "tvpregionalna", "tvpregionalne", "tvp3regionalne"):
        return ""
    for pref in ("tvp3", "tvp"):
        if key.startswith(pref) and len(key) > len(pref):
            rest = key[len(pref):]
            for city in _TVP3_CITIES:
                if rest.startswith(city):
                    return "gorzowwielkopolski" if city == "gorzow" else city
    # 1.1.2 (§15.2): kazde "TVP3 <miasto>" / "TVP 3 <miasto>" od dostawcy, takze spoza 16 stalych miast
    if key.startswith("tvp3") and len(key) > 4:
        m = re.match(r"[a-z]+", key[4:])
        city = m.group(0) if m else ""
        if len(city) >= 3 and city not in _TVP3_NOT_CITY:
            return city
    return None


# slowa po "TVP3", ktore nie sa miastem (wtedy kanal nie jest regionalnym TVP3 z miastem)
_TVP3_NOT_CITY = {"regionalna", "regionalne", "regional", "hd", "fhd", "uhd", "sd", "raw", "vip", "hevc",
                  "backup", "alt", "info", "plus", "tv", "live", "pl", "polska", "test", "online"}


def _find_city(key: str) -> Optional[str]:
    for city in _TVP3_CITIES:
        if city in key:
            return "gorzowwielkopolski" if city == "gorzow" else city
    return None


def _is_regional(ch: Channel, key: str) -> bool:
    if _regional_city(key) is not None:
        return True
    return bool(_REGIONAL_GROUP_RE.search(_up(ch.group)))


def _keyword_category(text: str) -> str:
    up = _up(text)
    for cat, rx in _CATEGORY_WORDS:
        if rx.search(up):
            return cat
    return ""


def _target_category(ch: Channel, alias: Optional[AliasEntry], holiday: bool = True,
                     name: Optional[str] = None) -> str:
    """name - nazwa po ucieciu (apply_name_trim); domyslnie ch.name."""
    if name is None:
        name = ch.name or ""
    if ch.is_radio:
        return "radio"
    if ch.is_adult:
        return "dorosli"
    if ch.is_ppv:
        return "ppv"
    key = ch.norm_key or fix_typos(norm(name))
    if _is_regional(ch, key):
        return "regionalne"
    if holiday and (_HOLIDAY_RE.search(_up(name)) or _HOLIDAY_RE.search(_up(ch.group))):
        return "swiateczne"
    # §14.5: wzorcowa lista (order_pl.json) decyduje o temacie kanalow, ktore zna - "Ogolne" dostaje komplet
    # kanalow ogolnych i rozrywkowych (Polsat Play, TVP Rozrywka...), a kanaly tematyczne nie wpadaja tam
    # tylko dlatego, ze sa polskie
    theme = _order()["group"].get(_order_match([alias.key if alias is not None else "", key]), "")
    if theme in _LIVE_LABELS and theme != "radio":
        return theme
    if alias is not None and alias.kategoria:
        cat = _ALIAS_CAT_MAP.get(alias.kategoria, alias.kategoria)
        if cat in _LIVE_LABELS:
            return cat
    _code, rest = _name_prefix(name)
    cat = _keyword_category(rest) or _keyword_category(ch.group)
    if cat:
        return cat
    return "ogolne" if ch.country == "PL" else "inne"


def target_category(ch: Channel, alias: Optional[AliasEntry]) -> str:
    return _target_category(ch, alias, True)


# ---------------------------------------------------------------------------
# Predykat wczesnego odrzucania (parser M3U)
# ---------------------------------------------------------------------------


def make_accept(options: Options, selection=None) -> Callable[[str, str], bool]:
    """Predykat wczesnego odrzucania pozycji M3U. selection (1.1): kategorie VOD i seriali
    z selection.vod / selection.series (ID "g<hex8>" z nazwy grupy); live zawsze przechodzi
    (wybor kategorii live robi process_live, bo indeks kanalow obejmuje wszystkie kategorie)."""
    live_on = True if selection is not None else bool(_opt(options, "live_enabled", True))
    vod_on = bool(_opt(options, "vod_enabled", False))
    series_on = bool(_opt(options, "series_enabled", False))
    vod_pl = bool(_opt(options, "vod_only_pl", True))
    series_pl = bool(_opt(options, "series_only_pl", True))
    vod_cats = set(_as_list(_opt(options, "vod_categories", [])))
    series_cats = set(_as_list(_opt(options, "series_categories", [])))
    adult_skip = _opt(options, "adult_mode", "skip") != "separate"
    sel = {}
    if selection is not None:
        for kind in (KIND_VOD, KIND_SERIES):
            ids, _custom = _selected_ids(selection, kind)
            sel[kind] = (ids, set(ids or []))
    cache = {}

    def _check(enabled, only_pl, cats, group, kind=None):
        if not enabled:
            return False
        if adult_skip and is_adult("", group):
            return False
        if kind is not None:
            ids, ids_set = sel[kind]
            if ids is None:
                return preselect_category(group, kind) or (not adult_skip and is_adult("", group)
                                                           and is_pl_category(group))
            return m3u_category_id(group) in ids_set or group in ids_set or group.strip() in ids_set
        if cats:
            return group in cats or group.strip() in cats
        if only_pl:
            # adult_mode == "separate": kategorie dla doroslych (zwykle bez PL) ida do osobnego bukietu
            return is_pl_category(group) or (not adult_skip and is_adult("", group))
        return True

    def accept(kind: str, group: str) -> bool:
        group = group or ""
        if kind == KIND_LIVE:
            return live_on
        ck = (kind, group)
        if ck in cache:
            return cache[ck]
        if kind == KIND_VOD:
            res = _check(vod_on, vod_pl, vod_cats, group, KIND_VOD if sel else None)
        elif kind in (KIND_EPISODE, KIND_SERIES):
            res = _check(series_on, series_pl, series_cats, group, KIND_SERIES if sel else None)
        else:
            res = False
        if len(cache) < 20000:
            cache[ck] = res
        return res

    return accept


# ---------------------------------------------------------------------------
# Reczne korekty (overrides.json)
# ---------------------------------------------------------------------------


def _resolve_category(value: str) -> str:
    if not value:
        return ""
    v = _sort_text(value)
    for key, label in LIVE_CATEGORIES:
        if v == key or v == _sort_text(label):
            return key
    return ""


def _prepare_overrides(overrides) -> Dict[str, dict]:
    out = {}
    if not isinstance(overrides, dict):
        return out
    for raw_key in sorted(overrides.keys(), key=str):
        val = overrides[raw_key]
        if not isinstance(raw_key, str) or not isinstance(val, dict):
            continue
        k = raw_key.strip()
        if not k.lower().startswith("live:"):
            continue
        rest = k[5:].strip()
        if not rest:
            continue
        if rest.isdigit():
            out["id:" + str(int(rest))] = val
        else:
            out["key:" + fix_typos(norm(rest))] = val
            out.setdefault("key:" + rest, val)
    return out


def _apply_overrides_prepared(channels: List[Channel], prepared: Dict[str, dict]) -> int:
    if not prepared:
        return 0
    hidden = 0
    kept = []
    for ch in channels:
        if ch.source_kind != KIND_LIVE:
            kept.append(ch)
            continue
        ov = None
        if ch.stream_id is not None:
            ov = prepared.get("id:" + str(ch.stream_id))
        if ov is None:
            key = ch.norm_key or fix_typos(norm(ch.name))
            ov = prepared.get("key:" + key)
            if ov is None and ch.alias_key:
                ov = prepared.get("key:" + ch.alias_key)
        if ov is None:
            kept.append(ch)
            continue
        if ov.get("hidden"):
            hidden += 1
            continue
        name = ov.get("name")
        if isinstance(name, str) and name.strip():
            ch.clean_name = _collapse(name)
        cat = _resolve_category(_s(ov.get("category")))
        if cat:
            ch.category = cat
        epg = ov.get("epg_id")
        if isinstance(epg, str) and epg.strip():
            ch.epg_id = epg.strip()
        ch.ref_from = donor_ref(ov.get("ref_from"))
        kept.append(ch)
    channels[:] = kept
    return hidden


_HEX_RE = re.compile(r"^[0-9a-fA-F]{1,8}$")


def donor_ref(value) -> str:
    """Referencja uslugi dawcy EPG/logo (§17.8) po sprawdzeniu: "1:0:19:3DCD:640:13E:820000:0:0:0:" ->
    ta sama bez czesci z adresem/nazwa; zla albo pusta -> "". Pola 4-7 (sid, tsid, onid, ns) musza byc hex,
    sid != 0 (znacznik/naglowek bukietu nie jest kanalem)."""
    if not isinstance(value, str):
        return ""
    parts = value.strip().split(":")
    if len(parts) < 7:
        return ""
    head = parts[:10] + ["0"] * (10 - len(parts[:10]))
    if not all(_HEX_RE.match(x or "0") for x in head):
        return ""
    if int(head[3] or "0", 16) == 0 or int(head[1] or "0", 16) & 0x40:
        return ""
    return ":".join(x.upper() if i >= 3 else x for i, x in enumerate(head)) + ":"


def donor_ids(ref: str) -> Optional[Tuple[int, int, int, int]]:
    """(sid, tsid, onid, ns) z referencji dawcy albo None."""
    ref = donor_ref(ref)
    if not ref:
        return None
    p = ref.split(":")
    return int(p[3], 16), int(p[4], 16), int(p[5], 16), int(p[6], 16)


def apply_overrides(channels: List[Channel], overrides: dict) -> None:
    """Korekty per kanal; ukryte (hidden) sa usuwane z listy w miejscu."""
    _apply_overrides_prepared(channels, _prepare_overrides(overrides))


# ---------------------------------------------------------------------------
# Live
# ---------------------------------------------------------------------------


@dataclass
class CleanResult:
    plans: List[BouquetPlan] = field(default_factory=list)
    kept: List[Channel] = field(default_factory=list)
    stats: Dict[str, int] = field(default_factory=dict)
    duplicates: List[tuple] = field(default_factory=list)


def _quality_rank(quality: str, pref) -> int:
    if isinstance(pref, tuple):
        order = list(pref)
    elif pref in _QUALITY_ORDER:
        order = _QUALITY_ORDER[pref]
    else:
        order = list(quality_pref(None))
    try:
        return order.index(quality or "")
    except ValueError:
        return len(order)


def _with_suffix(name: str, quality: str, all_qualities: bool, loose: bool = False) -> str:
    """Dopisek jakosci. loose=True (nazwa bez porzadkowania) - nie dopisuje, gdy oznaczenie jakosci
    juz jest gdziekolwiek w nazwie (np. "PL TVN HD ◉")."""
    label = _QUALITY_LABEL.get(quality or "", "")
    if not label:
        return name
    if not all_qualities and quality not in ("UHD", "FHD", "HD"):
        return name
    if _up(name).split()[-1:] == [label]:
        return name
    # "Love Nature 4K+" - oznaczenie jest juz czescia nazwy (bez "4K+ 4K")
    if any(t.rstrip("+") == _up(label) for t in _up(name).split()):
        return name
    if loose and (detect_quality(name) == quality):
        return name
    return "%s %s" % (name, label)


def _live_sort_key(ch: Channel, mode: str, aliases: AliasDB):
    name_key = _sort_text(ch.clean_name or ch.name)
    tail = (ch.order, ch.stream_id if ch.stream_id is not None else -1, ch.name)
    if mode == "provider":
        return (ch.order, name_key) + tail
    if mode == "alpha":
        return (name_key,) + tail
    return (popularity_rank(ch, aliases), ch.order, name_key) + tail


def _process_live_legacy(channels: Iterable[Channel], options: Options, aliases: AliasDB,
                         overrides: Optional[dict] = None) -> CleanResult:
    """Uklad tematyczny 1.0 (LIVE_CATEGORIES). Wywolanie 1.0: process_live(channels, options, aliases)."""
    if aliases is None:
        aliases = AliasDB({})
    stats = {k: 0 for k in ("live_in", "live_kept", "dup_removed", "adult_skipped", "ppv_skipped",
                            "no_event_skipped", "markers_skipped", "non_pl_skipped", "regional_skipped",
                            "radio_skipped", "hidden")}
    ppv_sep = _opt(options, "ppv_mode", "skip") == "separate"
    adult_sep = _opt(options, "adult_mode", "skip") == "separate"
    only_pl = bool(_opt(options, "only_pl", True))
    extra = {c.upper() for c in _as_list(_opt(options, "extra_countries", ""))}
    radio_on = bool(_opt(options, "radio_enabled", True))
    holiday_on = bool(_opt(options, "holiday_enabled", True))
    regional_mode = _opt(options, "regional_mode", "all")
    # domyslne 1.0, gdy Options 1.1 nie ma juz pol legacy
    regional_set = {norm(c) for c in _as_list(_opt(options, "regional_list", []))}
    regional_set = {"gorzowwielkopolski" if c == "gorzow" else c for c in regional_set if c}
    pref = quality_pref(options)
    keep_all = pref == "keep_all"
    suffix = bool(_opt(options, "show_quality_suffix", False))
    sort_mode = _opt(options, "sort_live", "canonical")
    if sort_mode not in ("provider", "alpha", "canonical"):
        sort_mode = "canonical"             # "auto": uklad tematyczny = wg popularnosci
    markers_on = bool(_opt(options, "markers_enabled", False))
    prefix = bouquet_prefix(options, "PLMaker")
    stype = int(_opt(options, "service_type_live", 5002))
    autoclean = bool(_opt(options, "name_autoclean", True))
    prepared = _prepare_overrides(overrides) if overrides else {}
    black = blacklist_regex(_opt(options, "blacklist", ""))
    stats["blacklist_skipped"] = 0

    work = []  # type: List[Channel]
    for ch in channels:
        stats["live_in"] += 1
        name = ch.name or ""
        group = ch.group or ""
        # nazwa po ucieciu (name_strip_*); filtry 1-4 sprawdzaja oryginal ORAZ nazwe po ucieciu
        trimmed = apply_name_trim(name, options)
        # 1) markery
        if is_marker(name) or (trimmed != name and is_marker(trimmed)):
            ch.is_marker = True
            stats["markers_skipped"] += 1
            continue
        # 1a) czarna lista uzytkownika (§17.7)
        if black is not None and is_blacklisted(name, group, rx=black):
            stats["blacklist_skipped"] += 1
            continue
        # 2) NO EVENT - zawsze
        if is_no_event(name) or (trimmed != name and is_no_event(trimmed)):
            ch.is_no_event = True
            stats["no_event_skipped"] += 1
            continue
        # 3) PPV
        if is_ppv(name, group) or (trimmed != name and is_ppv(trimmed)):
            ch.is_ppv = True
            if not ppv_sep:
                stats["ppv_skipped"] += 1
                continue
        # 4) dorosli
        if is_adult(name, group) or (trimmed != name and is_adult(trimmed)):
            ch.is_adult = True
            if not adult_sep:
                stats["adult_skipped"] += 1
                continue
        # 5) kraj - na ORYGINALNEJ nazwie (ucieta "PL " nie moze zgubic kraju); gdy nic - na ucietej
        ch.country = _detect_country(name, group, aliases)
        if not ch.country and trimmed != name:
            ch.country = _detect_country(trimmed, group, aliases)
        if only_pl and not ch.is_adult and ch.country != "PL" and ch.country not in extra:
            stats["non_pl_skipped"] += 1
            continue
        # radio
        if not ch.is_radio and _RADIO_GROUP_RE.search(_up(group)):
            ch.is_radio = True
        if ch.is_radio and not radio_on:
            stats["radio_skipped"] += 1
            continue
        # 6) klucz, alias, jakosc, nazwa, kategoria - na nazwie po ucieciu
        key = fix_typos(norm(trimmed))
        alias = None if (ch.is_adult or ch.is_ppv) else aliases.lookup(key)
        ch.norm_key = key
        ch.alias_key = alias.key if alias is not None else ""
        ch.quality = detect_quality(trimmed) or detect_quality(name)
        ch.clean_name = clean_display_name(trimmed, alias) if autoclean else (_collapse(trimmed) or name)
        ch.category = _target_category(ch, alias, holiday_on, trimmed)
        work.append(ch)

    if prepared:
        stats["hidden"] = _apply_overrides_prepared(work, prepared)

    # 7) regionalne
    filtered = []
    for ch in work:
        if ch.category == "regionalne":
            if regional_mode == "none":
                stats["regional_skipped"] += 1
                continue
            if regional_mode == "selected":
                city = _regional_city(ch.norm_key)
                if city is None:
                    city = _find_city(ch.norm_key)
                if city and not _city_selected(city, regional_set):
                    stats["regional_skipped"] += 1
                    continue
        if ch.category == "ppv" and not ppv_sep:
            stats["ppv_skipped"] += 1
            continue
        if ch.category == "dorosli" and not adult_sep:
            stats["adult_skipped"] += 1
            continue
        if ch.category == "radio" and not radio_on:
            stats["radio_skipped"] += 1
            continue
        filtered.append(ch)

    # 8) deduplikacja
    duplicates = []
    if keep_all:
        kept = filtered
        for ch in kept:
            ch.clean_name = _with_suffix(ch.clean_name, ch.quality, True, not autoclean)
    else:
        groups = {}  # type: Dict[tuple, List[Channel]]
        first_seen = []
        for ch in filtered:
            dkey = (ch.alias_key or ch.norm_key or ("_n%d_%s" % (ch.order, ch.name)), ch.is_radio, ch.category)
            if dkey not in groups:
                groups[dkey] = []
                first_seen.append(dkey)
            groups[dkey].append(ch)
        kept = []
        for dkey in first_seen:
            members = groups[dkey]
            members.sort(key=lambda c: _variant_rank(c, pref) + (c.order,
                                        c.stream_id if c.stream_id is not None else -1, c.name))
            manual = _variant_member(members, _variant_sid(prepared, dkey[0]))
            if manual is not None:
                members.remove(manual)
                members.insert(0, manual)
            best = members[0]
            if len(members) > 1:
                duplicates.append((best, members[1:]))
                stats["dup_removed"] += len(members) - 1
            kept.append(best)
        if suffix:
            for ch in kept:
                ch.clean_name = _with_suffix(ch.clean_name, ch.quality, False, not autoclean)
    stats["live_kept"] = len(kept)

    # 10) bukiety wg kategorii
    by_cat = {}  # type: Dict[str, List[Channel]]
    for ch in kept:
        cat = ch.category if ch.category in _LIVE_LABELS else "inne"
        ch.category = cat
        by_cat.setdefault(cat, []).append(ch)

    plans = []
    for cat in _LIVE_KEYS:
        if cat == "ulubione":
            fav = _favourites(kept, favourite_names(options), aliases)
            entries = list(fav)
        else:
            members = sorted(by_cat.get(cat, []), key=lambda c: _live_sort_key(c, sort_mode, aliases))
            entries = _with_markers(members) if markers_on else list(members)
        if not entries:
            continue
        plans.append(BouquetPlan(key=cat, title="%s %s" % (prefix, _LIVE_LABELS[cat]) if prefix else
                                 _LIVE_LABELS[cat], kind=KIND_LIVE, entries=entries, service_type=stype))
    kept_sorted = [e for p in plans if p.key != "ulubione" for e in p.entries if isinstance(e, Channel)]
    LOG.info("Live: %d na wejsciu, %d zostalo, %d duplikatow, %d bukietow",
             stats["live_in"], stats["live_kept"], stats["dup_removed"], len(plans))
    return CleanResult(plans=plans, kept=kept_sorted, stats=stats, duplicates=duplicates)


def _variant_sid(prepared: Dict[str, dict], key: str) -> Optional[int]:
    """overrides["live:<klucz>"]["variant"] (stream_id wybranej recznie wersji) albo None."""
    if not prepared or not key:
        return None
    ov = prepared.get("key:" + key)
    if not ov:
        return None
    value = ov.get("variant")
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _variant_member(members: List[Channel], sid: Optional[int]) -> Optional[Channel]:
    if sid is None:
        return None
    for ch in members:
        if ch.stream_id is not None and int(ch.stream_id) == sid:
            return ch
    return None


def _lookup_override(ch: Channel, prepared: Dict[str, dict]) -> Optional[dict]:
    if not prepared:
        return None
    ov = None
    if ch.stream_id is not None:
        ov = prepared.get("id:" + str(ch.stream_id))
    if ov is None:
        key = ch.norm_key or fix_typos(norm(ch.name))
        ov = prepared.get("key:" + key)
        if ov is None and ch.alias_key:
            ov = prepared.get("key:" + ch.alias_key)
    return ov


# ---------------------------------------------------------------------------
# Live 1.1: kategorie dostawcy jako bukiety (UX_SPEC sekcja 5)
# ---------------------------------------------------------------------------

# Powody pominiecia wariantu kanalu (pole "why" w indeksie kanalow, UX_SPEC 6.3 i 11 pkt 5)
SKIP_REASONS = {
    "off": "kategoria niezaznaczona",
    "no_event": "brak transmisji (NO EVENT)",
    "adult": "treści dla dorosłych są ukryte",
    "foreign": "kanał z innego kraju",
    "hidden": "ukryty przez Ciebie",
    "city": "TVP3 miasta spoza wybranych",
    "dup": "wybrano inną wersję tego kanału",
    "topic": "temat bukietu jest wyłączony",
    "ppv": "kanały PPV są wyłączone",
    "radio": "radio jest wyłączone",
    "blacklist": "ukryty słowem z Twojej czarnej listy",
}

# Powody pominiecia bukietu (podglad zmian S18)
SKIPPED_BOUQUET_TEXT = {
    "all_dup": "wszystkie kanały są już w innych bukietach",
    "missing": "brak u dostawcy",
    "empty": "pusta kategoria",
}

QUALITY_PREF_LABELS = {
    "order": "wg kolejności jakości",
    "auto_test": "automatycznie wg testu strumieni",
    "hd_first": "stabilna HD",
    "uhd_first": "najwyższa rozdzielczość",
    "raw_first": "oryginalny sygnał (RAW)",
    "keep_all": "wszystkie wersje",
}

_LIVE_STAT_KEYS = ("live_in", "live_kept", "dup_removed", "adult_skipped", "ppv_skipped", "no_event_skipped",
                   "markers_skipped", "non_pl_skipped", "regional_skipped", "radio_skipped", "hidden",
                   "off_skipped", "topic_skipped", "bouquets", "bouquets_skipped", "blacklist_skipped")


def _sg(obj, name: str, default=None):
    """Pole Selection / SelGroup / SelItem (dataclass z model.py albo dict) - bez twardej zaleznosci."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        value = obj.get(name, default)
    else:
        value = getattr(obj, name, default)
    return default if value is None else value


class _OptView(object):
    """Options z podmienionymi polami (uklad tematyczny 1.1 liczony silnikiem 1.0)."""

    def __init__(self, base, **overrides):
        self._base = base
        self._over = overrides

    def __getattr__(self, name):
        over = self.__dict__.get("_over") or {}
        if name in over:
            return over[name]
        return getattr(self.__dict__.get("_base"), name)


class _CatTable(object):
    """Kategorie live dostawcy: kolejnosc, nazwy, wyszukiwanie po nazwie."""

    def __init__(self, categories):
        self.order = []      # type: List[str]
        self.names = {}      # type: Dict[str, str]
        self.by_name = {}    # type: Dict[str, str]
        pairs = []
        if isinstance(categories, dict):
            pairs = list(categories.items())
        elif categories:
            for c in categories:
                if isinstance(c, (list, tuple)) and len(c) >= 2:
                    pairs.append((c[0], c[1]))
                elif c is not None and hasattr(c, "category_id"):
                    pairs.append((getattr(c, "category_id"), getattr(c, "name", "")))
        for cid, name in pairs:
            self.add(_s(cid).strip(), _s(name))

    def add(self, cid: str, name: str) -> None:
        if not cid or cid in self.names:
            return
        self.order.append(cid)
        self.names[cid] = name
        self.by_name.setdefault(name, cid)

    def resolve(self, ch: Channel) -> str:
        cid = category_id_of(ch.group_id, ch.group)
        if cid in self.names:
            return cid
        raw = _s(ch.group_id).strip()
        if raw and raw in self.names:
            return raw
        named = self.by_name.get(ch.group or "")
        if named:
            return named
        self.add(cid, ch.group or "")
        return cid


class _Item(object):
    """Wariant kanalu live w przebiegu 1.1."""
    __slots__ = ("ch", "cid", "why", "city", "bq", "pick", "kept", "dup_other")

    def __init__(self, ch: Channel, cid: str):
        self.ch = ch
        self.cid = cid
        self.why = ""
        self.city = None    # type: Optional[str]
        self.bq = ""
        self.pick = ""
        self.kept = False
        self.dup_other = False   # why == "dup": kanal zostal w INNYM bukiecie (nie gorsza wersja w tym samym)


def _dedup_key(ch: Channel) -> Tuple[str, bool]:
    return (ch.alias_key or ch.norm_key or ("_n%d_%s" % (ch.order, ch.name)), bool(ch.is_radio))


def _qsort(ch: Channel, pref, rank: int = 0):
    return _variant_rank(ch, pref) + (rank, ch.order,
            ch.stream_id if ch.stream_id is not None else -1, ch.name or "")


def _regional_set(selection, options) -> Set[str]:
    reg = _sg(selection, "regional", None)
    if reg is None:
        mode = _opt(options, "regional_mode", "all")
        if mode == "none":
            return set()
        if mode == "selected":
            out = {fix_typos(norm(c)) for c in _as_list(_opt(options, "regional_list", []))}
            return {"gorzowwielkopolski" if c.startswith("gorzow") else c for c in out if c}
        return set(REGIONAL_KEYS)
    out = set()
    for c in _as_list(reg):
        k = fix_typos(norm(c))
        if k.startswith("gorzow"):
            k = "gorzowwielkopolski"
        if k:
            out.add(k)
    return out


def _annotate(ch: Channel, cid: str, options, aliases: AliasDB, autoclean: bool, only_pl: bool,
              extra: Set[str], adult_skip: bool) -> Optional[_Item]:
    """Cechy wariantu (jak w 1.0, na nazwie po ucieciu); None = linia-separator dostawcy."""
    name = ch.name or ""
    group = ch.group or ""
    trimmed = apply_name_trim(name, options)
    if is_marker(name) or (trimmed != name and is_marker(trimmed)):
        ch.is_marker = True
        return None
    it = _Item(ch, cid)
    ch.is_no_event = bool(is_no_event(name) or (trimmed != name and is_no_event(trimmed)))
    ch.is_ppv = bool(ch.is_ppv or is_ppv(name, group) or (trimmed != name and is_ppv(trimmed)))
    ch.is_adult = bool(ch.is_adult or is_adult(name, group) or (trimmed != name and is_adult(trimmed)))
    ch.country = _detect_country(name, group, aliases)
    if not ch.country and trimmed != name:
        ch.country = _detect_country(trimmed, group, aliases)
    if not ch.is_radio and _RADIO_GROUP_RE.search(_up(group)):
        ch.is_radio = True
    key = fix_typos(norm(trimmed))
    alias = None if (ch.is_adult or ch.is_ppv) else aliases.lookup(key)
    ch.norm_key = key
    ch.alias_key = alias.key if alias is not None else ""
    ch.quality = detect_quality(trimmed) or detect_quality(name)
    ch.clean_name = clean_display_name(trimmed, alias) if autoclean else (_collapse(trimmed) or name)
    it.city = _tvp3_city(key)
    black = blacklist_regex(_opt(options, "blacklist", ""))
    if ch.is_no_event:
        it.why = "no_event"
    elif black is not None and is_blacklisted(name, group, rx=black):
        it.why = "blacklist"
    elif ch.is_adult and adult_skip:
        it.why = "adult"
    elif only_pl and not ch.is_adult and ch.country != "PL" and ch.country not in extra:
        it.why = "foreign"
    return it


def _bouquet_title(cid: str, item, table: _CatTable, options) -> str:
    custom = _collapse(_s(_sg(item, "name", ""))) if item is not None else ""
    pname = table.names.get(cid) or _s(_sg(item, "provider_name", "")) or cid
    base = custom or clean_bouquet_title(pname, bool(_opt(options, "bouquet_name_clean", True))) or pname
    prefix = bouquet_prefix(options, "")
    return "%s %s" % (prefix, base) if prefix else base


def _sort_entries(placed: List[Tuple[int, Channel]], mode: str, aliases: AliasDB) -> List[Channel]:
    def key(t):
        pos, ch = t
        name_key = _sort_text(ch.clean_name or ch.name)
        tail = (pos, ch.stream_id if ch.stream_id is not None else -1, ch.name or "")
        if mode == "alpha":
            return (name_key,) + tail
        if mode == "canonical":
            return (popularity_rank(ch, aliases), pos, name_key) + tail[1:]
        return (pos, name_key) + tail[1:]
    return [ch for _pos, ch in sorted(placed, key=key)]


def _selection_from_options(options) -> dict:
    """Selection zastepcze, gdy process_live dostal selection=None (stan "nigdy nie wybierano")."""
    return {
        "live": {"items": [], "known": [], "all_off": not bool(_opt(options, "live_enabled", True))},
        "thematic": {"items": []},
        "vod": {"items": []},
        "series": {"items": []},
        "regional": None,
        "favourites": {"on": False, "name": "Ulubione", "position": "top", "keys": []},
    }


def _chosen_live(selection, table: _CatTable) -> Tuple[List[str], Dict[str, Any], bool]:
    """(zaznaczone ID w kolejnosci bukietow, SelItem po ID, czy lista byla pusta)."""
    live = _sg(selection, "live", None)
    items = list(_sg(live, "items", []) or [])
    meta = {}   # type: Dict[str, Any]
    order = []  # type: List[str]
    if items:
        for it in items:
            cid = _s(_sg(it, "id", "")).strip()
            if not cid or cid in meta:
                continue
            meta[cid] = it
            if bool(_sg(it, "on", False)):
                order.append(cid)
        return order, meta, False
    if bool(_sg(live, "all_off", False)):
        return [], meta, True
    return [cid for cid in table.order if preselect_category(table.names.get(cid, ""))], meta, True


def process_live(channels, categories=None, options=None, selection=None, overrides=None,
                 aliases: Optional[AliasDB] = None, progress: Optional[Callable[[int, int], None]] = None):
    """Plany bukietow live. progress(zrobione, wszystkie) - postep porzadkowania (uklad wg kategorii dostawcy).

    1.1 (UX_SPEC 8): process_live(channels, categories, options, selection, overrides)
        -> (plany, statystyki, wpisy indeksu kanalow 6.3). categories = [(id, nazwa)] w kolejnosci
        dostawcy (moze byc puste - wtedy z kanalow). Uklad wg options.bouquet_layout.
    1.0: process_live(channels, options, aliases, overrides=None) -> CleanResult (uklad tematyczny).
    """
    if hasattr(categories, "quality_pref") or isinstance(options, AliasDB):
        legacy_aliases = options if (options is None or isinstance(options, AliasDB)) else aliases
        legacy_ov = overrides if overrides is not None else (selection if isinstance(selection, dict) else None)
        return _process_live_legacy(channels, categories, legacy_aliases or aliases, legacy_ov)
    if options is None:
        options = Options()
    if aliases is None:
        aliases = default_aliases()
    if selection is None:
        selection = _selection_from_options(options)
    table = _CatTable(categories)
    chans = [ch for ch in (channels or []) if isinstance(ch, Channel) and ch.source_kind == KIND_LIVE]
    if _opt(options, "bouquet_layout", "provider") == "thematic":
        return _live_thematic(chans, table, options, selection, overrides, aliases)
    return _live_provider(chans, table, options, selection, overrides, aliases, progress)


def _tick(progress, done: int, total: int) -> None:
    """Postep co PROGRESS_EVERY pozycji. Bez time.sleep(0): czesty dobrowolny zwrot GIL odbiera go watkowi
    GUI (czeka on wtedy kolejne 5 ms) - zmierzone; petla Pythona i tak oddaje GIL co sys.getswitchinterval()."""
    if progress is None or done % PROGRESS_EVERY:
        return
    try:
        progress(done, total)
    except Exception:  # noqa: BLE001 - postep nie moze przerwac porzadkowania
        pass


def _new_stats() -> Dict[str, Any]:
    return dict((k, 0) for k in _LIVE_STAT_KEYS)


def _live_provider(chans: List[Channel], table: _CatTable, options, selection, overrides,
                   aliases: AliasDB, progress=None):
    stats = _new_stats()
    prepared = _prepare_overrides(overrides) if overrides else {}
    autoclean = bool(_opt(options, "name_autoclean", True))
    only_pl = bool(_opt(options, "only_pl", True))
    extra = {c.upper() for c in _as_list(_opt(options, "extra_countries", ""))}
    adult_skip = _opt(options, "adult_mode", "skip") != "separate"
    pref = quality_pref(options)
    keep_all = pref == "keep_all"
    suffix = keep_all or bool(_opt(options, "show_quality_suffix", False))
    scope = _opt(options, "dup_scope", "each")
    sort_mode = effective_sort(options)
    stype = int(_opt(options, "service_type_live", 5002))
    regional = _regional_set(selection, options)

    # 1) cechy wszystkich wariantow (indeks zawiera tez kategorie niezaznaczone)
    items = []  # type: List[_Item]
    counts = {}  # type: Dict[str, int]
    for ch in chans:
        stats["live_in"] += 1
        _tick(progress, stats["live_in"], len(chans))
        cid = table.resolve(ch)
        it = _annotate(ch, cid, options, aliases, autoclean, only_pl, extra, adult_skip)
        if it is None:
            stats["markers_skipped"] += 1
            continue
        counts[cid] = counts.get(cid, 0) + 1
        items.append(it)

    order, meta, _empty = _chosen_live(selection, table)
    rank = dict((cid, i) for i, cid in enumerate(order))

    # 2) filtry: ukryte, miasta TVP3, kategorie niezaznaczone; korekty nazw
    for it in items:
        ch = it.ch
        ov = _lookup_override(ch, prepared)
        if ov is not None:
            if ov.get("hidden"):
                it.why = it.why or "hidden"
            name = ov.get("name")
            if isinstance(name, str) and name.strip():
                ch.clean_name = _collapse(name)
            epg = ov.get("epg_id")
            if isinstance(epg, str) and epg.strip():
                ch.epg_id = epg.strip()
            ch.ref_from = donor_ref(ov.get("ref_from"))
        if not it.why and it.city and not _city_selected(it.city, regional):
            it.why = "city"
        if not it.why and it.cid not in rank:
            it.why = "off"
        if it.cid in rank:
            if it.why == "no_event":
                stats["no_event_skipped"] += 1
            elif it.why == "adult":
                stats["adult_skipped"] += 1
            elif it.why == "foreign":
                stats["non_pl_skipped"] += 1
            elif it.why == "hidden":
                stats["hidden"] += 1
            elif it.why == "city":
                stats["regional_skipped"] += 1
            elif it.why == "blacklist":
                stats["blacklist_skipped"] += 1
        elif it.why == "off":
            stats["off_skipped"] += 1

    # 3-5) usuwanie powtorzen
    cands = [it for it in items if not it.why]
    cands.sort(key=lambda it: (rank[it.cid], it.ch.order,
                               it.ch.stream_id if it.ch.stream_id is not None else -1, it.ch.name or ""))
    placed = {}  # type: Dict[str, List[Tuple[int, Channel]]]

    def place(cid: str, pos: int, it: _Item, pick: str) -> None:
        it.kept = True
        it.bq = cid
        it.pick = pick
        placed.setdefault(cid, []).append((pos, it.ch))

    if keep_all:
        for it in cands:
            place(it.cid, it.ch.order, it, "all")
    else:
        groups = {}  # type: Dict[tuple, List[_Item]]
        first_seen = []
        for it in cands:
            dkey = _dedup_key(it.ch)
            gk = dkey if scope != "each" else (it.cid,) + dkey
            if gk not in groups:
                groups[gk] = []
                first_seen.append(gk)
            groups[gk].append(it)
        for gk in first_seen:
            members = groups[gk]
            key = gk[0] if scope != "each" else gk[1]
            manual = _variant_member([m.ch for m in members], _variant_sid(prepared, key))
            if manual is not None:
                best = next(m for m in members if m.ch is manual)
                pick = "manual"
            else:
                best = min(members, key=lambda m: _qsort(m.ch, pref, rank[m.cid]))
                pick = "auto"
            first = members[0]
            place(first.cid, first.ch.order, best, pick)
            for m in members:
                if m is not best:
                    m.why = "dup"
                    m.dup_other = m.cid != first.cid
                    stats["dup_removed"] += 1

    # 7) dopisek jakosci
    if suffix:
        for entries in placed.values():
            for _pos, ch in entries:
                ch.clean_name = _with_suffix(ch.clean_name, ch.quality, keep_all, not autoclean)

    # 6, 8) plany w kolejnosci uzytkownika; puste bukiety pomijane
    plans = []  # type: List[BouquetPlan]
    skipped = []  # type: List[dict]
    used = set()  # type: Set[str]
    had_cands = {it.cid for it in items if it.why in ("", "dup")}
    plan_counts = {}  # type: Dict[str, int]
    for cid in order:
        key = _unique_slug(cid, used, prefix="c")
        title = _bouquet_title(cid, meta.get(cid), table, options)
        entries = placed.get(cid) or []
        if not entries:
            if cid not in table.names:
                reason = "missing"
            elif cid in had_cands:
                reason = "all_dup"
            else:
                reason = "empty"
            skipped.append({"id": cid, "name": title, "reason": reason,
                            "text": "%s – pominięty, %s" % (title, SKIPPED_BOUQUET_TEXT[reason])})
            continue
        members = _sort_entries(entries, sort_mode, aliases)
        for ch in members:
            ch.category = key
        plan_counts[cid] = len(members)
        plans.append(BouquetPlan(key=key, title=title, kind=KIND_LIVE, entries=list(members), service_type=stype))

    kept_items = [it for it in items if it.kept]
    stats["live_kept"] = len(kept_items)
    stats["bouquets"] = len(plans)
    stats["bouquets_skipped"] = len(skipped)
    stats["skipped"] = skipped
    stats["layout"] = "provider"
    stats["live_selected"] = sum(1 for it in items if it.cid in rank)
    stats["live_total"] = stats["live_in"]
    stats["excluded_reasons"] = _excluded_reasons(items, stats["markers_skipped"], rank)
    stats["regional_local"] = place_local_cities(plans, _local_cities(selection, regional), "provider")
    plans.extend(extra_live_plans(chans, table, options, selection, aliases, stype, stats))

    _finish_favourites(plans, items, selection, options, aliases, prepared, pref, suffix, keep_all,
                       autoclean, stype, stats)
    stats["categories"] = _category_stats(table, items, counts, plan_counts)
    stats["source_categories"] = sorted({it.cid for it in kept_items}, key=lambda c: (rank.get(c, 1 << 30), c))
    index = _index_entries(items, adult_skip, suffix, keep_all, autoclean)
    LOG.info("Live (kategorie dostawcy): %d na wejsciu, %d zostalo, %d powtorzen, %d bukietow, %d pominietych",
             stats["live_in"], stats["live_kept"], stats["dup_removed"], len(plans), len(skipped))
    return plans, stats, index


def _category_stats(table: _CatTable, items: List[_Item], counts: Dict[str, int],
                    plan_counts: Dict[str, int]) -> Dict[str, dict]:
    out = {}  # type: Dict[str, dict]
    reasons = {}  # type: Dict[str, Dict[str, int]]
    for it in items:
        if it.why and it.why != "off":
            r = reasons.setdefault(it.cid, {})
            r[it.why] = r.get(it.why, 0) + 1
    for cid in table.order:
        out[cid] = {"name": table.names.get(cid, ""), "count": counts.get(cid, 0),
                    "kept": plan_counts.get(cid, 0), "skipped": reasons.get(cid, {})}
    return out


def archive_variants(channels) -> Tuple[Dict[str, int], Dict[str, int]]:
    """Kanaly z archiwum (tv_archive=1): {(kraj, klucz kanalu): stream_id}, {program TV: stream_id}.
    Pierwszy wariant wygrywa (kolejnosc dostawcy)."""
    by_key, by_epg = {}, {}  # type: Dict[Tuple[str, str], int], Dict[str, int]
    for ch in channels:
        if not getattr(ch, "tv_archive", 0) or ch.stream_id is None:
            continue
        key = ch.alias_key or ch.norm_key or ""
        if key:
            by_key.setdefault((ch.country or "", key), int(ch.stream_id))
        epg_id = (ch.epg_id or "").strip().lower()
        if epg_id:
            by_epg.setdefault(epg_id, int(ch.stream_id))
    return by_key, by_epg


def archive_sid(ch, by_key, by_epg) -> Optional[int]:
    """Numer kanalu do archiwum dla `ch`: wlasny (gdy ma archiwum), potem wariant o tym samym programie TV,
    potem o tym samym kluczu nazwy. None gdy zaden wariant nie ma archiwum."""
    if getattr(ch, "tv_archive", 0) and ch.stream_id is not None:
        return int(ch.stream_id)
    epg_id = (ch.epg_id or "").strip().lower()
    if epg_id and epg_id in by_epg:
        return by_epg[epg_id]
    key = ch.alias_key or ch.norm_key or ""
    return by_key.get((ch.country or "", key)) if key else None


def _index_entries(items: List[_Item], adult_skip: bool, suffix: bool, keep_all: bool,
                   autoclean: bool) -> List[dict]:
    """Wpisy channels_index.json (UX_SPEC 6.3): bez URL-i i sekretow. Pole 'arch' (B2): numer kanalu z archiwum
    u dostawcy - wlasny albo innej wersji jakosci tego samego kanalu (ten sam klucz albo program TV)."""
    out = []
    arch_by_key, arch_by_epg = archive_variants(it.ch for it in items)
    for it in items:
        ch = it.ch
        if adult_skip and ch.is_adult:
            continue   # "ukryte": 18+ nie pojawia sie nigdzie
        name = ch.clean_name or ch.name or ""
        if not it.kept and suffix:
            name = _with_suffix(name, ch.quality, keep_all, not autoclean)
        entry = {
            "cat": it.cid,
            "sid": ch.stream_id,
            "raw": ch.name or "",
            "key": ch.alias_key or ch.norm_key or "",
            "name": name,
            "q": _QUALITY_LABEL.get(ch.quality or "", ""),
            "kept": bool(it.kept),
            "city": it.city or None,
            "radio": bool(ch.is_radio),
            "cc": ch.country or "",          # 1.2 (§15.5): kraj kanalu - lista kanalow zagranicznych
        }
        arch = archive_sid(ch, arch_by_key, arch_by_epg)
        if arch is not None:
            entry["arch"] = arch
        if it.kept:
            entry["bq"] = it.bq
            entry["pick"] = it.pick
        else:
            entry["why"] = it.why or "dup"
        out.append(entry)
    return out


def _fav_lookup_keys(key: str, aliases: AliasDB) -> List[str]:
    out = []
    for k in (key, fix_typos(norm(key))):
        if k and k not in out:
            out.append(k)
        entry = aliases.lookup(k) if (k and aliases is not None) else None
        if entry is not None and entry.key not in out:
            out.append(entry.key)
    return out


def _finish_favourites(plans: List[BouquetPlan], items: List[_Item], selection, options, aliases: AliasDB,
                       prepared: Dict[str, dict], pref: str, suffix: bool, keep_all: bool, autoclean: bool,
                       stype: int, stats: Dict[str, Any]) -> None:
    """Wlasny bukiet ulubionych (UX_SPEC 5.6): kolejnosc favourites.keys, najlepsza wersja spośrod
    wszystkich kategorii dostawcy (takze odznaczonych), bez ukrytych."""
    stats["favourites_missing"] = []
    fav = _sg(selection, "favourites", None)
    if fav is None or not bool(_sg(fav, "on", False)):
        return
    keys = [k for k in (_s(x).strip() for x in (_sg(fav, "keys", []) or [])) if k]
    if not keys:
        return
    pool = {}    # type: Dict[str, List[_Item]]
    for it in items:
        if it.why in ("no_event", "adult", "hidden"):
            continue
        pool.setdefault(_dedup_key(it.ch)[0], []).append(it)
    entries = []  # type: List[Channel]
    used = set()  # type: Set[int]
    missing = []
    for fk in keys:
        cands = []  # type: List[_Item]
        for k in _fav_lookup_keys(fk, aliases):
            cands = pool.get(k) or []
            if cands:
                break
        if not cands:
            missing.append(fk)
            continue
        tv = [c for c in cands if not c.ch.is_radio] or cands
        kept = [c for c in tv if c.kept]
        if kept:
            chosen = min(kept, key=lambda m: _qsort(m.ch, pref))
            ch = chosen.ch
            done = True
        else:
            manual = _variant_member([m.ch for m in tv], _variant_sid(prepared, _dedup_key(tv[0].ch)[0]))
            ch = manual if manual is not None else min(tv, key=lambda m: _qsort(m.ch, pref)).ch
            done = False
        if id(ch) in used:
            continue
        used.add(id(ch))
        dup = copy.copy(ch)
        dup.epg_ids = dict(ch.epg_ids)
        dup.category = "ulubione"
        if not done and suffix:
            dup.clean_name = _with_suffix(dup.clean_name, dup.quality, keep_all, not autoclean)
        entries.append(dup)
    if missing:
        stats["favourites_missing"] = missing
        LOG.info("Ulubione: %d kanalow bez odpowiednika u dostawcy", len(missing))
    if not entries:
        return
    title = _collapse(_s(_sg(fav, "name", ""))) or "Ulubione"
    plan = BouquetPlan(key="ulubione", title=title, kind=KIND_LIVE, entries=entries, service_type=stype)
    if _s(_sg(fav, "position", "top")) == "bottom":
        plans.append(plan)
    else:
        plans.insert(0, plan)
    stats["favourites"] = len(entries)


def _thematic_topics(selection) -> List[Tuple[str, Optional[str], bool]]:
    """[(klucz tematu, wlasna nazwa, wlaczony)] w kolejnosci uzytkownika; brakujace tematy na koncu."""
    group = _sg(selection, "thematic", None)
    out = []
    seen = set()
    for it in list(_sg(group, "items", []) or []):
        key = _s(_sg(it, "id", "")).strip()
        if not key or key in seen or key not in _LIVE_LABELS or key == "ulubione":
            continue
        seen.add(key)
        name = _collapse(_s(_sg(it, "name", ""))) or None
        out.append((key, name, bool(_sg(it, "on", False))))
    for key in _LIVE_KEYS:
        if key in seen or key == "ulubione":
            continue
        out.append((key, None, key not in ("ppv", "dorosli")))
    return out


def _live_thematic(chans: List[Channel], table: _CatTable, options, selection, overrides, aliases: AliasDB):
    """Uklad tematyczny (UX_SPEC 5.3, koniec): silnik 1.0 na kanalach z zaznaczonych kategorii,
    tematy, ich nazwy i kolejnosc z selection.thematic."""
    prepared = _prepare_overrides(overrides) if overrides else {}
    autoclean = bool(_opt(options, "name_autoclean", True))
    only_pl = bool(_opt(options, "only_pl", True))
    extra = {c.upper() for c in _as_list(_opt(options, "extra_countries", ""))}
    pref = quality_pref(options)
    keep_all = pref == "keep_all"
    suffix = keep_all or bool(_opt(options, "show_quality_suffix", False))
    stype = int(_opt(options, "service_type_live", 5002))
    topics = _thematic_topics(selection)
    on = {k for k, _n, o in topics if o}
    adult_sep = _opt(options, "adult_mode", "skip") == "separate" and "dorosli" in on
    regional = _regional_set(selection, options)

    cids = [table.resolve(ch) for ch in chans]
    live = _sg(selection, "live", None)
    sel_items = list(_sg(live, "items", []) or [])
    if sel_items:
        chosen = {_s(_sg(it, "id", "")).strip() for it in sel_items if bool(_sg(it, "on", False))}
    elif bool(_sg(live, "all_off", False)):
        chosen = set()
    else:
        chosen = None     # pusta lista = wszystkie kategorie (jak w 1.0)
    source = [ch for ch, cid in zip(chans, cids) if chosen is None or cid in chosen]

    view = _OptView(options,
                    radio_enabled="radio" in on,
                    holiday_enabled="swiateczne" in on,
                    ppv_mode="separate" if "ppv" in on else "skip",
                    adult_mode="separate" if adult_sep else "skip",
                    regional_mode="selected",
                    regional_list=sorted(regional),
                    favourites=[],
                    favourites_default=False,
                    bouquet_prefix="")
    res = _process_live_legacy(source, view, aliases, overrides)
    stats = _new_stats()
    for k, v in (res.stats or {}).items():
        stats[k] = v

    prefix = bouquet_prefix(options, "")
    by_key = dict((p.key, p) for p in res.plans)
    plans = []
    topic_dropped = set()  # type: Set[int]
    for key, name, enabled in topics:
        plan = by_key.get(key)
        if plan is None:
            continue
        if not enabled:
            for e in plan.entries:
                if isinstance(e, Channel):
                    topic_dropped.add(id(e))
                    stats["topic_skipped"] += 1
            continue
        label = name or _LIVE_LABELS.get(key, key)
        plan.title = "%s %s" % (prefix, label) if prefix else label
        plans.append(plan)
    kept_ids = {id(e) for p in plans for e in p.entries if isinstance(e, Channel)}
    stats["live_kept"] = len(kept_ids)

    # indeks i pula ulubionych: wszystkie warianty, takze z kategorii niezaznaczonych
    in_source = set(id(ch) for ch in source)
    black = blacklist_regex(_opt(options, "blacklist", ""))
    adult_skip_idx = _opt(options, "adult_mode", "skip") != "separate"
    items = []  # type: List[_Item]
    counts = {}  # type: Dict[str, int]
    plan_of = {}  # type: Dict[int, str]
    for p in plans:
        for e in p.entries:
            if isinstance(e, Channel):
                plan_of[id(e)] = p.key
    for ch, cid in zip(chans, cids):
        if ch.is_marker or is_marker(ch.name or ""):
            continue
        if id(ch) not in kept_ids and not ch.norm_key:
            it = _annotate(ch, cid, options, aliases, autoclean, only_pl, extra, adult_skip_idx)
            if it is None:
                continue
        else:
            it = _Item(ch, cid)
            it.city = _tvp3_city(ch.norm_key)
        counts[cid] = counts.get(cid, 0) + 1
        if id(ch) in kept_ids:
            it.kept = True
            it.bq = plan_of.get(id(ch), "")
            it.pick = "all" if keep_all else (
                "manual" if _variant_sid(prepared, _dedup_key(ch)[0]) == ch.stream_id else "auto")
        elif id(ch) not in in_source:
            it.why = "off"
        elif not it.why:
            if black is not None and is_blacklisted(ch.name or "", ch.group or "", rx=black):
                it.why = "blacklist"
            else:
                it.why = _thematic_reason(ch, prepared, regional, on, adult_sep, only_pl, extra,
                                          id(ch) in topic_dropped)
        items.append(it)

    markers = len(chans) - len(items)           # naglowki dostawcy (pominiete w petli wyzej)
    in_rank = dict((cid, 0) for cid in set(cids) if chosen is None or cid in chosen)
    stats["live_selected"] = sum(1 for it in items if it.cid in in_rank)
    stats["live_total"] = len(chans)
    stats["excluded_reasons"] = _excluded_reasons(items, markers, in_rank)
    stats["regional_local"] = place_local_cities(plans, _local_cities(selection, regional), "thematic")
    plans.extend(extra_live_plans(chans, table, options, selection, aliases, stype, stats))
    _finish_favourites(plans, items, selection, options, aliases, prepared, pref, suffix, keep_all,
                       autoclean, stype, stats)
    stats["bouquets"] = len(plans)
    stats["skipped"] = []
    stats["layout"] = "thematic"
    plan_counts = {}  # type: Dict[str, int]
    for it in items:
        if it.kept:
            plan_counts[it.cid] = plan_counts.get(it.cid, 0) + 1
    stats["categories"] = _category_stats(table, items, counts, plan_counts)
    stats["source_categories"] = [cid for cid in table.order if plan_counts.get(cid)]
    index = _index_entries(items, adult_skip_idx, suffix, keep_all, autoclean)
    return plans, stats, index


def _thematic_reason(ch: Channel, prepared: Dict[str, dict], regional: Set[str], on: Set[str],
                     adult_sep: bool, only_pl: bool, extra: Set[str], topic_off: bool) -> str:
    if topic_off:
        return "topic"
    if ch.is_no_event:
        return "no_event"
    ov = _lookup_override(ch, prepared)
    if ov is not None and ov.get("hidden"):
        return "hidden"
    if ch.is_ppv and "ppv" not in on:
        return "ppv"
    if ch.is_adult and not adult_sep:
        return "adult"
    if only_pl and not ch.is_adult and ch.country != "PL" and ch.country not in extra:
        return "foreign"
    if ch.is_radio and "radio" not in on:
        return "radio"
    city = _tvp3_city(ch.norm_key)
    if city and not _city_selected(city, regional):
        return "city"
    return "dup"


# ---------------------------------------------------------------------------
# 1.2: bukiety dodatkowe - kanaly zagraniczne (§15.5) i wydarzenia na zywo (§14.10)
# ---------------------------------------------------------------------------

FOREIGN_KEY = "zagraniczne"
EVENTS_KEY = "wydarzenia"
FOREIGN_TITLE = "Zagraniczne"
EVENTS_TITLE = "Wydarzenia na żywo"

# nazwy krajow do tytulow bukietow i list (kod jak w nazwie u dostawcy)
COUNTRY_NAMES = {
    "UK": "Wielka Brytania", "GB": "Wielka Brytania", "EN": "Anglojęzyczne", "ENG": "Anglojęzyczne",
    "US": "USA", "USA": "USA", "DE": "Niemcy", "GER": "Niemcy", "AT": "Austria", "CH": "Szwajcaria",
    "FR": "Francja", "FRA": "Francja", "IT": "Włochy", "ITA": "Włochy", "ES": "Hiszpania", "ESP": "Hiszpania",
    "PT": "Portugalia", "POR": "Portugalia", "NL": "Holandia", "NED": "Holandia", "BE": "Belgia",
    "DK": "Dania", "DEN": "Dania", "SE": "Szwecja", "SWE": "Szwecja", "NO": "Norwegia", "NOR": "Norwegia",
    "FI": "Finlandia", "FIN": "Finlandia", "IE": "Irlandia", "CZ": "Czechy", "CZE": "Czechy",
    "SK": "Słowacja", "SVK": "Słowacja", "HU": "Węgry", "HUN": "Węgry", "RO": "Rumunia", "ROU": "Rumunia",
    "BG": "Bułgaria", "GR": "Grecja", "GRE": "Grecja", "TR": "Turcja", "TUR": "Turcja", "RU": "Rosja",
    "RUS": "Rosja", "UA": "Ukraina", "UKR": "Ukraina", "BY": "Białoruś", "LT": "Litwa", "LV": "Łotwa",
    "EE": "Estonia", "HR": "Chorwacja", "RS": "Serbia", "SR": "Serbia", "BA": "Bośnia", "SI": "Słowenia",
    "MK": "Macedonia", "AL": "Albania", "EXYU": "Była Jugosławia", "AR": "Arabskie", "ARA": "Arabskie",
    "IN": "Indie", "IND": "Indie", "CA": "Kanada", "CAN": "Kanada", "BR": "Brazylia", "BRA": "Brazylia",
    "MX": "Meksyk", "MEX": "Meksyk", "AU": "Australia", "AUS": "Australia", "INT": "Międzynarodowe",
}

_PPV_LIKE_CAT_RE = re.compile(r"(?<![A-Z0-9])(?:PPV|PAY\s*PER\s*VIEW|EVENTS?|WYDARZENIA|LIVE\s*SPORT)(?![A-Z0-9])")
_EVENT_ACTIVE_RE = re.compile(
    r"(?<![A-Z0-9])(?:LIVE(?!\s*EVENTS?\s*ONLY)|NEXT|NOW|TERAZ|NA\s*ZYWO)(?![A-Z0-9])"
    r"|(?<!\d)\d{1,2}[:.]\d{2}(?!\d)"                                   # 20:00, 20.00
    r"|(?<!\d)\d{4}\s*(?:CET|CEST|UTC|GMT|BST)(?![A-Z])"                 # 2000 CET
    r"|(?<!\d)\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?(?!\d)"             # 25.11, 25/11/2026
    r"|(?<![A-Z])(?:MON|TUE|WED|THU|FRI|SAT|SUN|PON|WTO|SRO|CZW|PIA|SOB|NIE|NDZ)(?![A-Z])\s*\d"
    r"|(?<!\d)\d{1,2}\s+(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC|STY|LUT|KWI|MAJ|CZE|LIP|SIE|WRZ|PAZ|"
    r"LIS|GRU)")


def country_name(code: str) -> str:
    c = _s(code).upper()
    return COUNTRY_NAMES.get(c, c)


def is_ppv_like_category(name: str) -> bool:
    """Kategoria z wydarzeniami (PPV, EVENTS, WYDARZENIA) - zrodlo bukietu "Wydarzenia na zywo"."""
    return bool(_PPV_LIKE_CAT_RE.search(_up(name or "")))


def is_active_event(name: str) -> bool:
    """Nazwa wydarzenia z oznaczeniem LIVE/NEXT, data albo godzina (np. "NEXT | A - B | Wed 25 Nov 2000 CET")."""
    return bool(name) and not is_no_event(name) and bool(_EVENT_ACTIVE_RE.search(_up(name)))


def event_display_name(raw: str) -> str:
    """Nazwa wydarzenia do bukietu: bez krajowego przedrostka, pojedyncze spacje, bez osieroconych separatorow."""
    _code, rest = _name_prefix(raw or "")
    return strip_orphan_separators(_collapse(rest or raw or "")) or _collapse(raw or "")


def _foreign_sel(selection) -> Tuple[Set[str], Set[str], List[str]]:
    fr = _sg(selection, "foreign", None)
    countries = {c.strip().upper() for c in _as_list(_sg(fr, "countries", []) or []) if c.strip()}
    cats = {c for c in _as_list(_sg(fr, "categories", []) or [])}
    keys = [k for k in _as_list(_sg(fr, "keys", []) or [])]
    return countries, cats, keys


def _extra_info(ch: Channel, table: "_CatTable", options, aliases: AliasDB) -> dict:
    """Cechy kanalu dla bukietow dodatkowych - liczone lokalnie (kanal moze byc juz w innym bukiecie)."""
    name = ch.name or ""
    group = ch.group or ""
    trimmed = apply_name_trim(name, options)
    country = _detect_country(name, group, aliases) or (_detect_country(trimmed, group, aliases)
                                                        if trimmed != name else "")
    return {
        "cid": table.resolve(ch),
        "trimmed": trimmed,
        "marker": is_marker(name) or (trimmed != name and is_marker(trimmed))
        or is_blacklisted(name, group, rx=blacklist_regex(_opt(options, "blacklist", ""))),
        "no_event": is_no_event(name) or (trimmed != name and is_no_event(trimmed)),
        "adult": bool(ch.is_adult or is_adult(name, group)),
        "country": country,
        "key": fix_typos(norm(trimmed)),
        "quality": detect_quality(trimmed) or detect_quality(name),
    }


def _extra_copy(ch: Channel, info: dict, plan_key: str, display: str) -> Channel:
    dup = copy.copy(ch)
    dup.epg_ids = dict(ch.epg_ids)
    dup.category = plan_key
    dup.clean_name = display
    dup.country = info["country"]
    dup.quality = info["quality"]
    dup.norm_key = ch.norm_key or info["key"]
    return dup


def foreign_entries(chans: List[Channel], table: "_CatTable", options, selection,
                    aliases: AliasDB) -> List[Tuple[str, Channel]]:
    """[(kraj, kanal)] wybrane jako zagraniczne: kraj z listy, kategoria dostawcy albo pojedynczy kanal.
    Bez 18+ (przy "ukryte"), NO EVENT i naglowkow; ten sam kanal raz, w najlepszej wersji."""
    countries, cats, keys = _foreign_sel(selection)
    if not (countries or cats or keys):
        return []
    keyset = set(keys)
    adult_skip = _opt(options, "adult_mode", "skip") != "separate"
    pref = quality_pref(options)
    autoclean = bool(_opt(options, "name_autoclean", True))
    prepared = {}  # type: Dict[str, dict]
    groups = {}  # type: Dict[str, List[Tuple[dict, Channel]]]
    first = []
    for ch in chans:
        info = _extra_info(ch, table, options, aliases)
        if info["marker"] or info["no_event"] or (info["adult"] and adult_skip):
            continue
        cc = info["country"]
        by_country = bool(cc) and cc != "PL" and cc in countries
        if not (by_country or info["cid"] in cats or info["key"] in keyset):
            continue
        k = info["key"] or ("_n%d_%s" % (ch.order, ch.name))
        if k not in groups:
            groups[k] = []
            first.append(k)
        groups[k].append((info, ch))
    out = []
    for k in first:
        members = groups[k]
        info, ch = min(members, key=lambda m: _qsort(m[1], pref))
        if autoclean:
            display = clean_display_name(info["trimmed"], None)
        else:
            display = _collapse(info["trimmed"]) or ch.name
        out.append((info["country"] or "INT", _extra_copy(ch, info, FOREIGN_KEY, display)))
    return out


def event_entries(chans: List[Channel], table: "_CatTable", options, aliases: AliasDB) -> List[Channel]:
    """Aktywne wydarzenia (§14.10) z kategorii typu PPV/EVENTS: bez "NO EVENT" i naglowkow. Kategoria, w ktorej
    choc jedna pozycja ma LIVE/NEXT/date/godzine, daje tylko takie pozycje; kategoria bez tych oznaczen
    (np. "WALKI PPV" z nazwami gal) - wszystkie pozycje bez "NO EVENT"."""
    adult_skip = _opt(options, "adult_mode", "skip") != "separate"
    by_cat = {}  # type: Dict[str, List[Tuple[dict, Channel]]]
    order = []
    for ch in chans:
        cat_name = table.names.get(category_id_of(ch.group_id, ch.group), "") or ch.group or ""
        if not is_ppv_like_category(cat_name):
            continue
        info = _extra_info(ch, table, options, aliases)
        if info["marker"] or info["no_event"] or (info["adult"] and adult_skip):
            continue
        if info["cid"] not in by_cat:
            by_cat[info["cid"]] = []
            order.append(info["cid"])
        by_cat[info["cid"]].append((info, ch))
    out = []
    seen = set()
    for cid in order:
        members = by_cat[cid]
        active = [m for m in members if is_active_event(m[1].name or "")]
        for info, ch in (active or members):
            display = event_display_name(ch.name or "")
            if display.casefold() in seen:
                continue
            seen.add(display.casefold())
            out.append(_extra_copy(ch, info, EVENTS_KEY, display))
    return out


def extra_live_plans(chans: List[Channel], table: "_CatTable", options, selection, aliases: AliasDB,
                     stype: int, stats: Optional[Dict[str, Any]] = None) -> List[BouquetPlan]:
    """Bukiety dodatkowe 1.2, niezalezne od filtra "tylko polskie" i od wyboru kategorii: "Zagraniczne"
    (albo jeden na kraj) i "Wydarzenia na zywo". Wylaczone opcje = brak planu (stary bukiet znika)."""
    plans = []  # type: List[BouquetPlan]
    prefix = bouquet_prefix(options, "")

    def title(text: str) -> str:
        return "%s %s" % (prefix, text) if prefix else text

    if bool(_opt(options, "foreign_enabled", False)):
        entries = foreign_entries(chans, table, options, selection, aliases)
        if stats is not None:
            stats["foreign"] = len(entries)
        if entries and _opt(options, "foreign_split", "one") == "country":
            codes = []
            for cc, _ch in entries:
                if cc not in codes:
                    codes.append(cc)
            for cc in codes:
                key = "%s_%s" % (FOREIGN_KEY, slug(cc.lower(), 12).replace("-", "_") or "x")
                members = [ch for c, ch in entries if c == cc]
                for ch in members:
                    ch.category = key
                plans.append(BouquetPlan(key=key, title=title("%s – %s" % (FOREIGN_TITLE, country_name(cc))),
                                         kind=KIND_LIVE, entries=members, service_type=stype))
        elif entries:
            plans.append(BouquetPlan(key=FOREIGN_KEY, title=title(FOREIGN_TITLE), kind=KIND_LIVE,
                                     entries=[ch for _c, ch in entries], service_type=stype))
    if bool(_opt(options, "live_events", False)):
        events = event_entries(chans, table, options, aliases)
        if stats is not None:
            stats["live_events"] = len(events)
        if events:
            plans.append(BouquetPlan(key=EVENTS_KEY, title=title(EVENTS_TITLE), kind=KIND_LIVE, entries=events,
                                     service_type=stype))
    if plans:
        LOG.info("Bukiety dodatkowe: %s", ", ".join("%s (%d)" % (p.key, len(p.entries)) for p in plans))
    return plans


def variant_reason(chosen_q: str, other_qs: Iterable[str], pref: str, manual: bool = False) -> str:
    """Powod wyboru wersji kanalu po polsku (INFO w S3, UX_SPEC 11 pkt 5).

    chosen_q / other_qs: oznaczenia jakosci ("HD", "FHD", "4K"/"UHD", "RAW", "SD", "").
    """
    def label(q):
        q = _s(q).upper()
        q = "UHD" if q == "4K" else q
        return _QUALITY_LABEL.get(q, "") or "bez oznaczenia"

    if isinstance(pref, tuple):
        pref = "auto_test" if getattr(pref, "auto", False) else "order"
    pname = QUALITY_PREF_LABELS.get(pref, QUALITY_PREF_LABELS["order"])
    if manual:
        return "wersja wybrana ręcznie (MENU → Wybierz wersję…)"
    if pref == "keep_all":
        return "na liście są wszystkie wersje (ustawienie „wszystkie wersje”)"
    mine = label(chosen_q)
    others = []
    for q in other_qs or []:
        lq = label(q)
        if lq not in others:
            others.append(lq)
    if not others:
        return "jedyna wersja u dostawcy"
    worse = [q for q in others if q != mine]
    if not worse:
        return "%s – kilka takich samych wersji, wygrała pierwsza w kolejności bukietów" % mine
    return "%s wygrało z %s wg ustawienia „%s”" % (mine, ", ".join(worse), pname)


def name_too_short(raw: str, options) -> bool:
    """True, gdy po ucieciu (name_strip_*) z nazwy zostaja mniej niz 2 znaki (pytanie przy zapisie S11)."""
    if not raw:
        return False
    return len(_trim_raw(raw, options).strip()) < 2


def name_example(raw: str, options, aliases: Optional[AliasDB] = None) -> str:
    """Przyklad nazwy dla ekranu S11 - ta sama sciezka co aktualizacja: uciecie znakow z poczatku i konca,
    usuniecie podanych poczatkow, porzadkowanie (name_autoclean), dopisek jakosci.

    aliases: baza aliasow (UI moze przekazac default_aliases(), zeby uwzglednic nazwy z bazy kanalow);
    None = bez bazy (porzadkowanie samymi regulami).
    """
    raw = raw or ""
    if not raw.strip():
        return ""
    too_short = name_too_short(raw, options)
    trimmed = apply_name_trim(raw, options)
    autoclean = bool(_opt(options, "name_autoclean", True))
    if autoclean:
        alias = None
        if aliases is not None and not is_adult(raw) and not is_ppv(raw):
            alias = aliases.lookup(fix_typos(norm(trimmed)))
        name = clean_display_name(trimmed, alias)
    else:
        name = _collapse(trimmed) or raw
    quality = detect_quality(trimmed) or detect_quality(raw)
    pref = _opt(options, "quality_pref", "hd_first")
    if pref == "keep_all":
        name = _with_suffix(name, quality, True, not autoclean)
    elif bool(_opt(options, "show_quality_suffix", False)):
        name = _with_suffix(name, quality, False, not autoclean)
    if too_short:
        name = "%s – za dużo ucięte!" % name
    return name


def _favourites(kept: List[Channel], names: List[str], aliases: Optional[AliasDB] = None) -> List[Channel]:
    """Kopie kanalow z listy ulubionych (kolejnosc listy); dopasowanie po kluczu norm i kluczu aliasu.
    Nazwy bez dopasowania sa pomijane."""
    if not names:
        return []
    index = {}  # type: Dict[str, List[Channel]]
    for ch in sorted(kept, key=lambda c: (c.is_radio, c.order, c.name)):
        keys = {ch.norm_key, ch.alias_key, fix_typos(norm(ch.clean_name))}
        for k in keys:
            if k:
                index.setdefault(k, []).append(ch)
    out = []
    used = set()
    for name in names:
        k = fix_typos(norm(name))
        if not k:
            continue
        cands = list(index.get(k, []))
        if aliases is not None:
            entry = aliases.lookup(k)
            if entry is not None and entry.key != k:
                cands += index.get(entry.key, [])
        for ch in cands:
            if id(ch) in used:
                continue
            used.add(id(ch))
            dup = copy.copy(ch)
            dup.epg_ids = dict(ch.epg_ids)
            dup.category = "ulubione"
            out.append(dup)
    return out


def _with_markers(members: List[Channel]) -> List:
    if not members:
        return []
    first = {}
    for ch in members:
        g = ch.group or ""
        if g not in first or ch.order < first[g]:
            first[g] = ch.order
    ordered = sorted(enumerate(members), key=lambda t: (first[t[1].group or ""], t[1].group or "", t[0]))
    out = []
    current = None
    for _i, ch in ordered:
        g = ch.group or ""
        if g != current:
            current = g
            out.append(Marker(_clean_group_label(g)))
        out.append(ch)
    return out


# ---------------------------------------------------------------------------
# VOD
# ---------------------------------------------------------------------------


def _strip_pl_prefix(text: str) -> str:
    s = text or ""
    m = _PREFIX_ANY_RE.match(s)
    if m and _up(m.group(1)) in _PL_WORDS and s[m.end():].strip():
        return s[m.end():]
    m = _PREFIX_PL_SPACE_RE.match(s)
    if m and s[m.end():].strip():
        return s[m.end():]
    return s


def _vod_title(name: str, year_hint: Optional[int]) -> Tuple[str, str, Optional[int]]:
    """(nazwa_wyswietlana, tytul_bez_roku, rok)."""
    s = _strip_pl_prefix(name or "")
    s = _collapse(s.replace("•", " ").replace("|", " "))

    def repl(m):
        inner = _fold(m.group(1)).strip().lower()
        return " " if inner in _VOD_QUAL else m.group(0)

    s = _BRACKET_RE.sub(repl, s)
    words = s.split()
    while len(words) > 1 and _fold(words[-1]).strip(".,;:-").lower() in _VOD_QUAL:
        words.pop()
    display = _collapse(" ".join(words).strip(" -:–")) or _collapse(name or "")
    year = year_hint if year_hint else None
    m = _YEAR_PAREN_RE.search(display)
    base = display
    if m:
        if not year:
            year = int(m.group(1))
        base = _collapse(_YEAR_PAREN_RE.sub(" ", display))
    else:
        m2 = _YEAR_TAIL_RE.search(display)
        if m2 and len(display[:m2.start()].strip()) > 0:
            if not year:
                year = int(m2.group(1))
            base = _collapse(display[:m2.start()])
    return display, base or display, year


def _selected_ids(selection, kind: str) -> Tuple[Optional[List[str]], Dict[str, str]]:
    """(zaznaczone ID kategorii w kolejnosci albo None = nigdy nie wybierano, wlasne nazwy po ID)."""
    group = _sg(selection, kind, None)
    items = list(_sg(group, "items", []) or [])
    names = {}  # type: Dict[str, str]
    if not items:
        return None, names
    order = []
    for it in items:
        cid = _s(_sg(it, "id", "")).strip()
        if not cid:
            continue
        custom = _collapse(_s(_sg(it, "name", "")))
        if custom:
            names[cid] = custom
        if bool(_sg(it, "on", False)) and cid not in order:
            order.append(cid)
    return order, names


def _in_selection(group_id: str, group: str, ids: Optional[List[str]], ids_set: Set[str], kind: str) -> bool:
    if ids is None:
        return preselect_category(group or "", kind)
    if category_id_of(group_id, group) in ids_set:
        return True
    raw = _s(group_id).strip()
    return bool(raw) and raw in ids_set


def _title_suffix_if_live(title: str, live_titles, suffix: str) -> str:
    if not live_titles:
        return title
    taken = {_sort_text(t) for t in live_titles if t}
    if _sort_text(title) in taken:
        return "%s %s" % (title, suffix)
    return title


def _kind_title(cid: str, group: str, custom: Dict[str, str], options, live_titles, suffix: str) -> str:
    base = custom.get(cid) or clean_bouquet_title(group or "", bool(_opt(options, "bouquet_name_clean", True)))
    base = base or _collapse(group or "") or cid
    prefix = bouquet_prefix(options, "")
    title = "%s %s" % (prefix, base) if prefix else base
    return _title_suffix_if_live(title, live_titles, suffix)


def process_vod(items: Iterable[Channel], options: Options, selection=None,
                live_titles: Optional[Iterable[str]] = None) -> List[BouquetPlan]:
    """Plany VOD. selection (1.1): kategorie z selection.vod (kolejnosc i wlasne nazwy), nazwa bukietu
    = nazwa kategorii po porzadkowaniu, " (filmy)" gdy taka nazwa jest juz bukietem live (live_titles).
    Bez selection - zachowanie 1.0 (kategorie wybiera wywolujacy, tytul "VOD - ...")."""
    if selection is not None:
        return _process_vod_selected(items, options, selection, live_titles)
    adult_sep = _opt(options, "adult_mode", "skip") == "separate"
    pref = _opt(options, "quality_pref", "hd_first")
    dedup = bool(_opt(options, "vod_dedup", True)) and pref != "keep_all"
    qpref = quality_pref(options)   # "order" = kolejnosc quality_order uzytkownika (nie domyslna)
    sort_mode = _opt(options, "vod_sort", "added")
    limit = max(1, int(_opt(options, "vod_limit", 500)))
    prefix = bouquet_prefix(options, "PLMaker")
    stype = int(_opt(options, "service_type_vod", 5002))

    def sort_key(c: Channel):
        name_key = _sort_text(c.clean_name)
        sid = c.stream_id if c.stream_id is not None else -1
        if sort_mode == "alpha":
            return (name_key, -int(c.added or 0), c.order, sid)
        return (-int(c.added or 0), name_key, c.order, sid)

    # pamiec: grupa nigdy nie trzyma wiecej niz trim_at pozycji - nadmiar obcinamy w locie
    # (i tak przetrwa tylko `limit` pierwszych wg sort_key)
    trim_at = max(limit * 2, limit + 2000)

    def trim(bucket):
        if dedup:
            if len(bucket["items"]) > trim_at:
                best = sorted(bucket["items"].values(), key=sort_key)[:limit]
                bucket["items"] = dict((c.norm_key, c) for c in best)
        elif len(bucket["list"]) > trim_at:
            bucket["list"].sort(key=sort_key)
            del bucket["list"][limit:]

    groups = {}  # type: Dict[str, Dict]
    adult_key = "\x00adult"
    for ch in items:
        name = ch.name or ""
        trimmed = apply_name_trim(name, options)
        if is_marker(name) or (trimmed != name and is_marker(trimmed)):
            continue
        adult = ch.is_adult or is_adult(name, ch.group or "")
        if adult:
            ch.is_adult = True
            if not adult_sep:
                continue
        display, base, year = _vod_title(trimmed, ch.year)
        ch.year = year
        ch.quality = detect_quality(trimmed) or detect_quality(name)
        ch.clean_name = display
        ch.norm_key = "%s|%s" % (norm_title(base) or norm_title(display), year or "")
        ch.country = "PL" if (is_pl_category(ch.group or "") or _strip_pl_prefix(name) != name) else ch.country
        gkey = adult_key if adult else (ch.group or "")
        bucket = groups.setdefault(gkey, {"first": ch.order, "items": {}, "list": []})
        if ch.order < bucket["first"]:
            bucket["first"] = ch.order
        if dedup:
            prev = bucket["items"].get(ch.norm_key)
            if prev is None:
                bucket["items"][ch.norm_key] = ch
            else:
                a = (_quality_rank(ch.quality, qpref), -int(ch.added or 0), ch.order)
                b = (_quality_rank(prev.quality, qpref), -int(prev.added or 0), prev.order)
                if a < b:
                    bucket["items"][ch.norm_key] = ch
        else:
            if pref == "keep_all":
                ch.clean_name = _with_suffix(ch.clean_name, ch.quality, True)
            bucket["list"].append(ch)
        trim(bucket)

    order = sorted((g for g in groups if g != adult_key),
                   key=lambda g: (groups[g]["first"], _sort_text(g), g))
    used = set()
    if adult_key in groups:
        used.add("vod_dorosli")
    plans = []
    for g in order + ([adult_key] if adult_key in groups else []):
        bucket = groups[g]
        members = list(bucket["items"].values()) if dedup else bucket["list"]
        if not members:
            continue
        members.sort(key=sort_key)
        members = members[:limit]
        if g == adult_key:
            label = "Dorosli"
            key = "vod_dorosli"
        else:
            label = _clean_group_label(g)
            key = _unique_slug(g or label, used, prefix="vod_")
        for c in members:
            c.category = label
        title = "%s VOD - %s" % (prefix, label) if prefix else "VOD - %s" % label
        plans.append(BouquetPlan(key=key, title=title, kind=KIND_VOD, entries=list(members), service_type=stype))
    LOG.info("VOD: %d bukietow, %d pozycji", len(plans), sum(len(p.entries) for p in plans))
    return plans


def _process_vod_selected(items: Iterable[Channel], options, selection, live_titles) -> List[BouquetPlan]:
    adult_sep = _opt(options, "adult_mode", "skip") == "separate"
    pref = _opt(options, "quality_pref", "hd_first")
    dedup = bool(_opt(options, "vod_dedup", True)) and pref != "keep_all"
    qpref = quality_pref(options)   # "order" = kolejnosc quality_order uzytkownika (nie domyslna)
    sort_mode = _opt(options, "vod_sort", "added")
    limit = max(1, int(_opt(options, "vod_limit", 500)))
    stype = int(_opt(options, "service_type_vod", 5002))
    ids, custom = _selected_ids(selection, "vod")
    ids_set = set(ids or [])
    rank = dict((cid, i) for i, cid in enumerate(ids or []))

    def sort_key(c: Channel):
        name_key = _sort_text(c.clean_name)
        sid = c.stream_id if c.stream_id is not None else -1
        if sort_mode == "alpha":
            return (name_key, -int(c.added or 0), c.order, sid)
        return (-int(c.added or 0), name_key, c.order, sid)

    trim_at = max(limit * 2, limit + 2000)
    groups = {}  # type: Dict[str, Dict]
    for ch in items:
        name = ch.name or ""
        group = ch.group or ""
        if not _in_selection(ch.group_id, group, ids, ids_set, KIND_VOD):
            continue
        trimmed = apply_name_trim(name, options)
        if is_marker(name) or (trimmed != name and is_marker(trimmed)):
            continue
        if ch.is_adult or is_adult(name, group):
            ch.is_adult = True
            if not adult_sep:
                continue
        display, base, year = _vod_title(trimmed, ch.year)
        ch.year = year
        ch.quality = detect_quality(trimmed) or detect_quality(name)
        ch.clean_name = display
        ch.norm_key = "%s|%s" % (norm_title(base) or norm_title(display), year or "")
        ch.country = "PL" if (is_pl_category(group) or _strip_pl_prefix(name) != name) else ch.country
        cid = category_id_of(ch.group_id, group)
        if cid not in ids_set and _s(ch.group_id).strip() in ids_set:
            cid = _s(ch.group_id).strip()
        bucket = groups.setdefault(cid, {"first": ch.order, "group": group, "items": {}, "list": []})
        if ch.order < bucket["first"]:
            bucket["first"] = ch.order
        if dedup:
            prev = bucket["items"].get(ch.norm_key)
            if prev is None:
                bucket["items"][ch.norm_key] = ch
            else:
                a = (_quality_rank(ch.quality, qpref), -int(ch.added or 0), ch.order)
                b = (_quality_rank(prev.quality, qpref), -int(prev.added or 0), prev.order)
                if a < b:
                    bucket["items"][ch.norm_key] = ch
            if len(bucket["items"]) > trim_at:
                best = sorted(bucket["items"].values(), key=sort_key)[:limit]
                bucket["items"] = dict((c.norm_key, c) for c in best)
        else:
            if pref == "keep_all":
                ch.clean_name = _with_suffix(ch.clean_name, ch.quality, True)
            bucket["list"].append(ch)
            if len(bucket["list"]) > trim_at:
                bucket["list"].sort(key=sort_key)
                del bucket["list"][limit:]

    # klucze plikow jak w 1.0 ("vod_" + slug nazwy grupy, w kolejnosci pojawienia sie u dostawcy)
    by_first = sorted(groups, key=lambda g: (groups[g]["first"], _sort_text(groups[g]["group"]), g))
    used = set()  # type: Set[str]
    keys = {}
    for cid in by_first:
        g = groups[cid]["group"]
        keys[cid] = _unique_slug(g or _clean_group_label(g) or cid, used, prefix="vod_")
    order = sorted(groups, key=lambda g: (rank.get(g, 1 << 30), groups[g]["first"], g))
    plans = []
    for cid in order:
        bucket = groups[cid]
        members = list(bucket["items"].values()) if dedup else bucket["list"]
        if not members:
            continue
        members.sort(key=sort_key)
        members = members[:limit]
        title = _kind_title(cid, bucket["group"], custom, options, live_titles, "(filmy)")
        for c in members:
            c.category = title
        plans.append(BouquetPlan(key=keys[cid], title=title, kind=KIND_VOD, entries=list(members),
                                 service_type=stype))
    LOG.info("VOD: %d bukietow, %d pozycji", len(plans), sum(len(p.entries) for p in plans))
    return plans


# ---------------------------------------------------------------------------
# Seriale
# ---------------------------------------------------------------------------


def select_series(series: List[SeriesInfo], options: Options, selection=None) -> List[SeriesInfo]:
    """Seriale do pobrania. selection (1.1): kategorie z selection.series; bez niej - opcje 1.0."""
    adult_sep = _opt(options, "adult_mode", "skip") == "separate"
    if selection is not None:
        sel_ids, _custom = _selected_ids(selection, "series")
        sel_set = set(sel_ids or [])
        only_pl = False
        cats = set()
    else:
        sel_ids, sel_set = None, set()
        only_pl = bool(_opt(options, "series_only_pl", True))
        cats = set(_as_list(_opt(options, "series_categories", [])))
    sort_mode = _opt(options, "series_sort", "alpha")
    max_n = max(1, int(_opt(options, "series_max", 100)))

    best = {}  # type: Dict[str, Tuple[int, SeriesInfo]]
    for idx, s in enumerate(series or []):
        if s is None or is_marker(s.name or ""):
            continue
        group = s.group or ""
        s.is_pl = is_pl_category(group) or _strip_pl_prefix(s.name or "") != (s.name or "")
        s.is_adult = s.is_adult or is_adult(s.name or "", group)
        if s.is_adult and not adult_sep:
            continue
        if selection is not None:
            if not _in_selection(s.group_id, group, sel_ids, sel_set, KIND_SERIES):
                continue
        elif cats:
            if (s.group_id or "") not in cats and group not in cats:
                continue
        elif only_pl and not s.is_pl and not (s.is_adult and adult_sep):
            continue
        display, base, year = _vod_title(apply_name_trim(s.name or "", options), s.year)
        s.clean_name = display
        if year and not s.year:
            s.year = year
        key = "%s|%s" % (norm_title(base) or norm_title(display) or ("_%d" % s.series_id), s.year or "")
        prev = best.get(key)
        if prev is None:
            best[key] = (idx, s)
        else:
            p = prev[1]
            if (-int(s.added or 0), s.series_id) < (-int(p.added or 0), p.series_id):
                best[key] = (min(idx, prev[0]), s)
    chosen = [v for v in best.values()]
    if sort_mode == "added":
        chosen.sort(key=lambda t: (-int(t[1].added or 0), _sort_text(t[1].clean_name), t[1].series_id))
    else:
        chosen.sort(key=lambda t: (_sort_text(t[1].clean_name), t[1].series_id))
    out = [t[1] for t in chosen[:max_n]]
    LOG.info("Seriale: wybrano %d z %d", len(out), len(series or []))
    return out


def _episode_title(ch: Channel, series_name: str, options=None) -> str:
    raw = _collapse(apply_name_trim(ch.name or "", options) if options is not None else (ch.name or ""))
    s = _strip_pl_prefix(raw)
    m = _SXXEYY_RE.search(s)
    if m:
        s = s[m.end():]
    else:
        for cand in (series_name, ch.series_name):
            if cand and _sort_text(s).startswith(_sort_text(cand)):
                s = s[len(cand):]
                break
    s = _collapse(s.strip(" -:|.–"))
    if s and (_sort_text(s) == _sort_text(series_name) or norm_title(s) == norm_title(series_name)):
        return ""
    return s


def _episode_entries(info: SeriesInfo, episodes: List[Channel], category: str,
                     options=None) -> List[Channel]:
    eps = [e for e in episodes if isinstance(e, Channel)]
    eps.sort(key=lambda e: (e.season if e.season is not None else 1, e.episode if e.episode is not None else 0,
                            e.stream_id if e.stream_id is not None else -1, e.name or ""))
    out = []
    series_name = info.clean_name or _collapse(info.name)
    for n, e in enumerate(eps, 1):
        season = e.season if e.season is not None else 1
        epno = e.episode if e.episode is not None else n
        title = _episode_title(e, series_name, options)
        name = "%s S%02dE%02d" % (series_name, season, epno)
        if title:
            name = "%s %s" % (name, title)
        e.clean_name = name
        e.category = category
        e.is_adult = info.is_adult
        if not e.series_name:
            e.series_name = series_name
        if e.series_id is None:
            e.series_id = info.series_id
        out.append(e)
    return out


def _pack(units: List[Tuple[str, List[Channel], List[Tuple[int, str]]]], limit: int, base_key: str,
          base_title: str, stype: int, used: set, warnings: List[str], with_markers: bool) -> List[BouquetPlan]:
    """Pakuje seriale do czesci <= limit (bez markerow); max 5 czesci."""
    parts = []  # type: List[List]
    counts = []  # type: List[int]
    skipped = []

    def new_part():
        parts.append([])
        counts.append(0)

    new_part()
    for label, eps, season_marks in units:
        if not eps:
            continue
        if counts[-1] and counts[-1] + len(eps) > limit:
            if len(parts) >= 5:
                skipped.append(label)
                continue
            new_part()
        remaining = list(eps)
        first_chunk = True
        marks = dict(season_marks)
        idx_global = 0
        while remaining:
            space = limit - counts[-1]
            if space <= 0:
                if len(parts) >= 5:
                    skipped.append(label + " (czesc)")
                    remaining = []
                    break
                new_part()
                space = limit
            chunk = remaining[:space]
            remaining = remaining[space:]
            if with_markers:
                parts[-1].append(Marker(label if first_chunk else "%s (cd.)" % label))
            for e in chunk:
                if idx_global in marks:
                    parts[-1].append(Marker(marks[idx_global]))
                parts[-1].append(e)
                idx_global += 1
            counts[-1] += len(chunk)
            first_chunk = False
    for label in skipped:
        msg = "Pominieto serial \"%s\" w \"%s\": przekroczony limit 5 czesci po %d odcinkow" % (
            label, base_title, limit)
        warnings.append(msg)
        LOG.warning(msg)
    plans = []
    for i, entries in enumerate(parts, 1):
        if not any(isinstance(e, Channel) for e in entries):
            continue
        if i == 1:
            key = _unique_slug(base_key, used, prefix="series_")
            title = base_title
        else:
            key = _unique_slug("%s_%d" % (base_key, i), used, prefix="series_")
            title = "%s (%d)" % (base_title, i)
        plans.append(BouquetPlan(key=key, title=title, kind="series", entries=entries, service_type=stype))
    return plans


def build_series_plans(results: Iterable[tuple], options: Options,
                       warnings: Optional[List[str]] = None, selection=None,
                       live_titles: Optional[Iterable[str]] = None) -> List[BouquetPlan]:
    """Plany seriali. Opcjonalna lista warnings dostaje ostrzezenia po polsku.

    selection (1.1): kolejnosc i wlasne nazwy kategorii z selection.series, nazwa bukietu = nazwa
    kategorii po porzadkowaniu (bez "Seriale - "), " (seriale)" gdy nazwa jest juz bukietem live.
    """
    if warnings is None:
        warnings = []
    if selection is not None:
        return _series_plans_selected(results, options, warnings, selection, live_titles)
    mode = _opt(options, "series_mode", "per_category")
    limit = max(1, int(_opt(options, "series_limit", 1000)))
    prefix = bouquet_prefix(options, "PLMaker")
    stype = int(_opt(options, "service_type_series", 5002))
    adult_sep = _opt(options, "adult_mode", "skip") == "separate"
    head = ("%s Seriale - " % prefix) if prefix else "Seriale - "

    cats = {}  # type: Dict[str, Dict]
    cat_order = []
    series_units = []
    for item in results:
        if not isinstance(item, tuple) or len(item) != 2:
            continue
        info, episodes = item
        if isinstance(episodes, BaseException) or not isinstance(info, SeriesInfo) or not episodes:
            continue
        if info.is_adult and not adult_sep:
            continue
        if not info.clean_name:
            info.clean_name = _vod_title(apply_name_trim(info.name or "", options), info.year)[0]
        label = "Dorosli" if info.is_adult else _clean_group_label(info.group or "")
        eps = _episode_entries(info, list(episodes), label, options)
        if not eps:
            continue
        if mode == "per_series":
            seasons = sorted({e.season if e.season is not None else 1 for e in eps})
            marks = []
            if len(seasons) > 1:
                last = None
                for i, e in enumerate(eps):
                    s = e.season if e.season is not None else 1
                    if s != last:
                        marks.append((i, "Sezon %d" % s))
                        last = s
            series_units.append((info, eps, marks))
        else:
            ckey = "Dorosli\x00" if info.is_adult else (info.group or "")
            if ckey not in cats:
                cats[ckey] = {"label": label, "units": []}
                cat_order.append(ckey)
            cats[ckey]["units"].append((info.clean_name, eps, []))

    used = set()
    plans = []
    if mode == "per_series":
        for info, eps, marks in series_units:
            name = info.clean_name
            base_key = name
            if info.year and str(info.year) not in name:
                base_key = "%s %s" % (name, info.year)
            plans.extend(_pack([(name, eps, marks)], limit, base_key, head + name, stype, used, warnings, False))
    else:
        for ckey in cat_order:
            c = cats[ckey]
            plans.extend(_pack(c["units"], limit, c["label"], head + c["label"], stype, used, warnings, True))
    LOG.info("Seriale: %d bukietow, %d odcinkow", len(plans),
             sum(1 for p in plans for e in p.entries if isinstance(e, Channel)))
    return plans


def _series_plans_selected(results: Iterable[tuple], options, warnings: List[str], selection,
                           live_titles) -> List[BouquetPlan]:
    mode = _opt(options, "series_mode", "per_category")
    limit = max(1, int(_opt(options, "series_limit", 1000)))
    prefix = bouquet_prefix(options, "")
    stype = int(_opt(options, "service_type_series", 5002))
    adult_sep = _opt(options, "adult_mode", "skip") == "separate"
    ids, custom = _selected_ids(selection, "series")
    rank = dict((cid, i) for i, cid in enumerate(ids or []))

    cats = {}  # type: Dict[str, Dict]
    cat_order = []
    series_units = []
    for item in results:
        if not isinstance(item, tuple) or len(item) != 2:
            continue
        info, episodes = item
        if isinstance(episodes, BaseException) or not isinstance(info, SeriesInfo) or not episodes:
            continue
        if info.is_adult and not adult_sep:
            continue
        if not info.clean_name:
            info.clean_name = _vod_title(apply_name_trim(info.name or "", options), info.year)[0]
        group = info.group or ""
        label = _clean_group_label(group)
        eps = _episode_entries(info, list(episodes), label, options)
        if not eps:
            continue
        if mode == "per_series":
            seasons = sorted({e.season if e.season is not None else 1 for e in eps})
            marks = []
            if len(seasons) > 1:
                last = None
                for i, e in enumerate(eps):
                    s = e.season if e.season is not None else 1
                    if s != last:
                        marks.append((i, "Sezon %d" % s))
                        last = s
            series_units.append((info, eps, marks))
        else:
            cid = category_id_of(info.group_id, group)
            if cid not in rank and _s(info.group_id).strip() in rank:
                cid = _s(info.group_id).strip()
            if cid not in cats:
                cats[cid] = {"label": label, "group": group, "units": [], "pos": len(cat_order)}
                cat_order.append(cid)
            cats[cid]["units"].append((info.clean_name, eps, []))

    used = set()  # type: Set[str]
    plans = []
    if mode == "per_series":
        for info, eps, marks in series_units:
            name = info.clean_name
            base_key = name
            if info.year and str(info.year) not in name:
                base_key = "%s %s" % (name, info.year)
            title = _title_suffix_if_live("%s %s" % (prefix, name) if prefix else name, live_titles,
                                          "(seriale)")
            plans.extend(_pack([(name, eps, marks)], limit, base_key, title, stype, used, warnings, False))
    else:
        # klucze plikow jak w 1.0 (nazwa grupy po porzadkowaniu, kolejnosc pojawienia sie)
        keyed = []
        for cid in cat_order:
            c = cats[cid]
            title = _kind_title(cid, c["group"], custom, options, live_titles, "(seriale)")
            keyed.append((cid, _pack(c["units"], limit, c["label"], title, stype, used, warnings, True)))
        keyed.sort(key=lambda t: (rank.get(t[0], 1 << 30), cats[t[0]]["pos"]))
        for _cid, part in keyed:
            plans.extend(part)
    LOG.info("Seriale: %d bukietow, %d odcinkow", len(plans),
             sum(1 for p in plans for e in p.entries if isinstance(e, Channel)))
    return plans
