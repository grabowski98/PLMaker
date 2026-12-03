# -*- coding: utf-8 -*-
# Testy UI 2.0: PLMaker Player w menu glownym i w Plugins(), „Porządki: inne bukiety IPTV” (UX_SPEC §13),
# wersja 2.0.0 i zawartosc pakietu .ipk.
import importlib
import importlib.util
import os
import re
import sys
import types

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from conftest import TEST_BASE, TEST_PASS, TEST_USER, dialog_choices, choice_label, dialog_kind, dialog_text  # noqa
from PLMaker import model  # noqa: E402
from PLMaker.model import SourceConfig  # noqa: E402

PLUGIN_DIR = os.path.join(SRC, "PLMaker")
XTREAM_LINK = TEST_BASE + "/get.php?username=%s&password=%s&type=m3u_plus" % (TEST_USER, TEST_PASS)
M3U_LINK = "http://example.invalid/lista.m3u"


def _ui():
    return importlib.import_module("PLMaker.ui")


def _set_link(link):
    from PLMaker import settings
    settings.save_source(SourceConfig(link=link, name="example.invalid"))


def _menu(gui):
    ui = _ui()
    return ui, gui.session.open(ui.PLMakerMainMenu)


def _menu_list(menu):
    return [tuple(x[:2]) for x in menu["menu"].list]


def _text(w):
    return w.getText() if hasattr(w, "getText") else w.text


# ------------------------------------------------------------------ PLMaker Player: menu glowne

def test_player_item_near_top():
    ui = _ui()
    actions = [a for _l, a, _d in ui.MAIN_ITEMS]
    assert actions.index("player") == 3          # wlasciciel 01.12: pod "Bukiety kanałów"
    assert [l for l, a, _d in ui.MAIN_ITEMS if a == "player"][0] == "PLMaker Player"
    assert "przewijaniem" in ui.PLAYER_DESC
    more = [a for _l, a, _d in ui.MORE_ITEMS]
    assert more[more.index("remove") + 1] == "remove_all"                  # §13a bez zmian (w "Więcej opcji")


def test_main_menu_short_and_grouped(gui):
    """Audyt UX 2.0: na gorze Aktualizuj / Player / Ustawienia, najwyzej 7 pozycji, reszta w 'Więcej opcji ›'."""
    ui = _ui()
    actions = [a for _l, a, _d in ui.MAIN_ITEMS]
    # wlasciciel 01.12: Status konta, Więcej opcji, Kopie zapasowe, Ustawienia na samym koncu
    assert actions[:4] == ["update", "media_update", "bouquets", "player"]
    assert actions[-4:] == ["account", "more", "backups", "settings"]
    assert len(actions) <= 9 and actions[4] == "plugin_update"      # 2.2: aktualizacja wtyczki na wierzchu
    assert not set(actions) & set(a for _l, a, _d in ui.MORE_ITEMS)
    assert {"preview", "media", "about", "wizard", "foreign", "remove", "remove_all"} == \
        set(a for _l, a, _d in ui.MORE_ITEMS)
    _ui_mod, menu = _menu(gui)
    menu._run("more")
    more = gui.session.top()
    assert isinstance(more, ui.PLMakerMoreMenu)               # wlasny ekran PLMaker, nie ChoiceBox OpenATV
    labels = [x[0] for x in more["menu"].list]
    assert labels[0] == "Podgląd zmian bez zapisu" and labels[-1] == "Usuń wszystkie bukiety…"
    assert _text(more["side_title"]) == "Podgląd zmian bez zapisu" and "niczego nie zapisuje" in _text(more["side"])
    gui.session.answer()
    assert gui.session.top() is menu


def test_more_menu_screen(gui):
    """2.0 (zrzuty z dekodera): 'Więcej opcji' z naglowkiem PLMaker, opisem pozycji i czerwonym Wstecz."""
    import xml.etree.ElementTree as ET
    ui, menu = _menu(gui)
    root = ET.fromstring(ui._MORE_FHD)
    assert root.findall("ePixmap") and any(e.get("text") == "by Grabowski98" for e in root.findall("eLabel"))
    ET.fromstring(ui._scale_skin(ui._MORE_FHD, 2.0 / 3.0))
    ran = []
    menu._run = lambda act: ran.append(act)
    ui.PLMakerMainMenu.keyMenu(menu)
    more = gui.session.top()
    assert _text(more["key_red"]) == "Wstecz" and more.title == "Menu główne → Więcej opcji"
    title, desc = ui.more_side_text("remove_all")
    assert title == "Usuń wszystkie bukiety" and ui.MORE_RISKY_NOTE in desc
    more.keyBack()
    assert ran == [] and gui.session.top() is menu
    ui.PLMakerMainMenu.keyMenu(menu)
    more = gui.session.top()
    more.keyOK()                                               # pierwsza pozycja -> akcja w menu glownym
    assert ran == ["preview"] and menu._modal == 0


