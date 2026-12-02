# -*- coding: utf-8 -*-
# PLMaker - modele danych, wyjatki, stale i Options (GPL-2.0-or-later)
# Copyright (C) 2026 Grabowski98
from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Dict, List, Optional, Tuple, Union

# ---------------------------------------------------------------- stale

PLUGIN_NAME = "PLMaker"
PRODUCT_NAME = "PLMaker"                # nazwa produktu w nowych tekstach UI (rebrand osobnym etapem)
FILE_PREFIX = "plmaker"                 # stale, NIE konfigurowalne (bezpieczne sprzatanie)
KIND_LIVE, KIND_VOD, KIND_EPISODE = "live", "vod", "episode"
KIND_SERIES = "series"                  # rodzaj kategorii / planu seriali
KIND_THEMATIC = "thematic"              # grupa tematow w Selection (uklad tematyczny)

CONFIG_VERSION = 2                      # 1.0.x = brak / 1; 1.1 = 2 (UX_SPEC 6.1)

LIVE_CATEGORIES = [  # kolejnosc bukietow live (uklad tematyczny) = kolejnosc tej listy; klucze = nazwy plikow
    # kolejnosc wzorowana na liscie Bzyk83: Polskie, Filmy, Sport, Muzyka, Wiadomosci, Dzieci, potem reszta
    ("ulubione", "Ulubione"),                  # tylko klucz pliku wlasnego bukietu ulubionych (5.6)
    ("ogolne", "Ogólne"),
    ("filmy_seriale", "Filmy i seriale"),
    ("sport", "Sport"),
    ("muzyka", "Muzyka"),
    ("informacyjne", "Informacyjne"),
    ("dzieci", "Dzieci"),
    ("dokumentalne", "Dokumentalne i styl"),   # aliasy: dokumentalne + lifestyle
    ("regionalne", "Regionalne"),
    ("swiateczne", "Świąteczne"),
    ("radio", "Radio"),
    ("inne", "Inne"),                          # aliasy: religijne + nierozpoznane
    ("ppv", "PPV"),                            # temat PPV (domyslnie odznaczony)
    ("dorosli", "Dorośli"),                    # tylko przy adult_mode == "separate"
]

# tematy ukladu tematycznego (S2 w trybie tematow) - bez "ulubione"
THEMATIC_KEYS = [k for k, _l in LIVE_CATEGORIES if k != "ulubione"]
THEMATIC_OFF_BY_DEFAULT = ("ppv", "dorosli")

# Miasta wojewodzkie TVP3 (UX_SPEC 6.4): (klucz, etykieta). Klucz = nazwa bez znakow i diakrytykow.
REGIONAL_CITIES = [
    ("bialystok", "Białystok"),
    ("bydgoszcz", "Bydgoszcz"),
    ("gdansk", "Gdańsk"),
    ("gorzowwielkopolski", "Gorzów Wlkp."),
    ("katowice", "Katowice"),
    ("kielce", "Kielce"),
    ("krakow", "Kraków"),
    ("lublin", "Lublin"),
    ("lodz", "Łódź"),
    ("olsztyn", "Olsztyn"),
    ("opole", "Opole"),
    ("poznan", "Poznań"),
    ("rzeszow", "Rzeszów"),
    ("szczecin", "Szczecin"),
    ("warszawa", "Warszawa"),
    ("wroclaw", "Wrocław"),
]  # type: List[Tuple[str, str]]
REGIONAL_KEYS = [k for k, _l in REGIONAL_CITIES]

FAVOURITES_DEFAULT_NAME = "Ulubione"
SIG_MAX = 50                            # najwyzej tyle kluczy kanalow w SelItem.sig
MISSING_KEEP_DAYS = 30                  # po tylu dniach znikniecia kategoria wypada z listy
SUCCESSOR_SIG_RATIO = 0.6               # >= 60% kluczy kanalow zniknietej kategorii w nowej = nastepca


def _mask_value(value: str) -> str:
    """Maskowanie na potrzeby repr (bez zaleznosci od log)."""
    return "***" if value else ""


# ---------------------------------------------------------------- wyjatki

class PLMakerError(Exception):
    """Bazowy wyjatek pluginu. Komunikat po polsku, bez sekretow."""


class SourceError(PLMakerError):
    """Nierozpoznany/nieprawidlowy link, brak loginu dla panelu."""


