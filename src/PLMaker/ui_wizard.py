# -*- coding: utf-8 -*-
# PLMaker - kreator pierwszego uruchomienia (S19) i jednorazowe pytanie o uklad bukietow (S20).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Kreator to osobne ekrany laczone przez openWithCallback (bez frameworka Wizard): kazdy krok zamyka sie
# z wynikiem "next" / "back" / "abort", a nastepny otwiera sterownik Wizard. Siec tylko w watkach.
from __future__ import annotations

from typing import Callable, Optional

from . import compat, log, settings, uisafe
from .uisafe import SafeScreen
from .model import SourceConfig
from .ui import (PRODUCT, ConfigListScreen, Label, Screen, StaticText, _Base, _err_text, _HD, _lists, _native,
                 _masked_text_class, _scale_skin, _screen, _skin_for, _SETTINGS_TOP_PLAIN_FHD, action_map, as_owner,
                 bouquets_word,
                 channels_word, commit_elements, connection_test, description_of, find_links, getConfigListEntry,
                 index_channels, link_needs_login, load_index, load_link_from, load_selection, open_page,
                 read_links, run_update, save_selection, SetupContext, TEST_TEXTS, _mark_secret, summary_value)

_log = log.get_logger(__name__)

STEPS = 6
ABORT_TEXT = "Przerwać konfigurację? Link zostanie zapamiętany, reszta ustawień zostanie domyślna."
ABORT_NO_LINK_TEXT = "Przerwać konfigurację? Link nie zostanie zapisany."
STEP1_TEXT = ("Podaj link od dostawcy. Najwygodniej: wgraj go plikiem przez FTP do /etc/enigma2/plmaker/playlists.txt "
              "(albo plmaker_link.txt na pendrive) – kreator sam go znajdzie. Możesz też wpisać go klawiaturą (OK).")
STEP3_HELP = ("Zaznaczyliśmy polskie kategorie bez PPV. Odznacz to, czego nie oglądasz. Żółty – wszystkie, "
              "niebieski – żadna.")
STEP4_HELP = ("Chcesz tylko swoje miasto? Niebieski – odznacz wszystkie, potem OK na swoim mieście. Możesz też "
              "zostawić wszystkie.")
CHECKING_TEXT = "Sprawdzam połączenie…"
LAYOUT_QUESTION = ("Bukiety mogą odpowiadać kategoriom Twojego dostawcy (jak w panelu IPTV): sam wybierasz, "
                   "które chcesz, i nadajesz im nazwy. Przełączyć? Zobaczysz listę i podgląd przed zapisem.")
LAYOUT_CHOICES = [("Tak, pokaż listę kategorii (zalecane)", "yes"), ("Nie, zostaw bukiety tematyczne", "no"),
                  ("Zapytaj później", "later")]
LINK_FILE = "/tmp/plmaker_link.txt"
# kreator sam sprawdza te pliki (pierwszy z linkiem wygrywa): stale miejsce jak w BMX + /tmp, pendrive, dysk
LINK_FILES = ("/etc/enigma2/plmaker/playlists.txt", "/tmp/plmaker_link.txt", "/media/usb/plmaker_link.txt",
              "/media/hdd/plmaker_link.txt")


def _first_link_file():
    """(sciezka, linki) pierwszego pliku z linkiem albo None. Watek tla."""
    for path in LINK_FILES:
        try:
            links = read_links(path)
        except Exception:  # noqa: BLE001 - brak pliku / brak dostepu
            links = None
        if links:
            return path, links
    return None


def step_title(n: int, extra: str = "") -> str:
    title = "Konfiguracja %s – krok %d z %d" % (PRODUCT, n, STEPS)
    return "%s · %s" % (title, extra) if extra else title


def done_text(opts=None) -> str:
    opts = opts or settings.get_options()
    where = "na początku" if getattr(opts, "bouquet_position", "bottom") == "top" else "na końcu"
    return ("Gotowe! Bukiety %s są %s listy bukietów. Program TV pojawi się w ciągu kilku minut.\n"
            "Zmiany bukietów: %s → Bukiety kanałów. Filmy i seriale: %s → PLMaker Player."
            % (PRODUCT, where, PRODUCT, PRODUCT))


