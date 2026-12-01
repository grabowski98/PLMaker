# -*- coding: utf-8 -*-
# Eksperymentalne: archiwum TV z EPG Enigmy (epg_catchup) - GPL-2.0-or-later
from __future__ import annotations

import threading
import time

import pytest

from conftest import TEST_BASE, TEST_PASS, TEST_USER
from PLMaker import compat, epg_catchup as ec
from PLMaker import player as pdata

NOW = 1764500000
SID = 1003


def _ref(source_base=TEST_BASE, sid=SID, stype=5002, ext=".ts"):
    url = "%s/live/%s/%s/%d%s" % (source_base, TEST_USER, TEST_PASS, sid, ext)
    return "%d:0:1:0:0:0:0:0:0:0:%s:TVP Info" % (stype, url.replace(":", "%3a"))


class FakeEvent(object):
    def __init__(self, begin, dur, name="Wiadomości"):
        self.b, self.d, self.n = begin, dur, name

    def getBeginTime(self):
        return self.b

    def getDuration(self):
        return self.d

    def getEventName(self):
        return self.n

    def getShortDescription(self):
        return "Opis"


class FakeClient(object):
    def __init__(self, source, channels, listings=()):
        self.source = source
        self.channels = channels
        self.listings = list(listings)
        self.cancel = threading.Event()
        self.resolved = []

    def get_archive_channels(self, force=False):
        return list(self.channels)

    def get_archive_epg(self, channel, force=False, now=None):
        return list(self.listings)

    def resolve_catchup(self, item, opener=None):
        self.resolved.append(item)
        return dict(item, url_style="path")


CH = {"kind": "live", "id": SID, "name": "TVP Info", "days": 3}


@pytest.fixture(autouse=True)
def _feature_on(monkeypatch):
    """Archiwum z EPG wlaczone (wylaczone: osobny test w test_audit_2_1)."""
    from PLMaker import experimental
    monkeypatch.setattr(experimental, "enabled", lambda name, *a, **k: True)


def test_stream_id_only_for_own_host(xtream_source):
    assert ec.stream_id_from_ref(_ref(), xtream_source) == SID
    assert ec.stream_id_from_ref(_ref(ext=""), xtream_source) == SID          # /U/P/<id> bez rozszerzenia
    assert ec.stream_id_from_ref(_ref("http://other.invalid:8080"), xtream_source) is None
    assert ec.stream_id_from_ref("1:0:19:1:1:1:C00000:0:0:0:", xtream_source) is None   # DVB
    vod = _ref().replace("/live/", "/movie/").replace(".ts", ".mkv")
    assert ec.stream_id_from_ref(vod, xtream_source) is None


def test_event_info_variants():
    ev = ec.event_info(FakeEvent(NOW - 3600, 1800))
    assert ev == {"begin": NOW - 3600, "duration": 1800, "name": "Wiadomości", "plot": "Opis"}
    assert ec.event_info((FakeEvent(NOW, 60), "ref"))["begin"] == NOW
    assert ec.event_info(None) is None
    assert ec.event_info(FakeEvent(0, 0)) is None


def test_past_event_builds_catchup_url_params(xtream_source):
    ev = ec.event_info(FakeEvent(NOW - 3600, 1800))
    item, why = ec.catchup_item(CH, ev, NOW)
    assert why == "" and item["kind"] == pdata.KIND_CATCHUP and item["id"] == SID
    assert item["duration_min"] == 30
    assert item["start_str"] == time.strftime("%Y-%m-%d:%H-%M", time.localtime(NOW - 3600))
    url = pdata.catchup_url(xtream_source, item)
    assert url == "%s/timeshift/%s/%s/30/%s/%d.ts" % (TEST_BASE, TEST_USER, TEST_PASS, item["start_str"], SID)
    php = pdata.catchup_url(xtream_source, item, "php")
    assert "stream=%d&start=%s&duration=30" % (SID, item["start_str"]) in php


def test_panel_listing_start_str_wins():
    ev = ec.event_info(FakeEvent(NOW - 3600, 1800))
    listing = [{"start_ts": NOW - 3600 + 120, "stop_ts": NOW - 1680, "start_str": "2026-11-30:10-00"}]
    item, _ = ec.catchup_item(CH, ev, NOW, listing)
    assert item["start_str"] == "2026-11-30:10-00" and item["start_ts"] == NOW - 3480


