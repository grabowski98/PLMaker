# -*- coding: utf-8 -*-
# PLMaker - wlasny feed opkg: plik /etc/opkg/plmaker-feed.conf, dzieki ktoremu PLMaker aktualizuje sie
# przez "Aktualizacja oprogramowania" Enigmy (opkg update/upgrade). Feed publikuje .github/workflows/feed.yml
# na GitHub Pages. Uzywane przez przelacznik "Aktualizacje przez menedżer pakietów" (klucz feed_enabled).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Bez importow enigma2 - testowalne na PC (sciezki przez compat.path, zapis atomowy).
from __future__ import annotations

import os
import re

from . import compat, log

_log = log.get_logger(__name__)

FEED_NAME = "plmaker"
FEED_URL = "https://grabowski98.github.io/PLMaker/feed"
# GitHub Pages z feedem nie jest jeszcze opublikowane (404) - True dopiero po wlaczeniu Pages, za zgoda autora.
# Do tego czasu przelacznik jest ukryty, a apply_setting(True) niczego nie zapisuje (opkg update dawal blad).
FEED_PUBLISHED = False
OPKG_DIR = "/etc/opkg"
CONF_PATH = OPKG_DIR + "/plmaker-feed.conf"
SETTING_KEY = "feed_enabled"
SETTING_LABEL = "Aktualizacje przez menedżer pakietów"
SETTING_DESCRIPTION = ("Dodaje źródło pakietów PLMaker do systemu. Nowe wersje pojawią się wtedy w "
                       "Menu → Konfiguracja → Aktualizacja oprogramowania, razem z innymi pakietami.")
UPDATE_COMMAND = "opkg update"

_URL_RE = re.compile(r"^https://[A-Za-z0-9.-]+(?::\d+)?(?:/[A-Za-z0-9._~%/-]*)?$")
_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class FeedError(Exception):
    """Blad z polskim komunikatem dla uzytkownika."""


def conf_path() -> str:
    return compat.path(CONF_PATH)


def conf_text(url: str = FEED_URL, name: str = FEED_NAME) -> str:
    """'src/gz plmaker https://.../feed\\n'. Tylko https i bezpieczne znaki (plik czyta opkg jako root)."""
    url = str(url or "").strip().rstrip("/")
    if not _URL_RE.match(url):
        raise FeedError("Niepoprawny adres feedu: %s" % url)
    if not _NAME_RE.match(str(name or "")):
        raise FeedError("Niepoprawna nazwa feedu: %s" % name)
    return "src/gz %s %s\n" % (name, url)


def read_conf() -> str:
    return compat.read_text(conf_path(), "")


def is_installed() -> bool:
    """True, gdy plik istnieje i zawiera wpis src/gz plmaker."""
    text = read_conf()
    return any(line.split()[:2] == ["src/gz", FEED_NAME] for line in text.splitlines() if line.strip())


def install_feed(url: str = FEED_URL, name: str = FEED_NAME) -> bool:
    """Zapisuje /etc/opkg/plmaker-feed.conf (atomowo, 0644). True = plik zmieniony, False = juz taki byl.
    Po zmianie warto uruchomic 'opkg update' (UPDATE_COMMAND) - robi to tez Aktualizacja oprogramowania."""
    text = conf_text(url, name)
    d = compat.path(OPKG_DIR)
    if not os.path.isdir(d):
        raise FeedError("Brak katalogu %s - to nie wygląda na system z opkg." % OPKG_DIR)
    try:
        changed = compat.atomic_write_text(conf_path(), text, 0o644)
    except OSError as e:
        raise FeedError("Nie udało się zapisać %s: %s" % (CONF_PATH, e))
    if changed:
        _log.info("Feed opkg: zapisano %s", CONF_PATH)
    return changed


def remove_feed() -> bool:
    """Usuwa plik konfiguracji feedu. True = usuniety, False = nie bylo go. Zainstalowany pakiet zostaje."""
    try:
        removed = compat.remove_file(conf_path())
    except OSError as e:
        raise FeedError("Nie udało się usunąć %s: %s" % (CONF_PATH, e))
    if removed:
        _log.info("Feed opkg: usunieto %s", CONF_PATH)
    return removed


def apply_setting(enabled: bool) -> bool:
    """Przelacznik w ustawieniach: True -> install_feed, False -> remove_feed. Zwraca, czy cos zmieniono.
    Bez opublikowanego feedu (FEED_PUBLISHED) zawsze sprzata plik - takze ten z wczesniejszych wersji."""
    return install_feed() if enabled and FEED_PUBLISHED else remove_feed()


def cleanup_unpublished() -> bool:
    """Ze startu wtyczki: usuwa plmaker-feed.conf, gdy feed nie istnieje (opkg update zglaszal blad pobrania)."""
    if FEED_PUBLISHED or not os.path.exists(conf_path()):
        return False
    try:
        return remove_feed()
    except FeedError as e:
        _log.warning("Feed opkg: %s", e)
        return False
