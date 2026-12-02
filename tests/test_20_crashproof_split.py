# -*- coding: utf-8 -*-
# 2.0 (30.11, prawdziwy dekoder): odpornosc ekranow na semantyke Enigma2 7.5 (uisafe), wyglad (tlo, przyciski,
# logo, lista grup), tytuly w Playerze oraz rozdzielenie "Aktualizuj kanały" / "Aktualizuj filmy i seriale".
from __future__ import annotations

import importlib
import re
import sys
import threading
import time
import types

import pytest

from conftest import TEST_BASE, TEST_PASS, TEST_USER, FakeHttp, dialog_kind, dialog_text
from PLMaker import compat, scheduler, skin_fhd, uisafe, worker
from PLMaker import player as pdata
from PLMaker.model import BuildResult, Options, SourceConfig

XTREAM = SourceConfig(link=TEST_BASE, username=TEST_USER, password=TEST_PASS, name="x")
_UI_MODS = ("PLMaker.ui", "PLMaker.ui_player", "PLMaker.ui_updater", "PLMaker.ui_wizard", "PLMaker.ui_lists")


@pytest.fixture(autouse=True)
def _no_stale_ui_modules():
    """Moduly UI zaimportowane tutaj bez atrap Enigmy nie moga zostac dla innych testow (from PLMaker import
    ui_player bierze atrybut pakietu, nawet po usunieciu z sys.modules)."""
    before = set(m for m in _UI_MODS if m in sys.modules)
    yield
    pkg = sys.modules.get("PLMaker")
    for name in _UI_MODS:
        if name not in before:
            sys.modules.pop(name, None)
            if pkg is not None and hasattr(pkg, name.split(".")[1]):
                delattr(pkg, name.split(".")[1])


# ====================================================================== uisafe: otwieranie, guard, zamykanie

class _ExecSession(object):
    """Atrapa Session z polami OpenATV 7.5: dialog_stack, in_exec, current_dialog."""

    def __init__(self, in_exec):
        self.dialog_stack = [object()]
        self.in_exec = in_exec
        self.current_dialog = None
        self.opened = []

    def open(self, cls, *a, **k):
        if self.dialog_stack and not self.in_exec:
            raise RuntimeError("modal open are allowed only from a screen which is modal!")
        self.opened.append((None, cls, a, k))
        return cls

    def openWithCallback(self, cb, cls, *a, **k):
        self.open(cls, *a, **k)
        self.opened[-1] = (cb, cls, a, k)
        return cls


@pytest.fixture
def timers(monkeypatch):
    made = []

    def new_timer(cb):
        t = compat.FakeTimer(cb)
        made.append(t)
        return t

    monkeypatch.setattr(compat, "new_timer", new_timer)

    def run():
        for _ in range(50):
            active = [t for t in made if t.isActive()]
            if not active:
                return
            for t in active:
                t.fire()
    return types.SimpleNamespace(made=made, run=run)


def test_open_screen_waits_until_session_is_in_exec(timers):
    """Session.open w __init__/onLayoutFinish/onClose (in_exec == False) rzucalby 'modal open...' -> BSOD."""
    s = _ExecSession(in_exec=False)
    assert uisafe.open_screen(s, None, "MessageBox", "tekst") is None
    assert s.opened == []
    timers.run()                                   # nadal zajeta - czeka dalej (bez wyjatku)
    assert s.opened == []
    s.in_exec = True
    timers.run()
    assert s.opened and s.opened[0][1] == "MessageBox" and s.opened[0][2] == ("tekst",)
    assert "_plmaker_tries" not in s.opened[0][3]


def test_open_screen_immediate_and_callback_guarded(timers, monkeypatch):
    s = _ExecSession(in_exec=True)
    errors = []
    monkeypatch.setattr(uisafe, "show_error", lambda session, exc: errors.append(str(exc)))

    def boom(*a):
        raise ValueError("zly callback")

    assert uisafe.open_screen(s, boom, "ChoiceBox", title="x") == "ChoiceBox"
    cb = s.opened[0][0]
    assert cb() is None and errors == ["zly callback"]          # wyjatek nie wychodzi do Enigmy


