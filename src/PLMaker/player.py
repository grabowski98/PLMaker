# -*- coding: utf-8 -*-
# PLMaker Player - dane: Xtream VOD/seriale na zadanie, cache, wznawianie, ostatnio ogladane, ulubione,
# referencje uslug odtwarzacza (UX_SPEC par. 16). Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Zasady: zadnych URL-i ani loginow/hasel w logach i w player.json (URL strumienia powstaje dopiero przy
# odtwarzaniu z biezacego zrodla); wszystkie zapytania player_api.php ida przez HttpClient.get_json,
# czyli przez wspolny ogranicznik provider._panel_call.
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import unicodedata
from typing import Callable, Dict, List, Optional

from . import compat, log, provider
from .model import KIND_EPISODE, KIND_VOD, Options

logger = log.get_logger(__name__)

KIND_SERIES = "series"
KIND_LIVE = "live"
KIND_CATCHUP = "catchup"
STORE_PATH = compat.DATA_DIR + "/player.json"
STORE_VERSION = 2              # 2: domyslny filtr jezyka "pl" (wlasciciel 30.11: obce filmy nadal widoczne)
DEFAULT_SERVICE_TYPE = 5002
FALLBACK_SERVICE_TYPE = 4097

RESUME_MIN_S = 30           # krotszych pozycji nie zapamietujemy (i nie pytamy o wznowienie)
RESUME_END_MARGIN_S = 90    # tyle przed koncem uznajemy film/odcinek za obejrzany
RESUME_END_RATIO = 0.95
MAX_RECENT = 50
MAX_CONTINUE = 100
NEXT_EPISODE_COUNTDOWN_S = 10
POSTER_DIR = "/tmp/plmaker_player"
POSTER_MAX_BYTES = 1024 * 1024       # jedna mala okladka na ekranie szczegolow
SEARCH_LIMIT = 300
MAX_SEARCHES = 10
MAX_WATCHED = 3000

_SAFE_ITEM_KEYS = ("kind", "id", "name", "ext", "icon", "year", "rating", "series_id", "series_name",
                   "season", "episode", "category_id", "title_clean", "lang", "cat_lang", "lang_class",
                   "lang_code", "dur", "duration")


# ====================================================================== pomocnicze

def _to_int(value) -> Optional[int]:
    try:
        if value is None or value == "":
            return None
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _to_str(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(_to_str(v) for v in value if _to_str(v))
    return str(value).strip()


def _rating(*values) -> str:
    for v in values:
        s = _to_str(v).replace(",", ".")
        if not s:
            continue
        try:
            f = float(s)
        except ValueError:
            continue
        if f <= 0:
            continue
        return ("%.1f" % f).rstrip("0").rstrip(".")
    return ""


def _five_to_ten(value):
    try:
        return float(_to_str(value).replace(",", ".")) * 2 if _to_str(value) else None
    except ValueError:
        return None


def _year(*values) -> Optional[int]:
    y = provider.extract_year(*[_to_str(v) for v in values])
    if y:
        return y
    for v in values:
        s = _to_str(v)
        if len(s) >= 4 and s[:4].isdigit() and 1900 <= int(s[:4]) <= 2100:
            return int(s[:4])
    return None


def parse_duration(*values) -> int:
    """'01:52:30' / '52:30' / '6720' / 6720 / '112 min' -> sekundy (0 = nieznany)."""
    for v in values:
        if v is None or v == "":
            continue
        if isinstance(v, (int, float)):
            if v > 0:
                return int(v)
            continue
        s = str(v).strip().lower()
        if not s:
            continue
        if ":" in s:
            parts = s.split(":")
            try:
                nums = [int(float(p)) for p in parts]
            except ValueError:
                continue
            total = 0
            for n in nums:
                total = total * 60 + n
            if total > 0:
                return total
            continue
        digits = "".join(c for c in s if c.isdigit() or c == ".")
        if not digits:
            continue
        try:
            n = int(float(digits))
        except ValueError:
            continue
        if n <= 0:
            continue
        if "min" in s:
            return n * 60
        return n
    return 0


def fmt_time(seconds) -> str:
    """mm:ss albo h:mm:ss."""
    try:
        s = max(0, int(seconds))
    except (TypeError, ValueError):
        s = 0
    h, rest = divmod(s, 3600)
    m, sec = divmod(rest, 60)
    if h:
        return "%d:%02d:%02d" % (h, m, sec)
    return "%02d:%02d" % (m, sec)


_FOLD_MAP = str.maketrans({"ł": "l", "Ł": "L"})


def fold(text) -> str:
    """Do wyszukiwania: male litery, bez polskich znakow, pojedyncze spacje."""
    s = unicodedata.normalize("NFKD", str(text or "").translate(_FOLD_MAP))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.lower().split())


# ====================================================================== tytuly i jezyk

# znacznik jezyka -> znormalizowany tag (kolejnosc: dluzsze frazy najpierw)
_LANG_WORDS = (
    ("pl sub", "NAPISY"), ("sub pl", "NAPISY"), ("plsub", "NAPISY"), ("pl napisy", "NAPISY"),
    ("pl lektor", "LEKTOR"), ("pl dubbing", "DUBBING"), ("pl dub", "DUBBING"),
    ("lektor", "LEKTOR"), ("napisy", "NAPISY"), ("dubbing", "DUBBING"), ("dubbed", "DUBBING"),
    ("polski", "PL"), ("pol", "PL"), ("pl", "PL"),
    ("multi", "MULTI"), ("multisub", "MULTI"), ("eng", "EN"), ("en", "EN"), ("english", "EN"), ("sub", "SUB"),
)
_LANG_ALT = "|".join(re.escape(w).replace(r"\ ", r"[\s._-]*") for w, _t in _LANG_WORDS)
# na poczatku/koncu tytulu bez "pol"/"polski" ("Pol Pot", "Polski Rap") - te tylko w nawiasach
_EDGE_ALT = "|".join(re.escape(w).replace(r"\ ", r"[\s._-]*") for w, _t in _LANG_WORDS
                     if w not in ("pol", "polski"))
_LANG_TOKEN_RE = re.compile(r"(?i)^(?:%s)$" % _LANG_ALT)
_SEP = r"[\s|:/\-–—_.,+]*"
_LEAD_RE = re.compile(r"(?i)^%s(?:%s)(?=$|[\s|:/\-–—_.,+\[\(])%s" % (_SEP, _EDGE_ALT, _SEP))
_TRAIL_RE = re.compile(r"(?i)(?:^|(?<=[\s|:/\-–—_.,+\]\)]))(?:%s)%s$" % (_EDGE_ALT, _SEP))
_GROUP_RE = re.compile(r"[\(\[\{]([^\(\)\[\]\{\}]*)[\)\]\}]|\|([^|]*)\|")
_YEAR_ONLY_RE = re.compile(r"^\s*((?:19|20)\d{2})\s*$")
_YEAR_TAIL_RE = re.compile(r"(?:^|[\s\-–|:,])((?:19|20)\d{2})%s$" % _SEP)
_TAG_ORDER = ("PL", "LEKTOR", "DUBBING", "NAPISY", "MULTI", "EN", "SUB")
POLISH_TAGS = ("PL", "LEKTOR", "DUBBING", "NAPISY")
# kolejnosc = kolejnosc przelaczania niebieskim przyciskiem
LANG_FILTERS = (("pl", "Polskie"), ("all", "Wszystkie"), ("foreign", "Obce"))
DEFAULT_LANG_FILTER = "pl"
LANG_FILTER_HELP = {
    "pl": "Polskie: filmy z PL, lektorem, dubbingiem lub napisami oraz bez oznaczenia języka. "
          "Kategorie zagraniczne (np. „NL | …”, „DE: …”) są ukryte.",
    "all": "Wszystkie: polskie i zagraniczne.",
    "foreign": "Obce: tylko filmy i kategorie zagraniczne.",
}


def next_lang_filter(current: str) -> str:
    keys = [k for k, _l in LANG_FILTERS]
    i = keys.index(current) if current in keys else -1
    return keys[(i + 1) % len(keys)]


def lang_filter_label(mode: str) -> str:
    return dict(LANG_FILTERS).get(mode, dict(LANG_FILTERS)[DEFAULT_LANG_FILTER])


def _tag_of(token: str) -> Optional[str]:
    t = " ".join(re.split(r"[\s._-]+", token.strip().lower()))
    for w, tag in _LANG_WORDS:
        if t == w or t.replace(" ", "") == w.replace(" ", ""):
            return tag
    return None


def _group_tags(content: str) -> Optional[List[str]]:
    """Zawartosc nawiasu/pipe'ow: tagi jezyka (gdy sklada sie tylko z nich), None gdy to nie znacznik."""
    parts = [p for p in re.split(r"[\s,/+|:\-–]+", content.strip()) if p]
    if not parts:
        return []
    tags = []
    i = 0
    while i < len(parts):
        two = " ".join(parts[i:i + 2]) if i + 1 < len(parts) else ""
        tag = _tag_of(two) if two else None
        if tag:
            tags.append(tag)
            i += 2
            continue
        tag = _tag_of(parts[i])
        if tag is None:
            return None
        tags.append(tag)
        i += 1
    return tags


# znaczniki jakosci (wlasciciel 30.11: "4K-PL - Resident Evil", "FHD-PL | ...", "PL-4K: ...", "[4K] ...")
_QUALITY_WORDS = {"4k": "4K", "uhd": "4K", "2160p": "4K", "8k": "8K", "fhd": "FHD", "1080p": "FHD",
                  "1080": "FHD", "hd": "HD", "720p": "HD", "sd": "SD", "480p": "SD", "hdr": "HDR"}
QUALITY_ORDER = ("8K", "4K", "FHD", "HD", "SD", "HDR")
_QSEP = r"[\s\[\]\(\)\{\}|:/\-–—_.,+]"
_QTOK_RE = re.compile(r"%s*([A-Za-z0-9]+)" % _QSEP)
_QTAIL_RE = re.compile(r"%s+([A-Za-z0-9]+)%s*$" % (_QSEP, _QSEP))
_QGROUP_RE = re.compile(r"[\(\[\{]([^\(\)\[\]\{\}]*)[\)\]\}]|\|([^|]*)\|")


def _qual_or_lang(tok: str):
    """('q', 'FHD') / ('l', 'PL') / None - tylko pewne znaczniki (bez "pol"/"polski" - "Pol Pot")."""
    low = tok.lower()
    if low in _QUALITY_WORDS:
        return "q", _QUALITY_WORDS[low]
    if low in ("pol", "polski"):
        return None
    tag = _tag_of(tok)
    return ("l", tag) if tag else None


def _strip_quality(text: str):
    """Usuwa grupy znacznikow z jakoscia: nawiasy z sama jakoscia/jezykiem, poczatek i koniec tytulu.
    Zwraca (tekst, [jakosci], [tagi jezyka]). Grupa bez jakosci zostaje dla parse_title."""
    quals, langs = [], []

    def grp(m):
        content = m.group(1) if m.group(1) is not None else m.group(2)
        toks = re.findall(r"[A-Za-z0-9]+", content or "")
        kinds = [_qual_or_lang(t) for t in toks]
        if toks and all(kinds) and any(k[0] == "q" for k in kinds):
            quals.extend(k[1] for k in kinds if k[0] == "q")
            langs.extend(k[1] for k in kinds if k[0] == "l")
            return " "
        return m.group(0)

    text = " ".join(_QGROUP_RE.sub(grp, text).split())
    # poczatek: "4K-PL - ", "PL-4K: ", "4K PL ", "FHD-PL | "
    pos, run = 0, []
    while True:
        m = _QTOK_RE.match(text, pos)
        if not m:
            break
        k = _qual_or_lang(m.group(1))
        if not k:
            break
        run.append(k)
        pos = m.end()
    rest = re.sub(r"^%s+" % _QSEP, "", text[pos:]) if run else text
    # samo "SD"/"HD" + spacja to moze byc tytul ("SD Gundam") - wymagamy separatora albo kilku znacznikow
    sep_after = text[pos:len(text) - len(rest)] if run else ""
    sure = len(run) > 1 or sep_after.strip() or text[:1] in "[(|" or \
        any(k[0] == "q" and k[1] not in ("SD", "HD", "HDR") for k in run)
    if run and sure and any(k[0] == "q" for k in run) and rest.strip():
        quals.extend(k[1] for k in run if k[0] == "q")
        langs.extend(k[1] for k in run if k[0] == "l")
        text = rest
    # koniec: " - 4K PL", " 4K", " [FHD]"
    end, run = text, []
    while True:
        m = _QTAIL_RE.search(end)
        if not m or m.start() <= 0:
            break
        k = _qual_or_lang(m.group(1))
        if not k:
            break
        run.append(k)
        end = end[:m.start()]
    if run and any(k[0] == "q" for k in run) and end.strip():
        quals.extend(k[1] for k in run if k[0] == "q")
        langs.extend(k[1] for k in run if k[0] == "l")
        text = end
    return " ".join(text.split()), quals, langs


def best_quality(quals) -> str:
    """Najwyzsza jakosc z listy ('4K' przed 'FHD'...), '' gdy brak."""
    for q in QUALITY_ORDER:
        if q in (quals or ()):
            return q
    return ""


def parse_title_full(raw) -> tuple:
    """(tytul, tagi jezyka, rok, jakosc): '4K-PL - Resident Evil (2002)' -> ('Resident Evil', ['PL'], 2002, '4K')."""
    text, quals, langs = _strip_quality(" ".join(_to_str(raw).split()))
    clean, tags, year = _parse_title(text or raw)
    for t in langs:
        if t not in tags:
            tags.append(t)
    return clean, [t for t in _TAG_ORDER if t in tags], year, best_quality(quals)


def parse_title(raw) -> tuple:
    """'PL - Matrix (1999) [LEKTOR]' -> ('Matrix', ['PL', 'LEKTOR'], 1999). Znaczniki jakosci (4K, FHD...)
    tez sa usuwane - jakosc zwraca parse_title_full."""
    return parse_title_full(raw)[:3]


_SXEX_LABEL_RE = re.compile(r"(?i)\bS(\d{1,3})\s*[ ._-]?\s*E(\d{1,4})\b")


