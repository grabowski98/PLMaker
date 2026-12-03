# -*- coding: utf-8 -*-
# PLMaker Player - przegladarka filmow i seriali z odtwarzaczem z przewijaniem (UX_SPEC par. 16, 17).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# 2.0 (uwagi wlasciciela 30.11, prawdziwy dekoder): bez rzedow plakatow. Ekran startowy: naglowek ze zrodlem
# i stanem konta (bez sieci przed pierwszym rysowaniem), krotkie menu (Kontynuuj ogladanie z 3 ostatnimi,
# Szukaj, Filmy, Seriale, Archiwum TV, Ulubione, Pobrane). Listy: kategorie (polskie najpierw) -> tytuly
# (rok, jezyk, ocena; sortowanie zielonym) -> szczegoly (OK): opis, akcje, sezony i odcinki; jedna okladka
# wczytywana leniwie tylko tutaj. Klawisze wszedzie: czerwony = wstecz, zielony = akcja/sortowanie,
# zolty = szukaj, niebieski = jezyk (Polskie / Wszystkie / Obce), INFO = szczegoly, MENU = opcje pozycji.
# Dane w tle (compat.run_in_thread), listy rysowane tylko w zakresie widocznej strony.
from __future__ import annotations

import os
import threading
from typing import Callable, List, Optional

from . import compat, log, skin_fhd, uisafe
from . import player as pdata
from .uisafe import SafeScreen
from .player import KIND_CATCHUP, KIND_EPISODE, KIND_SERIES, KIND_VOD, fmt_time

_log = log.get_logger(__name__)

try:
    from .model import PRODUCT_NAME as PRODUCT
except Exception:  # pragma: no cover
    PRODUCT = "PLMaker"

TITLE = "%s Player" % PRODUCT
ROOT = "Player"
AUTHOR = "by Grabowski98"
CRUMB_SEP = " › "


# ---------------------------------------------------------------------------
# Importy Enigma2 z atrapami (modul musi sie importowac na PC)
# ---------------------------------------------------------------------------
class _FakeWidget(object):
    def __init__(self, *args, **kwargs):
        first = args[0] if args else None
        self.text = first if isinstance(first, str) else ""
        self.list = first if isinstance(first, list) else []
        self.index = 0
        self.l = self  # noqa: E741
        self.actions = args[1] if len(args) > 1 and isinstance(args[1], dict) else {}
        self.contexts = args[0] if args and isinstance(args[0], list) else []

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

    def getSelectionIndex(self):
        return self.index

    def moveToIndex(self, idx):
        self.index = idx


class _FakeScreen(object):
    def __init__(self, session, parent=None, *args, **kwargs):
        self.session = session
        self._widgets = {}
        self.onLayoutFinish = []
        self.onClose = []
        self.onShown = []
        self.onExecBegin = []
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


class _FakeMessageBox(object):
    TYPE_YESNO, TYPE_INFO, TYPE_WARNING, TYPE_ERROR = 0, 1, 2, 3

    def __init__(self, *a, **k):
        pass


def _imp(module: str, name: str, fallback):
    try:
        mod = __import__(module, fromlist=[name])
        return getattr(mod, name)
    except Exception:
        return fallback


def _fake_text_entry(pos=(0, 0), size=(0, 0), font=0, flags=0, text="", color=None, color_sel=None, **kw):
    return (0, int(pos[0]), int(pos[1]), int(size[0]), int(size[1]), font, flags, text, color, color_sel)


Screen = _imp("Screens.Screen", "Screen", _FakeScreen)
MessageBox = _imp("Screens.MessageBox", "MessageBox", _FakeMessageBox)
ChoiceBox = _imp("Screens.ChoiceBox", "ChoiceBox", _FakeWidget)
VirtualKeyBoard = _imp("Screens.VirtualKeyBoard", "VirtualKeyBoard", _FakeWidget)
ActionMap = _imp("Components.ActionMap", "ActionMap", _FakeWidget)
Label = _imp("Components.Label", "Label", _FakeWidget)
StaticText = _imp("Components.Sources.StaticText", "StaticText", _FakeWidget)
MenuList = _imp("Components.MenuList", "MenuList", _FakeWidget)
Pixmap = _imp("Components.Pixmap", "Pixmap", _FakeWidget)
ProgressBar = _imp("Components.ProgressBar", "ProgressBar", _FakeWidget)
MultiContentEntryText = _imp("Components.MultiContent", "MultiContentEntryText", _fake_text_entry)
_eListboxPythonMultiContent = _imp("enigma", "eListboxPythonMultiContent", None)
_gFont = _imp("enigma", "gFont", None)
RT_HALIGN_LEFT = _imp("enigma", "RT_HALIGN_LEFT", 0)
RT_HALIGN_RIGHT = _imp("enigma", "RT_HALIGN_RIGHT", 2)
RT_VALIGN_CENTER = _imp("enigma", "RT_VALIGN_CENTER", 8)

ACTION_NAMES = ("ok", "cancel", "red", "green", "yellow", "blue", "menu", "info", "up", "down", "left", "right",
                "pageUp", "pageDown", "text")
_FALLBACK_CONTEXTS = ["OkCancelActions", "ColorActions", "MenuActions", "InfoActions", "DirectionActions"]

_COLOR_GRAY = 0xC0C0C0                 # 2.0: rok/ocena w prawej kolumnie byly za ciemne (0xA0A0A0)
_COLOR_RESUME = 0xE0C040
_COLOR_FOREIGN = 0x8080A0
_COLOR_SELECTED = 0xFFFFFF

SKIP_SHORT_S = 30          # <- / -> (i << >>)
SKIP_LONG_S = 300          # CH+/CH- oraz |<< >>|
RESUME_SEEK_TRIES = 40     # 40 x 0,5 s - czekanie, az strumien da sie przewijac
POLL_MS = 5000

# ---------------------------------------------------------------------------
# Teksty (UX_SPEC par. 1: prosto, po polsku, opis najwyzej 2 linie, puste listy mowia co zrobic)
# ---------------------------------------------------------------------------
NOT_AVAILABLE = ("PLMaker Player działa tylko z panelem Xtream (link z loginem i hasłem).\n"
                 "Lista M3U nie ma katalogu filmów i seriali – uzupełnij dostawcę w Ustawieniach.")
NO_PLAYER = "Odtwarzacz jest dostępny tylko na dekoderze z Enigma2."
LOADING = "Wczytywanie…"
SEARCHING = ("Szukam… Za pierwszym razem pobieram cały katalog filmów i seriali – przy dużej liście to kilka "
             "minut. Potem szukanie jest natychmiastowe.")
SEARCHING_LOCAL = "Szukam…"
WARM_DELAY_MS = 3000            # rozgrzewka wyszukiwania po otwarciu Playera
EMPTY = "Pusto."
_PLAYER_BUSY = "Inny odtwarzacz filmów jest otwarty – zamknij go i spróbuj ponownie."

LANG_MODES = ("vod_cats", "series_cats", "vod", "series", "search")   # tu dziala filtr jezyka
PLOT_MODES = ("vod", "series", "search", "favourites", "continue", "recent", "new_episodes")   # opis z get_*_info po prawej
SORT_MODES = ("vod", "series")                                          # tu zielony = sortowanie
STORE_MODES = ("continue", "recent", "favourites", "downloads", "search_home")

START_ROWS = (
    ("search", "Szukaj…", "Szukaj filmu lub serialu po tytule. Żółty przycisk działa na każdym ekranie."),
    ("vod", "Filmy ›", "Kategorie filmów – polskie na górze. OK – otwórz."),
    ("series", "Seriale ›", "Kategorie seriali – polskie na górze. OK – otwórz."),
    ("archive", "Archiwum TV ›", "Obejrzyj audycje z ostatnich dni na kanałach z archiwum."),
    ("favourites", "Ulubione ›", "Filmy i seriale dodane do ulubionych na ekranie szczegółów."),
    ("downloads", "Pobrane ›", "Filmy pobierane na dysk lub pendrive – postęp i kolejka."),
)

HELP = {
    "start": "OK – otwórz.  Żółty – szukaj.  Niebieski – język.  MENU – ostatnio oglądane.",
    "search_home": "OK – szukaj.  MENU – wyczyść ostatnie wyszukiwania.",
    "vod_cats": "OK – lista filmów.  Niebieski – język (polskie kategorie są na górze).",
    "series_cats": "OK – lista seriali.  Niebieski – język (polskie kategorie są na górze).",
    "vod": "OK – szczegóły i odtwarzanie.  Zielony – sortowanie.  MENU – ulubione, pobierz.",
    "series": "OK – sezony i odcinki.  Zielony – sortowanie.  MENU – ulubione.",
    "search": "OK – szczegóły filmu albo serialu.  Żółty – szukaj ponownie.  Niebieski – język.",
    "continue": "OK – wznów od miejsca przerwania.  MENU – od początku albo usuń z listy.",
    "recent": "OK – otwórz.  MENU – usuń z listy.",
    "favourites": "OK – szczegóły.  MENU – usuń z ulubionych.",
    "archive": "OK – audycje z ostatnich dni.",
    "archive_epg": "OK – obejrzyj audycję.  INFO – opis.",
    "downloads": "MENU – anuluj pobieranie albo wyczyść listę. Pliki są w folderze pobierania.",
}

EMPTY_TEXT = {
    "vod": "Ta kategoria jest pusta. Czerwony – wróć i wybierz inną.",
    "series": "Ta kategoria jest pusta. Czerwony – wróć i wybierz inną.",
    "vod_cats": "Dostawca nie ma kategorii filmów.",
    "series_cats": "Dostawca nie ma kategorii seriali.",
    "continue": "Nie ma przerwanych filmów. Gdy wyjdziesz z filmu w trakcie, pojawi się tutaj.",
    "recent": "Jeszcze nic nie oglądano.",
    "favourites": "Nie masz ulubionych. Otwórz film (OK) i wybierz „Dodaj do ulubionych”.",
    "archive": "Twój dostawca nie ma kanałów z archiwum.",
    "archive_epg": "Brak audycji w archiwum tego kanału.",
    "downloads": "Nic się nie pobiera. Otwórz film (OK) i wybierz „Pobierz na dysk”.",
}
ARCHIVE_EMPTY = EMPTY_TEXT["archive"]
ARCHIVE_EPG_EMPTY = EMPTY_TEXT["archive_epg"]
DOWNLOADS_EMPTY = EMPTY_TEXT["downloads"]
NET_ERROR = "Nie udało się pobrać listy od dostawcy. Sprawdź internet i spróbuj ponownie (MENU → Odśwież)."
NO_EPISODES = "Dostawca nie podał odcinków tego serialu."

PLAYER_HINT = ("← / → przewiń   cyfry: skok (0 = 10 s, 1–9 = minuty)   ↑ kursor   CH± 5 min   "
               "AUDIO dźwięk   SUBTITLE napisy   EXIT lista")


def empty_filtered_text(lf: str) -> str:
    return ("Brak pozycji dla języka „%s”. Niebieski – zmień język (Polskie / Wszystkie / Obce)."
            % pdata.lang_filter_label(lf))


def search_empty_text(query: str) -> str:
    return ("Nic nie znaleziono dla „%s”. Żółty – szukaj inaczej (wystarczy fragment tytułu), "
            "niebieski – zmień język." % query)


# ---------------------------------------------------------------------------
# Skiny (FHD, HD = przeskalowanie 2/3). Naglowek: logo + "by Grabowski98", obok sciezka i stan.
# ---------------------------------------------------------------------------
LOGO_FILE = "logo_60.png"
LIST_X, LIST_Y, LIST_W = 30, 115, 1100
ITEM_H = 48                            # 2.0 (zrzuty z dekodera): tytuly 30 px zamiast 28 px - czytelne z kanapy
PAGE = 16                              # tyle wierszy na stronie listy (rysowana jest tylko ona)
FONT_ROW, FONT_ROW_SMALL = 30, 26
DETAIL_ITEM_H = 50                     # akcje/odcinki w szczegolach (bylo 42 px - waski pasek zaznaczenia)
LIST_H = PAGE * ITEM_H

_BTNS = (("key_red", "#009f1313"), ("key_green", "#001f771f"), ("key_yellow", "#00a08000"),
         ("key_blue", "#0018188b"))


def logo_path() -> str:
    """logo_60.png z katalogu wtyczki ('' gdy brak - wtedy w naglowku napis)."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), LOGO_FILE)
    return p if os.path.isfile(p) else ""


def _header_xml() -> str:
    """Naglowek Playera: logo i podpis w tej samej geometrii co reszta PLMaker (skin_fhd.logo_xml: 164x60,
    scale="1"), obok sciezka (Title) i drugi wiersz stanu, pod spodem kreska na tej samej wysokosci."""
    lw, lh = skin_fhd.LOGO_SIZES[skin_fhd.LOGO_SMALL]
    tx = 30 + lw + 40
    line_y = skin_fhd.header_line_y(skin_fhd.LOGO_SMALL)
    return "\n\t".join((
        skin_fhd.logo_xml(skin_fhd.LOGO_SMALL, 30, logo_path()),
        '<widget source="Title" render="Label" position="%d,%d" size="%d,50" font="Regular;38" '
        'valign="center" noWrap="1" transparent="1" />' % (tx, skin_fhd.HEADER_TOP, 1890 - tx),
        '<widget name="status" position="%d,%d" size="%d,34" font="Regular;24" foregroundColor="#00b0b0b0" '
        'valign="center" noWrap="1" transparent="1" />' % (tx, skin_fhd.HEADER_TOP + 52, 1890 - tx),
        '<eLabel position="30,%d" size="1860,2" backgroundColor="#00505050" />' % line_y))


def _buttons_xml(y: int) -> str:
    """Kolorowe przyciski; pusty tekst = pasek ukryty (ConditionalShowHide)."""
    return skin_fhd.buttons_xml(1920, y)


def _list_skin() -> str:
    return """<screen name="PLMakerPlayerList" position="0,0" size="1920,1080" flags="wfNoBorder" backgroundColor="%(bgc)s">
	%(bg)s
	%(header)s
	<widget name="list" position="%(lx)d,%(ly)d" size="%(lw)d,%(lh)d" itemHeight="%(ih)d" scrollbarMode="showNever" transparent="1" />
	<eLabel position="1150,115" size="2,%(lh)d" backgroundColor="#00505050" />
	<widget name="facts" position="1170,115" size="720,330" font="Regular;28" valign="top" transparent="1" />
	<widget name="pv_poster_ph" position="1170,115" size="220,330" font="Regular;22" halign="center" valign="center" backgroundColor="#00303040" foregroundColor="#00909090" zPosition="1" />
	<widget name="pv_poster" position="1170,115" size="220,330" alphatest="blend" zPosition="2" />
	<widget name="pv_facts" position="1410,115" size="480,330" font="Regular;28" valign="top" transparent="1" />
	<widget name="plot" position="1170,455" size="720,425" font="Regular;26" valign="top" transparent="1" />
	<eLabel position="30,888" size="1860,2" backgroundColor="#00505050" />
	<widget name="description" position="30,895" size="1860,85" font="Regular;26" valign="center" transparent="1" />
	%(buttons)s
