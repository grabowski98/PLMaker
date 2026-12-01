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


def test_targets_live_vod_and_relay_skipped(e2root):
    store = pdata.get_store()
    store.set_resume({"kind": "vod", "id": 2001, "ext": "mkv", "name": "Film testowy"}, 600, 3600)
    t = speedtest.targets(LIVE, store)
    assert [k for _l, k, _d in t] == ["live", "vod"] and t[0][0] == "Bieżący kanał: TVP 1 HD"
    assert [k for _l, k, _d in speedtest.targets(RELAYED, store)] == ["vod"]
    assert speedtest.targets("1:0:19:1:1:1:C00000:0:0:0:", None) == []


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


def test_flag_on_full_flow_stops_and_restores_live(account, gui, monkeypatch):
    settings.section().speedtest_enabled.value = True
    settings.section().speedtest_vpn_hint.value = True
    gui.session.nav = _Nav(LIVE)
    seen = []

    def fake_run(url, options=None, **k):
        seen.append((url, list(gui.session.nav.calls)))
        return {"ok": True, "mbps": 4.0, "mb": 4.8, "secs": 10.0, "ttfb_ms": 200}

    monkeypatch.setattr(speedtest, "run", fake_run)
    account.account_status_flow(account.SessionHost(gui.session))
    gui.session.choose("Test prędkości serwera")
    gui.session.choose("Bieżący kanał")
    url, calls_during = seen[0]
    assert url.endswith("/1001.ts") and calls_during == ["stop"]            # w trakcie testu kanal zatrzymany
    assert gui.session.nav.calls == ["stop", ("play", LIVE)]                 # potem wlaczony z powrotem
    top = gui.session.top()
    assert dialog_kind(top) == "MessageBox"
    text = dialog_text(top)
    assert "4,0 Mbit/s" in text and "VPN" in text and TEST_PASS not in text


def test_flag_on_nothing_to_test(account, gui):
    settings.section().speedtest_enabled.value = True
    account.account_status_flow(account.SessionHost(gui.session))
    gui.session.choose("Test prędkości serwera")
    assert dialog_text(gui.session.top()) == log.mask(speedtest.NO_TARGET)
