# -*- coding: utf-8 -*-
# PLMaker - ustawienia: config.plugins.plmaker.*, sources.json (0600), stan i korekty, migracja 1.0 -> 1.1,
# deklaracja stron ustawien (PAGES) z tekstami UI, eksport/import konfiguracji, channels_index.json.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Sekrety (link, login, haslo) NIE trafiaja do /etc/enigma2/settings - sa tylko w sources.json (0600).
from __future__ import annotations

import dataclasses
import json
import os
import time
from typing import Callable, Dict, List, Optional, Tuple

from . import compat, log, migrate_brand
from .model import (CONFIG_VERSION, PRODUCT_NAME, REGIONAL_KEYS, Favourites, Options, SelItem, SourceConfig,
                    clamp_strip)

SOURCES_PATH = "/etc/enigma2/plmaker/sources.json"   # przez compat.path
OVERRIDES_PATH = "/etc/enigma2/plmaker/overrides.json"
STATE_PATH = "/etc/enigma2/plmaker/state.json"
CHANNELS_INDEX_PATH = "/etc/enigma2/plmaker/channels_index.json"
MIGRATION_BACKUP_PATH = "/etc/enigma2/plmaker/migration_1_0.txt"
BEFORE_IMPORT_PATH = "/etc/enigma2/plmaker/before_import.json"
ENIGMA_SETTINGS_PATH = "/etc/enigma2/settings"
CONFIG_PREFIX = "config.plugins.plmaker."

_SOURCES_VERSION = 1
CHANNELS_INDEX_VERSION = 1
EXPORT_FORMAT = "plmaker-config"
EXPORT_VERSION = 1

_log = log.get_logger(__name__)

# ---------------------------------------------------------------------------
# Wybory dla ConfigSelection (klucz, etykieta po polsku) - teksty wg UX_SPEC 4 i 5.2
# ---------------------------------------------------------------------------
CHOICES = {
    # S4
    # §14.6: najlepsza wersja wg kolejnosci jakosci (Wiecej opcji -> Kolejnosc jakosci) albo wg testu strumieni;
    # hd_first/uhd_first/raw_first z 1.1 zostaja jako wartosci rozpoznawane (migracja zamienia je na kolejnosc)
    "quality_pref": [
        ("order", "tylko najlepsza – wg kolejności jakości (zalecane)"),
        ("auto_test", "tylko najlepsza – automatycznie wg testu strumieni"),
        ("keep_all", "wszystkie wersje"),
        ("hd_first", "tylko najlepsza – stabilna HD (jak w 1.1)"),
        ("uhd_first", "tylko najlepsza – najwyższa rozdzielczość (jak w 1.1)"),
        ("raw_first", "tylko najlepsza – oryginalny sygnał RAW (jak w 1.1)"),
    ],
    "foreign_split": [("one", "jeden bukiet „Zagraniczne”"), ("country", "osobny bukiet dla każdego kraju")],
    "epg_priority": [("auto", "automatycznie (zalecane)"), ("pl", "polskie źródła najpierw"),
                     ("provider", "dostawca najpierw")],
    "auto_update_ui": [
        ("off", "wyłączona"),
        ("daily", "codziennie o godzinie"),
        ("6", "co 6 h"),
        ("12", "co 12 h"),
        ("24", "co 24 h"),
        ("48", "co 48 h"),
    ],
    # S8
    "epg_schedule": [
        ("after_update", "po każdej aktualizacji kanałów"),
        ("daily", "codziennie o godzinie"),
        ("epgimport", "tylko według ustawień EPGImport"),
    ],
    # S9
    "vod_sort": [("added", "najnowsze najpierw"), ("alpha", "alfabetycznie")],
    "series_mode": [("per_category", "jeden bukiet na kategorię"),
                    ("per_series", "osobny bukiet dla każdego serialu")],
    "series_sort": [("alpha", "alfabetycznie"), ("added", "najnowsze najpierw")],
    # S10
    "bouquet_layout": [("provider", "jak u dostawcy"), ("thematic", "tematycznie (%s)" % PRODUCT_NAME)],
    "new_categories": [("notify", "dodawaj odznaczone i daj znać"), ("add", "dodawaj od razu zaznaczone")],
    "dup_scope": [("once", "tylko raz – w pierwszym bukiecie (kanał może zniknąć z innych)"),
                  ("each", "w każdym bukiecie")],
    "sort_live": [("auto", "automatycznie – jak u dostawcy albo wg popularności przy układzie tematycznym"),
                  ("provider", "jak u dostawcy"), ("alpha", "alfabetycznie"),
                  ("canonical", "najpierw najpopularniejsze")],
    "adult_mode": [("skip", "ukryte"), ("separate", "do wyboru na listach")],
    "bouquet_position": [("bottom", "na końcu"), ("top", "na początku")],
    # S12 (wartosci z Selection.favourites)
    "fav_position": [("top", "na początku bukietów %s" % PRODUCT_NAME), ("bottom", "na końcu")],
    # S14
    "stream_format": [("ts", "MPEG-TS"), ("m3u8", "HLS")],
    "picons_source": [("provider", "tylko od dostawcy"),
                      ("pl_first", "najpierw najlepsze polskie, potem dostawca"),
                      ("pl_fallback", "dostawca, a gdy logo brak lub złe – najlepsze polskie (zalecane)")],
    "picons_mode": [("srp", "po ID kanału (SRP)"), ("snp", "po nazwie (SNP)"), ("both", "oba (SRP i SNP)")],
    "picons_size": [("220x132", "220x132"), ("400x240", "400x240")],
    "log_level": [("info", "Nie"), ("debug", "Tak")],
    # ukryte za "Automatyczna aktualizacja" (6.4)
    "auto_mode": [("time", "o stałej godzinie"), ("interval", "co określony czas")],
    "auto_interval_h": [("6", "co 6 godzin"), ("12", "co 12 godzin"), ("24", "co 24 godziny"),
                        ("48", "co 48 godzin")],
    # 2.0: filmy i seriale
    "media_auto": [("daily", "codziennie o godzinie"), ("12", "co 12 h"), ("off", "wyłączone")],
    # funkcje eksperymentalne (SX)
    "recorder_backend": [("auto", "automatycznie"), ("native", "nagrywanie Enigmy (timer)"),
                         ("plmaker", "własny zapis PLMaker")],
    "subs_lang": [("pl", "polski"), ("en", "angielski"), ("de", "niemiecki"), ("uk", "ukraiński"),
                  ("cs", "czeski"), ("sk", "słowacki"), ("fr", "francuski"), ("es", "hiszpański"),
                  ("it", "włoski"), ("ru", "rosyjski")],
}
# ucinanie N znakow z poczatku / konca nazwy (0..10) - S11
_STRIP_CHOICES = [("0", "nie usuwaj")] + [(str(i), str(i)) for i in range(1, 11)]
CHOICES["name_strip_start"] = list(_STRIP_CHOICES)
CHOICES["name_strip_end"] = list(_STRIP_CHOICES)

# Wybory pol legacy (tylko do odczytu przez migracje; poza UI)
_LEGACY_CHOICES = {
    "ppv_mode": [("skip", "pomiń"), ("separate", "osobny bukiet")],
    "regional_mode": [("all", "wszystkie"), ("selected", "tylko wybrane miasta"), ("none", "żadne")],
}

# Przelaczniki z wlasnymi napisami zamiast Tak/Nie: klucz -> {False: ..., True: ...}
BOOL_LABELS = {
    "only_pl": {True: "pomiń", False: "zostaw"},
    # 2.0 (zrzuty z dekodera): pelne slowa zamiast skrotow "Wł./Wył." - tak samo jak w podsumowaniach wierszy
    "epg_enabled": {True: "włączony", False: "wyłączony"},
    "vod_enabled": {True: "włączone", False: "wyłączone"},
    "series_enabled": {True: "włączone", False: "wyłączone"},
    "vod_dedup": {True: "zostaw najlepszą", False: "zostaw wszystkie"},
    "fav_on": {True: "włączony", False: "wyłączony"},
}

# Odtwarzacze (typ uslugi) - etykiety S14
STYPE_LABELS = {
    5002: "5002 – exteplayer3 (zalecany)",
    4097: "4097 – gstreamer",
    5001: "5001 – gstplayer",
    1: "1 – DVB",
}

SERVICE_TYPE_KEYS = ("service_type_live", "service_type_vod", "service_type_series")

# Klucze z wartosciami listowymi (Text po przecinku w configu) - w 1.1 tylko legacy
LIST_KEYS = ("favourites", "regional_list", "vod_categories", "series_categories")

# Definicje: klucz -> (rodzaj, domyslna, parametry)
#   rodzaj: text | yesno | int | select | stype | clock
_DEFS = [
    # Zrodlo
    ("source_name", "text", "IPTV", None),
    ("user_agent", "text", "VLC/3.0.21 LibVLC/3.0.21", None),
    ("stream_format", "select", "ts", None),
    ("timeout_connect", "int", 10, (3, 60)),
    ("timeout_read", "int", 30, (5, 600)),
    ("retries", "int", 2, (0, 5)),
    ("verify_ssl", "yesno", True, None),
    # Kanaly
    ("service_type_live", "stype", 5002, None),
    ("only_pl", "yesno", True, None),
    ("extra_countries", "text", "", None),
    ("quality_pref", "select", "order", None),
    ("quality_order", "text", "FHD,HD,UHD,SD,RAW", None),
    ("stream_test", "yesno", False, None),
    ("stream_test_max", "int", 30, (5, 200)),
    ("foreign_enabled", "yesno", False, None),
    ("foreign_split", "select", "one", None),
    ("live_events", "yesno", False, None),
    ("show_quality_suffix", "yesno", False, None),
    ("adult_mode", "select", "skip", None),
    # Uklad bukietow (1.1)
    ("bouquet_layout", "select", "provider", None),
    ("layout_asked", "yesno", False, None),
    ("dup_scope", "select", "each", None),
    ("new_categories", "select", "notify", None),
    ("bouquet_name_clean", "yesno", True, None),
    # Nazwy kanalow
    ("name_autoclean", "yesno", True, None),
    ("name_strip_start", "select", "0", None),
    ("name_strip_end", "select", "0", None),
    ("name_strip_prefixes", "text", "", None),
    ("sort_live", "select", "auto", None),
    ("markers_enabled", "yesno", False, None),
    ("bouquet_prefix_on", "yesno", True, None),
    ("bouquet_prefix", "text", "IPTV", None),
    ("bouquet_position", "select", "bottom", None),
    ("use_custom_sid", "yesno", False, None),
    # VOD
    ("vod_enabled", "yesno", False, None),
    ("vod_limit", "int", 500, (50, 5000)),
    ("vod_sort", "select", "added", None),
    ("vod_dedup", "yesno", True, None),
    ("service_type_vod", "stype", 5002, None),
    # Seriale
    ("series_enabled", "yesno", False, None),
    ("series_mode", "select", "per_category", None),
    ("series_limit", "int", 1000, (100, 10000)),
    ("series_max", "int", 100, (10, 1000)),
    ("series_sort", "select", "alpha", None),
    ("service_type_series", "stype", 5002, None),
    ("series_threads", "int", 4, (1, 8)),
    ("series_pause_ms", "int", 250, (0, 5000)),
    # Cache
    ("cache_dir", "text", "auto", None),
    ("cache_ttl_h", "int", 24, (1, 168)),
    # EPG
    ("epg_enabled", "yesno", True, None),
    ("epg_main", "yesno", True, None),
    ("epg_backup", "yesno", True, None),
    ("epg_provider", "yesno", False, None),
    ("epg_openepg1", "yesno", False, None),
    ("epg_openepg2", "yesno", False, None),
    ("epg_order", "text", "", None),
    ("epg_ovh", "yesno", False, None),
    ("epg_priority", "select", "auto", None),
    ("blacklist", "text", "", None),
    # PLMaker Player (S21)
    ("player_posters", "yesno", True, None),
    ("player_cache_h", "int", 12, (1, 336)),
    ("bouquet_resume", "yesno", True, None),
    ("watchdog_enabled", "yesno", True, None),
    ("watchdog_seconds", "int", 10, (2, 120)),
    ("watchdog_first_delay", "int", 10, (0, 60)),    # 0 = od razu (jak przelaczenie kanalu)
    ("watchdog_max_minutes", "int", 5, (1, 30)),
    ("watchdog_check_cons", "yesno", True, None),
    ("download_path", "text", "/media/hdd/movie", None),
    ("download_max_kbps", "int", 4096, (0, 100000)),
    ("expiry_warn_days", "int", 7, (0, 60)),
    ("epg_fuzzy", "yesno", True, None),
    ("epg_autoselect", "yesno", True, None),
    ("epg_schedule", "select", "daily", None),
    ("epg_time", "clock", [5, 0], None),
    # Picony
    ("picons_enabled", "yesno", True, None),
    ("picons_path", "text", "/media/hdd/picon", None),
    ("picons_source", "select", "pl_fallback", None),
    ("picons_mode", "select", "srp", None),
    ("picons_overwrite", "yesno", False, None),
    ("picons_threads", "int", 6, (1, 16)),
    ("picons_scale", "yesno", True, None),
    ("picons_size", "select", "220x132", None),
    ("picons_max_kb", "int", 500, (50, 5000)),
    # Auto-aktualizacja
    ("auto_update", "yesno", True, None),
    ("auto_mode", "select", "time", None),
    ("auto_time", "clock", [4, 30], None),
    ("auto_interval_h", "select", "24", None),
    ("auto_missed", "yesno", True, None),
    ("auto_boot_delay", "int", 120, (30, 3600)),
    ("auto_notify", "yesno", True, None),
    # 2.0: filmy i seriale - osobny harmonogram (biblioteka Playera i bukiety trybu zgodnosci)
    ("media_auto", "select", "daily", None),
    ("media_auto_time", "clock", [3, 30], None),
    # Zaawansowane
    ("preview_before_apply", "yesno", True, None),
    ("backups_keep", "int", 5, (1, 30)),
    ("log_level", "select", "info", None),
    ("show_in_extensions", "yesno", True, None),
    ("show_in_setup", "yesno", False, None),
    # Aktualizacja wtyczki (updater.py)
    ("update_check", "yesno", True, None),
    ("update_beta", "yesno", False, None),
    # Funkcje eksperymentalne (strona SX) - wszystkie domyslnie wylaczone; sekrety poza /etc/enigma2/settings
    ("relay_enabled", "yesno", False, None),
    ("relay_port", "int", 8765, (1024, 65535)),
    ("relay_buffer_mb", "int", 24, (4, 128)),
    ("relay_prefill_s", "int", 4, (0, 30)),
    ("relay_give_up_s", "int", 90, (20, 600)),
    ("failover_enabled", "yesno", False, None),
    ("failover_retries", "int", 2, (1, 10)),
    ("parental_enabled", "yesno", False, None),
    ("parental_lock_adult", "yesno", True, None),
    ("parental_use_enigma", "yesno", True, None),
    ("epg_catchup_enabled", "yesno", False, None),
    ("recorder_enabled", "yesno", False, None),
    ("recorder_backend", "select", "auto", None),
    ("recorder_path", "text", "", None),
    ("recorder_pad_before", "int", 2, (0, 30)),
    ("recorder_pad_after", "int", 5, (0, 60)),
    ("episodes_notify", "yesno", False, None),
    ("feed_enabled", "yesno", False, None),
    ("subs_enabled", "yesno", False, None),
    ("subs_lang", "select", "pl", None),
    ("subs_fallback_en", "yesno", True, None),
    ("speedtest_enabled", "yesno", False, None),
    ("speedtest_vpn_hint", "yesno", False, None),
    # Wersja konfiguracji: domyslnie 1 (= 1.0.x, bo Enigma nie zapisuje wartosci domyslnych);
    # migrate() ustawia CONFIG_VERSION
    ("config_version", "int", 1, (0, 99)),
]

# Pola legacy 1.0 (UX_SPEC 6.1): ukryte, czytane tylko przez migracje, po niej przywracane do domyslnych.
# Domyslne = domyslne z 1.0. Do usuniecia w 1.2.
_LEGACY_DEFS = [
    ("live_enabled", "yesno", True, None),
    ("ppv_mode", "select", "skip", None),
    ("regional_mode", "select", "all", None),
    ("regional_list", "text", "", None),
    ("favourites", "text", "", None),
    ("favourites_default", "yesno", True, None),
    ("radio_enabled", "yesno", True, None),
    ("holiday_enabled", "yesno", True, None),
    ("vod_only_pl", "yesno", True, None),
    ("series_only_pl", "yesno", True, None),
    ("vod_categories", "text", "", None),
    ("series_categories", "text", "", None),
    ("epg_run_after_update", "yesno", True, None),
]

CONFIG_KEYS = tuple(d[0] for d in _DEFS)                 # = pola Options
LEGACY_KEYS = tuple(d[0] for d in _LEGACY_DEFS)
ALL_CONFIG_KEYS = CONFIG_KEYS + LEGACY_KEYS
_DEF_BY_KEY = {d[0]: d for d in _DEFS + _LEGACY_DEFS}

