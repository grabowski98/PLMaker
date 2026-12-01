# -*- coding: utf-8 -*-
# Testy selection.py i modelu wyboru (UX_SPEC 1.1: 5.4, 5.5, 6.2; testy T5, T6).
# Dane: prawdziwe nazwy kategorii dostawcy z tests/data/provider_names_2026-11-30.tsv (bez sekretow).
from __future__ import annotations

import copy
import json
import os

import pytest

from conftest import tsv_categories

from PLMaker import compat
from PLMaker.model import Options

model = pytest.importorskip("PLMaker.model")
selection = pytest.importorskip("PLMaker.selection")

DAY = 86400
NOW = 1764477060                     # 30.11.2026

CITIES = [("bialystok", "Białystok"), ("bydgoszcz", "Bydgoszcz"), ("gdansk", "Gdańsk"),
          ("gorzowwielkopolski", "Gorzów Wlkp."), ("katowice", "Katowice"), ("kielce", "Kielce"),
          ("krakow", "Kraków"), ("lublin", "Lublin"), ("lodz", "Łódź"), ("olsztyn", "Olsztyn"),
          ("opole", "Opole"), ("poznan", "Poznań"), ("rzeszow", "Rzeszów"), ("szczecin", "Szczecin"),
          ("warszawa", "Warszawa"), ("wroclaw", "Wrocław")]

V1_FILE = {
    "version": 1,
    "live": {
        "custom_order": False,
        "items": [
            {"id": "12", "provider_name": "PL| SPORTOWE HD/RAW", "name": "Moje sportowe",
             "on": True, "new": False, "missing_since": None, "sig": ["polsatsport1", "eleven1"]},
            {"id": "13", "provider_name": "PL| MAX PPV", "name": None,
             "on": False, "new": True, "missing_since": None, "sig": []},
        ],
        "known": ["12", "13"],
        "ppv_pending": False,
        "all_off": False,
    },
    "thematic": {"items": [{"id": "ogolne", "name": None, "on": True}], "custom_order": False},
    "vod": {"custom_order": False, "items": [], "known": [], "preselect_pending": False},
    "series": {"custom_order": False, "items": [], "known": [], "preselect_pending": True},
    "regional": ["rzeszow", "lublin"],
    "favourites": {"on": True, "name": "Moje", "position": "bottom", "keys": ["tvn24", "tvp1"]},
}


def _sel_path():
    return compat.path("/etc/enigma2/plmaker/selection.json")


def _opts(**kw):
    o = Options.defaults()
    for k, v in kw.items():
        setattr(o, k, v)
    return o


def _item(cid, provider_name, on=True, **kw):
    return model.SelItem(id=cid, provider_name=provider_name, on=on, **kw)


def _sel(items, custom_order=False):
    sel = selection.default_selection()
    sel.live.items = list(items)
    sel.live.known = [it.id for it in items]
    sel.live.custom_order = custom_order
    return sel


def _ids(sel, kind="live"):
    return [it.id for it in getattr(sel, kind).items]


def _by_id(sel, cid, kind="live"):
    for it in getattr(sel, kind).items:
        if it.id == cid:
            return it
    return None


def _has(seq, *alternatives):
    """Raport reconcile moze podawac ID albo nazwy u dostawcy - akceptujemy oba."""
    return any(a in seq for a in alternatives)


# ------------------------------------------------------------------ model

def test_regional_cities_constant():
    assert model.REGIONAL_CITIES == CITIES


def test_dataclass_defaults():
    it = model.SelItem(id="1")
    assert (it.provider_name, it.name, it.on, it.new, it.missing_since, it.sig) == ("", None, False, False, None, [])
    assert model.SelItem(id="2").sig is not it.sig                      # osobna lista na pozycje
    fav = model.Favourites()
    assert (fav.on, fav.name, fav.position, fav.keys) == (False, "Ulubione", "top", [])
    rep = model.ReconcileReport(added=[], renamed=[], missing=[], removed=[])
    assert rep.added == [] and rep.renamed == []


# ------------------------------------------------------------------ T5: load/save

def test_t5_load_missing_file_gives_defaults(e2root):
    assert not os.path.exists(_sel_path())
    sel = selection.load()
    assert sel == selection.default_selection()
    assert sel.live.items == [] and sel.live.known == []
    assert sel.regional == [k for k, _l in CITIES]                     # nowa instalacja: wszystkie 16 miast
    assert sel.favourites.on is False and sel.favourites.keys == []
    assert sel.favourites.name == "Ulubione" and sel.favourites.position == "top"
    assert sel.vod.items == [] and sel.series.items == []


