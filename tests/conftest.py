# -*- coding: utf-8 -*-
# PLMaker - wspolne fixture'y testow i atrapy modulow enigma2 (GPL-2.0-or-later)
from __future__ import annotations

import json
import os
import re
import sys
import time
import types

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.normpath(os.path.join(HERE, "..", "src"))
DATA_DIR = os.path.join(HERE, "data")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PLMaker import compat, log  # noqa: E402
from PLMaker.model import FetchError, Options  # noqa: E402

TEST_HOST = "example.invalid"
TEST_USER = "testuser"
TEST_PASS = "testpass"
TEST_BASE = "http://example.invalid:8080"


# Zrzuty od prawdziwego dostawcy - tylko lokalnie, nie ma ich w publicznym repo (testy je pomijaja).
PRIVATE_DATA = ("provider_names_2026-11-30.tsv", "live_channels_2026-11-30.tsv", "refs_1_0_tsv.json",
                "epg_coverage_names.tsv")


def data_path(name: str) -> str:
    path = os.path.join(DATA_DIR, name)
    if name in PRIVATE_DATA and not os.path.exists(path):
        pytest.skip("brak lokalnych danych dostawcy (%s)" % name)
    return path


# ---------------------------------------------------------------- root sesji

@pytest.fixture(scope="session", autouse=True)
def _session_root(tmp_path_factory):
    """Domyslny root dla calej sesji: zaden test nie pisze do prawdziwego /tmp, /etc itp."""
    root = str(tmp_path_factory.mktemp("e2session"))
    prev = compat.get_root()
    compat.set_root(root)
    yield root
    compat.set_root(prev)


@pytest.fixture
def e2root(tmp_path):
    """Swiezy katalog glowny Enigmy z cudzym bukietem i pustymi katalogami EPG/piconow."""
    prev = compat.get_root()
    root = str(tmp_path)
    compat.set_root(root)
    e2 = compat.path(compat.ETC_E2)
    os.makedirs(e2, exist_ok=True)
    with open(os.path.join(e2, "bouquets.tv"), "w", encoding="utf-8", newline="\n") as f:
        f.write('#NAME User - bouquets (TV)\n'
                '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.favourites.tv" ORDER BY bouquet\n')
    with open(os.path.join(e2, "userbouquet.favourites.tv"), "w", encoding="utf-8", newline="\n") as f:
        f.write("#NAME Favourites (TV)\n")
    os.makedirs(compat.path(compat.EPGIMPORT_DIR), exist_ok=True)
    os.makedirs(compat.path("/media/hdd/picon"), exist_ok=True)
    os.makedirs(compat.path("/tmp"), exist_ok=True)
    yield root
    compat.set_root(prev)


@pytest.fixture
def sync_threads():
    prev = compat.SYNC_THREADS
    compat.SYNC_THREADS = True
    yield True
    compat.SYNC_THREADS = prev


@pytest.fixture
def options():
    return Options.defaults()


@pytest.fixture
def secrets():
    log.register_secret(TEST_USER)
    log.register_secret(TEST_PASS)
    yield (TEST_USER, TEST_PASS)
    log.clear_secrets()


@pytest.fixture
def xtream_source():
    from PLMaker import provider
    return provider.detect_source(TEST_BASE, TEST_USER, TEST_PASS)


# ---------------------------------------------------------------- fake HTTP

def _filter_by_category(url, obj):
    m = re.search(r"[?&]category_id=([^&]+)", url)
    if not m or not isinstance(obj, list):
        return obj
    cid = m.group(1)
    out = []
    for item in obj:
        if not isinstance(item, dict):
            continue
        ids = [str(item.get("category_id"))]
        if isinstance(item.get("category_ids"), list):
            ids += [str(x) for x in item["category_ids"]]
        if cid in ids:
            out.append(item)
    return out


DEFAULT_ROUTES = [
    # (regex, odpowiedz) - pierwsze dopasowanie wygrywa
    (r"action=get_live_categories", "xtream_live_categories.json"),
    (r"action=get_live_streams", "xtream_live_streams.json"),
    (r"action=get_vod_categories", "xtream_vod_categories.json"),
    (r"action=get_vod_streams", "xtream_vod_streams.json"),
    (r"action=get_series_categories", "xtream_series_categories.json"),
    (r"action=get_series_info&series_id=1(?:&|$)", "xtream_series_info_1.json"),
    (r"action=get_series_info&series_id=2(?:&|$)", "xtream_series_info_2.json"),
    (r"action=get_series_info&series_id=3(?:&|$)", "xtream_series_info_bad.json"),
    (r"action=get_series_info&series_id=4(?:&|$)", "xtream_series_info_2.json"),
    (r"action=get_series(?:&|$)", "xtream_series.json"),
    (r"player_api\.php\?username=[^&]*&password=[^&]*$", "xtream_account_ok.json"),
    (r"/xmltv\.php", "xmltv_channels.xml"),
    (r"/get\.php", "m3u_plus_sample.m3u"),
]


