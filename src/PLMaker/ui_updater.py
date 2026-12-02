# -*- coding: utf-8 -*-
# PLMaker - ekran "Aktualizacja wtyczki": sprawdzenie wersji, instalacja jednym przyciskiem, lista zmian,
# instalacja z pliku .ipk oraz codzienne, nieblokujace powiadomienie. Logika w updater.py.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Kolory: czerwony = wstecz, zielony = zainstaluj/OK, zolty = lista zmian, niebieski = z pliku.
# Po instalacji tylko pytanie o PELNY restart dekodera (TryQuitMainloop 2) - nigdy restart samego GUI.
from __future__ import annotations

import os

from . import __version__, compat, log, uisafe, updater
from .uisafe import SafeScreen
from .ui import (PRODUCT, ScrollLabel, StaticText, Screen, _Base, _HD, _err_text, _list_move, _pick_skin,
                 _scale_skin, _screen, _worker_running, action_map)

_log = log.get_logger(__name__)

TITLE = "Aktualizacja wtyczki"
# Zgemma H11S potrafi zawisnac przy zamykaniu systemu (czarny ekran, pomaga tylko odlaczenie zasilania)
REBOOT_WARNING = ("Uwaga: na Zgemma H11S restart potrafi zawisnąć na czarnym ekranie. "
                  "Jeśli trwa ponad 2 minuty, odłącz zasilanie na 10 s.")
REBOOT_QUESTION = "Uruchomić ponownie dekoder teraz?\n\n" + REBOOT_WARNING
NOTIFY_TEXT = "Jest nowa wersja PLMaker %s – zainstalować?"
NOTIFY_CHOICES = [("Tak", "yes"), ("Później", "later"), ("Pokaż zmiany", "changes")]
BUSY_TEXT = "Trwa aktualizacja bukietów - poczekaj na jej zakończenie."

_UPDATE_FHD = _screen("PLMakerUpdate", PRODUCT + " – " + TITLE.lower(), 1500, 900, """
	<widget name="text" position="30,20" size="1440,790" font="Regular;28" />
""")
_CHANGES_FHD = _screen("PLMakerChangelog", PRODUCT + " – lista zmian", 1500, 900, """
	<widget name="text" position="30,20" size="1440,790" font="Regular;27" />
""")


def changelog_text(info: dict) -> str:
    body = (info or {}).get("body") or ""
    head = "PLMaker %s" % ((info or {}).get("version") or "?")
    return "%s\n\n%s" % (head, body.strip() or "Wydanie nie ma opisu zmian.")


def status_text(info: dict) -> str:
    info = info or {}
    st = info.get("status")
    lines = ["Zainstalowana wersja: %s" % __version__]
    if st == "update":
        lines += ["Dostępna wersja: %s%s" % (info.get("version"), " (beta)" if info.get("prerelease") else ""),
                  "", "Zielony – zainstaluj. Przed instalacją powstanie kopia ustawień. Żółty – lista zmian.",
                  "", changelog_text(info)]
    elif st == "current":
        lines += ["", info.get("message") or updater.UP_TO_DATE % __version__]
    elif st == "checking":
        lines += ["", "Sprawdzanie dostępności nowej wersji…"]
    else:
        lines += ["", info.get("message") or updater.NO_INFO]
    lines += ["", "Niebieski – instalacja z pliku .ipk (/tmp, /media/hdd, /media/usb). Czerwony – wróć."]
    return "\n".join(lines)


class PLMakerChangelog(SafeScreen, Screen, _Base):
    SKIN_FHD = _CHANGES_FHD
    SKIN_HD = _scale_skin(_CHANGES_FHD, _HD)

    def __init__(self, session, info=None):
        self.skin = _pick_skin(PLMakerChangelog)
        Screen.__init__(self, session)
        self.skinName = "PLMakerChangelog"
        self._initBase()
        self["text"] = ScrollLabel(changelog_text(info))
        self["key_red"] = StaticText("Wstecz")
        self["key_green"] = StaticText("Zamknij")
        self["key_yellow"] = StaticText("")
        self["key_blue"] = StaticText("")
        self["actions"] = action_map({
            "cancel": self.close, "red": self.close, "ok": self.close, "green": self.close,
            "up": self._up, "down": self._down, "left": self._up, "right": self._down,
            "pageUp": self._up, "pageDown": self._down,
        }, prio=-1)
        self.setTitle("Aktualizacja wtyczki → lista zmian")

    def _up(self):
        _list_move(self["text"], "goPageUp", "pageUp")

    def _down(self):
        _list_move(self["text"], "goPageDown", "pageDown")