def test_t5_corrupted_file_renamed_to_bad(e2root):
    os.makedirs(os.path.dirname(_sel_path()), exist_ok=True)
    with open(_sel_path(), "w", encoding="utf-8") as f:
        f.write('{"version": 1, "live": [uszkodzony')
    sel = selection.load()
    assert sel == selection.default_selection()
    assert os.path.exists(_sel_path() + ".bad")
    with open(_sel_path() + ".bad", encoding="utf-8") as f:
        assert "uszkodzony" in f.read()


def test_t5_load_v1_file(e2root):
    os.makedirs(os.path.dirname(_sel_path()), exist_ok=True)
    with open(_sel_path(), "w", encoding="utf-8") as f:
        json.dump(V1_FILE, f, ensure_ascii=False)
    sel = selection.load()
    assert isinstance(sel, model.Selection)
    assert isinstance(sel.live, model.SelGroup)
    a, b = sel.live.items
    assert isinstance(a, model.SelItem)
    assert (a.id, a.provider_name, a.name, a.on, a.new, a.missing_since) == (
        "12", "PL| SPORTOWE HD/RAW", "Moje sportowe", True, False, None)
    assert a.sig == ["polsatsport1", "eleven1"]
    assert (b.id, b.name, b.on, b.new) == ("13", None, False, True)
    assert sel.live.known == ["12", "13"]
    assert sel.live.custom_order is False
    assert sel.series.preselect_pending is True
    assert sorted(sel.regional) == ["lublin", "rzeszow"]               # zbior miast (kolejnosc bez znaczenia)
    assert isinstance(sel.favourites, model.Favourites)
    assert (sel.favourites.on, sel.favourites.name, sel.favourites.position, sel.favourites.keys) == (
        True, "Moje", "bottom", ["tvn24", "tvp1"])
    th = [it for it in sel.thematic.items if it.id == "ogolne"]
    assert th and th[0].on is True


def test_t5_save_roundtrip_atomic(e2root):
    sel = selection.default_selection()
    sel.live.items = [_item("12", "PL| SPORTOWE HD/RAW", name="Moje sportowe", sig=["a", "b"]),
                      _item("20", "PL| KANAŁY (NA) RAW", on=False, new=True)]
    sel.live.known = ["12", "20"]
    sel.live.custom_order = True
    sel.regional = ["rzeszow"]
    sel.favourites = model.Favourites(on=True, name="Ulubione", position="top", keys=["tvn", "tvp1"])
    selection.save(sel)
    p = _sel_path()
    assert os.path.isfile(p)
    assert not [f for f in os.listdir(os.path.dirname(p)) if f.startswith("selection.json") and
                f not in ("selection.json", "selection.json.bad")]           # brak plikow tymczasowych
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    assert data["version"] == 1
    assert data["live"]["items"][1]["provider_name"] == "PL| KANAŁY (NA) RAW"   # polskie znaki bez zmian
    assert selection.load() == sel
    if os.name == "posix":
        assert os.stat(p).st_mode & 0o777 == 0o600


# ------------------------------------------------------------------ 5.4: wstepne zaznaczenie

def test_preselect_live_on_real_categories():
    cats = tsv_categories()
    sel = selection.default_selection()
    selection.preselect_live(sel, cats, _opts())
    on = [it.provider_name for it in sel.live.items if it.on]
    off = [it.provider_name for it in sel.live.items if not it.on]
    assert len(sel.live.items) == 20
    assert len(on) == 18                                                # UX_SPEC 5.4: 18 z 20
    assert sorted(off) == ["PL| MAX PPV", "PL| WALKI PPV"]
    assert _ids(sel) == [cid for cid, _n in cats]                       # kolejnosc dostawcy
    assert not any(it.new for it in sel.live.items)


def test_first_reconcile_preselects_without_new_flags():
    cats = tsv_categories()
    sel = selection.default_selection()
    selection.reconcile(sel, "live", cats, None, _opts(), NOW)
    assert sum(1 for it in sel.live.items if it.on) == 18
    assert not any(it.new for it in sel.live.items)                     # pierwsze pobranie to nie "NOWA"
    assert set(sel.live.known) == {cid for cid, _n in cats}


def test_migration_flags_ppv_pending_and_all_off():
    cats = tsv_categories()
    sel = selection.default_selection()
    sel.live.ppv_pending = True
    selection.reconcile(sel, "live", cats, None, _opts(), NOW)
    assert all(it.on for it in sel.live.items if "PPV" in it.provider_name)
    assert sel.live.ppv_pending is False

    sel = selection.default_selection()
    sel.live.all_off = True
    selection.reconcile(sel, "live", cats, None, _opts(), NOW)
    assert len(sel.live.items) == 20
    assert not any(it.on for it in sel.live.items)
    assert sel.live.all_off is False


