# -*- coding: utf-8 -*-
# PLMaker - skiny FHD ekranow list (UX_SPEC 1.1, S2/S3/S7/S8a/S12a). Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Wersja HD powstaje przez przeskalowanie 2/3 funkcja _scale_skin z ui.py. Skiny sa liczone leniwie
# (przy otwarciu ekranu), wiec import ui -> ui_lists -> skin_fhd nie tworzy cyklu przy ladowaniu modulow.
from __future__ import annotations

import os
import re
from typing import Dict, Tuple

from . import compat

HD_FACTOR = 2.0 / 3.0

# --- naglowek z logo (wlasciciel 30.11): logo zamiast napisu "PLMaker" + maly szary "by Grabowski98" pod nim
_HERE = os.path.dirname(os.path.abspath(__file__))
LOGO_SMALL = "logo_60.png"            # 164x60 - wszystkie ekrany poza menu glownym
LOGO_BIG = "logo_90.png"              # 246x90 - menu glowne
LOGO_SIZES = {LOGO_SMALL: (164, 60), LOGO_BIG: (246, 90)}
BYLINE = "by Grabowski98"
HEADER_TOP = 8
BYLINE_H = 32                          # font 20 + valign center: zapas na wydluzenia (y, g) i skalowanie fontu skina
BYLINE_FONT = 20


def logo_path(name: str = LOGO_SMALL) -> str:
    return os.path.join(_HERE, name)


def header_line_y(logo: str = LOGO_SMALL) -> int:
    """Y kreski pod naglowkiem (logo + podpis)."""
    return HEADER_TOP + LOGO_SIZES[logo][1] + 2 + BYLINE_H + 2


def logo_xml(logo: str = LOGO_SMALL, x: int = 30, path=None) -> str:
    """Logo + 'by Grabowski98' - JEDNA geometria dla wszystkich ekranow (menu, ustawienia, listy, Player).
    ePixmap ma rozmiar dokladnie rowny obrazowi (164x60 / 246x90) i scale="1": w FHD rysowany 1:1, w HD
    (skalowanie 2/3) zmniejszany w tych samych proporcjach - bez kadrowania ("PLMak") i bez powiekszenia."""
    lw, lh = LOGO_SIZES[logo]
    path = logo_path(logo) if path is None else path
    if path and os.path.isfile(path):
        logo_el = ('<ePixmap pixmap="%s" position="%d,%d" size="%d,%d" alphatest="blend" scale="1" '
                   'zPosition="2" />' % (path.replace("&", "&amp;").replace('"', "&quot;"), x, HEADER_TOP, lw, lh))
    else:
        logo_el = ('<eLabel text="PLMaker" position="%d,%d" size="%d,%d" font="Regular;%d" valign="center" '
                   'foregroundColor="#00ffffff" transparent="1" />' % (x, HEADER_TOP, lw + 60, lh, int(lh * 0.6)))
    by_y = HEADER_TOP + lh + 2
    return "\n\t".join([
        logo_el,
        '<eLabel text="%s" position="%d,%d" size="%d,%d" font="Regular;%d" valign="center" noWrap="1" '
        'foregroundColor="#00a0a0a0" transparent="1" zPosition="1" />' % (BYLINE, x, by_y, lw + 80, BYLINE_H,
                                                                          BYLINE_FONT),
    ])


def header_xml(width: int, logo: str = LOGO_SMALL, x: int = 30, title_font: int = 38) -> str:
    """Logo (ePixmap, alphatest blend) albo - gdy pliku brak - napis PLMaker; pod nim 'by Grabowski98';
    po prawej tytul ekranu (Title); pod spodem kreska. Wymiary FHD (HD przez skalowanie 2/3)."""
    lw, lh = LOGO_SIZES[logo]
    tx = x + lw + 40
    return "\n\t".join([
        logo_xml(logo, x),
        '<widget source="Title" render="Label" position="%d,%d" size="%d,%d" font="Regular;%d" valign="center" '
        'transparent="1" />' % (tx, HEADER_TOP, max(100, width - (tx - x)), lh, title_font),
        '<eLabel position="%d,%d" size="%d,2" backgroundColor="#00505050" />' % (x, header_line_y(logo), width),
    ])


# --- tlo i przyciski (wlasciciel 30.11: przeswitujace logo OpenATV, puste kolorowe paski)
BG_COLOR = "#001a1f2e"                  # #AARRGGBB w Enigmie: AA=00 = calkowicie nieprzezroczyste
BTN_COLORS = (("key_red", "#009f1313"), ("key_green", "#001f771f"), ("key_yellow", "#00a08000"),
              ("key_blue", "#0018188b"))


def background_xml(width: int, height: int) -> str:
    """Pelne, nieprzezroczyste tlo pod wszystkimi elementami ekranu (zPosition -1). Nie polegamy tylko na
    backgroundColor okna - skin/OSD moze go rysowac polprzezroczyscie i przez ekran widac logo rozruchowe."""
    return ('<eLabel position="0,0" size="%d,%d" backgroundColor="%s" zPosition="-1" />'
            % (int(width), int(height), BG_COLOR))


