# -*- coding: utf-8 -*-
# PLMaker - ekran "Funkcje eksperymentalne" (SX): Ustawienia → Zaawansowane → Funkcje eksperymentalne.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Generyczny PLMakerSetupPage (settings.PAGES["SX"]) z dodatkami:
#   * wiersze "ui" - panel WWW, powiadomienia i sekrety napisow z extras.json (0600), nie z /etc/enigma2/settings;
#   * podekrany: link zrodla zapasowego (sources_backup.json 0600), PIN blokady (tylko skrot w state.json),
#     zablokowane bukiety, adres i PIN panelu WWW;
#   * po zapisie experimental.apply_changes(): wlaczenie/wylaczenie bez restartu albo komunikat
#     "Zadziała po restarcie dekodera" (wpisy w menu audycji).
# Podsumowania i podekrany funkcji wylaczonej nie importuja jej modulu (wszystko wylaczone = zero zmian).
from __future__ import annotations

from . import compat, experimental, log, settings, uisafe
from . import ui
from .model import SourceConfig
from .ui import PLMakerSetupPage, _err_text, _keyboard_only_class, _mark_secret, label_of

_log = log.get_logger(__name__)

# wiersze "ui" strony SX (wartosci w extras.json)
EXTRA_UI_KEYS = tuple(k for k, kind, _t, _c in settings.PAGES.get("SX", ()) if kind == "ui")
_BOOL_KEYS = ("webui_enabled", "webui_openwebif", "webui_port_enabled", "notify_enabled", "notify_update_failed", "notify_watchdog")
_INT_KEYS = {"webui_port": (1024, 65535), "notify_expiry_days": (0, 60)}
_PASSWORD_KEYS = ("api_token", "telegram_token", "ha_webhook_url", "subs_api_key", "subs_password", "tmdb_api_key")
_TEXT_SECRET_KEYS = ("telegram_chat_id", "subs_username")

PIN_DIGITS = "PIN musi mieć dokładnie 4 cyfry."
PIN_MISMATCH = "PIN-y się różnią. Spróbuj jeszcze raz."
PIN_SAVED = "PIN blokady rodzicielskiej zapisany."
WEBUI_PIN_BAD = "Stały PIN panelu WWW musi mieć dokładnie 6 cyfr (albo zostaw puste – losowy)."
WEBUI_NOT_RUNNING = "Panel WWW jeszcze nie działa. Zapisz ustawienia (zielony) – wystartuje od razu."
NO_BOUQUETS = "Brak bukietów PLMaker. Zrób najpierw aktualizację kanałów."
BACKUP_LINK_BAD = "Link musi zaczynać się od http:// albo https://."
BACKUP_REMOVE_Q = "Usunąć link źródła zapasowego?"
PARENTAL_NEED_PIN = "Blokada rodzicielska potrzebuje PIN-u. Ustaw go teraz."


def _extras_store():
    from . import notify_ext
    return notify_ext


