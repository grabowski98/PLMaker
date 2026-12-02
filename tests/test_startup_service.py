# -*- coding: utf-8 -*-
# Martwy kanal startowy Enigmy (test na dekoderze 01.12.2026): config.servicelist.startupservice wskazywal stary
# kanal IPTV innej wtyczki (4097, "TVN24 HD") spoza bukietow - po restarcie nic sie nie wlaczalo.
# Dane syntetyczne (example.invalid, testuser/testpass). GPL-2.0-or-later
from __future__ import annotations

import io as _io
import logging
import os
import types

from conftest import TEST_PASS
from PLMaker import cli, compat, remote, settings, startup, uisafe, watchdog
from PLMaker import player as pdata

IN_BOUQUET = "5002:0:1:1:0:0:0:0:0:0:http%3a//example.invalid%3a8080/live/testuser/testpass/1001.ts:TVP 1 HD"
# ten sam kanal: inny typ, nazwa i wielkosc liter kodowania, SID z zerem wiodacym -> obecny
SAME_OTHER_TYPE = "4097:0:1:01:0:0:0:0:0:0:http%3A//example.invalid%3A8080/live/testuser/testpass/1001.ts:TVP1"
DEAD = "4097:0:1:2A:0:0:0:0:0:0:http%3a//old.invalid/live/u/p/24.ts:TVN24 HD"
DVB = "1:0:19:1:1:1:C00000:0:0:0:"


def _bouquets(e2root, radio_ref=None):
    e2 = compat.path(compat.ETC_E2)
    with open(os.path.join(e2, "bouquets.tv"), "a", encoding="utf-8") as f:
        f.write('#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.plmaker_live.tv" ORDER BY bouquet\n')
    with open(os.path.join(e2, "userbouquet.plmaker_live.tv"), "w", encoding="utf-8") as f:
        f.write("#NAME PLMaker\n#SERVICE %s\n#DESCRIPTION TVP 1 HD\n" % IN_BOUQUET)
    if radio_ref:
        with open(os.path.join(e2, "bouquets.radio"), "w", encoding="utf-8") as f:
            f.write('#SERVICE 1:7:2:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.r.radio" ORDER BY bouquet\n')
        with open(os.path.join(e2, "userbouquet.r.radio"), "w", encoding="utf-8") as f:
            f.write("#NAME R\n#SERVICE %s\n" % radio_ref)


class El(object):
    def __init__(self, value=""):
        self.value = value
        self.saved = 0

    def save(self):
        self.saved += 1


class CfgFile(object):
    def __init__(self):
        self.saves = 0

    def save(self):
        self.saves += 1


def _cfg(start="", standby=None):
    sl = types.SimpleNamespace(startupservice=El(start))
    if standby is not None:
        sl.startupservice_onstandby = El(standby)
    return types.SimpleNamespace(servicelist=sl)


# ---------------------------------------------------------------- wykrywanie

def test_dead_detection_present_absent_non_iptv_empty(e2root):
    _bouquets(e2root)
    assert startup.check_startup_service(_cfg(IN_BOUQUET)) == []
    assert startup.check_startup_service(_cfg(SAME_OTHER_TYPE)) == []        # typ, kodowanie, nazwa bez znaczenia
    assert startup.check_startup_service(_cfg(DEAD)) == [("startupservice", DEAD)]
    assert startup.check_startup_service(_cfg(DVB)) == []                    # kanal z tunera - nie ruszamy
    assert startup.check_startup_service(_cfg("")) == []
    assert startup.check_startup_service(_cfg(DEAD, standby=True)) == [("startupservice", DEAD)]


def test_onstandby_flag_is_not_a_channel(e2root):
    # OpenATV: startupservice_onstandby = ConfigYesNo ("takze po wybudzeniu"), nie referencja kanalu
    _bouquets(e2root)
    lines = startup.status_lines(_cfg(DEAD, standby=True))
    assert not [ln for ln in lines if "bez nazwy" in ln or "po wybudzeniu" in ln]