class FetchError(PLMakerError):
    """Blad sieci lub HTTP."""

    def __init__(self, message: str, url_masked: str = "", status: Optional[int] = None):
        super().__init__(message)
        self.message = message
        self.url_masked = url_masked
        self.status = status

    def __str__(self) -> str:
        return self.message


class AuthError(FetchError):
    """Xtream auth=0, konto wygasle/zablokowane, HTTP 401/403/884."""


class ParseError(PLMakerError):
    """Zly JSON/M3U/XML."""


class CancelledError(PLMakerError):
    """Uzytkownik przerwal operacje."""


class BuildError(PLMakerError):
    """Blad zapisu bukietow/EPG."""


class BusyError(PLMakerError):
    """Aktualizacja juz trwa."""


# ---------------------------------------------------------------- zrodlo

@dataclass(repr=False)
class SourceConfig:                        # zawartosc sources.json (bez maskowania)
    link: str = ""
    username: str = ""
    password: str = ""
    name: str = "IPTV"                     # nazwa dostawcy do logow/opisow (nie sekret)

    def __repr__(self) -> str:
        return "SourceConfig(name=%r, link=%s, username=%r, password=%r)" % (
            self.name, "<ustawiony>" if self.link else "<pusty>",
            _mask_value(self.username), "***" if self.password else "")


@dataclass(repr=False)
class SourceInfo:                          # wynik provider.detect_source
    kind: str                              # "xtream" | "m3u_url" | "m3u_file"
    base_url: str = ""                     # "http://host:port" (bez sekretow)
    host: str = ""                         # host.lower() bez portu - do ONID i cache
    username: str = ""
    password: str = ""
    m3u_url: str = ""                      # dla m3u_url (moze zawierac sekrety!)
    file_path: str = ""                    # dla m3u_file
    output: str = "ts"                     # "ts" | "m3u8"
    hidden_xtream: bool = False            # M3U wskazujacy na panel Xtream (/live/U/P/ID)

    def masked(self) -> str:
        if self.kind == "m3u_file":
            where = self.file_path
        elif self.base_url:
            where = self.base_url
        elif self.m3u_url:
            try:
                from . import log
                where = log.mask_link(self.m3u_url)
            except Exception:  # pragma: no cover - awaryjnie
                where = "<link>"
        else:
            where = "<brak>"
        text = "%s %s" % (self.kind, where)
        if self.username or self.password:
            text += " u***/p***"
        if self.hidden_xtream:
            text += " (ukryty Xtream)"
        return text

    def __repr__(self) -> str:
        return "SourceInfo(%s)" % self.masked()


@dataclass
class AccountInfo:
    auth: bool
    status: str = ""                       # "Active" | "Expired" | ...
    exp_date: Optional[int] = None         # unix ts
    max_connections: Optional[int] = None
    active_cons: Optional[int] = None
    message: str = ""
    is_trial: bool = False


@dataclass
class Category:
    category_id: str
    name: str
    kind: str                              # KIND_LIVE | KIND_VOD | "series"
    is_adult: bool = False                 # ustawia cleaner
    is_pl: bool = False                    # ustawia cleaner


@dataclass
class ServiceRef:
    stype: int                             # 4097 | 5001 | 5002 | 1
    sid: int
    tsid: int
    onid: int
    ns: int

    def base(self) -> str:
        return "%d:0:1:%x:%x:%x:%x:0:0:0" % (self.stype, self.sid, self.tsid, self.onid, self.ns)

    def picon_srp(self) -> str:
        return "1_0_1_%X_%X_%X_%X_0_0_0" % (self.sid, self.tsid, self.onid, self.ns)

    def epg_ref(self) -> str:
        return self.base() + ":http%3a//plmaker"


@dataclass(repr=False)
class Channel:
    # --- z providera ---
    name: str                              # surowa nazwa od dostawcy
    stream_url: str = field(default="", repr=False)   # pelny URL (MOZE zawierac login/haslo) - nigdy do logow
    stream_id: Optional[int] = None
    source_kind: str = KIND_LIVE
    epg_id: str = ""
    logo_url: str = ""
    group: str = ""
    group_id: str = ""
    order: int = 0
    added: int = 0
    custom_sid: str = ""
    tv_archive: int = 0
    container_ext: str = ""
    is_radio: bool = False
    # --- VOD / odcinki ---
    year: Optional[int] = None
    series_id: Optional[int] = None
    series_name: str = ""
    season: Optional[int] = None
    episode: Optional[int] = None
    # --- uzupelnia cleaner ---
    clean_name: str = ""
    norm_key: str = ""
    alias_key: str = ""
    country: str = ""
    quality: str = ""
    category: str = ""
    is_adult: bool = False
    is_ppv: bool = False
    is_no_event: bool = False
    is_marker: bool = False
    # --- uzupelnia bouquet / epg ---
    ref: Optional[ServiceRef] = None
    epg_ids: Dict[str, str] = field(default_factory=dict)
    # 2.0 (§17.8): "EPG i logo z innego kanalu" - referencja uslugi dawcy (np. satelitarnej); kanal dostaje jej
    # identyfikatory (sid/tsid/onid/ns), wiec Enigma pokazuje program i logo dawcy (overrides.json "ref_from")
    ref_from: str = ""

    def __repr__(self) -> str:
        return "Channel(%r, id=%s, %s)" % (self.name, self.stream_id, self.source_kind)