def test_open_screen_from_background_thread_hops_to_main(monkeypatch):
    calls = []
    reactor = types.SimpleNamespace(callFromThread=lambda fn, *a, **k: calls.append((fn, a, k)))
    tw = types.ModuleType("twisted")
    internet = types.ModuleType("twisted.internet")
    internet.reactor = reactor
    tw.internet = internet
    monkeypatch.setitem(sys.modules, "twisted", tw)
    monkeypatch.setitem(sys.modules, "twisted.internet", internet)
    s = _ExecSession(in_exec=True)
    th = threading.Thread(target=lambda: uisafe.open_screen(s, None, "MessageBox", "z watku"))
    th.start()
    th.join()
    assert s.opened == [] and len(calls) == 1                    # nic z watku tla - tylko callFromThread
    calls[0][0]()                                                # "watek GUI"
    assert s.opened[0][1] == "MessageBox"


def test_guard_actions_keeps_return_values():
    acts = uisafe.guard_actions({"a": lambda: 0, "b": lambda: None})
    assert acts["a"]() == 0 and acts["b"]() is None
    assert uisafe.guard(acts["a"]) is acts["a"]                 # bez podwojnego opakowania


class _Base(object):
    def __init__(self):
        self.closed = []

    def close(self, *ret):
        self.closed.append(ret)


class _Scr(uisafe.SafeScreen, _Base):
    pass


def test_safe_close_twice_and_after_doclose():
    scr = _Scr()
    scr.close(1)
    scr.close(2)                                     # drugie zamkniecie ignorowane
    assert scr.closed == [(1,)]
    scr.__dict__.clear()                             # Screen.doClose() czysci __dict__
    scr.close(3)                                     # bez AttributeError
    assert scr._closed is True and scr._closedFlag is True and uisafe.is_closed(scr)


def test_safe_close_not_execing_is_deferred_by_screen():
    scr = _Scr()
    scr.execing = False                              # pod innym dialogiem: Screen.close odklada (closeOnNextExec)
    scr.close(1)
    assert "_closeSent" not in scr.__dict__ and scr.closed == [(1,)]
    scr.execing = True
    scr.close(1)                                     # wywolanie z execBegin - idzie dalej
    assert scr.closed == [(1,), (1,)] and scr.__dict__["_closeSent"]


def test_close_screen_waits_when_session_between_dialogs(timers):
    scr = _Scr()
    scr.execing = True
    scr.session = types.SimpleNamespace(in_exec=False)
    uisafe.close_screen(scr, True)
    assert scr.closed == []
    scr.session.in_exec = True
    timers.run()
    assert scr.closed == [(True,)]


# ====================================================================== skiny: tlo, przyciski, logo

def _all_skins():
    ui = importlib.import_module("PLMaker.ui")
    ui_player = importlib.import_module("PLMaker.ui_player")
    ui_updater = importlib.import_module("PLMaker.ui_updater")
    ui_wizard = importlib.import_module("PLMaker.ui_wizard")
    out = {}
    for mod in (ui, ui_updater, ui_wizard, ui_player):
        for name, val in vars(mod).items():
            if isinstance(val, str) and val.lstrip().startswith("<screen"):
                out["%s.%s" % (mod.__name__, name)] = val
    for name in skin_fhd.SKIN_NAMES:
        out["skin_fhd." + name] = skin_fhd._VARIANTS[name][0]
    out["ui_player.list"] = ui_player._list_skin()
    out["ui_player.detail"] = ui_player._detail_skin()
    return out


OVERLAYS = ("PLMakerSeekInfo", "PLMakerPlayerPlayer")     # paski nad obrazem filmu - celowo polprzezroczyste


def test_every_logo_has_exact_image_size():
    seen = 0
    for name, xml in _all_skins().items():
        for m in re.finditer(r"<ePixmap[^>]*>", xml):
            tag = m.group(0)
            if "logo_60.png" in tag:
                assert 'size="164,60"' in tag and 'scale="1"' in tag and 'alphatest="blend"' in tag, name
                seen += 1
            if "logo_90.png" in tag:
                assert 'size="246,90"' in tag and 'scale="1"' in tag, name
                seen += 1
    assert seen >= 10


