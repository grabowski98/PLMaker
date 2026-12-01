# -*- coding: utf-8 -*-
# PLMaker (eksperymentalne) - powiadomienia Telegram / webhook HA: tresc, limity, zdarzenia (atrapa nadawcy).
from __future__ import annotations

import json
import logging
import time

import pytest

from PLMaker import compat, log, notify_ext, settings
from PLMaker.model import SourceConfig

LINK = "http://prov.example.invalid:8080/get.php?username=tajnyuser&password=tajnehaslo&type=m3u_plus"
SECRETS = ("tajnyuser", "tajnehaslo", LINK, "prov.example.invalid", "http://")
TG_TOKEN = "123456:ABCdefGHIjklMNO"
HOOK = "http://192.168.1.2:8123/api/webhook/plmaker-abc"


@pytest.fixture
def env(e2root, sync_threads):
    settings.save_source(SourceConfig(link=LINK))
    notify_ext.remove_watchdog_hook()
    notify_ext._wd.update(day="", restarts=0)
    yield e2root
    notify_ext.stop()
    notify_ext._monitor = None
    notify_ext.remove_watchdog_hook()


class Sender(object):
    def __init__(self, code=200):
        self.sent = []
        self.code = code

    def __call__(self, url, payload):
        self.sent.append((url, payload))
        return self.code


def make(clock=None, **cfg):
    base = dict(notify_ext.EXTRA_DEFAULTS)
    base.update(cfg)
    s = Sender()
    n = notify_ext.Notifier(sender=s, runner=lambda fn: fn(), clock=clock or time.time, extras=lambda: base)
    return n, s, base


def assert_clean(obj):
    blob = json.dumps(obj, ensure_ascii=False)
    for sec in SECRETS:
        assert sec not in blob, sec


# ---------------------------------------------------------------- tresc

def test_sanitize_removes_link_and_credentials(env):
    text = notify_ext.sanitize("Błąd %s, login tajnyuser, host prov.example.invalid:8080, haslo tajnehaslo" % LINK)
    for sec in SECRETS:
        assert sec not in text


def test_payload_shapes(env):
    tg = notify_ext.telegram_payload("42", "update_failed", "blad " + LINK)
    assert tg["chat_id"] == "42" and tg["disable_web_page_preview"] is True
    assert tg["text"].startswith("PLMaker: Aktualizacja nieudana\n")
    assert_clean(tg)
    wh = notify_ext.webhook_payload("expiry", "za 3 dni", {"days_left": 3, "note": LINK}, now=1000)
    assert wh == {"source": "plmaker", "event": "expiry", "title": "Konto IPTV wkrótce wygaśnie",
                  "message": "za 3 dni", "ts": 1000, "days_left": 3, "note": "[adres ukryty]"}


def test_sends_to_telegram_and_webhook(env):
    n, s, _ = make(telegram_token=TG_TOKEN, telegram_chat_id="777", ha_webhook_url=HOOK)
    assert n.notify("update_failed", "Aktualizacja nieudana: " + LINK, {"scope": "channels"}) == 2
    (u1, p1), (u2, p2) = s.sent
    assert u1 == "https://api.telegram.org/bot%s/sendMessage" % TG_TOKEN and p1["chat_id"] == "777"
    assert u2 == HOOK and p2["event"] == "update_failed" and p2["scope"] == "channels"
    assert_clean([p1, p2])
    assert TG_TOKEN not in log.mask("url " + u1)                        # token bota zarejestrowany jako sekret


def test_no_targets_nothing_sent(env):
    n, s, _ = make()
    assert n.notify("expiry", "x") == 0 and s.sent == []
    n, s, _ = make(telegram_token=TG_TOKEN)                             # bez chat id
    assert n.notify("expiry", "x") == 0
    n, s, _ = make(ha_webhook_url="ftp://x")
    assert n.notify("expiry", "x") == 0


def test_rate_limit_per_event_and_hourly(env):
    now = [10000.0]
    n, s, _ = make(clock=lambda: now[0], ha_webhook_url=HOOK)
    assert n.notify("watchdog_gave_up", "a") == 1
    assert n.notify("watchdog_gave_up", "b") == 0                       # to samo zdarzenie w oknie
    now[0] += notify_ext.EVENT_MIN_INTERVAL_S["watchdog_gave_up"] + 1
    assert n.notify("watchdog_gave_up", "c") == 1
    for i in range(notify_ext.MAX_PER_HOUR * 2):
        n.notify("update_failed", "x", key="k%d" % i)
    assert len(s.sent) == notify_ext.MAX_PER_HOUR
    now[0] += 3601
    assert n.notify("update_failed", "y", key="nowy") == 1


def test_sender_error_does_not_raise(env):
    def boom(url, payload):
        raise OSError("connect failed " + url)

    base = dict(notify_ext.EXTRA_DEFAULTS, telegram_token=TG_TOKEN, telegram_chat_id="1")
    n = notify_ext.Notifier(sender=boom, runner=lambda fn: fn(), extras=lambda: base)
    assert n.notify("test", "x") == 1


def test_no_send_while_shutting_down(env):
    n, s, _ = make(ha_webhook_url=HOOK)
    compat.mark_shutting_down(True)
    try:
        assert n.notify("test", "x") == 0
    finally:
        compat.mark_shutting_down(False)


# ---------------------------------------------------------------- extras.json

