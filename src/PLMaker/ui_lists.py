# -*- coding: utf-8 -*-
# PLMaker - listy z kratkami i wybor kanalow (UX_SPEC 1.1: S2, S3, S7, S8a, S12a, sekcja 11).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Zawartosc:
#   * modele list bez Enigmy (ChecklistModel, PickerModel, EpgPickerModel) - cala logika zaznaczania,
#     wyszukiwania, przesuwania i zmiany nazw; testowalne na PC,
#   * ekrany: PLMakerChecklist (S2, S3, S7, S8a, tematy), PLMakerChannelPicker (S12a),
#     PLMakerEpgPicker (reczne przypisanie programu TV, sekcja 11.1),
#   * budowanie wierszy z Selection / channels_index.json / overrides.json oraz zapis wyniku,
#   * funkcje otwierajace ekrany (open_*), uzywane przez ui.py i ui_wizard.py.
#
# Zasady: zadnego I/O sieciowego w watku GUI (pobieranie kategorii przez compat.run_in_thread),
# zadnego restartu GUI, teksty bledow przez log.mask, zapis plikow atomowo (compat.atomic_write_text).
from __future__ import annotations

import json
import os
import re
import time
import types
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import compat, log, skin_fhd, uisafe
from .uisafe import SafeScreen

_log = log.get_logger(__name__)

try:
    from .model import PRODUCT_NAME as PRODUCT
except Exception:  # pragma: no cover - starszy model.py
    PRODUCT = "PLMaker"


# ---------------------------------------------------------------------------
# Importy Enigma2 z atrapami (modul musi sie importowac na PC bez Enigmy)
# ---------------------------------------------------------------------------
class _FakeWidget(object):
    """Atrapa komponentu GUI na PC (Label, MenuList, StaticText, ActionMap)."""

    def __init__(self, *args, **kwargs):
        first = args[0] if args else None
        self.text = first if isinstance(first, str) else ""
        self.list = first if isinstance(first, list) else []
        self.index = 0
        self.onSelectionChanged = []
        self.l = self  # noqa: E741 - zgodnosc z eListbox (self["x"].l.setList)
        self.actions = args[1] if len(args) > 1 and isinstance(args[1], dict) else {}
        self.enabled = True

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
        return self.list[self.index] if 0 <= self.index < len(self.list) else None

    def getSelectionIndex(self):
        return self.index

    def getCurrentIndex(self):
        return self.index

    def moveToIndex(self, idx):
        self.index = idx

    def setEnabled(self, enabled):
        self.enabled = bool(enabled)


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
    TYPE_YESNO = 0
    TYPE_INFO = 1
    TYPE_WARNING = 2
    TYPE_ERROR = 3


class _FakeChoiceBox(object):
    pass


class _FakeVirtualKeyBoard(object):
    pass


def _imp(module: str, name: str, fallback):
    try:
        mod = __import__(module, fromlist=[name])
        return getattr(mod, name)
    except Exception:
        return fallback


def _fake_text_entry(pos=(0, 0), size=(0, 0), font=0, flags=0, text="", color=None, color_sel=None, **kw):
    return (0, int(pos[0]), int(pos[1]), int(size[0]), int(size[1]), font, flags, text, color, color_sel)


def _fake_pixmap_entry(pos=(0, 0), size=(0, 0), png=None, **kw):
    return (4, int(pos[0]), int(pos[1]), int(size[0]), int(size[1]), png)


Screen = _imp("Screens.Screen", "Screen", _FakeScreen)
MessageBox = _imp("Screens.MessageBox", "MessageBox", _FakeMessageBox)
ChoiceBox = _imp("Screens.ChoiceBox", "ChoiceBox", _FakeChoiceBox)
VirtualKeyBoard = _imp("Screens.VirtualKeyBoard", "VirtualKeyBoard", _FakeVirtualKeyBoard)
ActionMap = _imp("Components.ActionMap", "ActionMap", _FakeWidget)
Label = _imp("Components.Label", "Label", _FakeWidget)
StaticText = _imp("Components.Sources.StaticText", "StaticText", _FakeWidget)
MenuList = _imp("Components.MenuList", "MenuList", _FakeWidget)
MultiContentEntryText = _imp("Components.MultiContent", "MultiContentEntryText", _fake_text_entry)
MultiContentEntryPixmapAlphaBlend = _imp("Components.MultiContent", "MultiContentEntryPixmapAlphaBlend",
                                         _fake_pixmap_entry)
_eListboxPythonMultiContent = _imp("enigma", "eListboxPythonMultiContent", None)
_gFont = _imp("enigma", "gFont", None)
RT_HALIGN_LEFT = _imp("enigma", "RT_HALIGN_LEFT", 0)
RT_HALIGN_RIGHT = _imp("enigma", "RT_HALIGN_RIGHT", 2)
RT_VALIGN_CENTER = _imp("enigma", "RT_VALIGN_CENTER", 8)

ACTION_CONTEXT = "PLMakerActions"
ACTION_NAMES = ("ok", "cancel", "red", "green", "yellow", "blue", "menu", "info", "up", "down", "left", "right",
                "pageUp", "pageDown", "text")

# 2.0 (zrzuty z dekodera): szare znaczniki (np. „TVP3 Białystok” w S7) byly nieczytelne z kanapy - jasniejsze
# kolory, a na podswietlonym (niebieskim) wierszu tekst zawsze bialy.
_COLOR_GRAY = 0x9A9A9A
_COLOR_NEW = 0xE0C040
_COLOR_TAG = 0xD0D0D0
_COLOR_MOVING = 0xFFB000
_COLOR_SELECTED = 0xFFFFFF

_keymap_checked = False


def ensure_keymap() -> None:
    """Wczytuje keymap.xml wtyczki, gdy kontekst PLMakerActions nie jest jeszcze znany (np. zaraz po
    instalacji, zanim OpenATV przeskanowal wtyczki). Bez restartu GUI."""
    global _keymap_checked
    if _keymap_checked:
        return
    _keymap_checked = True
    try:
        from Components.ActionMap import loadKeymap, queryKeyBinding
    except Exception:
        return
    try:
        if queryKeyBinding(ACTION_CONTEXT, "ok"):
            return
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "keymap.xml")
        if os.path.isfile(p):
            loadKeymap(p)
    except Exception as exc:  # brak keymapy nie moze zablokowac ekranu
        _log.warning("Nie mozna wczytac keymap.xml: %s", log.mask(str(exc)))


def keymap_ready() -> bool:
    """Czy kontekst PLMakerActions jest faktycznie wczytany (po ensure_keymap). Poza Enigma (PC/testy)
    wystarczy obecnosc pliku. False -> ekrany uzywaja kontekstow Enigmy, zeby EXIT zawsze dzialal."""
    if not os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "keymap.xml")):
        return False
    ensure_keymap()
    try:
        from Components.ActionMap import queryKeyBinding
    except Exception:
        return True
    try:
        return bool(queryKeyBinding(ACTION_CONTEXT, "ok"))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Teksty i drobne pomocnicze
# ---------------------------------------------------------------------------
_FOLD_MAP = str.maketrans({"ł": "l", "Ł": "L"})


def fold(text) -> str:
    """Do wyszukiwania: male litery, bez polskich znakow, pojedyncze spacje."""
    s = unicodedata.normalize("NFKD", str(text or "").translate(_FOLD_MAP))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.lower().split())


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n == 1:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def channels_word(n: int) -> str:
    return "%d %s" % (n, _plural(n, "kanał", "kanały", "kanałów"))


def _fmt_date(ts) -> str:
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    return time.strftime("%d.%m.%Y", time.localtime(ts))


def _err_text(exc) -> str:
    return log.mask(str(exc) or exc.__class__.__name__) if isinstance(exc, BaseException) else log.mask(str(exc))


class _SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


MODES = {
    "live": {
        "title": "Bukiety kanałów",
        "help": "Zaznaczone: {n} z {total}. OK – zaznacz/odznacz. MENU – zmień nazwę, przesuń, kanały.",
        "search": True,
        "empty": ("Nie wybrano żadnego bukietu. Przy aktualizacji bukiety kanałów %s zostaną usunięte. "
                  "Kontynuować?" % PRODUCT),
        "ask_update": True,
        "rename": "Zmień nazwę…",
        "rename_title": "Nazwa bukietu (pusta = nazwa dostawcy)",
        "restore": "Przywróć nazwę dostawcy",
        "info": "Każda zaznaczona kategoria dostawcy to jeden bukiet. MENU – zmiana nazwy, kolejność i kanały.",
    },
    "thematic": {
        "title": "Bukiety kanałów → tematy",
        "help": "Zaznaczone: {n} z {total}. OK – zaznacz/odznacz. MENU – zmień nazwę, przesuń, kategorie dostawcy.",
        "search": False,
        "empty": ("Nie wybrano żadnego tematu. Przy aktualizacji bukiety kanałów %s zostaną usunięte. "
                  "Kontynuować?" % PRODUCT),
        "ask_update": True,
        "rename": "Zmień nazwę…",
        "rename_title": "Nazwa bukietu (pusta = nazwa domyślna)",
        "restore": "Przywróć nazwę domyślną",
        "info": ("Układ tematyczny: %s sam układa kanały w bukiety Sport, Informacyjne, Dzieci… "
                 "Źródłem są zaznaczone kategorie dostawcy (MENU → Kategorie dostawcy…)." % PRODUCT),
    },
    "vod": {
        "title": "Filmy i seriale → kategorie filmów",
        "help": "Zaznaczone: {n} z {total}. Nic nie zaznaczone = bez filmów. MENU – zmień nazwę, przesuń, tylko polskie.",
        "search": True,
        "empty": "Nie wybrano żadnej kategorii – filmy nie zostaną dodane. Kontynuować?",
        "ask_update": True,
        "rename": "Zmień nazwę…",
        "rename_title": "Nazwa bukietu (pusta = nazwa dostawcy)",
        "restore": "Przywróć nazwę dostawcy",
        "info": "Każda zaznaczona kategoria filmów to jeden bukiet.",
    },
    "series": {
        "title": "Filmy i seriale → kategorie seriali",
        "help": "Zaznaczone: {n} z {total}. Nic nie zaznaczone = bez seriali. MENU – zmień nazwę, przesuń, tylko polskie.",
        "search": True,
        "empty": "Nie wybrano żadnej kategorii – seriale nie zostaną dodane. Kontynuować?",
        "ask_update": True,
        "rename": "Zmień nazwę…",
        "rename_title": "Nazwa bukietu (pusta = nazwa dostawcy)",
        "restore": "Przywróć nazwę dostawcy",
        "info": "Każda zaznaczona kategoria seriali to jeden bukiet (albo osobne bukiety seriali – patrz Filmy i seriale).",
    },
    "channels": {
        "title": "Kanały",
        "help": ("Widoczne kanały: {n} z {total}. OK – pokaż/ukryj kanał. MENU – nazwa, wersja i program TV kanału. "
                 "Ukryty kanał znika ze wszystkich bukietów."),
        "search": True,
        "empty": "",
        "ask_update": True,
        "rename": "Zmień nazwę kanału…",
        "rename_title": "Nazwa kanału (pusta = nazwa automatyczna)",
        "restore": "Przywróć nazwę",
        "info": "Kratka: kanał widoczny albo ukryty we wszystkich bukietach.",
    },
    "regional": {
        "title": "Kanały regionalne TVP3",
        "help": "Zaznacz miasta, których TVP3 chcesz oglądać. Żółty – wszystkie, niebieski – żadne.",
        "search": False,
        "empty": "",
        "ask_update": False,
        "rename": "",
        "rename_title": "",
        "restore": "",
        "info": ("Filtr działa po nazwie kanału we wszystkich zaznaczonych kategoriach dostawcy. "
                 "Ogólnopolskie „TVP 3” (bez miasta) zostaje zawsze. Gdy wszystkie miasta są odznaczone, "
                 "w bukietach nie ma regionalnych TVP3."),
    },
    "quality": {
        "title": "Kolejność jakości",
        "help": "Wersja wyżej wygrywa, np. FHD przed HD. OK – przesuń (↑/↓, OK kończy). Niebieski – przywróć domyślne.",
        "search": False,
        "empty": "",
        "ask_update": True,
        "rename": "",
        "rename_title": "",
        "restore": "",
        "info": ("Gdy dostawca ma ten sam kanał w kilku wersjach, zostaje ta, która stoi wyżej na tej liście. "
                 "Domyślnie: FHD, HD, 4K, SD, RAW – najwyższa dostępna jakość bez RAW. RAW to surowy sygnał od "
                 "nadawcy: często najlepszy obraz, ale czasem mniej stabilny. Wersja bez oznaczenia jakości "
                 "stoi tuż za SD."),
    },
    "foreign": {
        "title": "Kanały zagraniczne",
        "help": "Zaznaczone: {n} z {total}. OK – zaznacz kraj lub kategorię. MENU – pojedyncze kanały. TEXT – szukaj.",
        "search": True,
        "empty": "",
        "ask_update": True,
        "rename": "",
        "rename_title": "",
        "restore": "",
        "info": ("Kanały z zaznaczonych krajów i kategorii oraz kanały wybrane pojedynczo trafią do bukietu "
                 "„Zagraniczne” (albo osobnego bukietu dla każdego kraju – Więcej opcji). Filtr „tylko polskie” "
                 "ich nie dotyczy. Szukanie działa bez polskich znaków."),
    },
    "blacklist": {
        "title": "Ukryj kanały ze słowami",
        "help": "OK – włącz/wyłącz słowo. MENU – dodaj słowo. Odznaczone słowo zniknie po zapisie.",
        "search": False,
        "empty": "",
        "ask_update": True,
        "rename": "",
        "rename_title": "",
        "restore": "",
        "info": ("Kanały i kategorie dostawcy, w których nazwie jest któreś z tych słów, nie trafią do bukietów. "
                 "Liczy się całe słowo: „8K” ukryje „TVN 8K”, ale nie „TVN 8KANAL”. Treści dla dorosłych ukrywa "
                 "osobne ustawienie."),
    },
    "parental": {
        "title": "Zablokowane bukiety",
        "help": "Zaznaczone: {n} z {total}. OK – zablokuj/odblokuj bukiet. Zielony – zapisz.",
        "search": False,
        "empty": "",
        "ask_update": False,
        "rename": "",
        "rename_title": "",
        "restore": "",
        "info": ("Zaznaczone bukiety PLMaker wymagają PIN-u blokady rodzicielskiej. Bukiet 18+ blokuje też osobne "
                 "ustawienie „Blokuj kanały i filmy 18+”. Po podaniu PIN-u blokada wraca po godzinie albo w czuwaniu."),
    },
    "epg_sources": {
        "title": "Źródła programu TV",
        "help": "Wyższe źródło ma pierwszeństwo. OK – włącz/wyłącz. MENU – przesuń.",
        "search": False,
        "empty": "",
        "ask_update": False,
        "rename": "",
        "rename_title": "",
        "restore": "",
        "info": ("Program TV pobiera EPGImport ze źródeł zaznaczonych tutaj. Kanał dostaje program z najwyższego "
                 "źródła, które go ma. Kolejność zmienisz przez MENU → Przesuń."),
    },
}

_LOADING_TEXT = "Pobieranie listy od dostawcy…"
# pusta lista (audyt UX 2.0): zawsze mowimy, co zrobic
EMPTY_LIST_TEXTS = {
    "parental": "Brak bukietów PLMaker. Zrób najpierw aktualizację kanałów.",
    "blacklist": "Brak słów. MENU – „Dodaj słowo…”, np. BACKUP albo 8K.",
    "foreign": "Lista krajów pojawi się po pierwszej aktualizacji (menu główne → Aktualizuj kanały).",
}
EMPTY_LIST_DEFAULT = ("Lista jest pusta. Zrób aktualizację (menu główne → Aktualizuj kanały), żeby pobrać "
                      "kategorie od dostawcy.")
_LAST_LIST_SUFFIX = " (lista z ostatniej aktualizacji)"
_NO_INDEX_SIDE = "Liczba kanałów pojawi się po pierwszej aktualizacji."
_NO_INDEX_CHANNELS = "Lista kanałów pojawi się po pierwszej aktualizacji."
_NO_EPG_INDEX = "Najpierw zrób aktualizację, żeby pobrać listę programów TV."
_DISCARD = "Odrzucić zmiany?"
_SAVED_UPDATE = "Zapisano. Zmiany pojawią się po aktualizacji. Zaktualizować teraz?"
_WAIT_LOADING = "Poczekaj – trwa pobieranie listy od dostawcy."
_MOVE_TITLE = "Przesuwanie – ↑/↓ przesuwa, OK kończy"
_MOVE_NEEDS_ALL = "Wyczyść wyszukiwanie (MENU → Szukaj… z pustym tekstem), żeby przesuwać."


# ---------------------------------------------------------------------------
# Wiersze i model listy z kratkami
# ---------------------------------------------------------------------------
@dataclass
class Row:
    """Wiersz listy z kratkami. `label` = nazwa domyslna, `name` = nazwa wlasna (None = brak)."""
    id: str
    label: str
    on: bool = False
    name: Optional[str] = None
    original: str = ""            # nazwa u dostawcy (INFO, prawy panel)
    count: Optional[int] = None
    tags: List[str] = field(default_factory=list)
    gray: bool = False            # szary wiersz (np. "brak u dostawcy") - nadal mozna zaznaczyc
    locked: bool = False          # nie da sie zaznaczyc (np. "niedostepne dla listy M3U")
    confirm_on: str = ""          # pytanie Tak/Nie przed zaznaczeniem (domyslnie Nie)
    right: str = ""               # tekst w kolumnie po prawej
    hint: str = ""                # opis w dolnym pasku, gdy wiersz jest podswietlony
    prefix: str = ""              # przedrostek nazwy (wyswietlanie, nie edycja)
    pos: int = -1                 # pozycja u dostawcy ("Kolejnosc jak u dostawcy")
    data: Any = None

    def base_name(self) -> str:
        return self.name if self.name else self.label

    def display(self) -> str:
        base = self.base_name()
        return ("%s %s" % (self.prefix, base)) if self.prefix else base

    def all_tags(self) -> List[str]:
        out = []
        if self.name:
            out.append("✎")
        out.extend(t for t in self.tags if t)
        return out