def test_hd_logo_keeps_aspect_ratio():
    ui = importlib.import_module("PLMaker.ui")
    for xml in (ui._scale_skin(ui._MAIN_FHD, ui._HD), skin_fhd.scale_skin(skin_fhd._VARIANTS["PLMakerChecklist"][0],
                                                                          skin_fhd.HD_FACTOR)):
        tag = re.search(r"<ePixmap[^>]*logo_\d+\.png[^>]*>", xml).group(0)
        w, h = (int(x) for x in re.search(r'size="(\d+),(\d+)"', tag).groups())
        assert abs(w / float(h) - 164 / 60.0) < 0.05 and 'scale="1"' in tag


def test_player_header_uses_shared_logo_geometry():
    ui_player = importlib.import_module("PLMaker.ui_player")
    header = ui_player._header_xml()
    assert skin_fhd.logo_xml(skin_fhd.LOGO_SMALL, 30, ui_player.logo_path()) in header
    assert 'position="30,%d"' % skin_fhd.header_line_y() in header


def test_every_screen_has_solid_background():
    for name, xml in _all_skins().items():
        if any(o in xml.split(">", 1)[0] for o in OVERLAYS):
            continue
        head = xml.split(">", 1)[0]
        w, h = re.search(r'size="(\d+),(\d+)"', head).groups()
        assert 'backgroundColor="%s"' % skin_fhd.BG_COLOR in head, name
        assert '<eLabel position="0,0" size="%s,%s" backgroundColor="%s" zPosition="-1" />' % (
            w, h, skin_fhd.BG_COLOR) in xml, name
    assert skin_fhd.BG_COLOR.startswith("#00")                # 00 = nieprzezroczyste w Enigmie


def test_every_widget_keeps_the_solid_background():
    """Widget bez koloru tla i bez transparent="1" maluje kolorem domyslnym skina (czesto z alfa) - przez
    ekrany ustawien/menu bylo widac logo rozruchowe OpenATV. Kazdy ekran PLMaker (poza paskami nad filmem)
    ma pelne tlo, a kazdy widget jest przezroczysty albo ma wlasny, nieprzezroczysty kolor."""
    ui = importlib.import_module("PLMaker.ui")
    checked = set()
    skins = dict(_all_skins())
    for name, xml in list(skins.items()):
        skins[name + "@HD"] = ui._scale_skin(xml, ui._HD)
    for name, xml in skins.items():
        head = xml.split(">", 1)[0]
        if any(o in head for o in OVERLAYS):
            continue
        w, h = re.search(r'size="(\d+),(\d+)"', head).groups()
        assert re.search(r'<eLabel position="0,0" size="%s,%s" backgroundColor="#00[0-9a-fA-F]{6}" '
                         r'zPosition="-1" />' % (w, h), xml), name
        for m in re.finditer(r"<widget\s[^>]*>", xml):
            tag = m.group(0)
            bg = re.search(r'backgroundColor="(#\w+)"', tag)
            assert 'transparent="1"' in tag or 'alphatest="blend"' in tag or \
                (bg and bg.group(1).startswith("#00")), (name, tag[:90])
        checked.add(re.search(r'name="(\w+)"', head).group(1))
    for must in ("PLMakerMainMenu", "PLMakerSettings", "PLMakerSettingsTop", "PLMakerGroups", "PLMakerChecklist",
                 "PLMakerPlayerList", "PLMakerUpdate", "PLMakerWizardText"):
        assert must in checked, must


def test_byline_fits_above_the_header_line():
    """'by Grabowski98' ma pelna wysokosc i konczy sie nad kreska naglowka - na kazdym ekranie."""
    for name, xml in _all_skins().items():
        m = re.search(r'<eLabel text="by Grabowski98" position="(\d+),(\d+)" size="(\d+),(\d+)" '
                      r'font="Regular;(\d+)"[^>]*>', xml)
        if not m:
            continue
        y, hgt, font = int(m.group(2)), int(m.group(4)), int(m.group(5))
        assert hgt >= int(font * 1.5) and 'valign="center"' in m.group(0), name
        logo = skin_fhd.LOGO_BIG if "logo_90.png" in xml else skin_fhd.LOGO_SMALL
        assert y + hgt <= skin_fhd.header_line_y(logo), name
        assert y >= skin_fhd.HEADER_TOP + skin_fhd.LOGO_SIZES[logo][1], name
        for line in re.finditer(r'<eLabel position="(\d+),(\d+)" size="(\d+),2"', xml):
            ly = int(line.group(2))
            assert not (y <= ly < y + hgt), (name, ly)


