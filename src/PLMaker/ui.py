# -*- coding: utf-8 -*-
# PLMaker - ekrany Enigma2: menu glowne (S1), ustawienia S4-S14 (PLMakerSetupPage),
# kopie (S15), informacje (S16), postep (S17), podglad (S18) oraz sterowanie listami S2/S3/S7/S8a/S12a.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Zasady: zadnego I/O sieciowego w watku GUI (siec idzie przez worker albo compat.run_in_thread),
# zadnego restartu GUI, wszystkie teksty bledow przechodza przez log.mask. Teksty UI wg UX_SPEC sekcja 1.
from __future__ import annotations

import datetime
import os
import re
import shutil
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from . import __version__, compat, log, settings, skin_fhd, uisafe
from .uisafe import SafeScreen
from .model import BusyError, SourceConfig

_log = log.get_logger(__name__)

PRODUCT = "PLMaker"
_HERE = os.path.dirname(os.path.abspath(__file__))
LINK_FILE_NAME = "plmaker_link.txt"


# ---------------------------------------------------------------------------
# Importy Enigma2 z atrapami (modul musi sie importowac na PC bez Enigmy)
# ---------------------------------------------------------------------------
class _FakeWidget(object):
    """Atrapa komponentu GUI na PC (Label, StaticText, MenuList, ActionMap...)."""

    def __init__(self, *args, **kwargs):
        first = args[0] if args else None
        self.text = first if isinstance(first, str) else ""
        self.list = first if isinstance(first, list) else []
        self.value = 0
        self.boolean = False
        self.onSelectionChanged = []
        self.index = 0
        self.l = self  # noqa: E741 - zgodnosc z eListbox (self["x"].l.setList)
        if isinstance(first, list) and len(args) > 1 and isinstance(args[1], dict):
            self.actions = args[1]
        elif len(args) > 1 and isinstance(args[1], dict):
            self.actions = args[1]
        else:
            self.actions = {}

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: None

    def setText(self, text):
        self.text = text

    def getText(self):
        return self.text

    def setList(self, lst):
        self.list = lst

    def getList(self):
        return self.list

    def getCurrent(self):
        if 0 <= self.index < len(self.list):
            return self.list[self.index]
        return None

    def getCurrentIndex(self):
        return self.index

    def getSelectedIndex(self):
        return self.index

    def setCurrentIndex(self, idx):
        self.index = idx

    def moveToIndex(self, idx):
        self.index = idx

    def getSelectionsList(self):
        return [(i[0][0], i[0][1], i[0][2]) for i in self.list if i[0][3]]


class _FakeScreen(object):
    """Atrapa Screen na PC."""

    def __init__(self, session, parent=None, *args, **kwargs):
        self.session = session
        self._widgets = {}
        self.onLayoutFinish = []
        self.onClose = []
        self.onShown = []
        self.onExecBegin = []
        self.onExecEnd = []
        self.helpList = []
        self.closed_with = None
        self.title = ""

    def __setitem__(self, key, value):
        self._widgets[key] = value

    def __getitem__(self, key):
        return self._widgets[key]

    def __contains__(self, key):
        return key in self._widgets

    def setTitle(self, title):
        self.title = title

    def close(self, *retval):
        self.closed_with = retval
        for fnc in list(self.onClose):
            fnc()


class _FakeConfigListScreen(object):
    def __init__(self, lst, session=None, on_change=None, **kwargs):
        self["config"] = _FakeWidget(lst)
        self.entryChanged = on_change or (lambda: None)
        self.onChangedEntry = []

    def keySelect(self):
        pass

    def keyMenu(self):
        pass

    def keyText(self):
        pass


class _FakeMessageBox(object):
    TYPE_YESNO = 0
    TYPE_INFO = 1
    TYPE_WARNING = 2
    TYPE_ERROR = 3


class _FakePluginDescriptor(object):
    WHERE_PLUGINMENU = "pluginmenu"
    WHERE_EXTENSIONSMENU = "extensionsmenu"
    WHERE_MENU = "menu"
    WHERE_SESSIONSTART = "sessionstart"
    WHERE_AUTOSTART = "autostart"

    def __init__(self, name="", description="", where=None, icon=None, fnc=None, wakeupfnc=None,
                 needsRestart=None, internal=False, weight=0, **kwargs):
        self.name = name
        self.description = description
        self.where = where if isinstance(where, list) else [where]
        self.icon = icon
        self.fnc = fnc
        self.needsRestart = needsRestart
        self.weight = weight


class _FakeDialog(_FakeScreen):
    """Atrapa ChoiceBox / VirtualKeyBoard / LocationBox (tylko do importu na PC)."""


def _imp(module: str, name: str, fallback):
    try:
        mod = __import__(module, fromlist=[name])
        return getattr(mod, name)
    except Exception:
        return fallback


def _fake_entry(*args):
    return args


def _fake_selection_entry(description, value, index, selected):
    return [(description, value, index, selected)]


Screen = _imp("Screens.Screen", "Screen", _FakeScreen)
MessageBox = _imp("Screens.MessageBox", "MessageBox", _FakeMessageBox)
ChoiceBox = _imp("Screens.ChoiceBox", "ChoiceBox", _FakeDialog)
VirtualKeyBoard = _imp("Screens.VirtualKeyBoard", "VirtualKeyBoard", _FakeDialog)
LocationBox = _imp("Screens.LocationBox", "LocationBox", _FakeDialog)
ActionMap = _imp("Components.ActionMap", "ActionMap", _FakeWidget)
Label = _imp("Components.Label", "Label", _FakeWidget)
ScrollLabel = _imp("Components.ScrollLabel", "ScrollLabel", _FakeWidget)
ProgressBar = _imp("Components.ProgressBar", "ProgressBar", _FakeWidget)
MenuList = _imp("Components.MenuList", "MenuList", _FakeWidget)
StaticText = _imp("Components.Sources.StaticText", "StaticText", _FakeWidget)
SelectionList = _imp("Components.SelectionList", "SelectionList", _FakeWidget)
SelectionEntryComponent = _imp("Components.SelectionList", "SelectionEntryComponent", _fake_selection_entry)
ConfigListScreen = _imp("Components.ConfigList", "ConfigListScreen", _FakeConfigListScreen)
getConfigListEntry = _imp("Components.config", "getConfigListEntry", _fake_entry)
PluginDescriptor = _imp("Plugins.Plugin", "PluginDescriptor", _FakePluginDescriptor)


def _fake_text_entry(pos=(0, 0), size=(0, 0), font=0, flags=0, text="", color=None, color_sel=None, **kw):
    return (0, int(pos[0]), int(pos[1]), int(size[0]), int(size[1]), font, flags, text, color, color_sel)


MultiContentEntryText = _imp("Components.MultiContent", "MultiContentEntryText", _fake_text_entry)
_eListboxPythonMultiContent = _imp("enigma", "eListboxPythonMultiContent", None)
_gFont = _imp("enigma", "gFont", None)
RT_HALIGN_LEFT = _imp("enigma", "RT_HALIGN_LEFT", 0)
RT_HALIGN_RIGHT = _imp("enigma", "RT_HALIGN_RIGHT", 2)
RT_VALIGN_CENTER = _imp("enigma", "RT_VALIGN_CENTER", 8)


def _cfg_classes():
    """(NoSave, ConfigText, ConfigPassword) z Components.config albo None."""
    cfgmod = settings._cfgmod()
    if cfgmod is None:
        return None
    try:
        return cfgmod.NoSave, cfgmod.ConfigText, cfgmod.ConfigPassword
    except AttributeError:
        return None


# ---------------------------------------------------------------------------
# Klawisze: kontekst PLMakerActions z keymap.xml wtyczki (UX_SPEC 2.2), a gdy pliku brak - konteksty Enigmy
# ---------------------------------------------------------------------------
LIST_ACTIONS = ("ok", "cancel", "red", "green", "yellow", "blue", "menu", "info", "up", "down", "left", "right",
                "pageUp", "pageDown", "text")
SETUP_ACTIONS = ("red", "green", "yellow", "blue", "info", "cancel")
_FALLBACK_CONTEXTS = ["OkCancelActions", "ColorActions", "MenuActions", "InfoActions", "DirectionActions"]
_FALLBACK_SETUP_CONTEXTS = ["OkCancelActions", "ColorActions", "InfoActions"]


def has_keymap() -> bool:
    """Kontekst PLMakerActions z keymap.xml wtyczki jest wczytany (OpenATV robi to przy skanowaniu wtyczek;
    gdy nie zdazyl - ensure_keymap() wczytuje plik). Bez kontekstu ekran nie reagowalby na zaden klawisz."""
    if not os.path.isfile(os.path.join(_HERE, "keymap.xml")):
        return False
    try:
        return bool(_lists().keymap_ready())
    except Exception as exc:  # noqa: BLE001
        _log.warning("Sprawdzenie keymap.xml: %s", _err_text(exc))
        return False


def _noop():
    return None


def _pass_on():
    """Akcja przekazana dalej (np. OK/MENU natywne dla ConfigListScreen): 0 = nieobsluzona."""
    return 0


def action_map(handlers: Dict[str, Callable], setup: bool = False, prio: int = -1):
    """ActionMap dla ekranu. Z keymap.xml: jedyny kontekst PLMakerActions, kazda akcja ma obsluge
    (brak "Unknown action"); na ekranach ustawien akcje spoza SETUP_ACTIONS przechodza do ConfigListScreen."""
    if has_keymap():
        acts = {}
        for name in LIST_ACTIONS:
            if name in handlers and (not setup or name in SETUP_ACTIONS):
                acts[name] = handlers[name]
            else:
                acts[name] = _pass_on if setup else _noop
        return ActionMap(["PLMakerActions"], uisafe.guard_actions(acts), prio)
    acts = dict(handlers)
    if "pageUp" in acts:
        acts.setdefault("chplus", acts["pageUp"])
    if "pageDown" in acts:
        acts.setdefault("chminus", acts["pageDown"])
    if setup:
        acts = dict((k, v) for k, v in acts.items() if k in SETUP_ACTIONS)
        return ActionMap(_FALLBACK_SETUP_CONTEXTS, uisafe.guard_actions(acts), prio)
    return ActionMap(_FALLBACK_CONTEXTS, uisafe.guard_actions(acts), prio)


def _list_move(widget, *names):
    for name in names:
        fn = getattr(widget, name, None)
        if callable(fn):
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                _log.debug("Lista %s: %s", name, exc)
            return


# ---------------------------------------------------------------------------
# Skiny (FHD; HD powstaje przez przeskalowanie 2/3)
# ---------------------------------------------------------------------------
_BTN_COLORS = skin_fhd.BTN_COLORS


def _buttons(width: int, y: int) -> str:
    """Kolorowe przyciski; pusty tekst = pasek ukryty (ConditionalShowHide)."""
    return skin_fhd.buttons_xml(width, y)


_POS_RE = re.compile(r'\bposition="(\d+),(\d+)"')


def _shift_y(body: str, dy: int) -> str:
    """Przesuniecie wszystkich pozycji w tresci ekranu o dy w dol (miejsce na naglowek z logo)."""
    return _POS_RE.sub(lambda m: 'position="%s,%d"' % (m.group(1), int(m.group(2)) + dy), body)


def _screen(name: str, title: str, width: int, height: int, body: str, logo: str = skin_fhd.LOGO_SMALL) -> str:
    """Okno bez ramki skina: u gory logo PLMaker (+ 'by Grabowski98') i tytul, pod spodem tresc (przesunieta
    o wysokosc naglowka; `height` to wysokosc tresci jak dawniej) i kolorowe przyciski."""
    dy = skin_fhd.header_line_y(logo) + 8 - 20          # tresc ekranow zaczynala sie od y=20
    total = height + dy
    header = skin_fhd.header_xml(width - 60, logo)
    return ('<screen name="%s" position="center,center" size="%d,%d" title="%s" flags="wfNoBorder" '
            'backgroundColor="%s">\n\t%s\n\t%s\n\t%s\n\t%s\n</screen>'
            % (name, width, total, title, skin_fhd.BG_COLOR, skin_fhd.background_xml(width, total), header,
               skin_fhd.opaque_widgets(_shift_y(body.strip(), dy)), _buttons(width, total - 70)))


_NUM_ATTRS = re.compile(r'\b(position|size|itemHeight|textOffset|scrollbarWidth|font|secondfont)="([^"]*)"')


def _scale_skin(xml: str, factor: float) -> str:
    """Przeskalowanie skina FHD do HD (pozycje, rozmiary, czcionki)."""

    def sc(v: str) -> str:
        v = v.strip()
        if v.isdigit():
            return str(int(round(int(v) * factor)))
        return v

    def repl(m):
        attr, val = m.group(1), m.group(2)
        if attr in ("font", "secondfont"):
            if ";" in val:
                face, size = val.split(";", 1)
                return '%s="%s;%s"' % (attr, face, sc(size))
            return m.group(0)
        if attr == "itemHeight" or attr == "scrollbarWidth":
            return '%s="%s"' % (attr, sc(val))
        parts = [sc(p) for p in val.split(",")]
        return '%s="%s"' % (attr, ",".join(parts))

    return _NUM_ATTRS.sub(repl, xml)


_MAIN_FHD = _screen("PLMakerMainMenu", PRODUCT, 1600, 940, """
	<widget name="menu" position="30,20" size="700,700" font="Regular;32" itemHeight="58" scrollbarMode="showOnDemand" />
	<eLabel position="750,20" size="2,700" backgroundColor="#00505050" />
	<widget name="status" position="780,20" size="790,700" font="Regular;28" valign="top" />
	<widget name="statusline" position="30,730" size="1000,40" font="Regular;25" valign="center" foregroundColor="#00c8c8c8" />
	<widget name="acc_ok" position="1040,730" size="530,40" font="Regular;27" halign="right" valign="center" foregroundColor="#0000d060" />
	<widget name="acc_bad" position="1040,730" size="530,40" font="Regular;27" halign="right" valign="center" foregroundColor="#00ff4040" transparent="1" />
	<eLabel position="30,775" size="1540,2" backgroundColor="#00505050" />
	<widget name="info" position="30,782" size="1540,80" font="Regular;26" valign="center" />
""", logo=skin_fhd.LOGO_BIG)

_SETTINGS_FHD = _screen("PLMakerSettings", PRODUCT + " – ustawienia", 1700, 950, """
	<widget name="config" position="30,20" size="1640,660" itemHeight="50" font="Regular;30" secondfont="Regular;30" scrollbarMode="showOnDemand" />
	<eLabel position="30,690" size="1640,2" backgroundColor="#00505050" />
	<widget source="description" render="Label" position="30,700" size="1640,110" font="Regular;26" valign="top" />
	<widget name="status" position="30,815" size="1640,50" font="Regular;26" valign="center" foregroundColor="#00e0c040" />
""")

# S11 (przyklad nazw, 180 px) i S14 (staly napis ostrzegawczy) - Label nad lista
_SETTINGS_TOP_FHD = _screen("PLMakerSettingsTop", PRODUCT + " – ustawienia", 1700, 950, """
	<widget name="top" position="30,15" size="1640,180" font="Regular;27" valign="top" foregroundColor="#00ffb000" />
	<widget name="config" position="30,205" size="1640,475" itemHeight="50" font="Regular;30" secondfont="Regular;30" scrollbarMode="showOnDemand" />
	<eLabel position="30,690" size="1640,2" backgroundColor="#00505050" />
	<widget source="description" render="Label" position="30,700" size="1640,110" font="Regular;26" valign="top" />
	<widget name="status" position="30,815" size="1640,50" font="Regular;26" valign="center" foregroundColor="#00e0c040" />
""")
# S14 i SX: napis ostrzegawczy ma jedna linijke - niski pasek zamiast 180 px (pusta przerwa nad lista)
_SETTINGS_BANNER_FHD = _screen("PLMakerSettingsBanner", PRODUCT + " – ustawienia", 1700, 950, """
	<widget name="top" position="30,15" size="1640,60" font="Regular;27" valign="center" foregroundColor="#00ffb000" />
	<widget name="config" position="30,80" size="1640,600" itemHeight="50" font="Regular;30" secondfont="Regular;30" scrollbarMode="showOnDemand" />
	<eLabel position="30,690" size="1640,2" backgroundColor="#00505050" />
	<widget source="description" render="Label" position="30,700" size="1640,110" font="Regular;26" valign="top" />
	<widget name="status" position="30,815" size="1640,50" font="Regular;26" valign="center" foregroundColor="#00e0c040" />
""")
# S11 i kreator (kroki 1 i 5): ten sam uklad, ale zwykly kolor tekstu - kolor ostrzegawczy tylko w S14
_SETTINGS_TOP_PLAIN_FHD = _SETTINGS_TOP_FHD.replace('"PLMakerSettingsTop"', '"PLMakerSettingsTopPlain"').replace(
    ' foregroundColor="#00ffb000"', '')

# Lista grup ("Więcej opcji"): jeden wiersz MultiContent = etykieta + wartosc + "›" w tej samej wysokosci
# (wlasciciel 30.11: wartosci w ConfigList rysowaly sie wiersz nizej i rozjezdzaly z etykietami)
GROUP_W, GROUP_ROW_H = 1640, 60
_GROUPS_FHD = _screen("PLMakerGroups", PRODUCT + " – ustawienia", 1700, 950, """
	<widget name="list" position="30,20" size="%d,660" itemHeight="%d" scrollbarMode="showOnDemand" transparent="1" />
	<eLabel position="30,690" size="1640,2" backgroundColor="#00505050" />
	<widget name="description" position="30,700" size="1640,110" font="Regular;26" valign="top" transparent="1" />
	<widget name="status" position="30,815" size="1640,50" font="Regular;26" valign="center" foregroundColor="#00e0c040" transparent="1" />
""" % (GROUP_W, GROUP_ROW_H))

_PROGRESS_FHD = _screen("PLMakerProgress", PRODUCT + " – aktualizacja", 1400, 460, """
	<widget name="stage" position="30,20" size="1340,60" font="Regular;36" valign="center" />
	<widget name="progress" position="30,95" size="1340,26" borderWidth="2" borderColor="#00909090" />
	<widget name="counter" position="30,130" size="1340,45" font="Regular;28" halign="right" valign="center" />
	<widget name="text" position="30,180" size="1340,200" font="Regular;28" valign="top" />
""")

_PREVIEW_FHD = _screen("PLMakerPreview", PRODUCT + " – podgląd zmian", 1600, 950, """
	<widget name="text" position="30,20" size="1540,780" font="Regular;28" />
	<widget name="hint" position="30,810" size="1540,50" font="Regular;26" valign="center" foregroundColor="#00c8c8c8" />
""")

_PICKER_FHD = _screen("PLMakerCategoryPicker", PRODUCT + " – lista", 1300, 950, """
	<widget name="list" position="30,20" size="1240,740" itemHeight="45" scrollbarMode="showOnDemand" />
	<widget name="info" position="30,770" size="1240,100" font="Regular;26" valign="top" />
""")

_BACKUPS_FHD = _screen("PLMakerBackups", PRODUCT + " – kopie zapasowe", 1300, 900, """
	<widget name="list" position="30,20" size="1240,640" font="Regular;30" itemHeight="54" scrollbarMode="showOnDemand" />
	<widget name="info" position="30,670" size="1240,150" font="Regular;26" valign="top" />
""")

_ABOUT_FHD = _screen("PLMakerAbout", PRODUCT + " – informacje i log", 1700, 950, """
	<widget name="text" position="30,20" size="1640,840" font="Regular;25" />
""")

_HD = 2.0 / 3.0


_UHD_SKINS = {}  # (id skina FHD, skala) -> XML przeskalowany dla skorki UHD


def _skin_for(fhd: str, hd: str) -> str:
    """Skin dla biezacej skorki: HD (<1920), FHD bez zmian, UHD (3840) = FHD przeskalowany x2."""
    f = skin_fhd.factor()
    if f < 1.0:
        return hd
    if f == 1.0:
        return fhd
    key = (id(fhd), round(f, 3))
    if key not in _UHD_SKINS:
        _UHD_SKINS[key] = _scale_skin(fhd, f)
    return _UHD_SKINS[key]


def _pick_skin(cls) -> str:
    return _skin_for(cls.SKIN_FHD, cls.SKIN_HD)


# ---------------------------------------------------------------------------
# Teksty: liczebniki, etapy, statystyki, podsumowania
# ---------------------------------------------------------------------------
def plural(n: int, one: str, few: str, many: str) -> str:
    """Polska odmiana: 1 kanał, 2-4 kanały, 5+ kanałów (12-14 kanałów)."""
    n = abs(int(n))
    if n == 1:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def count_word(n: int, one: str, few: str, many: str) -> str:
    return "%d %s" % (int(n), plural(n, one, few, many))


def channels_word(n: int) -> str:
    return count_word(n, "kanał", "kanały", "kanałów")


def bouquets_word(n: int) -> str:
    return count_word(n, "bukiet", "bukiety", "bukietów")


PROGRESS_START_TEXT = "Uruchamianie – proszę czekać..."

STAGE_NAMES = {
    "detect": "Rozpoznawanie źródła",
    "account": "Sprawdzanie konta",
    "live": "Pobieranie kanałów",
    "clean": "Porządkowanie kanałów",
    "vod": "Pobieranie filmów (VOD)",
    "series": "Pobieranie seriali",
    "refs": "Przydzielanie identyfikatorów",
    "epg_index": "Pobieranie programu TV (EPG)",
    "stage": "Przygotowanie bukietów",
    "commit": "Zapis bukietów",
    "epg": "Konfiguracja programu TV (EPG)",
    "picons": "Pobieranie logo kanałów (picony)",
    "reload": "Przeładowanie listy kanałów",
    "done": "Gotowe",
}

STAT_LABELS = [
    ("live_in", "Kanały u dostawcy"),
    ("live_kept", "Kanały w bukietach"),
    ("dup_removed", "Usunięte powtórzenia"),
    ("non_pl_skipped", "Pominięte kanały z innych krajów"),
    ("adult_skipped", "Pominięte dla dorosłych"),
    ("ppv_skipped", "Pominięte PPV"),
    ("no_event_skipped", "Pominięte \"NO EVENT\""),
    ("markers_skipped", "Pominięte wiersze-nagłówki dostawcy"),
    ("vod_kept", "Filmy (VOD)"),
    ("series_ok", "Seriale pobrane"),
    ("series_failed", "Seriale z błędem"),
    ("episodes_kept", "Odcinki"),
    ("epg_mapped", "Kanały z programem TV"),
    ("picons_new", "Nowe logo kanałów"),
]


def _fmt_ts(ts) -> str:
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    return time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))


def _fmt_short(ts) -> str:
    """'30.11 04:31'."""
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    return time.strftime("%d.%m %H:%M", time.localtime(ts))


def _fmt_date(ts) -> str:
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    return time.strftime("%d.%m.%Y", time.localtime(ts))


PREVIEW_HEAD = "Podgląd - nic nie zostało zapisane. Zielony = zastosuj."

# 1.1.2 (UX_SPEC §13a): powody, dla ktorych kanal dostawcy nie trafil do bukietow. Etykiety z cleanera
# (EXCLUDED_REASON_LABELS) maja pierwszenstwo; tu zapas, gdyby cleaner ich nie mial.
EXCLUDED_FALLBACK_LABELS = {
    "dup_other": "ten sam kanał jest już w innym bukiecie",
    "dup_elsewhere": "ten sam kanał jest już w innym bukiecie",
    "duplicate": "ten sam kanał jest już w innym bukiecie",
    "dup_here": "gorsza wersja tego samego kanału (RAW/HD/UHD)",
    "variant": "gorsza wersja tego samego kanału (RAW/HD/UHD)",
    "worse_variant": "gorsza wersja tego samego kanału (RAW/HD/UHD)",
    "unselected": "kategorie odznaczone",
    "category_off": "kategorie odznaczone",
    "city": "TVP3 miast spoza wyboru",
    "regional": "TVP3 miast spoza wyboru",
    "adult": "18+",
    "no_event": "NO EVENT (brak wydarzenia)",
    "markers": "nagłówki dostawcy",
    "non_pl": "kanały z innych krajów",
    "hidden": "ukryte ręcznie",
    "ppv": "PPV",
}
EXCLUDED_HEAD = "Dlaczego mniej kanałów niż u dostawcy:"


def _stat(stats, key):
    if isinstance(stats, dict):
        return stats.get(key)
    return getattr(stats, key, None)


def channels_counter(stats) -> str:
    """'Kanały w wybranych kategoriach: 732 z 1003 u dostawcy' (UX_SPEC §14.9).

    X = live_selected (gdy cleaner/worker go podaje), inaczej live_in; Y = live_total (wszystkie kanaly
    u dostawcy). Bez Y pokazujemy samo X - nie zgadujemy mianownika."""
    def num(*keys):
        for k in keys:
            v = _stat(stats, k)
            if isinstance(v, int) and not isinstance(v, bool) and v > 0:
                return v
        return None
    x = num("live_selected", "live_in")
    y = num("live_total", "live_provider_total")
    if x is None and y is None:
        return ""
    if y is None:
        return "Kanały w wybranych kategoriach: %d" % x
    return "Kanały w wybranych kategoriach: %d z %d u dostawcy" % (x if x is not None else y, y)


def excluded_reasons_of(result) -> dict:
    """{powod: liczba} z wyniku: atrybut wyniku albo klucz/atrybut statystyk (oba warianty)."""
    for src in (result, getattr(result, "stats", None)):
        if src is None:
            continue
        val = src.get("excluded_reasons") if isinstance(src, dict) else getattr(src, "excluded_reasons", None)
        if isinstance(val, dict) and val:
            return val
    return {}


def excluded_lines(result) -> List[str]:
    """Rozbicie odrzuconych kanalow z etykietami (tylko niezerowe), np. '  – 18+: 12'."""
    reasons = excluded_reasons_of(result)
    labels = dict(EXCLUDED_FALLBACK_LABELS)
    try:
        from . import cleaner
        extra = getattr(cleaner, "EXCLUDED_REASON_LABELS", None)
        if isinstance(extra, dict):
            labels.update(extra)
    except Exception:  # noqa: BLE001 - etykiety sa dodatkiem
        pass
    rows = []
    for key, n in reasons.items():
        try:
            n = int(n)
        except (TypeError, ValueError):
            continue
        if n > 0:
            rows.append((str(labels.get(key, key)), n))
    if not rows:
        return []
    rows.sort(key=lambda r: -r[1])
    return [EXCLUDED_HEAD] + ["  – %s: %d" % (label, n) for label, n in rows]


