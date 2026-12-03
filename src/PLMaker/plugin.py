# -*- coding: utf-8 -*-
# PLMaker - punkt wejscia wtyczki Enigma2 (Plugins(), SESSIONSTART, menu).
# init_config() definiuje config.plugins.plmaker i raz uruchamia migracje 1.0 -> 1.1 (settings.migrate).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
from __future__ import annotations

import os

from . import __version__, compat, log, settings

_log = log.get_logger(__name__)

# config.plugins.plmaker musi istniec przed Plugins() (np. show_in_extensions)
try:
    settings.init_config()
except Exception as _exc:  # nie blokujemy ladowania listy wtyczek
    _log.error("init_config nie powiodl sie: %s", log.mask(str(_exc)))

PRODUCT = "PLMaker"
_DESCRIPTION = "PLMaker – Playlist Maker · © 2026 Grabowski98"     # opis w menu wtyczek
PLAYER_NAME = "PLMaker Player"
PLAYER_DESCRIPTION = "Filmy i seriale z przewijaniem (panel Xtream)"


def main(session, **kwargs):
    """Otwiera menu glowne (bez linku menu samo uruchamia kreator S19)."""
    from .ui import PLMakerMainMenu
    session.open(PLMakerMainMenu)


def player_main(session, **kwargs):
    """PLMaker Player (UX_SPEC §16): przegladarka filmow i seriali z odtwarzaczem z przewijaniem."""
    from . import ui_player
    ui_player.open_player(session)


_shutdown_hooked = False
_shutdown_done = False


def _on_shutdown():
    """Faza 'before shutdown' reaktora - PRZED joinem puli watkow ('during'): przerywamy prace w tle,
    inaczej Enigma czekalaby przy standby/restarcie GUI, az aktualizacja seriali sie skonczy.

    Idempotentne (reason=1 w sessionstart i hak reaktora moga przyjsc oba, w dowolnej kolejnosci). Najpierw
    flaga compat.is_shutting_down(): od tej chwili zaden kod PLMaker nie tworzy nowych deskryptorow w petli
    Enigmy (playService watchdoga, EPGImport, eConsoleAppContainer, nowe watki) - inaczej przy restarcie
    dekodera assert ebase.cpp:155 'notifiers.find(fd) == notifiers.end()'."""
    global _shutdown_done
    compat.mark_shutting_down(True)
    if _shutdown_done:
        return
    _shutdown_done = True
    for name, fn in (("pobieranie", _stop_downloads),
                     ("watchdog", _stop_watchdog), ("zadania w tle", _background.stop),
                     ("harmonogram", _stop_scheduler), ("zlecenia plmaker", _stop_remote),
                     ("kanal startowy", _stop_startup),
                     ("worker", _stop_worker),
                     ("funkcje eksperymentalne", _stop_experimental)):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - zamykanie nie moze sie wywrocic na jednym elemencie
            _log.debug("Zamykanie (%s): %s", name, log.mask(str(exc)))
    _log.info("Zamykanie Enigmy - zatrzymano PLMaker (watchdog, harmonogram, zadania w tle)")


def _stop_downloads():
    """Pobieranie VOD (watek z puli reaktora) blokowaloby join puli w fazie 'during' az do konca pliku - przy
    restarcie i glebokim czuwaniu czarny ekran na kilkadziesiat minut. Anulujemy (plik .part zostaje do
    wznowienia). Bez importu: modul bywa zaladowany przez rejestrator bez managera."""
    import sys
    m = sys.modules.get(__package__ + ".downloads")
    mgr = getattr(m, "_manager", None) if m is not None else None
    if mgr is None:
        return
    for j in mgr.snapshot():
        if j.status in (m.QUEUED, m.RUNNING):
            mgr.cancel(j)


def _stop_watchdog():
    from . import watchdog
    watchdog.stop()


def _stop_scheduler():
    from . import scheduler
    scheduler.get_scheduler().stop()


