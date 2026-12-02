# -*- coding: utf-8 -*-
# Testy UI 1.1.2 (UX_SPEC §13a, §14.2, §15): „Usuń wszystkie bukiety…”, pytanie przy pierwszym uruchomieniu,
# pelne listy tematow/kategorii, miasta TVP3 z danych dostawcy, ucinanie tekstow, licznik i powody w podgladzie.
import importlib
import os
import sys
import types

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.normpath(os.path.join(HERE, "..", "src"))
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from conftest import dialog_kind, dialog_text  # noqa: E402
from PLMaker import model, skin_fhd, ui_lists  # noqa: E402
from PLMaker.ui_lists import Row  # noqa: E402


def _ui():
    return importlib.import_module("PLMaker.ui")


class _Session(object):
    def __init__(self):
        self.opened = []
        self.current_dialog = None

    def openWithCallback(self, cb, cls, *args, **kwargs):
        self.opened.append((cb, cls, args, kwargs))


# ------------------------------------------------------------------ §15.1 wszystkie tematy i kategorie

def test_thematic_list_shows_all_13_topics_even_adult_skip():
    from PLMaker import selection
    group = selection.default_thematic()
    for it in group.items:
        it.on = it.id != "dorosli"                      # 12 z 13 w ustawieniach
    opts = types.SimpleNamespace(bouquet_prefix="", adult_mode="skip")
    rows = ui_lists.thematic_rows(group, opts)
    assert len(rows) == len(model.THEMATIC_KEYS) == 13
    assert sum(1 for r in rows if r.on) == 12
    adult = [r for r in rows if r.id == "dorosli"][0]
    assert adult.on is False and adult.gray and ui_lists.ADULT_OFF_TAG in adult.tags
    assert selection.count_summary(group) == "12 z 13"
    model_ = ui_lists.ChecklistModel(rows)
    assert (model_.selected_count(), model_.total()) == (12, 13)    # lista = podsumowanie


def test_category_rows_keep_adult_category_when_skipped():
    items = [model.SelItem(id="1", provider_name="PL| INFORMACYJNE", on=True),
             model.SelItem(id="2", provider_name="PL| XXX ADULT 18+", on=False)]
    group = model.SelGroup(items=items, known=["1", "2"])
    rows = ui_lists.category_rows(group, "live", types.SimpleNamespace(bouquet_prefix="", adult_mode="skip",
                                                                       dup_scope="once"))
    assert [r.id for r in rows] == ["1", "2"]
    if "18+" in rows[1].tags:                          # gdy cleaner rozpoznaje kategorie 18+
        assert rows[1].gray and ui_lists.ADULT_OFF_TAG in rows[1].tags


def test_prefix_toggle_off_hides_prefix():
    on = types.SimpleNamespace(bouquet_prefix="IPTV", bouquet_prefix_on=True)
    off = types.SimpleNamespace(bouquet_prefix="IPTV", bouquet_prefix_on=False)
    legacy = types.SimpleNamespace(bouquet_prefix="IPTV")
    assert ui_lists.bouquet_prefix(on) == "IPTV" and ui_lists.bouquet_prefix(legacy) == "IPTV"
    assert ui_lists.bouquet_prefix(off) == ""


# ------------------------------------------------------------------ §15.2 miasta TVP3 od dostawcy

def _index_with(names):
    return {"channels": [{"key": "k%d" % i, "cat": "5", "name": n, "raw": n, "kept": True,
                          "city": "rzeszow" if "RZESZ" in n.upper() else ""} for i, n in enumerate(names)],
            "categories": {}}


def test_city_rows_add_provider_cities(monkeypatch):
    from PLMaker import cleaner
    monkeypatch.setattr(cleaner, "tvp3_cities",
                        lambda names: [("rzeszow", "Rzeszów"), ("elblag", "Elbląg"), ("bad key", "x")],
                        raising=False)
    idx = _index_with(["PL TVP3 RZESZOW", "PL TVP3 ELBLAG"])
    rows = ui_lists.city_rows(None, idx)                 # nowa instalacja: wszystkie zaznaczone
    ids = [r.id for r in rows]
    assert ids[:16] == [k for k, _l in model.REGIONAL_CITIES] and ids[16:] == ["elblag"]
    assert all(r.on for r in rows)
    assert rows[16].label == "Elbląg" and not rows[16].gray
    # tylko Rzeszow wybrany -> nowe miasto odznaczone
    rows2 = ui_lists.city_rows(["rzeszow"], idx)
    assert [r.id for r in rows2 if r.on] == ["rzeszow"]
    res = ui_lists.ChecklistResult(rows=rows)
    keys = ui_lists.cities_from_result(res)
    assert keys[-1] == "elblag" and len(keys) == 17


