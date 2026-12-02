# -*- coding: utf-8 -*-
# Testy settings.py (grupa E). Dane wylacznie syntetyczne (example.invalid / testuser / testpass).
from __future__ import annotations

import dataclasses
import json
import os
import stat
import sys
import time
import types

import pytest

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

compat = pytest.importorskip("PLMaker.compat")
model = pytest.importorskip("PLMaker.model")
log = pytest.importorskip("PLMaker.log")
settings = pytest.importorskip("PLMaker.settings")

POSIX = os.name == "posix"


# ---------------------------------------------------------------------------
# Lokalne fixture'y (niezalezne od conftest grupy A)
# ---------------------------------------------------------------------------
@pytest.fixture
def root(tmp_path):
    old = compat.get_root() if hasattr(compat, "get_root") else ""
    compat.set_root(str(tmp_path))
    (tmp_path / "etc" / "enigma2").mkdir(parents=True, exist_ok=True)
    try:
        yield tmp_path
    finally:
        compat.set_root(old)


def _make_fake_config_module():
    """Minimalna implementacja Components.config wystarczajaca dla settings.py."""
    mod = types.ModuleType("Components.config")

    class ConfigElement(object):
        def __init__(self, default):
            self.default = default
            self.value = default
            self.saved_value = None
            self.save_disabled = False

        def save(self):
            if not self.save_disabled:
                self.saved_value = self.value

        def cancel(self):
            self.value = self.saved_value if self.saved_value is not None else self.default

        def isChanged(self):
            ref = self.saved_value if self.saved_value is not None else self.default
            return self.value != ref

    class ConfigText(ConfigElement):
        def __init__(self, default="", fixed_size=True, visible_width=False):
            ConfigElement.__init__(self, default)

    class ConfigPassword(ConfigText):
        pass

    class ConfigYesNo(ConfigElement):
        def __init__(self, default=False):
            ConfigElement.__init__(self, bool(default))

    class ConfigInteger(ConfigElement):
        def __init__(self, default, limits=(0, 9999999999)):
            ConfigElement.__init__(self, int(default))
            self.limits = limits
            assert limits[0] <= default <= limits[1]

    class ConfigSelection(ConfigElement):
        def __init__(self, choices, default=None):
            keys = [c[0] if isinstance(c, tuple) else c for c in choices]
            assert keys, "puste wybory"
            if default is None or default not in keys:
                default = keys[0]
            self.choices = keys
            ConfigElement.__init__(self, default)

    class ConfigClock(ConfigElement):
        def __init__(self, default):
            t = time.localtime(default)
            ConfigElement.__init__(self, [t.tm_hour, t.tm_min])

    class ConfigSubsection(object):
        def __init__(self):
            object.__setattr__(self, "_items", {})

        def __setattr__(self, name, value):
            self._items[name] = value

        def __getattr__(self, name):
            items = object.__getattribute__(self, "_items")
            if name in items:
                return items[name]
            raise AttributeError(name)

    def NoSave(el):
        el.save_disabled = True
        return el

    class _ConfigFile(object):
        def __init__(self):
            self.saves = 0

        def save(self):
            self.saves += 1

    config = ConfigSubsection()
    config.plugins = ConfigSubsection()
    mod.config = config
    mod.configfile = _ConfigFile()
    for cls in (ConfigElement, ConfigText, ConfigPassword, ConfigYesNo, ConfigInteger, ConfigSelection,
                ConfigClock, ConfigSubsection):
        setattr(mod, cls.__name__, cls)
    mod.NoSave = NoSave
    mod.getConfigListEntry = lambda *a: a
    return mod


@pytest.fixture
def fake_config(monkeypatch):
    pkg = types.ModuleType("Components")
    pkg.__path__ = []
    mod = _make_fake_config_module()
    pkg.config = mod
    monkeypatch.setitem(sys.modules, "Components", pkg)
    monkeypatch.setitem(sys.modules, "Components.config", mod)
    return mod


@pytest.fixture
def no_enigma(monkeypatch):
    """Gwarantuje brak Components.config (PC bez Enigmy)."""
    monkeypatch.setitem(sys.modules, "Components", None)
    monkeypatch.setitem(sys.modules, "Components.config", None)


def _src():
    return model.SourceConfig(link="http://example.invalid:8080/get.php?username=testuser&password=testpass&type=m3u_plus",
                              username="testuser", password="testpass", name="Testowy")