def _stop_remote():
    from . import remote
    remote.stop()


def _stop_startup():
    from . import startup
    startup.stop()


def _stop_worker():
    from . import worker
    worker.get_worker().shutdown()


def _stop_experimental():
    from . import experimental
    experimental.stop()


def _hook_shutdown():
    global _shutdown_hooked
    if _shutdown_hooked:
        return
    try:
        from twisted.internet import reactor
        reactor.addSystemEventTrigger("before", "shutdown", _on_shutdown)
        _shutdown_hooked = True
    except Exception as exc:  # noqa: BLE001 - brak twisted (PC/testy)
        _log.debug("Brak reaktora Twisted: %s", log.mask(str(exc)))


def sessionstart(reason, session=None, **kwargs):
    """reason==0: zapamietanie sesji, konfiguracja, start harmonogramu; reason==1: zatrzymanie harmonogramu."""
    if reason == 0:
        global _shutdown_done
        _shutdown_done = False
        compat.mark_shutting_down(False)
        if session is not None:
            compat.set_session(session)
        if compat.IS_ENIGMA:
            _hook_shutdown()
        try:
            settings.init_config()
            log.set_level(settings.get_options().log_level)
        except Exception as exc:
            _log.error("Konfiguracja PLMaker nie zostala zainicjowana: %s", log.mask(str(exc)))
        try:
            from . import scheduler
            scheduler.get_scheduler().start()
            _log.info("PLMaker %s uruchomiony", __version__)
        except Exception as exc:
            _log.error("Harmonogram auto-aktualizacji nie wystartowal: %s", log.mask(str(exc)))
        try:   # polecenie plmaker (plik /tmp/plmaker.trigger) i pierwsza aktualizacja po instalacji
            from . import remote
            remote.start(session)
        except Exception as exc:  # noqa: BLE001
            _log.error("Zlecenia plmaker: %s", log.mask(str(exc)))
        try:   # martwy kanal startowy Enigmy (po innej wtyczce IPTV): pytanie po ~20 s, watek GUI
            from . import startup
            startup.start(session)
        except Exception as exc:  # noqa: BLE001
            _log.error("Kanal startowy: %s", log.mask(str(exc)))
        if session is not None:
            try:
                from . import watchdog
                watchdog.start(session)
            except Exception as exc:  # noqa: BLE001
                _log.error("Watchdog strumienia nie wystartowal: %s", log.mask(str(exc)))
        try:   # funkcje eksperymentalne: tylko wlaczone (domyslnie zadna - zero watkow i portow)
            from . import experimental
            experimental.start(session)
        except Exception as exc:  # noqa: BLE001
            _log.error("Funkcje eksperymentalne: %s", log.mask(str(exc)))
        _background.start()
        _schedule_preload()
    elif reason == 1:
        _on_shutdown()


PRELOAD_DELAY_MS = 15000
PRELOAD_MODULES = ("player", "provider", "settings", "worker")
_preload_timer = None


def preload_modules():
    """Watek tla chwile po starcie: ciezsze moduly (bez ekranow) - inaczej pierwsze otwarcie menu trwa >1 s."""
    import importlib
    for name in PRELOAD_MODULES:
        try:
            importlib.import_module("." + name, __package__)
        except Exception as exc:  # noqa: BLE001
            _log.debug("Wstepne ladowanie %s: %s", name, log.mask(str(exc)))
    try:
        settings.load_source()
    except Exception as exc:  # noqa: BLE001
        _log.debug("Wstepne ladowanie zrodla: %s", log.mask(str(exc)))


def _schedule_preload():
    global _preload_timer
    try:
        _preload_timer = compat.new_timer(lambda: compat.run_in_thread(preload_modules))
        _preload_timer.start(PRELOAD_DELAY_MS, True)
    except Exception as exc:  # noqa: BLE001
        _log.debug("Wstepne ladowanie: %s", log.mask(str(exc)))


