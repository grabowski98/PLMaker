# -*- coding: utf-8 -*-
# Testy PLMaker 2.0, czesc 2 (UX_SPEC §17): odtwarzacz per bukiet (§17.4), czarna lista slow (§17.7),
# EPG i logo z innego kanalu (§17.8) oraz pelna lista zrodel programu TV w S8a.
from __future__ import annotations

import copy
import os

import pytest

from conftest import TEST_PASS, TEST_USER, dialog_kind, dialog_text, tsv_categories, tsv_live_channels

from PLMaker import bouquet, cleaner, compat, epg, model, settings
from PLMaker.model import BouquetPlan, Channel, Options, SelItem

selection_mod = pytest.importorskip("PLMaker.selection")

CATS = [("1", "PL| OGÓLNE"), ("2", "PL| SPORT BACKUP")]
SAT_REF = "1:0:19:3DCD:640:13E:820000:0:0:0:"


def _ul():
    """ui_lists przez sys.modules (fixture gui podmienia moduly UI na swieze, z atrapa Enigmy)."""
    import importlib
    return importlib.import_module("PLMaker.ui_lists")


def _opts(**kw):
    o = Options.defaults()
    for k, v in kw.items():
        setattr(o, k, v)
    return o


def _ch(sid, name, cid, order=0):
    return Channel(name=name, stream_id=sid, stream_url="http://example.invalid/live/%s/%s/%d.ts"
                   % (TEST_USER, TEST_PASS, sid), group=dict(CATS)[cid], group_id=cid, order=order)


def _chans():
    rows = [(1, "PL TVN HD", "1"), (2, "PL TVN 8K", "1"), (3, "PL POLSAT HD", "1"), (4, "PL TVP 1 HD", "1"),
            (5, "PL POLSAT SPORT 1", "2"), (6, "PL ARABIC TEST", "1")]
    return [_ch(sid, n, cid, i) for i, (sid, n, cid) in enumerate(rows)]


def _sel():
    sel = selection_mod.default_selection()
    sel.live.items = [SelItem(id=c, provider_name=n, on=True) for c, n in CATS]
    return sel


def _names(plans):
    return [e.name for p in plans for e in p.entries if isinstance(e, Channel)]


# ------------------------------------------------------------------ §17.4 odtwarzacz per bukiet

def test_players_saved_in_selection(e2root):
    sel = selection_mod.default_selection()
    sel.players = {"c1": 4097, "ogolne": "5001", "zly klucz": 4097, "c2": 1234}
    selection_mod.save(sel)
    assert selection_mod.load().players == {"c1": 4097, "ogolne": 5001}
    assert selection_mod.from_dict({"version": 1}).players == {}


def test_apply_players_changes_refs():
    a = BouquetPlan(key="c1", title="A", kind="live", entries=[_ch(1, "PL TVN HD", "1")], service_type=5002)
    b = BouquetPlan(key="c2", title="B", kind="live", entries=[_ch(5, "PL POLSAT SPORT 1", "2")], service_type=5002)
    assert bouquet.apply_players([a, b], {"c1": 4097, "c2": 99}) == 1
    bouquet.assign_refs([a, b], "example.invalid", _opts())
    assert a.entries[0].ref.stype == 4097 and b.entries[0].ref.stype == 5002
    assert bouquet.render_bouquet(a).splitlines()[1].startswith("#SERVICE 4097:0:1:")


def test_player_choices_grey_out_unavailable():
    ui_lists = _ul()
    ch = ui_lists.player_choices(None, 5002, [4097])
    labels = dict((k, l) for l, k in ch)
    assert labels[""].startswith("✓ Jak w ustawieniach – exteplayer3")
    assert "niedostępny" in labels["x5002"] and "niedostępny" in labels["x5001"]
    assert labels["4097"] == "gstreamer (4097)"
    assert ui_lists.player_choices(4097, 5002, [4097, 5002, 5001])[2][0] == "✓ gstreamer (4097)"


def test_choose_player_from_bouquet_menu(gui):
    ui_lists = _ul()
    settings.init_config()
    s = gui.session
    sel = _sel()
    rows = ui_lists.category_rows(sel.live, "live", _opts(), None, sel)
    s.open(ui_lists.PLMakerChecklist, "live", None, rows, None, [], True, True, None, None)
    scr = s.top()
    row = scr.model.row(0)
    ui_lists.choose_player(scr, sel, ui_lists.live_plan_key(row.id), row, available=[4097])
    s.choose("gstplayer")                                         # niedostepny -> podpowiedz, bez zmiany
    assert dialog_kind(s.top()) == "MessageBox" and "ServiceApp" in dialog_text(s.top())
    s.answer()
    assert sel.players == {}
    ui_lists.choose_player(scr, sel, ui_lists.live_plan_key(row.id), row, available=[4097])
    s.choose("gstreamer")
    assert sel.players == {"c1": 4097} and "odtwarzacz 4097" in row.tags and scr.model.dirty
    ui_lists.choose_player(scr, sel, "c1", row, available=[4097])
    s.choose("Jak w ustawieniach")
    assert sel.players == {} and not any(t.startswith("odtwarzacz") for t in row.tags)