class PLMakerUpdate(SafeScreen, Screen, _Base):
    SKIN_FHD = _UPDATE_FHD
    SKIN_HD = _scale_skin(_UPDATE_FHD, _HD)

    def __init__(self, session, info=None, install=False):
        self.skin = _pick_skin(PLMakerUpdate)
        Screen.__init__(self, session)
        self.skinName = "PLMakerUpdate"
        self._initBase()
        self.info = info or {"status": "checking"}
        self._busy = False
        self._searching = False         # Z pliku…: szukanie .ipk w watku tla
        self._autoInstall = bool(install)
        self["text"] = ScrollLabel("")
        self["key_red"] = StaticText("Wstecz")
        self["key_green"] = StaticText("")
        self["key_yellow"] = StaticText("")
        self["key_blue"] = StaticText("Z pliku…")
        self["actions"] = action_map({
            "cancel": self.keyBack, "red": self.keyBack,
            "ok": self.keyGreen, "green": self.keyGreen,
            "yellow": self.keyChanges, "blue": self.keyFromFile,
            "up": self._up, "down": self._down, "left": self._up, "right": self._down,
            "pageUp": self._up, "pageDown": self._down,
        }, prio=-1)
        self.setTitle(TITLE)
        self.onLayoutFinish.append(self._start)

    def _up(self):
        _list_move(self["text"], "goPageUp", "pageUp")

    def _down(self):
        _list_move(self["text"], "goPageDown", "pageDown")

    # --- stan ekranu
    def _show(self, text=None):
        if self._closedFlag:
            return
        self["text"].setText(text if text is not None else status_text(self.info))
        st = self.info.get("status")
        self["key_green"].setText("" if self._busy else ("Zainstaluj" if st == "update" else "Sprawdź ponownie"))
        self["key_yellow"].setText("Lista zmian" if self.info.get("body") and not self._busy else "")
        self["key_blue"].setText("" if self._busy else "Z pliku…")

    def _start(self):
        if self.info.get("status") == "checking":
            self._check(False)
        else:
            self._show()
            if self._autoInstall and self.info.get("status") == "update":
                self._installRelease(True)

    def _check(self, force):
        self.info = {"status": "checking"}
        self._show()
        updater.check_async(self._checked, force=force)

    def _checked(self, info):
        self.info = info or {"status": "none"}
        self._show()

    # --- klawisze
    def keyBack(self):
        if self._busy:
            self._message("Trwa instalacja – poczekaj na jej zakończenie.", "info")
            return
        self.close()

    def keyGreen(self):
        if self._busy or self._searching or self.info.get("status") == "checking":
            return
        if self.info.get("status") == "update":
            self._ask("Zainstalować PLMaker %s?\nPrzed instalacją powstanie kopia ustawień dekodera."
                      % self.info.get("version"), self._installRelease, default=True)
        else:
            self._check(True)

    def keyChanges(self):
        if self.info.get("body") and not self._busy:
            uisafe.open_screen(self.session, None, PLMakerChangelog, self.info)

    def keyFromFile(self):
        if self._busy or getattr(self, "_searching", False):
            return
        # listdir /media/hdd i odczyt .ipk w watku tla: uspiony dysk albo zawieszony udzial sieciowy
        # zamrozilby obraz. Bez _busy - Wstecz zamyka okno, gdy szukanie wisi.
        self._searching = True
        self._show("Szukam plików PLMaker .ipk…")
        compat.run_in_thread(updater.find_local_ipks, on_done=self._filesFound, on_error=self._filesNotFound)

    def _filesNotFound(self, exc=None):
        _log.warning("Szukanie plikow .ipk: %s", _err_text(exc))
        self._filesFound([])

    def _filesFound(self, files):
        self._searching = False
        if self._closedFlag:
            return
        self._show()
        if not files:
            self._message("Nie znaleziono pliku PLMaker .ipk w /tmp, /media/hdd, /media/usb ani "
                          "/media/hdd/backup.", "info")
            return
        choices = [("%s – wersja %s" % (os.path.basename(p), v or "?"), (p, v)) for p, v in files]
        self._choose("Zainstaluj z pliku…", choices, self._fileChosen)

    def _fileChosen(self, choice):
        if not choice:
            return
        p, ver = choice
        cmp = updater.compare_versions(ver, __version__)
        note = " (starsza niż zainstalowana %s)" % __version__ if cmp < 0 else (
            " (ta sama wersja – reinstalacja)" if cmp == 0 else "")
        self._ask("Zainstalować PLMaker %s%s z pliku\n%s?" % (ver, note, p),
                  lambda yes: self._installFile(p) if yes else None, default=cmp > 0)

    # --- instalacja
    def _guard(self) -> bool:
        if _worker_running():
            self._message(BUSY_TEXT, "info")
            return False
        self._busy = True
        return True

    def _installRelease(self, yes):
        if not yes or not self._guard():
            return
        self._show("Pobieranie PLMaker %s i sprawdzanie sumy kontrolnej…" % self.info.get("version"))
        compat.run_in_thread(updater.prepare_release, self.info,
                             on_done=lambda r: self._prepared(r[0], r[1]), on_error=self._failed)

    def _installFile(self, p):
        if not self._guard():
            return
        self._show("Sprawdzanie pliku i kopia ustawień…")
        compat.run_in_thread(updater.prepare_file, p,
                             on_done=lambda r: self._prepared(p, r[1]), on_error=self._failed)

    def _prepared(self, ipk, backup):
        self._show("Kopia ustawień: %s\n\nInstalowanie pakietu (opkg)… Nie wyłączaj dekodera." % backup)
        updater.install_ipk(ipk, lambda ok, msg: self._installed(ok, msg, backup))

    def _installed(self, ok, msg, backup):
        self._busy = False
        if not ok:
            self._show("%s\n\nKopia ustawień: %s" % (msg, backup))
            self._message(msg, "error")
            return
        self._show("%s\n\nKopia ustawień: %s" % (msg, backup))
        ask_reboot(self)

    def _failed(self, exc):
        self._busy = False
        text = str(exc) if isinstance(exc, updater.UpdateError) else _err_text(exc)
        _log.warning("Aktualizacja wtyczki: %s", log.mask(text))
        self._show()
        self._message("Aktualizacja nie powiodła się:\n%s" % text, "error")


