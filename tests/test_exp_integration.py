# -*- coding: utf-8 -*-
# Integracja funkcji eksperymentalnych: strona ustawien SX, podpiecie modulow (atrapy), gwarancja
# "wszystko wylaczone = zadnej zmiany zachowania", sekrety poza /etc/enigma2/settings, pakiet ipk.
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
import types

import pytest

from conftest import dialog_kind, widgets
from PLMaker import compat, experimental, notify_ext, settings, watchdog
from PLMaker import player as pdata
from PLMaker.model import Options

ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
PLUGIN_DIR = os.path.join(ROOT, "src", "PLMaker")

MASTER_TOGGLES = ("relay_enabled", "failover_enabled", "parental_enabled", "epg_catchup_enabled", "recorder_enabled",
                  "episodes_notify", "subs_enabled", "webui_enabled", "notify_enabled", "feed_enabled",
                  "speedtest_enabled")
VISIBLE_TOGGLES = tuple(k for k in MASTER_TOGGLES if k != "feed_enabled")   # feed ukryty (FEED_PUBLISHED)
ALWAYS_VISIBLE = ("tmdb_api_key",)         # 2.1.3: klucz TMDB bez osobnego przelacznika
SECRET_KEYS = ("webui_pin", "api_token", "telegram_token", "ha_webhook_url", "subs_api_key", "subs_username",
               "subs_password")
NEW_MODULES = ("experimental.py", "ui_experimental.py", "relay.py", "webui.py", "notify_ext.py", "failover.py",
               "parental.py", "epg_catchup.py", "recorder.py", "episodes_watch.py", "feed.py", "subtitles.py",
               "speedtest.py")


def _all_off_extras():
    return dict(notify_ext.EXTRA_DEFAULTS)


class _Rec(object):
    """Atrapa modulu: kazde wywolanie zapisywane w calls jako (nazwa, args, kwargs)."""

    def __init__(self, name, **returns):
        self.__name__ = name
        self.calls = []
        self._returns = returns

    def __getattr__(self, attr):
        if attr.startswith("__"):
            raise AttributeError(attr)

        def fn(*a, **k):
            self.calls.append((attr, a, k))
            r = self._returns.get(attr)
            return r(*a, **k) if callable(r) else r
        return fn

    def called(self, attr):
        return [c for c in self.calls if c[0] == attr]


@pytest.fixture
def fakes(monkeypatch):
    """experimental._mod / _loaded -> atrapy modulow eksperymentalnych (zadnych watkow ani portow)."""
    mods = {
        "relay": _Rec("relay", start=lambda *a, **k: object()),
        "webui": _Rec("webui", start=8780, is_running=False),
        "notify_ext": _Rec("notify_ext"),
        "parental": _Rec("parental", has_pin=True, sync_enigma_blacklist="own", is_locked=True,
                         require_pin=False),
        "recorder": _Rec("recorder", start=lambda *a, **k: object()),
        "feed": _Rec("feed", apply_setting=True),
        "failover": _Rec("failover", refresh_map=3, has_backup=False),
        "episodes_watch": _Rec("episodes_watch"),
        "epg_catchup": _Rec("epg_catchup", plugin_descriptors=["catchup"]),
    }
    mods["recorder"]._returns["plugin_descriptors"] = ["record"]
    monkeypatch.setattr(experimental, "_mod", lambda name: mods[name])
    monkeypatch.setattr(experimental, "_loaded", lambda name: mods.get(name))
    return mods


# ====================================================================== deklaracja strony SX

def test_sx_page_declared_and_reachable_from_advanced():
    rows = settings.PAGES["SX"]
    assert ("open_experimental", "sub", "SX", "") in settings.PAGES["S14"]
    assert "eksperymentalne" in settings.PAGE_TITLES["SX"].lower()
    assert "eksperymentalne" in settings.EXPERIMENTAL_BANNER.lower() and "wyłączone" in settings.EXPERIMENTAL_BANNER
    assert settings.PAGE_HELP["SX"] and settings.PAGE_BUTTONS["SX"][1] == "Zapisz"
    for key, kind, _t, _c in rows + [r for r in settings.PAGES["S14"] if r[0].endswith("experimental")]:
        assert settings.LABELS.get(key), key
        assert settings.DESCRIPTIONS.get(key), key
        assert settings.DESCRIPTIONS[key].count("\n") <= 1, key
    for key, kind, _t, _c in rows:
        if kind == "cfg":
            assert key in settings.CONFIG_KEYS, key
            if dict((d[0], d[1]) for d in settings._DEFS)[key] == "select":
                assert key in settings.CHOICES, key
        if kind == "ui":
            assert key in notify_ext.EXTRA_DEFAULTS, key          # extras.json (0600)


