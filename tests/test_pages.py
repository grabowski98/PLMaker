# -*- coding: utf-8 -*-
# Testy deklaracji ekranow ustawien (UX_SPEC 1.1: 1, 4 S4-S14, 11; testy T23, T24, T25).
# settings.PAGES: {"S4": [(klucz, rodzaj, cel, warunek), ...]} - rodzaj "hdr" to naglowek sekcji (nieedytowalny).
from __future__ import annotations

import re

import pytest

from conftest import dialog_kind, dialog_text, widgets

settings = pytest.importorskip("PLMaker.settings")

PAGE_IDS = ("S4", "S5", "S8", "S9", "S10", "S10a", "S10c", "S10u", "S11", "S12", "S13", "S14", "S21", "S22")
S4_LABELS = ["Dostawca", "Bukiety kanałów", "Wersje kanału", "Dopisuj jakość do nazwy", "Kanały regionalne TVP3",
             "Program TV (EPG)", "Filmy i seriale w bukietach (tryb zgodności)", "Automatyczna aktualizacja kanałów", "Godzina aktualizacji kanałów",
             "Pilnowanie obrazu (watchdog)", "Więcej opcji", "Zaawansowane"]
FORBIDDEN = ("kanoniczn", "separator", "marker", "cache", "custom sid")
PL_LETTERS = set("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")


def _rows(page_id):
    assert page_id in settings.PAGES, page_id
    return list(settings.PAGES[page_id])


def _is_header(row):
    return len(row) > 1 and row[1] == "hdr"


def _label(key):
    v = settings.LABELS.get(key)
    if isinstance(v, (tuple, list)):
        v = v[0]
    return v


def _desc(key):
    v = settings.DESCRIPTIONS.get(key)
    if v is None and isinstance(settings.LABELS.get(key), (tuple, list)):
        v = settings.LABELS[key][1]
    return v


def _plain(label):
    return (label or "").replace("›", "").strip()


def _all_texts():
    out = []
    for k, v in settings.LABELS.items():
        out += [("LABELS", k, x) for x in (v if isinstance(v, (tuple, list)) else [v]) if isinstance(x, str)]
    for k, v in settings.DESCRIPTIONS.items():
        out.append(("DESCRIPTIONS", k, v))
    for k, choices in settings.CHOICES.items():
        for c in choices:
            out.append(("CHOICES", k, str(c[1])))
    return out


# ------------------------------------------------------------------ T23

def test_t23_all_pages_declared():
    for pid in PAGE_IDS:
        assert _rows(pid), pid


def test_t23_every_key_has_label_and_description():
    for pid in PAGE_IDS:
        for row in _rows(pid):
            key = row[0]
            assert key, (pid, row)
            assert _label(key) and _label(key).strip(), (pid, key)
            assert _desc(key) and _desc(key).strip(), (pid, key)
            assert _desc(key).count("\n") <= 1, (pid, key)           # najwyzej 2 linie w dolnym pasku


def test_t23_no_key_on_two_pages():
    seen = {}
    for pid in PAGE_IDS:
        for row in _rows(pid):
            if _is_header(row):
                continue
            assert row[0] not in seen, "%s na %s i %s" % (row[0], seen.get(row[0]), pid)
            seen[row[0]] = pid


def test_t23_first_screen_short_and_in_spec_order():
    rows = _rows("S4")
    assert len(rows) <= 12
    assert [_plain(_label(r[0])) for r in rows] == S4_LABELS
    for r in rows:
        if _plain(_label(r[0])) in ("Dostawca", "Bukiety kanałów", "Więcej opcji", "Zaawansowane"):
            assert _label(r[0]).rstrip().endswith("›"), r[0]


def test_t23_config_rows_exist_in_config_and_choices():
    keys = set(settings.CONFIG_KEYS)
    for pid in PAGE_IDS:
        for row in _rows(pid):
            if len(row) > 1 and row[1] == "cfg":
                assert row[0] in keys, (pid, row[0])


def test_t23_submenus_point_to_existing_screens():
    known_lists = {"S2:live", "S2:vod", "S2:series", "S2:thematic", "S7", "S8a", "S12a",
                   "S10q", "S10f", "S10b"}   # 1.2/2.0: ui_lists.open_quality_order / open_foreign / open_blacklist
    for pid in PAGE_IDS:
        for row in _rows(pid):
            if len(row) > 2 and row[1] == "sub":
                assert row[2] in settings.PAGES or row[2] in known_lists, (pid, row)


