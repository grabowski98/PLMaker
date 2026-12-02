# -*- coding: utf-8 -*-
# Eksperymentalne 2.1: test predkosci serwera w "Status konta" (speedtest.py) - GPL-2.0-or-later
from __future__ import annotations

import importlib

import pytest

from conftest import TEST_PASS, TEST_USER, dialog_kind, dialog_text
from PLMaker import log, settings, speedtest
from PLMaker import player as pdata
from PLMaker.model import Options

LIVE = "5002:0:1:1:0:0:0:0:0:0:http%3a//example.invalid%3a8080/live/testuser/testpass/1001.ts:TVP 1 HD"
RELAYED = "5002:0:1:1:0:0:0:0:0:0:http%3a//127.0.0.1%3a8765/s/abcdef:TVP 1 HD"


class Clock(object):
    def __init__(self, step):
        self.t = 0.0
        self.step = step

    def __call__(self):
        self.t += self.step
        return self.t


def _chunks(n, size=125000):
    for _ in range(n):
        yield b"\x47" * size


# ====================================================================== pomiar i tekst

def test_measure_mbps_and_limits():
    # 125000 B (1 Mbit) co 0.5 s "zegara" = 2 Mbit/s; test konczy sie po 10 s, nie po 1000 kawalkach
    res = speedtest.measure(lambda: _chunks(1000), clock=Clock(0.5))
    assert res["ok"] and 1.9 <= res["mbps"] <= 2.2 and res["secs"] <= 10.5 and res["mb"] < 3
    assert not speedtest.measure(lambda: iter(()), clock=Clock(0.1))["ok"]

    def boom():
        raise IOError("http://example.invalid/live/%s/%s/1.ts" % (TEST_USER, TEST_PASS))
    assert speedtest.measure(boom)["ok"] is False


def test_measure_closes_stream():
    closed = []

    class S(object):
        def __iter__(self):
            return _chunks(3)

        def close(self):
            closed.append(1)

    speedtest.measure(lambda: S(), clock=Clock(1))
    assert closed == [1]


@pytest.mark.parametrize("mbps,expect", [
    (30.0, ["wystarczy"] * 4), (9.0, ["wystarczy", "wystarczy", "wystarczy", "za mało"]),
    (4.2, ["wystarczy", "na granicy", "za mało", "za mało"]), (1.0, ["za mało"] * 4)])
def test_verdicts(mbps, expect):
    assert [v for _n, _need, v in speedtest.verdicts(mbps)] == expect


def test_format_result_polish_and_vpn_hint_optional():
    slow = {"ok": True, "mbps": 4.2, "mb": 5.0, "secs": 10.0, "ttfb_ms": 300}
    text = speedtest.format_result(slow, "Bieżący kanał: TVP 1 HD")
    assert "4,2 Mbit/s" in text and "HD (potrzeba ok. 5,0 Mbit/s): na granicy" in text
    assert "Najwyższa płynna jakość: SD" in text and "VPN" not in text
    assert "VPN" in speedtest.format_result(slow, vpn_hint=True)
    fast = dict(slow, mbps=40.0)
    assert "starczy na 4K" in speedtest.format_result(fast, vpn_hint=True)
    assert "VPN" not in speedtest.format_result(fast, vpn_hint=True)
    assert speedtest.format_result({"ok": False}) == speedtest.FAILED


def test_targets_only_vod_live_channel_not_measured(e2root):
    # Audyt provider: kanal na zywo serwer wysyla w tempie obrazu (bitrate kanalu, nie predkosc serwera)
    store = pdata.get_store()
    store.set_resume({"kind": "vod", "id": 2001, "ext": "mkv", "name": "Film testowy"}, 600, 3600)
    t = speedtest.targets(LIVE, store)
    assert [k for _l, k, _d in t] == ["vod"] and t[0][0].startswith("Film: ")
    assert [k for _l, k, _d in speedtest.targets(RELAYED, store)] == ["vod"]
    assert speedtest.targets(LIVE, None) == []
    assert speedtest.targets("1:0:19:1:1:1:C00000:0:0:0:", None) == []


