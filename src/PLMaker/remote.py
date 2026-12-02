# -*- coding: utf-8 -*-
# PLMaker - zlecenia z konsoli (polecenie /usr/bin/plmaker) i pierwsza aktualizacja po instalacji.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# IPC bez sieci: polecenie "plmaker update [media]" zapisuje atomowo plik /tmp/plmaker.trigger
# (jedna linia: "channels" albo "media"; "plmaker epg" - "epg"). Wtyczka co 5 s sprawdza tylko, czy plik istnieje (eTimer w watku GUI,
# bez watku i bez portu - dziala takze przy wszystkich funkcjach eksperymentalnych wylaczonych). Plik jest
# przejmowany atomowym rename(), sprawdzany (zwykly plik, nie dowiazanie, wlasciciel = ten sam uzytkownik,
# najwyzej 64 B, znana tresc), usuwany, a aktualizacja startuje raz.
#
# Pierwsza aktualizacja po instalacji: install.sh (przez "plmaker link --stdin --first-run") ustawia
# w state.json first_run_autoupdate=True. Po restarcie wtyczka sama uruchamia "Aktualizuj kanały" bez pytania
# o usuniecie bukietow (odpowiedz "Nie, dodaj poniżej") i pokazuje krotki komunikat.
from __future__ import annotations

import os
import stat
from typing import Optional, Tuple

from . import compat, log

_log = log.get_logger(__name__)

TRIGGER_PATH = "/tmp/plmaker.trigger"            # przez compat.path
TRIGGER_MAX_BYTES = 64
WATCH_MS = 5000
SCOPES = ("channels", "media")
STARTUP_CLEAR = "startup_clear"                   # plmaker startup clear: wyczyszczenie kanalu startowego Enigmy
EPG = "epg"                                       # plmaker epg: import programu TV (EPGImport) teraz
ACTIONS = (STARTUP_CLEAR, EPG)
# aliasy przyjmowane w pliku (polecenie zapisuje zawsze "channels"/"media"/"startup_clear"/"epg")
_ALIASES = {"channels": "channels", "kanaly": "channels", "update": "channels",
            "media": "media", "filmy": "media", STARTUP_CLEAR: STARTUP_CLEAR, EPG: EPG}

FIRST_RUN_AUTO_KEY = "first_run_autoupdate"
FIRST_RUN_ASKED_KEY = "first_run_bouquets_asked"   # = ui.FIRST_RUN_KEY (§14.2): True = "Nie, dodaj poniżej"
FIRST_RUN_DELAY_S = 90                            # po starcie: siec, NTP i EPGImport zdaza wstac
FIRST_RUN_RETRY_S = 60
FIRST_RUN_MAX_TRIES = 30

LABELS = {"channels": "kanałów", "media": "filmów i seriali"}
FIRST_RUN_NOTICE = ("PLMaker: pierwsza aktualizacja kanałów po instalacji.\n"
                    "Bukiety pojawią się za kilka minut – możesz dalej oglądać.")
CLI_NOTICE = "PLMaker: aktualizacja %s zlecona poleceniem plmaker."
EPG_NOTICE = "PLMaker: pobieranie programu TV zlecone poleceniem plmaker."


# ---------------------------------------------------------------------------
# plik zlecenia
# ---------------------------------------------------------------------------

def trigger_path() -> str:
    return compat.path(TRIGGER_PATH)


def parse_trigger(data) -> Optional[str]:
    """Tresc pliku -> "channels" | "media" | "startup_clear" | None (nieznana/za dluga/niepoprawna)."""
    if isinstance(data, str):
        data = data.encode("utf-8", "replace")
    if not isinstance(data, (bytes, bytearray)) or len(data) > TRIGGER_MAX_BYTES:
        return None
    try:
        text = bytes(data).decode("ascii")
    except UnicodeDecodeError:
        return None
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) != 1:
        return None
    return _ALIASES.get(lines[0].lower())


def write_trigger(scope: str, path: Optional[str] = None) -> str:
    """Polecenie plmaker: atomowy zapis zlecenia (tmp + rename). Zwraca sciezke."""
    if scope not in SCOPES and scope not in ACTIONS:
        raise ValueError("nieznany zakres: %r" % (scope,))
    p = path or trigger_path()
    d = os.path.dirname(p) or "."
    tmp = os.path.join(d, ".plmaker.trigger.%d" % os.getpid())
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        os.remove(tmp)
    except OSError:
        pass
    fd = os.open(tmp, flags, 0o600)
    try:
        os.write(fd, (scope + "\n").encode("ascii"))
    finally:
        os.close(fd)
    os.replace(tmp, p)
    return p


