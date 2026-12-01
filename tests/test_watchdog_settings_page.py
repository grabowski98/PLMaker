# -*- coding: utf-8 -*-
# Ustawienia -> "Pilnowanie obrazu (watchdog) ›" (S22): wiersze, widocznosc, zakresy, pierwsza proba 0 s,
# watchdog_check_cons=Nie -> bez zapytania do panelu. (GPL-2.0-or-later)
from __future__ import annotations

import pytest

from PLMaker import settings, ui, watchdog
from PLMaker.model import Options
from test_20_aj_watchdog import LIVE
from test_review2_watchdog_max1 import _plays, _wait, make  # noqa: F401 (fixture)

WD_KEYS = ["watchdog_enabled", "watchdog_seconds", "watchdog_first_delay", "watchdog_max_minutes",
           "watchdog_check_cons"]


def _opts(**kw):
    return type("O", (), kw)()


def test_s4_row_opens_watchdog_page():
    s4 = dict((r[0], r) for r in settings.PAGES["S4"])
    assert s4["open_watchdog"][1:3] == ("sub", "S22")
    assert settings.label("open_watchdog") == "Pilnowanie obrazu (watchdog) ›"
    assert "S22" in ui.PAGE_IDS and settings.PAGE_TITLES["S22"].endswith("Pilnowanie obrazu")
    assert [r[0] for r in settings.PAGES["S22"]] == WD_KEYS
    assert set(settings.RESET_KEYS["S22"]) == set(WD_KEYS)


def test_watchdog_keys_removed_from_player_page():
    s21 = [r[0] for r in settings.PAGES["S21"]]
    assert not [k for k in s21 if k.startswith("watchdog")]
    assert not [k for k in settings.RESET_KEYS["S21"] if k.startswith("watchdog")]


def test_sub_rows_visible_only_when_enabled():
    on = [r[0] for r in settings.page_rows("S22", {"watchdog_enabled": True}.get)]
    off = [r[0] for r in settings.page_rows("S22", {"watchdog_enabled": False}.get)]
    assert on == WD_KEYS and off == ["watchdog_enabled"]


def test_labels_ranges_and_defaults():
    assert settings.label("watchdog_enabled") == "Pilnowanie obrazu"
    assert settings.label("watchdog_seconds") == "Uznaj za zawieszony po (s)"
    assert settings.label("watchdog_first_delay") == "Pierwsza próba wznowienia po (s)"
    assert settings.label("watchdog_max_minutes") == "Próbuj wznawiać przez (min)"
    assert settings.label("watchdog_check_cons") == "Sprawdzaj wolne połączenie u dostawcy"
    assert "0 = od razu" in settings.description("watchdog_first_delay")
    assert "15, 20, 30" in settings.description("watchdog_first_delay")
    d = dict((k[0], k) for k in settings._DEFS)
    assert d["watchdog_seconds"][2:] == (10, (2, 120))
    assert d["watchdog_first_delay"][2:] == (10, (0, 60))
    assert d["watchdog_max_minutes"][2:] == (5, (1, 30))
    assert d["watchdog_check_cons"][1:3] == ("yesno", True)
    o = Options.defaults()
    assert (o.watchdog_first_delay, o.watchdog_seconds, o.watchdog_check_cons) == (10, 10, True)
    assert settings._validate_setting("watchdog_first_delay", 0) == 0
    assert settings._validate_setting("watchdog_first_delay", -5) == 0
    assert settings._validate_setting("watchdog_seconds", 1) == 2
    assert settings._validate_setting("watchdog_first_delay", 7) == 7     # istniejace wartosci zostaja


def test_summary_text():
    assert ui.watchdog_summary(True, 10, 0) == "wł., 10 s / od razu"
    assert ui.watchdog_summary(True, 10, 10) == "wł., 10 s / 10 s"
    assert ui.watchdog_summary(False, 10, 0) == "wył."


def test_monitor_clamps(make):
    t = make(opts=_opts(watchdog_seconds=1, watchdog_first_delay=-3, watchdog_max_minutes=99))
    assert (t.m.seconds, t.m.first_delay, t.m.max_minutes) == (2, 0, 30)
    t.m._options_getter = lambda: _opts(watchdog_first_delay=100)
    t.m._loadOptions()
    assert t.m.first_delay == 60 and t.m.check_cons is True


def test_delay_schedule_with_zero(make):
    t = make(opts=_opts(watchdog_first_delay=0))
    assert [t.m.live_delay_s(n) for n in range(1, 9)] == [0, 3, 10, 15, 20, 30, 30, 30]


def test_zero_first_delay_restarts_immediately_like_zap(make):
    t = make(opts=_opts(watchdog_first_delay=0))
    t.nav.zap(LIVE)
    t.nav.fire(t.m.ev["evEOF"])
    assert t.m.restarting and t.m.restart_timer.interval == 0
    assert "stop" in t.nav.calls                  # jak przelaczenie kanalu: stop + play
    assert t.notes == ["Strumień przerwany – wznawiam…"]
    _wait(t)
    assert _plays(t) == [("play", LIVE, True)]
    t.nav.fire(t.m.ev["evEOF"])
    assert t.m.restart_timer.interval == 3000


def test_check_cons_off_skips_api(make):
    t = make(max_conn=1, cons=[(1, 1)], opts=_opts(watchdog_check_cons=False))
    t.nav.zap(LIVE)
    t.nav.fire(t.m.ev["evEOF"])
    _wait(t)
    assert t.checks == [] and _plays(t) == [("play", LIVE, True)]


def test_check_cons_on_asks_api(make):
    t = make(max_conn=1, cons=[(0, 1)], opts=_opts(watchdog_check_cons=True, watchdog_first_delay=0))
    t.nav.zap(LIVE)
    t.nav.fire(t.m.ev["evEOF"])
    _wait(t)
    assert len(t.checks) == 1 and _plays(t) == [("play", LIVE, True)]
