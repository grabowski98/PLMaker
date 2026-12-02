# -*- coding: utf-8 -*-
# PLMaker - EKSPERYMENTALNE: blokada rodzicielska (PIN) dla bukietu 18+, wybranych bukietow i kategorii
# filmow 18+ w PLMaker Player.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# * PIN 4 cyfry - w state.json ("parental") tylko sol + PBKDF2-SHA256, nigdy jawnie.
# * 5 blednych PIN-ow -> 5 minut blokady (licznik w state.json - restart Enigmy go nie zeruje).
# * Odblokowanie wazne do czuwania albo 1 h.
# * Enigma ma wlasna kontrole rodzicielska (Components.ParentalControl, OpenATV 7.5): config.ParentalControl.
#   servicepinactive wlacza PIN uslug, lista zablokowanych to /etc/enigma2/blacklist (jeden ref w linii, bukiet
#   jako '1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "plik" ORDER BY bouquet' - ParentalControl.serviceMethodWrapper
#   rozwija go na wszystkie uslugi bukietu). Gdy jest wlaczona - dopisujemy tam nasze bukiety (API
#   parentalControl.protectService + save, a bez API - plik i parentalControl.open()); gdy nie - wlasne
#   sprawdzenie is_locked()/require_pin().
from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
from typing import Callable, Iterable, List, Optional, Tuple

from . import compat, log

_log = log.get_logger(__name__)

PIN_LEN = 4
PBKDF2_ROUNDS = 20000           # dekoder ARM: ok. 0,1-0,3 s
MAX_FAILS = 5
LOCKOUT_S = 5 * 60
LOCKOUT_MAX_S = 24 * 3600
UNLOCK_S = 60 * 60
STATE_KEY = "parental"
BLACKLIST_PATH = "/etc/enigma2/blacklist"
OUR_BOUQUET_PREFIX = "userbouquet.plmaker_"

TITLE_PIN = "Podaj PIN blokady rodzicielskiej"
TEXT_WRONG = "Błędny PIN. Pozostało prób: %d."
TEXT_LOCKOUT = "Za dużo błędnych prób. Spróbuj ponownie za %d min."
TEXT_NO_PIN = "Najpierw ustaw PIN blokady rodzicielskiej."

# Proponowane klucze ustawien (config.plugins.plmaker.*) i polskie etykiety - do dopiecia w settings.py
SETTINGS_KEYS = {
    "parental_enabled": "Blokada rodzicielska",
    "open_parental_pin": "Ustaw PIN ›",
    "parental_lock_adult": "Blokuj kanały i filmy 18+",
    "open_parental_bouquets": "Zablokowane bukiety ›",
    "parental_use_enigma": "Użyj kontroli rodzicielskiej Enigmy",
}

_ADULT_FILE_RE = re.compile(r"(?i)_dorosli\b|_dorosli\.|_adult|_xxx")
_now = time.time                # zegar scienny (blokada przetrwa restart) - testy podmieniaja
_unlocked_until = 0.0
_hooked = False


# ---------------------------------------------------------------------------
# Stan (state.json -> "parental")
# ---------------------------------------------------------------------------


def _load() -> dict:
    from . import settings
    data = settings.load_state().get(STATE_KEY)
    return dict(data) if isinstance(data, dict) else {}


def _save(data: dict) -> None:
    from . import settings
    state = settings.load_state()
    state[STATE_KEY] = data
    settings.save_state(state)


def config() -> dict:
    """{'enabled', 'lock_adult', 'bouquets' (pliki/kategorie), 'use_enigma'} z wartosciami domyslnymi."""
    d = _load()
    return {"enabled": bool(d.get("enabled", False)) and bool(d.get("hash")),
            "lock_adult": bool(d.get("lock_adult", True)),
            "bouquets": [str(x) for x in (d.get("bouquets") or []) if x],
            "use_enigma": bool(d.get("use_enigma", True))}


def set_options(enabled: Optional[bool] = None, lock_adult: Optional[bool] = None,
                bouquets: Optional[Iterable[str]] = None, use_enigma: Optional[bool] = None) -> None:
    d = _load()
    for k, v in (("enabled", enabled), ("lock_adult", lock_adult), ("use_enigma", use_enigma)):
        if v is not None:
            d[k] = bool(v)
    if bouquets is not None:
        d["bouquets"] = sorted(set(str(b) for b in bouquets if b))
    _save(d)