def test_empty_color_buttons_are_hidden():
    for name, xml in _all_skins().items():
        for m in re.finditer(r'<widget source="key_(red|green|yellow|blue)".*?(/>|</widget>)', xml, re.S):
            assert "ConditionalShowHide" in m.group(0), (name, m.group(0)[:80])


# ====================================================================== lista grup ("Więcej opcji")

def test_group_row_label_and_value_on_the_same_line():
    ui = importlib.import_module("PLMaker.ui")
    row = ui.group_entry(0, "Nazwy i układ bukietów", "tematycznie (PLMaker)")
    label, value, arrow = row[1], row[2], row[3]
    for cell in (label, value, arrow):            # (typ, x, y, w, h, font, flagi, tekst, ...)
        assert cell[2] == 0 and cell[4] == ui.GROUP_ROW_H
        assert cell[6] & ui.RT_VALIGN_CENTER == ui.RT_VALIGN_CENTER
    assert label[7] == "Nazwy i układ bukietów" and value[7] == "tematycznie (PLMaker)" and arrow[7] == "›"
    assert value[6] & ui.RT_HALIGN_RIGHT and arrow[1] > value[1] > label[1]
    assert label[1] + label[3] <= value[1] and value[1] + value[3] <= arrow[1] + 1
    assert ui.open_hint("Układ bukietów.") == "OK – otwórz: układ bukietów."
    assert ui.is_group_page("S10") and not ui.is_group_page("S4")


def test_group_page_screen(gui):
    from PLMaker import settings
    ui = importlib.import_module("PLMaker.ui")
    settings.init_config()
    scr = gui.session.open(ui.PLMakerGroupPage, "S10")
    model = scr.row_model()
    assert [m[1] for m in model] == ["Nazwy i układ bukietów", "Które kanały pokazywać", "Nazwy kanałów",
                                     "Własny bukiet ulubionych", "Logo kanałów (picony)", "Aktualizacja i menu"]
    assert model[0][2] == "jak u dostawcy" and all(not m[1].endswith("›") for m in model)
    assert scr["key_green"].text == "Otwórz" and scr["key_yellow"].text == "" and scr["key_blue"].text == ""
    assert scr.title.endswith("Wybierz grupę i naciśnij OK")
    assert scr["description"].text.startswith("OK – otwórz: ")
    scr._move(1)
    assert scr._current()[1] == "Które kanały pokazywać"
    scr.keyOpen()                                                  # zielony = OK
    top = gui.session.top()
    assert isinstance(top, ui.PLMakerSetupPage) and top.page == "S10c"


def test_open_page_routes_group_page(gui):
    from PLMaker import settings
    ui = importlib.import_module("PLMaker.ui")
    settings.init_config()
    host = ui.SessionHost(gui.session)
    ui.open_page(host, "S10")
    assert isinstance(gui.session.top(), ui.PLMakerGroupPage)


# ====================================================================== Player: tytuly i znaczniki

@pytest.mark.parametrize("raw,clean,tags,year,quality", [
    ("4K-PL - Resident Evil", "Resident Evil", ["PL"], None, "4K"),
    ("FHD-PL | Matrix (1999)", "Matrix", ["PL"], 1999, "FHD"),
    ("PL-4K: Diuna", "Diuna", ["PL"], None, "4K"),
    ("4K PL Avatar", "Avatar", ["PL"], None, "4K"),
    ("[4K] Ozark", "Ozark", [], None, "4K"),
    ("Resident Evil [4K] (2002)", "Resident Evil", [], 2002, "4K"),
    ("Shrek UHD PL LEKTOR", "Shrek", ["PL", "LEKTOR"], None, "4K"),
    ("SD Gundam Force", "SD Gundam Force", [], None, ""),
    ("PL - Matrix (1999)", "Matrix", ["PL"], 1999, ""),
    ("Pol Pot", "Pol Pot", [], None, ""),
])
def test_parse_title_strips_quality(raw, clean, tags, year, quality):
    assert pdata.parse_title_full(raw) == (clean, tags, year, quality)
    assert pdata.parse_title(raw) == (clean, tags, year)