def test_city_rows_without_backend_function(monkeypatch):
    from PLMaker import cleaner
    monkeypatch.delattr(cleaner, "tvp3_cities", raising=False)
    assert len(ui_lists.city_rows(None, None)) == 16


def test_selection_keeps_provider_city_keys():
    from PLMaker import selection
    sel = selection.default_selection()
    sel.regional = ["elblag", "rzeszow", "Zle Miasto", "rzeszow"]
    back = selection.from_dict(selection.to_dict(sel))
    assert back.regional == ["rzeszow", "elblag"]
    assert ui_lists.cities_tag(back.regional) == "miasta: 2 z 16"
    assert ui_lists.cities_tag(list(model.REGIONAL_KEYS) + ["elblag"]) == "miasta: 17 z 17"


# ------------------------------------------------------------------ §15.3 ucinane teksty

def test_ellipsize():
    short, cut = skin_fhd.ellipsize("TVN", 500, 28)
    assert (short, cut) == ("TVN", False)
    text = "Bardzo długi opis źródła programu telewizyjnego, który na pewno się nie zmieści"
    out, cut = skin_fhd.ellipsize(text, 300, 28)
    assert cut and out.endswith("…") and len(out) < len(text)
    assert skin_fhd.text_width(out, 28) <= 300


def test_long_row_is_clipped_and_full_text_in_description():
    long_name = "PL| " + "BARDZO DŁUGA NAZWA KATEGORII DOSTAWCY " * 4
    rows = [Row(id="1", label=long_name, on=True, right="ostatnio pasuje: 120 kanałów"),
            Row(id="2", label="Krótka", on=False)]
    s = _Session()
    scr = ui_lists.PLMakerChecklist(s, "epg_sources", "Źródła", rows, None, None, False, False, None, None,
                                    ask_update=False)
    scr._entries()
    assert "1" in scr._clipped and "2" not in scr._clipped
    scr._goto(0)
    desc = scr["description"].getText()
    assert long_name.strip() in desc and "ostatnio pasuje" in desc
    scr._goto(1)
    assert long_name.strip() not in scr["description"].getText()


def test_build_row_entry_reserves_scrollbar_and_reports_clip():
    cut = []
    ui_lists.build_row_entry(("x",), True, "A" * 200, ["tag"], None, 1100, 45, 1.0, tag_width=100, clipped=cut)
    assert cut == [True]
    cut = []
    ui_lists.build_row_entry(("x",), True, "TVN", [], None, 1100, 45, 1.0, clipped=cut)
    assert cut == []
    assert ui_lists.tag_column_width(["", "krótki"], 700) < 200
    assert ui_lists.tag_column_width(["x" * 500], 380) == 380


def test_skin_description_has_two_lines_and_scrollbar_width():
    import xml.etree.ElementTree as ET
    for name in skin_fhd.SKIN_NAMES:
        root = ET.fromstring(skin_fhd._VARIANTS[name][0])
        desc = [w for w in root.iter("widget") if w.get("name") == "description"][0]
        h = int(desc.get("size").split(",")[1])
        y = int(desc.get("position").split(",")[1])
        assert h >= 70 and y + h <= skin_fhd.BTN_Y
        lst = [w for w in root.iter("widget") if w.get("name") == "list"][0]
        assert lst.get("scrollbarWidth") == str(skin_fhd.SCROLLBAR_W)


# ------------------------------------------------------------------ §14.9 licznik, §13a powody w podgladzie

def test_channels_counter(gui):
    ui = _ui()
    assert ui.channels_counter({"live_in": 732}) == "Kanały w wybranych kategoriach: 732"
    assert ui.channels_counter({"live_in": 732, "live_total": 1003}) == \
        "Kanały w wybranych kategoriach: 732 z 1003 u dostawcy"
    assert ui.channels_counter({"live_selected": 700, "live_in": 1003, "live_total": 1003}) == \
        "Kanały w wybranych kategoriach: 700 z 1003 u dostawcy"
    assert ui.channels_counter({}) == ""