# ---------------------------------------------------------------------------
# PIN
# ---------------------------------------------------------------------------


def valid_pin(pin) -> bool:
    return isinstance(pin, str) and len(pin) == PIN_LEN and pin.isdigit()


def hash_pin(pin: str, salt: bytes, rounds: int = PBKDF2_ROUNDS) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, int(rounds)).hex()


def set_pin(pin: str) -> None:
    """Nowy PIN (4 cyfry): losowa sol, zapis tylko skrotu. Zeruje licznik blednych prob i wlacza blokade."""
    if not valid_pin(pin):
        raise ValueError("PIN musi mieć dokładnie 4 cyfry.")
    salt = os.urandom(16)
    d = _load()
    d.update({"salt": salt.hex(), "hash": hash_pin(pin, salt, PBKDF2_ROUNDS), "rounds": PBKDF2_ROUNDS,
              "fails": 0, "lockout_until": 0, "lockouts": 0, "enabled": True})
    d.setdefault("lock_adult", True)
    _save(d)
    relock()
    _log.info("Blokada rodzicielska: ustawiono PIN")


def clear_pin() -> None:
    d = _load()
    for k in ("salt", "hash", "rounds", "fails", "lockout_until", "lockouts"):
        d.pop(k, None)
    d["enabled"] = False
    _save(d)
    relock()


def has_pin() -> bool:
    d = _load()
    return bool(d.get("hash") and d.get("salt"))


def lockout_remaining() -> int:
    """Sekundy do konca blokady po 5 blednych PIN-ach (0 = mozna probowac)."""
    try:
        until = float(_load().get("lockout_until") or 0)
    except (TypeError, ValueError):
        until = 0.0
    return max(0, int(round(until - _now())))


