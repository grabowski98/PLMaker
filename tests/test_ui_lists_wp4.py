# -*- coding: utf-8 -*-
# Testy WP4 (UX_SPEC 1.1): listy z kratkami, wybor kanalow, reczne EPG, keymap.xml, skiny list.
# T20-T22 (+ INFO kanalu z powodem wyboru wersji, sekcja 11.5 / T29). Dane syntetyczne.
import importlib.util
import os
import sys
import types
import xml.etree.ElementTree as ET

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.normpath(os.path.join(HERE, "..", "src"))
PLUGIN_DIR = os.path.join(SRC, "PLMaker")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PLMaker import skin_fhd, ui_lists  # noqa: E402
from PLMaker.ui_lists import (ChecklistModel, PickerChannel, PickerModel, Row,  # noqa: E402
                              apply_channel_rows, apply_to_group)


# ------------------------------------------------------------------ atrapy

class FakeSession(object):
    def __init__(self):
        self.opened = []
        self.current_dialog = None

    def openWithCallback(self, cb, cls, *args, **kwargs):
        self.opened.append((cb, cls, args, kwargs))

    def open(self, cls, *args, **kwargs):
        self.opened.append((None, cls, args, kwargs))

    def last(self):
        return self.opened[-1]

    def answer(self, value):
        cb, _cls, _a, _k = self.opened.pop()
        cb(value)


def _choose(session, key):
    """Odpowiedz w ChoiceBox wybierajac pozycje o kluczu `key`."""
    _cb, _cls, _a, kw = session.last()
    items = dict((k, label) for label, k in kw["list"])
    assert key in items, (key, kw["list"])
    session.answer((items[key], key))


def _group(items):
    try:
        from PLMaker.model import SelGroup
        return SelGroup(items=items, known=[it.id for it in items])
    except Exception:
        return types.SimpleNamespace(items=items, known=[it.id for it in items], custom_order=False)


def _item(cid, name, on=False, new=False):
    try:
        from PLMaker.model import SelItem
        return SelItem(id=cid, provider_name=name, on=on, new=new)
    except Exception:
        return types.SimpleNamespace(id=cid, provider_name=name, name=None, on=on, new=new, missing_since=None,
                                     sig=[])


def _rows():
    return [Row(id="1", label="SPORT 1"), Row(id="2", label="SPORT 2", on=True), Row(id="3", label="NEWS"),
            Row(id="4", label="KIDS", on=True), Row(id="5", label="SPORTOWE EXTRA")]


def _checklist(rows, **kw):
    s = FakeSession()
    kw.setdefault("ask_update", False)
    scr = ui_lists.PLMakerChecklist(s, "live", "Bukiety", rows, None, None, True, True, None, None, **kw)
    return s, scr


# ------------------------------------------------------------------ T20

def test_t20_model_yellow_blue_only_visible():
    m = ChecklistModel(_rows())
    m.set_query("sport")
    assert [r.id for r in m.visible()] == ["1", "2", "5"]
    m.set_all(True)
    assert {r.id: r.on for r in m.rows} == {"1": True, "2": True, "3": False, "4": True, "5": True}
    m.set_all(False)
    assert {r.id: r.on for r in m.rows} == {"1": False, "2": False, "3": False, "4": True, "5": False}
    m.set_query("")
    m.set_all(True)
    assert all(r.on for r in m.rows)


def test_t20_screen_search_and_colour_keys():
    s, scr = _checklist(_rows())
    assert scr["key_yellow"].getText() == "Zaznacz wszystkie"
    scr._act_text()                                    # TEXT -> klawiatura
    assert s.last()[1] is ui_lists.VirtualKeyBoard
    s.answer("sport")
    assert "Szukaj: sport" in scr.title
    assert scr["key_yellow"].getText() == "Zaznacz widoczne"
    assert scr["key_blue"].getText() == "Odznacz widoczne"
    scr._act_yellow()
    assert [r.on for r in scr.model.rows] == [True, True, False, True, True]
    scr._act_blue()
    assert [r.on for r in scr.model.rows] == [False, False, False, True, False]
    scr._act_menu()                                    # MENU -> Szukaj… z pustym tekstem = wszystko
    _choose(s, "search")
    s.answer("")
    assert scr.model.visible_count() == 5 and "Szukaj" not in scr.title


def test_t20_locked_and_confirm_rows():
    rows = [Row(id="a", label="A"), Row(id="p", label="Od dostawcy", confirm_on="Włączyć?"),
            Row(id="m3u", label="Z", locked=True)]
    s, scr = _checklist(rows)
    scr._act_yellow()
    assert [r.on for r in scr.model.rows] == [True, False, False]
    assert s.last()[2][0] == "Włączyć?"               # pytanie przed zaznaczeniem
    s.answer(True)
    assert [r.on for r in scr.model.rows] == [True, True, False]
    scr._goto(2)
    scr._act_ok()                                      # zablokowany wiersz sie nie zmienia
    assert scr.model.rows[2].on is False