def test_logo_header_on_screens(gui, monkeypatch):
    """Wlasciciel 30.11: logo zamiast napisu PLMaker (90 px w menu glownym, 60 px gdzie indziej) + 'by Grabowski98'."""
    import xml.etree.ElementTree as ET
    ui = _ui()
    from PLMaker import skin_fhd, ui_updater, ui_wizard
    assert os.path.isfile(skin_fhd.logo_path(skin_fhd.LOGO_BIG)) and os.path.isfile(skin_fhd.logo_path())
    main = ET.fromstring(ui._MAIN_FHD)
    pix = main.findall("ePixmap")
    assert len(pix) == 1 and pix[0].get("pixmap").endswith("logo_90.png") and pix[0].get("alphatest") == "blend"
    assert pix[0].get("size") == "246,90"
    screens = [ui._SETTINGS_FHD, ui._SETTINGS_TOP_FHD, ui._PROGRESS_FHD, ui._PREVIEW_FHD, ui._BACKUPS_FHD,
               ui._ABOUT_FHD, ui_updater._UPDATE_FHD, ui_wizard._TEXT_FHD] + \
        [skin_fhd._VARIANTS[n][0] for n in skin_fhd.SKIN_NAMES]
    for xml in screens:
        root = ET.fromstring(xml)
        p = root.findall("ePixmap")
        assert len(p) == 1 and p[0].get("pixmap").endswith("logo_60.png") and p[0].get("size") == "164,60"
        assert any(e.get("text") == "by Grabowski98" for e in root.findall("eLabel"))
        line = skin_fhd.header_line_y()
        for w in root.findall("widget"):                    # tresc ekranu pod naglowkiem
            if w.get("source") != "Title" and w.get("name") not in (None,):
                assert int(w.get("position").split(",")[1]) > line, (root.get("name"), w.get("name"))
        h = int(root.get("size").split(",")[1])
        assert h <= 1080
        ET.fromstring(ui._scale_skin(xml, 2.0 / 3.0))
    # brak pliku -> napis zamiast obrazka
    monkeypatch.setattr(skin_fhd.os.path, "isfile", lambda p: False)
    hdr = ET.fromstring("<s>%s</s>" % skin_fhd.header_xml(1000))
    assert not hdr.findall("ePixmap") and any(e.get("text") == "PLMaker" for e in hdr.findall("eLabel"))


def test_settings_more_options_grouped(gui):
    from PLMaker import settings
    s10 = settings.PAGES["S10"]
    assert len(s10) <= 6 and all(kind == "sub" for _k, kind, _t, _c in s10)
    for pid in ("S10a", "S10c", "S10u"):
        assert [r for r in s10 if r[2] == pid] and settings.PAGE_TITLES[pid].startswith("Więcej opcji → ")
        assert settings.PAGE_HELP[pid] and len(settings.PAGES[pid]) <= 10
    assert "epg_ovh" not in [r[0] for r in settings.PAGES["S8"]]          # jest na liscie zrodel (S8a)
    for pid, title in settings.PAGE_TITLES.items():
        assert "PLMaker –" not in title, pid                               # nazwe pokazuje logo


def test_main_menu_shows_new_plugin_version(gui):
    ui = _ui()
    from PLMaker import settings, updater
    st = settings.load_state()
    st[updater.STATE_KEY] = {"result": {"status": "update", "version": "9.9.9"}}
    settings.save_state(st)
    assert ui.plugin_update_version() == "9.9.9"
    _ui_mod, menu = _menu(gui)
    items = _menu_list(menu)
    assert (ui.UPDATE_ITEM_FMT % "9.9.9", "plugin_update") in items and items[-1][1] == "settings"
    st[updater.STATE_KEY] = {"result": {"status": "update", "version": "0.1"}}
    settings.save_state(st)
    assert ui.plugin_update_version() == ""