</screen>""" % {"header": _header_xml(), "lx": LIST_X, "ly": LIST_Y, "lw": LIST_W, "lh": LIST_H, "ih": ITEM_H,
                "buttons": _buttons_xml(990), "bg": skin_fhd.background_xml(1920, 1080), "bgc": skin_fhd.BG_COLOR}


def _detail_skin() -> str:
    return """<screen name="PLMakerPlayerDetail" position="0,0" size="1920,1080" flags="wfNoBorder" backgroundColor="%(bgc)s">
	%(bg)s
	%(header)s
	<widget name="poster_ph" position="30,120" size="260,390" font="Regular;24" halign="center" valign="center" backgroundColor="#00303040" foregroundColor="#00909090" zPosition="1" />
	<widget name="poster" position="30,120" size="260,390" alphatest="blend" zPosition="2" />
	<widget name="season" position="30,525" size="260,120" font="Regular;24" halign="center" valign="top" foregroundColor="#00e0c040" transparent="1" />
	<widget name="title" position="320,115" size="1570,56" font="Regular;40" noWrap="1" transparent="1" />
	<widget name="meta" position="320,172" size="1570,38" font="Regular;27" foregroundColor="#00e0c040" noWrap="1" transparent="1" />
	<widget name="plot" position="320,215" size="1570,160" font="Regular;27" valign="top" transparent="1" />
	<widget name="extra" position="320,378" size="1570,64" font="Regular;25" foregroundColor="#00c8c8c8" valign="top" transparent="1" />
	<eLabel position="320,446" size="1570,2" backgroundColor="#00505050" />
	<widget name="actions_list" position="320,456" size="1570,424" itemHeight="%(dih)d" font="Regular;30" scrollbarMode="showOnDemand" transparent="1" />
	<eLabel position="30,888" size="1860,2" backgroundColor="#00505050" />
	<widget name="description" position="30,895" size="1860,85" font="Regular;26" valign="center" transparent="1" />
	%(buttons)s
</screen>""" % {"header": _header_xml(), "buttons": _buttons_xml(990), "dih": DETAIL_ITEM_H,
                "bg": skin_fhd.background_xml(1920, 1080), "bgc": skin_fhd.BG_COLOR}


_PLAYER_FHD = """<screen name="PLMakerPlayerPlayer" position="0,800" size="1920,280" flags="wfNoBorder" backgroundColor="#30000000">
	<widget source="session.CurrentService" render="Label" position="40,15" size="1840,50" font="Regular;34" transparent="1">
		<convert type="ServiceName">Name</convert>
	</widget>
	<widget source="session.CurrentService" render="Progress" position="40,85" size="1840,14" backgroundColor="#00404040" foregroundColor="#00e0a000">
		<convert type="ServicePosition">Position</convert>
	</widget>
	<widget source="session.CurrentService" render="Label" position="40,110" size="300,45" font="Regular;30" transparent="1">
		<convert type="ServicePosition">Position,ShowHours</convert>
	</widget>
	<widget source="session.CurrentService" render="Label" position="810,110" size="300,45" font="Regular;30" halign="center" transparent="1">
		<convert type="ServicePosition">Remaining,Negate,ShowHours</convert>
	</widget>
	<widget source="session.CurrentService" render="Label" position="1580,110" size="300,45" font="Regular;30" halign="right" transparent="1">
		<convert type="ServicePosition">Length,ShowHours</convert>
	</widget>
	<widget name="pm_hint" position="40,190" size="1840,60" font="Regular;24" foregroundColor="#00b0b0b0" transparent="1" />
</screen>"""

_NEXT_FHD = """<screen name="PLMakerPlayerNext" position="center,center" size="1000,300" title="Następny odcinek" backgroundColor="%s">
	%s
	<widget name="text" position="30,20" size="940,190" font="Regular;30" halign="center" valign="center" transparent="1" />
	%s
	%s
