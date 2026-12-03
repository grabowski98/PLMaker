# -*- coding: utf-8 -*-
# PLMaker - wczytywanie dlugich kluczy i linkow z pliku (zamiast wpisywania pilotem).
# Plik: linie "nazwa=wartosc", "#" = komentarz. Po udanym wczytaniu jest usuwany (zawiera sekrety).
# Wartosci nigdy nie trafiaja do logu. Link od dostawcy ma osobny plik (plmaker_link.txt) i kreator.
import os

from . import compat, log, notify_ext

_log = log.get_logger("keyfile")

FILE_NAME = "plmaker_klucze.txt"
PATHS = (compat.DATA_DIR + "/klucze.txt", "/tmp/" + FILE_NAME, "/media/usb/" + FILE_NAME,
         "/media/hdd/" + FILE_NAME)
# nazwa w pliku / w panelu -> klucz w extras.json
NAMES = {
    "telegram_token": "telegram_token", "telegram_chat_id": "telegram_chat_id",
    "ha_token": "api_token", "api_token": "api_token", "ha_webhook": "ha_webhook_url",
    "ha_webhook_url": "ha_webhook_url", "tmdb": "tmdb_api_key", "tmdb_api_key": "tmdb_api_key",
    "subs_api_key": "subs_api_key", "subs_username": "subs_username", "subs_password": "subs_password",
}
MAX_BYTES = 16 * 1024
MAX_VALUE = 2048


def parse(text: str) -> dict:
    out = {}
    for line in str(text or "").lstrip("﻿").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        key = NAMES.get(name.strip().lower())
        value = value.strip().strip('"').strip("'")
        if key and value and len(value) <= MAX_VALUE:
            out[key] = value
    return out


def save(values: dict) -> list:
    """Zapisuje znane, niepuste pola. Zwraca nazwy zapisanych kluczy (bez wartosci)."""
    clean = parse("\n".join("%s=%s" % (k, " ".join(str(v or "").split())) for k, v in (values or {}).items()))
    if clean:
        notify_ext.save_extras(clean)
    return sorted(clean)


def import_files() -> list:
    """Wczytuje i usuwa znalezione pliki z kluczami. Zwraca nazwy zapisanych kluczy."""
    done = []
    for path in PATHS:
        p = compat.path(path)
        try:
            if not os.path.isfile(p) or os.path.getsize(p) > MAX_BYTES:
                continue
            names = save(parse(compat.read_text(p, "")))
            if not names:
                continue
            done.extend(names)
            _log.info("Wczytano klucze z pliku %s: %s", path, ", ".join(names))
            os.remove(p)
        except Exception as exc:  # noqa: BLE001 - plik jest opcjonalny
            _log.warning("Plik z kluczami %s: %s", path, log.mask(str(exc)))
    return sorted(set(done))