def test_player_disabled_and_explained_for_m3u(gui, monkeypatch):
    _set_link(M3U_LINK)
    ui, menu = _menu(gui)
    labels = dict((a, l) for l, a in _menu_list(menu))
    assert labels["player"] == ui.PLAYER_LABEL_OFF and "Xtream" in labels["player"]
    opened = []
    from PLMaker import ui_player
    monkeypatch.setattr(ui_player, "open_player", lambda *a, **k: opened.append(a))
    menu._run("player")
    assert opened == []
    assert dialog_kind(gui.session.top()) == "MessageBox"
    assert dialog_text(gui.session.top()) == ui.PLAYER_OFF_DESC


def test_player_opens_for_xtream(gui, monkeypatch):
    _set_link(XTREAM_LINK)
    from PLMaker import settings
    src = settings.load_source()
    settings.save_source(SourceConfig(link=XTREAM_LINK, username=TEST_USER, password=TEST_PASS, name="x")) \
        if not src.username else None
    ui, menu = _menu(gui)
    assert ui.player_available() is True
    assert dict((a, l) for l, a in _menu_list(menu))["player"] == ui.PLAYER_LABEL
    calls = []
    from PLMaker import ui_player
    monkeypatch.setattr(ui_player, "open_player", lambda session, callback=None: calls.append((session, callback)))
    menu._run("player")
    assert len(calls) == 1 and calls[0][0] is gui.session and callable(calls[0][1])


def test_player_without_link_opens_wizard(gui, monkeypatch):
    ui, menu = _menu(gui)
    wiz = []
    monkeypatch.setattr(menu, "_openWizard", lambda: wiz.append(1))
    menu._run("player")
    assert wiz == [1]


def test_player_available_handles_errors(monkeypatch):
    ui = _ui()
    from PLMaker import player
    monkeypatch.setattr(player, "is_available", lambda s: (_ for _ in ()).throw(RuntimeError("x")))
    assert ui.player_available(SourceConfig(link=XTREAM_LINK)) is False


# ------------------------------------------------------------------ PLMaker Player: plugin.py

def _plugin(gui, show_in_setup=False, show_in_extensions=False, monkeypatch=None):
    plugin = importlib.import_module("PLMaker.plugin")
    opts = model.Options.defaults()
    opts.show_in_setup = show_in_setup
    opts.show_in_extensions = show_in_extensions
    monkeypatch.setattr(plugin.settings, "get_options", lambda: opts)
    return plugin


def test_plugins_has_player_in_plugin_and_extensions_menu(gui, monkeypatch):
    plugin = _plugin(gui, monkeypatch=monkeypatch)
    pds = plugin.Plugins()
    PD = importlib.import_module("PLMaker.ui").PluginDescriptor
    assert pds[0].name == "PLMaker" and pds[0].icon == "plugin.png"     # glowny wpis nadal pierwszy
    player = [p for p in pds if getattr(p, "name", "") == "PLMaker Player"]
    def where(p):
        w = p.where
        return list(w) if isinstance(w, (list, tuple)) else [w]

    wheres = [w for p in player for w in where(p)]
    assert PD.WHERE_PLUGINMENU in wheres and PD.WHERE_EXTENSIONSMENU in wheres
    pm = [p for p in player if PD.WHERE_PLUGINMENU in where(p)][0]
    assert pm.icon == "plugin.png" and pm.fnc is plugin.player_main


def test_player_main_calls_open_player(gui, monkeypatch):
    plugin = _plugin(gui, monkeypatch=monkeypatch)
    from PLMaker import ui_player
    calls = []
    monkeypatch.setattr(ui_player, "open_player", lambda session, callback=None: calls.append(session))
    plugin.player_main(gui.session)
    assert calls == [gui.session]


def test_mainmenu_entries_follow_show_in_setup(gui, monkeypatch):
    plugin = _plugin(gui, show_in_setup=False, monkeypatch=monkeypatch)
    assert plugin.menu("mainmenu") == []
    plugin = _plugin(gui, show_in_setup=True, monkeypatch=monkeypatch)
    entries = plugin.menu("mainmenu")
    assert [e[0] for e in entries] == ["PLMaker", "PLMaker Player"]
    assert entries[1][1] is plugin.player_main
    assert plugin.menu("setup") == []