def format_result(result, max_warnings: int = 8, preview: bool = False) -> str:
    """Podsumowanie BuildResult po polsku (zamaskowane). preview=True: wynik podgladu (nic nie zapisano)."""
    if result is None:
        return "Brak wyniku."
    lines = []
    if not getattr(result, "ok", False):
        lines.append("Aktualizacja nie powiodła się.")
        if getattr(result, "error", ""):
            lines.append(result.error)
    elif preview:
        lines.append(PREVIEW_HEAD)
    elif getattr(result, "changed", True):
        lines.append("Aktualizacja zakończona.")
    else:
        lines.append("Aktualizacja zakończona - bez zmian w bukietach.")
    stats = getattr(result, "stats", None) or {}
    stat_lines = []
    for key, label in STAT_LABELS:
        if key == "live_in":
            counter = channels_counter(stats)
            if counter:
                stat_lines.append(counter)
            continue
        if stats.get(key):
            stat_lines.append("%s: %s" % (label, stats[key]))
    if stat_lines:
        lines.append("")
        lines.extend(stat_lines)
    if preview:
        excluded = excluded_lines(result)
        if excluded:
            lines.append("")
            lines.extend(excluded)
    plans = getattr(result, "plans", None) or []
    if plans:
        lines.append("Bukiety: %d" % len(plans))
    warnings = getattr(result, "warnings", None) or []
    if warnings:
        lines.append("")
        lines.append("Uwagi (%d):" % len(warnings))
        for w in warnings[:max_warnings]:
            lines.append("- " + str(w))
        if len(warnings) > max_warnings:
            lines.append("- ... i %d kolejnych (szczegóły w %s)" % (len(warnings) - max_warnings, compat.LOG_FILE))
    if getattr(result, "backup_dir", "") and not preview:
        lines.append("")
        lines.append("Kopia zapasowa: %s" % result.backup_dir)
    return log.mask("\n".join(lines))


def format_result_short(result) -> str:
    if result is None:
        return "%s: brak wyniku aktualizacji." % PRODUCT
    if not getattr(result, "ok", False):
        return log.mask("%s: aktualizacja nie powiodła się. %s" % (PRODUCT, getattr(result, "error", "") or ""))
    stats = getattr(result, "stats", None) or {}
    parts = ["%s: aktualizacja zakończona" % PRODUCT]
    if not getattr(result, "changed", True):
        parts = ["%s: bez zmian" % PRODUCT]
    if stats.get("live_kept"):
        parts.append("kanały: %s" % stats["live_kept"])
    if stats.get("vod_kept"):
        parts.append("filmy: %s" % stats["vod_kept"])
    if stats.get("episodes_kept"):
        parts.append("odcinki: %s" % stats["episodes_kept"])
    warnings = getattr(result, "warnings", None) or []
    if warnings:
        parts.append("uwagi: %d" % len(warnings))
    return log.mask(", ".join(parts) + ".")


def _pairs(value) -> List[Tuple[str, str]]:
    out = []
    for item in value or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            out.append((str(item[0]), str(item[1])))
        elif isinstance(item, dict):
            out.append((str(item.get("old") or item.get("from") or ""), str(item.get("new") or item.get("to") or "")))
    return out


def _skipped_lines(value) -> List[str]:
    reasons = {"dup": "wszystkie kanały są już w innych bukietach", "duplicates": "wszystkie kanały są już w innych "
               "bukietach", "missing": "brak u dostawcy", "empty": "pusta kategoria"}
    out = []
    if isinstance(value, dict):
        value = list(value.items())
    for item in value or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            out.append("%s – pominięty, %s" % (item[0], reasons.get(str(item[1]), str(item[1]))))
        elif isinstance(item, dict):
            out.append("%s – pominięty, %s" % (item.get("title") or item.get("name") or "?",
                                               reasons.get(str(item.get("reason")), str(item.get("reason") or ""))))
        elif item:
            out.append(str(item))
    return out


def format_preview(diff, max_names: int = 15) -> str:
    """PreviewDiff jako czytelny tekst (bez URL-i): sekcje S18."""
    if diff is None:
        return "Brak danych podglądu."
    lines = []
    added = list(getattr(diff, "added_bouquets", []) or [])
    removed = list(getattr(diff, "removed_bouquets", []) or [])
    changed = dict(getattr(diff, "changed", {}) or {})
    unchanged = list(getattr(diff, "unchanged", []) or [])
    if not (added or removed or changed):
        lines.append("Brak zmian w bukietach - lista jest aktualna.")
        lines.append("")
    if added:
        lines.append("Nowe bukiety (%d):" % len(added))
        lines.extend("  + %s" % t for t in added)
        lines.append("")
    if removed:
        lines.append("Usunięte bukiety (%d):" % len(removed))
        lines.extend("  - %s" % t for t in removed)
        lines.append("")
    if changed:
        lines.append("Zmienione (dodane/usunięte kanały):")
    for title in sorted(changed):
        ch = changed[title] or {}
        plus = list(ch.get("added", []) or [])
        minus = list(ch.get("removed", []) or [])
        lines.append("%s: +%d / -%d" % (title, len(plus), len(minus)))
        for name in plus[:max_names]:
            lines.append("  + %s" % name)
        if len(plus) > max_names:
            lines.append("  + ... i %d kolejnych" % (len(plus) - max_names))
        for name in minus[:max_names]:
            lines.append("  - %s" % name)
        if len(minus) > max_names:
            lines.append("  - ... i %d kolejnych" % (len(minus) - max_names))
        lines.append("")
    if unchanged:
        lines.append("Bez zmian: %s" % bouquets_word(len(unchanged)))
        lines.append("")
    skipped = _skipped_lines(getattr(diff, "skipped", None))
    if skipped:
        lines.append("Pominięte (%d):" % len(skipped))
        lines.extend("  %s" % s for s in skipped)
        lines.append("")
    new_cats = [str(x) for x in (getattr(diff, "new_categories", None) or [])]
    if new_cats:
        lines.append("Nowe kategorie u dostawcy (odznaczone):")
        lines.extend("  %s" % s for s in new_cats)
        lines.append("")
    for old, new in _pairs(getattr(diff, "renamed", None) or getattr(diff, "renamed_categories", None)):
        lines.append("Kategoria zmieniła nazwę: %s → %s (wybór przeniesiony)" % (old, new))
    notes = [str(x) for x in (getattr(diff, "notes", None) or [])]
    if notes:
        lines.append("")
        lines.append("Uwagi:")
        lines.extend("  - %s" % n for n in notes)
    return log.mask("\n".join(lines).rstrip())


_KIND_NAMES = {"live": "TV", "vod": "filmy", "series": "seriale"}


def format_preview_details(details) -> str:
    """Wynik worker.preview_details jako tekst: bukiety z liczba kanalow i pierwszymi nazwami,
    pelna lista "Inne" i kanaly bez programu TV."""
    if not details:
        return ""
    lines = []
    bouquets = list(details.get("bouquets") or [])
    if bouquets:
        lines.append("Zawartość bukietów (%d):" % len(bouquets))
        for title, kind, count, names in bouquets:
            lines.append("%s [%s] - %d pozycji" % (title, _KIND_NAMES.get(kind, kind), count))
            if names:
                more = ", ..." if count > len(names) else ""
                lines.append("    " + ", ".join(names) + more)
        lines.append("")
    other = list(details.get("other") or [])
    if other:
        lines.append("Kanały w bukiecie \"%s\" (%d):" % (details.get("other_title") or "Inne", len(other)))
        lines.extend("  - %s" % n for n in other)
        lines.append("")
    if details.get("epg_checked"):
        count = int(details.get("no_epg_count") or 0)
        if count:
            names = list(details.get("no_epg") or [])
            lines.append("Kanały bez EPG: %d" % count)
            lines.extend("  - %s" % n for n in names)
            if count > len(names):
                lines.append("  - ... i %d kolejnych" % (count - len(names)))
        else:
            lines.append("Wszystkie kanały TV mają przypisane EPG.")
        expected = int(details.get("no_epg_expected") or 0)
        if expected:
            lines.append("Bez programu z założenia (24/7, VOD, wydarzenia): %d" % expected)
    return log.mask("\n".join(lines).rstrip())


def preview_summary(result) -> str:
    """'Po zapisaniu: 18 bukietów, 352 kanały, program TV dla około 301.' (naglowek S18)."""
    if result is None or not getattr(result, "ok", False):
        return ""
    plans = list(getattr(result, "plans", None) or [])
    stats = getattr(result, "stats", None) or {}
    channels = stats.get("live_kept")
    if channels is None:
        channels = sum(len(getattr(p, "entries", []) or []) for p in plans if getattr(p, "kind", "") == "live")
    text = "Po zapisaniu: %s, %s" % (bouquets_word(len(plans)), channels_word(int(channels or 0)))
    if stats.get("epg_mapped"):
        text += ", program TV dla około %d" % int(stats["epg_mapped"])
    return text + "."


def preview_text(result, header: str = "") -> str:
    """Pelna tresc ekranu podgladu: naglowek + statystyki, zmiany w bukietach, szczegoly."""
    head = format_result(result, preview=True)
    summary = header or preview_summary(result)
    if summary:
        first, _sep, rest = head.partition("\n")
        head = first + "\n" + summary + (("\n" + rest) if rest else "")
    parts = [head, format_preview(getattr(result, "preview", None))]
    try:
        from .worker import preview_details
        parts.append(format_preview_details(preview_details(result)))
    except Exception as exc:  # noqa: BLE001 - szczegoly sa dodatkiem, podglad ma sie otworzyc zawsze
        _log.warning("Szczegoly podgladu: %s", _err_text(exc))
    return "\n\n".join(p for p in parts if p)


def _first(state: dict, keys, default=None):
    for k in keys:
        if k in state and state[k] not in (None, ""):
            return state[k]
    return default


_ACCOUNT_STATUS_PL = {"active": "aktywne", "aktywne": "aktywne", "expired": "wygasło", "wygasło": "wygasło",
                      "banned": "zablokowane", "disabled": "zablokowane", "blocked": "zablokowane",
                      "zablokowane": "zablokowane", "trial": "próbne", "próbne": "próbne"}


def account_status_pl(acc, now: Optional[float] = None) -> str:
    """Status konta Xtream po polsku: aktywne / wygasło / zablokowane / próbne (inne - jak podal panel)."""
    if not isinstance(acc, dict):
        return "nieznany"
    raw = str(acc.get("status") or "").strip()
    text = _ACCOUNT_STATUS_PL.get(raw.lower()) if raw else ("aktywne" if acc.get("auth") else "nieznany")
    if text is None:
        text = raw
    try:
        exp = int(acc.get("exp_date") or 0)
    except (TypeError, ValueError):
        exp = 0
    if text == "aktywne" and exp > 0 and exp < (time.time() if now is None else now):
        text = "wygasło"
    if text == "aktywne" and acc.get("is_trial"):
        text = "próbne"
    return text


def expiry_in_words(exp_date, now: Optional[float] = None) -> str:
    """'za 24 dni' / 'jutro' / 'dziś' / 'wygasło'."""
    try:
        exp = int(exp_date)
    except (TypeError, ValueError):
        return ""
    now = time.time() if now is None else now
    if exp < now:
        return "wygasło"
    a = time.localtime(now)
    b = time.localtime(exp)
    days = (datetime.date(b.tm_year, b.tm_mon, b.tm_mday) - datetime.date(a.tm_year, a.tm_mon, a.tm_mday)).days
    if days <= 0:
        return "dziś"
    if days == 1:
        return "jutro"
    return "za %d dni" % days


def account_footer(state, now: Optional[float] = None):
    """(zielony, czerwony) napis o koncie na dole menu glownego - zawsze wypelniony najwyzej jeden."""
    acc = state.get("account") if isinstance(state, dict) else None
    if not isinstance(acc, dict) or not acc:
        return "", ""
    text = account_status_pl(acc, now)
    if text == "nieznany":
        return "", ""
    date = _fmt_date(acc.get("exp_date"))
    if text in ("aktywne", "próbne"):
        label = "Konto aktywne" if text == "aktywne" else "Konto próbne"
        return label + (" do %s" % date if date else ""), ""
    if text == "wygasło":
        return "", "Konto wygasło" + (" %s" % date if date else "")
    return "", log.mask("Konto: %s" % text)


def remember_account(info) -> None:
    """Po 'Status konta' zapisuje swiezy stan konta (np. po przedluzeniu), zeby dol menu byl aktualny."""
    if not (isinstance(info, dict) and info.get("http_ok") and "exp_date" in info):
        return
    try:
        state = settings.load_state()
        state["account"] = dict((k, info.get(k)) for k in
                                ("auth", "status", "exp_date", "max_connections", "active_cons", "is_trial"))
        settings.save_state(state)
    except Exception as exc:  # noqa: BLE001
        _log.debug("Zapis stanu konta: %s", _err_text(exc))


ACCOUNT_DEAD_TEXT = ("%s.\n\nDostawca nie udostępni listy, więc nic nie pobieram. Obecne bukiety zostają. "
                     "Po przedłużeniu konta spróbuj ponownie.")


def guard_account(owner, action, allow: bool = False):
    """Gdy zapamietany stan konta jest zly, pytamy panel na swiezo; nadal zly -> nie pobieramy.
    Aktywne konto i brak sieci/odpowiedzi: dzialamy jak dotad. allow: mozna wejsc mimo to (Player: pobrane)."""
    try:
        bad = account_footer(settings.load_state())[1]
        from . import player
        source = player.load_source() if bad else None
    except Exception:  # noqa: BLE001
        bad, source = "", None
    if not bad or source is None:
        action()
        return
    owner = as_owner(owner)
    client = player.PlayerClient(source, options=settings.get_options())

    def done(info):
        remember_account(info)
        still = account_footer({"account": info})[1] if (info or {}).get("http_ok") and "exp_date" in info else ""
        if not still:
            action()
        elif allow:
            # tytul niesie tresc: ChoiceBox OpenATV nie pokazuje parametru text
            owner._choose(still, [("Wróć", "back"), ("Otwórz mimo to (pobrane filmy)", "go")],
                          lambda value: action() if value == "go" else None)
        else:
            owner._message(ACCOUNT_DEAD_TEXT % still, "error")

    try:
        owner["info"].setText(ACCOUNT_CHECKING)
    except Exception:  # noqa: BLE001
        pass
    compat.run_in_thread(client.account_status, on_done=done, on_error=lambda exc: action())


def format_status(state: dict, next_run: int, running: bool) -> str:
    """Tekst panelu statusu w menu glownym (odporny na brakujace pola state.json)."""
    # 2.0 (zrzuty z dekodera): trzy krotkie sekcje z naglowkami zamiast jednego bloku; liczby w zdaniach
    # ("370 kanałów") zamiast "Zawartość: kanały: 370, filmy: …", ktore lamalo sie w pol slowa.
    state = state if isinstance(state, dict) else {}
    lines = []
    if running:
        lines.append("Trwa aktualizacja w tle…")
        lines.append("")
    stats = _first(state, ("stats", "last_stats"), {}) or {}
    stats = stats if isinstance(stats, dict) else {}
    lines.append(STATUS_HEAD_CHANNELS)
    ts = _first(state, ("last_run", "last_update", "last_success", "finished", "time", "ts"))
    when = _fmt_ts(ts)
    if when:
        ok = _first(state, ("last_ok", "ok"), True)
        mode = _first(state, ("last_mode", "mode"), "")
        mode_txt = {"auto": " (automatyczna)", "manual": " (ręczna)"}.get(str(mode), "")
        lines.append("Ostatnia aktualizacja: %s%s – %s" % (when, mode_txt, "OK" if ok else "BŁĄD"))
        err = _first(state, ("last_error", "error"), "")
        if err and not ok:
            lines.append("Błąd: %s" % err)
    else:
        lines.append("Ostatnia aktualizacja: jeszcze nie było")
    parts = []
    bouquets = _first(state, ("bouquets", "files"), None)
    if stats.get("live_kept"):
        parts.append(channels_word(_int_or0(stats["live_kept"])))
    if isinstance(bouquets, (list, tuple)) and bouquets:
        parts.append("w " + count_word(len(bouquets), "bukiecie", "bukietach", "bukietach"))
    if parts:
        lines.append(" ".join(parts))
    if stats.get("epg_mapped"):
        lines.append("Z programem TV: %s" % channels_word(_int_or0(stats["epg_mapped"])))
    if next_run and next_run > 0:
        lines.append("Następna automatyczna: %s" % _fmt_ts(next_run))
    else:
        lines.append("Automatyczna aktualizacja: wyłączona")
    media = state.get("media_update")
    media_parts = []
    if stats.get("vod_kept"):
        media_parts.append(count_word(_int_or0(stats["vod_kept"]), "film", "filmy", "filmów"))
    if stats.get("episodes_kept"):
        media_parts.append(count_word(_int_or0(stats["episodes_kept"]), "odcinek", "odcinki", "odcinków"))
    media_when = _fmt_ts(media.get("last_run")) if isinstance(media, dict) else ""
    if media_parts or media_when:
        lines.append("")
        lines.append(STATUS_HEAD_MEDIA)
        if media_parts:
            lines.append(", ".join(media_parts))
        if media_when:
            lines.append("Odświeżone: %s – %s" % (media_when, "OK" if media.get("ok", True) else "BŁĄD"))
    lines.append("")
    lines.append(STATUS_HEAD_ACCOUNT)
    acc = state.get("account")
    if isinstance(acc, dict) and acc:
        lines.append("Konto: %s" % account_status_pl(acc))
        exp = _fmt_date(acc.get("exp_date"))
        if exp:
            lines.append("Wygasa: %s (%s)" % (exp, expiry_in_words(acc.get("exp_date"))))
        elif acc.get("exp_date") in (None, 0, "0", ""):
            lines.append("Wygasa: bez terminu / brak danych")
        if acc.get("max_connections") is not None:
            lines.append("Połączenia naraz: %s z %s" % (
                acc.get("active_cons") if acc.get("active_cons") is not None else "?", acc.get("max_connections")))
    else:
        lines.append("Brak danych – pojawią się po aktualizacji (tylko panel Xtream).")
    return log.mask("\n".join(lines))


STATUS_HEAD_CHANNELS = "KANAŁY"
STATUS_HEAD_MEDIA = "FILMY I SERIALE"
STATUS_HEAD_ACCOUNT = "KONTO"
MAIN_KEYS_HINT = "OK – otwórz   ·   MENU – więcej opcji   ·   INFO – o wtyczce"