def test_extras_store_roundtrip(env):
    cfg = notify_ext.load_extras()
    assert cfg["webui_port"] == 8780 and cfg["webui_enabled"] is False
    notify_ext.save_extras({"webui_port": "8790", "notify_watchdog": "nie", "telegram_chat_id": 55, "obcy": 1})
    cfg = notify_ext.load_extras()
    assert cfg["webui_port"] == 8790 and cfg["notify_watchdog"] is False and cfg["telegram_chat_id"] == "55"
    assert "obcy" not in cfg
    assert set(notify_ext.EXTRA_LABELS) == set(notify_ext.EXTRA_DEFAULTS)


# ---------------------------------------------------------------- monitor stanu

def _monitor(state, **cfg):
    n, s, base = make(ha_webhook_url=HOOK, **cfg)
    m = notify_ext.NotifyMonitor(notifier=n, load_state=lambda: state)
    return m, s, base


def test_update_failed_only_for_new_runs(env):
    state = {"last_run": 100, "last_ok": False, "last_error": "stary blad"}
    m, s, _ = _monitor(state)
    m.start()
    assert m.tick() == []                                               # blad sprzed startu - bez powiadomienia
    state.update(last_run=200, last_ok=False, last_error="Serwer nie odpowiada: " + LINK)
    assert m.tick() == ["update_failed"]
    assert m.tick() == []                                               # ten sam przebieg - raz
    assert "Serwer nie odpowiada" in s.sent[0][1]["message"]
    assert_clean(s.sent[0][1])
    state.update(last_run=300, last_ok=True)
    state["media_update"] = {"last_run": 310, "ok": False, "error": "x"}
    assert m.tick() == ["update_failed"]
    assert s.sent[-1][1]["scope"] == "media"
    m.stop()


def test_update_failed_can_be_disabled(env):
    state = {"last_run": 1}
    m, s, _ = _monitor(state, notify_update_failed=False)
    m.start()
    state.update(last_run=2, last_ok=False)
    assert m.tick() == []
    m.stop()


def test_expiry_once_a_day(env):
    now = time.time()
    state = {"account": {"exp_date": int(now) + 3 * 86400 + 100}}
    m, s, base = _monitor(state, notify_expiry_days=7)
    base["_last_expiry_day"] = ""
    m.start()
    assert m.tick(now=now) == ["expiry"]
    p = s.sent[0][1]
    assert p["event"] == "expiry" and p["days_left"] == 3 and "za 3 dni" in p["message"]
    assert notify_ext.load_extras()["_last_expiry_day"] == notify_ext._today(now)     # przetrwa restart
    base["_last_expiry_day"] = notify_ext._today(now)
    assert m.tick(now=now + 60) == []
    m.stop()


def test_expiry_outside_window_or_disabled(env):
    now = time.time()
    m, s, _ = _monitor({"account": {"exp_date": int(now) + 30 * 86400}}, notify_expiry_days=7)
    assert m.tick(now=now) == []
    m, s, _ = _monitor({"account": {"exp_date": int(now) + 86400}}, notify_expiry_days=0)
    assert m.tick(now=now) == []
    m, s, _ = _monitor({"account": {}}, notify_expiry_days=7)
    assert m.tick(now=now) == []


# ---------------------------------------------------------------- straznik obrazu (log)

def test_watchdog_hook_counts_and_gives_up(env):
    m, s, _ = _monitor({})
    m.start()
    wd = log.get_logger("PLMaker.watchdog")
    wd.info("Watchdog: %s (%s %s, typ %d) - ponowne uruchomienie za %d s, proba %d/%d", "brak obrazu", "kanal",
            "12", 5002, 3, 1, 3)
    wd.info("Watchdog: brak obrazu (kanal 12, typ 5002, max polaczen 1) - wznowienie za 10 s, proba 2, od 10 s")
    assert notify_ext.watchdog_restarts_today() == 2
    assert s.sent == []
    wd.warning("Watchdog: %s %s nie wrocil przez %d min (%d prob) - koniec prob, zmien kanal", "kanal", "12", 5, 9)
    assert len(s.sent) == 1 and s.sent[0][1]["event"] == "watchdog_gave_up"
    assert s.sent[0][1]["watchdog_restarts_today"] == 2
    m.stop()
    wd.warning("Watchdog: kanal 12 nie wrocil przez 5 min (9 prob) - koniec prob, zmien kanal")
    assert len(s.sent) == 1                                             # po stop() bez powiadomien
    wd.info("Watchdog: x - ponowne uruchomienie za 3 s, proba 1/3")
    assert notify_ext.watchdog_restarts_today() == 3                    # licznik dziala dalej (panel/API)


def test_watchdog_notify_disabled(env):
    m, s, _ = _monitor({}, notify_watchdog=False)
    m.start()
    log.get_logger("PLMaker.watchdog").warning("Watchdog: kanal 1 nie wrocil przez 5 min (3 prob) - koniec prob")
    assert s.sent == []
    m.stop()


def test_hook_installed_once(env):
    notify_ext.install_watchdog_hook()
    notify_ext.install_watchdog_hook()
    hooks = [h for h in logging.getLogger("PLMaker.watchdog").handlers if isinstance(h, notify_ext._WatchdogLogHook)]
    assert len(hooks) == 1


def test_module_start_idempotent(env):
    a = notify_ext.start()
    b = notify_ext.start()
    assert a is b and a.running
    notify_ext.stop()
    assert not a.running