def test_row_tags_from_list_data_only():
    item = pdata.norm_vod_streams([{"stream_id": 1, "name": "4K-PL - Resident Evil", "year": "2002"}])[0]
    item["cat_lang"] = ["LEKTOR"]
    assert item["title_clean"] == "Resident Evil" and item["quality"] == "4K"
    assert pdata.row_tags(item) == "2002 · 4K · PL lektor"
    ui_player = importlib.import_module("PLMaker.ui_player")
    assert ui_player.row_right("vod", item).startswith("2002 · 4K · PL lektor")
    assert "Wersja: 4K · PL lektor" in ui_player.facts_text(item)


def test_episode_rows_without_series_name():
    ep = {"kind": "episode", "id": 7, "season": 1, "episode": 1, "duration": 47 * 60,
          "title": "PL - Taskmaster (2026) (PL) - S01E01 - Losowaczka Emocji",
          "series_name": "PL - Taskmaster (2026)"}
    assert pdata.episode_label(ep) == "S01E01 · Losowaczka Emocji"
    assert pdata.continue_label(ep) == "Taskmaster S01E01 · Losowaczka Emocji"
    ui_player = importlib.import_module("PLMaker.ui_player")
    store = types.SimpleNamespace(get_resume=lambda e: 0, is_watched=lambda e: False)
    assert ui_player.episode_cells(ep, store) == ("    S01E01 · Losowaczka Emocji", "47 min")
    assert pdata.episode_label({"title": "Taskmaster S02E03", "season": 2, "episode": 3,
                                "series_name": "Taskmaster"}) == "S02E03"


# ====================================================================== podzial aktualizacji: worker

def _scoped_build(monkeypatch, scope):
    calls = {}
    monkeypatch.setattr(worker, "_selection_module", lambda: types.SimpleNamespace(load=lambda: object()))
    monkeypatch.setattr(worker, "_load_overrides", lambda: {})
    monkeypatch.setattr(worker, "_live_v11", lambda *a: calls.setdefault("live", True))
    monkeypatch.setattr(worker, "_media_v11", lambda *a: calls.setdefault("media", True))
    monkeypatch.setattr(worker, "_finish_build", lambda req, p, c, ctx, res, si, http, plans, keep: keep)
    req = worker.UpdateRequest(mode="manual", options=Options.defaults(), source=XTREAM, scope=scope)
    si = types.SimpleNamespace(kind="xtream")
    keep = worker._build_v11(req, None, None, worker._Ctx(req), BuildResult(ok=False), si, None, object())
    return calls, keep


def test_channels_scope_never_touches_media(monkeypatch):
    calls, keep = _scoped_build(monkeypatch, worker.SCOPE_CHANNELS)
    assert calls == {"live": True} and {"vod", "series"} <= keep          # stare bukiety filmow zostaja


def test_media_scope_never_touches_channels(monkeypatch):
    calls, keep = _scoped_build(monkeypatch, worker.SCOPE_MEDIA)
    assert calls == {"media": True} and "live" in keep


def test_ui_and_scheduler_request_channels_scope():
    src = open(worker.__file__.replace("worker.py", "ui.py"), encoding="utf-8").read()
    assert src.count("scope=SCOPE_CHANNELS") >= 2
    sch = open(scheduler.__file__, encoding="utf-8").read()
    assert "scope=worker.SCOPE_CHANNELS" in sch


def test_refresh_library_one_request_per_kind(e2root, xtream_source, secrets):
    pdata.reset_store()
    http = FakeHttp()
    client = pdata.PlayerClient(xtream_source, http=http, options=Options.defaults())
    stats = client.refresh_library()
    assert stats["vod"]["categories"] > 0 and stats["vod"]["items"] > 0
    assert stats["series"]["categories"] > 0 and stats["series"]["items"] > 0
    assert http.count("get_vod_streams") == 1 and http.count(r"action=get_series(?:&|$)") == 1
    cats = client.get_vod_categories()
    n = http.count()
    for c in cats:                                       # kazda kategoria z lokalnej kopii, bez sieci
        client.get_vod_streams(c["id"])
    assert http.count() == n