class PLMakerExperimentalPage(PLMakerSetupPage):
    """Strona SX: jeden przelacznik na funkcje (domyslnie wylaczony), opcje widoczne tylko gdy wlaczona."""

    def __init__(self, session, page_id="SX", ctx=None):
        self._extras = dict(_extras_store().load_extras())   # przed _build_elements (wiersze "ui")
        self._parentalDirty = False
        PLMakerSetupPage.__init__(self, session, "SX", ctx)
        self._before = experimental.snapshot(settings.get_options(), self._extras)

    # ------------------------------------------------------------------ elementy
    def _uiElement(self, key):
        if key not in EXTRA_UI_KEYS:
            return PLMakerSetupPage._uiElement(self, key)
        cm = self._cfgmod
        defaults = _extras_store().EXTRA_DEFAULTS
        value = self._extras.get(key, defaults.get(key))
        if key in _BOOL_KEYS:
            el = cm.NoSave(cm.ConfigYesNo(default=bool(defaults.get(key))))
            el.value = bool(value)
            return el
        if key in _INT_KEYS:
            lo, hi = _INT_KEYS[key]
            # ConfigInteger dopelnia zerami do liczby cyfr gornej granicy (8780 -> "08780"); ConfigNumber nie
            num = getattr(cm, "ConfigNumber", None)
            if num is not None and hi >= 10000:
                el = cm.NoSave(num(default=int(defaults.get(key) or lo)))
            else:
                el = cm.NoSave(cm.ConfigInteger(default=int(defaults.get(key) or lo), limits=(lo, hi)))
            try:
                el.value = max(lo, min(hi, int(value)))
            except (TypeError, ValueError):
                pass
            return el
        base = cm.ConfigPassword if key in _PASSWORD_KEYS else cm.ConfigText
        return _mark_secret(self._textEl(str(value or ""), _keyboard_only_class(base)), "secret")

    def _summary(self, target):
        try:
            if target == "XBACKUP":
                if not self._get("failover_enabled"):
                    return ""
                from . import failover
                return failover.backup_summary()
            if target == "XPPIN":
                if not self._get("parental_enabled"):
                    return ""
                from . import parental
                return "ustawiony" if parental.has_pin() else "brak – ustaw"
            if target == "XPBQ":
                if not self._get("parental_enabled"):
                    return ""
                from . import parental
                n = len(parental.config().get("bouquets") or [])
                return ui.count_word(n, "bukiet", "bukiety", "bukietów") if n else "żaden"
            if target == "XREC":
                if not self._get("recorder_enabled"):
                    return ""
                return recordings_summary()
            if target == "XWEBPIN":
                if not self._get("webui_enabled"):
                    return ""
                from . import webui
                if not webui.is_available():
                    return "ruszy po zapisie (zielony)"
                if not webui.is_running():
                    return "http://%s/plmaker · PIN %s" % (webui.local_ip(), webui.current_pin())
                return "http://%s:%s · PIN %s" % (webui.local_ip(), webui.current_port(), webui.current_pin())
        except Exception as exc:  # noqa: BLE001
            _log.debug("Podsumowanie %s: %s", target, _err_text(exc))
            return ""
        return PLMakerSetupPage._summary(self, target)

    # ------------------------------------------------------------------ zdarzenia
    def _entryChanged(self):
        key = self._currentKey()
        PLMakerSetupPage._entryChanged(self)
        if key == "parental_enabled" and self._get("parental_enabled"):
            from . import parental
            if not parental.has_pin():
                self._setPin()
        elif key == "parental_enabled":
            from . import parental
            if parental.has_pin():          # B5: wylaczenie blokady - skrot PIN-u nie musi zostawac w state.json
                self._ask(PIN_REMOVE_TOO_Q, lambda yes: yes and self._removePin(), default=False)
        if key in ("failover_enabled", "parental_enabled", "webui_enabled"):
            self._refreshSummaries()

    def _openTarget(self, target):
        if target == "XBACKUP":
            self._editBackup()
        elif target == "XPPIN":
            self._setPin()
        elif target == "XPBQ":
            self._pickBouquets()
        elif target == "XWEBPIN":
            self._webPin()
        elif target == "XREC":
            uisafe.open_screen(self.session, lambda *a: self._refreshSummaries(), PLMakerRecordings)
        else:
            PLMakerSetupPage._openTarget(self, target)

    # ------------------------------------------------------------------ zrodlo zapasowe
    def _editBackup(self):
        from . import failover
        src = failover.load_backup_source()

        def save(link, user, pw):
            new = SourceConfig(link=link, username=user, password=pw, name=settings.host_from_link(link) or "IPTV")
            try:
                from . import provider
                provider.detect_source(new.link, new.username, new.password)
                failover.save_backup_source(new)
            except Exception as exc:  # noqa: BLE001
                self._message("Nieprawidłowy link:\n%s" % _err_text(exc), "error")
                return
            if self._get("failover_enabled"):
                experimental.refresh_failover_async()
            self._refreshSummaries()

        def got_password(link, user, pw):
            if pw is not None:
                save(link, user, pw)

        def got_user(link, user):
            if user is None:
                return
            self._keyboard("Hasło (źródło zapasowe)", src.password,
                           lambda pw: got_password(link, str(user).strip(), pw))

        def got_link(text=None):
            if text is None or self._closedFlag:
                return
            link = str(text).strip()
            if not link:
                if failover.has_backup(src):
                    self._ask(BACKUP_REMOVE_Q, lambda yes: yes and (failover.clear_backup_source() or
                                                                    self._refreshSummaries()), default=False)
                return
            if not link.startswith("/") and not link.lower().startswith(("http://", "https://")):
                self._message(BACKUP_LINK_BAD, "error")
                return
            if ui.link_needs_login(link):
                self._keyboard("Login (źródło zapasowe)", src.username, lambda u: got_user(link, u))
            else:
                save(link, "", "")

        self._keyboard(label_of("open_backup_source").replace("›", "").strip(), src.link, got_link)

    # ------------------------------------------------------------------ PIN blokady rodzicielskiej
    def _pinBox(self, title, callback):
        """Okno PIN-u (InputBox z gwiazdkami; bez Enigmy - klawiatura). callback(tekst|None)."""
        def done(text=None):
            callback(str(text).strip() if text is not None else None)
        try:
            from Components.Input import Input
            from Screens.InputBox import InputBox
            pin_type = Input.PIN
        except Exception:  # noqa: BLE001 - PC/testy
            self._keyboard(title, "", done)
            return
        uisafe.open_screen(self.session, done, InputBox, title=title, windowTitle="PLMaker", text=" " * 4,
                           maxSize=True, type=pin_type, useableChars="0123456789")

    def _setPin(self):
        from . import parental

        def finish(p1, p2):
            if p2 is None:
                return
            if p1 != p2:
                self._message(PIN_MISMATCH, "error")
                return
            try:
                parental.set_pin(p1)
            except Exception as exc:  # noqa: BLE001
                self._message(_err_text(exc), "error")
                return
            self._parentalDirty = True
            self._refreshSummaries()
            self._message(PIN_SAVED, "info", timeout=4)

        def got_new(p1):
            if p1 is None:
                return
            if not parental.valid_pin(p1):
                self._message(PIN_DIGITS, "error")
                return
            self._pinBox("Powtórz nowy PIN", lambda p2: finish(p1, p2))

        def got_old(old):
            if old is None:
                return
            ok, msg = parental.check_pin(old)
            if not ok:
                self._message(msg, "error")
                return
            self._pinBox("Nowy PIN (4 cyfry)", got_new)

        if not parental.has_pin():
            self._pinBox("Nowy PIN (4 cyfry)", got_new)
            return

        def picked(value=None):
            if value == "change":
                self._pinBox("Obecny PIN", got_old)
            elif value == "remove":
                self._removePin()

        self._choose("PIN blokady rodzicielskiej", [("Zmień PIN", "change"), ("Usuń PIN", "remove")], picked)

    def _removePin(self):
        """B5: usuniecie PIN-u (tylko po podaniu obecnego); parental.clear_pin() wylacza tez blokade."""
        from . import parental
        if not parental.has_pin():
            return

        def got(old):
            if old is None:
                return
            ok, msg = parental.check_pin(old)
            if not ok:
                self._message(msg, "error")
                return
            parental.clear_pin()
            self._parentalDirty = True
            self._refreshSummaries()
            self._message(PIN_REMOVED, "info", timeout=4)

        self._pinBox("Obecny PIN", got)

    def _parentalActive(self) -> bool:
        """Blokada dziala teraz (PIN ustawiony, wlaczona w state.json) - jej oslabienie wymaga PIN-u."""
        try:
            from . import parental
            return bool(parental.has_pin() and parental.config().get("enabled"))
        except Exception:  # noqa: BLE001
            return False

    def _withParentalPin(self, go):
        """Zmiana blokady rodzicielskiej (wylaczenie, 18+, lista bukietow) dopiero po PIN-ie."""
        if not self._parentalActive():
            go()
            return
        from . import parental
        parental.require_pin(self.session, go)

    def _pickBouquets(self):
        self._withParentalPin(self._pickBouquetsNow)

    def _pickBouquetsNow(self):
        from . import parental
        files = experimental.our_bouquet_files()
        if not files:
            self._message(NO_BOUQUETS, "info")
            return
        from . import ui_lists
        locked = set(parental.config().get("bouquets") or [])
        rows = [ui_lists.Row(id=f, label=experimental.bouquet_title(f), on=f in locked,
                             right="18+" if parental.is_adult_name(f) else "") for f in files]

        def done(result=None, *rest):
            if result is None or not hasattr(result, "selected_ids"):
                return
            parental.set_options(bouquets=result.selected_ids())
            self._parentalDirty = True
            self._refreshSummaries()

        uisafe.open_screen(self.session, done, ui_lists.PLMakerChecklist, "parental", None, rows, None, None,
                           False, False, ask_update=False)

    # ------------------------------------------------------------------ panel WWW
    def _webPin(self):
        from . import webui
        if not webui.is_available():
            self._message(WEBUI_NOT_RUNNING, "info")
            return

        def answer(value):
            if value == "new":
                webui.new_session_pin()
                self._refreshSummaries()
                webui.show_pin_on_tv()

        # staly PIN z ustawien zostaje - przycisk tylko wylogowuje (zmiana PIN-u: pole "Stały PIN panelu")
        new_label = "Wyloguj telefony" if webui.configured_pin() else "Nowy PIN (wyloguje telefony)"
        self._choose("Panel WWW", [("OK", "ok"), (new_label, "new")], answer, text=webui.pin_text())

    # ------------------------------------------------------------------ zapis
    def _extraValues(self) -> dict:
        out = {}
        for key in EXTRA_UI_KEYS:
            el = self._els.get(key)
            if el is not None:
                out[key] = el.value
                if key == "webui_pin":
                    out[key] = str(el.value or "").strip()     # zapisany ma byc ten sam, ktory przeszedl walidacje
                if key in _INT_KEYS:
                    lo, hi = _INT_KEYS[key]
                    try:
                        out[key] = max(lo, min(hi, int(el.value)))
                    except (TypeError, ValueError):
                        out[key] = int(_extras_store().EXTRA_DEFAULTS.get(key) or lo)
        return out

    def _validate(self, values) -> str:
        pin = str(values.get("webui_pin") or "").strip()
        # tylko cyfry ASCII (str.isdigit() przepuszcza np. cyfry arabskie - panel zamienilby PIN na losowy)
        if pin and not (len(pin) == 6 and all("0" <= ch <= "9" for ch in pin)):
            return WEBUI_PIN_BAD
        return ""

    def _parentalChanged(self) -> bool:
        before = self._before
        if bool(before.get("flags", {}).get("parental")) != bool(self._get("parental_enabled")):
            return True
        return any(before.get(k) != self._get(k) for k in experimental.PARENTAL_KEYS)

    def _commit(self):
        if self._parentalChanged() and self._parentalActive():
            self._withParentalPin(self._commitNow)
            return
        self._commitNow()

    def _commitNow(self):
        if self._closedFlag:
            return
        values = self._extraValues()
        err = self._validate(values)
        if err:
            self._message(err, "error")
            return
        if self._get("parental_enabled"):
            from . import parental
            if not parental.has_pin():
                self._message(PARENTAL_NEED_PIN, "warning", callback=self._setPin)
                return
        changed = dict((k, v) for k, v in values.items() if self._extras.get(k) != v)
        if changed:
            try:
                self._extras = dict(_extras_store().save_extras(changed))
            except Exception as exc:  # noqa: BLE001
                self._message("Nie udało się zapisać ustawień:\n%s" % _err_text(exc), "error")
                return
        session = self.session
        PLMakerSetupPage._commit(self)           # config.plugins.plmaker.* + zamkniecie ekranu
        self._applyRuntime(session)

    def _applyRuntime(self, session):
        before = self._before
        after = experimental.snapshot(settings.get_options(), self._extras)
        self._before = after
        notices = experimental.apply_changes(before, after, session)
        flags = after.get("flags", {})
        if self._parentalDirty and flags.get("parental") and before.get("flags", {}).get("parental"):
            try:
                experimental.sync_parental()
            except Exception as exc:  # noqa: BLE001
                _log.warning("Blokada rodzicielska: %s", _err_text(exc))
        self._parentalDirty = False
        pin_changed = before.get("webui_pin") != after.get("webui_pin")
        if flags.get("webui") and (not before.get("flags", {}).get("webui") or pin_changed):
            try:
                from . import webui
                if webui.is_available():
                    webui.show_pin_on_tv()
            except Exception as exc:  # noqa: BLE001
                _log.debug("Panel WWW: %s", _err_text(exc))
        if notices:
            compat.add_popup("\n".join(notices), "info", 10)
        return notices