def test_preview_shows_excluded_reasons_from_attr_and_stats(gui, monkeypatch):
    ui = _ui()
    from PLMaker import cleaner
    monkeypatch.setattr(cleaner, "EXCLUDED_REASON_LABELS", {"dup_other": "ten sam kanał w innym bukiecie"},
                        raising=False)
    res = types.SimpleNamespace(ok=True, stats={"live_in": 1003, "live_kept": 600}, plans=[], warnings=[],
                                excluded_reasons={"dup_other": 300, "adult": 0, "markers": 20, "nowy_powod": 3})
    text = ui.format_result(res, preview=True)
    assert ui.EXCLUDED_HEAD in text
    assert "ten sam kanał w innym bukiecie: 300" in text and "nagłówki dostawcy: 20" in text
    assert "nowy_powod: 3" in text and "18+" not in text                  # zera pomijane
    res2 = types.SimpleNamespace(ok=True, stats={"live_in": 10, "excluded_reasons": {"city": 4}}, plans=[],
                                 warnings=[])
    assert "TVP3 miast spoza wyboru: 4" in ui.format_result(res2, preview=True)
    assert ui.EXCLUDED_HEAD not in ui.format_result(res2)                 # tylko w podgladzie
    assert "Kanały u dostawcy" not in ui.format_result(res2)


# ------------------------------------------------------------------ §13a „Usuń wszystkie bukiety…”

BQS = [
    {"name": "IPTV Ogólne", "file": "userbouquet.plmaker_live_c1.tv", "channels": 40, "is_iptv_only": True,
     "is_plmaker": True},
    {"name": "BMX Sport", "file": "userbouquet.bmx_sport.tv", "channels": 12, "is_iptv_only": True,
     "is_plmaker": False},
    {"name": "Astra 19.2E", "file": "userbouquet.favourites.tv", "channels": 300, "is_iptv_only": False,
     "is_plmaker": False},
]


@pytest.fixture
def backend(monkeypatch):
    from PLMaker import bouquet, picons
    calls = {"list": [], "delete": [], "picons": 0}

    def list_all(include_dvb=False):
        calls["list"].append(include_dvb)
        return [dict(b) for b in BQS if include_dvb or b["is_iptv_only"]]

    def delete(files, backup_tag):
        calls["delete"].append((list(files), backup_tag))
        return "/etc/enigma2/plmaker/backup/20261130-1600-wszystkie"

    def remove_own(options):
        calls["picons"] += 1
        return 7

    monkeypatch.setattr(bouquet, "list_all_bouquets", list_all, raising=False)
    monkeypatch.setattr(bouquet, "delete_bouquets", delete, raising=False)
    monkeypatch.setattr(picons, "remove_own", remove_own)
    return calls


def _menu(gui):
    ui = _ui()
    return ui, gui.session.open(ui.PLMakerMainMenu)


def test_main_menu_item_below_remove(gui):
    ui = _ui()
    actions = [a for _l, a, _d in ui.MORE_ITEMS]                    # 2.0: w "Więcej opcji ›"
    assert actions[actions.index("remove") + 1] == "remove_all"
    label = [l for l, a, _d in ui.MORE_ITEMS if a == "remove_all"][0]
    assert label == "Usuń wszystkie bukiety…"


def test_delete_all_iptv_scope(gui, backend):
    ui, menu = _menu(gui)
    s = gui.session
    menu._run("remove_all")
    assert dialog_kind(s.top()) == "ChoiceBox"
    s.choose("Wszystkie bukiety IPTV")
    prev = s.top()
    assert isinstance(prev, ui.PLMakerPreview)
    text = prev["text"].getText() if hasattr(prev["text"], "getText") else prev["text"].text
    assert "IPTV Ogólne" in text and "BMX Sport" in text and "Astra" not in text and "40 kanałów" in text
    assert prev["key_green"].text == "Usuń"
    prev.keyApply()
    assert dialog_kind(s.top()) == "MessageBox" and "Usunąć 2 bukiety?" in dialog_text(s.top())
    s.answer(True)
    assert backend["delete"] == [(["userbouquet.plmaker_live_c1.tv", "userbouquet.bmx_sport.tv"], "wszystkie")]
    assert "picony" in dialog_text(s.top())
    s.answer(True)
    assert backend["picons"] == 1
    msg = dialog_text(s.top())
    assert "Kopia zapasowa: /etc/enigma2/plmaker/backup/20261130-1600-wszystkie" in msg and "logo kanałów: 7" in msg
    s.answer()