# ------------------------------------------------------------------ §13 Porzadki: inne bukiety IPTV

BQS = [
    {"name": "IPTV Ogólne", "file": "userbouquet.plmaker_live_c1.tv", "channels": 40, "is_iptv_only": True,
     "is_plmaker": True, "has_dvb": False},
    {"name": "BMX Sport", "file": "userbouquet.bouquetmakerxtream_live_sport.tv", "channels": 12,
     "is_iptv_only": True, "is_plmaker": False, "has_dvb": False},
    {"name": "Stara lista", "file": "userbouquet.suls_iptv_prov_kino.tv", "channels": 5, "is_iptv_only": True,
     "is_plmaker": False, "has_dvb": False},
    {"name": "Mieszany", "file": "userbouquet.mix.tv", "channels": 9, "is_iptv_only": True,
     "is_plmaker": False, "has_dvb": True},
    {"name": "Astra 19.2E", "file": "userbouquet.favourites.tv", "channels": 300, "is_iptv_only": False,
     "is_plmaker": False, "has_dvb": True},
]


@pytest.fixture
def backend(monkeypatch):
    from PLMaker import bouquet
    calls = {"list": [], "delete": []}

    def list_all(include_dvb=False):
        calls["list"].append(include_dvb)
        return [dict(b) for b in BQS if include_dvb or b["is_iptv_only"]]

    def delete(files, backup_tag="wszystkie"):
        calls["delete"].append((list(files), backup_tag))
        return "/etc/enigma2/plmaker/backup/20261130-1700-porzadki"

    monkeypatch.setattr(bouquet, "list_all_bouquets", list_all, raising=False)
    monkeypatch.setattr(bouquet, "delete_bouquets", delete, raising=False)
    return calls


def test_foreign_source_guess():
    ui = _ui()
    assert ui.foreign_source("userbouquet.bouquetmakerxtream_live_x.tv") == "BouquetMakerXtream"
    assert ui.foreign_source("userbouquet.suls_iptv_a_b.tv").startswith("e2m3u2bouquet")
    assert ui.foreign_source("userbouquet.jedimakerxtream_p.tv") == "JediMakerXtream"
    assert ui.foreign_source("userbouquet.cos_innego.tv") == "nieznane"


def test_foreign_list_excludes_plmaker_and_dvb(gui, backend):
    ui = _ui()
    items = ui.foreign_bouquets()
    assert [b["file"] for b in items] == ["userbouquet.bouquetmakerxtream_live_sport.tv",
                                          "userbouquet.suls_iptv_prov_kino.tv"]
    assert backend["list"] == [False]
    rows = ui.foreign_rows(items)
    assert not any(r.on for r in rows)
    assert rows[0].count == 12 and "BouquetMakerXtream" in rows[0].tags
    assert "userbouquet.bouquetmakerxtream_live_sport.tv" in rows[0].hint


def _open_cleanup(gui, menu):
    menu._run("foreign")
    scr = gui.session.top()
    ui = _ui()
    assert isinstance(scr, ui.foreign_checklist_class())
    return scr


def test_foreign_flow_delete_selected(gui, backend):
    ui, menu = _menu(gui)
    s = gui.session
    scr = _open_cleanup(gui, menu)
    assert scr.model.selected_count() == 0 and scr.model.total() == 2      # nic nie zaznaczone
    assert _text(scr["key_green"]) == "Usuń zaznaczone"
    assert _text(scr["key_yellow"]) == "Zaznacz wszystkie" and _text(scr["key_blue"]) == "Odznacz wszystkie"
    scr._act_green()                                                       # nic nie zaznaczone -> komunikat
    assert dialog_text(s.top()) == ui.FOREIGN_NONE_SELECTED
    s.answer()
    scr._goto(0)
    scr._act_ok()
    assert scr.model.selected_count() == 1
    scr._act_green()
    prev = s.top()
    assert isinstance(prev, ui.PLMakerPreview)
    text = _text(prev["text"])
    assert "BMX Sport" in text and "12 kanałów" in text and "Stara lista" not in text and "IPTV Ogólne" not in text
    prev.keyApply()
    assert dialog_kind(s.top()) == "MessageBox" and "Usunąć 1 bukiet" in dialog_text(s.top())
    s.answer(True)
    assert backend["delete"] == [(["userbouquet.bouquetmakerxtream_live_sport.tv"], "porzadki")]
    msg = dialog_text(s.top())
    assert "Kopia zapasowa: /etc/enigma2/plmaker/backup/20261130-1700-porzadki" in msg
    s.answer()


