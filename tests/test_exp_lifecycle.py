# -*- coding: utf-8 -*-
# Eksperymentalne 2.1: cykl zycia kazdej funkcji na prawdziwych modulach (bez atrap modulow):
# wlaczenie w SX -> start -> dzialanie -> wylaczenie -> sprzatniecie; oraz "wszystko wylaczone = jak 2.0".
from __future__ import annotations

import http.client
import os
import socket
import sys
import threading

import pytest

from conftest import TEST_BASE, TEST_PASS, TEST_USER
from PLMaker import compat, experimental, notify_ext, settings
from PLMaker import player as pdata
from PLMaker.model import Options

EXP_MODULES = ("relay", "webui", "failover", "parental", "epg_catchup", "recorder", "episodes_watch", "feed",
               "subtitles", "speedtest")
NOW = 1764500000


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def env(e2root, xtream_source, secrets, sync_threads, monkeypatch):
    """Wspolne Options (jak config.plugins.plmaker) i extras.json w katalogu testu."""
    opts = Options.defaults()
    monkeypatch.setattr(settings, "get_options", lambda: opts)
    monkeypatch.setattr(pdata, "load_source", lambda: xtream_source)
    yield opts
    experimental.stop()
    notify_ext.remove_watchdog_hook()


def _toggle(opts, key, value, extras=None):
    """Zapis strony SX: snapshot przed/po + apply_changes (jak PLMakerExperimentalPage._applyRuntime)."""
    before = experimental.snapshot(opts, extras or notify_ext.load_extras())
    if key in Options.field_names():
        setattr(opts, key, value)
    else:
        notify_ext.save_extras({key: value})
    after = experimental.snapshot(opts, notify_ext.load_extras())
    return experimental.apply_changes(before, after, session=None, options=opts)