@dataclass
class SeriesInfo:                          # pozycja z get_series (bez odcinkow)
    series_id: int
    name: str
    group: str = ""
    group_id: str = ""
    added: int = 0
    cover: str = ""
    year: Optional[int] = None
    clean_name: str = ""
    is_adult: bool = False
    is_pl: bool = False


@dataclass
class Marker:                              # separator w bukiecie (#SERVICE 1:64:...)
    text: str


Entry = Union[Channel, Marker]


@dataclass
class BouquetPlan:
    key: str
    title: str
    kind: str                              # "live" | "vod" | "series"
    entries: List[Entry] = field(default_factory=list)
    service_type: int = 5002


@dataclass
class Progress:
    stage: str
    done: int = 0
    total: int = 0                         # 0 = nieznane
    text: str = ""                         # po polsku, BEZ sekretow


@dataclass
class PreviewDiff:
    added_bouquets: List[str]
    removed_bouquets: List[str]
    changed: Dict[str, Dict[str, List[str]]]
    unchanged: List[str]


@dataclass
class BuildResult:
    ok: bool
    plans: List[BouquetPlan] = field(default_factory=list)
    stats: Dict[str, int] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    files_written: List[str] = field(default_factory=list)
    files_removed: List[str] = field(default_factory=list)
    backup_dir: str = ""
    preview: Optional[PreviewDiff] = None
    changed: bool = False
    error: str = ""
    # 1.1.2 (UX_SPEC §13a): kanaly live dostawcy, ktore nie trafily do bukietow - {powod: liczba};
    # klucze i etykiety: cleaner.EXCLUDED_REASON_KEYS / EXCLUDED_REASON_LABELS
    excluded_reasons: Dict[str, int] = field(default_factory=dict)


# ---------------------------------------------------------------- Selection (selection.json, UX_SPEC 6.2)

@dataclass
class SelItem:
    """Pozycja listy z kratkami: kategoria dostawcy (live/vod/series) albo temat (thematic)."""
    id: str
    provider_name: str = ""                # nazwa u dostawcy (live/vod/series); pusta dla tematow
    name: Optional[str] = None             # wlasna nazwa uzytkownika; None = nazwa dostawcy / tematu
    on: bool = False
    new: bool = False                      # znacznik NOWA (znika przy pierwszym zapisie listy)
    missing_since: Optional[int] = None    # unix ts: od kiedy dostawca nie podaje tej kategorii
    sig: List[str] = field(default_factory=list)   # do SIG_MAX kluczy kanalow (tylko live)


@dataclass
class SelGroup:
    items: List[SelItem] = field(default_factory=list)   # kolejnosc = kolejnosc bukietow
    known: List[str] = field(default_factory=list)       # ID kiedykolwiek widziane u dostawcy
    custom_order: bool = False
    preselect_pending: bool = False        # vod/series po migracji z pusta lista ID
    ppv_pending: bool = False              # przy pierwszym reconcile zaznacz kategorie PPV
    all_off: bool = False                  # pierwszy reconcile dodaje wszystko odznaczone
    preselect_mode: str = "pl"             # dla preselect_pending: "pl" = polskie, "all" = wszystkie (bez 18+)
    reorder_pending: bool = False          # tematy: jednorazowo ulozyc bouquets.tv wg kolejnosci listy (migracja/reset)
    provider: str = ""                     # skrot serwera dostawcy, z ktorym uzgodniono liste ("" = nieznany)

    def by_id(self) -> Dict[str, SelItem]:
        return {it.id: it for it in self.items}

    def selected_ids(self) -> List[str]:
        """ID zaznaczonych pozycji w kolejnosci listy (bez kategorii 'brak u dostawcy')."""
        return [it.id for it in self.items if it.on and it.missing_since is None]


