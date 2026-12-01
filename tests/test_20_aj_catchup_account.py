# -*- coding: utf-8 -*-
# 2.0 (UX_SPEC 17.2, 17.3): archiwum TV (catch-up) i status konta (GPL-2.0-or-later)
from __future__ import annotations

import base64
import logging
import sys
import time

import pytest

from conftest import DEFAULT_ROUTES, TEST_PASS, TEST_USER, FakeHttp
from PLMaker import compat, provider
from PLMaker import player as pdata
from PLMaker.model import FetchError, Options

NOW = 1764500000          # 30.11.2026 ~11:53 UTC
CH = {"kind": "live", "id": 1003, "name": "TVP Info", "days": 3}


def _b64(s):
    return base64.b64encode(s.encode("utf-8")).decode("ascii")


def _listings():
    out = []
    for i, start in enumerate((NOW - 7200, NOW - 3600, NOW - 86400 * 5, NOW + 600)):
        out.append({"title": _b64("Wiadomości %d" % i), "description": _b64("Opis ąę"),
                    "start": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(start)),
                    "start_timestamp": str(start), "stop_timestamp": str(start + 1800), "has_archive": 1})
    out.append({"title": "Bez archiwum", "start_timestamp": str(NOW - 5000), "stop_timestamp": str(NOW - 4000),
                "has_archive": 0})
    return {"epg_listings": out}


def _routes():
    return [(r"action=get_simple_data_table", _listings())] + list(DEFAULT_ROUTES)


@pytest.fixture
def client(e2root, xtream_source, secrets):
    pdata.reset_store()
    yield pdata.PlayerClient(xtream_source, http=FakeHttp(routes=_routes()), options=Options.defaults())
    pdata.reset_store()


# ====================================================================== archiwum TV

def test_archive_channels_only_tv_archive(client):
    chans = client.get_archive_channels()
    assert len(chans) == 1 and chans[0]["kind"] == "live"
    assert all(c["id"] != 1000 for c in chans)


def test_epg_listings_past_with_archive_newest_first(client):
    progs = client.get_archive_epg(CH, now=NOW)
    assert [p["name"] for p in progs] == ["Wiadomości 1", "Wiadomości 0"]   # bez przyszlych, starszych niz 3 dni
    p = progs[0]
    assert p["kind"] == "catchup" and p["duration_min"] == 30 and p["plot"] == "Opis ąę"
    assert p["start_str"] == time.strftime("%Y-%m-%d:%H-%M", time.localtime(NOW - 3600))
    n = client.http.count()
    client.get_archive_epg(CH, now=NOW)
    assert client.http.count() == n                                       # z pamieci


def test_epg_falls_back_to_short_epg(e2root, xtream_source, secrets):
    http = FakeHttp(routes=[(r"get_simple_data_table", {"epg_listings": []}),
                            (r"get_short_epg", _listings())] + list(DEFAULT_ROUTES))
    c = pdata.PlayerClient(xtream_source, http=http, options=Options.defaults())
    assert len(c.get_archive_epg(CH, now=NOW)) == 2
    assert http.count("get_short_epg") == 1


def test_catchup_url_formats_and_ref(xtream_source, secrets):
    item = {"kind": "catchup", "id": 1003, "duration_min": 45, "start_str": "2026-11-29:20-00",
            "channel": "TVP Info", "name": "Wiadomości", "start_ts": NOW}
    url = pdata.catchup_url(xtream_source, item)
    assert url == "http://example.invalid:8080/timeshift/testuser/testpass/45/2026-11-29:20-00/1003.ts"
    php = pdata.catchup_url(xtream_source, item, "php")
    assert php.startswith("http://example.invalid:8080/streaming/timeshift.php?username=testuser&password=testpass")
    assert "stream=1003&start=2026-11-29:20-00&duration=45" in php
    ref = pdata.service_ref_string(xtream_source, item, Options.defaults())
    assert ref.startswith("5002:0:1:0:0:0:0:0:0:0:http%3a//") and "/timeshift/" in ref
    assert ref.count(":") == 11 and "TVP Info – Wiadomości (" in ref
    assert TEST_PASS not in compat_mask(url)


def compat_mask(text):
    from PLMaker import log
    return log.mask(text)


class _Resp(object):
    def __init__(self, status=200):
        self.status = status

    def read(self, n=-1):
        return b"G" * 188

    def close(self):
        pass


def test_resolve_catchup_falls_back_to_php(client, caplog):
    caplog.set_level(logging.INFO)
    item = {"kind": "catchup", "id": 1003, "duration_min": 30, "start_str": "2026-11-29:20-00"}
    seen = []

    def opener(url):
        seen.append(url)
        if "/timeshift/" in url:
            raise FetchError("Serwer zwrocil blad HTTP 404.", "x", 404)
        return _Resp()

    out = client.resolve_catchup(item, opener=opener)
    assert out["url_style"] == "php" and len(seen) == 2
    assert "url" not in out
    assert TEST_PASS not in caplog.text and TEST_USER not in caplog.text
    ok = client.resolve_catchup(item, opener=lambda url: _Resp())
    assert ok["url_style"] == "path"