# Domyslne 1.0, ktore w 1.1 sie zmienily (migracja zapisuje jawnie stara wartosc)
OLD_DEFAULTS_1_0 = {"bouquet_prefix": migrate_brand.LEGACY_NAME, "show_quality_suffix": False,
                    "sort_live": "canonical", "quality_pref": "hd_first"}

# Nigdy nie eksportowane / importowane (sekrety i stan wewnetrzny)
_EXPORT_EXCLUDE = ("source_name", "config_version", "layout_asked")


# ---------------------------------------------------------------------------
# Teksty UI (UX_SPEC 1 i 4): etykiety i opisy w dolnym pasku
# ---------------------------------------------------------------------------
LABELS = {
    # S4 Ustawienia
    "open_provider": "Dostawca ›",
    "open_live": "Bukiety kanałów ›",
    "quality_pref": "Wersje kanału",
    "show_quality_suffix": "Dopisuj jakość do nazwy",
    "open_regional": "Kanały regionalne TVP3 ›",
    "open_epg": "Program TV (EPG) ›",
    "open_vod": "Filmy i seriale w bukietach (tryb zgodności) ›",
    "auto_update_ui": "Automatyczna aktualizacja kanałów",
    "auto_time": "Godzina aktualizacji kanałów",
    "media_auto": "Odświeżanie filmów i seriali",
    "media_auto_time": "Godzina odświeżania filmów i seriali",
    "open_watchdog": "Pilnowanie obrazu (watchdog) ›",
    "open_more": "Więcej opcji ›",
    "open_advanced": "Zaawansowane ›",
    # S5 Dostawca
    "source_link": "Link do listy",
    "source_username": "Login",
    "source_password": "Hasło",
    "account_status": "Stan konta",
    # S8 Program TV
    "epg_enabled": "Program TV (EPG)",
    "open_epg_sources": "Źródła programu TV ›",
    "epg_schedule": "Kiedy pobierać program TV",
    "epg_time": "Godzina pobierania programu",
    "epg_coverage": "Pokrycie",
    "epg_priority": "Kolejność źródeł",
    "epg_ovh": "epg.ovh – polski program (drugie)",
    # S8a Zrodla programu TV (lista z kratkami)
    "epg_main": "iptv-epg.org – polski program (główne)",
    "epg_backup": "epgshare01 – polski program (zapasowe)",
    "epg_provider": "Od dostawcy",
    "epg_openepg1": "open-epg.com – Polska 1 (awaryjne)",
    "epg_openepg2": "open-epg.com – Polska 2 (awaryjne)",
    # S9 Filmy i seriale
    "vod_enabled": "Filmy jako kanały w bukietach (tryb zgodności)",
    "open_vod_categories": "Kategorie filmów ›",
    "vod_sort": "Kolejność filmów",
    "vod_limit": "Limit filmów w bukiecie",
    "vod_dedup": "Ten sam film w kilku wersjach",
    "series_enabled": "Seriale jako kanały w bukietach (tryb zgodności)",
    "open_series_categories": "Kategorie seriali ›",
    "series_mode": "Seriale w bukietach",
    "series_sort": "Kolejność seriali",
    "series_max": "Limit seriali na aktualizację",
    "series_limit": "Limit odcinków w bukiecie",
    "open_player_settings": "PLMaker Player ›",
    # S21 PLMaker Player
    "player_posters": "Okładki w szczegółach",
    "player_cache_h": "Odświeżanie list filmów (godz.)",
    "bouquet_resume": "Wznawiaj filmy z listy kanałów",
    # S22 Pilnowanie obrazu (watchdog)
    "watchdog_enabled": "Pilnowanie obrazu",
    "watchdog_seconds": "Uznaj za zawieszony po (s)",
    "watchdog_first_delay": "Pierwsza próba wznowienia po (s)",
    "watchdog_max_minutes": "Próbuj wznawiać przez (min)",
    "watchdog_check_cons": "Sprawdzaj wolne połączenie u dostawcy",
    "download_path": "Folder pobierania",
    "download_max_kbps": "Limit prędkości pobierania (KB/s)",
    "expiry_warn_days": "Ostrzegaj przed końcem konta (dni)",
    # S10 Wiecej opcji (grupy 2.0)
    "open_bouquet_look": "Nazwy i układ bukietów ›",
    "open_channel_rules": "Które kanały pokazywać ›",
    "open_update_opts": "Aktualizacja i menu ›",
    "bouquet_layout": "Układ bukietów",
    "bouquet_name_clean": "Porządkuj nazwy bukietów",
    "bouquet_prefix_on": "Dodawaj przedrostek do nazw bukietów",
    "bouquet_prefix": "Przedrostek nazw bukietów",
    "new_categories": "Nowe kategorie od dostawcy",
    "dup_scope": "Ten sam kanał w kilku bukietach",
    "sort_live": "Kolejność kanałów w bukiecie",
    "open_quality_order": "Kolejność jakości ›",
    "stream_test": "Test strumieni",
    "foreign_enabled": "Kanały zagraniczne",
    "open_foreign": "Wybierz kanały zagraniczne ›",
    "foreign_split": "Bukiety kanałów zagranicznych",
    "live_events": "Wydarzenia na żywo (PPV)",
    "open_blacklist": "Ukryj kanały ze słowami ›",
    "blacklist": "Ukryte słowa",
    "markers_enabled": "Nagłówki z nazwą kategorii dostawcy",
    "only_pl": "Kanały z innych krajów w wybranych bukietach",
    "adult_mode": "Treści dla dorosłych",
    "open_names": "Nazwy kanałów ›",
    "open_favourites": "Własny bukiet ulubionych ›",
    "open_picons": "Logo kanałów (picony) ›",
    "bouquet_position": "Bukiety %s na liście bukietów" % PRODUCT_NAME,
    "preview_before_apply": "Pokaż podgląd zmian przed zapisem",
    "auto_notify": "Komunikat po automatycznej aktualizacji",
    "backups_keep": "Ile kopii zapasowych trzymać",
    "show_in_extensions": "Pokaż w menu rozszerzeń",
    "show_in_setup": "Pokaż w menu głównym",
    # S11 Nazwy kanalow
    "name_autoclean": "Porządkuj nazwy kanałów",
    "name_strip_start": "Usuń znaki z początku nazwy",
    "name_strip_end": "Usuń znaki z końca nazwy",
    "name_strip_prefixes": "Usuń te początki nazw",
    # S12 Wlasny bukiet ulubionych
    "fav_on": "Własny bukiet ulubionych",
    "fav_name": "Nazwa bukietu",
    "open_fav_channels": "Wybierz kanały ›",
    "fav_position": "Położenie",
    # S13 Logo kanalow
    "picons_enabled": "Pobieraj logo kanałów",
    "picons_path": "Gdzie zapisywać logo",
    "picons_source": "Skąd brać logo",
    "picons_overwrite": "Zastępuj logo pobrane wcześniej",
    # S14 Zaawansowane
    "hdr_playback": "—— Odtwarzanie ——",
    "service_type_live": "Odtwarzacz kanałów",
    "service_type_vod": "Odtwarzacz filmów",
    "service_type_series": "Odtwarzacz seriali",
    "stream_format": "Format strumienia",
    "use_custom_sid": "Numery kanałów od dostawcy (custom_sid)",
    "hdr_channels": "—— Kanały ——",
    "extra_countries": "Dodatkowe kraje",
    "hdr_connection": "—— Połączenie ——",
    "user_agent": "Identyfikator programu (User-Agent)",
    "timeout_connect": "Czas na połączenie (s)",
    "timeout_read": "Czas na odpowiedź (s)",
    "retries": "Ponowienia po błędzie",
    "verify_ssl": "Sprawdzaj certyfikat https",
    "hdr_performance": "—— Wydajność ——",
    "series_threads": "Równoległe zapytania o seriale",
    "series_pause_ms": "Przerwa między zapytaniami (ms)",
    "picons_threads": "Równoległe pobieranie logo",
    "stream_test_max": "Test strumieni: kanałów na raz",
    "hdr_epg": "—— Program TV ——",
    "epg_fuzzy": "Dopasowuj program po podobnych nazwach",
    "epg_autoselect": "Sam włączaj źródła %s w EPGImport" % PRODUCT_NAME,
    "hdr_picons": "—— Logo ——",
    "picons_mode": "Nazwy plików logo",
    "picons_scale": "Zmniejszaj logo",
    "picons_size": "Rozmiar logo",
    "picons_max_kb": "Największe logo (kB)",
    "hdr_cache": "—— Pamięć podręczna ——",
    "cache_dir": "Katalog pamięci podręcznej",
    "cache_ttl_h": "Ważność pamięci podręcznej (h)",
    "hdr_start": "—— Start ——",
    "auto_missed": "Nadrabiaj pominiętą aktualizację",
    "auto_boot_delay": "Opóźnienie po starcie (s)",
    "hdr_diag": "—— Diagnostyka ——",
    "log_level": "Szczegółowy log",
    "hdr_plugin_update": "—— Aktualizacja wtyczki ——",
    "update_check": "Codziennie sprawdzaj nową wersję",
    "update_beta": "Proponuj wersje testowe (beta)",
    # Funkcje eksperymentalne (SX)
    "hdr_experimental": "—— Funkcje eksperymentalne ——",
    "open_experimental": "Funkcje eksperymentalne ›",
    "hdr_exp_relay": "—— Przekaźnik strumienia (bufor) ——",
    "relay_enabled": "Przekaźnik strumienia z buforem",
    "relay_port": "Port przekaźnika (lokalny)",
    "relay_buffer_mb": "Wielkość bufora (MB)",
    "relay_prefill_s": "Bufor przed startem obrazu (s)",
    "relay_give_up_s": "Czekaj na dostawcę najwyżej (s)",
    "hdr_exp_webui": "—— Panel WWW na telefonie ——",
    "webui_enabled": "Panel WWW na telefonie",
    "webui_openwebif": "Pokaż w menu OpenWebif (Dodatki)",
    "webui_port_enabled": "Osobny port panelu",
    "webui_port": "Port panelu WWW",
    "webui_pin": "Stały PIN panelu (6 cyfr)",
    "api_token": "Token API dla Home Assistant",
    "open_webui_pin": "Adres i PIN panelu ›",
    "hdr_exp_notify": "—— Powiadomienia na telefon ——",
    "notify_enabled": "Powiadomienia Telegram / Home Assistant",
    "telegram_token": "Telegram – token bota",
    "telegram_chat_id": "Telegram – ID czatu",
    "ha_webhook_url": "Home Assistant – adres webhooka",
    "notify_expiry_days": "Koniec konta – dni wcześniej (0 = nie)",
    "notify_update_failed": "Powiadom o nieudanej aktualizacji",
    "notify_watchdog": "Powiadom, gdy obraz nie wraca",
    "hdr_exp_failover": "—— Źródło zapasowe ——",
    "failover_enabled": "Źródło zapasowe",
    "open_backup_source": "Link do źródła zapasowego ›",
    "failover_retries": "Przełącz na zapas po próbach",
    "hdr_exp_parental": "—— Blokada rodzicielska ——",
    "parental_enabled": "Blokada rodzicielska",
    "open_parental_pin": "Ustaw PIN ›",
    "parental_lock_adult": "Blokuj kanały i filmy 18+",
    "open_parental_bouquets": "Zablokowane bukiety ›",
    "parental_use_enigma": "Użyj kontroli rodzicielskiej Enigmy",
    "hdr_exp_epg": "—— Archiwum i nagrywanie z programu TV ——",
    "epg_catchup_enabled": "Archiwum z programu TV (INFO → MENU)",
    "recorder_enabled": "Nagrywanie kanałów IPTV",
    "recorder_backend": "Sposób nagrywania",
    "recorder_path": "Folder nagrań (puste = folder Enigmy)",
    "recorder_pad_before": "Margines przed audycją (min)",
    "recorder_pad_after": "Margines po audycji (min)",
    "open_recordings": "Nagrania PLMaker ›",
    "hdr_exp_player": "—— Filmy i seriale ——",
    "episodes_notify": "Powiadomienia o nowych odcinkach",
    "subs_enabled": "Napisy z OpenSubtitles",
    "subs_api_key": "Klucz API OpenSubtitles",
    "tmdb_api_key": "Polskie opisy filmów (klucz TMDB)",
    "subs_lang": "Język napisów",
    "subs_fallback_en": "Angielskie, gdy brak napisów w tym języku",
    "subs_username": "Login OpenSubtitles (opcjonalnie)",
    "subs_password": "Hasło OpenSubtitles (opcjonalnie)",
    "hdr_exp_diag": "—— Diagnostyka ——",
    "speedtest_enabled": "Test prędkości serwera (Status konta)",
    "speedtest_vpn_hint": "Podpowiedź o VPN przy wolnym serwerze",
    "hdr_exp_feed": "—— Aktualizacje wtyczki ——",
    "feed_enabled": "Aktualizacje przez menedżer pakietów",
}