@dataclass
class ChecklistResult:
    rows: List[Row]
    moved: bool = False           # uzytkownik zmienil kolejnosc (custom_order = True)
    order_reset: bool = False     # "Kolejnosc jak u dostawcy" (custom_order = False)
    update_now: bool = False      # odpowiedz "Tak" na "Zaktualizowac teraz?"
    extra: Dict[str, Any] = field(default_factory=dict)

    def selected_ids(self) -> List[str]:
        return [r.id for r in self.rows if r.on]


class ChecklistModel(object):
    """Stan listy z kratkami: zaznaczenie, wyszukiwanie, przesuwanie, nazwy. Bez zaleznosci od Enigmy."""

    def __init__(self, rows: Sequence[Row]):
        self.rows = list(rows)
        for i, r in enumerate(self.rows):
            if r.pos < 0:
                r.pos = i
        self.query = ""
        self._visible = list(range(len(self.rows)))
        self.moved = False
        self.order_reset = False
        self.dirty = False

    # --- widok
    def _refilter(self) -> None:
        q = fold(self.query)
        if not q:
            self._visible = list(range(len(self.rows)))
            return
        self._visible = [i for i, r in enumerate(self.rows)
                         if q in fold(r.display()) or q in fold(r.original) or q in fold(r.right)]

    @property
    def filtered(self) -> bool:
        return bool(self.query)

    def set_query(self, text: str) -> None:
        self.query = (text or "").strip()
        self._refilter()

    def visible(self) -> List[Row]:
        return [self.rows[i] for i in self._visible]

    def visible_count(self) -> int:
        return len(self._visible)

    def row(self, vi: int) -> Optional[Row]:
        if 0 <= vi < len(self._visible):
            return self.rows[self._visible[vi]]
        return None

    def index_of(self, row_id: str) -> int:
        for vi, i in enumerate(self._visible):
            if self.rows[i].id == row_id:
                return vi
        return -1

    def selected_count(self) -> int:
        return sum(1 for r in self.rows if r.on)

    def total(self) -> int:
        return len(self.rows)

    # --- zaznaczanie
    def set_on(self, vi: int, on: bool) -> bool:
        r = self.row(vi)
        if r is None or r.locked or r.on == bool(on):
            return False
        r.on = bool(on)
        self.dirty = True
        return True

    def toggle(self, vi: int) -> bool:
        r = self.row(vi)
        if r is None or r.locked:
            return False
        return self.set_on(vi, not r.on)

    def set_all(self, on: bool, skip: Optional[Callable[[Row], bool]] = None) -> List[Row]:
        """Zolty/niebieski: dotyczy tylko widocznych wierszy (przy wyszukiwaniu - tylko pasujacych)."""
        changed = []
        for r in self.visible():
            if r.locked or r.on == bool(on) or (skip is not None and skip(r)):
                continue
            r.on = bool(on)
            changed.append(r)
        if changed:
            self.dirty = True
        return changed

    def invert(self, skip: Optional[Callable[[Row], bool]] = None) -> int:
        n = 0
        for r in self.visible():
            if not r.locked and not (skip is not None and skip(r)):
                r.on = not r.on
                n += 1
        if n:
            self.dirty = True
        return n

    # --- kolejnosc
    def can_move(self) -> bool:
        return not self.filtered

    def move(self, vi: int, delta: int) -> int:
        """Przesuwa wiersz o `delta` pozycji (z obcieciem do granic). Zwraca nowy indeks widoku."""
        if not self.can_move() or not (0 <= vi < len(self.rows)) or delta == 0:
            return vi
        new = max(0, min(len(self.rows) - 1, vi + delta))
        if new == vi:
            return vi
        r = self.rows.pop(vi)
        self.rows.insert(new, r)
        self._refilter()
        self.moved = True
        self.order_reset = False
        self.dirty = True
        return new

    def provider_order(self) -> None:
        self.rows.sort(key=lambda r: r.pos)
        self._refilter()
        self.moved = False
        self.order_reset = True
        self.dirty = True

    # --- nazwy
    def rename(self, vi: int, text: Optional[str]) -> bool:
        r = self.row(vi)
        if r is None or text is None:
            return False
        t = " ".join(str(text).split())
        new = t if t and t != r.label else None
        if new == r.name:
            return False
        r.name = new
        self.dirty = True
        return True

    def restore_name(self, vi: int) -> bool:
        r = self.row(vi)
        if r is None or r.name is None:
            return False
        r.name = None
        self.dirty = True
        return True

    def result(self) -> ChecklistResult:
        return ChecklistResult(rows=list(self.rows), moved=self.moved, order_reset=self.order_reset)


# ---------------------------------------------------------------------------
# Model wyboru kanalow (S12a)
# ---------------------------------------------------------------------------
@dataclass
class PickerChannel:
    key: str
    name: str
    category: str = ""
    missing: bool = False


class PickerModel(object):
    """S12a: zaznaczone klucze w kolejnosci bukietu, widok wszystkich (alfabetycznie) albo tylko zaznaczonych."""

    def __init__(self, channels: Sequence[PickerChannel], keys: Sequence[str]):
        seen = set()
        uniq = []
        for c in channels:
            if c.key and c.key not in seen:
                seen.add(c.key)
                uniq.append(c)
        # fold() liczone raz: przy 14 tys. kanalow kazde wyszukiwanie/strzalka liczylo je od nowa w watku GUI
        self._folds = dict((c.key, self._fold_fields(c)) for c in uniq)
        self.channels = sorted(uniq, key=lambda c: (self._folds[c.key][0], c.key))
        self.by_key = dict((c.key, c) for c in self.channels)
        self.keys = []  # type: List[str]
        for k in keys or []:
            k = str(k)
            if k and k not in self.keys:
                self.keys.append(k)
        self.query = ""
        self.only_selected = False
        self.moved = False
        self.dirty = False
        self._vis = None  # type: Optional[List[PickerChannel]]

    @staticmethod
    def _fold_fields(c: PickerChannel) -> Tuple[str, str, str, str]:
        name = fold(c.name)
        return name, name.replace(" ", ""), fold(c.key).replace(" ", ""), fold(c.category)

    def _fields(self, c: PickerChannel) -> Tuple[str, str, str, str]:
        f = self._folds.get(c.key)          # brak = kanal „brak u dostawcy” (kilka sztuk)
        return f if f is not None else self._fold_fields(c)

    def channel(self, key: str) -> PickerChannel:
        c = self.by_key.get(key)
        return c if c is not None else PickerChannel(key=key, name=key, category="", missing=True)

    def visible(self) -> List[PickerChannel]:
        """Widok zaznaczonych: kolejnosc bukietu. Widok wszystkich przy wyszukiwaniu: najpierw dokladne
        trafienia (klucz albo nazwa bez spacji), potem poczatek nazwy, potem reszta - alfabetycznie.
        Wynik w pamieci do zmiany zapytania, widoku albo zaznaczonych (nie modyfikowac zwroconej listy)."""
        if self._vis is None:
            self._vis = self._compute_visible()
        return self._vis

    def _compute_visible(self) -> List[PickerChannel]:
        items = [self.channel(k) for k in self.keys] if self.only_selected else list(self.channels)
        q = fold(self.query)
        if not q:
            return items
        qn = q.replace(" ", "")
        fields = self._fields
        items = [c for c in items for f in (fields(c),)
                 if q in f[0] or qn in f[1] or qn in f[2] or q in f[3]]
        if self.only_selected:
            return items

        def rank(c):
            f = fields(c)
            name, key = f[1], f[2]
            if key == qn or name == qn:
                return 0
            if key.startswith(qn) or name.startswith(qn):
                return 1
            return 2

        return sorted(items, key=lambda c: (rank(c), fields(c)[0], c.key))

    def item(self, vi: int) -> Optional[PickerChannel]:
        items = self.visible()
        return items[vi] if 0 <= vi < len(items) else None

    def is_on(self, key: str) -> bool:
        return key in self.keys

    def set_query(self, text: str) -> None:
        self.query = (text or "").strip()
        self._vis = None

    def set_only_selected(self, value: bool) -> None:
        self.only_selected = bool(value)
        self._vis = None

    def toggle(self, vi: int) -> bool:
        c = self.item(vi)
        if c is None:
            return False
        if c.key in self.keys:
            self.keys.remove(c.key)
        else:
            self.keys.append(c.key)
        if self.only_selected:
            self._vis = None            # widok wszystkich nie zalezy od zaznaczenia
        self.dirty = True
        return True

    def invert_visible(self) -> int:
        items = list(self.visible())
        for c in items:
            if c.key in self.keys:
                self.keys.remove(c.key)
            else:
                self.keys.append(c.key)
        self._vis = None
        if items:
            self.dirty = True
        return len(items)

    def clear_all(self) -> None:
        if self.keys:
            self.keys = []
            self._vis = None
            self.dirty = True

    def can_move(self) -> bool:
        return self.only_selected and not self.query

    def move(self, vi: int, delta: int) -> int:
        if not self.can_move() or not (0 <= vi < len(self.keys)) or delta == 0:
            return vi
        new = max(0, min(len(self.keys) - 1, vi + delta))
        if new == vi:
            return vi
        k = self.keys.pop(vi)
        self.keys.insert(new, k)
        self._vis = None
        self.moved = True
        self.dirty = True
        return new

    def result(self) -> List[str]:
        return list(self.keys)


# ---------------------------------------------------------------------------
# Model wyboru programu TV dla kanalu (sekcja 11.1)
# ---------------------------------------------------------------------------
EPG_AUTO = "auto"
EPG_NONE = "none"
EPG_SET = "set"

SOURCE_LABELS = {"iptvepg": "iptv-epg.org", "epgshare01": "epgshare01", "provider": "od dostawcy"}


@dataclass
class EpgChoice:
    action: str                    # EPG_AUTO | EPG_NONE | EPG_SET
    epg_id: str = ""
    display: str = ""
    source: str = ""
    score: Optional[float] = None


class EpgPickerModel(object):
    def __init__(self, candidates: Sequence[tuple], current: Optional[str] = None):
        self.current = current         # None = automatycznie, "" = bez programu, inaczej id
        self.query = ""
        self.candidates = []  # type: List[EpgChoice]
        self.set_candidates(candidates)

    def set_candidates(self, candidates: Sequence[tuple]) -> None:
        out = []
        seen = set()
        for c in candidates or []:
            try:
                epg_id, display, source, score = (list(c) + [None, None, None, None])[:4]
            except Exception:
                continue
            if not epg_id:
                continue
            key = (str(epg_id), str(source or ""))
            if key in seen:
                continue
            seen.add(key)
            out.append(EpgChoice(EPG_SET, str(epg_id), str(display or epg_id), str(source or ""), score))
        self.candidates = out

    def items(self) -> List[EpgChoice]:
        head = [EpgChoice(EPG_AUTO, display="Automatycznie (dopasowanie %s)" % PRODUCT),
                EpgChoice(EPG_NONE, display="Bez programu TV")]
        q = fold(self.query)
        cands = self.candidates
        if q:
            cands = [c for c in cands if q in fold(c.display) or q in fold(c.epg_id)]
        return head + cands

    def item(self, vi: int) -> Optional[EpgChoice]:
        items = self.items()
        return items[vi] if 0 <= vi < len(items) else None

    def is_current(self, choice: EpgChoice) -> bool:
        if choice.action == EPG_AUTO:
            return self.current is None
        if choice.action == EPG_NONE:
            return self.current == ""
        return bool(self.current) and choice.epg_id == self.current


# ---------------------------------------------------------------------------
# Wiersze MultiContent
# ---------------------------------------------------------------------------
_icons = None  # type: Optional[Tuple[Any, Any]]


def _checkbox_icons():
    """(lock_on, lock_off) ze skina, jak w Components.SelectionList; (None, None) gdy brak."""
    global _icons
    if _icons is not None:
        return _icons
    on = off = None
    try:
        from Tools.Directories import resolveFilename
        from Tools.LoadPixmap import LoadPixmap
        import Tools.Directories as d
        for scope, base in ((getattr(d, "SCOPE_GUISKIN", None), "icons/"),
                            (getattr(d, "SCOPE_CURRENT_SKIN", None), "icons/"),
                            (getattr(d, "SCOPE_CURRENT_SKIN", None), "skin_default/icons/")):
            if scope is None:
                continue
            p_on = resolveFilename(scope, base + "lock_on.png")
            p_off = resolveFilename(scope, base + "lock_off.png")
            if p_on and os.path.isfile(p_on) and p_off and os.path.isfile(p_off):
                on, off = LoadPixmap(path=p_on), LoadPixmap(path=p_off)
                if on is not None and off is not None:
                    break
                on = off = None
    except Exception:
        on = off = None
    _icons = (on, off)
    return _icons


def _sc(v: float, s: float) -> int:
    return int(round(v * s))


def _text(x, y, w, h, s, text, font=0, right=False, color=None):
    flags = (RT_HALIGN_RIGHT if right else RT_HALIGN_LEFT) | RT_VALIGN_CENTER
    kw = {}
    if color is not None:
        # szary/znacznik na niebieskim pasku zaznaczenia ginal - podswietlony wiersz pisze na bialo;
        # kolory "przesuwam" i "NOWA" zostaja, bo niosa informacje
        sel = color if color in (_COLOR_MOVING, _COLOR_NEW) else _COLOR_SELECTED
        kw = {"color": color, "color_sel": sel}
    return MultiContentEntryText(pos=(_sc(x, s), _sc(y, s)), size=(_sc(w, s), _sc(h, s)), font=font,
                                 flags=flags, text=text, **kw)