def test_one_master_toggle_per_feature_all_default_off():
    opts = Options.defaults()
    sx = [r[0] for r in settings.PAGES["SX"]]
    for key in MASTER_TOGGLES:
        assert key in sx, key
        default = getattr(opts, key, None) if key in settings.CONFIG_KEYS else notify_ext.EXTRA_DEFAULTS[key]
        assert default is False, key
        cfg_default = dict((d[0], d[2]) for d in settings._DEFS).get(key, False)
        assert cfg_default is False, key
    assert set(experimental.FEATURE_KEYS) == {"relay", "failover", "parental", "epg_catchup", "recorder",
                                              "episodes", "subs", "webui", "notify", "feed", "speedtest"}
    flags = experimental.flags(opts, _all_off_extras())
    assert flags and not any(flags.values())
    assert experimental.summary(opts, _all_off_extras()) == "wszystkie wyłączone"


def test_suboptions_visible_only_when_feature_on():
    opts = Options.defaults()
    extras = _all_off_extras()

    def get_from(values):
        return lambda k: values.get(k, getattr(opts, k, extras.get(k)))

    visible = [r[0] for r in settings.page_rows("SX", get_from({}))]
    assert [k for k in visible if not k.startswith("hdr_")] == [k for k in (r[0] for r in settings.PAGES["SX"])
                                                                if k in VISIBLE_TOGGLES + ALWAYS_VISIBLE]
    groups = {"relay_enabled": ("relay_buffer_mb", "relay_prefill_s", "relay_give_up_s", "relay_port"),
              "failover_enabled": ("open_backup_source", "failover_retries"),
              "parental_enabled": ("open_parental_pin", "parental_lock_adult", "open_parental_bouquets",
                                   "parental_use_enigma"),
              "recorder_enabled": ("recorder_backend", "recorder_path", "recorder_pad_before", "recorder_pad_after"),
              "subs_enabled": ("subs_api_key", "subs_lang", "subs_fallback_en", "subs_username", "subs_password"),
              "webui_enabled": ("open_webui_pin", "webui_port", "webui_pin", "api_token"),
              "notify_enabled": ("telegram_token", "telegram_chat_id", "ha_webhook_url", "notify_expiry_days",
                                 "notify_update_failed", "notify_watchdog")}
    for toggle, subs in groups.items():
        rows = [r[0] for r in settings.page_rows("SX", get_from({toggle: True}))]
        assert all(s in rows for s in subs), toggle
        others = [s for t, ss in groups.items() if t != toggle for s in ss]
        assert not any(s in rows for s in others), toggle


def test_secrets_never_in_enigma_settings_defs():
    fields = set(Options.field_names())
    for key in SECRET_KEYS:
        assert key not in settings.CONFIG_KEYS and key not in fields, key
        assert key in notify_ext.SECRET_KEYS, key
    # reset strony nie kasuje sekretow
    assert not set(SECRET_KEYS) & set(settings.RESET_KEYS["SX"])


def test_all_master_toggles_reset_to_off():
    for key in MASTER_TOGGLES:
        assert key in settings.RESET_KEYS["SX"], key


# ====================================================================== ekran SX (atrapa sesji Enigmy)

def _labels(screen):
    return [str(e[0]) for e in widgets(screen)["config"].list]


def _goto(screen, prefix):
    w = widgets(screen)["config"]
    for i, entry in enumerate(list(w.list)):
        if str(entry[0]).startswith(prefix):
            w.setCurrentIndex(i)
            w.index = i
            return
    raise AssertionError("brak wiersza %r: %s" % (prefix, _labels(screen)))


def _open_sx(gui):
    ui = importlib.import_module("PLMaker.ui")
    settings.init_config()
    host = ui.SessionHost(gui.session)
    ui.open_page(host, "SX")
    page = gui.session.top()
    uix = importlib.import_module("PLMaker.ui_experimental")
    assert isinstance(page, uix.PLMakerExperimentalPage) and page.page == "SX"
    return page


