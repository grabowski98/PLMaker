# -*- coding: utf-8 -*-
# Poprawki po tescie kompilacji eksperymentalnej na dekoderze (Zgemma H11.S, OpenATV 7.5.1, 01.12.2026):
# bledy B1-B10 z _research/test_eksperymentalne_box.md. Dane syntetyczne (example.invalid, testuser/testpass).
# GPL-2.0-or-later
from __future__ import annotations

import importlib
import logging
import os
import socket
import threading
import time
import types

import pytest

from conftest import TEST_BASE, TEST_PASS, TEST_USER, dialog_kind, widgets
from PLMaker import cleaner, compat, epg_catchup, relay, watchdog
from PLMaker import player as pdata
from PLMaker import recorder as rmod
from PLMaker.model import Channel

LIVE = "5002:0:1:1:0:0:0:0:0:0:http%3a//example.invalid%3a8080/live/testuser/testpass/1001.ts:TVP 1 HD"
NOW = 1764500000


@pytest.fixture
def relay_on():
    """Singleton przekaznika na losowym porcie (bez sieci do dostawcy)."""
    r = relay.start(port=0)
    assert r is not None
    yield r
    relay.stop()


def _relayed(r=None):
    out = relay.make_relay_ref(LIVE, r)
    assert "127.0.0.1" in out and "/live/" not in out
    return out


# ====================================================================== B1: referencja przez przekaznik

def test_b1_parse_iptv_ref_maps_relay_ref_back(relay_on):
    played = _relayed()
    info = pdata.parse_iptv_ref(played)
    assert info["id"] == 1001 and info["kind"] == pdata.KIND_LIVE and info["name"] == "TVP 1 HD"
    assert info["relay"] is True and info["ref"] == LIVE
    assert "/live/testuser/testpass/1001.ts" in info["url"]
    assert pdata.original_ref(played) == LIVE
    assert relay.unrelay_ref(played) == LIVE
    # zwykla referencja - bez zmian i bez pola "relay"
    assert "relay" not in pdata.parse_iptv_ref(LIVE)
    # nieznany token (np. po restarcie przekaznika) - bez zmian
    stale = played.replace(relay.token_of(played.split(":")[10].replace("%3a", ":")), "0" * 20)
    assert relay.unrelay_ref(stale) == stale


def test_b1_eventview_catchup_and_recorder_accept_relay_ref(relay_on, xtream_source, e2root, sync_threads,
                                                            secrets):
    played = _relayed()
    assert epg_catchup.stream_id_from_ref(played, xtream_source) == 1001
    rec = rmod.Recorder(path=os.path.join(e2root, "rec.json"), clock=lambda: NOW, free_bytes_fn=lambda p: 10 ** 12,
                        max_conn_getter=lambda: None, playing_getter=lambda: None, native=None,
                        notify=lambda t: None, source_getter=lambda: xtream_source,
                        directory=os.path.join(e2root, "movie"), downloader=lambda *a: 0)
    out = rec.schedule(played, NOW + 3600, NOW + 5400, "Wiadomości")
    assert out["sid"] == 1001 and out["channel"] == "TVP 1 HD"


def _monitor(e2root, monkeypatch, **kw):
    from test_20_aj_watchdog import Clock, Nav, Session
    monkeypatch.setattr(pdata, "_active", [0])
    pdata.reset_store()
    nav = Nav()
    clock = Clock()
    notes = []
    m = watchdog.SessionMonitor(Session(nav), options_getter=lambda: None, clock=clock, notify=notes.append, **kw)
    assert m.start()
    return m, nav, clock, notes