</screen>""" % (skin_fhd.BG_COLOR, skin_fhd.background_xml(1000, 300),
                skin_fhd.button_xml("key_red", "#009f1313", 30, 230, 450),
                skin_fhd.button_xml("key_green", "#001f771f", 520, 230, 450))


def _skin(xml: str) -> str:
    f = skin_fhd.factor()                  # HD 2/3, FHD 1, skorka UHD 2
    if f == 1.0:
        return xml
    return skin_fhd.scale_skin(xml, f)


def _sc(v: float) -> int:
    return int(round(v * skin_fhd.factor()))


def _text(x, y, w, h, text, font=0, right=False, color=None):
    flags = (RT_HALIGN_RIGHT if right else RT_HALIGN_LEFT) | RT_VALIGN_CENTER
    kw = {}
    if color is not None:                      # na podswietlonym wierszu szary tekst -> bialy (zolty zostaje)
        kw = {"color": color, "color_sel": _COLOR_SELECTED if color == _COLOR_GRAY else color}
    return MultiContentEntryText(pos=(_sc(x), _sc(y)), size=(_sc(w), _sc(h)), font=font, flags=flags,
                                 text=text, **kw)


def _list_actions(handlers: dict):
    """Kontekst PLMakerActions z keymap.xml wtyczki; gdy niewczytany - standardowe konteksty Enigmy."""
    ready = False
    try:
        from . import ui_lists
        ready = bool(ui_lists.keymap_ready())
    except Exception:  # noqa: BLE001
        ready = False
    if ready:
        return ActionMap(["PLMakerActions"], uisafe.guard_actions(dict((n, handlers.get(n, _noop)) for n in ACTION_NAMES)), -1)
    acts = dict(handlers)
    acts.setdefault("chplus", handlers.get("pageUp", _noop))
    acts.setdefault("chminus", handlers.get("pageDown", _noop))
    return ActionMap(_FALLBACK_CONTEXTS, uisafe.guard_actions(acts), -1)


def _noop():
    return None


def _err_text(exc) -> str:
    msg = getattr(exc, "message", None) or str(exc) or exc.__class__.__name__
    return log.mask(msg)


def crumbs_title(crumbs) -> str:
    """'Player › Filmy › Akcja'."""
    return CRUMB_SEP.join([ROOT] + [c for c in (crumbs or ()) if c])


# ---------------------------------------------------------------------------
# Kontekst PLMaker Player i usluga TV
# ---------------------------------------------------------------------------
class PlayerContext(object):
    def __init__(self, session, client, store, prev_service=None, account=None):
        self.session = session
        self.client = client
        self.store = store
        self.prev_service = prev_service
        self.account = account          # stan konta z pliku stanu albo z tla (bez sieci przed rysowaniem)

    @property
    def source_text(self) -> str:
        return pdata.source_line(getattr(self.client, "source", None), self.account)

    @property
    def options(self):
        return getattr(self.client, "options", None)


def _current_service(session):
    try:
        return session.nav.getCurrentlyPlayingServiceOrGroup()
    except Exception:  # noqa: BLE001
        return None


def _ref_str(ref) -> str:
    try:
        return ref.toString() if ref is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def restore_service(session, prev) -> bool:
    """Przywraca kanal TV sprzed wejscia do PLMaker Player. True gdy wywolano playService."""
    if prev is None:
        return False
    cur = _current_service(session)
    if cur is not None and _ref_str(cur) == _ref_str(prev):
        return False
    try:
        session.nav.playService(prev)
        return True
    except Exception as e:  # noqa: BLE001
        _log.warning("Player: nie mozna przywrocic kanalu TV: %s", _err_text(e))
        return False


def make_service_ref(refstr: str):
    try:
        from enigma import eServiceReference
    except ImportError:
        return None
    return eServiceReference(refstr)


# ---------------------------------------------------------------------------
# Wiersze list
# ---------------------------------------------------------------------------
def _plural(n: int, one: str, few: str, many: str) -> str:
    if n == 1:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def _caption(item) -> str:
    if item.get("kind") == KIND_EPISODE:
        return pdata.continue_label(item)
    return item.get("title_clean") or pdata.parse_title(item.get("name"))[0] or item.get("name", "")


def row_label(mode: str, item) -> str:
    if mode in ("start", "search_home"):
        return item.get("label", "")
    if mode in ("vod_cats", "series_cats"):
        return pdata.category_title(item.get("name", ""))
    if item.get("kind") == "job":
        return item["job"].filename
    if item.get("kind") == KIND_CATCHUP:
        return "%s   %s" % (pdata.catchup_when(item), item.get("name", ""))
    if item.get("kind") == KIND_EPISODE:
        lbl = pdata.episode_label(item)
        series = pdata.parse_title(item.get("series_name"))[0] if item.get("series_name") else ""
        if mode in ("continue", "recent") and series and series not in lbl:
            lbl = "%s – %s" % (series, lbl)
        return lbl
    return item.get("title_clean") or item.get("name", "")


def row_right(mode: str, item, store=None) -> str:
    if mode in ("start", "search_home"):
        return item.get("right", "")
    if mode in ("vod_cats", "series_cats"):
        return {"pl": "polskie", "foreign": "zagraniczne"}.get(item.get("country"), "")
    kind = item.get("kind")
    if kind == "job":
        return item["job"].line()
    if kind == KIND_CATCHUP:
        return "%d min" % int(item.get("duration_min") or 0)
    if kind == pdata.KIND_LIVE:
        days = int(item.get("days") or 0)
        return ("archiwum %d %s" % (days, "dzień" if days == 1 else "dni")) if days else "archiwum"
    if mode == "continue":
        pct = pdata.progress_of(item)
        return ("%d%%  " % pct if pct else "") + fmt_time(item.get("pos", 0))
    parts = []
    if kind in (KIND_VOD, KIND_SERIES):
        tags = pdata.row_tags(item)             # '2002 · 4K · PL lektor' - tylko dane z listy
        if tags:
            parts.append(tags)
        if item.get("rating"):
            parts.append("★ %s" % item["rating"])
    if store is not None and mode == "favourites" and store.is_missing(item):
        parts.append("niedostępne")
    if mode in ("search", "recent", "favourites"):
        parts.append({KIND_VOD: "Film", KIND_SERIES: "Serial", KIND_EPISODE: "Odcinek"}.get(kind, ""))
    if kind == KIND_EPISODE and item.get("duration"):
        parts.append("%d min" % max(1, int(item["duration"]) // 60))
    if store is not None and kind in (KIND_VOD, KIND_EPISODE):
        resume = store.get_resume(item)
        if resume:
            parts.append("▶ %s" % fmt_time(resume))
        elif store.is_watched(item):
            parts.append("✓")
    return "   ".join(p for p in parts if p)


def _meta(item) -> str:
    parts = []
    if item.get("kind") == KIND_SERIES:
        parts.append("Serial")
    if item.get("year"):
        parts.append(str(item["year"]))
    if item.get("duration"):
        parts.append(fmt_time(item["duration"]))
    if item.get("rating"):
        parts.append("★ %s / 10" % item["rating"])
    if item.get("quality"):
        parts.append(str(item["quality"]))
    b = pdata.badges(item)
    if b:
        parts.append(b)
    return "   ·   ".join(parts)


def facts_text(item) -> str:
    """Prawy panel listy: tylko dane z listy (bez sieci i bez okladek)."""
    if not item:
        return ""
    if item.get("kind") == KIND_CATCHUP:
        return "\n".join([item.get("name", ""), item.get("channel", ""), pdata.catchup_when(item),
                          "Czas: %d min" % int(item.get("duration_min") or 0)])
    if item.get("kind") == pdata.KIND_LIVE:
        return "\n".join(x for x in (item.get("name", ""), item.get("category", "")) if x)
    lines = [_caption(item)]
    version = " · ".join(x for x in (item.get("quality") or "", pdata.badges(item)) if x)
    if item.get("kind") in (KIND_VOD, KIND_SERIES) and version:
        lines.append("Wersja: %s" % version)          # te same znaczniki co w wierszu listy
    if item.get("year"):
        lines.append("Rok: %s" % item["year"])
    if item.get("rating"):
        lines.append("Ocena: %s / 10" % item["rating"])
    if item.get("duration"):
        lines.append("Czas: %s" % fmt_time(item["duration"]))
    if item.get("genre"):
        lines.append("Gatunek: %s" % item["genre"])
    if item.get("director"):
        lines.append("Reżyseria: %s" % item["director"])
    return "\n".join(l for l in lines if l)


def details_text(item) -> str:
    """INFO: pelny opis."""
    txt = facts_text(item)
    if item.get("cast"):
        txt += "\nObsada: %s" % item["cast"]
    if item.get("plot"):
        txt += "\n\n%s" % item["plot"]
    return txt or "Brak opisu."


def status_text(ctx, mode: str, n_items: int = 0, index: int = 0, loading: bool = False) -> str:
    """Drugi wiersz naglowka: zrodlo i konto (start), jezyk, sortowanie, strona listy."""
    store = ctx.store
    parts = []
    if mode == "start":
        parts.append(ctx.source_text)
    parts.append("Język: %s" % pdata.lang_filter_label(store.lang_filter))
    if mode in SORT_MODES:
        parts.append("Sortowanie: %s" % pdata.sort_label(store.sort))
    if loading:
        parts.append(LOADING)
    elif mode != "start" and n_items > PAGE:
        first = (index // PAGE) * PAGE
        parts.append("%d–%d z %d" % (first + 1, min(n_items, first + PAGE), n_items))
    elif mode != "start" and n_items:
        parts.append("%d %s" % (n_items, _plural(n_items, "pozycja", "pozycje", "pozycji")))
    return log.mask("   ·   ".join(p for p in parts if p))


# ---------------------------------------------------------------------------
# Ekran listy (start, wyszukiwanie, kategorie, tytuly, Kontynuuj, Ulubione, archiwum, pobrane)
# ---------------------------------------------------------------------------
class PlayerScreen(SafeScreen, Screen):
    """Jeden ekran listy w trybach: start, search_home, vod_cats, series_cats, vod, series, search, continue,
    recent, favourites, archive, archive_epg, downloads. Dane z loader() w watku roboczym; rysowana jest
    tylko widoczna strona listy (PAGE wierszy)."""

    def __init__(self, session, ctx: PlayerContext, mode: str = "start", crumbs=(), items=None,
                 loader: Optional[Callable] = None, data=None):
        self.skin = _skin(_list_skin())
        self.skinName = "PLMakerPlayerList"
        Screen.__init__(self, session)
        self.ctx = ctx
        self.mode = mode
        self.crumbs = tuple(crumbs or ())
        self.data = data or {}
        self._all = list(items or [])
        self.entries = []
        self._index = 0
        self._page_start = -1
        self._closed = False
        self._dlTimer = None
        self._loading = False
        self._error = ""
        self._loader = loader
        self["list"] = MenuList([], False, content=_eListboxPythonMultiContent) \
            if _eListboxPythonMultiContent is not None else MenuList([])
        for name in ("status", "facts", "plot", "description", "pv_facts", "pv_poster_ph"):
            self[name] = Label("")
        # podglad "Kontynuuj ogladanie" na starcie: okladka (leniwie, ta sama pamiec co szczegoly) + opis
        self["pv_poster"] = Pixmap()
        self._pvInfo = {}                  # item_key -> opis z get_vod_info/get_series_info
        self._pvKey = ""
        self._pvBusy = False               # najwyzej jedno pobieranie opisu naraz (panel: 1 zapytanie/s)
        self._pvPoster = LazyPoster(ctx.client, self["pv_poster"], self["pv_poster_ph"],
                                    pdata.posters_enabled(ctx.options))
        self._pvTimer = compat.new_timer(uisafe.guard(self._pvFetch, "Player: podglad", owner=self))
        self._dlBytes = 0                  # szukanie: ile MB katalogu juz pobrano (licznik na ekranie)
        self._sTimer = compat.new_timer(uisafe.guard(self._searchTick, "Player: szukanie", owner=self))
        self._pvShow(False)
        for k in ("key_red", "key_green", "key_yellow", "key_blue"):
            self[k] = StaticText("")
        self["actions"] = _list_actions(dict((n, getattr(self, "_act_" + n)) for n in ACTION_NAMES))
        self.onLayoutFinish.append(self._layoutFinished)
        self.onClose.append(self._markClosed)
        self.setTitle(crumbs_title(self.crumbs))
        if mode == "start" or mode in STORE_MODES:
            self._all = self._storeRows()
        self._applyFilter()
        self._render(0)
        if loader is not None:
            self._startLoad()
        if mode == "downloads":            # postep pobierania odswiezany co 2 s (tylko na tym ekranie)
            self._dlTimer = compat.new_timer(uisafe.guard(self.refreshRows, "Player: pobrane", owner=self))
            self._dlTimer.start(2000, False)

    # --- cykl zycia
    def _markClosed(self):
        self._closed = True
        try:
            if self._dlTimer is not None:
                self._dlTimer.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._pvTimer.stop()
            self._sTimer.stop()
        except Exception:  # noqa: BLE001
            pass
        self._searchBytes(False)
        self._pvPoster.cancel()

    def _layoutFinished(self):
        lst = self["list"]
        try:
            lst.enableAutoNavigation(False)
        except Exception:  # noqa: BLE001
            pass
        try:
            if _gFont is not None:
                lst.l.setFont(0, _gFont("Regular", _sc(FONT_ROW)))
                lst.l.setFont(1, _gFont("Regular", _sc(FONT_ROW_SMALL)))
            lst.l.setItemHeight(_sc(ITEM_H))
        except Exception as e:  # noqa: BLE001
            _log.debug("Player: czcionki listy: %s", e)
        self._page_start = -1
        self._render()

    # --- dane
    def _storeRows(self) -> List[dict]:
        store = self.ctx.store
        if self.mode == "start":
            return start_rows(store)
        if self.mode == "search_home":
            rows = [{"key": "new", "label": "Nowe wyszukiwanie…", "right": "żółty",
                     "hint": "Wpisz fragment tytułu – wielkość liter, polskie znaki i „PL” nie mają znaczenia."}]
            for q in store.recent_searches():
                rows.append({"key": "q", "q": q, "label": "„%s”" % q, "right": "ostatnio",
                             "hint": "OK – szukaj ponownie „%s”." % q})
            return rows
        if self.mode == "downloads":
            return [{"kind": "job", "job": j, "name": j.filename} for j in _download_manager(self.ctx).snapshot()]
        if self.mode == "continue":
            return store.continue_items()
        if self.mode == "recent":
            return store.recent_items()
        return store.favourites()

    def refreshRows(self):
        """Po powrocie z odtwarzacza lub podekranu: liczniki, pozycje wznowienia, filtr jezyka."""
        if self._closed:
            return
        if self.mode == "start" or self.mode in STORE_MODES:
            self._all = self._storeRows()
        self._applyFilter()
        self._render()

    def refreshStatus(self):
        if not self._closed:
            self._updateTexts()

    def _searchBytes(self, on: bool):
        http = getattr(getattr(self.ctx, "client", None), "http", None)
        if http is None or not hasattr(http, "on_bytes"):
            return
        try:
            http.on_bytes = (lambda n: setattr(self, "_dlBytes", n)) if on else None
        except Exception:  # noqa: BLE001
            pass

    def _searchTick(self):
        if self._loading and not self._closed:
            self._updateTexts()
        else:
            self._sTimer.stop()

    def _startLoad(self, force=False):
        self._loading = True
        self._error = ""
        self._updateTexts()
        if self.mode == "search":
            self._dlBytes = 0
            self._searchBytes(True)
            self._sTimer.start(1000, False)

        def done(result):
            if self._closed:
                return
            self._searchBytes(False)
            self._loading = False
            self._all = list(result or [])
            self._applyFilter()
            self._render(0)

        def failed(exc):
            if self._closed:
                return
            self._searchBytes(False)
            self._loading = False
            self._error = NET_ERROR
            _log.warning("Player (%s): %s", self.mode, _err_text(exc))
            self._render(0)

        compat.run_in_thread(self._loader, bool(force), on_done=done, on_error=failed)

    def _applyFilter(self):
        store = self.ctx.store
        lf = store.lang_filter
        if self.mode in ("vod_cats", "series_cats"):
            self.entries = pdata.order_categories(self._all, lf)
        elif self.mode in ("vod", "series"):
            self.entries = pdata.sort_items([i for i in self._all if pdata.lang_filter_match(i, lf)], store.sort)
        elif self.mode == "search":
            self.entries = [i for i in self._all if pdata.lang_filter_match(i, lf)]
        else:
            self.entries = list(self._all)

    # --- lista (tylko widoczna strona)
    def current(self) -> Optional[dict]:
        if not self.entries:
            return None
        self._index = max(0, min(len(self.entries) - 1, self._index))
        return self.entries[self._index]

    def _entries(self, start: int) -> list:
        w = LIST_W
        right_w = 420
        out = []
        store = self.ctx.store
        for i in range(start, min(len(self.entries), start + PAGE)):
            item = self.entries[i]
            right = row_right(self.mode, item, store)
            color = _COLOR_RESUME if ("▶" in right or self.mode == "continue" or item.get("key") == "resume") \
                else _COLOR_GRAY
            out.append([(i,),
                        _text(15, 0, w - 40 - (right_w if right else 0), ITEM_H, log.mask(row_label(self.mode, item))),
                        _text(w - 15 - right_w, 0, right_w, ITEM_H, right, 1, right=True, color=color)])
        return out

    def _render(self, keep_index: Optional[int] = None):
        idx = self._index if keep_index is None else keep_index
        self._index = max(0, min(len(self.entries) - 1, idx)) if self.entries else 0
        self._page_start = -1
        self._showPage()
        self._afterMove()

    def _showPage(self):
        start = (self._index // PAGE) * PAGE
        if start != self._page_start:
            self._page_start = start
            try:
                self["list"].setList(self._entries(start))
            except Exception as e:  # noqa: BLE001
                _log.debug("Player: setList: %s", e)
        try:
            if self.entries:
                self["list"].moveToIndex(self._index - start)
        except Exception:  # noqa: BLE001
            pass

    def _goto(self, idx: int):
        n = len(self.entries)
        if n <= 0:
            return
        self._index = max(0, min(n - 1, idx))
        self._showPage()
        self._afterMove()

    def _nav(self, delta: int, wrap: bool):
        n = len(self.entries)
        if n <= 0:
            return
        cur = self._index
        self._goto((cur + delta) % n if wrap else max(0, min(n - 1, cur + delta)))

    def _afterMove(self):
        if not self._closed:
            self._updateTexts()
            self._pvFocus()

    # --- podglad pozycji "Kontynuuj ogladanie" (start): bez sieci w watku GUI, 400 ms po ostatnim ruchu
    def _pvItem(self) -> Optional[dict]:
        if self.mode in PLOT_MODES:          # 2.1.4: listy i wyniki - pelny opis po prawej (get_*_info)
            row = self.current()
            if row and row.get("kind") in (KIND_VOD, KIND_SERIES, KIND_EPISODE) and not row.get("plot"):
                return row
            return None
        row = self.current() if self.mode == "start" else None
        return row.get("item") if row and row.get("key") == "resume" else None

    def _pvShow(self, on: bool):
        for name in ("pv_poster_ph", "pv_facts"):
            try:
                if on:
                    self[name].show()
                else:
                    self[name].hide()
            except Exception:  # noqa: BLE001
                pass

    def _pvFocus(self):
        it = self._pvItem()
        key = pdata.item_key(it) if it else ""
        if key == self._pvKey:
            return
        self._pvKey = key
        try:
            self._pvTimer.stop()
        except Exception:  # noqa: BLE001
            pass
        self._pvPoster.reset()               # przerywa pobieranie poprzedniej okladki
        if self.mode not in PLOT_MODES:
            self._pvShow(bool(it))
        if it is not None:
            self._pvTimer.start(PREVIEW_DELAY_MS, True)

    def _pvFetch(self):
        it = self._pvItem()
        if it is None or self._closed:
            return
        key = pdata.item_key(it)
        if key != self._pvKey:
            return
        info = self._pvInfo.get(key)
        if self.mode in PLOT_MODES:
            if info is None and not self._pvBusy:      # w toku: biezaca pozycja po jego koncu (_pvDone)
                self._pvBusy = True
                compat.run_in_thread(pdata.fetch_preview, self.ctx.client, dict(it),
                                     on_done=lambda res, k=key: self._pvDone(k, res),
                                     on_error=lambda exc, k=key: self._pvFailed(k, exc))
            return
        icon = (info or {}).get("icon") or it.get("icon") or ""
        if icon:
            self._pvPoster.request(icon)
        if info is not None:
            if not icon:
                self._pvPoster.request("")
            return
        if self._pvBusy:
            return
        self._pvBusy = True
        compat.run_in_thread(pdata.fetch_preview, self.ctx.client, dict(it),
                             on_done=lambda res, k=key: self._pvDone(k, res),
                             on_error=lambda exc, k=key: self._pvFailed(k, exc))

    def _pvDone(self, key, info):
        self._pvBusy = False
        if self._closed:
            return
        self._pvInfo[key] = dict(info or {})
        if key != self._pvKey:
            # pozycje przewiniete w trakcie pomijamy - pobieramy tylko te, na ktorej stoi kursor
            if self._pvKey and self._pvKey not in self._pvInfo:
                self._pvTimer.start(PREVIEW_DELAY_MS, True)
            return
        self._updateTexts()
        if self.mode in PLOT_MODES:
            return
        it = self._pvItem() or {}
        self._pvPoster.request(self._pvInfo[key].get("icon") or it.get("icon") or "")

    def _pvFailed(self, key, exc):
        _log.info("Player: podglad niedostepny: %s", _err_text(exc))
        self._pvDone(key, {})

    def _searchingText(self) -> str:
        client = self.ctx.client
        try:
            if client.catalog_known():       # bez czytania dysku: to watek GUI
                return SEARCHING_LOCAL
        except Exception:  # noqa: BLE001
            pass
        mb = getattr(self, "_dlBytes", 0)
        return SEARCHING + ("\nPobrano %.1f MB" % (mb / 1048576.0) if mb else "")

    def _emptyText(self) -> str:
        if self.mode == "search":
            if self._all:
                return empty_filtered_text(self.ctx.store.lang_filter)
            return search_empty_text(self.data.get("query", ""))
        if self._all and self.mode in LANG_MODES:
            return empty_filtered_text(self.ctx.store.lang_filter)
        return EMPTY_TEXT.get(self.mode, EMPTY)

    def _updateTexts(self):
        item = self.current()
        store = self.ctx.store
        if self._loading:
            desc = (self._searchingText() if self.mode == "search" else LOADING)
        elif self._error:
            desc = self._error
        elif not self.entries:
            desc = self._emptyText()
        elif self.mode == "start" and item is not None and item.get("key") != "resume":
            desc = HELP["start"]               # 2.0: opis pozycji jest w prawym panelu, pasek mowi o klawiszach
        elif self.mode in ("start", "search_home") and item is not None:
            desc = item.get("hint", "")
        else:
            desc = HELP.get(self.mode, "")
        self["description"].setText(log.mask(desc))
        self["status"].setText(status_text(self.ctx, self.mode, len(self.entries), self._index, self._loading))
        facts, plot, pv = "", "", ""
        if item is not None and self.mode not in ("start", "search_home", "vod_cats", "series_cats", "downloads"):
            facts = facts_text(item)
            plot = item.get("plot") or ""
            if not plot and self.mode in PLOT_MODES and item.get("kind") in (KIND_VOD, KIND_SERIES, KIND_EPISODE):
                k = pdata.item_key(item)
                plot = (self._pvInfo.get(k) or {}).get("plot") or ("" if k in self._pvInfo else LOADING)
        elif item is not None and self.mode == "start" and item.get("key") == "resume":
            it = item["item"]
            pv, plot = pdata.resume_preview(it, self._pvInfo.get(pdata.item_key(it)))
            if not plot and pdata.item_key(it) not in self._pvInfo:
                plot = LOADING
        elif item is not None and self.mode == "start":
            # 2.0 (zrzuty z dekodera): prawy panel startu byl pusty - teraz mowi, co jest pod pozycja
            title = str(item.get("label", "")).rstrip(" ›…").strip()
            facts = "\n\n".join(x for x in (title, item.get("hint", "")) if x)
        elif item is not None and self.mode in ("vod_cats", "series_cats"):
            facts = "%s\n\nNazwa u dostawcy: %s" % (pdata.category_title(item.get("name", "")), item.get("name", ""))
            if item.get("country") == "foreign":
                plot = "Kategoria zagraniczna – ukryta przy języku „Polskie”."
        self["facts"].setText(log.mask(facts))
        self["pv_facts"].setText(log.mask(pv))
        self["plot"].setText(log.mask(plot))
        self["key_red"].setText("Wstecz")
        self["key_green"].setText(self._greenLabel(item))
        self["key_yellow"].setText("Szukaj")
        self["key_blue"].setText("Język: %s" % pdata.lang_filter_label(store.lang_filter))

    def _greenLabel(self, item) -> str:
        if self.mode in SORT_MODES:
            return "Sortuj: %s" % pdata.sort_label(self.ctx.store.sort)
        if item is None or self.mode == "downloads":
            return ""
        if self.mode == "continue" or item.get("key") == "resume":
            return "Wznów"
        if self.mode == "search_home":
            return "Szukaj"
        if item.get("kind") in (KIND_CATCHUP,) or (item.get("kind") == KIND_EPISODE):
            return "Odtwórz"
        if item.get("kind") in (KIND_VOD, KIND_SERIES):
            return "Szczegóły"
        return "Otwórz"

    # --- dialogi
    def _message(self, text, kind="info", callback=None):
        t = {"info": MessageBox.TYPE_INFO, "error": MessageBox.TYPE_ERROR}.get(kind, MessageBox.TYPE_INFO)
        if callback is None:
            uisafe.open_screen(self.session, None, MessageBox, log.mask(text), t)
        else:
            uisafe.open_screen(self.session, lambda *a: callback(), MessageBox, log.mask(text), t)

    def _choice(self, title, items, callback):
        uisafe.open_screen(self.session, lambda choice=None: callback(choice[1] if choice else None), ChoiceBox,
                                      title=title, list=list(items))

    def _open(self, mode, crumb, items=None, loader=None, data=None):
        uisafe.open_screen(self.session, self._childClosed, PlayerScreen, self.ctx, mode, self.crumbs + (crumb,),
                                      items, loader, data)

    def _childClosed(self, *args):
        self.refreshRows()

    def afterPlayback(self, *args):
        self.refreshRows()

    def setLangFilter(self, value):
        """Filtr jezyka (Polskie / Wszystkie / Obce) - zapamietany w player.json."""
        self.ctx.store.set_lang_filter(value)
        self.ctx.store.save()
        self._applyFilter()
        self._render(0)

    # --- akcje
    def _act_ok(self):
        item = self.current()
        if item is None or self._loading:
            return
        client = self.ctx.client
        m = self.mode
        if m == "favourites" and self.ctx.store.is_missing(item):
            def drop(answer, gone=item):
                if answer == "yes":
                    self.ctx.store.toggle_favourite(gone)
                    self.ctx.store.save()
                    self.refreshRows()

            self._choice("Usunąć niedostępną pozycję?",
                         [("Zostaw", "no"), ("Usuń", "yes")], drop)
            return
        if m == "start":
            self._openStart(item)
        elif m == "search_home":
            if item["key"] == "new":
                open_search_keyboard(self)
            else:
                run_search(self, item["q"])
        elif m == "downloads":
            self._act_menu()
        elif m == "vod_cats":
            cid = item["id"]
            self._gated(item.get("name", ""), lambda: self._open(
                "vod", pdata.category_title(item["name"]), loader=lambda force=False: client.get_vod_streams(cid, force)))
        elif m == "series_cats":
            cid = item["id"]
            self._gated(item.get("name", ""), lambda: self._open(
                "series", pdata.category_title(item["name"]), loader=lambda force=False: client.get_series(cid, force)))
        elif m == "archive":
            ch = dict(item)
            self._open("archive_epg", item.get("name", ""),
                       loader=lambda force=False: client.get_archive_epg(ch, force))
        elif item.get("kind") == KIND_CATCHUP:
            self.playCatchup(item)
        elif m == "continue" and item.get("kind") in (KIND_VOD, KIND_EPISODE):
            resume_now(self, item)
        elif item.get("kind") in (KIND_VOD, KIND_SERIES):
            open_detail(self, item)
        elif item.get("kind") == KIND_EPISODE:
            play_episode(self, item)

    def _gated(self, category, go):
        """Eksperymentalna blokada rodzicielska: kategoria zablokowana -> PIN. Wylaczona -> go() od razu."""
        try:
            from . import experimental
        except Exception:  # noqa: BLE001
            go()
            return
        try:
            experimental.parental_gate(self.session, category, go, self.ctx.options)
        except Exception as e:  # noqa: BLE001
            _log.warning("Blokada rodzicielska: %s", _err_text(e))

    def _openStart(self, row):
        key = row["key"]
        client = self.ctx.client
        if key == "resume":
            resume_now(self, row["item"])
        elif key == "search":
            self._open("search_home", "Szukaj")
        elif key == "vod":
            self._open("vod_cats", "Filmy", loader=client.get_vod_categories)
        elif key == "series":
            self._open("series_cats", "Seriale", loader=client.get_series_categories)
        elif key == "archive":
            self._open("archive", "Archiwum TV", loader=client.get_archive_channels)
        elif key == "new_episodes":
            self._open("new_episodes", "Nowe odcinki", items=_new_episode_items(self.ctx.store))
        else:
            self._open(key, row["label"].rstrip(" ›…"))

    def _act_green(self):
        """Zielony: na listach tytulow - sortowanie (Najnowsze / A–Z / Ocena), gdzie indziej - glowna akcja."""
        if self.mode in SORT_MODES:
            self.ctx.store.cycle_sort()
            self.ctx.store.save()
            self._applyFilter()
            self._render(0)
            return
        if self.mode != "downloads":
            self._act_ok()

    def _act_cancel(self):
        self.close()

    def _act_red(self):
        self.close()

    def _act_yellow(self):
        """Zolty = szukaj (z kazdego ekranu)."""
        open_search_keyboard(self)

    def _act_text(self):
        self._act_yellow()

    def _act_blue(self):
        """Niebieski = jezyk: Polskie -> Wszystkie -> Obce (stan widac w naglowku)."""
        self.ctx.store.cycle_lang_filter()
        self.ctx.store.save()
        self._applyFilter()
        self._render(0)
        try:
            compat.add_popup(pdata.LANG_FILTER_HELP[self.ctx.store.lang_filter], "info", 3)
        except Exception:  # noqa: BLE001
            pass

    def _act_info(self):
        item = self.current()
        if item is None:
            self._message(HELP.get(self.mode, ""))
            return
        if self.mode in ("start", "search_home"):
            if item.get("key") == "resume":
                self._message(details_text(item["item"]))
            else:
                self._message(item.get("hint", ""))
            return
        if self.mode in ("vod_cats", "series_cats", "downloads"):
            self._message(item.get("name", ""))
            return
        if item.get("kind") in (KIND_VOD, KIND_SERIES):
            open_detail(self, item)
            return
        self._message(details_text(item))

    def _act_menu(self):
        """MENU = opcje podswietlonej pozycji."""
        row = self.current()
        item = row.get("item") if (row or {}).get("key") == "resume" else row
        opts = []
        kind = (item or {}).get("kind")
        store = self.ctx.store
        if self.mode == "downloads":
            job = (item or {}).get("job")
            if job is not None and job.status in ("queued", "running"):
                opts.append(("Anuluj pobieranie", "dl_cancel"))
            opts.append(("Wyczyść zakończone", "dl_clear"))
        if kind in (KIND_VOD, KIND_SERIES):
            opts.append(("Szczegóły ›", "detail"))
            opts.append(("Usuń z ulubionych" if store.is_favourite(item) else "Dodaj do ulubionych", "fav"))
        if kind in (KIND_VOD, KIND_EPISODE):
            if store.get_resume(item):
                opts.append(("Odtwórz od początku", "restart"))
            opts.append(("Pobierz na dysk", "download"))
        if (self.mode == "continue" or (row or {}).get("key") == "resume") and item is not None:
            opts.append(("Usuń z listy „Kontynuuj oglądanie”", "drop_resume"))
        if self.mode == "recent" and item is not None:
            opts.append(("Usuń z listy „Ostatnio oglądane”", "drop_recent"))
        if self.mode == "new_episodes" and item is not None:
            opts.append(("Usuń z listy „Nowe odcinki”", "drop_new"))
        if self.mode in ("continue", "recent", "favourites") and item is not None:
            opts.append(("Wyczyść całą listę…", "clear_list"))
        if self.mode == "start":
            opts.append(("Ostatnio oglądane ›", "recent"))
            opts.append(("Kontynuuj oglądanie – cała lista ›", "continue"))
        if self.mode == "search_home" and store.recent_searches():
            opts.append(("Wyczyść ostatnie wyszukiwania", "clear_searches"))
        if self.mode in LANG_MODES:
            opts.append(("Język: %s ›" % pdata.lang_filter_label(store.lang_filter), "lang"))
        if self.mode in SORT_MODES:
            opts.append(("Sortowanie: %s ›" % pdata.sort_label(store.sort), "sort"))
        if self._loader is not None:
            opts.append(("Odśwież listę", "refresh"))
        if not opts:
            return

        def chosen(key):
            if key == "restart":
                store.clear_resume(item)
                store.save()
                if kind == KIND_EPISODE:
                    play_episode(self, item, 0)
                else:
                    start_player(self.session, self.ctx, [item], 0, 0, callback=self.afterPlayback)
            elif key == "detail":
                open_detail(self, item)
            elif key == "download":
                start_download(self.session, self.ctx, item)
            elif key == "fav":
                store.toggle_favourite(item)
                store.save()
                self.refreshRows()
            elif key == "drop_resume":
                store.clear_resume(item)
                store.save()
                self.refreshRows()
            elif key == "drop_recent":
                store.remove_recent(item)
                store.save()
                self.refreshRows()
            elif key == "drop_new":
                _drop_new_episode(item)
                self._all = [i for i in self._all if i is not item]
                self.refreshRows()
            elif key == "clear_list":
                def sure(answer, which=self.mode):
                    if answer == "yes":
                        store.clear_list(which)
                        store.save()
                        self.refreshRows()

                self._choice("Wyczyścić całą listę?", [("Nie", "no"), ("Tak, wyczyść", "yes")], sure)
            elif key == "clear_searches":
                store.clear_searches()
                store.save()
                self.refreshRows()
            elif key in ("recent", "continue"):
                self._open(key, {"recent": "Ostatnio oglądane", "continue": "Kontynuuj oglądanie"}[key])
            elif key == "lang":
                self._choice("Język filmów i seriali", [(lbl, k) for k, lbl in pdata.LANG_FILTERS],
                             lambda k: k and self.setLangFilter(k))
            elif key == "sort":
                self._choice("Sortowanie", [(lbl, k) for k, lbl in pdata.SORT_MODES], self._setSort)
            elif key == "refresh":
                self._startLoad(force=True)
            elif key == "dl_cancel":
                _download_manager(self.ctx).cancel(item["job"])
                self.refreshRows()
            elif key == "dl_clear":
                _download_manager(self.ctx).clear_finished()
                self.refreshRows()

        self._choice("Opcje", opts, chosen)

    def _setSort(self, key):
        if not key:
            return
        store = self.ctx.store
        while store.sort != key:
            store.cycle_sort()
        store.save()
        self._applyFilter()
        self._render(0)

    def _act_up(self):
        self._nav(-1, True)

    def _act_down(self):
        self._nav(1, True)

    def _act_left(self):
        self._nav(-PAGE, False)

    def _act_right(self):
        self._nav(PAGE, False)

    def _act_pageUp(self):
        self._nav(-PAGE, False)

    def _act_pageDown(self):
        self._nav(PAGE, False)

    # --- odtwarzanie
    def playEpisode(self, item):
        play_episode(self, item)

    def playCatchup(self, item):
        """Audycja z archiwum: sprawdzenie formatu adresu w tle (timeshift / timeshift.php), potem odtwarzacz."""
        client = self.ctx.client

        def done(resolved):
            if self._closed:
                return
            self._loading = False
            self._updateTexts()
            start_player(self.session, self.ctx, [resolved], 0, 0, callback=self.afterPlayback)

        def failed(exc):
            if self._closed:
                return
            self._loading = False
            self._updateTexts()
            _log.info("Archiwum TV: %s", _err_text(exc))
            self._message("Nie udało się włączyć audycji. Sprawdź internet i spróbuj ponownie.", "error")

        self._loading = True
        self._updateTexts()
        compat.run_in_thread(client.resolve_catchup, item, on_done=done, on_error=failed)

    def play(self, playlist, index):
        play(self, playlist, index)


def _new_episode_items(store) -> List[dict]:
    try:
        from . import episodes_watch
        return episodes_watch.row_items(episodes_watch.get_watch(), store)
    except Exception as e:  # noqa: BLE001
        _log.debug("Nowe odcinki: %s", e)
        return []


def _drop_new_episode(item) -> None:
    try:
        from . import episodes_watch
        episodes_watch.get_watch().dismiss(item)
    except Exception as e:  # noqa: BLE001
        _log.debug("Nowe odcinki: %s", e)


def start_rows(store) -> List[dict]:
    """Menu startowe (bez sieci): Kontynuuj ogladanie (+ 3 ostatnie z postepem), Szukaj, Filmy, Seriale,
    Archiwum TV, Ulubione, Pobrane."""
    rows = []
    cont = store.continue_items()
    if cont:
        rows.append({"key": "continue", "label": "Kontynuuj oglądanie ›", "right": str(len(cont)),
                     "hint": "Wszystkie przerwane filmy i odcinki. Trzy ostatnie są poniżej – OK wznawia od razu."})
        for it in cont[:3]:
            pct = pdata.progress_of(it)
            rows.append({"key": "resume", "item": it, "label": "      ▶  %s" % pdata.continue_label(it),
                         "right": ("%d%% · " % pct if pct else "") + fmt_time(it.get("pos", 0)),
                         "hint": "OK – wznów od %s.  MENU – od początku albo usuń z listy." % fmt_time(it.get("pos", 0))})
    try:   # eksperymentalne: "Nowe odcinki ›" (tylko gdy wlaczone i sa nowe odcinki)
        from . import experimental
        new_eps = experimental.episodes_start_row(store)
    except Exception:  # noqa: BLE001
        new_eps = None
    if new_eps:
        rows.append(new_eps)
    counts = {"favourites": len(store.favourites())}
    dl = _downloads_running()
    for key, lbl, hint in START_ROWS:
        right = str(counts[key]) if counts.get(key) else ""
        if key == "search":
            right = "żółty przycisk"
        if key == "downloads" and dl:
            right = dl
        rows.append({"key": key, "label": lbl, "hint": hint, "right": right})
    return rows


# ---------------------------------------------------------------------------
# Szukaj (zolty z kazdego ekranu): klawiatura -> wyniki z filmow i seriali
# ---------------------------------------------------------------------------
def open_search_keyboard(screen, text: str = ""):
    def done(value=None):
        value = (value or "").strip()
        if value:
            run_search(screen, value)

    uisafe.open_screen(screen.session, done, VirtualKeyBoard, title="Szukaj filmu lub serialu (fragment tytułu)",
                                    text=text)


def run_search(screen, query: str):
    """Zapamietuje zapytanie i otwiera liste wynikow (szukanie w tle; filtr jezyka na ekranie)."""
    ctx = screen.ctx
    ctx.store.add_search(query)
    ctx.store.save()
    client = ctx.client
    crumbs = tuple(getattr(screen, "crumbs", ()) or ())
    if not crumbs or crumbs[-1] != "Szukaj":
        crumbs = ("Szukaj",)
    hidden = _parental_hidden(ctx)
    uisafe.open_screen(screen.session, getattr(screen, "_childClosed", _noop_cb), PlayerScreen, ctx, "search",
                                    crumbs + ("„%s”" % query,), None,
                                    (lambda force=False: client.search(query, "all", hidden_category=hidden)),
                                    {"query": query})


def _parental_hidden(ctx):
    """Eksperymentalna blokada rodzicielska: wyniki z zablokowanych kategorii ukryte (wylaczona -> None)."""
    try:
        from . import experimental
        return experimental.parental_hidden(getattr(ctx, "options", None))
    except Exception as e:  # noqa: BLE001
        _log.warning("Blokada rodzicielska: %s", _err_text(e))
        return None


# ---------------------------------------------------------------------------
# Odtwarzanie z list: wznowienie od razu, odcinki z kolejnymi
# ---------------------------------------------------------------------------
def _set_loading(host, value: bool):
    try:
        host._loading = value
        host._updateTexts()
    except Exception:  # noqa: BLE001
        pass


def play_episode(host, item, start: Optional[int] = None):
    """Odcinek z Kontynuuj/Ostatnio: dociaga liste odcinkow serialu (kolejne wlacza sie same).
    start=None - pytanie o wznowienie; liczba - start od razu od tej pozycji."""
    def go(playlist, idx):
        if start is None:
            play(host, playlist, idx)
        else:
            start_player(host.session, host.ctx, playlist, idx, start, callback=getattr(host, "afterPlayback", None))

    sid = item.get("series_id")
    if not sid:
        go([item], 0)
        return
    client = host.ctx.client

    def done(info):
        if getattr(host, "_closed", False):
            return
        _set_loading(host, False)
        eps = info.get("episodes") or []
        idx = next((i for i, e in enumerate(eps) if e.get("id") == item.get("id")), None)
        if idx is None:
            go([item], 0)
        else:
            go(eps, idx)

    def failed(exc):
        if getattr(host, "_closed", False):
            return
        _set_loading(host, False)
        _log.info("Player: lista odcinkow niedostepna (%s) - odtwarzam pojedynczo", _err_text(exc))
        go([item], 0)

    _set_loading(host, True)
    compat.run_in_thread(lambda: client.get_series_info(sid, item.get("series_name", "")),
                         on_done=done, on_error=failed)


def _subs_enabled() -> bool:
    try:
        from . import experimental
        return experimental.subs_enabled()
    except Exception:  # noqa: BLE001
        return False


def resume_now(host, item):
    """'Kontynuuj ogladanie': jedno nacisniecie - start od zapamietanej pozycji, bez pytania."""
    pos = host.ctx.store.get_resume(item)
    if item.get("kind") == KIND_EPISODE:
        play_episode(host, item, pos)
    else:
        start_player(host.session, host.ctx, [item], 0, pos, callback=getattr(host, "afterPlayback", None))


def open_detail(screen, item):
    crumbs = tuple(getattr(screen, "crumbs", ()) or ())
    uisafe.open_screen(screen.session, getattr(screen, "_childClosed", _noop_cb), DetailScreen, screen.ctx, item,
                                    crumbs + (_caption(item),))


# ---------------------------------------------------------------------------
# Pobieranie (downloads.py) - jeden przycisk, postep w powiadomieniach i na liscie "Pobrane"
# ---------------------------------------------------------------------------
def _download_manager(ctx=None):
    from . import downloads
    url_for = None
    options = None
    if ctx is not None and getattr(ctx, "client", None) is not None:
        client = ctx.client
        url_for = (lambda item, c=client: pdata.stream_url(c.source, item))
        options = client.options
    return downloads.get_manager(url_for, options)


def _downloads_running() -> str:
    try:
        from . import downloads
        mgr = downloads._manager
        job = mgr.active() if mgr is not None else None
    except Exception:  # noqa: BLE001
        return ""
    if job is None:
        return ""
    return "%d%%" % job.percent if job.total else "pobieranie"


DOWNLOAD_WHERE = "Postęp: Player → ekran startowy → „Pobrane”."
LEAVE_TITLE = ("Trwa pobieranie%s. Konto pozwala na 1 połączenie naraz – włączenie kanału przerwie "
               "pobieranie.")
LEAVE_KEEP = "Zostaw pobieranie (bez kanału)"
LEAVE_TV = "Włącz kanał i przerwij pobieranie"


def _single_connection() -> bool:
    try:
        from . import watchdog
        return watchdog.cached_max_connections() == 1
    except Exception:  # noqa: BLE001
        return False


def start_download(session, ctx, item):
    """MENU → Pobierz: do kolejki i okno z potwierdzeniem (2.1.6: popup w rogu nie byl widoczny na kazdej
    skorce). Konto z 1 polaczeniem: kanal TV w tle zatrzymany - inaczej pilnowanie obrazu wznawia kanal
    i dostawca zrywa pobieranie."""
    job, text = _download_manager(ctx).add(pdata.safe_item(item) if item.get("kind") != KIND_EPISODE
                                           else dict(pdata.safe_item(item), title=item.get("title", "")))
    if job is not None and _single_connection():
        try:
            session.nav.stopService()
        except Exception as e:  # noqa: BLE001
            _log.debug("Pobieranie: stopService: %s", _err_text(e))
    if job is not None:
        text = text + "\n\n" + DOWNLOAD_WHERE
    uisafe.open_screen(session, None, MessageBox, log.mask(text),
                       MessageBox.TYPE_INFO if job is not None else MessageBox.TYPE_ERROR, timeout=8)
    return job


def ask_leave_while_downloading(session, ctx, go):
    """Wyjscie z Playera przy aktywnym pobieraniu na koncie z 1 polaczeniem: go(restore_tv: bool)."""
    try:
        from . import downloads
        mgr = downloads._manager
        job = mgr.active() if mgr is not None else None
    except Exception:  # noqa: BLE001
        job, mgr = None, None
    if job is None or not _single_connection():
        go(True)
        return
    name = " „%s” (%d%%)" % (job.filename, job.percent) if job.total else " „%s”" % job.filename

    def chosen(choice=None):
        if choice and choice[1] == "tv":
            try:
                mgr.cancel(job)
            except Exception as e:  # noqa: BLE001
                _log.debug("Anulowanie pobierania: %s", _err_text(e))
            go(True)
        else:
            go(False)          # EXIT tez zostawia pobieranie - nic nie ginie bez pytania

    uisafe.open_screen(session, chosen, ChoiceBox, title=LEAVE_TITLE % name,
                       list=[(LEAVE_KEEP, "keep"), (LEAVE_TV, "tv")])


# ---------------------------------------------------------------------------
# Odtwarzanie
# ---------------------------------------------------------------------------
def play(screen, playlist: List[dict], index: int):
    """Pyta 'Wznowic od mm:ss?' (gdy jest zapisana pozycja) i otwiera odtwarzacz."""
    if not playlist:
        return
    ctx = screen.ctx
    item = playlist[index]
    pos = ctx.store.get_resume(item)

    def go(start):
        start_player(screen.session, ctx, playlist, index, start, callback=getattr(screen, "afterPlayback", None))

    ask_resume(screen.session, pos, go)


def resume_choices(pos: int) -> list:
    return [("Wznów od %s" % fmt_time(pos), pos), ("Od początku", 0)]


def ask_resume(session, pos: int, go, on_cancel=None):
    """Jedno pytanie z zaznaczonym 'Wznów od 12:34'; EXIT = nie odtwarzaj (wtedy on_cancel)."""
    if pos < pdata.RESUME_MIN_S:
        go(0)
        return

    def chosen(choice=None):
        if choice:
            go(int(choice[1]))
        elif on_cancel is not None:
            on_cancel()

    uisafe.open_screen(session, chosen, ChoiceBox, title="Ten film był oglądany", list=resume_choices(pos))


ACCOUNT_DEAD_PLAY = "%s.\n\nFilm ani serial się nie odtworzy. Przedłuż konto u dostawcy."


def _account_bad() -> str:
    try:
        from . import settings, ui
        return ui.account_footer(settings.load_state())[1]
    except Exception as exc:  # noqa: BLE001
        _log.debug("Stan konta: %s", _err_text(exc))
        return ""


def start_player(session, ctx: PlayerContext, playlist, index, start_pos=0, callback=None, checked=False):
    if not checked and _account_bad():
        # zapamietany stan zly: pytamy dostawce na swiezo (po przedluzeniu gra od razu)
        def go(info=None):
            from . import ui
            ui.remember_account(info)
            bad = _account_bad()
            if bad:
                uisafe.open_screen(session, None, MessageBox, ACCOUNT_DEAD_PLAY % bad, MessageBox.TYPE_ERROR)
            else:
                start_player(session, ctx, playlist, index, start_pos, callback, True)

        compat.run_in_thread(ctx.client.account_status, on_done=go, on_error=lambda exc: go())
        return None
    cls = player_class()
    if cls is None:
        uisafe.open_screen(session, None, MessageBox, NO_PLAYER, MessageBox.TYPE_INFO)
        return None
    controller = pdata.PlaybackController(playlist, index, ctx.store)
    ref = make_service_ref(ctx.client.service_ref(controller.current))
    if ref is None:
        uisafe.open_screen(session, None, MessageBox, NO_PLAYER, MessageBox.TYPE_INFO)
        return None
    if callback is None:
        callback = _noop_cb
    if getattr(cls, "instance", None) is not None:      # MoviePlayer to singleton
        uisafe.open_screen(session, None, MessageBox, _PLAYER_BUSY, MessageBox.TYPE_INFO)
        return None
    return uisafe.open_screen(session, callback, cls, ref, controller, ctx, int(start_pos or 0))


def _noop_cb(*a):
    return None


class PlayerMixin(object):
    """Wspolna logika odtwarzacza PLMaker Player (na MoviePlayer albo na wlasnym Screen z InfoBar*):
    wznowienie, zapis pozycji, przewijanie skokami, nastepny odcinek, wyjscie do listy."""

    def _pmSetup(self, controller, ctx, start_pos):
        self.pm = controller
        self.pm_ctx = ctx
        self._pmStartPos = int(start_pos or 0)
        self._pmTries = 0
        self._pmLeaving = False
        self._pmNextOpen = False
        self._pmSeekTimer = compat.new_timer(uisafe.guard(self._pmTrySeek, "Player: wznowienie"))
        self._pmPollTimer = compat.new_timer(uisafe.guard(self._pmPoll, "Player: pozycja"))
        self._pmOsdTimer = compat.new_timer(uisafe.guard(self._pmOsdHide, "Player: okienko"))
        self._pmJump = SKIP_SHORT_S
        self._pmCursor = None
        self._pmOsdDialog = None
        self._pmActive = True
        self._pmFailOpen = False         # pytanie "Spróbuj ponownie" po przerwaniu strumienia
        # archiwum TV: wirtualne przewijanie (ponowne otwarcie od nowej minuty audycji)
        cur = controller.current
        self._pmCu = pdata.CatchupTimeline(cur) if cur.get("kind") == KIND_CATCHUP else None
        self._pmCuTarget = None
        self._pmCuRetries = 0
        self._pmCuSeekTimer = compat.new_timer(uisafe.guard(self._pmCuSeekNow, "Player: archiwum"))
        self._pmCuRetryTimer = compat.new_timer(uisafe.guard(self._pmCuRetry, "Player: archiwum"))
        self["pm_hint"] = Label(PLAYER_HINT)
        self["pm_seek"] = Label("")
        acts = {"jumpPreviousMark": self.pmSkipLongBack, "jumpNextMark": self.pmSkipLongFwd,
                "chplus": self.pmSkipLongFwd, "chminus": self.pmSkipLongBack,
                "channelUp": self.pmSkipLongFwd, "channelDown": self.pmSkipLongBack,
                "movePrev": self.pmSkipLongBack, "moveNext": self.pmSkipLongFwd,
                "left": self.seekBack, "right": self.seekFwd,
                "up": self.pmCursorStart, "down": self.pmCursorStart,
                "leavePlayer": self.leavePlayer, "leavePlayerOnExit": self.leavePlayerOnExit}
        for d in range(10):
            acts[str(d)] = (lambda d=d: self.pmDigit(d))
        self["pm_actions"] = ActionMap(
            ["InfobarCueSheetActions", "DirectionActions", "MoviePlayerActions", "NumberActions"],
            uisafe.guard_actions(acts), -2)
        self["pm_cursor_actions"] = ActionMap(
            ["OkCancelActions", "DirectionActions"],
            uisafe.guard_actions({"ok": self.pmCursorOk, "cancel": self.pmCursorCancel,
                                  "left": lambda: self.pmCursorMove(-1), "right": lambda: self.pmCursorMove(1),
                                  "up": lambda: self.pmCursorMove(10), "down": lambda: self.pmCursorMove(-10)}), -3)
        try:
            self["pm_cursor_actions"].setEnabled(False)
        except Exception:  # noqa: BLE001
            pass
        self._pmSubs = None              # eksperymentalne: ((rodzaj, id), plik .srt) - napisy z OpenSubtitles
        if _subs_enabled():
            self["pm_subs_actions"] = ActionMap(["InfobarMenuActions", "MenuActions"],
                                                uisafe.guard_actions({"mainMenu": self.pmSubsMenu,
                                                                      "menu": self.pmSubsMenu}), -2)
        self.onClose.append(self._pmClosed)
        pdata.set_player_active(True)
        self.pm.started()
        self._pmArm()

    # --- eksperymentalne: napisy z OpenSubtitles (MENU w trakcie filmu / odcinka)
    def pmSubsMenu(self):
        from . import subtitles
        cur = self.pm.current or {}
        if cur.get("kind") not in (KIND_VOD, KIND_EPISODE):
            self._pmOsd("Napisy tylko dla filmów i odcinków.")
            return
        choices = [(subtitles.MENU_FIND, "find")]
        if self._pmSubsFor(cur):
            choices.append((subtitles.MENU_OFF, "off"))
        uisafe.open_screen(self.session, self._pmSubsChosen, ChoiceBox, title="Napisy", list=choices)

    def _pmSubsFor(self, item) -> str:
        subs = getattr(self, "_pmSubs", None)
        if subs and item is not None and subs[0] == (item.get("kind"), item.get("id")):
            return subs[1]
        return ""

    def _pmSubsChosen(self, choice=None):
        if not choice or self._pmLeaving:
            return
        if choice[1] == "off":
            self._pmSubs = None
            self._pmSubsReplay()
            return
        from . import subtitles
        item = dict(self.pm.current or {})
        client = self.pm_ctx.client

        def work():
            info = None
            try:
                if item.get("kind") == KIND_VOD and item.get("id") is not None:
                    info = client.get_vod_info(item["id"])
                elif item.get("series_id"):
                    info = client.get_series_info(item["series_id"], item.get("series_name", "")).get("info")
            except Exception as e:  # noqa: BLE001 - szukamy wtedy po samym tytule
                _log.debug("Napisy: opis filmu: %s", _err_text(e))
            return subtitles.find_subtitles(item, info)

        self._pmOsd("Szukam napisów…")
        compat.run_in_thread(work, on_done=lambda res: self._pmSubsFound(item, res), on_error=self._pmSubsError)

    def _pmSubsError(self, exc):
        from . import subtitles
        text = str(exc) if isinstance(exc, subtitles.SubtitleError) else subtitles.MSG_NET
        if not self._pmLeaving:
            self._pmOsd(log.mask(text), 6000)

    def _pmSubsFound(self, item, subs):
        from . import subtitles
        if self._pmLeaving:
            return
        if not subs:
            self._pmOsd(subtitles.MSG_NONE, 5000)
            return
        choices = [(subtitles.result_label(s), s.get("id")) for s in subs]

        def picked(choice=None):
            if not choice or self._pmLeaving:
                return
            self._pmOsd("Pobieram napisy…")
            compat.run_in_thread(subtitles.download, choice[1],
                                 on_done=lambda path: self._pmSubsLoaded(item, path), on_error=self._pmSubsError)

        uisafe.open_screen(self.session, picked, ChoiceBox, title="Napisy z OpenSubtitles", list=choices)

    def _pmSubsLoaded(self, item, path):
        if self._pmLeaving or not path:
            return
        self._pmSubs = ((item.get("kind"), item.get("id")), path)
        self._pmSubsReplay()
        self._pmOsd("Napisy włączone. Zmienisz je przyciskiem SUBTITLE.", 6000)

    def _pmSubsReplay(self):
        pos, _ln = self._pmReadPos()
        self.pmPlayCurrent(pos if pos is not None else getattr(self.pm, "last_pos", 0), restart=True)

    # --- okienko informacji o przewijaniu (skok, kursor, czas pozostaly)
    def _pmOsd(self, text: str, hide_after_ms: int = 4000):
        try:
            self["pm_seek"].setText(text)
        except Exception:  # noqa: BLE001
            pass
        dlg = self._pmOsdDialog
        if dlg is None and callable(getattr(self.session, "instantiateDialog", None)):
            try:
                dlg = self._pmOsdDialog = self.session.instantiateDialog(SeekInfoScreen)
            except Exception as e:  # noqa: BLE001
                _log.debug("Player: okienko przewijania: %s", e)
                dlg = None
        if dlg is not None:
            try:
                dlg["text"].setText(text)
                dlg.show()
            except Exception:  # noqa: BLE001
                pass
            self._pmOsdProgress(dlg)
        try:
            self._pmOsdTimer.stop()
            if hide_after_ms:
                self._pmOsdTimer.start(hide_after_ms, True)
        except Exception:  # noqa: BLE001
            pass

    def _pmOsdProgress(self, dlg):
        """Archiwum TV: pasek postepu w okienku = wirtualna pozycja audycji (pasek MoviePlayer pokazuje
        tylko pozycje biezacego otwarcia strumienia)."""
        try:
            bar = dlg["progress"]
        except Exception:  # noqa: BLE001
            return
        try:
            cu = self._pmCu
            if cu is None or not cu.length:
                bar.hide()
                return
            pos = self._pmCuTarget if self._pmCuTarget is not None else cu.position()
            bar.setValue(max(0, min(100, int(pos) * 100 // cu.length)))
            bar.show()
        except Exception:  # noqa: BLE001
            pass

    def _pmOsdHide(self):
        try:
            self["pm_seek"].setText("")
        except Exception:  # noqa: BLE001
            pass
        if self._pmOsdDialog is not None:
            try:
                self._pmOsdDialog.hide()
            except Exception:  # noqa: BLE001
                pass

    def _pmPosText(self) -> str:
        p, n = self._pmReadPos()
        if p is None:
            return ""
        txt = fmt_time(p)
        if n:
            txt += " / %s   %s" % (fmt_time(n), pdata.remaining_text(p, n))
        return txt

    # --- skok cyframi i tryb kursora
    def pmDigit(self, digit: int):
        if self._pmCursor is not None:
            self._pmCursor.step = pdata.jump_for_digit(digit)
            self._pmJump = self._pmCursor.step
            self._pmOsd(self._pmCursor.text(), 0)
            return
        self._pmJump = pdata.jump_for_digit(digit)
        self._pmOsd("Skok: %s  (← / →)" % pdata.jump_label(self._pmJump))

    def pmCursorStart(self):
        p, n = self._pmReadPos()
        if p is None:
            self._pmOsd("Tego strumienia nie da się przewijać.")
            return
        self._pmCursor = pdata.SeekCursor(p, n or 0, self._pmJump)
        try:
            self["pm_cursor_actions"].setEnabled(True)
        except Exception:  # noqa: BLE001
            pass
        self._pmOsd(self._pmCursor.text(), 0)

    def pmCursorMove(self, steps: int):
        if self._pmCursor is None:
            return
        self._pmCursor.move(steps)
        self._pmOsd(self._pmCursor.text(), 0)

    def _pmCursorEnd(self):
        self._pmCursor = None
        try:
            self["pm_cursor_actions"].setEnabled(False)
        except Exception:  # noqa: BLE001
            pass

    def pmCursorOk(self):
        cur = self._pmCursor
        if cur is None:
            return
        self._pmCursorEnd()
        if self._pmCu is not None:
            self._pmCuTarget = cur.target
            self._pmCuSeekNow()
            return
        seek = self._pmSeekable()
        if seek is not None:
            try:
                seek.seekTo(int(cur.target) * 90000)
                self._pmSeekDone()           # reczny skok wygrywa z czekajacym wznowieniem
                self.pm.update(cur.target)
            except Exception as e:  # noqa: BLE001
                _log.debug("Player: kursor: %s", e)
        self._pmOsd(self._pmPosText() or fmt_time(cur.target))

    def pmCursorCancel(self):
        if self._pmCursor is None:
            return
        self._pmCursorEnd()
        self._pmOsdHide()

    def _pmArm(self):
        self._pmTries = 0
        self.pm.expect_seek(self._pmStartPos)   # do skoku wyjscie zapisuje pozycje startowa, nie ~0 s
        if self._pmStartPos > 0:
            self._pmSeekTimer.start(500, False)
        self._pmPollTimer.start(POLL_MS, False)

    def _pmSeekDone(self):
        """Reczne przewiniecie przed skokiem wznowienia: wznowienie odwolane, pozycja znow z odczytu."""
        self._pmSeekTimer.stop()
        self._pmStartPos = 0
        self.pm.seek_done()

    # --- pozycja
    def _pmSeekable(self):
        try:
            service = self.session.nav.getCurrentService()
            seek = service.seek() if service is not None else None
            if seek is None:
                return None
            try:
                if not seek.isCurrentlySeekable():
                    return None
            except Exception:  # noqa: BLE001
                pass
            return seek
        except Exception:  # noqa: BLE001
            return None

    def _pmReadPos(self):
        if self._pmCu is not None:          # archiwum TV: pozycja wirtualna (poczatek audycji + czas)
            return self._pmCu.position(), self._pmCu.length
        seek = self._pmSeekable()
        if seek is None:
            return None, None
        try:
            pos = seek.getPlayPosition()
            ln = seek.getLength()
        except Exception:  # noqa: BLE001
            return None, None
        p = int(pos[1]) // 90000 if pos and not pos[0] else None
        n = int(ln[1]) // 90000 if ln and not ln[0] and int(ln[1]) > 0 else None
        return p, n

    def _pmPoll(self):
        if self._pmLeaving:
            return
        p, n = self._pmReadPos()
        self.pm.update(p, n)
        cu = self._pmCu
        if cu is not None and not cu.paused and cu.clock() - cu.opened_at >= 60:
            self._pmCuRetries = 0            # minuta plynnego odtwarzania: znow wolno jedna automatyczna probe

    def _pmTrySeek(self):
        self._pmTries += 1
        seek = self._pmSeekable()
        length = 0
        if seek is not None:
            try:
                ln = seek.getLength()
                length = int(ln[1]) if ln and not ln[0] else 0
            except Exception:  # noqa: BLE001
                length = 0
        if seek is not None and length > 0:
            self._pmSeekTimer.stop()
            target = self._pmStartPos
            self._pmStartPos = 0
            self.pm.seek_done()
            try:
                seek.seekTo(int(target) * 90000)
                self.pm.update(target)
            except Exception as e:  # noqa: BLE001
                _log.warning("Player: wznowienie nie powiodlo sie: %s", e)
            return
        if self._pmTries >= RESUME_SEEK_TRIES:
            self._pmSeekTimer.stop()
            self.pm.seek_done()              # gra od poczatku - dalej zapisujemy prawdziwa pozycje
            _log.info("Player: strumien nie pozwala przewijac - start od poczatku")

    # --- przewijanie
    def pmSkip(self, seconds: int):
        if self._pmCu is not None:
            self._pmCuSeek(int(seconds))
            return
        seek = self._pmSeekable()
        if seek is None:
            return
        try:
            self.doSeekRelative(int(seconds) * 90000)
        except Exception:  # noqa: BLE001
            try:
                seek.seekRelative(-1 if seconds < 0 else 1, abs(int(seconds)) * 90000)
            except Exception as e:  # noqa: BLE001
                _log.debug("Player: przewijanie: %s", e)
        self._pmSeekDone()
        try:
            self.showAfterSeek()
        except Exception:  # noqa: BLE001
            pass
        self._pmOsd("%s%s   %s" % ("+" if seconds >= 0 else "−", pdata.jump_label(abs(int(seconds))),
                                   self._pmPosText()))

    def seekFwd(self):          # -> oraz >> (InfobarSeekActions); skok ustawiany cyframi
        if self._pmCursor is not None:
            self.pmCursorMove(1)
            return
        self.pmSkip(self._pmJump)

    def seekBack(self):         # <- oraz <<
        if self._pmCursor is not None:
            self.pmCursorMove(-1)
            return
        self.pmSkip(-self._pmJump)

    def pmSkipLongFwd(self):
        self.pmSkip(SKIP_LONG_S)

    def pmSkipLongBack(self):
        self.pmSkip(-SKIP_LONG_S)

    def jumpPreviousMark(self):
        self.pmSkipLongBack()

    def jumpNextMark(self):
        self.pmSkipLongFwd()

    # --- wyjscie
    def leavePlayer(self):                  # STOP
        self.pmLeave()

    def leavePlayerOnExit(self):            # EXIT: najpierw chowa pasek, potem wraca do listy
        if getattr(self, "_pmCursor", None) is not None:
            self.pmCursorCancel()
            return
        if getattr(self, "shown", False) and callable(getattr(self, "hide", None)) and \
                getattr(self, "_pmHideFirst", True):
            try:
                self.hide()
                return
            except Exception:  # noqa: BLE001
                pass
        self.pmLeave()

    def showMovies(self):                   # gora/dol w MoviePlayer otwieralyby liste nagran
        pass

    def pmLeave(self):
        if self._pmLeaving:
            return
        self._pmPoll()
        self._pmLeaving = True
        try:
            self.is_closing = True
        except Exception:  # noqa: BLE001
            pass
        self.pm.stop()
        self._pmStopTimers()
        self.close()

    def _pmStopTimers(self):
        for t in (self._pmSeekTimer, self._pmPollTimer, self._pmOsdTimer, self._pmCuSeekTimer,
                  self._pmCuRetryTimer):
            try:
                t.stop()
            except Exception:  # noqa: BLE001
                pass

    def _pmClosed(self):
        self._pmStopTimers()
        if self._pmActive:
            self._pmActive = False
            pdata.set_player_active(False)
        if self._pmOsdDialog is not None:
            try:
                self.session.deleteDialog(self._pmOsdDialog)
            except Exception:  # noqa: BLE001
                pass
            self._pmOsdDialog = None
        if not self._pmLeaving:          # zamkniecie z zewnatrz - tez zapisz pozycje
            self._pmLeaving = True
            self.pm.stop()

    # --- koniec odcinka
    def doEofInternal(self, playing):
        if not playing or self._pmLeaving or self._pmNextOpen or self._pmFailOpen:
            return
        self.pmEof()

    def pmEof(self):
        cu = self._pmCu
        if cu is not None:
            if cu.paused:
                return                   # strumien zatrzymalismy sami (pauza / czekanie na probe)
            pos = cu.position()
            if not cu.near_end(pos):
                self._pmCuEof(pos)
                return
        else:
            p, n = self._pmReadPos()
            if p is not None:
                self.pm.update(p, n)
            if pdata.premature_eof(self.pm.last_pos, self.pm.last_dur):
                # zerwane polaczenie w srodku filmu - nie oznaczamy jako obejrzany, pytamy co dalej
                _log.info("Player: strumien przerwany na %s z %s", fmt_time(self.pm.last_pos),
                          fmt_time(self.pm.last_dur))
                self._pmStopTimers()
                self._pmAskRetry(self.pm.last_pos)
                return
        self._pmStopTimers()
        nxt = self.pm.eof()
        if nxt is None:
            self._pmLeaving = True
            uisafe.close_screen(self)        # zdarzenie EOF: nad odtwarzaczem moze byc inny dialog
            return
        self._pmNextOpen = True
        uisafe.open_screen(self.session, self._pmNextAnswer, NextEpisodeScreen, nxt)

    def _pmNextAnswer(self, play_next=False):
        self._pmNextOpen = False
        if not play_next:
            self._pmLeaving = True
            uisafe.close_screen(self)
            return
        nxt = self.pm.next_item()
        if nxt is None:
            self._pmLeaving = True
            uisafe.close_screen(self)
            return

        # przejscie na nastepny odcinek dopiero po wyborze: EXIT na pytaniu o wznowienie zamyka
        # odtwarzacz i nie rusza zapamietanej pozycji tego odcinka (stop() skonczonego nic nie zapisze)
        def go(start=0):
            if self._pmLeaving or self.pm.advance() is None:
                return
            self.pmPlayCurrent(start)

        def cancel():
            self._pmLeaving = True
            uisafe.close_screen(self)

        ask_resume(self.session, self.pm.store.get_resume(nxt), go, on_cancel=cancel)

    def pmPlayCurrent(self, start_pos=0, restart=False):
        refstr = self.pm_ctx.client.service_ref(self.pm.current)
        srt = self._pmSubsFor(self.pm.current)
        if srt:
            try:
                from . import subtitles
                refstr = subtitles.subtitle_service_ref(refstr, srt)
            except Exception as e:  # noqa: BLE001
                _log.warning("Napisy: %s", _err_text(e))
        ref = make_service_ref(refstr)
        if ref is None:
            return
        self._pmStartPos = int(start_pos or 0)
        try:
            if restart:                  # ta sama usluga: playService bez stopu nic by nie zrobil
                self.session.nav.stopService()
            self.session.nav.playService(ref)
        except Exception as e:  # noqa: BLE001
            _log.warning("Player: start odcinka nie powiodl sie: %s", _err_text(e))
            return
        try:
            self.cur_service = ref
        except Exception:  # noqa: BLE001
            pass
        try:
            self.setSeekState(self.SEEK_STATE_PLAY)
        except Exception:  # noqa: BLE001
            pass
        self._pmArm()

    # --- przerwany strumien (film/odcinek i archiwum): Player decyduje sam, straznik nie wtraca sie
    def _pmAskRetry(self, pos):
        self._pmFailOpen = True
        choices = [("Spróbuj ponownie (od %s)" % fmt_time(pos), "retry"), ("Wróć do listy", "leave")]
        uisafe.open_screen(self.session, self._pmRetryAnswer, ChoiceBox,
                           title="Strumień został przerwany", list=choices)

    def _pmRetryAnswer(self, choice=None):
        self._pmFailOpen = False
        if self._pmLeaving:
            return
        if choice and choice[1] == "retry":
            cu = self._pmCu
            if cu is not None:
                self._pmCuRetries = 0
                self._pmCuOpen(cu.offset_for(cu.position(), -1), "ponownie (uzytkownik)")
                self._pmPollTimer.start(POLL_MS, False)
            else:
                self.pmPlayCurrent(self.pm.last_pos, restart=True)
            return
        self._pmLeaving = True
        self.pm.stop()                   # pozycja zostaje w "Kontynuuj ogladanie"
        self._pmStopTimers()
        uisafe.close_screen(self)

    # --- archiwum TV: wirtualne przewijanie
    def _pmCuSeek(self, delta: int):
        """←/→, |<< >>|: skoki sumowane; strumien otwierany raz, 0,8 s po ostatnim klawiszu."""
        cu = self._pmCu
        base = self._pmCuTarget if self._pmCuTarget is not None else cu.position()
        self._pmCuTarget = cu.clamp(base + int(delta))
        self._pmOsd("Archiwum: skok do %s / %s   (%s%s)" % (
            fmt_time(self._pmCuTarget), fmt_time(cu.length), "+" if delta >= 0 else "−",
            pdata.jump_label(abs(int(delta)))), 0)
        try:
            self._pmCuSeekTimer.stop()
            self._pmCuSeekTimer.start(pdata.CATCHUP_SEEK_DEBOUNCE_MS, True)
        except Exception:  # noqa: BLE001
            self._pmCuSeekNow()

    def _pmCuSeekNow(self):
        cu = self._pmCu
        target, self._pmCuTarget = self._pmCuTarget, None
        if cu is None or target is None or self._pmLeaving:
            return
        try:
            self._pmCuSeekTimer.stop()
        except Exception:  # noqa: BLE001
            pass
        cur = cu.position()
        offset = cu.offset_for(target, 1 if target > cur else -1)
        self._pmCuRetries = 0
        try:
            self._pmCuRetryTimer.stop()
        except Exception:  # noqa: BLE001
            pass
        if self._pmCuOpen(offset, "przewijanie"):
            self._pmOsd("Archiwum: %s   %s" % (cu.text(), pdata.remaining_text(cu.position(), cu.length)))

    def _pmCuOpen(self, offset, why: str = "") -> bool:
        """Ponowne otwarcie audycji od `offset` s (pelne minuty) na pozostaly czas. Bez URL-a w logu."""
        cu = self._pmCu
        it = cu.item_at(offset)
        ref = make_service_ref(self.pm_ctx.client.service_ref(it))
        if ref is None:
            return False
        try:
            if _current_service(self.session) is not None:
                self.session.nav.stopService()      # zwalnia polaczenie (konta z 1 polaczeniem)
            self.session.nav.playService(ref)
        except Exception as e:  # noqa: BLE001
            _log.warning("Player: archiwum TV - otwarcie nieudane: %s", _err_text(e))
            return False
        cu.opened(it["cu_offset"])
        try:
            self.cur_service = ref
        except Exception:  # noqa: BLE001
            pass
        try:
            self.setSeekState(self.SEEK_STATE_PLAY)
        except Exception:  # noqa: BLE001
            pass
        _log.info("Player: archiwum TV - otwarcie od %s (%s, kanal %s)", fmt_time(it["cu_offset"]), why,
                  it.get("id"))
        return True

    def _pmCuPause(self):
        """Pauza archiwum: strumien bez przewijania nie umie stac - zatrzymanie i zapamietana pozycja."""
        cu = self._pmCu
        if cu.paused:
            return
        pos = cu.pause()
        self._pmCuTarget = None
        for t in (self._pmCuSeekTimer, self._pmCuRetryTimer):
            try:
                t.stop()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.session.nav.stopService()
        except Exception as e:  # noqa: BLE001
            _log.debug("Player: archiwum - pauza: %s", e)
        self._pmOsd("Pauza – %s / %s.   PLAY – wznów" % (fmt_time(pos), fmt_time(cu.length)), 0)

    def _pmCuResume(self):
        cu = self._pmCu
        if not cu.paused:
            return
        try:
            self._pmCuRetryTimer.stop()
        except Exception:  # noqa: BLE001
            pass
        if self._pmCuOpen(cu.offset_for(cu.paused_at, -1), "wznowienie"):
            self._pmOsd("Archiwum: %s" % cu.text())

    def _pmCuEof(self, pos):
        """EOF przed koncem audycji: jedna proba od biezacej pozycji po 5 s (konto z 1 polaczeniem: 10 s),
        potem pytanie."""
        cu = self._pmCu
        if self._pmCuRetries >= 1:
            cu.pause()
            self._pmAskRetry(pos)
            return
        self._pmCuRetries += 1
        delay = pdata.CATCHUP_RETRY_S
        try:
            from . import watchdog
            if watchdog.cached_max_connections() == 1:
                delay = pdata.CATCHUP_RETRY_SINGLE_S
        except Exception:  # noqa: BLE001
            pass
        cu.pause()
        try:
            self.session.nav.stopService()
        except Exception:  # noqa: BLE001
            pass
        _log.info("Player: archiwum TV - strumien przerwany na %s, proba za %d s", fmt_time(pos), delay)
        self._pmCuRetryTimer.start(delay * 1000, True)
        self._pmOsd("Strumień przerwany – wznawiam od %s za %d s…" % (fmt_time(pos), delay), 0)

    def _pmCuRetry(self):
        cu = self._pmCu
        if cu is None or not cu.paused or self._pmLeaving:
            return
        if self._pmCuOpen(cu.offset_for(cu.paused_at, -1), "po przerwaniu"):
            self._pmOsd("Archiwum: %s" % cu.text())

    # --- pauza (InfoBarSeek): w archiwum = stop + ponowne otwarcie
    def _pmSuper(self, name):
        fn = getattr(super(PlayerMixin, self), name, None)
        return fn() if callable(fn) else None

    def pauseService(self):
        if getattr(self, "_pmCu", None) is not None:
            self._pmCuPause()
            return None
        return self._pmSuper("pauseService")

    def unPauseService(self):
        if getattr(self, "_pmCu", None) is not None:
            self._pmCuResume()
            return None
        return self._pmSuper("unPauseService")

    def playpauseService(self):
        cu = getattr(self, "_pmCu", None)
        if cu is not None:
            if cu.paused:
                self._pmCuResume()
            else:
                self._pmCuPause()
            return None
        return self._pmSuper("playpauseService")


_SEEKINFO_FHD = """<screen name="PLMakerSeekInfo" position="center,60" size="1300,82" flags="wfNoBorder" backgroundColor="#40000000" zPosition="10">
	<widget name="text" position="20,4" size="1260,58" font="Regular;30" halign="center" valign="center" transparent="1" />
	<widget name="progress" position="20,68" size="1260,8" backgroundColor="#00404040" />