def test_sx_screen_all_off_shows_only_master_toggles(gui):
    page = _open_sx(gui)
    labels = [l for l in _labels(page) if not l.startswith("——")]
    assert labels == [settings.LABELS[k] for k in (r[0] for r in settings.PAGES["SX"]) if k in VISIBLE_TOGGLES + ALWAYS_VISIBLE]
    texts = " ".join(t for t in (getattr(w, "text", "") for w in widgets(page).values()) if isinstance(t, str))
    assert settings.EXPERIMENTAL_BANNER in texts                     # wyraznie oznaczone jako eksperymentalne
    page._els["relay_enabled"].value = True
    page._buildList()
    assert "Wielkość bufora (MB)" in _labels(page) and "Port przekaźnika (lokalny)" in _labels(page)


def test_sx_reachable_from_advanced_page(gui):
    ui = importlib.import_module("PLMaker.ui")
    settings.init_config()
    ctx = ui.SetupContext()
    ctx.advanced_warned = True
    host = ui.SessionHost(gui.session)
    ui.open_page(host, "S14", ctx)
    s14 = gui.session.top()
    assert "Funkcje eksperymentalne ›" in _labels(s14)
    _goto(s14, "Funkcje eksperymentalne")
    assert s14._els["open_experimental"].value == "v"
    s14.keySelect()
    assert type(gui.session.top()).__name__ == "PLMakerExperimentalPage"


def test_sx_save_with_nothing_changed_is_noop(gui, monkeypatch):
    calls = []
    monkeypatch.setattr(experimental, "_start_one", lambda *a: calls.append(("start", a)))
    monkeypatch.setattr(experimental, "_stop_one", lambda *a: calls.append(("stop", a)))
    popups = []
    monkeypatch.setattr(compat, "add_popup", lambda *a, **k: popups.append(a))
    page = _open_sx(gui)
    page.keySave()
    assert gui.session.top() is not page
    assert calls == [] and popups == []
    assert not os.path.exists(compat.path(notify_ext.EXTRAS_PATH))     # zaden plik nie powstal


def test_sx_secrets_saved_to_extras_0600_not_settings(gui, monkeypatch):
    monkeypatch.setattr(compat, "add_popup", lambda *a, **k: None)
    page = _open_sx(gui)
    page._els["subs_enabled"].value = True
    page._els["notify_enabled"].value = True
    page._els["subs_api_key"].value = "SUBSKEY-123456"
    page._els["subs_password"].value = "subs-secret-pw"
    page._els["telegram_token"].value = "123:TELEGRAMTOKEN"
    page._buildList()
    monkeypatch.setattr(experimental, "_start_one", lambda *a: True)
    page.keySave()
    p = compat.path(notify_ext.EXTRAS_PATH)
    data = json.load(open(p, encoding="utf-8"))
    assert data["subs_api_key"] == "SUBSKEY-123456" and data["telegram_token"] == "123:TELEGRAMTOKEN"
    assert data["notify_enabled"] is True
    if os.name != "nt":
        assert (os.stat(p).st_mode & 0o777) == 0o600
    sect = settings.section()
    stored = " ".join(str(getattr(getattr(sect, k, None), "saved_value", "") or "") for k in settings.ALL_CONFIG_KEYS)
    for secret in ("SUBSKEY", "subs-secret-pw", "TELEGRAMTOKEN"):
        assert secret not in stored
    assert getattr(sect, "subs_enabled").saved_value is not None        # przelacznik zapisany w configu
    assert notify_ext.load_extras()["subs_password"] == "subs-secret-pw"


def test_sx_restart_notice_for_menu_entries(gui, monkeypatch):
    popups = []
    monkeypatch.setattr(compat, "add_popup", lambda text, *a, **k: popups.append(text))
    page = _open_sx(gui)
    page._els["epg_catchup_enabled"].value = True
    page.keySave()
    assert popups and "Zadziała po restarcie dekodera" in popups[0]


def test_sx_restore_defaults_turns_everything_off_keeps_secrets(gui):
    page = _open_sx(gui)
    for key in ("relay_enabled", "webui_enabled", "subs_enabled"):
        page._els[key].value = True
    page._els["subs_api_key"].value = "KEEPME-1234"
    page.keyBlue()
    gui.session.answer(True)
    assert not any(page._els[k].value for k in MASTER_TOGGLES if k in page._els)
    assert page._els["subs_api_key"].value == "KEEPME-1234"