def test_refresh_library_reports_catalog_progress(e2root, xtream_source, secrets):
    """Caly katalog to dziesiatki MB: na ekranie licznik MB i wczytanych pozycji, potem stare callbacki."""
    pdata.reset_store()

    class Http(FakeHttp):
        on_bytes = on_items = None

        def get_json(self, url, max_bytes=64 * 1024 * 1024):
            if self.on_items is not None and re.search(r"action=get_vod_streams$", url):
                self.on_bytes(2 * 1048576)
                self.on_items(2000)
            return FakeHttp.get_json(self, url, max_bytes)

    http = Http()
    client = pdata.PlayerClient(xtream_source, http=http, options=Options.defaults())
    got = []
    client.refresh_library(kinds=("vod",), progress=lambda kind, done, total, text: got.append(text))
    assert "Cały katalog filmów – pobrano 2.0 MB" in got
    assert "Cały katalog filmów – wczytano 2000 pozycji" in got
    assert http.on_bytes is None and http.on_items is None


def test_progress_window_has_text_from_first_frame(gui, monkeypatch):
    """Slaby dekoder: okno aktualizacji stalo puste - tekst ma byc od pierwszej klatki, przed postepem z watku."""
    ui = importlib.import_module("PLMaker.ui")
    w = worker.get_worker()
    monkeypatch.setattr(w, "start", lambda req, on_progress, on_done: None)
    req = worker.UpdateRequest(mode="manual", options=Options.defaults(), source=XTREAM,
                               scope=worker.SCOPE_CHANNELS)
    scr = gui.session.open(ui.PLMakerProgress, req)
    gui.session.run_timers()
    assert scr["stage"].text == "Przygotowanie..."
    assert scr["text"].text == ui.PROGRESS_START_TEXT and scr["text"].text.strip()


def test_run_media_saves_own_state_and_summary(e2root, monkeypatch):
    from PLMaker import settings
    monkeypatch.setattr(pdata.PlayerClient, "refresh_library",
                        lambda self, **k: {"vod": {"categories": 3, "items": 120},
                                           "series": {"categories": 2, "items": 40}})
    settings.save_state({"last_run": 5, "stats": {"live_kept": 99}})
    req = worker.UpdateRequest(mode="manual", options=Options.defaults(), source=XTREAM, scope=worker.SCOPE_MEDIA)
    res = worker.run_media(req, None, threading.Event())
    assert res.ok and res.stats["lib_vod_items"] == 120 and res.stats["lib_series_categories"] == 2
    state = settings.load_state()
    assert state["last_run"] == 5 and state["stats"] == {"live_kept": 99}      # stan kanalow nietkniety
    assert state[worker.MEDIA_STATE_KEY]["ok"] and state[worker.MEDIA_STATE_KEY]["bouquets"] is False
    text = worker.media_summary_text(res)
    assert "filmy 120 (3 kategorie)" in text and "seriale 40 (2 kategorie)" in text


def test_run_media_without_xtream_or_bouquets_explains(e2root):
    req = worker.UpdateRequest(mode="manual", options=Options.defaults(),
                               source=SourceConfig(link="http://example.invalid/lista.m3u"), scope=worker.SCOPE_MEDIA)
    res = worker.run_media(req, None, threading.Event())
    assert not res.ok and "panelu Xtream" in res.error


def test_auto_media_m3u_without_bouquets_is_not_error_nor_popup(e2root, monkeypatch):
    import json
    req = worker.UpdateRequest(mode="auto", options=Options.defaults(),
                               source=SourceConfig(link="http://example.invalid/lista.m3u"), scope=worker.SCOPE_MEDIA)
    res = worker.run_media(req, None, threading.Event())
    assert res.ok and not res.error
    with open(compat.path(worker.STATE_PATH), encoding="utf-8") as f:
        rec = json.load(f)[worker.MEDIA_STATE_KEY]
    assert rec["ok"] is True
    o = Options.defaults()
    assert scheduler.media_update_due(rec["last_run"] + 3601, o, rec["last_run"], rec["ok"]) is False
    popups = []
    monkeypatch.setattr(compat, "add_popup", lambda *a, **k: popups.append(a))
    bridge = worker.GuiBridge("auto", o, True, None, None, use_timer=False, scope=worker.SCOPE_MEDIA)
    bridge._finish(res)
    assert popups == []                                                  # nic nie zrobiono - bez popupu