def test_delete_all_dvb_needs_two_confirmations(gui, backend):
    ui, menu = _menu(gui)
    s = gui.session
    menu._run("remove_all")
    s.choose("Wszystkie bukiety, także")
    assert dialog_text(s.top()).startswith("Uwaga:")
    s.answer(True)
    assert "Na pewno" in dialog_text(s.top())
    s.answer(False)                                   # drugie Nie = nic nie usuwamy
    assert backend["delete"] == [] and backend["list"] == []
    menu._run("remove_all")
    s.choose("Wszystkie bukiety, także")
    s.answer(True)
    s.answer(True)
    prev = s.top()
    assert isinstance(prev, ui.PLMakerPreview) and backend["list"] == [True]
    prev.keyCancel()
    assert backend["delete"] == []


def test_delete_all_unavailable_without_backend(gui, monkeypatch):
    from PLMaker import bouquet
    monkeypatch.delattr(bouquet, "list_all_bouquets", raising=False)
    ui, menu = _menu(gui)
    menu._run("remove_all")
    assert dialog_text(gui.session.top()) == ui.DELETE_UNAVAILABLE


# ------------------------------------------------------------------ §14.2 pierwsze uruchomienie

def test_first_run_question_no_then_continue(gui, backend, monkeypatch):
    ui = _ui()
    from PLMaker import bouquet, settings
    monkeypatch.setattr(bouquet, "list_all_bouquets",
                        lambda include_dvb=False: [dict(b) for b in BQS if not b["is_plmaker"]], raising=False)
    owner = ui.as_owner(gui.session)
    ran = []
    ui.ask_first_run_bouquets(owner, lambda: ran.append(1))
    box = gui.session.top()
    assert dialog_kind(box) == "ChoiceBox"
    assert "Usunąć wszystkie bukiety przed dodaniem bukietów" in dialog_text(box)
    gui.session.choose("Nie, dodaj poniżej")
    assert ran == [1] and settings.load_state().get(ui.FIRST_RUN_KEY) is True
    ui.ask_first_run_bouquets(owner, lambda: ran.append(2))       # drugi raz bez pytania
    assert ran == [1, 2]


def test_first_run_yes_runs_delete_flow_then_continues(gui, backend, monkeypatch):
    ui = _ui()
    from PLMaker import bouquet
    monkeypatch.setattr(bouquet, "list_all_bouquets",
                        lambda include_dvb=False: [dict(b) for b in BQS if not b["is_plmaker"]
                                                   and (include_dvb or b["is_iptv_only"])], raising=False)
    owner = ui.as_owner(gui.session)
    ran = []
    ui.ask_first_run_bouquets(owner, lambda: ran.append(1))
    s = gui.session
    s.choose("Tak, usuń wszystkie")
    s.choose("Wszystkie bukiety IPTV")
    s.top().keyApply()
    s.answer(True)
    assert backend["delete"] and backend["delete"][0][0] == ["userbouquet.bmx_sport.tv"]
    assert "picony" not in dialog_text(s.top())                    # w pierwszym uruchomieniu bez pytania o logo
    s.answer()
    assert ran == [1]


def _write_index(*names):
    from PLMaker import compat
    with open(os.path.join(compat.path(compat.ETC_E2), "bouquets.tv"), "w", encoding="utf-8", newline="\n") as f:
        f.write("#NAME User - bouquets (TV)\n")
        for n in names:
            f.write('#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "%s" ORDER BY bouquet\n' % n)


def test_first_run_skipped_when_plmaker_bouquets_exist(gui, backend):
    ui = _ui()
    _write_index("userbouquet.plmaker_live_c1.tv", "userbouquet.favourites.tv")
    ran = []
    ui.ask_first_run_bouquets(ui.as_owner(gui.session), lambda: ran.append(1))
    assert ran == [1] and not gui.session.opened("ChoiceBox")