def test_sx_rejects_bad_webui_pin(gui):
    page = _open_sx(gui)
    page._els["webui_enabled"].value = True
    page._els["webui_pin"].value = "12ab"
    page.keySave()
    assert dialog_kind(gui.session.top()) == "MessageBox"
    gui.session.answer()
    assert gui.session.top() is page


def test_sx_parental_toggle_asks_for_pin(gui, monkeypatch):
    from PLMaker import parental
    monkeypatch.setattr(parental, "PBKDF2_ROUNDS", 10)
    page = _open_sx(gui)
    _goto(page, "Blokada rodzicielska")
    page._els["parental_enabled"].value = True
    page._entryChanged()
    assert dialog_kind(gui.session.top()) == "VirtualKeyBoard"       # bez InputBox (PC) - klawiatura
    gui.session.answer("1234")
    gui.session.answer("1234")
    assert parental.has_pin()
    assert dialog_kind(gui.session.top()) == "MessageBox"
    gui.session.answer()
    assert "Ustaw PIN ›" in _labels(page)


def test_sx_backup_source_saved_0600(gui, monkeypatch):
    from PLMaker import failover
    page = _open_sx(gui)
    page._els["failover_enabled"].value = True
    page._buildList()
    _goto(page, "Link do źródła zapasowego")
    page.keySelect()
    assert dialog_kind(gui.session.top()) == "VirtualKeyBoard"
    monkeypatch.setattr(experimental, "refresh_failover_async", lambda *a: None)
    gui.session.answer("http://backup.invalid:8080/get.php?username=bu&password=bp&type=m3u_plus")
    src = failover.load_backup_source()
    assert src.link.startswith("http://backup.invalid")
    p = compat.path(failover.BACKUP_SOURCES_PATH)
    assert os.path.exists(p)
    if os.name != "nt":
        assert (os.stat(p).st_mode & 0o777) == 0o600
    assert "backup.invalid" in page._summary("XBACKUP")


# ====================================================================== podpiecie (atrapy modulow)

def test_start_all_off_imports_and_starts_nothing(monkeypatch):
    def boom(name):
        raise AssertionError("import modulu %s przy wylaczonych funkcjach" % name)
    monkeypatch.setattr(experimental, "_mod", boom)
    assert experimental.start(object(), Options.defaults(), _all_off_extras()) == []
    monkeypatch.setattr(experimental, "_loaded", lambda name: None)
    experimental.stop()                                              # nic nie dziala - nic do zatrzymania
    assert experimental.plugin_descriptors(object, Options.defaults()) == []
    assert experimental.after_bouquets_reloaded(Options.defaults()) is None
    assert experimental.failover_refresh(Options.defaults()) is None
    assert experimental.after_media_update(None, Options.defaults()) is False
    assert experimental.episodes_start_row(None, Options.defaults()) is None
    assert experimental.failover_backup_ref("x", 9, Options.defaults()) is None
    assert experimental.failover_switch_back("x", Options.defaults()) is None
    assert experimental.subs_enabled(Options.defaults()) is False
    went = []
    assert experimental.parental_gate(None, "XXX dla dorosłych", lambda: went.append(1), Options.defaults())
    assert went == [1]


def test_start_relay_with_options_and_session(fakes):
    opts = Options.defaults()
    opts.relay_enabled = True
    opts.relay_port = 8799
    session = object()
    assert experimental.start(session, opts, _all_off_extras()) == ["relay"]
    name, a, k = fakes["relay"].called("start")[0]
    assert k["port"] == 8799 and k["session"] is session and k["buffer_mb"] == 24
    assert k["user_agent"] == opts.user_agent and k["verify_ssl"] is True and k["give_up_s"] == 90.0


def test_start_each_runtime_feature(fakes):
    opts = Options.defaults()
    opts.parental_enabled = True
    opts.recorder_enabled = True
    extras = dict(_all_off_extras(), webui_enabled=True, notify_enabled=True)
    started = experimental.start("S", opts, extras)
    assert started == ["webui", "notify", "parental", "recorder"]
    assert fakes["webui"].called("start") and fakes["notify_ext"].called("start")
    assert fakes["parental"].called("install_standby_hook") and fakes["parental"].called("sync_enigma_blacklist")
    assert fakes["recorder"].called("reset_recorder") and fakes["recorder"].called("start")[0][1] == ("S",)
    assert not fakes["relay"].calls