def episode_title(item) -> str:
    """Tytul odcinka bez nazwy serialu, roku, znacznikow PL i jakosci:
    'PL - Taskmaster (2026) (PL) - S01E01 - Losowaczka Emocji' -> 'Losowaczka Emocji' ('' gdy brak)."""
    title = " ".join(_to_str(item.get("title") or item.get("name")).split())
    m = _SXEX_LABEL_RE.search(title)
    if m:
        title = title[m.end():]
    else:
        series = _to_str(item.get("series_name"))
        for cand in (series, parse_title(series)[0] if series else ""):
            if cand and fold(title).startswith(fold(cand)):
                title = title[len(cand):]
                break
    title = re.sub(r"^[\s|:/\-–—_.,+]+", "", title)
    if not title:
        return ""
    clean = parse_title(title)[0]
    series_clean = parse_title(_to_str(item.get("series_name")))[0] if item.get("series_name") else ""
    if series_clean and fold(clean) == fold(series_clean):
        return ""
    return re.sub(r"^[\s|:/\-–—_.,+]+|[\s|:/\-–—_.,+]+$", "", clean)


def _parse_title(raw) -> tuple:
    text = " ".join(_to_str(raw).split())
    tags = []
    year = None

    def group(m):
        nonlocal year
        content = m.group(1) if m.group(1) is not None else m.group(2)
        ym = _YEAR_ONLY_RE.match(content or "")
        if ym:
            year = year or int(ym.group(1))
            return " "
        t = _group_tags(content or "")
        if t is None:
            return m.group(0)
        tags.extend(t)
        return " "

    prev = None
    while prev != text:
        prev = text
        text = _GROUP_RE.sub(group, text)
        text = " ".join(text.split())
        m = _LEAD_RE.match(text)
        if m and m.end() < len(text):
            tags.append(_tag_of(re.sub(r"^[\s|:/\-–—_.,+]+|[\s|:/\-–—_.,+]+$", "", m.group(0))) or "PL")
            text = text[m.end():]
        m = _TRAIL_RE.search(text)
        if m and m.start() > 0:
            tags.append(_tag_of(re.sub(r"[\s|:/\-–—_.,+]+$", "", m.group(0))) or "PL")
            text = text[:m.start()]
        m = _YEAR_TAIL_RE.search(text)
        if m and m.start(1) > 0:
            year = year or int(m.group(1))
            text = text[:m.start(1)]
        text = re.sub(r"^[\s|:/\-–—_.,+]+|[\s|:/\-–—_.,+]+$", "", text)
    clean = " ".join(text.split()) or " ".join(_to_str(raw).split())
    ordered = [t for t in _TAG_ORDER if t in tags]
    return clean, ordered, year


def lang_tags_of(item) -> List[str]:
    """Tagi jezyka pozycji: z tytulu i z nazwy kategorii dostawcy."""
    tags = list(item.get("lang") or [])
    for t in item.get("cat_lang") or []:
        if t not in tags:
            tags.append(t)
    return [t for t in _TAG_ORDER if t in tags]


def is_polish(item) -> bool:
    return any(t in POLISH_TAGS for t in lang_tags_of(item))


def lang_label(item) -> str:
    """Krotki znacznik w wierszu listy: 'PL lektor', 'PL dubbing', 'PL napisy', 'PL', 'MULTI', 'EN'."""
    tags = lang_tags_of(item)
    if "LEKTOR" in tags:
        return "PL lektor"
    if "DUBBING" in tags:
        return "PL dubbing"
    if "NAPISY" in tags:
        return "PL napisy"
    if "PL" in tags:
        return "PL"
    if "MULTI" in tags:
        return "MULTI"
    if "EN" in tags:
        return "EN"
    if lang_class(item) == "foreign":
        return item.get("lang_code") or "obcy"
    return ""


def lang_filter_match(item, mode: str) -> bool:
    """pl: polskie i bez oznaczenia (ukryte tylko wyraznie zagraniczne); foreign: tylko zagraniczne."""
    cls = lang_class(item)
    if mode == "pl":
        return cls != "foreign"
    if mode == "foreign":
        return cls == "foreign"
    return True


def category_lang(name: str) -> List[str]:
    """Tagi jezyka z nazwy kategorii dostawcy ('PL| FILMY LEKTOR' -> ['PL', 'LEKTOR'])."""
    words = [w for w in re.split(r"[^\w]+", _to_str(name)) if w]
    tags = set()
    for w in words:
        t = _tag_of(w)
        if t:
            tags.add(t)
    return [t for t in _TAG_ORDER if t in tags]


# ---------------------------------------------------------------- kraj: polskie / zagraniczne / nieznane
# Polskie znaczniki (slowa po fold()): w nazwie kategorii albo tytule
_PL_WORDS = frozenset(("pl", "pol", "polski", "polskie", "polska", "polskich", "polsk", "lektor", "dubbing",
                       "napisy", "plsub", "plnapisy", "pllektor", "pldub", "pldubbing", "lektorpl"))
# Kody krajow/jezykow (na poczatku nazwy, osobny segment albo w nawiasie)
FOREIGN_CODES = frozenset((
    "nl", "de", "en", "uk", "us", "usa", "gb", "eng", "fr", "it", "es", "tr", "ar", "ru", "ua", "pt", "br",
    "gr", "ro", "hu", "cz", "sk", "se", "sw", "no", "dk", "fi", "al", "yu", "exyu", "hr", "rs", "ba", "si",
    "bg", "mk", "in", "pk", "ir", "ku", "kr", "af", "so", "cn", "jp", "lt", "lv", "ee", "be", "ch", "at", "ie",
    "il", "mx", "la", "lat", "arb", "ger", "fra", "ita", "esp", "spa", "tur", "rus", "por", "nld", "deu",
    "nor", "swe", "dan", "fin", "hun", "rom", "cze", "gre", "heb", "hin", "ind", "chn", "jpn", "kor", "ca",
    "au", "nz", "za", "eg", "ma", "dz", "tn", "sa", "ae", "qa", "kw", "iq", "sy", "lb", "jo", "am", "az",
    "ge", "kz", "by", "md", "vn", "th", "ph", "id", "my", "bd", "lk", "np", "ng", "ke", "et", "cy", "mt",
    "is", "lu", "me", "xk", "tv5"))
# Nazwy krajow/jezykow - wystarczy wystapienie w nazwie kategorii
FOREIGN_NAMES = frozenset((
    "netherlands", "netherland", "nederland", "nederlands", "dutch", "holland", "germany", "german", "deutsch",
    "deutschland", "english", "england", "britain", "british", "america", "american", "france", "french",
    "francais", "italia", "italy", "italian", "italiano", "spain", "spanish", "espana", "espanol", "latino",
    "turkey", "turkish", "turkiye", "turk", "arabic", "arab", "arabia", "russia", "russian", "ukraine",
    "ukrainian", "portugal", "portuguese", "brasil", "brazil", "greece", "greek", "romania", "romanian",
    "hungary", "hungarian", "czech", "slovakia", "sweden", "swedish", "norway", "norwegian", "denmark",
    "danish", "finland", "finnish", "albania", "albanian", "balkan", "yugoslavia", "croatia", "serbia",
    "bosnia", "bulgaria", "india", "indian", "hindi", "pakistan", "persian", "iran", "kurdish", "korea",
    "korean", "china", "chinese", "japan", "japanese", "anime", "africa", "african", "somali", "afghan",
    "lithuania", "latvia", "estonia", "belgium", "swiss", "austria", "ireland", "israel", "mexico",
    "canada", "australia", "vlaams", "flemish", "bollywood"))
_FOREIGN_LEAD_RE = re.compile(r"(?i)^\s*[\[\(|]?\s*([a-z]{2,4}(?:-[a-z]{2})?)(\s*[\]\)|:\-–—/]+|\s+)")
_BRACKET_CODE_RE = re.compile(r"[\[\(|]\s*([A-Za-z]{2,4}(?:-[A-Za-z]{2})?)\s*[\]\)|]")
_ADULT_RE = re.compile(r"(?i)(xxx|adult|18\+|dla doros)")


def _code(token: str) -> str:
    return re.sub(r"[\s\-]", "", fold(token))


def _words(text: str) -> List[str]:
    return [w for w in re.split(r"[^a-z0-9+]+", fold(text)) if w]


def country_of(name, title: bool = False) -> tuple:
    """('pl'|'foreign'|'', kod). Nazwa kategorii dostawcy albo tytul. Polskie znaczniki maja pierwszenstwo;
    zagraniczne: kod kraju na poczatku ('NL | ...', 'DE: ...', '[EN] ...'), kod jako osobny segment albo w
    nawiasie ('FILMY | NL', '(DE)'), a w kategoriach takze nazwa kraju/jezyka ('DUTCH MOVIES')."""
    text = _to_str(name)
    if not text:
        return "", ""
    words = _words(text)
    # w tytulach polskie znaczniki rozpoznaje parse_title ('Pol Pot' to nie znacznik) - tu tylko kategorie
    if not title and any(w in _PL_WORDS for w in words):
        return "pl", "PL"
    m = _FOREIGN_LEAD_RE.match(text)
    if m:
        code = _code(m.group(1))
        rest = text[m.end():].strip()
        # w tytule wymagany separator ('NL - Film', 'DE: Film'); 'IT (2017)' to tytul, nie kod kraju
        if code in FOREIGN_CODES and rest and (m.group(2).strip() or not title):
            return "foreign", code.upper()
    for seg in re.split(r"[|:]", text):
        s = seg.strip()
        if s and len(s) <= 5 and _code(s) in FOREIGN_CODES:
            return "foreign", _code(s).upper()
    for bm in _BRACKET_CODE_RE.finditer(text):
        c = _code(bm.group(1))
        if c in FOREIGN_CODES:
            return "foreign", c.upper()
    if not title:
        for w in words:
            if w in FOREIGN_NAMES:
                return "foreign", ""
    return "", ""


def category_country(name) -> str:
    """'pl' / 'foreign' / '' dla nazwy kategorii dostawcy."""
    return country_of(name)[0]


def category_title(name) -> str:
    """Nazwa kategorii do naglowka: bez krajowego przedrostka ('PL| FILMY LEKTOR' -> 'FILMY LEKTOR')."""
    text = " ".join(_to_str(name).split())
    m = re.match(r"(?i)^\s*[\[\(|]?\s*([a-z]{2,4}(?:-[a-z]{2})?)\s*[\]\)|:\-–—]+\s*", text)
    if m and (_code(m.group(1)) in FOREIGN_CODES or _code(m.group(1)) in _PL_WORDS) and text[m.end():].strip():
        return text[m.end():].strip()
    return text


def lang_class(item) -> str:
    """'pl' / 'foreign' / '' (nieznany). Kolejnosc: polski znacznik w tytule, zagraniczny znacznik w tytule,
    potem kategoria dostawcy."""
    if "lang_class" in item:
        return item.get("lang_class") or ""
    tags = item.get("lang") or []
    if any(t in POLISH_TAGS for t in tags):
        return "pl"
    if item.get("title_country") == "foreign" or "EN" in tags:
        return "foreign"
    if item.get("cat_country"):
        return item["cat_country"]
    if any(t in POLISH_TAGS for t in item.get("cat_lang") or []):
        return "pl"
    return ""


def order_categories(cats: List[dict], mode: str = "all") -> List[dict]:
    """Kategorie dla filtra jezyka: polskie najpierw, potem bez oznaczenia, potem zagraniczne; dla doroslych
    na koncu. 'pl' ukrywa wyraznie zagraniczne, 'foreign' pokazuje zagraniczne i bez oznaczenia."""
    out = []
    for i, c in enumerate(cats):
        c = dict(c)
        country = c.get("country")
        if country is None:
            country = category_country(c.get("name", ""))
            c["country"] = country
        if mode == "pl" and country == "foreign":
            continue
        if mode == "foreign" and country == "pl":
            continue
        rank = {"pl": 0, "": 1, "foreign": 2}.get(country, 1)
        if _ADULT_RE.search(c.get("name", "")):
            rank = 3
        out.append((rank, i, c))
    out.sort(key=lambda x: (x[0], x[1]))
    return [c for _r, _i, c in out]


def clean_query(query: str) -> str:
    """Zapytanie bez znacznikow jezyka ('pl matrix lektor' -> 'matrix'), male litery, bez polskich znakow."""
    q = fold(query)
    words = [w for w in re.split(r"[^a-z0-9]+", q) if w]
    kept = [w for w in words if _tag_of(w) is None and w not in _PL_WORDS]
    return " ".join(kept or words)


def match_quality(item, query: str) -> Optional[int]:
    """0 = caly tytul, 1 = poczatek, 2 = fragment, 3 = wszystkie slowa (takze poczatki slow); None = brak."""
    q = clean_query(query)
    if not q:
        return None
    title = fold(item.get("title_clean") or parse_title(item.get("name"))[0])
    if title == q:
        return 0
    if title.startswith(q):
        return 1
    if q in title:
        return 2
    if all(w in title for w in q.split()):
        return 3
    return None


def title_matches(item, query: str) -> bool:
    """Wyszukiwanie po oczyszczonym tytule: bez znacznikow PL, wielkosci liter i polskich znakow; caly tekst
    jako fragment albo wszystkie slowa (takze ich fragmenty)."""
    return match_quality(item, query) is not None


def search_rank(item, query: str) -> tuple:
    """Klucz sortowania wynikow: jakosc dopasowania, polska wersja najpierw, nowsze wyzej, tytul."""
    lang = {"pl": 0, "": 1, "foreign": 2}.get(lang_class(item), 1)
    q = match_quality(item, query)
    return (q if q is not None else 9, lang, -(int(item.get("year") or 0)),
            fold(item.get("title_clean") or item.get("name")))


SORT_MODES = (("new", "Najnowsze"), ("az", "A–Z"), ("rating", "Ocena"))
DEFAULT_SORT = "new"


def next_sort(current: str) -> str:
    keys = [k for k, _l in SORT_MODES]
    i = keys.index(current) if current in keys else -1
    return keys[(i + 1) % len(keys)]


def sort_label(mode: str) -> str:
    return dict(SORT_MODES).get(mode, dict(SORT_MODES)[DEFAULT_SORT])