def test_dead_detection_reads_radio_bouquets(e2root):
    radio = "4097:0:2:7:0:0:0:0:0:0:http%3a//example.invalid/radio.mp3:Radio"
    _bouquets(e2root, radio_ref=radio)
    assert startup.check_startup_service(_cfg(radio)) == []


def test_normalize_ref_ignores_type_name_and_encoding():
    assert startup.normalize_ref(IN_BOUQUET) == startup.normalize_ref(SAME_OTHER_TYPE)
    assert startup.normalize_ref(IN_BOUQUET) != startup.normalize_ref(DEAD)
    assert startup.normalize_ref("1:0:1") == ""


# ---------------------------------------------------------------- czyszczenie

def test_clear_sets_empty_and_saves_configfile(fake_enigma):
    cfg, cf = _cfg(DEAD, standby=True), CfgFile()
    assert startup.clear_startup_service(cfg, cf) == ["startupservice"]
    assert cfg.servicelist.startupservice.value == "" and cfg.servicelist.startupservice.saved == 1
    assert cfg.servicelist.startupservice_onstandby.value is False      # ConfigYesNo - bool, nie ""
    assert cf.saves == 1
    assert startup.clear_startup_service(cfg, cf) == [] and cf.saves == 1   # juz pusty - bez zapisu


# ---------------------------------------------------------------- polecenie plmaker startup

def test_cli_startup_status_reads_settings_file_without_secrets(e2root):
    _bouquets(e2root)
    with open(compat.path(startup.SETTINGS_FILE), "w", encoding="utf-8") as f:
        f.write("config.servicelist.startupservice=%s\n" % DEAD)
    out = _io.StringIO()
    assert cli.main(["startup"], io=cli.IO(out=out, err=_io.StringIO())) == 0
    text = out.getvalue()
    assert "TVN24 HD" in text and "NIE MA GO" in text and "plmaker startup clear" in text
    assert "old.invalid" not in text and TEST_PASS not in text


def test_cli_startup_clear_trigger_is_handled_in_gui_watcher(e2root, fake_enigma, monkeypatch):
    out = _io.StringIO()
    rc = cli.cmd_startup(cli.IO(out=out, err=_io.StringIO()), ["clear"], wait_s=0, sleep=lambda s: None)
    assert rc == 0 and "Zlecono wyczyszczenie" in out.getvalue()
    p = remote.trigger_path()
    with open(p, "rb") as f:
        assert remote.parse_trigger(f.read()) == "startup_clear"
    calls = []
    monkeypatch.setattr(startup, "clear_startup_service", lambda *a: calls.append(a) or ["startupservice"])
    monkeypatch.setattr(remote, "start_update", lambda scope: (_ for _ in ()).throw(AssertionError(scope)))
    w = remote.TriggerWatcher()
    assert w.check() == "startup_clear"
    assert calls and not os.path.exists(p)
    assert any("wyczyszczono kanał startowy" in (x.get("text") or "") for x in fake_enigma.popups)


def test_parse_trigger_accepts_startup_clear():
    assert remote.parse_trigger(b"startup_clear\n") == "startup_clear"


# ---------------------------------------------------------------- pytanie po starcie