def test_stop_stops_running_features(fakes):
    experimental.stop()
    for name in ("relay", "webui", "notify_ext", "recorder"):
        assert fakes[name].called("stop"), name


def _snap(opts=None, **extras):
    return experimental.snapshot(opts or Options.defaults(), dict(_all_off_extras(), **extras))


def test_apply_changes_starts_and_stops_at_runtime(fakes):
    on = Options.defaults()
    on.relay_enabled = True
    on.recorder_enabled = True
    off = Options.defaults()
    before, after = _snap(off), _snap(on, webui_enabled=True)
    assert experimental.apply_changes(before, after, "S", on) == ["Nagrywanie kanałów IPTV: %s"
                                                                  % experimental.RESTART_TEXT]
    assert fakes["relay"].called("start") and fakes["webui"].called("start") and fakes["recorder"].called("start")
    experimental.apply_changes(after, before, "S", off)
    assert fakes["relay"].called("stop") and fakes["webui"].called("stop") and fakes["recorder"].called("stop")


def test_apply_changes_restarts_relay_on_param_change(fakes):
    a = Options.defaults()
    a.relay_enabled = True
    b = Options.defaults()
    b.relay_enabled = True
    b.relay_buffer_mb = 48
    experimental.apply_changes(_snap(a), _snap(b), None, b)
    assert fakes["relay"].called("stop") and fakes["relay"].called("start")[0][2]["buffer_mb"] == 48
    fakes["relay"].calls.clear()
    experimental.apply_changes(_snap(b), _snap(b), None, b)               # bez zmian - nic
    assert fakes["relay"].calls == []


def test_apply_changes_feed_and_parental_and_notice(fakes):
    a, b = Options.defaults(), Options.defaults()
    b.feed_enabled = True
    b.parental_enabled = True
    b.epg_catchup_enabled = True
    notes = experimental.apply_changes(_snap(a), _snap(b), None, b)
    assert fakes["feed"].called("apply_setting")[0][1] == (True,)
    assert fakes["parental"].called("set_options") and fakes["parental"].called("sync_enigma_blacklist")
    assert notes == ["Archiwum z programu TV: Zadziała po restarcie dekodera"]
    experimental.apply_changes(_snap(b), _snap(a), None, a)
    assert fakes["feed"].called("apply_setting")[-1][1] == (False,)
    assert fakes["parental"].called("set_options")[-1][2]["enabled"] is False     # wylaczenie: sprzatanie


def test_relay_start_failure_reported(fakes):
    fakes["relay"]._returns["start"] = None
    on = Options.defaults()
    on.relay_enabled = True
    notes = experimental.apply_changes(_snap(), _snap(on), None, on)
    assert any("port" in n for n in notes)


def test_plugin_descriptors_only_when_enabled(fakes):
    opts = Options.defaults()
    assert experimental.plugin_descriptors(object, opts) == []
    opts.epg_catchup_enabled = True
    assert experimental.plugin_descriptors(object, opts) == ["catchup"]
    opts.recorder_enabled = True
    assert experimental.plugin_descriptors(object, opts) == ["catchup", "record"]


def test_plugin_wiring_sessionstart_shutdown_and_menu(gui, monkeypatch):
    plugin = importlib.import_module("PLMaker.plugin")
    calls = []
    monkeypatch.setattr(experimental, "start", lambda session=None, **k: calls.append(("start", session)))
    monkeypatch.setattr(experimental, "stop", lambda: calls.append(("stop",)))
    session = gui.session
    plugin.sessionstart(0, session)
    assert ("start", session) in calls
    plugin.sessionstart(1, session)
    assert ("stop",) in calls
    base = plugin.Plugins()                                          # wszystko wylaczone: bez nowych wpisow
    seen = []
    monkeypatch.setattr(experimental, "plugin_descriptors", lambda PD, opts: seen.append(opts) or ["EVENTINFO"])
    descs = plugin.Plugins()
    assert descs[:len(base)] and len(descs) == len(base) + 1 and descs[-1] == "EVENTINFO" and seen