def _rating_f(item) -> float:
    try:
        return float(str(item.get("rating") or 0).replace(",", "."))
    except ValueError:
        return 0.0


def sort_items(items: List[dict], mode: str = DEFAULT_SORT) -> List[dict]:
    """Najnowsze (data dodania, potem rok) / A–Z / Ocena (bez oceny na koncu)."""
    if mode == "az":
        return sorted(items, key=lambda i: fold(i.get("title_clean") or i.get("name")))
    if mode == "rating":
        return sorted(items, key=lambda i: (-_rating_f(i), fold(i.get("title_clean") or i.get("name"))))
    return sorted(items, key=lambda i: (-(int(i.get("added") or 0)), -(int(i.get("year") or 0)),
                                        fold(i.get("title_clean") or i.get("name"))))


def _safe_icon(url: str) -> str:
    """Adres okladki bez sekretow (okladki z serwera panelu z loginem w URL odrzucamy)."""
    url = _to_str(url)
    if not url or not url.lower().startswith(("http://", "https://")):
        return ""
    if log.mask(url) != url:
        return ""
    return url


def item_key(item) -> str:
    """Klucz pozycji w player.json: 'vod:123', 'episode:456', 'series:7'."""
    return "%s:%s" % (item.get("kind", ""), item.get("id", ""))


def safe_item(item) -> dict:
    """Kopia pozycji z polami dozwolonymi w player.json (bez URL-i strumieni, bez sekretow)."""
    out = {}
    for k in _SAFE_ITEM_KEYS:
        v = item.get(k)
        if v is None or v == "":
            continue
        out[k] = v
    if "icon" in out:
        out["icon"] = _safe_icon(out["icon"])
        if not out["icon"]:
            del out["icon"]
    return out


def episode_label(item, sep: str = " · ") -> str:
    """'S01E01 · Losowaczka Emocji' - bez nazwy serialu, roku i znacznikow PL (dane tylko z listy)."""
    s, e = item.get("season"), item.get("episode")
    prefix = ""
    if s is not None and e is not None and (_to_int(s) or _to_int(e)):
        prefix = "S%02dE%02d" % (_to_int(s) or 0, _to_int(e) or 0)
    raw = _to_str(item.get("title") or item.get("name"))
    if not prefix:
        m = _SXEX_LABEL_RE.search(raw)
        if m:
            prefix = "S%02dE%02d" % (int(m.group(1)), int(m.group(2)))
    title = episode_title(item)
    if prefix and title:
        return "%s%s%s" % (prefix, sep, title)
    return prefix or title or parse_title(raw)[0]


# ====================================================================== zrodlo

def _source_info(source):
    """SourceInfo albo SourceConfig (z .link) -> SourceInfo albo None."""
    if source is None:
        return None
    if hasattr(source, "kind"):
        return source
    link = getattr(source, "link", "") or ""
    if not link.strip():
        return None
    try:
        return provider.detect_source(link, getattr(source, "username", ""), getattr(source, "password", ""))
    except Exception as e:  # noqa: BLE001 - zly link = Player niedostepny
        logger.debug("Player: zrodlo nierozpoznane: %s", log.mask(str(e)))
        return None


def is_available(source) -> bool:
    """True, gdy zrodlo to panel Xtream z loginem i haslem (SourceInfo albo SourceConfig)."""
    si = _source_info(source)
    if si is None:
        return False
    xtream = getattr(si, "kind", "") == "xtream" or bool(getattr(si, "hidden_xtream", False))
    return bool(xtream and getattr(si, "base_url", "") and getattr(si, "username", "")
                and getattr(si, "password", ""))


def load_source():
    """Biezace zrodlo z ustawien jako SourceInfo (None, gdy brak lub to nie Xtream)."""
    try:
        from . import settings
        src = settings.load_source()
    except Exception as e:  # noqa: BLE001
        logger.warning("Player: nie mozna wczytac zrodla: %s", log.mask(str(e)))
        return None
    for s in (getattr(src, "username", ""), getattr(src, "password", "")):
        if s and len(s) >= 2:
            log.register_secret(s)
    si = _source_info(src)
    return si if is_available(si) else None


def load_options() -> Options:
    try:
        from . import settings
        return settings.get_options()
    except Exception:  # noqa: BLE001
        return Options.defaults()


# ====================================================================== referencje uslug

# 4K (diagnoza 01.12.2026): PLMaker nie ustawia zadnych parametrow bufora odtwarzacza - ani exteplayer3 (5002),
# ani gstreamer (4097/5001); referencja uslugi to tylko typ + adres + nazwa. Bufor exteplayer3 jest wewnetrzny
# (ServiceApp na OpenATV 7.5 nie wystawia dla niego opcji rozmiaru); opcje bufora ServiceApp dotycza tylko
# gstplayer (5001) i sa ustawieniami globalnymi wtyczki ServiceApp (config.plugins.serviceapp), nie
# referencji - dlatego Player nie ma wlasnej opcji "Bufor odtwarzania".
def service_type_for(kind: str, options=None) -> int:
    """Typ uslugi z ustawien (service_type_vod / service_type_series), domyslnie 5002. Gdy wybrany
    odtwarzacz nie jest zainstalowany - 4097 (gstreamer jest zawsze)."""
    key = "service_type_series" if kind in (KIND_EPISODE, KIND_SERIES) else "service_type_vod"
    try:
        st = int(getattr(options, key, DEFAULT_SERVICE_TYPE) if options is not None else DEFAULT_SERVICE_TYPE)
    except (TypeError, ValueError):
        st = DEFAULT_SERVICE_TYPE
    if st == 1:
        st = DEFAULT_SERVICE_TYPE      # 1 = DVB, nie nadaje sie do VOD
    try:
        avail = [int(t[0]) for t in compat.available_service_types()]
    except Exception:  # noqa: BLE001
        avail = []
    if avail and st not in avail:
        st = FALLBACK_SERVICE_TYPE
    return st


def stream_url(source, item) -> str:
    """URL strumienia (zawiera login i haslo - NIGDY do logow ani plikow)."""
    kind = KIND_EPISODE if item.get("kind") == KIND_EPISODE else KIND_VOD
    return provider.make_url(source, kind, int(item["id"]), item.get("ext") or "mp4")


def _ref_name(name: str) -> str:
    return " ".join(_to_str(name).replace(":", " -").replace("\n", " ").split()) or "PLMaker Player"


def service_ref_string(source, item, options=None) -> str:
    """'5002:0:1:0:0:0:0:0:0:0:http%3a//host/movie/U/P/1.mkv:Nazwa' (ciag z sekretami - nie logowac)."""
    if item.get("kind") == KIND_CATCHUP:
        stype = service_type_for(KIND_VOD, options)
        url = catchup_url(source, item, item.get("url_style") or "path").replace(":", "%3a")
        return "%d:0:1:0:0:0:0:0:0:0:%s:%s" % (stype, url, _ref_name(catchup_label(item)))
    stype = service_type_for(item.get("kind", KIND_VOD), options)
    url = stream_url(source, item).replace(":", "%3a")
    name = item.get("name") or ""
    if item.get("kind") == KIND_EPISODE:
        name = episode_label(item, " ")
    return "%d:0:1:0:0:0:0:0:0:0:%s:%s" % (stype, url, _ref_name(name))


# ====================================================================== magazyn player.json