def _city_key(name: str):
    try:
        from . import cleaner
        fn = getattr(cleaner, "regional_city_key", None)
        return fn(name) if callable(fn) else None
    except Exception:  # noqa: BLE001
        return None


def selected_have_cities(sel, catalog, index) -> bool:
    """Czy wsrod zaznaczonych kategorii live sa kanaly TVP3 z miastem (krok 4 kreatora)."""
    chosen = set(it.id for it in sel.live.items if it.on and not it.missing_since)
    if not chosen:
        return False
    channels = []
    if catalog:
        for ch in catalog[1] or []:
            if isinstance(ch, dict):
                channels.append((str(ch.get("cat")), ch.get("raw") or ch.get("name") or "", ch.get("city")))
            else:
                channels.append((str(getattr(ch, "group_id", "") or getattr(ch, "category", "")),
                                 getattr(ch, "name", "") or "", None))
    elif index is not None:
        channels = [(str(c.get("cat")), c.get("raw") or "", c.get("city")) for c in index_channels(index)]
    for cat, name, city in channels:
        if cat in chosen and (city or _city_key(name)):
            return True
    return False


def _catalog_job():
    from . import worker
    fn = getattr(worker, "fetch_live_catalog", None)
    if not callable(fn):
        return None
    return fn(3600)


class Wizard(object):
    """Sterownik krokow S19: 1 link, 2 test, 3 bukiety, 4 miasta TVP3, 5 trzy pytania, 6 podglad i zapis."""

    def __init__(self, owner, on_finished: Optional[Callable] = None):
        self.owner = as_owner(owner)
        self.session = self.owner.session
        self.on_finished = on_finished
        self.catalog = None
        self.answers = {"epg": True, "auto": True, "media": False}
        self.sel = None
        self.screens = []           # kolejno otwarte ekrany kreatora (do testow i diagnostyki)

    def start(self):
        self.step1()

    def _finish(self, outcome):
        if self.on_finished is not None:
            try:
                self.on_finished(outcome)
            except Exception as exc:  # noqa: BLE001
                _log.warning("Koniec kreatora: %s", _err_text(exc))

    def _open(self, cb, cls, *args):
        self.screens.append(cls.__name__)
        uisafe.open_screen(self.session, cb, cls, self, *args)

    # --- krok 1: link ---
    def step1(self):
        self._open(self._step1Done, WizardLinkStep)

    def _step1Done(self, result=None):
        if result == "next":
            self.step2()
        else:
            self._finish("cancelled")

    # --- krok 2: test ---
    def step2(self):
        self._open(self._step2Done, WizardTestStep)

    def _step2Done(self, result=None):
        if result == "next":
            self.step3()
        elif result == "back":
            self.step1()
        else:
            self._finish("cancelled")

    # --- krok 3: bukiety (S2 ze wstepnym zaznaczeniem 5.4 - robi je reconcile przy pierwszym pobraniu) ---
    def step3(self):
        self.screens.append("S2")
        self.sel = load_selection()
        _lists().open_categories(self.session, "live", self._step3Done, sel=self.sel, persist=True,
                                 ask_update=False, help=STEP3_HELP, title=step_title(3, "Bukiety kanałów"),
                                 wizard_abort=ABORT_TEXT)

    def _step3Done(self, res=None, *rest):
        if res == "abort":                    # EXIT -> „Przerwać konfigurację?” -> Tak
            self._finish("cancelled")
            return
        if res is None:                       # czerwony = Wstecz
            self.step2()
            return
        if selected_have_cities(self.sel, self.catalog, load_index()):
            self.step4()
        else:
            self.step5()

    # --- krok 4: miasta TVP3 (S7, wszystkie zaznaczone) ---
    def step4(self):
        self.screens.append("S7")
        ul = _lists()
        sel = self.sel or load_selection()

        def on_save(result):
            sel.regional = ul.cities_from_result(result)
            save_selection(sel)
            return None

        uisafe.open_screen(self.session, self._step4Done, ul.PLMakerChecklist, "regional",
                                      step_title(4, "Twoje miasta TVP3"), ul.city_rows(sel.regional, load_index()),
                                      STEP4_HELP, None, False, False, None, None, on_save=on_save,
                                      ask_update=False, wizard_abort=ABORT_TEXT)

    def _step4Done(self, res=None, *rest):
        if res == "abort":
            self._finish("cancelled")
            return
        if res is None:
            self.step3()
        else:
            self.step5()

    # --- krok 5: trzy pytania ---
    def step5(self):
        self._open(self._step5Done, WizardFinalStep)

    def _step5Done(self, result=None):
        if result == "next":
            self.step6()
        elif result == "back":
            self.step3()
        else:
            self._finish("cancelled")

    # --- krok 6: podglad i zapis ---
    def step6(self):
        """§14.2: przed pierwszym zapisem pytanie o usuniecie innych bukietow, potem podglad i zapis."""
        from .ui import ask_first_run_bouquets
        ask_first_run_bouquets(self.owner, self._step6Preview)

    def _step6Preview(self):
        self.screens.append("S18")

        def header(result):
            plans = list(getattr(result, "plans", None) or [])
            stats = getattr(result, "stats", None) or {}
            channels = stats.get("live_kept")
            if channels is None:
                channels = sum(len(p.entries) for p in plans if getattr(p, "kind", "") == "live")
            return "Powstanie %s, %s." % (bouquets_word(len(plans)), channels_word(int(channels or 0)))

        run_update(self.owner, "manual", force_preview=True, header=header, on_finished=self._step6Done,
                   title=step_title(6, "Podgląd"))

    def _step6Done(self, outcome):
        if outcome == "cancelled":
            self.step3()
            return
        if outcome != "applied":
            self._finish(outcome)
            return

        def after(*a):
            if self.answers.get("media"):
                open_page(self.owner, "S9", SetupContext())
            self._finish("applied")

        self.owner._message(done_text(), "info", callback=after)