class FakeHttp(object):
    """Atrapa HttpClient: odpowiedzi z tests/data wg mapy {regex_url: odpowiedz}, licznik zapytan.

    Odpowiedz: nazwa pliku z tests/data | bytes | str (tresc, gdy nie jest plikiem) | dict/list (JSON) |
    instancja wyjatku (rzucana) | callable(url) -> dowolne z powyzszych.
    """

    def __init__(self, routes=None, options=None, cancel=None):
        self.routes = list(routes if routes is not None else DEFAULT_ROUTES)
        self.calls = []
        self.options = options or Options.defaults()
        self.cancel = cancel
        self.filter_categories = True

    # konfiguracja
    def add(self, pattern, response, first=True):
        if first:
            self.routes.insert(0, (pattern, response))
        else:
            self.routes.append((pattern, response))

    def count(self, pattern=None):
        if pattern is None:
            return len(self.calls)
        rx = re.compile(pattern)
        return sum(1 for u in self.calls if rx.search(u))

    @property
    def request_count(self):
        return len(self.calls)

    def _resolve(self, url):
        self.calls.append(url)
        for pattern, resp in self.routes:
            if re.search(pattern, url):
                break
        else:
            raise FetchError("Serwer nie ma takiego zasobu (HTTP 404).", log.mask_url(url), 404)
        if callable(resp) and not isinstance(resp, (bytes, str)):
            resp = resp(url)
        if isinstance(resp, BaseException):
            raise resp
        if isinstance(resp, str):
            p = data_path(resp)
            if os.path.isfile(p):
                with open(p, "rb") as f:
                    raw = f.read()
                if p.endswith(".json") and self.filter_categories:
                    try:
                        obj = json.loads(raw.decode("utf-8"))
                    except ValueError:
                        return raw
                    return json.dumps(_filter_by_category(url, obj)).encode("utf-8")
                return raw
            return resp.encode("utf-8")
        if isinstance(resp, (dict, list)):
            return json.dumps(_filter_by_category(url, resp)).encode("utf-8")
        if isinstance(resp, bytes):
            return resp
        return str(resp).encode("utf-8")

    # interfejs HttpClient
    def get_bytes(self, url, max_bytes=64 * 1024 * 1024):
        data = self._resolve(url)
        if len(data) > max_bytes:
            raise FetchError("Odpowiedz serwera jest zbyt duza.", log.mask_url(url))
        return data

    def get_json(self, url, max_bytes=64 * 1024 * 1024):
        from PLMaker.provider import parse_json_bytes
        return parse_json_bytes(self.get_bytes(url, max_bytes))

    def iter_lines(self, url):
        data = self._resolve(url)
        if data[:2] == b"\x1f\x8b":
            import gzip
            data = gzip.decompress(data)
        text = data.decode("utf-8", errors="replace").lstrip("﻿")
        return iter(text.splitlines())

    def download_to_file(self, url, dest, max_bytes=200 * 1024 * 1024):
        data = self.get_bytes(url, max_bytes)
        d = os.path.dirname(dest)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(dest, "wb") as f:
            f.write(data)
        return dest


@pytest.fixture
def fake_http(options):
    return FakeHttp(options=options)


# ---------------------------------------------------------------- dane prawdziwe (TSV z 30.11.2026)
# provider_names_2026-11-30.tsv: <kategoria dostawcy>\t<surowa nazwa kanalu> - prawdziwe nazwy, bez sekretow.
# Dostawca nie podaje tu ID, wiec testy nadaja je deterministycznie: kategoria = numer kolejny (1..20),
# strumien = 10001 + numer wiersza. Host zawsze example.invalid.

TSV_PROVIDER = "provider_names_2026-11-30.tsv"
TSV_LIVE_10 = "live_channels_2026-11-30.tsv"        # bukiety 1.0.0 z dekodera (nazwa bukietu, nazwa, ref)
TSV_STREAM_BASE = 10001


