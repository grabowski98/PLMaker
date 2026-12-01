# -*- coding: utf-8 -*-
# Testy tekstow i klawiszy ekranow (ui.py, plugin.py) - bez Enigmy, na atrapach z ui.py.
# Dane wylacznie syntetyczne: host example.invalid, user testuser, haslo testpass.
import importlib.util
import os
import re
import struct
import sys
import types

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_ROOT, "src")
if importlib.util.find_spec("PLMaker") is None:
    sys.path.insert(0, _SRC)

ui = pytest.importorskip("PLMaker.ui")
from PLMaker.model import (BouquetPlan, BuildResult, Channel, KIND_LIVE, PreviewDiff,  # noqa: E402
                           ServiceRef)

KEYMAP = os.path.join(_ROOT, "_ref", "openatv_enigma2", "data", "keymap.xml")
PLUGIN_DIR = os.path.join(_SRC, "PLMaker")


_SID = [0]


def _ch(name, epg=False):
    _SID[0] += 1
    sid = _SID[0]
    c = Channel(name="PL " + name, stream_id=sid, source_kind=KIND_LIVE,
                stream_url="http://example.invalid:8080/live/testuser/testpass/%d.ts" % sid)
    c.clean_name = name
    c.ref = ServiceRef(5002, sid, 1, 1, 1)                 # rozne ref (kopie z Ulubionych liczone raz)
    if epg:
        c.epg_ids["iptvepg"] = name + ".pl"
    return c


def _result():
    tvn, x = _ch("TVN", epg=True), _ch("Kanal X")
    inne = [_ch("Nieznany %d" % i) for i in range(10)]
    plans = [BouquetPlan(key="ogolne", title="PLMaker Ogolne", kind=KIND_LIVE, entries=[tvn, x]),
             BouquetPlan(key="inne", title="PLMaker Inne", kind=KIND_LIVE, entries=inne)]
    return BuildResult(ok=True, plans=plans, changed=True,
                       stats={"live_kept": 12, "epg_mapped": 1, "epg_checked": 12},
                       preview=PreviewDiff(added_bouquets=["PLMaker Inne"], removed_bouquets=[],
                                           changed={"PLMaker Ogolne": {"added": ["Kanal X"], "removed": []}},
                                           unchanged=[]))


# ------------------------------------------------------------------ teksty

def test_format_result_preview_head():
    text = ui.format_result(_result(), preview=True)
    assert text.splitlines()[0] == ui.PREVIEW_HEAD
    assert "Aktualizacja zakończona" not in text


def test_format_result_apply_unchanged():
    res = _result()
    assert ui.format_result(res).splitlines()[0] == "Aktualizacja zakończona."
    res.changed = False
    assert ui.format_result(res).splitlines()[0] == "Aktualizacja zakończona - bez zmian w bukietach."
    res.ok, res.error = False, "blad"
    assert ui.format_result(res, preview=True).splitlines()[0] == "Aktualizacja nie powiodła się."


def test_preview_text_details():
    text = ui.preview_text(_result())
    lines = text.splitlines()
    assert lines[0] == ui.PREVIEW_HEAD
    assert "PLMaker Ogolne [TV] - 2 pozycji" in text
    assert "PLMaker Inne [TV] - 10 pozycji" in text
    assert "Kanały w bukiecie \"PLMaker Inne\" (10):" in text
    for i in range(10):                                   # "Inne" w calosci
        assert "  - Nieznany %d" % i in lines
    assert "Kanały bez EPG: 11" in text
    assert "testpass" not in text and "testuser" not in text and "http" not in text


def test_preview_details_first_names_and_limits():
    details = {"bouquets": [("B", "vod", 20, ["a", "b"])], "other": [], "epg_checked": True,
               "no_epg_count": 30, "no_epg": ["x"] * 15}
    text = ui.format_preview_details(details)
    assert "B [filmy] - 20 pozycji" in text and "    a, b, ..." in text      # 1.1: slownik UI (bez samego "VOD")
    assert "  - ... i 15 kolejnych" in text
    details["no_epg_count"] = 0
    assert "Wszystkie kanały TV mają przypisane EPG." in ui.format_preview_details(details)
    details["epg_checked"] = False
    assert "EPG" not in ui.format_preview_details(details)
    assert ui.format_preview_details(None) == ""


# ------------------------------------------------------------------ klawisze podgladu

def _keymap_actions(context):
    if not os.path.isfile(KEYMAP):
        pytest.skip("brak _ref/openatv_enigma2/data/keymap.xml")
    with open(KEYMAP, encoding="utf-8", errors="replace") as f:
        xml = f.read()
    m = re.search(r'<map context="%s">(.*?)</map>' % re.escape(context), xml, re.S)
    assert m, context
    body = re.sub(r"<!--.*?-->", "", m.group(1), flags=re.S)
    return set(re.findall(r'mapto="([^"]+)"', body))