def test_first_run_pending_reads_only_indexes_and_saves_flag(gui, monkeypatch):
    """Audyt ui-1: przy bukietach PLMakera flaga sie zapisuje, a pliki bukietow nie sa parsowane (watek GUI)."""
    ui = _ui()
    from PLMaker import bouquet, settings
    calls = []
    monkeypatch.setattr(bouquet, "_bouquet_info", lambda *a, **k: calls.append(a))
    _write_index("userbouquet.plmaker_live_c1.tv", "userbouquet.inny.tv")
    assert ui.first_run_pending() is False
    assert calls == [] and settings.load_state().get(ui.FIRST_RUN_KEY) is True
    monkeypatch.setattr(bouquet, "_read", lambda p: (_ for _ in ()).throw(AssertionError("czyta indeks")))
    assert ui.first_run_pending() is False                         # flaga - nawet indeksy nieczytane


def test_first_run_pending_other_bouquets_only(gui, monkeypatch):
    ui = _ui()
    from PLMaker import bouquet, settings
    calls = []
    monkeypatch.setattr(bouquet, "_bouquet_info", lambda *a, **k: calls.append(a))
    _write_index("userbouquet.inny.tv")
    assert ui.first_run_pending() is True
    assert calls == [] and not settings.load_state().get(ui.FIRST_RUN_KEY)
    _write_index()
    assert ui.first_run_pending() is False


# ------------------------------------------------------------------ audyt ui-1: usuwanie pod blokada workera

def test_delete_all_runs_under_worker_lock_and_reloads_in_on_done(gui, monkeypatch):
    ui = _ui()
    from PLMaker import bouquet, worker
    seen = []

    def delete(files, backup_tag, reload=True):
        seen.append(("delete", worker.get_worker().is_running(), reload))
        return "/etc/enigma2/plmaker/backup/x-wszystkie"

    monkeypatch.setattr(bouquet, "list_all_bouquets",
                        lambda include_dvb=False: [dict(b) for b in BQS if include_dvb or b["is_iptv_only"]])
    monkeypatch.setattr(bouquet, "delete_bouquets", delete)
    monkeypatch.setattr(bouquet, "reload_enigma",
                        lambda: seen.append(("reload", worker.get_worker().is_running())))
    ui, menu = _menu(gui)
    s = gui.session
    menu._run("remove_all")
    s.choose("Wszystkie bukiety IPTV")
    s.top().keyApply()
    s.answer(True)
    # blokada wzieta w trakcie usuwania, bez reloadBouquets w watku tla; przeladowanie dopiero w on_done
    assert seen == [("delete", True, False), ("reload", False)]
    assert not worker.get_worker().is_running()


def test_delete_all_busy_worker_does_not_delete(gui, backend):
    ui, menu = _menu(gui)
    from PLMaker import worker
    s = gui.session
    menu._run("remove_all")
    s.choose("Wszystkie bukiety IPTV")
    s.top().keyApply()
    w = worker.get_worker()
    w._lock.acquire()                     # aktualizacja ruszyla w trakcie podgladu/pytania
    try:
        s.answer(True)
        assert backend["delete"] == []
        assert "Trwa aktualizacja" in dialog_text(s.top())
    finally:
        w._lock.release()


def test_first_run_yes_then_update_can_start(gui, backend, monkeypatch):
    ui = _ui()
    from PLMaker import bouquet, worker
    monkeypatch.setattr(bouquet, "list_all_bouquets",
                        lambda include_dvb=False: [dict(b) for b in BQS if not b["is_plmaker"]
                                                   and (include_dvb or b["is_iptv_only"])], raising=False)
    running = []
    ui.ask_first_run_bouquets(ui.as_owner(gui.session), lambda: running.append(worker.get_worker().is_running()))
    s = gui.session
    s.choose("Tak, usuń wszystkie")
    s.choose("Wszystkie bukiety IPTV")
    s.top().keyApply()
    s.answer(True)
    s.answer()
    assert backend["delete"] and running == [False]                # blokada zwolniona przed then()


def test_delete_all_list_read_in_thread(gui, backend, monkeypatch):
    ui = _ui()
    from PLMaker import compat
    threaded = []
    orig = compat.run_in_thread

    def spy(fn, *a, **k):
        threaded.append(getattr(fn, "__name__", "?"))
        return orig(fn, *a, **k)

    monkeypatch.setattr(compat, "run_in_thread", spy)
    ui, menu = _menu(gui)
    menu._run("remove_all")
    gui.session.choose("Wszystkie bukiety IPTV")
    assert "list_bouquets_for" in threaded and isinstance(gui.session.top(), ui.PLMakerPreview)