def test_section11_full_functionality_visible():
    """11.2-11.3: wszystkie wersje jakosci na pierwszym ekranie, 'Ten sam kanal w kilku bukietach' w Wiecej opcji."""
    s4 = [r[0] for r in _rows("S4")]
    assert "quality_pref" in s4
    qp = dict(settings.CHOICES["quality_pref"])
    assert {"order", "auto_test", "keep_all", "hd_first", "uhd_first"} <= set(qp)     # 1.2 (§14.6)
    assert "kolejności jakości" in qp["order"] and "testu" in qp["auto_test"]
    assert qp["keep_all"] == "wszystkie wersje"
    assert list(settings.CHOICES["quality_pref"])[0][0] == "order"
    s10 = [r[0] for pid in ("S10", "S10a", "S10c", "S10u") for r in _rows(pid)]   # 2.0: Wiecej opcji w grupach
    assert "dup_scope" in s10 and "bouquet_layout" in s10 and "new_categories" in s10
    assert [k for k, _l in settings.CHOICES["dup_scope"]] == ["once", "each"]
    assert "quality_pref" not in [r[0] for r in _rows("S14")]
    s8 = [r[0] for r in _rows("S8")]
    assert "epg_schedule" in s8 and "epg_time" in s8
    assert [k for k, _l in settings.CHOICES["epg_schedule"]] == ["after_update", "daily", "epgimport"]


def test_s14_has_spec_rows():
    labels = [_plain(_label(r[0])) for r in _rows("S14") if not _is_header(r)]
    for expected in ("Odtwarzacz kanałów", "Format strumienia", "Numery kanałów od dostawcy (custom_sid)",
                     "Dodatkowe kraje", "Identyfikator programu (User-Agent)", "Sprawdzaj certyfikat https",
                     "Równoległe zapytania o seriale", "Dopasowuj program po podobnych nazwach",
                     "Nazwy plików logo", "Katalog pamięci podręcznej", "Szczegółowy log"):
        assert expected in labels, expected
    headers = [_label(r[0]) for r in _rows("S14") if _is_header(r)]
    assert headers and all("Odtwarzanie" in h or "—" in h or "-" in h for h in headers[:1])


# ------------------------------------------------------------------ T24: slownik UI

def test_t24_dictionary_forbidden_words():
    for where, key, text in _all_texts():
        low = re.sub(r"\S*/\S*", "", text).lower()                # sciezki (np. /media/hdd/plmaker_cache) pomijamy
        for bad in FORBIDDEN:
            assert bad not in low, "%s[%s]: %r" % (where, key, text)
    # "EPG" i "VOD" tylko w parze z polskim opisem
    for where, key, text in _all_texts():
        if re.search(r"\bVOD\b", text):
            assert "Filmy (VOD)" in text or "filmy" in text.lower(), (where, key, text)


def test_t24_polish_letters_and_product_name():
    texts = _all_texts()
    assert sum(1 for _w, _k, t in texts if PL_LETTERS & set(t)) > 50
    for where, key, text in texts:
        for ascii_word in ("Kanaly", "Wiecej", "Usun ", "jakosc", "Zrodla", "Ogolne", "Swiateczne"):
            assert ascii_word not in text, "%s[%s]: %r" % (where, key, text)
        assert "PolIPTV" not in text, "%s[%s]: stara nazwa produktu (teraz PLMaker): %r" % (where, key, text)


# ------------------------------------------------------------------ T25: ostrzezenie przed Zaawansowanymi

def _config_rows(screen):
    w = widgets(screen).get("config")
    assert w is not None, "ekran ustawien bez listy 'config'"
    return w


def _goto(screen, label_prefix):
    w = _config_rows(screen)
    for i, entry in enumerate(list(w.list)):
        if str(entry[0]).startswith(label_prefix):
            if hasattr(w, "moveToIndex"):
                w.moveToIndex(i)
            if hasattr(w, "setCurrentIndex"):
                w.setCurrentIndex(i)
            w.index = i
            return i
    raise AssertionError("brak wiersza %r: %s" % (label_prefix, [e[0] for e in w.list]))


def _setup_pages(session, ui, page):
    return [s for s in session.history if isinstance(s, ui.PLMakerSetupPage)
            and page in [a for a in getattr(s, "fs_args", ((), {}))[0] if isinstance(a, str)]]