def start_wizard(owner, on_finished=None) -> Wizard:
    """Start kreatora z ekranu (menu glowne) albo z samej sesji Enigmy."""
    wiz = Wizard(owner, on_finished)
    wiz.start()
    return wiz


# ---------------------------------------------------------------------------
# Ekrany krokow
# ---------------------------------------------------------------------------
class _StepMixin(_Base):
    def _abort(self):
        self._ask(ABORT_TEXT, lambda yes: self.close("abort") if yes else None, default=False)


class WizardLinkStep(SafeScreen, ConfigListScreen, Screen, _StepMixin):
    """Krok 1: link (OK = klawiatura), login i haslo tylko przy samym adresie panelu; niebieski = z pliku."""
    SKIN_FHD = _SETTINGS_TOP_PLAIN_FHD
    SKIN_HD = _scale_skin(_SETTINGS_TOP_PLAIN_FHD, _HD)

    def __init__(self, session, wizard):
        self.skin = _skin_for(self.SKIN_FHD, self.SKIN_HD)
        Screen.__init__(self, session)
        self.skinName = "PLMakerSettingsTopPlain"
        self._initBase()
        self.wizard = wizard
        self._busy = False
        settings.init_config()
        cm = settings._cfgmod()
        if cm is None:
            raise RuntimeError("Brak modułu konfiguracji Enigmy2")
        src = settings.load_source()
        self._src = src
        self._link = cm.NoSave(_masked_text_class(cm)(default=src.link, fixed_size=False))
        self._link.value = src.link
        self._user = cm.NoSave(cm.ConfigText(default=src.username, fixed_size=False))
        self._user.value = src.username
        self._pass = cm.NoSave(cm.ConfigPassword(default=src.password, fixed_size=False))
        self._pass.value = src.password
        _mark_secret(self._link, "link")
        _mark_secret(self._user, "secret")
        _mark_secret(self._pass, "secret")
        self["top"] = Label(STEP1_TEXT)
        self["description"] = StaticText("")
        self["status"] = Label("")
        self["key_red"] = StaticText("Anuluj")
        self["key_green"] = StaticText("Dalej")
        self["key_yellow"] = StaticText("")
        self["key_blue"] = StaticText("Wczytaj z pliku")
        lst = []
        try:
            ConfigListScreen.__init__(self, lst, session=session, on_change=self._changed)
        except TypeError:
            ConfigListScreen.__init__(self, lst, session=session)
        self["actions"] = action_map({"cancel": self._abort, "red": self._abort, "green": self.keyNext,
                                      "blue": self.keyFile, "info": self.keyInfo, "yellow": lambda: None},
                                     setup=True, prio=-2)
        self.setTitle(step_title(1, "Link"))
        self._build()
        try:
            self["config"].onSelectionChanged.append(self._desc)
        except Exception:  # noqa: BLE001
            pass
        self.onLayoutFinish.append(self._layoutFinished)

    def _build(self):
        entries = [getConfigListEntry("Link do listy", self._link, description_of("link"))]
        if link_needs_login(self._link.value) or self._src.username:
            entries.append(getConfigListEntry("Login", self._user, description_of("username")))
            entries.append(getConfigListEntry("Hasło", self._pass, description_of("password")))
        self["config"].list = entries

    def _changed(self):
        self._build()
        self._desc()

    def getCurrentValue(self):
        """Wyswietlacz dekodera (SetupSummary): bez jawnego linku, loginu i hasla."""
        return summary_value(self["config"])

    def _editSecret(self) -> bool:
        """OK/TEXT na linku, loginie, hasle: VirtualKeyBoard z prawdziwa wartoscia (jak S5 _editText).
        Natywne keyText bierze tekst z getCurrentValue() - tu zamaskowany - i po OK zapisalby maske."""
        try:
            cur = self["config"].getCurrent()
        except Exception:  # noqa: BLE001
            return False
        el = cur[1] if cur and len(cur) > 1 else None
        if el is None or not any(el is x for x in (self._link, self._user, self._pass)):
            return False
        title = "Link do listy" if el is self._link else ("Login" if el is self._user else "Hasło")

        def done(text=None):
            if text is None or self._closedFlag:
                return
            el.value = text if el is self._pass else str(text).strip()
            self._build()            # zmiana linku moze pokazac albo ukryc Login/Haslo
            self._desc()

        self._keyboard(title, el.value or "", done)
        return True

    def keySelect(self):
        if self._busy or self._editSecret():
            return
        _native(self, "keySelect")

    def keyText(self):
        if self._busy or self._editSecret():
            return
        _native(self, "keyText")

    def keyOK(self):
        self.keySelect()

    def _desc(self):
        try:
            cur = self["config"].getCurrent()
        except Exception:  # noqa: BLE001
            cur = None
        self["description"].setText(cur[2] if cur and len(cur) > 2 else "")

    def _layoutFinished(self):
        self._desc()
        if not (self._link.value or "").strip():
            compat.run_in_thread(_first_link_file, on_done=self._fileFound, on_error=lambda e: None)

    def _fileFound(self, found):
        if self._closedFlag or not found or (self._link.value or "").strip():
            return
        path, links = found

        def answer(yes):
            if yes:
                load_link_from(self, [("Plik %s" % path, path, links[:1])], self._setLink)

        self._ask("Znaleziono link w %s. Użyć?" % path, answer, default=True)

    def _setLink(self, link):
        self._link.value = link
        self._build()
        self._desc()

    def keyInfo(self):
        self._message(STEP1_TEXT + "\n\n" + description_of("link"), "info")

    def keyFile(self):
        if self._busy:
            return
        self._busy = True
        self["status"].setText("Szukam pliku z linkiem…")

        def found(res):
            self._busy = False
            if self._closedFlag:
                return
            self["status"].setText("")
            load_link_from(self, res or [], self._setLink)

        compat.run_in_thread(find_links, on_done=found, on_error=lambda exc: found([]))

    def source(self) -> SourceConfig:
        link = (self._link.value or "").strip()
        if link_needs_login(link):
            user, pw = (self._user.value or "").strip(), self._pass.value or ""
        else:
            user, pw = "", ""
        return SourceConfig(link=link, username=user, password=pw, name=settings.host_from_link(link) or "IPTV")

    @staticmethod
    def _linkProblem(src):
        """(tekst, rodzaj) bledu linku albo None - wspolne dla Dalej i przerwania kreatora."""
        if not src.link:
            return "Najpierw wklej link od dostawcy.", "warning"
        if not src.link.lower().startswith(("http://", "https://")) and not src.link.startswith("/"):
            return TEST_TEXTS["link"], "error"
        if link_needs_login(src.link) and not (src.username and src.password):
            return "Link to sam adres panelu – wpisz też login i hasło.", "warning"
        return None

    def _abort(self):
        """Krok 1: ABORT_TEXT obiecuje zapamietanie linku - zapisujemy go (w tle) przed zamknieciem."""
        if self._busy:
            return
        src = self.source()
        if self._linkProblem(src) is not None:
            self._ask(ABORT_NO_LINK_TEXT, self._abortNoSave, default=False)
            return
        self._ask(ABORT_TEXT, self._abortSave, default=False)

    def _abortNoSave(self, yes):
        if yes:
            self.close("abort")

    def _abortSave(self, yes):
        if not yes or self._closedFlag or self._busy:
            return
        src, old = self.source(), self._src
        if (src.link, src.username, src.password) == (old.link, old.username, old.password):
            self.close("abort")                      # nic sie nie zmienilo - juz zapisane
            return
        self._busy = True
        self["status"].setText("Zapisywanie…")
        compat.run_in_thread(settings.save_source, src, on_done=self._abortSaved, on_error=self._saveFailed)

    def _abortSaved(self, *args):
        self._busy = False
        self._closeSafely("abort")

    def keyNext(self):
        if self._busy:
            return
        src = self.source()
        problem = self._linkProblem(src)
        if problem is not None:
            self._message(*problem)
            return
        self._busy = True
        self["status"].setText("Zapisywanie…")
        compat.run_in_thread(settings.save_source, src, on_done=self._saved, on_error=self._saveFailed)

    def _saved(self, *args):
        self._busy = False
        self._closeSafely("next")

    def _saveFailed(self, exc):
        self._busy = False
        if self._closedFlag:
            return
        self["status"].setText("")
        self._message("Nie udało się zapisać linku:\n%s" % _err_text(exc), "error")