DESCRIPTIONS = {
    # S4
    "open_provider": "Link do listy od dostawcy i test połączenia.",
    "open_live": "Które kategorie dostawcy mają być bukietami, ich nazwy i kolejność.",
    "quality_pref": "Gdy dostawca ma ten sam kanał kilka razy (FHD, HD, 4K, RAW), zostaje jedna wersja – pierwsza "
                    "wg kolejności jakości (Więcej opcji → Które kanały pokazywać). „Wg testu”: ta, która "
                    "najlepiej działała. RAW = surowy sygnał, czasem mniej stabilny.",
    "show_quality_suffix": "Dopisuje do nazwy wybraną wersję, np. „TVN HD”, „Eleven Sports 1 4K”.",
    "open_regional": "Wybierz miasta, których TVP3 chcesz mieć na liście. Ogólnopolskie TVP 3 zostaje zawsze.",
    "open_epg": "Program telewizyjny do kanałów: źródła, pora pobierania, pokrycie.",
    "open_vod": "Tryb zgodności: filmy i seriale jako kanały w bukietach (zwykle niepotrzebne - wygodniej "
                "w PLMaker Player). Tu też ustawienia PLMaker Player.",
    "auto_update_ui": "Kanały na żywo, program TV i logo odświeżają się same, w tle. Najlepiej w nocy. "
                      "Filmy i seriale mają osobne ustawienie niżej.",
    "auto_time": "O której codziennie aktualizować kanały. Wpisz cyframi.",
    "media_auto": "Listy filmów i seriali w PLMaker Player (i bukiety filmów, jeśli je włączono) odświeżają się "
                  "same, w tle. „Wyłączone”: tylko ręcznie – menu główne → „Aktualizuj filmy i seriale”.",
    "media_auto_time": "O której codziennie odświeżać filmy i seriale. Wpisz cyframi.",
    "open_more": "Układ i nazwy bukietów, które kanały pokazywać, nazwy kanałów, własne ulubione, logo, "
                 "zachowanie aktualizacji.",
    "open_advanced": "Ustawienia techniczne. Uwaga: zmiana może popsuć odbieranie kanałów.",
    # S5
    "source_link": "OK – wpisz link od dostawcy: M3U, get.php?username=…&password=… albo adres panelu "
                   "(http://host:port). Rodzaj rozpoznamy sami. Żółty – sprawdź, niebieski – wczytaj z pliku.",
    "source_username": "OK – wpisz login. Potrzebny tylko, gdy link nie zawiera loginu.",
    "source_password": "OK – wpisz hasło. Potrzebne tylko, gdy link nie zawiera hasła. Zapisywane tylko na dekoderze, "
                       "w chronionym pliku.",
    "account_status": "Stan konta u dostawcy: ważność i liczba połączeń. Żółty – sprawdź teraz.",
    # S19 kreator, krok 1 (bez odwolan do zoltego - w kreatorze test jest w kroku 2)
    "link": "OK – wpisz link od dostawcy: M3U, get.php?username=…&password=… albo adres panelu "
            "(http://host:port). Rodzaj rozpoznamy sami. Niebieski – wczytaj z pliku.",
    "username": "Login od dostawcy. Potrzebny tylko, gdy link to sam adres panelu.",
    "password": "Hasło od dostawcy. Potrzebne tylko, gdy link to sam adres panelu. Zapisywane tylko na "
                "dekoderze, w chronionym pliku.",
    # S8
    "epg_enabled": "Wyłączenie usuwa źródła %s z EPGImport przy następnej aktualizacji." % PRODUCT_NAME,
    "open_epg_sources": "Skąd brać program. Wcześniejsze źródło ma pierwszeństwo.",
    "epg_schedule": "„Według ustawień EPGImport”: %s tylko przygotuje źródła, a pobieraniem zajmie się "
                    "EPGImport." % PRODUCT_NAME,
    "epg_time": "O której codziennie pobierać program TV. Nie zmienia ustawień EPGImport.",
    "epg_coverage": "Ile kanałów ma program TV. INFO – lista kanałów bez programu.",
    "epg_priority": "„Automatycznie”: polskie źródła najpierw, a kanał, który w danym źródle ma złe dane, weźmie "
                    "inne. „Dostawca najpierw”: program od dostawcy ma pierwszeństwo, gdy go podaje.",
    "epg_ovh": "Uzupełnia ok. 40 kanałów, których nie ma w iptv-epg.org. Program pobierany wprost z epg.ovh, "
               "do prywatnego użytku.",
    # S8a
    "epg_main": "Najpełniejszy polski program, aktualizowany codziennie. Zalecane.",
    "epg_backup": "Uzupełnia kanały, których brakuje w głównym źródle.",
    "epg_provider": "Program z panelu dostawcy. Bywa niepełny lub przesunięty w czasie. Uwaga: adres zawiera "
                    "Twój login i hasło, a EPGImport może zapisać go w swoim logu.",
    "epg_openepg1": "Źródło awaryjne, gdy główne nie działa. Krótszy program (1–3 dni), mniej opisów.",
    "epg_openepg2": "Drugie źródło awaryjne open-epg.com. Krótszy program (1–3 dni), bez opisów audycji.",
    # S9
    "vod_enabled": "Tryb zgodności: każdy film jako „kanał” w bukiecie – bez przewijania. Do oglądania z "
                   "przewijaniem użyj „PLMaker Player”. Uwaga: wydłuża aktualizację.",
    "open_vod_categories": "Wybierz kategorie. Nic nie zaznaczone = bez filmów.",
    "vod_sort": "Najnowsze na górze albo alfabetycznie od A do Z.",
    "vod_limit": "Jeśli kategoria ma więcej filmów, pokażemy tylko N najnowszych (albo pierwszych alfabetycznie).",
    "vod_dedup": "Gdy ten sam film jest w kilku wersjach (np. 1080p i 4K): zostaw jedną najlepszą albo pokaż "
                 "wszystkie.",
    "series_enabled": "Tryb zgodności: każdy odcinek jako „kanał” w bukiecie – bez przewijania. Seriale z "
                      "sezonami i przewijaniem są w „PLMaker Player”. Uwaga: wydłuża aktualizację.",
    "open_series_categories": "Wybierz kategorie. Nic nie zaznaczone = bez seriali.",
    "series_mode": "Jeden bukiet z odcinkami całej kategorii albo osobny bukiet dla każdego serialu.",
    "series_sort": "W jakiej kolejności ustawić seriale.",
    "series_max": "Każdy serial to osobne zapytanie do dostawcy. Np. 100 = aktualizacja trwa dłużej, ale "
                  "pobierze 100 seriali.",
    "series_limit": "Jeśli kategoria ma więcej odcinków, pokażemy tylko N pierwszych.",
    "open_player_settings": "Przeglądarka filmów i seriali z przewijaniem: wygląd, wznawianie, pobieranie.",
    "player_posters": "Pokazuj okładkę po wejściu w film lub serial. Na listach okładki nie są pobierane. „Nie” – najszybciej.",
    "player_cache_h": "Listy otwierają się od razu, a odświeżają w tle co tyle godzin.",
    "bouquet_resume": "Zapamiętuje miejsce przerwania filmu włączonego z listy kanałów i proponuje wznowienie.",
    "open_watchdog": "Gdy obraz stanie, PLMaker sam wyłączy i włączy kanał (jak przełączenie). Tu czasy prób.",
    "watchdog_enabled": "Gdy obraz kanału lub filmu stoi, PLMaker sam go wyłącza i włącza ponownie.",
    "watchdog_seconds": "Ile sekund bez ruchu obrazu, zanim uznamy go za zawieszony. Np. 10; mniej = szybciej, "
                        "ale krótka przerwa u dostawcy też uruchomi wznowienie.",
    "watchdog_first_delay": "0 = od razu, jak przełączenie kanału. Przy koncie z 1 połączeniem dostawca może "
                            "odrzucić zbyt szybką próbę – wtedy kolejne będą co 15, 20, 30 s.",
    "watchdog_max_minutes": "Przez tyle minut PLMaker próbuje wznowić urwany kanał, potem przestaje. Np. 5.",
    "watchdog_check_cons": "Konto z 1 połączeniem: przed próbą pytamy dostawcę, czy zwolnił stare połączenie. "
                           "„Nie” – próba bez pytania (szybciej).",
    "download_path": "Dysk lub pendrive na pobrane filmy, np. /media/hdd/movie.",
    "download_max_kbps": "Żeby telewizja nie zacinała się podczas pobierania. 0 = bez limitu.",
    "expiry_warn_days": "Komunikat po aktualizacji, gdy konto u dostawcy wkrótce wygaśnie. 0 = bez ostrzeżenia.",
    # S10
    "open_bouquet_look": "Układ (jak u dostawcy / tematycznie), kolejność kanałów, przedrostek „IPTV”, położenie "
                         "bukietów i nowe kategorie.",
    "open_channel_rules": "Kolejność jakości, test strumieni, kanały 18+, zagraniczne, ukrywanie po słowach, "
                          "wydarzenia PPV.",
    "open_update_opts": "Podgląd przed zapisem, komunikat po nocnej aktualizacji, liczba kopii, PLMaker w menu "
                        "dekodera.",
    "bouquet_layout": "„Jak u dostawcy”: każda kategoria dostawcy to bukiet. „Tematycznie”: %s sam układa "
                      "kanały w bukiety Sport, Informacyjne, Dzieci…" % PRODUCT_NAME,
    "bouquet_name_clean": "Usuwa „PL|” i podobne dopiski kraju z początku nazw kategorii dostawcy. "
                          "Nic więcej nie zmienia.",
    "bouquet_prefix_on": "„Tak”: przed nazwą każdego bukietu %s pojawi się przedrostek, np. „IPTV Ogólne”. "
                         "Łatwiej odróżnić bukiety IPTV od satelitarnych." % PRODUCT_NAME,
    "bouquet_prefix": "Tekst dopisywany przed nazwą każdego bukietu %s, np. „IPTV” → „IPTV SPORTOWE HD/RAW”. "
                      "Puste = bez dopisku." % PRODUCT_NAME,
    "new_categories": "„Odznaczone”: nowa kategoria pojawi się na liście bukietów jako NOWA, a Twoje bukiety się "
                      "nie zmienią. Kategoria, która tylko zmieniła nazwę, zachowa Twój wybór.",
    "dup_scope": "„W każdym bukiecie” (zalecane): kanał zostaje w każdej wybranej kategorii, w najlepszej wersji "
                 "z danego bukietu. „Tylko raz”: kanał zostaje tylko w pierwszej kategorii (według kolejności "
                 "bukietów), a bukiet, którego wszystkie kanały są już wcześniej, nie powstanie.",
    "sort_live": "„Automatycznie”: przy układzie „jak u dostawcy” kolejność dostawcy, przy tematycznym – "
                 "najpierw najpopularniejsze (TVP 1, TVP 2, TVP 3, Polsat, TVN… jak w naziemnej), reszta na końcu.",
    "open_quality_order": "Która wersja kanału wygrywa, gdy dostawca ma kilka: kolejność od najlepszej. "
                          "Domyślnie FHD > HD > 4K > SD > RAW (najwyższa dostępna bez RAW).",
    "stream_test": "Po aktualizacji sprawdzamy w tle po kilka sekund każdej wersji kanału (start i ilość danych). "
                   "Wynik działa przy „Wersje kanału: wg testu”. Uwaga: zajmuje jedno połączenie u dostawcy.",
    "foreign_enabled": "Dodatkowy bukiet z kanałami z innych krajów, np. Trace Urban (FR). Działa niezależnie "
                       "od pomijania kanałów z innych krajów.",
    "open_foreign": "Wybierz kraje, kategorie dostawcy albo pojedyncze kanały (z wyszukiwarką).",
    "foreign_split": "Wszystkie w jednym bukiecie „Zagraniczne” albo osobny bukiet dla każdego kraju.",
    "live_events": "Bukiet z samymi trwającymi i najbliższymi wydarzeniami PPV (bez „NO EVENT”). Odświeżany "
                   "przy każdej aktualizacji.",
    "open_blacklist": "Własna czarna lista: kanały i kategorie z tymi słowami znikną, np. „BACKUP”, „8K”, "
                      "„ARABIC”. Na liście zobaczysz od razu, ile kanałów ukryje.",
    "blacklist": "Słowa po przecinku, np. „BACKUP, 8K”. Wielkość liter i polskie znaki bez znaczenia.",
    "markers_enabled": "Tylko w układzie tematycznym. Wstawia w bukiecie nieklikalne wiersze z nazwą kategorii "
                       "dostawcy, np. „— SPORTOWE —”.",
    "only_pl": "Gdy w wybranej kategorii trafi się np. kanał niemiecki, %s go pominie albo zostawi."
               % PRODUCT_NAME,
    "adult_mode": "„Ukryte”: kategorie i kanały 18+ nie pojawią się nigdzie. „Do wyboru”: zobaczysz je na "
                  "listach, odznaczone, ze znacznikiem 18+.",
    "open_names": "Ucinanie początku i końca nazw od dostawcy, z przykładem na Twojej liście.",
    "open_favourites": "Jeden dodatkowy bukiet z kanałami, które sam wybierzesz.",
    "open_picons": "Pobieranie logo kanałów i miejsce zapisu.",
    "bouquet_position": "Gdzie dopisać bukiety %s względem Twoich innych bukietów." % PRODUCT_NAME,
    "preview_before_apply": "Przy ręcznej aktualizacji zobaczysz, co się zmieni, i zdecydujesz, czy zapisać.",
    "auto_notify": "Krótka informacja na ekranie, gdy nocna aktualizacja coś zmieniła.",
    "backups_keep": "Tyle ostatnich kopii bukietów zostaje na dekoderze.",
    "show_in_extensions": "%s pod niebieskim przyciskiem. Zmiana widoczna po ponownym uruchomieniu GUI."
                          % PRODUCT_NAME,
    "show_in_setup": "Dodaje PLMaker do menu głównego (przycisk MENU), obok BouquetMakerXtream. Zmiana widoczna po ponownym uruchomieniu dekodera.",
    # S11
    "name_autoclean": "Usuwa dopiski kraju i jakości (PL, VIP, RAW, HEVC, ◉) i poprawia wielkość liter według "
                      "bazy kanałów. „Nie” = nazwa jak u dostawcy (po ucięciu niżej).",
    "name_strip_start": "Ile pierwszych znaków uciąć z każdej nazwy, np. 3: „PL TVN 24” → „TVN 24”. Uwaga: "
                        "za duże ucięcie zgubi program TV i logo.",
    "name_strip_end": "Ile ostatnich znaków uciąć. Uwaga: wpływa na program TV i logo tak samo jak wyżej.",
    "name_strip_prefixes": "Początki do usunięcia, po przecinku, np. „PL ,VIP ,PL|”. Wielkość liter bez "
                           "znaczenia. Bezpieczniejsze niż ucinanie znaków.",
    # S12
    "fav_on": "Jeden dodatkowy bukiet z kanałami, które sam wybierzesz, np. tymi, które oglądasz codziennie. "
              "Kanały zostają w swoich bukietach, a tu pojawia się ich kopia.",
    "fav_name": "Nazwa bukietu na liście bukietów. Przedrostek nazw bukietów go nie dotyczy.",
    "open_fav_channels": "Wybierz kanały z listy, z wyszukiwaniem. Wybór przetrwa aktualizacje i zmianę wersji "
                         "kanału u dostawcy.",
    "fav_position": "Gdzie ustawić bukiet ulubionych względem pozostałych bukietów %s." % PRODUCT_NAME,
    # S13
    "picons_enabled": "Pobiera logo kanałów na żywo od dostawcy. Logo innych wtyczek nie są ruszane.",
    "picons_source": "Najlepsze polskie logo (tv-logos, picons) pobiera dekoder, do prywatnego użytku. "
                     "„Tylko od dostawcy” nie łączy się z GitHubem.",
    "picons_path": "Katalog, z którego Twój skin czyta logo. OK – wybierz z listy albo „Inny…”.",
    "picons_overwrite": "Pobierz ponownie logo pobrane wcześniej przez %s. Cudze logo nigdy nie są zastępowane."
                        % PRODUCT_NAME,
    # S14
    "hdr_playback": "Odtwarzacz i format strumieni.",
    "service_type_live": "Zmień tylko, gdy kanały nie mają obrazu lub dźwięku. Uwaga: zmienia ID kanałów – "
                         "ulubione Enigmy i logo trzeba będzie odświeżyć.",
    "service_type_vod": "Jak wyżej, dla filmów.",
    "service_type_series": "Jak wyżej, dla odcinków.",
    "stream_format": "Tylko panele Xtream. HLS bywa niestabilny na exteplayer3.",
    "use_custom_sid": "Uwaga: zmienia ID wszystkich kanałów – program TV, logo i ulubione Enigmy przestaną "
                      "pasować.",
    "hdr_channels": "Filtrowanie kanałów.",
    "extra_countries": "Kody krajów po przecinku, np. UK,DE. Kanały z tych krajów nie będą pomijane.",
    "hdr_connection": "Połączenie z serwerem dostawcy.",
    "user_agent": "Zmieniaj tylko na prośbę dostawcy.",
    "timeout_connect": "Ile czekać na serwer dostawcy.",
    "timeout_read": "Ile czekać na kolejną porcję danych.",
    "retries": "Ile razy spróbować ponownie po błędzie sieci.",
    "verify_ssl": "Wyłącz tylko, gdy dostawca ma błędny certyfikat. Uwaga: zmniejsza bezpieczeństwo.",
    "hdr_performance": "Szybkość aktualizacji a obciążenie serwera dostawcy.",
    "series_threads": "Więcej = szybciej, ale dostawca może zablokować konto. Zalecane 2–4.",
    "series_pause_ms": "Pauza po każdym zapytaniu o serial.",
    "picons_threads": "Ile logo pobierać naraz.",
    "stream_test_max": "Ile kanałów (grup wersji) sprawdzić w jednym teście. Reszta przy kolejnych.",
    "hdr_epg": "Dopasowanie programu TV do kanałów.",
    "epg_fuzzy": "Więcej kanałów z programem, ale czasem zły program.",
    "epg_autoselect": "Bez tego źródła %s trzeba włączyć w EPGImport ręcznie." % PRODUCT_NAME,
    "hdr_picons": "Pliki logo kanałów.",
    "picons_mode": "SRP działa w każdym skinie. „Po nazwie” (SNP) i „oba” tylko, gdy skin tego wymaga.",
    "picons_scale": "Wymaga biblioteki Pillow.",
    "picons_size": "Rozmiar, do którego zmniejszane są logo.",
    "picons_max_kb": "Większe pliki są pomijane.",
    "hdr_cache": "Pliki pobrane od dostawcy na czas aktualizacji.",
    "cache_dir": "„auto” = /media/hdd/plmaker_cache, a bez dysku /etc/enigma2/plmaker/cache.",
    "cache_ttl_h": "Po ilu godzinach pobierać listę od dostawcy ponownie zamiast z pamięci podręcznej.",
    "hdr_start": "Zachowanie po włączeniu dekodera.",
    "auto_missed": "Gdy dekoder był wyłączony o zaplanowanej porze, aktualizuj chwilę po starcie.",
    "auto_boot_delay": "Ile sekund po starcie dekodera odczekać przed nadrobieniem aktualizacji.",
    "hdr_diag": "Informacje do zgłaszania błędów.",
    "log_level": "Do zgłaszania błędów. Log: /tmp/plmaker.log (hasła są ukryte).",
    "hdr_plugin_update": "Nowe wersje PLMaker z GitHub (grabowski98/PLMaker).",
    "update_check": "Raz dziennie sprawdza, czy jest nowa wersja PLMaker, i pyta, czy ją zainstalować.",
    "update_beta": "Proponuje także wersje testowe. Mogą zawierać błędy – zostaw „Nie”, jeśli nie testujesz.",
    # Funkcje eksperymentalne (SX)
    "hdr_experimental": "Nowe funkcje w fazie testów – mogą działać niestabilnie.",
    "open_experimental": "Nowe funkcje w fazie testów. Wszystkie są domyślnie wyłączone.",
    "hdr_exp_relay": "Mniej zacięć przy słabym serwerze dostawcy.",
    "relay_enabled": "Kanały na żywo idą przez bufor w dekoderze. Gdy serwer się przytnie, obraz leci z bufora, "
                     "a połączenie wraca samo.",
    "relay_port": "Port tylko wewnątrz dekodera (127.0.0.1). Zmień, gdy inna wtyczka używa tego samego.",
    "relay_buffer_mb": "Ile pamięci RAM zająć na bufor. 24 MB to ok. pół minuty obrazu HD.",
    "relay_prefill_s": "Ile sekund zebrać, zanim pokaże się obraz. Więcej = dłuższe przełączanie, mniej zacięć.",
    "relay_give_up_s": "Po tylu sekundach bez dostawcy przekaźnik się poddaje i działa zwykłe odświeżanie obrazu.",
    "hdr_exp_webui": "Sterowanie PLMaker z telefonu w tej samej sieci domowej.",
    "webui_enabled": "Strona w przeglądarce telefonu: stan, aktualizacja, test połączenia. Logowanie PIN-em z TV.",
    "webui_openwebif": "PLMaker w menu OpenWebif → Dodatki (adres http://IP-dekodera/plmaker, działa też przez "
                       "Twoje proxy). Ten sam PIN. Włączenie zadziała po restarcie dekodera.",
    "webui_port_enabled": "Panel także pod http://IP-dekodera:port. Wyłącz, jeśli wystarczy Ci OpenWebif.",
    "webui_port": "Adres panelu to http://IP-dekodera:port. Zmień, gdy port jest zajęty.",
    "webui_pin": "Puste = nowy losowy PIN po każdym starcie (pokazuje go wiersz „Adres i PIN panelu”).",
    "api_token": "Dla Home Assistant (/api/status). Puste = API wyłączone. Trzymany w chronionym pliku.",
    "open_webui_pin": "Pokazuje adres panelu i PIN na ekranie; tu też wylosujesz nowy PIN.",
    "hdr_exp_notify": "Wiadomość, gdy coś wymaga Twojej uwagi.",
    "notify_enabled": "Telegram lub Home Assistant: koniec konta, nieudana aktualizacja, obraz nie wraca.",
    "telegram_token": "Token od @BotFather. Trzymany w chronionym pliku, nie trafia do logu.",
    "telegram_chat_id": "Numer czatu, do którego bot ma pisać.",
    "ha_webhook_url": "Adres webhooka z automatyzacji Home Assistant. Trzymany w chronionym pliku.",
    "notify_expiry_days": "Ile dni przed końcem abonamentu wysłać przypomnienie (raz dziennie).",
    "notify_update_failed": "Wiadomość, gdy nocna aktualizacja kanałów albo filmów się nie uda.",
    "notify_watchdog": "Wiadomość, gdy samoczynne odświeżanie obrazu się podda.",
    "hdr_exp_failover": "Drugi dostawca, gdy główny przestanie działać.",
    "failover_enabled": "Gdy kanał u głównego dostawcy nie wraca, PLMaker włączy ten sam kanał od zapasowego.",
    "open_backup_source": "Link do listy zapasowego dostawcy. Trzymany w chronionym pliku, jak główny.",
    "failover_retries": "Ile nieudanych prób wznowienia kanału, zanim przełączymy na zapas.",
    "hdr_exp_parental": "PIN przed wejściem do wybranych bukietów i kategorii.",
    "parental_enabled": "Bukiety i kategorie 18+ (i wybrane przez Ciebie) wymagają PIN-u.",
    "open_parental_pin": "Ustaw, zmień albo usuń PIN (4 cyfry). Zapisujemy tylko jego skrót, nigdy sam PIN.",
    "parental_lock_adult": "Bukiet i kategorie filmów dla dorosłych zawsze wymagają PIN-u.",
    "open_parental_bouquets": "Wybierz dodatkowe bukiety PLMaker, które mają wymagać PIN-u.",
    "parental_use_enigma": "Gdy w Enigmie włączona jest kontrola rodzicielska, PLMaker dopisze do niej swoje bukiety.",
    "hdr_exp_epg": "Dodatkowe pozycje w menu audycji (INFO na programie TV).",
    "epg_catchup_enabled": "Oglądanie minionej audycji z archiwum dostawcy: INFO na audycji, potem MENU.",
    "recorder_enabled": "Nagrywanie audycji z kanałów PLMaker na dysk: INFO na audycji, potem MENU.",
    "recorder_backend": "Automatycznie = nagrywanie Enigmy, a gdy niedostępne – własny zapis PLMaker.",
    "recorder_path": "Gdzie zapisywać nagrania. Puste = ten sam folder co nagrania Enigmy.",
    "recorder_pad_before": "Ile minut przed początkiem audycji zacząć nagrywanie.",
    "recorder_pad_after": "Ile minut po końcu audycji skończyć nagrywanie.",
    "open_recordings": "Zaplanowane, trwające, nieudane i gotowe nagrania – anulowanie i usuwanie z listy.",
    "hdr_exp_player": "Dodatki do PLMaker Player.",
    "episodes_notify": "Po nocnym odświeżeniu: komunikat i lista „Nowe odcinki” dla ulubionych seriali.",
    "subs_enabled": "W trakcie filmu MENU → „Napisy z OpenSubtitles…”. Potrzebny darmowy klucz API.",
    "subs_api_key": "Klucz z opensubtitles.com (konto → API consumers). Trzymany w chronionym pliku.",
    "tmdb_api_key": "Darmowy klucz z themoviedb.org (Ustawienia → API). Gdy jest, opisy filmów i seriali "
                    "w Playerze są po polsku (jeśli TMDB ma tłumaczenie). Puste = opis od dostawcy.",
    "subs_lang": "W jakim języku szukać napisów.",
    "subs_fallback_en": "Gdy nie ma napisów w wybranym języku, pokaż też angielskie.",
    "subs_username": "Z kontem OpenSubtitles dzienny limit pobrań jest większy.",
    "subs_password": "Trzymane w chronionym pliku, nie trafia do logu.",
    "hdr_exp_diag": "Sprawdzenie, czy serwer dostawcy starczy na Full HD i 4K.",
    "speedtest_enabled": "Status konta → „Test prędkości serwera”: 10 s filmu z „Kontynuuj oglądanie”, wynik w Mbit/s dla SD, HD, FHD i 4K.",
    "speedtest_vpn_hint": "Gdy serwer nie starcza na Full HD: podpowiedź, że operator może spowalniać IPTV (VPN).",
    "hdr_exp_feed": "Instalacja nowych wersji jak innych pakietów.",
    "feed_enabled": "Dodaje źródło pakietów PLMaker. Nowe wersje pojawią się w menedżerze pakietów dekodera.",
}