class _Scr(object):
    def __init__(self):
        self.calls = []
        for n in ("keyCancel", "keyApply", "_pageUp", "_pageDown", "_lineUp", "_lineDown", "_top", "_bottom"):
            setattr(self, n, (lambda name: lambda: self.calls.append(name))(n))


@pytest.mark.parametrize("context", ["DirectionActions", "NavigationActions"])
def test_preview_handles_every_scroll_action(context):
    assert context in ui.PREVIEW_CONTEXTS
    actions = ui.preview_actions(_Scr())
    missing = _keymap_actions(context) - set(actions)
    assert not missing, missing


def test_preview_key_mapping():
    scr = _Scr()
    a = ui.preview_actions(scr)
    for key in ("ok", "cancel", "close", "red", "green", "yellow", "blue", "pageUp", "pageDown",
                "chplus", "chminus", "left", "right"):
        assert key in a, key
    for key in ("channelUp", "channelDown", "nextBouquet", "prevBouquet"):   # brak w Direction/NavigationActions
        assert key not in a, key
    a["green"]()
    a["red"]()
    a["pageDown"]()
    a["chminus"]()
    a["left"]()
    assert scr.calls == ["keyApply", "keyCancel", "_pageDown", "_pageDown", "_pageUp"]


def test_preview_screen_on_pc():
    scr = ui.PLMakerPreview(types.SimpleNamespace(), _result())
    assert scr["text"].getText().splitlines()[0] == ui.PREVIEW_HEAD
    for fn in ui.preview_actions(scr).values():
        if fn not in (scr.keyApply, scr.keyCancel):
            fn()                                          # przewijanie nie rzuca wyjatkow
    scr.keyApply()
    assert scr.closed_with == (True,)


def test_scroll_falls_back_to_old_method_names():
    scr = ui.PLMakerPreview(types.SimpleNamespace(), _result())
    calls = []

    class OldLabel(object):
        def pageUp(self):
            calls.append("pageUp")

        def pageDown(self):
            calls.append("pageDown")

    scr["text"] = OldLabel()
    scr._pageUp()
    scr._lineDown()
    scr._top()                                            # brak metody - bez wyjatku
    assert calls == ["pageUp", "pageDown"]


# ------------------------------------------------------------------ ustawienia

def test_settings_layout_has_new_options():
    """1.1: uklad ustawien to settings.PAGES (S11 Nazwy kanalow), teksty w settings.LABELS/DESCRIPTIONS."""
    settings = pytest.importorskip("PLMaker.settings")
    keys = [row[0] for row in settings.PAGES["S11"]]
    for key in ("name_autoclean", "name_strip_start", "name_strip_end", "name_strip_prefixes"):
        assert key in keys, key
        assert settings.LABELS[key] and settings.DESCRIPTIONS[key], key


def test_new_option_texts():
    settings = pytest.importorskip("PLMaker.settings")
    assert settings.LABELS["name_strip_start"] == "Usuń znaki z początku nazwy"
    assert settings.LABELS["name_strip_end"] == "Usuń znaki z końca nazwy"
    assert settings.LABELS["name_strip_prefixes"] == "Usuń te początki nazw"          # UX_SPEC S11
    assert "PL ,VIP ,PL|" in settings.DESCRIPTIONS["name_strip_prefixes"]
    assert settings.LABELS["name_autoclean"] == "Porządkuj nazwy kanałów"


def test_new_keys_exist_in_settings_when_implemented():
    settings = pytest.importorskip("PLMaker.settings")
    keys = set(getattr(settings, "CONFIG_KEYS", ()) or ())
    if "name_strip_start" not in keys:
        pytest.skip("settings.py bez nowych kluczy 1.0.1 (grupa cleaner jeszcze pracuje)")
    for key in ("name_strip_start", "name_strip_end", "name_strip_prefixes"):
        assert key in keys, key


# ------------------------------------------------------------------ ikona

def test_plugin_png():
    path = os.path.join(PLUGIN_DIR, "plugin.png")
    with open(path, "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", head[16:24]) == (220, 132)
    assert os.path.getsize(path) < 64 * 1024


def test_plugin_descriptor_icon():
    plugin = pytest.importorskip("PLMaker.plugin")
    pds = plugin.Plugins()
    assert pds[0].icon == "plugin.png"


def test_ipk_contains_icon():
    spec = importlib.util.spec_from_file_location("build_ipk", os.path.join(_ROOT, "packaging", "build_ipk.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert "plugin.png" in mod.collect_files(PLUGIN_DIR)