def test_catchup_not_in_resume_or_recent(e2root):
    pdata.reset_store()
    item = {"kind": "catchup", "id": 1003, "name": "X", "start_ts": NOW}
    ctl = pdata.PlaybackController([item], 0)
    ctl.started()
    assert ctl.stop(900, 1800) == 0
    assert ctl.store.recent_items() == [] and ctl.store.continue_items() == []


# ====================================================================== status konta

def test_account_status_ok(client):
    ticks = iter([10.0, 10.25])
    info = pdata.fetch_account_status(client.source, client.http, clock=lambda: next(ticks))
    assert info["http_ok"] and info["auth"] and info["ms"] == 250 and info["max_connections"] == 2
    assert TEST_PASS not in repr(info) and TEST_USER not in repr(info)
    text = pdata.format_account_status(info, now=NOW)
    assert "Konto aktywne." in text and "Ważne do: 01.01.2030" in text
    assert "Połączenia: 0 z 2 naraz" in text and "Serwer odpowiada szybko (250 ms)" in text


def test_account_status_errors(xtream_source, secrets):
    http = FakeHttp(routes=[(r"player_api", FetchError("Blad polaczenia", "x"))])
    info = pdata.fetch_account_status(xtream_source, http)
    assert not info["http_ok"] and "Sprawdź internet" in pdata.format_account_status(info)
    http = FakeHttp(routes=[(r"player_api", FetchError("HTTP 401", "x", 401))])
    assert "Ustawienia → Dostawca" in pdata.format_account_status(pdata.fetch_account_status(xtream_source, http))
    http = FakeHttp(routes=[(r"player_api", "xtream_account_expired.json")])
    info = pdata.fetch_account_status(xtream_source, http)
    assert info["error"] == "expired"
    assert pdata.format_account_status(info, now=NOW).startswith("Konto wygasło")


def test_expiry_warning_days():
    acc = {"exp_date": NOW + 3 * 86400 + 100}
    assert "za 3 dni" in pdata.expiry_warning(acc, 7, now=NOW)
    assert pdata.expiry_warning(acc, 2, now=NOW) == ""
    assert pdata.expiry_warning(acc, 0, now=NOW) == ""
    assert "wygasło" in pdata.expiry_warning({"exp_date": NOW - 86400}, 7, now=NOW)
    assert pdata.expiry_warning({"exp_date": None}, 7, now=NOW) == ""


def test_check_expiry_once_a_day(e2root):
    pdata.reset_store()
    state = {"account": {"exp_date": NOW + 2 * 86400}}
    opts = type("O", (), {"expiry_warn_days": 7})()
    assert "za 2 dni" in pdata.check_expiry(state, opts, now=NOW)
    assert pdata.check_expiry(state, opts, now=NOW) == ""            # drugi raz tego samego dnia - cisza
    pdata.reset_store()
    assert pdata.check_expiry(state, opts, now=NOW) == ""            # zapamietane w player.json
    assert "za 1 dzień" in pdata.check_expiry(state, opts, now=NOW + 86400)    # nastepnego dnia znowu
    pdata.reset_store()


def test_background_warns_after_update(gui, monkeypatch):
    from PLMaker import plugin, settings
    pdata.reset_store()
    state = {"last_run": 1, "account": {"exp_date": int(time.time()) + 2 * 86400}}
    monkeypatch.setattr(settings, "load_state", lambda: state)
    bg = plugin._Background()
    assert "Przedłuż" in bg.check_expiry()
    assert gui.enigma.popups and "Konto IPTV wygasa" in gui.enigma.popups[-1]["text"]
    assert bg.check_expiry() == ""                                   # ten sam stan - nic
    pdata.reset_store()


def test_main_menu_account_item(gui, monkeypatch, xtream_source, secrets):
    from conftest import FakeSession  # noqa: F401
    sys.modules.pop("PLMaker.ui", None)
    from PLMaker import ui
    assert "account" in [a for _l, a, _d in ui.MAIN_ITEMS]
    monkeypatch.setattr(pdata, "load_source", lambda: xtream_source)
    real = pdata.PlayerClient
    monkeypatch.setattr(pdata, "PlayerClient",
                        lambda source, options=None: real(source, http=FakeHttp(), options=options))
    host = ui.SessionHost(gui.session)
    ui.account_status_flow(host)
    box = gui.session.top()
    assert type(box).__name__ == "MessageBox"
    assert "Konto aktywne." in box.text and TEST_PASS not in box.text