def _checkbox(on: Optional[bool], h: int, s: float, gray: bool) -> list:
    if on is None:
        return []
    icon_on, icon_off = _checkbox_icons()
    icon = icon_on if on else icon_off
    if icon is not None:
        return [MultiContentEntryPixmapAlphaBlend(pos=(_sc(10, s), _sc((h - 30) // 2, s)),
                                                  size=(_sc(30, s), _sc(30, s)), png=icon)]
    return [_text(5, 0, 50, h, s, "[x]" if on else "[ ]", 0, color=_COLOR_GRAY if gray else None)]


def build_row_entry(key, on: Optional[bool], name: str, tags: Sequence[str], count: Optional[int],
                    width: int, height: int, s: float, gray: bool = False, moving: bool = False,
                    tag_width: int = 0, count_width: int = 0, new: bool = False,
                    clipped: Optional[list] = None) -> list:
    """Wiersz: [kratka] nazwa ......... znaczniki  liczba. Wymiary w pikselach FHD, `s` = skala.

    §15.3: kolumna nazwy = szerokosc listy minus kratka, liczba, znaczniki i miejsce na pasek przewijania;
    za dlugie teksty koncza sie „…” (pelny tekst pokazuje dolny pasek). clipped: lista, do ktorej
    dopisujemy True, gdy cos zostalo uciete."""
    entry = [key]
    entry.extend(_checkbox(on, height, s, gray))
    x = 55 if on is not None else 15
    right_edge = width - skin_fhd.SCROLLBAR_RESERVE
    cut = False
    if count_width:
        entry.append(_text(right_edge - count_width, 0, count_width, height, s,
                           "" if count is None else str(count), 0, right=True,
                           color=_COLOR_GRAY if gray else None))
        right_edge -= count_width + 15
    tag_text = "  ".join(t for t in tags if t)
    if tag_width and tag_text:
        tag_text, c1 = skin_fhd.ellipsize(tag_text, tag_width, skin_fhd.FONT_SMALL)
        cut = cut or c1
        entry.append(_text(right_edge - tag_width, 0, tag_width, height, s, tag_text, 1, right=True,
                           color=_COLOR_GRAY if gray else (_COLOR_NEW if new else _COLOR_TAG)))
        right_edge -= tag_width + 10
    color = _COLOR_MOVING if moving else (_COLOR_GRAY if gray else None)
    name_w = max(50, right_edge - x)
    shown, c2 = skin_fhd.ellipsize(("↕ " + name) if moving else name, name_w, skin_fhd.FONT_MAIN)
    entry.append(_text(x, 0, name_w, height, s, shown, 0, color=color))
    if clipped is not None and (cut or c2):
        clipped.append(True)
    return entry


def tag_column_width(tag_texts: Sequence[str], cap: int) -> int:
    """Szerokosc kolumny znacznikow dopasowana do najdluzszego tekstu (najwyzej `cap`) - reszta dla nazwy."""
    need = max([skin_fhd.text_width(t, skin_fhd.FONT_SMALL) for t in tag_texts if t] or [0])
    return min(cap, need + 10) if need else 0


def row_full_text(row: "Row") -> str:
    """Pelny tekst wiersza do dolnego paska (gdy na liscie zostal skrocony)."""
    parts = [row.display()] + [t for t in row.all_tags() if t] + ([row.right] if row.right else [])
    return " · ".join(p for p in parts if p)


# ---------------------------------------------------------------------------
# Wspolna baza ekranow list
# ---------------------------------------------------------------------------
class _ListScreen(SafeScreen, Screen):
    """Klawisze z kontekstu PLMakerActions, nawigacja po liscie, komunikaty i pytania."""

    SKIN_NAME = "PLMakerChecklist"

    def _initList(self, skin_name: str):
        ensure_keymap()
        self._skin_name = skin_name
        self._s = skin_fhd.factor()
        self._index = 0
        self._closed = False
        self._modal = 0
        self["list"] = MenuList([], False, content=_eListboxPythonMultiContent) \
            if _eListboxPythonMultiContent is not None else MenuList([])
        self["side"] = Label("")
        self["description"] = Label("")
        for k in ("key_red", "key_green", "key_yellow", "key_blue"):
            self[k] = StaticText("")
        actions = dict((name, getattr(self, "_act_" + name)) for name in ACTION_NAMES)
        self["actions"] = ActionMap([ACTION_CONTEXT], uisafe.guard_actions(actions, self), -1)
        try:
            self.onLayoutFinish.append(self._layoutFinished)
        except AttributeError:
            pass
        try:
            self.onClose.append(self._markClosed)
        except AttributeError:
            pass

    def _markClosed(self):
        self._closed = True
        ev = getattr(self, "_loadCancel", None)
        if ev is not None:
            ev.set()                    # przerwij pobieranie z sieci uruchomione z tego ekranu

    def _layoutFinished(self):
        lst = self["list"]
        s = self._s
        try:
            lst.enableAutoNavigation(False)     # OpenATV 7.x: strzalki obsluguje nasza mapa akcji
        except Exception:
            pass
        try:
            if _gFont is not None:
                lst.l.setFont(0, _gFont("Regular", _sc(skin_fhd.FONT_MAIN, s)))
                lst.l.setFont(1, _gFont("Regular", _sc(skin_fhd.FONT_SMALL, s)))
            lst.l.setItemHeight(_sc(skin_fhd.item_height(self._skin_name), s))
        except Exception as exc:
            _log.debug("Ustawienie czcionek listy: %s", exc)
        self._render()

    # --- do nadpisania
    def _count(self) -> int:
        return 0

    def _entries(self) -> list:
        return []

    def _afterMove(self):
        self._updateTexts()

    def _updateTexts(self):
        pass

    # --- lista
    def _current(self) -> int:
        n = self._count()
        idx = self._index
        try:
            got = self["list"].getSelectionIndex()
            if isinstance(got, int):
                idx = got
        except Exception:
            pass
        if n <= 0:
            return 0
        return max(0, min(n - 1, idx))

    def _goto(self, idx: int):
        n = self._count()
        self._index = max(0, min(n - 1, idx)) if n > 0 else 0
        try:
            self["list"].moveToIndex(self._index)
        except Exception:
            pass
        self._afterMove()

    def _render(self, keep_index: Optional[int] = None):
        idx = self._current() if keep_index is None else keep_index
        n = self._count()
        # indeks przed budowa wierszy: _entries oznacza przesuwany wiersz („↕”) wg self._index
        self._index = max(0, min(n - 1, idx)) if n > 0 else 0
        entries = self._entries()
        try:
            self["list"].setList(entries)
        except Exception as exc:
            _log.debug("setList: %s", exc)
        self._index = max(0, min(len(entries) - 1, idx)) if entries else 0
        try:
            if entries:
                self["list"].moveToIndex(self._index)
        except Exception:
            pass
        self._updateTexts()

    def _page(self) -> int:
        return skin_fhd.page_rows(self._skin_name)

    def _nav(self, delta: int, wrap: bool):
        n = self._count()
        if n <= 0:
            return
        cur = self._current()
        if wrap:
            self._goto((cur + delta) % n)
        else:
            self._goto(max(0, min(n - 1, cur + delta)))

    # --- dialogi
    def _isCurrent(self) -> bool:
        cur = getattr(getattr(self, "session", None), "current_dialog", None)
        return cur is None or cur is self

    def _message(self, text, kind="info", callback=None):
        types_ = {"info": MessageBox.TYPE_INFO, "error": MessageBox.TYPE_ERROR,
                  "warning": getattr(MessageBox, "TYPE_WARNING", MessageBox.TYPE_INFO)}
        self._modal += 1

        def done(*args):
            self._modal -= 1
            if callback is not None:
                callback()

        uisafe.open_screen(self.session, done, MessageBox, log.mask(text), types_.get(kind, MessageBox.TYPE_INFO))

    def _ask(self, text, callback, default=False):
        self._modal += 1

        def done(answer=None):
            self._modal -= 1
            callback(bool(answer))

        uisafe.open_screen(self.session, done, MessageBox, log.mask(text), MessageBox.TYPE_YESNO, default=default)

    def _choice(self, title, items, callback):
        """items: [(etykieta, klucz)]; callback(klucz albo None)."""
        self._modal += 1

        def done(choice=None):
            self._modal -= 1
            callback(choice[1] if choice else None)

        uisafe.open_screen(self.session, done, ChoiceBox, title=title, list=list(items))

    def _keyboard(self, title, text, callback):
        self._modal += 1

        def done(value=None):
            self._modal -= 1
            callback(value)

        uisafe.open_screen(self.session, done, VirtualKeyBoard, title=title, text=text or "")

    def _showInfo(self, text):
        self._message(text, "info")

    # --- akcje (wszystkie zadeklarowane w keymap.xml maja obsluge)
    def _act_ok(self):
        pass

    def _act_cancel(self):
        pass

    def _act_red(self):
        pass

    def _act_green(self):
        pass

    def _act_yellow(self):
        pass

    def _act_blue(self):
        pass

    def _act_menu(self):
        pass

    def _act_info(self):
        pass

    def _act_text(self):
        pass

    def _act_up(self):
        self._nav(-1, True)

    def _act_down(self):
        self._nav(1, True)

    def _act_left(self):
        self._nav(-self._page(), False)

    def _act_right(self):
        self._nav(self._page(), False)

    def _act_pageUp(self):
        self._nav(-self._page(), False)

    def _act_pageDown(self):
        self._nav(self._page(), False)


# ---------------------------------------------------------------------------
# PLMakerChecklist (S2, S3, S7, S8a, tematy)
# ---------------------------------------------------------------------------
class PLMakerChecklist(_ListScreen):
    """Lista z kratkami.

    menu_actions: lista (etykieta, fn) albo (etykieta, fn, widoczne) - fn(screen, row), widoczne(row) -> bool.
    info_fn(row) -> str: tekst INFO; side_fn(row) -> str: prawy panel (None = lista na cala szerokosc).
    Dodatkowe argumenty (opcjonalne): loader() -> dane (w watku), on_loaded(dane) -> [Row] (watek GUI),
    on_save(ChecklistResult) -> None albo tekst bledu, ask_update (domyslnie wg trybu),
    epg_enabled (S8a: czy pytac o wylaczenie programu TV przy braku zrodel).
    Zamkniecie: ChecklistResult po zapisie, None po anulowaniu.
    """

    def __init__(self, session, mode="live", title=None, items=None, help=None, menu_actions=None,
                 allow_move=True, allow_rename=True, info_fn=None, side_fn=None, loader=None, on_loaded=None,
                 on_save=None, ask_update=None, epg_enabled=True, wizard_abort=None):
        self.mode = mode if mode in MODES else "live"
        cfg = MODES[self.mode]
        # krok kreatora (S19): przyciski Wstecz/Dalej, EXIT pyta o przerwanie konfiguracji -> close("abort")
        self._wizard_abort = wizard_abort or None
        if self.mode == "regional":
            skin_name = "PLMakerChecklistCities"
        else:
            skin_name = "PLMakerChecklist" if side_fn is not None else "PLMakerChecklistWide"
        self.skin = skin_fhd.skin(skin_name)
        self.skinName = skin_name
        Screen.__init__(self, session)
        self._initList(skin_name)
        self.model = ChecklistModel([r if isinstance(r, Row) else row_from_item(r) for r in (items or [])])
        self._title = title or cfg["title"]
        self._help = help if help else cfg["help"]
        self._menu_actions = list(menu_actions or [])
        self.allow_move = bool(allow_move)
        self.allow_rename = bool(allow_rename) and bool(cfg["rename"])
        self._info_fn = info_fn
        self._side_fn = side_fn
        self._loader = loader
        self._on_loaded = on_loaded
        self._on_save = on_save
        self._ask_update = cfg["ask_update"] if ask_update is None else bool(ask_update)
        self._epg_enabled = bool(epg_enabled)
        self._moving = False
        self._loading = False
        self._stale = False
        self._extra = {}  # type: Dict[str, Any]
        self._show_counts = any(r.count is not None for r in self.model.rows)
        self._updateTitle()
        self._render(0)
        if loader is not None:
            self._startLoad()

    # --- ladowanie w tle
    def _startLoad(self):
        self._loading = True
        self._updateTexts()

        def done(data):
            if self._closed:
                return
            self._loading = False
            try:
                rows = self._on_loaded(data) if self._on_loaded is not None else data
                if rows is not None:
                    self._replaceRows(rows)
            except Exception as exc:
                _log.warning("Lista kategorii: %s", _err_text(exc))
                self._stale = True
            self._updateTitle()
            self._render()

        def failed(exc):
            if self._closed:
                return
            _log.warning("Pobieranie listy od dostawcy: %s", _err_text(exc))
            self._loading = False
            self._stale = True
            self._updateTitle()
            self._render()

        loader = self._loader
        if getattr(loader, "accepts_cancel", False):
            import threading
            ev = threading.Event()
            self._loadCancel = ev
            compat.run_in_thread(loader, ev, on_done=done, on_error=failed)
            return
        compat.run_in_thread(loader, on_done=done, on_error=failed)

    def _replaceRows(self, rows):
        cur = self.model.row(self._current())
        cur_id = cur.id if cur is not None else None
        query = self.model.query
        self.model = ChecklistModel([r if isinstance(r, Row) else row_from_item(r) for r in rows])
        self.model.set_query(query)
        self._show_counts = any(r.count is not None for r in self.model.rows)
        if cur_id is not None:
            vi = self.model.index_of(cur_id)
            if vi >= 0:
                self._index = vi

    # --- teksty
    def _updateTitle(self):
        if self._moving:
            title = _MOVE_TITLE
        else:
            title = self._title + (_LAST_LIST_SUFFIX if self._stale else "")
            if self.model.query:
                title += " – Szukaj: %s" % self.model.query
        self.setTitle(title)

    def _updateTexts(self):
        if getattr(self, "model", None) is None:
            return
        row = self.model.row(self._current())
        if self._loading:
            desc = _LOADING_TEXT
        elif self.model.total() == 0:
            desc = EMPTY_LIST_TEXTS.get(self.mode, EMPTY_LIST_DEFAULT)
        elif self.model.visible_count() == 0 and self.model.query:
            desc = "Nic nie pasuje do „%s”. TEXT – szukaj ponownie, pusty tekst pokaże wszystko." % self.model.query
        elif row is not None and row.id in getattr(self, "_clipped", ()):
            # §15.3: wiersz skrocony „…” - pelny tekst w dolnym pasku (z opisem, jesli jest)
            desc = row_full_text(row) + ((" – " + row.hint) if row.hint else "")
        elif row is not None and row.hint:
            desc = row.hint
        else:
            desc = self._help.format_map(_SafeDict(n=self.model.selected_count(), total=self.model.total(),
                                                   visible=self.model.visible_count()))
        self["description"].setText(desc)
        if self._loading:
            side = _LOADING_TEXT
        elif self._side_fn is not None and row is not None:
            try:
                side = self._side_fn(row) or ""
            except Exception as exc:
                _log.debug("Prawy panel: %s", exc)
                side = ""
        else:
            side = ""
        self["side"].setText(log.mask(side))
        if self._moving:
            labels = ("", "", "", "")
        else:
            vis = self.model.filtered
            wiz = getattr(self, "_wizard_abort", None)
            labels = ("Wstecz" if wiz else "Anuluj", "Dalej" if wiz else "Zapisz",
                      "Zaznacz widoczne" if vis else "Zaznacz wszystkie",
                      "Odznacz widoczne" if vis else "Odznacz wszystkie")
        for key, text in zip(("key_red", "key_green", "key_yellow", "key_blue"), labels):
            self[key].setText(text)

    # --- lista
    def _count(self) -> int:
        return self.model.visible_count()

    def _entries(self) -> list:
        width = skin_fhd.list_width(self._skin_name)
        h = skin_fhd.item_height(self._skin_name)
        def tag_list(r):
            return r.all_tags() + ([r.right] if r.right else [])

        cap = 380 if width <= skin_fhd.LIST_W else 700
        tag_w = tag_column_width(["  ".join(t for t in tag_list(r) if t) for r in self.model.rows], cap)
        count_w = 90 if self._show_counts else 0
        moving_id = None
        if self._moving:
            r = self.model.row(self._index)
            moving_id = r.id if r is not None else None
        out = []
        self._clipped = set()
        for r in self.model.visible():
            cut = []
            out.append(build_row_entry((r.id,), None if getattr(self, "_no_checkbox", False) else r.on,
                                       r.display(), tag_list(r), r.count, width, h, self._s,
                                       gray=r.gray or r.locked, moving=(r.id == moving_id),
                                       tag_width=tag_w, count_width=count_w, new=("NOWA" in r.tags),
                                       clipped=cut))
            if cut:
                self._clipped.add(r.id)
        return out

    def currentRow(self) -> Optional[Row]:
        return self.model.row(self._current())

    def refresh(self):
        """Do uzycia przez akcje MENU po zmianie danych wiersza."""
        self._render()

    def markDirty(self):
        self.model.dirty = True
        self._render()

    def _busy(self) -> bool:
        if self._loading:
            self._message(_WAIT_LOADING)
            return True
        return False

    # --- klawisze
    def _act_ok(self):
        if self._moving:
            self._moving = False
            self._updateTitle()
            self._render()
            return
        if self._busy():
            return
        vi = self._current()
        row = self.model.row(vi)
        if row is None or row.locked:
            return
        if not row.on and row.confirm_on:
            def answer(yes):
                if yes:
                    self.model.set_on(self.model.index_of(row.id), True)
                    self._render()
            self._ask(row.confirm_on, answer, default=False)
            return
        self.model.toggle(vi)
        self._render(vi)

    def _act_up(self):
        if self._moving:
            self._move(-1)
        else:
            _ListScreen._act_up(self)

    def _act_down(self):
        if self._moving:
            self._move(1)
        else:
            _ListScreen._act_down(self)

    def _act_left(self):
        if self._moving:
            self._move(-self._page())
        else:
            _ListScreen._act_left(self)

    def _act_right(self):
        if self._moving:
            self._move(self._page())
        else:
            _ListScreen._act_right(self)

    def _act_pageUp(self):
        self._act_left()

    def _act_pageDown(self):
        self._act_right()

    def _move(self, delta):
        vi = self._current()
        new = self.model.move(vi, delta)
        self._render(new)

    def _act_yellow(self):
        if self._moving or self._busy():
            return
        confirm = [r for r in self.model.visible() if not r.on and not r.locked and r.confirm_on]
        self.model.set_all(True, skip=lambda r: bool(r.confirm_on))
        self._render()
        self._confirmEach(confirm)

    def _confirmEach(self, rows):
        """Wiersze z confirm_on wlaczamy dopiero po „Tak” - osobne pytanie dla kazdej tresci, po kolei
        (np. licencja epg.ovh, potem login i haslo w adresie programu od dostawcy)."""
        groups = []  # type: List[Tuple[str, List[Row]]]
        for r in rows:
            for text, members in groups:
                if text == r.confirm_on:
                    members.append(r)
                    break
            else:
                groups.append((r.confirm_on, [r]))
        if not groups:
            return
        text, members = groups[0]
        rest = [r for _text, more in groups[1:] for r in more]

        def answer(yes):
            if yes:
                for r in members:
                    vi = self.model.index_of(r.id)
                    if vi >= 0:
                        self.model.set_on(vi, True)
                self._render()
            self._confirmEach(rest)
        self._ask(text, answer, default=False)

    def _act_blue(self):
        if self._moving or self._busy():
            return
        self.model.set_all(False)
        self._render()

    def _act_red(self):
        if self._moving:
            return
        self._back()

    def _act_cancel(self):
        if self._moving:
            self._moving = False
            self._updateTitle()
            self._render()
            return
        if getattr(self, "_wizard_abort", None):
            self._ask(self._wizard_abort, lambda yes: yes and self.close("abort"), default=False)
            return
        self._back()

    def _back(self):
        if self.model.dirty:
            self._ask(_DISCARD, lambda yes: yes and self._closeUnsaved(), default=False)
            return
        self._closeUnsaved()

    def markChildSaved(self):
        """Lista otwarta z tej (S3 z S2, „Kategorie dostawcy…” z tematow) zapisala zmiany od razu."""
        self._child_saved = True

    def _closeUnsaved(self):
        # ta lista bez zapisu, ale podrzedna zapisala zmiany: zaproponuj aktualizacje jak po Zapisz
        if getattr(self, "_child_saved", False) and self._ask_update:
            def answer(yes):
                if yes:
                    res = self.model.result()
                    res.update_now = True
                    res.extra["children_only"] = True
                    self.close(res)
                else:
                    self.close(None)
            self._ask(_SAVED_UPDATE, answer, default=False)
            return
        self.close(None)

    def _act_text(self):
        if self._moving or not MODES[self.mode]["search"]:
            return
        self._search()

    def _act_info(self):
        if self._moving:
            return
        row = self.currentRow()
        text = ""
        if self._info_fn is not None and row is not None:
            try:
                text = self._info_fn(row) or ""
            except Exception as exc:
                _log.warning("INFO: %s", _err_text(exc))
        if not text:
            text = MODES[self.mode]["info"]
        self._showInfo(text)

    def _act_menu(self):
        if self._moving or self._busy():
            return
        row = self.currentRow()
        # S8a ma w MENU „Przesuń” (pomoc i INFO to obiecuja), skrot „MENU = odwroc” tylko dla regionalnych
        if self.mode == "regional" and not self._menu_actions:
            self.keyInvert()
            return
        items = self._menuItems(row)
        if not items:
            return
        title = "Opcje: %s" % row.display() if row is not None else "Opcje"
        handlers = dict((key, fn) for _label, key, fn in items)
        self._choice(title, [(label, key) for label, key, _fn in items],
                     lambda key: key is not None and key in handlers and handlers[key]())

    def _menuItems(self, row) -> List[Tuple[str, str, Callable[[], Any]]]:
        cfg = MODES[self.mode]
        out = []  # type: List[Tuple[str, str, Callable[[], Any]]]
        if row is not None and self.allow_rename:
            out.append((cfg["rename"], "rename", self.keyRename))
            if row.name:
                out.append((cfg["restore"], "restore", self.keyRestoreName))
        if row is not None and self.allow_move:
            out.append(("Przesuń", "move", self.keyStartMove))
        for i, act in enumerate(self._menu_actions):
            label, fn = act[0], act[1]
            visible = act[2] if len(act) > 2 else None
            if row is None and visible is not None:
                continue
            try:
                if visible is not None and not visible(row):
                    continue
            except Exception:
                continue
            out.append((label, "custom%d" % i, (lambda f=fn: f(self, self.currentRow()))))
        out.append(("Odwróć zaznaczenie", "invert", self.keyInvert))
        if cfg["search"]:
            out.append(("Szukaj…", "search", self._search))
        if self.allow_move:
            out.append(("Kolejność jak u dostawcy" if self.mode != "thematic" else "Przywróć domyślną kolejność",
                        "order", self.keyProviderOrder))
        return out

    # --- operacje (publiczne, uzywane tez przez testy)
    def keyInvert(self):
        # wylaczyc wiersz z pytaniem mozna od razu, wlaczyc - dopiero po „Tak” (login i haslo, licencja)
        confirm = [r for r in self.model.visible() if not r.on and not r.locked and r.confirm_on]
        self.model.invert(skip=lambda r: bool(r.confirm_on) and not r.on)
        self._render()
        self._confirmEach(confirm)

    def keyRename(self):
        row = self.currentRow()
        if row is None:
            return
        vi = self._current()

        def done(text):
            if text is None:
                return
            idx = self.model.index_of(row.id)
            self.model.rename(idx if idx >= 0 else vi, text)
            self._render()

        self._keyboard(MODES[self.mode]["rename_title"], row.base_name(), done)

    def keyRestoreName(self):
        if self.model.restore_name(self._current()):
            self._render()

    def keyStartMove(self):
        if not self.allow_move:
            return
        if not self.model.can_move():
            self._message(_MOVE_NEEDS_ALL)
            return
        self._moving = True
        self._updateTitle()
        self._render()

    def keyProviderOrder(self):
        def answer(yes):
            if yes:
                row = self.currentRow()
                self.model.provider_order()
                vi = self.model.index_of(row.id) if row is not None else 0
                self._render(max(0, vi))
        self._ask("Przywrócić kolejność dostawcy?" if self.mode != "thematic" else "Przywrócić kolejność domyślną?",
                  answer, default=False)

    def _search(self):
        def done(text):
            if text is None:
                return
            self.model.set_query(text)
            self._updateTitle()
            self._render(0)
        self._keyboard("Szukaj (pusty tekst = wszystko)", self.model.query, done)

    def _act_green(self):
        if self._moving or self._busy():
            return
        self.keySave()

    def keySave(self):
        cfg = MODES[self.mode]
        if self.model.selected_count() == 0:
            if self.mode == "epg_sources" and self._epg_enabled:
                def answer(yes):
                    if yes:
                        self._extra["epg_off"] = True
                        self._doSave()
                self._ask("Bez źródła nie będzie programu TV. Wyłączyć program TV?", answer, default=False)
                return
            if cfg["empty"]:
                self._ask(cfg["empty"], lambda yes: yes and self._doSave(), default=False)
                return
        self._doSave()

    def _doSave(self):
        res = self.model.result()
        res.extra.update(self._extra)
        if self._on_save is not None:
            try:
                err = self._on_save(res)
            except Exception as exc:
                _log.exception("Zapis listy")
                err = "Nie udało się zapisać zmian:\n%s" % _err_text(exc)
            if err:
                self._message(err, "error")
                return
        self.model.dirty = False
        if self._ask_update:
            def answer(yes):
                res.update_now = bool(yes)
                self.close(res)
            self._ask(_SAVED_UPDATE, answer, default=False)
            return
        self.close(res)


# ---------------------------------------------------------------------------
# PLMakerChannelPicker (S12a)
# ---------------------------------------------------------------------------
class PLMakerChannelPicker(_ListScreen):
    """Wybor kanalow do wlasnego bukietu ulubionych. Zamkniecie: lista kluczy albo None (anuluj)."""

    def __init__(self, session, channels=None, keys=None, title=None, info_fn=None):
        skin_name = "PLMakerChannelPicker"
        self.skin = skin_fhd.skin(skin_name)
        self.skinName = skin_name
        Screen.__init__(self, session)
        self._initList(skin_name)
        self.model = PickerModel([c if hasattr(c, "key") else PickerChannel(*c) for c in (channels or [])],
                                 keys or [])
        self._title = title or "Wybór kanałów"
        self._info_fn = info_fn
        self._moving = False
        self._updateTitle()
        self._render(0)

    def _updateTitle(self):
        if self._moving:
            self.setTitle(_MOVE_TITLE)
        elif self.model.query:
            self.setTitle("Szukaj: %s" % self.model.query)
        else:
            self.setTitle(self._title + (" – zaznaczone" if self.model.only_selected else ""))

    def _count(self) -> int:
        return len(self.model.visible())

    def _entries(self) -> list:
        width = skin_fhd.list_width(self._skin_name)
        h = skin_fhd.item_height(self._skin_name)
        out = []
        moving_key = None
        if self._moving:
            c = self.model.item(self._index)
            moving_key = c.key if c is not None else None
        visible = self.model.visible()
        tag_w = tag_column_width([("brak u dostawcy" if c.missing else (c.category or "")) for c in visible], 700)
        self._tag_w = tag_w
        self._clipped = set()
        for i, c in enumerate(visible):
            out.append(self._rowEntry(i, c, width, h, tag_w, c.key == moving_key))
        self._rows = out
        return out

    def _rowEntry(self, i, c, width, h, tag_w, moving=False):
        name = ("%d. %s" % (i + 1, c.name)) if self.model.only_selected and not self.model.query else c.name
        tags = ["brak u dostawcy"] if c.missing else ([c.category] if c.category else [])
        cut = []
        entry = build_row_entry((c.key,), self.model.is_on(c.key), name, tags, None, width, h, self._s,
                                gray=c.missing, moving=moving, tag_width=tag_w, clipped=cut)
        if cut:
            self._clipped.add(c.key)
        else:
            self._clipped.discard(c.key)
        return entry

    def _updateRow(self, vi) -> bool:
        """OK w widoku wszystkich: przebudowa jednego wiersza zamiast 14 tys. (S12a, slaby ARM)."""
        rows = getattr(self, "_rows", None)
        c = self.model.item(vi)
        if self._moving or self.model.only_selected or c is None or rows is None or not 0 <= vi < len(rows):
            return False
        entry = self._rowEntry(vi, c, skin_fhd.list_width(self._skin_name),
                               skin_fhd.item_height(self._skin_name), self._tag_w)
        rows[vi] = entry
        lst = self["list"]
        try:
            fn = getattr(lst, "updateEntry", None)         # OpenATV 7.5+
            if fn is not None:
                fn(vi, entry)
            else:                                          # 7.3: ta sama lista jest w C++, odswiez jeden wiersz
                lst.list[vi] = entry
                lst.l.invalidateEntry(vi)
        except Exception as exc:
            _log.debug("Odswiezenie wiersza: %s", exc)
            try:
                lst.setList(rows)
                lst.moveToIndex(vi)
            except Exception:
                pass
        self._index = vi
        self._updateTexts()
        return True

    def _updateTexts(self):
        if getattr(self, "model", None) is None:
            return
        if not self.model.channels and not self.model.only_selected:
            desc = _NO_INDEX_CHANNELS
        elif self.model.only_selected:
            desc = "Zaznaczone: %d. Żółty – szukaj, niebieski – pokaż wszystkie. MENU – przesuń." % len(self.model.keys)
        else:
            desc = "Zaznaczone: %d. Żółty – szukaj, niebieski – pokaż tylko zaznaczone." % len(self.model.keys)
        cur = self.model.item(self._current()) if self.model.channels else None
        if cur is not None and cur.key in getattr(self, "_clipped", ()):
            desc = " · ".join(p for p in (cur.name, cur.category) if p) + "\n" + desc   # §15.3 pelna nazwa
        self["description"].setText(desc)
        if self._moving:
            labels = ("", "", "", "")
        else:
            labels = ("Anuluj", "Zapisz", "Szukaj", "Wszystkie" if self.model.only_selected else "Tylko zaznaczone")
        for key, text in zip(("key_red", "key_green", "key_yellow", "key_blue"), labels):
            self[key].setText(text)

    def currentItem(self) -> Optional[PickerChannel]:
        return self.model.item(self._current())

    # --- klawisze
    def _act_ok(self):
        if self._moving:
            self._moving = False
            self._updateTitle()
            self._render()
            return
        vi = self._current()
        if self.model.toggle(vi) and not self._updateRow(vi):
            self._render(vi)

    def _act_up(self):
        if self._moving:
            self._render(self.model.move(self._current(), -1))
        else:
            _ListScreen._act_up(self)

    def _act_down(self):
        if self._moving:
            self._render(self.model.move(self._current(), 1))
        else:
            _ListScreen._act_down(self)

    def _act_left(self):
        if self._moving:
            self._render(self.model.move(self._current(), -self._page()))
        else:
            _ListScreen._act_left(self)

    def _act_right(self):
        if self._moving:
            self._render(self.model.move(self._current(), self._page()))
        else:
            _ListScreen._act_right(self)

    def _act_pageUp(self):
        self._act_left()

    def _act_pageDown(self):
        self._act_right()

    def _act_yellow(self):
        if not self._moving:
            self.keySearch()

    def _act_text(self):
        self._act_yellow()

    def _act_blue(self):
        if not self._moving:
            self.keyToggleView()

    def _act_red(self):
        if not self._moving:
            self._act_cancel()

    def _act_cancel(self):
        if self._moving:
            self._moving = False
            self._updateTitle()
            self._render()
            return
        if self.model.dirty:
            self._ask(_DISCARD, lambda yes: yes and self.close(None), default=False)
            return
        self.close(None)

    def _act_green(self):
        if not self._moving:
            self.close(self.model.result())

    def _act_info(self):
        if self._moving:
            return
        c = self.currentItem()
        if c is None:
            self._showInfo(_NO_INDEX_CHANNELS if not self.model.channels else
                           "Wybierz kanały do własnego bukietu ulubionych. Kolejność ustawisz w widoku zaznaczonych.")
            return
        text = ""
        if self._info_fn is not None:
            try:
                text = self._info_fn(c) or ""
            except Exception as exc:
                _log.warning("INFO: %s", _err_text(exc))
        if not text:
            lines = ["Kanał: %s" % c.name, "Klucz kanału: %s" % c.key]
            if c.category:
                lines.append("Bukiet: %s" % c.category)
            if c.missing:
                lines.append("Dostawca nie podaje teraz tego kanału – wpis zostaje i wróci, gdy kanał się pojawi.")
            if c.key in self.model.keys:
                lines.append("Pozycja w bukiecie ulubionych: %d" % (self.model.keys.index(c.key) + 1))
            text = "\n".join(lines)
        self._showInfo(text)

    def _act_menu(self):
        if self._moving:
            return
        items = []
        if self.model.only_selected:
            items.append(("Przesuń", "move"))
        items.append(("Wyczyść wszystko", "clear"))
        items.append(("Odwróć zaznaczenie widocznych", "invert"))
        handlers = {"move": self.keyStartMove, "clear": self.keyClearAll, "invert": self.keyInvertVisible}
        self._choice("Opcje", items, lambda key: key is not None and handlers[key]())

    # --- operacje
    def keySearch(self):
        def done(text):
            if text is None:
                return
            self.model.set_query(text)
            self._updateTitle()
            self._render(0)
        self._keyboard("Szukaj kanału (pusty tekst = wszystkie)", self.model.query, done)

    def keyToggleView(self):
        self.model.set_only_selected(not self.model.only_selected)
        self._updateTitle()
        self._render(0)

    def keyStartMove(self):
        if not self.model.can_move():
            self._message("Przesuwać można w widoku zaznaczonych, bez wyszukiwania.")
            return
        if not self.model.keys:
            return
        self._moving = True
        self._updateTitle()
        self._render()

    def keyClearAll(self):
        def answer(yes):
            if yes:
                self.model.clear_all()
                self._render(0)
        self._ask("Odznaczyć wszystkie kanały w bukiecie ulubionych?", answer, default=False)

    def keyInvertVisible(self):
        self.model.invert_visible()
        self._render()


# ---------------------------------------------------------------------------
# PLMakerEpgPicker (sekcja 11.1)
# ---------------------------------------------------------------------------
def _default_candidates(name: str, limit: int = 200) -> list:
    from . import epg
    fn = getattr(epg, "list_candidates", None)
    if fn is None:
        return []
    return list(fn(name, limit=limit) or [])


class PLMakerEpgPicker(_ListScreen):
    """Przypisanie programu TV do kanalu. Zamkniecie: EpgChoice albo None (anuluj)."""

    def __init__(self, session, channel_name="", current=None, candidates_fn=None, title=None):
        skin_name = "PLMakerEpgPicker"
        self.skin = skin_fhd.skin(skin_name)
        self.skinName = skin_name
        Screen.__init__(self, session)
        self._initList(skin_name)
        self.channel_name = channel_name or ""
        self.model = EpgPickerModel([], current)
        self._candidates_fn = candidates_fn or _default_candidates
        self._title = title or ("Program TV: %s" % self.channel_name)
        self._loading = False
        self._no_index = False
        self.setTitle(self._title)
        self._render(0)
        self._load(self.channel_name)

    def _load(self, name):
        self._loading = True
        self._updateTexts()
        fn = self._candidates_fn

        def work():
            return fn(name, 200)

        def done(cands):
            if self._closed:
                return
            self._loading = False
            self.model.set_candidates(cands or [])
            first = not self.model.query and not self.model.candidates
            self._render(0)                  # kursor zawsze na gorze; biezacy wybor ma znak ✓
            if first:
                self._no_index = True
                self._updateTexts()
                self._message(_NO_EPG_INDEX)

        def failed(exc):
            if self._closed:
                return
            _log.warning("Lista programow TV: %s", _err_text(exc))
            self._loading = False
            self._no_index = True
            self._render(0)
            self._message(_NO_EPG_INDEX)

        compat.run_in_thread(work, on_done=done, on_error=failed)

    def _count(self) -> int:
        return len(self.model.items())

    def _entries(self) -> list:
        width = skin_fhd.list_width(self._skin_name)
        h = skin_fhd.item_height(self._skin_name)
        out = []
        for c in self.model.items():
            name = ("✓ " if self.model.is_current(c) else "") + c.display
            tags = []
            if c.action == EPG_SET:
                tags.append(c.epg_id)
                tags.append(SOURCE_LABELS.get(c.source, c.source))
                if isinstance(c.score, (int, float)):
                    sc = c.score * 100 if c.score <= 1 else c.score
                    tags.append("%d%%" % int(round(sc)))
            out.append(build_row_entry((c.action, c.epg_id), None, name, tags, None, width, h, self._s,
                                       tag_width=900))
        return out

    def _updateTexts(self):
        if getattr(self, "model", None) is None:
            return
        if self._loading:
            desc = "Wczytywanie listy programów TV…"
        elif self._no_index and not self.model.candidates:
            desc = _NO_EPG_INDEX
        else:
            desc = ("OK – wybierz program dla „%s”. Ręczny wybór ma pierwszeństwo przed dopasowaniem automatycznym. "
                    "Żółty – szukaj." % self.channel_name)
        self["description"].setText(desc)
        labels = ("Anuluj", "Wybierz", "Szukaj", "Pokaż podobne" if self.model.query else "")
        for key, text in zip(("key_red", "key_green", "key_yellow", "key_blue"), labels):
            self[key].setText(text)

    def _act_ok(self):
        if self._loading:
            return
        c = self.model.item(self._current())
        if c is not None:
            self.close(c)

    def _act_green(self):
        self._act_ok()

    def _act_red(self):
        self.close(None)

    def _act_cancel(self):
        self.close(None)

    def _act_yellow(self):
        if self._loading:
            return

        def done(text):
            if text is None:
                return
            self.model.query = (text or "").strip()
            self.setTitle(self._title + ((" – Szukaj: %s" % self.model.query) if self.model.query else ""))
            self._load(self.model.query or self.channel_name)
        self._keyboard("Szukaj programu TV (pusty tekst = podobne do nazwy kanału)", self.model.query, done)

    def _act_text(self):
        self._act_yellow()

    def _act_blue(self):
        if self.model.query and not self._loading:
            self.model.query = ""
            self.setTitle(self._title)
            self._load(self.channel_name)

    def _act_info(self):
        c = self.model.item(self._current())
        if c is None or c.action != EPG_SET:
            self._showInfo("„Automatycznie”: %s sam dopasuje program po nazwie kanału.\n"
                           "„Bez programu TV”: kanał świadomie zostaje bez programu.\n"
                           "Pozostałe pozycje: kanały ze źródeł programu TV, najbardziej podobne na górze." % PRODUCT)
            return
        lines = ["Nazwa w źródle: %s" % c.display, "ID programu: %s" % c.epg_id,
                 "Źródło: %s" % SOURCE_LABELS.get(c.source, c.source or "—")]
        if isinstance(c.score, (int, float)):
            sc = c.score * 100 if c.score <= 1 else c.score
            lines.append("Podobieństwo do nazwy kanału: %d%%" % int(round(sc)))
        self._showInfo("\n".join(lines))


# ---------------------------------------------------------------------------
# Dane: Selection, indeks kanalow, overrides
# ---------------------------------------------------------------------------
INDEX_PATH = "/etc/enigma2/plmaker/channels_index.json"


def load_index() -> Optional[dict]:
    """channels_index.json (settings.load_channels_index z WP1, a gdy brak - odczyt pliku)."""
    try:
        from . import settings
        fn = getattr(settings, "load_channels_index", None)
        if fn is not None:
            data = fn()
            return data if isinstance(data, dict) else None
    except Exception as exc:
        _log.warning("Indeks kanalow: %s", _err_text(exc))
        return None
    p = compat.path(INDEX_PATH)
    if not os.path.exists(p):
        return None
    try:
        data = json.loads(compat.read_text(p, "") or "{}")
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def load_overrides() -> dict:
    try:
        from . import settings
        data = settings.load_overrides()
        return dict(data) if isinstance(data, dict) else {}
    except Exception as exc:
        _log.warning("overrides.json: %s", _err_text(exc))
        return {}


def save_overrides(data: dict) -> None:
    from . import settings
    fn = getattr(settings, "save_overrides", None)
    if callable(fn):
        fn(data)
        return
    rel = getattr(settings, "OVERRIDES_PATH", "/etc/enigma2/plmaker/overrides.json")
    p = compat.path(rel)
    compat.ensure_dir(os.path.dirname(p), 0o700)
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    compat.atomic_write_text(p, text, 0o600)


def _index_channels(index: Optional[dict]) -> List[dict]:
    if not isinstance(index, dict):
        return []
    chans = index.get("channels")
    return [c for c in chans if isinstance(c, dict)] if isinstance(chans, list) else []


def _index_categories(index: Optional[dict]) -> Dict[str, dict]:
    if not isinstance(index, dict) or not isinstance(index.get("categories"), dict):
        return {}
    return dict((str(k), v) for k, v in index["categories"].items() if isinstance(v, dict))


def _opt(options, name, default):
    return getattr(options, name, default) if options is not None else default


def _cleaner():
    from . import cleaner
    return cleaner


def clean_title(name: str, options=None) -> str:
    """Nazwa kategorii dostawcy po porzadkowaniu (5.1), bez przedrostka."""
    name = name or ""
    if not _opt(options, "bouquet_name_clean", True):
        return name
    try:
        fn = getattr(_cleaner(), "clean_bouquet_title", None)
        out = fn(name) if fn is not None else _fallback_clean_title(name)
    except Exception:
        out = _fallback_clean_title(name)
    return out.strip() or name


def _fallback_clean_title(name: str) -> str:
    import re
    m = re.match(r"^\s*[\[|(]?\s*([A-Z]{2,3})\s*[\]|):\-▎]+\s*", name or "")
    if m and m.group(1) in ("PL", "POL"):
        return name[m.end():]
    return name


def _is_ppv_cat(name: str) -> bool:
    try:
        c = _cleaner()
        fn = getattr(c, "is_ppv_category", None)
        return bool(fn(name)) if fn is not None else bool(c.is_ppv("", name))
    except Exception:
        return "PPV" in (name or "").upper()


def _is_adult_cat(name: str) -> bool:
    try:
        return bool(_cleaner().is_adult(name, name))
    except Exception:
        return False


def _is_pl_cat(name: str) -> bool:
    try:
        return bool(_cleaner().is_pl_category(name))
    except Exception:
        return False


def _new_item(**kw):
    try:
        from .model import SelItem
        return SelItem(**kw)
    except Exception:
        base = {"id": "", "provider_name": "", "name": None, "on": False, "new": False, "missing_since": None,
                "sig": []}
        base.update(kw)
        return types.SimpleNamespace(**base)


def row_from_item(item, label: Optional[str] = None) -> Row:
    """SelItem (albo obiekt z id/name/on/provider_name) -> Row."""
    prov = str(getattr(item, "provider_name", "") or "")
    return Row(id=str(getattr(item, "id", "")), label=label if label is not None else (prov or str(getattr(item, "id", ""))),
               on=bool(getattr(item, "on", False)), name=getattr(item, "name", None) or None, original=prov,
               data=item)


def save_selection_part(selmod, sel, names, players0=None) -> None:
    """Zapis selection.json: swiezy odczyt - aktualizacja w tle albo inne ekrany mogly zmienic plik - i podmiana
    tylko czesci edytowanej na tym ekranie (names: atrybuty Selection). players0: odtwarzacze przy otwarciu
    ekranu - zapisywane tylko, gdy zmieniono je tutaj."""
    fresh = selmod.load()
    for name in names:
        setattr(fresh, name, getattr(sel, name))
    players = dict(getattr(sel, "players", None) or {})
    if players0 is not None and players != players0:
        fresh.players = players
    selmod.save(fresh)


def apply_to_group(group, result: ChecklistResult) -> None:
    """Zapisuje wynik listy do SelGroup: zaznaczenie, nazwy, kolejnosc, custom_order, znika znacznik NOWA.

    Pozycje grupy, ktorych nie bylo na liscie (np. 18+ przy "ukryte"), zostaja na swoich miejscach
    wzgledem siebie, za pozycjami z listy (tylko przy zmienionej kolejnosci)."""
    items = list(getattr(group, "items", []) or [])
    by_id = dict((str(getattr(it, "id", "")), it) for it in items)
    for r in result.rows:
        it = by_id.get(r.id)
        if it is None:
            continue
        it.on = bool(r.on)
        it.name = r.name or None
    for it in items:
        if hasattr(it, "new"):
            it.new = False
    if result.moved or result.order_reset:
        listed = [by_id[r.id] for r in result.rows if r.id in by_id]
        listed_ids = set(id(x) for x in listed)
        rest = [it for it in items if id(it) not in listed_ids]
        group.items = listed + rest
    if result.moved:
        group.custom_order = True
    elif result.order_reset:
        group.custom_order = False
        if hasattr(group, "reorder_pending"):
            group.reorder_pending = True           # tematy: bouquets.tv tez wraca do kolejnosci domyslnej


# --- S2: kategorie dostawcy -------------------------------------------------
def _regional_keys(sel) -> List[str]:
    reg = getattr(sel, "regional", None)
    if reg is None:
        try:
            from .model import REGIONAL_KEYS
            return list(REGIONAL_KEYS)
        except Exception:
            return []
    return [str(k) for k in reg]


def _total_cities() -> int:
    try:
        from .model import REGIONAL_CITIES
        return len(REGIONAL_CITIES)
    except Exception:
        return 16


def cities_tag(regional: Sequence[str]) -> str:
    """'miasta: 2 z 16' (miasta spoza stalej listy, dopisane z danych dostawcy, powiekszaja mianownik)."""
    n = len(list(regional or []))
    return "miasta: %d z %d" % (n, max(_total_cities(), n))


def bouquet_prefix(options=None) -> str:
    """Przedrostek nazw bukietow do podgladu nazw na listach - ta sama regula co przy budowie
    (cleaner.bouquet_prefix): pusty, gdy „Dodawaj przedrostek do nazw bukietów” jest wylaczony."""
    try:
        fn = getattr(_cleaner(), "bouquet_prefix", None)
        if callable(fn):
            return fn(options, "")
    except Exception:  # noqa: BLE001
        pass
    if not _opt(options, "bouquet_prefix_on", True):
        return ""
    return " ".join(str(_opt(options, "bouquet_prefix", "") or "").split())


ADULT_OFF_TAG = "wyłączone w Więcej opcji"


def category_rows(group, kind: str, options=None, index: Optional[dict] = None, sel=None) -> List[Row]:
    """Wiersze S2 dla kategorii dostawcy (live / vod / series) ze znacznikami z UX_SPEC S2.

    §15.1: lista pokazuje WSZYSTKIE kategorie grupy - takze 18+ przy adult_mode "skip" (szary wiersz
    ze znacznikiem), zeby licznik na liscie zgadzal sie z podsumowaniem „x z y” w ustawieniach."""
    prefix = bouquet_prefix(options)
    adult_mode = _opt(options, "adult_mode", "skip")
    dup_once = _opt(options, "dup_scope", "once") == "once"
    cats = _index_categories(index) if kind == "live" else {}
    chans = _index_channels(index) if kind == "live" else []
    city_cats = set()
    names_by_cat = {}  # type: Dict[str, List[str]]
    for c in chans:
        cid = str(c.get("cat", ""))
        if c.get("city"):
            city_cats.add(cid)
        names_by_cat.setdefault(cid, []).append(str(c.get("name") or c.get("raw") or ""))
    regional = _regional_keys(sel) if sel is not None else []
    rows = []
    for pos, it in enumerate(getattr(group, "items", []) or []):
        cid = str(getattr(it, "id", ""))
        prov = str(getattr(it, "provider_name", "") or "") or cid
        adult = _is_adult_cat(prov)
        adult_off = adult and adult_mode == "skip"
        tags = []
        if getattr(it, "new", False):
            tags.append("NOWA")
        if _is_ppv_cat(prov):
            tags.append("PPV · tylko podczas wydarzeń")
        if adult:
            tags.append("18+")
        if adult_off:
            tags.append(ADULT_OFF_TAG)
        missing = bool(getattr(it, "missing_since", None))
        if missing:
            tags.append("brak u dostawcy")
        info = cats.get(cid) or {}
        count = info.get("count") if isinstance(info.get("count"), int) else None
        kept = info.get("kept")
        if (kind == "live" and dup_once and getattr(it, "on", False) and isinstance(kept, int) and kept == 0
                and count):
            tags.append("wszystkie już są")
        if cid in city_cats:
            tags.append(cities_tag(regional))
        if kind == "live" and sel is not None:
            ptag = player_tag(sel, live_plan_key(cid))
            if ptag:
                tags.append(ptag)
        row = Row(id=cid, label=clean_title(prov, options), on=bool(getattr(it, "on", False)),
                  name=getattr(it, "name", None) or None, original=prov, count=count, tags=tags,
                  gray=missing or adult_off,
                  prefix=prefix, pos=pos, data={"item": it, "names": names_by_cat.get(cid, [])})
        rows.append(row)
    return rows


def category_side_text(row: Row, has_index: bool) -> str:
    lines = ["U dostawcy: %s" % (row.original or row.label)]
    if not has_index or row.count is None:
        lines.append("")
        lines.append(_NO_INDEX_SIDE)
        return "\n".join(lines)
    lines.append("Kanały: %d" % row.count)
    names = list((row.data or {}).get("names") or []) if isinstance(row.data, dict) else []
    if names:
        lines.append("")
        first = names[:12]
        lines.append(", ".join(first) + (", …" if len(names) > 12 else ""))
    return "\n".join(lines)


def category_info_text(row: Row, kind: str, index: Optional[dict], overrides: Optional[dict] = None,
                       sel=None, options=None) -> str:
    """INFO w S2 (sekcja 11.5): nazwa u dostawcy, ID, liczby kanalow przed/po filtrach z powodami."""
    it = (row.data or {}).get("item") if isinstance(row.data, dict) else row.data
    parts = ["U dostawcy: %s" % (row.original or row.label), "ID: %s" % row.id]
    info = _index_categories(index).get(row.id) or {}
    if isinstance(info.get("count"), int):
        parts.append("Kanały: %d" % info["count"])
    if isinstance(info.get("kept"), int):
        parts.append("Po usunięciu powtórzeń: %d" % info["kept"])
    first = getattr(it, "first_seen", None) if it is not None else None
    if _fmt_date(first):
        parts.append("Pierwszy raz: %s" % _fmt_date(first))
    lines = [" · ".join(parts), "Nazwa bukietu: %s" % row.display()]
    missing = getattr(it, "missing_since", None) if it is not None else None
    if missing:
        lines.append("Dostawca nie podaje tej kategorii od %s. Po 30 dniach zniknie z listy." % (_fmt_date(missing) or "—"))
    if kind == "live" and index:
        reasons = _filter_reasons(row.id, index, overrides or {}, sel, options)
        # kanaly, ktorych nie ma w indeksie (separatory, NO EVENT, 18+ ukryte) - reszta roznicy
        if isinstance(info.get("count"), int) and isinstance(info.get("kept"), int):
            rest = info["count"] - info["kept"] - sum(n for _l, n in reasons)
            if rest > 0:
                other = "inne filtry (kraj, 18+, NO EVENT, separatory)"
                found = False
                for i, (label, n) in enumerate(reasons):
                    if label == other:
                        reasons[i] = (label, n + rest)
                        found = True
                if not found:
                    reasons.append((other, rest))
        if reasons:
            lines.append("")
            lines.append("Odfiltrowane przy ostatniej aktualizacji:")
            for label, n in reasons:
                lines.append("  – %s: %d" % (label, n))
    elif kind == "live":
        lines.append("")
        lines.append(_NO_INDEX_SIDE)
    return "\n".join(lines)


def _filter_reasons(cat_id: str, index: dict, overrides: dict, sel, options) -> List[Tuple[str, int]]:
    chans = _index_channels(index)
    kept_keys_elsewhere = set()
    kept_keys_here = set()
    for c in chans:
        if c.get("kept"):
            (kept_keys_here if str(c.get("cat")) == cat_id else kept_keys_elsewhere).add(c.get("key"))
    regional = set(_regional_keys(sel)) if sel is not None else None
    counts = {"dup_other": 0, "dup_here": 0, "hidden": 0, "city": 0, "other": 0}
    for c in chans:
        if str(c.get("cat")) != cat_id or c.get("kept"):
            continue
        key = c.get("key")
        ov = overrides.get("live:%s" % key) if key else None
        if isinstance(ov, dict) and ov.get("hidden"):
            counts["hidden"] += 1
        elif c.get("city") and regional is not None and c.get("city") not in regional:
            counts["city"] += 1
        elif key and key in kept_keys_here:
            counts["dup_here"] += 1
        elif key and key in kept_keys_elsewhere:
            counts["dup_other"] += 1
        else:
            counts["other"] += 1
    labels = [("dup_other", "kanał jest już w innym bukiecie"),
              ("dup_here", "inna wersja tego kanału w tym bukiecie"),
              ("hidden", "ukryte ręcznie (Kanały w tym bukiecie)"),
              ("city", "TVP3 miast spoza wybranych"),
              ("other", "inne filtry (kraj, 18+, NO EVENT, separatory)")]
    return [(label, counts[k]) for k, label in labels if counts[k]]


def only_polish(screen, row=None) -> None:
    """MENU → Zaznacz tylko polskie: polskie bez PPV i 18+, reszta odznaczona."""
    for r in screen.model.rows:
        if r.locked:
            continue
        name = r.original or r.label
        new = _is_pl_cat(name) and not _is_ppv_cat(name) and not _is_adult_cat(name)
        if r.on != new:
            r.on = new
            screen.model.dirty = True
    screen.refresh()


def _keys_by_cat(index: Optional[dict]) -> Optional[Dict[str, set]]:
    chans = _index_channels(index)
    if not chans:
        return None
    out = {}  # type: Dict[str, set]
    for c in chans:
        if c.get("key"):
            out.setdefault(str(c.get("cat")), set()).add(str(c["key"]))
    return out


def _child_saved(screen):
    fn = getattr(screen, "markChildSaved", None)
    if callable(fn):
        fn()


def open_categories(session, kind="live", callback=None, sel=None, persist=True, ask_update=None, help=None,
                    title=None, wizard_abort=None):
    """S2 dla kanalow na zywo, filmow albo seriali. callback(ChecklistResult albo None).

    sel: obiekt Selection (np. z kreatora); persist=False - bez zapisu selection.json (zapisze wolajacy)."""
    from . import selection as selmod
    from . import settings
    kind = kind if kind in ("live", "vod", "series") else "live"
    options = settings.get_options()
    if sel is None:
        sel = selmod.load()
    group = getattr(sel, kind)
    players0 = dict(getattr(sel, "players", None) or {})
    index = load_index() if kind == "live" else None
    overrides = load_overrides()
    state = {"index": index}

    def build():
        return category_rows(group, kind, options, state["index"], sel)

    def loader(cancel=None):
        from . import worker
        return worker.fetch_categories(kind, 3600, cancel)
    loader.accepts_cancel = True        # PLMakerChecklist poda Event ustawiany przy zamknieciu ekranu

    def on_loaded(categories):
        # reconcile sam robi wstepne zaznaczenie przy pierwszym pobraniu (5.4, S9) i flagi migracji
        keys = _keys_by_cat(state["index"]) if kind == "live" else None
        selmod.reconcile(sel, kind, list(categories or []), keys, options, int(time.time()),
                         provider=settings.provider_fingerprint(settings.load_source().link))
        return build()

    def on_save(result):
        apply_to_group(group, result)
        selmod.drop_unchecked_missing(group)
        if persist:
            save_selection_part(selmod, sel, (kind,), players0)
        return None

    def side(row):
        return category_side_text(row, bool(state["index"])) if kind == "live" else \
            "U dostawcy: %s" % (row.original or row.label)

    def info(row):
        return category_info_text(row, kind, state["index"], overrides, sel, options)

    menu = []
    if kind == "live":
        def open_s3(screen, row):
            open_channels(screen.session, row.id, title="Kanały: %s" % row.display(), ask_update=False,
                          callback=lambda res: res is not None and _child_saved(screen))

        def open_s7(screen, row):
            def done(res):
                if res is not None:
                    for r in screen.model.rows:      # odswiez znacznik "miasta: x z 16"
                        r.tags = [cities_tag(_regional_keys(sel)) if t.startswith("miasta:") else t
                                  for t in r.tags]
                    screen.refresh()
            open_cities(screen.session, done, sel=sel, persist=persist)

        menu.append(("Kanały w tym bukiecie…", open_s3, lambda row: bool(state["index"])))
        menu.append((PLAYER_MENU, lambda screen, row: choose_player(screen, sel, live_plan_key(row.id), row)))
        menu.append(("Miasta TVP3…", open_s7, lambda row: any(t.startswith("miasta:") for t in row.tags)))
    menu.append(("Zaznacz tylko polskie", only_polish))
    cb = callback or (lambda *a: None)
    uisafe.open_screen(session, cb, PLMakerChecklist, kind, title or MODES[kind]["title"], build(), help, menu,
                             True, True, info, side, loader=loader, on_loaded=on_loaded, on_save=on_save,
                             ask_update=ask_update, wizard_abort=wizard_abort)


# --- tematy (uklad tematyczny) ----------------------------------------------
def thematic_rows(group, options=None) -> List[Row]:
    try:
        from .model import LIVE_CATEGORIES, THEMATIC_KEYS, THEMATIC_OFF_BY_DEFAULT
    except Exception:  # pragma: no cover
        from .model import LIVE_CATEGORIES
        THEMATIC_KEYS = [k for k, _l in LIVE_CATEGORIES if k != "ulubione"]
        THEMATIC_OFF_BY_DEFAULT = ("ppv", "dorosli")
    labels = dict(LIVE_CATEGORIES)
    if not list(getattr(group, "items", []) or []):
        group.items = [_new_item(id=k, on=k not in THEMATIC_OFF_BY_DEFAULT) for k in THEMATIC_KEYS]
    prefix = bouquet_prefix(options)
    adult_mode = _opt(options, "adult_mode", "skip")
    rows = []
    order = dict((k, i) for i, k in enumerate(THEMATIC_KEYS))
    # §15.1: zawsze wszystkie tematy (13), takze „Dorośli” przy adult_mode "skip" - wczesniej ten wiersz
    # znikal, przez co lista pokazywala „12 z 12”, a podsumowanie w ustawieniach „12 z 13”.
    for it in group.items:
        tid = str(getattr(it, "id", ""))
        adult_off = tid == "dorosli" and adult_mode == "skip"
        tags = ["PPV · tylko podczas wydarzeń"] if tid == "ppv" else (["18+"] if tid == "dorosli" else [])
        if adult_off:
            tags.append(ADULT_OFF_TAG)
        rows.append(Row(id=tid, label=labels.get(tid, tid), on=bool(getattr(it, "on", False)),
                        name=getattr(it, "name", None) or None, original=labels.get(tid, tid), tags=tags,
                        prefix=prefix, pos=order.get(tid, len(order)), data=it, gray=adult_off))
    return rows


def open_thematic(session, callback=None, sel=None, persist=True, ask_update=None):
    from . import selection as selmod
    from . import settings
    options = settings.get_options()
    if sel is None:
        sel = selmod.load()
    group = sel.thematic
    players0 = dict(getattr(sel, "players", None) or {})
    rows = thematic_rows(group, options)

    def on_save(result):
        apply_to_group(group, result)
        if persist:
            save_selection_part(selmod, sel, ("thematic",), players0)
        return None

    def providers(screen, row):
        open_categories(screen.session, "live", lambda res, *a: res is not None and _child_saved(screen),
                        sel=sel, persist=persist, ask_update=False)

    for r in rows:
        ptag = player_tag(sel, r.id)
        if ptag:
            r.tags.append(ptag)
    menu = [("Kategorie dostawcy…", providers),
            (PLAYER_MENU, lambda screen, row: choose_player(screen, sel, row.id, row))]
    uisafe.open_screen(session, callback or (lambda *a: None), PLMakerChecklist, "thematic", MODES["thematic"]["title"],
                             rows, None, menu, True, True, None, None, on_save=on_save, ask_update=ask_update)


# --- S7: miasta TVP3 ---------------------------------------------------------
_CITY_KEY_RE = re.compile(r"^[a-z0-9]{2,40}$")


def provider_cities(index: Optional[dict] = None, names: Optional[Sequence[str]] = None) -> List[Tuple[str, str]]:
    """§15.2: miasta „TVP3 <miasto>” znalezione u dostawcy (cleaner.tvp3_cities), [(klucz, etykieta)].
    Pusta lista, gdy cleaner nie ma tej funkcji albo brak danych."""
    try:
        fn = getattr(_cleaner(), "tvp3_cities", None)
    except Exception:
        fn = None
    if not callable(fn):
        return []
    if names is None:
        names = []
        for c in _index_channels(index):
            nm = str(c.get("raw") or c.get("name") or "")
            if nm:
                names.append(nm)
    if not names:
        return []
    out = []
    try:
        for item in fn(list(names)) or []:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                key, label = str(item[0] or "").strip(), str(item[1] or "").strip()
                if key and _CITY_KEY_RE.match(key):
                    out.append((key, label or key))
    except Exception as exc:
        _log.warning("Miasta TVP3 od dostawcy: %s", _err_text(exc))
        return []
    return out


def all_cities(index: Optional[dict] = None, extra: Optional[Sequence[Tuple[str, str]]] = None) -> List[Tuple[str, str]]:
    """16 stalych miast wojewodzkich + dopisane z danych dostawcy (bez powtorzen, polskie etykiety ze stalej listy)."""
    from .model import REGIONAL_CITIES
    out = list(REGIONAL_CITIES)
    seen = set(k for k, _l in out)
    for key, label in (extra if extra is not None else provider_cities(index)):
        if key not in seen:
            seen.add(key)
            out.append((key, label))
    return out


def city_rows(regional: Optional[Sequence[str]], index: Optional[dict] = None,
              extra: Optional[Sequence[Tuple[str, str]]] = None) -> List[Row]:
    """S7: stale 16 miast + miasta znalezione u dostawcy. Domyslnie wszystkie zaznaczone: miasto spoza
    stalej listy jest zaznaczone, gdy jest w wyborze albo gdy wybrane sa wszystkie stale miasta."""
    from .model import REGIONAL_CITIES
    fixed = [k for k, _l in REGIONAL_CITIES]
    chosen = set(regional) if regional is not None else set(fixed)
    all_fixed = set(fixed) <= chosen
    names = {}  # type: Dict[str, Tuple[bool, str]]
    for c in _index_channels(index):
        city = c.get("city")
        if not city:
            continue
        nm = str(c.get("name") or c.get("raw") or "")
        prev = names.get(city)
        if prev is None or (c.get("kept") and not prev[0]):
            names[city] = (bool(c.get("kept")), nm)
    have_index = bool(_index_channels(index))
    rows = []
    for pos, (key, label) in enumerate(all_cities(index, extra)):
        found = names.get(key)
        missing = have_index and found is None and key in fixed
        on = key in chosen or (key not in fixed and all_fixed)
        rows.append(Row(id=key, label=label, on=on, right=found[1] if found else "",
                        tags=["brak u dostawcy"] if missing else [], gray=missing, pos=pos))
    return rows


def cities_from_result(result: ChecklistResult) -> List[str]:
    """Zaznaczone miasta: najpierw stale (w kolejnosci listy wojewodzkiej), potem dopisane od dostawcy."""
    from .model import REGIONAL_CITIES
    fixed = [k for k, _l in REGIONAL_CITIES]
    on = [r.id for r in result.rows if r.on]
    return [k for k in fixed if k in set(on)] + [k for k in on if k not in fixed and _CITY_KEY_RE.match(k)]


def cities_summary(regional: Optional[Sequence[str]]) -> str:
    """Podsumowanie w S4: wszystkie / zadne / 1-3 nazwy / "7 miast"."""
    from .model import REGIONAL_CITIES
    labels = dict(REGIONAL_CITIES)
    keys = [k for k, _l in REGIONAL_CITIES if regional is None or k in set(regional)]
    if len(keys) == len(REGIONAL_CITIES):
        return "wszystkie"
    extra = [k for k in (regional or []) if k not in labels]
    if not keys and not extra:
        return "żadne"
    total = len(keys) + len(extra)
    if total <= 3:
        return ", ".join([labels[k] for k in keys] + [str(k) for k in extra])
    return "%d %s" % (total, _plural(total, "miasto", "miasta", "miast"))


def open_cities(session, callback=None, sel=None, persist=True, help=None):
    from . import selection as selmod
    if sel is None:
        sel = selmod.load()
    rows = city_rows(getattr(sel, "regional", None), load_index())

    def on_save(result):
        sel.regional = cities_from_result(result)
        if persist:
            save_selection_part(selmod, sel, ("regional",))
        return None

    uisafe.open_screen(session, callback or (lambda *a: None), PLMakerChecklist, "regional",
                             MODES["regional"]["title"], rows, help, None, False, False, None, None,
                             on_save=on_save, ask_update=False)


# --- S8a: zrodla programu TV --------------------------------------------------
EPG_SOURCES = [
    ("iptvepg", "epg_main", "iptv-epg.org – polski program (główne)",
     "Najpełniejszy polski program, aktualizowany codziennie. Zalecane."),
    ("epgshare01", "epg_backup", "epgshare01 – polski program (zapasowe)",
     "Uzupełnia kanały, których brakuje w głównym źródle."),
    ("provider", "epg_provider", "Od dostawcy",
     "Program z panelu dostawcy. Bywa niepełny lub przesunięty w czasie. Uwaga: adres zawiera Twój login i hasło, "
     "a EPGImport może zapisać go w swoim logu."),
]
_PROVIDER_EPG_CONFIRM = ("Adres programu od dostawcy zawiera Twój login i hasło. EPGImport może zapisać go w swoim "
                         "logu – nie udostępniaj tego logu. Włączyć?")


_OVH_CONFIRM = ("epg.ovh nie ma otwartej licencji. Program będzie pobierany przez Twój dekoder bezpośrednio z "
                "epg.ovh, do prywatnego użytku. Włączyć?")


def _all_epg_sources(options=None) -> list:
    """S8a 2.0: wszystkie zrodla (takze epg.ovh i open-epg) w kolejnosci pierwszenstwa uzytkownika
    (epg_order); etykiety i opisy z settings."""
    try:
        from . import settings
        order = settings.epg_source_order(_opt(options, "epg_order", "") or "")
        out = []
        for opt_key, sid in order:
            out.append((sid, opt_key, settings.label(opt_key), settings.description(opt_key)))
        return out
    except Exception:  # noqa: BLE001
        return list(EPG_SOURCES)


def epg_source_rows(options=None, coverage: Optional[dict] = None, xtream: bool = True) -> List[Row]:
    by_source = (coverage or {}).get("by_source") if isinstance(coverage, dict) else None
    rows = []
    for pos, (sid, opt_key, label, hint) in enumerate(_all_epg_sources(options)):
        on = bool(_opt(options, opt_key, sid in ("iptvepg", "epgshare01")))
        locked = sid == "provider" and not xtream
        if locked:
            right = "niedostępne dla listy M3U"
            on = False
        elif isinstance(by_source, dict) and isinstance(by_source.get(sid), int):
            n = by_source[sid]
            right = ("ostatnio pasuje: %s" if pos == 0 else "dodatkowo: %s") % channels_word(n)
            if pos > 0 and n == 0:
                # zapas szuka tylko kanalow bez programu ze zrodel wyzej - 0 to nie awaria
                right = "dodatkowo: 0 (nic ponad źródła wyżej)"
        else:
            right = "jeszcze nie sprawdzano"
        confirm = _PROVIDER_EPG_CONFIRM if sid == "provider" else (_OVH_CONFIRM if sid == "epgovh" else "")
        rows.append(Row(id=sid, label=label, on=on, right=right, hint=hint, locked=locked, gray=locked,
                        confirm_on=confirm, pos=pos, data=opt_key))
    return rows


def _is_xtream() -> bool:
    try:
        from . import provider, settings
        src = settings.load_source()
        if not src.link:
            return True
        info = provider.detect_source(src.link, src.username, src.password)
        return info.kind == "xtream" or bool(getattr(info, "hidden_xtream", False))
    except Exception:
        return True


def open_epg_sources(session, callback=None, persist=True):
    """S8a. Zapis do config.plugins.plmaker.epg_main/epg_backup/epg_provider (+ epg_enabled przy braku zrodel)."""
    from . import settings
    options = settings.get_options()
    state = settings.load_state() or {}
    rows = epg_source_rows(options, state.get("epg_coverage"), _is_xtream())

    def on_save(result):
        if not persist:
            return None
        sect = settings.section()
        if sect is None:
            return "Brak konfiguracji Enigmy2 – nie można zapisać."
        keys = []
        for r in result.rows:
            el = getattr(sect, r.data, None)
            if el is None:
                continue
            el.value = bool(r.on)
            keys.append(r.data)
        if (result.moved or result.order_reset) and getattr(sect, "epg_order", None) is not None:
            sect.epg_order.value = "" if result.order_reset else settings.epg_order_value([r.id for r in result.rows])
            keys.append("epg_order")
        if result.extra.get("epg_off"):
            sect.epg_enabled.value = False
            keys.append("epg_enabled")
        settings.save_config(keys=keys)
        return None

    uisafe.open_screen(session, callback or (lambda *a: None), PLMakerChecklist, "epg_sources",
                             MODES["epg_sources"]["title"], rows, None, None, True, False,
                             lambda row: row.hint, None, on_save=on_save, ask_update=False,
                             epg_enabled=bool(_opt(options, "epg_enabled", True)))


# --- S3: kanaly w bukiecie (+ INFO z sekcji 11.5) ------------------------------
_QUALITY_ORDERS = {
    "hd_first": ["HD", "FHD", "4K", "RAW", "SD", ""],
    "uhd_first": ["4K", "FHD", "HD", "RAW", "SD", ""],
    "raw_first": ["RAW", "HD", "FHD", "4K", "SD", ""],
}
QUALITY_PREF_LABELS = {
    "order": "tylko najlepsza – wg kolejności jakości",
    "auto_test": "tylko najlepsza – wg testu strumieni",
    "hd_first": "tylko najlepsza – stabilna HD",
    "uhd_first": "tylko najlepsza – najwyższa rozdzielczość",
    "raw_first": "tylko najlepsza – oryginalny sygnał (RAW)",
    "keep_all": "wszystkie wersje",
}


def norm_quality(q) -> str:
    q = str(q or "").strip().upper()
    if q in ("UHD", "4K", "2160P"):
        return "4K"
    if q in ("FULLHD", "1080P"):
        return "FHD"
    if q == "720P":
        return "HD"
    return q if q in ("HD", "FHD", "RAW", "SD") else ""


def quality_label(q) -> str:
    return norm_quality(q) or "bez oznaczenia"


def _pref_order(pref) -> List[str]:
    """Kolejnosc jakosci (etykiety z norm_quality) dla ustawienia: klucz 1.1, krotka z cleaner.quality_pref
    albo "order"/"auto_test" (kolejnosc domyslna)."""
    if pref in _QUALITY_ORDERS:
        return _QUALITY_ORDERS[pref]
    if not isinstance(pref, tuple):
        try:
            pref = _cleaner().quality_pref(None)
        except Exception:  # noqa: BLE001
            return _QUALITY_ORDERS["hd_first"]
    return ["4K" if t == "UHD" else t for t in pref]


def _pref_label(pref) -> str:
    if isinstance(pref, tuple):
        pref = "auto_test" if getattr(pref, "auto", False) else "order"
    return QUALITY_PREF_LABELS.get(pref, QUALITY_PREF_LABELS["order"])


def _rank(q, pref) -> int:
    order = _pref_order(pref)
    nq = norm_quality(q)
    return order.index(nq) if nq in order else len(order)


def choose_variant(variants: Sequence[dict], pref: str, manual_sid=None,
                   prefer_cat: Optional[str] = None) -> Tuple[Optional[dict], str]:
    """(wybrana wersja, powod). Kolejnosc: reczny wybor, ranking jakosci wg „Wersje kanalu” (remis: wczesniejsza
    pozycja). Gdy ostatnia aktualizacja wziela inna wersje (pole kept w indeksie), INFO pokazuje te faktyczna."""
    variants = list(variants)
    if not variants:
        return None, "brak wersji u dostawcy"
    if pref == "keep_all":
        return None, "„wszystkie wersje” – na liście jest każda wersja kanału z dopiskiem jakości"
    note = ""
    if manual_sid is not None:
        for v in variants:
            if str(v.get("sid")) == str(manual_sid):
                return v, "wybrana ręcznie (MENU → Wybierz wersję…)"
        note = " (ręcznie wybranej wersji nie ma już u dostawcy)"
    ranked = min(variants, key=lambda v: (_rank(v.get("q"), pref), variants.index(v)))
    kept = [v for v in variants if v.get("kept")]
    if prefer_cat is not None and len(kept) > 1:
        kept = [v for v in kept if str(v.get("cat")) == str(prefer_cat)] or kept
    if kept and kept[0] is not ranked and norm_quality(kept[0].get("q")) != norm_quality(ranked.get("q")):
        chosen = kept[0]
        others = []
        for v in variants:
            lbl = quality_label(v.get("q"))
            if v is not chosen and lbl not in others:
                others.append(lbl)
        reason = "tę wersję (%s) wzięła ostatnia aktualizacja; według obecnego ustawienia „%s” wygra %s" % (
            quality_label(chosen.get("q")), _pref_label(pref), quality_label(ranked.get("q")))
        return chosen, reason + note
    best = kept[0] if kept and norm_quality(kept[0].get("q")) == norm_quality(ranked.get("q")) else ranked
    if len(variants) == 1:
        return best, "jedyna wersja u dostawcy" + note
    best_lbl = quality_label(best.get("q"))
    worse = []
    same = False
    for v in variants:
        if v is best:
            continue
        lbl = quality_label(v.get("q"))
        if lbl == best_lbl:
            same = True
        elif lbl not in worse:
            worse.append(lbl)
    label = _pref_label(pref)
    if worse:
        reason = "%s wygrało z %s wg „%s”" % (best_lbl, ", ".join(worse), label)
        if same:
            reason += "; przy tej samej jakości wygrywa wcześniejszy bukiet"
    else:
        reason = "wszystkie wersje mają tę samą jakość (%s) – wygrywa wcześniejszy bukiet" % best_lbl
    return best, reason + note


def _cat_title(cat_id: str, cats: Dict[str, dict], options=None) -> str:
    name = str((cats.get(cat_id) or {}).get("name") or cat_id)
    return clean_title(name, options)


def channel_rows(cat_id: str, index: Optional[dict], overrides: Optional[dict] = None, options=None) -> List[Row]:
    """S3: jeden wiersz na klucz kanalu kategorii, w kolejnosci dostawcy."""
    overrides = overrides or {}
    cats = _index_categories(index)
    chans = _index_channels(index)
    by_key = {}  # type: Dict[str, List[dict]]
    for c in chans:
        k = str(c.get("key") or "")
        if k:
            by_key.setdefault(k, []).append(c)
    rows = []
    seen = set()
    pos = 0
    for c in chans:
        if str(c.get("cat")) != str(cat_id):
            continue
        key = str(c.get("key") or "")
        if not key or key in seen:
            continue
        seen.add(key)
        variants = by_key.get(key, [])
        here = [v for v in variants if str(v.get("cat")) == str(cat_id)]
        ov = overrides.get("live:%s" % key)
        ov = ov if isinstance(ov, dict) else {}
        kept_here = any(v.get("kept") for v in here)
        kept_other = [v for v in variants if v.get("kept") and str(v.get("cat")) != str(cat_id)]
        if not kept_here and kept_other:
            right = "jest już w: %s" % _cat_title(str(kept_other[0].get("cat")), cats, options)
        else:
            quals = []
            for v in here:
                lbl = quality_label(v.get("q"))
                if lbl not in quals:
                    quals.append(lbl)
            right = ("wersje: %s" % ", ".join(quals)) if len(here) > 1 else ""
        tags = []
        epg_val = ov.get("epg_id") if "epg_id" in ov else None
        if isinstance(epg_val, str) and epg_val.strip():
            tags.append("EPG ręcznie")
        elif epg_val == "":
            tags.append("bez programu TV")
        if ov.get("variant") is not None:
            tags.append("wersja ręcznie")
        label = str(here[0].get("name") or here[0].get("raw") or key)
        if isinstance(ov.get("ref_from"), str) and ov.get("ref_from"):
            tags.append(DONOR_TAG)
        data = {"key": key, "variants": variants, "cat": str(cat_id),
                "variant": ov.get("variant"), "epg": epg_val if isinstance(epg_val, str) else None,
                "ref_from": ov.get("ref_from") if isinstance(ov.get("ref_from"), str) else None,
                "ref_from_name": ov.get("ref_from_name") if isinstance(ov.get("ref_from_name"), str) else None}
        rows.append(Row(id=key, label=label, on=not bool(ov.get("hidden")),
                        name=(ov.get("name") if isinstance(ov.get("name"), str) and ov.get("name").strip() else None),
                        original=str(here[0].get("raw") or ""), right=right, tags=tags, pos=pos, data=data))
        pos += 1
    return rows


def refresh_channel_tags(row: Row) -> None:
    d = row.data if isinstance(row.data, dict) else {}
    tags = [t for t in row.tags if t not in ("EPG ręcznie", "bez programu TV", "wersja ręcznie", DONOR_TAG)]
    epg = d.get("epg")
    if isinstance(epg, str) and epg:
        tags.append("EPG ręcznie")
    elif epg == "":
        tags.append("bez programu TV")
    if d.get("variant") is not None:
        tags.append("wersja ręcznie")
    if d.get("ref_from"):
        tags.append(DONOR_TAG)
    row.tags = tags


def apply_channel_rows(overrides: dict, rows: Sequence[Row]) -> bool:
    """Zapisuje wynik S3 do slownika overrides (klucze live:<klucz kanalu>). True = cos sie zmienilo."""
    changed = False
    for r in rows:
        d = r.data if isinstance(r.data, dict) else {}
        k = "live:%s" % (d.get("key") or r.id)
        old = overrides.get(k)
        ov = dict(old) if isinstance(old, dict) else {}
        if r.on:
            ov.pop("hidden", None)
        else:
            ov["hidden"] = True
        if r.name:
            ov["name"] = r.name
        else:
            ov.pop("name", None)
        if d.get("variant") is not None:
            try:
                ov["variant"] = int(d["variant"])
            except (TypeError, ValueError):
                ov.pop("variant", None)
        else:
            ov.pop("variant", None)
        epg = d.get("epg")
        if epg is None:
            ov.pop("epg_id", None)
        else:
            ov["epg_id"] = str(epg)
        if "ref_from" in d:
            if d.get("ref_from"):
                ov["ref_from"] = str(d["ref_from"])
                ov["ref_from_name"] = str(d.get("ref_from_name") or "")
            else:
                ov.pop("ref_from", None)
                ov.pop("ref_from_name", None)
        if ov:
            if ov != old:
                overrides[k] = ov
                changed = True
        elif k in overrides:
            del overrides[k]
            changed = True
    return changed


def _service_info(sid, options) -> Tuple[str, str]:
    """(referencja uslugi, nazwa piconu SRP) dla stream_id albo ("", "")."""
    if sid is None:
        return "", ""
    try:
        from . import bouquet, provider, settings
        from .model import KIND_LIVE, Channel
        src = settings.load_source()
        host = provider.detect_source(src.link, src.username, src.password).host if src.link else ""
        ch = Channel(name="", stream_id=int(sid), source_kind=KIND_LIVE)
        ref = bouquet.make_ref(ch, int(_opt(options, "service_type_live", 5002)), host, False)
        return ref.base(), ref.picon_srp() + ".png"
    except Exception as exc:
        _log.debug("Referencja uslugi: %s", exc)
        return "", ""


def epg_status_text(key: str, name: str, epg_override, coverage: Optional[dict]) -> str:
    if isinstance(epg_override, str) and epg_override:
        return "ręcznie: %s" % epg_override
    if epg_override == "":
        return "brak – wybrane ręcznie „Bez programu TV”"
    if not isinstance(coverage, dict):
        return "automatycznie (jeszcze nie sprawdzano)"
    missing = coverage.get("missing") or []
    if name in missing:
        return "brak – nie znaleziono programu (MENU → Przypisz program TV…)"
    if name in (coverage.get("expected_names") or []):
        return "brak – kanał bez programu z założenia (24/7, VOD, wydarzenia)"
    return "automatycznie"


def channel_info_text(row: Row, index: Optional[dict], options=None, coverage: Optional[dict] = None,
                      service_info: Optional[Callable[[Any], Tuple[str, str]]] = None) -> str:
    """INFO kanalu w S3 (sekcja 11.5): wersje u dostawcy, wybrana wersja i powod, ID uslugi, EPG, picon."""
    d = row.data if isinstance(row.data, dict) else {}
    variants = list(d.get("variants") or [])
    cats = _index_categories(index)
    try:
        pref = _cleaner().quality_pref(options)
    except Exception:  # noqa: BLE001
        pref = _opt(options, "quality_pref", "order")
    chosen, reason = choose_variant(variants, pref, d.get("variant"), d.get("cat"))
    lines = ["Kanał: %s" % row.display(), "Klucz kanału: %s" % (d.get("key") or row.id)]
    if not row.on:
        lines.append("Ukryty – nie pojawi się w żadnym bukiecie.")
    lines.append("")
    lines.append("Wersje u dostawcy (%d):" % len(variants))
    for v in variants:
        mark = "  ← wybrana" if chosen is not None and v is chosen else ""
        lines.append("  • %s – %s – %s%s" % (v.get("raw") or v.get("name") or "?", quality_label(v.get("q")),
                                            _cat_title(str(v.get("cat")), cats, options), mark))
    if chosen is not None:
        lines.append("Wybrana wersja: %s (%s)" % (quality_label(chosen.get("q")),
                                                  _cat_title(str(chosen.get("cat")), cats, options)))
    lines.append("Powód: %s." % reason)
    ref, picon = (service_info or (lambda sid: _service_info(sid, options)))(
        chosen.get("sid") if chosen is not None else None)
    custom = bool(_opt(options, "use_custom_sid", False))
    if ref and custom:
        # z custom_sid ID pochodzi od dostawcy (indeks go nie przechowuje) - ref liczony z stream_id to tylko zapas
        lines.append("ID usługi: numer od dostawcy (custom_sid), jeśli go podaje; bez niego: %s (stream %s)"
                     % (ref, chosen.get("sid")))
    elif ref:
        lines.append("ID usługi: %s (stream %s)" % (ref, chosen.get("sid")))
    elif chosen is not None and chosen.get("sid") is not None:
        lines.append("ID usługi: stream %s" % chosen.get("sid"))
    if d.get("ref_from"):
        lines.append("EPG i logo z kanału: %s" % (d.get("ref_from_name") or d.get("ref_from")))
    if d.get("ref_from"):   # §17.8: program dawcy - map_channels i coverage pomijaja taki kanal
        lines.append("Program TV (EPG): z kanału dawcy")
    else:
        lines.append("Program TV (EPG): %s" % epg_status_text(d.get("key") or row.id, row.base_name(),
                                                             d.get("epg"), coverage))
    mode = _opt(options, "picons_mode", "srp") or "srp"
    names = []
    if picon and mode in ("srp", "both"):
        names.append(picon + (" (przy numerze od dostawcy: według jego ID)" if custom else ""))
    if mode in ("snp", "both"):
        try:
            from . import cleaner
            snp = cleaner.legacy_snp(row.base_name() or row.display())
        except Exception:  # noqa: BLE001
            snp = ""
        if snp:
            names.append(snp + ".png")
    if names:
        lines.append("Logo (picon): %s" % ", ".join(names))
    return "\n".join(lines)


def variant_choices(row: Row, index: Optional[dict], options=None) -> List[Tuple[str, Any]]:
    d = row.data if isinstance(row.data, dict) else {}
    cats = _index_categories(index)
    out = [("Automatycznie (wg ustawienia Wersje kanału)", None)]
    for v in d.get("variants") or []:
        if v.get("sid") is None:
            continue
        out.append(("%s – %s" % (quality_label(v.get("q")), _cat_title(str(v.get("cat")), cats, options)),
                    v.get("sid")))
    return out


def open_channels(session, cat_id, title=None, callback=None, ask_update=None):
    """S3: kanaly w bukiecie. Zapis do overrides.json."""
    from . import settings
    index = load_index()
    if not _index_channels(index):
        uisafe.open_screen(session, None, MessageBox, _NO_INDEX_CHANNELS, MessageBox.TYPE_INFO)
        if callback:
            callback(None)
        return
    options = settings.get_options()
    overrides = load_overrides()
    state = settings.load_state() or {}
    coverage = state.get("epg_coverage") if isinstance(state.get("epg_coverage"), dict) else None
    rows = channel_rows(cat_id, index, overrides, options)
    if title is None:
        cats = _index_categories(index)
        title = "Kanały: %s" % _cat_title(str(cat_id), cats, options)

    def choose_version(screen, row):
        choices = variant_choices(row, index, options)
        items = [(label, str(i)) for i, (label, _sid) in enumerate(choices)]

        def done(key):
            if key is None:
                return
            row.data["variant"] = choices[int(key)][1]
            refresh_channel_tags(row)
            screen.markDirty()
        screen._choice("Wersja: %s" % row.display(), items, done)

    def assign(screen, row):
        def done(choice):
            if choice is None:
                return
            if choice.action == EPG_AUTO:
                row.data["epg"] = None
            elif choice.action == EPG_NONE:
                row.data["epg"] = ""
            else:
                row.data["epg"] = choice.epg_id
            refresh_channel_tags(row)
            screen.markDirty()
        uisafe.open_screen(screen.session, done, PLMakerEpgPicker, row.base_name(), row.data.get("epg"))

    def on_save(result):
        current = load_overrides()           # swiezy odczyt - inne ekrany mogly zmienic plik
        if apply_channel_rows(current, result.rows):
            save_overrides(current)
        return None

    def donor(screen, row):
        def done(choice):
            if choice is None:
                return
            if choice.action == EPG_AUTO:
                row.data["ref_from"] = None
                row.data["ref_from_name"] = None
            else:
                row.data["ref_from"] = choice.epg_id
                row.data["ref_from_name"] = choice.display
            refresh_channel_tags(row)
            screen.markDirty()
        uisafe.open_screen(screen.session, done, PLMakerServicePicker, row.base_name(), row.data.get("ref_from"))

    menu = [("Wybierz wersję…", choose_version, lambda row: len((row.data or {}).get("variants") or []) > 1),
            ("Przypisz program TV…", assign),
            (DONOR_MENU, donor)]
    uisafe.open_screen(session, callback or (lambda *a: None), PLMakerChecklist, "channels", title, rows, None, menu,
                             False, True, lambda row: channel_info_text(row, index, options, coverage), None,
                             on_save=on_save, ask_update=ask_update)


def assign_epg(session, key: str, name: str, callback=None):
    """Reczne przypisanie programu TV z dowolnego miejsca (np. S8 → kanaly bez programu). Zapis od razu.
    callback(True) gdy cos zapisano."""
    overrides = load_overrides()
    k = "live:%s" % key
    ov = overrides.get(k) if isinstance(overrides.get(k), dict) else {}
    current = ov.get("epg_id") if isinstance(ov.get("epg_id"), str) else None

    def done(choice):
        if choice is None:
            if callback:
                callback(False)
            return
        fresh = load_overrides()
        entry = dict(fresh.get(k) or {}) if isinstance(fresh.get(k), dict) else {}
        if choice.action == EPG_AUTO:
            entry.pop("epg_id", None)
        elif choice.action == EPG_NONE:
            entry["epg_id"] = ""
        else:
            entry["epg_id"] = choice.epg_id
        if entry:
            fresh[k] = entry
        else:
            fresh.pop(k, None)
        try:
            save_overrides(fresh)
        except Exception as exc:
            _log.error("Zapis overrides.json: %s", _err_text(exc))
            uisafe.open_screen(session, None, MessageBox, "Nie udało się zapisać:\n%s" % _err_text(exc), MessageBox.TYPE_ERROR)
            if callback:
                callback(False)
            return
        if callback:
            callback(True)

    uisafe.open_screen(session, done, PLMakerEpgPicker, name or key, current)


# --- S12a: wybor kanalow do ulubionych ------------------------------------------
def picker_channels(index: Optional[dict], options=None) -> List[PickerChannel]:
    """Kanaly z ostatniej aktualizacji, po jednym na klucz (wersja z bukietow, a gdy brak - pierwsza)."""
    cats = _index_categories(index)
    best = {}  # type: Dict[str, dict]
    order = []
    for c in _index_channels(index):
        k = str(c.get("key") or "")
        if not k:
            continue
        if k not in best:
            best[k] = c
            order.append(k)
        elif c.get("kept") and not best[k].get("kept"):
            best[k] = c
    out = []
    for k in order:
        c = best[k]
        out.append(PickerChannel(key=k, name=str(c.get("name") or c.get("raw") or k),
                                 category=_cat_title(str(c.get("cat")), cats, options)))
    return out


def open_favourites_picker(session, callback=None, sel=None, persist=True):
    """S12a. callback(lista kluczy albo None)."""
    from . import selection as selmod
    from . import settings
    if sel is None:
        sel = selmod.load()
    options = settings.get_options()
    fav = sel.favourites
    channels = picker_channels(load_index(), options)

    def done(keys):
        if keys is not None:
            fav.keys = list(keys)
            if persist:
                try:
                    fresh = selmod.load()          # swiezy odczyt: tylko klucze ulubionych z tego ekranu
                    fresh.favourites.keys = list(keys)
                    selmod.save(fresh)
                except Exception as exc:
                    _log.error("Zapis selection.json: %s", _err_text(exc))
                    uisafe.open_screen(session, None, MessageBox, "Nie udało się zapisać:\n%s" % _err_text(exc), MessageBox.TYPE_ERROR)
        if callback:
            callback(keys)

    uisafe.open_screen(session, done, PLMakerChannelPicker, channels, list(getattr(fav, "keys", []) or []),
                             "Wybór kanałów: %s" % (getattr(fav, "name", "") or "Ulubione"))


# --- S10q: kolejnosc jakosci (UX_SPEC §14.6) -------------------------------------
def quality_rows(value=None) -> List[Row]:
    """Wiersze listy przesuwanej: tokeny jakosci w kolejnosci z ustawienia quality_order."""
    c = _cleaner()
    rows = []
    for pos, tok in enumerate(c.parse_quality_order(value if value is not None else c.DEFAULT_QUALITY_ORDER)):
        rows.append(Row(id=tok, label=c.QUALITY_ORDER_LABELS.get(tok, tok), on=True,
                        hint=c.QUALITY_ORDER_HINTS.get(tok, ""), pos=pos))
    return rows


def quality_order_from_result(result: ChecklistResult) -> str:
    return _cleaner().quality_order_value([r.id for r in result.rows])


class PLMakerQualityOrder(PLMakerChecklist):
    """Lista przesuwana bez kratek: OK zaczyna/konczy przesuwanie, zolty - kolejnosc domyslna."""

    def __init__(self, session, rows=None, title=None, on_save=None, ask_update=None):
        self._no_checkbox = True
        PLMakerChecklist.__init__(self, session, "quality", title or MODES["quality"]["title"], rows or quality_rows(),
                                  None, None, True, False, lambda row: row.hint or MODES["quality"]["info"], None,
                                  on_save=on_save, ask_update=ask_update)

    def _updateTexts(self):
        PLMakerChecklist._updateTexts(self)
        if not self._moving:
            self["key_yellow"].setText("")
            self["key_blue"].setText("Przywróć domyślne")

    def _act_ok(self):
        if self._moving:
            PLMakerChecklist._act_ok(self)
            return
        self.keyStartMove()

    def _act_menu(self):
        if not self._moving:
            self.keyStartMove()

    def _act_yellow(self):
        pass

    def _act_blue(self):
        if self._moving:
            return
        self.model.rows = quality_rows()
        self.model._refilter()
        self.model.dirty = True
        self.model.moved = True
        self._render(0)


def open_quality_order(session, callback=None, persist=True):
    """S10q (Wiecej opcji -> Kolejnosc jakosci). Zapis do config.plugins.plmaker.quality_order.
    callback(ChecklistResult albo None); res.extra["quality_order"] = nowa wartosc."""
    from . import settings
    options = settings.get_options()
    rows = quality_rows(_opt(options, "quality_order", None))

    def on_save(result):
        value = quality_order_from_result(result)
        result.extra["quality_order"] = value
        if not persist:
            return None
        sect = settings.section()
        if sect is None:
            return "Brak konfiguracji Enigmy2 – nie można zapisać."
        sect.quality_order.value = value
        settings.save_config(keys=["quality_order"])
        return None

    uisafe.open_screen(session, callback or (lambda *a: None), PLMakerQualityOrder, rows, None, on_save)


# --- S10f: kanaly zagraniczne (UX_SPEC §15.5) --------------------------------------
FOREIGN_COMMON = ("UK", "US", "DE", "FR", "IT", "ES", "NL")    # do wyboru takze przed pierwsza aktualizacja
_CC_PREFIX = "cc:"
_CAT_PREFIX = "cat:"


def _country_name(code: str) -> str:
    try:
        return _cleaner().country_name(code)
    except Exception:  # noqa: BLE001
        return code


def foreign_channels(index: Optional[dict]) -> List[dict]:
    """Kanaly z indeksu z krajem innym niz PL (pole cc z 1.2)."""
    return [c for c in _index_channels(index) if str(c.get("cc") or "") not in ("", "PL")]


def foreign_rows(fr, index: Optional[dict] = None, options=None) -> List[Row]:
    """Wiersze S10f: kraje (z indeksu, wczesniej wybrane i popularne), potem kategorie dostawcy spoza PL."""
    countries = [str(c).upper() for c in (getattr(fr, "countries", None) or [])]
    cats_sel = set(str(c) for c in (getattr(fr, "categories", None) or []))
    counts = {}  # type: Dict[str, int]
    names = {}  # type: Dict[str, List[str]]
    for c in foreign_channels(index):
        cc = str(c.get("cc")).upper()
        counts[cc] = counts.get(cc, 0) + 1
        names.setdefault(cc, []).append(str(c.get("name") or c.get("raw") or ""))
    have_index = bool(_index_channels(index))
    codes = sorted(counts, key=lambda k: (-counts[k], k))
    for cc in list(countries) + list(FOREIGN_COMMON):
        if cc not in codes:
            codes.append(cc)
    rows = []
    for cc in codes:
        missing = have_index and cc not in counts
        rows.append(Row(id=_CC_PREFIX + cc, label="%s (%s)" % (_country_name(cc), cc), on=cc in countries,
                        count=counts.get(cc, 0) if have_index else None,
                        tags=["brak u dostawcy"] if missing else [], gray=missing, pos=len(rows),
                        data={"names": names.get(cc, [])}))
    adult_mode = _opt(options, "adult_mode", "skip")
    for cid, info in _index_categories(index).items():
        name = str(info.get("name") or cid)
        if _is_pl_cat(name) or (adult_mode == "skip" and _is_adult_cat(name)):
            continue
        rows.append(Row(id=_CAT_PREFIX + cid, label=clean_title(name, options), on=cid in cats_sel,
                        original=name, count=info.get("count") if isinstance(info.get("count"), int) else None,
                        tags=["kategoria"], pos=len(rows), data={"names": []}))
    for cid in cats_sel:
        if not any(r.id == _CAT_PREFIX + cid for r in rows):
            rows.append(Row(id=_CAT_PREFIX + cid, label=cid, on=True, tags=["kategoria", "brak u dostawcy"],
                            gray=True, pos=len(rows), data={"names": []}))
    return rows


def apply_foreign_result(fr, result: ChecklistResult) -> None:
    fr.countries = [r.id[len(_CC_PREFIX):] for r in result.rows if r.on and r.id.startswith(_CC_PREFIX)]
    fr.categories = [r.id[len(_CAT_PREFIX):] for r in result.rows if r.on and r.id.startswith(_CAT_PREFIX)]


def foreign_picker_channels(index: Optional[dict], options=None) -> List[PickerChannel]:
    """Kanaly do wyboru pojedynczo: zagraniczne z indeksu, po jednym na klucz, z krajem w opisie."""
    cats = _index_categories(index)
    out = []
    seen = set()
    for c in foreign_channels(index):
        k = str(c.get("key") or "")
        if not k or k in seen:
            continue
        seen.add(k)
        cc = str(c.get("cc") or "")
        cat = _cat_title(str(c.get("cat")), cats, options)
        out.append(PickerChannel(key=k, name=str(c.get("name") or c.get("raw") or k),
                                 category=("%s · %s" % (cc, cat)) if cat else cc))
    return out


def foreign_side_text(row: Row) -> str:
    if row.id.startswith(_CAT_PREFIX):
        return "Kategoria u dostawcy: %s" % (row.original or row.label)
    names = list((row.data or {}).get("names") or []) if isinstance(row.data, dict) else []
    lines = [row.label]
    if row.count is not None:
        lines.append("Kanały: %d" % row.count)
    if names:
        lines.append("")
        lines.append(", ".join(names[:12]) + (", …" if len(names) > 12 else ""))
    return "\n".join(lines)


def open_foreign(session, callback=None, sel=None, persist=True):
    """S10f (Wiecej opcji -> Wybierz kanaly zagraniczne). Zapis do selection.json (foreign).
    callback(ChecklistResult albo None)."""
    from . import selection as selmod
    from . import settings
    from .model import Foreign
    if sel is None:
        sel = selmod.load()
    if getattr(sel, "foreign", None) is None:
        sel.foreign = Foreign()
    fr = sel.foreign
    options = settings.get_options()
    index = load_index()
    rows = foreign_rows(fr, index, options)

    def on_save(result):
        apply_foreign_result(fr, result)
        if persist:
            save_selection_part(selmod, sel, ("foreign",))
            # wygoda: wybor kanalow = chce bukiet - "Kanaly zagraniczne" wlacza sie sam
            sect = settings.section()
            el = getattr(sect, "foreign_enabled", None) if sect is not None else None
            if el is not None and not el.value and not fr.empty():
                el.value = True
                settings.save_config(keys=["foreign_enabled"])
        return None

    def single(screen, row):
        channels = foreign_picker_channels(index, options)
        if not channels:
            screen._message(_NO_INDEX_CHANNELS if not _index_channels(index) else
                            "U dostawcy nie ma kanałów z innych krajów.")
            return

        def done(keys):
            if keys is not None and list(keys) != list(fr.keys):
                fr.keys = list(keys)
                screen.markDirty()
        uisafe.open_screen(screen.session, done, PLMakerChannelPicker, channels, list(fr.keys or []),
                                        "Kanały zagraniczne – pojedynczo")

    title = MODES["foreign"]["title"]
    if fr.keys:
        title += " (pojedyncze: %d)" % len(fr.keys)
    menu = [("Pojedyncze kanały…", single)]
    uisafe.open_screen(session, callback or (lambda *a: None), PLMakerChecklist, "foreign", title, rows, None, menu,
                             False, False, None, foreign_side_text, on_save=on_save)


# --- §17.4: odtwarzacz dla pojedynczego bukietu -------------------------------------------
PLAYER_MENU = "Odtwarzacz dla tego bukietu…"
PLAYER_NAMES = {5002: "exteplayer3 (5002)", 4097: "gstreamer (4097)", 5001: "gstplayer (5001)", 1: "DVB (1)"}
PLAYER_UNAVAILABLE = ("Tego odtwarzacza nie ma na dekoderze. Zainstaluj wtyczkę ServiceApp (z exteplayer3 "
                      "i gstplayer) z listy wtyczek i wybierz ponownie.")


def live_plan_key(cid: str) -> str:
    """Klucz bukietu kategorii dostawcy (plik userbouquet.plmaker_live_c<id>.tv)."""
    try:
        from . import bouquet
        return bouquet.live_category_key(cid)
    except Exception:  # noqa: BLE001
        return "c" + re.sub(r"[^a-z0-9]+", "_", str(cid).lower()).strip("_")


def available_players() -> List[int]:
    """Odtwarzacze obecne na dekoderze (compat.available_service_types); 4097 jest zawsze."""
    try:
        types_ = [int(t) for t, _l in compat.available_service_types()]
    except Exception:  # noqa: BLE001
        types_ = [4097]
    return sorted(set(types_ + [4097]), key=lambda t: (t != 5002, t))


def player_tag(sel, plan_key: str) -> str:
    t = (getattr(sel, "players", None) or {}).get(plan_key)
    return "odtwarzacz %d" % t if t else ""


def player_choices(current: Optional[int], global_type: int, available: Sequence[int]) -> List[Tuple[str, str]]:
    """Pozycje wyboru: "jak w ustawieniach" + 5002/4097/5001; niedostepne z dopiskiem (wybor pokazuje, co zrobic)."""
    out = [("%sJak w ustawieniach – %s" % ("✓ " if current is None else "", PLAYER_NAMES.get(int(global_type),
                                                                                      str(global_type))), "")]
    for t in (5002, 4097, 5001):
        mark = "✓ " if current == t else ""
        if t in available:
            out.append(("%s%s" % (mark, PLAYER_NAMES[t]), str(t)))
        else:
            out.append(("%s%s – niedostępny na tym dekoderze" % (mark, PLAYER_NAMES[t]), "x%d" % t))
    return out


def set_player(sel, plan_key: str, value) -> bool:
    """Zapisuje wybor w Selection.players (None/"" = jak w ustawieniach). True = zmiana."""
    players = getattr(sel, "players", None)
    if players is None:
        players = {}
        sel.players = players
    old = players.get(plan_key)
    if value in (None, ""):
        players.pop(plan_key, None)
    else:
        players[plan_key] = int(value)
    return players.get(plan_key) != old


def choose_player(screen, sel, plan_key: str, row=None, available: Optional[Sequence[int]] = None) -> None:
    """MENU na bukiecie -> „Odtwarzacz dla tego bukietu…” (ChoiceBox). Zmiana trafia do selection przy Zapisz."""
    from . import settings
    avail = list(available) if available is not None else available_players()
    current = (getattr(sel, "players", None) or {}).get(plan_key)
    glob = int(_opt(settings.get_options(), "service_type_live", 5002))
    title = "Odtwarzacz: %s" % (row.display() if row is not None else plan_key)

    def done(key):
        if key is None:
            return
        if key.startswith("x"):
            screen._message(PLAYER_UNAVAILABLE, "warning")
            return
        if set_player(sel, plan_key, key or None):
            if row is not None:
                row.tags = [t for t in row.tags if not t.startswith("odtwarzacz ")]
                tag = player_tag(sel, plan_key)
                if tag:
                    row.tags.append(tag)
            screen.markDirty()

    screen._choice(title, player_choices(current, glob, avail), done)


# --- §17.7: czarna lista slow ------------------------------------------------------------
BLACKLIST_ADD_ID = "__add__"
BLACKLIST_ADD_LABEL = "+ Dodaj słowo…"


def blacklist_rows(value) -> List[Row]:
    rows = [Row(id=BLACKLIST_ADD_ID, label=BLACKLIST_ADD_LABEL, on=False, locked=True, pos=0,
                hint="OK – wpisz słowo albo kilka po przecinku, np. „BACKUP, 8K”. Polskie znaki bez znaczenia.")]
    for w in _cleaner().blacklist_words(value or ""):
        rows.append(Row(id=w, label=w, on=True, pos=len(rows)))
    return rows


def blacklist_value(rows: Sequence[Row]) -> str:
    return ", ".join(r.id for r in rows if r.on and r.id != BLACKLIST_ADD_ID)


def blacklist_sample(index: Optional[dict]) -> List[Tuple[str, str]]:
    """[(surowa nazwa, nazwa kategorii)] kanalow z ostatniej aktualizacji - do podgladu „ukryje N”."""
    cats = _index_categories(index)
    out = []
    for c in _index_channels(index):
        out.append((str(c.get("raw") or c.get("name") or ""), str((cats.get(str(c.get("cat"))) or {}).get("name") or "")))
    return out


def blacklist_preview(rows: Sequence[Row], sample: Sequence[Tuple[str, str]]) -> str:
    if not sample:
        return "Podgląd liczby kanałów pojawi się po pierwszej aktualizacji."
    n = _cleaner().blacklist_count(sample, blacklist_value(rows))
    return "Ukryje %s z %d u dostawcy." % (channels_word(n), len(sample))


class PLMakerBlacklist(PLMakerChecklist):
    """Czarna lista: wiersz „+ Dodaj słowo…” (OK - klawiatura), kratka = slowo dziala, odznaczone znika przy
    zapisie. Dolny pasek na biezaco: „Ukryje N kanałów”."""

    def __init__(self, session, rows=None, sample=None, on_save=None):
        self._sample = list(sample or [])
        PLMakerChecklist.__init__(self, session, "blacklist", MODES["blacklist"]["title"],
                                  rows if rows is not None else blacklist_rows(""), None, None, False, False,
                                  None, None, on_save=on_save, ask_update=True)

    def _updateTexts(self):
        PLMakerChecklist._updateTexts(self)
        if getattr(self, "model", None) is None or self._moving:
            return
        row = self.model.row(self._current())
        lead = row.hint if (row is not None and row.id == BLACKLIST_ADD_ID) else MODES["blacklist"]["help"]
        self["description"].setText("%s %s" % (blacklist_preview(self.model.rows, self._sample), lead))

    def _act_ok(self):
        row = self.model.row(self._current())
        if row is not None and row.id == BLACKLIST_ADD_ID:
            self.keyAddWord()
            return
        PLMakerChecklist._act_ok(self)

    def keyAddWord(self):
        def done(text):
            if not text:
                return
            have = set(r.id for r in self.model.rows)
            added = 0
            for w in _cleaner().blacklist_words(text):
                if w in have:
                    for r in self.model.rows:
                        if r.id == w:
                            r.on = True
                    continue
                self.model.rows.append(Row(id=w, label=w, on=True, pos=len(self.model.rows)))
                added += 1
            self.model._refilter()
            self.model.dirty = True
            self._render(self.model.visible_count() - 1 if added else None)
            if not added and not any(r.id in have for r in self.model.rows):
                self._message("Słowo musi mieć co najmniej 2 znaki.")
        self._keyboard("Ukryj kanały ze słowem (kilka – po przecinku)", "", done)

    def _menuItems(self, row):
        return [("Dodaj słowo…", "add", self.keyAddWord)] + PLMakerChecklist._menuItems(self, row)

    def keySave(self):
        self._doSave()


def open_blacklist(session, callback=None, persist=True):
    """S10b (Wiecej opcji -> Ukryj kanaly ze slowami). Zapis do config.plugins.plmaker.blacklist.
    callback(ChecklistResult albo None); res.extra["blacklist"] = nowa wartosc."""
    from . import settings
    options = settings.get_options()
    rows = blacklist_rows(_opt(options, "blacklist", ""))
    sample = blacklist_sample(load_index())

    def on_save(result):
        value = blacklist_value(result.rows)
        result.extra["blacklist"] = value
        if not persist:
            return None
        sect = settings.section()
        if sect is None:
            return "Brak konfiguracji Enigmy2 – nie można zapisać."
        sect.blacklist.value = value
        settings.save_config(keys=["blacklist"])
        return None

    uisafe.open_screen(session, callback or (lambda *a: None), PLMakerBlacklist, rows, sample, on_save)


# --- §17.8: EPG i logo z innego kanalu --------------------------------------------------
DONOR_MENU = "EPG i logo z innego kanału…"
DONOR_TAG = "EPG/logo z innego"


def _service_name_fn():
    """Nazwa uslugi z Enigmy (eServiceCenter) - dla kanalow satelitarnych bez #DESCRIPTION; None na PC."""
    try:
        from enigma import eServiceCenter, eServiceReference
    except Exception:  # noqa: BLE001
        return None

    def name(ref):
        info = eServiceCenter.getInstance().info(eServiceReference(ref))
        return info.getName(eServiceReference(ref)) if info is not None else ""
    return name


def donor_candidates(channel_name: str, limit: int = 200, services=None) -> list:
    """Uslugi z bukietow uzytkownika jako kandydaci [(ref, nazwa, bukiet, podobienstwo)]: najpierw podobne do
    nazwy kanalu (bez polskich znakow i wielkosci liter), potem reszta alfabetycznie."""
    import difflib
    if services is None:
        from . import bouquet
        services = bouquet.list_user_services(_service_name_fn())
    q = fold(channel_name).replace(" ", "")
    out = []
    for name, ref, btitle in services:
        n = fold(name).replace(" ", "")
        if q and (q in n or n in q):
            score = 1.0
        elif q:
            score = difflib.SequenceMatcher(None, q, n).ratio()
        else:
            score = 0.0
        out.append((ref, name, btitle, score))
    out.sort(key=lambda c: (-c[3], fold(c[1])))
    return out[:limit]


class ServicePickerModel(EpgPickerModel):
    def items(self) -> List[EpgChoice]:
        head = [EpgChoice(EPG_AUTO, display="Własne (bez zapożyczania)")]
        q = fold(self.query)
        cands = self.candidates
        if q:
            cands = [c for c in cands if q in fold(c.display) or q in fold(c.source)]
        return head + cands


class PLMakerServicePicker(PLMakerEpgPicker):
    """Wybor kanalu-dawcy EPG i logo (§17.8) z bukietow uzytkownika (takze satelitarnych).
    Zamkniecie: EpgChoice (epg_id = referencja dawcy, display = nazwa) albo None."""

    def __init__(self, session, channel_name="", current=None, candidates_fn=None, title=None):
        PLMakerEpgPicker.__init__(self, session, channel_name, current,
                                  candidates_fn or (lambda name, limit: donor_candidates(name, limit)),
                                  title or ("EPG i logo z kanału: %s" % channel_name))
        self.model.__class__ = ServicePickerModel

    def _load(self, name):
        PLMakerEpgPicker._load(self, name)

    def _entries(self) -> list:
        if not isinstance(self.model, ServicePickerModel):
            self.model.__class__ = ServicePickerModel
        width = skin_fhd.list_width(self._skin_name)
        h = skin_fhd.item_height(self._skin_name)
        out = []
        for c in self.model.items():
            name = ("✓ " if self.model.is_current(c) else "") + c.display
            tags = [c.source] if c.action == EPG_SET and c.source else []
            out.append(build_row_entry((c.action, c.epg_id), None, name, tags, None, width, h, self._s, tag_width=500))
        return out

    def _message(self, text, kind="info", callback=None):
        if text == _NO_EPG_INDEX:
            text = "Nie znaleziono kanałów w Twoich bukietach. Dodaj bukiet (np. satelitarny) i spróbuj ponownie."
        PLMakerEpgPicker._message(self, text, kind, callback)

    def _updateTexts(self):
        if getattr(self, "model", None) is None:
            return
        if self._loading:
            desc = "Wczytywanie kanałów z Twoich bukietów…"
        else:
            desc = ("OK – „%s” pokaże program TV i logo wybranego kanału, np. TVP 1 z satelity. "
                    "Żółty – szukaj." % self.channel_name)
        self["description"].setText(desc)
        for key, text in zip(("key_red", "key_green", "key_yellow", "key_blue"),
                             ("Anuluj", "Wybierz", "Szukaj", "")):
            self[key].setText(text)

    def _act_blue(self):
        pass


def set_donor(overrides: dict, key: str, ref: Optional[str], name: str = "") -> bool:
    """overrides["live:<klucz>"]: ref_from / ref_from_name (None = usun). True = zmiana."""
    k = "live:%s" % key
    entry = dict(overrides.get(k) or {}) if isinstance(overrides.get(k), dict) else {}
    old = dict(entry)
    if ref:
        entry["ref_from"] = str(ref)
        entry["ref_from_name"] = str(name or "")
    else:
        entry.pop("ref_from", None)
        entry.pop("ref_from_name", None)
    if entry:
        overrides[k] = entry
    else:
        overrides.pop(k, None)
    return entry != old


def open_donor_picker(session, key: str, name: str, callback=None):
    """„EPG i logo z innego kanału” dla kanalu `key` z dowolnego miejsca (zapis od razu do overrides.json).
    callback(True) gdy cos zapisano."""
    overrides = load_overrides()
    cur = (overrides.get("live:%s" % key) or {}).get("ref_from") if isinstance(overrides.get("live:%s" % key),
                                                                               dict) else None

    def done(choice):
        changed = False
        if choice is not None:
            fresh = load_overrides()
            ref = None if choice.action == EPG_AUTO else choice.epg_id
            if set_donor(fresh, key, ref, choice.display if ref else ""):
                try:
                    save_overrides(fresh)
                    changed = True
                except Exception as exc:  # noqa: BLE001
                    _log.error("Zapis overrides.json: %s", _err_text(exc))
                    uisafe.open_screen(session, None, MessageBox, "Nie udało się zapisać:\n%s" % _err_text(exc), MessageBox.TYPE_ERROR)
        if callback:
            callback(changed)

    uisafe.open_screen(session, done, PLMakerServicePicker, name or key, cur)
