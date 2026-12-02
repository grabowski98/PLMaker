# -*- coding: utf-8 -*-
# Testy ekranow list (UX_SPEC 1.1: 2, S2, S3, S12a, S19, 11; testy T20, T21, T22, T26, T29).
# Ekrany sa sterowane jak pilotem: akcje z mapy PLMakerActions (keymap.xml), dialogi (MessageBox, ChoiceBox,
# VirtualKeyBoard) obsluguje FakeSession z conftest. Dane: prawdziwe nazwy z provider_names_2026-11-30.tsv
# na atrapie panelu Xtream (example.invalid, testuser/testpass).
from __future__ import annotations

import importlib
import os
import re
import threading

import pytest

from conftest import (FakeHttp, TEST_BASE, TEST_PASS, TEST_USER, choice_label, dialog_choices, dialog_kind,
                      dialog_text, press, screen_actions, screen_texts, tsv_categories, tsv_category_id,
                      tsv_routes, widgets)

from PLMaker import compat
from PLMaker.model import Options, SourceConfig

settings = pytest.importorskip("PLMaker.settings")
selection = pytest.importorskip("PLMaker.selection")
model = pytest.importorskip("PLMaker.model")
cleaner = pytest.importorskip("PLMaker.cleaner")
worker = pytest.importorskip("PLMaker.worker")

OGOLNE = "PL| OGÓLNOTEMATYCZNE HD/RAW"
SPORT = "PL| SPORTOWE HD/RAW"
LINK = "%s/get.php?username=%s&password=%s&type=m3u_plus" % (TEST_BASE, TEST_USER, TEST_PASS)
EPG_ROUTES = [(r"iptv-epg\.org", "epg_coverage_iptvepg.xml"), (r"epgshare01", "epg_coverage_epgshare01.xml")]


# ------------------------------------------------------------------ pomocnicze

@pytest.fixture
def env(gui, monkeypatch, secrets):
    """GUI + link u dostawcy (atrapa TSV) + config; ui_lists importowany na atrapach Enigmy."""
    http = FakeHttp(routes=EPG_ROUTES + tsv_routes())
    monkeypatch.setattr(worker.provider, "HttpClient", lambda options, cancel=None: http)
    settings.init_config()
    gui.http = http
    gui.ui_lists = importlib.import_module("PLMaker.ui_lists")
    return gui


def _save_link():
    settings.save_source(SourceConfig(link=LINK, name="example.invalid"))


def _update_preview(epg_on=False):
    """Aktualizacja w trybie podgladu - zapisuje channels_index.json (jak przed otwarciem S3/S12a)."""
    o = settings.get_options()
    o.epg_enabled = epg_on
    o.picons_enabled = False
    req = worker.UpdateRequest(mode="manual", options=o, source=SourceConfig(link=LINK), apply=False)
    res, _ = worker.run_pipeline(req, lambda p: None, threading.Event())
    assert res.ok, res.error
    return res


def _rows_from_tsv():
    return [model.SelItem(id=cid, provider_name=name, on=not cleaner.is_ppv_category(name))
            for cid, name in tsv_categories()]


def _result_rows(result):
    rows = getattr(result, "rows", result)
    return list(rows)


def _row_name(r):
    return getattr(r, "original", "") or getattr(r, "provider_name", "") or getattr(r, "label", "")


def _list_texts(screen):
    """Teksty z wierszy list (MultiContentEntryText(text=...) albo zwykle napisy/krotki)."""
    out = []

    def walk(x):
        if isinstance(x, str):
            out.append(x)
        elif isinstance(x, (list, tuple)):
            for y in x:
                walk(y)
        elif hasattr(x, "kwargs"):
            t = x.kwargs.get("text")
            if isinstance(t, str):
                out.append(t)
            for a in getattr(x, "args", ()):
                if isinstance(a, str):
                    out.append(a)
    for w in widgets(screen).values():
        walk(getattr(w, "list", None))
    return out


def _down(screen, n):
    for _ in range(n):
        press(screen, "down")


def _answer_until_closed(session, screen, answers):
    """Odpowiada na kolejne dialogi (tekst -> wartosc) az ekran sie zamknie."""
    for _ in range(10):
        top = session.top()
        if top is None or (top is not screen and screen not in [e[0] for e in session.stack]):
            return
        kind = dialog_kind(top)
        if not kind:
            return
        text = dialog_text(top)
        for prefix, value in answers:
            if prefix in text:
                session.answer(value)
                break
        else:
            raise AssertionError("nieoczekiwany dialog: %r" % text)