# ------------------------------------------------------------------ T6: reconcile

def test_t6_new_category_notify_is_unselected_and_marked():
    sel = _sel([_item("1", "PL| OGÓLNOTEMATYCZNE HD/RAW"), _item("2", "PL| INFORMACYJNE HD/RAW")])
    cats = [("1", "PL| OGÓLNOTEMATYCZNE HD/RAW"), ("2", "PL| INFORMACYJNE HD/RAW"),
            ("17", "PL| NA ŚWIĄTECZNIE 24/7 HD/RAW")]
    rep = selection.reconcile(sel, "live", cats, None, _opts(new_categories="notify"), NOW)
    new = _by_id(sel, "17")
    assert new is not None and new.on is False and new.new is True
    assert _has(rep.added, "17", "PL| NA ŚWIĄTECZNIE 24/7 HD/RAW")
    assert _by_id(sel, "1").on and _by_id(sel, "2").on
    assert "17" in sel.live.known


def test_t6_new_category_add_mode():
    sel = _sel([_item("1", "PL| OGÓLNOTEMATYCZNE HD/RAW")])
    cats = [("1", "PL| OGÓLNOTEMATYCZNE HD/RAW"), ("17", "PL| NA ŚWIĄTECZNIE 24/7 HD/RAW"),
            ("18", "PL| MAX PPV"), ("30", "UK| NEWS"), ("31", "XXX ADULTS 18+")]
    selection.reconcile(sel, "live", cats, None, _opts(new_categories="add"), NOW)
    assert _by_id(sel, "17").on is True and _by_id(sel, "17").new is True
    assert _by_id(sel, "18").on is False                                 # PPV nigdy sam
    assert _by_id(sel, "30").on is False                                 # obcy kraj
    assert _by_id(sel, "31").on is False                                 # 18+


def test_t6_vod_new_categories_always_unselected():
    sel = selection.default_selection()
    sel.vod.items = [_item("100", "PL| FILMY LEKTOR")]
    sel.vod.known = ["100"]
    cats = [("100", "PL| FILMY LEKTOR"), ("101", "PL| NOWOŚCI 2026")]
    selection.reconcile(sel, "vod", cats, None, _opts(new_categories="add"), NOW)
    it = _by_id(sel, "101", "vod")
    assert it is not None and it.on is False and it.new is True


def test_t6_rename_same_id_keeps_custom_name_and_choice():
    sel = _sel([_item("12", "PL| SPORTOWE HD/RAW", name="Moje sportowe")])
    rep = selection.reconcile(sel, "live", [("12", "PL| SPORT HD/RAW/4K")], None, _opts(), NOW)
    it = _by_id(sel, "12")
    assert it.provider_name == "PL| SPORT HD/RAW/4K"
    assert it.name == "Moje sportowe" and it.on is True and it.new is False
    assert rep.added == [] and rep.removed == []


def test_t6_successor_by_match_key_inherits_choice_name_position():
    sel = _sel([_item("1", "PL| OGÓLNOTEMATYCZNE HD/RAW"),
                _item("12", "PL| SPORTOWE HD/RAW", name="Moje sportowe"),
                _item("3", "PL| FILMOWE HD/RAW", on=False)], custom_order=True)
    cats = [("1", "PL| OGÓLNOTEMATYCZNE HD/RAW"), ("3", "PL| FILMOWE HD/RAW"),
            ("77", "PL| SPORTOWE FHD/RAW")]                              # nowe ID, ta sama nazwa bez jakosci
    rep = selection.reconcile(sel, "live", cats, None, _opts(), NOW)
    assert _ids(sel) == ["1", "77", "3"]                                 # pozycja starej kategorii
    it = _by_id(sel, "77")
    assert it.on is True and it.name == "Moje sportowe"
    assert _by_id(sel, "12") is None
    assert len(rep.renamed) == 1
    old, new = rep.renamed[0]
    assert old in ("12", "PL| SPORTOWE HD/RAW") and new in ("77", "PL| SPORTOWE FHD/RAW")
    assert not _has(rep.added, "77", "PL| SPORTOWE FHD/RAW")


def test_t6_successor_by_signature_60_percent():
    sig = ["k%d" % i for i in range(10)]
    sel = _sel([_item("12", "PL| SPORTOWE HD/RAW", name="Sport", sig=list(sig))])
    cats = [("90", "PL| ELEVEN + POLSAT SPORT")]
    keys = {"90": set(sig[:6]) | {"x1", "x2"}}                           # 6/10 = 60%
    selection.reconcile(sel, "live", cats, keys, _opts(), NOW)
    it = _by_id(sel, "90")
    assert it is not None and it.on is True and it.name == "Sport"
    assert _by_id(sel, "12") is None