# ------------------------------------------------------------------ T21

def test_t21_move_rename_restore_into_selection():
    items = [_item("10", "PL| OGÓLNOTEMATYCZNE HD/RAW", on=True, new=True),
             _item("11", "PL| INFORMACYJNE HD/RAW", on=True),
             _item("12", "PL| SPORTOWE HD/RAW", on=True)]
    group = _group(items)
    rows = ui_lists.category_rows(group, "vod", types.SimpleNamespace(bouquet_prefix="", adult_mode="skip"))
    assert [r.label for r in rows] == ["OGÓLNOTEMATYCZNE HD/RAW", "INFORMACYJNE HD/RAW", "SPORTOWE HD/RAW"]
    assert "NOWA" in rows[0].tags
    saved = []
    s, scr = _checklist(rows, on_save=lambda res: (apply_to_group(group, res), saved.append(res))[-1] and None)

    # przesun SPORTOWE na poczatek
    scr._goto(2)
    scr._act_menu()
    _choose(s, "move")
    assert scr.title.startswith("Przesuwanie")
    scr._act_green()                                   # zielony nieaktywny w trybie przesuwania
    assert not saved
    scr._act_up()
    scr._act_up()
    scr._act_ok()                                      # OK konczy przesuwanie
    assert [r.id for r in scr.model.rows] == ["12", "10", "11"]

    # zmien nazwe SPORTOWE i przywroc nazwe innej pozycji
    scr._goto(0)
    scr._act_menu()
    _choose(s, "rename")
    assert s.last()[3]["text"] == "SPORTOWE HD/RAW"
    s.answer("Moje sportowe")
    assert scr.model.rows[0].display() == "Moje sportowe" and "✎" in scr.model.rows[0].all_tags()
    scr._goto(1)
    scr.keyRename()
    s.answer("Tymczasowa")
    scr._act_menu()
    _choose(s, "restore")
    assert scr.model.rows[1].name is None

    scr._act_green()
    assert saved and saved[0].moved
    assert scr.closed_with[0] is saved[0]
    assert [it.id for it in group.items] == ["12", "10", "11"]
    assert group.items[0].name == "Moje sportowe"
    assert group.items[1].name is None
    assert group.custom_order is True
    assert all(not it.new for it in group.items)


def test_t21_provider_order_resets_custom_order():
    items = [_item("a", "A", on=True), _item("b", "B"), _item("c", "C")]
    group = _group(items)
    group.items = [items[2], items[0], items[1]]
    group.custom_order = True
    rows = [ui_lists.row_from_item(it) for it in group.items]
    for r, p in zip(rows, (2, 0, 1)):
        r.pos = p
    s, scr = _checklist(rows, on_save=lambda res: apply_to_group(group, res))
    scr.keyProviderOrder()
    s.answer(True)
    scr._act_green()
    assert [it.id for it in group.items] == ["a", "b", "c"]
    assert group.custom_order is False


def test_t21_move_blocked_while_searching():
    s, scr = _checklist(_rows())
    scr.model.set_query("sport")
    scr.keyStartMove()
    assert not scr._moving
    assert s.last()[2][0] == ui_lists._MOVE_NEEDS_ALL


def test_empty_save_asks_and_cancel_asks_discard():
    s, scr = _checklist([Row(id="1", label="A", on=True)])
    scr._act_ok()                                      # odznacz jedyny
    scr._act_green()
    assert "Nie wybrano żadnego bukietu" in s.last()[2][0]
    s.answer(False)
    assert scr.closed_with is None
    scr._act_cancel()
    assert s.last()[2][0] == "Odrzucić zmiany?"
    s.answer(True)
    assert scr.closed_with == (None,)


def test_save_asks_update_now():
    s, scr = _checklist([Row(id="1", label="A", on=True)], ask_update=True)
    scr._act_green()
    assert s.last()[2][0].startswith("Zapisano. Zmiany pojawią się po aktualizacji.")
    s.answer(True)
    assert scr.closed_with[0].update_now is True


def test_loader_replaces_rows(sync_threads):
    rows = [Row(id="1", label="A")]
    s, scr = _checklist(rows, loader=lambda: ["x"],
                        on_loaded=lambda data: [Row(id="1", label="A", count=5), Row(id="2", label="B")])
    assert [r.id for r in scr.model.rows] == ["1", "2"]
    assert scr.model.rows[0].count == 5