def test_no_offer_future_too_old_no_archive():
    assert ec.catchup_item(CH, ec.event_info(FakeEvent(NOW + 600, 1800)), NOW) == (None, ec.FUTURE)
    old = ec.catchup_item(CH, ec.event_info(FakeEvent(NOW - 4 * 86400, 1800)), NOW)
    assert old[0] is None and "3 dni" in old[1]
    assert ec.catchup_item(None, ec.event_info(FakeEvent(NOW - 3600, 1800)), NOW) == (None, ec.NO_ARCHIVE)


def test_resolve_no_archive_channel(xtream_source):
    ev = ec.event_info(FakeEvent(NOW - 3600, 1800))
    # inny kanal z archiwum (inna nazwa) - nie pasuje (B2: ta sama nazwa w innej wersji pasowalaby)
    c = FakeClient(xtream_source, [dict(CH, id=999, name="Polsat News")])
    assert ec.resolve(c, _ref(), ev, NOW) == (None, ec.NO_ARCHIVE)
    c2 = FakeClient(xtream_source, [CH])
    assert ec.resolve(c2, _ref("http://x.invalid"), ev, NOW) == (None, ec.NOT_PLMAKER)
    item, why = ec.resolve(c2, _ref(), ev, NOW)
    assert item is not None and why == ""


def test_handler_plays_via_player(monkeypatch, xtream_source, sync_threads, e2root):
    c = FakeClient(xtream_source, [CH])
    played = []
    monkeypatch.setattr(pdata, "load_source", lambda: xtream_source)
    monkeypatch.setattr(pdata, "PlayerClient", lambda *a, **k: c)
    monkeypatch.setattr(ec, "play_catchup", lambda session, client, item, store=None: played.append(item))
    monkeypatch.setattr(ec.time, "time", lambda: NOW)
    ec.eventinfo_handler(object(), service=_ref(), event=FakeEvent(NOW - 3600, 1800), eventName="x")
    assert len(played) == 1 and played[0]["id"] == SID


def test_handler_no_archive_no_play(monkeypatch, xtream_source, sync_threads, e2root):
    c = FakeClient(xtream_source, [])
    played, infos = [], []
    monkeypatch.setattr(pdata, "load_source", lambda: xtream_source)
    monkeypatch.setattr(pdata, "PlayerClient", lambda *a, **k: c)
    monkeypatch.setattr(ec, "play_catchup", lambda *a, **k: played.append(a))
    monkeypatch.setattr(ec, "_info", lambda s, t: infos.append(t))
    ec.eventinfo_handler(object(), service=_ref(), event=FakeEvent(NOW - 3600, 1800))
    ec.eventinfo_handler(object(), servicelist=object())          # pasek EPG: bez audycji
    assert not played and infos == [ec.NO_ARCHIVE, ec.NO_EVENT]


def test_play_catchup_uses_start_player(monkeypatch, xtream_source, sync_threads, e2root):
    from PLMaker import ui_player
    calls = []
    monkeypatch.setattr(ui_player, "start_player", lambda session, ctx, pl, idx, pos, callback=None:
                        calls.append((pl, idx, pos)))
    c = FakeClient(xtream_source, [CH])
    item, _ = ec.catchup_item(CH, ec.event_info(FakeEvent(NOW - 3600, 1800)), NOW)
    ec.play_catchup(object(), c, item, store=object())
    assert c.resolved and calls[0][0][0]["url_style"] == "path" and calls[0][1:] == (0, 0)


def test_descriptor_factory():
    class PD(object):
        WHERE_EVENTINFO = 13

        def __init__(self, **kw):
            self.kw = kw

    from PLMaker.model import Options
    opts = Options.defaults()
    assert ec.plugin_descriptors(PD, opts) == []          # funkcja eksperymentalna: domyslnie wylaczona
    opts.epg_catchup_enabled = True
    d = ec.plugin_descriptors(PD, opts)
    assert len(d) == 1 and d[0].kw["where"] == 13 and d[0].kw["name"] == ec.MENU_NAME
    assert d[0].kw["fnc"] is ec.eventinfo_handler
    opts.epg_catchup_enabled = False
    assert ec.plugin_descriptors(PD, opts) == []
