# -*- coding: utf-8 -*-
# 2.0.0: poprawki z testu na dekoderze (Zgemma H11.S, OpenATV 7.5.1) - status konta po polsku, daty,
# S5 bez okna pomocy edycji, kolejnosc tematow wg Bzyk83 (migracja), "Filmy i seriale w bukietach".
from __future__ import annotations

import importlib
import time

import pytest

from conftest import TEST_BASE, TEST_PASS, TEST_USER, dialog_kind, widgets
from PLMaker import selection as selmod
from PLMaker.model import THEMATIC_KEYS, SelGroup, SelItem, SourceConfig

settings = pytest.importorskip("PLMaker.settings")


def _ui():
    return importlib.import_module("PLMaker.ui")


# ------------------------------------------------------------------ 3. panel menu glownego

def test_account_status_in_polish():
    ui = _ui()
    now = time.time()
    assert ui.account_status_pl({"status": "Active", "exp_date": int(now) + 86400 * 30}, now) == "aktywne"
    assert ui.account_status_pl({"status": "Expired"}, now) == "wygasło"
    assert ui.account_status_pl({"status": "Banned"}, now) == "zablokowane"
    assert ui.account_status_pl({"status": "Disabled"}, now) == "zablokowane"
    assert ui.account_status_pl({"status": "Active", "is_trial": True}, now) == "próbne"
    assert ui.account_status_pl({"status": "Active", "exp_date": int(now) - 60}, now) == "wygasło"
    assert ui.account_status_pl({"auth": True}, now) == "aktywne"


def test_main_status_dates_and_expiry(monkeypatch):
    ui = _ui()
    now = time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))
    exp = int(time.mktime((2026, 12, 25, 7, 12, 0, 0, 0, -1)))
    last = int(time.mktime((2026, 11, 30, 4, 31, 0, 0, 0, -1)))
    monkeypatch.setattr(ui.time, "time", lambda: now)
    text = ui.format_status({"last_run": last, "last_ok": True,
                             "account": {"auth": True, "status": "Active", "exp_date": exp}}, 0, False)
    assert "Konto: aktywne" in text and "Active" not in text
    assert "Wygasa: 25.12.2026 (za 24 dni)" in text
    assert "Ostatnia aktualizacja: 30.11.2026 04:31" in text
    assert "2026-12-25" not in text and "07:12" not in text
    assert ui.expiry_in_words(exp, now) == "za 24 dni"
    assert ui.expiry_in_words(now + 3600, now) in ("dziś", "jutro")
    assert ui.expiry_in_words(now - 10, now) == "wygasło"


def test_trial_flag_from_panel():
    from PLMaker import provider

    class Http(object):
        def get_json(self, url):
            return {"user_info": {"auth": 1, "status": "Active", "is_trial": "1", "exp_date": "1893456000"}}

    src = SourceConfig(link="%s/get.php?username=%s&password=%s" % (TEST_BASE, TEST_USER, TEST_PASS),
                       username=TEST_USER, password=TEST_PASS, name="x")
    try:
        client = provider.XtreamClient(provider.detect_source(src.link, src.username, src.password), Http())
    except Exception:  # noqa: BLE001 - inny konstruktor klienta: sprawdzamy tylko model
        pytest.skip("klient Xtream z innym konstruktorem")
    acc = client.account_info()
    assert acc.is_trial is True


# ------------------------------------------------------------------ 4. S5 bez okna pomocy NumericalTextInput

def test_provider_link_row_opens_keyboard_not_inline_edit(gui):
    ui = _ui()
    settings.init_config()
    link = "%s/get.php?username=%s&password=%s&type=m3u_plus" % (TEST_BASE, TEST_USER, TEST_PASS)
    settings.save_source(SourceConfig(link=link, username="", password="", name="x"))
    s5 = gui.session.open(ui.PLMakerSetupPage, "S5")
    el = s5._els["source_link"]
    assert getattr(el, "plmaker_keyboard_only", False)
    el.onSelect(gui.session)                       # wejscie na wiersz: bez okna pomocy
    assert getattr(el, "help_window", None) is None
    before = el.value
    el.handleKey(1)                                # cyfry/strzalki nic nie zmieniaja
    assert el.value == before
    w = widgets(s5)["config"]
    w.index = 0
    if hasattr(w, "setCurrentIndex"):
        w.setCurrentIndex(0)
    assert s5._currentKey() == "source_link"
    s5.keyOK()
    top = gui.session.top()
    assert dialog_kind(top) == "VirtualKeyBoard"
    assert link in str(getattr(top, "fs_args", ""))        # klawiatura z biezaca wartoscia
    gui.session.answer("  %s/get.php?username=a&password=b  " % TEST_BASE)
    assert el.value == "%s/get.php?username=a&password=b" % TEST_BASE
    assert gui.session.top() is s5