_TEXT_FHD = _screen("PLMakerWizardText", PRODUCT, 1400, 560, """
	<widget name="text" position="30,20" size="1340,380" font="Regular;30" valign="center" halign="center" />
	<widget name="status" position="30,410" size="1340,60" font="Regular;26" valign="center" halign="center" foregroundColor="#00c8c8c8" />
""")


class WizardTestStep(SafeScreen, Screen, _StepMixin):
    """Krok 2: test polaczenia uruchamia sie sam; w tle pobierana jest lista kanalow (liczniki, indeks)."""
    SKIN_FHD = _TEXT_FHD
    SKIN_HD = _scale_skin(_TEXT_FHD, _HD)

    def __init__(self, session, wizard):
        self.skin = _skin_for(self.SKIN_FHD, self.SKIN_HD)
        Screen.__init__(self, session)
        self.skinName = "PLMakerWizardText"
        self._initBase()
        self.wizard = wizard
        self.ok = False
        self.running = False
        self["text"] = Label(CHECKING_TEXT)
        self["status"] = Label("")
        self["key_red"] = StaticText("Wstecz")
        self["key_green"] = StaticText("")
        self["key_yellow"] = StaticText("")
        self["key_blue"] = StaticText("")
        self["actions"] = action_map({"cancel": self._abort, "red": lambda: self.close("back"),
                                      "green": self.keyNext, "yellow": self.keyRetry, "ok": self.keyNext,
                                      "info": lambda: self._message("Sprawdzamy, czy dostawca odpowiada i czy "
                                                                    "konto jest aktywne.", "info")}, prio=-1)
        self.setTitle(step_title(2, "Test połączenia"))
        self.onLayoutFinish.append(self.run)

    def run(self):
        if self.running:
            return
        self.running = True
        self.ok = False
        self["text"].setText(CHECKING_TEXT)
        self["key_green"].setText("")
        self["key_yellow"].setText("")
        self["status"].setText("")
        import threading
        ev = threading.Event()
        self._trackQuery(ev)            # Wstecz/EXIT zamyka ekran -> onClose przerywa pobieranie
        if self._cancelBackgroundQueries not in self.onClose:
            self.onClose.append(self._cancelBackgroundQueries)
        compat.run_in_thread(connection_test, settings.load_source(), settings.get_options(), cancel=ev,
                             on_done=self._done,
                             on_error=lambda exc: self._done({"ok": False, "text": TEST_TEXTS["network"]}))

    def _done(self, res):
        self.running = False
        if self._closedFlag:
            return
        res = res or {}
        self.ok = bool(res.get("ok"))
        text = res.get("text") or TEST_TEXTS["network"]
        if self.ok:
            text = text.replace("Połączenie działa.", "Połączono.", 1)
            self["key_green"].setText("Dalej")
            if res.get("account"):
                try:
                    state = settings.load_state()
                    state["account"] = res["account"]
                    settings.save_state(state)
                except Exception as exc:  # noqa: BLE001
                    _log.debug("Stan konta: %s", _err_text(exc))
            self["status"].setText("Pobieram listę kanałów…")
            compat.run_in_thread(_catalog_job, on_done=self._catalog, on_error=self._catalogFailed)
        else:
            self["key_yellow"].setText("Sprawdź ponownie")
            self["status"].setText("Żółty – sprawdź ponownie. Czerwony – wróć i popraw link.")
        self["text"].setText(log.mask(text))

    def _catalog(self, catalog):
        self.wizard.catalog = catalog
        if not self._closedFlag:
            self["status"].setText("")

    def _catalogFailed(self, exc):
        _log.info("Kreator: lista kanalow niedostepna (%s)", _err_text(exc))
        if not self._closedFlag:
            self["status"].setText("")

    def keyNext(self):
        if self.ok:
            self.close("next")

    def keyRetry(self):
        if not self.ok and not self.running:
            self.run()