_WIDGET_TAG = re.compile(r"<widget\s[^>]*?(/?)>")


def opaque_widgets(xml: str) -> str:
    """Kazdy widget bez wlasnego koloru tla dostaje transparent="1" (tak jak w Playerze).

    Widget nieprzezroczysty bez backgroundColor maluje tlo domyslnym kolorem skina - w wielu skinach OpenATV
    ten kolor ma kanal alfa, a Enigma nadpisuje nim piksele (bez mieszania) i w tym miejscu widac plaszczyzne
    wideo, czyli logo rozruchowe. Przezroczysty widget zostawia pod soba nasze pelne tlo (background_xml)."""

    def fix(m):
        tag = m.group(0)
        if "transparent=" in tag or "backgroundColor=" in tag:
            return tag
        end = len(m.group(1)) + 1
        return tag[:-end].rstrip() + ' transparent="1"' + tag[-end:]

    return _WIDGET_TAG.sub(fix, xml)


def button_xml(name: str, color: str, x: int, y: int, w: int, h: int = 50, font: int = 28) -> str:
    """Kolorowy przycisk: StaticText + ConditionalShowHide - pusty tekst = pasek ukryty (nigdy pusty kolor)."""
    return ('<widget source="%s" render="Label" position="%d,%d" size="%d,%d" font="Regular;%d" '
            'halign="center" valign="center" backgroundColor="%s" foregroundColor="#00ffffff" '
            'transparent="0" zPosition="1">\n\t\t<convert type="ConditionalShowHide" />\n\t</widget>'
            % (name, x, y, w, h, font, color))


def buttons_xml(width: int, y: int, x0: int = 30, gap: int = 20) -> str:
    bw = (width - 2 * x0 - gap * 3) // 4
    return "\n\t".join(button_xml(name, color, x0 + i * (bw + gap), y, bw)
                       for i, (name, color) in enumerate(BTN_COLORS))


# Wspolne wymiary (FHD 1920x1080, UX_SPEC S2 "Skin FHD")
SCREEN_W, SCREEN_H = 1920, 1080
LIST_X, LIST_Y = 30, header_line_y(LOGO_SMALL) + 8    # 110: pod naglowkiem z logo
DESC_Y, DESC_H = 920, 72             # dolny pasek pomocy: 2 linie (pelny tekst ucietego wiersza, §15.3)
LIST_W, LIST_H = 1100, DESC_Y - 6 - 4 - LIST_Y        # 800: lista z prawym panelem
WIDE_W = 1860                         # lista bez prawego panelu
SIDE_X, SIDE_W = 1150, 740
BTN_Y = 998

# 2.0 (zrzuty z dekodera, ogladanie z kanapy): wieksze wiersze i czcionki list - 16 wierszy na stronie
# zamiast 17, za to nazwy 30 px (jak w Ustawieniach) i znaczniki 26 px zamiast 24 px.
ITEM_HEIGHT = 50
ITEM_HEIGHT_CITIES = 50               # S7: 16 wierszy x 50 = 800 px, bez przewijania
FONT_MAIN = 30
FONT_SMALL = 26
SCROLLBAR_W = 10                      # scrollbarWidth listy
SCROLLBAR_RESERVE = 25                # tyle zostawiamy z prawej w wierszu, zeby pasek nie zaslanial tekstu

ELLIPSIS = "…"
_NARROW = set("iljtfrI.,:;'!|()[]{} -/")
_WIDE = set("MWmwŁ@%&ÓŚŻŹĆŃĘĄ")


def char_width(ch: str, font_px: int) -> float:
    """Szacowana szerokosc znaku fontu Regular (bez dostepu do metryk dekodera)."""
    if ch in _NARROW:
        return font_px * 0.30
    if ch in _WIDE:
        return font_px * 0.80
    if ch.isupper() or ch.isdigit():
        return font_px * 0.66
    return font_px * 0.53


def text_width(text: str, font_px: int) -> int:
    return int(round(sum(char_width(c, font_px) for c in str(text or ""))))


def ellipsize(text: str, width_px: int, font_px: int) -> Tuple[str, bool]:
    """(tekst, ucięty): skraca z „…”, gdy szacowana szerokosc przekracza kolumne."""
    text = str(text or "")
    if width_px <= 0:
        return (ELLIPSIS, bool(text)) if text else ("", False)
    if text_width(text, font_px) <= width_px:
        return text, False
    room = width_px - char_width(ELLIPSIS, font_px)
    used = 0.0
    out = []
    for c in text:
        w = char_width(c, font_px)
        if used + w > room:
            break
        out.append(c)
        used += w
    return "".join(out).rstrip(" ,·–-/") + ELLIPSIS, True

_BTN_COLORS = BTN_COLORS


def _buttons(y: int) -> str:
    return buttons_xml(SCREEN_W, y)