def test_loader_error_shows_last_list(sync_threads):
    def boom():
        raise IOError("brak sieci")
    s, scr = _checklist([Row(id="1", label="A")], loader=boom)
    assert ui_lists._LAST_LIST_SUFFIX in scr.title
    assert [r.id for r in scr.model.rows] == ["1"]


# ------------------------------------------------------------------ T22

def _channels():
    return [PickerChannel("tvn24", "TVN 24 HD", "INFORMACYJNE HD/RAW"),
            PickerChannel("tvp1", "TVP 1 HD", "OGÓLNOTEMATYCZNE HD/RAW"),
            PickerChannel("polsatsport1", "Polsat Sport 1 HD", "SPORTOWE HD/RAW"),
            PickerChannel("polsatsport2", "Polsat Sport 2 HD", "SPORTOWE HD/RAW"),
            PickerChannel("tvn", "TVN HD", "OGÓLNOTEMATYCZNE HD/RAW")]


def test_t22_picker_model():
    m = PickerModel(_channels(), ["tvn24", "zniknal"])
    assert [c.key for c in m.visible()][:2] == ["polsatsport1", "polsatsport2"]     # alfabetycznie
    m.set_query("polsat")
    m.toggle(1)
    m.set_query("")
    m.set_only_selected(True)
    assert [c.key for c in m.visible()] == ["tvn24", "zniknal", "polsatsport2"]
    assert m.visible()[1].missing
    assert m.move(2, -2) == 0
    assert m.result() == ["polsatsport2", "tvn24", "zniknal"]


def test_t22_picker_screen_into_favourites():
    try:
        from PLMaker.model import Favourites
        fav = Favourites(on=True, keys=["tvn24", "tvp1"])
    except Exception:
        fav = types.SimpleNamespace(on=True, name="Ulubione", position="top", keys=["tvn24", "tvp1"])
    s = FakeSession()
    scr = ui_lists.PLMakerChannelPicker(s, _channels(), fav.keys)
    assert scr["key_yellow"].getText() == "Szukaj"
    scr._act_yellow()
    s.answer("sport 1")
    assert scr.title == "Szukaj: sport 1"
    assert [c.key for c in scr.model.visible()] == ["polsatsport1"]
    scr._act_ok()                                      # zaznacz Polsat Sport 1
    scr._act_yellow()
    s.answer("")
    scr._act_blue()                                    # tylko zaznaczone
    assert scr["key_blue"].getText() == "Wszystkie"
    assert [c.key for c in scr.model.visible()] == ["tvn24", "tvp1", "polsatsport1"]
    scr._goto(2)
    scr._act_menu()
    _choose(s, "move")
    scr._act_up()
    scr._act_up()
    scr._act_ok()
    scr._act_green()
    fav.keys = scr.closed_with[0]
    assert fav.keys == ["polsatsport1", "tvn24", "tvp1"]


def test_t22_clear_all_asks():
    s = FakeSession()
    scr = ui_lists.PLMakerChannelPicker(s, _channels(), ["tvn24"])
    scr._act_menu()
    _choose(s, "clear")
    s.answer(True)
    assert scr.model.keys == []
    scr._act_green()
    assert scr.closed_with == ([],)


def test_picker_without_index():
    s = FakeSession()
    scr = ui_lists.PLMakerChannelPicker(s, [], [])
    assert scr["description"].getText() == "Lista kanałów pojawi się po pierwszej aktualizacji."


# ------------------------------------------------------------------ S3 / INFO / EPG

def _index():
    return {"version": 1, "built": 1764477060,
            "categories": {"1": {"name": "PL| INFORMACYJNE HD/RAW", "count": 2, "kept": 1},
                           "2": {"name": "PL| POLSKIE RAW VIP", "count": 2, "kept": 1}},
            "channels": [
                {"cat": "1", "sid": 101, "raw": "PL TVN 24 HD", "key": "tvn24", "name": "TVN 24 HD", "q": "HD",
                 "kept": True, "city": None, "radio": False},
                {"cat": "1", "sid": 102, "raw": "PL TVN 24 RAW", "key": "tvn24", "name": "TVN 24", "q": "RAW",
                 "kept": False, "city": None, "radio": False},
                {"cat": "2", "sid": 201, "raw": "PL VIP TVN 24 RAW", "key": "tvn24", "name": "TVN 24", "q": "RAW",
                 "kept": False, "city": None, "radio": False},
                {"cat": "2", "sid": 202, "raw": "PL VIP TVP3 RZESZOW RAW", "key": "tvp3rzeszow",
                 "name": "TVP3 Rzeszów", "q": "RAW", "kept": True, "city": "rzeszow", "radio": False}]}