class WizardFinalStep(SafeScreen, ConfigListScreen, Screen, _StepMixin):
    """Krok 5: program TV, automatyczna aktualizacja o 04:30, filmy i seriale."""
    SKIN_FHD = _SETTINGS_TOP_PLAIN_FHD
    SKIN_HD = _scale_skin(_SETTINGS_TOP_PLAIN_FHD, _HD)

    def __init__(self, session, wizard):
        self.skin = _skin_for(self.SKIN_FHD, self.SKIN_HD)
        Screen.__init__(self, session)
        self.skinName = "PLMakerSettingsTopPlain"
        self._initBase()
        self.wizard = wizard
        cm = settings._cfgmod()
        if cm is None:
            raise RuntimeError("Brak modułu konfiguracji Enigmy2")
        a = wizard.answers
        self._epg = cm.NoSave(cm.ConfigSelection(choices=[("1", "Tak"), ("0", "Nie")], default="1"))
        self._epg.value = "1" if a.get("epg", True) else "0"
        self._auto = cm.NoSave(cm.ConfigSelection(choices=[("1", "Tak"), ("0", "Nie")], default="1"))
        self._auto.value = "1" if a.get("auto", True) else "0"
        self._media = cm.NoSave(cm.ConfigSelection(choices=[("0", "Nie"), ("1", "Tak")], default="0"))
        self._media.value = "1" if a.get("media", False) else "0"
        self["top"] = Label("Na koniec trzy pytania. Zielony – dalej, do podglądu zmian.")
        self["description"] = StaticText("")
        self["status"] = Label("")
        self["key_red"] = StaticText("Wstecz")
        self["key_green"] = StaticText("Dalej")
        self["key_yellow"] = StaticText("")
        self["key_blue"] = StaticText("")
        entries = [
            getConfigListEntry("Pobierać program TV (EPG)?", self._epg,
                               "Program telewizyjny do kanałów z polskich źródeł – widoczny pod przyciskiem EPG."),
            getConfigListEntry("Aktualizować listę automatycznie co noc o 04:30?", self._auto,
                               "Odświeża listę w tle, bez Twojego udziału. Godzinę zmienisz w Ustawieniach."),
            getConfigListEntry("Filmy i seriale także jako kanały w bukietach?", self._media,
                               "Zwykle niepotrzebne: filmy i seriale z przewijaniem są w PLMaker Player. „Tak” otworzy "
                               "po kreatorze ekran trybu zgodności, gdzie wybierzesz kategorie."),
        ]
        try:
            ConfigListScreen.__init__(self, entries, session=session, on_change=self._desc)
        except TypeError:
            ConfigListScreen.__init__(self, entries, session=session)
        self["actions"] = action_map({"cancel": self._abort, "red": lambda: self.close("back"),
                                      "green": self.keyNext, "info": self._desc}, setup=True, prio=-2)
        self.setTitle(step_title(5, "Na koniec"))
        try:
            self["config"].onSelectionChanged.append(self._desc)
        except Exception:  # noqa: BLE001
            pass
        self.onLayoutFinish.append(self._desc)

    def _desc(self):
        try:
            cur = self["config"].getCurrent()
        except Exception:  # noqa: BLE001
            cur = None
        self["description"].setText(cur[2] if cur and len(cur) > 2 else "")

    def keyNext(self):
        a = self.wizard.answers
        a["epg"] = self._epg.value == "1"
        a["auto"] = self._auto.value == "1"
        a["media"] = self._media.value == "1"
        sect = settings.section()
        els = []
        if sect is not None:
            if getattr(sect, "epg_enabled", None) is not None:
                sect.epg_enabled.value = a["epg"]
                els.append(sect.epg_enabled)
            if getattr(sect, "auto_update", None) is not None:
                sect.auto_update.value = a["auto"]
                els.append(sect.auto_update)
            if a["auto"]:
                if getattr(sect, "auto_mode", None) is not None:
                    sect.auto_mode.value = "time"
                    els.append(sect.auto_mode)
                if getattr(sect, "auto_time", None) is not None:
                    sect.auto_time.value = [4, 30]
                    els.append(sect.auto_time)
        try:
            commit_elements(els)
        except Exception as exc:  # noqa: BLE001
            self._message("Nie udało się zapisać ustawień:\n%s" % _err_text(exc), "error")
            return
        self.close("next")