# ---------------------------------------------------------------------------
# Strony ustawien (S4-S14): wiersz = (klucz, rodzaj, cel, warunek widocznosci)
#   rodzaj: cfg - element config.plugins.plmaker.<klucz>
#           sub - wiersz "›" otwierajacy podekran `cel` (S5, S2:live, S2:vod, S2:series, S7, S8, S8a, ...)
#           ui  - pole NoSave obslugiwane przez ekran (link/login/haslo, "Automatyczna aktualizacja")
#           sel - wartosc z Selection.favourites (fav_on / fav_name / fav_position)
#           ro  - tylko do odczytu (stan konta, pokrycie EPG)
#           hdr - nieedytowalny naglowek sekcji
#   warunek: "" = zawsze; "a&b" = wszystkie; "klucz" = prawda; "klucz=wartosc"; "klucz!=wartosc"
# ---------------------------------------------------------------------------
PAGES = {
    "S4": [
        ("open_provider", "sub", "S5", ""),
        ("open_live", "sub", "S2:live", ""),
        ("quality_pref", "cfg", "", ""),
        ("show_quality_suffix", "cfg", "", ""),
        ("open_regional", "sub", "S7", ""),
        ("open_epg", "sub", "S8", ""),
        ("open_vod", "sub", "S9", ""),
        ("auto_update_ui", "ui", "", ""),
        ("auto_time", "cfg", "", "auto_update_ui=daily"),
        ("open_watchdog", "sub", "S22", ""),
        ("open_more", "sub", "S10", ""),
        ("open_advanced", "sub", "S14", ""),
    ],
    "S5": [
        ("source_link", "ui", "", ""),
        ("source_username", "ui", "", "link_is_panel"),
        ("source_password", "ui", "", "link_is_panel"),
        ("account_status", "ro", "", ""),
    ],
    "S8": [
        ("epg_enabled", "cfg", "", ""),
        ("open_epg_sources", "sub", "S8a", "epg_enabled"),
        ("epg_schedule", "cfg", "", "epg_enabled"),
        ("epg_time", "cfg", "", "epg_enabled&epg_schedule=daily"),
        ("epg_coverage", "ro", "", "epg_enabled"),
        ("epg_priority", "cfg", "", "epg_enabled"),
        # epg_ovh: tylko na liscie "Źródła programu TV" (tam z pytaniem o licencje) - bez drugiego przelacznika
    ],
    "S9": [
        ("open_player_settings", "sub", "S21", ""),
        # 2.0: filmy i seriale maja wlasny harmonogram (kanaly: S4 "Automatyczna aktualizacja kanałów")
        ("media_auto", "cfg", "", ""),
        ("media_auto_time", "cfg", "", "media_auto=daily"),
        ("vod_enabled", "cfg", "", ""),
        ("open_vod_categories", "sub", "S2:vod", "vod_enabled"),
        ("vod_sort", "cfg", "", "vod_enabled"),
        ("vod_limit", "cfg", "", "vod_enabled"),
        ("vod_dedup", "cfg", "", "vod_enabled"),
        ("series_enabled", "cfg", "", ""),
        ("open_series_categories", "sub", "S2:series", "series_enabled"),
        ("series_mode", "cfg", "", "series_enabled"),
        ("series_sort", "cfg", "", "series_enabled"),
        ("series_max", "cfg", "", "series_enabled"),
        ("series_limit", "cfg", "", "series_enabled"),
    ],
    # 2.0 (audyt UX): "Więcej opcji" to 6 grup zamiast 26 wierszy na jednej liscie
    "S10": [
        ("open_bouquet_look", "sub", "S10a", ""),
        ("open_channel_rules", "sub", "S10c", ""),
        ("open_names", "sub", "S11", ""),
        ("open_favourites", "sub", "S12", ""),
        ("open_picons", "sub", "S13", ""),
        ("open_update_opts", "sub", "S10u", ""),
    ],
    "S10a": [
        ("bouquet_layout", "cfg", "", ""),
        ("markers_enabled", "cfg", "", "bouquet_layout=thematic"),
        ("sort_live", "cfg", "", ""),
        ("bouquet_name_clean", "cfg", "", ""),
        ("bouquet_prefix_on", "cfg", "", ""),
        ("bouquet_prefix", "cfg", "", "bouquet_prefix_on"),
        ("bouquet_position", "cfg", "", ""),
        ("new_categories", "cfg", "", ""),
    ],
    "S10c": [
        ("open_quality_order", "sub", "S10q", ""),
        ("stream_test", "cfg", "", ""),
        ("dup_scope", "cfg", "", ""),
        ("only_pl", "cfg", "", ""),
        ("adult_mode", "cfg", "", ""),
        ("open_blacklist", "sub", "S10b", ""),
        ("live_events", "cfg", "", ""),
        ("foreign_enabled", "cfg", "", ""),
        ("open_foreign", "sub", "S10f", "foreign_enabled"),
        ("foreign_split", "cfg", "", "foreign_enabled"),
    ],
    "S10u": [
        ("preview_before_apply", "cfg", "", ""),
        ("auto_notify", "cfg", "", ""),
        ("backups_keep", "cfg", "", ""),
        ("show_in_extensions", "cfg", "", ""),
        ("show_in_setup", "cfg", "", ""),
    ],
    "S21": [
        ("player_posters", "cfg", "", ""),
        ("bouquet_resume", "cfg", "", ""),
        ("download_path", "cfg", "", ""),
        ("download_max_kbps", "cfg", "", ""),
        ("expiry_warn_days", "cfg", "", ""),
    ],
    "S22": [
        ("watchdog_enabled", "cfg", "", ""),
        ("watchdog_seconds", "cfg", "", "watchdog_enabled"),
        ("watchdog_first_delay", "cfg", "", "watchdog_enabled"),
        ("watchdog_max_minutes", "cfg", "", "watchdog_enabled"),
        ("watchdog_check_cons", "cfg", "", "watchdog_enabled"),
    ],
    "S11": [
        ("name_autoclean", "cfg", "", ""),
        ("name_strip_start", "cfg", "", ""),
        ("name_strip_end", "cfg", "", ""),
        ("name_strip_prefixes", "cfg", "", ""),
    ],
    "S12": [
        ("fav_on", "sel", "", ""),
        ("fav_name", "sel", "", ""),
        ("open_fav_channels", "sub", "S12a", ""),
        ("fav_position", "sel", "", ""),
    ],
    "S13": [
        ("picons_enabled", "cfg", "", ""),
        ("picons_source", "cfg", "", "picons_enabled"),
        ("picons_path", "cfg", "", "picons_enabled"),
        ("picons_overwrite", "cfg", "", "picons_enabled"),
    ],
    "S14": [
        ("hdr_playback", "hdr", "", ""),
        ("service_type_live", "cfg", "", ""),
        ("service_type_vod", "cfg", "", ""),
        ("service_type_series", "cfg", "", ""),
        ("stream_format", "cfg", "", ""),
        ("use_custom_sid", "cfg", "", ""),
        ("hdr_channels", "hdr", "", ""),
        ("extra_countries", "cfg", "", ""),
        ("hdr_connection", "hdr", "", ""),
        ("user_agent", "cfg", "", ""),
        ("timeout_connect", "cfg", "", ""),
        ("timeout_read", "cfg", "", ""),
        ("retries", "cfg", "", ""),
        ("verify_ssl", "cfg", "", ""),
        ("hdr_performance", "hdr", "", ""),
        ("series_threads", "cfg", "", ""),
        ("series_pause_ms", "cfg", "", ""),
        ("picons_threads", "cfg", "", ""),
        ("stream_test_max", "cfg", "", ""),
        ("hdr_epg", "hdr", "", ""),
        ("epg_fuzzy", "cfg", "", ""),
        ("epg_autoselect", "cfg", "", ""),
        ("hdr_picons", "hdr", "", ""),
        ("picons_mode", "cfg", "", ""),
        ("picons_scale", "cfg", "", ""),
        ("picons_size", "cfg", "", ""),
        ("picons_max_kb", "cfg", "", ""),
        ("hdr_cache", "hdr", "", ""),
        ("cache_dir", "cfg", "", ""),
        ("cache_ttl_h", "cfg", "", ""),
        ("hdr_start", "hdr", "", ""),
        ("auto_missed", "cfg", "", ""),
        ("auto_boot_delay", "cfg", "", ""),
        ("hdr_diag", "hdr", "", ""),
        ("log_level", "cfg", "", ""),
        ("hdr_plugin_update", "hdr", "", ""),
        ("update_check", "cfg", "", ""),
        ("update_beta", "cfg", "", ""),
        ("hdr_experimental", "hdr", "", ""),
        ("open_experimental", "sub", "SX", ""),
    ],
    # Funkcje eksperymentalne: jeden glowny przelacznik na funkcje (domyslnie wylaczony), opcje tylko gdy wlaczona.
    #   ui - wartosci spoza /etc/enigma2/settings (extras.json 0600: panel WWW, powiadomienia, sekrety napisow)
    "SX": [
        ("hdr_exp_relay", "hdr", "", ""),
        ("relay_enabled", "cfg", "", ""),
        ("relay_buffer_mb", "cfg", "", "relay_enabled"),
        ("relay_prefill_s", "cfg", "", "relay_enabled"),
        ("relay_give_up_s", "cfg", "", "relay_enabled"),
        ("relay_port", "cfg", "", "relay_enabled"),
        ("hdr_exp_failover", "hdr", "", ""),
        ("failover_enabled", "cfg", "", ""),
        ("open_backup_source", "sub", "XBACKUP", "failover_enabled"),
        ("failover_retries", "cfg", "", "failover_enabled"),
        ("hdr_exp_parental", "hdr", "", ""),
        ("parental_enabled", "cfg", "", ""),
        ("open_parental_pin", "sub", "XPPIN", "parental_enabled"),
        ("parental_lock_adult", "cfg", "", "parental_enabled"),
        ("open_parental_bouquets", "sub", "XPBQ", "parental_enabled"),
        ("parental_use_enigma", "cfg", "", "parental_enabled"),
        ("hdr_exp_epg", "hdr", "", ""),
        ("epg_catchup_enabled", "cfg", "", ""),
        ("recorder_enabled", "cfg", "", ""),
        ("recorder_backend", "cfg", "", "recorder_enabled"),
        ("recorder_path", "cfg", "", "recorder_enabled"),
        ("recorder_pad_before", "cfg", "", "recorder_enabled"),
        ("recorder_pad_after", "cfg", "", "recorder_enabled"),
        ("open_recordings", "sub", "XREC", "recorder_enabled"),
        ("hdr_exp_player", "hdr", "", ""),
        ("episodes_notify", "cfg", "", ""),
        ("subs_enabled", "cfg", "", ""),
        ("subs_api_key", "ui", "", "subs_enabled"),
        ("subs_lang", "cfg", "", "subs_enabled"),
        ("subs_fallback_en", "cfg", "", "subs_enabled"),
        ("subs_username", "ui", "", "subs_enabled"),
        ("subs_password", "ui", "", "subs_enabled"),
        ("tmdb_api_key", "ui", "", ""),
        ("hdr_exp_webui", "hdr", "", ""),
        ("webui_enabled", "ui", "", ""),
        ("open_webui_pin", "sub", "XWEBPIN", "webui_enabled"),
        ("webui_openwebif", "ui", "", "webui_enabled"),
        ("webui_port_enabled", "ui", "", "webui_enabled"),
        ("webui_port", "ui", "", "webui_enabled"),
        ("webui_pin", "ui", "", "webui_enabled"),
        ("api_token", "ui", "", "webui_enabled"),
        ("hdr_exp_notify", "hdr", "", ""),
        ("notify_enabled", "ui", "", ""),
        ("telegram_token", "ui", "", "notify_enabled"),
        ("telegram_chat_id", "ui", "", "notify_enabled"),
        ("ha_webhook_url", "ui", "", "notify_enabled"),
        ("notify_expiry_days", "ui", "", "notify_enabled"),
        ("notify_update_failed", "ui", "", "notify_enabled"),
        ("notify_watchdog", "ui", "", "notify_enabled"),
        ("hdr_exp_diag", "hdr", "", ""),
        ("speedtest_enabled", "cfg", "", ""),
        ("speedtest_vpn_hint", "cfg", "", "speedtest_enabled"),
        ("hdr_exp_feed", "hdr", "", "feed_published"),
        ("feed_enabled", "cfg", "", "feed_published"),
    ],
}

