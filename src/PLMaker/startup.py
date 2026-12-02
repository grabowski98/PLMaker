# -*- coding: utf-8 -*-
# PLMaker - martwy kanal startowy Enigmy (config.servicelist.startupservice).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Test na dekoderze (01.12.2026): po restarcie nic sie nie wlaczalo, bo config.servicelist.startupservice
# wskazywal stary kanal IPTV z innej wtyczki (typ 4097, "TVN24 HD"), ktorego nie ma juz w zadnym bukiecie.
# Enigma woli kanal startowy od config.tv.lastservice. Tu: wykrycie (kanal startowy = IPTV z adresem http,
# nieobecny w bukietach z bouquets.tv/.radio), pytanie raz po starcie wtyczki (TAK = wyczysc, NIE = nie pytaj
# wiecej o ten sam ref) i czyszczenie z polecenia "plmaker startup clear" (zlecenie w remote.py, watek GUI).
#
# Import-safe poza Enigma: polecenie konsoli czyta /etc/enigma2/settings bezposrednio.
from __future__ import annotations

import os
import re
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote

from . import compat, log

_log = log.get_logger(__name__)

STARTUP_KEYS = ("startupservice",)
ONSTANDBY_KEY = "startupservice_onstandby"      # ConfigYesNo "takze po wybudzeniu" (nie referencja kanalu)
SETTINGS_FILE = "/etc/enigma2/settings"          # przez compat.path
INDEX_FILES = ("bouquets.tv", "bouquets.radio")
IGNORED_KEY = "startup_dead_ignored"             # state.json: ref, o ktory uzytkownik juz odpowiedzial "Nie"
PROMPT_DELAY_S = 20
STANDBY_RETRY_S = 60
STANDBY_MAX_TRIES = 60
MAX_DEPTH = 4                                    # podbukiety w bukietach

QUESTION = ("Kanał startowy Enigmy wskazuje kanał, którego nie ma już na liście (np. po innej wtyczce IPTV). "
            "Przez to po restarcie nic się nie włącza. Wyczyścić kanał startowy? "
            "(Enigma włączy wtedy ostatnio oglądany kanał)")
CLEARED_NOTICE = "PLMaker: wyczyszczono kanał startowy Enigmy. Po restarcie włączy się ostatnio oglądany kanał."
NOTHING_NOTICE = "PLMaker: kanał startowy Enigmy był już pusty."
CLEAR_FAILED = "PLMaker: nie udało się wyczyścić kanału startowego Enigmy."

_FROM_BOUQUET_RE = re.compile(r'FROM BOUQUET\s+"([^"]+)"')


# ---------------------------------------------------------------------------
# referencje
# ---------------------------------------------------------------------------

def _hex(field: str) -> str:
    try:
        return "%x" % int(field or "0", 16)
    except ValueError:
        return (field or "").lower()


def ref_url(refstr) -> str:
    """Adres http(s) z referencji (pole 11, zdekodowane) albo ""."""
    parts = str(refstr or "").strip().split(":")
    if len(parts) < 11:
        return ""
    url = unquote(parts[10]).strip()
    return url if url.lower().startswith(("http://", "https://")) else ""


def ref_name(refstr) -> str:
    parts = str(refstr or "").strip().split(":")
    return ":".join(parts[11:]).strip() if len(parts) > 11 else ""


def is_iptv_ref(refstr) -> bool:
    return bool(ref_url(refstr))


def normalize_ref(refstr) -> str:
    """Porownywalna postac: bez typu (4097/5001/5002...), pola hex bez zer wiodacych, URL zdekodowany,
    bez nazwy. "" gdy to nie referencja z co najmniej 11 polami."""
    parts = str(refstr or "").strip().split(":")
    if len(parts) < 11:
        return ""
    return ":".join(_hex(p) for p in parts[1:10]) + "|" + unquote(parts[10]).strip()


# ---------------------------------------------------------------------------
# bukiety
# ---------------------------------------------------------------------------

def _etc(name: str = "") -> str:
    base = compat.path(compat.ETC_E2)
    return os.path.join(base, name) if name else base


def _safe_name(fname: str) -> bool:
    return bool(fname) and ".." not in fname and not fname.startswith(("/", "\\"))


def bouquet_refs() -> set:
    """Znormalizowane referencje IPTV ze wszystkich bukietow z bouquets.tv i bouquets.radio (z podbukietami)."""
    out = set()
    seen = set()

    def walk(fname: str, depth: int) -> None:
        if fname in seen or depth > MAX_DEPTH or not _safe_name(fname):
            return
        seen.add(fname)
        text = compat.read_text(_etc(fname), "")
        for raw in text.splitlines():
            ln = raw.strip()
            if not ln.startswith("#SERVICE "):
                continue
            body = ln[9:].strip()
            sub = _FROM_BOUQUET_RE.search(body)
            if sub:
                walk(sub.group(1), depth + 1)
                continue
            if is_iptv_ref(body):
                n = normalize_ref(body)
                if n:
                    out.add(n)

    for index in INDEX_FILES:
        walk(index, 0)
    return out