</screen>"""


class SeekInfoScreen(Screen):
    """Okienko u gory ekranu: skok, kursor przewijania, czas pozostaly (instantiateDialog, bez klawiszy)."""

    def __init__(self, session):
        self.skin = _skin(_SEEKINFO_FHD)
        self.skinName = "PLMakerSeekInfo"
        Screen.__init__(self, session)
        self["text"] = Label("")
        self["progress"] = ProgressBar()        # tylko archiwum TV (wirtualna pozycja audycji)


class NextEpisodeScreen(SafeScreen, Screen):
    """'Nastepny odcinek' z odliczaniem 10 s. OK/zielony - teraz, EXIT/czerwony - anuluj (powrot do listy)."""

    def __init__(self, session, item, seconds: int = pdata.NEXT_EPISODE_COUNTDOWN_S):
        self.skin = _skin(_NEXT_FHD)
        self.skinName = "PLMakerPlayerNext"
        Screen.__init__(self, session)
        self.item = item
        self["text"] = Label("")
        self["key_red"] = StaticText("Anuluj")
        self["key_green"] = StaticText("Odtwórz teraz")
        self["actions"] = ActionMap(["OkCancelActions", "ColorActions"],
                                    uisafe.guard_actions({"ok": self.playNow, "cancel": self.cancel,
                                                          "green": self.playNow, "red": self.cancel}), -1)
        try:
            self.setTitle("Następny odcinek")
        except Exception:  # noqa: BLE001
            pass
        self.countdown = pdata.Countdown(seconds, uisafe.guard(self._tick, "odliczanie", owner=self),
                                         uisafe.guard(self.playNow, "odliczanie", owner=self))
        self._done = False
        self.onClose.append(self.countdown.cancel)
        self.countdown.start()

    def _tick(self, remaining: int):
        self["text"].setText(log.mask("Następny odcinek:\n%s\n\nStart za %d s." % (
            pdata.episode_label(self.item), remaining)))

    def playNow(self):
        if self._done:
            return
        self._done = True
        self.countdown.cancel()
        uisafe.close_screen(self, True)     # takze z timera odliczania

    def cancel(self):
        if self._done:
            return
        self._done = True
        self.countdown.cancel()
        uisafe.close_screen(self, False)


_player_cls = None


def player_class():
    """Klasa odtwarzacza: podklasa Screens.InfoBar.MoviePlayer, a gdy jej brak - wlasny Screen z InfoBarSeek,
    InfoBarShowHide, InfoBarAudioSelection, InfoBarSubtitleSupport, InfoBarNotifications. None na PC."""
    global _player_cls
    if _player_cls is not None:
        return _player_cls
    cls = _movieplayer_class() or _generic_player_class()
    _player_cls = cls
    return cls


def reset_player_class():
    global _player_cls
    _player_cls = None


def _movieplayer_class():
    try:
        from Screens.InfoBar import MoviePlayer
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(MoviePlayer, type):
        return None

    class PLMakerMoviePlayer(PlayerMixin, MoviePlayer):
        ENABLE_RESUME_SUPPORT = False       # wznowienie robi PLMaker Player (per stream_id w player.json)

        def __init__(self, session, service, controller, ctx, start_pos=0):
            if getattr(MoviePlayer, "instance", None) is not None:
                raise RuntimeError(_PLAYER_BUSY)
            try:
                MoviePlayer.__init__(self, session, service, None, None, False)
            except TypeError:               # starsze obrazy: bez fromMovieSelection
                MoviePlayer.__init__(self, session, service)
            self.skinName = ["PLMakerPlayerMoviePlayer", "MoviePlayer"]
            self.lastservice = None         # zamkniecie zatrzymuje strumien; kanal TV wraca przy wyjsciu z PLMaker Player
            self.servicelist = None
            self._pmSetup(controller, ctx, start_pos)

        def handleLeave(self, how):         # zabezpieczenie: zadnych pytan MoviePlayer o liste nagran
            self.pmLeave()

    return PLMakerMoviePlayer


def _generic_player_class():
    try:
        from Screens.InfoBarGenerics import (InfoBarAudioSelection, InfoBarNotifications, InfoBarSeek,
                                             InfoBarShowHide, InfoBarSubtitleSupport)
        from Components.ServiceEventTracker import InfoBarBase
    except Exception:  # noqa: BLE001
        return None

    class PLMakerPlayerScreen(PlayerMixin, InfoBarBase, InfoBarShowHide, InfoBarSeek, InfoBarAudioSelection,
                     InfoBarSubtitleSupport, InfoBarNotifications, Screen):
        ENABLE_RESUME_SUPPORT = False
        ALLOW_SUSPEND = True

        def __init__(self, session, service, controller, ctx, start_pos=0):
            self.skin = _skin(_PLAYER_FHD)
            self.skinName = "PLMakerPlayerPlayer"
            Screen.__init__(self, session)
            for base in (InfoBarBase, InfoBarShowHide, InfoBarSeek, InfoBarAudioSelection,
                         InfoBarSubtitleSupport, InfoBarNotifications):
                try:
                    base.__init__(self)
                except Exception as e:  # noqa: BLE001
                    _log.warning("Player: %s: %s", base.__name__, e)
            self.cur_service = service
            self._pmHideFirst = False
            self._pmSetup(controller, ctx, start_pos)
            self.onClose.append(self._stopStream)
            session.nav.playService(service)

        def _stopStream(self):
            try:
                self.session.nav.stopService()
            except Exception:  # noqa: BLE001
                pass

    return PLMakerPlayerScreen




# ---------------------------------------------------------------------------
# Ekran szczegolow: opis, akcje, sezony i odcinki; jedna okladka wczytywana leniwie
# ---------------------------------------------------------------------------
POSTER_DELAY_MS = 300
PREVIEW_DELAY_MS = 400                 # podglad "Kontynuuj": opis dopiero po zatrzymaniu sie na pozycji
POSTER_LOADING = "Okładka\nwczytuje się…"
POSTER_NONE = "Bez okładki"


def _show_pixmap(widget, path) -> bool:
    try:
        from enigma import ePicLoad
        inst = widget.instance
        size = inst.size()
        pic = ePicLoad()
        pic.setPara((size.width(), size.height(), 1, 1, False, 1, "#00000000"))
        if pic.startDecode(path, 0, 0, False) == 0:
            ptr = pic.getData()
            if ptr is not None:
                inst.setPixmap(ptr)
                widget.show()
                return True
    except Exception as e:  # noqa: BLE001
        _log.debug("Player: okladka: %s", e)
    return False


class LazyPoster(object):
    """Jedna okladka na ekranie szczegolow: zaslepka od razu, pobranie w tle po krotkiej chwili (szybkie
    przejscie dalej nic nie pobiera), pamiec okladek z limitem LRU (player.poster_path), przerwanie
    przy wyjsciu z ekranu."""

    def __init__(self, client, widget, placeholder, enabled: bool = True):
        self.client = client
        self.widget = widget
        self.placeholder = placeholder
        self.enabled = enabled
        self.url = ""
        self.path = ""
        self.closed = False
        self.requested = 0
        self.cancel_event = threading.Event()
        self.timer = compat.new_timer(uisafe.guard(self._fetch, "Player: okladka"))
        try:
            widget.hide()
        except Exception:  # noqa: BLE001
            pass
        placeholder.setText(POSTER_LOADING if enabled else POSTER_NONE)

    def request(self, url: str) -> None:
        if self.closed or self.url or not self.enabled:
            return
        if not url:
            self.placeholder.setText(POSTER_NONE)
            return
        self.url = url
        self.placeholder.setText(POSTER_LOADING)
        try:
            self.timer.start(POSTER_DELAY_MS, True)
        except Exception:  # noqa: BLE001
            self._fetch()

    def _fetch(self) -> None:
        if self.closed or not self.url:
            return
        url = self.url
        self.requested += 1
        compat.run_in_thread(self.client.poster_path, url, self.cancel_event,
                             on_done=lambda path, u=url: self._ready(u, path), on_error=self._failed)

    def _ready(self, url, path) -> None:
        if self.closed or url != self.url:
            return
        if not path:
            self.placeholder.setText(POSTER_NONE)
            return
        self.path = path
        if _show_pixmap(self.widget, path):
            self.placeholder.setText("")

    def _failed(self, exc) -> None:
        if not self.closed:
            self.placeholder.setText(POSTER_NONE)

    def cancel(self) -> None:
        self.closed = True
        self.cancel_event.set()
        try:
            self.timer.stop()
        except Exception:  # noqa: BLE001
            pass

    def reset(self, placeholder: str = POSTER_LOADING) -> None:
        """Zmiana pozycji (podglad na starcie): przerwanie biezacego pobrania, zaslepka, gotowosc na nowy
        adres. Ta sama pamiec okladek co ekran szczegolow (client.poster_path)."""
        self.cancel_event.set()
        try:
            self.timer.stop()
        except Exception:  # noqa: BLE001
            pass
        self.cancel_event = threading.Event()
        self.closed = False
        self.url = ""
        self.path = ""
        try:
            self.widget.hide()
        except Exception:  # noqa: BLE001
            pass
        self.placeholder.setText(placeholder if self.enabled else POSTER_NONE)


def detail_actions(item, store) -> list:
    """Akcje filmu: [(etykieta, klucz)]. Pierwsza = zielony."""
    out = []
    pos = store.get_resume(item)
    if pos >= pdata.RESUME_MIN_S:
        out.append(("Wznów od %s" % fmt_time(pos), "resume"))
        out.append(("Od początku", "restart"))
    else:
        out.append(("Odtwórz", "play"))
    if item.get("kind") in (KIND_VOD, KIND_SERIES):
        out.append(("Usuń z ulubionych" if store.is_favourite(item) else "Dodaj do ulubionych", "fav"))
    if item.get("kind") in (KIND_VOD, KIND_EPISODE):
        out.append(("Pobierz na dysk", "download"))
    return out


def episode_cells(ep, store) -> tuple:
    """('✓  S01E01 · Pilot', '45 min'): lewa kolumna bez nazwy serialu, roku i znacznikow PL; po prawej czas
    trwania albo miejsce przerwania ('▶ 12:34')."""
    pos = store.get_resume(ep)
    mark = "▶" if pos else ("✓" if store.is_watched(ep) else "  ")
    left = "%s  %s" % (mark, pdata.episode_label(ep))
    if pos:
        right = "▶ %s" % fmt_time(pos)
    elif ep.get("duration"):
        right = "%d min" % max(1, int(ep["duration"]) // 60)
    else:
        right = ""
    return left, right


def episode_row(ep, store) -> str:
    """Jedna linia (np. do logu): '✓  S01E01 · Pilot   45 min'."""
    left, right = episode_cells(ep, store)
    return ("%s   %s" % (left, right)).rstrip()


def next_episode(episodes, store):
    """Odcinek do 'Odtworz/Wznow': ostatnio przerwany, inaczej pierwszy po ostatnim obejrzanym."""
    best, best_t = None, -1
    with store._lock:
        resume = dict(store.data.get("resume") or {})
    for ep in episodes:
        rec = resume.get(pdata.item_key(ep))
        if rec and int(rec.get("t") or 0) > best_t:
            best, best_t = ep, int(rec.get("t") or 0)
    if best is not None:
        return best
    last = -1
    for i, ep in enumerate(episodes):
        if store.is_watched(ep):
            last = i
    if last + 1 < len(episodes):
        return episodes[last + 1]
    return episodes[0] if episodes else None


class DetailScreen(SafeScreen, Screen):
    """Szczegoly filmu/serialu (OK na liscie): opis, rok, czas, gatunek, akcje Odtworz/Wznow, Od poczatku,
    Ulubione, Pobierz; serial: wybor sezonu (←/→) i odcinki ze znacznikami obejrzenia."""

    def __init__(self, session, ctx: PlayerContext, item, crumbs=()):
        self.skin = _skin(_detail_skin())
        self.skinName = "PLMakerPlayerDetail"
        Screen.__init__(self, session)
        self.ctx = ctx
        self.item = dict(item)
        self.crumbs = tuple(crumbs or ())
        self.is_series = self.item.get("kind") == KIND_SERIES
        self.seasons = []
        self.episodes = []
        self.season_idx = 0
        self.rows = []
        self._closed = False
        self._loading = False
        self._loadingEps = self.is_series
        self["poster"] = Pixmap()
        for n in ("poster_ph", "season", "title", "meta", "plot", "extra", "status", "description"):
            self[n] = Label("")
        self._multi = _eListboxPythonMultiContent is not None
        self["actions_list"] = MenuList([], False, content=_eListboxPythonMultiContent) if self._multi \
            else MenuList([])
        for k in ("key_red", "key_green", "key_yellow", "key_blue"):
            self[k] = StaticText("")
        self["actions"] = _list_actions(dict((n, getattr(self, "_act_" + n, _noop)) for n in ACTION_NAMES))
        self.poster = LazyPoster(ctx.client, self["poster"], self["poster_ph"],
                                 pdata.posters_enabled(ctx.options))
        self.onClose.append(self._markClosed)
        self.onLayoutFinish.append(self._started)
        self.setTitle(crumbs_title(self.crumbs))
        self.refresh()

    def _markClosed(self):
        self._closed = True
        self.poster.cancel()

    def _started(self):
        """Po pierwszym rysowaniu: okladka (w tle, z opoznieniem) i szczegoly/odcinki (w tle)."""
        if self._multi:
            try:
                lst = self["actions_list"]
                if _gFont is not None:
                    lst.l.setFont(0, _gFont("Regular", _sc(FONT_ROW)))
                    lst.l.setFont(1, _gFont("Regular", _sc(FONT_ROW_SMALL)))
                lst.l.setItemHeight(_sc(DETAIL_ITEM_H))
            except Exception as e:  # noqa: BLE001
                _log.debug("Player: czcionki listy szczegolow: %s", e)
            self.refresh()
        self.poster.request(self.item.get("icon") or "")
        self._loadDetails()

    # --- dane
    def _loadDetails(self):
        kind = self.item.get("kind")
        if kind not in (KIND_VOD, KIND_SERIES):
            return
        client = self.ctx.client
        it = self.item

        def work():
            if kind == KIND_VOD:
                return client.get_vod_info(it["id"])
            return client.get_series_info(it["id"], it.get("name", ""))

        def done(info):
            if self._closed:
                return
            info = info or {}
            if kind == KIND_SERIES:
                self.seasons = info.get("seasons") or []
                self.episodes = info.get("episodes") or []
                self._loadingEps = False
                nxt = next_episode(self.episodes, self.ctx.store)
                if nxt is not None:
                    self.season_idx = next((i for i, s in enumerate(self.seasons)
                                            if s.get("season") == nxt.get("season")), 0)
                info = info.get("info") or {}
            for k, v in info.items():
                if v and k != "name" and (not it.get(k) or k in ("plot", "duration", "genre", "cast", "director")):
                    it[k] = v
            self.refresh()
            self.poster.request(it.get("icon") or "")

        def failed(exc):
            if self._closed:
                return
            self._loadingEps = False
            _log.info("Player: szczegoly niedostepne: %s", _err_text(exc))
            self["description"].setText(NET_ERROR if self.is_series else "Brak opisu u dostawcy.")
            self.refresh()

        compat.run_in_thread(work, on_done=done, on_error=failed)

    def season_episodes(self) -> list:
        if not self.seasons:
            return []
        self.season_idx = max(0, min(len(self.seasons) - 1, self.season_idx))
        return self.seasons[self.season_idx].get("episodes") or []

    def _buildRows(self) -> list:
        store = self.ctx.store
        it = self.item
        """Wiersze (etykieta, klucz, dane, prawa kolumna)."""
        if not self.is_series:
            return [(lbl, key, None, "") for lbl, key in detail_actions(it, store)]
        rows = []
        nxt = next_episode(self.episodes, store)
        if nxt is not None:
            pos = store.get_resume(nxt)
            code = "S%02dE%02d" % (int(nxt.get("season") or 0), int(nxt.get("episode") or 0))
            rows.append((("Wznów %s od %s" % (code, fmt_time(pos))) if pos else ("Odtwórz %s" % code), "next", nxt,
                         ""))
        rows.append(("Usuń z ulubionych" if store.is_favourite(it) else "Dodaj do ulubionych", "fav", None, ""))
        for ep in self.season_episodes():
            left, right = episode_cells(ep, store)
            rows.append((left, "ep", ep, right))
        return rows

    def _listEntries(self) -> list:
        """Wiersze MultiContent: tytul z lewej, czas trwania / wznowienie wyrownane do prawej (ta sama linia)."""
        w, h, right_w = 1570, DETAIL_ITEM_H, 240
        out = []
        for i, r in enumerate(self.rows):
            right = r[3] if len(r) > 3 else ""
            color = _COLOR_RESUME if right.startswith("▶") else _COLOR_GRAY
            out.append([(i,),
                        _text(10, 0, w - 30 - (right_w if right else 0), h, log.mask(r[0])),
                        _text(w - 20 - right_w, 0, right_w, h, right, 1, right=True, color=color)])
        return out

    def refresh(self):
        if self._closed:
            return
        it = self.item
        self["title"].setText(log.mask(_caption(it)))
        self["meta"].setText(log.mask(_meta(it)))
        self["plot"].setText(log.mask(it.get("plot") or "Brak opisu."))
        extra = []
        for key, lbl in (("genre", "Gatunek"), ("director", "Reżyseria"), ("cast", "Obsada")):
            if it.get(key):
                extra.append("%s: %s" % (lbl, it[key]))
        self["extra"].setText(log.mask("   ·   ".join(extra)))
        try:
            idx = self["actions_list"].getSelectionIndex()
        except Exception:  # noqa: BLE001
            idx = 0
        self.rows = self._buildRows()
        if self._multi:
            self["actions_list"].setList(self._listEntries())
        else:
            self["actions_list"].setList([log.mask(r[0]) for r in self.rows])
        try:
            self["actions_list"].moveToIndex(max(0, min(len(self.rows) - 1, idx if isinstance(idx, int) else 0)))
        except Exception:  # noqa: BLE001
            pass
        season = ""
        if self.is_series:
            if self._loadingEps:
                season = "Wczytywanie odcinków…"
            elif not self.seasons:
                season = NO_EPISODES
            else:
                s = self.seasons[self.season_idx]
                season = s.get("name") or "Sezon %s" % s.get("season")
                if len(self.seasons) > 1:
                    season += "\n(%d z %d)\n← / → zmień sezon" % (self.season_idx + 1, len(self.seasons))
        self["season"].setText(season)
        self["status"].setText(status_text(self.ctx, "detail", loading=self._loading))
        if self.is_series:
            desc = "OK – odtwórz odcinek (kolejne włączą się same).  ← / → sezon.  MENU – opcje."
        else:
            desc = "OK – wybrana akcja.  Zielony – %s.  INFO – pełny opis.  MENU – opcje." % (
                self.rows[0][0] if self.rows else "odtwórz")
        self["description"].setText(desc)
        self["key_red"].setText("Wstecz")
        self["key_green"].setText(self.rows[0][0] if self.rows and self.rows[0][1] != "fav" else "")
        self["key_yellow"].setText("Szukaj")
        # niebieski: ulubione (wlasciciel 30.11 - nigdy pusty kolorowy pasek)
        self["key_blue"].setText("Usuń z ulubionych" if self.ctx.store.is_favourite(it) else "Do ulubionych")

    def _updateTexts(self):
        self.refresh()

    def selected(self):
        try:
            idx = self["actions_list"].getSelectionIndex()
        except Exception:  # noqa: BLE001
            idx = 0
        if not isinstance(idx, int) or not self.rows:
            idx = 0
        return self.rows[max(0, min(len(self.rows) - 1, idx))] if self.rows else None

    def afterPlayback(self, *args):
        self.refresh()

    def _childClosed(self, *args):
        self.refresh()

    def run(self, row):
        if row is None:
            return
        key, payload = row[1], row[2]
        it = self.item
        store = self.ctx.store
        if key in ("play", "resume", "restart"):
            start = store.get_resume(it) if key == "resume" else 0
            if key == "restart":
                store.clear_resume(it)
                store.save()
            start_player(self.session, self.ctx, [it], 0, start, callback=self.afterPlayback)
        elif key == "next":
            idx = next((i for i, e in enumerate(self.episodes) if e.get("id") == payload.get("id")), 0)
            start_player(self.session, self.ctx, self.episodes, idx, store.get_resume(payload),
                         callback=self.afterPlayback)
        elif key == "ep":
            idx = next((i for i, e in enumerate(self.episodes) if e.get("id") == payload.get("id")), 0)
            play(self, self.episodes, idx)
        elif key == "fav":
            store.toggle_favourite(it)
            store.save()
            self.refresh()
        elif key == "download":
            start_download(self.session, self.ctx, payload or it)

    # --- klawisze
    def _act_ok(self):
        self.run(self.selected())

    def _act_green(self):
        if self.rows and self.rows[0][1] != "fav":
            self.run(self.rows[0])

    def _act_blue(self):
        self.run(("", "fav", None, ""))

    def _act_yellow(self):
        open_search_keyboard(self)

    def _act_text(self):
        self._act_yellow()

    def _act_menu(self):
        row = self.selected()
        store = self.ctx.store
        ep = row[2] if row and row[1] == "ep" else None
        opts = [("Usuń z ulubionych" if store.is_favourite(self.item) else "Dodaj do ulubionych", "fav")]
        if ep is not None:
            if store.get_resume(ep):
                opts.append(("Ten odcinek od początku", "ep_restart"))
            opts.append(("Pobierz ten odcinek na dysk", "ep_download"))
        elif self.item.get("kind") == KIND_VOD:
            opts.append(("Pobierz na dysk", "download"))
        if self.is_series and len(self.seasons) > 1:
            opts.append(("Wybierz sezon ›", "season"))
        opts.append(("Pełny opis (INFO)", "info"))

        def chosen(choice=None):
            key = choice[1] if choice else None
            if self._closed:
                return
            if key == "fav":
                self.run(("", "fav", None, ""))
            elif key == "download":
                self.run(("", "download", None, ""))
            elif key == "ep_download":
                start_download(self.session, self.ctx, ep)
            elif key == "ep_restart":
                store.clear_resume(ep)
                store.save()
                self.run(("", "ep", ep, ""))
            elif key == "info":
                self._act_info()
            elif key == "season":
                uisafe.open_screen(self.session, self._seasonChosen, ChoiceBox, title="Sezon",
                                   list=[(s.get("name") or "Sezon %s" % s.get("season"), i)
                                         for i, s in enumerate(self.seasons)])

        uisafe.open_screen(self.session, chosen, ChoiceBox, title="Opcje", list=opts)

    def _seasonChosen(self, choice=None):
        if choice:
            self.season_idx = int(choice[1])
            self._resetCursor()

    def _resetCursor(self):
        self.refresh()
        try:
            first_ep = next((i for i, r in enumerate(self.rows) if r[1] == "ep"), 0)
            self["actions_list"].moveToIndex(first_ep)
        except Exception:  # noqa: BLE001
            pass

    def _act_info(self):
        uisafe.open_screen(self.session, None, MessageBox, log.mask(details_text(self.item)), MessageBox.TYPE_INFO)

    def _move(self, delta):
        lst = self["actions_list"]
        n = len(self.rows)
        if not n:
            return
        cur = lst.getSelectionIndex() or 0
        lst.moveToIndex((cur + delta) % n if abs(delta) == 1 else max(0, min(n - 1, cur + delta)))

    def _act_up(self):
        self._move(-1)

    def _act_down(self):
        self._move(1)

    def _act_pageUp(self):
        self._move(-10)

    def _act_pageDown(self):
        self._move(10)

    def _act_left(self):
        if self.is_series and self.season_idx > 0:
            self.season_idx -= 1
            self._resetCursor()

    def _act_right(self):
        if self.is_series and self.season_idx + 1 < len(self.seasons):
            self.season_idx += 1
            self._resetCursor()

    def _act_cancel(self):
        self.close()

    def _act_red(self):
        self.close()


# ---------------------------------------------------------------------------
# Wejscie
# ---------------------------------------------------------------------------
def _check_account(ctx, screen):
    """Gdy w pliku stanu nie ma konta: zapytanie w tle PO narysowaniu ekranu, potem odswiezenie naglowka."""
    def done(info):
        ctx.account = info or {"http_ok": False, "error": "network"}
        screen.refreshStatus()

    def failed(exc):
        _log.info("Player: stan konta: %s", _err_text(exc))
        ctx.account = {"http_ok": False, "error": "network"}
        screen.refreshStatus()

    compat.run_in_thread(ctx.client.account_status, on_done=done, on_error=failed)


def open_player(session, callback=None):
    """Otwiera PLMaker Player na ekranie startowym (bez sieci przed pierwszym rysowaniem). Przy zamknieciu
    przywraca kanal TV."""
    source = pdata.load_source()
    if source is None:
        uisafe.open_screen(session, None, MessageBox, NOT_AVAILABLE, MessageBox.TYPE_INFO)
        return None
    options = pdata.load_options()
    client = pdata.PlayerClient(source, options=options)
    store = pdata.get_store()
    prev = _current_service(session)
    ctx = PlayerContext(session, client, store, prev, account=pdata.cached_account())

    def closed(*args):
        client.cancel.set()

        def go(restore_tv):
            if restore_tv:
                restore_service(session, prev)
            if callback is not None:
                callback()

        ask_leave_while_downloading(session, ctx, go)

    scr = uisafe.open_screen(session, closed, PlayerScreen, ctx, "start", ())
    if ctx.account is None and scr is not None:
        _check_account(ctx, scr)
    return scr