def test_foreign_flow_yellow_blue_and_no(gui, backend):
    ui, menu = _menu(gui)
    s = gui.session
    scr = _open_cleanup(gui, menu)
    scr._act_yellow()
    assert scr.model.selected_count() == 2
    scr._act_blue()
    assert scr.model.selected_count() == 0
    scr._act_yellow()
    scr._act_green()
    s.top().keyApply()
    s.answer(False)                                                        # Nie -> nic nie usuwamy
    assert backend["delete"] == []


def test_foreign_flow_cancel_preview(gui, backend):
    ui, menu = _menu(gui)
    scr = _open_cleanup(gui, menu)
    scr._act_yellow()
    scr._act_green()
    gui.session.top().keyCancel()
    assert backend["delete"] == []


def test_foreign_flow_nothing(gui, monkeypatch):
    from PLMaker import bouquet
    monkeypatch.setattr(bouquet, "list_all_bouquets",
                        lambda include_dvb=False: [dict(b) for b in BQS if b["is_plmaker"] or b["has_dvb"]],
                        raising=False)
    monkeypatch.setattr(bouquet, "delete_bouquets", lambda *a, **k: "", raising=False)
    ui, menu = _menu(gui)
    menu._run("foreign")
    assert dialog_text(gui.session.top()) == ui.FOREIGN_NOTHING


def test_foreign_flow_unavailable(gui, monkeypatch):
    from PLMaker import bouquet
    monkeypatch.delattr(bouquet, "delete_bouquets", raising=False)
    ui, menu = _menu(gui)
    menu._run("foreign")
    assert dialog_text(gui.session.top()) == ui.DELETE_UNAVAILABLE


def test_foreign_entry_in_main_menu_and_backups(gui, backend):
    ui, menu = _menu(gui)
    s = gui.session
    assert "foreign" not in [a for _l, a, _d in ui.MAIN_ITEMS]               # nie na pierwszym ekranie
    menu.keyMenu()
    assert any(x[0].startswith("Porządki: inne bukiety IPTV") for x in s.top()["menu"].list)
    s.answer()
    bk = s.open(ui.PLMakerBackups)
    bk.keyMenu()
    s.choose("Porządki: inne bukiety IPTV")
    assert isinstance(s.top(), ui.foreign_checklist_class())


# ------------------------------------------------------------------ audyt ui-2: porzadki w tle i pod blokada

def test_foreign_list_read_in_thread(gui, backend, monkeypatch):
    from PLMaker import compat
    threaded = []
    orig = compat.run_in_thread

    def spy(fn, *a, **k):
        threaded.append(getattr(fn, "__name__", "?"))
        return orig(fn, *a, **k)

    monkeypatch.setattr(compat, "run_in_thread", spy)
    ui, menu = _menu(gui)
    _open_cleanup(gui, menu)
    assert threaded == ["foreign_bouquets"] and backend["list"] == [False]


def test_foreign_list_closed_owner_opens_nothing(gui, backend, monkeypatch):
    from PLMaker import compat
    pending = []
    monkeypatch.setattr(compat, "run_in_thread", lambda fn, *a, **k: pending.append((fn, k)))
    ui = _ui()
    outcome = []
    owner = ui.as_owner(gui.session)
    ui.foreign_cleanup_flow(owner, outcome.append)
    owner._closedFlag = True                                 # ekran zamkniety w trakcie odczytu
    fn, k = pending[0]
    k["on_done"](fn())
    assert outcome == ["cancelled"] and gui.session.top() is None


def test_foreign_delete_under_worker_lock_and_reload_in_on_done(gui, monkeypatch):
    ui = _ui()
    from PLMaker import bouquet, worker
    seen = []

    def delete(files, backup_tag, reload=True):
        seen.append(("delete", worker.get_worker().is_running(), reload))
        return "/etc/enigma2/plmaker/backup/x-porzadki"

    monkeypatch.setattr(bouquet, "list_all_bouquets",
                        lambda include_dvb=False: [dict(b) for b in BQS if include_dvb or b["is_iptv_only"]])
    monkeypatch.setattr(bouquet, "delete_bouquets", delete)
    monkeypatch.setattr(bouquet, "reload_enigma", lambda: seen.append(("reload", worker.get_worker().is_running())))
    ui, menu = _menu(gui)
    s = gui.session
    scr = _open_cleanup(gui, menu)
    scr._act_yellow()
    scr._act_green()
    s.top().keyApply()
    s.answer(True)
    assert seen == [("delete", True, False), ("reload", False)]
    assert "Kopia zapasowa: /etc/enigma2/plmaker/backup/x-porzadki" in dialog_text(s.top())