def test_t6_signature_below_60_percent_is_not_successor():
    sig = ["k%d" % i for i in range(10)]
    sel = _sel([_item("12", "PL| SPORTOWE HD/RAW", sig=list(sig))])
    cats = [("90", "PL| ELEVEN + POLSAT SPORT")]
    keys = {"90": set(sig[:5]) | {"x1"}}                                 # 50%
    rep = selection.reconcile(sel, "live", cats, keys, _opts(), NOW)
    old = _by_id(sel, "12")
    assert old is not None and old.on is True and old.missing_since == NOW
    new = _by_id(sel, "90")
    assert new is not None and new.on is False and new.new is True
    assert _has(rep.missing, "12", "PL| SPORTOWE HD/RAW")


def test_t6_missing_then_back_within_30_days():
    sel = _sel([_item("1", "PL| OGÓLNOTEMATYCZNE HD/RAW"), _item("2", "PL| INFORMACYJNE HD/RAW")])
    rep = selection.reconcile(sel, "live", [("1", "PL| OGÓLNOTEMATYCZNE HD/RAW")], None, _opts(), NOW)
    it = _by_id(sel, "2")
    assert it is not None and it.on is True and it.missing_since == NOW      # szara "brak u dostawcy"
    assert _has(rep.missing, "2", "PL| INFORMACYJNE HD/RAW")
    selection.reconcile(sel, "live", [("1", "PL| OGÓLNOTEMATYCZNE HD/RAW")], None, _opts(), NOW + 5 * DAY)
    assert _by_id(sel, "2").missing_since == NOW                             # licznik od pierwszego zauwazenia
    cats = [("1", "PL| OGÓLNOTEMATYCZNE HD/RAW"), ("2", "PL| INFORMACYJNE HD/RAW")]
    rep = selection.reconcile(sel, "live", cats, None, _opts(), NOW + 10 * DAY)
    it = _by_id(sel, "2")
    assert it.missing_since is None and it.on is True and it.new is False
    assert rep.added == []


def test_t6_missing_removed_after_30_days():
    sel = _sel([_item("1", "PL| OGÓLNOTEMATYCZNE HD/RAW"), _item("2", "PL| INFORMACYJNE HD/RAW")])
    only1 = [("1", "PL| OGÓLNOTEMATYCZNE HD/RAW")]
    selection.reconcile(sel, "live", only1, None, _opts(), NOW)
    selection.reconcile(sel, "live", only1, None, _opts(), NOW + 29 * DAY)
    assert _by_id(sel, "2") is not None
    rep = selection.reconcile(sel, "live", only1, None, _opts(), NOW + 31 * DAY)
    assert _by_id(sel, "2") is None
    assert _has(rep.removed, "2", "PL| INFORMACYJNE HD/RAW")


def test_t6_order_follows_provider_unless_custom():
    a, b = ("1", "PL| OGÓLNOTEMATYCZNE HD/RAW"), ("2", "PL| INFORMACYJNE HD/RAW")
    sel = _sel([_item(*a), _item(*b)])
    selection.reconcile(sel, "live", [b, a], None, _opts(), NOW)
    assert _ids(sel) == ["2", "1"]
    sel = _sel([_item(*a), _item(*b)], custom_order=True)
    selection.reconcile(sel, "live", [b, a, ("5", "PL| SPORTOWE HD/RAW")], None, _opts(), NOW)
    assert _ids(sel) == ["1", "2", "5"]                                  # wlasna kolejnosc, nowa na koncu


def test_t6_empty_provider_answer_changes_nothing():
    sel = _sel([_item("1", "PL| OGÓLNOTEMATYCZNE HD/RAW")])
    before = selection.default_selection()
    before.live.items = [_item("1", "PL| OGÓLNOTEMATYCZNE HD/RAW")]
    before.live.known = ["1"]
    selection.reconcile(sel, "live", [], None, _opts(), NOW)
    assert sel == before


def test_reconcile_real_data_twice_is_stable():
    cats = tsv_categories()
    sel = selection.default_selection()
    selection.reconcile(sel, "live", cats, None, _opts(), NOW)
    snapshot = copy.deepcopy(sel)
    rep = selection.reconcile(sel, "live", cats, None, _opts(), NOW + DAY)
    assert sel == snapshot
    assert (rep.added, rep.renamed, rep.missing, rep.removed) == ([], [], [], [])