def test_player_menu_entries_exist(gui):
    ui_lists = _ul()
    assert ui_lists.PLAYER_MENU == "Odtwarzacz dla tego bukietu…"
    sel = _sel()
    sel.players = {"ogolne": 5001}
    rows = ui_lists.thematic_rows(sel.thematic, _opts())
    assert ui_lists.player_tag(sel, "ogolne") == "odtwarzacz 5001"
    assert rows and rows[0].id == "ogolne"


# ------------------------------------------------------------------ §17.7 czarna lista

def test_blacklist_words_and_matching():
    assert cleaner.blacklist_words(" backup, 8k ,,Arabic, x, ąrab ") == ["BACKUP", "8K", "ARABIC", "ARAB"]
    rx = cleaner.blacklist_regex("8K, LIVE EVENT")
    assert cleaner.is_blacklisted("PL TVN 8K", rx=rx)
    assert not cleaner.is_blacklisted("PL TVN 8KANAL", rx=rx)                # cale slowo
    assert cleaner.is_blacklisted("PL Gala live   event", rx=rx)
    assert cleaner.is_blacklisted("TVN", "PL| SPORT 8K", rx=rx)              # kategoria dostawcy
    assert cleaner.blacklist_regex("") is None and not cleaner.is_blacklisted("TVN", words="")
    assert cleaner.blacklist_count([("A 8K", ""), ("B", "")], "8k") == 1


def test_blacklist_hides_channels_provider_layout():
    o = _opts(blacklist="8K, arabic, backup")
    plans, stats, index = cleaner.process_live(_chans(), CATS, o, _sel(), {})
    names = _names(plans)
    assert "PL TVN 8K" not in names and "PL ARABIC TEST" not in names
    assert "PL POLSAT SPORT 1" not in names                                # cala kategoria "SPORT BACKUP"
    assert "PL TVN HD" in names
    assert stats["blacklist_skipped"] == 3
    assert stats["excluded_reasons"]["blacklist"] == 3
    whys = dict((e["sid"], e.get("why")) for e in index)
    assert whys[2] == "blacklist" and cleaner.SKIP_REASONS["blacklist"]


def test_blacklist_thematic_and_empty_list(raw_channels=None):
    o = _opts(bouquet_layout="thematic", blacklist="8K")
    plans, stats, index = cleaner.process_live(_chans(), CATS, o, _sel(), {})
    assert "PL TVN 8K" not in _names(plans) and stats["blacklist_skipped"] == 1
    assert any(e.get("why") == "blacklist" for e in index)
    plans, _s, _i = cleaner.process_live(_chans(), CATS, _opts(), _sel(), {})
    assert "PL ARABIC TEST" in _names(plans) or "PL TVN 8K" in _names(plans)


def test_blacklist_real_tsv_count():
    raw = tsv_live_channels()
    sel = selection_mod.default_selection()
    sel.live.items = [SelItem(id=c, provider_name=n, on=True) for c, n in tsv_categories()]
    plans, stats, _i = cleaner.process_live(copy.deepcopy(raw), tsv_categories(), _opts(blacklist="backup"), sel, {})
    assert stats["blacklist_skipped"] >= 2
    assert not any("BACKUP" in n.upper() for n in _names(plans))


def _index():
    return {"categories": {"1": {"name": "PL| OGÓLNE"}, "2": {"name": "PL| SPORT 8K"}},
            "channels": [{"cat": "1", "raw": "PL TVN 8K", "key": "tvn"}, {"cat": "1", "raw": "PL TVN HD", "key": "tvn"},
                         {"cat": "2", "raw": "PL POLSAT SPORT", "key": "ps"}, {"cat": "1", "raw": "TVP 1", "key": "tvp1"}]}