def test_t29_channel_info_contains_reason():
    opts = types.SimpleNamespace(quality_pref="hd_first", bouquet_name_clean=True, service_type_live=5002)
    rows = ui_lists.channel_rows("1", _index(), {}, opts)
    assert [r.id for r in rows] == ["tvn24"]
    assert rows[0].right == "wersje: HD, RAW"
    text = ui_lists.channel_info_text(rows[0], _index(), opts, {"missing": []},
                                      service_info=lambda sid: ("5002:0:1:65:1:2:3:0:0:0", "1_0_1_65_1_2_3_0_0_0.png"))
    assert "HD wygrało z RAW wg „tylko najlepsza – stabilna HD”" in text
    assert "PL VIP TVN 24 RAW – RAW – POLSKIE RAW VIP" in text
    assert "Wybrana wersja: HD (INFORMACYJNE HD/RAW)" in text
    assert "ID usługi: 5002:0:1:65:1:2:3:0:0:0" in text
    assert "Program TV (EPG): automatycznie" in text
    assert "Logo (picon): 1_0_1_65_1_2_3_0_0_0.png" in text


def test_choose_variant_manual_and_keep_all():
    variants = _index()["channels"][:3]
    v, why = ui_lists.choose_variant(variants, "hd_first", manual_sid=201)
    assert v["sid"] == 201 and "ręcznie" in why
    v, why = ui_lists.choose_variant(variants, "raw_first")
    assert "tę wersję (HD) wzięła ostatnia aktualizacja" in why
    v, why = ui_lists.choose_variant(variants, "keep_all")
    assert v is None and "wszystkie wersje" in why


def test_channel_rows_already_elsewhere_and_overrides_roundtrip():
    rows = ui_lists.channel_rows("2", _index(), {"live:tvn24": {"hidden": True, "epg_id": "tvn24.pl"}})
    tvn = rows[0]
    assert tvn.right == "jest już w: INFORMACYJNE HD/RAW"
    assert tvn.on is False and "EPG ręcznie" in tvn.tags
    tvn.on = True
    tvn.name = "TVN 24 (moje)"
    tvn.data["variant"] = 201
    tvn.data["epg"] = ""
    ov = {"live:tvn24": {"hidden": True, "epg_id": "tvn24.pl"}, "live:inne": {"name": "X"}}
    assert apply_channel_rows(ov, [tvn]) is True
    assert ov["live:tvn24"] == {"name": "TVN 24 (moje)", "variant": 201, "epg_id": ""}
    assert ov["live:inne"] == {"name": "X"}
    tvn.name, tvn.data["variant"], tvn.data["epg"] = None, None, None
    apply_channel_rows(ov, [tvn])
    assert "live:tvn24" not in ov


def test_category_rows_tags_and_info():
    items = [_item("1", "PL| INFORMACYJNE HD/RAW", on=True), _item("2", "PL| POLSKIE RAW VIP", on=True),
             _item("9", "PL| MAX PPV")]
    items[1].missing_since = 1764000000
    group = _group(items)
    sel = types.SimpleNamespace(regional=["rzeszow", "lublin"])
    opts = types.SimpleNamespace(bouquet_prefix="IPTV", adult_mode="skip", dup_scope="once")
    rows = ui_lists.category_rows(group, "live", opts, _index(), sel)
    assert rows[0].display() == "IPTV INFORMACYJNE HD/RAW" and rows[0].count == 2
    assert "brak u dostawcy" in rows[1].tags and rows[1].gray
    assert "miasta: 2 z 16" in rows[1].tags
    assert any(t.startswith("PPV") for t in rows[2].tags)
    side = ui_lists.category_side_text(rows[0], True)
    assert "U dostawcy: PL| INFORMACYJNE HD/RAW" in side and "TVN 24 HD" in side
    info = ui_lists.category_info_text(rows[0], "live", _index(), {}, sel, opts)
    assert "ID: 1" in info and "Po usunięciu powtórzeń: 1" in info
    assert "inna wersja tego kanału w tym bukiecie: 1" in info


def test_epg_picker_selection(sync_threads):
    calls = []

    def cands(name, limit):
        calls.append(name)
        return [("tvn24.pl", "TVN 24", "iptvepg", 0.92), ("TVN24.pl", "TVN24 HD", "epgshare01", 0.8)]

    s = FakeSession()
    scr = ui_lists.PLMakerEpgPicker(s, "TVN 24 HD", None, cands)
    assert calls == ["TVN 24 HD"]
    assert scr._current() == 0 and scr.model.is_current(scr.model.item(0))   # biezace: Automatycznie
    scr._goto(2)
    scr._act_ok()
    choice = scr.closed_with[0]
    assert choice.action == ui_lists.EPG_SET and choice.epg_id == "tvn24.pl"