# ------------------------------------------------------------------ T20: zolty/niebieski przy wyszukiwaniu

def test_t20_yellow_blue_only_visible_when_filtered(env):
    ul, session = env.ui_lists, env.session
    got = []
    scr = session.openWithCallback(lambda *r: got.append(r), ul.PLMakerChecklist, mode="live",
                                   title="Bukiety kanałów", items=_rows_from_tsv())
    assert "Zaznacz wszystkie" in screen_texts(scr) and "Odznacz wszystkie" in screen_texts(scr)
    press(scr, "text")
    assert dialog_kind(session.top()) == "VirtualKeyBoard"
    session.answer("sport")
    assert "Zaznacz widoczne" in screen_texts(scr) and "Odznacz widoczne" in screen_texts(scr)
    assert any("Szukaj: sport" in t for t in screen_texts(scr))
    press(scr, "blue")                                        # odznacz tylko widoczne
    press(scr, "green")
    _answer_until_closed(session, scr, [("Zaktualizować teraz?", False)])
    assert got and got[0][0] is not None
    rows = dict((_row_name(r), r.on) for r in _result_rows(got[0][0]))
    for _cid, name in tsv_categories():
        if "sport" in name.lower():
            assert rows[name] is False, name                  # SPORTOWE, CANAL+ ONLINE SPORT, EUROSPORTS, TVN SPORT
        else:
            assert rows[name] is (not cleaner.is_ppv_category(name)), name


def test_t20_yellow_selects_only_visible(env):
    ul, session = env.ui_lists, env.session
    items = _rows_from_tsv()
    for it in items:
        it.on = False
    got = []
    scr = session.openWithCallback(lambda *r: got.append(r), ul.PLMakerChecklist, mode="live",
                                   title="Bukiety kanałów", items=items)
    press(scr, "text")
    session.answer("tvn")
    press(scr, "yellow")
    press(scr, "text")
    session.answer("")                                       # pusty tekst = wszystko
    assert "Zaznacz wszystkie" in screen_texts(scr)
    press(scr, "green")
    _answer_until_closed(session, scr, [("Zaktualizować teraz?", False)])
    on = sorted(_row_name(r) for r in _result_rows(got[0][0]) if r.on)
    assert on == sorted(n for _c, n in tsv_categories() if "tvn" in n.lower())


# ------------------------------------------------------------------ T21: przesuwanie, nazwa, przywrocenie

def _open_s2(env, sel=None):
    got = []
    env.ui_lists.open_categories(env.session, "live", callback=lambda *r: got.append(r), sel=sel, persist=True)
    scr = env.session.top()
    assert isinstance(scr, env.ui_lists.PLMakerChecklist)
    return scr, got


def test_t21_move_rename_restore_saved_in_selection(env):
    _save_link()
    session = env.session
    scr, got = _open_s2(env)
    session.run_timers()
    sport_pos = [n for _c, n in tsv_categories()].index(SPORT)
    _down(scr, sport_pos)
    press(scr, "menu")
    session.choose("Zmień nazwę")
    assert dialog_kind(session.top()) == "VirtualKeyBoard"
    session.answer("Moje sportowe")
    press(scr, "menu")
    session.choose("Przesuń")
    assert "Przesuwanie" in scr.title
    for _ in range(sport_pos):
        press(scr, "up")
    press(scr, "ok")                                          # OK konczy przesuwanie
    assert "Przesuwanie" not in scr.title
    press(scr, "green")
    _answer_until_closed(session, scr, [("Zaktualizować teraz?", False)])
    sel = selection.load()
    assert sel.live.custom_order is True
    first = sel.live.items[0]
    assert first.provider_name == SPORT and first.name == "Moje sportowe"
    assert [it.provider_name for it in sel.live.items[1:3]] == [OGOLNE, "PL| INFORMACYJNE HD/RAW"]

    # przywrocenie nazwy dostawcy (wiersz jest teraz pierwszy)
    scr, got = _open_s2(env)
    session.run_timers()
    press(scr, "menu")
    labels = [choice_label(e) for e in dialog_choices(session.top())]
    assert "Przywróć nazwę dostawcy" in labels
    session.choose("Przywróć nazwę dostawcy")
    press(scr, "green")
    _answer_until_closed(session, scr, [("Zaktualizować teraz?", False)])
    sel = selection.load()
    assert sel.live.items[0].provider_name == SPORT and sel.live.items[0].name is None
    assert sel.live.custom_order is True