# ---------------------------------------------------------------------------
# odczyt i zapis ustawien
# ---------------------------------------------------------------------------

def _enigma_config():
    try:
        from Components.config import config
    except Exception:  # noqa: BLE001 - PC/testy/polecenie konsoli
        return None
    return config


def _element(cfg, key):
    sl = getattr(cfg, "servicelist", None) if cfg is not None else None
    return getattr(sl, key, None) if sl is not None else None


def read_settings_file(path: Optional[str] = None) -> Dict[str, str]:
    """Polecenie konsoli: wartosci z /etc/enigma2/settings (Enigma zapisuje tylko wartosci rozne od domyslnych)."""
    text = compat.read_text(path or compat.path(SETTINGS_FILE), "")
    out = {}
    for ln in text.splitlines():
        for key in STARTUP_KEYS:
            prefix = "config.servicelist.%s=" % key
            if ln.startswith(prefix):
                out[key] = ln[len(prefix):].strip()
    return out


def startup_values(cfg=None) -> Dict[str, str]:
    """{klucz: ref} dla istniejacych ustawien (w Enigmie z config, poza nia z pliku settings)."""
    cfg = cfg if cfg is not None else _enigma_config()
    if cfg is None:
        return read_settings_file()
    out = {}
    for key in STARTUP_KEYS:
        el = _element(cfg, key)
        if el is None:
            continue
        try:
            out[key] = str(el.value or "").strip()
        except Exception:  # noqa: BLE001
            continue
    return out


def check_startup_service(cfg=None, values: Optional[Dict[str, str]] = None) -> List[Tuple[str, str]]:
    """Martwe kanaly startowe: [(klucz, ref)] - niepusty, IPTV (adres http) i nieobecny w zadnym bukiecie.
    Pusta lista = wszystko w porzadku (pusty, kanal satelitarny albo obecny w bukiecie)."""
    values = startup_values(cfg) if values is None else values
    dead = []
    known = None
    for key in STARTUP_KEYS:
        ref = (values.get(key) or "").strip()
        if not ref or not is_iptv_ref(ref):
            continue
        if known is None:
            known = bouquet_refs()
        if normalize_ref(ref) not in known:
            dead.append((key, ref))
    return dead


def status_lines(cfg=None, values: Optional[Dict[str, str]] = None) -> List[str]:
    """Polecenie "plmaker startup": bez adresow (moga zawierac login i haslo) - tylko nazwa kanalu."""
    values = startup_values(cfg) if values is None else values
    dead = dict(check_startup_service(values=values))
    labels = {"startupservice": "Kanał startowy"}
    lines = []
    for key in STARTUP_KEYS:
        ref = (values.get(key) or "").strip()
        if not ref:
            lines.append("%s: pusty (Enigma włącza ostatnio oglądany kanał)" % labels[key])
            continue
        name = ref_name(ref) or "bez nazwy"
        if key in dead:
            state = "NIE MA GO na liście kanałów – po restarcie nic się nie włączy"
        elif is_iptv_ref(ref):
            state = "IPTV, jest na liście"
        else:
            state = "kanał z tunera"
        lines.append("%s: %s (%s)" % (labels[key], log.mask(name), state))
    if dead:
        lines.append("Wyczyść poleceniem: plmaker startup clear")
    return lines


def clear_startup_service(cfg=None, configfile=None) -> List[str]:
    """TYLKO watek GUI: kanal startowy = "" i "takze po wybudzeniu" = False (jak unsetStartupService OpenATV)
    + configfile.save(). Zwraca wyczyszczone klucze (tylko kanal - sama flaga nie jest kanalem)."""
    if cfg is None or configfile is None:
        try:
            from Components.config import config as _cfg, configfile as _cf
        except Exception:  # noqa: BLE001
            _cfg = _cf = None
        cfg = cfg if cfg is not None else _cfg
        configfile = configfile if configfile is not None else _cf
    if cfg is None:
        raise RuntimeError("brak konfiguracji Enigmy")
    cleared = []
    for key in STARTUP_KEYS:
        el = _element(cfg, key)
        if el is None:
            continue
        if str(getattr(el, "value", "") or "").strip():
            el.value = ""
            try:
                el.save()
            except Exception as exc:  # noqa: BLE001
                _log.debug("Kanal startowy: save %s: %s", key, exc)
            cleared.append(key)
    changed = bool(cleared)
    el = _element(cfg, ONSTANDBY_KEY)
    if el is not None and getattr(el, "value", False):
        el.value = False                         # ConfigYesNo: bool, nie "" (getText -> KeyError)
        try:
            el.save()
        except Exception as exc:  # noqa: BLE001
            _log.debug("Kanal startowy: save %s: %s", ONSTANDBY_KEY, exc)
        changed = True
    if changed and configfile is not None:
        configfile.save()
    _log.info("Kanal startowy Enigmy: wyczyszczono %s", ", ".join(cleared) or "nic (byl pusty)")
    return cleared