def test_epg_picker_without_index(sync_threads):
    s = FakeSession()
    scr = ui_lists.PLMakerEpgPicker(s, "Kanal X", "", lambda n, l: [])
    assert s.last()[2][0] == "Najpierw zrób aktualizację, żeby pobrać listę programów TV."
    s.answer(None)
    assert scr._current() == 0                         # kursor na gorze
    assert scr.model.is_current(scr.model.item(1))     # biezace: Bez programu TV (znak ✓)
    scr._act_down()
    scr._act_ok()
    assert scr.closed_with[0].action == ui_lists.EPG_NONE


def test_cities_rows_and_summary():
    rows = ui_lists.city_rows(["rzeszow"], _index())
    assert len(rows) == 16
    rz = [r for r in rows if r.id == "rzeszow"][0]
    assert rz.on and rz.right == "TVP3 Rzeszów"
    wr = [r for r in rows if r.id == "wroclaw"][0]
    assert wr.gray and "brak u dostawcy" in wr.tags
    res = ui_lists.ChecklistResult(rows=rows)
    assert ui_lists.cities_from_result(res) == ["rzeszow"]
    assert ui_lists.cities_summary(None) == "wszystkie"
    assert ui_lists.cities_summary([]) == "żadne"
    assert ui_lists.cities_summary(["rzeszow", "lublin"]) == "Lublin, Rzeszów"
    assert ui_lists.cities_summary(["rzeszow", "lublin", "opole", "kielce"]) == "4 miasta"



def test_epg_source_rows_zero_backup_and_status_by_design():
    opts = types.SimpleNamespace(epg_main=True, epg_backup=True, epg_provider=False)
    rows = ui_lists.epg_source_rows(opts, {"by_source": {"iptvepg": 203, "epgshare01": 0}}, xtream=False)
    by = dict((r.id, r) for r in rows)
    assert by["epgshare01"].right == "dodatkowo: 0 (nic ponad źródła wyżej)"
    cov = {"missing": ["TV Mazowsze"], "expected_names": ["24/7 Bajki"]}
    assert ui_lists.epg_status_text("k", "24/7 Bajki", None, cov) ==         "brak – kanał bez programu z założenia (24/7, VOD, wydarzenia)"
    assert ui_lists.epg_status_text("k", "TV Mazowsze", None, cov).startswith("brak – nie znaleziono")
    assert ui_lists.epg_status_text("k", "TVP 1", None, cov) == "automatycznie"


def test_channel_info_donor_channel_epg_from_donor():
    # §17.8: kanal z ref_from nie jest "brak – nie znaleziono programu" (coverage go pomija)
    opts = types.SimpleNamespace(quality_pref="hd_first", bouquet_name_clean=True, service_type_live=5002)
    ov = {"live:tvn24": {"ref_from": "1:0:19:3DCD:640:13E:820000:0:0:0:", "ref_from_name": "TVN 24 (sat)"}}
    rows = ui_lists.channel_rows("1", _index(), ov, opts)
    text = ui_lists.channel_info_text(rows[0], _index(), opts, {"missing": [rows[0].base_name()]})
    assert "EPG i logo z kanału: TVN 24 (sat)" in text
    assert "Program TV (EPG): z kanału dawcy" in text and "nie znaleziono" not in text

def test_epg_sources_rows_and_empty_save():
    opts = types.SimpleNamespace(epg_main=True, epg_backup=False, epg_provider=False)
    rows = ui_lists.epg_source_rows(opts, {"by_source": {"iptvepg": 280, "epgshare01": 21}}, xtream=False)
    by = dict((r.id, r) for r in rows)        # 2.0: wszystkie zrodla (epg.ovh, open-epg) w kolejnosci pierwszenstwa
    assert rows[0].id == "iptvepg" and rows[0].right == "ostatnio pasuje: 280 kanałów"
    assert by["epgshare01"].right == "dodatkowo: 21 kanałów"
    assert by["provider"].locked and by["provider"].right == "niedostępne dla listy M3U"
    s = FakeSession()
    scr = ui_lists.PLMakerChecklist(s, "epg_sources", None, rows, None, None, False, False, None, None)
    assert scr["description"].getText().startswith("Najpełniejszy polski program")
    scr._act_blue()
    scr._act_green()
    assert s.last()[2][0] == "Bez źródła nie będzie programu TV. Wyłączyć program TV?"
    s.answer(True)
    assert scr.closed_with[0].extra.get("epg_off") is True


# ------------------------------------------------------------------ openery (S2/S7/S12a) na prawdziwym selection.py