def tsv_rows():
    """[(nazwa kategorii, surowa nazwa kanalu)] w kolejnosci pliku."""
    out = []
    with open(data_path(TSV_PROVIDER), encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if not line.strip():
                continue
            cat, _tab, name = line.partition("\t")
            out.append((cat, name))
    return out


def tsv_categories():
    """[(id, nazwa)] kategorii live w kolejnosci dostawcy; id = "1".."20"."""
    cats = []
    seen = {}
    for cat, _name in tsv_rows():
        if cat not in seen:
            seen[cat] = str(len(seen) + 1)
            cats.append((seen[cat], cat))
    return cats


def tsv_category_id(name):
    for cid, cname in tsv_categories():
        if cname == name:
            return cid
    raise KeyError(name)


def tsv_xtream_payload():
    """(get_live_categories, get_live_streams) jako obiekty JSON panelu Xtream."""
    ids = dict((n, i) for i, n in tsv_categories())
    cats = [{"category_id": i, "category_name": n, "parent_id": 0} for i, n in tsv_categories()]
    streams = []
    for num, (cat, name) in enumerate(tsv_rows()):
        streams.append({"num": num + 1, "name": name, "stream_type": "live",
                        "stream_id": TSV_STREAM_BASE + num, "stream_icon": "", "epg_channel_id": "",
                        "added": "1764460800", "category_id": ids[cat], "custom_sid": None,
                        "tv_archive": 0, "direct_source": "", "tv_archive_duration": 0})
    return cats, streams


def tsv_routes():
    """DEFAULT_ROUTES z kategoriami i strumieniami live z TSV (VOD/seriale/konto jak w DEFAULT_ROUTES)."""
    cats, streams = tsv_xtream_payload()
    routes = [(r"action=get_live_categories", cats), (r"action=get_live_streams", streams)]
    return routes + [r for r in DEFAULT_ROUTES if "get_live_" not in r[0]]


@pytest.fixture
def tsv_http(options):
    return FakeHttp(routes=tsv_routes(), options=options)


def tsv_live_channels(http=None):
    """Kanaly live z TSV sparsowane prawdziwym provider.XtreamClient (jak przy aktualizacji)."""
    from PLMaker import provider
    http = http or FakeHttp(routes=tsv_routes())
    src = provider.detect_source(TEST_BASE, TEST_USER, TEST_PASS)
    return provider.XtreamClient(src, http).live_streams()


# ---------------------------------------------------------------- fake enigma2

class _AutoModule(types.ModuleType):
    """Modul-atrapa: nieznane nazwy z wielkiej litery -> klasy-atrapy, inne -> funkcje no-op."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        if name[:1].isupper():
            obj = type(name, (_Dummy,), {})
        else:
            def obj(*a, **k):
                return None
            obj.__name__ = name
        setattr(self, name, obj)
        return obj


class _Dummy(object):
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: None


class FakeDB(object):
    def __init__(self):
        self.reload_bouquets_calls = 0
        self.reload_servicelist_calls = 0

    def reloadBouquets(self):
        self.reload_bouquets_calls += 1

    def reloadServicelist(self):
        self.reload_servicelist_calls += 1


def _build_enigma_module(db):
    m = _AutoModule("enigma")

    class eTimer(compat.FakeTimer):
        def __init__(self):
            compat.FakeTimer.__init__(self)

    class eDVBDB(object):
        instance = db

        @staticmethod
        def getInstance():
            return db

    class _Size(object):
        def __init__(self, w, h):
            self._w, self._h = w, h

        def width(self):
            return self._w

        def height(self):
            return self._h

    class _Desktop(object):
        def __init__(self, w=1920, h=1080):
            self._size = _Size(w, h)

        def size(self):
            return self._size

    desktop = _Desktop()

    def getDesktop(n=0):
        return desktop

    class eServiceReference(object):
        def __init__(self, ref=""):
            self.ref = ref

        def toString(self):
            return self.ref

    m.eTimer = eTimer
    m.eDVBDB = eDVBDB
    m.getDesktop = getDesktop
    m.desktop = desktop
    m.eServiceReference = eServiceReference
    m.RT_HALIGN_LEFT, m.RT_HALIGN_RIGHT, m.RT_HALIGN_CENTER = 0, 2, 4
    m.RT_VALIGN_CENTER, m.RT_VALIGN_TOP, m.RT_WRAP = 8, 0, 32
    m.gFont = lambda *a, **k: a
    m.eListboxPythonMultiContent = type("eListboxPythonMultiContent", (_Dummy,), {"TYPE_TEXT": 0})
    return m


def _build_config_module():
    m = types.ModuleType("Components.config")
    # zapisane wartosci jak w /etc/enigma2/settings: {"config.plugins.plmaker.klucz": "tekst"};
    # element przypisany do podsekcji dostaje je przy przypisaniu (jak ConfigSubsection w Enigmie)
    stored_values = {}

    class ConfigElement(object):
        def __init__(self, default=None):
            self.default = default
            self.value = default
            self.saved_value = None
            self.save_disabled = False
            self.notifiers = []
            self.enabled = True

        def addNotifier(self, fn, initial_call=True, immediate_feedback=True):
            self.notifiers.append(fn)
            if initial_call:
                fn(self)

        def removeNotifier(self, fn, *a, **k):
            if fn in self.notifiers:
                self.notifiers.remove(fn)

        def changed(self):
            for fn in list(self.notifiers):
                fn(self)

        def setValue(self, v):
            self.value = v
            self.changed()

        def getValue(self):
            return self.value

        def tostring(self, v):
            return str(v)

        def fromstring(self, text):
            return text

        def load_stored(self, text):
            self.saved_value = text
            try:
                self.value = self.fromstring(text)
            except (TypeError, ValueError):
                self.value = self.default

        def save(self):
            if self.save_disabled:
                return
            self.saved_value = None if self.value == self.default else self.tostring(self.value)

        def load(self):
            # jak ConfigElement.load() w Enigmie: wartosc z saved_value albo domyslna
            if self.saved_value is None:
                self.value = self.default
            else:
                self.load_stored(self.saved_value)

        def cancel(self):
            pass

        def getText(self):
            return str(self.value)

        def getMulti(self, selected):
            return ("text", self.getText())

        def handleKey(self, key, *a):
            pass

        def onSelect(self, session):
            pass

        def onDeselect(self, session):
            pass

        def isChanged(self):
            return self.value != self.default

    class ConfigText(ConfigElement):
        def __init__(self, default="", fixed_size=True, visible_width=False, censor=""):
            ConfigElement.__init__(self, default)
            self.fixed_size = fixed_size
            self.visible_width = visible_width
            self.censor = censor

    class ConfigPassword(ConfigText):
        def __init__(self, default="", fixed_size=False, visible_width=False, censor="*"):
            ConfigText.__init__(self, default, fixed_size, visible_width, censor)

    class ConfigSelection(ConfigElement):
        def __init__(self, choices=None, default=None):
            choices = choices or []
            if isinstance(choices, dict):
                items = list(choices.items())
            else:
                items = [c if isinstance(c, (tuple, list)) else (c, c) for c in choices]
            self.choices = [(k, d) for k, d in items]
            keys = [k for k, _d in self.choices]
            if default not in keys:
                default = keys[0] if keys else None
            ConfigElement.__init__(self, default)

        def fromstring(self, text):
            keys = [k for k, _d in self.choices]
            if text in keys:
                return text
            for k in keys:
                if str(k) == text:
                    return k
            return self.default

        def setChoices(self, choices, default=None):
            self.__init__(choices, default if default is not None else self.value)

        def getText(self):
            for k, d in self.choices:
                if k == self.value:
                    return str(d)
            return str(self.value)

    class ConfigYesNo(ConfigElement):
        def __init__(self, default=False):
            ConfigElement.__init__(self, bool(default))

        def tostring(self, v):
            return "true" if v else "false"

        def fromstring(self, text):
            return str(text).strip().lower() in ("true", "1", "yes", "on")

    class ConfigBoolean(ConfigYesNo):
        def __init__(self, default=False, descriptions=None):
            ConfigYesNo.__init__(self, default)

    class ConfigOnOff(ConfigYesNo):
        pass

    class ConfigEnableDisable(ConfigYesNo):
        pass

    class ConfigInteger(ConfigElement):
        def __init__(self, default=0, limits=(0, 9999999)):
            ConfigElement.__init__(self, int(default))
            self.limits = [tuple(limits)] if limits and not isinstance(limits[0], (tuple, list)) else limits

        def fromstring(self, text):
            return int(text)

    class ConfigNumber(ConfigInteger):
        def __init__(self, default=0):
            ConfigInteger.__init__(self, default)

    class ConfigSelectionNumber(ConfigSelection):
        def __init__(self, min=1, max=1, stepwidth=1, default=1, wraparound=False):
            ConfigSelection.__init__(self, [str(x) for x in range(min, max + 1, stepwidth)], str(default))

    class ConfigClock(ConfigElement):
        def __init__(self, default=0):
            t = time.localtime(default)
            ConfigElement.__init__(self, [t.tm_hour, t.tm_min])

        def tostring(self, v):
            return "%d:%d" % (int(v[0]), int(v[1]))

        def fromstring(self, text):
            hh, mm = str(text).split(":", 1)
            return [int(hh), int(mm)]

    class ConfigDirectory(ConfigText):
        def __init__(self, default="", visible_width=60):
            ConfigText.__init__(self, default)

    class ConfigNothing(ConfigSelection):
        def __init__(self):
            ConfigSelection.__init__(self, [("", "")])

    class ConfigSubsection(object):
        def __init__(self):
            object.__setattr__(self, "content", types.SimpleNamespace(items={}))
            object.__setattr__(self, "_path", "config")

        def __setattr__(self, name, value):
            full = "%s.%s" % (self._path, name)
            if isinstance(value, ConfigSubsection):
                object.__setattr__(value, "_path", full)
            elif isinstance(value, ConfigElement) and full in stored_values:
                value.load_stored(stored_values[full])
            self.content.items[name] = value
            object.__setattr__(self, name, value)

        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            raise AttributeError(name)

        def save(self):
            for v in self.content.items.values():
                if hasattr(v, "save"):
                    v.save()

        def load(self):
            pass

        def dict(self):
            return dict(self.content.items)

    class ConfigSubList(list):
        def save(self):
            for v in self:
                v.save()

    class ConfigSubDict(dict):
        def save(self):
            for v in self.values():
                v.save()

    def NoSave(element):
        element.save_disabled = True
        return element

    def getConfigListEntry(*args):
        return args

    class _ConfigFile(object):
        def __init__(self):
            self.saves = 0

        def save(self):
            self.saves += 1

        def load(self):
            pass

    config = ConfigSubsection()
    config.plugins = ConfigSubsection()
    config.misc = ConfigSubsection()
    config.usage = ConfigSubsection()
    config.epg = ConfigSubsection()

    for name, obj in list(locals().items()):
        if name in ("m", "name", "obj"):
            continue
        setattr(m, name, obj)
    m.configfile = _ConfigFile()
    m.config = config
    m.stored_values = stored_values
    m.ACTIONKEY_LEFT, m.ACTIONKEY_RIGHT, m.ACTIONKEY_HOME, m.ACTIONKEY_END = 0, 1, 2, 3
    m.KEY_LEFT, m.KEY_RIGHT, m.KEY_OK, m.KEY_0 = 0, 1, 4, 12
    return m


def _build_screen_classes():
    class Screen(dict):
        def __init__(self, session, parent=None, *args, **kwargs):
            dict.__init__(self)
            self.session = session
            self.parent = parent
            self.onClose = []
            self.onLayoutFinish = []
            self.onShown = []
            self.onShow = []
            self.onHide = []
            self.onExecBegin = []
            self.closed_with = None
            self.title = ""

        def close(self, *retval):
            self.closed_with = retval
            for fn in list(self.onClose):
                fn()

        def setTitle(self, title):
            self.title = title

        def show(self):
            pass

        def hide(self):
            pass

        def instantiate(self, *a, **k):
            pass

    class _Widget(object):
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs
            self.text = args[0] if args and isinstance(args[0], str) else ""
            self.list = args[0] if args and isinstance(args[0], list) else []
            self.visible = True
            self.value = 0
            self.onSelectionChanged = []
            self.l = self
            self.index = 0

        def setText(self, text):
            self.text = text

        def getText(self):
            return self.text

        def setList(self, lst):
            self.list = lst

        def getCurrent(self):
            return self.list[self.index] if self.list and 0 <= self.index < len(self.list) else None

        def getCurrentIndex(self):
            return self.index

        def getSelectionIndex(self):
            return self.index

        def moveToIndex(self, i):
            self.index = i

        def setValue(self, v):
            self.value = v

        def setRange(self, *a):
            pass

        def show(self):
            self.visible = True

        def hide(self):
            self.visible = False

        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            return lambda *a, **k: None

    class ActionMap(object):
        def __init__(self, contexts, actions, prio=0, *a, **k):
            self.contexts = contexts
            self.actions = actions
            self.prio = prio
            self.enabled = True

        def setEnabled(self, enabled):
            self.enabled = enabled

        def setPrio(self, prio):
            self.prio = prio

    class ConfigListScreen(object):
        def __init__(self, list, session=None, on_change=None, fullUI=False):
            self["config"] = _Widget(list)
            self.session = session or getattr(self, "session", None)
            self.on_change = on_change
            self.onChangedEntry = []

        def getCurrentEntry(self):
            cur = self["config"].getCurrent()
            return cur[0] if cur else ""

        def getCurrentValue(self):
            cur = self["config"].getCurrent()
            return str(cur[1].getText()) if cur and len(cur) > 1 else ""

        def changedEntry(self):
            for fn in self.onChangedEntry:
                fn()

        def keyLeft(self):
            pass

        def keyRight(self):
            pass

        def keySave(self):
            pass

        def keyCancel(self):
            pass

        def saveAll(self):
            for entry in self["config"].list:
                if len(entry) > 1 and hasattr(entry[1], "save"):
                    entry[1].save()

    class MessageBox(Screen):
        TYPE_YESNO, TYPE_INFO, TYPE_WARNING, TYPE_ERROR, TYPE_MESSAGE = 0, 1, 2, 3, 4

        def __init__(self, session, text="", type=1, timeout=-1, *a, **k):
            Screen.__init__(self, session)
            self.text = text
            self.type = type
            self.timeout = timeout

    class PluginDescriptor(object):
        WHERE_EXTENSIONSMENU = 1
        WHERE_MAINMENU = 2
        WHERE_PLUGINMENU = 3
        WHERE_MENU = 4
        WHERE_SESSIONSTART = 5
        WHERE_AUTOSTART = 6
        WHERE_WIZARD = 7
        WHERE_NETWORKCONFIG_READ = 8
        WHERE_EVENTINFO = 9

        def __init__(self, name="Plugin", where=None, description="", icon=None, fnc=None,
                     wakeupfnc=None, needsRestart=None, internal=False, weight=0):
            self.name = name
            self.where = where if isinstance(where, list) else ([] if where is None else [where])
            self.description = description
            self.icon = icon
            self.fnc = fnc
            self.__call__ = fnc
            self.weight = weight
            self.needsRestart = needsRestart

    return Screen, _Widget, ActionMap, ConfigListScreen, MessageBox, PluginDescriptor


@pytest.fixture
def fake_enigma(monkeypatch):
    """Wstrzykuje do sys.modules minimalne enigma, Components.*, Screens.*, Tools.*, Plugins.*.

    Zwraca SimpleNamespace: db (FakeDB: reload_bouquets_calls), enigma (modul), config (Components.config),
    configfile, popups (lista komunikatow z Tools.Notifications.AddPopup), refresh_calls (lista)."""
    db = FakeDB()
    popups = []
    refresh_calls = []
    mods = {}

    def mod(name, auto=True):
        m = _AutoModule(name) if auto else types.ModuleType(name)
        mods[name] = m
        return m

    enigma = _build_enigma_module(db)
    mods["enigma"] = enigma
    cfg = _build_config_module()
    mods["Components.config"] = cfg
    Screen, Widget, ActionMap, ConfigListScreen, MessageBox, PluginDescriptor = _build_screen_classes()

    for pkg in ("Components", "Components.Sources", "Components.Converter", "Components.Renderer",
                "Screens", "Tools", "Plugins", "Plugins.Extensions", "Plugins.SystemPlugins"):
        p = mod(pkg)
        p.__path__ = []

    mod("Screens.Screen").Screen = Screen
    mb = mod("Screens.MessageBox")
    mb.MessageBox = MessageBox
    mod("Screens.Setup").Setup = type("Setup", (Screen,), {})
    mod("Screens.ChoiceBox").ChoiceBox = type("ChoiceBox", (Screen,), {})
    mod("Screens.VirtualKeyBoard").VirtualKeyBoard = type("VirtualKeyBoard", (Screen,), {})
    mod("Screens.Console").Console = type("Console", (Screen,), {})
    mod("Screens.Standby").inStandby = None
    ib = mod("Screens.InfoBar")
    ib.InfoBar = type("InfoBar", (object,), {"instance": None})
    mod("Components.ActionMap").ActionMap = ActionMap
    mods["Components.ActionMap"].HelpableActionMap = ActionMap
    mods["Components.ActionMap"].NumberActionMap = ActionMap
    for modname, clsname in (("Components.Label", "Label"), ("Components.Sources.StaticText", "StaticText"),
                             ("Components.ScrollLabel", "ScrollLabel"), ("Components.MenuList", "MenuList"),
                             ("Components.ProgressBar", "ProgressBar"), ("Components.Pixmap", "Pixmap"),
                             ("Components.Sources.List", "List"), ("Components.Sources.Progress", "Progress"),
                             ("Components.SelectionList", "SelectionList"),
                             ("Components.MultiContent", "MultiContentEntryText"),
                             ("Components.Button", "Button")):
        setattr(mod(modname), clsname, type(clsname, (Widget,), {}))
    mods["Components.SelectionList"].SelectionEntryComponent = lambda *a: a
    mods["Components.Label"].MultiColorLabel = type("MultiColorLabel", (Widget,), {})
    mods["Components.Pixmap"].MultiPixmap = type("MultiPixmap", (Widget,), {})
    mod("Components.ConfigList").ConfigListScreen = ConfigListScreen
    mods["Components.ConfigList"].ConfigList = type("ConfigList", (Widget,), {})

    def refreshServiceList(configElement=None):
        refresh_calls.append(True)

    mod("Components.ServiceList").refreshServiceList = refreshServiceList
    mod("Components.PluginComponent").plugins = _Dummy()
    harddisk = mod("Components.Harddisk")
    harddisk.harddiskmanager = _Dummy()

    notif = mod("Tools.Notifications")

    def AddPopup(text, type=None, timeout=-1, id=None, *a, **k):
        popups.append({"text": text, "type": type, "timeout": timeout, "id": id})

    notif.AddPopup = AddPopup
    notif.AddNotification = lambda *a, **k: popups.append({"notification": a})
    directories = mod("Tools.Directories")
    directories.SCOPE_PLUGINS = "plugins"
    directories.SCOPE_CURRENT_SKIN = "skin"
    directories.SCOPE_CONFIG = "config"
    directories.resolveFilename = lambda scope, path="": os.path.join(compat.path("/usr/lib/enigma2/python/Plugins"), path)
    directories.fileExists = lambda p, mode="r": os.path.exists(p)
    mod("Tools.LoadPixmap").LoadPixmap = lambda *a, **k: None
    mod("Plugins.Plugin").PluginDescriptor = PluginDescriptor

    # pakiety-rodzice musza miec atrybuty podmodulow (dla "import Components.config")
    for name in sorted(mods):
        if "." in name:
            parent, child = name.rsplit(".", 1)
            if parent in mods:
                setattr(mods[parent], child, mods[name])

    for name, m in mods.items():
        monkeypatch.setitem(sys.modules, name, m)

    return types.SimpleNamespace(db=db, enigma=enigma, config=cfg.config, config_module=cfg,
                                 configfile=cfg.configfile, popups=popups, refresh_calls=refresh_calls,
                                 modules=mods)


# ---------------------------------------------------------------- symulator sesji GUI (ekrany 1.1)

DIALOG_CLASSES = ("MessageBox", "ChoiceBox", "VirtualKeyBoard", "LocationBox")
UI_MODULES = ("PLMaker.ui", "PLMaker.ui_lists", "PLMaker.ui_wizard", "PLMaker.skin_fhd", "PLMaker.plugin",
              "PLMaker.ui_experimental")


def widgets(screen):
    """Komponenty ekranu: Screen z atrapy conftest to dict, atrapa z ui.py ma _widgets."""
    if isinstance(screen, dict):
        return dict(screen)
    return dict(getattr(screen, "_widgets", {}) or {})


def screen_actions(screen, context="PLMakerActions"):
    """Polaczone akcje wszystkich ActionMap ekranu z danym kontekstem (keymap.xml, UX_SPEC 2.2)."""
    out = {}
    for w in widgets(screen).values():
        ctx = getattr(w, "contexts", None)
        acts = getattr(w, "actions", None)
        if isinstance(acts, dict) and ctx and context in ctx:
            out.update(acts)
    return out


def press(screen, key, context="PLMakerActions"):
    acts = screen_actions(screen, context)
    assert key in acts, "brak akcji %r w %s (sa: %s)" % (key, type(screen).__name__, sorted(acts))
    return acts[key]()


def screen_texts(screen):
    """Wszystkie teksty widoczne na ekranie (tytul + Label/StaticText/ScrollLabel)."""
    out = [getattr(screen, "title", "") or ""]
    for w in widgets(screen).values():
        t = getattr(w, "text", None)
        if isinstance(t, str) and t:
            out.append(t)
    return out


def dialog_kind(screen):
    name = type(screen).__name__.lstrip("_").replace("Fake", "")
    return name if name in DIALOG_CLASSES else ""


def dialog_text(screen):
    args, kwargs = getattr(screen, "fs_args", ((), {}))
    for k in ("text", "title", "windowTitle"):
        if isinstance(kwargs.get(k), str) and kwargs.get(k):
            return kwargs[k]
    if args and isinstance(args[0], str):
        return args[0]
    return getattr(screen, "text", "") or ""


def dialog_choices(screen):
    """Pozycje ChoiceBox: kwargs list/choiceList albo drugi argument pozycyjny (title, list)."""
    args, kwargs = getattr(screen, "fs_args", ((), {}))
    for k in ("list", "choiceList"):
        if kwargs.get(k) is not None:
            return list(kwargs[k])
    if len(args) > 1 and isinstance(args[1], list):
        return list(args[1])
    return []


def choice_label(entry):
    if isinstance(entry, (tuple, list)) and entry:
        return str(entry[0])
    return str(entry)


class FakeSession(object):
    """Atrapa session Enigmy: open/openWithCallback tworza ekran, wywoluja onLayoutFinish/onShow/onShown/
    onExecBegin, a po close(*ret) zdejmuja go ze stosu i wolaja callback(*ret) - jak w Enigmie.
    Dialogi (MessageBox, ChoiceBox, VirtualKeyBoard) tez sa tworzone; odpowiada sie przez answer()."""

    def __init__(self):
        self.stack = []            # [[ekran, callback]]
        self.history = []          # wszystkie otwarte ekrany po kolei
        self.timers = []
        self.nav = _Dummy()
        self.current_dialog = None

    # --- API Enigmy
    def open(self, cls, *args, **kwargs):
        return self._open(None, cls, args, kwargs)

    def openWithCallback(self, callback, cls, *args, **kwargs):
        return self._open(callback, cls, args, kwargs)

    def _open(self, callback, cls, args, kwargs):
        scr = cls(self, *args, **kwargs)
        try:
            scr.fs_args = (args, kwargs)
        except Exception:
            pass
        entry = [scr, callback]
        self.stack.append(entry)
        self.history.append(scr)
        self.current_dialog = scr

        def _closed():
            if entry in self.stack:
                self.stack.remove(entry)
            self.current_dialog = self.stack[-1][0] if self.stack else None
            retval = getattr(scr, "closed_with", None) or ()
            if callback is not None:
                callback(*retval)

        onclose = getattr(scr, "onClose", None)
        if isinstance(onclose, list):
            onclose.append(_closed)
        for name in ("onLayoutFinish", "onShow", "onShown", "onExecBegin"):
            for fn in list(getattr(scr, name, None) or []):
                if entry not in self.stack:
                    break
                fn()
        return scr

    # --- pomocnicze dla testow
    def top(self):
        return self.stack[-1][0] if self.stack else None

    def answer(self, *retval):
        """Zamyka dialog na wierzchu z podana wartoscia (MessageBox: True/False, ChoiceBox: pozycja,
        VirtualKeyBoard: tekst albo None)."""
        scr = self.top()
        assert scr is not None, "brak otwartego ekranu"
        scr.close(*retval)

    def choose(self, label_prefix):
        """ChoiceBox na wierzchu: wybierz pozycje, ktorej etykieta zaczyna sie od label_prefix."""
        scr = self.top()
        assert dialog_kind(scr) == "ChoiceBox", "na wierzchu nie ma ChoiceBox: %r" % (scr,)
        for e in dialog_choices(scr):
            if choice_label(e).startswith(label_prefix):
                scr.close(e)
                return e
        raise AssertionError("brak pozycji %r w ChoiceBox: %s" % (
            label_prefix, [choice_label(e) for e in dialog_choices(scr)]))

    def opened(self, kind):
        return [s for s in self.history if dialog_kind(s) == kind]

    def run_timers(self, rounds=20):
        """Odpala aktywne timery (eTimer/compat.new_timer) az do wyczerpania."""
        for _ in range(rounds):
            active = [t for t in list(self.timers) if t.isActive()]
            if not active:
                return
            for t in active:
                t.fire()


@pytest.fixture
def gui(fake_enigma, e2root, monkeypatch):
    """fake_enigma + swieze importy modulow UI + FakeSession sledzacy timery; watki synchroniczne."""
    session = FakeSession()

    class TrackedTimer(compat.FakeTimer):
        def __init__(self, callback=None):
            compat.FakeTimer.__init__(self, callback)
            session.timers.append(self)

    fake_enigma.enigma.eTimer = TrackedTimer
    monkeypatch.setattr(compat, "new_timer", lambda cb: TrackedTimer(cb))
    monkeypatch.setattr(compat, "SYNC_THREADS", True)
    monkeypatch.setattr(compat, "IS_ENIGMA", False)
    monkeypatch.setattr(compat, "get_session", lambda: session)
    for name in UI_MODULES:
        sys.modules.pop(name, None)
    yield types.SimpleNamespace(session=session, enigma=fake_enigma)
    for name in UI_MODULES:
        sys.modules.pop(name, None)


@pytest.fixture(autouse=True)
def _no_panel_throttle(monkeypatch):
    from PLMaker import provider as _p
    monkeypatch.setattr(_p, 'PANEL_MIN_INTERVAL_S', 0.0)
    monkeypatch.setattr(_p, 'PANEL_RETRY_DELAYS_S', ())



@pytest.fixture(autouse=True)
def _not_shutting_down():
    """Flaga zamykania Enigmy (compat.is_shutting_down) nie przecieka miedzy testami."""
    compat.mark_shutting_down(False)
    yield
    compat.mark_shutting_down(False)
    mod = sys.modules.get("PLMaker.plugin")
    if mod is not None and hasattr(mod, "_shutdown_done"):
        mod._shutdown_done = False