def test_foreign_delete_busy_worker_does_not_delete(gui, backend):
    ui, menu = _menu(gui)
    from PLMaker import worker
    s = gui.session
    scr = _open_cleanup(gui, menu)
    scr._act_yellow()
    scr._act_green()
    s.top().keyApply()
    w = worker.get_worker()
    w._lock.acquire()                     # aktualizacja ruszyla w trakcie podgladu/pytania
    try:
        s.answer(True)
        assert backend["delete"] == []
        assert "Trwa aktualizacja" in dialog_text(s.top())
    finally:
        w._lock.release()


# ------------------------------------------------------------------ audyt ui-2: kreator, krok 1

LINK_XT = TEST_BASE + "/get.php?username=%s&password=%s&type=m3u_plus" % (TEST_USER, TEST_PASS)


def _wizard_step1(gui, monkeypatch, src=None):
    uw = importlib.import_module("PLMaker.ui_wizard")
    from PLMaker import settings
    monkeypatch.setattr(uw, "_first_link_file", lambda: None)
    if src is not None:
        settings.save_source(src)
    uw.Wizard(gui.session).start()
    scr = gui.session.top()
    assert isinstance(scr, uw.WizardLinkStep)
    return uw, scr


def _openatv_keytext(monkeypatch, uw):
    """Natywne keySelect/keyText z openATV 7.3-8.0: klawiatura z getCurrentValue(), po OK setValue bez porownania."""
    def keyText(self):
        def cb(text=None):
            if text is not None:
                self["config"].getCurrent()[1].value = text
        self.session.openWithCallback(cb, sys.modules["Screens.VirtualKeyBoard"].VirtualKeyBoard,
                                      title="", text=str(self.getCurrentValue()))

    monkeypatch.setattr(uw.ConfigListScreen, "keyText", keyText, raising=False)
    monkeypatch.setattr(uw.ConfigListScreen, "keySelect", keyText, raising=False)


@pytest.mark.parametrize("key", ["keySelect", "keyText"])
def test_wizard_ok_on_link_opens_keyboard_with_real_link(gui, monkeypatch, key):
    from PLMaker import settings
    uw, scr = _wizard_step1(gui, monkeypatch, SourceConfig(link=LINK_XT, name="example.invalid"))
    _openatv_keytext(monkeypatch, uw)
    scr["config"].index = 0
    getattr(scr, key)()
    kb = gui.session.top()
    assert dialog_kind(kb) == "VirtualKeyBoard" and kb.fs_args[1]["text"] == LINK_XT
    gui.session.answer(kb.fs_args[1]["text"])               # OK w klawiaturze bez zmian
    assert scr.source().link == LINK_XT
    assert "***" in scr.getCurrentValue()                    # wyswietlacz LCD dalej zamaskowany
    assert settings.load_source().link == LINK_XT


def test_wizard_ok_on_login_and_password_uses_real_values(gui, monkeypatch):
    uw, scr = _wizard_step1(gui, monkeypatch, SourceConfig(link=TEST_BASE, username=TEST_USER, password=TEST_PASS,
                                                           name="example.invalid"))
    _openatv_keytext(monkeypatch, uw)
    labels = [e[0] for e in scr["config"].list]
    assert labels == ["Link do listy", "Login", "Hasło"]
    scr["config"].index = 1
    scr.keySelect()
    assert gui.session.top().fs_args[1]["text"] == TEST_USER
    gui.session.answer(" %s " % TEST_USER)
    scr["config"].index = 2
    scr.keyText()
    assert gui.session.top().fs_args[1]["text"] == TEST_PASS
    gui.session.answer(TEST_PASS + " ")                     # haslo bez obcinania spacji
    src = scr.source()
    assert (src.username, src.password) == (TEST_USER, TEST_PASS + " ")