def test_s2_cancel_with_changes_asks(env):
    _save_link()
    session = env.session
    scr, got = _open_s2(env)
    session.run_timers()
    press(scr, "ok")                                          # zmiana kratki
    press(scr, "red")
    assert dialog_kind(session.top()) == "MessageBox" and "Odrzucić zmiany?" in dialog_text(session.top())
    session.answer(True)
    assert got and got[0][0] is None
    assert not os.path.exists(compat.path("/etc/enigma2/plmaker/selection.json")) or \
        sum(1 for it in selection.load().live.items if it.on) in (0, 18)


def test_s2_info_category_details_with_reasons(env):
    """11.5: INFO na bukiecie - oryginalna nazwa, ID, liczba kanalow przed/po odfiltrowaniu i powody."""
    _save_link()
    _update_preview()
    session = env.session
    env.ui_lists.open_categories(session, "live", persist=False)
    scr = session.top()
    session.run_timers()
    press(scr, "info")
    text = dialog_text(session.top())
    assert "U dostawcy: %s" % OGOLNE in text
    assert "ID: %s" % tsv_category_id(OGOLNE) in text
    m = re.search(r"Kanały: (\d+).*?Po usunięciu powtórzeń: (\d+)", text, re.S)
    assert m, text
    before, after = int(m.group(1)), int(m.group(2))
    assert before == 73 and 0 < after < before
    reasons = [int(x) for x in re.findall(r"^\s*[–-] .*?: (\d+)\s*$", text, re.M)]
    assert reasons and sum(reasons) == before - after, text   # kazdy odfiltrowany kanal ma powod


# ------------------------------------------------------------------ T22: wybor kanalow do ulubionych

def test_t22_channel_picker_search_selected_view_move(env):
    _save_link()
    _update_preview()
    session = env.session
    got = []
    env.ui_lists.open_favourites_picker(session, callback=lambda *r: got.append(r), persist=True)
    scr = session.top()
    assert isinstance(scr, env.ui_lists.PLMakerChannelPicker)
    k_tvn24, k_tvp1 = cleaner.channel_key("TVN 24"), cleaner.channel_key("TVP 1")
    press(scr, "yellow")                                      # zolty = Szukaj (wyjatek od D11)
    session.answer("tvn24")
    press(scr, "ok")
    press(scr, "text")                                        # TEXT tez szuka
    session.answer("tvp 1")
    press(scr, "ok")
    assert any("Szukaj: tvp 1" in t for t in screen_texts(scr))
    press(scr, "yellow")
    session.answer("")
    press(scr, "blue")                                        # tylko zaznaczone, w kolejnosci bukietu
    _down(scr, 1)
    press(scr, "menu")
    session.choose("Przesuń")
    press(scr, "up")
    press(scr, "ok")
    press(scr, "green")
    assert got and got[0][0] == [k_tvp1, k_tvn24]
    assert selection.load().favourites.keys == [k_tvp1, k_tvn24]


def test_t22_picker_before_first_update(env):
    session = env.session
    env.ui_lists.open_favourites_picker(session, persist=False)
    texts = " ".join(screen_texts(session.top()))
    assert "Lista kanałów pojawi się po pierwszej aktualizacji." in texts or \
        "Lista kanałów pojawi się po pierwszej aktualizacji." in dialog_text(session.top())


# ------------------------------------------------------------------ T29: INFO kanalu z powodem wyboru wersji

def test_t29_channel_info_has_version_reason(env):
    _save_link()
    _update_preview()
    session = env.session
    env.ui_lists.open_channels(session, tsv_category_id(OGOLNE))
    scr = session.top()
    assert isinstance(scr, env.ui_lists.PLMakerChecklist)
    assert "OGÓLNOTEMATYCZNE" in scr.title
    press(scr, "text")
    session.answer("tvn")
    press(scr, "info")
    box = session.top()
    text = dialog_text(box) or " ".join(screen_texts(box))
    for needed in ("PL TVN HD", "PL TVN RAW", "OGÓLNOTEMATYCZNE", "kolejności jakości", "ID usługi", "Program TV"):
        assert needed in text, (needed, text)
    assert re.search(r"HD.*(wygra|lepsz|zamiast).*RAW|RAW.*(przegra|gorsz)", text, re.S | re.I), text
    assert TEST_PASS not in text and "http" not in text