def test_b1_b10_watchdog_names_channel_played_through_relay(relay_on, e2root, secrets, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    m, nav, clock, notes = _monitor(e2root, monkeypatch, max_conn_getter=lambda: 1, cons_check=False)
    try:
        nav.zap(_relayed())
        assert m.info["relay"] and m.info["id"] == 1001
        nav.fire(m.ev["evEOF"])
        assert '"TVP 1 HD" 1001' in caplog.text          # bylo: "(kanal , typ 5002...)"
        assert TEST_PASS not in caplog.text and "example.invalid" not in caplog.text
    finally:
        m.stop()


# ====================================================================== B2: archiwum innej wersji kanalu

ARCH = [{"kind": "live", "id": 784756, "name": "PL: TVN 7 ᴴᴰ ◉", "days": 3, "epg_id": "tvn7.pl"},
        {"kind": "live", "id": 555, "name": "PL: Polsat News", "days": 3, "epg_id": "polsatnews.pl"}]


def test_b2_archive_channel_by_epg_id_then_name():
    assert epg_catchup.archive_channel(ARCH, 784756)["id"] == 784756
    assert epg_catchup.archive_channel(ARCH, 1991916) is None
    assert epg_catchup.archive_channel(ARCH, 1991916, epg_id="TVN7.pl")["id"] == 784756
    assert epg_catchup.archive_channel(ARCH, 1991916, name="PL: TVN 7 FHD")["id"] == 784756
    assert epg_catchup.archive_channel(ARCH, 1991916, names=("TVN 7",))["id"] == 784756
    assert epg_catchup.archive_channel(ARCH, 1991916, arch_id=555)["id"] == 555
    assert epg_catchup.archive_channel(ARCH, 1991916, name="TVN 24", epg_id="tvn24.pl") is None


class _Client(object):
    def __init__(self, source, live):
        self.source = source
        self.live = live
        self.cancel = threading.Event()

    def get_archive_channels(self, force=False):
        return list(ARCH)

    def get_live_stream(self, sid):
        return self.live.get(sid)

    def get_archive_epg(self, channel, force=False, now=None):
        return []


def test_b2_resolve_uses_archived_variant(xtream_source, e2root):
    url = "%s/live/%s/%s/1991916.ts" % (TEST_BASE, TEST_USER, TEST_PASS)
    ref = "5002:0:1:0:0:0:0:0:0:0:%s:TVN 7" % url.replace(":", "%3a")
    ev = epg_catchup.event_info({"begin": NOW - 7200, "duration": 3600, "name": "Film"})
    client = _Client(xtream_source, {1991916: {"id": 1991916, "name": "PL: TVN 7 FHD", "epg_id": "tvn7.pl",
                                               "archive": False}})
    item, why = epg_catchup.resolve(client, ref, ev, NOW)
    assert why == "" and item["id"] == 784756
    # bez danych kanalu u dostawcy - po nazwie z bukietu
    item, why = epg_catchup.resolve(_Client(xtream_source, {}), ref, ev, NOW)
    assert item["id"] == 784756


def test_b2_live_stream_info_from_provider_list():
    data = [{"stream_id": "7", "name": "PL: TVN 7 FHD", "epg_channel_id": "tvn7.pl", "tv_archive": 0}]
    assert pdata.live_stream_info(data, 7) == {"id": 7, "name": "PL: TVN 7 FHD", "epg_id": "tvn7.pl",
                                               "archive": False}
    assert pdata.norm_archive_channels([dict(data[0], tv_archive=1)])[0]["epg_id"] == "tvn7.pl"


def test_b2_channels_index_records_archive_variant():
    best = Channel(name="PL: TVN 7 FHD", stream_id=1991916, norm_key="tvn7", country="PL", epg_id="tvn7.pl")
    arch = Channel(name="PL: TVN 7 HD", stream_id=784756, norm_key="tvn7", country="PL", tv_archive=1)
    other = Channel(name="DE: TVN 7", stream_id=9, norm_key="tvn7", country="DE")
    by_key, by_epg = cleaner.archive_variants([best, arch, other])
    assert cleaner.archive_sid(best, by_key, by_epg) == 784756
    assert cleaner.archive_sid(arch, by_key, by_epg) == 784756
    assert cleaner.archive_sid(other, by_key, by_epg) is None          # inny kraj - nie zgadujemy
    index = {"channels": [{"sid": 1991916, "arch": 784756, "kept": True}]}
    assert epg_catchup.index_archive_id(1991916, index) == 784756
    assert epg_catchup.index_archive_id(1, index) is None


# ====================================================================== B3: nagrywanie Enigmy, ktore nie rusza

class _Timer(object):
    def __init__(self, state=0, failed=False, log=()):
        self.state, self.failed, self.log_entries = state, failed, list(log)


class _Native(object):
    def __init__(self, state="failed"):
        self.st = state
        self.added, self.removed = [], []

    def add(self, rec, ref, dirname):
        self.added.append(rec["id"])
        return True

    def state(self, rec):
        return self.st

    def remove(self, rec):
        self.removed.append(rec["id"])
        return True


def _rec(e2root, xtream_source, native, native_ok=lambda: True, maxc=None, clock=None, options=None):
    notes = []
    r = rmod.Recorder(path=os.path.join(e2root, "rec.json"), clock=clock or (lambda: NOW),
                      free_bytes_fn=lambda p: 10 ** 12, max_conn_getter=lambda: maxc, playing_getter=lambda: None,
                      native=native, notify=notes.append, source_getter=lambda: xtream_source,
                      directory=os.path.join(e2root, "movie"), downloader=lambda *a: 0, native_ok=native_ok,
                      options=options)
    r.notes = notes
    return r


def test_b3_failed_enigma_timer_falls_back_to_plmaker(e2root, xtream_source, sync_threads, secrets):
    nat = _Native("failed")
    r = _rec(e2root, xtream_source, nat)
    out = r.schedule(LIVE.replace("1001", "1003"), NOW + 3600, NOW + 5400, "Film")
    assert out["backend"] == "plmaker" and out["status"] == rmod.SCHEDULED and out.get("fallback")
    assert out["file"].endswith(".ts") and nat.removed == [out["id"]]
    assert any("Enigma nie nagrywa" in n for n in r.notes)


def test_b3_tick_syncs_state_from_enigma_timer(e2root, xtream_source, sync_threads, secrets):
    nat = _Native("waiting")
    r = _rec(e2root, xtream_source, nat)
    out = r.schedule(LIVE, NOW + 3600, NOW + 5400, "Film")
    assert out["backend"] == "native"
    nat.st = "running"
    r.tick(NOW + 3600)
    assert r.get(out["id"])["status"] == rmod.RECORDING
    nat.st = "done"
    r.tick(NOW + 9000)
    assert r.get(out["id"])["status"] == rmod.DONE


def test_b3_auto_mode_prefers_plmaker_when_servicemp3_is_replaced(e2root, xtream_source, sync_threads, secrets):
    nat = _Native("waiting")
    r = _rec(e2root, xtream_source, nat, native_ok=lambda: False)
    assert r.backend() == "plmaker"
    r2 = _rec(e2root, xtream_source, nat, native_ok=lambda: False,
              options=types.SimpleNamespace(recorder_backend="native"))
    assert r2.backend() == "native"                  # wybor uzytkownika wygrywa


def test_b3_native_reliable_detects_hisilicon(e2root):
    assert rmod.native_recording_reliable()
    p = compat.path("/proc/stb/info/chipset")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write("hi3798mv200\n")
    assert not rmod.native_recording_reliable()


def test_b3_native_backend_state_from_record_timer():
    nb = rmod.NativeBackend(types.SimpleNamespace(nav=None))
    rec = {"id": "r1", "start": NOW, "name": "Film"}
    nb.entries["r1"] = _Timer(state=3, log=[(NOW, 1, "The 'record service' call failed!")])
    assert nb.state(rec) == "failed"
    nb.entries["r1"] = _Timer(state=0, log=[(NOW, 7, "Prepare failed!")])
    assert nb.state(rec) == "failed"
    nb.entries["r1"] = _Timer(state=2)
    assert nb.state(rec) == "running"
    nb.entries["r1"] = _Timer(state=3)
    assert nb.state(rec) == "done"
    nb.entries["r1"] = _Timer(state=1)
    assert nb.state(rec) == "waiting"


# ====================================================================== B4: lista nagran, nic nie blokuje

def test_b4_stuck_or_finished_entry_does_not_block_new_recording(e2root, xtream_source, sync_threads, secrets):
    clock = types.SimpleNamespace(t=NOW)
    nat = _Native("waiting")
    r = _rec(e2root, xtream_source, nat, maxc=1, clock=lambda: clock.t)
    first = r.schedule(LIVE, NOW + 60, NOW + 600, "Pierwsze")
    from PLMaker.recorder import RecorderError
    with pytest.raises(RecorderError):
        r.schedule(LIVE, NOW + 300, NOW + 900, "Kolizja")
    nat.st = "failed"                                 # Enigma odrzucila timer i okno minelo
    clock.t = NOW + 2000
    second = r.schedule(LIVE, NOW + 2100, NOW + 2700, "Drugie")
    assert r.get(first["id"])["status"] == rmod.FAILED
    assert second["id"] != first["id"]                # zaplanowane - nieudany wpis nie blokuje


def test_b4_eventinfo_menu_has_recordings_list():
    class PD(object):
        WHERE_EVENTINFO = 7

        def __init__(self, **kw):
            self.kw = kw
    names = [d.kw["name"] for d in rmod.plugin_descriptors(PD, types.SimpleNamespace(recorder_enabled=True))]
    assert names == [rmod.MENU_NAME, rmod.LIST_MENU_NAME] and rmod.LIST_MENU_NAME == "PLMaker: nagrania…"


class _FakeRec(object):
    def __init__(self):
        self.recs = [{"id": "a", "status": "scheduled", "start": NOW, "end": NOW + 600, "channel": "TVN",
                      "name": "Fakty", "backend": "plmaker", "file": "/media/hdd/movie/x.ts"},
                     {"id": "b", "status": "failed", "start": NOW - 9000, "end": NOW - 8000, "channel": "TVN 7",
                      "name": "Film", "backend": "native", "error": "Enigma nie nagrała tego kanału."}]
        self.calls = []

    def tick(self, now=None):
        self.calls.append("tick")

    def list(self):
        return [dict(r) for r in self.recs]

    def get(self, rid):
        return next((r for r in self.recs if r["id"] == rid), None)

    def cancel(self, rid):
        self.calls.append(("cancel", rid))
        self.get(rid)["status"] = "cancelled"
        return True

    def remove(self, rid):
        self.calls.append(("remove", rid))
        self.recs = [r for r in self.recs if r["id"] != rid]
        return True


def test_b4_recordings_screen_cancel_and_remove_with_confirmation(gui):
    uix = importlib.import_module("PLMaker.ui_experimental")
    fake = _FakeRec()
    s = gui.session
    scr = s.open(uix.PLMakerRecordings, fake)
    w = widgets(scr)
    rows = w["list"].list
    assert len(rows) == 2 and "Fakty" in rows[0][0] and "Zaplanowane" in rows[0][0] and "Błąd" in rows[1][0]
    assert w["key_red"].text == "Usuń" and w["key_green"].text == "Anuluj nagranie"
    scr.keyCancel()                                    # zielony: pytanie, "Nie" - nic
    assert dialog_kind(s.top()) == "MessageBox"
    s.answer(False)
    assert ("cancel", "a") not in fake.calls
    scr.keyCancel()
    s.answer(True)
    assert ("cancel", "a") in fake.calls
    w["list"].index = 1
    scr.keyRemove()                                    # czerwony: usun nieudany wpis
    s.answer(True)
    assert ("remove", "b") in fake.calls and len(w["list"].list) == 1


def test_b4_sx_page_has_recordings_row(gui):
    from test_exp_integration import _goto, _labels, _open_sx
    page = _open_sx(gui)
    page._els["recorder_enabled"].value = True
    page._buildList()
    assert any(lbl.startswith("Nagrania PLMaker") for lbl in _labels(page))
    _goto(page, "Nagrania PLMaker")
    page.keySelect()
    uix = importlib.import_module("PLMaker.ui_experimental")
    assert isinstance(gui.session.top(), uix.PLMakerRecordings)


# ====================================================================== B5: usuniecie PIN-u

def test_b5_remove_pin_requires_current_pin(gui, monkeypatch):
    from PLMaker import parental
    from test_exp_integration import _goto, _open_sx
    monkeypatch.setattr(parental, "PBKDF2_ROUNDS", 10)
    parental.set_pin("1234")
    parental.set_options(enabled=True)
    page = _open_sx(gui)
    page._els["parental_enabled"].value = True
    page._buildList()
    _goto(page, "Ustaw PIN")
    s = gui.session
    page.keySelect()
    s.choose("Usuń PIN")
    assert dialog_kind(s.top()) == "VirtualKeyBoard"
    s.answer("9999")                                   # zly PIN - zostaje
    assert parental.has_pin()
    s.answer()
    page._removePin()
    s.answer("1234")
    assert not parental.has_pin() and not parental.config().get("enabled")


def test_b5_turning_lock_off_asks_to_remove_pin(gui, monkeypatch):
    from PLMaker import parental
    from test_exp_integration import _goto, _open_sx
    monkeypatch.setattr(parental, "PBKDF2_ROUNDS", 10)
    parental.set_pin("1234")
    page = _open_sx(gui)
    page._els["parental_enabled"].value = True
    page._buildList()
    _goto(page, "Blokada rodzicielska")
    page._els["parental_enabled"].value = False
    page._entryChanged()
    s = gui.session
    assert dialog_kind(s.top()) == "MessageBox"        # "Usunąć też PIN?"
    s.answer(True)
    s.answer("1234")
    assert not parental.has_pin()


# ====================================================================== B7/B8: bufor jako zapas, log wznowienia

def _upstream(rate_bps, outage=None):
    """Dostawca TS w stalym tempie; outage=(po_s, na_s) - zerwanie polaczenia i odmowa na tyle sekund."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    srv.settimeout(0.2)
    state = {"stop": False, "t0": time.monotonic()}
    pkt = bytes([0x47, 0x40, 0x00, 0x10]) + b"\xaa" * 184

    def serve(c):
        try:
            req = b""
            while b"\r\n\r\n" not in req:
                d = c.recv(4096)
                if not d:
                    return
                req += d
            el = time.monotonic() - state["t0"]
            if outage and outage[0] <= el < outage[0] + outage[1]:
                c.sendall(b"HTTP/1.0 503 Busy\r\n\r\n")
                return
            c.sendall(b"HTTP/1.0 200 OK\r\n\r\n")
            step = 0.02
            chunk = pkt * max(1, int(rate_bps * step / 188))
            while not state["stop"]:
                if outage and outage[0] <= time.monotonic() - state["t0"] < outage[0] + outage[1]:
                    return
                c.sendall(chunk)
                time.sleep(step)
        except OSError:
            pass
        finally:
            c.close()

    def loop():
        while not state["stop"]:
            try:
                c, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=serve, args=(c,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    port = srv.getsockname()[1]

    def close():
        state["stop"] = True
        srv.close()
    return "http://127.0.0.1:%d/live/u/p/1.ts" % port, close


def _reader(url, out, seconds):
    p = url.split("/", 3)
    host, port = p[2].split(":")
    s = socket.create_connection((host, int(port)), timeout=5)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 64 * 1024)
    s.sendall(("GET /%s HTTP/1.0\r\n\r\n" % p[3]).encode())
    s.settimeout(0.2)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            d = s.recv(65536)
        except socket.timeout:
            continue
        if not d:
            break
        out.append((time.monotonic(), len(d)))
    s.close()


def test_b7_ring_keeps_reserve_and_reports_buffer_seconds():
    url, close = _upstream(400_000)
    r = relay.Relay(port=0, buffer_bytes=8 * 1024 * 1024, prefill_s=1.5, stall_s=2.0, give_up_s=5.0,
                    schedule=(0.2,), idle_close_s=0.5, null_keepalive_s=0)
    assert r.start()
    try:
        tok = r.register(url)
        got = []
        t = threading.Thread(target=_reader, args=(r.url_for(tok), got, 5.0), daemon=True)
        t.start()
        time.sleep(4.0)
        st = r.stats()
        t.join(3)
    finally:
        r.stop()
        close()
    assert st["client_connected"]
    # zapas w pierscieniu (bylo zawsze 0.0): okolo prefill - poczatkowa porcja
    assert st["buffer_seconds"] >= 0.3, st
    total = sum(n for _t, n in got)
    # odtwarzacz dostaje dane w tempie dostawcy, a nie wszystko od razu: < (czas + 1 s) * przeplywnosc
    assert 0 < total < 400_000 * 5.0, total


def test_b8_successful_reconnect_is_logged(caplog):
    caplog.set_level(logging.INFO, logger="PLMaker")
    url, close = _upstream(200_000, outage=(0.8, 0.6))
    r = relay.Relay(port=0, buffer_bytes=4 * 1024 * 1024, prefill_s=0.1, stall_s=0.4, give_up_s=6.0,
                    schedule=(0.2, 0.3), idle_close_s=0.5, null_keepalive_s=0.2)
    assert r.start()
    try:
        tok = r.register(url)
        got = []
        _reader(r.url_for(tok), got, 3.0)
    finally:
        r.stop()
        close()
    assert "polaczenie wznowione po" in caplog.text
    assert r.stats()["reconnects_today"] >= 1


# ====================================================================== B9: start dekodera

def _fake_enigma_ref(monkeypatch):
    import sys
    from test_20_aj_watchdog import Ref
    fake = types.ModuleType("enigma")
    fake.eServiceReference = Ref
    monkeypatch.setitem(sys.modules, "enigma", fake)


def test_b9_boot_check_plays_last_iptv_service_once_when_nothing_plays(e2root, secrets, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    _fake_enigma_ref(monkeypatch)
    m, nav, clock, notes = _monitor(e2root, monkeypatch, last_service_getter=lambda: LIVE)
    try:
        assert m.boot_timer is not None and m.boot_timer.isActive()
        assert m.boot_timer.interval == watchdog.BOOT_CHECK_S * 1000
        m.boot_timer.fire()                         # po 30 s nic nie gra
        assert nav.calls == [("play", LIVE, False)]
        assert "nic nie gra" in caplog.text and TEST_PASS not in caplog.text
        m.boot_timer.fire()                         # druga kontrola: juz gra - nic
        assert nav.calls == [("play", LIVE, False)]
        assert not m.boot_timer.isActive()
    finally:
        m.stop()


def test_b9_boot_check_does_nothing_when_playing_or_not_iptv(e2root, secrets, monkeypatch):
    m, nav, clock, notes = _monitor(e2root, monkeypatch, last_service_getter=lambda: "1:0:19:1:1:1:C00000:0:0:0:")
    try:
        m.boot_timer.fire()
        assert nav.calls == []
    finally:
        m.stop()
    m, nav, clock, notes = _monitor(e2root, monkeypatch, last_service_getter=lambda: LIVE)
    try:
        nav.zap(LIVE)
        m.boot_timer.fire()
        assert [c for c in nav.calls if c[0] == "play"] == []
    finally:
        m.stop()


def test_b9_relay_start_rezaps_service_playing_without_relay(monkeypatch):
    import sys

    class Ref(object):
        def __init__(self, s):
            self.s = s

        def toString(self):
            return self.s

    fake = types.ModuleType("enigma")
    fake.eServiceReference = Ref
    monkeypatch.setitem(sys.modules, "enigma", fake)

    class Nav(object):
        def __init__(self):
            self.played = []
            self.cur = Ref(LIVE)             # InfoBar wlaczyl kanal przed hakiem

        def getCurrentlyPlayingServiceReference(self):
            return self.cur

        def playService(self, ref, checkParentalControl=True, forceRestart=False):
            self.played.append(ref.toString())
            self.cur = ref

    nav = Nav()
    try:
        assert relay.start(port=0, session=types.SimpleNamespace(nav=nav)) is not None
        assert len(nav.played) == 1 and "127.0.0.1%3a" in nav.played[0]
        assert not relay.rezap_unrelayed(types.SimpleNamespace(nav=nav))      # juz przez przekaznik
    finally:
        relay.stop()


# ====================================================================== B10: czuwanie

def test_b10_standby_closes_upstream_and_wake_reconnects():
    url, close = _upstream(200_000)
    r = relay.Relay(port=0, buffer_bytes=4 * 1024 * 1024, prefill_s=0.1, idle_close_s=30.0, null_keepalive_s=0)
    assert r.start()
    try:
        tok = r.register(url)
        got = []
        t = threading.Thread(target=_reader, args=(r.url_for(tok), got, 1.0), daemon=True)
        t.start()
        time.sleep(0.6)
        sess = r._session
        assert sess is not None and r.suspend()          # wejscie w czuwanie
        assert r._session is None
        deadline = time.monotonic() + 3
        while sess.thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not sess.thread.is_alive()                # polaczenie do dostawcy zamkniete od razu
        r.resume()
        assert not r._suspended and tok in r._tokens      # token zostaje - ta sama referencja gra po wybudzeniu
        got2 = []
        _reader(r.url_for(tok), got2, 0.8)
        assert sum(n for _t, n in got2) > 0
    finally:
        r.stop()
        close()


def test_b10_slot_wait_does_not_burn_tries(e2root, secrets, monkeypatch):
    answers = [(1, 1), (1, 1), (1, 1), (0, 1)]
    m, nav, clock, notes = _monitor(e2root, monkeypatch, max_conn_getter=lambda: 1,
                                    cons_check=lambda o: answers.pop(0))
    monkeypatch.setattr(compat, "SYNC_THREADS", True)
    try:
        nav.zap(LIVE)
        nav.fire(m.ev["evEOF"])
        for _ in range(4):
            clock.t += m.restart_timer.interval / 1000.0
            m.restart_timer.fire()
        assert m.attempt == 1
        assert [c for c in nav.calls if c[0] == "play"] == [("play", LIVE, True)]
        assert "Czekam na wolne połączenie u dostawcy…" in notes
    finally:
        m.stop()