def test_blacklist_screen_add_preview_save(gui, monkeypatch):
    ui_lists = _ul()
    settings.init_config()
    settings.section().blacklist.value = "arabic"
    monkeypatch.setattr(ui_lists, "load_index", _index)
    s = gui.session
    got = []
    ui_lists.open_blacklist(s, lambda res=None, *a: got.append(res))
    scr = s.top()
    assert [r.id for r in scr.model.rows] == [ui_lists.BLACKLIST_ADD_ID, "ARABIC"]
    assert scr["description"].getText().startswith("Ukryje 0 kanałów z 4 u dostawcy.")
    scr._goto(0)
    scr._act_ok()                                                  # "+ Dodaj słowo…" -> klawiatura
    assert dialog_kind(s.top()) == "VirtualKeyBoard"
    s.answer("8k, ARABIC")
    assert [r.id for r in scr.model.rows] == [ui_lists.BLACKLIST_ADD_ID, "ARABIC", "8K"]
    assert "Ukryje 2 kanały z 4" in scr["description"].getText()   # TVN 8K + kategoria "SPORT 8K"
    scr._goto(1)
    scr._act_ok()                                                  # odznacz ARABIC
    scr._act_green()
    s.answer(False)                                                # "Zaktualizowac teraz?" - Nie
    assert settings.section().blacklist.value == "8K"
    assert got and got[0].extra["blacklist"] == "8K"


# ------------------------------------------------------------------ §17.8 EPG i logo z innego kanalu

@pytest.mark.parametrize("value,expected", [
    (SAT_REF, SAT_REF),
    ("1:0:19:3dcd:640:13e:820000:0:0:0:http%3a//x:Nazwa", SAT_REF),
    ("5002:0:1:2721:1:9cbd:504c0000:0:0:0:", "5002:0:1:2721:1:9CBD:504C0000:0:0:0:"),
    ("1:64:1:0:0:0:0:0:0:0::Separator", ""), ("1:0:1:0:0:0:0:0:0:0:", ""), ("bzdura", ""), (None, ""),
    ("1:0:19:XYZ:640:13E:820000:0:0:0:", ""),
])
def test_donor_ref_validation(value, expected):
    assert cleaner.donor_ref(value) == expected


def test_donor_ref_used_for_service_ids_and_skips_epg():
    ov = {"live:tvn": {"ref_from": SAT_REF, "ref_from_name": "TVN HD (Hot Bird)"}}
    plans, _s, _i = cleaner.process_live(_chans(), CATS, _opts(), _sel(), ov)
    bouquet.assign_refs(plans, "example.invalid", _opts())
    chs = [e for p in plans for e in p.entries if isinstance(e, Channel)]
    tvn = [c for c in chs if c.name == "PL TVN HD"][0]
    other = [c for c in chs if c.name == "PL POLSAT HD"][0]
    assert tvn.ref_from == SAT_REF and other.ref_from == ""
    assert (tvn.ref.sid, tvn.ref.tsid, tvn.ref.onid, tvn.ref.ns) == (0x3DCD, 0x640, 0x13E, 0x820000)
    assert tvn.ref.stype == 5002 and tvn.ref.picon_srp() == "1_0_1_3DCD_640_13E_820000_0_0_0"
    line = bouquet.render_bouquet(plans[0])
    assert "5002:0:1:3dcd:640:13e:820000:0:0:0:http%3a//example.invalid" in line
    index = {"tvn": "TVN.pl", "polsat": "Polsat.pl"}
    epg.map_channels(chs, None, _opts(), {"iptvepg": index})
    assert tvn.epg_ids == {} and other.epg_ids == {"iptvepg": "Polsat.pl"}   # program bierze od dawcy


def test_donor_also_in_thematic_layout():
    ov = {"live:tvn": {"ref_from": SAT_REF}}
    plans, _s, _i = cleaner.process_live(_chans(), CATS, _opts(bouquet_layout="thematic"), _sel(), ov)
    assert any(getattr(e, "ref_from", "") == SAT_REF for p in plans for e in p.entries)