def _int_or0(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def coverage_of(state: dict) -> Optional[dict]:
    cov = state.get("epg_coverage") if isinstance(state, dict) else None
    if not isinstance(cov, dict):
        return None
    try:
        total = int(cov.get("total") or 0)
        matched = int(cov.get("matched") or 0)
    except (TypeError, ValueError):
        return None
    if total <= 0:
        return None
    # kanaly bez programu z zalozenia (24/7, VOD, wydarzenia) nie obnizaja procentu
    expected = max(0, min(_int_or0(cov.get("expected")), total - matched))
    checked = total - expected
    pct = int(round(matched * 100.0 / checked)) if checked > 0 else 100
    extra = ", %d bez programu z założenia" % expected if expected else ""
    return {"matched": matched, "total": total, "pct": pct, "checked": checked, "expected": expected,
            "extra": extra, "missing": [str(x) for x in (cov.get("missing") or [])][:200],
            "expected_names": [str(x) for x in (cov.get("expected_names") or [])][:200],
            "by_source": cov.get("by_source") if isinstance(cov.get("by_source"), dict) else {}}


def status_line(state: dict, next_run: int) -> str:
    """Wiersz stanu S1: 'Ostatnia aktualizacja: 30.11 04:31 · 18 bukietów · 352 kanały · program TV: 86% ·
    następna: 01.12 04:30 · konto do 12.05.2027'."""
    state = state if isinstance(state, dict) else {}
    parts = []
    when = _fmt_short(_first(state, ("last_run", "last_update", "last_success", "finished", "time", "ts")))
    parts.append("Ostatnia aktualizacja: %s" % (when or "jeszcze nie było"))
    bouquets = _first(state, ("bouquets", "files"), None)
    if isinstance(bouquets, (list, tuple)) and bouquets:
        parts.append(bouquets_word(len(bouquets)))
    stats = _first(state, ("stats", "last_stats"), {}) or {}
    if isinstance(stats, dict) and stats.get("live_kept"):
        parts.append(channels_word(int(stats["live_kept"])))
    cov = coverage_of(state)
    if cov:
        parts.append("program TV: %d%%" % cov["pct"])
    if next_run and next_run > 0:
        parts.append("następna: %s" % _fmt_short(next_run))
    acc = state.get("account")
    if isinstance(acc, dict) and acc.get("exp_date") not in (None, "", 0, "0"):
        exp = _fmt_date(acc.get("exp_date"))
        if exp:
            parts.append("konto do %s" % exp)
    return log.mask(" · ".join(parts))


def _err_text(exc) -> str:
    if isinstance(exc, BaseException):
        msg = str(exc) or exc.__class__.__name__
    else:
        msg = str(exc)
    return log.mask(msg)


# ---------------------------------------------------------------------------
# Link: wyswietlanie z maskowaniem, wczytywanie z pliku, test polaczenia
# ---------------------------------------------------------------------------
_SECRET_PARAMS = ("username", "password", "user", "pass", "token", "key", "auth")


def mask_link_display(link: str) -> str:
    """'http://host:port/get.php?username=***&password=***…' - login i haslo nigdy nie sa widoczne."""
    link = (link or "").strip()
    if not link:
        return ""
    try:
        from urllib.parse import urlsplit
        parts = urlsplit(link)
    except Exception:
        return log.mask_link(link)
    if not parts.scheme or not parts.netloc:
        return log.mask(link)
    netloc = parts.netloc.rsplit("@", 1)[-1]
    query = parts.query or ""
    params = [p for p in query.split("&") if p]
    if params and any(p.split("=", 1)[0].lower() in _SECRET_PARAMS for p in params):
        shown = []
        for p in params:
            name = p.split("=", 1)[0]
            if name.lower() in _SECRET_PARAMS:
                shown.append("%s=***" % name)
        more = "…" if len(shown) < len(params) else ""
        return log.mask("%s://%s%s?%s%s" % (parts.scheme, netloc, parts.path, "&".join(shown), more))
    return log.mask_link(link)


def link_host(link: str) -> str:
    """'host:port' z linku (bez loginu i hasla) albo ''."""
    try:
        from urllib.parse import urlsplit
        netloc = urlsplit((link or "").strip()).netloc
    except Exception:
        return ""
    return netloc.rsplit("@", 1)[-1]


def link_needs_login(link: str) -> bool:
    """Sam adres panelu (http://host:port[/]) - login i haslo trzeba podac osobno."""
    link = (link or "").strip()
    if not link:
        return False
    try:
        from urllib.parse import urlsplit
        parts = urlsplit(link)
    except Exception:
        return False
    if not parts.scheme or not parts.netloc:
        return False
    if "@" in parts.netloc:
        return False
    query = (parts.query or "").lower()
    if "username=" in query:
        return False
    path = (parts.path or "").strip("/")
    return path == "" or path.lower() in ("player_api.php", "c", "panel")


def link_sources() -> List[Tuple[str, str]]:
    """Miejsca, z ktorych mozna wczytac link: [(etykieta, sciezka)] - pliki plmaker_link.txt, BMX, XStreamity."""
    out = [("Plik /etc/enigma2/plmaker/playlists.txt", "/etc/enigma2/plmaker/playlists.txt")]
    for base in ("/tmp", "/media/usb", "/media/hdd"):
        out.append(("Plik %s/%s" % (base, LINK_FILE_NAME), "%s/%s" % (base, LINK_FILE_NAME)))
    out.append(("BouquetMakerXtream", "/etc/enigma2/bouquetmakerxtream/playlists.txt"))
    out.append(("XStreamity", "/etc/enigma2/xstreamity/playlists.txt"))
    return out


def read_links(path: str, limit: int = 50) -> List[str]:
    """Linki http(s) z pliku (pierwsze slowo kazdej linii; komentarze '#' pomijane). Plik z plmaker_link.txt:
    tylko pierwsza linia z linkiem."""
    p = compat.path(path)
    try:
        if not os.path.isfile(p) or os.path.getsize(p) > 1024 * 1024:
            return []
        text = compat.read_text(p, "")
    except OSError:
        return []
    links = []
    for line in (text or "").splitlines():
        line = line.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        first = line.split()[0]
        if first.lower().startswith(("http://", "https://")) and first not in links:
            links.append(first)
            if path.endswith(LINK_FILE_NAME) or len(links) >= limit:
                break
    for item in links:
        for m in re.finditer(r"(?:username|password)=([^&\s]+)", item):
            if len(m.group(1)) >= 2:
                log.register_secret(m.group(1))
    return links


def find_links() -> List[Tuple[str, str, List[str]]]:
    """W watku: [(etykieta, sciezka, [linki])] dla istniejacych zrodel (czytanie /media moze wybudzic dysk)."""
    out = []
    for label, path in link_sources():
        if path.startswith("/media/") and not compat.media_mounted(os.path.dirname(path)):
            continue
        links = read_links(path)
        if links:
            out.append((label, path, links))
    return out


TEST_TEXTS = {
    "auth": "Dostawca odrzucił login lub hasło. Sprawdź link.",
    "expired": "Konto u dostawcy wygasło (%s).",
    "network": "Nie można połączyć się z serwerem dostawcy. Sprawdź internet albo spróbuj później.",
    "link": "To nie wygląda na link do listy IPTV. Powinien zaczynać się od http:// lub https://.",
}


def connection_test(src: SourceConfig, options, cancel=None) -> dict:
    """W watku: test polaczenia (S5, kreator krok 2). Zwraca {"ok", "text", "account", "counts"};
    tekst wg UX_SPEC S5, bez sekretow. cancel: threading.Event - EXIT/zamkniecie ekranu przerywa pobieranie."""
    from . import provider
    from .model import AuthError, FetchError, SourceError
    link = (src.link or "").strip()
    if not link.lower().startswith(("http://", "https://")) and not link.startswith("/"):
        return {"ok": False, "text": TEST_TEXTS["link"], "kind": "link"}
    for s in (src.username, src.password):
        if s and len(s) >= 2:
            log.register_secret(s)
    try:
        si = provider.detect_source(link, src.username, src.password)
    except SourceError as exc:
        _log.info("Test polaczenia: zly link (%s)", _err_text(exc))
        return {"ok": False, "text": TEST_TEXTS["link"], "kind": "link"}
    counts = {}
    account = None
    try:
        if si.kind == "xtream":
            client = provider.XtreamClient(si, provider.HttpClient(options, cancel))
            account = client.account_info()
            counts["live"] = len(client.live_categories())
            for kind, fn in (("vod", client.vod_categories), ("series", client.series_categories)):
                try:
                    counts[kind] = len(fn())
                except Exception as exc:  # noqa: BLE001 - VOD/seriale bywaja wylaczone u dostawcy
                    _log.info("Test polaczenia: kategorie %s niedostepne (%s)", kind, _err_text(exc))
                    counts[kind] = 0
        else:
            from .worker import _fetch_categories_job
            counts["live"] = len(_fetch_categories_job(src, options, "live", cancel))
    except AuthError as exc:
        msg = str(exc)
        if "wygas" in msg.lower():
            m = re.search(r"\((\d{4})-(\d{2})-(\d{2})\)", msg)
            when = "%s.%s.%s" % (m.group(3), m.group(2), m.group(1)) if m else "data nieznana"
            return {"ok": False, "text": TEST_TEXTS["expired"] % when, "kind": "expired"}
        return {"ok": False, "text": TEST_TEXTS["auth"], "kind": "auth"}
    except FetchError as exc:
        _log.info("Test polaczenia: %s", _err_text(exc))
        if getattr(exc, "status", None) in (401, 403, 884):
            return {"ok": False, "text": TEST_TEXTS["auth"], "kind": "auth"}
        return {"ok": False, "text": TEST_TEXTS["network"], "kind": "network"}
    except Exception as exc:  # noqa: BLE001
        _log.warning("Test polaczenia: %s", _err_text(exc))
        return {"ok": False, "text": TEST_TEXTS["network"], "kind": "network"}
    parts = ["Połączenie działa."]
    acc = {}
    if account is not None:
        acc = {"auth": bool(account.auth), "status": account.status, "exp_date": account.exp_date,
               "max_connections": account.max_connections, "active_cons": account.active_cons}
        if account.exp_date:
            parts.append("Konto aktywne do %s." % _fmt_date(account.exp_date))
        else:
            parts.append("Konto aktywne.")
    cats = "Kategorie kanałów: %d" % counts.get("live", 0)
    if "vod" in counts:
        cats += ", filmów: %d, seriali: %d" % (counts.get("vod", 0), counts.get("series", 0))
    parts.append(cats + ".")
    return {"ok": True, "text": " ".join(parts), "account": acc, "counts": counts, "kind": si.kind}


def account_summary(acc) -> str:
    """'Aktywne do 12.05.2027 · połączenia: 1 z 2' albo 'nie sprawdzano'."""
    if not isinstance(acc, dict) or not acc:
        return "nie sprawdzano"
    status = str(acc.get("status") or "")
    if status and status.lower() not in ("active", "aktywne"):
        text = "Status: %s" % account_status_pl(acc)
    elif acc.get("exp_date") not in (None, "", 0, "0"):
        text = "Aktywne do %s" % _fmt_date(acc.get("exp_date"))
    else:
        text = "Aktywne"
    if acc.get("max_connections") not in (None, ""):
        active = acc.get("active_cons")
        text += " · połączenia: %s z %s" % (active if active is not None else "?", acc.get("max_connections"))
    return text


# ---------------------------------------------------------------------------
# Wspolne pomocnicze
# ---------------------------------------------------------------------------
def _get_worker():
    from . import worker
    return worker.get_worker()


def _worker_running() -> bool:
    try:
        return bool(_get_worker().is_running())
    except Exception:
        return False


def _next_run() -> int:
    try:
        from . import scheduler
        return int(scheduler.get_scheduler().next_run() or 0)
    except Exception:
        return 0


class _Base(object):
    """Domieszka: bezpieczne MessageBoxy, pytania, ChoiceBox, klawiatura i znacznik zamkniecia ekranu."""

    def _initBase(self):
        self._closedFlag = False
        self._modal = 0
        try:
            self.onClose.append(self._markClosed)
        except AttributeError:
            pass

    def _markClosed(self):
        self._closedFlag = True
        for t in self.__dict__.get("_timers", ()):        # zaden timer nie strzela w zamkniety ekran
            try:
                t.stop()
            except Exception:  # noqa: BLE001
                pass

    def _newTimer(self, callback):
        """eTimer zatrzymywany przy zamknieciu ekranu; callback w uisafe.guard (wyjatek != BSOD)."""
        t = compat.new_timer(uisafe.guard(callback, "timer %s" % type(self).__name__, owner=self))
        self.__dict__.setdefault("_timers", []).append(t)
        return t

    def _cancelBackgroundQueries(self):
        """onClose: przerwij pobieranie kategorii / test polaczenia uruchomione z tego ekranu."""
        for ev in getattr(self, "_bgEvents", []):
            try:
                ev.set()
            except Exception as exc:
                _log.debug("Anulowanie zapytania: %s", _err_text(exc))

    def _trackQuery(self, ev):
        if ev is not None:
            if not hasattr(self, "_bgEvents"):
                self._bgEvents = []
            self._bgEvents = [e for e in self._bgEvents if not e.is_set()] + [ev]

    def _closeSafely(self, *result):
        """close() z callbacku watku: gdy nad ekranem jest inny dialog (MessageBox, klawiatura), Session.close
        rzucilby AssertionError - wtedy zamykamy po powrocie na ten ekran (onExecBegin + timer)."""
        if self._closedFlag:
            return
        if self._isCurrent():
            self.close(*result)
            return
        self._pendingClose = result
        hooks = getattr(self, "onExecBegin", None)
        if hooks is not None and self._pendingCloseHook not in hooks:
            hooks.append(self._pendingCloseHook)

    def _pendingCloseHook(self):
        if getattr(self, "_pendingClose", None) is None or self._closedFlag:
            return
        self._pendingCloseTimer = self._newTimer(self._pendingCloseNow)     # nie zamykamy w trakcie execBegin
        self._pendingCloseTimer.start(10, True)

    def _pendingCloseNow(self):
        res = getattr(self, "_pendingClose", None)
        if res is None or self._closedFlag or not self._isCurrent():
            return
        self._pendingClose = None
        self.close(*res)

    def _isCurrent(self):
        """Czy ten ekran jest biezacym dialogiem sesji. Session.close() innego ekranu niz biezacy
        konczy sie AssertionError ('Attempt to close non-current screen'), a otwarty na nim dialog
        trafilby na cudzy ekran."""
        cur = getattr(getattr(self, "session", None), "current_dialog", None)
        return cur is None or cur is self

    def _message(self, text, kind="info", callback=None, timeout=-1):
        types = {"info": MessageBox.TYPE_INFO, "error": MessageBox.TYPE_ERROR,
                 "warning": getattr(MessageBox, "TYPE_WARNING", MessageBox.TYPE_INFO)}
        mtype = types.get(kind, MessageBox.TYPE_INFO)
        text = log.mask(text)
        if self._ownerGone():                 # ekran juz zniszczony (doClose) - komunikat w rogu ekranu
            compat.add_popup(text, kind if kind in ("info", "error", "warning") else "info", 10)
            return
        self._modal += 1

        def done(*args):
            self._modal -= 1
            if callback is not None:
                callback()

        uisafe.open_screen(self.session, done, MessageBox, text, mtype, timeout=timeout)

    def _ownerGone(self) -> bool:
        """Po Screen.doClose() __dict__ jest pusty (nie ma session) - dialog nie ma z czego sie otworzyc."""
        return self.__dict__.get("session") is None

    def _ask(self, text, callback, default=False):
        if self._ownerGone():
            _log.info("Pytanie pominiete - ekran zamkniety: %s", log.mask(text))
            return
        self._modal += 1

        def done(answer=None):
            self._modal -= 1
            callback(bool(answer))

        uisafe.open_screen(self.session, done, MessageBox, log.mask(text), MessageBox.TYPE_YESNO, default=default)

    def _choose(self, title, choices, callback, text="", selection=0):
        """ChoiceBox: choices = [(etykieta, wartosc)], callback(wartosc|None)."""
        if self._ownerGone():
            return
        self._modal += 1

        def done(answer=None):
            self._modal -= 1
            callback(answer[1] if answer else None)

        uisafe.open_screen(self.session, done, ChoiceBox, text=log.mask(text) if text else "",
                                      choiceList=[(log.mask(str(lbl)), val) for lbl, val in choices],
                                      selection=selection, windowTitle=title)

    def _keyboard(self, title, text, callback):
        """VirtualKeyBoard: callback(tekst|None)."""
        if self._ownerGone():
            return
        self._modal += 1

        def done(answer=None):
            self._modal -= 1
            callback(answer)

        uisafe.open_screen(self.session, done, VirtualKeyBoard, title=title, text=text or "")

    def refresh(self):
        """Odswiezenie po zamknieciu podekranu (ekrany z panelem stanu nadpisuja)."""

    def _status(self, text):
        """Krotki komunikat w pasku ekranu (o ile ekran ma taki widget)."""
        for name in ("status", "info"):
            try:
                if name in self:
                    self[name].setText(text)
                    return
            except Exception:
                continue


def _native(screen, name):
    """Natywna obsluga klawisza ConfigListScreen (OK/MENU/TEXT na zwyklym wierszu)."""
    fn = getattr(ConfigListScreen, name, None)
    if callable(fn):
        fn(screen)


def _set_choices(el, choices, default=None):
    """setChoices + wyczyszczenie zapamietanego opisu. OpenATV ConfigSelection keszuje tekst w _descr i
    setSelectionList go nie zeruje, gdy wartosc sie nie zmienia (np. wiersz "›" z jedna wartoscia "v")."""
    el.setChoices(choices, default=default)
    try:
        el._descr = None
    except Exception:  # noqa: BLE001
        pass


class SessionHost(_Base):
    """Wlasciciel dialogow, gdy przeplyw (kreator, lista) startuje z sesji, a nie z ekranu (np. z menu Enigmy)."""

    def __init__(self, session):
        self.session = session
        self.onClose = []
        self._initBase()

    def __contains__(self, key):
        return False

    def _isCurrent(self):
        return True


def as_owner(owner_or_session):
    """Ekran z _Base zostaje sobą; sama sesja Enigmy dostaje SessionHost."""
    if hasattr(owner_or_session, "_ask") and hasattr(owner_or_session, "session"):
        return owner_or_session
    return SessionHost(owner_or_session)


# ---------------------------------------------------------------------------
# Dane 1.1 (selection.json, channels_index.json) - leniwie, odpornie na brak plikow
# ---------------------------------------------------------------------------
def set_status(owner, text) -> None:
    """Komunikat w pasku ekranu-wlasciciela (o ile go ma)."""
    fn = getattr(owner, "_status", None)
    if callable(fn):
        try:
            fn(text)
        except Exception:  # noqa: BLE001
            pass


def _selection_mod():
    from . import selection
    return selection


def load_selection():
    try:
        return _selection_mod().load()
    except Exception as exc:  # noqa: BLE001 - uszkodzony plik obsluguje selection.load; tu tylko awaria importu
        _log.warning("Nie mozna wczytac wyboru bukietow: %s", _err_text(exc))
        from .model import Selection
        return Selection()


def save_selection(sel) -> None:
    _selection_mod().save(sel)


def load_index() -> Optional[dict]:
    """channels_index.json (UX_SPEC 6.3) albo None przed pierwsza aktualizacja."""
    try:
        data = settings.load_channels_index()
    except Exception as exc:  # noqa: BLE001
        _log.warning("Nie mozna wczytac indeksu kanalow: %s", _err_text(exc))
        return None
    if not isinstance(data, dict) or not isinstance(data.get("channels"), list):
        return None
    return data


def index_channels(index: Optional[dict], cat: Optional[str] = None) -> List[dict]:
    out = []
    for ch in (index or {}).get("channels") or []:
        if isinstance(ch, dict) and (cat is None or str(ch.get("cat")) == str(cat)):
            out.append(ch)
    return out


def _opt(opts, name, default):
    value = getattr(opts, name, default)
    return default if value is None else value


def _cleaner():
    try:
        from . import cleaner
        return cleaner
    except Exception:  # noqa: BLE001
        return None


def new_categories_count() -> int:
    """Liczba nowych kategorii kanalow (znacznik NOWA) - komunikat w S1."""
    try:
        return int(_selection_mod().new_count(load_selection().live))
    except Exception:  # noqa: BLE001
        return 0


def layout_is_thematic(opts=None) -> bool:
    opts = opts or settings.get_options()
    return _opt(opts, "bouquet_layout", "provider") == "thematic"


# ---------------------------------------------------------------------------
# Listy z kratkami (ui_lists): S2, S3, S7, S8a, S12a i reczne przypisanie programu TV
# ---------------------------------------------------------------------------
LIST_TARGETS = ("S2:live", "S2:vod", "S2:series", "S2:thematic", "S7", "S8a", "S12a", "S10q", "S10f", "S10b")
# listy 1.2/2.0 z ui_lists (gdy ich jeszcze nie ma - komunikat zamiast bledu)
_OPTIONAL_LISTS = {"S10q": "open_quality_order", "S10f": "open_foreign", "S10b": "open_blacklist"}


def _lists():
    # import_module (a nie "from . import"): po przeladowaniu modulow bierze aktualny ui_lists z sys.modules
    import importlib
    return importlib.import_module(__name__.rsplit(".", 1)[0] + ".ui_lists")


def open_list(owner, target, on_done=None):
    """Otwiera liste z kratkami. Gdy uzytkownik po zapisie odpowie „Zaktualizować teraz?” – Tak, rusza
    aktualizacja z podgladem. on_done(wynik listy albo None)."""
    ul = _lists()
    session = owner.session

    def done(res=None, *rest):
        if on_done is not None:
            try:
                on_done(res)
            except Exception as exc:  # noqa: BLE001
                _log.warning("Po zamknieciu listy: %s", _err_text(exc))
        if res is not None and getattr(res, "update_now", False):
            run_update(owner, "manual", force_preview=True)

    if target == "S2:thematic" or (target == "S2:live" and layout_is_thematic()):
        ul.open_thematic(session, done)
    elif target in ("S2:live", "S2:vod", "S2:series"):
        ul.open_categories(session, target.split(":", 1)[1], done)
    elif target == "S7":
        ul.open_cities(session, done)
    elif target == "S8a":
        ul.open_epg_sources(session, done)
    elif target == "S12a":
        ul.open_favourites_picker(session, done)
    elif target in _OPTIONAL_LISTS:
        fn = getattr(ul, _OPTIONAL_LISTS[target], None)
        if not callable(fn):
            owner._message(DELETE_UNAVAILABLE, "info", callback=lambda: done(None))
            return
        fn(session, done)
    else:
        raise ValueError("Nieznana lista: %s" % target)


def missing_epg_channels(state: dict, index: Optional[dict]) -> List[Tuple[str, str]]:
    """[(nazwa, klucz)] kanalow bez programu TV (state.epg_coverage.missing); klucz z indeksu po nazwie."""
    cov = coverage_of(state) or {}
    by_name = {}
    for ch in index_channels(index):
        for n in (ch.get("name"), ch.get("raw")):
            if n and ch.get("key"):
                by_name.setdefault(str(n), str(ch.get("key")))
    c = _cleaner()
    fn = getattr(c, "channel_key", None) if c else None
    out = []
    for name in cov.get("missing", []):
        key = by_name.get(name)
        if key is None and callable(fn):
            try:
                key = fn(name)
            except Exception:  # noqa: BLE001
                key = None
        if key:
            out.append((name, key))
    return out

# ---------------------------------------------------------------------------
# Zapis elementow konfiguracji tylko z jednego ekranu (nie wszystkich CONFIG_KEYS)
# ---------------------------------------------------------------------------
def commit_elements(elements) -> None:
    """el.save() wybranych elementow + configfile.save(); Enigma zapisuje do pliku tylko wartosci zapisane
    przez save(), wiec niezapisane zmiany innych ekranow nie trafia do /etc/enigma2/settings."""
    cfgmod = settings._cfgmod()
    for el in elements:
        if el is not None:
            el.save()
    if cfgmod is not None:
        cfgmod.configfile.save()
    try:
        log.set_level(settings.get_options().log_level)
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import scheduler
        scheduler.get_scheduler().reschedule()
    except Exception as exc:  # noqa: BLE001
        _log.warning("Nie udalo sie przeliczyc harmonogramu: %s", _err_text(exc))


# ---------------------------------------------------------------------------
# Aktualizacja: postep -> podglad -> zapis (S17/S18), wspolna dla menu, list i kreatora
# ---------------------------------------------------------------------------
def run_update(owner, mode="manual", force_preview=False, header="", on_finished=None, title=""):
    """mode: "manual" | "preview". header: tekst albo funkcja(wynik) -> tekst naglowka podgladu.
    on_finished(wynik): "applied" | "cancelled" | "failed" | "background" | "busy" | "nolink"."""
    def finish(outcome, result=None):
        try:
            owner.refresh()
        except Exception:  # noqa: BLE001
            pass
        if on_finished is not None:
            on_finished(outcome)

    src = settings.load_source()
    if not src.link:
        finish("nolink")
        return
    if _worker_running():
        owner._message("Aktualizacja już trwa (być może automatyczna). Spróbuj za chwilę.", "info")
        finish("busy")
        return
    from .worker import SCOPE_CHANNELS, UpdateRequest
    opts = settings.get_options()
    if mode == "preview":
        req = UpdateRequest(mode="preview", options=opts, source=src, apply=False, scope=SCOPE_CHANNELS)
    else:
        req = UpdateRequest(mode="manual", options=opts, source=src, scope=SCOPE_CHANNELS,
                            apply=not (force_preview or opts.preview_before_apply))
    pending = not req.apply

    def progressDone(result=None):
        if result is None:
            finish("cancelled")
            return
        if isinstance(result, str) and result == "background":
            owner._message("Aktualizacja działa w tle. Po zakończeniu pojawi się powiadomienie.", "info", timeout=5)
            finish("background")
            return
        if not getattr(result, "ok", False):
            owner._message(format_result(result), "error", callback=lambda: finish("failed", result))
            return
        if pending:
            try:
                head = header(result) if callable(header) else header
            except Exception as exc:  # noqa: BLE001
                _log.debug("Naglowek podgladu: %s", _err_text(exc))
                head = ""
            uisafe.open_screen(owner.session, lambda apply=False: previewClosed(apply), PLMakerPreview, result,
                                           header=head, title=title)
            return
        owner._message(format_result(result), "info", callback=lambda: finish("applied", result))

    def previewClosed(apply):
        if not apply:
            try:
                _get_worker().discard_staged()      # nie trzymamy przygotowanych bukietow w pamieci
            except Exception as exc:  # noqa: BLE001
                _log.debug("discard_staged: %s", _err_text(exc))
            finish("cancelled")
            return
        uisafe.open_screen(owner.session, applied, PLMakerProgress, None, apply_staged=True)

    def applied(result=None):
        if result is None:
            finish("cancelled")
            return
        if isinstance(result, str) and result == "background":
            owner._message("Zapis działa w tle. Po zakończeniu pojawi się powiadomienie.", "info", timeout=5)
            finish("background")
            return
        kind = "info" if getattr(result, "ok", False) else "error"
        owner._message(format_result(result), kind,
                       callback=lambda: finish("applied" if kind == "info" else "failed", result))

    uisafe.open_screen(owner.session, progressDone, PLMakerProgress, req)


MEDIA_UNAVAILABLE = ("Filmy i seriale są dostępne w PLMaker Player tylko z panelem Xtream (link z loginem i "
                     "hasłem). Bukiety filmów możesz włączyć w Ustawienia → Filmy i seriale.")


def media_result_text(result) -> str:
    try:
        from . import worker
        return worker.media_summary_text(result)
    except Exception:  # noqa: BLE001
        return format_result_short(result)


def media_update_possible(src=None, opts=None) -> bool:
    """Jest co odswiezac: PLMaker Player (panel Xtream) albo bukiety filmow/seriali trybu zgodnosci."""
    try:
        from . import worker
        if worker.media_bouquets_wanted(opts or settings.get_options()):
            return True
    except Exception:  # noqa: BLE001
        pass
    return player_available(src)


def run_media_update(owner, on_finished=None):
    """'Aktualizuj filmy i seriale': postep (S17) -> podsumowanie. Kanalow, programu TV i logo nie rusza.
    on_finished(wynik): "applied" | "failed" | "cancelled" | "background" | "busy" | "nolink" | "unavailable"."""
    owner = as_owner(owner)

    def finish(outcome):
        try:
            owner.refresh()
        except Exception:  # noqa: BLE001
            pass
        if on_finished is not None:
            on_finished(outcome)

    src = settings.load_source()
    if not src.link:
        finish("nolink")
        return
    if _worker_running():
        owner._message("Trwa aktualizacja (być może automatyczna). Spróbuj za chwilę.", "info")
        finish("busy")
        return
    opts = settings.get_options()
    if not media_update_possible(src, opts):
        owner._message(MEDIA_UNAVAILABLE, "info")
        finish("unavailable")
        return
    from .worker import SCOPE_MEDIA, UpdateRequest
    req = UpdateRequest(mode="manual", options=opts, source=src, apply=True, scope=SCOPE_MEDIA)

    def done(result=None):
        if result is None:
            finish("cancelled")
            return
        if isinstance(result, str) and result == "background":
            owner._message("Odświeżanie filmów i seriali działa w tle. Po zakończeniu pojawi się powiadomienie.",
                           "info", timeout=5)
            finish("background")
            return
        ok = bool(getattr(result, "ok", False))
        owner._message(media_result_text(result), "info" if ok else "error",
                       callback=lambda: finish("applied" if ok else "failed"))

    uisafe.open_screen(owner.session, done, PLMakerProgress, req, media=True)


# ---------------------------------------------------------------------------
# S1 Menu glowne
# ---------------------------------------------------------------------------
PLAYER_LABEL = "%s Player" % PRODUCT
PLAYER_LABEL_OFF = PLAYER_LABEL + " (tylko panel Xtream)"
PLAYER_DESC = ("Filmy i seriale z przewijaniem, wznawianiem od miejsca przerwania i wyborem lektora/napisów – "
               "bez dodawania ich do listy kanałów.")
PLAYER_OFF_DESC = ("Niedostępne: %s działa tylko z panelem Xtream (link z loginem i hasłem). Twój link to lista "
                   "M3U – zmień go w Ustawienia → Dostawca." % PLAYER_LABEL)
MORE_LABEL = "Więcej opcji ›"
MORE_TITLE = "Więcej opcji"
# 2.0 (audyt UX): na pierwszym ekranie tylko to, czego uzywa sie co dzien; reszta w "Więcej opcji ›" (i MENU)
MEDIA_UPDATE_LABEL = "Aktualizuj filmy i seriale"
MEDIA_UPDATE_DESC = ("Odświeża listy filmów i seriali w PLMaker Player (wszystkie kategorie), a gdy filmy są też "
                     "w bukietach – również te bukiety. Kanałów, programu TV i logo nie zmienia.")
MAIN_ITEMS = [
    ("Aktualizuj kanały", "update",
     "Pobiera listę kanałów od dostawcy i odświeża bukiety kanałów, program TV i logo. Filmów i seriali nie "
     "zmienia. Przed zapisem zobaczysz listę zmian."),
    (MEDIA_UPDATE_LABEL, "media_update", MEDIA_UPDATE_DESC),
    ("Bukiety kanałów", "bouquets",
     "Wybierz, które kategorie dostawcy mają być bukietami. Tu zmienisz też ich nazwy i kolejność."),
    (PLAYER_LABEL, "player", PLAYER_DESC),
    ("Aktualizacja wtyczki", "plugin_update",
     "Sprawdza nową wersję PLMaker i instaluje ją jednym przyciskiem (z kopią ustawień). Także z pliku .ipk."),
    ("Status konta", "account", "Do kiedy ważne konto, ile połączeń naraz i czy serwer dostawcy odpowiada."),
    (MORE_LABEL, "more",
     "Podgląd zmian, filmy w bukietach, informacje i log, kreator, usuwanie bukietów."),
    ("Kopie zapasowe", "backups",
     "Przywróć bukiety sprzed aktualizacji – kopia powstaje sama przed każdą zmianą. MENU – eksport i import "
     "ustawień."),
    ("Ustawienia", "settings", "Dostawca, wybór bukietów, jakość, program TV, automatyczna aktualizacja i inne."),
]
# "Więcej opcji ›" (ten sam wybor pod MENU): rzadziej uzywane, usuwanie na koncu
MORE_ITEMS = [
    ("Podgląd zmian bez zapisu", "preview", "Pokazuje, co zmieniłaby aktualizacja – niczego nie zapisuje."),
    ("Filmy i seriale w bukietach", "media",
     "Tryb zgodności: filmy i odcinki jako kanały w bukietach (bez przewijania). Zwykle wystarczy PLMaker Player."),
    ("Informacje i log", "about", "Wersja, ostatnia aktualizacja, środowisko dekodera i log do zgłaszania błędów."),
    ("Kreator konfiguracji od nowa", "wizard", "Link, wybór bukietów, miasta TVP3 i trzy pytania – krok po kroku."),
    ("Porządki: inne bukiety IPTV…", "foreign", "Usuwa wybrane bukiety IPTV innych wtyczek (z listą i kopią)."),
    ("Usuń bukiety %s…" % PRODUCT, "remove",
     "Usuwa bukiety, program TV i (jeśli zechcesz) logo dodane przez %s. Twoje inne bukiety zostają." % PRODUCT),
    ("Usuń wszystkie bukiety…", "remove_all",
     "Usuwa bukiety IPTV wszystkich wtyczek, a na życzenie też satelitarne. Najpierw lista, zawsze z kopią."),
]
LAYOUT_ITEM = ("Wybierz układ bukietów (nowość)", "layout",
               "Bukiety mogą odpowiadać kategoriom dostawcy, jak w panelu IPTV. Naciśnij OK, aby wybrać.")
UPDATE_ITEM_FMT = "Nowa wersja %s – zainstaluj"
UPDATE_ITEM_DESC = "Jest nowa wersja PLMaker. OK – lista zmian i instalacja (przed nią powstanie kopia ustawień)."
NO_LINK_TEXT = "Zacznij od wklejenia linku od dostawcy – naciśnij OK."
NEEDS_LINK = ("update", "media_update", "bouquets", "media", "preview", "player", "account")
FOREIGN_TITLE = "Porządki: inne bukiety IPTV"
MAIN_MENU_EXTRA = [(label, action) for label, action, _d in MORE_ITEMS]


def plugin_update_version(state: Optional[dict] = None) -> str:
    """Wersja z zapamietanego (raz dziennie) sprawdzenia GitHub, gdy nowsza od zainstalowanej; inaczej ""."""
    try:
        from . import updater
        st = settings.load_state() if state is None else state
        res = ((st or {}).get(updater.STATE_KEY) or {}).get("result") or {}
        ver = res.get("version") if res.get("status") == "update" else ""
        return str(ver) if ver and updater.compare_versions(ver, __version__) > 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def open_plugin_update(owner, on_close=None):
    """Ekran 'Aktualizacja wtyczki' (ui_updater): sprawdzenie, instalacja z GitHub albo z pliku .ipk."""
    from . import ui_updater
    return ui_updater.open_updater(as_owner(owner).session, on_close)


def player_available(source=None) -> bool:
    """PLMaker Player dziala tylko z panelem Xtream (player.is_available); bledy = niedostepny."""
    try:
        from . import player
        if source is None:
            source = settings.load_source()
        return bool(player.is_available(source))
    except Exception as exc:  # noqa: BLE001
        _log.debug("Dostepnosc Playera: %s", _err_text(exc))
        return False


def open_player(owner, on_close=None):
    """Otwiera PLMaker Player (ui_player.open_player); poza panelem Xtream - wyjasnienie zamiast ekranu."""
    owner = as_owner(owner)
    if not player_available():
        owner._message(PLAYER_OFF_DESC, "info")
        return None
    from . import ui_player
    return ui_player.open_player(owner.session, callback=on_close)

ACCOUNT_LABEL = "Status konta"
ACCOUNT_DESC = "Do kiedy ważne konto, ile połączeń naraz i czy serwer dostawcy odpowiada."
ACCOUNT_CHECKING = "Sprawdzanie konta…"
SPEEDTEST_LABEL = "Test prędkości serwera (czy starczy na 4K) ›"


def warn_expiry_after_update() -> str:
    """Po aktualizacji: ostrzezenie N dni przed koncem abonamentu (expiry_warn_days), raz dziennie."""
    try:
        from . import player
        text = player.check_expiry(settings.load_state(), settings.get_options())
    except Exception as exc:  # noqa: BLE001
        _log.debug("Ostrzezenie o koncu konta: %s", _err_text(exc))
        return ""
    if text:
        compat.add_popup(text, "warning", 15)
    return text


def account_status_flow(owner, on_done=None):
    """'Status konta': zapytanie do panelu w tle, potem okno z wynikiem (bez sekretow)."""
    owner = as_owner(owner)
    from . import player
    source = player.load_source()
    if source is None:
        owner._message("Status konta jest dostępny dla panelu Xtream (link z loginem i hasłem).", "info")
        return
    client = player.PlayerClient(source, options=settings.get_options())

    def done(info):
        remember_account(info)
        text = player.format_account_status(info or {})
        warn = player.expiry_warning(info, player._opt(settings.get_options(), "expiry_warn_days", 7)) \
            if (info or {}).get("http_ok") else ""
        kind = "info" if (info or {}).get("http_ok") and not (info or {}).get("error") and not warn else "error"
        opts = settings.get_options()
        if (info or {}).get("http_ok") and _opt(opts, "speedtest_enabled", False):
            # eksperymentalne: test predkosci serwera (wylaczone = zwykle okno jak dotad)
            def answer(value):
                if value == "speed":
                    from . import speedtest
                    speedtest.start_flow(owner, source, opts, on_done)
                elif on_done:
                    on_done()
            owner._choose(ACCOUNT_LABEL, [("OK", "ok"), (SPEEDTEST_LABEL, "speed")], answer, text=text)
            return
        owner._message(text, kind, callback=on_done)

    def failed(exc):
        owner._message(player.NETWORK_HINT, "error", callback=on_done)

    try:
        owner["info"].setText(ACCOUNT_CHECKING)
    except Exception:  # noqa: BLE001
        pass
    compat.run_in_thread(client.account_status, on_done=done, on_error=failed)


_session_flags = {"wizard_offered": False, "layout_offered": False}


def layout_question_pending(opts=None) -> bool:
    opts = opts or settings.get_options()
    return _opt(opts, "bouquet_layout", "provider") == "thematic" and not _opt(opts, "layout_asked", True)


def about_short() -> str:
    return ("%s %s – bukiety IPTV dla Enigma2.\n\nWersja: %s\nPython: %s\nLog: %s (hasła są ukryte)\n"
            "Instrukcja: README.md w paczce wtyczki (%s)\nLicencja: GPL-2.0-or-later\n© 2026 Grabowski98\n"
            "Kolejność kanałów i bukietów tematycznych wzorowana na liście Bzyk83.\n\n"
            "Logo kanałów: wtyczka nie zawiera obrazów – dekoder pobiera je sam, do prywatnego użytku, z "
            "tv-logo/tv-logos („free for personal use”) i picons/picons (GPL-3.0) przez oe-alliance/PiconUpdater. "
            "Logo są znakami towarowymi nadawców."
            % (PRODUCT, __version__, __version__, compat.python_version(), compat.LOG_FILE, _HERE))


SLOW_MS = 200


def timed(func):
    """Zapisuje w logu dzialania menu trwajace ponad SLOW_MS (szukanie przyczyny zamulania)."""
    def wrapper(self, *args, **kwargs):
        start = time.monotonic()
        try:
            return func(self, *args, **kwargs)
        finally:
            ms = int((time.monotonic() - start) * 1000)
            if ms > SLOW_MS:
                _log.info("Wolne: menu %s %d ms", func.__name__, ms)
    wrapper.__name__ = func.__name__
    return wrapper


class PLMakerMainMenu(SafeScreen, Screen, _Base):
    SKIN_FHD = _MAIN_FHD
    SKIN_HD = _scale_skin(_MAIN_FHD, _HD)

    def __init__(self, session):
        self.skin = _pick_skin(PLMakerMainMenu)
        Screen.__init__(self, session)
        self.skinName = "PLMakerMainMenu"
        self._initBase()
        if hasattr(self, "onClose"):
            self.onClose.append(self._cancelBackgroundQueries)
        self._listBusy = False
        self._newCount = 0
        self["menu"] = MenuList(self._items())
        self["status"] = Label("")
        self["statusline"] = Label("")
        self["acc_ok"] = Label("")
        self["acc_bad"] = Label("")
        self["info"] = Label("")
        self["key_red"] = StaticText("Zamknij")
        self["key_green"] = StaticText("Aktualizuj kanały")
        self["key_yellow"] = StaticText("Bukiety")
        self["key_blue"] = StaticText("Ustawienia")
        self["actions"] = action_map({
            "ok": self.keyOK,
            "cancel": self.close,
            "red": self.close,
            "green": lambda: self._run("update"),
            "yellow": lambda: self._run("bouquets"),
            "blue": lambda: self._run("settings"),
            "menu": self.keyMenu,
            "info": self.keyInfo,
            "up": lambda: _list_move(self["menu"], "goLineUp", "up"),
            "down": lambda: _list_move(self["menu"], "goLineDown", "down"),
            "left": lambda: _list_move(self["menu"], "goPageUp", "pageUp"),
            "right": lambda: _list_move(self["menu"], "goPageDown", "pageDown"),
            "pageUp": lambda: _list_move(self["menu"], "goPageUp", "pageUp"),
            "pageDown": lambda: _list_move(self["menu"], "goPageDown", "pageDown"),
        }, prio=-1)
        self.setTitle("Menu główne · wersja %s" % __version__)     # nazwe PLMaker pokazuje logo obok
        try:
            self["menu"].onSelectionChanged.append(self._updateInfo)
        except Exception:  # noqa: BLE001
            pass
        self.onLayoutFinish.append(self._layoutFinished)
        if hasattr(self, "onShown"):
            self.onShown.append(self.refresh)

    def _items(self):
        items = [(label, action) for label, action, _d in MAIN_ITEMS]
        if not player_available():
            items = [(PLAYER_LABEL_OFF if a == "player" else lbl, a) for lbl, a in items]
        new_ver = plugin_update_version()
        if new_ver:                                   # nowa wersja wtyczki - widoczna w nazwie pozycji
            items = [(UPDATE_ITEM_FMT % new_ver, a) if a == "plugin_update" else (lbl, a) for lbl, a in items]
        try:
            if layout_question_pending():
                items.insert(0, (LAYOUT_ITEM[0], LAYOUT_ITEM[1]))
        except Exception:  # noqa: BLE001
            pass
        return items

    def _layoutFinished(self):
        if has_keymap():
            try:
                self["menu"].enableAutoNavigation(False)
            except Exception:  # noqa: BLE001
                pass
        self.refresh()
        self._importKeys()
        # kreator / pytanie o uklad otwieramy chwile po pokazaniu menu (nie w trakcie budowy ekranu)
        self._startTimer = self._newTimer(self._autoStart)
        self._startTimer.start(200, True)

    def _importKeys(self):
        try:
            from . import keyfile
            names = keyfile.import_files()
            if names:
                compat.add_popup("PLMaker: wczytano klucze z pliku (%d). Plik usunięto." % len(names), "info", 8)
        except Exception as exc:  # noqa: BLE001
            _log.warning("Klucze z pliku: %s", _err_text(exc))

    def _autoStart(self):
        """Brak linku -> kreator (raz na uruchomienie Enigmy); po migracji z ukladem tematycznym -> S20."""
        if self._closedFlag or not self._isCurrent():
            return
        try:
            if not settings.load_source().link:
                if not _session_flags["wizard_offered"]:
                    _session_flags["wizard_offered"] = True
                    self._openWizard()
                return
            if layout_question_pending() and not _session_flags["layout_offered"]:
                _session_flags["layout_offered"] = True
                self._openLayoutQuestion()
        except Exception as exc:  # noqa: BLE001
            _log.warning("Start menu: %s", _err_text(exc))

    # --- status ---
    @timed
    def refresh(self):
        if self._closedFlag:
            return
        try:
            state = settings.load_state()
        except Exception as exc:
            _log.warning("Nie mozna odczytac stanu: %s", _err_text(exc))
            state = {}
        nxt = _next_run()
        try:
            text = format_status(state, nxt, _worker_running())
        except Exception as exc:
            text = "Nie można wyświetlić stanu: %s" % _err_text(exc)
        self["status"].setText(text)
        # 2.0: wiersz pod lista dublowal panel stanu (te same daty i liczby) - teraz mowi, jakie klawisze dzialaja
        self["statusline"].setText(MAIN_KEYS_HINT)
        ok_text, bad_text = account_footer(state)
        self["acc_ok"].setText(ok_text)
        self["acc_bad"].setText(bad_text)
        try:
            self._newCount = _selection_mod().new_count(load_selection().live)
        except Exception:  # noqa: BLE001
            self._newCount = 0
        items = self._items()
        try:
            if items != [tuple(x[:2]) for x in (self["menu"].list or [])]:
                self["menu"].setList(items)
        except Exception:  # noqa: BLE001
            self["menu"].setList(items)
        self._updateInfo()

    @timed
    def _updateInfo(self):
        if self._closedFlag:
            return
        cur = self["menu"].getCurrent()
        action = cur[1] if cur else None
        try:
            has_link = bool(settings.load_source().link)
        except Exception:  # noqa: BLE001
            has_link = False
        if not has_link and action in NEEDS_LINK:     # tylko tam, gdzie OK faktycznie otwiera kreator
            text = NO_LINK_TEXT
        elif action == "layout":
            text = LAYOUT_ITEM[2]
        elif action == "player":
            text = PLAYER_DESC if player_available() else PLAYER_OFF_DESC
        elif action == "plugin_update" and plugin_update_version():
            text = UPDATE_ITEM_DESC
        else:
            text = dict((a, d) for _l, a, d in MAIN_ITEMS).get(action, "")
            n = self._newCount
            if n and action in (None, "update", "bouquets"):
                text = "Dostawca dodał nowe kategorie: %d. Zobacz w „Bukiety kanałów”." % n
        self["info"].setText(text)

    def keyOK(self):
        cur = self["menu"].getCurrent()
        if cur:
            self._run(cur[1])

    def keyMenu(self):
        """MENU i wiersz "Więcej opcji ›": rzadziej uzywane funkcje (usuwanie na koncu listy).

        2.0 (zrzuty z dekodera): wlasny ekran PLMaker (logo, okruszki, opis pozycji z prawej) zamiast
        ChoiceBoxa w skorce OpenATV - wczesniej wygladal jak inna wtyczka i nie mowil, co robi pozycja."""
        if self._ownerGone():
            return
        self._modal += 1

        def done(act=None, *rest):
            self._modal -= 1
            if act:
                self._run(act)

        uisafe.open_screen(self.session, done, PLMakerMoreMenu)

    def keyInfo(self):
        self._message(about_short(), "info")

    @timed
    def _run(self, action):
        try:
            if action in NEEDS_LINK and not settings.load_source().link:
                self._openWizard()
                return
        except Exception:  # noqa: BLE001
            pass
        handler = {
            "update": lambda: guard_account(
                self, lambda: ask_first_run_bouquets(self, lambda: run_update(self, "manual"))),
            "preview": lambda: guard_account(self, lambda: run_update(self, "preview")),
            "media_update": lambda: guard_account(self, lambda: run_media_update(self)),
            "bouquets": lambda: open_list(self, "S2:live", lambda *a: self.refresh()),
            "media": lambda: open_page(self, "S9", SetupContext(), self._afterChild),
            "settings": self._openSettings,
            "backups": lambda: uisafe.open_screen(self.session, self._afterChild, PLMakerBackups),
            "about": lambda: uisafe.open_screen(self.session, self._afterChild, PLMakerAbout),
            "plugin_update": lambda: open_plugin_update(self, self._afterChild),
            "remove": self._removeAll,
            "remove_all": lambda: delete_all_flow(self, on_done=lambda *a: self.refresh()),
            "player": lambda: guard_account(self, lambda: open_player(self, on_close=self.refresh), allow=True),
            "account": lambda: account_status_flow(self, on_done=self._afterChild),
            "foreign": lambda: foreign_cleanup_flow(self, on_done=lambda *a: self.refresh()),
            "wizard": self._openWizard,
            "layout": self._openLayoutQuestion,
            "more": self.keyMenu,
        }.get(action)
        if handler is None:
            return
        try:
            handler()
        except Exception as exc:
            _log.exception("Blad akcji %s", action)
            self._message("Błąd: %s" % _err_text(exc), "error")

    def _afterChild(self, *args):
        self.refresh()

    def _openSettings(self):
        open_page(self, "S4", SetupContext(), self._afterChild)

    def _openWizard(self):
        from . import ui_wizard
        ui_wizard.start_wizard(self, on_finished=lambda *a: self.refresh())

    def _openLayoutQuestion(self):
        from . import ui_wizard
        ui_wizard.ask_layout(self, on_finished=lambda *a: self.refresh())

    # --- usuwanie ---
    def _removeAll(self):
        if _worker_running():
            self._message("Trwa aktualizacja - poczekaj na jej zakończenie.", "info")
            return
        self._ask("Usunąć wszystkie bukiety i program TV dodane przez %s? Twoje inne bukiety zostaną. "
                  "Przed usunięciem powstanie kopia zapasowa." % PRODUCT, self._removeStep2)

    def _removeStep2(self, yes):
        if not yes:
            return
        self._ask("Usunąć też logo kanałów pobrane przez %s?" % PRODUCT, self._removeGo, default=False)

    def _removeGo(self, picons):
        opts = settings.get_options()
        self["info"].setText("Usuwanie bukietów %s…" % PRODUCT)
        try:   # pod blokada workera - nie moze sie przeplatac z (auto-)aktualizacja
            from . import worker
            _get_worker().run_exclusive(worker.remove_everything, opts, bool(picons),
                                        on_done=self._removeDone, on_error=self._removeFailed)
        except BusyError:
            self["info"].setText("")
            self._message("Trwa aktualizacja - poczekaj na jej zakończenie.", "info")

    def _removeDone(self, summary):
        try:
            from . import bouquet
            bouquet.reload_enigma()
        except Exception as exc:
            _log.warning("Przeladowanie po usunieciu nie powiodlo sie: %s", _err_text(exc))
        if self._closedFlag:
            return
        self["info"].setText("")
        self.refresh()
        ok = not isinstance(summary, dict) or summary.get("ok", True)
        self._message(remove_summary(summary), "info" if ok else "error")

    def _removeFailed(self, exc):
        if self._closedFlag:
            return
        self["info"].setText("")
        self._message("Usuwanie nie powiodło się:\n%s" % _err_text(exc), "error")


# ---------------------------------------------------------------------------
# S1a "Więcej opcji" - ten sam uklad co menu glowne: lista z lewej, opis podswietlonej pozycji z prawej
# ---------------------------------------------------------------------------
MORE_HINT = "OK – otwórz.  Czerwony / EXIT – wróć do menu głównego."
MORE_RISKY = ("remove", "remove_all", "foreign")
MORE_RISKY_NOTE = "Przed usunięciem zobaczysz listę i pytanie, a kopia zapasowa powstanie sama."

_MORE_FHD = _screen("PLMakerMoreMenu", MORE_TITLE, 1600, 940, """
	<widget name="menu" position="30,20" size="700,760" font="Regular;32" itemHeight="58" scrollbarMode="showOnDemand" />
	<eLabel position="750,20" size="2,760" backgroundColor="#00505050" />
	<widget name="side_title" position="780,20" size="790,50" font="Regular;34" valign="center" noWrap="1" />
	<widget name="side" position="780,85" size="790,695" font="Regular;29" valign="top" />
	<eLabel position="30,790" size="1540,2" backgroundColor="#00505050" />
	<widget name="info" position="30,797" size="1540,65" font="Regular;26" valign="center" foregroundColor="#00c8c8c8" />
""")


def more_side_text(action: str) -> Tuple[str, str]:
    """(tytul, opis) do prawego panelu "Więcej opcji" dla pozycji `action`."""
    for label, act, desc in MORE_ITEMS:
        if act == action:
            title = label.rstrip(" …›").rstrip(".")
            if act in MORE_RISKY:
                desc = "%s\n\n%s" % (desc, MORE_RISKY_NOTE)
            return title, desc
    return "", ""


class PLMakerMoreMenu(SafeScreen, Screen, _Base):
    """Lista rzadziej uzywanych funkcji; close(akcja) albo close() przy wyjsciu."""
    SKIN_FHD = _MORE_FHD
    SKIN_HD = _scale_skin(_MORE_FHD, _HD)

    def __init__(self, session):
        self.skin = _pick_skin(PLMakerMoreMenu)
        Screen.__init__(self, session)
        self.skinName = "PLMakerMoreMenu"
        self._initBase()
        self["menu"] = MenuList([(lbl, act) for lbl, act, _d in MORE_ITEMS])
        self["side_title"] = Label("")
        self["side"] = Label("")
        self["info"] = Label(MORE_HINT)
        self["key_red"] = StaticText("Wstecz")
        self["key_green"] = StaticText("")
        self["key_yellow"] = StaticText("")
        self["key_blue"] = StaticText("")
        self["actions"] = action_map({
            "ok": self.keyOK,
            "cancel": self.keyBack,
            "red": self.keyBack,
            "info": self.keyInfo,
            "up": lambda: self._move("goLineUp", "up"),
            "down": lambda: self._move("goLineDown", "down"),
            "left": lambda: self._move("goPageUp", "pageUp"),
            "right": lambda: self._move("goPageDown", "pageDown"),
            "pageUp": lambda: self._move("goPageUp", "pageUp"),
            "pageDown": lambda: self._move("goPageDown", "pageDown"),
        }, prio=-1)
        self.setTitle("%s → %s" % ("Menu główne", MORE_TITLE))
        try:
            self["menu"].onSelectionChanged.append(self._updateSide)
        except Exception:  # noqa: BLE001
            pass
        self.onLayoutFinish.append(self._layoutFinished)

    def _layoutFinished(self):
        if has_keymap():
            try:
                self["menu"].enableAutoNavigation(False)
            except Exception:  # noqa: BLE001
                pass
        self._updateSide()

    def _move(self, *names):
        _list_move(self["menu"], *names)
        self._updateSide()

    def _updateSide(self):
        if self._closedFlag:
            return
        cur = self["menu"].getCurrent()
        title, desc = more_side_text(cur[1] if cur else "")
        self["side_title"].setText(title)
        self["side"].setText(desc)

    def keyOK(self):
        cur = self["menu"].getCurrent()
        if cur:
            self.close(cur[1])

    def keyInfo(self):
        cur = self["menu"].getCurrent()
        title, desc = more_side_text(cur[1] if cur else "")
        if desc:
            self._message("%s\n\n%s" % (title, desc), "info")

    def keyBack(self):
        self.close()


def remove_summary(out) -> str:
    """Podsumowanie worker.remove_everything (dict) po polsku."""
    if not isinstance(out, dict):
        return str(out or "")
    if not out.get("ok", True):
        return "Usuwanie nie powiodło się:\n%s" % "\n".join(str(e) for e in out.get("errors") or [])
    lines = ["Bukiety %s zostały usunięte. Twoje inne bukiety zostały." % PRODUCT, "",
             "Usunięte bukiety: %d" % int(out.get("bouquets_removed") or 0),
             "Usunięte pliki programu TV: %d" % int(out.get("epg_removed") or 0)]
    if out.get("picons_removed"):
        lines.append("Usunięte logo kanałów: %d" % int(out["picons_removed"]))
    if out.get("backup_dir"):
        lines.append("Kopia zapasowa: %s" % out["backup_dir"])
    errors = list(out.get("errors") or [])
    if errors:
        lines.append("")
        lines.append("Uwagi:")
        lines.extend("- %s" % e for e in errors)
    return log.mask("\n".join(lines))


# ---------------------------------------------------------------------------
# „Usuń wszystkie bukiety…” (UX_SPEC §13a) i pytanie przy pierwszym uruchomieniu (§14.2)
# ---------------------------------------------------------------------------
SCOPE_IPTV, SCOPE_ALL = "iptv", "all"
DELETE_ALL_TITLE = "Usuń wszystkie bukiety"
DELETE_SCOPES = [("Wszystkie bukiety IPTV (PLMaker i inne wtyczki)", SCOPE_IPTV),
                 ("Wszystkie bukiety, także satelitarne/kablowe/naziemne", SCOPE_ALL)]
DELETE_DVB_WARNING = ("Uwaga: znikną też bukiety satelitarne, kablowe i naziemne. Kanałów nie trzeba skanować "
                      "ponownie – bukiety przywrócisz z „Kopie zapasowe”. Kontynuować?")
DELETE_DVB_CONFIRM = "Na pewno usunąć WSZYSTKIE bukiety, także satelitarne/kablowe/naziemne?"
DELETE_CONFIRM = "Usunąć %s? Przed usunięciem powstanie kopia zapasowa."
DELETE_NOTHING = "Nie ma bukietów do usunięcia."
DELETE_UNAVAILABLE = "Ta funkcja nie jest dostępna w tej wersji wtyczki."
DELETE_PICONS = "Usunąć też picony %s?" % PRODUCT
DELETE_BACKUP_TAG = "wszystkie"
FIRST_RUN_KEY = "first_run_bouquets_asked"
FIRST_RUN_QUESTION = ("Usunąć wszystkie bukiety przed dodaniem bukietów %s?\n\nJeśli ich nie usuniesz, nowe "
                      "bukiety %s zostaną dodane poniżej obecnych." % (PRODUCT, PRODUCT))
FIRST_RUN_CHOICES = [("Tak, usuń wszystkie", "yes"), ("Nie, dodaj poniżej", "no")]
_PREVIEW_MAX = 300


def _bq(item, name, default=None):
    """Pole bukietu z bouquet.list_all_bouquets (obiekt albo dict)."""
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _bouquet_mod():
    try:
        from . import bouquet
        return bouquet
    except Exception as exc:  # noqa: BLE001
        _log.warning("Modul bouquet: %s", _err_text(exc))
        return None


def list_bouquets_for(scope) -> Optional[list]:
    """Bukiety do usuniecia w danym zakresie; None = backend nie ma tej funkcji."""
    fn = getattr(_bouquet_mod(), "list_all_bouquets", None)
    if not callable(fn):
        return None
    items = list(fn(include_dvb=(scope == SCOPE_ALL)) or [])
    if scope != SCOPE_ALL:      # tylko czysto IPTV (PLMaker i inne wtyczki) - nawet gdyby backend oddal wiecej
        items = [b for b in items if _bq(b, "is_iptv_only", False) or _bq(b, "is_plmaker", False)]
    return items


def bouquets_preview_text(items, scope) -> str:
    """Podglad: nazwy i liczby kanalow."""
    head = ("Wszystkie bukiety, także satelitarne/kablowe/naziemne" if scope == SCOPE_ALL
            else "Wszystkie bukiety IPTV (PLMaker i inne wtyczki)")
    total = 0
    lines = []
    for b in items[:_PREVIEW_MAX]:
        try:
            n = int(_bq(b, "channels", 0) or 0)
        except (TypeError, ValueError):
            n = 0
        total += n
        name = str(_bq(b, "name", "") or _bq(b, "file", "") or "?")
        tag = " [%s]" % PRODUCT if _bq(b, "is_plmaker", False) else ("" if _bq(b, "is_iptv_only", True) else " [DVB]")
        lines.append("  – %s%s: %s" % (name, tag, channels_word(n)))
    if len(items) > _PREVIEW_MAX:
        lines.append("  – … i %d kolejnych" % (len(items) - _PREVIEW_MAX))
    out = ["%s" % head, "Do usunięcia: %s, razem %s." % (bouquets_word(len(items)), channels_word(total)), ""]
    out.extend(lines)
    out.append("")
    out.append("Przed usunięciem powstanie kopia zapasowa (przywrócisz ją w „Kopie zapasowe”). Plik lamedb "
               "zostaje bez zmian.")
    return "\n".join(out)


def _delete_bouquets_noreload(fn, files, tag):
    """W watku tla (run_exclusive): bouquet.delete_bouquets bez reloadBouquets() - przeladowanie robi on_done
    w watku GUI. Starsza/zastepcza funkcja bez parametru reload dostaje wywolanie jak dotad."""
    try:
        import inspect
        params = inspect.signature(fn).parameters.values()
        has_reload = any(p.name == "reload" or p.kind == p.VAR_KEYWORD for p in params)
    except (TypeError, ValueError):
        has_reload = False
    return fn(files, tag, reload=False) if has_reload else fn(files, tag)


def delete_all_flow(owner, on_done=None, ask_picons=True, scope=None):
    """§13a: zakres → (ostrzezenie DVB x2) → podglad → Tak/Nie → bouquet.delete_bouquets → gdzie kopia.

    on_done(wynik): "deleted" / "cancelled" / "nothing" / "unavailable" / "failed"."""
    owner = as_owner(owner)

    def finish(outcome):
        if on_done is not None:
            try:
                on_done(outcome)
            except Exception as exc:  # noqa: BLE001
                _log.warning("Po usuwaniu bukietow: %s", _err_text(exc))

    bq = _bouquet_mod()
    if not callable(getattr(bq, "list_all_bouquets", None)) or not callable(getattr(bq, "delete_bouquets", None)):
        owner._message(DELETE_UNAVAILABLE, "info", callback=lambda: finish("unavailable"))
        return
    if _worker_running():
        owner._message("Trwa aktualizacja - poczekaj na jej zakończenie.", "info", callback=lambda: finish("cancelled"))
        return

    def scoped(value):
        if value is None:
            finish("cancelled")
        elif value == SCOPE_ALL:
            owner._ask(DELETE_DVB_WARNING, lambda yes: owner._ask(DELETE_DVB_CONFIRM,
                                                                   lambda y2: show(SCOPE_ALL) if y2 else
                                                                   finish("cancelled"), default=False)
                       if yes else finish("cancelled"), default=False)
        else:
            show(SCOPE_IPTV)

    def show(sc):
        # odczyt wszystkich bukietow (setki plikow, dziesiatki tys. linii) w watku tla - nie zamraza obrazu
        set_status(owner, "Wczytywanie listy bukietów…")
        try:
            compat.run_in_thread(list_bouquets_for, sc, on_done=lambda items: listed(sc, items),
                                 on_error=list_failed)
        except Exception as exc:  # noqa: BLE001
            list_failed(exc)

    def list_failed(exc):
        set_status(owner, "")
        _log.warning("Lista bukietow: %s", _err_text(exc))
        owner._message("Nie można odczytać listy bukietów:\n%s" % _err_text(exc), "error",
                       callback=lambda: finish("failed"))

    def listed(sc, items):
        set_status(owner, "")
        items = list(items or [])
        if getattr(owner, "_closedFlag", False):     # ekran zamkniety w trakcie odczytu
            finish("cancelled")
            return
        if not items:
            owner._message(DELETE_NOTHING, "info", callback=lambda: finish("nothing"))
            return

        def previewed(apply=False, *rest):
            if not apply:
                finish("cancelled")
                return
            owner._ask(DELETE_CONFIRM % bouquets_word(len(items)), lambda yes: go(items) if yes else
                       finish("cancelled"), default=False)

        uisafe.open_screen(owner.session, previewed, PLMakerPreview, None, "", DELETE_ALL_TITLE,
                                       text=bouquets_preview_text(items, sc), apply_label="Usuń")

    def go(items):
        files = [str(_bq(b, "file", "") or "") for b in items]
        files = [f for f in files if f]
        set_status(owner, "Usuwanie bukietów…")
        try:   # pod blokada workera (jak _removeGo) - nie moze sie przeplatac z (auto-)aktualizacja
            _get_worker().run_exclusive(_delete_bouquets_noreload, bq.delete_bouquets, files, DELETE_BACKUP_TAG,
                                        on_done=lambda backup: deleted(files, backup), on_error=failed)
        except BusyError:
            set_status(owner, "")
            owner._message("Trwa aktualizacja - poczekaj na jej zakończenie.", "info",
                           callback=lambda: finish("cancelled"))
        except Exception as exc:  # noqa: BLE001
            failed(exc)

    def failed(exc):
        set_status(owner, "")
        _log.warning("Usuwanie wszystkich bukietow: %s", _err_text(exc))
        owner._message("Usuwanie nie powiodło się:\n%s" % _err_text(exc), "error",
                       callback=lambda: finish("failed"))

    def deleted(files, backup):
        set_status(owner, "")
        try:   # reloadBouquets tylko w watku GUI - tu (on_done), nie w watku tla
            reload_fn = getattr(bq, "reload_enigma", None)
            if callable(reload_fn):
                reload_fn()
        except Exception as exc:  # noqa: BLE001
            _log.warning("Przeladowanie po usunieciu nie powiodlo sie: %s", _err_text(exc))
        text = "Usunięte bukiety: %d." % len(files)
        if backup:
            text += "\nKopia zapasowa: %s\nPrzywrócisz je w „Kopie zapasowe”." % backup
        remover = _picons_remover() if ask_picons else None
        if remover is None:
            owner._message(text, "info", callback=lambda: finish("deleted"))
            return

        def picons(yes):
            msg = text
            if yes:
                try:
                    n = int(remover(settings.get_options()) or 0)
                    msg += "\nUsunięte logo kanałów: %d" % n
                except Exception as exc:  # noqa: BLE001
                    msg += "\nNie udało się usunąć logo: %s" % _err_text(exc)
            owner._message(msg, "info", callback=lambda: finish("deleted"))

        owner._ask(DELETE_PICONS, picons, default=False)

    if scope is not None:
        scoped(scope)
        return
    owner._choose(DELETE_ALL_TITLE, DELETE_SCOPES, scoped,
                  text="Co usunąć? Najpierw zobaczysz listę, a przed usunięciem powstanie kopia zapasowa.")


def _picons_remover():
    try:
        from . import picons
        fn = getattr(picons, "remove_own", None)
        return fn if callable(fn) else None
    except Exception:  # noqa: BLE001
        return None


def first_run_pending() -> bool:
    """§14.2: pytamy raz - gdy flaga nieustawiona, PLMaker nie ma jeszcze bukietow, a sa inne bukiety.
    Czyta tylko indeksy bouquets.tv/.radio (linie FROM BOUQUET), nie same bukiety - wolane w watku GUI przy
    kazdym „Aktualizuj kanały”. Skutek uboczny: gdy PLMaker ma juz bukiety, zapisuje flage (pytanie nieaktualne
    - np. po aktualizacji ze starszej wersji), wiec kolejne wywolania nie czytaja nawet indeksow."""
    try:
        if (settings.load_state() or {}).get(FIRST_RUN_KEY):
            return False
    except Exception:  # noqa: BLE001
        return False
    bq = _bouquet_mod()
    try:
        names = []
        for index in bq.INDEX_NAMES:
            for line in bq._read(bq._etc(index)).splitlines():
                m = bq._FROM_BOUQUET_RE.search(line)
                if m and bq._safe_name(m.group(1).strip()):
                    names.append(m.group(1).strip())
    except Exception as exc:  # noqa: BLE001
        _log.warning("Lista bukietow (pierwsze uruchomienie): %s", _err_text(exc))
        return False
    if any(n.startswith(bq.OUR_PREFIX) for n in names):
        mark_first_run_asked()
        return False
    return bool(names)


def mark_first_run_asked() -> None:
    try:
        state = settings.load_state() or {}
        state[FIRST_RUN_KEY] = True
        settings.save_state(state)
    except Exception as exc:  # noqa: BLE001
        _log.warning("Zapis flagi pierwszego uruchomienia: %s", _err_text(exc))


def ask_first_run_bouquets(owner, then):
    """§14.2 przed pierwszym zapisem: „Tak, usuń wszystkie” (przeplyw §13a) / „Nie, dodaj poniżej”; potem then()."""
    owner = as_owner(owner)
    if not first_run_pending():
        then()
        return

    def answered(value):
        if value is None:            # EXIT - zapytamy nastepnym razem, aktualizacja i tak rusza
            then()
            return
        mark_first_run_asked()
        if value == "yes":
            delete_all_flow(owner, on_done=lambda *a: then(), ask_picons=False)
        else:
            then()

    owner._choose(DELETE_ALL_TITLE, FIRST_RUN_CHOICES, answered, text=FIRST_RUN_QUESTION)


# ---------------------------------------------------------------------------
# „Porządki: inne bukiety IPTV” (UX_SPEC §13): cudze bukiety z samymi strumieniami, nic nie zaznaczone,
# zielony „Usuń zaznaczone” → podglad → Tak/Nie → bouquet.delete_bouquets(pliki, "porzadki") → gdzie kopia.
# ---------------------------------------------------------------------------
FOREIGN_BACKUP_TAG = "porzadki"
FOREIGN_GREEN = "Usuń zaznaczone"
FOREIGN_HELP = ("Zaznaczone: {n} z {total}. Bukiety innych wtyczek z samymi kanałami IPTV. Bukiety z kanałami "
                "satelitarnymi, kablowymi lub naziemnymi nie są pokazywane.")
FOREIGN_INFO = ("Lista pokazuje tylko bukiety innych wtyczek, w których są wyłącznie kanały IPTV (strumienie z "
                "internetu). Bukietów %s i bukietów z choćby jednym kanałem satelitarnym, kablowym lub naziemnym tu "
                "nie ma – są chronione.\n\nPrzed usunięciem powstaje kopia zapasowa (przywrócisz ją w „Kopie "
                "zapasowe”). Plik lamedb zostaje bez zmian. Jeśli inna wtyczka odtwarza swoje bukiety, wyłącz jej "
                "automatyczną aktualizację." % PRODUCT)
FOREIGN_NOTHING = "Nie ma innych bukietów IPTV do uporządkowania. Twoje bukiety satelitarne i %s są chronione." \
    % PRODUCT
FOREIGN_NONE_SELECTED = "Nic nie zaznaczono. OK – zaznacz bukiet, żółty – zaznacz wszystkie."
FOREIGN_CONFIRM = "Usunąć %s innych wtyczek? Przed usunięciem powstanie kopia zapasowa."
# szacowane zrodlo po przedrostku pliku (userbouquet.<przedrostek>...)
FOREIGN_SOURCES = (
    ("bouquetmakerxtream", "BouquetMakerXtream"),
    ("bmx", "BouquetMakerXtream"),
    ("suls_iptv", "e2m3u2bouquet (su1s)"),
    ("e2m3u2bouquet", "e2m3u2bouquet"),
    ("jedimakerxtream", "JediMakerXtream"),
    ("jmx", "JediMakerXtream"),
    ("xstreamity", "XStreamity"),
    ("poliptv", "PolIPTV (stara wersja)"),
)


def foreign_source(fname: str) -> str:
    """Szacowane zrodlo bukietu po nazwie pliku; nieznane -> „nieznane”."""
    low = str(fname or "").lower()
    for pfx in ("userbouquet.", "subbouquet."):
        if low.startswith(pfx):
            low = low[len(pfx):]
            break
    for pfx, label in FOREIGN_SOURCES:
        if low.startswith(pfx):
            return label
    return "nieznane"


def foreign_bouquets() -> Optional[list]:
    """Cudze bukiety czysto IPTV (bez PLMaker, bez DVB); None = backend nie ma tej funkcji."""
    fn = getattr(_bouquet_mod(), "list_all_bouquets", None)
    if not callable(fn):
        return None
    out = []
    for b in list(fn(include_dvb=False) or []):
        if _bq(b, "is_plmaker", False) or _bq(b, "has_dvb", False):
            continue
        if not _bq(b, "is_iptv_only", True) or not _bq(b, "file", ""):
            continue
        out.append(b)
    return out


def _int(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def foreign_rows(items) -> list:
    """Wiersze listy z kratkami: nic nie zaznaczone, liczba kanalow, szacowane zrodlo, plik w opisie."""
    Row = _lists().Row
    rows = []
    for b in items:
        fname = str(_bq(b, "file", ""))
        src = foreign_source(fname)
        rows.append(Row(id=fname, label=str(_bq(b, "name", "") or fname), on=False, count=_int(_bq(b, "channels", 0)),
                        tags=[src], hint="Plik: %s · źródło: %s" % (fname, src), data=b))
    return rows


def foreign_preview_text(items) -> str:
    total = sum(_int(_bq(b, "channels", 0)) for b in items)
    out = [FOREIGN_TITLE, "Do usunięcia: %s, razem %s." % (bouquets_word(len(items)), channels_word(total)), ""]
    for b in items[:_PREVIEW_MAX]:
        fname = str(_bq(b, "file", ""))
        out.append("  – %s: %s (%s, %s)" % (str(_bq(b, "name", "") or fname), channels_word(_int(_bq(b, "channels", 0))),
                                           fname, foreign_source(fname)))
    if len(items) > _PREVIEW_MAX:
        out.append("  – … i %d kolejnych" % (len(items) - _PREVIEW_MAX))
    out.append("")
    out.append("Przed usunięciem powstanie kopia zapasowa (przywrócisz ją w „Kopie zapasowe”). Plik lamedb "
               "zostaje bez zmian, bukiety %s i satelitarne nie są ruszane." % PRODUCT)
    return "\n".join(out)


_foreign_cls = {}


def foreign_checklist_class():
    """PLMakerChecklist z zielonym „Usuń zaznaczone” (zamyka liste z ChecklistResult, bez zapisu)."""
    lists = _lists()
    cls = _foreign_cls.get(id(lists))
    if cls is not None:
        return cls

    class PLMakerForeignBouquets(lists.PLMakerChecklist):
        def _updateTexts(self):
            lists.PLMakerChecklist._updateTexts(self)
            if getattr(self, "model", None) is not None and not self._moving:
                self["key_green"].setText(FOREIGN_GREEN)

        def _act_info(self):
            if not self._moving:
                self._showInfo(FOREIGN_INFO)

        def keySave(self):
            if self.model.selected_count() == 0:
                self._message(FOREIGN_NONE_SELECTED)
                return
            self.close(self.model.result())

    _foreign_cls.clear()
    _foreign_cls[id(lists)] = PLMakerForeignBouquets
    return PLMakerForeignBouquets


def foreign_cleanup_flow(owner, on_done=None):
    """§13: lista → zielony → podglad → Tak/Nie → delete_bouquets(pliki, "porzadki") → komunikat z kopia.

    on_done(wynik): "deleted" / "cancelled" / "nothing" / "unavailable" / "failed"."""
    owner = as_owner(owner)

    def finish(outcome):
        if on_done is not None:
            try:
                on_done(outcome)
            except Exception as exc:  # noqa: BLE001
                _log.warning("Po porzadkach: %s", _err_text(exc))

    bq = _bouquet_mod()
    if not callable(getattr(bq, "list_all_bouquets", None)) or not callable(getattr(bq, "delete_bouquets", None)):
        owner._message(DELETE_UNAVAILABLE, "info", callback=lambda: finish("unavailable"))
        return
    if _worker_running():
        owner._message("Trwa aktualizacja - poczekaj na jej zakończenie.", "info", callback=lambda: finish("cancelled"))
        return

    def list_failed(exc):
        set_status(owner, "")
        _log.warning("Lista cudzych bukietow: %s", _err_text(exc))
        owner._message("Nie można odczytać listy bukietów:\n%s" % _err_text(exc), "error",
                       callback=lambda: finish("failed"))

    def listed(found):
        set_status(owner, "")
        if getattr(owner, "_closedFlag", False):     # ekran zamkniety w trakcie odczytu
            finish("cancelled")
            return
        items = list(found or [])
        if not items:
            owner._message(FOREIGN_NOTHING, "info", callback=lambda: finish("nothing"))
            return
        uisafe.open_screen(owner.session, lambda result=None, *rest: picked(items, result), foreign_checklist_class(),
                           "live", FOREIGN_TITLE, foreign_rows(items), FOREIGN_HELP, None, False, False,
                           ask_update=False)

    def picked(items, result=None):
        ids = set(result.selected_ids()) if result is not None and hasattr(result, "selected_ids") else set()
        chosen = [b for b in items if str(_bq(b, "file", "")) in ids]
        if not chosen:
            finish("cancelled")
            return

        def previewed(apply=False, *r):
            if not apply:
                finish("cancelled")
                return
            owner._ask(FOREIGN_CONFIRM % bouquets_word(len(chosen)),
                       lambda yes: go(chosen) if yes else finish("cancelled"), default=False)

        uisafe.open_screen(owner.session, previewed, PLMakerPreview, None, "", FOREIGN_TITLE,
                                       text=foreign_preview_text(chosen), apply_label="Usuń")

    def go(chosen):
        files = [str(_bq(b, "file", "")) for b in chosen]
        set_status(owner, "Usuwanie bukietów…")
        try:   # pod blokada workera (jak delete_all_flow) - nie moze sie przeplatac z (auto-)aktualizacja
            _get_worker().run_exclusive(_delete_bouquets_noreload, bq.delete_bouquets, files, FOREIGN_BACKUP_TAG,
                                        on_done=lambda backup: deleted(files, backup), on_error=failed)
        except BusyError:
            set_status(owner, "")
            owner._message("Trwa aktualizacja - poczekaj na jej zakończenie.", "info",
                           callback=lambda: finish("cancelled"))
        except Exception as exc:  # noqa: BLE001
            failed(exc)

    def failed(exc):
        set_status(owner, "")
        _log.warning("Porzadki w cudzych bukietach: %s", _err_text(exc))
        owner._message("Usuwanie nie powiodło się:\n%s" % _err_text(exc), "error",
                       callback=lambda: finish("failed"))

    def deleted(files, backup):
        set_status(owner, "")
        try:   # reloadBouquets tylko w watku GUI - tu (on_done), nie w watku tla
            reload_fn = getattr(bq, "reload_enigma", None)
            if callable(reload_fn):
                reload_fn()
        except Exception as exc:  # noqa: BLE001
            _log.warning("Przeladowanie po porzadkach nie powiodlo sie: %s", _err_text(exc))
        text = "Usunięte bukiety innych wtyczek: %d." % len(files)
        if backup:
            text += "\nKopia zapasowa: %s\nPrzywrócisz je w „Kopie zapasowe”." % backup
        owner._message(text, "info", callback=lambda: finish("deleted"))

    # odczyt wszystkich bukietow (setki plikow, dziesiatki tys. linii) w watku tla - nie zamraza obrazu
    set_status(owner, "Wczytywanie listy bukietów…")
    try:
        compat.run_in_thread(foreign_bouquets, on_done=listed, on_error=list_failed)
    except Exception as exc:  # noqa: BLE001
        list_failed(exc)


# ---------------------------------------------------------------------------
# S4-S14: PLMakerSetupPage czyta settings.PAGES - wiersz (klucz, rodzaj, cel, warunek widocznosci)
#   cfg - element config.plugins.plmaker; sub - wiersz "›" (strona albo lista); ui - pole ekranu (link, login,
#   haslo, "Automatyczna aktualizacja"); sel - Selection.favourites; ro - tylko do odczytu; hdr - naglowek.
# ---------------------------------------------------------------------------
PAGE_IDS = ("S4", "S5", "S8", "S9", "S10", "S10a", "S10c", "S10u", "S11", "S12", "S13", "S14", "S21", "S22", "SX")
BANNER_PAGES = ("S14", "SX")       # staly napis ostrzegawczy u gory (kolor #ffb000)
_NAME_KEYS = ("name_autoclean", "name_strip_start", "name_strip_end", "name_strip_prefixes")
_AUTO_KEYS = ("auto_update", "auto_mode", "auto_interval_h")
OTHER_DIR = "\x00other"


def page_rows(page_id: str) -> List[Tuple[str, str, str, str]]:
    """Wiersze strony z settings.PAGES, zawsze jako 4 elementy."""
    out = []
    for row in (getattr(settings, "PAGES", {}) or {}).get(page_id, []):
        row = tuple(row) + ("",) * (4 - len(tuple(row)))
        out.append((str(row[0]), str(row[1] or "cfg"), str(row[2] or ""), str(row[3] or "")))
    return out


def _st(name: str, default=""):
    """Stala tekstowa z settings (teksty UX_SPEC trzyma WP1)."""
    value = getattr(settings, name, None)
    return default if value is None else value


def label_of(key: str) -> str:
    fn = getattr(settings, "label", None)
    return fn(key) if callable(fn) else key


def description_of(key: str) -> str:
    fn = getattr(settings, "description", None)
    return fn(key) if callable(fn) else ""


def _copy(value):
    return list(value) if isinstance(value, list) else value


def _masked_text_class(cfgmod):
    base = cfgmod.ConfigText

    class LinkText(base):
        """Link: w liscie login i haslo sa zamaskowane; pelny tekst dopiero w klawiaturze lub przy edycji."""

        def getMulti(self, selected):
            res = base.getMulti(self, selected)
            if not getattr(self, "allmarked", True) and selected:
                return res
            try:
                shown = mask_link_display(self.value) + ("\u00A0" if selected else "")
                mark = list(range(len(shown))) if getattr(self, "allmarked", False) else []
                return (res[0], shown, mark) if isinstance(res, tuple) and len(res) >= 3 else res
            except Exception:  # noqa: BLE001
                return res

    return LinkText


def _keyboard_only_class(base, mask_link: bool = False):
    """Pole tekstowe bez edycji w wierszu (S5: link, login, haslo).

    Zwykly ConfigText po wejsciu na wiersz (onSelect) tworzy okno pomocy NumericalTextInput, ktore zaslania
    naglowek - a S5 otwiera sie wlasnie na wierszu linku. Tu onSelect nie tworzy okna, cyfry/strzalki nic nie
    zmieniaja, a OK/TEXT otwiera VirtualKeyBoard z biezaca wartoscia (PLMakerSetupPage._editText)."""

    class KeyboardOnlyText(base):
        plmaker_keyboard_only = True

        def onSelect(self, session):
            self.allmarked = False
            self.help_window = None

        def onDeselect(self, session):
            self.allmarked = False
            hw = getattr(self, "help_window", None)
            self.help_window = None
            if hw is not None and session is not None:
                try:
                    session.deleteDialog(hw)
                except Exception:  # noqa: BLE001
                    pass

        def handleKey(self, key, *args, **kwargs):
            return None

        if mask_link:
            def getMulti(self, selected):
                res = base.getMulti(self, selected)
                try:
                    shown = mask_link_display(self.value)
                    return (res[0], shown, []) if isinstance(res, tuple) and len(res) >= 3 else res
                except Exception:  # noqa: BLE001
                    return res

    return KeyboardOnlyText


def _mark_secret(el, kind):
    """Oznacza element z sekretem ("link" | "secret") - summary_value() go zamaskuje."""
    try:
        el.plmaker_secret = kind
    except Exception:  # noqa: BLE001
        pass
    return el


def summary_value(config_widget) -> str:
    """Wartosc biezacego wiersza dla wyswietlacza dekodera (LCD/VFD, SetupSummary -> getCurrentValue).
    Link zamaskowany, login i haslo jako ***. Natywne getText() ConfigPassword zwraca haslo jawnym tekstem."""
    try:
        cur = config_widget.getCurrent()
    except Exception:  # noqa: BLE001
        return ""
    if not cur or len(cur) < 2:
        return ""
    el = cur[1]
    kind = getattr(el, "plmaker_secret", None)
    try:
        if kind == "link":
            return mask_link_display(el.value or "")
        if kind == "secret" or el.__class__.__name__ == "ConfigPassword":
            return "***" if el.value else ""
        return str(el.getText())
    except Exception:  # noqa: BLE001
        return ""


def media_bouquets_summary(vod_on, series_on, sel) -> str:
    """S4 'Filmy i seriale w bukietach (tryb zgodności) ›': 'wyłączone' albo 'N kategorii' (filmy + seriale)."""
    if not vod_on and not series_on:
        return "wyłączone"
    n = 0
    for on, group in ((vod_on, getattr(sel, "vod", None)), (series_on, getattr(sel, "series", None))):
        if on:
            n += sum(1 for it in (getattr(group, "items", None) or []) if it.on and not it.missing_since)
    return count_word(n, "kategoria", "kategorie", "kategorii")


def watchdog_summary(enabled, seconds, first_delay) -> str:
    """Wiersz „Pilnowanie obrazu ›”: np. „wł., 10 s / od razu” albo „wł., 10 s / 5 s”."""
    if not enabled:
        return "wył."
    try:
        sec, first = int(seconds), int(first_delay)
    except (TypeError, ValueError):
        return "wł."
    return "wł., %d s / %s" % (sec, "od razu" if first <= 0 else "%d s" % first)


def strip_summary(opts) -> str:
    """S10 'Nazwy kanałów ›': 'bez ucinania' / 'ucinanie: 3 z początku'."""
    start, end = int(_opt(opts, "name_strip_start", 0) or 0), int(_opt(opts, "name_strip_end", 0) or 0)
    if not start and not end:
        return "bez ucinania"
    parts = []
    if start:
        parts.append("%d z początku" % start)
    if end:
        parts.append("%d z końca" % end)
    return "ucinanie: " + ", ".join(parts)


class SetupContext(object):
    """Stan wspolny jednego otwarcia Ustawien (S4 i podekrany): ostrzezenie przed Zaawansowanymi raz."""

    def __init__(self):
        self.advanced_warned = False


def open_page(owner, page_id, ctx=None, on_close=None):
    """Otwiera strone ustawien; S14 tylko po ostrzezeniu (pierwsze wejscie w danym otwarciu Ustawien)."""
    ctx = ctx or SetupContext()

    def go():
        if page_id == "SX":                 # funkcje eksperymentalne - wlasny ekran (ui_experimental)
            from .ui_experimental import PLMakerExperimentalPage
            cls = PLMakerExperimentalPage
        else:
            cls = PLMakerGroupPage if is_group_page(page_id) else PLMakerSetupPage
        uisafe.open_screen(owner.session, on_close or (lambda *a: None), cls, page_id, ctx)

    if page_id == "S14" and not ctx.advanced_warned:
        def answer(yes):
            if yes:
                ctx.advanced_warned = True
                go()
        owner._ask(_st("ADVANCED_WARNING"), answer, default=False)
        return
    go()


class PLMakerSetupPage(SafeScreen, ConfigListScreen, Screen, _Base):
    """Generyczny ekran ustawien S4-S14 (settings.PAGES). Wiersze "›" otwieraja podekrany (OK i MENU)."""
    SKIN_FHD = _SETTINGS_FHD
    SKIN_HD = _scale_skin(_SETTINGS_FHD, _HD)
    SKIN_TOP_FHD = _SETTINGS_BANNER_FHD
    SKIN_TOP_HD = _scale_skin(_SETTINGS_BANNER_FHD, _HD)
    SKIN_PLAIN_FHD = _SETTINGS_TOP_PLAIN_FHD
    SKIN_PLAIN_HD = _scale_skin(_SETTINGS_TOP_PLAIN_FHD, _HD)

    def __init__(self, session, page_id="S4", ctx=None):
        self.page = page_id if page_id in PAGE_IDS else "S4"
        self.ctx = ctx or SetupContext()
        top = self.page in ("S11",) + BANNER_PAGES
        if self.page in BANNER_PAGES:      # staly napis ostrzegawczy - kolor #ffb000
            self.skin = _skin_for(self.SKIN_TOP_FHD, self.SKIN_TOP_HD)
            skin_name = "PLMakerSettingsBanner"
        elif top:                          # S11: przyklad nazw zwyklym kolorem
            self.skin = _skin_for(self.SKIN_PLAIN_FHD, self.SKIN_PLAIN_HD)
            skin_name = "PLMakerSettingsTopPlain"
        else:
            self.skin = _skin_for(self.SKIN_FHD, self.SKIN_HD)
            skin_name = "PLMakerSettings"
        Screen.__init__(self, session)
        self.skinName = skin_name
        self._initBase()
        if hasattr(self, "onClose"):
            self.onClose.append(self._cancelBackgroundQueries)
        settings.init_config()
        self._cfgmod = settings._cfgmod()
        self._sect = settings.section()
        if self._cfgmod is None or self._sect is None:
            raise RuntimeError("Brak modułu konfiguracji Enigmy2")
        self._busy = False
        self._sample = 0
        self._layout_sig = None
        self._keys = []
        self._sel = None
        self._src = settings.load_source() if self.page == "S5" else None
        self._rows = page_rows(self.page)
        self._els = {}           # klucz -> element pokazywany w liscie
        self._real = {}          # klucz -> element configu zapisywany przez ten ekran
        self._locked_suffix = None
        self._build_elements()
        self._snapshot = self._values()
        buttons = (_st("PAGE_BUTTONS", {}) or {}).get(self.page, ("Anuluj", "Zapisz", "", ""))
        self["description"] = StaticText("")
        self["status"] = Label("")
        if top:
            self["top"] = Label(_st("ADVANCED_BANNER") if self.page == "S14" else
                                _st("EXPERIMENTAL_BANNER") if self.page == "SX" else "")
        self["key_red"] = StaticText(buttons[0])
        self["key_green"] = StaticText(buttons[1])
        self["key_yellow"] = StaticText(buttons[2])
        self["key_blue"] = StaticText(buttons[3])
        self._blue_restores = buttons[3] == "Przywróć domyślne"
        lst = []
        try:
            ConfigListScreen.__init__(self, lst, session=session, on_change=self._entryChanged)
        except TypeError:
            ConfigListScreen.__init__(self, lst, session=session)
        if hasattr(self, "onChangedEntry") and self._entryChanged not in self.onChangedEntry:
            self.onChangedEntry.append(self._entryChanged)
        self["actions"] = action_map({
            "cancel": self.keyCancel,
            "red": self.keyCancel,
            "green": self.keySave,
            "yellow": self.keyYellow,
            "blue": self.keyBlue,
            "info": self.keyInfo,
        }, setup=True, prio=-2)
        self.setTitle((_st("PAGE_TITLES", {}) or {}).get(self.page, PRODUCT))
        self._buildList()
        try:
            self["config"].onSelectionChanged.append(self._updateDescription)
        except Exception:  # noqa: BLE001
            pass
        self.onLayoutFinish.append(self._updateDescription)
        if self.page == "S11":
            self._updateExample()

    # ------------------------------------------------------------------ elementy
    def _selection(self):
        if self._sel is None:
            self._sel = load_selection()
        return self._sel

    def _ro(self, text):
        """Wiersz "›" albo tylko do odczytu: ConfigSelection z jedna wartoscia."""
        return self._cfgmod.NoSave(self._cfgmod.ConfigSelection(choices=[("v", text or " ")], default="v"))

    def _selectEl(self, choices, value, default=None):
        keys = [str(k) for k, _l in choices]
        dflt = default if default in keys else keys[0]
        el = self._cfgmod.NoSave(self._cfgmod.ConfigSelection(choices=[(str(k), l) for k, l in choices],
                                                              default=dflt))
        el.value = str(value) if str(value) in keys else dflt
        return el

    def _textEl(self, value, cls=None):
        cm = self._cfgmod
        el = cm.NoSave((cls or cm.ConfigText)(default=value or "", fixed_size=False))
        el.value = value or ""
        return el

    def _build_elements(self):
        for key, kind, target, _cond in self._rows:
            el = None
            if kind == "hdr":
                continue
            if kind == "sub":
                el = self._ro(self._summary(target))
            elif kind == "ui":
                el = self._uiElement(key)
            elif kind == "sel":
                fav = self._selection().favourites
                if key == "fav_on":
                    labels = (_st("BOOL_LABELS", {}) or {}).get("fav_on", {True: "włączony", False: "wyłączony"})
                    el = self._selectEl([("1", labels[True]), ("0", labels[False])], "1" if fav.on else "0", "0")
                elif key == "fav_name":
                    el = self._textEl(fav.name or "Ulubione")
                elif key == "fav_position":
                    el = self._selectEl((_st("CHOICES", {}) or {}).get("fav_position") or
                                        [("top", "na początku"), ("bottom", "na końcu")], fav.position, "top")
            elif kind == "ro":
                el = self._ro(self._readonly(key))
            elif key == "picons_path":
                real = getattr(self._sect, key, None)
                if real is not None:
                    self._real[key] = real
                    el = self._selectEl(self._picon_choices(real.value), real.value, real.value)
            else:
                el = getattr(self._sect, key, None)
                if el is not None:
                    self._real[key] = el
            if el is not None:
                self._els[key] = el
        if "show_quality_suffix" in self._els:
            self._locked_suffix = self._ro(_st("QUALITY_SUFFIX_LOCKED", "Tak (wymagane przy wszystkich wersjach)"))

    def _uiElement(self, key):
        cm = self._cfgmod
        if key == "source_link":
            return _mark_secret(self._textEl(self._src.link, _keyboard_only_class(cm.ConfigText, True)), "link")
        if key == "source_username":
            return _mark_secret(self._textEl(self._src.username, _keyboard_only_class(cm.ConfigText)), "secret")
        if key == "source_password":
            return _mark_secret(self._textEl(self._src.password, _keyboard_only_class(cm.ConfigPassword)), "secret")
        if key == "auto_update_ui":
            s = self._sect
            for name in _AUTO_KEYS:
                if getattr(s, name, None) is not None:
                    self._real[name] = getattr(s, name)
            value = settings.auto_update_ui_value(getattr(getattr(s, "auto_update", None), "value", False),
                                                  getattr(getattr(s, "auto_mode", None), "value", "time"),
                                                  getattr(getattr(s, "auto_interval_h", None), "value", 24))
            return self._selectEl(settings.CHOICES["auto_update_ui"], value, "off")
        return None

    def _readonly(self, key):
        state = settings.load_state()
        if key == "account_status":
            return account_summary(state.get("account")) if state.get("account") else \
                _st("ACCOUNT_NOT_CHECKED", "nie sprawdzano")
        if key == "epg_coverage":
            cov = coverage_of(state)
            if not cov:
                return _st("EPG_COVERAGE_NOT_CHECKED", "jeszcze nie sprawdzano")
            return _st("EPG_COVERAGE_FMT") % cov
        return ""

    def _picon_choices(self, current):
        dirs = []
        for d in _st("PICON_DIRS", []) or []:
            mount = "/".join(d.split("/")[:3]) if d.startswith("/media/") else d
            if not d.startswith("/media/") or compat.media_mounted(mount):
                dirs.append(d)
        if current and current not in dirs:
            dirs.insert(0, current)
        return [(d, d) for d in dirs] + [(OTHER_DIR, _st("PICON_DIR_OTHER", "Inny…"))]

    def _summary(self, target):
        sel = self._selection
        smod = _selection_mod()
        try:
            if target == "S5":
                src = settings.load_source()
                return settings.host_from_link(src.link) or _st("NO_LINK_SUMMARY", "brak linku")
            if target in ("S2:live", "S2:thematic"):
                if target == "S2:thematic" or layout_is_thematic():
                    return smod.count_summary(sel().thematic)
                return smod.count_summary(sel().live) if sel().live.items else "do wyboru"
            if target in ("S2:vod", "S2:series"):
                group = sel().vod if target == "S2:vod" else sel().series
                return smod.count_summary(group) if group.items else "do wyboru"
            if target == "S7":
                return smod.regional_summary(sel().regional)
            if target in ("S8", "S8a"):
                keys = [cfg for cfg, _src in (_st("EPG_SOURCES", []) or [])] or ["epg_main", "epg_backup"]
                n = sum(1 for k in keys if self._get(k))
                if target == "S8a":
                    return "%d z %d" % (n, len(keys))
                if not self._get("epg_enabled"):
                    return "wyłączony"
                return "włączony, %s" % count_word(n, "źródło", "źródła", "źródeł")
            if target == "S9":
                return media_bouquets_summary(self._get("vod_enabled"), self._get("series_enabled"), sel())
            if target == "S10a":
                return settings.choice_label("bouquet_layout", self._get("bouquet_layout") or "provider")
            if target == "S10c":
                order = str(self._get("quality_order") or "").replace(",", " > ")
                return order.replace("UHD", "4K") if order else ""
            if target == "S10u":
                return "podgląd przed zapisem: %s" % ("tak" if self._get("preview_before_apply") else "nie")
            if target == "S11":
                return strip_summary(settings.get_options())
            if target == "S12":
                return smod.favourites_summary(sel().favourites)
            if target == "S12a":
                return smod.channels_word(len(sel().favourites.keys))
            if target == "S13":
                return "włączone" if self._get("picons_enabled") else "wyłączone"
            if target == "S22":
                return watchdog_summary(self._get("watchdog_enabled"), self._get("watchdog_seconds"),
                                        self._get("watchdog_first_delay"))
            if target == "SX":
                from . import experimental
                return experimental.summary()
        except Exception as exc:  # noqa: BLE001
            _log.debug("Podsumowanie %s: %s", target, _err_text(exc))
        return ""

    def _get(self, key):
        """Biezaca wartosc (z ekranu, a gdy klucza tu nie ma - z configu) dla warunkow widocznosci."""
        if key == "link_is_panel":
            el = self._els.get("source_link")
            return link_needs_login(el.value if el is not None else "")
        el = self._els.get(key)
        if el is None:
            el = getattr(self._sect, key, None)
        if el is None:
            return None
        value = el.value
        if key == "fav_on":
            return value == "1"
        return value

    def _values(self) -> dict:
        out = {}
        for key, el in list(self._els.items()) + [("_real_" + k, e) for k, e in self._real.items()]:
            try:
                out[key] = _copy(el.value)
            except Exception:  # noqa: BLE001
                continue
        return out

    # ------------------------------------------------------------------ lista
    def _visible(self, cond) -> bool:
        try:
            return settings.row_visible(cond, self._get)
        except Exception:  # noqa: BLE001
            return True

    def _entries(self):
        entries, keys = [], []
        for key, kind, _target, cond in self._rows:
            if not self._visible(cond):
                continue
            if kind == "hdr":
                entries.append(getConfigListEntry(label_of(key)))
                keys.append(None)
                continue
            el = self._els.get(key)
            if el is None:
                continue
            if key == "show_quality_suffix" and self._get("quality_pref") == "keep_all":
                el = self._locked_suffix
            label = label_of(key)
            desc = description_of(key)
            if kind == "sub":
                if not label.rstrip().endswith("›"):
                    label = label.rstrip() + " ›"
                desc = open_hint(desc)
            entries.append(getConfigListEntry(label, el, desc))
            keys.append(key)
        return entries, keys

    def _buildList(self, force=False):
        entries, keys = self._entries()
        sig = tuple(keys) + (self._get("quality_pref") == "keep_all",)
        if sig == self._layout_sig and not force:
            return
        cur_key = self._currentKey()
        self._layout_sig = sig
        self._keys = keys
        self["config"].list = entries
        if cur_key is not None and cur_key in keys:
            try:
                self["config"].setCurrentIndex(keys.index(cur_key))
            except Exception:  # noqa: BLE001
                pass

    def _currentKey(self):
        try:
            cur = self["config"].getCurrent()
        except Exception:  # noqa: BLE001
            return None
        if not cur or len(cur) < 2:
            return None
        for key, el in self._els.items():
            if el is cur[1]:
                return key
        if self._locked_suffix is not None and self._locked_suffix is cur[1]:
            return "show_quality_suffix"
        return None

    def _row(self, key):
        for row in self._rows:
            if row[0] == key:
                return row
        return (key, "", "", "")

    def _refreshSummaries(self):
        self._sel = None
        for key, kind, target, _cond in self._rows:
            if key not in self._els:
                continue
            if kind == "sub":
                text = self._summary(target)
            elif kind == "ro":
                text = self._readonly(key)
            else:
                continue
            try:
                _set_choices(self._els[key], [("v", text or " ")], default="v")
            except Exception:  # noqa: BLE001
                self._els[key] = self._ro(text)
        self._buildList(force=True)
        self._updateDescription()

    # ------------------------------------------------------------------ zdarzenia
    # strzalki na "Gdzie zapisywać logo": "Inny…" (ostatnia opcja) jest przeskakiwany, LocationBox tylko z OK/MENU
    def _arrow(self, name, direction):
        self._piconArrow = direction if self._currentKey() == "picons_path" else None
        try:
            _native(self, name)
        finally:
            self._piconArrow = None

    def keyLeft(self):
        self._arrow("keyLeft", "left")

    def keyRight(self):
        self._arrow("keyRight", "right")

    def keyLast(self):
        self._arrow("keyLast", "last")

    def _skipOtherDir(self, direction):
        el = self._els["picons_path"]
        try:
            keys = list(el.getChoices())
        except Exception:  # noqa: BLE001
            keys = [c[0] if isinstance(c, (tuple, list)) else c for c in (getattr(el, "choices", None) or [])]
        dirs = [str(c) for c in keys if str(c) != OTHER_DIR]
        if not dirs:
            return
        # "Inny…" jest ostatni: PRAWO z ostatniego katalogu -> zawiniecie na pierwszy; LEWO z pierwszego -> ostatni
        el.value = dirs[0] if direction == "right" else dirs[-1]

    def _entryChanged(self):
        key = self._currentKey()
        if key == "picons_path" and self._els["picons_path"].value == OTHER_DIR:
            if getattr(self, "_piconArrow", None):
                self._skipOtherDir(self._piconArrow)
            else:
                self._pickDirectory()
        elif key in ("vod_enabled", "series_enabled") and self._get(key):
            group = self._selection().vod if key == "vod_enabled" else self._selection().series
            if not any(it.on for it in group.items):
                self._openTarget("S2:vod" if key == "vod_enabled" else "S2:series")
        self._buildList()
        self._updateDescription()
        if self.page == "S11" and key in _NAME_KEYS:
            self._updateExample()

    def _updateDescription(self):
        try:
            cur = self["config"].getCurrent()
        except Exception:  # noqa: BLE001
            cur = None
        self["description"].setText(cur[2] if cur and len(cur) > 2 else "")

    def _pickDirectory(self):
        real = self._real.get("picons_path")
        start = real.value if real is not None else "/media/hdd/picon"
        el = self._els["picons_path"]

        def done(path=None):
            self._modal -= 1
            target = (path or "").rstrip("/") or start
            _set_choices(el, self._picon_choices(target), default=target)
            el.value = target
            self._buildList(force=True)

        self._modal += 1
        uisafe.open_screen(self.session, done, LocationBox, text=label_of("picons_path"),
                                      currDir=start if os.path.isdir(start) else "/media/")

    # ------------------------------------------------------------------ OK / MENU / TEXT
    def _isHeader(self):
        try:
            cur = self["config"].getCurrent()
        except Exception:  # noqa: BLE001
            return True
        return not cur or len(cur) < 2

    def keySelect(self):
        if self._isHeader() or self._busy:       # w trakcie zapisu/testu w tle nie otwieramy dialogow
            return
        key = self._currentKey()
        kind = self._row(key)[1]
        if kind == "sub":
            self._openTarget(self._row(key)[2])
            return
        if kind == "ro" or (key == "show_quality_suffix" and self._get("quality_pref") == "keep_all"):
            self.keyInfo()
            return
        if self._editText(key):
            return
        _native(self, "keySelect")

    def _editText(self, key) -> bool:
        """Pole bez edycji w wierszu: VirtualKeyBoard z biezaca wartoscia. False = to nie takie pole."""
        el = self._els.get(key)
        if el is None or not getattr(el, "plmaker_keyboard_only", False):
            return False

        def done(text=None):
            if text is None or self._closedFlag:
                return
            el.value = text if key == "source_password" else str(text).strip()
            self._buildList(force=True)
            self._updateDescription()

        self._keyboard(label_of(key), el.value or "", done)
        return True

    def keyOK(self):
        self.keySelect()

    def getCurrentValue(self):
        """Wyswietlacz dekodera (SetupSummary): bez jawnego linku, loginu i hasla."""
        return summary_value(self["config"])

    def keyMenu(self):
        if self._isHeader() or self._busy:
            return
        key = self._currentKey()
        kind = self._row(key)[1]
        if kind == "sub":
            self._openTarget(self._row(key)[2])
            return
        if kind == "ro":
            return
        _native(self, "keyMenu")

    def keyText(self):
        if self._isHeader() or self._busy or self._row(self._currentKey())[1] in ("sub", "ro"):
            return
        if self._editText(self._currentKey()):
            return
        _native(self, "keyText")

    def _openTarget(self, target):
        if target in PAGE_IDS:
            open_page(self, target, self.ctx, lambda *a: self._refreshSummaries())
        elif target in LIST_TARGETS:
            open_list(self, target, lambda res: self._listClosed(target, res))

    def _listClosed(self, target, res):
        if target == "S8a" and res is not None:
            # S8a zapisuje zrodla (i ewentualnie wylaczenie programu TV) od razu. Migawke aktualizujemy tylko dla
            # kluczy faktycznie zapisanych - niezapisana zmiana "Program TV" na tym ekranie musi dalej pytac o zapis.
            saved = ["epg_main", "epg_backup", "epg_provider", "epg_ovh", "epg_openepg1", "epg_openepg2",
                     "epg_order"]
            if (getattr(res, "extra", None) or {}).get("epg_off"):
                saved.append("epg_enabled")
            for key in saved:
                if key in self._els:
                    self._snapshot[key] = _copy(self._els[key].value)
                    self._snapshot["_real_" + key] = _copy(self._els[key].value)
        self._refreshSummaries()

    # ------------------------------------------------------------------ INFO / zolty / niebieski
    def keyInfo(self):
        key = self._currentKey()
        if self.page == "S8":
            self._missingEpg()
            return
        helptext = (_st("PAGE_HELP", {}) or {}).get(self.page, "")
        if key is None or self.page in ("S11", "S12"):
            if helptext:
                self._message(helptext, "info")
            return
        text = "%s\n\n%s" % (label_of(key).replace("›", "").strip(), description_of(key))
        if helptext:
            text += "\n\n" + helptext
        self._message(text, "info")

    def _missingEpg(self):
        state = settings.load_state()
        cov = coverage_of(state)
        if not cov:
            self._message("Pokrycie programem TV pojawi się po pierwszej aktualizacji.", "info")
            return
        missing = missing_epg_channels(state, load_index())
        note = ("\nBez programu z założenia (24/7, VOD, wydarzenia): %d – nie liczone." % cov["expected"]
                if cov.get("expected") else "")
        if not missing:
            self._message("Wszystkie kanały mają program TV." + note, "info")
            return

        def picked(value):
            if value:
                _lists().assign_epg(self.session, value[1], value[0],
                                    lambda *a: self._refreshSummaries())

        self._choose("Kanały bez programu (%d)" % len(missing), [(n, (n, k)) for n, k in missing[:200]], picked,
                     text="OK na kanale – przypisz program TV ręcznie." + note)

    def keyYellow(self):
        if self._busy:
            return
        if self.page == "S5":
            self._test()
        elif self.page == "S8":
            self._epgNow()
        elif self.page == "S11":
            self._sample += 1
            self._updateExample()

    def keyBlue(self):
        if self._busy:
            return
        if self.page == "S5":
            self._loadFromFile()
            return
        if not self._blue_restores:
            return
        questions = _st("RESET_QUESTIONS", {}) or {}
        self._ask(questions.get(self.page, _st("RESET_QUESTION_DEFAULT")), self._restoreDefaults, default=False)

    def _restoreDefaults(self, yes):
        if not yes:
            return
        keys = (_st("RESET_KEYS", {}) or {}).get(self.page, ())
        for key in keys:
            if key in _AUTO_KEYS:
                el = self._els.get("auto_update_ui")
                if el is not None:
                    s = self._sect
                    el.value = settings.auto_update_ui_value(
                        getattr(getattr(s, "auto_update", None), "default", False),
                        getattr(getattr(s, "auto_mode", None), "default", "time"),
                        getattr(getattr(s, "auto_interval_h", None), "default", 24))
                continue
            el = self._els.get(key)
            if el is None:
                continue
            try:
                if key == "picons_path":
                    default = self._real[key].default
                    _set_choices(el, self._picon_choices(default), default=default)
                    el.value = default
                else:
                    el.value = _copy(el.default)
            except Exception as exc:  # noqa: BLE001
                _log.debug("Domyslna %s: %s", key, _err_text(exc))
        self._buildList(force=True)
        self._updateDescription()
        if self.page == "S11":
            self._updateExample()

    def _epgNow(self):
        try:   # EPGImport startuje w watku GUI (timery Enigmy)
            from . import epg
            if not epg.import_status()[0]:   # trwajacy import: samo okno postepu, bez drugiego importu
                epg.trigger_import(retry_if_running=False)
        except Exception as exc:  # noqa: BLE001
            self._message("Nie udało się uruchomić pobierania programu TV:\n%s" % _err_text(exc), "error")
            return
        uisafe.open_screen(self.session, None, PLMakerEpgProgress)

    # ------------------------------------------------------------------ S5 dostawca
    def _currentSource(self) -> SourceConfig:
        link = (self._get("source_link") or "").strip()
        if link_needs_login(link):
            user, pw = (self._get("source_username") or "").strip(), self._get("source_password") or ""
        else:
            user, pw = "", ""
        return SourceConfig(link=link, username=user, password=pw, name=settings.host_from_link(link) or "IPTV")

    def _test(self):
        src = self._currentSource()
        if not src.link:
            self._message("Najpierw wpisz link do listy.", "warning")
            return
        self._busy = True
        self["status"].setText("Sprawdzam połączenie… (EXIT – przerwij)")
        ev = threading.Event()
        self._testEvent = ev
        self._trackQuery(ev)
        compat.run_in_thread(connection_test, src, settings.get_options(), cancel=ev,
                             on_done=lambda res: self._tested(res, ev),
                             on_error=lambda exc: self._tested({"ok": False, "text": TEST_TEXTS["network"]}, ev))

    def _tested(self, res, ev=None):
        if ev is not None and ev.is_set():
            return                      # przerwany (EXIT/Zielony) albo ekran zamkniety - wynik nieaktualny
        self._testEvent = None
        if ev is not None:
            ev.set()                    # zakonczony - _trackQuery moze go zapomniec
        self._busy = False
        if self._closedFlag:
            return
        self["status"].setText("")
        res = res or {}
        if res.get("account"):
            saved = settings.load_source()
            if (saved.link or "").strip() == self._currentSource().link:
                try:
                    state = settings.load_state()
                    state["account"] = res["account"]
                    settings.save_state(state)
                except Exception as exc:  # noqa: BLE001
                    _log.debug("Stan konta: %s", _err_text(exc))
            el = self._els.get("account_status")
            if el is not None:
                try:
                    _set_choices(el, [("v", account_summary(res["account"]))], default="v")
                except Exception:  # noqa: BLE001
                    pass
                self._buildList(force=True)
        self._message(res.get("text") or TEST_TEXTS["network"], "info" if res.get("ok") else "error")

    def _loadFromFile(self):
        self._busy = True
        self["status"].setText("Szukam pliku z linkiem…")
        compat.run_in_thread(find_links, on_done=self._linksFound, on_error=lambda exc: self._linksFound([]))

    def _linksFound(self, found):
        self._busy = False
        if self._closedFlag:
            return
        self["status"].setText("")
        load_link_from(self, found, self._setLink)

    def _setLink(self, link):
        el = self._els.get("source_link")
        if not link or el is None:
            return
        el.value = link
        self._buildList(force=True)
        self._updateDescription()

    # ------------------------------------------------------------------ S11 przyklad
    def _name_options(self):
        opts = settings.get_options()
        for key in _NAME_KEYS:
            el = self._els.get(key)
            if el is None:
                continue
            value = el.value
            if key in ("name_strip_start", "name_strip_end"):
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    value = 0
            try:
                setattr(opts, key, value)
            except Exception:  # noqa: BLE001
                pass
        return opts

    def _updateExample(self):
        if "top" not in self:
            return
        try:
            index, samples, raws = self._nameData()
            self["top"].setText(name_example_text(self._name_options(), index, self._sample,
                                                  samples=samples, raws=raws))
        except Exception as exc:  # noqa: BLE001
            self["top"].setText("Przykład niedostępny: %s" % _err_text(exc))

    def _nameData(self):
        """(indeks, probki, nazwy do licznika) dla S11 - wczytane raz na ekran: json.loads calego
        channels_index.json i selection.json przy kazdym kroku strzalka zamrazaly obraz na dekoderze."""
        data = getattr(self, "_nameCache", None)
        if data is None:
            index = load_index()
            raws = [c.get("raw") for c in index_channels(index)[:1500] if c.get("raw")]
            data = self._nameCache = (index, name_samples(index), raws)
        return data

    # ------------------------------------------------------------------ zapis / wyjscie
    def _changed(self) -> bool:
        now = self._values()
        return any(now.get(k) != v for k, v in self._snapshot.items())

    def _abortTest(self) -> bool:
        """EXIT/Zielony w trakcie „Sprawdź”: przerwij test polaczenia (cancel w HttpClient) i odblokuj ekran."""
        ev = getattr(self, "_testEvent", None)
        if not self._busy or ev is None or ev.is_set():
            return False
        ev.set()
        self._testEvent = None
        self._busy = False
        try:
            self["status"].setText("")
        except Exception:  # noqa: BLE001
            pass
        _log.info("Test polaczenia przerwany przez uzytkownika")
        return True

    def keyCancel(self):
        self._abortTest()
        if self._busy:
            return
        if not self._changed():
            self.close(False)
            return

        def answer(value):
            if value == "save":
                self.keySave()
            elif value == "discard":
                self._discard()
                self.close(False)

        self._choose(_st("SAVE_CHANGES_QUESTION", "Zapisać zmiany?"),
                     [("Tak", "save"), ("Nie", "discard"), ("Anuluj", "stay")], answer)

    def _discard(self):
        for key, el in list(self._els.items()) + [("_real_" + k, e) for k, e in self._real.items()]:
            if key in self._snapshot:
                try:
                    el.value = _copy(self._snapshot[key])
                except Exception:  # noqa: BLE001
                    continue

    def keySave(self):
        self._abortTest()
        if self._busy:
            return
        self._checks = [self._checkLink, self._checkLayout, self._checkNames]
        self._nextCheck(True)

    def _nextCheck(self, ok):
        if not ok:
            return
        if not self._checks:
            self._commit()
            return
        self._checks.pop(0)(self._nextCheck)

    def _checkLink(self, cont):
        if self.page != "S5":
            cont(True)
            return
        src = self._currentSource()
        if src.link and not src.link.startswith("/") and not src.link.lower().startswith(("http://", "https://")):
            self._message(TEST_TEXTS["link"], "error")
            cont(False)
            return
        if src.link:
            try:
                from . import provider
                provider.detect_source(src.link, src.username, src.password)
            except Exception as exc:  # noqa: BLE001
                self._message("Nieprawidłowy link:\n%s" % _err_text(exc), "error")
                cont(False)
                return
        cont(True)

    def _checkLayout(self, cont):
        el = self._els.get("bouquet_layout")
        if el is None or self._snapshot.get("bouquet_layout") == el.value:
            cont(True)
            return
        self._ask(_st("LAYOUT_CHANGE_QUESTION"), cont, default=False)

    def _checkNames(self, cont):
        if self.page != "S11" or not any(self._snapshot.get(k) != _copy(self._els[k].value)
                                         for k in _NAME_KEYS if k in self._els):
            cont(True)
            return
        index, _samples, raws = self._nameData()
        if names_too_short(self._name_options(), index, raws=raws):
            self._ask(_st("NAMES_TOO_SHORT_QUESTION", "Część nazw będzie pusta lub jednoliterowa. Zapisać mimo "
                                                      "to?"), cont, default=False)
            return
        cont(True)

    def _commit(self):
        layout_changed = "bouquet_layout" in self._els and \
            self._snapshot.get("bouquet_layout") != self._els["bouquet_layout"].value
        to_save = []
        try:
            for key, kind, _target, _cond in self._rows:
                if key == "auto_update_ui" and key in self._els:
                    for name, value in settings.auto_update_from_ui(self._els[key].value).items():
                        el = self._real.get(name)
                        if el is None:
                            continue
                        el.value = str(value) if isinstance(el.default, str) else value
                        to_save.append(el)
                elif key == "picons_path" and key in self._els:
                    if self._els[key].value != OTHER_DIR:
                        self._real[key].value = self._els[key].value
                    to_save.append(self._real[key])
                elif kind == "cfg" and key in self._real:
                    to_save.append(self._real[key])
            if layout_changed and getattr(self._sect, "layout_asked", None) is not None:
                self._sect.layout_asked.value = True          # S20 nie jest juz potrzebne
                to_save.append(self._sect.layout_asked)
            commit_elements(to_save)
            if any(kind == "sel" for _k, kind, _t, _c in self._rows):
                sel = load_selection()       # swiezy odczyt: S2/S12 i aktualizacja w tle mogly zmienic plik
                fav = sel.favourites
                fav.on = bool(self._get("fav_on"))
                fav.name = (self._get("fav_name") or "").strip() or "Ulubione"
                fav.position = self._get("fav_position") or "top"
                save_selection(sel)
                self._sel = sel
        except Exception as exc:  # noqa: BLE001
            self._message("Nie udało się zapisać ustawień:\n%s" % _err_text(exc), "error")
            return
        self._snapshot = self._values()
        if self.page == "S5":
            self._saveSource()
            return
        if layout_changed and settings.load_source().link:
            self._ask("Zapisano. Zaktualizować teraz, żeby zobaczyć nowy układ?",
                      lambda yes: run_update(self, "manual", force_preview=True,
                                             on_finished=lambda *a: self.close(True)) if yes else self.close(True),
                      default=True)
            return
        self.close(True)

    def _saveSource(self):
        src = self._currentSource()
        old = settings.load_source()
        if (src.link, src.username, src.password) == (old.link, old.username, old.password):
            self.close(True)
            return
        self._busy = True
        self["status"].setText("Zapisywanie…")
        compat.run_in_thread(settings.save_source, src, on_done=self._sourceSaved, on_error=self._sourceFailed)

    def _sourceSaved(self, *args):
        self._busy = False
        self._closeSafely(True)

    def _sourceFailed(self, exc):
        self._busy = False
        if self._closedFlag:
            return
        self["status"].setText("")
        self._message("Nie udało się zapisać danych źródła:\n%s" % _err_text(exc), "error")


class PLMakerSettings(PLMakerSetupPage):
    """Zgodnosc z 1.0: pierwszy ekran ustawien (S4)."""

    def __init__(self, session, ctx=None):
        PLMakerSetupPage.__init__(self, session, "S4", ctx)


def load_link_from(owner, found, on_link):
    """Niebieski 'Wczytaj z pliku' (S5, kreator krok 1): ChoiceBox zrodel, potem linkow (zamaskowanych);
    po wczytaniu z plmaker_link.txt pytanie o usuniecie pliku (domyslnie Tak)."""
    if not found:
        owner._message("Nie znaleziono pliku z linkiem. Wgraj plik %s do katalogu /tmp (np. przez FTP albo "
                       "OpenWebif) i spróbuj ponownie." % LINK_FILE_NAME, "info")
        return

    def chosen_link(path, link):
        if not link:
            return
        on_link(link)
        if path.endswith(LINK_FILE_NAME):
            def remove(yes):
                if yes:
                    try:
                        compat.remove_file(compat.path(path))
                    except Exception as exc:  # noqa: BLE001
                        _log.warning("Usuniecie pliku z linkiem: %s", _err_text(exc))
            owner._ask("Usunąć plik z linkiem?", remove, default=True)

    def chosen_source(value):
        if value is None:
            return
        label, path, links = value
        if len(links) == 1:
            chosen_link(path, links[0])
            return
        owner._choose(label, [(mask_link_display(lnk), lnk) for lnk in links], lambda lnk: chosen_link(path, lnk))

    if len(found) == 1 and len(found[0][2]) == 1:
        chosen_source(found[0])
        return
    owner._choose("Skąd wczytać link?", [(label, (label, path, links)) for label, path, links in found],
                  chosen_source)


# ---------------------------------------------------------------------------
# S11: przyklad nazw
# ---------------------------------------------------------------------------
FALLBACK_SAMPLE = "PL TVN 24 HD"


def name_samples(index: Optional[dict], sel=None) -> List[str]:
    """3 pierwsze kanaly pierwszego zaznaczonego bukietu + do 10 probek (VIP, jakosc, regionalna, PPV)."""
    chans = index_channels(index)
    if not chans:
        return [FALLBACK_SAMPLE]
    sel = sel or load_selection()
    first = None
    for it in getattr(sel.live, "items", []) or []:
        if it.on and not it.missing_since:
            first = it.id
            break
    out = []
    for ch in chans:
        if first is not None and str(ch.get("cat")) != str(first):
            continue
        raw = ch.get("raw")
        if raw and raw not in out:
            out.append(raw)
        if len(out) >= 3:
            break
    picks = [
        lambda r: "VIP" in r.upper(),
        lambda r: re.search(r"\b(FHD|UHD|4K|HEVC)\b", r.upper()) is not None,
        lambda r: "TVP3" in r.upper().replace(" ", ""),
        lambda r: "PPV" in r.upper(),
        lambda r: "RAW" in r.upper(),
        lambda r: "◉" in r,
        lambda r: r.upper().startswith(("PL|", "PL:", "|PL|")),
    ]
    for test in picks:
        for ch in chans:
            raw = ch.get("raw") or ""
            if raw and raw not in out and test(raw):
                out.append(raw)
                break
    for ch in chans:
        if len(out) >= 10:
            break
        raw = ch.get("raw") or ""
        if raw and raw not in out:
            out.append(raw)
    return out[:10] or [FALLBACK_SAMPLE]


def _example(raw: str, opts) -> str:
    c = _cleaner()
    fn = getattr(c, "name_example", None) if c else None
    if not callable(fn):
        return raw
    try:
        return fn(raw, opts) or ""
    except Exception as exc:  # noqa: BLE001
        _log.debug("name_example: %s", _err_text(exc))
        return raw


def names_too_short(opts, index: Optional[dict], limit: int = 1500, raws=None) -> bool:
    if raws is None:
        raws = [c.get("raw") for c in index_channels(index)[:limit] if c.get("raw")]
    raws = raws or [FALLBACK_SAMPLE]
    return any(len(_example(r, opts).strip()) < 2 for r in raws)


def name_example_text(opts, index: Optional[dict], sample: int = 0, limit: int = 1500,
                      samples=None, raws=None) -> str:
    """Tekst nad lista S11: 3 przyklady 'surowa → wynik' i licznik zmienionych nazw (samples/raws: gotowe
    z ekranu, bez ponownego czytania indeksu i wyboru)."""
    if samples is None:
        samples = name_samples(index)
    n = len(samples)
    start = (sample * 3) % n if n > 3 else 0
    shown = [samples[(start + i) % n] for i in range(min(3, n))]
    lines = ["Przykład z Twojej listy:"]
    for raw in shown:
        res = _example(raw, opts)
        warn = " – za dużo ucięte!" if len(res.strip()) < 2 else ""
        lines.append("%s  →  %s%s" % (raw, res, warn))
    if raws is None:
        raws = [c.get("raw") for c in index_channels(index)[:limit] if c.get("raw")]
    if raws:
        changed = sum(1 for r in raws if _example(r, opts) != r)
        lines.append("Zmieni się %d z %d nazw." % (changed, len(raws)))
    return log.mask("\n".join(lines))


# ---------------------------------------------------------------------------
# Lista grup ("Ustawienia → Więcej opcji"): kazdy wiersz otwiera podmenu
# ---------------------------------------------------------------------------
GROUP_HINT = "Wybierz grupę i naciśnij OK"
OPEN_PREFIX = "OK – otwórz: "
SUBMENU_MARK = "›"


def open_hint(desc: str) -> str:
    """Pasek pomocy wiersza z podmenu: zawsze zaczyna sie od 'OK – otwórz: '."""
    desc = (desc or "").strip()
    if desc.startswith(OPEN_PREFIX):
        return desc
    return OPEN_PREFIX + (desc[:1].lower() + desc[1:] if desc else "podmenu.")


def is_group_page(page_id: str) -> bool:
    """Strona zlozona wylacznie z wierszy podmenu ("›") - rysowana jako lista grup, nie ConfigList."""
    rows = page_rows(page_id) if page_id in PAGE_IDS else []
    return bool(rows) and all(r[1] == "sub" for r in rows)


def group_label(key: str) -> str:
    """Etykieta bez koncowego '›' (strzalka jest osobna kolumna przy prawej krawedzi)."""
    return label_of(key).rstrip().rstrip(SUBMENU_MARK).rstrip()


def group_entry(index: int, label: str, value: str, width: int = GROUP_W, height: int = GROUP_ROW_H,
                scale: float = 1.0) -> list:
    """Wiersz MultiContent: etykieta (lewo), wartosc (szara, do prawej), '›' (skrajnie z prawej). Wszystkie
    trzy teksty maja TE SAME y=0 i wysokosc wiersza oraz valign=center - wartosc stoi dokladnie na linii
    swojej etykiety (bez osobnej kolumny ConfigList)."""
    def sc(v):
        return int(round(v * scale))

    arrow_w, value_w, pad = 40, 620, 15
    label_w = width - pad - arrow_w - value_w - 30
    left = RT_HALIGN_LEFT | RT_VALIGN_CENTER
    right = RT_HALIGN_RIGHT | RT_VALIGN_CENTER
    return [(index,),
            MultiContentEntryText(pos=(sc(pad), 0), size=(sc(label_w), sc(height)), font=0, flags=left,
                                  text=label),
            MultiContentEntryText(pos=(sc(pad + label_w + 10), 0), size=(sc(value_w), sc(height)), font=1,
                                  flags=right, text=value or "", color=0xC8C8C8, color_sel=0xFFFFFF),
            MultiContentEntryText(pos=(sc(width - arrow_w - 10), 0), size=(sc(arrow_w), sc(height)), font=0,
                                  flags=right, text=SUBMENU_MARK)]


class PLMakerGroupPage(SafeScreen, Screen, _Base):
    """'Więcej opcji': lista grup. OK i zielony 'Otwórz' - podmenu; wartosc grupy w tej samej linii."""
    SKIN_FHD = _GROUPS_FHD
    SKIN_HD = _scale_skin(_GROUPS_FHD, _HD)

    def __init__(self, session, page_id="S10", ctx=None):
        self.skin = _pick_skin(PLMakerGroupPage)
        Screen.__init__(self, session)
        self.skinName = "PLMakerGroups"
        self._initBase()
        self.page = page_id if is_group_page(page_id) else "S10"
        self.ctx = ctx or SetupContext()
        settings.init_config()
        self._sect = settings.section()
        self._sel = None
        self._index = 0
        self._rows = [r for r in page_rows(self.page) if r[1] == "sub"]
        self._multi = _eListboxPythonMultiContent is not None
        self["list"] = MenuList([], False, content=_eListboxPythonMultiContent) if self._multi else MenuList([])
        self["description"] = Label("")
        self["status"] = Label("")
        self["key_red"] = StaticText("Wstecz")
        self["key_green"] = StaticText("Otwórz")
        self["key_yellow"] = StaticText("")         # puste = pasek ukryty (ConditionalShowHide)
        self["key_blue"] = StaticText("")
        self["actions"] = action_map({
            "ok": self.keyOpen, "green": self.keyOpen,
            "cancel": self.close, "red": self.close,
            "info": self.keyInfo,
            "up": lambda: self._move(-1), "down": lambda: self._move(1),
            "left": lambda: self._move(-len(self._rows)), "right": lambda: self._move(len(self._rows)),
            "pageUp": lambda: self._move(-len(self._rows)), "pageDown": lambda: self._move(len(self._rows)),
        }, prio=-1)
        self.setTitle("%s · %s" % ((_st("PAGE_TITLES", {}) or {}).get(self.page, PRODUCT), GROUP_HINT))
        self.onLayoutFinish.append(self._layoutFinished)
        self._render()

    # --- dane wierszy
    def _selection(self):
        if self._sel is None:
            self._sel = load_selection()
        return self._sel

    def _get(self, key):
        el = getattr(self._sect, key, None) if self._sect is not None else None
        return getattr(el, "value", None)

    def row_model(self) -> List[Tuple[str, str, str, str]]:
        """[(klucz, etykieta, wartosc, cel)] - jedna linia na grupe."""
        out = []
        for key, _kind, target, cond in self._rows:
            try:
                if not settings.row_visible(cond, self._get):
                    continue
            except Exception:  # noqa: BLE001
                pass
            out.append((key, group_label(key), PLMakerSetupPage._summary(self, target), target))
        return out

    def _layoutFinished(self):
        lst = self["list"]
        try:
            lst.enableAutoNavigation(False)
        except Exception:  # noqa: BLE001
            pass
        if self._multi:
            try:
                s = skin_fhd.factor()
                if _gFont is not None:
                    lst.l.setFont(0, _gFont("Regular", int(round(30 * s))))
                    lst.l.setFont(1, _gFont("Regular", int(round(30 * s))))   # te same metryki co etykieta
                lst.l.setItemHeight(int(round(GROUP_ROW_H * s)))
            except Exception as exc:  # noqa: BLE001
                _log.debug("Lista grup - czcionki: %s", _err_text(exc))
        self._render()

    def _render(self):
        self._model = self.row_model()
        if self._multi:
            s = skin_fhd.factor()
            entries = [group_entry(i, lbl, val, scale=s) for i, (_k, lbl, val, _t) in enumerate(self._model)]
        else:
            entries = [("%s   %s   %s" % (lbl, val, SUBMENU_MARK), k) for k, lbl, val, _t in self._model]
        self["list"].setList(entries)
        self._index = max(0, min(len(self._model) - 1, self._index)) if self._model else 0
        try:
            self["list"].moveToIndex(self._index)
        except Exception:  # noqa: BLE001
            pass
        self._updateDescription()

    def _current(self):
        try:
            got = self["list"].getSelectionIndex()
            if isinstance(got, int) and not isinstance(got, bool):
                self._index = got
        except Exception:  # noqa: BLE001
            pass
        if not self._model:
            return None
        return self._model[max(0, min(len(self._model) - 1, self._index))]

    def _move(self, delta):
        n = len(self._model)
        if not n:
            return
        cur = self._index
        self._index = (cur + delta) % n if abs(delta) == 1 else max(0, min(n - 1, cur + delta))
        try:
            self["list"].moveToIndex(self._index)
        except Exception:  # noqa: BLE001
            pass
        self._updateDescription()

    def select(self, key_prefix: str) -> bool:
        """Ustawia kursor na grupie o etykiecie zaczynajacej sie od key_prefix (testy, skroty)."""
        for i, row in enumerate(self._model):
            if row[1].startswith(key_prefix):
                self._index = i
                try:
                    self["list"].moveToIndex(i)
                except Exception:  # noqa: BLE001
                    pass
                self._updateDescription()
                return True
        return False

    def _updateDescription(self):
        row = self._current()
        self["description"].setText(open_hint(description_of(row[0])) if row else "")

    # --- klawisze
    def keyOpen(self):
        row = self._current()
        if row is None:
            return
        target = row[3]
        if target in PAGE_IDS:
            open_page(self, target, self.ctx, self._childClosed)
        elif target in LIST_TARGETS:
            open_list(self, target, lambda *a: self._childClosed())

    def keySelect(self):
        self.keyOpen()

    def keyCancel(self):
        self.close()

    def _childClosed(self, *args):
        if self._closedFlag:
            return
        self._sel = None
        self._render()

    def keyInfo(self):
        helptext = (_st("PAGE_HELP", {}) or {}).get(self.page, "")
        if helptext:
            self._message(helptext, "info")


# ---------------------------------------------------------------------------
# S17 Postep aktualizacji
# ---------------------------------------------------------------------------
class PLMakerEpgProgress(SafeScreen, Screen, _Base):
    """Postep pobierania programu TV przez EPGImport (dziala w tle; EXIT zamyka okno, import trwa dalej)."""
    SKIN_FHD = _PROGRESS_FHD
    SKIN_HD = _scale_skin(_PROGRESS_FHD, _HD)
    POLL_MS = 1000
    START_GRACE = 15          # s: EPGImport moze ruszyc z opoznieniem

    def __init__(self, session):
        self.skin = _pick_skin(PLMakerEpgProgress)
        Screen.__init__(self, session)
        self.skinName = "PLMakerProgress"
        self._initBase()
        self._ticks = 0
        self._seen_running = False
        self._finished = False
        self._total = 0           # najwieksza widziana liczba zrodel (kolejka + biezace)
        self["stage"] = Label("Pobieranie programu TV (EPG)")
        self["progress"] = ProgressBar()
        self["counter"] = Label("")
        self["text"] = Label("Uruchamianie...")
        self["key_red"] = StaticText("Zamknij")
        self["key_green"] = StaticText("")
        self["key_yellow"] = StaticText("")
        self["key_blue"] = StaticText("W tle")
        self["actions"] = action_map({"cancel": self.close, "red": self.close, "ok": self.close,
                                      "blue": self.keyBackground}, prio=-1)
        self.setTitle("Program TV")
        self._timer = self._newTimer(self._poll)
        # OpenATV Screen.applySkin robi exec() na wszystkim w onLayoutFinish, co nie jest metoda ekranu
        # (lambda -> TypeError 'exec() arg 1 must be a string...') - tylko metody powiazane
        self.onLayoutFinish.append(self._startPolling)

    def _startPolling(self):
        self._timer.start(self.POLL_MS, False)

    def keyBackground(self):
        """Import i tak trwa w EPGImport - okno tylko znika; koniec zglasza powiadomienie EPGImport."""
        if not self._finished:
            try:
                compat.add_popup("Program TV pobiera się w tle.", "info", 5)
            except Exception:  # noqa: BLE001
                pass
        self.close()

    def _setSourceProgress(self, left):
        """Pasek = ukonczone zrodla / wszystkie (EPGImport nie podaje postepu w obrebie zrodla)."""
        if left is None:
            return
        self._total = max(self._total, left + 1)
        done = self._total - (left + 1)
        try:
            self["progress"].setValue(int(done * 100 / self._total) if self._total else 0)
        except Exception:  # noqa: BLE001
            pass
        if self._total > 1:
            self["counter"].setText("źródło %d / %d  (%d:%02d)" % ((done + 1, self._total) + divmod(self._ticks, 60)))

    def _poll(self):
        from . import epg
        self._ticks += 1
        running, text = epg.import_status()
        if running:
            self._seen_running = True
            self["counter"].setText("%d:%02d" % divmod(self._ticks, 60))
            self["text"].setText((text or "Pobieranie...") + "\nNiebieski – pobieraj w tle.")
            self._setSourceProgress(epg.import_sources_left())
            return
        if self._seen_running or self._ticks >= self.START_GRACE:
            if not self._finished:
                self._finished = True
                self["stage"].setText("Program TV pobrany" if self._seen_running else "Program TV")
                self["text"].setText((text + "\n" if text else "") +
                                     ("Gotowe. Możesz zamknąć okno." if self._seen_running else
                                      "Import nie ruszył albo już się zakończył."))
                try:
                    self["progress"].setValue(100 if self._seen_running else 0)
                except Exception:  # noqa: BLE001
                    pass
                self._timer.stop()


class PLMakerProgress(SafeScreen, Screen, _Base):
    SKIN_FHD = _PROGRESS_FHD
    SKIN_HD = _scale_skin(_PROGRESS_FHD, _HD)

    def __init__(self, session, request, apply_staged=False, media=False):
        """media=True: "Aktualizuj filmy i seriale" (worker.start_media) - wynik: worker.media_summary_text."""
        self.skin = _pick_skin(PLMakerProgress)
        Screen.__init__(self, session)
        self.skinName = "PLMakerProgress"
        self._initBase()
        self.request = request
        self._apply_staged = bool(apply_staged)
        self._media = bool(media)
        self._done = False
        self._cancelling = False
        self._background = False
        self._result = None
        self._closePending = False
        self._closeTimer = None
        self._can_background = self._apply_staged or bool(request is not None and getattr(request, "apply", False))
        self["stage"] = Label("Przygotowanie...")
        self["progress"] = ProgressBar()
        self["counter"] = Label("")
        # tekst od pierwszej klatki - okno nigdy nie stoi puste, zanim przyjdzie pierwszy postep z watku
        self["text"] = Label(PROGRESS_START_TEXT)
        self["key_red"] = StaticText("Przerwij")
        self["key_green"] = StaticText("")
        self["key_yellow"] = StaticText("")
        self["key_blue"] = StaticText("W tle" if self._can_background else "")
        self["actions"] = action_map({
            "cancel": self.keyCancel,
            "red": self.keyCancel,
            "blue": self.keyBackground,
        }, prio=-1)
        self.setTitle("Zastosowanie zmian" if self._apply_staged else
                      ("Aktualizacja filmów i seriali" if self._media else "Aktualizacja kanałów"))
        self._timer = self._newTimer(self._start)
        self.onLayoutFinish.append(self._kick)
        if hasattr(self, "onExecBegin"):
            self.onExecBegin.append(self._execBegin)

    def _kick(self):
        try:
            self["progress"].setValue(0)
        except Exception:
            pass
        self._timer.start(50, True)

    def _start(self):
        try:
            w = _get_worker()
            if self._apply_staged:
                w.apply_staged(self._onProgress, self._onDone)
            elif self._media:
                w.start_media(self.request, self._onProgress, self._onDone)
            else:
                w.start(self.request, self._onProgress, self._onDone)
        except BusyError:
            self._fail("Aktualizacja już trwa (być może automatyczna). Spróbuj za chwilę.")
        except Exception as exc:
            _log.exception("Nie mozna uruchomic aktualizacji")
            self._fail("Nie można uruchomić aktualizacji:\n%s" % _err_text(exc))

    def _fail(self, text):
        self._done = True
        self._message(text, "error", callback=lambda: self.close(None))

    def _onProgress(self, progress):
        if self._closedFlag or self._done:
            return
        stage = getattr(progress, "stage", "") or ""
        self["stage"].setText(STAGE_NAMES.get(stage, stage))
        done = int(getattr(progress, "done", 0) or 0)
        total = int(getattr(progress, "total", 0) or 0)
        if total > 0:
            pct = max(0, min(100, int(done * 100 / total)))
            self["counter"].setText("%d / %d" % (done, total))
        else:
            pct = 0
            self["counter"].setText(str(done) if done else "")
        try:
            self["progress"].setValue(pct)
        except Exception:
            pass
        if not self._cancelling:
            self["text"].setText(log.mask(getattr(progress, "text", "") or ""))

    def _onDone(self, result):
        self._done = True
        if not self._media:
            warn_expiry_after_update()
        else:
            try:   # eksperymentalne: nowe odcinki ulubionych seriali takze po recznym odswiezeniu (wylaczone = nic)
                from . import experimental
                experimental.after_media_update(result)
            except Exception as exc:  # noqa: BLE001
                _log.debug("Nowe odcinki: %s", _err_text(exc))
        if self._background or self._closedFlag:
            try:
                kind = "info" if getattr(result, "ok", False) else "error"
                compat.add_popup(media_result_text(result) if self._media else format_result_short(result), kind, 10)
            except Exception as exc:
                _log.warning("Powiadomienie nie powiodlo sie: %s", _err_text(exc))
            return
        self._result = result
        if self._modal > 0 or not self._isCurrent():
            # zamkniemy po zamknieciu okna pytania albo po powrocie na ten ekran (onExecBegin)
            self._closePending = True
            return
        self.close(result)

    def _execBegin(self):
        if self._done and self._closePending and not self._closedFlag and self._modal <= 0:
            self._closePending = False
            self._closeTimer = self._newTimer(self._closeNow)     # nie zamykamy w trakcie execBegin
            self._closeTimer.start(10, True)

    def _closeNow(self):
        if self._closedFlag:
            return
        if self._isCurrent():
            self.close(self._result)
        else:
            self._closePending = True

    def keyCancel(self):
        if self._done:
            if self._isCurrent() and not self._closedFlag:   # wynik czekal na zamkniecie (np. po dialogu)
                self.close(self._result)
            return
        if self._cancelling:
            return
        self._ask("Przerwać aktualizację?\nNic nie zostanie zmienione, jeśli zapis jeszcze się nie rozpoczął.",
                  self._cancelAnswer)

    def _cancelAnswer(self, yes):
        if self._done:
            self.close(self._result)
            return
        if not yes:
            return
        self._cancelling = True
        self["text"].setText("Przerywanie... (zakończenie bieżącego kroku)")
        self["key_red"].setText("")
        try:
            _get_worker().cancel()
        except Exception as exc:
            _log.warning("Anulowanie nie powiodlo sie: %s", _err_text(exc))

    def keyBackground(self):
        if not self._can_background or self._done:
            return
        self._background = True
        self.close("background")


# ---------------------------------------------------------------------------
# S18 Podglad zmian
# ---------------------------------------------------------------------------
# Konteksty z keymap.xml OpenATV: DirectionActions (up/down/left/right/chplus/chminus/moveUp/moveDown)
# i NavigationActions (pageUp/pageDown/top/bottom/first/last; CH+/CH-, PgUp/PgDn). Nieistniejacy
# kontekst (starsze obrazy) jest po prostu nieaktywny. Kazda akcja tych kontekstow ma obsluge,
# zeby zaden klawisz nie dawal "Unknown action". Z keymap.xml wtyczki: kontekst PLMakerActions.
PREVIEW_CONTEXTS = ["OkCancelActions", "ColorActions", "DirectionActions", "NavigationActions"]
PREVIEW_HINT = "Zielony – zapisz, czerwony – anuluj. Żółty/niebieski – początek/koniec."


def preview_actions(scr) -> dict:
    return {
        "cancel": scr.keyCancel,
        "close": scr.keyCancel,
        "ok": scr._pageDown,
        "red": scr.keyCancel,
        "green": scr.keyApply,
        "yellow": scr._top,
        "blue": scr._bottom,
        # strzalki
        "up": scr._lineUp,
        "down": scr._lineDown,
        "left": scr._pageUp,
        "right": scr._pageDown,
        # przewijanie strona
        "pageUp": scr._pageUp,
        "pageDown": scr._pageDown,
        "chplus": scr._pageUp,
        "chminus": scr._pageDown,
        "moveUp": scr._pageUp,
        "moveDown": scr._pageDown,
        # poczatek / koniec
        "top": scr._top,
        "first": scr._top,
        "bottom": scr._bottom,
        "last": scr._bottom,
    }


class PLMakerPreview(SafeScreen, Screen, _Base):
    SKIN_FHD = _PREVIEW_FHD
    SKIN_HD = _scale_skin(_PREVIEW_FHD, _HD)

    def __init__(self, session, result, header="", title="", text=None, apply_label=""):
        """text: gotowa tresc zamiast podgladu aktualizacji (np. lista bukietow do usuniecia, §13a)."""
        self.skin = _pick_skin(PLMakerPreview)
        Screen.__init__(self, session)
        self.skinName = "PLMakerPreview"
        self._initBase()
        self.result = result
        self["text"] = ScrollLabel(log.mask(text) if text is not None else preview_text(result, header))
        self["hint"] = Label(PREVIEW_HINT if not apply_label else
                             "Zielony – %s, czerwony – anuluj. Żółty/niebieski – początek/koniec." % apply_label.lower())
        self["key_red"] = StaticText("Anuluj")
        self["key_green"] = StaticText(apply_label or "Zastosuj")
        self["key_yellow"] = StaticText("Początek")
        self["key_blue"] = StaticText("Koniec")
        acts = preview_actions(self)
        if has_keymap():
            acts["text"] = acts["menu"] = acts["info"] = _noop
            self["actions"] = ActionMap(["PLMakerActions"], uisafe.guard_actions(dict((k, acts.get(k, _noop)) for k in LIST_ACTIONS)), -1)
        else:
            self["actions"] = ActionMap(PREVIEW_CONTEXTS, uisafe.guard_actions(acts), -1)
        self.setTitle(title or "Podgląd zmian")

    def _scroll(self, *names):
        """Pierwsza istniejaca metoda ScrollLabel (nowe OpenATV: goPageUp..., starsze obrazy: pageUp...)."""
        lbl = self["text"]
        for name in names:
            fn = getattr(lbl, name, None)
            if callable(fn):
                try:
                    fn()
                except Exception as exc:  # noqa: BLE001
                    _log.debug("ScrollLabel.%s: %s", name, _err_text(exc))
                return

    def _pageUp(self):
        self._scroll("goPageUp", "pageUp")

    def _pageDown(self):
        self._scroll("goPageDown", "pageDown")

    def _lineUp(self):
        self._scroll("goLineUp", "moveUp", "pageUp")

    def _lineDown(self):
        self._scroll("goLineDown", "moveDown", "pageDown")

    def _top(self):
        self._scroll("goTop", "moveTop", "homePage")

    def _bottom(self):
        self._scroll("goBottom", "moveBottom", "lastPage")

    def keyApply(self):
        self.close(True)

    def keyCancel(self):
        self.close(False)


# ---------------------------------------------------------------------------
# Zgodnosc z 1.0: wybor kategorii filmow i seriali jest w 1.1 ekranem "Filmy i seriale" (S9)
# ---------------------------------------------------------------------------
class PLMakerCategoryPicker(PLMakerSetupPage):
    """Nazwa z 1.0 (lista kategorii VOD/seriali) - otwiera S9 z wierszami "Kategorie filmów ›" i "Kategorie seriali ›"."""

    def __init__(self, session, *args, **kwargs):
        PLMakerSetupPage.__init__(self, session, "S9")


# ---------------------------------------------------------------------------
# S15 Kopie zapasowe (+ eksport i import ustawien, UX_SPEC 11.4)
# ---------------------------------------------------------------------------
def _backup_root() -> str:
    return os.path.join(compat.path(compat.DATA_DIR), "backup")


def delete_backup(path: str) -> bool:
    """W watku (pod blokada workera): usuwa jedna kopie, tylko z katalogu kopii."""
    from . import bouquet
    fn = getattr(bouquet, "delete_backup", None)
    if callable(fn):
        return bool(fn(path))
    root = os.path.realpath(_backup_root())
    rp = os.path.realpath(path or "")
    if os.path.dirname(rp) != root or not os.path.isdir(rp):
        raise ValueError("To nie jest kopia zapasowa %s." % PRODUCT)
    shutil.rmtree(rp)
    return True


def backup_contents(path: str) -> List[str]:
    from . import bouquet
    fn = getattr(bouquet, "backup_files", None)
    if callable(fn):
        return list(fn(path) or [])
    out = []
    for dirpath, _dirs, files in os.walk(path):
        for f in sorted(files):
            out.append(os.path.relpath(os.path.join(dirpath, f), path).replace(os.sep, "/"))
    return out


def export_target_dir() -> str:
    hdd = compat.HDD_DIR
    try:
        if compat.media_mounted(hdd) and os.path.isdir(compat.path(hdd)):
            return hdd
    except Exception:  # noqa: BLE001
        pass
    return "/tmp"


def export_job() -> str:
    """W watku: settings.export_config do /media/hdd albo /tmp; zwraca sciezke (bez sekretow w pliku)."""
    fn = getattr(settings, "export_config", None)
    if not callable(fn):
        raise RuntimeError("Eksport ustawień jest niedostępny w tej wersji wtyczki.")
    path = "%s/plmaker-config-%s.json" % (export_target_dir(), time.strftime("%Y%m%d-%H%M"))
    res = fn(compat.path(path))
    return res if isinstance(res, str) and res else path


def import_candidates() -> List[str]:
    """W watku: pliki plmaker-config-*.json w /media/hdd, /media/usb i /tmp (najnowsze pierwsze)."""
    out = []
    for base in (compat.HDD_DIR, "/media/usb", "/tmp"):
        if base.startswith("/media/") and not compat.media_mounted(base):
            continue
        d = compat.path(base)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            if n.startswith("plmaker-config-") and n.endswith(".json"):
                p = os.path.join(d, n)
                try:
                    out.append((os.path.getmtime(p), "%s/%s" % (base, n)))
                except OSError:
                    continue
    return [p for _t, p in sorted(out, reverse=True)]


def format_import_diff(diff) -> str:
    if diff is None:
        return "Brak zmian."
    if isinstance(diff, str):
        return diff
    lines = []
    if isinstance(diff, dict):
        for k, v in diff.items():
            if isinstance(v, (list, tuple)):
                if not v:
                    continue
                lines.append("%s:" % k)
                lines.extend("  - %s" % (" → ".join(str(x) for x in i) if isinstance(i, (list, tuple)) else i)
                             for i in v[:40])
                if len(v) > 40:
                    lines.append("  - ... i %d kolejnych" % (len(v) - 40))
            elif isinstance(v, dict):
                if not v:
                    continue
                lines.append("%s:" % k)
                for kk, vv in list(v.items())[:40]:
                    lines.append("  - %s: %s" % (kk, " → ".join(str(x) for x in vv) if isinstance(vv, (list, tuple))
                                                 else vv))
            elif v not in (None, ""):
                lines.append("%s: %s" % (k, v))
    elif isinstance(diff, (list, tuple)):
        lines = [str(x) for x in diff[:80]]
    return log.mask("\n".join(lines) or "Brak zmian.")


class PLMakerBackups(SafeScreen, Screen, _Base):
    SKIN_FHD = _BACKUPS_FHD
    SKIN_HD = _scale_skin(_BACKUPS_FHD, _HD)

    def __init__(self, session):
        self.skin = _pick_skin(PLMakerBackups)
        Screen.__init__(self, session)
        self.skinName = "PLMakerBackups"
        self._initBase()
        self._busy = False
        self["list"] = MenuList([])
        self["info"] = Label("")
        self["key_red"] = StaticText("Zamknij")
        self["key_green"] = StaticText("Utwórz kopię")
        self["key_yellow"] = StaticText("Przywróć")
        self["key_blue"] = StaticText("Usuń kopię")
        self["actions"] = action_map({
            "ok": self.keyRestore,
            "yellow": self.keyRestore,
            "green": self.keyCreate,
            "blue": self.keyDelete,
            "cancel": self.close,
            "red": self.close,
            "info": self.keyInfo,
            "menu": self.keyMenu,
            "up": lambda: _list_move(self["list"], "goLineUp", "up"),
            "down": lambda: _list_move(self["list"], "goLineDown", "down"),
            "left": lambda: _list_move(self["list"], "goPageUp", "pageUp"),
            "right": lambda: _list_move(self["list"], "goPageDown", "pageDown"),
            "pageUp": lambda: _list_move(self["list"], "goPageUp", "pageUp"),
            "pageDown": lambda: _list_move(self["list"], "goPageDown", "pageDown"),
        }, prio=-1)
        self.setTitle("Kopie zapasowe")
        self.onLayoutFinish.append(self.reload)

    def reload(self):
        try:
            from . import bouquet
            backups = bouquet.list_backups() or []
        except Exception as exc:
            backups = []
            self["info"].setText("Nie można odczytać kopii: %s" % _err_text(exc))
        items = []
        for entry in backups:
            path, ts, count = entry[0], entry[1], entry[2]
            when = _fmt_ts(ts) or os.path.basename(path)
            try:
                n = sum(1 for f in backup_contents(path) if f.endswith(".tv") and not f.endswith("/bouquets.tv"))
                desc = bouquets_word(n)
            except Exception:  # noqa: BLE001
                desc = "%d plików" % int(count or 0)
            items.append(("%s   ·   %s" % (when, desc), path))
        self["list"].setList(items)
        if not backups:
            self["info"].setText("Brak kopii zapasowych. Kopia powstaje sama przed każdą zmianą bukietów.\n"
                                 "MENU – eksport i import ustawień, porządki w innych bukietach IPTV.")
        else:
            self["info"].setText("Żółty – przywróć, niebieski – usuń, INFO – zawartość kopii. MENU – eksport i "
                                 "import ustawień.\nKopie: %s/backup" % compat.DATA_DIR)

    def _current(self):
        cur = self["list"].getCurrent()
        return cur if cur else None

    def keyInfo(self):
        cur = self._current()
        if not cur:
            return
        files = backup_contents(cur[1])
        self._message("Kopia z %s:\n%s" % (cur[0].split("   ")[0], "\n".join(files) or "(pusta)"), "info")

    def keyRestore(self):
        if self._busy:
            return
        cur = self._current()
        if not cur:
            return
        if _worker_running():
            self._message("Trwa aktualizacja - poczekaj na jej zakończenie.", "info")
            return
        self._ask("Przywrócić bukiety z kopii z %s? Obecne bukiety %s zostaną zastąpione."
                  % (cur[0].split("   ")[0], PRODUCT), lambda yes: self._restore(yes, cur[1]))

    def _restore(self, yes, path):
        if not yes:
            return
        from . import bouquet
        self._busy = True
        self["info"].setText("Przywracanie kopii...")
        try:   # pod blokada workera - nie moze sie przeplatac z (auto-)aktualizacja
            _get_worker().run_exclusive(bouquet.restore_backup, path, on_done=self._restored, on_error=self._failed)
        except BusyError:
            self._busy = False
            self["info"].setText("")
            self._message("Trwa aktualizacja - poczekaj na jej zakończenie.", "info")

    def _restored(self, result):
        self._busy = False
        ok = getattr(result, "ok", True)
        if ok:
            try:
                from . import bouquet
                bouquet.reload_enigma()
            except Exception as exc:
                _log.warning("Przeladowanie po przywroceniu nie powiodlo sie: %s", _err_text(exc))
            try:   # nowe refy/channels.xml: EPGImport musi wyczyscic swoj channelCache i zaimportowac
                opts = settings.get_options()
                if opts.epg_enabled:
                    from . import epg
                    if epg.has_enabled_sources():
                        epg.trigger_import()
            except Exception as exc:
                _log.warning("Import EPG po przywroceniu nie powiodl sie: %s", _err_text(exc))
        if self._closedFlag:
            return
        self.reload()
        if ok:
            self._message("Kopia została przywrócona, lista kanałów przeładowana.", "info")
        else:
            self._message("Przywracanie nie powiodło się:\n%s" % _err_text(getattr(result, "error", "")), "error")

    def keyCreate(self):
        if self._busy:
            return
        from . import bouquet
        self._busy = True
        self["info"].setText("Tworzenie kopii...")
        try:
            _get_worker().run_exclusive(bouquet.backup_now, "manual", on_done=self._created, on_error=self._failed)
        except BusyError:
            self._busy = False
            self["info"].setText("")
            self._message("Trwa aktualizacja - poczekaj na jej zakończenie.", "info")

    def _created(self, path):
        self._busy = False
        if self._closedFlag:
            return
        self.reload()
        self._message("Utworzono kopię zapasową.", "info", timeout=5)

    def keyDelete(self):
        if self._busy:
            return
        cur = self._current()
        if not cur:
            return
        self._ask("Usunąć kopię z %s? Tego nie można cofnąć." % cur[0].split("   ")[0],
                  lambda yes: self._delete(cur[1]) if yes else None, default=False)

    def _delete(self, path):
        self._busy = True
        self["info"].setText("Usuwanie kopii…")
        try:
            _get_worker().run_exclusive(delete_backup, path, on_done=self._deleted, on_error=self._failed)
        except BusyError:
            self._busy = False
            self._message("Trwa aktualizacja - poczekaj na jej zakończenie.", "info")

    def _deleted(self, *args):
        self._busy = False
        if self._closedFlag:
            return
        self.reload()
        self._message("Kopia została usunięta.", "info", timeout=4)

    def _failed(self, exc):
        self._busy = False
        if self._closedFlag:
            return
        self.reload()
        self._message("Operacja nie powiodła się:\n%s" % _err_text(exc), "error")

    # --- eksport / import ustawien ---
    def keyMenu(self):
        if self._busy:
            return
        def chosen(v):
            if v == "export":
                self._export()
            elif v == "import":
                self._import()
            elif v == "foreign":
                foreign_cleanup_flow(self, on_done=lambda *a: self._closedFlag or self.reload())

        self._choose("Kopie zapasowe – więcej", [("Eksportuj ustawienia do pliku…", "export"),
                                               ("Importuj ustawienia z pliku…", "import"),
                                               (FOREIGN_TITLE + "…", "foreign")], chosen)

    def _export(self):
        self._busy = True
        self["info"].setText("Eksport ustawień…")
        compat.run_in_thread(export_job, on_done=self._exported, on_error=self._failed)

    def _exported(self, path):
        self._busy = False
        if self._closedFlag:
            return
        self.reload()
        self._message("Zapisano ustawienia do pliku:\n%s\n\nPlik nie zawiera linku, loginu ani hasła. Przenieś go "
                      "na inny dekoder i użyj „Importuj ustawienia z pliku…”." % path, "info")

    def _import(self):
        self._busy = True
        compat.run_in_thread(import_candidates, on_done=self._importList, on_error=self._failed)

    def _importList(self, paths):
        self._busy = False
        if self._closedFlag:
            return
        if not paths:
            self._message("Nie znaleziono pliku plmaker-config-*.json w /media/hdd, /media/usb ani /tmp.", "info")
            return
        self._choose("Importuj ustawienia z pliku", [(p, p) for p in paths], self._importPreview)

    def _importPreview(self, path):
        if not path:
            return
        fn = getattr(settings, "import_config", None)
        if not callable(fn):
            self._message("Import ustawień jest niedostępny w tej wersji wtyczki.", "error")
            return
        self._busy = True
        compat.run_in_thread(fn, compat.path(path), True, on_done=lambda d: self._importAsk(path, d),
                             on_error=self._failed)

    def _importAsk(self, path, diff):
        self._busy = False
        if self._closedFlag:
            return
        self._ask("Zmiany po imporcie z %s:\n\n%s\n\nZaimportować? Link, login i hasło zostaną bez zmian."
                  % (os.path.basename(path), format_import_diff(diff)),
                  lambda yes: self._importGo(path) if yes else None, default=False)

    def _importGo(self, path):
        self._busy = True
        # w watku tylko odczyt/walidacja/zapis plikow; config Enigmy i timery harmonogramu - w _imported (watek GUI)
        compat.run_in_thread(settings.import_config, compat.path(path), False, apply_config=False,
                             on_done=self._imported, on_error=self._failed)

    def _imported(self, diff=None, *args):
        self._busy = False
        try:
            settings.apply_config_values((diff or {}).get("new_values") if isinstance(diff, dict) else None)
        except Exception as exc:  # noqa: BLE001
            _log.error("Zapis zaimportowanych ustawien: %s", _err_text(exc))
            if not self._closedFlag:
                self._message("Nie udało się zapisać zaimportowanych ustawień: %s" % _err_text(exc), "error")
            return
        if self._closedFlag:
            return
        try:
            settings.init_config()
            log.set_level(settings.get_options().log_level)
            from . import scheduler
            scheduler.get_scheduler().reschedule()
        except Exception as exc:  # noqa: BLE001
            _log.warning("Po imporcie: %s", _err_text(exc))
        self._message("Ustawienia zaimportowane. Zmiany w bukietach pojawią się po aktualizacji.", "info")


# ---------------------------------------------------------------------------
# S16 Informacje i log
# ---------------------------------------------------------------------------
def _yes(v) -> str:
    return "tak" if v else "nie"


def info_text() -> str:
    """S16: wersja, stan konta, ostatnia aktualizacja, liczby, pokrycie programu TV, sciezki (zamaskowane)."""
    lines = ["%s %s - licencja GPL-2.0-or-later · © 2026 Grabowski98" % (PRODUCT, __version__), ""]
    try:
        state = settings.load_state()
    except Exception:  # noqa: BLE001
        state = {}
    lines.append(format_status(state, _next_run(), _worker_running()))
    cov = coverage_of(state)
    if cov:
        lines.append("Program TV: %d z %d kanałów (%d%%)%s" % (cov["matched"], cov["checked"], cov["pct"],
                                                               cov["extra"]))
    lines.append("")
    try:
        stypes = ", ".join(str(t[0]) for t in compat.available_service_types())
    except Exception:
        stypes = "?"
    checks = []
    for label, fn in (("EPGImport", compat.has_epgimport), ("Pillow (zmniejszanie logo)", compat.has_pil),
                      ("python3-requests", compat.has_requests)):
        try:
            checks.append("%s: %s" % (label, _yes(fn())))
        except Exception:
            checks.append("%s: ?" % label)
    lines.append("Środowisko: " + "; ".join(checks))
    lines.append("Dostępne odtwarzacze (typy usług): %s (5002 wymaga ServiceApp + exteplayer3)" % stypes)
    try:
        src = settings.load_source()
        if src.link:
            lines.append("Źródło: %s" % mask_link_display(src.link))
        else:
            lines.append("Źródło: nie ustawiono")
    except Exception as exc:
        lines.append("Źródło: błąd odczytu (%s)" % _err_text(exc))
    opts = settings.get_options()
    # bez compat.cache_dir(): to I/O na dyskach (realpath/ismount/makedirs) w watku GUI - uspiony HDD
    # albo zawieszony udzial sieciowy zamrozilby ekran
    cdir = opts.cache_dir or "auto"
    if cdir == "auto":
        cdir = "auto (%s/plmaker_cache albo %s/cache)" % (compat.HDD_DIR, compat.DATA_DIR)
    lines.append("")
    lines.append("Ścieżki:")
    lines.append("  dane: %s (sources.json 0600, selection.json, state.json, backup/)" % compat.DATA_DIR)
    lines.append("  bukiety: %s/userbouquet.plmaker_*.tv" % compat.ETC_E2)
    lines.append("  program TV: %s/plmaker.*" % compat.EPGIMPORT_DIR)
    lines.append("  logo kanałów: %s" % opts.picons_path)
    lines.append("  pamięć podręczna: %s" % cdir)
    lines.append("  log: %s" % compat.LOG_FILE)
    return log.mask("\n".join(lines))


def log_text(tail_lines: int = 200) -> str:
    lines = ["Ostatnie wpisy logu (%s):" % compat.LOG_FILE]
    try:
        tail = log.tail(tail_lines) or []
        lines.extend(str(x).rstrip("\n") for x in tail)
        if not tail:
            lines.append("(log jest pusty)")
    except Exception as exc:
        lines.append("(nie można odczytać logu: %s)" % _err_text(exc))
    return log.mask("\n".join(lines))


def about_text(tail_lines: int = 300) -> str:
    """Zgodnosc z 1.0: informacje + koncowka logu."""
    return info_text() + "\n\n" + log_text(tail_lines)


def _clear_cache(cache_setting: str) -> int:
    from . import provider
    directory = compat.cache_dir(cache_setting)
    return int(provider.DiskCache(directory, 3600).clear() or 0)


class PLMakerAbout(SafeScreen, Screen, _Base):
    SKIN_FHD = _ABOUT_FHD
    SKIN_HD = _scale_skin(_ABOUT_FHD, _HD)

    def __init__(self, session):
        self.skin = _pick_skin(PLMakerAbout)
        Screen.__init__(self, session)
        self.skinName = "PLMakerAbout"
        self._initBase()
        self._busy = False
        self._showLog = False
        self["text"] = ScrollLabel("")
        self["key_red"] = StaticText("Zamknij")
        self["key_green"] = StaticText("Odśwież")
        self["key_yellow"] = StaticText("Wyczyść pamięć podręczną")
        self["key_blue"] = StaticText("Pokaż log")
        self["actions"] = action_map({
            "cancel": self.close,
            "red": self.close,
            "ok": self.close,
            "green": self.refresh,
            "yellow": self.keyClearCache,
            "blue": self.keyLog,
            "up": self._pageUp,
            "left": self._pageUp,
            "pageUp": self._pageUp,
            "down": self._pageDown,
            "right": self._pageDown,
            "pageDown": self._pageDown,
        }, prio=-1)
        self.setTitle("Informacje i log")
        self.onLayoutFinish.append(self.refresh)

    def _pageUp(self):
        _list_move(self["text"], "goPageUp", "pageUp")

    def _pageDown(self):
        _list_move(self["text"], "goPageDown", "pageDown")

    def refresh(self):
        try:
            text = log_text() if self._showLog else info_text()
        except Exception as exc:
            text = "Nie można zebrać informacji: %s" % _err_text(exc)
        self["text"].setText(text)
        if self._showLog:
            _list_move(self["text"], "goBottom", "lastPage")

    def keyLog(self):
        self._showLog = not self._showLog
        self["key_blue"].setText("Informacje" if self._showLog else "Pokaż log")
        self.refresh()

    def keyClearCache(self):
        if self._busy:
            return
        if _worker_running():
            self._message("Trwa aktualizacja - poczekaj na jej zakończenie.", "info")
            return
        self._ask("Wyczyścić pamięć podręczną (odpowiedzi seriali, indeksy programu TV)?\n"
                  "Następna aktualizacja seriali potrwa dłużej.", self._clearConfirmed)

    def _clearConfirmed(self, yes):
        if not yes:
            return
        self._busy = True
        try:   # seriale czytaja cache w trakcie aktualizacji - czyscimy tylko pod blokada workera
            _get_worker().run_exclusive(_clear_cache, settings.get_options().cache_dir,
                                        on_done=self._cleared, on_error=self._clearFailed)
        except BusyError:
            self._busy = False
            self._message("Trwa aktualizacja - poczekaj na jej zakończenie.", "info")

    def _cleared(self, count):
        self._busy = False
        if self._closedFlag:
            return
        self._message("Usunięto plików z pamięci podręcznej: %s" % count, "info", timeout=5)

    def _clearFailed(self, exc):
        self._busy = False
        if self._closedFlag:
            return
        self._message("Czyszczenie pamięci podręcznej nie powiodło się:\n%s" % _err_text(exc), "error")
