# -*- coding: utf-8 -*-
# Poprawki po przegladach PLMaker 1.1.0: watek GUI przy imporcie, odswiezanie wierszy "›", przerywanie testu
# polaczenia, migawka S8a, maskowanie na wyswietlaczu, strzalki przy "Inny…", przyciski kreatora, propozycja
# aktualizacji po zmianach w S3, teksty bez linku.
# Licencja: GPL-2.0-or-later
from __future__ import annotations

import importlib
import json
import threading
import types

import pytest

from conftest import TEST_BASE, TEST_PASS, TEST_USER, dialog_kind, dialog_text, widgets

from PLMaker import compat
from PLMaker.model import SourceConfig

settings = pytest.importorskip("PLMaker.settings")


def _ui():
    return importlib.import_module("PLMaker.ui")


# ------------------------------------------------------------------ import ustawien: config tylko w watku GUI

def test_import_in_thread_does_not_touch_enigma_config(fake_enigma, e2root, tmp_path, monkeypatch):
    settings.init_config()
    exp = json.loads(json.dumps(settings.build_export()))
    exp["settings"]["sort_live"] = "alpha" if settings.get_options().sort_live != "alpha" else "canonical"
    p = tmp_path / "plmaker-config-test.json"
    p.write_text(json.dumps(exp), encoding="utf-8")
    saves = fake_enigma.configfile.saves
    before = settings.section().sort_live.value
    diff = settings.import_config(str(p), False, apply_config=False)
    assert diff["ok"] and diff["applied"]
    assert diff["new_values"] == {"sort_live": exp["settings"]["sort_live"]}
    assert settings.section().sort_live.value == before          # config Enigmy nietkniety w "watku"
    assert fake_enigma.configfile.saves == saves
    settings.apply_config_values(diff["new_values"])               # watek GUI
    assert settings.section().sort_live.value == exp["settings"]["sort_live"]
    assert fake_enigma.configfile.saves == saves + 1


# ------------------------------------------------------------------ wiersze "›": OpenATV keszuje opis w _descr

def test_set_choices_resets_cached_description():
    ui = _ui()

    class El(object):
        _descr = "12 z 40"

        def setChoices(self, choices, default=None):
            self.choices = choices

    el = El()
    ui._set_choices(el, [("v", "15 z 40")], default="v")
    assert el._descr is None and el.choices == [("v", "15 z 40")]


# ------------------------------------------------------------------ wyswietlacz dekodera bez sekretow

def test_summary_value_masks_link_login_password(gui):
    ui = _ui()
    settings.init_config()
    link = "%s/get.php?username=%s&password=%s&type=m3u_plus" % (TEST_BASE, TEST_USER, TEST_PASS)
    settings.save_source(SourceConfig(link=link, username=TEST_USER, password=TEST_PASS, name="x"))
    s5 = gui.session.open(ui.PLMakerSetupPage, "S5")
    w = widgets(s5)["config"]
    seen = []
    for i, entry in enumerate(list(w.list)):
        if len(entry) < 2:
            continue
        w.index = i
        if hasattr(w, "setCurrentIndex"):
            w.setCurrentIndex(i)
        seen.append(s5.getCurrentValue())
    joined = " ".join(seen)
    assert TEST_PASS not in joined and TEST_USER not in joined
    assert any("password=" in v and "***" in v for v in seen), seen
    # wiersze login/haslo (gdy link to sam adres panelu)
    el = s5._els.get("source_password")
    if el is not None:
        w.list = [("Hasło", el)]
        w.index = 0
        if hasattr(w, "setCurrentIndex"):
            w.setCurrentIndex(0)
        assert s5.getCurrentValue() == "***"


# ------------------------------------------------------------------ S5: EXIT przerywa test polaczenia

def test_exit_aborts_connection_test(gui, monkeypatch):
    ui = _ui()
    settings.init_config()
    s5 = gui.session.open(ui.PLMakerSetupPage, "S5")
    started = {}

    def fake_run(fn, *args, on_done=None, on_error=None, **kw):
        started["cancel"] = kw.get("cancel")
        started["on_done"] = on_done                       # wynik "przyjdzie" pozniej

    monkeypatch.setattr(compat, "run_in_thread", fake_run)
    s5._els["source_link"].value = TEST_BASE
    s5._test()
    assert s5._busy and isinstance(started["cancel"], threading.Event)
    s5.keyCancel()                                          # EXIT w trakcie testu
    assert started["cancel"].is_set() and not s5._busy
    assert gui.session.top() is not s5 or dialog_kind(gui.session.top()) is None
    started["on_done"]({"ok": True, "text": "Połączenie działa."})   # spozniony wynik - ignorowany
    assert not gui.session.opened("MessageBox") or "Połączenie działa" not in dialog_text(gui.session.top() or s5)


def test_connection_test_passes_cancel_to_http(monkeypatch):
    ui = _ui()
    from PLMaker import provider
    seen = {}

    class Http(object):
        def __init__(self, options, cancel=None):
            seen["cancel"] = cancel

    class Client(object):
        def __init__(self, si, http):
            raise RuntimeError("stop")

    monkeypatch.setattr(provider, "HttpClient", Http)
    monkeypatch.setattr(provider, "XtreamClient", Client)
    ev = threading.Event()
    src = SourceConfig(link="%s/get.php?username=%s&password=%s" % (TEST_BASE, TEST_USER, TEST_PASS), name="x")
    res = ui.connection_test(src, settings.get_options(), cancel=ev)
    assert res["ok"] is False and seen["cancel"] is ev


# ------------------------------------------------------------------ S8a: migawka tylko dla zapisanych kluczy