# ---------------------------------------------------------------------------
# S20 Pytanie o uklad (jednorazowo po migracji z ukladem tematycznym)
# ---------------------------------------------------------------------------
def _commit_layout(provider_layout: bool) -> None:
    sect = settings.section()
    if sect is None:
        return
    els = []
    if provider_layout:
        if getattr(sect, "bouquet_layout", None) is not None:
            sect.bouquet_layout.value = "provider"
            els.append(sect.bouquet_layout)
        sort = getattr(sect, "sort_live", None)
        if sort is not None and sort.value == "canonical":
            sort.value = "provider"
            els.append(sort)
    if getattr(sect, "layout_asked", None) is not None:
        sect.layout_asked.value = True
        els.append(sect.layout_asked)
    commit_elements(els)


def preselect_from_state(sel) -> bool:
    """Zaznaczenie z 1.0: kategorie, z ktorych co najmniej 1 kanal trafil do bukietow (state.json).
    False, gdy tej informacji nie ma (zostaje wstepne zaznaczenie 5.4)."""
    try:
        ids = settings.load_state().get("live_source_categories")
    except Exception:  # noqa: BLE001
        ids = None
    if not isinstance(ids, list) or not ids:
        return False
    chosen = set(str(i) for i in ids)
    for it in sel.live.items:
        it.on = it.id in chosen
    return True