def ask_reboot(owner) -> None:
    """Tak -> pelny restart dekodera (tryb 2). Nie -> zmiany po nastepnym uruchomieniu."""
    def answer(yes):
        if yes:
            updater.reboot(owner.session)
        else:
            owner._message("Nowa wersja zadziała po ponownym uruchomieniu dekodera.", "info", timeout=8)
    owner._ask(REBOOT_QUESTION, answer, default=True)


def open_updater(session, callback=None, info=None, install=False):
    if callback is not None:
        return uisafe.open_screen(session, callback, PLMakerUpdate, info, install)
    return uisafe.open_screen(session, None, PLMakerUpdate, info, install)


def notify_update(info: dict) -> None:
    """Nieblokujace powiadomienie (kolejka Notifications - pokaze sie, gdy uzytkownik jest na InfoBarze)."""
    text = NOTIFY_TEXT % info.get("version", "?")
    try:
        from Tools import Notifications
        from Screens.ChoiceBox import ChoiceBox
    except ImportError:
        _log.info("Powiadomienie: %s", text)
        return

    def answer(choice=None):
        act = choice[1] if choice else "later"
        session = compat.get_session()
        if act == "later" or session is None:
            return
        open_updater(session, info=info, install=(act == "yes"))

    try:
        Notifications.AddNotificationWithCallback(uisafe.guard(answer, "powiadomienie o nowej wersji"), ChoiceBox, title=text, list=list(NOTIFY_CHOICES))
    except Exception as exc:  # noqa: BLE001 - starsze obrazy: sam popup
        _log.debug("AddNotificationWithCallback: %s", exc)
        compat.add_popup(text + " (PLMaker → Więcej opcji → Aktualizacja wtyczki)", "info", 15)


def daily_check() -> bool:
    """Wolane cyklicznie z plugin._Background; ruch sieciowy najwyzej raz na 24 h (cache w updater)."""
    return updater.auto_check(notify_update)
