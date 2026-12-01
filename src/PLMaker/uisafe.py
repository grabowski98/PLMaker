# -*- coding: utf-8 -*-
# PLMaker - odpornosc ekranow na semantyke Enigma2 (OpenATV 7.5, Screens/Screen.py i StartEnigma.Session).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Kazdy nieobsluzony wyjatek Pythona w callbacku Enigmy (klawisz, eTimer, zamkniecie dialogu) konczy sie BSOD.
# Tu sa trzy zabezpieczenia uzywane przez wszystkie ekrany PLMaker:
#  * open_screen(): Session.open rzuca RuntimeError "modal open are allowed only from a screen which is modal!"
#    gdy dialog_stack nie jest pusty, a session.in_exec == False - czyli w __init__ / onLayoutFinish nowego
#    ekranu, w onClose zamykanego ekranu i w chwili miedzy close() a powrotem do poprzedniego ekranu.
#    Wtedy otwarcie czeka (eTimer) na in_exec. Z watku tla - najpierw skok do watku GUI (reactor).
#  * guard(): opakowanie callbacku - wyjatek trafia do logu i do okna bledu zamiast wywracac Enigme.
#  * SafeScreen: close() bez AssertionError ("close non-current screen"), bez drugiego zamkniecia i bez
#    AttributeError po doClose() (Screen.doClose czysci self.__dict__).
from __future__ import annotations

import threading

from . import compat, log

_log = log.get_logger(__name__)

RETRY_MS = 50
MAX_TRIES = 200                 # 200 x 50 ms = 10 s czekania na in_exec
ERROR_TEXT = "Wystąpił nieoczekiwany błąd PLMaker:\n%s\n\nSzczegóły są w logu /tmp/plmaker.log."

_pending = []                   # aktywne timery opoznionych otwarc/zamkniec (eTimer musi zyc)


def is_main_thread() -> bool:
    return threading.current_thread() is threading.main_thread()


def call_in_main(fn, *args, **kwargs) -> None:
    """Wywolanie w watku GUI: z watku tla przez reactor.callFromThread (e2reactor), w watku GUI od razu."""
    if is_main_thread():
        fn(*args, **kwargs)
        return
    try:
        from twisted.internet import reactor
        reactor.callFromThread(fn, *args, **kwargs)
        return
    except Exception as exc:  # noqa: BLE001 - PC/testy bez twisted
        _log.debug("callFromThread niedostepne (%s) - wywolanie bezposrednie", exc)
    fn(*args, **kwargs)


def session_ready(session) -> bool:
    """Czy Session.open() nie rzuci 'modal open...': pusty stos dialogow albo in_exec. Atrapy bez pol = gotowe."""
    if session is None:
        return False
    if not hasattr(session, "in_exec") or not getattr(session, "dialog_stack", None):
        return True
    return bool(session.in_exec)


def _err(exc) -> str:
    return log.mask(getattr(exc, "message", None) or str(exc) or exc.__class__.__name__)


def _later(fn, delay_ms: int = RETRY_MS) -> None:
    holder = []

    def fire():
        if holder and holder[0] in _pending:
            _pending.remove(holder[0])
        fn()

    t = compat.new_timer(guard(fire, "opoznione wywolanie"))
    holder.append(t)
    _pending.append(t)
    t.start(int(delay_ms), True)


def open_screen(session, callback, screen_cls, *args, **kwargs):
    """session.open / openWithCallback bezpiecznie: z watku tla -> watek GUI; gdy sesja nie jest w exec (np.
    wolane z __init__/onLayoutFinish/onClose) -> ponowienie po 50 ms. Callback opakowany guard().
    Zwraca otwarty ekran albo None (otwarcie odlozone)."""
    cb = guard(callback, "callback %s" % getattr(screen_cls, "__name__", "?"), session=session) \
        if callback is not None else None
    tries = int(kwargs.pop("_plmaker_tries", 0) or 0)

    def again():
        kw = dict(kwargs)
        kw["_plmaker_tries"] = tries + 1
        open_screen(session, callback, screen_cls, *args, **kw)

    if not is_main_thread():
        call_in_main(again)
        return None
    if session is None:
        _log.warning("Brak sesji Enigmy - nie otwarto %s", getattr(screen_cls, "__name__", "?"))
        return None
    if not session_ready(session):
        if tries >= MAX_TRIES:
            _log.error("Nie otwarto %s: sesja zajeta zbyt dlugo", getattr(screen_cls, "__name__", "?"))
            return None
        _later(again)
        return None
    try:
        if cb is None:
            return session.open(screen_cls, *args, **kwargs)
        return session.openWithCallback(cb, screen_cls, *args, **kwargs)
    except RuntimeError as exc:
        if "modal" in str(exc) and tries < MAX_TRIES:
            _log.info("Otwarcie %s odlozone: %s", getattr(screen_cls, "__name__", "?"), exc)
            _later(again)
            return None
        raise