def test_plugin_media_done_hooks_episodes(monkeypatch, sync_threads):
    plugin = importlib.import_module("PLMaker.plugin")
    seen = []
    monkeypatch.setattr(experimental, "after_media_update", lambda res: seen.append(res))
    res = types.SimpleNamespace(ok=True, error="")
    plugin._background._media_done(res)
    assert seen == [res]


def test_after_media_update_runs_in_worker_thread(fakes, sync_threads):
    opts = Options.defaults()
    assert experimental.after_media_update(types.SimpleNamespace(ok=True), opts) is False
    opts.episodes_notify = True
    assert experimental.after_media_update(types.SimpleNamespace(ok=False), opts) is False
    assert experimental.after_media_update(types.SimpleNamespace(ok=True), opts) is True
    assert fakes["episodes_watch"].called("after_media_update")


def test_worker_finish_v11_refreshes_failover_only_when_enabled(monkeypatch, e2root):
    from PLMaker import worker
    seen = []
    monkeypatch.setattr(experimental, "failover_refresh", lambda o, c: seen.append((o, c)))
    monkeypatch.setattr(worker, "build_channels_index", lambda ctx: None)
    monkeypatch.setattr(worker, "_selection_module", lambda: types.SimpleNamespace(save=lambda sel: None))
    res = worker.BuildResult(ok=True)
    ctx = types.SimpleNamespace(selection=object(), options=Options.defaults(), epg_names={})
    worker._finish_v11(ctx, res, cancel="C")
    assert seen == []
    ctx.options.failover_enabled = True
    worker._finish_v11(ctx, res, cancel="C")
    assert seen == [(ctx.options, "C")]


def test_failover_refresh_and_parental_hooks(fakes):
    opts = Options.defaults()
    opts.failover_enabled = True
    assert experimental.failover_refresh(opts, "cancel") == 3
    assert fakes["failover"].called("refresh_map")[0][1] == (opts, "cancel")
    opts.parental_enabled = True
    assert experimental.after_bouquets_reloaded(opts) == "own"


def test_parental_gate_requires_pin_when_locked(fakes):
    opts = Options.defaults()
    opts.parental_enabled = True
    went = []
    assert experimental.parental_gate("S", "Dla dorosłych", lambda: went.append(1), opts) is False
    assert went == [] and fakes["parental"].called("require_pin")[0][1][0] == "S"
    fakes["parental"]._returns["is_locked"] = False
    assert experimental.parental_gate("S", "Komedie", lambda: went.append(1), opts) is True and went == [1]


# ====================================================================== watchdog: przekaznik i zrodlo zapasowe

LIVE = "5002:0:1:1:0:0:0:0:0:0:http%3a//example.invalid%3a8080/live/testuser/testpass/1001.ts:TVP 1 HD"
BACKUP = "5002:0:1:1:0:0:0:0:0:0:http%3a//backup.invalid%3a8080/live/bu/bp/77.ts:TVP 1 HD"
RELAYED = "5002:0:1:1:0:0:0:0:0:0:http%3a//127.0.0.1%3a8765/s/abcdef:TVP 1 HD"


class _Ref(object):
    def __init__(self, s):
        self.s = s

    def toString(self):
        return self.s


class _Nav(object):
    def __init__(self):
        self.event = []
        self.ref = None
        self.calls = []

    def getCurrentlyPlayingServiceReference(self):
        return self.ref

    def getCurrentService(self):
        return None

    def stopService(self):
        self.calls.append("stop")

    def playService(self, ref, forceRestart=False):
        self.calls.append(("play", ref.toString() if ref is not None else None))
        self.ref = ref


def _monitor(opts, monkeypatch):
    monkeypatch.setattr(pdata, "_active", [0])
    monkeypatch.setattr(watchdog, "_make_ref", lambda s: _Ref(s))
    nav = _Nav()
    notes = []
    m = watchdog.SessionMonitor(types.SimpleNamespace(nav=nav), options_getter=lambda: opts, notify=notes.append)
    assert m.start()
    return m, nav, notes