def test_s8a_does_not_mark_unsaved_epg_enabled_as_saved(gui):
    ui = _ui()
    settings.init_config()
    s8 = gui.session.open(ui.PLMakerSetupPage, "S8")
    el = s8._els["epg_enabled"]
    el.value = not el.value                                  # zmiana bez zapisu
    s8._listClosed("S8a", types.SimpleNamespace(extra={}))
    assert s8._changed()                                     # EXIT nadal zapyta o zapis
    s8._listClosed("S8a", types.SimpleNamespace(extra={"epg_off": True}))
    assert not s8._changed()


# ------------------------------------------------------------------ "Gdzie zapisywać logo": strzalki pomijaja "Inny…"

def test_arrows_skip_other_dir(gui):
    ui = _ui()
    settings.init_config()
    s13 = None
    for page in ui.PAGE_IDS:
        if any(r[0] == "picons_path" for r in ui.page_rows(page)):
            s13 = gui.session.open(ui.PLMakerSetupPage, page)
            break
    if s13 is None:
        pytest.skip("brak wiersza picons_path")
    opened = len(gui.session.history)
    el = s13._els["picons_path"]
    s13._currentKey = lambda: "picons_path"
    first = el.choices[0][0]
    el.value = ui.OTHER_DIR
    s13._piconArrow = "right"
    s13._entryChanged()
    assert el.value == first and len(gui.session.history) == opened       # bez LocationBox
    s13._piconArrow = None
    el.value = ui.OTHER_DIR
    s13._entryChanged()                                                   # OK/MENU -> LocationBox
    assert len(gui.session.history) == opened + 1


# ------------------------------------------------------------------ zamkniecie po zapisie w tle, gdy na wierzchu dialog

def test_close_after_background_save_waits_for_dialog(gui):
    ui = _ui()
    settings.init_config()
    s5 = gui.session.open(ui.PLMakerSetupPage, "S5")
    s5._message("test", "info")
    box = gui.session.top()
    assert box is not s5
    s5._sourceSaved()                                       # callback watku: nad ekranem jest MessageBox
    assert s5 in [e[0] for e in gui.session.stack]          # bez AssertionError, ekran czeka
    gui.session.answer(True)
    for fn in list(s5.onExecBegin):
        fn()
    gui.session.run_timers()
    assert s5 not in [e[0] for e in gui.session.stack]


# ------------------------------------------------------------------ kreator: Wstecz/Dalej i EXIT = przerwac?

def test_wizard_checklist_buttons_and_exit(gui):
    ul = importlib.import_module("PLMaker.ui_lists")
    rows = [ul.Row(id="1", label="A", on=True)]
    got = []
    scr = gui.session.openWithCallback(lambda *r: got.append(r), ul.PLMakerChecklist, "regional", "t", rows,
                                       None, None, False, False, None, None, wizard_abort="Przerwać konfigurację?")
    assert widgets(scr)["key_red"].text == "Wstecz" and widgets(scr)["key_green"].text == "Dalej"
    scr._act_cancel()
    assert dialog_kind(gui.session.top()) == "MessageBox" and "Przerwać" in dialog_text(gui.session.top())
    gui.session.answer(True)
    assert got == [("abort",)]


# ------------------------------------------------------------------ S2: zmiany zapisane w S3 -> propozycja aktualizacji

def test_parent_offers_update_after_child_saved(gui):
    ul = importlib.import_module("PLMaker.ui_lists")
    rows = [ul.Row(id="1", label="A", on=True)]
    got = []
    scr = gui.session.openWithCallback(lambda *r: got.append(r), ul.PLMakerChecklist, "live", "t", rows,
                                       None, None, True, True, None, None, ask_update=True)
    scr.markChildSaved()
    scr._act_cancel()
    assert dialog_kind(gui.session.top()) == "MessageBox"
    gui.session.answer(True)
    (res,) = got[0]
    assert res.update_now is True and res.extra.get("children_only")


# ------------------------------------------------------------------ menu glowne bez linku

def test_no_link_hint_only_on_items_that_open_wizard():
    ui = _ui()
    assert set(ui.NEEDS_LINK) >= {"update", "bouquets"}
    src = open(ui.__file__, encoding="utf-8").read()
    assert "not has_link and action in NEEDS_LINK" in src


def test_wizard_step1_has_descriptions():
    for key in ("link", "username", "password"):
        assert settings.description(key)
    assert "Żółty" not in settings.description("link")


def test_dup_scope_description_explains_effect():
    d = settings.description("dup_scope")
    assert "nie powstanie" in d and "W każdym bukiecie" in d


def test_warning_colour_only_on_advanced():
    ui = _ui()
    assert "ffb000" in ui._SETTINGS_TOP_FHD
    assert "ffb000" not in ui._SETTINGS_TOP_PLAIN_FHD
    wiz = importlib.import_module("PLMaker.ui_wizard")
    assert "ffb000" not in wiz.WizardLinkStep.SKIN_FHD


# ------------------------------------------------------------------ keymap: bez wczytanego kontekstu - konteksty Enigmy

def test_action_map_falls_back_when_context_not_loaded(gui, monkeypatch):
    ui = _ui()
    ul = importlib.import_module("PLMaker.ui_lists")
    monkeypatch.setattr(ul, "keymap_ready", lambda: False)
    assert ui.has_keymap() is False
    am = ui.action_map({"cancel": lambda: None}, setup=True)
    contexts = getattr(am, "contexts", None) or (getattr(am, "fs_args", ((), {}))[0] or [None])[0]
    assert "PLMakerActions" not in (contexts or [])