class PlayerStore(object):
    """Pozycje wznawiania, ostatnio ogladane i ulubione w /etc/enigma2/plmaker/player.json (0600)."""

    def __init__(self, path: Optional[str] = None):
        self.path = path or compat.path(STORE_PATH)
        self._lock = threading.RLock()
        self.data = {"version": STORE_VERSION, "resume": {}, "recent": [], "favourites": [],
                     "lang_filter": DEFAULT_LANG_FILTER, "sort": DEFAULT_SORT, "searches": [], "watched": []}
        self.load()

    def load(self) -> None:
        raw = compat.read_text(self.path, "")
        data = None
        if raw.strip():
            try:
                data = json.loads(raw)
            except ValueError:
                logger.warning("Player: uszkodzony player.json - zaczynam od pustego")
        if not isinstance(data, dict):
            data = {}
        resume = data.get("resume") if isinstance(data.get("resume"), dict) else {}
        recent = [x for x in data.get("recent", []) if isinstance(x, dict)] \
            if isinstance(data.get("recent"), list) else []
        favs = [x for x in data.get("favourites", []) if isinstance(x, dict)] \
            if isinstance(data.get("favourites"), list) else []
        lf = data.get("lang_filter") if data.get("lang_filter") in dict(LANG_FILTERS) else DEFAULT_LANG_FILTER
        if (_to_int(data.get("version")) or 1) < 2:
            lf = DEFAULT_LANG_FILTER           # 2.0: stare "Wszystkie" z wersji 1 -> "Polskie"
        searches = [_to_str(s) for s in data.get("searches", []) if _to_str(s)] \
            if isinstance(data.get("searches"), list) else []
        watched = [_to_str(s) for s in data.get("watched", []) if _to_str(s)] \
            if isinstance(data.get("watched"), list) else []
        with self._lock:
            self.data = {"version": STORE_VERSION,
                         "resume": dict((k, v) for k, v in resume.items() if isinstance(v, dict)),
                         "recent": recent, "favourites": favs, "lang_filter": lf,
                         "sort": data.get("sort") if data.get("sort") in dict(SORT_MODES) else DEFAULT_SORT,
                         "searches": searches[:MAX_SEARCHES], "watched": watched[-MAX_WATCHED:],
                         "expiry_warned": _to_str(data.get("expiry_warned")),
                         "missing": [_to_str(s) for s in data.get("missing", []) if _to_str(s)]
                         if isinstance(data.get("missing"), list) else []}

    def save(self) -> bool:
        with self._lock:
            text = json.dumps(self.data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
        try:
            compat.ensure_dir(compat.path(compat.DATA_DIR))
            compat.atomic_write_text(self.path, text, 0o600)
            return True
        except OSError as e:
            logger.warning("Player: zapis player.json nieudany: %s", log.mask(str(e)))
            return False

    # ------------------------------------------------------------ pozycje usuniete u dostawcy
    def is_missing(self, item) -> bool:
        with self._lock:
            return item_key(item) in self.data.get("missing", [])

    def prune_missing(self, catalog: dict) -> int:
        """catalog: {"vod": [rekordy panelu], "series": [...]} - tylko pelne, niepuste listy. Z Kontynuuj i
        Ostatnio znikaja pozycje, ktorych nie ma (albo pod tym numerem jest inny tytul, np. nowy dostawca);
        Ulubione zostaja, tylko oznaczone jako niedostepne. Zwraca liczbe usunietych z historii."""
        def norm(text):
            # same litery i cyfry: nazwa w historii bywa z uslugi Enigmy (":" -> " -"), inne odstepy/znaczniki
            text = _to_str(text)
            forms = (fold(text), fold(parse_title(text)[0])) if text else ()
            return set(x for x in ("".join(c for c in f if c.isalnum()) for f in forms) if x)

        known = {}
        for tag, id_key in (("vod", "stream_id"), ("series", "series_id")):
            recs = catalog.get(tag)
            if recs:
                known[tag] = dict((_to_str(r.get(id_key)), norm(r.get("name"))) for r in recs if isinstance(r, dict))

        def gone(rec):
            kind = rec.get("kind")
            if kind == KIND_EPISODE:
                sid = _to_str(rec.get("series_id"))
                return "series" in known and bool(sid) and sid not in known["series"]
            tag = "vod" if kind == KIND_VOD else "series" if kind == KIND_SERIES else ""
            if tag not in known:
                return False
            name = known[tag].get(_to_str(rec.get("id")))
            if name is None:
                return True
            mine = set()
            for k in ("name", "title_clean"):
                mine |= norm(rec.get(k))
            return bool(name and mine) and not (name & mine)

        with self._lock:
            dead = [k for k, v in self.data["resume"].items() if gone(v)]
            for key in dead:
                del self.data["resume"][key]
            recent = [r for r in self.data["recent"] if not gone(r)]
            removed = len(dead) + len(self.data["recent"]) - len(recent)
            self.data["recent"] = recent
            checked = set(r.get("kind") for r in self.data["favourites"]
                          if {KIND_VOD: "vod", KIND_SERIES: "series"}.get(r.get("kind")) in known)
            old = [k for k in self.data.get("missing", []) if k.split(":", 1)[0] not in checked]
            self.data["missing"] = old + [item_key(r) for r in self.data["favourites"]
                                          if r.get("kind") in checked and gone(r)]
        return removed

    def clear_list(self, which: str) -> None:
        with self._lock:
            if which == "continue":
                self.data["resume"] = {}
            elif which == "recent":
                self.data["recent"] = []
            elif which == "favourites":
                self.data["favourites"] = []
                self.data["missing"] = []

    # ------------------------------------------------------------ filtr jezyka
    @property
    def lang_filter(self) -> str:
        with self._lock:
            return self.data.get("lang_filter", DEFAULT_LANG_FILTER)

    def set_lang_filter(self, value: str) -> None:
        with self._lock:
            self.data["lang_filter"] = value if value in dict(LANG_FILTERS) else DEFAULT_LANG_FILTER

    def cycle_lang_filter(self) -> str:
        """Niebieski: Polskie -> Wszystkie -> Obce -> Polskie. Zwraca nowy tryb (bez zapisu)."""
        nxt = next_lang_filter(self.lang_filter)
        self.set_lang_filter(nxt)
        return nxt

    # ------------------------------------------------------------ sortowanie
    @property
    def sort(self) -> str:
        with self._lock:
            return self.data.get("sort", DEFAULT_SORT)

    def cycle_sort(self) -> str:
        with self._lock:
            self.data["sort"] = next_sort(self.data.get("sort", DEFAULT_SORT))
            return self.data["sort"]

    # ------------------------------------------------------------ ostatnie wyszukiwania
    def add_search(self, query) -> None:
        q = " ".join(_to_str(query).split())[:60]
        if not q:
            return
        with self._lock:
            lst = [s for s in self.data["searches"] if fold(s) != fold(q)]
            lst.insert(0, q)
            self.data["searches"] = lst[:MAX_SEARCHES]

    def recent_searches(self) -> List[str]:
        with self._lock:
            return list(self.data["searches"])

    def clear_searches(self) -> None:
        with self._lock:
            self.data["searches"] = []

    # ------------------------------------------------------------ obejrzane (znaczniki odcinkow)
    def mark_watched(self, item) -> None:
        key = item_key(item)
        with self._lock:
            lst = [k for k in self.data["watched"] if k != key]
            lst.append(key)
            self.data["watched"] = lst[-MAX_WATCHED:]

    def is_watched(self, item) -> bool:
        key = item_key(item)
        with self._lock:
            return key in self.data["watched"]

    # ------------------------------------------------------------ wznawianie
    def get_resume(self, item) -> int:
        with self._lock:
            rec = self.data["resume"].get(item_key(item))
        if not rec:
            return 0
        return max(0, _to_int(rec.get("pos")) or 0)

    def set_resume(self, item, pos, duration=0) -> int:
        """Zapamietuje pozycje (s). Poczatek (< 30 s) i koniec (obejrzane) usuwaja wpis. Zwraca
        zapamietana pozycje albo 0."""
        pos = max(0, _to_int(pos) or 0)
        dur = max(0, _to_int(duration) or 0)
        finished = dur > 0 and (pos >= dur - RESUME_END_MARGIN_S or pos >= dur * RESUME_END_RATIO)
        key = item_key(item)
        if finished:
            self.mark_watched(item)
        with self._lock:
            if pos < RESUME_MIN_S or finished:
                self.data["resume"].pop(key, None)
                return 0
            rec = safe_item(item)
            rec.update({"pos": pos, "dur": dur, "t": int(time.time())})
            self.data["resume"][key] = rec
            self._trim_resume()
        return pos

    def clear_resume(self, item) -> None:
        with self._lock:
            self.data["resume"].pop(item_key(item), None)

    def _trim_resume(self) -> None:
        res = self.data["resume"]
        if len(res) <= MAX_CONTINUE:
            return
        for key, _rec in sorted(res.items(), key=lambda kv: kv[1].get("t", 0))[: len(res) - MAX_CONTINUE]:
            res.pop(key, None)

    def continue_items(self) -> List[dict]:
        with self._lock:
            recs = [dict(v) for v in self.data["resume"].values()]
        recs.sort(key=lambda r: r.get("t", 0), reverse=True)
        return recs

    # ------------------------------------------------------------ ostatnio ogladane
    def add_recent(self, item) -> None:
        rec = safe_item(item)
        rec["t"] = int(time.time())
        key = item_key(rec)
        with self._lock:
            lst = [r for r in self.data["recent"] if item_key(r) != key]
            lst.insert(0, rec)
            self.data["recent"] = lst[:MAX_RECENT]

    def recent_items(self) -> List[dict]:
        with self._lock:
            return [dict(r) for r in self.data["recent"]]

    def remove_recent(self, item) -> None:
        key = item_key(item)
        with self._lock:
            self.data["recent"] = [r for r in self.data["recent"] if item_key(r) != key]

    # ------------------------------------------------------------ ulubione
    def is_favourite(self, item) -> bool:
        key = item_key(item)
        with self._lock:
            return any(item_key(r) == key for r in self.data["favourites"])

    def toggle_favourite(self, item) -> bool:
        """Dodaje albo usuwa z ulubionych. Zwraca True, gdy pozycja jest teraz w ulubionych."""
        key = item_key(item)
        with self._lock:
            favs = self.data["favourites"]
            if any(item_key(r) == key for r in favs):
                self.data["favourites"] = [r for r in favs if item_key(r) != key]
                return False
            rec = safe_item(item)
            rec["t"] = int(time.time())
            favs.insert(0, rec)
            return True

    def favourites(self) -> List[dict]:
        with self._lock:
            return [dict(r) for r in self.data["favourites"]]


_store = None
_store_lock = threading.Lock()


def get_store() -> PlayerStore:
    global _store
    with _store_lock:
        if _store is None or _store.path != compat.path(STORE_PATH):
            _store = PlayerStore()
        return _store


def reset_store() -> None:
    """Testy: nastepne get_store() wczyta plik ponownie."""
    global _store
    with _store_lock:
        _store = None


# ====================================================================== normalizacja odpowiedzi panelu

def _as_list(data) -> list:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        vals = list(data.values())
        if vals and all(isinstance(v, dict) for v in vals) and "user_info" not in data:
            return vals
    return []


def norm_categories(data) -> List[dict]:
    out = []
    for item in _as_list(data):
        if not isinstance(item, dict):
            continue
        cid = _to_str(item.get("category_id"))
        if not cid:
            continue
        out.append({"id": cid, "name": _to_str(item.get("category_name")) or ("Kategoria %s" % cid)})
    return out


def _with_title(rec: dict, cat_names=None) -> dict:
    """Dodaje title_clean, lang (z tytulu), cat_lang (z nazwy kategorii dostawcy) i rok z tytulu."""
    clean, tags, year, quality = parse_title_full(rec.get("name"))
    if quality:
        rec["quality"] = quality
    tc, tcode = ("", "") if any(t in POLISH_TAGS for t in tags) else country_of(rec.get("name"), title=True)
    if tc == "foreign":
        stripped = re.sub(r"(?i)^\s*[\[\(|]?\s*%s\s*[\]\)|:\-–—/]+\s*" % re.escape(tcode), "", clean)
        clean = stripped.strip() or clean
        rec["title_country"] = "foreign"
    rec["title_clean"] = clean
    rec["lang"] = tags
    if not rec.get("year") and year:
        rec["year"] = year
    code = tcode
    if cat_names:
        cname = cat_names.get(rec.get("category_id"), "")
        rec["cat_lang"] = category_lang(cname)
        cc, ccode = country_of(cname)
        rec["cat_country"] = cc
        code = code or (ccode if cc == "foreign" else "")
    rec.pop("lang_class", None)
    rec["lang_class"] = lang_class(rec)          # liczone raz przy normalizacji (szybkie filtrowanie)
    if rec["lang_class"] == "foreign" and code:
        rec["lang_code"] = code
    return rec


def norm_vod_streams(data, category_id: str = "", cat_names=None) -> List[dict]:
    out = []
    for item in _as_list(data):
        if not isinstance(item, dict):
            continue
        sid = _to_int(item.get("stream_id"))
        name = _to_str(item.get("name")) or _to_str(item.get("title"))
        if sid is None or not name:
            continue
        out.append({
            "kind": KIND_VOD, "id": sid, "name": name,
            "ext": (_to_str(item.get("container_extension")).lstrip(".").lower() or "mp4"),
            "icon": _safe_icon(item.get("stream_icon")),
            "year": _year(item.get("year"), item.get("releasedate"), name),
            "rating": _rating(item.get("rating"), _five_to_ten(item.get("rating_5based"))),
            "added": _to_int(item.get("added")) or 0,
            "category_id": _to_str(item.get("category_id")) or str(category_id or ""),
        })
        _with_title(out[-1], cat_names)
    return out


def norm_series_list(data, category_id: str = "", cat_names=None) -> List[dict]:
    out = []
    for item in _as_list(data):
        if not isinstance(item, dict):
            continue
        sid = _to_int(item.get("series_id"))
        name = _to_str(item.get("name")) or _to_str(item.get("title"))
        if sid is None or not name:
            continue
        out.append({
            "kind": KIND_SERIES, "id": sid, "name": name,
            "icon": _safe_icon(item.get("cover")),
            "year": _year(item.get("year"), item.get("releaseDate"), item.get("releasedate"), name),
            "rating": _rating(item.get("rating")),
            "plot": _to_str(item.get("plot")),
            "genre": _to_str(item.get("genre")),
            "added": _to_int(item.get("last_modified")) or _to_int(item.get("added")) or 0,
            "category_id": _to_str(item.get("category_id")) or str(category_id or ""),
        })
        _with_title(out[-1], cat_names)
    return out


def norm_vod_info(data, stream_id=None) -> dict:
    """get_vod_info -> {plot, duration, genre, cast, director, rating, year, icon, name, ext}."""
    if not isinstance(data, dict):
        return {}
    info = data.get("info") if isinstance(data.get("info"), dict) else {}
    md = data.get("movie_data") if isinstance(data.get("movie_data"), dict) else {}
    out = {
        "plot": _to_str(info.get("plot")) or _to_str(info.get("description")),
        "duration": parse_duration(info.get("duration_secs"), info.get("duration"), info.get("episode_run_time")),
        "genre": _to_str(info.get("genre")),
        "cast": _to_str(info.get("cast")) or _to_str(info.get("actors")),
        "director": _to_str(info.get("director")),
        "rating": _rating(info.get("rating"), info.get("rating_kinopoisk")),
        "year": _year(info.get("releasedate"), info.get("release_date"), info.get("year")),
        "icon": _safe_icon(info.get("movie_image") or info.get("cover_big")),
        "name": _to_str(md.get("name")) or _to_str(info.get("name")),
        "ext": _to_str(md.get("container_extension")).lstrip(".").lower(),
    }
    out.update(_external_ids(data))
    return dict((k, v) for k, v in out.items() if v not in (None, "", 0))


def _polish(info, kind: str):
    """Polski opis z TMDB (gdy jest klucz API i tmdb_id); blad nigdy nie psuje opisu od dostawcy."""
    try:
        from . import tmdb
        return tmdb.polish_plot(info, kind)
    except Exception as e:  # noqa: BLE001
        logger.debug("TMDB: %s", e.__class__.__name__)
        return info


def _external_ids(data) -> dict:
    """tmdb_id / imdb_id z get_vod_info / get_series_info (napisy OpenSubtitles szukaja po nich najcelniej)."""
    try:
        from .subtitles import ids_from_info
        return ids_from_info(data)
    except Exception:  # noqa: BLE001
        return {}


def norm_series_info(data, series_id, series_name: str = "") -> dict:
    """get_series_info -> {info: {...}, seasons: [{season, name, episodes: [...]}], episodes: [...]}
    Odcinki posortowane (sezon, odcinek, id) - kolejnosc do autoodtwarzania."""
    if not isinstance(data, dict):
        return {"info": {}, "seasons": [], "episodes": []}
    info = data.get("info") if isinstance(data.get("info"), dict) else {}
    name = series_name or _to_str(info.get("name")) or ("Serial %s" % series_id)
    sinfo = {
        "name": name,
        "plot": _to_str(info.get("plot")),
        "genre": _to_str(info.get("genre")),
        "cast": _to_str(info.get("cast")),
        "director": _to_str(info.get("director")),
        "rating": _rating(info.get("rating")),
        "year": _year(info.get("releaseDate"), info.get("releasedate"), info.get("year")),
        "icon": _safe_icon(info.get("cover")),
    }
    sinfo.update(_external_ids(data))
    season_names = {}
    for s in data.get("seasons") or []:
        if isinstance(s, dict):
            n = _to_int(s.get("season_number"))
            if n is not None and _to_str(s.get("name")):
                season_names[n] = _to_str(s.get("name"))
    raw = data.get("episodes")
    pairs = []
    if isinstance(raw, dict):
        for skey, eps in raw.items():
            if isinstance(eps, dict):
                eps = list(eps.values())
            for ep in eps if isinstance(eps, list) else []:
                if isinstance(ep, dict):
                    pairs.append((_to_int(skey), ep))
    elif isinstance(raw, list):
        for x in raw:
            if isinstance(x, dict):
                pairs.append((None, x))
            elif isinstance(x, list):
                pairs.extend((None, ep) for ep in x if isinstance(ep, dict))
    episodes = []
    seen = set()
    for hint, ep in pairs:
        eid = _to_int(ep.get("id"))
        if eid is None or eid in seen:
            continue
        seen.add(eid)
        season = _to_int(ep.get("season"))
        if season is None:
            season = hint
        num = _to_int(ep.get("episode_num"))
        title = _to_str(ep.get("title"))
        m = provider._SXEX_RE.search(title) if (season is None or num is None) else None
        if m:
            season = season if season is not None else int(m.group(1))
            num = num if num is not None else int(m.group(2))
        einfo = ep.get("info") if isinstance(ep.get("info"), dict) else {}
        episodes.append({
            "kind": KIND_EPISODE, "id": eid,
            "name": title or ("%s S%02dE%02d" % (name, season or 0, num or 0)),
            "title": title,
            "ext": _to_str(ep.get("container_extension")).lstrip(".").lower() or "mp4",
            "icon": _safe_icon(einfo.get("movie_image")) or sinfo["icon"],
            "plot": _to_str(einfo.get("plot")),
            "duration": parse_duration(einfo.get("duration_secs"), einfo.get("duration")),
            "rating": _rating(einfo.get("rating")),
            "season": season if season is not None else 0,
            "episode": num if num is not None else 0,
            "series_id": _to_int(series_id),
            "series_name": name,
        })
    episodes.sort(key=lambda e: (e["season"], e["episode"], e["id"]))
    seasons = []
    by_season = {}
    for ep in episodes:
        by_season.setdefault(ep["season"], []).append(ep)
    for snum in sorted(by_season):
        seasons.append({"season": snum, "name": season_names.get(snum) or ("Sezon %d" % snum),
                        "episodes": by_season[snum]})
    return {"info": sinfo, "seasons": seasons, "episodes": episodes}


# ====================================================================== klient

class PlayerClient(object):
    """Xtream VOD/seriale na zadanie z cache (pamiec + DiskCache z TTL). Metody sieciowe wolac
    w watku roboczym (compat.run_in_thread) - nigdy w watku GUI."""

    def __init__(self, source, http=None, options: Optional[Options] = None, cache=None):
        self.source = source
        self.options = options or Options.defaults()
        self._http = http
        self._cache = cache
        self._mem = {}           # type: Dict[str, object]
        self._norm = {}          # type: Dict[str, tuple]
        self._index = {}         # type: Dict[str, tuple]   # tag -> (liczba kategorii, wiersze indeksu, surowy katalog)
        self._warm = threading.Lock()   # jedno pobieranie calego katalogu naraz (rozgrzewka i szukanie)
        self._refreshing = set()
        self._lock = threading.Lock()
        self.cancel = threading.Event()
        if getattr(source, "username", ""):
            log.register_secret(source.username)
        if getattr(source, "password", ""):
            log.register_secret(source.password)

    # ------------------------------------------------------------ infrastruktura
    @property
    def http(self):
        if self._http is None:
            self._http = provider.HttpClient(self.options, self.cancel)
        return self._http

    @property
    def cache(self):
        """DiskCache tworzony leniwie (I/O dysku - tylko w watku roboczym)."""
        if self._cache is None:
            try:
                d = compat.cache_dir(getattr(self.options, "cache_dir", "auto") or "auto")
                self._cache = provider.DiskCache(d + "/player", self.ttl)
            except Exception as e:  # noqa: BLE001
                logger.warning("Player: pamiec podreczna niedostepna: %s", log.mask(str(e)))
                self._cache = False
        return self._cache or None

    def _key(self, action: str, **params) -> str:
        who = hashlib.sha1(("%s|%s" % (self.source.username, self.source.base_url)).encode("utf-8")).hexdigest()[:12]
        tail = "&".join("%s=%s" % (k, params[k]) for k in sorted(params) if params[k] is not None)
        return "plplayer|%s|%s|%s|%s" % (getattr(self.source, "host", ""), who, action, tail)

    @property
    def ttl(self) -> int:
        """Waznosc lokalnej kopii list (ustawienie player_cache_h, domyslnie 12 h)."""
        return cache_ttl_seconds(self.options)

    def cached(self, action: str, **params):
        """Wartosc z pamieci/dysku bez siegania do sieci (None gdy brak). Przeterminowana kopia z dysku tez
        jest zwracana (lista otwiera sie od razu) - odswiezenie startuje wtedy w tle."""
        key = self._key(action, **params)
        with self._lock:
            if key in self._mem:
                return self._mem[key]
        cache = self.cache
        if cache is None:
            return None
        getter = getattr(cache, "get_with_age", None)
        if getter is None:
            val, age = cache.get(key), 0
        else:
            val, age = getter(key)
        if val is not None:
            with self._lock:
                self._mem[key] = val
            if age > self.ttl:
                self._refresh_in_background(action, key, params)
        return val

    def _refresh_in_background(self, action: str, key: str, params: dict) -> None:
        with self._lock:
            if key in self._refreshing:
                return
            self._refreshing.add(key)

        def done(_res=None):
            with self._lock:
                self._refreshing.discard(key)

        try:
            compat.run_in_thread(self._call, action, True, on_done=done, on_error=done, **params)
        except Exception:  # noqa: BLE001
            done()

    def _call(self, action: str, force: bool = False, **params):
        key = self._key(action, **params)
        if not force:
            val = self.cached(action, **params)
            if val is not None:
                return val
        url = provider.api_url(self.source, action, **params)
        logger.info("Player: %s %s", action, " ".join("%s=%s" % kv for kv in sorted(params.items())))
        data = self.http.get_json(url)          # player_api.php -> provider._panel_call (ogranicznik)
        with self._lock:
            self._mem[key] = data
        cache = self.cache
        if cache is not None and data not in (None, [], {}):
            cache.put(key, data)
        return data

    # ------------------------------------------------------------ API
    def _normed(self, tag: str, data, fn, *args):
        """Znormalizowana lista z pamieci (parse_title dla tysiecy pozycji kosztuje na slabym procesorze).
        Klucz: identyfikator surowych danych i liczba znanych kategorii (nazwy wplywaja na jezyk)."""
        sig = (id(data), len(args[-1]) if args and isinstance(args[-1], dict) else -1)
        with self._lock:
            hit = self._norm.get(tag)
        if hit is not None and hit[0] == sig and hit[1] is data:
            return list(hit[2])
        res = fn(data, *args)
        with self._lock:
            self._norm[tag] = (sig, data, res)
        return list(res)

    def get_vod_categories(self, force: bool = False) -> List[dict]:
        return norm_categories(self._call("get_vod_categories", force))

    def _cat_names(self, action: str, fetch: bool = False) -> Dict[str, str]:
        """{category_id: nazwa} z pamieci podrecznej (fetch=True: w razie braku pobiera liste kategorii)."""
        data = self.cached(action)
        if data is None and fetch:
            try:
                data = self._call(action)
            except Exception as e:  # noqa: BLE001 - nazwy kategorii tylko pomagaja rozpoznac jezyk
                logger.debug("Player: brak nazw kategorii: %s", log.mask(str(e)))
                data = None
        return dict((c["id"], c["name"]) for c in norm_categories(data)) if data is not None else {}

    def get_vod_streams(self, category_id, force: bool = False) -> List[dict]:
        data = self._call("get_vod_streams", force, category_id=str(category_id))
        return self._normed("vod:%s" % category_id, data, norm_vod_streams, str(category_id),
                            self._cat_names("get_vod_categories"))

    def get_vod_info(self, stream_id, force: bool = False) -> dict:
        return _polish(norm_vod_info(self._call("get_vod_info", force, vod_id=int(stream_id)), stream_id), "movie")

    def get_series_categories(self, force: bool = False) -> List[dict]:
        return norm_categories(self._call("get_series_categories", force))

    def get_series(self, category_id, force: bool = False) -> List[dict]:
        data = self._call("get_series", force, category_id=str(category_id))
        return self._normed("series:%s" % category_id, data, norm_series_list, str(category_id),
                            self._cat_names("get_series_categories"))

    def get_series_info(self, series_id, series_name: str = "", force: bool = False) -> dict:
        out = norm_series_info(self._call("get_series_info", force, series_id=int(series_id)),
                               series_id, series_name)
        _polish(out.get("info"), "tv")
        return out

    # ------------------------------------------------------------ 2.0: "Aktualizuj filmy i seriale"
    def _store(self, action: str, data, **params) -> None:
        key = self._key(action, **params)
        with self._lock:
            self._mem[key] = data
        cache = self.cache
        if cache is not None and data not in (None, [], {}):
            cache.put(key, data)

    def refresh_library(self, kinds=("vod", "series"), progress=None, cancel=None) -> dict:
        """Pelne odswiezenie lokalnej kopii list Playera: kategorie i WSZYSTKIE pozycje. Caly katalog to jedno
        zapytanie na rodzaj, rozdzielane lokalnie na kategorie (oszczedza panel dostawcy); gdy panel nie podaje
        calego katalogu - kategoria po kategorii. progress(rodzaj, zrobione, wszystkie, tekst).
        Zwraca {"vod": {"categories": n, "items": n}, "series": {...}}. Watek roboczy."""
        from .model import CancelledError

        def check():
            if (cancel is not None and cancel.is_set()) or self.cancel.is_set():
                raise CancelledError("Przerwano odświeżanie filmów i seriali")

        def report(kind, done, total, text):
            if progress is not None:
                try:
                    progress(kind, done, total, text)
                except Exception as e:  # noqa: BLE001
                    logger.debug("Postep biblioteki: %s", e)

        out = {}
        catalog = {}
        for kind in kinds:
            cat_action, list_action, what = (("get_vod_categories", "get_vod_streams", "filmów") if kind == "vod"
                                              else ("get_series_categories", "get_series", "seriali"))
            check()
            report(kind, 0, 0, "Kategorie %s" % what)
            cats = norm_categories(self._call(cat_action, True))
            check()
            report(kind, 0, len(cats), "Cały katalog %s" % what)
            http = self.http
            saved = (getattr(http, "on_bytes", None), getattr(http, "on_items", None))
            # postep pobierania i wczytywania calego katalogu (dziesiatki MB - bez tego tekst stal minutami)
            http.on_bytes = lambda n, k=kind, w=what, t=len(cats): report(
                k, 0, t, "Cały katalog %s – pobrano %.1f MB" % (w, n / 1048576.0))
            http.on_items = lambda n, k=kind, w=what, t=len(cats): report(
                k, 0, t, "Cały katalog %s – wczytano %d pozycji" % (w, n))
            try:
                whole = _as_list(self._call(list_action, True))
            except Exception as e:  # noqa: BLE001 - niektore panele nie podaja calego katalogu
                logger.info("Player: caly katalog %s niedostepny (%s) - po kategoriach", kind, log.mask(str(e)))
                whole = []
            finally:
                http.on_bytes, http.on_items = saved
            items = 0
            if whole:
                groups = dict((c["id"], []) for c in cats)
                for rec in whole:
                    if isinstance(rec, dict):
                        groups.setdefault(_to_str(rec.get("category_id")), []).append(rec)
                for cid, recs in groups.items():
                    if cid:
                        self._store(list_action, recs, category_id=str(cid))
                items = len(whole)
            else:
                for i, c in enumerate(cats):
                    check()
                    report(kind, i, len(cats), "%s: %s" % (what.capitalize(), category_title(c.get("name", ""))))
                    try:
                        items += len(_as_list(self._call(list_action, True, category_id=str(c["id"]))))
                    except Exception as e:  # noqa: BLE001 - jedna kategoria nie psuje calosci
                        logger.info("Player: kategoria %s: %s", c.get("id"), log.mask(str(e)))
            with self._lock:
                self._norm = dict((k, v) for k, v in self._norm.items() if not k.startswith(kind))
            if whole:      # indeks wyszukiwania na dysku raz na wersje katalogu (Player go tylko czyta)
                check()
                try:
                    with self._warm:
                        self._search_rows(kind)
                except Exception as e:  # noqa: BLE001 - szukanie zbuduje indeks samo
                    logger.info("Player: indeks wyszukiwania %s: %s", kind, log.mask(str(e)))
            report(kind, len(cats), len(cats), "Gotowe: %s" % what)
            out[kind] = {"categories": len(cats), "items": items}
            if whole:
                catalog[kind] = whole
        try:
            if catalog:
                store = get_store()
                removed = store.prune_missing(catalog)
                store.save()
                if removed:
                    logger.info("Player: usunieto %d martwych pozycji z historii", removed)
        except Exception as e:  # noqa: BLE001 - sprzatanie nie psuje odswiezenia list
            logger.warning("Player: sprzatanie list: %s", log.mask(str(e)))
        return out

    # ------------------------------------------------------------ wyszukiwanie
    def all_vod(self, force: bool = False) -> List[dict]:
        """Caly katalog filmow: jedno get_vod_streams bez category_id (potem z pamieci podrecznej)."""
        cats = self._cat_names("get_vod_categories", fetch=True)
        return self._normed("vod:*", self._call("get_vod_streams", force), norm_vod_streams, "", cats)

    def all_series(self, force: bool = False) -> List[dict]:
        cats = self._cat_names("get_series_categories", fetch=True)
        return self._normed("series:*", self._call("get_series", force), norm_series_list, "", cats)

    _SEARCH_KINDS = {
        "vod": (KIND_VOD, "get_vod_streams", "get_vod_categories", norm_vod_streams),
        "series": (KIND_SERIES, "get_series", "get_series_categories", norm_series_list),
    }

    @staticmethod
    def _catalog_sig(recs: list, cats: Dict[str, str]) -> str:
        """Odcisk wersji katalogu: pola, od ktorych zaleza wiersze indeksu (tytul, rok, kategoria, jezyk)."""
        h = hashlib.sha1(repr(sorted(cats.items())).encode("utf-8", "replace"))
        h.update("\n".join("%s|%s|%s|%s|%s|%s|%s|%s" % (
            r.get("stream_id"), r.get("series_id"), r.get("name"), r.get("title"), r.get("category_id"),
            r.get("year"), r.get("releasedate"), r.get("releaseDate")) if isinstance(r, dict) else ""
            for r in recs).encode("utf-8", "replace"))
        return "%d:%s" % (len(recs), h.hexdigest())

    def _search_rows(self, tag: str) -> tuple:
        """(surowy katalog, nazwy kategorii, [[tytul_fold, pozycja, id, category_id, lang_class, rok(, klucz)]]).
        Indeks na dysku (plplayer|...|search_index) wspolny dla kolejnych otwarc Playera - normalizacja calego
        katalogu (parse_title dla ~120 tys. pozycji) to ponad minuta na slabym procesorze dekodera, wiec liczona
        tylko raz na wersje katalogu (zwykle w refresh_library). Watek roboczy."""
        kind, action, cat_action, norm = self._SEARCH_KINDS[tag]
        cats = self._cat_names(cat_action, fetch=True)
        raw = self._call(action)
        recs = _as_list(raw)
        with self._lock:
            hit = self._index.get(tag)
        if hit is not None and hit[2] is raw and hit[0] == len(cats):
            return recs, cats, hit[1]
        sig = self._catalog_sig(recs, cats)
        key = self._key("search_index", kind=tag)
        cache = self.cache
        rows = None
        if cache is not None:
            getter = getattr(cache, "get_with_age", None)
            got = getter(key)[0] if getter is not None else cache.get(key)
            # lista [odcisk, wiersz, ...] (nie slownik): DiskCache zapisuje i czyta duza liste kawalkami - jedno
            # json.loads/dumps kilku MB indeksu trzymaloby GIL i zamrazalo obraz przy otwarciu Playera
            if isinstance(got, list) and got and got[0] == sig:
                rows = got[1:]
        if rows is None:
            rows = []
            for pos, rec in enumerate(recs):
                for it in norm([rec], "", cats):
                    title = fold(it.get("title_clean") or parse_title(it.get("name"))[0])
                    row = [title, pos, it["id"], it.get("category_id", ""), it.get("lang_class") or "",
                           int(it.get("year") or 0)]
                    tie = fold(it.get("title_clean") or it.get("name"))
                    if tie != title:            # klucz sortowania search_rank, gdy inny niz tytul
                        row.append(tie)
                    rows.append(row)
            if cache is not None and rows:
                cache.put(key, [sig] + rows)
            logger.info("Player: indeks wyszukiwania %s: %d pozycji", tag, len(rows))
        with self._lock:
            self._index[tag] = (len(cats), rows, raw)
        return recs, cats, rows

    def catalog_cached(self) -> bool:
        """Caly katalog filmow i seriali jest juz w pamieci albo na dysku (szukanie bez pobierania)."""
        return self.cached("get_vod_streams") is not None and self.cached("get_series") is not None

    def catalog_known(self) -> bool:
        """Jak catalog_cached, ale bez wczytywania z dysku (tylko czy plik istnieje) - dla watku GUI:
        wczytanie katalogu (dziesiatki MB) zamrazalo obraz na sekundy."""
        keys = (self._key("get_vod_streams"), self._key("get_series"))
        with self._lock:
            if all(k in self._mem for k in keys):
                return True
        cache = self.cache
        has = getattr(cache, "has", None)
        return has is not None and all(has(k) for k in keys)

    def warm_search(self) -> None:
        """Watek tla po otwarciu Playera: wczytuje (albo pobiera) caly katalog i indeks tytulow, zanim
        uzytkownik cos wpisze. Bledy tylko w logu - szukanie sprobuje jeszcze raz."""
        try:
            with self._warm:
                self._search_rows("vod")
                self._search_rows("series")
            logger.info("Player: katalog do wyszukiwania gotowy")
        except Exception as e:  # noqa: BLE001
            logger.info("Player: rozgrzewka wyszukiwania nieudana: %s", log.mask(str(e)))

    def search(self, query: str, lang_filter: str = "all", limit: int = SEARCH_LIMIT,
               hidden_category: Optional[Callable[[str], bool]] = None) -> List[dict]:
        """Szuka w calym katalogu filmow i seriali po oczyszczonym tytule (bez znacznikow PL i roku), bez
        wielkosci liter i polskich znakow, fragmenty slow. Polskie wersje najwyzej (search_rank).
        hidden_category(nazwa kategorii) -> True: pozycja pominieta (eksperymentalna blokada rodzicielska)."""
        q = clean_query(query).strip()
        if not q:
            return []
        words = q.split()
        with self._warm:                       # trwa rozgrzewka - czekamy na nia zamiast pobierac drugi raz
            parts = [(tag,) + self._search_rows(tag) for tag in ("vod", "series")]
        names = {}
        if hidden_category is not None:
            names = {KIND_VOD: self._cat_names("get_vod_categories"),
                     KIND_SERIES: self._cat_names("get_series_categories")}
        hits, seen = [], set()
        for tag, recs, cats, rows in parts:
            kind = self._SEARCH_KINDS[tag][0]
            for row in rows:
                title = row[0]
                if q not in title and not all(w in title for w in words):
                    continue
                key = "%s:%s" % (kind, row[2])
                if key in seen or not lang_filter_match({"lang_class": row[4]}, lang_filter):
                    continue
                cname = names.get(kind, {}).get(row[3], "") if names else ""
                if hidden_category is not None and hidden_category(cname):
                    continue
                seen.add(key)
                quality = match_quality({"title_clean": title}, query)
                rank = (quality if quality is not None else 9, {"pl": 0, "": 1, "foreign": 2}.get(row[4], 1),
                        -row[5], row[6] if len(row) > 6 else title)     # jak search_rank, bez normalizacji
                hits.append((rank, tag, recs, cats, row))
        hits.sort(key=lambda h: h[0])
        out = []
        for _rank, tag, recs, cats, row in hits[:limit]:   # normalizacja tylko trafien
            out += self._SEARCH_KINDS[tag][3]([recs[row[1]]], "", cats)
        return out

    # ------------------------------------------------------------ archiwum TV (catch-up)
    def get_archive_channels(self, force: bool = False) -> List[dict]:
        """Kanaly z tv_archive=1 (get_live_streams; lista z lokalnej kopii, odswiezana w tle)."""
        return norm_archive_channels(self._call("get_live_streams", force),
                                     self._cat_names("get_live_categories"))

    def get_live_stream(self, stream_id: int) -> Optional[dict]:
        """Kanal na zywo po numerze (nazwa u dostawcy, program TV) - z tej samej kopii co get_archive_channels."""
        return live_stream_info(self._call("get_live_streams"), int(stream_id))

    def get_archive_epg(self, channel, force: bool = False, now: Optional[float] = None) -> List[dict]:
        """Minione audycje kanalu (get_simple_data_table, a gdy puste - get_short_epg), najnowsze najpierw."""
        sid = int(channel["id"])
        key = "epg:%d" % sid
        with self._lock:
            data = None if force else self._mem.get(key)
        if data is None:
            data = []
            for action, params in (("get_simple_data_table", {"stream_id": sid}),
                                   ("get_short_epg", {"stream_id": sid, "limit": 500})):
                try:
                    url = provider.api_url(self.source, action, **params)
                    logger.info("Player: %s stream_id=%d", action, sid)
                    raw = self.http.get_json(url)
                except Exception as e:  # noqa: BLE001
                    logger.info("Player: %s niedostepne: %s", action, log.mask(str(e)))
                    raw = None
                data = norm_epg_listings(raw, channel, now=now)
                if data:
                    break
            with self._lock:
                self._mem[key] = data
        return [dict(p) for p in data]

    def resolve_catchup(self, item, opener=None) -> dict:
        """Watek roboczy: sprawdza format /timeshift/...ts; gdy serwer go nie zna - timeshift.php.
        Zwraca kopie pozycji z url_style ('path' albo 'php'), bez URL-a."""
        out = dict(item)
        out["url_style"] = "path"
        res = provider.probe_url(catchup_url(self.source, item, "path"), self.options, opener=opener)
        if not res["ok"] and res.get("status") in (400, 403, 404, 405, 406, 500):
            alt = provider.probe_url(catchup_url(self.source, item, "php"), self.options, opener=opener)
            if alt["ok"]:
                out["url_style"] = "php"
        logger.info("Player: archiwum TV - format %s (kanal %s)", out["url_style"], item.get("id"))
        return out

    # ------------------------------------------------------------ strona startowa (rzedy)
    def latest_vod(self, limit: int = 30) -> List[dict]:
        return _latest(self, KIND_VOD, limit)

    def latest_series(self, limit: int = 30) -> List[dict]:
        return _latest(self, KIND_SERIES, limit)

    def account_status(self) -> dict:
        return fetch_account_status(self.source, self.http)

    # ------------------------------------------------------------ odtwarzanie i okladki
    def service_ref(self, item) -> str:
        return service_ref_string(self.source, item, self.options)

    def poster_path(self, url: str, cancel: Optional[threading.Event] = None) -> str:
        """Jedna okladka (tylko ekran szczegolow, watek roboczy) do pamieci okladek z limitem LRU.
        cancel: przerwanie przy wyjsciu z ekranu. '' gdy sie nie udalo albo przerwano."""
        import os
        url = _safe_icon(url)
        if not url or (cancel is not None and cancel.is_set()):
            return ""
        ext = ".png" if url.lower().split("?", 1)[0].endswith(".png") else ".jpg"
        d = poster_dir()
        dest = os.path.join(d, hashlib.sha1(url.encode("utf-8")).hexdigest() + ext)
        if os.path.isfile(dest) and os.path.getsize(dest) > 0:
            try:
                os.utime(dest, None)            # LRU: ostatnio uzyte zostaja najdluzej
            except OSError:
                pass
            return dest
        http = self.http
        if cancel is not None and isinstance(http, provider.HttpClient):
            http = provider.HttpClient(self.options, cancel)    # wlasny cancel: przerywa tylko te okladke
        try:
            compat.ensure_dir(d, 0o700)
            http.download_to_file(url, dest, POSTER_MAX_BYTES)
        except Exception as e:  # noqa: BLE001 - okladka jest opcjonalna
            logger.debug("Player: okladka niedostepna: %s", log.mask(str(e)))
            return ""
        prune_posters(d)
        if cancel is not None and cancel.is_set():
            return ""
        return dest if os.path.isfile(dest) else ""


# ====================================================================== logika odtwarzania (bez GUI)

class PlaybackController(object):
    """Stan odtwarzania listy (film = lista 1-elementowa, serial = wszystkie odcinki po kolei):
    zapis pozycji przy wyjsciu, obejrzane przy koncu, nastepny odcinek."""

    def __init__(self, playlist: List[dict], index: int = 0, store: Optional[PlayerStore] = None):
        self.playlist = [dict(i) for i in playlist]
        self.index = max(0, min(len(self.playlist) - 1, int(index or 0)))
        self.store = store or get_store()
        self.last_pos = 0
        self.last_dur = 0
        self.finished = False
        self.seek_pending = False               # czeka skok "Wznow od": pozycje nowego otwarcia nie licza sie

    @property
    def current(self) -> dict:
        return self.playlist[self.index]

    def started(self) -> None:
        """Start pozycji: do ostatnio ogladanych."""
        self.last_pos = 0
        self.last_dur = int(self.current.get("duration") or 0)
        self.finished = False
        self.seek_pending = False
        if self.current.get("kind") == KIND_CATCHUP:
            return                              # archiwum TV: bez ostatnio ogladanych i wznawiania
        self.store.add_recent(self.current)
        self.store.save()

    def expect_seek(self, pos) -> None:
        """Start od zapamietanej pozycji: do wykonania skoku (seek_done) wyjscie zapisuje te pozycje,
        a nie 0-5 s swiezo otwartego strumienia (inaczej stop() skasowalby wpis wznowienia)."""
        p = _to_int(pos) or 0
        self.seek_pending = p > 0
        if p > 0:
            self.last_pos = p

    def seek_done(self) -> None:
        self.seek_pending = False

    def update(self, pos, dur=0) -> None:
        p = _to_int(pos)
        if p is not None and p >= 0 and not self.seek_pending:
            self.last_pos = p
        d = _to_int(dur)
        if d:
            self.last_dur = d

    def stop(self, pos=None, dur=None) -> int:
        """Wyjscie/STOP: zapisuje pozycje wznowienia. Zwraca zapamietana pozycje (0 = brak)."""
        if pos is not None or dur is not None:
            self.update(pos, dur)
        if self.finished or self.current.get("kind") == KIND_CATCHUP:
            return 0
        saved = self.store.set_resume(self.current, self.last_pos, self.last_dur)
        self.store.save()
        return saved

    def eof(self) -> Optional[dict]:
        """Koniec strumienia: pozycja obejrzana; zwraca nastepny odcinek albo None."""
        self.finished = True
        if self.current.get("kind") != KIND_CATCHUP:
            self.store.clear_resume(self.current)
            self.store.mark_watched(self.current)
            self.store.save()
        return self.next_item()

    def next_item(self) -> Optional[dict]:
        if self.current.get("kind") != KIND_EPISODE:
            return None
        if self.index + 1 < len(self.playlist):
            return self.playlist[self.index + 1]
        return None

    def advance(self) -> Optional[dict]:
        nxt = self.next_item()
        if nxt is None:
            return None
        self.index += 1
        self.started()
        return nxt


class Countdown(object):
    """Odliczanie co 1 s (eTimer przez compat.new_timer): on_tick(pozostalo), on_done() przy 0."""

    def __init__(self, seconds: int, on_tick: Callable[[int], None], on_done: Callable[[], None]):
        self.remaining = max(0, int(seconds))
        self.on_tick = on_tick
        self.on_done = on_done
        self.active = False
        self._timer = compat.new_timer(self._tick)

    def start(self) -> None:
        self.active = True
        self.on_tick(self.remaining)
        if self.remaining <= 0:
            self._finish()
            return
        self._timer.start(1000, False)

    def _tick(self) -> None:
        if not self.active:
            return
        self.remaining -= 1
        if self.remaining <= 0:
            self._finish()
            return
        self.on_tick(self.remaining)

    def _finish(self) -> None:
        self.cancel()
        self.on_done()

    def cancel(self) -> None:
        self.active = False
        try:
            self._timer.stop()
        except Exception:  # noqa: BLE001
            pass


# ====================================================================== 2.0: cache, okladki, aktywny odtwarzacz

DEFAULT_CACHE_H = 12
POSTER_CACHE_BYTES = 15 * 1024 * 1024       # LRU okladek (w /tmp to RAM)
_active = [0]


def _opt(options, key, default):
    try:
        v = getattr(options, key, default) if options is not None else default
    except Exception:  # noqa: BLE001
        v = default
    return default if v is None else v


MEDIA_TTL_H = {"12": 12, "daily": 25, "off": 24 * 14}      # 2.0: wg "Odświeżanie filmów i seriali"


def cache_ttl_seconds(options=None) -> int:
    """Waznosc lokalnej kopii list Playera. 2.0: wynika z harmonogramu filmow i seriali (media_auto) -
    'codziennie' = 25 h (kopia z nocnego odswiezenia wystarcza do nastepnej nocy), 'co 12 h' = 12 h,
    'wyłączone' = 14 dni. Bez media_auto (stare Options) - player_cache_h."""
    mode = _opt(options, "media_auto", None)
    if mode in MEDIA_TTL_H:
        return int(MEDIA_TTL_H[mode] * 3600)
    try:
        h = float(_opt(options, "player_cache_h", DEFAULT_CACHE_H))
    except (TypeError, ValueError):
        h = DEFAULT_CACHE_H
    return int(max(1.0, min(24 * 14.0, h)) * 3600)


def prune_posters(directory: str, limit_bytes: int = POSTER_CACHE_BYTES) -> int:
    """LRU okladek w /tmp: usuwa najdawniej uzyte, gdy katalog przekracza limit. Zwraca liczbe usunietych."""
    import os
    try:
        names = os.listdir(directory)
    except OSError:
        return 0
    files = []
    total = 0
    for n in names:
        p = os.path.join(directory, n)
        try:
            st = os.stat(p)
        except OSError:
            continue
        files.append((st.st_mtime, st.st_size, p))
        total += st.st_size
    removed = 0
    for _t, size, p in sorted(files):
        if total <= limit_bytes:
            break
        if compat.remove_file(p):
            total -= size
            removed += 1
    return removed


def set_player_active(active: bool) -> None:
    """PLMaker Player sam zapisuje pozycje - sesyjne wznawianie z bukietow wtedy nic nie robi."""
    _active[0] = max(0, _active[0] + (1 if active else -1))


def player_active() -> bool:
    return _active[0] > 0


# ====================================================================== 2.0: znaczniki sciezek

def row_tags(item) -> str:
    """Znaczniki wiersza listy, tylko z danych listy (bez sieci): '2002 · 4K · PL lektor'."""
    parts = []
    if item.get("year"):
        parts.append(str(item["year"]))
    if item.get("quality"):
        parts.append(str(item["quality"]))
    b = badges(item)
    if b:
        parts.append(b)
    return " · ".join(parts)


def badges(item) -> str:
    """'PL lektor · napisy · multi' - znaczniki wersji jezykowej w wierszu listy."""
    tags = lang_tags_of(item)
    out = []
    main = lang_label(item)
    if main:
        out.append(main)
    if "NAPISY" in tags and main != "PL napisy":
        out.append("napisy")
    if "MULTI" in tags and main != "MULTI":
        out.append("multi")
    return " · ".join(out)


# ====================================================================== 2.0: archiwum TV

_START_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})")