# ---------------------------------------------------------------------------
# sources.json
# ---------------------------------------------------------------------------
def test_save_load_source_roundtrip(root):
    src = _src()
    settings.save_source(src)
    p = compat.path(settings.SOURCES_PATH)
    assert os.path.isfile(p)
    data = json.loads(open(p, encoding="utf-8").read())
    assert data["version"] == 1
    assert data["source"]["username"] == "testuser"
    back = settings.load_source()
    assert dataclasses.asdict(back) == dataclasses.asdict(src)


def test_save_source_idempotent_and_overwrite(root):
    settings.save_source(_src())
    p = compat.path(settings.SOURCES_PATH)
    before = open(p, "rb").read()
    settings.save_source(_src())
    assert open(p, "rb").read() == before
    other = model.SourceConfig(link="http://example.invalid:8080", username="testuser", password="testpass2")
    settings.save_source(other)
    assert settings.load_source().password == "testpass2"
    # brak plikow tymczasowych
    assert [n for n in os.listdir(os.path.dirname(p)) if ".tmp." in n] == []


@pytest.mark.skipif(not POSIX, reason="prawa plikow tylko na POSIX")
def test_source_permissions(root):
    settings.save_source(_src())
    p = compat.path(settings.SOURCES_PATH)
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(p)).st_mode) == 0o700


@pytest.mark.skipif(not POSIX, reason="prawa plikow tylko na POSIX")
def test_existing_dir_permissions_tightened(root):
    d = compat.path(compat.DATA_DIR)
    os.makedirs(d)
    os.chmod(d, 0o755)
    settings.save_source(_src())
    assert stat.S_IMODE(os.stat(d).st_mode) == 0o700


def test_missing_source_file_gives_empty(root):
    assert dataclasses.asdict(settings.load_source()) == dataclasses.asdict(model.SourceConfig())


@pytest.mark.parametrize("content", ["{to nie json", "", "[1, 2, 3]", '{"version": 1, "source": "x"}'])
def test_corrupted_source_not_deleted(root, content):
    p = compat.path(settings.SOURCES_PATH)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(content)
    src = settings.load_source()
    assert dataclasses.asdict(src) == dataclasses.asdict(model.SourceConfig())
    assert os.path.exists(p)
    assert open(p, encoding="utf-8").read() == content


def test_legacy_flat_source_accepted(root):
    p = compat.path(settings.SOURCES_PATH)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"link": "http://example.invalid", "username": "testuser", "password": "testpass"}, f)
    src = settings.load_source()
    assert src.link == "http://example.invalid"
    assert src.username == "testuser"
    assert src.name == "IPTV"


def test_load_source_registers_secrets(root):
    settings.save_source(_src())
    log.clear_secrets()
    settings.load_source()
    assert "testpass" not in log.mask("blad dla testpass i testuser")
    assert "testuser" not in log.mask("blad dla testpass i testuser")


# ---------------------------------------------------------------------------
# maskowanie
# ---------------------------------------------------------------------------
def test_mask_secret():
    assert settings.mask_secret("") == ""
    assert settings.mask_secret("a") == "***"
    assert settings.mask_secret("abc123") == "***"
    assert settings.mask_secret("testuser") == "***"


def test_mask_source():
    m = settings.mask_source(_src())
    assert set(m) == {"link", "username", "password"}
    assert m["username"] == "***"
    assert m["password"] == "***"
    assert "testpass" not in m["link"] and "testuser" not in m["link"]
    assert "example.invalid" in m["link"]
    empty = settings.mask_source(model.SourceConfig())
    assert empty == {"link": "", "username": "", "password": ""}


def test_save_source_log_has_no_secrets(root):
    settings.save_source(_src())
    text = "\n".join(log.tail(200) or [])
    assert "testpass" not in text


# ---------------------------------------------------------------------------
# state.json / overrides.json
# ---------------------------------------------------------------------------
def test_state_roundtrip(root):
    assert settings.load_state() == {}
    settings.save_state({"last_run": 123, "stats": {"live_kept": 5}})
    assert settings.load_state() == {"last_run": 123, "stats": {"live_kept": 5}}
    if POSIX:
        assert stat.S_IMODE(os.stat(compat.path(settings.STATE_PATH)).st_mode) == 0o600


def test_overrides(root):
    assert settings.load_overrides() == {}
    p = compat.path(settings.OVERRIDES_PATH)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"live:tvn24": {"name": "TVN 24", "hidden": False}}, f)
    assert settings.load_overrides()["live:tvn24"]["name"] == "TVN 24"
    with open(p, "w", encoding="utf-8") as f:
        f.write("{zepsute")
    assert settings.load_overrides() == {}