def take_trigger(path: Optional[str] = None) -> Tuple[bool, Optional[str]]:
    """Przejmuje plik zlecenia: (byl plik?, zakres albo None gdy niepoprawny). Plik zawsze znika."""
    p = path or trigger_path()
    try:
        os.lstat(p)
    except OSError:
        return False, None
    work = p + ".work"
    try:
        os.replace(p, work)                    # atomowo: drugi odczyt tego samego zlecenia niemozliwy
    except OSError as exc:
        _log.debug("Zlecenie plmaker: rename: %s", exc)
        return False, None
    scope = None
    try:
        st = os.lstat(work)
        ok = stat.S_ISREG(st.st_mode) and st.st_size <= TRIGGER_MAX_BYTES
        getuid = getattr(os, "getuid", None)
        if ok and getuid is not None and st.st_uid != getuid():
            ok = False
        if ok:
            with open(work, "rb") as f:
                scope = parse_trigger(f.read(TRIGGER_MAX_BYTES + 1))
    except OSError as exc:
        _log.debug("Zlecenie plmaker: odczyt: %s", exc)
        scope = None
    finally:
        try:
            os.remove(work)
        except OSError:
            pass
    if scope is None:
        _log.warning("Zlecenie plmaker odrzucone: niepoprawny plik %s", TRIGGER_PATH)
    return True, scope


# ---------------------------------------------------------------------------
# start aktualizacji (watek GUI)
# ---------------------------------------------------------------------------

def start_update(scope: str, on_done=None) -> Tuple[bool, str]:
    """Aktualizacja przez istniejacy worker (tryb "auto": ochrona przed obcieta lista). (zlecono?, komunikat)."""
    from . import settings, worker
    if scope not in SCOPES:
        return False, "Nieznany rodzaj aktualizacji."
    w = worker.get_worker()
    if w.is_running():
        return False, "Trwa inna aktualizacja."
    source = settings.load_source()
    if not (source.link or "").strip():
        return False, "Brak linku od dostawcy (plmaker link)."
    opts = settings.get_options()

    def done(res):
        if scope == "channels":
            try:
                from . import scheduler
                scheduler.get_scheduler().reschedule()
            except Exception:  # noqa: BLE001
                pass
        if on_done is not None:
            on_done(res)

    if scope == "channels":
        req = worker.UpdateRequest(mode="auto", options=opts, source=source, apply=True, scope=worker.SCOPE_CHANNELS)
        w.start(req, None, done)
    else:
        req = worker.UpdateRequest(mode="auto", options=opts, source=source, apply=True, scope=worker.SCOPE_MEDIA)
        w.start_media(req, None, done)
    return True, "Zlecono aktualizację %s." % LABELS[scope]


def start_epg() -> Tuple[bool, str]:
    """plmaker epg: import programu TV przez EPGImport (watek GUI). (zlecono?, komunikat)."""
    from . import epg, scheduler, settings, worker
    if not getattr(settings.get_options(), "epg_enabled", True):
        return False, "Program TV jest wyłączony w ustawieniach PLMaker."
    if worker.get_worker().is_running():
        return False, "Trwa aktualizacja kanałów – spróbuj po jej zakończeniu."
    if not epg.has_enabled_sources():
        return False, "Brak zaznaczonych źródeł PLMaker w EPGImport."
    if epg.import_status()[0]:              # trwajacy import wystarczy - bez drugiego pelnego przebiegu
        return True, "Import programu TV już trwa."
    if epg.trigger_import(retry_if_running=False):
        scheduler.note_epg_import()
        return True, "Uruchomiono pobieranie programu TV."
    if epg.import_status()[0]:
        return True, "Import programu TV już trwa."
    return False, "Nie udało się uruchomić pobierania programu TV (szczegóły w /tmp/plmaker.log)."


# ---------------------------------------------------------------------------
# obserwator pliku zlecenia + pierwsza aktualizacja
# ---------------------------------------------------------------------------