def show_error(session, exc_or_text) -> None:
    """Okno bledu (MessageBox) zamiast BSOD; bez Enigmy - tylko log."""
    text = exc_or_text if isinstance(exc_or_text, str) else ERROR_TEXT % _err(exc_or_text)
    try:
        from Screens.MessageBox import MessageBox
    except Exception:  # noqa: BLE001
        _log.error("%s", log.mask(text))
        return
    if session is None:
        session = compat.get_session()
    try:
        open_screen(session, None, MessageBox, log.mask(text), getattr(MessageBox, "TYPE_ERROR", 3))
    except Exception as exc2:  # noqa: BLE001 - okno bledu nie moze samo wywrocic Enigmy
        _log.error("Nie mozna pokazac bledu: %s", _err(exc2))
        try:
            compat.add_popup(text, "error", 15)
        except Exception:  # noqa: BLE001
            pass


def guard(fn, what: str = "", session=None, owner=None):
    """Opakowanie callbacku Enigmy: wyjatek -> log + okno bledu (nie BSOD). Zwraca wynik fn."""
    if fn is None or getattr(fn, "_plmaker_guarded", False):
        return fn

    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            _log.error("Blad w %s: %s", what or getattr(fn, "__name__", "callback"), _err(exc), exc_info=True)
            sess = session
            if sess is None and owner is not None:
                sess = getattr(owner, "__dict__", {}).get("session")
            show_error(sess, exc)
            return None

    wrapped._plmaker_guarded = True
    wrapped.__name__ = getattr(fn, "__name__", "callback")
    wrapped.__wrapped__ = fn
    return wrapped


def guard_actions(actions: dict, owner=None) -> dict:
    """Mapa akcji ActionMap z kazdym handlerem w guard()."""
    return dict((k, guard(v, "klawisz %s" % k, owner=owner)) for k, v in actions.items())


def is_closed(screen) -> bool:
    """Po Screen.doClose() __dict__ jest pusty; flagi zamkniecia PLMaker tez sie licza."""
    d = getattr(screen, "__dict__", None)
    if not d:
        return True
    return bool(d.get("_closedFlag") or d.get("_closed") or d.get("_closeSent"))


def close_screen(screen, *retval) -> None:
    """close() z callbacku/timera (np. koniec odcinka, odliczanie). Ekran przykryty innym dialogiem ma
    execing == False i Screen.close() sam odklada zamkniecie (closeOnNextExec). Gdy sesja jest akurat
    miedzy dialogami (in_exec == False), Session.close() zgubilby zamkniecie ("Close after exec!") -
    wtedy ponawiamy timerem. Po doClose / drugi raz - nic."""
    d = getattr(screen, "__dict__", None)
    if not d or d.get("_closeSent"):
        return
    session = d.get("session")
    if d.get("execing") and session is not None and getattr(session, "in_exec", True) is False:
        tries = int(d.get("_closeTries", 0) or 0)
        if tries < MAX_TRIES:
            d["_closeTries"] = tries + 1
            _later(lambda: close_screen(screen, *retval))
            return
        _log.warning("Zamkniecie %s pominiete: sesja zajeta zbyt dlugo", type(screen).__name__)
        return
    screen.close(*retval)


class SafeScreen(object):
    """Domieszka (PIERWSZA w liscie baz, przed Screen): close() nie dziala drugi raz ani po doClose()
    (Screen.doClose czysci __dict__ - bez tego callback po zamknieciu dostalby AttributeError -> BSOD).
    Klasowe flagi _closedFlag/_closed = True: po doClose callbacki widza ekran jako zamkniety."""

    _closedFlag = True
    _closed = True

    def close(self, *retval):
        d = self.__dict__
        if not d:
            _log.debug("close() po doClose %s - pominiete", type(self).__name__)
            return None
        if d.get("_closeSent"):
            _log.debug("Drugie close() %s - pominiete", type(self).__name__)
            return None
        if d.get("execing", True):              # Enigma: wyslane do Session.close; atrapa: brak pola execing
            d["_closeSent"] = True              # execing False: Screen.close odklada (closeOnNextExec)
        return super(SafeScreen, self).close(*retval)