def test_more_options_opens_groups(gui):
    import importlib
    ui = importlib.import_module("PLMaker.ui")
    settings.init_config()
    # 30.11 (wlasciciel): "Więcej opcji" to lista grup - zielony "Otwórz", tytul z podpowiedzia, OK otwiera
    s10 = gui.session.open(ui.PLMakerGroupPage, "S10")
    assert s10["key_red"].text == "Wstecz" and s10["key_green"].text == "Otwórz"
    assert s10["key_yellow"].text == "" and "Wybierz grupę i naciśnij OK" in s10.title
    assert s10.select("Nazwy i układ bukietów")
    assert s10["description"].text.startswith("OK – otwórz: ")
    s10.keySelect()
    top = gui.session.top()
    assert isinstance(top, ui.PLMakerSetupPage) and top.page == "S10a"
    labels = [str(e[0]) for e in _config_rows(top).list]
    assert labels[0] == "Układ bukietów" and "Przedrostek nazw bukietów" in labels
    top.keyCancel()
    assert gui.session.top() is s10


def test_t25_advanced_warning_first_time(gui):
    import importlib
    ui = importlib.import_module("PLMaker.ui")
    settings.init_config()
    session = gui.session
    s4 = session.open(ui.PLMakerSetupPage, "S4")
    _goto(s4, "Zaawansowane")
    s4.keySelect()
    box = session.top()
    assert dialog_kind(box) == "MessageBox"
    text = dialog_text(box)
    assert "Ustawienia zaawansowane" in text and "Przywróć domyślne" in text
    assert getattr(box, "fs_args", ((), {}))[1].get("default", True) is False     # domyslnie Nie
    session.answer(False)                                     # "Nie" nie otwiera ekranu
    assert session.top() is s4
    assert not _setup_pages(session, ui, "S14")
    s4.keySelect()                                            # nadal nie wszedl - pyta znowu
    assert dialog_kind(session.top()) == "MessageBox"
    session.answer(True)
    s14 = session.top()
    assert isinstance(s14, ui.PLMakerSetupPage) and _setup_pages(session, ui, "S14")
    texts = " ".join(t for t in (getattr(w, "text", "") for w in widgets(s14).values()) if isinstance(t, str))
    assert "Uwaga! Zmiany tutaj mogą popsuć odbieranie kanałów." in texts
    s14.close()
    assert session.top() is s4
    n_boxes = len(session.opened("MessageBox"))
    s4.keySelect()                                            # drugie wejscie w tym samym otwarciu - bez pytania
    assert len(session.opened("MessageBox")) == n_boxes
    assert isinstance(session.top(), ui.PLMakerSetupPage) and session.top() is not s4


def test_s11_example_reads_index_once(gui, monkeypatch):
    """Audyt lens-gui-blocking: strzalki na S11 nie czytaja przy kazdym kroku calego channels_index.json
    i selection.json w watku GUI (sekunda zamrozenia obrazu na dekoderze) - raz na ekran."""
    import importlib
    ui = importlib.import_module("PLMaker.ui")
    settings.init_config()
    index = {"channels": [{"raw": "PL| KANAŁ %d HD" % i, "cat": str(i % 5)} for i in range(2000)]}
    reads, sels = [], []
    monkeypatch.setattr(settings, "load_channels_index", lambda *a, **k: reads.append(1) or index)
    real_sel = ui.load_selection
    monkeypatch.setattr(ui, "load_selection", lambda *a, **k: sels.append(1) or real_sel(*a, **k))
    s11 = gui.session.open(ui.PLMakerSetupPage, "S11")
    _goto(s11, "Usuń znaki z początku")
    for _i in range(5):
        s11.keyRight()
        s11._entryChanged()                                   # notifier ConfigList na Enigmie
    assert s11._currentKey() == "name_strip_start"
    s11.keyYellow()
    text = s11["top"].text
    assert "Przykład z Twojej listy:" in text and "Zmieni się" in text
    assert len(reads) == 1 and len(sels) <= 1


def test_s12_save_keeps_favourite_channels_saved_meanwhile(gui):
    """Audyt lens-persistence: S12 zapisuje tylko swoje pola ulubionych na swiezo wczytanym selection.json -
    nie cofa kanalow wybranych w S12a (ani wyboru z S2/aktualizacji) zapisanych po otwarciu S12."""
    import importlib
    ui = importlib.import_module("PLMaker.ui")
    selection = importlib.import_module("PLMaker.selection")
    settings.init_config()
    s12 = gui.session.open(ui.PLMakerSetupPage, "S12")
    s12._selection()                                          # wybor wczytany przy otwarciu ekranu
    s = selection.load()                                      # S12a zapisuje kanaly w trakcie
    s.favourites.keys = ["kanal-a", "kanal-b"]
    selection.save(s)
    s12.keySave()
    sel = selection.load()
    assert sel.favourites.keys == ["kanal-a", "kanal-b"]