# ---------------------------------------------------------------------------
# Nagrania PLMaker (B4, test na dekoderze 01.12.2026): lista wpisow z recordings.json - bez niej nieudany
# albo zaplanowany wpis blokowal nowe nagrania na koncie z 1 polaczeniem, a Recorder.cancel/remove nie byly
# nigdzie wolane. Wejscie: Funkcje eksperymentalne -> "Nagrania PLMaker" i EPG -> INFO -> MENU -> "PLMaker: nagrania".
# ---------------------------------------------------------------------------

REC_TITLE = "Nagrania PLMaker"
REC_EMPTY = "Brak nagrań. Nagranie zaplanujesz w EPG: INFO na audycji, potem MENU → „PLMaker: nagraj audycję”."
REC_HINT = "Zielony – anuluj nagranie, czerwony – usuń z listy (plik nagrania zostaje)."
REC_CANCEL_Q = "Anulować nagranie „%s”?"
REC_REMOVE_Q = "Usunąć „%s” z listy nagrań? Plik nagrania zostanie na dysku."
REC_NOT_ACTIVE = "To nagranie już się nie odbędzie – możesz je tylko usunąć z listy (czerwony)."
PIN_REMOVED = "PIN blokady rodzicielskiej usunięty."
PIN_REMOVE_TOO_Q = "Usunąć też PIN?"
_ACTIVE = ("scheduled", "recording", "interrupted")