def test_watchdog_failover_after_retries(e2root, monkeypatch):
    from PLMaker import failover
    asked = []
    monkeypatch.setattr(failover, "on_primary_failed", lambda ref, n: asked.append(ref) or BACKUP)
    opts = types.SimpleNamespace(failover_enabled=True, failover_retries=2)
    m, nav, notes = _monitor(opts, monkeypatch)
    nav.ref = _Ref(LIVE)
    m._onEvent(m.ev["evStart"])
    m.outage_start, m.attempt, m.restarting = 1.0, 1, True
    m._doPlay()                                                     # 1 proba < 2 - jeszcze glowne zrodlo
    assert nav.calls[-1] == ("play", LIVE) and asked == []
    m.attempt, m.restarting = 2, True
    m._doPlay()
    assert nav.calls[-1] == ("play", BACKUP) and asked == [LIVE]
    assert m.refstr == BACKUP and failover.NOTICE in notes
    m.stop()


def test_watchdog_failover_off_never_asks(e2root, monkeypatch):
    from PLMaker import failover
    monkeypatch.setattr(failover, "on_primary_failed", lambda *a: pytest.fail("failover przy wylaczonej funkcji"))
    monkeypatch.setattr(failover, "switch_back_check", lambda *a: pytest.fail("failover przy wylaczonej funkcji"))
    m, nav, notes = _monitor(None, monkeypatch)
    nav.ref = _Ref(LIVE)
    m._onEvent(m.ev["evStart"])
    m.outage_start, m.attempt, m.restarting = 1.0, 5, True
    m._doPlay()
    assert nav.calls[-1] == ("play", LIVE) and m._alt_timer is None
    assert m._threshold() == m.seconds
    m.stop()


def test_watchdog_switch_back_on_new_ref(e2root, monkeypatch):
    from PLMaker import failover
    monkeypatch.setattr(failover, "switch_back_check", lambda ref: BACKUP if ref == LIVE else None)
    m, nav, notes = _monitor(types.SimpleNamespace(failover_enabled=True), monkeypatch)
    nav.ref = _Ref(LIVE)
    m._onEvent(m.ev["evStart"])
    assert m._alt_timer is not None and m._alt_timer.isActive()
    m._alt_timer.fire()
    assert nav.calls[-1] == ("play", BACKUP)
    m.stop()


def test_watchdog_relay_refs_use_longer_threshold(e2root, monkeypatch):
    relay = importlib.import_module("PLMaker.relay")
    assert relay.is_relay_url("http://127.0.0.1:8765/s/abcdef")
    opts = types.SimpleNamespace(relay_enabled=True, relay_give_up_s=90, watchdog_seconds=10)
    m, nav, notes = _monitor(opts, monkeypatch)
    nav.ref = _Ref(RELAYED)
    m._onEvent(m.ev["evStart"])
    assert m.info["kind"] == pdata.KIND_LIVE and m.info["relay"] is True
    assert m._threshold() == 90 + watchdog.RELAY_MARGIN_S
    nav.ref = _Ref(LIVE)
    m._onEvent(m.ev["evStart"])
    assert not m.info.get("relay") and m._threshold() == 10
    m.stop()


# ====================================================================== Player, napisy, pakiet

def test_player_start_rows_new_episodes_only_when_enabled(e2root, monkeypatch):
    up = importlib.import_module("PLMaker.ui_player")
    store = pdata.get_store()
    base = [r["key"] for r in up.start_rows(store)]
    assert "new_episodes" not in base
    row = {"key": "new_episodes", "label": "Nowe odcinki ›", "right": "2", "hint": "h"}
    monkeypatch.setattr(experimental, "episodes_start_row", lambda st: row)
    assert [r["key"] for r in up.start_rows(store)] == base[:0] + ["new_episodes"] + base


def test_subtitles_secrets_from_extras(e2root):
    from PLMaker import subtitles
    notify_ext.save_extras({"subs_api_key": "APIKEY-777", "subs_username": "osuser", "subs_password": "ospw-1"})
    cfg = subtitles.config_from_options(Options.defaults())
    assert (cfg.api_key, cfg.username, cfg.password, cfg.lang) == ("APIKEY-777", "osuser", "ospw-1", "pl")
    assert "APIKEY" not in repr(cfg)


def test_norm_vod_info_keeps_external_ids():
    info = pdata.norm_vod_info({"info": {"name": "Film", "tmdb_id": "603", "imdb_id": "tt0133093"},
                                "movie_data": {"name": "Film"}})
    assert info["tmdb_id"] == 603 and info["imdb_id"] in ("tt0133093", 133093)
    series = pdata.norm_series_info({"info": {"name": "Serial", "tmdb": "1399"}, "episodes": {}}, 5)
    assert series["info"]["tmdb_id"] == 1399