@dataclass
class Favourites:
    on: bool = False
    name: str = FAVOURITES_DEFAULT_NAME
    position: str = "top"                  # "top" | "bottom" (wzgledem bukietow PLMaker)
    keys: List[str] = field(default_factory=list)   # klucze kanalow (alias_key albo norm_key)


@dataclass
class Foreign:
    """Kanaly zagraniczne (UX_SPEC §15.5): wybor niezalezny od filtra "tylko polskie".

    countries - kody krajow ("FR", "IT", "UK"...), categories - ID kategorii dostawcy,
    keys - klucze pojedynczych kanalow (jak w ulubionych)."""
    countries: List[str] = field(default_factory=list)
    categories: List[str] = field(default_factory=list)
    keys: List[str] = field(default_factory=list)

    def empty(self) -> bool:
        return not (self.countries or self.categories or self.keys)


def _default_thematic() -> "SelGroup":
    return SelGroup(items=[SelItem(id=k, on=k not in THEMATIC_OFF_BY_DEFAULT) for k in THEMATIC_KEYS])


@dataclass
class Selection:
    live: SelGroup = field(default_factory=SelGroup)
    thematic: SelGroup = field(default_factory=_default_thematic)
    vod: SelGroup = field(default_factory=SelGroup)
    series: SelGroup = field(default_factory=SelGroup)
    regional: List[str] = field(default_factory=lambda: list(REGIONAL_KEYS))
    favourites: Favourites = field(default_factory=Favourites)
    foreign: Foreign = field(default_factory=Foreign)
    # 2.0 (§17.4): odtwarzacz per bukiet {klucz planu bukietu: typ uslugi 5002/4097/5001/1}; brak = globalny
    players: Dict[str, int] = field(default_factory=dict)

    def group(self, kind: str) -> SelGroup:
        if kind not in ("live", "thematic", "vod", "series"):
            raise ValueError("nieznany rodzaj listy: %r" % (kind,))
        return getattr(self, kind)


@dataclass
class ReconcileReport:
    """Wynik selection.reconcile. Pozycje to nazwy u dostawcy (do podgladu i komunikatow)."""
    added: List[str] = field(default_factory=list)                 # nowe kategorie (z flaga NOWA)
    renamed: List[Tuple[str, str]] = field(default_factory=list)   # (stara, nowa) - wybor przeniesiony
    missing: List[str] = field(default_factory=list)               # zaznaczone, ktore wlasnie zniknely
    removed: List[str] = field(default_factory=list)               # usuniete z listy

    def changed(self) -> bool:
        return bool(self.added or self.renamed or self.missing or self.removed)


# ---------------------------------------------------------------- Options

LIST_FIELDS = ()                        # 1.1: listy (miasta, ulubione, kategorie) sa w Selection


def split_list(value) -> List[str]:
    """'a, b,,c' -> ['a','b','c']; lista -> obciete, bez pustych."""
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


NAME_STRIP_MAX = 10


def _hm(value, default: List[int]) -> List[int]:
    """[h, m] z listy/krotki albo 'HH:MM'; smieci lub wartosci spoza zakresu -> default."""
    if isinstance(value, str) and ":" in value:
        value = value.split(":", 1)
    try:
        h, m = int(value[0]), int(value[1])
    except (TypeError, ValueError, IndexError):
        return list(default)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return list(default)
    return [h, m]