def test_measure_rejects_hls_playlist_and_too_little_data(monkeypatch):
    # Audyt provider: playlista m3u8 (300 B w jednym kawalku) dawala przypadkowe Mbit/s i "za mało na SD"
    from PLMaker import provider
    playlist = b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:10\n" + b"#EXTINF:10,\nseg.ts\n" * 15
    monkeypatch.setattr(provider.HttpClient, "_open", lambda self, url, *a, **k: iter([playlist]))
    res = speedtest.run("http://example.invalid/live/u/p/1.m3u8", None, panel_call=lambda fn: fn())
    assert res["ok"] is False and speedtest.format_result(res) == speedtest.FAILED
    res = speedtest.run("http://example.invalid/movie/u/p/1.mkv", None, panel_call=lambda fn: fn(),
                        measure_fn=lambda opener: speedtest.measure(opener, clock=Clock(0.001)))
    assert res["ok"] is False
    # malo danych albo za krotko -> brak wyniku zamiast przypadkowej liczby
    assert not speedtest.measure(lambda: _chunks(1, 100000), clock=Clock(5))["ok"]
    assert not speedtest.measure(lambda: _chunks(3, 200000), clock=Clock(0.01))["ok"]
    assert speedtest.measure(lambda: _chunks(30, 200000), clock=Clock(0.5))["ok"]


class _FakeRelayMod(object):
    """Atrapa modulu PLMaker.relay w sys.modules (przekaznik zaladowany)."""

    def __init__(self, events, recording=None):
        self.events = events
        self.recording = recording
        mod = self

        class R(object):
            running = True

            def recording_url(self):
                return mod.recording

        self._r = R()

    def get_relay(self):
        return self._r

    def release_now(self):
        self.events.append("release")
        return True

    def unrelay_ref(self, s):
        return LIVE if "127.0.0.1" in s else s


def test_relayed_channel_released_before_test_connection(monkeypatch):
    # Audyt provider: przekaznik trzymal polaczenie jeszcze 6 s po zatrzymaniu kanalu - konto z 1 polaczeniem
    # odrzucalo test ("Serwer nie wysłał obrazu")
    import sys
    from PLMaker import provider
    events = []
    monkeypatch.setitem(sys.modules, "PLMaker.relay", _FakeRelayMod(events))

    def opener(self, url, *a, **k):
        events.append("open")
        return iter([b"\x47" * 188])
    monkeypatch.setattr(provider.HttpClient, "_open", opener)
    ms = lambda o: (list(o()), {"ok": True, "mbps": 9.0})[1]  # noqa: E731
    speedtest.run("http://example.invalid/movie/u/p/1.mkv", None, measure_fn=ms, panel_call=lambda fn: fn(),
                  relayed=True)
    assert events == ["release", "open"]
    del events[:]
    speedtest.run("http://example.invalid/movie/u/p/1.mkv", None, measure_fn=ms, panel_call=lambda fn: fn())
    assert events == ["open"]                                  # bez przekaznika - nic nie zwalniamy
    # nagrywanie przez przekaznik (B13): polaczenie zostaje, testu nie ma
    del events[:]
    monkeypatch.setitem(sys.modules, "PLMaker.relay", _FakeRelayMod(events, recording="http://h/live/u/p/1.ts"))
    res = speedtest.run("http://example.invalid/movie/u/p/1.mkv", None, measure_fn=ms, panel_call=lambda fn: fn(),
                        relayed=True)
    assert events == [] and res["ok"] is False and speedtest.format_result(res) == speedtest.REC_BUSY


def test_relay_release_now_closes_session_unless_recording():
    from PLMaker import relay
    r = relay.Relay(port=0)
    ended = []
    r._end_session = lambda sess, join_s=3.0: ended.append(sess)
    sess = type("S", (), {"token": "abc", "sinks": []})()
    r._session = sess
    assert r.release_now() is True and ended == [sess] and r._session is None
    assert r.release_now() is False                            # nic nie gra
    sink = type("K", (), {"alive": True})()
    rec = type("S", (), {"token": "rec", "sinks": [sink]})()
    r._session = rec
    assert r.release_now() is False and r._session is rec and ended == [sess]