def _write(name, text):
    with open(compat.path("/etc/enigma2/" + name), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def test_list_user_services_reads_bouquets(e2root):
    _write("bouquets.tv", '#NAME User - bouquets (TV)\n'
           '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.sat.tv" ORDER BY bouquet\n'
           '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.iptv.tv" ORDER BY bouquet\n'
           '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "../evil.tv" ORDER BY bouquet\n')
    _write("userbouquet.sat.tv", "#NAME Satelita\n#SERVICE 1:64:1:0:0:0:0:0:0:0::--- Polskie ---\n"
           "#DESCRIPTION --- Polskie ---\n#SERVICE %s\n#SERVICE 1:0:19:3DD0:640:13E:820000:0:0:0:\n"
           "#DESCRIPTION TVN HD\n" % SAT_REF)
    _write("userbouquet.iptv.tv", "#NAME Inne IPTV\n#SERVICE 4097:0:1:1:1:1:1:0:0:0:http%3a//x/1.ts:Kanal X\n"
           "#SERVICE 1:832:D:0:0:0:0:0:0:0:\n")
    names = {SAT_REF: "TVP 1 HD"}
    svc = bouquet.list_user_services(lambda ref: names.get(ref, ""))
    assert svc == [("TVP 1 HD", SAT_REF, "Satelita"),
                   ("TVN HD", "1:0:19:3DD0:640:13E:820000:0:0:0:", "Satelita"),
                   ("Kanal X", "4097:0:1:1:1:1:1:0:0:0:", "Inne IPTV")]
    assert "x/1.ts" not in repr(svc)


def test_donor_candidates_similar_first():
    ui_lists = _ul()
    svc = [("Polsat HD", "1:0:19:1:2:3:4:0:0:0:", "Sat"), ("TVN HD", "1:0:19:5:2:3:4:0:0:0:", "Sat"),
           ("TVN 24", "1:0:19:6:2:3:4:0:0:0:", "Sat")]
    got = ui_lists.donor_candidates("TVN", services=svc)
    assert [c[1] for c in got][:2] == ["TVN 24", "TVN HD"] and got[0][3] == 1.0
    assert got[-1][1] == "Polsat HD"


def test_donor_picker_saves_override(gui, monkeypatch):
    ui_lists = _ul()
    svc = [("TVN HD", SAT_REF, "Satelita")]
    monkeypatch.setattr(bouquet, "list_user_services", lambda name_fn=None, include_own=True: list(svc))
    s = gui.session
    done = []
    ui_lists.open_donor_picker(s, "tvn", "TVN", done.append)
    picker = s.top()
    assert isinstance(picker, ui_lists.PLMakerServicePicker)
    items = picker.model.items()
    assert items[0].display.startswith("Własne") and items[1].epg_id == SAT_REF
    assert "TVP 1 z satelity" in picker["description"].getText()
    picker._goto(1)
    picker._act_ok()
    assert done == [True]
    ov = ui_lists.load_overrides()
    assert ov["live:tvn"] == {"ref_from": SAT_REF, "ref_from_name": "TVN HD"}
    ui_lists.open_donor_picker(s, "tvn", "TVN", done.append)
    s.top()._goto(0)
    s.top()._act_ok()                                                # "Własne" usuwa zapozyczenie
    assert "live:tvn" not in ui_lists.load_overrides() and done[-1] is True


def test_channel_rows_show_and_save_donor():
    ui_lists = _ul()
    index = {"categories": {"1": {"name": "PL| OGÓLNE"}},
             "channels": [{"cat": "1", "sid": 1, "key": "tvn", "raw": "PL TVN HD", "name": "TVN HD", "kept": True}]}
    ov = {"live:tvn": {"ref_from": SAT_REF, "ref_from_name": "TVN (sat)"}}
    rows = ui_lists.channel_rows("1", index, ov)
    assert ui_lists.DONOR_TAG in rows[0].tags
    info = ui_lists.channel_info_text(rows[0], index, _opts(), None, service_info=lambda sid: ("", ""))
    assert "EPG i logo z kanału: TVN (sat)" in info
    rows[0].data["ref_from"] = None
    new = dict(ov)
    assert ui_lists.apply_channel_rows(new, rows) and "live:tvn" not in new


# ------------------------------------------------------------------ S8a: wszystkie zrodla programu TV

def test_epg_sources_all_rows_and_order_save(gui):
    ui_lists = _ul()
    settings.init_config()
    rows = ui_lists.epg_source_rows(_opts(), None, xtream=True)
    assert [r.id for r in rows] == ["iptvepg", "epgovh", "epgshare01", "openepg1", "openepg2", "provider"]
    ovh = rows[1]
    assert not ovh.on and "licencji" in ovh.confirm_on and ovh.label.startswith("epg.ovh")
    s = gui.session
    ui_lists.open_epg_sources(s)
    scr = s.top()
    scr._goto(2)                                                    # epgshare01
    scr.keyStartMove()
    scr._act_up()
    scr._act_up()
    scr._act_ok()
    scr._goto(1)                                                    # iptvepg teraz drugie; wlacz epg.ovh (3.)
    scr._goto(2)
    scr._act_ok()
    s.answer(True)                                                  # pytanie D18 - Tak
    scr._act_green()
    sect = settings.section()
    assert sect.epg_order.value.startswith("epgshare01,iptvepg,epgovh")
    assert sect.epg_ovh.value is True
    assert [k for _c, k in settings.epg_source_order()][:3] == ["epgshare01", "iptvepg", "epgovh"]


def test_settings_rows_for_17():
    s10 = dict((r[0], r) for r in settings.PAGES["S10c"])
    assert s10["open_blacklist"][2] == "S10b"
    assert "blacklist" in settings.CONFIG_KEYS and Options().blacklist == ""
    assert settings.label("open_blacklist") != "open_blacklist" and "BACKUP" in settings.description("open_blacklist")