def test_prompt_once_yes_clears_no_is_remembered(e2root, fake_enigma, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    fake_enigma.modules["Screens.Standby"].inTryQuitMainloop = False
    _bouquets(e2root)
    opened = []
    monkeypatch.setattr(uisafe, "open_screen", lambda session, cb, cls, *a, **k: opened.append((cb, cls, a, k)))
    cfg, cf = _cfg(DEAD), CfgFile()
    p = startup.StartupPrompt(session=object(), cfg=cfg, configfile=cf)
    p.start()
    assert p.timer.interval == startup.PROMPT_DELAY_S * 1000
    p.timer.fire()
    assert len(opened) == 1
    cb, cls, args, kw = opened[0]
    assert cls.__name__ == "MessageBox" and args[0] == startup.QUESTION and args[1] == cls.TYPE_YESNO
    assert TEST_PASS not in caplog.text and "old.invalid" not in caplog.text

    cb(False)                                                   # NIE - zapamietane
    assert settings.load_state()[startup.IGNORED_KEY] == DEAD
    assert cfg.servicelist.startupservice.value == DEAD
    p2 = startup.StartupPrompt(session=object(), cfg=cfg, configfile=cf)
    p2.start()
    p2.timer.fire()
    assert len(opened) == 1                                     # ten sam ref - bez pytania

    other = DEAD.replace("24.ts", "25.ts")                      # inny martwy ref - pytamy znowu
    cfg.servicelist.startupservice.value = other
    p3 = startup.StartupPrompt(session=object(), cfg=cfg, configfile=cf)
    p3.start()
    p3.timer.fire()
    assert len(opened) == 2
    opened[1][0](True)                                          # TAK - czyszczenie + komunikat
    assert cfg.servicelist.startupservice.value == "" and cf.saves == 1
    assert any("wyczyszczono" in (x.get("text") or "") for x in fake_enigma.popups)


def test_prompt_not_shown_when_startup_ok(e2root, fake_enigma, monkeypatch):
    fake_enigma.modules["Screens.Standby"].inTryQuitMainloop = False
    _bouquets(e2root)
    opened = []
    monkeypatch.setattr(uisafe, "open_screen", lambda *a, **k: opened.append(a))
    for value in ("", DVB, IN_BOUQUET):
        p = startup.StartupPrompt(session=object(), cfg=_cfg(value), configfile=CfgFile())
        p.start()
        p.timer.fire()
    assert opened == []


# ---------------------------------------------------------------- watchdog: start dekodera

def _fake_enigma_ref(monkeypatch):
    import sys
    from test_20_aj_watchdog import Ref
    fake = types.ModuleType("enigma")
    fake.eServiceReference = Ref
    monkeypatch.setitem(sys.modules, "enigma", fake)


def _monitor(monkeypatch, last):
    from test_20_aj_watchdog import Clock, Nav, Session
    monkeypatch.setattr(pdata, "_active", [0])
    pdata.reset_store()
    nav = Nav()
    m = watchdog.SessionMonitor(Session(nav), options_getter=lambda: None, clock=Clock(), notify=lambda t: None,
                                last_service_getter=lambda: last)
    assert m.start()
    return m, nav


def test_boot_check_fires_when_dead_startup_ref_is_current_but_nothing_plays(e2root, monkeypatch):
    _fake_enigma_ref(monkeypatch)
    m, nav = _monitor(monkeypatch, IN_BOUQUET)
    try:
        nav.zap(DEAD)                       # Enigma "gra" martwy kanal startowy: jest ref i usluga, brak obrazu
        nav.pts = None
        nav.calls.clear()
        m.boot_timer.fire()
        assert nav.calls == [("play", IN_BOUQUET, False)]
        m.boot_timer.fire()                 # druga kontrola: juz ostatni kanal - bez drugiego playService
        assert nav.calls == [("play", IN_BOUQUET, False)]
    finally:
        m.stop()


def test_boot_check_leaves_playing_service_and_user_choice_alone(e2root, monkeypatch):
    _fake_enigma_ref(monkeypatch)
    m, nav = _monitor(monkeypatch, IN_BOUQUET)
    try:
        nav.zap(DEAD)
        nav.pts = 12                        # cos gra (pozycja) - nie ruszamy
        nav.calls.clear()
        m.boot_timer.fire()
        assert nav.calls == []
    finally:
        m.stop()
    m, nav = _monitor(monkeypatch, IN_BOUQUET)
    try:
        monkeypatch.setattr(pdata, "_active", [1])     # PLMaker Player gra film
        m.boot_timer.fire()
        assert nav.calls == []
    finally:
        m.stop()
    m, nav = _monitor(monkeypatch, SAME_OTHER_TYPE)
    try:
        nav.zap(IN_BOUQUET)                 # uzytkownik juz wlaczyl ten kanal (startuje) - bez drugiego startu
        nav.pts = None
        nav.calls.clear()
        m.boot_timer.fire()
        assert nav.calls == []
    finally:
        m.stop()