# ---------------------------------------------------------------------------
# config / Options
# ---------------------------------------------------------------------------
def test_get_options_without_enigma(no_enigma):
    assert settings.get_options() == model.Options.defaults()


def test_config_keys_match_options():
    names = [f.name for f in dataclasses.fields(model.Options)]
    assert sorted(names) == sorted(settings.CONFIG_KEYS)


def test_init_config_idempotent(fake_config):
    settings.init_config()
    sect = fake_config.config.plugins.plmaker
    el = sect.vod_limit
    el.value = 777
    settings.init_config()
    assert fake_config.config.plugins.plmaker is sect
    assert sect.vod_limit is el
    assert sect.vod_limit.value == 777
    for key in settings.CONFIG_KEYS:
        assert getattr(sect, key) is not None


def test_options_from_config_equal_defaults(fake_config):
    settings.init_config()
    assert settings.get_options() == model.Options.defaults()


def test_get_options_initializes_config(fake_config):
    # bez wczesniejszego init_config get_options sam definiuje sekcje
    opts = settings.get_options()
    assert opts == model.Options.defaults()
    assert settings.section() is not None


def test_options_reflect_changes_and_types(fake_config):
    settings.init_config()
    sect = settings.section()
    sect.auto_interval_h.value = "12"
    sect.service_type_vod.value = "4097"
    sect.vod_enabled.value = True
    sect.series_limit.value = 2000
    sect.auto_time.value = [5, 15]
    opts = settings.get_options()
    # 1.1: ulubione i kategorie VOD/seriali sa w selection.json, nie w Options (UX_SPEC 6.1)
    assert not hasattr(opts, "favourites") and not hasattr(opts, "vod_categories")
    assert opts.auto_interval_h == 12 and isinstance(opts.auto_interval_h, int)
    assert opts.service_type_vod == 4097 and isinstance(opts.service_type_vod, int)
    assert opts.vod_enabled is True
    assert opts.series_limit == 2000
    assert opts.auto_time == [5, 15]


def test_name_strip_options_from_config(fake_config):
    settings.init_config()
    sect = settings.section()
    assert sect.name_strip_start.value == "0" and sect.name_strip_end.value == "0"
    assert sect.name_strip_start.choices == [str(i) for i in range(11)]
    assert sect.name_strip_prefixes.value == ""
    sect.name_strip_start.value = "3"
    sect.name_strip_end.value = "2"
    sect.name_strip_prefixes.value = "PL ,PL|"
    opts = settings.get_options()
    assert opts.name_strip_start == 3 and isinstance(opts.name_strip_start, int)
    assert opts.name_strip_end == 2
    assert opts.name_strip_prefixes == "PL ,PL|"          # spacja w prefiksie zachowana


def test_name_strip_out_of_range_clamped(fake_config):
    settings.init_config()
    sect = settings.section()
    sect.name_strip_start.value = "99"
    sect.name_strip_end.value = "zle"
    opts = settings.get_options()
    assert opts.name_strip_start == 10 and opts.name_strip_end == 0


def test_config_defaults_match_spec(fake_config):
    settings.init_config()
    sect = settings.section()
    assert sect.auto_time.value == [4, 30]
    assert sect.service_type_live.value == "5002"
    assert sect.quality_pref.value == "order"                     # 1.2 (§14.6)
    assert sect.quality_order.value == "FHD,HD,UHD,SD,RAW"
    assert sect.regional_mode.value == "all" and sect.regional_list.value == ""
    assert sect.user_agent.value == "VLC/3.0.21 LibVLC/3.0.21"


def test_service_type_fallback_without_serviceapp(fake_config, monkeypatch):
    monkeypatch.setattr(compat, "available_service_types", lambda: [(4097, "4097 (gstreamer)")])
    settings.init_config()
    assert settings.section().service_type_live.value == "4097"
    assert settings.get_options().service_type_live == 4097


def test_save_config(fake_config, monkeypatch):
    settings.init_config()
    calls = []
    try:
        from PLMaker import scheduler
    except Exception:
        scheduler = None
    if scheduler is not None:
        class _S(object):
            def reschedule(self):
                calls.append(1)
        monkeypatch.setattr(scheduler, "get_scheduler", lambda: _S())
    sect = settings.section()
    sect.vod_limit.value = 900
    settings.save_config()
    assert sect.vod_limit.saved_value == 900
    assert fake_config.configfile.saves == 1
    if scheduler is not None:
        assert calls == [1]