def _assign_epg(env, scr, query, downs):
    """S3: MENU -> Przypisz program TV… -> (opcjonalnie szukaj) -> `downs` x w dol -> OK.
    Na gorze listy kandydatow stoja "Automatycznie" i "Bez programu TV" (UX_SPEC 11.1)."""
    session = env.session
    press(scr, "menu")
    session.choose("Przypisz program TV")
    picker = session.top()
    assert isinstance(picker, env.ui_lists.PLMakerEpgPicker)
    session.run_timers()
    texts = " ".join(screen_texts(picker))
    assert "Najpierw zrób aktualizację" not in texts
    if query:
        press(picker, "text")
        session.answer(query)
        session.run_timers()
    for _ in range(5):                                        # CH+ do poczatku listy (kursor moze stac
        press(picker, "pageUp")                               # na obecnym przypisaniu)
    _down(picker, downs)
    press(picker, "ok")
    assert session.top() is scr


def test_t27_s3_assign_epg_manual_then_none(env):
    _save_link()
    o = settings.get_options()
    o.epg_enabled, o.picons_enabled = True, False
    res, _ = worker.run_pipeline(worker.UpdateRequest(mode="manual", options=o, source=SourceConfig(link=LINK)),
                                 lambda p: None, threading.Event())
    assert res.ok, res.error
    session = env.session
    key = "live:" + cleaner.channel_key("TVN")
    env.ui_lists.open_channels(session, tsv_category_id(OGOLNE))
    scr = session.top()
    press(scr, "text")
    session.answer("tvn")
    _assign_epg(env, scr, "TVN24", 2)                         # pierwszy kandydat po wyszukaniu
    assert "EPG ręcznie" in " ".join(_list_texts(scr))                             # znacznik w wierszu S3 (11.1)
    press(scr, "green")
    _answer_until_closed(session, scr, [("Zaktualizować teraz?", False)])
    assert settings.load_overrides()[key]["epg_id"] == "TVN24.pl"

    env.ui_lists.open_channels(session, tsv_category_id(OGOLNE))
    scr = session.top()
    press(scr, "text")
    session.answer("tvn")
    _assign_epg(env, scr, "", 1)                              # "Bez programu TV"
    press(scr, "green")
    _answer_until_closed(session, scr, [("Zaktualizować teraz?", False)])
    assert settings.load_overrides()[key]["epg_id"] == ""

    env.ui_lists.open_channels(session, tsv_category_id(OGOLNE))
    scr = session.top()
    press(scr, "text")
    session.answer("tvn")
    _assign_epg(env, scr, "", 0)                              # "Automatycznie" usuwa reczne przypisanie
    press(scr, "green")
    _answer_until_closed(session, scr, [("Zaktualizować teraz?", False)])
    assert "epg_id" not in settings.load_overrides().get(key, {})


def test_epg_picker_without_index_says_update_first(env):
    session = env.session
    env.ui_lists.assign_epg(session, cleaner.channel_key("TVN"), "TVN")
    session.run_timers()
    top = session.top()
    texts = " ".join(screen_texts(top)) + " " + dialog_text(top)
    assert "Najpierw zrób aktualizację, żeby pobrać listę programów TV." in texts


# ------------------------------------------------------------------ T26: kreator, sciezka "tylko link"

_WIZARD_ENTRIES = ("open_wizard", "start_wizard", "run_wizard", "start")


def _start_wizard(session):
    uw = importlib.import_module("PLMaker.ui_wizard")
    for name in _WIZARD_ENTRIES:
        fn = getattr(uw, name, None)
        if callable(fn):
            fn(session)
            return uw
    cls = getattr(uw, "PLMakerWizard", None)
    assert cls is not None, "ui_wizard: brak funkcji startowej (%s) ani klasy PLMakerWizard" % (_WIZARD_ENTRIES,)
    session.open(cls)
    return uw


def _press_any(screen, key):
    acts = screen_actions(screen)
    if key not in acts:
        for w in widgets(screen).values():
            a = getattr(w, "actions", None)
            if isinstance(a, dict) and key in a:
                acts = a
                break
    if key in acts:
        acts[key]()
        return True
    return False