PAGE_TITLES = {
    # tytul = okruszki (skad przyszlismy); nazwe PLMaker pokazuje logo w naglowku
    "S4": "Ustawienia",
    "S5": "Ustawienia → Dostawca",
    "S8": "Ustawienia → Program TV (EPG)",
    "S9": "Ustawienia → Filmy i seriale",
    "S21": "Filmy i seriale → PLMaker Player",
    "S22": "Ustawienia → Pilnowanie obrazu",
    "S10": "Ustawienia → Więcej opcji",
    "S10a": "Więcej opcji → Nazwy i układ bukietów",
    "S10c": "Więcej opcji → Które kanały pokazywać",
    "S10u": "Więcej opcji → Aktualizacja i menu",
    "S11": "Więcej opcji → Nazwy kanałów",
    "S12": "Więcej opcji → Własny bukiet ulubionych",
    "S13": "Więcej opcji → Logo kanałów (picony)",
    "S14": "Ustawienia → Zaawansowane",
    "SX": "Zaawansowane → Funkcje eksperymentalne",
}

# Kolorowe przyciski stron ustawien (UX_SPEC 2.3): (czerwony, zielony, zolty, niebieski)
PAGE_BUTTONS = {
    "S4": ("Anuluj", "Zapisz", "", "Przywróć domyślne"),
    "S5": ("Anuluj", "Zapisz", "Test połączenia", "Wczytaj z pliku"),
    "S8": ("Anuluj", "Zapisz", "Pobierz program teraz", ""),
    "S9": ("Anuluj", "Zapisz", "", "Przywróć domyślne"),
    "S21": ("Anuluj", "Zapisz", "", "Przywróć domyślne"),
    "S22": ("Anuluj", "Zapisz", "", "Przywróć domyślne"),
    "S10": ("Wstecz", "", "", ""),                 # sama nawigacja - nic do zapisania
    "S10a": ("Anuluj", "Zapisz", "", "Przywróć domyślne"),
    "S10c": ("Anuluj", "Zapisz", "", "Przywróć domyślne"),
    "S10u": ("Anuluj", "Zapisz", "", "Przywróć domyślne"),
    "S11": ("Anuluj", "Zapisz", "Inny przykład", "Przywróć domyślne"),
    "S12": ("Anuluj", "Zapisz", "", ""),
    "S13": ("Anuluj", "Zapisz", "", "Przywróć domyślne"),
    "S14": ("Anuluj", "Zapisz", "", "Przywróć domyślne"),
    "SX": ("Anuluj", "Zapisz", "", "Przywróć domyślne"),
}

# Klucze przywracane niebieskim "Przywróć domyślne" (S4: tylko wiersze 3, 4, 8 i 9)
RESET_KEYS = {
    "S4": ("quality_pref", "show_quality_suffix", "auto_update", "auto_mode", "auto_interval_h", "auto_time"),
    "S9": ("media_auto", "media_auto_time", "vod_enabled", "vod_sort", "vod_limit", "vod_dedup", "series_enabled",
           "series_mode", "series_sort",
           "series_max", "series_limit"),
    "S10a": ("bouquet_layout", "markers_enabled", "sort_live", "bouquet_name_clean", "bouquet_prefix_on",
             "bouquet_prefix", "bouquet_position", "new_categories"),
    "S10c": ("quality_order", "stream_test", "dup_scope", "only_pl", "adult_mode", "live_events", "foreign_enabled",
             "foreign_split"),
    "S10u": ("preview_before_apply", "auto_notify", "backups_keep", "show_in_extensions", "show_in_setup"),
    "S11": ("name_autoclean", "name_strip_start", "name_strip_end", "name_strip_prefixes"),
    "S21": ("player_posters", "bouquet_resume", "download_path", "download_max_kbps", "expiry_warn_days"),
    "S22": ("watchdog_enabled", "watchdog_seconds", "watchdog_first_delay", "watchdog_max_minutes",
            "watchdog_check_cons"),
    "S13": ("picons_enabled", "picons_source", "picons_path", "picons_overwrite"),
    "S14": tuple(k for k, kind, _t, _c in PAGES["S14"] if kind == "cfg"),
    # "Przywroc domyslne" = wszystko wylaczone (sekrety: klucze, tokeny, PIN-y zostaja)
    "SX": tuple(k for k, kind, _t, _c in PAGES["SX"] if kind == "cfg") +
    ("webui_enabled", "webui_openwebif", "webui_port_enabled", "webui_port", "notify_enabled",
     "notify_expiry_days", "notify_update_failed",
     "notify_watchdog"),
}

RESET_QUESTIONS = {
    "S4": "Przywrócić domyślne wartości na tym ekranie? Link, wybór bukietów i podekrany nie zmienią się.",
    "S14": "Przywrócić domyślne wartości ustawień zaawansowanych?",
    "SX": "Wyłączyć wszystkie funkcje eksperymentalne? Zapisane klucze, tokeny i PIN-y zostaną.",
}
RESET_QUESTION_DEFAULT = "Przywrócić domyślne wartości na tym ekranie? Podekrany nie zmienią się."

# Pomoc (INFO) stron
PAGE_HELP = {
    "S4": "Najważniejsze ustawienia %s. Wiersze ze znakiem „›” otwierają podekran (OK). "
          "Zmiany zapisuje zielony; zmiany bukietów pojawią się po aktualizacji." % PRODUCT_NAME,
    "S5": "Link od dostawcy wystarcza. Login i hasło są potrzebne tylko przy samym adresie panelu. Dane "
          "dostępowe są zapisywane tylko na dekoderze, w chronionym pliku, i nie trafiają do logu.",
    "S8": "Program TV pobiera EPGImport ze źródeł przygotowanych przez %s. Wcześniejsze źródło ma "
          "pierwszeństwo. INFO na wierszu „Pokrycie” pokazuje kanały bez programu." % PRODUCT_NAME,
    "S9": "Filmy i seriale najwygodniej oglądasz w „PLMaker Player” – z okładkami, przewijaniem i wznowieniem. "
          "Tu włączysz tryb zgodności: filmy i odcinki jako kanały w bukietach (bez przewijania). Ustawienia nazw kanałów "
          "(Więcej opcji → Nazwy kanałów) dotyczą też filmów i seriali.",
    "S21": "PLMaker Player: filmy i seriale z okładkami, przewijaniem i wznawianiem. Tu ustawisz wygląd, "
           "pobieranie na dysk. Pilnowanie zamrożonego obrazu: Ustawienia → Pilnowanie obrazu.",
    "S22": "Gdy obraz stoi, PLMaker wyłącza i włącza kanał ponownie – jak ręczne przełączenie. Przykład: "
           "zawieszony po 10 s, pierwsza próba od razu (0), potem co 3, 10, 15, 20, 30 s przez 5 minut.",
    "S10": "Opcje dla dociekliwych, zebrane w grupy. Każdy wiersz „›” otwiera osobny ekran z własnym zapisem "
           "(zielony). Domyślne wartości są dobrane tak, żeby nic nie trzeba było tu zmieniać.",
    "S10a": "Jak nazywają się i w jakiej kolejności stoją bukiety %s. Zmiana układu przebuduje bukiety przy "
            "następnej aktualizacji (przed zapisem powstanie kopia)." % PRODUCT_NAME,
    "S10c": "Które kanały trafią do bukietów i w jakiej wersji: kolejność jakości, kanały 18+, zagraniczne, "
            "ukrywanie po słowach i wydarzenia PPV. Zmiany widać po aktualizacji.",
    "S10u": "Co dzieje się przy aktualizacji (podgląd, komunikat, kopie) i gdzie %s widać w menu dekodera."
            % PRODUCT_NAME,
    "S11": "Kolejność: 1) ucięcie znaków z początku i końca, 2) usunięcie podanych początków, 3) porządkowanie, "
           "4) dopisek jakości. Program TV i logo dopasowujemy po nazwie po krokach 1–3. Ustawienia działają też "
           "dla filmów i seriali; kraj kanału rozpoznajemy zawsze z nazwy oryginalnej.",
    "S12": "Jeden dodatkowy bukiet z kanałami, które sam wybierzesz, np. tymi, które oglądasz codziennie. Kanały "
           "zostają w swoich bukietach, a tu pojawia się ich kopia. Bukiet przetrwa aktualizacje i zmianę wersji "
           "kanału u dostawcy. Możesz też dalej używać ulubionych samej Enigmy.",
    "S13": "Logo kanałów pobierane od dostawcy. Cudze logo nigdy nie są zastępowane.",
    "S14": "Ustawienia techniczne. Jeśli coś przestanie działać, wróć tutaj i naciśnij niebieski "
           "„Przywróć domyślne”.",
    "SX": "Funkcje w fazie testów – mogą działać niestabilnie. Każda jest domyślnie wyłączona i bez niej PLMaker "
          "działa dokładnie jak dotąd. Klucze, tokeny i hasła trzymamy w chronionych plikach, nie w ustawieniach "
          "Enigmy. Niebieski – wyłącz wszystkie.",
}

ADVANCED_WARNING_TITLE = "Ustawienia zaawansowane"
ADVANCED_WARNING = (
    "Ustawienia zaawansowane\n"
    "Te opcje są dla osób, które wiedzą, co zmieniają. Zła wartość może sprawić, że kanały przestaną się "
    "odtwarzać (czarny ekran, brak dźwięku, zacinanie), lista nie pobierze się od dostawcy, zniknie program TV "
    "albo logo, a dostawca może czasowo zablokować konto za zbyt wiele zapytań.\n"
    "Jeśli coś przestanie działać, wróć tutaj i naciśnij niebieski „Przywróć domyślne”.\n"
    "Wejść?")
ADVANCED_BANNER = "Uwaga! Zmiany tutaj mogą popsuć odbieranie kanałów. Niebieski – przywróć domyślne."
ADVANCED_BANNER_COLOR = "#ffb000"
EXPERIMENTAL_BANNER = ("Funkcje eksperymentalne – w fazie testów, mogą działać niestabilnie. "
                       "Wszystkie są domyślnie wyłączone.")
RESTART_NEEDED = "Zadziała po restarcie dekodera"

QUALITY_SUFFIX_LOCKED = "Tak (wymagane przy wszystkich wersjach)"
NO_LINK_SUMMARY = "brak linku"
ACCOUNT_NOT_CHECKED = "nie sprawdzano"
EPG_COVERAGE_NOT_CHECKED = "jeszcze nie sprawdzano"
EPG_COVERAGE_FMT = ("Program dla %(matched)d z %(checked)d kanałów (%(pct)d%%)%(extra)s. "
                    "INFO – lista kanałów bez programu.")
LAYOUT_CHANGE_QUESTION = (
    "Zmiana układu usunie obecne bukiety kanałów %s i utworzy nowe (przed zapisem powstanie kopia). Ulubione "
    "Enigmy z kanałami %s będą działać dalej. Kontynuować?" % (PRODUCT_NAME, PRODUCT_NAME))
SAVE_CHANGES_QUESTION = "Zapisać zmiany?"
DISCARD_CHANGES_QUESTION = "Odrzucić zmiany?"
NAMES_TOO_SHORT_QUESTION = "Część nazw będzie pusta lub jednoliterowa. Zapisać mimo to?"
NAMES_TOO_SHORT_MARK = "– za dużo ucięte!"
EPG_PROVIDER_QUESTION = (
    "Adres programu od dostawcy zawiera Twój login i hasło. EPGImport może zapisać go w swoim logu – nie "
    "udostępniaj tego logu. Włączyć?")
EPG_NO_SOURCE_QUESTION = "Bez źródła nie będzie programu TV. Wyłączyć program TV?"
EPG_PROVIDER_M3U_NOTE = "niedostępne dla listy M3U"
EPG_IMPORT_STARTED = "Pobieranie programu TV rozpoczęte. Potrwa kilka minut."
FAVOURITES_DEFAULT_NOTE = ("Bukiet Ulubione zawiera domyślną listę kanałów. Zmienisz ją w Więcej opcji → "
                           "Własny bukiet ulubionych.")

# Zrodla programu TV (S8a): domyslna kolejnosc = pierwszenstwo. (klucz configu, klucz zrodla w state.json)
# 1.1.2 (§15.4): open-epg.com poland1/poland2 jako awaryjne (domyslnie wyl.); kolejnosc uzytkownika w
# config epg_order (klucze zrodel po przecinku) - patrz epg_source_order() / set_epg_source_order().
EPG_SOURCES = [("epg_main", "iptvepg"), ("epg_ovh", "epgovh"), ("epg_backup", "epgshare01"),
               ("epg_openepg1", "openepg1"),
               ("epg_openepg2", "openepg2"), ("epg_provider", "provider")]
EPG_SOURCE_CFG = dict((src, cfg) for cfg, src in EPG_SOURCES)       # "openepg1" -> "epg_openepg1"


def epg_source_order(value=None) -> List[Tuple[str, str]]:
    """EPG_SOURCES w kolejnosci uzytkownika (config epg_order); nieznane klucze pomijane, brakujace na koncu
    w kolejnosci domyslnej. value=None -> biezacy config."""
    if value is None:
        try:
            value = get_options().epg_order
        except Exception:  # noqa: BLE001
            value = ""
    wanted = [k for k in split_list(value) if k in EPG_SOURCE_CFG]
    keys = list(dict.fromkeys(wanted)) + [src for _cfg, src in EPG_SOURCES if src not in wanted]
    return [(EPG_SOURCE_CFG[k], k) for k in keys]


def epg_order_value(source_keys) -> str:
    """Lista kluczy zrodel (np. z listy przesuwanej S8a) -> wartosc config epg_order."""
    keys = [str(k) for k in source_keys if str(k) in EPG_SOURCE_CFG]
    return ",".join(dict.fromkeys(keys))

# Katalogi logo do wyboru (S13); "Inny…" otwiera LocationBox
PICON_DIRS = ["/media/hdd/picon", "/media/usb/picon", "/media/mmc/picon", "/usr/share/enigma2/picon"]
PICON_DIR_OTHER = "Inny…"


def _eval_term(term: str, get: Callable[[str], object]) -> bool:
    term = term.strip()
    if not term:
        return True
    if term == "feed_published":          # feed opkg ukryty, dopoki nie ma go na GitHub Pages
        from . import feed
        return bool(feed.FEED_PUBLISHED)
    if "!=" in term:
        k, v = term.split("!=", 1)
        return str(get(k.strip())) != v.strip()
    if "=" in term:
        k, v = term.split("=", 1)
        return str(get(k.strip())) == v.strip()
    return bool(get(term))


def row_visible(cond: str, get: Callable[[str], object]) -> bool:
    """Warunek widocznosci wiersza PAGES; get(klucz) zwraca biezaca wartosc (z ekranu)."""
    return all(_eval_term(t, get) for t in (cond or "").split("&"))


def page_rows(page_id: str, get: Callable[[str], object]) -> List[Tuple[str, str, str, str]]:
    """Widoczne wiersze strony wg biezacych wartosci."""
    return [row for row in PAGES[page_id] if row_visible(row[3], get)]


def label(key: str) -> str:
    return LABELS.get(key, key)


def description(key: str) -> str:
    return DESCRIPTIONS.get(key, "")


def choice_label(key: str, value) -> str:
    """Etykieta wartosci (wybor, przelacznik z BOOL_LABELS, typ uslugi)."""
    if key in BOOL_LABELS and isinstance(value, bool):
        return BOOL_LABELS[key][value]
    if key in SERVICE_TYPE_KEYS:
        try:
            return STYPE_LABELS.get(int(value), str(value))
        except (TypeError, ValueError):
            return str(value)
    for k, lab in CHOICES.get(key, []):
        if str(k) == str(value):
            return lab
    if isinstance(value, bool):
        return "Tak" if value else "Nie"
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            return "%02d:%02d" % (int(value[0]), int(value[1]))
        except (TypeError, ValueError):
            pass
    return str(value)


# ---------------------------------------------------------------------------
# "Automatyczna aktualizacja" (pole NoSave, UX_SPEC 6.4)
# ---------------------------------------------------------------------------
AUTO_INTERVALS = (6, 12, 24, 48)


def auto_update_ui_value(auto_update: bool, auto_mode: str, auto_interval_h) -> str:
    """auto_update/auto_mode/auto_interval_h -> klucz z CHOICES["auto_update_ui"].

    Interwal spoza listy pokazywany jest jako najblizszy wiekszy (powyzej 48 h -> 48)."""
    if not auto_update:
        return "off"
    if auto_mode != "interval":
        return "daily"
    try:
        n = int(auto_interval_h)
    except (TypeError, ValueError):
        n = 24
    for step in AUTO_INTERVALS:
        if n <= step:
            return str(step)
    return str(AUTO_INTERVALS[-1])