def test_secrets_not_in_config(fake_config):
    settings.init_config()
    for key in settings.CONFIG_KEYS:
        assert key not in ("link", "username", "password")


def test_new_provider_host_clears_category_selection(root):
    """Zmiana serwera w linku, wybor bez odcisku serwera (sprzed 2.1.7): kategorie starego dostawcy nie
    zostaja jako "brak u dostawcy"."""
    from PLMaker import selection
    from PLMaker.model import SelItem, SourceConfig
    settings.save_source(SourceConfig(link="http://stary.example:8080/get.php?username=a&password=b"))
    sel = selection.load()
    sel.live.items = [SelItem(id="1", provider_name="PL| SPORT", on=True)]
    sel.live.known = ["1"]
    selection.save(sel)
    # ten sam serwer (np. nowe haslo) - wybor zostaje
    settings.save_source(SourceConfig(link="http://stary.example:8080/get.php?username=a&password=c"))
    assert [it.id for it in selection.load().live.items] == ["1"]
    # inny serwer - wybor kategorii od nowa (pierwsze pobranie zaznaczy polskie)
    settings.save_source(SourceConfig(link="http://nowy.example:80/get.php?username=x&password=y"))
    s2 = selection.load()
    assert s2.live.items == [] and s2.live.known == [] and selection.is_first_fetch(s2, "live")


def test_new_host_keeps_group_with_fingerprint_for_reconcile(root):
    """Grupa z odciskiem serwera (2.1.7) zostaje po zmianie linku - rozstrzyga ja reconcile: ta sama lista
    pod inna domena zachowuje wybor i nazwy, inny dostawca zaczyna od nowa."""
    from PLMaker import selection
    from PLMaker.model import Options, SelItem, SourceConfig
    link_a = "http://dns.example.com/get.php?username=a&password=b"
    settings.save_source(SourceConfig(link=link_a))
    sel = selection.load()
    sel.live.items = [SelItem(id="1", provider_name="PL| SPORT", on=True, name="Mój sport")]
    sel.live.known = ["1"]
    sel.live.provider = settings.provider_fingerprint(link_a)
    sel.vod.items = [SelItem(id="5", provider_name="PL| FILMY", on=True)]   # bez odcisku (sprzed 2.1.7)
    sel.vod.known = ["5"]
    selection.save(sel)
    link_b = "http://dns2.example.net/get.php?username=a&password=b"
    settings.save_source(SourceConfig(link=link_b))
    s2 = selection.load()
    assert [it.id for it in s2.live.items] == ["1"]
    assert s2.vod.items == [] and selection.is_first_fetch(s2, "vod")
    selection.reconcile(s2, "live", [("1", "PL| SPORT"), ("2", "PL| NEWS")], None, Options.defaults(), 1764477060,
                        provider=settings.provider_fingerprint(link_b))
    it = [x for x in s2.live.items if x.id == "1"][0]
    assert it.on and it.name == "Mój sport" and it.missing_since is None
    # inny dostawca (te same ID, inne nazwy) - lista od nowa
    s2.live.custom_order = True
    selection.reconcile(s2, "live", [("1", "UK| MOVIES"), ("2", "UK| MUSIC"), ("3", "UK| KIDS")], None,
                        Options.defaults(), 1764477060, provider=settings.provider_fingerprint("http://inny.example/"))
    assert not any(x.name == "Mój sport" for x in s2.live.items) and s2.live.custom_order is False
    assert [x.provider_name for x in s2.live.items] == ["UK| MOVIES", "UK| MUSIC", "UK| KIDS"]


def test_default_port_is_same_server():
    assert settings.host_from_link("http://h.example:80/x") == "h.example"
    assert settings.host_from_link("https://h.example:443/x") == "h.example"
    assert settings.host_from_link("https://h.example:80/x") == "h.example:80"
    assert settings.host_from_link("h.example:80/x") == "h.example"
    assert settings.provider_fingerprint("http://h/x") == settings.provider_fingerprint("http://h:80/x")


def test_provider_fingerprint_depends_only_on_host():
    fp = settings.provider_fingerprint("http://Serwer.Example:8080/get.php?username=a&password=b")
    assert len(fp) == 12 and "serwer" not in fp
    assert fp == settings.provider_fingerprint("http://serwer.example:8080/get.php?username=x&password=y")
    assert fp != settings.provider_fingerprint("http://inny.example:8080/get.php?username=a&password=b")
    assert settings.provider_fingerprint("") == ""
    assert settings.provider_fingerprint("/media/hdd/lista.m3u")       # plik bez hosta - skrot sciezki