# ====================================================================== harmonogram filmow i seriali

def _ts(y, mo, d, h, mi):
    return int(time.mktime((y, mo, d, h, mi, 0, 0, 0, -1)))


def test_media_schedule_daily_and_12h_and_off():
    o = Options.defaults()
    assert o.media_auto == "daily" and o.media_auto_time == [3, 30]
    now = _ts(2026, 12, 1, 10, 0)
    assert scheduler.media_update_due(now, o, _ts(2026, 11, 30, 3, 31)) is True      # 01.12 03:30 minelo
    assert scheduler.media_update_due(now, o, _ts(2026, 12, 1, 3, 31)) is False
    assert scheduler.compute_next_media_run(now, o, _ts(2026, 12, 1, 3, 31)) == _ts(2026, 12, 2, 3, 30)
    o.media_auto = "12"
    assert scheduler.media_update_due(now, o, now - 11 * 3600) is False
    assert scheduler.media_update_due(now, o, now - 12 * 3600) is True
    assert scheduler.media_update_due(now, o, now - 3600, last_ok=False) is True     # nieudane - po godzinie
    o.media_auto = "off"
    assert scheduler.compute_next_media_run(now, o, 0) == 0


def test_background_refresh_follows_media_schedule(gui, monkeypatch):
    from PLMaker import plugin, settings
    started = []
    w = worker.get_worker()
    monkeypatch.setattr(w, "start_media", lambda req, p, done: started.append(req))
    monkeypatch.setattr(w, "is_running", lambda: False)
    settings.save_source(XTREAM)
    settings.save_state({worker.MEDIA_STATE_KEY: {"last_run": int(time.time()), "ok": True}})
    bg = plugin._Background()
    assert bg.refresh_player_cache() is False and started == []         # dzis juz odswiezone
    settings.save_state({})
    assert bg.refresh_player_cache() is True
    assert started[0].scope == worker.SCOPE_MEDIA and started[0].mode == "auto"
    assert bg.refresh_player_cache() is False                            # juz trwa
    bg._media_done(BuildResult(ok=True))
    assert bg.media_running is False


def test_background_refresh_skips_m3u_without_media_bouquets(gui, monkeypatch):
    from PLMaker import plugin, settings
    started = []
    w = worker.get_worker()
    monkeypatch.setattr(w, "start_media", lambda req, p, done: started.append(req))
    monkeypatch.setattr(w, "is_running", lambda: False)
    settings.save_source(SourceConfig(link="http://example.invalid/lista.m3u"))
    settings.save_state({worker.MEDIA_STATE_KEY: {"last_run": 1, "ok": False}})
    assert plugin._Background().refresh_player_cache() is False and started == []


# ====================================================================== ustawienia i migracja

def test_media_settings_labels_and_page():
    from PLMaker import settings
    assert ("media_auto", "cfg", "", "") in settings.PAGES["S9"]
    assert ("media_auto_time", "cfg", "", "media_auto=daily") in settings.PAGES["S9"]
    assert "player_cache_h" not in [r[0] for r in settings.PAGES["S21"]]
    assert settings.LABELS["media_auto"] == "Odświeżanie filmów i seriali"
    assert settings.LABELS["auto_update_ui"] == "Automatyczna aktualizacja kanałów"
    assert [k for k, _l in settings.CHOICES["media_auto"]] == ["daily", "12", "off"]
    assert dict(settings.CHOICES["media_auto"])["12"] == "co 12 h"


def test_media_auto_from_old_cache_hours():
    from PLMaker import settings
    assert settings.media_auto_from_cache_hours(6) == "12"
    assert settings.media_auto_from_cache_hours(12) == "12"
    assert settings.media_auto_from_cache_hours(24) == "daily"
    assert settings.media_auto_from_cache_hours("x") == "daily"