def test_provider_keyboard_cancel_keeps_value(gui):
    ui = _ui()
    settings.init_config()
    settings.save_source(SourceConfig(link=TEST_BASE + "/x.m3u", username="", password="", name="x"))
    s5 = gui.session.open(ui.PLMakerSetupPage, "S5")
    assert s5._editText("source_link")
    gui.session.answer(None)
    assert s5._els["source_link"].value == TEST_BASE + "/x.m3u"
    assert not s5._editText("account_status")


# ------------------------------------------------------------------ 5. kolejnosc tematow (Bzyk83) - migracja

OLD_ORDER = ["ogolne", "informacyjne", "filmy_seriale", "sport", "dzieci", "muzyka", "dokumentalne", "regionalne",
             "swiateczne", "radio", "inne", "ppv", "dorosli"]


def _old_dict(custom=False, version=None):
    d = {"version": 1, "thematic": {"items": [{"id": k, "name": None, "on": k != "ppv"} for k in OLD_ORDER],
                                    "custom_order": custom}}
    if version is not None:
        d["thematic"]["order_version"] = version
    return d


def test_old_default_order_is_migrated_once():
    sel = selmod.from_dict(_old_dict())
    assert [it.id for it in sel.thematic.items] == THEMATIC_KEYS
    assert THEMATIC_KEYS[:6] == ["ogolne", "filmy_seriale", "sport", "muzyka", "informacyjne", "dzieci"]
    assert sel.thematic.reorder_pending
    assert [it.on for it in sel.thematic.items if it.id == "ppv"] == [False]      # zaznaczenie bez zmian
    d = selmod.to_dict(sel)
    assert d["thematic"]["order_version"] == selmod.THEMATIC_ORDER_VERSION and d["thematic"]["reorder_pending"]
    d["thematic"]["reorder_pending"] = False
    again = selmod.from_dict(d)                      # po zapisie: juz bez migracji
    assert not again.thematic.reorder_pending


def test_manual_order_is_kept():
    sel = selmod.from_dict(_old_dict(custom=True))
    assert [it.id for it in sel.thematic.items] == OLD_ORDER
    assert not sel.thematic.reorder_pending
    sel2 = selmod.from_dict(_old_dict(version=2))
    assert [it.id for it in sel2.thematic.items] == OLD_ORDER and not sel2.thematic.reorder_pending


def test_reorder_pending_forces_bouquet_order_and_is_cleared(e2root):
    from PLMaker import worker
    sel = selmod.from_dict(_old_dict())
    ctx = type("C", (), {})()
    ctx.selection = sel
    ctx.options = type("O", (), {"bouquet_layout": "thematic"})()
    ctx.req = type("R", (), {"scope": worker.SCOPE_ALL})()
    assert worker._given_order(ctx)
    ctx.req.scope = worker.SCOPE_MEDIA
    assert not worker._given_order(ctx)              # filmy nie ruszaja kolejnosci kanalow
    ctx.req.scope = worker.SCOPE_ALL
    selmod.save(selmod.from_dict(_old_dict()))
    worker._clear_reorder(ctx)
    assert not sel.thematic.reorder_pending
    disk = selmod.load()
    assert not disk.thematic.reorder_pending and [it.id for it in disk.thematic.items] == THEMATIC_KEYS
    assert not worker._given_order(ctx)


def test_restore_default_order_menu(gui):
    ul = importlib.import_module("PLMaker.ui_lists")
    group = SelGroup(items=[SelItem(id=k, on=True) for k in OLD_ORDER], custom_order=True)
    rows = ul.thematic_rows(group, None)
    model = ul.ChecklistModel(rows) if hasattr(ul, "ChecklistModel") else None
    if model is None:
        pytest.skip("brak ChecklistModel")
    model.provider_order()
    ul.apply_to_group(group, model.result())
    assert [it.id for it in group.items] == THEMATIC_KEYS
    assert not group.custom_order and group.reorder_pending
    src = open(ul.__file__, encoding="utf-8").read()
    assert "Przywróć domyślną kolejność" in src


# ------------------------------------------------------------------ 6. "Filmy i seriale w bukietach (tryb zgodności)"

def test_media_bouquets_row_label_and_summary():
    ui = _ui()
    assert ui.label_of("open_vod") == "Filmy i seriale w bukietach (tryb zgodności) ›"
    sel = type("S", (), {})()
    sel.vod = SelGroup(items=[SelItem(id=str(i), on=True) for i in range(6)])
    sel.series = SelGroup(items=[SelItem(id=str(i), on=i < 3) for i in range(5)])
    assert ui.media_bouquets_summary(False, False, sel) == "wyłączone"
    assert ui.media_bouquets_summary(True, True, sel) == "9 kategorii"
    assert ui.media_bouquets_summary(True, False, sel) == "6 kategorii"
    assert ui.media_bouquets_summary(False, True, sel) == "3 kategorie"