def auto_update_from_ui(value: str) -> Dict[str, object]:
    """Klucz pola "Automatyczna aktualizacja" -> {auto_update, auto_mode, auto_interval_h}."""
    value = str(value)
    if value == "off":
        return {"auto_update": False}
    if value == "daily":
        return {"auto_update": True, "auto_mode": "time"}
    try:
        n = int(value)
    except ValueError:
        return {"auto_update": False}
    if n not in AUTO_INTERVALS:
        n = auto_update_ui_value(True, "interval", n)
        n = int(n)
    return {"auto_update": True, "auto_mode": "interval", "auto_interval_h": n}


def options_auto_update_ui(opts: Options) -> str:
    return auto_update_ui_value(opts.auto_update, opts.auto_mode, opts.auto_interval_h)


def apply_auto_update_ui(value: str) -> None:
    """Ustawia elementy configu wg pola "Automatyczna aktualizacja" (bez zapisu - zapisuje save_config)."""
    sect = section()
    if sect is None:
        return
    for key, val in auto_update_from_ui(value).items():
        _set_value(sect, key, val)


# ---------------------------------------------------------------------------
# Dostep do Components.config (import leniwy - modul importuje sie na PC bez Enigmy)
# ---------------------------------------------------------------------------
def _cfgmod():
    try:
        import Components.config as cfgmod  # noqa: WPS433 (Enigma2)
        return cfgmod
    except Exception:
        return None


def section():
    """config.plugins.plmaker albo None (brak Enigmy lub init_config jeszcze nie wywolany)."""
    cfgmod = _cfgmod()
    if cfgmod is None:
        return None
    try:
        return getattr(cfgmod.config.plugins, "plmaker")
    except Exception:
        return None


def service_type_choices() -> List[tuple]:
    """[(str(typ), etykieta)] wg compat.available_service_types(); 4097 jest zawsze, 1 (DVB) na koncu."""
    out = []
    try:
        avail = compat.available_service_types() or []
    except Exception as exc:
        _log.warning("Nie udalo sie ustalic dostepnych typow uslug: %s", log.mask(str(exc)))
        avail = []
    seen = set()
    for item in avail:
        try:
            code, lab = int(item[0]), str(item[1])
        except Exception:
            continue
        if code in seen:
            continue
        seen.add(code)
        out.append((str(code), STYPE_LABELS.get(code, lab)))
    if 4097 not in seen:
        out.insert(0, ("4097", STYPE_LABELS[4097]))
        seen.add(4097)
    if 1 not in seen:
        out.append(("1", STYPE_LABELS[1]))
    # zalecany na poczatku listy
    out.sort(key=lambda c: (c[0] != "5002",))
    return out


def _clock_default(hm) -> int:
    # ConfigClock oczekuje znacznika czasu interpretowanego jako czas lokalny
    return int(time.mktime((2000, 1, 1, int(hm[0]), int(hm[1]), 0, 5, 1, -1)))


def _choices_for(key: str):
    if key in CHOICES:
        return CHOICES[key]
    return _LEGACY_CHOICES[key]


def _make_element(cfgmod, key: str, kind: str, default, params):
    if kind == "select":
        return cfgmod.ConfigSelection(default=default, choices=_choices_for(key))
    if kind == "text":
        return cfgmod.ConfigText(default=default, fixed_size=False)
    if kind == "yesno":
        if key in BOOL_LABELS and getattr(cfgmod, "ConfigBoolean", None) is not None:
            try:
                return cfgmod.ConfigBoolean(default=bool(default), descriptions=dict(BOOL_LABELS[key]))
            except TypeError:
                pass
        return cfgmod.ConfigYesNo(default=bool(default))
    if kind == "int":
        # porty: ConfigInteger pokazuje "08765" (zera do liczby cyfr granicy) - ConfigNumber bez zer,
        # zakres pilnowany przy odczycie (experimental.relay_options)
        num = getattr(cfgmod, "ConfigNumber", None)
        if num is not None and key.endswith("_port") and int(params[1]) >= 10000:
            return num(default=int(default))
        return cfgmod.ConfigInteger(default=int(default), limits=tuple(params))
    if kind == "clock":
        return cfgmod.ConfigClock(default=_clock_default(default))
    if kind == "stype":
        choices = service_type_choices()
        keys = [c[0] for c in choices]
        # domyslnie 5002; gdy ServiceApp/exteplayer3 niedostepny - 4097
        dflt = str(default) if str(default) in keys else ("4097" if "4097" in keys else keys[0])
        return cfgmod.ConfigSelection(default=dflt, choices=choices)
    raise ValueError(kind)


_migrating = False


def init_config() -> None:
    """Idempotentnie definiuje config.plugins.plmaker.* (z polami legacy) i raz uruchamia migracje 1.0 -> 1.1."""
    cfgmod = _cfgmod()
    if cfgmod is None:
        return
    config = cfgmod.config
    sect = getattr(config.plugins, "plmaker", None)
    if sect is None:
        config.plugins.plmaker = cfgmod.ConfigSubsection()
        sect = config.plugins.plmaker
    for key, kind, default, params in _DEFS + _LEGACY_DEFS:
        if getattr(sect, key, None) is not None:
            continue
        setattr(sect, key, _make_element(cfgmod, key, kind, default, params))
    if not _migrating:
        _migrate_brand(cfgmod, sect)
    if not _migrating and _config_version(sect) < CONFIG_VERSION:
        try:
            migrate()
        except Exception as exc:  # migracja nie moze zablokowac ladowania wtyczki
            _log.error("Migracja ustawien do 1.1 nie powiodla sie: %s", log.mask(str(exc)))
    if not _migrating:
        try:
            migrate_112()
        except Exception as exc:  # noqa: BLE001 - migracja nie moze zablokowac ladowania wtyczki
            _log.error("Migracja ustawien do 1.1.2 nie powiodla sie: %s", log.mask(str(exc)))
        try:
            migrate_120()
        except Exception as exc:  # noqa: BLE001 - migracja nie moze zablokowac ladowania wtyczki
            _log.error("Migracja ustawien do 1.2 nie powiodla sie: %s", log.mask(str(exc)))
        try:
            migrate_200()
        except Exception as exc:  # noqa: BLE001 - migracja nie moze zablokowac ladowania wtyczki
            _log.error("Migracja ustawien do 2.0 nie powiodla sie: %s", log.mask(str(exc)))
    if not _migrating and compat.IS_ENIGMA:
        _start_scheduler_after_brand_migration()


def _migrate_brand(cfgmod, sect) -> None:
    """Dane, ustawienia, bukiety i EPG instalacji 1.0.x (stara nazwa) -> PLMaker. Kroki idempotentne,
    bez sladow 1.0.x tylko szybkie sprawdzenie katalogow. Musi byc przed migracja 1.0 -> 1.1 (ta czyta
    selection/state/sources z nowego katalogu danych)."""

    def save_file():
        try:
            cfgmod.configfile.save()
        except Exception as exc:  # noqa: BLE001
            _log.error("Zapis ustawien po migracji nazwy nie powiodl sie: %s", log.mask(str(exc)))

    global _start_scheduler_pending
    try:
        res = migrate_brand.run(sect, CONFIG_PREFIX, list(ALL_CONFIG_KEYS), save_file)
        if isinstance(res, dict) and res.get("legacy_stopped"):
            _start_scheduler_pending = True
    except Exception as exc:  # noqa: BLE001 - migracja nie moze zablokowac ladowania wtyczki
        _log.error("Migracja nazwy produktu nie powiodla sie: %s", log.mask(str(exc)))


_start_scheduler_pending = False


def _start_scheduler_after_brand_migration() -> None:
    """Zatrzymalismy harmonogram 1.x zyjacy w pamieci (wymiana pakietu bez restartu GUI). SESSIONSTART PLMaker
    wykona sie dopiero po restarcie - do tego czasu auto-aktualizacje prowadzi harmonogram PLMaker (watek GUI)."""
    global _start_scheduler_pending
    if not _start_scheduler_pending:
        return
    import threading
    if threading.current_thread() is not threading.main_thread():
        return                      # eTimer tylko z watku GUI - sprobujemy przy nastepnym init_config
    _start_scheduler_pending = False
    try:
        from . import scheduler
        scheduler.get_scheduler().start()
        _log.info("Harmonogram %s uruchomiony po zmianie nazwy (bez restartu GUI)", PRODUCT_NAME)
    except Exception as exc:  # noqa: BLE001
        _log.warning("Harmonogram po zmianie nazwy: %s", log.mask(str(exc)))


def _config_version(sect) -> int:
    el = getattr(sect, "config_version", None)
    try:
        return int(el.value) if el is not None else CONFIG_VERSION
    except (TypeError, ValueError):
        return 1


# ---------------------------------------------------------------------------
# Options z configu
# ---------------------------------------------------------------------------
def split_list(value) -> List[str]:
    if isinstance(value, (list, tuple)):
        items = [str(x) for x in value]
    else:
        items = str(value or "").split(",")
    return [x.strip() for x in items if x.strip()]


def _coerce(name: str, default, value):
    if isinstance(default, bool):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "tak", "on")
        return bool(value)
    if isinstance(default, int):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default
    if isinstance(default, list):
        if name in ("auto_time", "epg_time") or (default and isinstance(default[0], int)):
            try:
                return [int(value[0]), int(value[1])]
            except (TypeError, ValueError, IndexError):
                return list(default)
        return split_list(value)
    if default is None:
        return value
    return str(value if value is not None else "")


def get_options() -> Options:
    """Options z config.plugins.plmaker; bez Enigmy (albo bez configu) -> Options.defaults()."""
    opts = Options.defaults()
    sect = section()
    if sect is None and _cfgmod() is not None:
        try:
            init_config()
        except Exception as exc:
            _log.warning("init_config nie powiodl sie: %s", log.mask(str(exc)))
        sect = section()
    if sect is None:
        return opts
    for f in dataclasses.fields(opts):
        el = getattr(sect, f.name, None)
        if el is None:
            continue
        try:
            setattr(opts, f.name, _coerce(f.name, getattr(opts, f.name), el.value))
        except Exception as exc:
            _log.warning("Niepoprawna wartosc ustawienia %s: %s", f.name, log.mask(str(exc)))
    for name in ("name_strip_start", "name_strip_end"):
        setattr(opts, name, clamp_strip(getattr(opts, name)))
    return opts


def _save_elements(sect, keys=None) -> None:
    for key in (ALL_CONFIG_KEYS if keys is None else keys):
        el = getattr(sect, key, None)
        if el is not None:
            el.save()


def save_config(keys=None) -> None:
    """Zapisuje config.plugins.plmaker.* i przelicza harmonogram auto-aktualizacji.
    keys = lista kluczy -> zapisuje tylko te elementy (niezapisane zmiany innych ekranow zostaja nietkniete)."""
    cfgmod = _cfgmod()
    sect = section()
    if cfgmod is not None and sect is not None:
        _save_elements(sect, keys)
        try:
            cfgmod.configfile.save()
        except Exception as exc:
            _log.error("Zapis ustawien Enigmy nie powiodl sie: %s", log.mask(str(exc)))
            raise
    try:
        log.set_level(get_options().log_level)
    except Exception:
        pass
    try:
        from . import scheduler
        scheduler.get_scheduler().reschedule()
    except Exception as exc:
        _log.warning("Nie udalo sie przeliczyc harmonogramu: %s", log.mask(str(exc)))


def _element_value(key: str, value):
    """Wartosc Pythona -> wartosc elementu configu danego klucza (select/stype = str, clock = [h, m])."""
    kind = _DEF_BY_KEY[key][1]
    if kind in ("select", "stype"):
        return str(value)
    if kind == "yesno":
        return bool(value)
    if kind == "int":
        return int(value)
    if kind == "clock":
        return [int(value[0]), int(value[1])]
    return "" if value is None else str(value)


def _set_value(sect, key: str, value) -> None:
    el = getattr(sect, key, None)
    if el is None:
        return
    el.value = _element_value(key, value)


def reset_keys(keys) -> None:
    """Przywraca domyslne wartosci podanych kluczy (bez zapisu)."""
    sect = section()
    if sect is None:
        return
    for key in keys:
        el = getattr(sect, key, None)
        if el is not None:
            el.value = el.default


# ---------------------------------------------------------------------------
# sources.json (sekrety)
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


def load_source() -> SourceConfig:
    p = compat.path(SOURCES_PATH)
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
    except Exception as exc:
        _log.warning("Plik %s jest uszkodzony (%s) - uzywam pustej konfiguracji zrodla, plik pozostaje bez zmian",
                     p, exc.__class__.__name__)
        return SourceConfig()
    _register(src)
    return src


def _reset_provider_selection_if_host_changed(src: SourceConfig) -> None:
    """Inny serwer (albo usuniety link) = inny dostawca: kategorie starego nie moga zostac na liscie jako
    "brak u dostawcy". Czyscimy wybor kategorii live/VOD/seriali bez odcisku serwera (zapis sprzed 2.1.7) -
    nastepne pobranie zaznaczy je od nowa. Grupy z odciskiem rozstrzyga reconcile (provider + _same_list):
    inny dostawca = wybor od nowa, ta sama lista pod inna domena = wybor zostaje."""
    try:
        old = load_source()
        old_host = host_from_link(old.link)
        if not old_host or old_host == host_from_link(src.link):
            return
        state = load_state()
        stats = state.get("stats")
        if (isinstance(stats, dict) and "live_in" in stats) or "stats_provider" in state:
            # liczba kanalow starego dostawcy nie moze blokowac aktualizacji nowego ("obcieta lista")
            if isinstance(stats, dict):
                stats.pop("live_in", None)
            state.pop("stats_provider", None)
            save_state(state)
        from . import selection as selmod
        from .model import SelGroup
        if not selmod.exists():
            return
        sel = selmod.load()
        cleared = False
        for kind in ("live", "vod", "series"):
            if not selmod._PROVIDER_RE.match(getattr(sel, kind).provider or ""):
                setattr(sel, kind, SelGroup())
                cleared = True
        if not cleared:
            return
        selmod.save(sel)
        _log.info("Zmiana serwera dostawcy - wybor kategorii wyczyszczony")
    except Exception as exc:  # noqa: BLE001 - zapis linku nie moze sie przez to nie udac
        _log.warning("Czyszczenie wyboru po zmianie dostawcy: %s", exc.__class__.__name__)


def save_source(src: SourceConfig) -> None:
    _ensure_data_dir()
    _register(src)
    _reset_provider_selection_if_host_changed(src)
    payload = {"version": _SOURCES_VERSION, "source": dataclasses.asdict(src)}
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    p = compat.path(SOURCES_PATH)
    compat.atomic_write_text(p, text, 0o600)
    _chmod(p, 0o600)
    _log.info("Zapisano zrodlo: %s", mask_source(src))


def host_from_link(link: str) -> str:
    """'http://Host.Example:8080/get.php?...' -> 'host.example:8080' (do source_name i podsumowania S4)."""
    link = (link or "").strip()
    if not link:
        return ""
    try:
        from urllib.parse import urlsplit
        parts = urlsplit(link if "://" in link else "http://" + link)
        host = (parts.hostname or "").lower()
        if not host:
            return ""
        port = parts.port
        if (parts.scheme.lower(), port) in (("http", 80), ("https", 443)):
            port = None  # jawny port domyslny to ten sam serwer (inaczej inny odcisk i wybor od nowa)
        return "%s:%d" % (host, port) if port else host
    except ValueError:
        return ""


def provider_fingerprint(link: str) -> str:
    """Skrot serwera dostawcy (sha1 hosta, 12 znakow) do selection.json - bez samego adresu. Link do pliku
    bez hosta: skrot sciezki. Pusty link: ""."""
    key = host_from_link(link) or (link or "").strip()
    if not key:
        return ""
    import hashlib
    return hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:12]


def mask_secret(value: str) -> str:
    """Nawet pierwszego znaku loginu nie pokazujemy (UI, log)."""
    return "***" if value else ""


def mask_source(src: SourceConfig) -> dict:
    _register(src)
    return {
        "link": log.mask_link(src.link) if src.link else "",
        "username": mask_secret(src.username),
        "password": "***" if src.password else "",
    }


# ---------------------------------------------------------------------------
# overrides.json / state.json / channels_index.json
# ---------------------------------------------------------------------------
def _load_json_dict(rel: str) -> dict:
    p = compat.path(rel)
    if not os.path.exists(p):
        return {}
    try:
        data = json.loads(compat.read_text(p, "") or "{}")
    except Exception as exc:
        _log.warning("Nie mozna odczytac %s (%s) - pomijam", p, exc.__class__.__name__)
        return {}
    return data if isinstance(data, dict) else {}


def load_overrides() -> dict:
    return _load_json_dict(OVERRIDES_PATH)