def test_open_categories_flow(e2root, sync_threads, monkeypatch):
    selmod = pytest.importorskip("PLMaker.selection")
    from PLMaker import worker
    if not hasattr(worker, "fetch_categories") or not hasattr(selmod, "reconcile"):
        pytest.skip("WP1/WP3 jeszcze bez fetch_categories / reconcile")
    cats = [("10", "PL| OGÓLNOTEMATYCZNE HD/RAW"), ("11", "PL| MAX PPV"), ("12", "DE| SPORT")]
    monkeypatch.setattr(worker, "fetch_categories", lambda kind, max_age_s=3600, cancel=None: list(cats))
    s = FakeSession()
    results = []
    ui_lists.open_categories(s, "live", results.append, ask_update=False)
    cb, cls, args, kw = s.opened.pop()
    scr = cls(s, *args, **kw)
    scr.onClose.append(lambda: cb(*(scr.closed_with or (None,))))
    ids = [r.id for r in scr.model.rows]
    assert ids == ["10", "11", "12"]
    assert [r.on for r in scr.model.rows] == [True, False, False]       # 5.4: polskie bez PPV
    scr._goto(2)
    scr._act_ok()
    scr._act_green()
    assert results and results[0].selected_ids() == ["10", "12"]
    sel = selmod.load()
    assert [it.id for it in sel.live.items if it.on] == ["10", "12"]


def test_open_categories_after_server_change_drops_old_categories(e2root, sync_threads, monkeypatch):
    """Ekran "Bukiety kanalow" po zmianie serwera (link zapisany np. z panelu WWW, a w selection.json
    zostal stary wybor): stare kategorie nie wisza jako "brak u dostawcy"."""
    selmod = pytest.importorskip("PLMaker.selection")
    from PLMaker import settings, worker
    from PLMaker.model import SelItem, SourceConfig
    settings.save_source(SourceConfig(link="http://nowy.example.invalid:8080", username="u1", password="p1"))
    sel = selmod.load()
    sel.live.items = [SelItem(id="1", provider_name="IPTV SPORT", on=True),
                      SelItem(id="2", provider_name="IPTV DZIECI", on=True, missing_since=1764000000)]
    sel.live.known = ["1", "2"]
    sel.live.provider = settings.provider_fingerprint("http://stary.example.invalid:8080")
    selmod.save(sel)
    cats = [("1", "PL| OGÓLNOTEMATYCZNE HD/RAW"), ("11", "PL| MAX PPV"), ("12", "DE| SPORT")]
    monkeypatch.setattr(worker, "fetch_categories", lambda kind, max_age_s=3600, cancel=None: list(cats))
    s = FakeSession()
    ui_lists.open_categories(s, "live", lambda *a: None, ask_update=False)
    cb, cls, args, kw = s.opened.pop()
    scr = cls(s, *args, **kw)
    assert [r.id for r in scr.model.rows] == ["1", "11", "12"]
    assert [r.on for r in scr.model.rows] == [True, False, False]       # jak pierwsze pobranie
    scr._act_green()
    saved = selmod.load().live
    assert not any(it.missing_since for it in saved.items)
    assert saved.provider == settings.provider_fingerprint("http://nowy.example.invalid:8080")


def test_open_cities_and_favourites_persist(e2root, monkeypatch):
    selmod = pytest.importorskip("PLMaker.selection")
    s = FakeSession()
    ui_lists.open_cities(s)
    cb, cls, args, kw = s.opened.pop()
    scr = cls(s, *args, **kw)
    scr._act_blue()
    scr._goto(12)                                      # Rzeszow
    scr._act_ok()
    scr._act_green()
    assert selmod.load().regional == ["rzeszow"]
    monkeypatch.setattr(ui_lists, "load_index", lambda: _index())
    got = []
    ui_lists.open_favourites_picker(s, got.append)
    cb, cls, args, kw = s.opened.pop()
    assert [c.key for c in args[0]] == ["tvn24", "tvp3rzeszow"]
    cb(["tvp3rzeszow", "tvn24"])
    assert selmod.load().favourites.keys == ["tvp3rzeszow", "tvn24"] and got == [["tvp3rzeszow", "tvn24"]]


# ------------------------------------------------------------------ keymap i skiny

def test_keymap_declares_every_action_and_screens_handle_them():
    root = ET.parse(os.path.join(PLUGIN_DIR, "keymap.xml")).getroot()
    maps = root.findall("map")
    assert [m.get("context") for m in maps] == ["PLMakerActions"]
    mapped = set(k.get("mapto") for k in maps[0].findall("key"))
    assert mapped == set(ui_lists.ACTION_NAMES)
    keys = dict((k.get("id"), k.get("mapto")) for k in maps[0].findall("key"))
    assert keys["KEY_EPG"] == "info" and keys["KEY_INFO"] == "info"
    assert keys["KEY_CHANNELUP"] == "pageUp" and keys["KEY_CHANNELDOWN"] == "pageDown" and keys["KEY_TEXT"] == "text"
    for cls in (ui_lists.PLMakerChecklist, ui_lists.PLMakerChannelPicker, ui_lists.PLMakerEpgPicker):
        for name in ui_lists.ACTION_NAMES:
            assert callable(getattr(cls, "_act_" + name)), (cls, name)