def ask_layout(owner, on_finished=None) -> None:
    """S20: Tak -> lista kategorii (zaznaczenie z 1.0), po zapisie uklad dostawcy i aktualizacja z podgladem;
    Nie -> layout_asked; Zapytaj pozniej -> nic."""
    owner = as_owner(owner)

    def finish(outcome):
        if on_finished is not None:
            on_finished(outcome)

    def listed(res=None, *rest):
        if res is None:                       # anulowano liste - pytanie zostaje na pozniej
            finish("later")
            return
        try:
            _commit_layout(True)
        except Exception as exc:  # noqa: BLE001
            owner._message("Nie udało się zapisać układu:\n%s" % _err_text(exc), "error")
            finish("failed")
            return
        run_update(owner, "manual", force_preview=True, on_finished=finish)

    def answer(value):
        if value == "yes":
            sel = load_selection()
            ul = _lists()

            def prepare_and_open():
                ul.open_categories(owner.session, "live", listed, sel=sel, persist=True, ask_update=False)

            if preselect_from_state(sel):
                try:
                    save_selection(sel)
                except Exception as exc:  # noqa: BLE001
                    _log.warning("Zaznaczenie z 1.0: %s", _err_text(exc))
            prepare_and_open()
        elif value == "no":
            try:
                _commit_layout(False)
            except Exception as exc:  # noqa: BLE001
                owner._message("Nie udało się zapisać:\n%s" % _err_text(exc), "error")
            finish("no")
        else:
            finish("later")

    owner._choose("%s – nowy układ bukietów" % PRODUCT, LAYOUT_CHOICES, answer, text=LAYOUT_QUESTION)