def save_overrides(data: dict) -> None:
    _ensure_data_dir()
    text = json.dumps(data or {}, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    p = compat.path(OVERRIDES_PATH)
    compat.atomic_write_text(p, text, 0o600)
    _chmod(p, 0o600)


def load_state() -> dict:
    return _load_json_dict(STATE_PATH)


def save_state(state: dict) -> None:
    _ensure_data_dir()
    text = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n"
    p = compat.path(STATE_PATH)
    compat.atomic_write_text(p, text, 0o600)
    _chmod(p, 0o600)


_INDEX_FORBIDDEN_KEYS = ("url", "stream_url", "logo", "logo_url", "epg_url", "link", "username", "password",
                         "user", "pass")


def _scrub(obj, secrets: List[str]):
    """Usuwa klucze z adresami/sekretami i maskuje znane sekrety w napisach (rekurencyjnie)."""
    if isinstance(obj, dict):
        return {k: _scrub(v, secrets) for k, v in obj.items() if str(k).lower() not in _INDEX_FORBIDDEN_KEYS}
    if isinstance(obj, (list, tuple)):
        return [_scrub(v, secrets) for v in obj]
    if isinstance(obj, str):
        s = obj
        if "://" in s:
            s = log.mask_link(s)
        for sec in secrets:
            if sec and sec in s:
                s = s.replace(sec, "***")
        return s
    return obj


def _known_secrets() -> List[str]:
    try:
        src = load_source()
    except Exception:
        return []
    return [v for v in (src.password, src.username) if v and len(v) >= 3]


def load_channels_index() -> Optional[dict]:
    """channels_index.json (UX_SPEC 6.3) albo None (brak, uszkodzony, zla wersja)."""
    p = compat.path(CHANNELS_INDEX_PATH)
    if not os.path.exists(p):
        return None
    try:
        data = json.loads(compat.read_text(p, "") or "null")
    except Exception as exc:
        _log.warning("Nie mozna odczytac %s (%s) - pomijam", p, exc.__class__.__name__)
        return None
    if not isinstance(data, dict):
        return None
    try:
        ver = int(data.get("version", 0))
    except (TypeError, ValueError):
        return None
    if ver != CHANNELS_INDEX_VERSION:
        _log.warning("channels_index.json w nieznanej wersji %r - pomijam", data.get("version"))
        return None
    if not isinstance(data.get("categories"), dict):
        data["categories"] = {}
    if not isinstance(data.get("channels"), list):
        data["channels"] = []
    return data


def save_channels_index(data: dict) -> None:
    """Zapis atomowy channels_index.json (0644). Klucze z adresami i znane sekrety sa usuwane."""
    if not isinstance(data, dict):
        raise ValueError("channels_index: oczekiwano dict")
    clean = _scrub(dict(data), _known_secrets())
    clean["version"] = CHANNELS_INDEX_VERSION
    clean.setdefault("built", int(time.time()))
    clean.setdefault("categories", {})
    clean.setdefault("channels", [])
    _ensure_data_dir()
    text = json.dumps(clean, ensure_ascii=False, separators=(",", ":")) + "\n"
    p = compat.path(CHANNELS_INDEX_PATH)
    compat.atomic_write_text(p, text, 0o644)
    _chmod(p, 0o644)


# ---------------------------------------------------------------------------
# Migracja 1.0.x -> 1.1 (UX_SPEC 7)
# ---------------------------------------------------------------------------
def _read_settings_lines() -> Dict[str, str]:
    """{klucz: tekst} z /etc/enigma2/settings dla config.plugins.plmaker.* (brak pliku -> {}), uzupelnione
    wierszami instalacji 1.0.x pod stara nazwa (migrate_brand) - nowe wiersze maja pierwszenstwo."""
    out = migrate_brand.read_settings_lines(migrate_brand.LEGACY_CONFIG_PREFIX)
    out.update(migrate_brand.read_settings_lines(CONFIG_PREFIX))
    return out


def _was_saved(el, key: str, lines: Dict[str, str]) -> bool:
    if key in lines:
        return True
    try:
        if el.saved_value is not None:
            return True
    except Exception:
        pass
    try:
        return el.value != el.default
    except Exception:
        return False


def _old_value(sect, key: str, lines: Dict[str, str]):
    """Wartosc z 1.0: dla kluczy ze zmieniona domyslna - zapisana albo domyslna z 1.0."""
    el = getattr(sect, key, None)
    if el is None:
        d = _DEF_BY_KEY[key]
        return OLD_DEFAULTS_1_0.get(key, d[2])
    if key in OLD_DEFAULTS_1_0 and not _was_saved(el, key, lines):
        return OLD_DEFAULTS_1_0[key]
    return el.value


def _is_upgrade(sect, lines: Dict[str, str]) -> bool:
    """True gdy to instalacja 1.0.x (zapisane ustawienia, stan po aktualizacji albo slady 1.0), False = nowa."""
    if any(k != "config_version" for k in lines):
        return True
    for key in ALL_CONFIG_KEYS:
        if key == "config_version":
            continue
        el = getattr(sect, key, None)
        if el is None:
            continue
        try:
            if el.saved_value is not None or el.value != el.default:
                return True
        except Exception:
            continue
    # Sam link i sam state.json (first_run_autoupdate z install.sh / cli link --first-run) to nowa
    # instalacja; 1.0 zostawia w stanie slad prawdziwej aktualizacji albo pliki pod stara nazwa.
    st = load_state() or {}
    if any(k in st for k in ("last_run", "last_update", "files", "stats")):
        return True
    try:
        return migrate_brand.legacy_present()
    except Exception:  # noqa: BLE001
        return False


def _backup_settings(lines: Dict[str, str], sect) -> None:
    p = compat.path(MIGRATION_BACKUP_PATH)
    if os.path.exists(p):
        return
    out = ["# PLMaker 1.0 -> 1.1: kopia ustawien sprzed migracji (%s)"
           % time.strftime("%Y-%m-%d %H:%M:%S"),
           "# Wiersze z /etc/enigma2/settings (z oryginalnym przedrostkiem - do wklejenia przy powrocie do 1.0):"]
    for prefix in (migrate_brand.LEGACY_CONFIG_PREFIX, CONFIG_PREFIX):
        try:
            own = migrate_brand.read_settings_lines(prefix)
        except Exception:  # noqa: BLE001
            own = {}
        out += ["%s%s=%s" % (prefix, k, v) for k, v in sorted(own.items())]
    seen = set(migrate_brand.read_settings_lines(migrate_brand.LEGACY_CONFIG_PREFIX)) | \
        set(migrate_brand.read_settings_lines(CONFIG_PREFIX))
    out += ["%s%s=%s" % (CONFIG_PREFIX, k, v) for k, v in sorted(lines.items()) if k not in seen]
    out.append("# Wartosci w pamieci w chwili migracji:")
    for key in ALL_CONFIG_KEYS:
        el = getattr(sect, key, None)
        if el is not None:
            out.append("%s%s=%s" % (CONFIG_PREFIX, key, el.value))
    _ensure_data_dir()
    compat.atomic_write_text(p, "\n".join(out) + "\n", 0o600)
    _chmod(p, 0o600)


def favourite_keys(names: List[str]) -> List[str]:
    """Nazwy kanalow -> klucze (alias_key albo norm_key), jak cleaner liczy klucz kanalu."""
    keys = []  # type: List[str]
    try:
        from . import cleaner
        aliases = cleaner.load_aliases()
    except Exception as exc:
        _log.warning("Baza aliasow niedostepna (%s) - klucze ulubionych z samej nazwy", exc.__class__.__name__)
        cleaner, aliases = None, None
    for name in names:
        key = ""
        if cleaner is not None:
            try:
                key = cleaner.fix_typos(cleaner.norm(name))
                entry = aliases.lookup(key) if (aliases is not None and key) else None
                if entry is not None and getattr(entry, "key", ""):
                    key = entry.key
            except Exception:
                key = ""
        if not key:
            from .selection import fold
            import re as _re
            key = _re.sub(r"[^a-z0-9]+", "", fold(name).lower())
        if key and key not in keys:
            keys.append(key)
    return keys


def _had_default_favourites(lines: Dict[str, str]) -> bool:
    """Czy instalacja 1.0.x faktycznie budowala domyslne Ulubione. 1.0.0 nie ma klucza favourites_default
    i przy pustej liscie NIE tworzy bukietu Ulubione; 1.0.1 tworzy (domyslnie True, Enigma nie zapisuje
    wartosci domyslnej). Wersji nie da sie odczytac, wiec decyduje stan: jawny wiersz w settings -> tak;
    1.0.x zbudowal juz bukiety (pliki albo state.json "files") i wsrod nich NIE ma ulubionych -> nie
    (to 1.0.0 - nie dokladamy bukietu, o ktory nikt nie prosil); brak sladow aktualizacji -> domyslne 1.0.1."""
    if "favourites_default" in lines:
        return True
    ours = ("userbouquet.plmaker_", migrate_brand.LEGACY_BOUQUET_PREFIX)
    try:
        names = [n for n in os.listdir(compat.path(compat.ETC_E2)) if n.startswith(ours) and n.endswith(".tv")]
    except OSError:
        names = []
    try:
        files = [f for f in (load_state().get("files") or []) if isinstance(f, str) and f.startswith(ours)]
    except Exception:  # noqa: BLE001
        files = []
    built = names + files
    if not built:
        return True
    return any(n.endswith("_ulubione.tv") for n in built)


def _default_favourite_names() -> List[str]:
    try:
        from . import cleaner
        names = list(getattr(cleaner, "DEFAULT_FAVOURITES", []) or [])
        if names:
            return names
    except Exception:
        pass
    from .selection import _FALLBACK_DEFAULT_FAVOURITES
    return list(_FALLBACK_DEFAULT_FAVOURITES)


def migrate() -> None:
    """Jednorazowa migracja ustawien 1.0.x -> 1.1 (config_version < 2). Idempotentna.

    Nowa instalacja: tylko config_version = 2. Aktualizacja z 1.0: kopia wierszy ustawien do
    migration_1_0.txt, przeniesienie list do selection.json (UX_SPEC 7), pola legacy na domyslne.
    """
    global _migrating, _fresh_install
    cfgmod = _cfgmod()
    sect = section()
    if cfgmod is None or sect is None or _config_version(sect) >= CONFIG_VERSION:
        return
    from . import selection as selmod
    _migrating = True
    _fresh_install = False
    try:
        lines = _read_settings_lines()
        fresh = not _is_upgrade(sect, lines)
        if selmod.exists() or fresh:
            _fresh_install = fresh
            # nowa instalacja (albo juz po migracji - selection.json tworzy dopiero 1.1). Wersja trafi do
            # /etc/enigma2/settings przy najblizszym zapisie configu; do tego czasu selection.json jest
            # znacznikiem, ze to nie jest instalacja 1.0 (inaczej zapisany pozniej link wygladalby jak 1.0).
            _set_value(sect, "config_version", CONFIG_VERSION)
            sect.config_version.save()
            if not selmod.exists():
                try:
                    selmod.save(selmod.default_selection())
                except Exception as exc:
                    _log.warning("Nie zapisano selection.json: %s", exc.__class__.__name__)
            _log.info("Nowa instalacja - konfiguracja %s w wersji %d", PRODUCT_NAME, CONFIG_VERSION)
            return
        _log.info("Migracja ustawien PLMaker 1.0 -> 1.1")
        _backup_settings(lines, sect)

        def old(key):
            return _old_value(sect, key, lines)

        sel = selmod.load() if selmod.exists() else selmod.default_selection()
        th = {it.id: it for it in sel.thematic.items}
        notes = []  # type: List[str]

        # uklad: dotychczasowy (tematyczny), pytanie S20
        _set_value(sect, "bouquet_layout", "thematic")
        _set_value(sect, "layout_asked", False)
        # zmienione wartosci domyslne - zapis jawny wartosci z 1.0
        prefix = str(old("bouquet_prefix") or "")
        if prefix.strip() == migrate_brand.LEGACY_NAME:
            sect.bouquet_prefix.value = sect.bouquet_prefix.default     # stara nazwa -> domyslny "IPTV" (1.1.2)
        else:
            _set_value(sect, "bouquet_prefix", prefix)
        _set_value(sect, "show_quality_suffix", bool(old("show_quality_suffix")))
        # wersje kanalu 1.0 (domyslnie "stabilna HD") - jawnie, migrate_120 zamieni na rownowazna kolejnosc
        _set_value(sect, "quality_pref", str(old("quality_pref") or "hd_first"))
        sort_live = str(old("sort_live") or "canonical")
        _set_value(sect, "sort_live", sort_live if sort_live in dict(CHOICES["sort_live"]) else "canonical")

        # miasta TVP3
        mode = str(old("regional_mode"))
        if mode == "all":
            sel.regional = list(REGIONAL_KEYS)
        elif mode == "none":
            sel.regional = []
        else:
            sel.regional = selmod.city_keys(split_list(old("regional_list")))

        # ulubione
        names = split_list(old("favourites"))
        if names:
            sel.favourites = Favourites(on=True, name=sel.favourites.name or "Ulubione",
                                        position=sel.favourites.position, keys=favourite_keys(names))
        elif bool(old("favourites_default")) and _had_default_favourites(lines):
            sel.favourites = Favourites(on=True, name=sel.favourites.name or "Ulubione",
                                        position=sel.favourites.position,
                                        keys=favourite_keys(_default_favourite_names()))
            notes.append(FAVOURITES_DEFAULT_NOTE)
        else:
            sel.favourites.on = False

        # tematy
        if "radio" in th:
            th["radio"].on = bool(old("radio_enabled"))
        if "swiateczne" in th:
            th["swiateczne"].on = bool(old("holiday_enabled"))
        ppv_sep = str(old("ppv_mode")) == "separate"
        if "ppv" in th:
            th["ppv"].on = ppv_sep
        if "dorosli" in th:
            th["dorosli"].on = str(old("adult_mode")) == "separate"

        # kanaly na zywo
        if not bool(old("live_enabled")):
            for it in sel.thematic.items:
                it.on = False
            sel.live.items = []
            sel.live.all_off = True
            sel.live.ppv_pending = False
            sel.live.preselect_pending = False
        else:
            sel.live.ppv_pending = ppv_sep
            if not sel.live.items:
                # 1.0 bral wszystkie kategorie (filtr kraju/PPV/18+ na poziomie kanalow) - pierwszy
                # reconcile zaznaczy wszystkie, zeby uklad tematyczny zbudowal to samo co 1.0
                sel.live.preselect_pending = True
                sel.live.preselect_mode = "all"

        # filmy i seriale
        for kind, en_key, cats_key, only_key in (("vod", "vod_enabled", "vod_categories", "vod_only_pl"),
                                                 ("series", "series_enabled", "series_categories",
                                                  "series_only_pl")):
            g = sel.group(kind)
            ids = split_list(old(cats_key))
            if ids:
                have = g.by_id()
                for cid in ids:
                    if cid in have:
                        have[cid].on = True
                    else:
                        g.items.append(SelItem(id=cid, on=True))
                g.all_off = True                   # pozostale kategorie dojda odznaczone, bez NOWA
                g.preselect_pending = False
            elif bool(old(en_key)) and not g.items:
                g.preselect_pending = True
                g.preselect_mode = "pl" if bool(old(only_key)) else "all"

        # program TV
        _set_value(sect, "epg_schedule", "after_update" if bool(old("epg_run_after_update")) else "epgimport")

        # koniec: legacy na domyslne, wersja, zapis
        for key in LEGACY_KEYS:
            el = getattr(sect, key, None)
            if el is not None:
                el.value = el.default
        _set_value(sect, "config_version", CONFIG_VERSION)
        selmod.save(sel)
        if notes:
            try:
                state = load_state()
                state["migration_notes"] = list(dict.fromkeys(list(state.get("migration_notes") or []) + notes))
                save_state(state)
            except Exception as exc:
                _log.warning("Nie zapisano uwag migracji: %s", exc.__class__.__name__)
        _save_elements(sect)
        cfgmod.configfile.save()
        _log.info("Migracja zakonczona: uklad tematyczny, miasta %d, ulubione %s (%d), filmy %d kat., seriale %d kat.",
                  len(sel.regional), "wl." if sel.favourites.on else "wyl.", len(sel.favourites.keys),
                  len(sel.vod.items), len(sel.series.items))
    finally:
        _migrating = False


# ---------------------------------------------------------------------------
# Migracja 1.1.x -> 1.1.2 (UX_SPEC §13a, §14): jednorazowo, znacznik w state.json
# ---------------------------------------------------------------------------
MIGRATION_112_KEY = "migrated_1_1_2"
FIRST_RUN_BOUQUETS_KEY = "first_run_bouquets_asked"    # state.json: pytanie §14.2 juz zadane (ustawia UI)
_fresh_install = False      # migrate() w tym uruchomieniu rozpoznal nowa instalacje


def _saved_explicitly(sect, key: str, lines: Dict[str, str]) -> bool:
    """Wartosc zapisana jawnie (wiersz w /etc/enigma2/settings albo saved_value) - nie domyslna."""
    if key in lines:
        return True
    el = getattr(sect, key, None)
    try:
        return el is not None and el.saved_value is not None
    except Exception:  # noqa: BLE001
        return False


def migrate_112() -> None:
    """Zmiany domyslnych 1.1.2 dla istniejacych instalacji (raz, znacznik MIGRATION_112_KEY w state.json):
    - "Ten sam kanal w kilku bukietach": uklad dostawcy z "once" -> "each"; tematyczny zostaje przy swojej
      wartosci (dotad niezapisane "once" - zapis jawny, bo domyslna zmienila sie na "each");
    - przedrostek: niezapisany = nowe domyslne (wl., "IPTV"); jawnie zapisany wlasny tekst zostaje;
    - auto-aktualizacja i harmonogram EPG: niezapisane = nowe domyslne (dzieje sie samo przez zmiane domyslnych
      elementow configu - jawnie zapisane wartosci uzytkownika zostaja).
    Nowa instalacja: tylko znacznik."""
    global _fresh_install
    cfgmod = _cfgmod()
    sect = section()
    if cfgmod is None or sect is None:
        return
    state = load_state()
    if state.get(MIGRATION_112_KEY):
        return
    fresh, _fresh_install = _fresh_install, False
    changed = []  # type: List[str]
    if not fresh:
        lines = _read_settings_lines()
        layout = str(getattr(getattr(sect, "bouquet_layout", None), "value", "provider"))
        dup = getattr(sect, "dup_scope", None)
        if dup is not None:
            if layout != "thematic":
                if dup.value == "once":
                    dup.value = "each"
                    changed.append("dup_scope")
            elif not _saved_explicitly(sect, "dup_scope", lines):
                dup.value = "once"              # stara domyslna - uklad tematyczny zachowuje zachowanie
                changed.append("dup_scope")
        pfx = getattr(sect, "bouquet_prefix", None)
        if pfx is not None and _saved_explicitly(sect, "bouquet_prefix", lines) and not str(pfx.value).strip():
            # jawnie pusty przedrostek (np. po migracji 1.0) = bez przedrostka; tekst wraca do domyslnego
            pfx.value = pfx.default
            if getattr(sect, "bouquet_prefix_on", None) is not None:
                sect.bouquet_prefix_on.value = False
            changed += ["bouquet_prefix", "bouquet_prefix_on"]
        if changed:
            _save_elements(sect, changed)
            try:
                cfgmod.configfile.save()
            except Exception as exc:  # noqa: BLE001
                _log.error("Zapis ustawien po migracji 1.1.2 nie powiodl sie: %s", log.mask(str(exc)))
    state[MIGRATION_112_KEY] = int(time.time())
    try:
        save_state(state)
    except Exception as exc:  # noqa: BLE001
        _log.warning("Nie zapisano znacznika migracji 1.1.2: %s", exc.__class__.__name__)
        return
    _log.info("Migracja 1.1.2: %s", ", ".join(changed) if changed else ("nowa instalacja" if fresh else "bez zmian"))


# ---------------------------------------------------------------------------
# Migracja 1.2 (UX_SPEC §14.6): "Wersje kanalu" 1.1 -> kolejnosc jakosci. Idempotentna, bez znacznika.
# ---------------------------------------------------------------------------
LEGACY_QUALITY_ORDERS = {"hd_first": "HD,FHD,UHD,RAW,SD", "uhd_first": "UHD,FHD,HD,RAW,SD",
                         "raw_first": "RAW,HD,FHD,UHD,SD"}


def quality_migration(pref: str, order: Optional[str], order_saved: bool) -> Tuple[str, str]:
    """(quality_pref, quality_order) po migracji: wartosc 1.1 -> "order" + rownowazna kolejnosc (jawnie
    zapisana kolejnosc uzytkownika zostaje). Inne wartosci bez zmian."""
    pref = str(pref or "")
    if pref in LEGACY_QUALITY_ORDERS:
        new_order = order if (order_saved and order) else LEGACY_QUALITY_ORDERS[pref]
        return "order", str(new_order)
    return pref, str(order or "")


def migrate_120() -> None:
    """Jawnie zapisane "Wersje kanalu" z 1.1 (hd_first/uhd_first/raw_first) -> "wg kolejnosci jakosci" z
    rownowazna kolejnoscia. Niezapisane (dotychczasowa domyslna) dostaja nowe domyslne same (zmiana
    domyslnej elementu configu). Nowe klucze 1.2 (test strumieni, zagraniczne, wydarzenia) maja domyslne
    "wyl.", wiec istniejace instalacje nic nie zyskuja ani nie traca."""
    cfgmod = _cfgmod()
    sect = section()
    if cfgmod is None or sect is None:
        return
    el = getattr(sect, "quality_pref", None)
    order_el = getattr(sect, "quality_order", None)
    if el is None or order_el is None or str(el.value) not in LEGACY_QUALITY_ORDERS:
        return
    lines = _read_settings_lines()
    pref, order = quality_migration(el.value, order_el.value, _saved_explicitly(sect, "quality_order", lines))
    old = el.value
    el.value = pref
    order_el.value = order
    _save_elements(sect, ["quality_pref", "quality_order"])
    try:
        cfgmod.configfile.save()
    except Exception as exc:  # noqa: BLE001
        _log.error("Zapis ustawien po migracji 1.2 nie powiodl sie: %s", log.mask(str(exc)))
    _log.info("Migracja 1.2: wersje kanalu %s -> kolejnosc %s", old, order)


# ---------------------------------------------------------------------------
# Migracja 2.0: "Odświeżanie list filmów (godz.)" (player_cache_h) -> osobny harmonogram filmow i seriali.
# Jednorazowa: dziala, gdy player_cache_h bylo zapisane jawnie; potem czysci stary klucz (inaczej wybor
# "codziennie" = domyslny, niezapisany, wracalby po restarcie do "co 12 h").
# ---------------------------------------------------------------------------
def media_auto_from_cache_hours(hours) -> str:
    """Dawne 'co N godzin' -> nowy wybor: do 12 h - 'co 12 h', dluzej - 'codziennie o godzinie'."""
    try:
        h = int(hours)
    except (TypeError, ValueError):
        return "daily"
    return "12" if 0 < h <= 12 else "daily"


def migrate_200() -> None:
    cfgmod = _cfgmod()
    sect = section()
    if cfgmod is None or sect is None:
        return
    media = getattr(sect, "media_auto", None)
    old = getattr(sect, "player_cache_h", None)
    if media is None or old is None:
        return
    lines = _read_settings_lines()
    if not _saved_explicitly(sect, "player_cache_h", lines):
        return                      # nowa instalacja / juz zmigrowane (stary klucz wyczyszczony)
    if not _saved_explicitly(sect, "media_auto", lines):
        media.value = media_auto_from_cache_hours(old.value)
    hours = old.value
    old.value = old.default         # saved_value=None -> wiersz player_cache_h znika z settings, bez ponownej migracji
    _save_elements(sect, ["media_auto", "player_cache_h"])
    try:
        cfgmod.configfile.save()
    except Exception as exc:  # noqa: BLE001
        _log.error("Zapis ustawien po migracji 2.0 nie powiodl sie: %s", log.mask(str(exc)))
    _log.info("Migracja 2.0: odswiezanie list filmow co %s h -> %s", hours, media.value)


# ---------------------------------------------------------------------------
# Eksport / import konfiguracji (UX_SPEC 11.4) - bez linku, loginu i hasla
# ---------------------------------------------------------------------------
EXPORT_KEYS = tuple(k for k in CONFIG_KEYS if k not in _EXPORT_EXCLUDE)


def default_export_path(now: Optional[float] = None) -> str:
    stamp = time.strftime("%Y-%m-%d_%H%M", time.localtime(now if now is not None else time.time()))
    name = "plmaker-config-%s.json" % stamp
    hdd = compat.path(compat.HDD_DIR)
    if os.path.isdir(hdd) and compat.media_mounted(hdd) and os.access(hdd, os.W_OK):
        return os.path.join(hdd, name)
    return os.path.join(compat.path("/tmp"), name)


def _jsonable(v):
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


def build_export() -> dict:
    """Konfiguracja do przeniesienia na inny dekoder: ustawienia (bez sekretow), selection, overrides."""
    from . import selection as selmod
    opts = get_options()
    settings_out = {k: _jsonable(getattr(opts, k)) for k in EXPORT_KEYS}
    try:
        from . import __version__ as ver
    except Exception:  # pragma: no cover
        ver = ""
    payload = {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "created": int(time.time()),
        "plugin_version": ver,
        "settings": settings_out,
        "selection": selmod.to_dict(selmod.load()),
        "overrides": load_overrides(),
    }
    return _scrub(payload, _known_secrets())


def export_config(path: Optional[str] = None) -> str:
    """Zapisuje konfiguracje do pliku JSON (0600). path: plik, katalog albo None (domyslnie /media/hdd lub
    /tmp). Zwraca sciezke zapisanego pliku."""
    if not path:
        target = default_export_path()
    elif os.path.isdir(path):
        target = os.path.join(path, os.path.basename(default_export_path()))
    else:
        target = path
    text = json.dumps(build_export(), ensure_ascii=False, indent=1, sort_keys=False) + "\n"
    compat.atomic_write_text(target, text, 0o600)
    _chmod(target, 0o600)
    _log.info("Wyeksportowano ustawienia do %s", target)
    return target


def _validate_setting(key: str, value):
    """Wartosc z pliku -> wartosc poprawna dla Options albo ValueError."""
    default = getattr(Options.defaults(), key)
    kind, _d, params = _DEF_BY_KEY[key][1], _DEF_BY_KEY[key][2], _DEF_BY_KEY[key][3]
    if isinstance(default, bool):
        if not isinstance(value, (bool, int, str)):
            raise ValueError(key)
        return _coerce(key, default, value)
    if kind == "int":
        if isinstance(value, bool):
            raise ValueError(key)
        n = int(value)
        lo, hi = params
        return max(lo, min(hi, n))
    if kind == "stype":
        n = int(value)
        if n not in STYPE_LABELS:
            raise ValueError(key)
        return n
    if kind == "clock":
        h, m = int(value[0]), int(value[1])
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError(key)
        return [h, m]
    if kind == "select":
        keys = [str(k) for k, _l in _choices_for(key)]
        if str(value) not in keys:
            raise ValueError(key)
        return _coerce(key, default, str(value))
    if value is None or isinstance(value, (dict, list)):
        raise ValueError(key)
    return str(value)


def _sel_lines(old: dict, new: dict) -> List[str]:
    out = []

    def cnt(group):
        items = (group or {}).get("items") or []
        return sum(1 for it in items if it.get("on")), len(items)

    for kind, lab in (("live", "Bukiety kanałów"), ("thematic", "Tematy bukietów"), ("vod", "Kategorie filmów"),
                      ("series", "Kategorie seriali")):
        if (old.get(kind) or {}) != (new.get(kind) or {}):
            a, b = cnt(old.get(kind)), cnt(new.get(kind))
            out.append("%s: zaznaczone %d z %d → %d z %d" % (lab, a[0], a[1], b[0], b[1]))
    if (old.get("regional") or []) != (new.get("regional") or []):
        from .selection import regional_summary
        out.append("Kanały regionalne TVP3: %s → %s" % (regional_summary(old.get("regional") or []),
                                                         regional_summary(new.get("regional") or [])))
    if (old.get("favourites") or {}) != (new.get("favourites") or {}):
        fo, fn = old.get("favourites") or {}, new.get("favourites") or {}
        out.append("Własny bukiet ulubionych: %s, %d kanałów → %s, %d kanałów"
                   % ("wł." if fo.get("on") else "wył.", len(fo.get("keys") or []),
                      "wł." if fn.get("on") else "wył.", len(fn.get("keys") or [])))
    return out


def apply_config_values(new_values) -> None:
    """Ustawia i zapisuje elementy configu Enigmy (config.plugins.plmaker.*) + przelicza harmonogram.
    TYLKO w watku GUI: configfile.save() i eTimer harmonogramu nie sa bezpieczne z watku roboczego."""
    if not new_values:
        return
    sect = section()
    if sect is None:
        _log.warning("Brak configu Enigmy - ustawienia z pliku pominiete")
        return
    for key, v in new_values.items():
        _set_value(sect, key, v)
    save_config(keys=list(new_values))


def import_config(path: str, dry_run: bool = True, apply_config: bool = True) -> dict:
    """Wczytuje plik eksportu. dry_run=True: tylko roznice. dry_run=False: zapisuje (z kopia before_import.json).
    apply_config=False (import z watku roboczego): pliki selection/overrides sa zapisywane, a ustawienia configu
    Enigmy wracaja w diff["new_values"] - wywolujacy stosuje je w watku GUI przez apply_config_values().

    Zwraca dict: ok, error, settings [(klucz, etykieta, stara, nowa)], selection [opisy], overrides
    {added, changed, removed}, skipped [klucze odrzucone], lines [tekst do podgladu], applied.
    Link, login i haslo nigdy nie sa importowane."""
    from . import selection as selmod
    diff = {"ok": False, "error": "", "settings": [], "selection": [], "overrides":
            {"added": 0, "changed": 0, "removed": 0}, "skipped": [], "lines": [], "applied": False}
    try:
        data = json.loads(compat.read_text(path, "") or "null")
    except Exception:
        diff["error"] = "Plik nie jest poprawnym plikiem ustawień %s." % PRODUCT_NAME
        return diff
    if not isinstance(data, dict) or data.get("format") != EXPORT_FORMAT \
            or not isinstance(data.get("settings") or {}, dict):
        diff["error"] = "Plik nie jest poprawnym plikiem ustawień %s." % PRODUCT_NAME
        return diff
    try:
        ver = int(data.get("version", 0))
    except (TypeError, ValueError):
        ver = 0
    if ver < 1 or ver > EXPORT_VERSION:
        diff["error"] = "Nieobsługiwana wersja pliku ustawień (%s)." % data.get("version")
        return diff

    # ustawienia
    cur = get_options()
    new_values = {}
    for key, value in (data.get("settings") or {}).items():
        if key not in EXPORT_KEYS:
            diff["skipped"].append(str(key))
            continue
        try:
            v = _validate_setting(key, value)
        except (TypeError, ValueError, IndexError, OverflowError):      # OverflowError: 1e999 -> int(inf)
            diff["skipped"].append(key)
            continue
        if v != getattr(cur, key):
            new_values[key] = v
            diff["settings"].append((key, LABELS.get(key, key), choice_label(key, getattr(cur, key)),
                                     choice_label(key, v)))

    # wybor bukietow
    new_sel = None
    if isinstance(data.get("selection"), dict):
        try:
            new_sel = selmod.from_dict(data["selection"])
        except ValueError:
            diff["skipped"].append("selection")
    if new_sel is not None:
        diff["selection"] = _sel_lines(selmod.to_dict(selmod.load()), selmod.to_dict(new_sel))

    # korekty kanalow
    new_ovr = data.get("overrides")
    if isinstance(new_ovr, dict):
        new_ovr = {str(k): v for k, v in new_ovr.items() if isinstance(v, dict)}
        old_ovr = load_overrides()
        diff["overrides"] = {
            "added": sum(1 for k in new_ovr if k not in old_ovr),
            "changed": sum(1 for k in new_ovr if k in old_ovr and old_ovr[k] != new_ovr[k]),
            "removed": sum(1 for k in old_ovr if k not in new_ovr),
        }
    else:
        new_ovr = None

    lines = []
    if diff["settings"]:
        lines.append("Ustawienia:")
        lines += ["  %s: %s → %s" % (lab, a, b) for _k, lab, a, b in diff["settings"]]
    if diff["selection"]:
        lines.append("Wybór bukietów:")
        lines += ["  " + s for s in diff["selection"]]
    o = diff["overrides"]
    if any(o.values()):
        lines.append("Zmiany kanałów (nazwy, ukrycie, wersja, program TV): nowe %d, zmienione %d, usunięte %d"
                     % (o["added"], o["changed"], o["removed"]))
    if not lines:
        lines.append("Plik zawiera takie same ustawienia jak obecne.")
    lines.append("Link, login i hasło nie zmienią się.")
    diff["lines"] = lines
    diff["ok"] = True
    if dry_run:
        return diff

    # zastosowanie (z kopia obecnej konfiguracji)
    try:
        _ensure_data_dir()
        backup = compat.path(BEFORE_IMPORT_PATH)
        compat.atomic_write_text(backup, json.dumps(build_export(), ensure_ascii=False, indent=1) + "\n", 0o600)
        _chmod(backup, 0o600)
    except Exception as exc:
        _log.warning("Kopia przed importem nie powiodla sie: %s", exc.__class__.__name__)
    diff["new_values"] = dict(new_values)
    if apply_config:
        apply_config_values(new_values)
    if new_sel is not None:
        selmod.save(new_sel)
    if new_ovr is not None:
        save_overrides(new_ovr)
    diff["applied"] = True
    _log.info("Zaimportowano ustawienia z %s: %d ustawien, wybor %s, korekty %s", path, len(new_values),
              "tak" if new_sel is not None else "nie", "tak" if new_ovr is not None else "nie")
    return diff


def format_import_diff(diff: dict) -> str:
    if not diff.get("ok"):
        return diff.get("error") or "Nie można wczytać pliku ustawień."
    return "\n".join(diff.get("lines") or [])