@pytest.mark.parametrize("name", skin_fhd.SKIN_NAMES)
@pytest.mark.parametrize("factor", [1.0, skin_fhd.HD_FACTOR])
def test_skins_are_valid_xml(name, factor):
    xml = skin_fhd._VARIANTS[name][0]
    if factor != 1.0:
        xml = skin_fhd.scale_skin(xml, factor)
    root = ET.fromstring(xml)
    assert root.get("name") == name
    names = set(w.get("name") or w.get("source") for w in root.findall("widget"))
    for w in ("list", "description", "key_red", "key_green", "key_yellow", "key_blue", "Title"):
        assert w in names, w
    if factor == 1.0:
        lst = [w for w in root.findall("widget") if w.get("name") == "list"][0]
        x, y = (int(v) for v in lst.get("position").split(","))
        w, h = (int(v) for v in lst.get("size").split(","))
        assert x + w <= 1890 and y + h <= skin_fhd.DESC_Y - 6
        assert y > skin_fhd.header_line_y()                       # lista pod naglowkiem z logo


def test_cities_fit_without_scrolling():
    h = skin_fhd.item_height("PLMakerChecklistCities")
    assert h == 50 and 16 * h <= 800 and skin_fhd.page_rows("PLMakerChecklistCities") >= 16


def test_rows_render_with_fake_enigma(fake_enigma, monkeypatch):
    """Ekrany dzialaja na atrapach Enigmy z conftest (osobna kopia modulu, importy z sys.modules)."""
    spec = importlib.util.spec_from_file_location("PLMaker._ui_lists_fake", os.path.join(PLUGIN_DIR, "ui_lists.py"))
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = "PLMaker"
    monkeypatch.setitem(sys.modules, "PLMaker._ui_lists_fake", mod)
    spec.loader.exec_module(mod)
    assert mod.Screen is fake_enigma.modules["Screens.Screen"].Screen
    s = FakeSession()
    scr = mod.PLMakerChecklist(s, "regional", None, mod.city_rows(["lublin"], None), None, None, False, False,
                               None, None)
    assert len(scr["list"].list) == 16
    scr._act_menu()                                    # S7: MENU = odwroc zaznaczenie
    assert sum(1 for r in scr.model.rows if r.on) == 15
    scr._act_down()
    scr._act_pageDown()
    scr._act_info()
    assert "TVP 3" in s.last()[2][0]
    pick = mod.PLMakerChannelPicker(s, _channels(), ["tvn"])
    assert len(pick["list"].list) == 5


# ------------------------------------------------------------------ audyt ui_lists (2.1.7)

def _epg_sources_screen():
    opts = types.SimpleNamespace(epg_main=True, epg_backup=True, epg_provider=False, epg_ovh=False)
    rows = ui_lists.epg_source_rows(opts, None, xtream=True)
    s = FakeSession()
    # jak open_epg_sources: bez wlasnych akcji MENU, przesuwanie wlaczone
    scr = ui_lists.PLMakerChecklist(s, "epg_sources", "Źródła", rows, None, None, True, False,
                                    lambda row: row.hint, None, ask_update=False)
    return s, scr


def _states(scr):
    return dict((r.id, r.on) for r in scr.model.rows)


def test_epg_sources_menu_offers_move_and_does_not_invert():
    s, scr = _epg_sources_screen()
    before = _states(scr)
    assert before["provider"] is False and before["iptvepg"] is True
    scr._act_menu()
    keys = [k for _label, k in s.last()[3]["list"]]
    assert "move" in keys and "invert" in keys and "order" in keys
    assert _states(scr) == before and not scr.model.dirty
    scr._goto(2)
    _choose(s, "move")
    assert scr._moving


def test_epg_sources_yellow_asks_each_confirmation_separately():
    s, scr = _epg_sources_screen()
    scr._act_yellow()
    assert s.last()[2][0] == ui_lists._OVH_CONFIRM
    s.answer(True)                                     # licencja epg.ovh - Tak
    assert _states(scr)["epgovh"] is True and _states(scr)["provider"] is False
    assert s.last()[2][0] == ui_lists._PROVIDER_EPG_CONFIRM
    s.answer(False)                                    # login i haslo - Nie
    assert _states(scr)["provider"] is False and not s.opened


def test_epg_sources_invert_asks_before_enabling_provider():
    s, scr = _epg_sources_screen()
    scr._act_menu()
    _choose(s, "invert")
    st = _states(scr)
    assert st["iptvepg"] is False and st["provider"] is False and st["epgovh"] is False
    assert s.last()[2][0] == ui_lists._OVH_CONFIRM
    s.answer(False)
    assert s.last()[2][0] == ui_lists._PROVIDER_EPG_CONFIRM
    s.answer(True)
    assert _states(scr)["provider"] is True and _states(scr)["epgovh"] is False