class TriggerWatcher(object):
    """eTimer co 5 s: tylko stat() pliku; gdy jest - przejecie, walidacja, jedna aktualizacja."""

    def __init__(self, path: Optional[str] = None):
        self.path = path
        self.timer = None
        self.stopped = True
        self.started_scopes = []         # testy/diagnostyka

    def start(self) -> None:
        self.stopped = False
        if self.timer is None:
            self.timer = compat.new_timer(self.tick)
        self.timer.start(WATCH_MS, True)

    def stop(self) -> None:
        self.stopped = True
        if self.timer is not None:
            try:
                self.timer.stop()
            except Exception:  # noqa: BLE001
                pass

    def tick(self) -> Optional[str]:
        if self.stopped:
            return None
        if compat.is_shutting_down():
            if not compat.shutdown_final() and self.timer is not None:
                self.timer.start(WATCH_MS, True)   # pytanie o restart ('Nie'): zlecenie czeka w pliku
            return None
        scope = None
        try:
            scope = self.check()
        except Exception as exc:  # noqa: BLE001 - obserwator nie moze sie wywrocic
            _log.debug("Zlecenie plmaker: %s", log.mask(str(exc)))
        if self.timer is not None and not self.stopped:
            self.timer.start(WATCH_MS, True)
        return scope

    def check(self) -> Optional[str]:
        found, scope = take_trigger(self.path or trigger_path())
        if not found or scope is None:
            return None
        if scope == STARTUP_CLEAR:
            from . import startup
            _log.info("Zlecenie plmaker: wyczyszczenie kanalu startowego Enigmy")
            if startup.clear_with_notice():
                self.started_scopes.append(scope)
                return scope
            return None
        if scope == EPG:
            ok, msg = start_epg()
            _log.info("Zlecenie plmaker (epg): %s", msg)
            if ok:
                self.started_scopes.append(scope)
                compat.add_popup(EPG_NOTICE, "info", 6)
                return scope
            compat.add_popup("PLMaker: %s" % msg, "warning", 8)
            return None
        ok, msg = start_update(scope)
        _log.info("Zlecenie plmaker (%s): %s", scope, msg)
        if ok:
            self.started_scopes.append(scope)
            compat.add_popup(CLI_NOTICE % LABELS[scope], "info", 6)
            return scope
        compat.add_popup("PLMaker: %s" % msg, "warning", 8)
        return None


class FirstRun(object):
    """Jednorazowa aktualizacja kanalow po instalacji (flaga first_run_autoupdate w state.json)."""

    def __init__(self):
        self.timer = None
        self.tries = 0
        self.stopped = True

    @staticmethod
    def pending() -> bool:
        from . import settings
        try:
            return bool((settings.load_state() or {}).get(FIRST_RUN_AUTO_KEY))
        except Exception:  # noqa: BLE001
            return False

    def start(self) -> bool:
        if not self.pending():
            return False
        self.stopped = False
        self._arm(FIRST_RUN_DELAY_S)
        _log.info("Pierwsza aktualizacja kanalow po instalacji za %d s", FIRST_RUN_DELAY_S)
        return True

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

    @staticmethod
    def _clear(started: bool) -> None:
        from . import settings
        state = settings.load_state() or {}
        state.pop(FIRST_RUN_AUTO_KEY, None)
        if started:
            state[FIRST_RUN_ASKED_KEY] = True      # pytanie §14.2 = "Nie, dodaj poniżej"
        settings.save_state(state)

    def tick(self) -> bool:
        if self.stopped or not self.pending():
            return False
        if compat.is_shutting_down():
            if not compat.shutdown_final():
                self._arm(FIRST_RUN_RETRY_S)       # pytanie o restart ('Nie'): pierwsza aktualizacja pozniej
            return False
        from . import settings, worker
        if not (settings.load_source().link or "").strip():
            self._clear(False)
            _log.info("Pierwsza aktualizacja pominieta: brak linku")
            return False
        self.tries += 1
        if worker.get_worker().is_running():
            if self.tries < FIRST_RUN_MAX_TRIES:
                self._arm(FIRST_RUN_RETRY_S)
            return False
        self._clear(True)                           # przed startem: drugi start po bledzie niemozliwy
        try:
            ok, msg = start_update("channels")
        except Exception as exc:  # noqa: BLE001
            ok, msg = False, log.mask(str(exc))
        _log.info("Pierwsza aktualizacja kanalow: %s", msg)
        if ok:
            compat.add_popup(FIRST_RUN_NOTICE, "info", 10)
        return ok


_watcher = TriggerWatcher()
_first_run = FirstRun()


def start(session=None) -> None:
    """plugin.sessionstart (reason 0)."""
    _watcher.start()
    try:
        _first_run.start()
    except Exception as exc:  # noqa: BLE001
        _log.warning("Pierwsza aktualizacja: %s", log.mask(str(exc)))


def stop() -> None:
    _watcher.stop()
    _first_run.stop()