def test_wizard_abort_step1_saves_link(gui, monkeypatch):
    from PLMaker import settings
    uw, scr = _wizard_step1(gui, monkeypatch)
    assert settings.load_source().link == ""
    scr._link.value = LINK_XT
    scr._abort()
    assert dialog_text(gui.session.top()) == uw.ABORT_TEXT
    gui.session.answer(True)
    assert settings.load_source().link == LINK_XT
    assert gui.session.top() is None


def test_wizard_abort_step1_without_link_promises_nothing(gui, monkeypatch):
    from PLMaker import settings
    uw, scr = _wizard_step1(gui, monkeypatch)
    scr._link.value = "nie-link"
    scr._abort()
    text = dialog_text(gui.session.top())
    assert "zapamiętany" not in text and text == uw.ABORT_NO_LINK_TEXT
    gui.session.answer(True)
    assert settings.load_source().link == "" and gui.session.top() is None


def test_wizard_abort_step1_save_error_keeps_screen(gui, monkeypatch):
    from PLMaker import settings
    uw, scr = _wizard_step1(gui, monkeypatch)

    def boom(src):
        raise OSError("brak miejsca")

    monkeypatch.setattr(settings, "save_source", boom)
    scr._link.value = LINK_XT
    scr._abort()
    gui.session.answer(True)
    assert "Nie udało się zapisać linku" in dialog_text(gui.session.top())
    gui.session.answer()
    assert gui.session.top() is scr and not scr._busy


# ------------------------------------------------------------------ wersja 2.0.0 i pakiet

def test_version_21():
    """Wydanie 2.1.0: nowsze niz 2.0.x; wersja w control zgodna z __version__."""
    from PLMaker import __version__, updater
    assert __version__ == "2.2.0"
    assert updater.compare_versions(__version__, "2.0.3") == 1
    with open(os.path.join(ROOT, "packaging", "CONTROL", "control"), encoding="utf-8") as f:
        assert re.search(r"(?m)^Version: 2.2.0$", f.read())


def _build_mod():
    spec = importlib.util.spec_from_file_location("build_ipk_20", os.path.join(ROOT, "packaging", "build_ipk.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_ipk_contains_new_modules_and_data():
    mod = _build_mod()
    files = mod.collect_files(PLUGIN_DIR)
    for f in ("player.py", "ui_player.py", "picons.py", "data/picons_pl.json", "plugin.png", "keymap.xml"):
        assert f in files
    assert mod.missing_required(PLUGIN_DIR) == []
    assert not any(f.startswith("test_") or "__pycache__" in f for f in files)


def test_build_ipk_refuses_missing_required(tmp_path):
    mod = _build_mod()
    (tmp_path / "__init__.py").write_text('__version__ = "2.0.0"\n', encoding="utf-8")
    with pytest.raises(SystemExit):
        mod.build_ipk(str(tmp_path), str(tmp_path / "out"))


# ------------------------------------------------------------------ listy 1.2 z ui_lists (S10q, S10f)

def test_open_list_routes_optional_lists(gui, monkeypatch):
    ui = _ui()
    ul = ui._lists()
    owner = ui.as_owner(gui.session)
    seen = []
    monkeypatch.setattr(ul, "open_quality_order", lambda session, cb: seen.append(("q", session)), raising=False)
    ui.open_list(owner, "S10q")
    assert seen == [("q", gui.session)]
    monkeypatch.delattr(ul, "open_foreign", raising=False)
    ui.open_list(owner, "S10f")                                       # brak funkcji -> komunikat, bez wyjatku
    assert dialog_text(gui.session.top()) == ui.DELETE_UNAVAILABLE


def test_account_footer_colors():
    ui = _ui()
    now = 1_800_000_000
    ok, bad = ui.account_footer({"account": {"auth": True, "status": "Active", "exp_date": now + 86400}}, now)
    assert ok.startswith("Konto aktywne do ") and bad == ""
    ok, bad = ui.account_footer({"account": {"auth": True, "status": "Active", "exp_date": now - 86400}}, now)
    assert ok == "" and bad.startswith("Konto wygasło ")
    ok, bad = ui.account_footer({"account": {"auth": True, "status": "Expired", "exp_date": now - 86400}}, now)
    assert ok == "" and bad.startswith("Konto wygasło")
    assert ui.account_footer({}, now) == ("", "")