_REC_FHD = ui._screen("PLMakerRecordings", ui.PRODUCT + " – nagrania", 1500, 900, """
	<widget name="list" position="30,20" size="1440,640" font="Regular;28" itemHeight="54" scrollbarMode="showOnDemand" />
	<widget name="info" position="30,670" size="1440,150" font="Regular;26" valign="top" />
""")


def recording_row(rec: dict) -> str:
    """'02.12 20:58–22:05 · TVN 7 · Film · Zaplanowane' (bez adresow)."""
    import time as _time
    try:
        a = _time.strftime("%d.%m %H:%M", _time.localtime(int(rec.get("start") or rec.get("begin") or 0)))
        b = _time.strftime("%H:%M", _time.localtime(int(rec.get("end") or 0)))
    except (TypeError, ValueError, OverflowError):
        a, b = "?", "?"
    status = rec.get("status_text") or _status_text(rec)
    if rec.get("fallback") and rec.get("status") in ("scheduled", "recording"):
        status += " (zapis PLMaker)"
    return "%s–%s · %s · %s · %s" % (a, b, rec.get("channel") or "IPTV", rec.get("name") or "Nagranie", status)


def _status_text(r: dict) -> str:
    from . import recorder
    return recorder.STATUS_TEXT.get(r.get("status"), r.get("status") or "")