def test_run_goes_through_panel_throttle_and_single_at_a_time(monkeypatch):
    calls = []

    def panel(fn):
        calls.append("panel")
        return fn()

    res = speedtest.run("http://example.invalid/x.ts", Options.defaults(),
                        measure_fn=lambda opener: {"ok": True, "mbps": 9.0}, panel_call=panel)
    assert calls == ["panel"] and res["mbps"] == 9.0
    assert speedtest._busy.acquire(False)
    try:
        assert speedtest.run("http://x/y.ts", None, measure_fn=lambda o: {"ok": True})["busy"]
    finally:
        speedtest._busy.release()


def test_no_secrets_in_result_or_log(caplog, secrets):
    url = "http://example.invalid:8080/live/%s/%s/1.ts" % (TEST_USER, TEST_PASS)

    def opener():
        raise IOError("connect failed %s" % url)
    with caplog.at_level("DEBUG"):
        res = speedtest.measure(opener)
    blob = caplog.text + repr(res)
    assert TEST_PASS not in blob and TEST_USER not in blob


# ====================================================================== integracja (atrapa Enigmy)

class _Ref(object):
    def __init__(self, s):
        self.s = s

    def toString(self):
        return self.s


class _Nav(object):
    def __init__(self, ref):
        self.ref = _Ref(ref) if ref else None
        self.calls = []

    def getCurrentlyPlayingServiceReference(self):
        return self.ref

    def stopService(self):
        self.calls.append("stop")

    def playService(self, ref, *a):
        self.calls.append(("play", ref.toString()))


@pytest.fixture
def account(gui, xtream_source, secrets, monkeypatch):
    settings.init_config()
    monkeypatch.setattr(pdata, "load_source", lambda: xtream_source)
    monkeypatch.setattr(pdata.PlayerClient, "account_status",
                        lambda self, *a, **k: {"http_ok": True, "auth": True, "status": "Active", "exp_date": None,
                                               "max_connections": 1, "active_cons": 0, "ms": 120})
    ui = importlib.import_module("PLMaker.ui")
    return ui


def test_flag_off_account_status_unchanged(account, gui):
    account.account_status_flow(account.SessionHost(gui.session))
    assert dialog_kind(gui.session.top()) == "MessageBox"
    assert "Test prędkości" not in dialog_text(gui.session.top())


@pytest.mark.parametrize("playing,relayed", [(LIVE, False), (RELAYED, True)])
def test_flag_on_full_flow_stops_and_restores_live(account, gui, monkeypatch, playing, relayed):
    import sys
    settings.section().speedtest_enabled.value = True
    settings.section().speedtest_vpn_hint.value = True
    if relayed:
        monkeypatch.setitem(sys.modules, "PLMaker.relay", _FakeRelayMod([]))
    gui.session.nav = _Nav(playing)
    pdata.get_store().set_resume({"kind": "vod", "id": 2001, "ext": "mkv", "name": "Film testowy"}, 600, 3600)
    seen = []

    def fake_run(url, options=None, **k):
        seen.append((url, list(gui.session.nav.calls), k.get("relayed")))
        return {"ok": True, "mbps": 4.0, "mb": 4.8, "secs": 10.0, "ttfb_ms": 200}

    monkeypatch.setattr(speedtest, "run", fake_run)
    account.account_status_flow(account.SessionHost(gui.session))
    gui.session.choose("Test prędkości serwera")
    gui.session.choose("Film: ")
    url, calls_during, rel = seen[0]
    assert "/movie/" in url and url.endswith("/2001.mkv") and calls_during == ["stop"]  # kanal zatrzymany
    assert rel is relayed                                    # przekaznik zwalnia polaczenie przed testem
    assert gui.session.nav.calls == ["stop", ("play", playing)]              # potem wlaczony z powrotem
    top = gui.session.top()
    assert dialog_kind(top) == "MessageBox"
    text = dialog_text(top)
    assert "4,0 Mbit/s" in text and "VPN" in text and TEST_PASS not in text


def test_flag_on_nothing_to_test(account, gui):
    settings.section().speedtest_enabled.value = True
    account.account_status_flow(account.SessionHost(gui.session))
    gui.session.choose("Test prędkości serwera")
    assert dialog_text(gui.session.top()) == log.mask(speedtest.NO_TARGET)