def clamp_strip(value) -> int:
    """Liczba znakow do uciecia z nazwy: int w zakresie 0..NAME_STRIP_MAX (smieci -> 0)."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, min(NAME_STRIP_MAX, n))


@dataclass
class Options:  # plaskie odbicie config.plugins.plmaker.* (SPEC sekcja 3)
    # --- Zrodlo ---
    source_name: str = "IPTV"
    user_agent: str = "VLC/3.0.21 LibVLC/3.0.21"
    stream_format: str = "ts"
    timeout_connect: int = 10
    timeout_read: int = 30
    retries: int = 2
    verify_ssl: bool = True
    # --- Kanaly ---
    service_type_live: int = 5002
    only_pl: bool = True                   # UI: "Kanaly z innych krajow": pomin (True) / zostaw (False)
    extra_countries: str = ""
    # UI: "Wersje kanalu" (§14.6): order = wg kolejnosci jakosci (quality_order), auto_test = wg testu
    # strumieni (potem kolejnosc), keep_all = wszystkie; hd_first/uhd_first/raw_first = wartosci 1.1 (migracja)
    quality_pref: str = "order"
    quality_order: str = "FHD,HD,UHD,SD,RAW"   # kolejnosc preferencji jakosci (lista przesuwana)
    stream_test: bool = False              # §14.6: test strumieni w tle po aktualizacji
    stream_test_max: int = 30              # najwyzej tyle grup wersji na jeden test
    # --- Dodatkowe bukiety (1.2) ---
    foreign_enabled: bool = False          # §15.5 "Kanaly zagraniczne"
    foreign_split: str = "one"             # one = jeden bukiet "Zagraniczne" | country = bukiet na kraj
    live_events: bool = False              # §14.10 "Wydarzenia na zywo (PPV)"
    show_quality_suffix: bool = False      # 2.1.1: domyslnie Nie (wlasciciel)
    adult_mode: str = "skip"               # skip = "ukryte", separate = "do wyboru na listach"
    # --- Uklad bukietow (1.1) ---
    bouquet_layout: str = "provider"       # provider | thematic (migracja z 1.0: thematic)
    layout_asked: bool = False             # S20 - pytanie o uklad juz zadane
    dup_scope: str = "each"                # once | each (1.1.2: domyslnie "each" - powtorzenia tylko w bukiecie)
    new_categories: str = "notify"         # notify | add
    bouquet_name_clean: bool = True        # usuwa krajowy przedrostek z nazw kategorii dostawcy
    # --- Nazwy kanalow (live, VOD, seriale; przed czyszczeniem, EPG i piconami) ---
    name_autoclean: bool = True            # False -> clean_name = nazwa po ucieciu
    name_strip_start: int = 0              # 0..10: usun N pierwszych znakow oryginalnej nazwy
    name_strip_end: int = 0                # 0..10: usun N ostatnich znakow
    name_strip_prefixes: str = ""          # "PL ,PL|,PL:" - prefiksy usuwane bez wzgledu na wielkosc liter
    sort_live: str = "auto"                # auto | provider | alpha | canonical ("najpierw najpopularniejsze");
    #                                        auto = provider przy ukladzie dostawcy, canonical przy tematycznym
    markers_enabled: bool = False          # naglowki z nazwa kategorii dostawcy (uklad tematyczny)
    bouquet_prefix_on: bool = True         # 1.1.2: przelacznik "Dodawaj przedrostek do nazw bukietow"
    bouquet_prefix: str = "IPTV"           # 1.1.2: domyslnie "IPTV" (zmienia D2)
    bouquet_position: str = "bottom"
    use_custom_sid: bool = False
    # --- VOD ---
    vod_enabled: bool = False
    vod_limit: int = 500
    vod_sort: str = "added"
    vod_dedup: bool = True
    service_type_vod: int = 5002
    # --- Seriale ---
    series_enabled: bool = False
    series_mode: str = "per_category"
    series_limit: int = 1000
    series_max: int = 100
    series_sort: str = "alpha"
    service_type_series: int = 5002
    series_threads: int = 4
    series_pause_ms: int = 250
    # --- Cache ---
    cache_dir: str = "auto"
    cache_ttl_h: int = 24
    # --- EPG ---
    epg_enabled: bool = True
    epg_main: bool = True
    epg_backup: bool = True
    epg_provider: bool = False
    epg_openepg1: bool = False             # 1.1.2 (§15.4): open-epg.com poland1 - awaryjne, domyslnie wyl.
    epg_openepg2: bool = False             # 1.1.2 (§15.4): open-epg.com poland2 - awaryjne, domyslnie wyl.
    epg_order: str = ""                    # 1.1.2: kolejnosc zrodel (klucze po przecinku); "" = domyslna
    epg_ovh: bool = False                  # §12 D18: epg.ovh - tylko po recznym wlaczeniu
    epg_priority: str = "auto"             # §12 S8: auto | pl | provider
    blacklist: str = ""                    # 2.0 (§17.7): slowa/kategorie do ukrycia, po przecinku
    # --- PLMaker Player (2.0, §16-§17; strona S21) ---
    watchdog_enabled: bool = True          # §17.1: ponowne uruchomienie zamrozonego obrazu
    watchdog_seconds: int = 10
    watchdog_first_delay: int = 10         # 2.0: pierwsza proba po urwaniu kanalu (panel zwalnia polaczenie)
    watchdog_max_minutes: int = 5          # 2.0: jak dlugo wznawiac urwany kanal
    watchdog_check_cons: bool = True       # przed proba (konto z 1 polaczeniem) pytaj panel o active_cons
    bouquet_resume: bool = True            # §17.9: wznawianie filmow z listy kanalow
    expiry_warn_days: int = 7              # §17.3: 0 = bez ostrzezenia
    player_cache_h: int = 12               # §17.5
    download_path: str = "/media/hdd/movie"
    download_max_kbps: int = 4096          # §17.10: 0 = bez limitu
    player_posters: bool = True            # okladka tylko w szczegolach
    epg_fuzzy: bool = True
    epg_autoselect: bool = True
    epg_schedule: str = "daily"            # after_update | daily | epgimport (1.1.2: domyslnie daily 05:00)
    epg_time: List[int] = field(default_factory=lambda: [5, 0])
    # --- Picony ---
    picons_enabled: bool = True
    picons_path: str = "/media/hdd/picon"
    picons_source: str = "pl_fallback"     # 1.2 (§12): provider | pl_first | pl_fallback (S13 "Skad brac logo")
    picons_mode: str = "srp"
    picons_overwrite: bool = False
    picons_threads: int = 6
    picons_scale: bool = True
    picons_size: str = "220x132"
    picons_max_kb: int = 500
    # --- Auto-aktualizacja ---
    auto_update: bool = True               # 1.1.2: domyslnie wlaczona, codziennie 04:30
    auto_mode: str = "time"
    auto_time: List[int] = field(default_factory=lambda: [4, 30])
    auto_interval_h: int = 24
    auto_missed: bool = True
    auto_boot_delay: int = 120
    auto_notify: bool = True
    # --- 2.0: osobne odswiezanie filmow i seriali (biblioteka Playera + bukiety trybu zgodnosci) ---
    media_auto: str = "daily"              # "daily" (o media_auto_time) | "12" (co 12 h) | "off"
    media_auto_time: List[int] = field(default_factory=lambda: [3, 30])
    # --- Zaawansowane ---
    preview_before_apply: bool = True
    backups_keep: int = 5
    log_level: str = "info"
    show_in_extensions: bool = True
    show_in_setup: bool = False
    # --- Aktualizacja wtyczki (updater.py) ---
    update_check: bool = True
    update_beta: bool = False
    # --- Funkcje eksperymentalne (strona SX) - wszystkie domyslnie WYLACZONE. Sekrety (klucze, tokeny, hasla,
    #     PIN-y) NIE sa tutaj: extras.json / sources_backup.json / state.json (0600). ---
    relay_enabled: bool = False
    relay_port: int = 8765
    relay_buffer_mb: int = 24
    relay_prefill_s: int = 4
    relay_give_up_s: int = 90
    failover_enabled: bool = False
    failover_retries: int = 2
    parental_enabled: bool = False
    parental_lock_adult: bool = True
    parental_use_enigma: bool = True
    epg_catchup_enabled: bool = False
    recorder_enabled: bool = False
    recorder_backend: str = "auto"
    recorder_path: str = ""
    recorder_pad_before: int = 2
    recorder_pad_after: int = 5
    episodes_notify: bool = False
    feed_enabled: bool = False
    subs_enabled: bool = False
    subs_lang: str = "pl"
    subs_fallback_en: bool = True
    speedtest_enabled: bool = False
    speedtest_vpn_hint: bool = False
    # --- Wersja konfiguracji ---
    config_version: int = CONFIG_VERSION

    def __post_init__(self) -> None:
        # listy z configu moga przyjsc jako "a, b" - normalizacja do List[str]
        for name in LIST_FIELDS:
            setattr(self, name, split_list(getattr(self, name)))
        self.auto_time = _hm(self.auto_time, [4, 30])
        self.media_auto_time = _hm(self.media_auto_time, [3, 30])
        self.epg_time = _hm(self.epg_time, [5, 0])
        for name in ("name_strip_start", "name_strip_end"):
            setattr(self, name, clamp_strip(getattr(self, name)))
        if self.name_strip_prefixes is None:
            self.name_strip_prefixes = ""

    @classmethod
    def defaults(cls) -> "Options":
        return cls()

    @classmethod
    def field_names(cls) -> List[str]:
        return [f.name for f in fields(cls)]

    @classmethod
    def from_dict(cls, data: dict) -> "Options":
        """Tworzy Options z dict; nieznane klucze ignoruje, brakujace = domyslne."""
        names = set(cls.field_names())
        return cls(**{k: v for k, v in (data or {}).items() if k in names})

    @property
    def cache_ttl_seconds(self) -> int:
        return max(1, int(self.cache_ttl_h)) * 3600