def recordings_summary() -> str:
    """Wiersz "Nagrania PLMaker": ile aktywnych i wszystkich."""
    from . import recorder
    recs = recorder.get_recorder().list()
    if not recs:
        return "brak"
    active = sum(1 for r in recs if r.get("status") in _ACTIVE)
    return "aktywne: %d · wszystkie: %d" % (active, len(recs))


class PLMakerRecordings(uisafe.SafeScreen, ui.Screen, ui._Base):
    """Czerwony = Usuń (wpis z listy, plik zostaje), zielony = Anuluj nagranie; oba z potwierdzeniem."""
    SKIN_FHD = _REC_FHD
    SKIN_HD = ui._scale_skin(_REC_FHD, ui._HD)

    def __init__(self, session, recorder=None):
        self.skin = ui._pick_skin(PLMakerRecordings)
        ui.Screen.__init__(self, session)
        self.skinName = "PLMakerRecordings"
        self._initBase()
        self._rec = recorder
        self["list"] = ui.MenuList([])
        self["info"] = ui.Label("")
        self["key_red"] = ui.StaticText("Usuń")
        self["key_green"] = ui.StaticText("Anuluj nagranie")
        self["key_yellow"] = ui.StaticText("")
        self["key_blue"] = ui.StaticText("")

        def mv(*names):
            return lambda: ui._list_move(self["list"], *names)

        self["actions"] = ui.action_map({
            "ok": self.keyInfo, "info": self.keyInfo, "cancel": self.close,
            "red": self.keyRemove, "green": self.keyCancel,
            "up": mv("goLineUp", "up"), "down": mv("goLineDown", "down"),
            "left": mv("goPageUp", "pageUp"), "right": mv("goPageDown", "pageDown"),
            "pageUp": mv("goPageUp", "pageUp"), "pageDown": mv("goPageDown", "pageDown"),
        }, prio=-1)
        self.setTitle(REC_TITLE)
        self.onLayoutFinish.append(self.reload)

    def recorder(self):
        if self._rec is None:
            from . import recorder
            self._rec = recorder.get_recorder(self.session)
        return self._rec

    def reload(self):
        try:
            rec = self.recorder()
            rec.tick()                          # stan timerow Enigmy i zakonczone okna (B3)
            items = [(recording_row(r), r["id"]) for r in rec.list()]
        except Exception as exc:  # noqa: BLE001
            self["list"].setList([])
            self["info"].setText("Nie można odczytać listy nagrań: %s" % _err_text(exc))
            return
        self["list"].setList(items)
        self["info"].setText(REC_HINT if items else REC_EMPTY)

    def _current(self):
        cur = self["list"].getCurrent()
        if not cur:
            return None
        return self.recorder().get(cur[1])

    def keyInfo(self):
        r = self._current()
        if r is None:
            return
        lines = [recording_row(r)]
        if r.get("error"):
            lines.append(r["error"])
        if r.get("file"):
            lines.append(r["file"])
        elif r.get("backend") == "native":
            lines.append("Nagrywa Enigma – plik w jej liście nagrań.")
        self._message("\n".join(lines), "info")

    def keyCancel(self):
        r = self._current()
        if r is None:
            return
        if r.get("status") not in _ACTIVE:
            self._message(REC_NOT_ACTIVE, "info", timeout=5)
            return
        rid = r["id"]

        def answer(yes):
            if yes:
                self.recorder().cancel(rid)
                self.reload()

        self._ask(REC_CANCEL_Q % (r.get("name") or "Nagranie"), answer, default=False)

    def keyRemove(self):
        r = self._current()
        if r is None:
            return
        rid = r["id"]

        def answer(yes):
            if yes:
                self.recorder().remove(rid)
                self.reload()

        self._ask(REC_REMOVE_Q % (r.get("name") or "Nagranie"), answer, default=False)