@pytest.fixture
def e2cfg(fake_enigma, e2root, secrets):
    from PLMaker import selection as selection_mod
    from PLMaker import settings
    cfg = fake_enigma.config_module

    def install(values):
        with open(compat.path("/etc/enigma2/settings"), "w", encoding="utf-8", newline="\n") as f:
            for key, val in sorted(values.items()):
                cfg.stored_values["config.plugins.plmaker.%s" % key] = val
                f.write("config.plugins.plmaker.%s=%s\n" % (key, val))
        selection_mod.save(selection_mod.default_selection())
        settings.save_state({"last_run": 1})
    return install


def test_migrate_200_old_cache_hours(e2cfg):
    from PLMaker import settings
    e2cfg({"config_version": "2", "player_cache_h": "6"})
    settings.init_config()
    assert settings.section().media_auto.value == "12"


def test_migrate_200_daily_survives_restart(e2cfg, fake_enigma):
    # "codziennie" = domyslne -> wiersz media_auto znika; stary player_cache_h nie moze znow wymusic "co 12 h"
    from PLMaker import settings
    cfg = fake_enigma.config_module
    e2cfg({"config_version": "2", "player_cache_h": "6"})
    settings.init_config()
    sect = settings.section()
    assert sect.media_auto.value == "12"
    assert sect.player_cache_h.saved_value is None
    sect.media_auto.value = "daily"
    settings.save_config(keys=["media_auto"])
    assert sect.media_auto.saved_value is None
    # restart: /etc/enigma2/settings tylko z wartosciami zapisanymi jawnie
    saved = dict((k, el.saved_value) for k, el in sect.content.items.items()
                 if getattr(el, "saved_value", None) is not None)
    assert "player_cache_h" not in saved and "media_auto" not in saved
    cfg.stored_values.clear()
    with open(compat.path("/etc/enigma2/settings"), "w", encoding="utf-8", newline="\n") as f:
        for key, val in sorted(saved.items()):
            cfg.stored_values["config.plugins.plmaker.%s" % key] = val
            f.write("config.plugins.plmaker.%s=%s\n" % (key, val))
    del cfg.config.plugins.content.items["plmaker"]
    object.__delattr__(cfg.config.plugins, "plmaker")
    settings.init_config()
    assert settings.section().media_auto.value == "daily"


def test_migrate_200_default_install(e2cfg):
    from PLMaker import settings
    e2cfg({"config_version": "2"})
    settings.init_config()
    assert settings.section().media_auto.value == "daily"
    assert settings.get_options().media_auto_time == [3, 30]


# ====================================================================== menu glowne: dwie aktualizacje

def test_main_menu_has_both_updates(gui):
    ui = importlib.import_module("PLMaker.ui")
    labels = dict((a, l) for l, a, _d in ui.MAIN_ITEMS)
    assert labels["update"] == "Aktualizuj kanały" and labels["media_update"] == "Aktualizuj filmy i seriale"
    desc = dict((a, d) for _l, a, d in ui.MAIN_ITEMS)
    assert "Filmów i seriali nie" in desc["update"] and "Kanałów" in desc["media_update"]


def test_media_update_flow_progress_and_summary(gui, monkeypatch):
    from PLMaker import settings
    ui = importlib.import_module("PLMaker.ui")
    settings.save_source(XTREAM)
    w = worker.get_worker()
    seen = []

    def start_media(req, on_progress, on_done):
        seen.append(req)
        on_progress(worker.Progress("vod", 1, 2, "Filmy: Akcja"))
        res = BuildResult(ok=True)
        res.stats = {"lib_vod_items": 10, "lib_vod_categories": 1, "lib_series_items": 4,
                     "lib_series_categories": 1}
        on_done(res)

    monkeypatch.setattr(w, "start_media", start_media)
    monkeypatch.setattr(w, "start", lambda *a: pytest.fail("Aktualizuj filmy nie moze ruszac kanalow"))
    menu = gui.session.open(ui.PLMakerMainMenu)
    menu._run("media_update")
    gui.session.run_timers()
    prog = [s for s in gui.session.history if isinstance(s, ui.PLMakerProgress)]
    assert prog and prog[0].title == "Aktualizacja filmów i seriali"
    assert seen and seen[0].scope == worker.SCOPE_MEDIA
    box = gui.session.top()
    assert dialog_kind(box) == "MessageBox" and "filmy 10 (1 kategoria)" in dialog_text(box)