def norm_archive_channels(data, cat_names=None) -> List[dict]:
    out = []
    for item in _as_list(data):
        if not isinstance(item, dict) or (_to_int(item.get("tv_archive")) or 0) != 1:
            continue
        sid = _to_int(item.get("stream_id"))
        name = _to_str(item.get("name"))
        if sid is None or not name:
            continue
        cid = _to_str(item.get("category_id"))
        out.append({"kind": KIND_LIVE, "id": sid, "name": name, "title_clean": name,
                    "icon": _safe_icon(item.get("stream_icon")),
                    "days": _to_int(item.get("tv_archive_duration")) or 0,
                    "category_id": cid, "category": (cat_names or {}).get(cid, ""),
                    "epg_id": _to_str(item.get("epg_channel_id")).strip()})
    return out


def live_stream_info(data, stream_id) -> Optional[dict]:
    """get_live_streams -> {'id', 'name', 'epg_id', 'archive'} kanalu o numerze stream_id (albo None)."""
    for item in _as_list(data):
        if isinstance(item, dict) and _to_int(item.get("stream_id")) == stream_id:
            return {"id": stream_id, "name": _to_str(item.get("name")),
                    "epg_id": _to_str(item.get("epg_channel_id")).strip(),
                    "archive": (_to_int(item.get("tv_archive")) or 0) == 1}
    return None