def _screen(name: str, body: str) -> str:
    return ('<screen name="%s" position="0,0" size="%d,%d" flags="wfNoBorder" backgroundColor="%s">\n'
            '\t%s\n'
            '\t%s\n'
            '\t%s\n'
            '\t<eLabel position="30,%d" size="1860,2" backgroundColor="#00505050" />\n'
            '\t<widget name="description" position="30,%d" size="1860,%d" font="Regular;26" valign="center" '
            'transparent="1" />\n'
            '\t%s\n</screen>' % (name, SCREEN_W, SCREEN_H, BG_COLOR, background_xml(SCREEN_W, SCREEN_H),
                                 header_xml(SCREEN_W - 60), opaque_widgets(body.strip()), DESC_Y - 6,
                                 DESC_Y, DESC_H, _buttons(BTN_Y)))


def _list(width: int, item_height: int, height: int = LIST_H) -> str:
    return ('<widget name="list" position="%d,%d" size="%d,%d" itemHeight="%d" scrollbarMode="showOnDemand" '
            'scrollbarWidth="%d" enableWrapAround="1" transparent="1" />'
            % (LIST_X, LIST_Y, width, height, item_height, SCROLLBAR_W))


def _side() -> str:
    return ('<eLabel position="%d,%d" size="2,%d" backgroundColor="#00505050" />\n'
            '\t<widget name="side" position="%d,%d" size="%d,%d" font="Regular;26" valign="top" transparent="1" />'
            % (SIDE_X - 10, LIST_Y, LIST_H, SIDE_X, LIST_Y, SIDE_W, LIST_H))


# Warianty: nazwa -> (xml FHD, szerokosc listy, wysokosc wiersza)
_VARIANTS = {
    "PLMakerChecklist": (_screen("PLMakerChecklist", _list(LIST_W, ITEM_HEIGHT) + "\n\t" + _side()),
                         LIST_W, ITEM_HEIGHT),
    "PLMakerChecklistWide": (_screen("PLMakerChecklistWide", _list(WIDE_W, ITEM_HEIGHT)), WIDE_W, ITEM_HEIGHT),
    "PLMakerChecklistCities": (_screen("PLMakerChecklistCities", _list(WIDE_W, ITEM_HEIGHT_CITIES, 800)),
                               WIDE_W, ITEM_HEIGHT_CITIES),
    "PLMakerChannelPicker": (_screen("PLMakerChannelPicker", _list(WIDE_W, ITEM_HEIGHT)), WIDE_W, ITEM_HEIGHT),
    "PLMakerEpgPicker": (_screen("PLMakerEpgPicker", _list(WIDE_W, ITEM_HEIGHT)), WIDE_W, ITEM_HEIGHT),
}

SKIN_NAMES = tuple(_VARIANTS)

_NUM_ATTRS = re.compile(r'\b(position|size|itemHeight|textOffset|scrollbarWidth|font|secondfont)="([^"]*)"')


def _scale_local(xml: str, factor: float) -> str:
    """Kopia ui._scale_skin - uzywana tylko, gdy ui.py nie da sie zaimportowac (np. w trakcie ladowania)."""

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
        if attr in ("itemHeight", "scrollbarWidth"):
            return '%s="%s"' % (attr, sc(val))
        return '%s="%s"' % (attr, ",".join(sc(p) for p in val.split(",")))

    return _NUM_ATTRS.sub(repl, xml)


def scale_skin(xml: str, factor: float) -> str:
    try:
        from . import ui
        fn = getattr(ui, "_scale_skin", None)
    except Exception:
        fn = None
    if callable(fn):
        try:
            return fn(xml, factor)
        except Exception:
            pass
    return _scale_local(xml, factor)


def is_fhd() -> bool:
    try:
        return int(compat.desktop_width()) >= 1920
    except Exception:
        return True


def factor() -> float:
    """Skala wzgledem FHD: 1.0 dla FHD, 2/3 dla HD, 2.0 dla skorki UHD (pulpit 3840) - do skinow i wierszy
    MultiContent. Bez tego na skorce 4K ekrany 1920x1080 zajmowaly lewa gorna cwiartke."""
    try:
        w = int(compat.desktop_width())
    except Exception:
        return 1.0
    return HD_FACTOR if w < 1920 else w / 1920.0


_cache = {}  # type: Dict[Tuple[str, float], str]


def skin(name: str) -> str:
    """XML skina `name` dla biezacej rozdzielczosci."""
    if name not in _VARIANTS:
        name = "PLMakerChecklist"
    f = factor()
    key = (name, round(f, 3))
    if key not in _cache:
        xml = _VARIANTS[name][0]
        _cache[key] = xml if f == 1.0 else scale_skin(xml, f)
    return _cache[key]


def list_width(name: str) -> int:
    """Szerokosc listy w pikselach FHD (przed skalowaniem)."""
    return _VARIANTS.get(name, _VARIANTS["PLMakerChecklist"])[1]


def item_height(name: str) -> int:
    return _VARIANTS.get(name, _VARIANTS["PLMakerChecklist"])[2]


def page_rows(name: str) -> int:
    """Ile wierszy miesci sie na stronie listy (do CH+/CH- i przesuwania o strone)."""
    h = 800 if name == "PLMakerChecklistCities" else LIST_H
    return max(1, h // item_height(name))