def _refused(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return False
    except OSError:
        return True


def test_relay_lifecycle(env):
    from PLMaker import relay
    env.relay_port = _free_port()
    assert _toggle(env, "relay_enabled", True) == []
    r = relay.get_relay()
    assert r is not None and r.running
    live = "5002:0:1:1:0:0:0:0:0:0:%s/live/%s/%s/1001.ts:TVP 1" % (TEST_BASE.replace(":", "%3a"), TEST_USER,
                                                                    TEST_PASS)
    out = relay.make_relay_ref(live, r)
    assert "127.0.0.1" in out and TEST_PASS not in out
    _toggle(env, "relay_enabled", False)
    assert relay.get_relay() is None and _refused(env.relay_port)


def test_webui_lifecycle(env):
    from PLMaker import webui
    port = _free_port()
    notify_ext.save_extras({"webui_port": port, "webui_pin": "135790"})
    assert _toggle(env, "webui_enabled", True) == []
    assert webui.is_running() and webui.current_pin() == "135790"
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("GET", "/")
    resp = c.getresponse()
    assert resp.status == 200 and "PIN" in resp.read().decode("utf-8")
    c.close()
    _toggle(env, "webui_pin", "246802")                       # sam PIN: bez restartu, nowy PIN od razu
    assert webui.is_running() and webui.current_pin() == "246802" and webui.current_port() == port
    _toggle(env, "webui_enabled", False)
    assert not webui.is_running() and _refused(port) and notify_ext._hook is None


def test_notify_lifecycle(env):
    _toggle(env, "notify_enabled", True)
    assert notify_ext.is_running() and notify_ext._hook is not None
    _toggle(env, "notify_enabled", False)
    assert not notify_ext.is_running() and notify_ext._hook is None


def test_parental_lifecycle(env, monkeypatch):
    from PLMaker import parental
    monkeypatch.setattr(parental, "PBKDF2_ROUNDS", 10)
    parental.relock()
    parental.set_pin("1234")
    _toggle(env, "parental_enabled", True)
    assert parental.config()["enabled"]
    asked, went = [], []
    monkeypatch.setattr(parental, "require_pin", lambda s, go, *a, **k: asked.append(go) or False)
    experimental.parental_gate(None, "FOR ADULTS XXX", lambda: went.append(1), env)
    assert asked and not went
    assert experimental.parental_hidden(env)("FOR ADULTS XXX") is True
    _toggle(env, "parental_enabled", False)
    assert not parental.config()["enabled"] and experimental.parental_hidden(env) is None
    experimental.parental_gate(None, "FOR ADULTS XXX", lambda: went.append(1), env)
    assert went == [1]
    parental.relock()


def _event_info(monkeypatch):
    from PLMaker import epg_catchup
    said = []
    monkeypatch.setattr(epg_catchup, "_info", lambda session, text, *a, **k: said.append(text))
    return said


def test_recorder_lifecycle(env, monkeypatch, e2root):
    from PLMaker import epg_catchup, recorder
    env.recorder_path = os.path.join(e2root, "movie")
    env.recorder_backend = "plmaker"
    downloads = []
    monkeypatch.setattr(recorder, "stream_download",
                        lambda url, path, stop, cancel, *a, **k: downloads.append(path) or 0)
    said = _event_info(monkeypatch)
    _toggle(env, "recorder_enabled", True)
    rec = recorder.get_recorder()
    assert rec.timer is not None and rec.timer.isActive()
    ref = "5002:0:1:0:0:0:0:0:0:0:%s/live/%s/%s/1003.ts:TVP Info" % (TEST_BASE.replace(":", "%3a"), TEST_USER,
                                                                      TEST_PASS)
    import time
    ev = {"begin": int(time.time()) + 3600, "duration": 1800, "name": "Wiadomości", "plot": ""}
    monkeypatch.setattr(epg_catchup, "event_info", lambda e: ev)
    recorder.eventinfo_handler(None, ref, object())
    assert said and said[-1].startswith("Zaplanowano nagranie") and len(rec.list()) == 1
    assert experimental.plugin_descriptors(_PD, env)                   # wpis w menu audycji
    _toggle(env, "recorder_enabled", False)
    assert rec.stopped and not rec.timer.isActive() and recorder._recorder is None
    recorder.eventinfo_handler(None, ref, object())
    assert said[-1] == recorder.FEATURE_OFF and not downloads
    assert experimental.plugin_descriptors(_PD, env) == []


class _PD(object):
    WHERE_EVENTINFO = 7

    def __init__(self, **kw):
        self.kw = kw


def test_epg_catchup_lifecycle(env, monkeypatch):
    from PLMaker import epg_catchup
    said = _event_info(monkeypatch)
    notices = _toggle(env, "epg_catchup_enabled", True)
    assert notices == ["Archiwum z programu TV: Zadziała po restarcie dekodera"]
    assert [d.kw["name"] for d in experimental.plugin_descriptors(_PD, env)] == [epg_catchup.MENU_NAME]
    epg_catchup.eventinfo_handler(None, None, None)
    assert said[-1] == epg_catchup.NO_EVENT                    # dziala: prosi o wybor audycji
    _toggle(env, "epg_catchup_enabled", False)
    epg_catchup.eventinfo_handler(None, None, None)
    assert "wyłączona" in said[-1]


def test_episodes_lifecycle(env):
    from PLMaker import episodes_watch
    episodes_watch.reset_watch()
    w = episodes_watch.get_watch()
    w.data["new"] = [{"kind": "episode", "id": 7, "series_id": 3, "season": 1, "episode": 2, "title": "Dwa",
                      "series_name": "Serial", "t": NOW}]
    _toggle(env, "episodes_notify", True)
    row = experimental.episodes_start_row(pdata.get_store(), env)
    assert row and row["key"] == "new_episodes" and row["right"] == "1"
    _toggle(env, "episodes_notify", False)
    assert experimental.episodes_start_row(pdata.get_store(), env) is None
    episodes_watch.reset_watch()


def test_feed_hidden_and_not_written_until_published(env):
    """Feed na GitHub Pages nie istnieje (404): przelacznik ukryty, plik nie powstaje, stary jest sprzatany."""
    from PLMaker import feed
    assert feed.FEED_PUBLISHED is False
    rows = [r[0] for r in settings.page_rows("SX", lambda k: True)]
    assert "feed_enabled" not in rows and "hdr_exp_feed" not in rows
    os.makedirs(compat.path(feed.OPKG_DIR))
    assert _toggle(env, "feed_enabled", True) == []
    assert not os.path.exists(feed.conf_path())
    compat.atomic_write_text(feed.conf_path(), feed.conf_text(), 0o644)      # z 2.1.4-2.1.6
    experimental.start(None, env)
    assert not os.path.exists(feed.conf_path())


def test_feed_lifecycle(env, monkeypatch):
    from PLMaker import feed
    monkeypatch.setattr(feed, "FEED_PUBLISHED", True)
    assert "feed_enabled" in [r[0] for r in settings.page_rows("SX", lambda k: True)]
    notices = _toggle(env, "feed_enabled", True)
    assert notices and "opkg" in notices[0]                   # system bez opkg: komunikat, nic nie zapisane
    env.feed_enabled = False
    os.makedirs(compat.path(feed.OPKG_DIR))
    assert _toggle(env, "feed_enabled", True) == []
    assert os.path.isfile(feed.conf_path())
    _toggle(env, "feed_enabled", False)
    assert not os.path.exists(feed.conf_path())


def test_subs_and_speedtest_and_failover_flags(env):
    _toggle(env, "subs_enabled", True)
    assert experimental.subs_enabled(env)
    _toggle(env, "subs_enabled", False)
    assert not experimental.subs_enabled(env)
    _toggle(env, "speedtest_enabled", True)
    assert experimental.enabled("speedtest", env)
    _toggle(env, "speedtest_enabled", False)
    assert not experimental.enabled("speedtest", env)
    assert experimental.failover_backup_ref("x", 9, env) is None


# ====================================================================== wszystko wylaczone = zachowanie 2.0

def test_all_off_identical_behaviour(e2root, monkeypatch, sync_threads):
    import PLMaker
    for m in EXP_MODULES:                    # po tescie modul wraca (inne testy trzymaja referencje)
        monkeypatch.delitem(sys.modules, "PLMaker." + m, raising=False)
        if hasattr(PLMaker, m):
            monkeypatch.delattr(PLMaker, m)
    opts = Options.defaults()
    monkeypatch.setattr(settings, "get_options", lambda: opts)
    threads = threading.active_count()
    from PLMaker import ui_player
    store = pdata.get_store()
    keys_before = [r["key"] for r in ui_player.start_rows(store)]
    assert experimental.start(None, opts) == []
    assert experimental.parental_hidden(opts) is None
    assert experimental.after_media_update(None, opts) is False
    assert experimental.relay_ref({"url": "http://127.0.0.1:8765/s/abc"}) is False
    assert experimental.plugin_descriptors(_PD, opts) == []
    experimental.stop()
    assert [r["key"] for r in ui_player.start_rows(store)] == keys_before
    assert "new_episodes" not in keys_before
    assert threading.active_count() == threads
    loaded = [m for m in EXP_MODULES if "PLMaker." + m in sys.modules]
    assert loaded == [], loaded
    assert not os.path.exists(compat.path("/etc/opkg/plmaker-feed.conf"))
    assert not os.path.exists(compat.path(notify_ext.EXTRAS_PATH))