class _Background(object):
    """Lekkie zadania w tle (2.0): ostrzezenie o koncu abonamentu po kazdej aktualizacji (stan sprawdzany
    co 10 min - jeden odczyt pliku) i odswiezanie lokalnej kopii list PLMaker Player co player_cache_h."""

    CHECK_MS = 10 * 60 * 1000
    FIRST_MS = 3 * 60 * 1000
    RETRY_MS = 60 * 1000

    def __init__(self):
        self.timer = None
        self.seen_run = None
        self.last_refresh = 0.0
        self.media_running = False

    def start(self):
        self.stopped = False
        if self.timer is None:
            self.timer = compat.new_timer(self.tick)
        self.timer.start(self.FIRST_MS, True)

    def stop(self):
        self.stopped = True
        if self.timer is not None:
            try:
                self.timer.stop()
            except Exception:  # noqa: BLE001
                pass

    def tick(self):
        if getattr(self, "stopped", False):
            return
        if compat.is_shutting_down():
            if not compat.shutdown_final() and self.timer is not None:
                self.timer.start(self.RETRY_MS, True)   # pytanie o restart ('Nie'): sprobujemy za chwile
            return                              # zamykanie Enigmy: bez sieci, watkow i nowego terminu
        try:
            self.check_expiry()
        except Exception as exc:  # noqa: BLE001
            _log.debug("Ostrzezenie o koncu konta: %s", log.mask(str(exc)))
        try:
            self.refresh_player_cache()
        except Exception as exc:  # noqa: BLE001
            _log.debug("Odswiezanie list Playera: %s", log.mask(str(exc)))
        try:   # nowa wersja wtyczki: siec najwyzej raz na 24 h (cache w updater), powiadomienie nieblokujace
            from . import ui_updater
            ui_updater.daily_check()
        except Exception as exc:  # noqa: BLE001
            _log.debug("Sprawdzanie nowej wersji: %s", log.mask(str(exc)))
        if self.timer is not None:
            self.timer.start(self.CHECK_MS, True)

    def check_expiry(self, now=None) -> str:
        """Po kazdej aktualizacji (zmiana last_run w stanie) albo raz po starcie: popup N dni przed koncem."""
        state = settings.load_state()
        run = state.get("last_run") if isinstance(state, dict) else None
        if run == self.seen_run and self.seen_run is not None:
            return ""
        self.seen_run = run if run is not None else 0
        from . import player
        text = player.check_expiry(state, settings.get_options(), now=now)
        if text:
            compat.add_popup(text, "warning", 15)
        return text

    def refresh_player_cache(self, now=None):
        """2.0: "Aktualizuj filmy i seriale" w tle wg wlasnego harmonogramu (Ustawienia → Odświeżanie filmów
        i seriali: codziennie o 03:30 / co 12 h / wyłączone): cala biblioteka PLMaker Player i - tylko w trybie
        zgodnosci - bukiety filmow i seriali. Aktualizacja kanalow ma osobny harmonogram (scheduler)."""
        import time as _t
        from . import scheduler, worker
        opts = settings.get_options()
        now = int(_t.time() if now is None else now)
        state = settings.load_state() or {}
        rec = state.get(worker.MEDIA_STATE_KEY) or {}
        if not scheduler.media_update_due(now, opts, int(rec.get("last_run") or 0), bool(rec.get("ok", True))):
            return False
        if self.media_running:
            return False
        source = settings.load_source()
        if not (source.link or "").strip():
            return False
        try:
            from . import player
            if not player.is_available(source) and not worker.media_bouquets_wanted(opts):
                return False                    # M3U bez bukietow filmow - nie ma czego odswiezac
        except Exception as exc:  # noqa: BLE001 - w razie watpliwosci zachowanie jak dotad
            _log.debug("Filmy i seriale - sprawdzenie zrodla: %s", exc.__class__.__name__)
        w = worker.get_worker()
        if w.is_running():
            return False                        # kanaly albo cos innego - sprobujemy przy nastepnym tyknieciu
        req = worker.UpdateRequest(mode="auto", options=opts, source=source, apply=True, scope=worker.SCOPE_MEDIA)
        self.media_running = True
        self.last_refresh = now
        try:
            w.start_media(req, None, self._media_done)
        except Exception as exc:  # noqa: BLE001 - BusyError i inne: nastepne tykniecie
            self.media_running = False
            _log.info("Odswiezanie filmow i seriali nie wystartowalo: %s", log.mask(str(exc)))
            return False
        _log.info("Start automatycznego odswiezania filmow i seriali")
        return True

    def _media_done(self, result=None):
        self.media_running = False
        if result is not None:
            _log.info("Odswiezanie filmow i seriali: %s", "OK" if result.ok else log.mask(result.error or "blad"))
        try:   # eksperymentalne: nowe odcinki ulubionych seriali (watek roboczy; wylaczone = nic)
            from . import experimental
            experimental.after_media_update(result)
        except Exception as exc:  # noqa: BLE001
            _log.debug("Nowe odcinki: %s", log.mask(str(exc)))