def test_ipk_includes_all_experimental_modules():
    spec = importlib.util.spec_from_file_location("build_ipk_exp", os.path.join(ROOT, "packaging", "build_ipk.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    files = mod.collect_files(PLUGIN_DIR)
    for name in NEW_MODULES:
        assert name in mod.REQUIRED_FILES and name in files, name
    assert mod.missing_required(PLUGIN_DIR) == []


def test_player_subtitles_ref_and_parental_gate(e2root, monkeypatch):
    up = importlib.import_module("PLMaker.ui_player")
    monkeypatch.setattr(up, "make_service_ref", lambda s: _Ref(s))
    movie = {"kind": pdata.KIND_VOD, "id": 7, "name": "Film"}
    ref = "5002:0:1:0:0:0:0:0:0:0:http%3a//example.invalid%3a8080/movie/u/p/7.mkv:Film"
    nav = _Nav()

    class Host(up.PlayerMixin):
        def __init__(self):
            self.pm = types.SimpleNamespace(current=movie, last_pos=0)
            self.pm_ctx = types.SimpleNamespace(client=types.SimpleNamespace(service_ref=lambda it: ref))
            self.session = types.SimpleNamespace(nav=nav)
            self._pmSubs = None

        def _pmArm(self):
            pass

    h = Host()
    h.pmPlayCurrent(0)
    assert nav.calls[-1] == ("play", ref)                          # bez napisow - bez zmian
    h._pmSubs = (("vod", 7), "/tmp/plmaker_subs/os_1.pl.srt")
    h.pmPlayCurrent(30, restart=True)
    played = nav.calls[-1][1]
    assert played.startswith("4097:") and "&suburi=file%3a///tmp/plmaker_subs/os_1.pl.srt" in played
    h.pm.current = {"kind": pdata.KIND_VOD, "id": 8}
    h.pmPlayCurrent(0)
    assert nav.calls[-1] == ("play", ref)                          # napisy tylko dla swojego filmu
    assert up._subs_enabled() is False

    went, gates = [], []
    monkeypatch.setattr(experimental, "parental_gate", lambda s, cat, go, o: gates.append(cat) or go())
    scr = types.SimpleNamespace(session="S", ctx=types.SimpleNamespace(options=Options.defaults()))
    up.PlayerScreen._gated(scr, "Dla dorosłych", lambda: went.append(1))
    assert gates == ["Dla dorosłych"] and went == [1]


def test_sx_texts_polish_and_fit_fhd():
    """Etykiety i opisy strony SX: po polsku (bez ASCII zamiast ą/ę/ł…), mieszcza sie w FHD
    (etykieta + wartosc w wierszu 1640 px przy 30 px, opis w 2 liniach przy 26 px)."""
    import re
    from PLMaker import skin_fhd
    ascii_pl = re.compile(r"\b(wlacz|wylacz|haslo|hasla|zrodl|polaczen|sprobuj|wiecej|moze|predkos|uzyj|"
                          r"ktor|dostepn|nastepn|ogladan|odswiez)\w*", re.I)
    for key, kind, _t, _c in settings.PAGES["SX"]:
        label = settings.LABELS.get(key, "")
        desc = settings.DESCRIPTIONS.get(key, "")
        assert label, key
        assert not ascii_pl.search(label + " " + desc), (key, label, desc)
        assert skin_fhd.text_width(label, 30) <= 1200, key
        assert skin_fhd.text_width(desc, 26) <= 2 * 1600, key


def test_sx_webui_pin_saved_without_spaces(gui, monkeypatch):
    monkeypatch.setattr(compat, "add_popup", lambda *a, **k: None)
    monkeypatch.setattr(experimental, "_start_one", lambda *a: True)
    page = _open_sx(gui)
    page._els["webui_enabled"].value = True
    page._buildList()
    page._els["webui_pin"].value = " 482913 "
    assert page._extraValues()["webui_pin"] == "482913"
    assert page._validate({"webui_pin": "١٢٣٤٥٦"})   # cyfry arabskie - nie
    assert page._validate({"webui_pin": "482913"}) == ""