def clear_with_notice(cfg=None, configfile=None) -> bool:
    """Zlecenie "plmaker startup clear" i odpowiedz TAK: czyszczenie + komunikat na ekranie."""
    try:
        cleared = clear_startup_service(cfg, configfile)
    except Exception as exc:  # noqa: BLE001
        _log.warning("Kanal startowy Enigmy: czyszczenie nieudane: %s", log.mask(str(exc)))
        compat.add_popup(CLEAR_FAILED, "warning", 8)
        return False
    compat.add_popup(CLEARED_NOTICE if cleared else NOTHING_NOTICE, "info", 8)
    return True


# ---------------------------------------------------------------------------
# pytanie po starcie wtyczki
# ---------------------------------------------------------------------------

def _in_standby() -> bool:
    try:
        from Screens.Standby import inStandby
    except Exception:  # noqa: BLE001
        return False
    return inStandby is not None


class StartupPrompt(object):
    """Raz po starcie (po PROMPT_DELAY_S): martwy kanal startowy -> pytanie TAK/NIE (uisafe.open_screen)."""

    def __init__(self, session=None, cfg=None, configfile=None):
        self.session = session
        self.cfg = cfg
        self.configfile = configfile
        self.timer = None
        self.stopped = True
        self.tries = 0
        self.asked_ref = None

    def start(self, session=None) -> None:
        if session is not None:
            self.session = session
        self.stopped = False
        self.tries = 0
        self._arm(PROMPT_DELAY_S)

    def _arm(self, seconds: int) -> None:
        if self.timer is None:
            self.timer = compat.new_timer(self.tick)
        try:
            self.timer.stop()
        except Exception:  # noqa: BLE001
            pass
        self.timer.startLongTimer(int(seconds))

    def stop(self) -> None:
        self.stopped = True
        if self.timer is not None:
            try:
                self.timer.stop()
            except Exception:  # noqa: BLE001
                pass

    def tick(self) -> bool:
        """True = pytanie zostalo zlecone."""
        if self.stopped:
            return False
        if compat.is_shutting_down():
            if not compat.shutdown_final():
                self._arm(STANDBY_RETRY_S)               # pytanie o restart ('Nie'): sprawdzimy za chwile
            return False
        try:
            return self._check()
        except Exception as exc:  # noqa: BLE001 - callback eTimer nie moze wywrocic Enigmy
            _log.debug("Kanal startowy: %s", log.mask(str(exc)))
            return False

    def _check(self) -> bool:
        from . import settings
        dead = check_startup_service(self.cfg)
        if not dead:
            return False
        key, ref = dead[0]
        state = settings.load_state() or {}
        if state.get(IGNORED_KEY) == ref:
            _log.info("Kanal startowy %r spoza listy - uzytkownik nie chcial czyscic, nie pytam ponownie",
                      log.mask(ref_name(ref)))
            return False
        if _in_standby():
            self.tries += 1
            if self.tries < STANDBY_MAX_TRIES:
                self._arm(STANDBY_RETRY_S)
            return False
        _log.warning("Kanal startowy Enigmy (%s) %r nie istnieje w zadnym bukiecie - pytam o wyczyszczenie",
                     key, log.mask(ref_name(ref)))
        try:
            from Screens.MessageBox import MessageBox
        except Exception:  # noqa: BLE001 - PC/testy bez Enigmy
            MessageBox = None
        if MessageBox is None:
            return False
        from . import uisafe
        self.asked_ref = ref
        session = self.session or compat.get_session()
        uisafe.open_screen(session, self.answer, MessageBox, QUESTION, MessageBox.TYPE_YESNO, default=True)
        return True

    def answer(self, yes) -> None:
        ref = self.asked_ref
        if yes:
            clear_with_notice(self.cfg, self.configfile)
            return
        if ref:
            from . import settings
            state = settings.load_state() or {}
            state[IGNORED_KEY] = ref
            settings.save_state(state)
            _log.info("Kanal startowy: uzytkownik odmowil - nie pytam ponownie o ten kanal")


_prompt = StartupPrompt()


def start(session=None) -> None:
    """plugin.sessionstart (reason 0)."""
    _prompt.start(session)


def stop() -> None:
    _prompt.stop()
