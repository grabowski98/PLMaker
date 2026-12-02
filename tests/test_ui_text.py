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



def test_preview_details_by_design_line():
    details = {"bouquets": [], "other": [], "epg_checked": True, "no_epg_count": 0, "no_epg": [],
               "no_epg_expected": 230}
    text = ui.format_preview_details(details)
    assert "Wszystkie kanały TV mają przypisane EPG." in text
    assert "Bez programu z założenia (24/7, VOD, wydarzenia): 230" in text


def test_coverage_of_excludes_by_design():
    # stan z dekodera: 274 z 529, z czego 230 z zalozenia bez programu -> procent liczony z 299
    state = {"epg_coverage": {"matched": 274, "total": 529, "expected": 230, "missing": ["TV Mazowsze"],
                              "expected_names": ["24/7 Bajki"], "by_source": {"iptvepg": 203}}}
    cov = ui.coverage_of(state)
    assert cov["checked"] == 299 and cov["pct"] == 92 and cov["expected"] == 230
    text = ui.settings.EPG_COVERAGE_FMT % cov
    assert text.startswith("Program dla 274 z 299 kanałów (92%), 230 bez programu z założenia.")
    assert "program TV: 92%" in ui.status_line(state, 0)
    old = ui.coverage_of({"epg_coverage": {"matched": 274, "total": 529}})   # state.json sprzed 2.1.7
    assert old["checked"] == 529 and old["pct"] == 52 and old["extra"] == ""
    assert (ui.settings.EPG_COVERAGE_FMT % old).startswith("Program dla 274 z 529 kanałów (52%). INFO")
    allx = ui.coverage_of({"epg_coverage": {"matched": 0, "total": 5, "expected": 9}})
    assert allx["expected"] == 5 and allx["pct"] == 100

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


@pytest.mark.parametrize("link", ["http://h.example:8080/kowalski/Haselko",
                                  "http://h.example:8080/playlist/kowalski/Haselko/m3u_plus"])
def test_mask_link_display_hides_path_credentials(link):
    from PLMaker import log
    log.clear_secrets()
    shown = ui.mask_link_display(link)
    assert "kowalski" not in shown and "Haselko" not in shown


# ---------------------------------------------------------------- skorka UHD (pulpit 3840x2160)

@pytest.mark.parametrize("width", [3840, 1920, 1280])
def test_skins_follow_desktop_resolution(monkeypatch, width):
    from PLMaker import compat, skin_fhd, ui_player, ui_wizard
    monkeypatch.setattr(compat, "desktop_width", lambda: width)
    f = skin_fhd.factor()
    assert f == {3840: 2.0, 1920: 1.0, 1280: skin_fhd.HD_FACTOR}[width]
    checklist = skin_fhd.skin("PLMakerChecklist")
    player_list = ui_player._skin(ui_player._list_skin())
    main = ui._pick_skin(ui.PLMakerMainMenu)
    settings_skin = ui._skin_for(ui.PLMakerSettings.SKIN_FHD, ui.PLMakerSettings.SKIN_HD)
    wizard_skin = ui._skin_for(ui_wizard.WizardTestStep.SKIN_FHD, ui_wizard.WizardTestStep.SKIN_HD)
    if width == 3840:      # ekrany na caly pulpit 4K, nie w lewej gornej cwiartce
        assert 'size="3840,2160"' in checklist and 'size="1920,1080"' not in checklist
        assert 'itemHeight="%d"' % (skin_fhd.item_height("PLMakerChecklist") * 2) in checklist
        assert 'size="3840,2160"' in player_list
        assert main == ui._scale_skin(ui.PLMakerMainMenu.SKIN_FHD, 2.0) != ui.PLMakerMainMenu.SKIN_FHD
        assert settings_skin == ui._scale_skin(ui.PLMakerSettings.SKIN_FHD, 2.0)
        assert wizard_skin == ui._scale_skin(ui_wizard.WizardTestStep.SKIN_FHD, 2.0)
    elif width == 1920:    # FHD: XML bez zmian
        assert 'size="1920,1080"' in checklist
        assert player_list == ui_player._list_skin()
        assert main == ui.PLMakerMainMenu.SKIN_FHD
        assert settings_skin == ui.PLMakerSettings.SKIN_FHD
        assert wizard_skin == ui_wizard.WizardTestStep.SKIN_FHD
    else:                  # HD: jak dotad
        assert 'size="1280,720"' in checklist
        assert main == ui.PLMakerMainMenu.SKIN_HD
        assert settings_skin == ui.PLMakerSettings.SKIN_HD
        assert wizard_skin == ui_wizard.WizardTestStep.SKIN_HD
    assert ui_player._sc(100) == int(round(100 * f))