def _b64text(value) -> str:
    import base64
    import binascii
    s = _to_str(value)
    if not s:
        return ""
    try:
        raw = base64.b64decode(s, validate=True)
        text = raw.decode("utf-8")
        if text and all(c.isprintable() or c in "\n\r\t" for c in text):
            return text.strip()
    except (binascii.Error, ValueError, UnicodeDecodeError):
        pass
    return s


def _start_str(start_field, ts) -> str:
    m = _START_RE.match(_to_str(start_field))
    if m:
        return "%s-%s-%s:%s-%s" % m.groups()
    if ts:
        return time.strftime("%Y-%m-%d:%H-%M", time.localtime(ts))
    return ""


def norm_epg_listings(data, channel, now: Optional[float] = None) -> List[dict]:
    """epg_listings -> minione audycje z archiwum w zakresie dni archiwum, najnowsze najpierw."""
    now = time.time() if now is None else now
    listings = data.get("epg_listings") if isinstance(data, dict) else data
    days = int(channel.get("days") or 0) or 7
    oldest = now - days * 86400
    out, seen = [], set()
    for p in listings if isinstance(listings, list) else []:
        if not isinstance(p, dict):
            continue
        start = _to_int(p.get("start_timestamp"))
        stop = _to_int(p.get("stop_timestamp"))
        if not start or not stop or stop <= start:
            continue
        if "has_archive" in p and (_to_int(p.get("has_archive")) or 0) != 1:
            continue
        if start > now - 60 or start < oldest or start in seen:
            continue
        seen.add(start)
        out.append({"kind": KIND_CATCHUP, "id": int(channel["id"]), "channel": channel.get("name", ""),
                    "name": _b64text(p.get("title")) or "Audycja", "plot": _b64text(p.get("description")),
                    "start_ts": start, "stop_ts": stop, "start_str": _start_str(p.get("start"), start),
                    "duration_min": max(1, (stop - start + 59) // 60)})
    out.sort(key=lambda x: x["start_ts"], reverse=True)
    return out


_WEEKDAYS = ("Pn", "Wt", "Śr", "Cz", "Pt", "Sb", "Nd")


def catchup_when(item) -> str:
    """'Pn 29.11 20:00'"""
    lt = time.localtime(item.get("start_ts") or 0)
    return "%s %02d.%02d %02d:%02d" % (_WEEKDAYS[lt.tm_wday], lt.tm_mday, lt.tm_mon, lt.tm_hour, lt.tm_min)


def catchup_label(item) -> str:
    return "%s – %s (%s)" % (item.get("channel", ""), item.get("name", ""), catchup_when(item))


def catchup_url(source, item, style: str = "path") -> str:
    """Adres audycji z archiwum (zawiera login i haslo - NIGDY do logow). style: 'path' =
    /timeshift/U/P/<min>/<YYYY-MM-DD:HH-MM>/<id>.ts, 'php' = /streaming/timeshift.php?..."""
    from urllib.parse import quote
    base = source.base_url.rstrip("/")
    dur = int(item.get("duration_min") or 60)
    start = item.get("start_str") or ""
    sid = int(item["id"])
    u = quote(source.username or "", safe="")
    p = quote(source.password or "", safe="")
    if style == "php":
        return "%s/streaming/timeshift.php?username=%s&password=%s&stream=%d&start=%s&duration=%d" % (
            base, u, p, sid, start, dur)
    return "%s/timeshift/%s/%s/%d/%s/%d.ts" % (base, u, p, dur, start, sid)


# ====================================================================== 2.0: status konta

def fetch_account_status(source, http, clock=time.monotonic) -> dict:
    """player_api.php bez akcji: user_info + server_info i czas odpowiedzi. Bez sekretow w wyniku."""
    out = {"http_ok": False, "ms": None, "error": ""}
    url = provider.api_url(source)
    timing = {}

    def call():
        t0 = clock()
        data = http.get_bytes(url)
        timing["ms"] = int((clock() - t0) * 1000)
        return data

    try:
        raw = provider._panel_call(call, getattr(http, "cancel", None))
        data = provider.parse_json_bytes(raw)
    except Exception as e:  # noqa: BLE001
        status = getattr(e, "status", None)
        out["error"] = "auth" if status in provider.AUTH_STATUSES else "network"
        logger.info("Status konta: %s", log.mask(str(e)))
        return out
    out["ms"] = timing.get("ms")
    out["http_ok"] = True
    ui = data.get("user_info") if isinstance(data, dict) and isinstance(data.get("user_info"), dict) else {}
    si = data.get("server_info") if isinstance(data, dict) and isinstance(data.get("server_info"), dict) else {}
    if not ui:
        out["error"] = "auth"
        return out
    auth = ui.get("auth")
    out.update({
        "auth": _to_int(auth) == 1 or auth is True,
        "status": _to_str(ui.get("status")),
        "exp_date": _to_int(ui.get("exp_date")),
        "max_connections": _to_int(ui.get("max_connections")),
        "active_cons": _to_int(ui.get("active_cons")),
        "is_trial": _to_int(ui.get("is_trial")) == 1,
        "server": getattr(source, "host", "") or "",
        "https": _to_str(si.get("server_protocol")).lower() == "https",
    })
    if not out["auth"]:
        out["error"] = "auth"
    elif out["status"] and out["status"].lower() != "active":
        out["error"] = "expired" if out["status"].lower() == "expired" else "status"
    return out


def _date(ts) -> str:
    try:
        return time.strftime("%d.%m.%Y", time.localtime(int(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def days_left(exp_ts, now: Optional[float] = None) -> Optional[int]:
    if not exp_ts:
        return None
    now = time.time() if now is None else now
    return int((int(exp_ts) - now) // 86400)


def _days_word(n: int) -> str:
    return "dzień" if n == 1 else "dni"


AUTH_HINT = "Dostawca odrzucił login lub hasło.\nSprawdź dane w Ustawienia → Dostawca."
NETWORK_HINT = "Serwer dostawcy nie odpowiada.\nSprawdź internet albo spróbuj za chwilę."


def format_account_status(info: dict, now: Optional[float] = None) -> str:
    """Tekst ekranu 'Status konta' - prosto, po polsku, z podpowiedzia co zrobic."""
    if not info.get("http_ok"):
        return AUTH_HINT if info.get("error") == "auth" else NETWORK_HINT
    err = info.get("error")
    if err == "auth":
        return AUTH_HINT
    lines = []
    exp = info.get("exp_date")
    left = days_left(exp, now)
    if err == "expired" or (left is not None and left < 0):
        lines.append("Konto wygasło %s. Przedłuż abonament u dostawcy." % (_date(exp) or ""))
    elif err == "status":
        lines.append("Konto ma status: %s. Skontaktuj się z dostawcą." % info.get("status"))
    else:
        lines.append("Konto aktywne." + (" (wersja próbna)" if info.get("is_trial") else ""))
    if exp:
        if left is not None and left >= 0:
            lines.append("Ważne do: %s (zostało %d %s)" % (_date(exp), left, _days_word(left)))
    else:
        lines.append("Ważne do: bez terminu")
    if info.get("max_connections") is not None:
        act = info.get("active_cons")
        lines.append("Połączenia: %s z %s naraz" % (act if act is not None else "?", info["max_connections"]))
        if act is not None and act >= info["max_connections"]:
            lines.append("Wszystkie połączenia zajęte – zatrzymaj oglądanie na innym urządzeniu.")
    ms = info.get("ms")
    if ms is not None:
        speed = "szybko" if ms < 500 else ("wolno" if ms > 2000 else "dobrze")
        lines.append("Serwer odpowiada %s (%d ms)." % (speed, ms))
    return log.mask("\n".join(lines))


DEFAULT_EXPIRY_WARN_DAYS = 7


def expiry_warning(account, days: int = DEFAULT_EXPIRY_WARN_DAYS, now: Optional[float] = None) -> str:
    """Ostrzezenie, gdy do konca abonamentu zostalo <= days dni (albo juz wygasl). '' gdy nie trzeba."""
    try:
        days = int(days or 0)
    except (TypeError, ValueError):
        days = DEFAULT_EXPIRY_WARN_DAYS
    if not isinstance(account, dict) or not account.get("exp_date") or days <= 0:
        return ""
    left = days_left(account.get("exp_date"), now)
    if left is None or left > days:
        return ""
    exp = _date(account["exp_date"])
    if left < 0:
        return "Konto IPTV wygasło %s. Przedłuż abonament u dostawcy." % exp
    if left == 0:
        return "Konto IPTV wygasa dziś (%s). Przedłuż abonament u dostawcy." % exp
    return "Konto IPTV wygasa %s (za %d %s). Przedłuż abonament u dostawcy." % (exp, left, _days_word(left))


def check_expiry(state, options=None, store: Optional["PlayerStore"] = None, now: Optional[float] = None) -> str:
    """Po aktualizacji: ostrzezenie najwyzej raz dziennie. Zwraca tekst do pokazania albo ''."""
    days = _opt(options, "expiry_warn_days", DEFAULT_EXPIRY_WARN_DAYS)
    acc = state.get("account") if isinstance(state, dict) else None
    text = expiry_warning(acc, days, now)
    if not text:
        return ""
    store = store or get_store()
    today = time.strftime("%Y-%m-%d", time.localtime(time.time() if now is None else now))
    with store._lock:
        if store.data.get("expiry_warned") == today:
            return ""
        store.data["expiry_warned"] = today
    store.save()
    return text


# ====================================================================== 2.0: przewijanie

def jump_for_digit(digit) -> int:
    """Cyfra pilota -> skok w sekundach: 0 = 10 s, 1-9 = minuty."""
    d = int(digit)
    return 10 if d == 0 else d * 60


def jump_label(seconds: int) -> str:
    return "%d s" % seconds if seconds < 60 else "%d min" % (seconds // 60)


class SeekCursor(object):
    """Tryb kursora: strzalki przesuwaja znacznik, OK skacze, EXIT anuluje. Pozycje w sekundach."""

    def __init__(self, pos: int, length: int, step: int = 30):
        self.origin = max(0, int(pos or 0))
        self.length = max(0, int(length or 0))
        self.target = self.origin
        self.step = max(1, int(step))

    def move(self, steps: int) -> int:
        top = self.length - 5 if self.length > 10 else self.target + abs(int(steps)) * self.step
        self.target = max(0, min(top, self.target + int(steps) * self.step))
        return self.target

    @property
    def delta(self) -> int:
        return self.target - self.origin

    def text(self) -> str:
        d = self.delta
        rest = " / %s" % fmt_time(self.length) if self.length else ""
        return "Skocz do %s%s (%s%s)   ←/→ %s   OK – skocz   EXIT – anuluj" % (
            fmt_time(self.target), rest, "+" if d >= 0 else "−", fmt_time(abs(d)), jump_label(self.step))


def remaining_text(pos, length) -> str:
    try:
        p, n = int(pos or 0), int(length or 0)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    return "Pozostało %s" % fmt_time(max(0, n - p))


# ====================================================================== 2.0: referencje z bukietow

IPTV_TYPES = (4097, 5001, 5002, 8193)
_REF_ID_RE = re.compile(r"/(\d+)\.([A-Za-z0-9]{1,5})$")


def parse_iptv_ref(refstr) -> Optional[dict]:
    """'5002:0:1:...:http%3a//h/movie/U/P/12.mkv:Nazwa' -> {stype, url, name, kind, id, ext}. URL ma
    sekrety - nie logowac. None gdy to nie usluga IPTV z adresem."""
    s, relayed = _unrelay(_to_str(refstr))
    parts = s.split(":")
    if len(parts) < 11:
        return None
    try:
        stype = int(parts[0])
    except ValueError:
        return None
    if stype not in IPTV_TYPES:
        return None
    url = parts[10].replace("%3a", ":").replace("%3A", ":")
    if "://" not in url:
        return None
    name = ":".join(parts[11:]) if len(parts) > 11 else ""
    low = url.lower().split("?", 1)[0]
    if "/timeshift/" in low or "timeshift.php" in low:
        kind = KIND_CATCHUP
    elif "/series/" in low:
        kind = KIND_EPISODE
    elif "/movie/" in low or "/movies/" in low or low.endswith(provider._VIDEO_VOD_EXT):
        kind = KIND_VOD
    else:
        kind = KIND_LIVE
    m = _REF_ID_RE.search(low)
    out = {"stype": stype, "url": url, "name": name, "kind": kind,
           "id": int(m.group(1)) if m else None, "ext": m.group(2) if m else ""}
    if relayed:
        out["relay"] = True              # grane przez eksperymentalny przekaznik (127.0.0.1)
        out["ref"] = s                   # oryginalna referencja z bukietu
    return out


def _unrelay(s: str):
    """B1 (test na dekoderze 01.12.2026): 'currently playing' przy wlaczonym przekazniku ma adres
    http://127.0.0.1:<port>/s/<token> - zamiana z powrotem na referencje z bukietu (rejestr tokenow przekaznika).
    Przekaznik nie zaladowany albo nieznany token -> bez zmian. (s, czy_zamieniono)."""
    if "127.0.0.1" not in s:
        return s, False
    import sys
    mod = sys.modules.get("%s.relay" % __package__)
    if mod is None:
        return s, False
    try:
        out = mod.unrelay_ref(s)
    except Exception:  # noqa: BLE001
        return s, False
    return out, out != s


def original_ref(refstr) -> str:
    """Referencja z bukietu dla granej uslugi (przekaznik -> oryginal; inne bez zmian)."""
    return _unrelay(_to_str(refstr))[0]


def resume_item_from_ref(refstr) -> Optional[dict]:
    """Pozycja wznawiania dla filmu/odcinka z bukietu (klucz jak w PLMaker Player: 'vod:12')."""
    info = parse_iptv_ref(refstr)
    if not info or info["kind"] not in (KIND_VOD, KIND_EPISODE) or info["id"] is None:
        return None
    return {"kind": info["kind"], "id": info["id"], "ext": info["ext"], "name": info["name"] or ""}


# ====================================================================== 2.0: start, naglowek, okladki

def _latest(client, kind, limit):
    """Ostatnio dodane (cieple pamieci podrecznej w tle - plugin.refresh_player_cache): z calego katalogu,
    gdy jest w kopii lokalnej, inaczej z 3 pierwszych polskich kategorii."""
    whole = client.cached("get_vod_streams" if kind == KIND_VOD else "get_series")
    if whole is not None:
        items = client.all_vod() if kind == KIND_VOD else client.all_series()
    else:
        cats = client.get_vod_categories() if kind == KIND_VOD else client.get_series_categories()
        items = []
        for c in pick_categories(cats, 3):
            items += client.get_vod_streams(c["id"]) if kind == KIND_VOD else client.get_series(c["id"])
    seen, out = set(), []
    for it in sort_items(items, "new"):
        k = item_key(it)
        if k not in seen:
            seen.add(k)
            out.append(it)
    return out[:limit]


def pick_categories(cats: List[dict], limit: int = 10) -> List[dict]:
    """Najpierw polskie kategorie dostawcy, potem bez oznaczenia; bez zagranicznych i dla doroslych."""
    cats = [c for c in order_categories(cats, "pl") if not _ADULT_RE.search(c.get("name", ""))]
    return cats[:limit]


def progress_of(item) -> int:
    """0-100: ile obejrzano (wiersz 'Kontynuuj ogladanie')."""
    pos, dur = _to_int(item.get("pos")) or 0, _to_int(item.get("dur")) or 0
    if pos <= 0 or dur <= 0:
        return 0
    return max(1, min(100, pos * 100 // dur))


def continue_label(item) -> str:
    """'Matrix' / 'Ranczo S01E02 Wybory' - wiersz 'Kontynuuj ogladanie'."""
    if item.get("kind") == KIND_EPISODE:
        lbl = episode_label(item)
        series = parse_title(item.get("series_name"))[0] if item.get("series_name") else ""
        if series and series not in lbl:
            lbl = "%s %s" % (series, lbl)
        return lbl
    return item.get("title_clean") or parse_title(item.get("name"))[0] or item.get("name", "")


def masked_host(host) -> str:
    """Adres dostawcy do naglowka bez pelnej nazwy: 'line.example.com:8080' -> 'lin***.exa***.com'."""
    h = _to_str(host).lower()
    if "://" in h:
        h = h.split("://", 1)[1]
    h = h.split("/", 1)[0].rsplit("@", 1)[-1]
    if h.startswith("["):
        return "IPv6"
    h = h.split(":", 1)[0]
    if not h:
        return ""
    if re.match(r"^\d+\.\d+\.\d+\.\d+$", h):
        a, b, _c, _d = h.split(".")
        return "%s.%s.*.*" % (a, b)
    labels = h.split(".")
    if len(labels) == 1:
        return labels[0][:3] + "***"
    return ".".join([(l[:3] + "***") if len(l) > 3 else l for l in labels[:-1]] + [labels[-1]])


def account_line(acc, now: Optional[float] = None) -> str:
    """'Konto ważne do 12.03.2027' - z zapisanego stanu (bez sieci). '' gdy brak danych."""
    if not isinstance(acc, dict) or not acc:
        return ""
    if acc.get("http_ok") is False:
        return "Konto: dostawca odrzucił login" if acc.get("error") == "auth" else "Konto: serwer nie odpowiada"
    status = _to_str(acc.get("status")).lower()
    if acc.get("auth") is False or acc.get("error") == "auth":
        return "Konto: dostawca odrzucił login"
    exp = _to_int(acc.get("exp_date"))
    left = days_left(exp, now) if exp else None
    if status == "expired" or (left is not None and left < 0):
        return "Konto wygasło %s" % _date(exp) if exp else "Konto wygasło"
    if not exp:
        return "Konto ważne bez terminu" if acc.get("auth") or status == "active" else ""
    line = "Konto ważne do %s" % _date(exp)
    if left is not None and left <= DEFAULT_EXPIRY_WARN_DAYS:
        line += " (zostało %d %s)" % (left, _days_word(left))
    return line


def cached_account() -> Optional[dict]:
    """Ostatni stan konta z pliku stanu (zapis przy aktualizacji) - bez zapytania do dostawcy."""
    try:
        from . import settings
        acc = settings.load_state().get("account")
    except Exception as e:  # noqa: BLE001
        logger.debug("Player: stan konta: %s", log.mask(str(e)))
        return None
    return acc if isinstance(acc, dict) and acc else None


def source_line(source, acc=None, now: Optional[float] = None) -> str:
    """Naglowek startu: 'Źródło: lin***.exa***.com · Konto ważne do 12.03.2027'."""
    parts = []
    host = masked_host(getattr(source, "host", "") or getattr(source, "base_url", ""))
    if host:
        parts.append("Źródło: %s" % host)
    al = account_line(acc, now)
    parts.append(al or "Konto: sprawdzam…")
    return log.mask(" · ".join(parts))


DEFAULT_POSTERS = True
POSTER_HDD_DIR = "/media/hdd/plmaker_cache/posters"


def posters_enabled(options=None) -> bool:
    """Ustawienie 'Okładki w szczegółach' (player_posters, domyslnie Tak). Listy nigdy nie pobieraja okladek."""
    v = _opt(options, "player_posters", DEFAULT_POSTERS)
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "nie", "no", "off")
    return bool(v)


def poster_dir() -> str:
    """Okladki na HDD (gdy zamontowany), inaczej w /tmp (RAM) - nigdy na flash."""
    try:
        if compat._hdd_usable():
            return compat.path(POSTER_HDD_DIR)
    except Exception:  # noqa: BLE001
        pass
    return compat.path(POSTER_DIR)


# ====================================================================== 2.0: podglad "Kontynuuj ogladanie"

PREVIEW_KEYS = ("plot", "year", "duration", "icon", "genre", "rating")


def fetch_preview(client, item) -> dict:
    """Watek roboczy: opis pozycji z "Kontynuuj ogladanie" - z kopii get_vod_info/get_series_info (cache
    klienta), a gdy jej brak - jedno zapytanie. Odcinek: dane odcinka, braki uzupelnione danymi serialu."""
    kind = item.get("kind")
    if kind == KIND_VOD and item.get("id") is not None:
        info = client.get_vod_info(item["id"]) or {}
        return dict((k, info[k]) for k in PREVIEW_KEYS if info.get(k))
    if kind == KIND_SERIES and item.get("id") is not None:
        sinfo = (client.get_series_info(item["id"], item.get("name", "")) or {}).get("info") or {}
        return dict((k, sinfo[k]) for k in PREVIEW_KEYS if sinfo.get(k))
    if kind == KIND_EPISODE and item.get("series_id"):
        data = client.get_series_info(item["series_id"], item.get("series_name", "")) or {}
        sinfo = data.get("info") or {}
        ep = next((e for e in data.get("episodes") or [] if e.get("id") == item.get("id")), {})
        out = {}
        for k in PREVIEW_KEYS:
            v = ep.get(k) or sinfo.get(k)
            if v:
                out[k] = v
        return out
    return {}


def left_text(pos, dur) -> str:
    """'zostało 58 min' (w gore do pelnej minuty); '' gdy czas trwania nieznany."""
    try:
        p, d = int(pos or 0), int(dur or 0)
    except (TypeError, ValueError):
        return ""
    if d <= 0:
        return ""
    return "zostało %d min" % max(1, (max(0, d - p) + 59) // 60)


def resume_preview(item, info=None) -> tuple:
    """Prawy panel startu dla pozycji "Kontynuuj ogladanie": (fakty, opis).
    Fakty: tytul, 'rok · czas', '37% · zostało 58 min'."""
    info = info or {}
    title = continue_label(item)
    year = info.get("year") or item.get("year")
    dur = _to_int(item.get("dur")) or _to_int(info.get("duration")) or _to_int(item.get("duration")) or 0
    pos = _to_int(item.get("pos")) or 0
    meta = " · ".join(x for x in (str(year) if year else "", fmt_time(dur) if dur else "") if x)
    pct = max(1, min(100, pos * 100 // dur)) if pos > 0 and dur > 0 else 0
    if pct:
        progress = "%d%% · %s" % (pct, left_text(pos, dur))
    else:
        progress = "Przerwano na %s" % fmt_time(pos)
    lines = [title, meta, progress]
    if info.get("genre"):
        lines.append(str(info["genre"]))
    return "\n".join(l for l in lines if l), _to_str(info.get("plot"))


# ====================================================================== 2.0: przerwany strumien w Playerze

def premature_eof(pos, dur) -> bool:
    """Koniec strumienia wyraznie przed koncem filmu (zerwane polaczenie, nie koniec filmu).
    Nieznany czas trwania = zwykly koniec."""
    try:
        p, d = int(pos or 0), int(dur or 0)
    except (TypeError, ValueError):
        return False
    return d > 0 and p < d - RESUME_END_MARGIN_S and p < d * RESUME_END_RATIO


# ====================================================================== 2.0: przewijanie archiwum TV

CATCHUP_SEEK_DEBOUNCE_MS = 800       # seria klawiszy -> jedno ponowne otwarcie
CATCHUP_RETRY_S = 5                  # EOF przed koncem audycji: jedna proba po 5 s
CATCHUP_RETRY_SINGLE_S = 10          # konto z 1 polaczeniem: panel liczy jeszcze stare polaczenie
_START_STR_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2}):(\d{2})-(\d{2})$")


def shift_start_str(start_str: str, minutes: int) -> str:
    """'2026-11-30:19-00' + 75 min -> '2026-11-30:20-15'. Liczone na samym napisie (strefa czasowa
    panelu zostaje taka, jak podal dostawca)."""
    import datetime
    m = _START_STR_RE.match(_to_str(start_str))
    if not m:
        return start_str
    y, mo, d, h, mi = (int(x) for x in m.groups())
    t = datetime.datetime(y, mo, d, h, mi) + datetime.timedelta(minutes=int(minutes))
    return "%04d-%02d-%02d:%02d-%02d" % (t.year, t.month, t.day, t.hour, t.minute)


class CatchupTimeline(object):
    """Wirtualna os czasu audycji z archiwum. Adres /timeshift/... to strumien TS bez przewijania po
    bajtach - przewijanie = ponowne otwarcie od (poczatek audycji + przesuniecie, z dokladnoscia do
    minuty, bo tyle przyjmuje API) na pozostaly czas. Pozycja = przesuniecie otwarcia + czas od otwarcia."""

    def __init__(self, item, clock=time.monotonic):
        self.item = dict(item)
        self.clock = clock
        start, stop = _to_int(item.get("start_ts")) or 0, _to_int(item.get("stop_ts")) or 0
        self.length = (stop - start) if stop > start else int(item.get("duration_min") or 60) * 60
        self.base = 0                    # przesuniecie (s) biezacego otwarcia
        self.opened_at = clock()
        self.paused_at = None            # pozycja w pauzie (strumien zatrzymany)

    def position(self) -> int:
        if self.paused_at is not None:
            return int(self.paused_at)
        return int(max(0, min(self.length, self.base + (self.clock() - self.opened_at))))

    @property
    def paused(self) -> bool:
        return self.paused_at is not None

    def pause(self) -> int:
        self.paused_at = self.position()
        return self.paused_at

    def clamp(self, target) -> int:
        top = max(0, self.length - 60)
        return int(max(0, min(top, int(target))))

    def offset_for(self, target, direction: int = 0) -> int:
        """Docelowa pozycja -> przesuniecie otwarcia w pelnych minutach. Naprzod w gore (krotki skok nie
        cofa), wstecz i wznowienie w dol."""
        t = self.clamp(target)
        minutes = -(-t // 60) if direction > 0 else t // 60
        return self.clamp(minutes * 60) // 60 * 60

    def item_at(self, offset) -> dict:
        """Kopia pozycji dla otwarcia od `offset` s: nowy start i pozostaly czas (min. 1 min)."""
        off_min = int(offset) // 60
        out = dict(self.item)
        out["start_str"] = shift_start_str(self.item.get("start_str") or "", off_min)
        total_min = max(1, (self.length + 59) // 60)
        out["duration_min"] = max(1, total_min - off_min)
        out["cu_offset"] = off_min * 60
        return out

    def opened(self, offset) -> None:
        self.base = int(offset)
        self.opened_at = self.clock()
        self.paused_at = None

    def text(self, pos=None) -> str:
        p = self.position() if pos is None else int(pos)
        return "%s / %s" % (fmt_time(p), fmt_time(self.length))

    def near_end(self, pos=None) -> bool:
        p = self.position() if pos is None else int(pos)
        return p >= self.length - RESUME_END_MARGIN_S