_background = _Background()


def menu(menuid, **kwargs):
    """Wpis w menu glownym (jak BouquetMakerXtream), gdy show_in_setup. 1.1.2: wczesniej trafial do Ustawien."""
    if menuid == "mainmenu" and settings.get_options().show_in_setup:
        return [(PRODUCT, main, "plmaker", 50), (PLAYER_NAME, player_main, "plmaker_player", 51)]
    return []


def _icon():
    here = os.path.dirname(os.path.abspath(__file__))
    return "plugin.png" if os.path.isfile(os.path.join(here, "plugin.png")) else None


def Plugins(**kwargs):
    from .ui import PluginDescriptor as PD
    opts = settings.get_options()
    icon = _icon()
    plugin_kwargs = {"name": PRODUCT, "description": _DESCRIPTION, "where": PD.WHERE_PLUGINMENU, "fnc": main}
    if icon:
        plugin_kwargs["icon"] = icon
    result = [
        PD(**plugin_kwargs),
        PD(name=PRODUCT, description=_DESCRIPTION, where=PD.WHERE_MENU, fnc=menu),
        PD(name=PRODUCT, description=PRODUCT + " – automatyczna aktualizacja", where=PD.WHERE_SESSIONSTART,
           fnc=sessionstart, needsRestart=False),
    ]
    if opts.show_in_extensions:
        result.insert(1, PD(name=PRODUCT, description=_DESCRIPTION, where=PD.WHERE_EXTENSIONSMENU, fnc=main))
    # PLMaker Player: osobna pozycja w menu wtyczek i w menu rozszerzen (ta sama ikona)
    player_kwargs = {"name": PLAYER_NAME, "description": PLAYER_DESCRIPTION, "where": PD.WHERE_PLUGINMENU,
                     "fnc": player_main}
    if icon:
        player_kwargs["icon"] = icon
    result.append(PD(**player_kwargs))
    result.append(PD(name=PLAYER_NAME, description=PLAYER_DESCRIPTION, where=PD.WHERE_EXTENSIONSMENU,
                     fnc=player_main))
    try:   # eksperymentalne: archiwum i nagrywanie z menu audycji - tylko gdy wlaczone
        from . import experimental
        result += experimental.plugin_descriptors(PD, opts)
    except Exception as exc:  # noqa: BLE001
        _log.error("Funkcje eksperymentalne (menu): %s", log.mask(str(exc)))
    try:   # eksperymentalne: panel WWW w menu OpenWebif "Dodatki" (przed startem serwera OpenWebif)
        from . import experimental
        experimental.register_openwebif()
    except Exception as exc:  # noqa: BLE001
        _log.error("Panel WWW w OpenWebif: %s", log.mask(str(exc)))
    return result