def test_t26_wizard_link_only_path(env):
    session = env.session
    with open(compat.path("/tmp/plmaker_link.txt"), "w", encoding="utf-8") as f:
        f.write(LINK + "\n")
    _start_wizard(session)
    steps, texts_seen = set(), []
    for _ in range(300):
        session.run_timers()
        top = session.top()
        if top is None:
            break
        for s in session.history:
            m = re.search(r"krok (\d) z 6", getattr(s, "title", "") or "")
            if m:
                steps.add(int(m.group(1)))
        kind = dialog_kind(top)
        if kind == "MessageBox":
            text = dialog_text(top)
            texts_seen.append(text)
            if "Przerwać konfigurację" in text:
                session.answer(False)
            elif "Zaktualizować teraz" in text:
                session.answer(False)
            else:
                session.answer(True)                          # "Znaleziono link…? Tak", "Usunąć plik…? Tak", OK
            continue
        if kind == "ChoiceBox":
            session.answer(dialog_choices(top)[0])
            continue
        if kind:
            raise AssertionError("kreator nie powinien otwierac %s na sciezce 'tylko link'" % kind)
        title = getattr(top, "title", "") or ""
        m = re.search(r"krok (\d) z 6", title)
        if m:
            steps.add(int(m.group(1)))
        before = (top, title, len(session.history))
        assert _press_any(top, "green"), "ekran %s bez zielonego" % type(top).__name__
        session.run_timers()
        if (session.top(), getattr(session.top(), "title", ""), len(session.history)) == before:
            raise AssertionError("zielony nic nie zrobil na %s (%r)" % (type(top).__name__, title))
    assert session.top() is None, "kreator nie zakonczyl sie: %r" % (session.top(),)
    assert steps == {1, 2, 3, 4, 5, 6}, steps
    assert settings.load_source().link == LINK                 # link zapisany
    assert not os.path.exists(compat.path("/tmp/plmaker_link.txt"))
    sel = selection.load()
    assert sum(1 for it in sel.live.items if it.on) == 18      # wstepne zaznaczenie 5.4
    assert sorted(sel.regional) == sorted(k for k, _l in model.REGIONAL_CITIES)
    assert any("Preview" in type(s).__name__ for s in session.history)   # aktualizacja z podgladem
    etc = os.listdir(compat.path("/etc/enigma2"))
    assert any(re.match(r"userbouquet\.plmaker_live_c[0-9a-z_]+\.tv$", f) for f in etc)
    opts = settings.get_options()
    assert opts.epg_enabled is True and opts.auto_update is True and list(opts.auto_time) == [4, 30]
    assert opts.vod_enabled is False and opts.series_enabled is False
    assert any(t.startswith("Gotowe!") for t in texts_seen)
    for t in texts_seen:
        assert TEST_PASS not in t and TEST_USER not in t


# ------------------------------------------------------------------ audyt lens-persistence: zapis wyboru w trakcie aktualizacji

def test_update_does_not_overwrite_selection_saved_meanwhile(env, monkeypatch):
    """Aktualizacja w tle nie nadpisuje selection.json kopia wczytana na starcie: wybor zapisany w tym czasie
    z S2/S7 zostaje, a uzytkownik dostaje podpowiedz, ze wejdzie przy nastepnej aktualizacji."""
    _save_link()
    _update_preview()                                          # pierwszy przebieg tworzy selection.json
    city = model.REGIONAL_CITIES[0][0]
    real_live = worker._live_v11
    toggled = {}

    def live_then_gui_save(*a, **k):                          # zapis z ekranu w trakcie aktualizacji
        out = real_live(*a, **k)
        s = selection.load()
        s.live.items[0].on = not s.live.items[0].on
        toggled["id"], toggled["on"] = s.live.items[0].id, s.live.items[0].on
        s.regional = [city]
        selection.save(s)
        return out
    monkeypatch.setattr(worker, "_live_v11", live_then_gui_save)
    res = _update_preview()
    sel = selection.load()
    assert sel.regional == [city]
    assert [it.on for it in sel.live.items if it.id == toggled["id"]] == [toggled["on"]]
    assert worker.SELECTION_CHANGED_TEXT in res.warnings
    assert os.path.exists(compat.path(worker.CHANNELS_INDEX_PATH))   # indeks kanalow i tak zapisany


def test_s2_save_keeps_parts_changed_meanwhile(env):
    """S2 otwarte przed koncem aktualizacji (albo obok innego ekranu) zapisuje tylko swoja grupe - nie cofa
    zmian zapisanych w selection.json w miedzyczasie."""
    _save_link()
    session = env.session
    scr, got = _open_s2(env)
    session.run_timers()
    city = model.REGIONAL_CITIES[0][0]
    s = selection.load()                                       # w tym czasie: inny ekran / koniec aktualizacji
    s.regional = [city]
    s.favourites.keys = ["ulubiony-w-tle"]
    selection.save(s)
    press(scr, "blue")                                         # odznacz wszystkie
    press(scr, "green")
    _answer_until_closed(session, scr, [("Nie wybrano żadnego bukietu", True), ("Zaktualizować teraz?", False)])
    sel = selection.load()
    assert sel.regional == [city] and sel.favourites.keys == ["ulubiony-w-tle"]
    assert sel.live.items and not any(it.on for it in sel.live.items)