def check_pin(pin: str) -> Tuple[bool, str]:
    """Sprawdzenie PIN-u z licznikiem: (ok, komunikat po polsku dla uzytkownika)."""
    d = _load()
    if not (d.get("hash") and d.get("salt")):
        return False, TEXT_NO_PIN
    left = lockout_remaining()
    if left > 0:
        return False, TEXT_LOCKOUT % max(1, (left + 59) // 60)
    try:
        salt = bytes.fromhex(str(d["salt"]))
        good = valid_pin(pin) and hmac.compare_digest(hash_pin(pin, salt, int(d.get("rounds") or PBKDF2_ROUNDS)),
                                                      str(d["hash"]))
    except (TypeError, ValueError):
        good = False
    if good:
        if d.get("fails") or d.get("lockout_until") or d.get("lockouts"):
            d["fails"] = 0
            d["lockout_until"] = 0
            d["lockouts"] = 0
            _save(d)
        return True, ""
    fails = int(d.get("fails") or 0) + 1
    if fails >= MAX_FAILS:
        # kolejne blokady coraz dluzsze (5, 10, 20 ... min, najwyzej 24 h): 4 cyfry nie do zgadniecia w tydzien
        n = int(d.get("lockouts") or 0)
        span = min(LOCKOUT_MAX_S, LOCKOUT_S * (2 ** min(n, 10)))
        d["fails"] = 0
        d["lockouts"] = n + 1
        d["lockout_until"] = _now() + span
        _save(d)
        _log.warning("Blokada rodzicielska: %d bledne PIN-y - blokada na %d min", MAX_FAILS, span // 60)
        return False, TEXT_LOCKOUT % (span // 60)
    d["fails"] = fails
    _save(d)
    _log.info("Blokada rodzicielska: bledny PIN (%d/%d)", fails, MAX_FAILS)
    return False, TEXT_WRONG % (MAX_FAILS - fails)


def unlock(pin: str) -> bool:
    """Poprawny PIN -> odblokowanie do czuwania albo na 1 h."""
    global _unlocked_until
    ok, _msg = check_pin(pin)
    if ok:
        _unlocked_until = _now() + UNLOCK_S
    return ok


def relock() -> None:
    """Czuwanie / zmiana PIN-u - koniec odblokowania."""
    global _unlocked_until
    _unlocked_until = 0.0


def is_unlocked() -> bool:
    return _now() < _unlocked_until


# ---------------------------------------------------------------------------
# Co jest zablokowane
# ---------------------------------------------------------------------------


def _bouquet_file(value: str) -> str:
    m = re.search(r'FROM BOUQUET\s+"([^"]+)"', value or "")
    return m.group(1) if m else (value or "").strip()


def is_adult_name(name: str) -> bool:
    """Bukiet/kategoria 18+: nasz plik userbouquet.plmaker_*_dorosli* albo nazwa wg cleaner.is_adult."""
    name = _bouquet_file(name)
    if _ADULT_FILE_RE.search(name):
        return True
    try:
        from . import cleaner
        return bool(cleaner.is_adult("", name))
    except Exception:  # noqa: BLE001
        return False


def is_locked(bouquet_or_category: str, cfg: Optional[dict] = None) -> bool:
    """Bukiet (plik, ref 'FROM BOUQUET' albo tytul), kategoria live/VOD Playera - czy trzeba PIN-u teraz.
    False gdy blokada wylaczona, brak PIN-u albo wczesniej odblokowano (do czuwania / 1 h)."""
    cfg = cfg if cfg is not None else config()
    if not cfg.get("enabled") or is_unlocked():
        return False
    name = _bouquet_file(bouquet_or_category or "")
    if not name:
        return False
    if name in cfg.get("bouquets", ()):
        return True
    return bool(cfg.get("lock_adult")) and is_adult_name(name)


def require_pin(session, on_ok: Callable[[], None], on_cancel: Optional[Callable[[], None]] = None,
                title: str = TITLE_PIN) -> bool:
    """Wywolaj on_ok() od razu (blokada nieaktywna / odblokowane) albo po poprawnym PIN-ie wpisanym w oknie
    Enigmy InputBox (typ PIN, 4 cyfry). Zwraca True gdy on_ok wywolano od razu."""
    if not config().get("enabled") or is_unlocked():
        on_ok()
        return True
    from . import uisafe
    left = lockout_remaining()
    if left > 0:
        _message(session, TEXT_LOCKOUT % max(1, (left + 59) // 60))
        if on_cancel:
            on_cancel()
        return False
    try:
        from Components.Input import Input
        from Screens.InputBox import InputBox
    except Exception:  # noqa: BLE001 - PC/testy
        _log.warning("Blokada rodzicielska: brak InputBox - dostep zablokowany")
        if on_cancel:
            on_cancel()
        return False

    def done(text=None):
        if text is None:
            if on_cancel:
                on_cancel()
            return
        ok, msg = check_pin(str(text).strip())
        if ok:
            global _unlocked_until
            _unlocked_until = _now() + UNLOCK_S
            on_ok()
            return
        _message(session, msg)
        if on_cancel:
            on_cancel()

    uisafe.open_screen(session, done, InputBox, title=title, windowTitle="PLMaker", text=" " * PIN_LEN,
                       maxSize=True, type=Input.PIN, useableChars="0123456789")
    return False


def _message(session, text: str) -> None:
    try:
        from Screens.MessageBox import MessageBox
    except Exception:  # noqa: BLE001
        _log.info("%s", text)
        return
    from . import uisafe
    uisafe.open_screen(session, None, MessageBox, text, MessageBox.TYPE_ERROR, timeout=5)


def install_standby_hook() -> bool:
    """Z plugin.sessionstart: wejscie w czuwanie konczy odblokowanie (OpenATV config.misc.standbyCounter)."""
    global _hooked
    if _hooked:
        return True
    try:
        from Components.config import config as e2config
        e2config.misc.standbyCounter.addNotifier(lambda *_a: relock(), initial_call=False)
    except Exception:  # noqa: BLE001
        return False
    _hooked = True
    return True


# ---------------------------------------------------------------------------
# Kontrola rodzicielska Enigmy (Components.ParentalControl)
# ---------------------------------------------------------------------------


def bouquet_ref(filename: str) -> str:
    return '1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "%s" ORDER BY bouquet' % filename


def _enigma_pc():
    try:
        from Components.ParentalControl import parentalControl
        return parentalControl
    except Exception:  # noqa: BLE001
        return None


def enigma_parental_enabled() -> bool:
    """Czy dziala kontrola rodzicielska Enigmy: config.ParentalControl.servicepinactive (i configured)."""
    try:
        from Components.config import config as e2config
        pc = e2config.ParentalControl
    except Exception:  # noqa: BLE001
        return False
    configured = getattr(pc, "configured", None)
    if configured is not None and not configured.value:
        return False
    active = getattr(pc, "servicepinactive", None)
    return bool(active is not None and active.value)


def locked_bouquet_files(files: Iterable[str], cfg: Optional[dict] = None) -> List[str]:
    """Nasze pliki bukietow (userbouquet.plmaker_*), ktore wg ustawien sa zablokowane (bez odblokowania)."""
    cfg = cfg if cfg is not None else config()
    if not cfg.get("enabled"):
        return []
    out = []
    for f in files or ():
        f = _bouquet_file(f)
        if not f.startswith(OUR_BOUQUET_PREFIX):
            continue
        if f in cfg.get("bouquets", ()) or (cfg.get("lock_adult") and is_adult_name(f)):
            if f not in out:
                out.append(f)
    return out


def render_blacklist(current: str, ours: Iterable[str], previous_ours: Iterable[str] = ()) -> str:
    """Nowa tresc /etc/enigma2/blacklist: linie uzytkownika bez zmian, nasze poprzednie wpisy usuniete,
    nasze biezace dopisane (bez duplikatow)."""
    prev = set(previous_ours or ())
    want = list(dict.fromkeys(ours or ()))
    keep = []
    for line in (current or "").splitlines():
        s = line.strip()
        if not s or (s in prev and s not in want) or s in keep:
            continue
        keep.append(s)
    for r in want:
        if r not in keep:
            keep.append(r)
    return "\n".join(keep) + ("\n" if keep else "")


def sync_enigma_blacklist(bouquet_files: Iterable[str], path: Optional[str] = None, pc=None) -> str:
    """Wolane po aktualizacji bukietow i po zmianie ustawien blokady. Zwraca tryb: 'enigma' (API
    parentalControl), 'file' (zapis pliku + open()), 'own' (kontrola Enigmy wylaczona - wlasne sprawdzenie)."""
    cfg = config()
    d = _load()
    previous = [str(x) for x in (d.get("enigma_refs") or [])]
    refs = [bouquet_ref(f) for f in locked_bouquet_files(bouquet_files, cfg)]
    use = cfg.get("use_enigma") and (path is not None or enigma_parental_enabled())
    if not use:
        refs = []                         # wylaczone: tylko sprzatamy nasze dawne wpisy
    pc = pc if pc is not None else (_enigma_pc() if path is None else None)
    mode = "own"
    if pc is not None and hasattr(pc, "protectService") and hasattr(pc, "unProtectService"):
        for r in previous:
            if r not in refs:
                pc.unProtectService(r)
        for r in refs:
            pc.protectService(r)
        if hasattr(pc, "save"):
            pc.save()
        if (refs or previous) and hasattr(pc, "open"):
            # protectService pomija bukiet, ktory juz jest w blacklist - bez open() nowe kanaly bukietu
            # (aktualizacja listy) graly bez PIN-u do restartu; open() rozwija bukiety na biezaca zawartosc
            try:
                pc.open()
            except Exception as exc:  # noqa: BLE001
                _log.info("Kontrola rodzicielska Enigmy: open() %s", log.mask(str(exc)))
        mode = "enigma" if refs else "own"
    elif refs or previous:
        p = path or compat.path(BLACKLIST_PATH)
        text = render_blacklist(compat.read_text(p, "") if os.path.exists(p) else "", refs, previous)
        compat.atomic_write_text(p, text, 0o644)
        if pc is not None and hasattr(pc, "open"):
            pc.open()
        mode = "file" if refs else "own"
    if previous != refs:
        d["enigma_refs"] = refs
        _save(d)
    _log.info("Blokada rodzicielska: %d bukietow w kontroli Enigmy (%s)", len(refs), mode)
    return mode