def _moving_keys(scr):
    return [e[0][0] for e in scr["list"].list if any("↕" in str(p) for p in e[1:])]


def test_move_marker_stays_on_moved_row():
    rows = [Row(id=x, label=x) for x in "ABCDE"]
    s, scr = _checklist(rows)
    scr._goto(1)
    scr.keyStartMove()
    assert _moving_keys(scr) == ["B"]
    scr._act_down()
    assert [r.id for r in scr.model.rows] == list("ACBDE") and _moving_keys(scr) == ["B"]
    scr._act_down()
    assert _moving_keys(scr) == ["B"]
    scr._act_up()
    assert _moving_keys(scr) == ["B"]
    pick = ui_lists.PLMakerChannelPicker(s, _channels(), ["tvn24", "tvp1", "tvn"])
    pick.keyToggleView()
    pick._goto(0)
    pick.keyStartMove()
    pick._act_down()
    assert pick.model.keys == ["tvp1", "tvn24", "tvn"] and _moving_keys(pick) == ["tvn24"]


def _many_channels(n=14000):
    return [PickerChannel("k%05d" % i, "Kanał %05d %s" % (i, "TVN" if i % 50 == 0 else "Polsat"),
                          "KATEGORIA %d" % (i % 40)) for i in range(n)]


def test_picker_ok_and_arrows_do_not_rebuild_14k_rows(monkeypatch):
    s = FakeSession()
    scr = ui_lists.PLMakerChannelPicker(s, _many_channels(), [])
    calls = {"build": 0, "fold": 0}
    real_build, real_fold = ui_lists.build_row_entry, ui_lists.fold

    def build(*a, **k):
        calls["build"] += 1
        return real_build(*a, **k)

    def fold(text):
        calls["fold"] += 1
        return real_fold(text)

    monkeypatch.setattr(ui_lists, "build_row_entry", build)
    monkeypatch.setattr(ui_lists, "fold", fold)
    scr._goto(3)
    scr._act_ok()
    assert calls["build"] <= 2 and scr.model.keys == ["k00003"]
    assert scr["list"].list[3] == scr._rows[3] and "k00003" in str(scr["list"].list[3][0])
    scr.model.set_query("tvn")
    scr._render(0)
    calls["fold"] = 0
    calls["build"] = 0
    scr._act_down()
    scr._act_down()
    assert calls["fold"] == 0 and calls["build"] == 0
    scr._act_ok()
    assert calls["build"] <= 2 and scr.model.keys == ["k00003", scr.model.visible()[2].key]


def test_picker_ok_refreshes_one_row_on_openatv_73_and_75():
    s = FakeSession()
    scr = ui_lists.PLMakerChannelPicker(s, _channels(), [])
    lst = scr["list"]
    lst.l = types.SimpleNamespace(invalidated=[], invalidateEntry=lambda i: lst.l.invalidated.append(i))
    lst.updateEntry = None                             # atrapa odpowiada na kazda nazwe - jak MenuList 7.3
    scr._goto(1)
    scr._act_ok()                                      # 7.3: bez updateEntry
    assert lst.l.invalidated == [1] and lst.list[1] is scr._rows[1]
    updated = []
    lst.updateEntry = lambda i, e: updated.append((i, e))
    scr._act_ok()                                      # 7.5+: MenuList.updateEntry
    assert updated and updated[0][0] == 1 and not scr.model.keys


def test_picker_visible_cache_follows_changes():
    m = PickerModel(_channels(), ["tvn24", "zniknal"])
    fresh = lambda: [c.key for c in m._compute_visible()]   # noqa: E731
    m.set_query("sport")
    assert [c.key for c in m.visible()] == fresh() == ["polsatsport1", "polsatsport2"]
    m.toggle(0)
    m.set_only_selected(True)
    assert [c.key for c in m.visible()] == fresh() == ["polsatsport1"]
    m.set_query("")
    assert [c.key for c in m.visible()] == fresh() == ["tvn24", "zniknal", "polsatsport1"]
    m.move(2, -2)
    assert [c.key for c in m.visible()] == fresh() == ["polsatsport1", "tvn24", "zniknal"]
    m.toggle(1)
    assert [c.key for c in m.visible()] == fresh() == ["polsatsport1", "zniknal"]
    m.invert_visible()
    assert m.visible() == [] and fresh() == []
    m.set_only_selected(False)
    m.keys.append("tvn")
    m.clear_all()
    m.set_only_selected(True)
    assert m.visible() == []
