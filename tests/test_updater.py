# -*- coding: utf-8 -*-
# PLMaker - testy samoaktualizacji (updater.py, ui_updater.py) na atrapach, bez sieci (GPL-2.0-or-later)
# Copyright (C) 2026 Grabowski98
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tarfile

import pytest

from PLMaker import __version__, compat, updater

ASSET = "enigma2-plugin-extensions-plmaker_9.1.0_all.ipk"


# ---------------------------------------------------------------- pomocnicze

def _targz(files):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as t:
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
    return raw.getvalue()


def _ar_member(name, data):
    hdr = ("%-16s%-12d%-6d%-6d%-8s%-10d`\n" % (name, 0, 0, 0, "100644", len(data))).encode("ascii")
    return hdr + data + (b"\n" if len(data) % 2 else b"")


def make_ipk(path, version="9.1.0", package=updater.PACKAGE):
    control = ("Package: %s\nVersion: %s\nArchitecture: all\n" % (package, version)).encode()
    blob = (b"!<arch>\n" + _ar_member("debian-binary", b"2.0\n")
            + _ar_member("control.tar.gz", _targz({"./control": control}))
            + _ar_member("data.tar.gz", _targz({"./x": b"x"})))
    with open(path, "wb") as f:
        f.write(blob)
    return path


def release(tag="v9.1.0", prerelease=False, body="", sums=True, asset=ASSET):
    assets = [{"name": "plik.zip", "browser_download_url": "https://x/plik.zip", "size": 5},
              {"name": asset, "browser_download_url": "https://x/" + asset, "size": 1234}]
    if sums:
        assets.append({"name": "SHA256SUMS", "browser_download_url": "https://x/SHA256SUMS", "size": 100})
    return {"tag_name": tag, "prerelease": prerelease, "draft": False, "body": body, "assets": assets}


class FakeGet(object):
    """Atrapa http_get: {fragment_url: bytes | dict/list | wyjatek | callable(dest)}."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, max_bytes=None, timeout=None, dest=None, accept=None):
        self.calls.append(url)
        for frag, resp in self.routes.items():
            if frag in url:
                break
        else:
            raise updater.HttpError(404)
        if isinstance(resp, BaseException):
            raise resp
        if isinstance(resp, (dict, list)):
            resp = json.dumps(resp).encode()
        if dest:
            with open(dest, "wb") as f:
                f.write(resp)
            return len(resp)
        return resp


@pytest.fixture
def root(e2root, sync_threads, monkeypatch):
    monkeypatch.setattr(updater, "_opt", lambda name, default: default)
    return e2root


# ---------------------------------------------------------------- wersje

@pytest.mark.parametrize("a,b,expected", [
    ("2.0.0", "2.0.0", 0), ("2.0", "2.0.0", 0), ("v2.0.1", "2.0.0", 1), ("2.0.0", "2.0.10", -1),
    ("2.10.0", "2.9.9", 1), ("2.1.0-beta.1", "2.1.0", -1), ("2.1.0-beta.2", "2.1.0-beta.10", -1),
    ("2.1.0-rc.1", "2.1.0-beta.5", 1), ("2.1.0-beta", "2.1.0-beta.1", -1), ("3.0.0-alpha", "2.9.9", 1),
    # wersje opkg z tylda (kompilacja eksperymentalna): przed wydaniem, ale nowsza niz poprzednie stabilne
    ("2.1.0~exp1", "2.0.1", 1), ("2.1.0~exp1", "2.1.0", -1), ("2.1.0~exp1", "2.1.0~exp2", -1),
])
def test_compare_versions(a, b, expected):
    assert updater.compare_versions(a, b) == expected
    assert updater.compare_versions(b, a) == -expected


def test_prerelease_detection():
    assert updater.is_prerelease_version("2.1.0-beta.1")
    assert not updater.is_prerelease_version("v2.1.0")


# ---------------------------------------------------------------- wybor zasobu i SHA

def test_pick_asset_matches_only_plmaker_ipk():
    rel = release()
    rel["assets"].insert(0, {"name": "enigma2-plugin-extensions-poliptv_1.0.1_all.ipk",
                             "browser_download_url": "https://x/old.ipk", "size": 1})
    a = updater.pick_asset(rel)
    assert a["name"] == ASSET and a["version"] == "9.1.0" and a["url"].endswith(ASSET)
    assert updater.pick_asset({"assets": [{"name": "plmaker.zip", "browser_download_url": "u"}]}) is None


def test_sha_from_sums_and_body():
    h1, h2 = "a" * 64, "b" * 64
    sums = "%s  other.ipk\n%s  %s\n" % (h1, h2, ASSET)
    assert updater.sha_from_text(sums, ASSET) == h2
    assert updater.sha_from_text("Zmiany...\nSHA-256: %s" % h1.upper(), ASSET) == h1
    assert updater.sha_from_text("%s\n%s" % (h1, h2), ASSET) == ""     # dwuznaczne


# ---------------------------------------------------------------- sprawdzanie

def test_404_means_no_info(root):
    get = FakeGet({})
    res = updater.check(force=True, get=get)
    assert res["status"] == "none" and res["message"] == updater.NO_INFO
    assert updater.API_LATEST in get.calls


def test_network_error_not_cached(root):
    res = updater.check(force=True, get=FakeGet({"releases": updater.UpdateError("timeout")}))
    assert res["status"] == "error"
    assert updater._load_cache() == {}


def test_check_finds_update_with_sha_and_caches_24h(root):
    h = "c" * 64
    get = FakeGet({"releases/latest": release(body="Nowości"), "SHA256SUMS": ("%s  %s\n" % (h, ASSET)).encode()})
    res = updater.check(force=True, get=get, now=1000)
    assert res["status"] == "update" and res["version"] == "9.1.0"
    assert res["sha256"] == h and res["sha_expected"] and res["body"] == "Nowości"
    n = len(get.calls)
    again = updater.check(get=get, now=1000 + 3600)
    assert again["version"] == "9.1.0" and len(get.calls) == n            # z cache
    updater.check(get=get, now=1000 + updater.CACHE_S + 1)
    assert len(get.calls) > n                                             # po 24 h znowu siec


def test_prerelease_ignored_without_beta(root):
    get = FakeGet({"releases/latest": release(tag="v9.1.0-beta.1", prerelease=True)})
    assert updater.check(force=True, beta=False, get=get)["status"] == "none"


def test_beta_picks_newest_prerelease(root):
    rels = [release(tag="v9.0.0"), release(tag="v9.1.0-beta.1", prerelease=True,
                                          asset="enigma2-plugin-extensions-plmaker_9.1.0-beta.1_all.ipk")]
    res = updater.check(force=True, beta=True, get=FakeGet({"releases?per_page": rels, "SHA256SUMS": b""}))
    assert res["status"] == "update" and res["version"] == "9.1.0-beta.1" and res["prerelease"]


def test_current_version_is_up_to_date(root):
    rel = release(tag="v" + __version__, asset="enigma2-plugin-extensions-plmaker_%s_all.ipk" % __version__)
    beta = updater.is_prerelease_version(__version__)        # kompilacja eksperymentalna (2.1.0~exp1)
    if beta:
        rel["prerelease"] = True
    got = FakeGet({"releases/latest": rel, "releases?per_page": [rel]})
    assert updater.check(force=True, beta=beta, get=got)["status"] == "current"


def test_auto_check_notifies_once_and_respects_setting(root, monkeypatch):
    monkeypatch.setattr(updater, "AUTO_ENABLED", True)
    get = FakeGet({"releases/latest": release(sums=False)})
    monkeypatch.setattr(updater, "http_get", get)
    seen = []
    assert updater.auto_check(seen.append)
    assert updater.auto_check(seen.append)
    assert [r["version"] for r in seen] == ["9.1.0"]
    monkeypatch.setattr(updater, "_opt", lambda name, default: False if name == "update_check" else default)
    assert not updater.auto_check(seen.append)


# ---------------------------------------------------------------- pobranie i SHA

def _info(sha="", expected=True, size=1234):
    return {"status": "update", "version": "9.1.0", "sha256": sha, "sha_expected": expected,
            "asset": {"name": ASSET, "url": "https://x/" + ASSET, "size": size}}


def _ipk_bytes(tmp_path, version="9.1.0"):
    p = make_ipk(str(tmp_path / "src.ipk"), version)
    with open(p, "rb") as f:
        return f.read()


def test_sha_mismatch_refused_and_file_removed(root, tmp_path):
    data = _ipk_bytes(tmp_path)
    with pytest.raises(updater.UpdateError, match="SHA-256"):
        updater.prepare_release(_info(sha="0" * 64), get=FakeGet({ASSET: data}))
    assert not os.path.exists(os.path.join(compat.path("/tmp"), ASSET))


def test_sha_expected_but_missing_refused(root, tmp_path):
    data = _ipk_bytes(tmp_path)
    with pytest.raises(updater.UpdateError, match="Brak sumy"):
        updater.prepare_release(_info(sha="", expected=True), get=FakeGet({ASSET: data}))


def test_sha_ok_downloads_and_backs_up(root, tmp_path):
    data = _ipk_bytes(tmp_path)
    os.makedirs(compat.path("/etc/enigma2/plmaker/cache"), exist_ok=True)
    with open(compat.path("/etc/enigma2/plmaker/cache/big.json"), "w") as f:
        f.write("{}")
    os.makedirs(compat.path("/media/hdd"), exist_ok=True)
    ipk, backup = updater.prepare_release(_info(sha=hashlib.sha256(data).hexdigest()), get=FakeGet({ASSET: data}))
    assert os.path.isfile(ipk) and ipk.endswith(ASSET)
    assert os.path.basename(backup).startswith("przed-plmaker-9.1.0-") and backup.endswith(".tar.gz")
    assert os.path.dirname(backup) == compat.path("/media/hdd/backup")
    with tarfile.open(backup) as t:
        names = t.getnames()
    assert "etc/enigma2/bouquets.tv" in names
    assert not any("plmaker/cache" in n for n in names)


def test_version_mismatch_in_package_refused(root, tmp_path):
    data = _ipk_bytes(tmp_path, version="1.0.0")
    with pytest.raises(updater.UpdateError, match="różni się"):
        updater.prepare_release(_info(sha=hashlib.sha256(data).hexdigest()), get=FakeGet({ASSET: data}))


def test_size_limit(root):
    with pytest.raises(updater.UpdateError, match="za duży"):
        updater.download(_info(size=updater.MAX_IPK_BYTES + 1), get=FakeGet({}))


# ---------------------------------------------------------------- pliki lokalne

def test_find_local_ipks_and_control(root):
    os.makedirs(compat.path("/media/usb"), exist_ok=True)
    make_ipk(compat.path("/tmp/enigma2-plugin-extensions-plmaker_2.5.0_all.ipk"), "2.5.0")
    make_ipk(compat.path("/media/usb/plmaker-test.ipk"), "2.6.0")
    make_ipk(compat.path("/tmp/inny-plmaker.ipk"), "1.0", package="enigma2-plugin-extensions-inny")
    with open(compat.path("/tmp/zepsuty-plmaker.ipk"), "wb") as f:
        f.write(b"nie ipk")
    found = updater.find_local_ipks()
    assert [v for _p, v in found] == ["2.6.0", "2.5.0"]


def test_prepare_file_sha_optional(root):
    p = make_ipk(compat.path("/tmp/plmaker-x.ipk"), "2.5.0")
    ver, backup = updater.prepare_file(p)
    assert ver == "2.5.0" and os.path.isfile(backup)
    with pytest.raises(updater.UpdateError):
        updater.prepare_file(p, expected_sha="1" * 64)


# ---------------------------------------------------------------- instalacja, pyc, restart

def test_install_command_cleans_all_pyc():
    cmd = updater.install_command("/tmp/a b.ipk", "/usr/lib/enigma2/python/Plugins/Extensions/PLMaker")
    assert cmd.startswith("opkg install --force-reinstall --force-downgrade --no-install-recommends '/tmp/a b.ipk'")
    assert "-name '*.pyc'" in cmd and "-delete" in cmd and "__pycache__" in cmd and "rm -rf" in cmd
    assert cmd.index("opkg") < cmd.index("*.pyc")
    assert "exit $rc" in cmd


def test_clean_pyc_removes_legacy_and_pycache(tmp_path):
    d = tmp_path / "PLMaker"
    (d / "__pycache__").mkdir(parents=True)
    (d / "sub" / "__pycache__").mkdir(parents=True)
    for p in ("ui.py", "ui.pyc", "sub/x.pyc", "__pycache__/ui.cpython-312.pyc", "sub/__pycache__/x.pyc"):
        (d / p).write_bytes(b"x")
    updater.clean_pyc(str(d))
    left = sorted(os.path.relpath(os.path.join(r, f), str(d)).replace("\\", "/")
                  for r, ds, fs in os.walk(str(d)) for f in fs + ds)
    assert left == ["sub", "ui.py"]


def test_install_ipk_runs_console_then_cleans(monkeypatch, tmp_path):
    cmds, results = [], []
    monkeypatch.setattr(updater, "run_console", lambda cmd, cb: (cmds.append(cmd), cb(0, "ok")))
    cleaned = []
    monkeypatch.setattr(updater, "clean_pyc", lambda pdir=None: cleaned.append(1) or 0)
    monkeypatch.setattr(updater, "_save_cache", lambda d: None)
    updater.install_ipk("/tmp/p.ipk", lambda ok, msg: results.append(ok))
    assert results == [True] and cleaned and "--force-reinstall" in cmds[0]
    monkeypatch.setattr(updater, "run_console", lambda cmd, cb: cb(255, "error"))
    updater.install_ipk("/tmp/p.ipk", lambda ok, msg: results.append((ok, msg)))
    assert results[-1][0] is False and "opkg" in results[-1][1]


def test_reboot_is_mode_2_never_3(fake_enigma):
    opened = []

    class S(object):
        def open(self, cls, *args):
            opened.append((cls.__name__, args))
    updater.reboot(S())
    assert opened == [("TryQuitMainloop", (2,))]
    assert updater.REBOOT_MODE == 2


def test_no_gui_restart_anywhere():
    src = os.path.dirname(updater.__file__)
    for name in ("updater.py", "ui_updater.py"):
        with open(os.path.join(src, name), encoding="utf-8") as f:
            text = f.read()
        assert "TryQuitMainloop, 3" not in text and "TryQuitMainloop(session, 3)" not in text


# ---------------------------------------------------------------- ekran

@pytest.fixture
def ui_upd(gui, monkeypatch):
    sys.modules.pop("PLMaker.ui_updater", None)
    from PLMaker import ui_updater
    monkeypatch.setattr(updater, "_opt", lambda name, default: default)
    yield ui_updater
    sys.modules.pop("PLMaker.ui_updater", None)


def test_screen_install_flow_asks_full_reboot(gui, ui_upd, monkeypatch):
    info = _info(sha="x")
    info["body"] = "Lista zmian 9.1.0"
    monkeypatch.setattr(updater, "prepare_release", lambda i: ("/tmp/p.ipk", "/tmp/kopia.tar.gz"))
    monkeypatch.setattr(updater, "install_ipk", lambda ipk, cb: cb(True, "Zainstalowano."))

    class TryQuitMainloop(object):
        def __init__(self, session, *args):
            self.args = args
    monkeypatch.setattr(sys.modules["Screens.Standby"], "TryQuitMainloop", TryQuitMainloop, raising=False)
    s = gui.session
    scr = s.open(ui_upd.PLMakerUpdate, info)
    assert scr["key_green"].text == "Zainstaluj" and scr["key_yellow"].text == "Lista zmian"
    assert scr["key_red"].text == "Wstecz" and scr["key_blue"].text == "Z pliku…"
    scr.keyChanges()
    assert "Lista zmian 9.1.0" in s.top()["text"].text
    s.top().close()
    scr.keyGreen()
    s.answer(True)                                   # zainstalowac?
    assert ui_upd.REBOOT_QUESTION in s.top().text
    assert "Zgemma H11S" in s.top().text and "ponad 2 minuty, odłącz zasilanie na 10 s" in s.top().text
    s.answer(True)                                   # restart dekodera
    top = s.top()
    assert type(top).__name__ == "TryQuitMainloop" and top.args == (2,)


def test_screen_404_shows_no_info(gui, ui_upd, monkeypatch):
    monkeypatch.setattr(updater, "http_get", FakeGet({}))
    scr = gui.session.open(ui_upd.PLMakerUpdate)
    assert updater.NO_INFO in scr["text"].text
    assert scr["key_green"].text == "Sprawdź ponownie"


def test_from_file_searches_in_thread_and_back_closes(gui, ui_upd, monkeypatch):
    """Audyt ui-2: listdir /media/hdd i odczyt .ipk poza watkiem GUI; Wstecz zamyka okno w trakcie szukania."""
    pending = []
    monkeypatch.setattr(compat, "run_in_thread", lambda fn, *a, **k: pending.append((fn, k)))
    monkeypatch.setattr(updater, "find_local_ipks",
                        lambda: (_ for _ in ()).throw(AssertionError("find_local_ipks w watku GUI")))
    s = gui.session
    scr = s.open(ui_upd.PLMakerUpdate, _info(sha="x"))
    scr.keyFromFile()
    assert [fn for fn, _k in pending] == [updater.find_local_ipks]
    assert "Szukam plików" in scr["text"].text
    scr.keyFromFile()                                    # drugi niebieski w trakcie - bez drugiego watku
    assert len(pending) == 1
    scr.keyBack()                                        # nie "Trwa instalacja" - okno sie zamyka
    assert s.top() is None
    pending[0][1]["on_done"]([("/tmp/a_plmaker.ipk", "9.1.0")])
    assert s.top() is None and not s.opened("ChoiceBox")


def test_from_file_found_opens_choice(gui, ui_upd, monkeypatch):
    monkeypatch.setattr(updater, "find_local_ipks", lambda: [("/tmp/enigma2-plugin-extensions-plmaker_9.1.0_all.ipk",
                                                             "9.1.0")])
    s = gui.session
    scr = s.open(ui_upd.PLMakerUpdate, _info(sha="x"))
    scr.keyFromFile()
    assert s.opened("ChoiceBox") and "wersja 9.1.0" in str(s.top().fs_args)
    s.answer()
    assert "Szukam plików" not in scr["text"].text and not scr._searching


def test_notify_choices(gui, ui_upd):
    assert [lbl for lbl, _v in ui_upd.NOTIFY_CHOICES] == ["Tak", "Później", "Pokaż zmiany"]
    assert ui_upd.NOTIFY_TEXT % "2.1.0" == "Jest nowa wersja PLMaker 2.1.0 – zainstalować?"


def test_install_ipk_rc_error_but_plmaker_installed_is_success(monkeypatch):
    """2.1.7: opkg 255 przez cudzy pakiet (epgimport-rytec ze starego feedu), a PLMaker zainstalowany."""
    results = _install_rc255(monkeypatch, "2.1.6", "2.1.7", "2.1.7", "Downloading ...epgimport-rytec... failed")
    assert results[-1][0] is True and "2.1.7" in results[-1][1]
    results = _install_rc255(monkeypatch, "2.1.6", "2.1.6", "2.1.6", "Downloading ...epgimport-rytec... failed")
    assert results[-1][0] is False


def _install_rc255(monkeypatch, before, after, files, output):
    """install_ipk z opkg kod 255: wersja w bazie opkg przed/po, wersja z plikow wtyczki, wyjscie opkg."""
    results = []
    vers = iter([before, after])
    monkeypatch.setattr(updater, "check_package", lambda p: "2.1.7")
    monkeypatch.setattr(updater, "run_console", lambda cmd, cb: cb(255, output))
    monkeypatch.setattr(updater, "clean_pyc", lambda pdir=None: 0)
    monkeypatch.setattr(updater, "_save_cache", lambda d: None)
    monkeypatch.setattr(updater, "installed_version", lambda pkg=updater.PACKAGE: next(vers))
    monkeypatch.setattr(updater, "files_version", lambda pdir=None: files)
    updater.install_ipk("/tmp/p.ipk", lambda ok, msg: results.append((ok, msg)))
    return results


def test_install_ipk_rc_error_same_version_before_is_failure(monkeypatch):
    """Reinstalacja tej samej wersji, opkg bez blokady (kod != 0) - .control mial ja juz wczesniej."""
    results = _install_rc255(monkeypatch, "2.1.7", "2.1.7", "2.1.7", "Could not lock /run/opkg.lock")
    assert results[-1][0] is False


def test_install_ipk_rc_error_half_installed_is_failure(monkeypatch):
    """Pelny flash: .control nowej wersji zapisany przed rozpakowaniem plikow."""
    out = "Failed to extract data files for enigma2-plugin-extensions-plmaker. Package debris may remain!"
    assert _install_rc255(monkeypatch, "2.1.6", "2.1.7", "2.1.7", out)[-1][0] is False
    assert _install_rc255(monkeypatch, "2.1.6", "2.1.7", "2.1.6", "Collected errors")[-1][0] is False


def test_files_version_reads_plugin_init(tmp_path):
    (tmp_path / "__init__.py").write_text('# x\n__version__ = "2.1.7"\n', encoding="utf-8")
    assert updater.files_version(str(tmp_path)) == "2.1.7"
    assert updater.files_version(str(tmp_path / "brak")) == ""


def test_installed_version_reads_opkg_info(monkeypatch, tmp_path):
    d = tmp_path / "var" / "lib" / "opkg" / "info"
    d.mkdir(parents=True)
    (d / (updater.PACKAGE + ".control")).write_text("Package: x\nVersion: 2.1.6\n", encoding="utf-8")
    monkeypatch.setattr(updater.compat, "path", lambda p: str(tmp_path) + p)
    assert updater.installed_version() == "2.1.6"


# ---------------------------------------------------------------- run_console bez Components.Console

class _FakeContainer(object):
    instances = []

    def __init__(self):
        self.dataAvail = []
        self.appClosed = []
        self.rc = 0
        _FakeContainer.instances.append(__import__("weakref").ref(self))

    def execute(self, cmd):
        self.cmd = cmd
        return self.rc


def _no_console(monkeypatch, rc=0):
    import types
    fake = types.ModuleType("enigma")

    class C(_FakeContainer):
        def __init__(self):
            _FakeContainer.__init__(self)
            self.rc = rc
    fake.eConsoleAppContainer = C
    monkeypatch.setitem(sys.modules, "Components.Console", None)      # import -> ImportError
    monkeypatch.setitem(sys.modules, "enigma", fake)
    monkeypatch.setattr(compat, "is_shutting_down", lambda: False)
    _FakeContainer.instances[:] = []


def test_run_console_keeps_container_until_closed(monkeypatch):
    # ~eConsoleAppContainer w Enigmie zabija proces - wynik run_console jest odrzucany przez wolajacego
    import gc
    _no_console(monkeypatch)
    out = []
    updater.run_console("opkg install x", lambda rc, txt: out.append((rc, txt)))
    gc.collect()
    cont = _FakeContainer.instances[0]()
    assert cont is not None and cont in updater._consoles
    for cb in list(cont.dataAvail):
        cb(b"ok")
    for cb in list(cont.appClosed):
        cb(0)
    assert out == [(0, "ok")]
    assert cont not in updater._consoles


def test_run_console_execute_failure_reports_done(monkeypatch):
    _no_console(monkeypatch, rc=-1)
    out = []
    updater.run_console("opkg install x", lambda rc, txt: out.append(rc))
    assert out == [1]
    assert updater._consoles == []


# ---------------------------------------------------------------- 2.1.9: okno aktualizacji nie moze zawisnac

def _gc_console(monkeypatch):
    """Components.Console jak w openATV: obiekt trzyma sam siebie (cykl), z zewnatrz nikt."""
    import sys
    import types
    import weakref
    made = []

    class Console(object):
        def ePopen(self, cmd, callback):
            self.callback = callback
            self.cycle = self
            made.append(weakref.ref(self))

    mod = types.ModuleType("Components.Console")
    mod.Console = Console
    monkeypatch.setitem(sys.modules, "Components", types.ModuleType("Components"))
    monkeypatch.setitem(sys.modules, "Components.Console", mod)
    monkeypatch.setattr(updater.compat, "is_shutting_down", lambda: False)
    monkeypatch.setattr(updater, "_consoles", [])
    return made


def test_run_console_components_console_survives_gc(monkeypatch):
    import gc
    made = _gc_console(monkeypatch)
    out = []
    updater.run_console("opkg install x", lambda rc, txt: out.append((rc, txt)))
    gc.collect()
    console = made[0]()
    assert console is not None, "GC zebral Console - appClosed nigdy by nie przyszedl"
    console.callback(b"ok", 0, None)
    assert out == [(0, "ok")] and updater._consoles == []


def _silent_install(monkeypatch, after, files):
    ver = {"v": "2.1.8"}
    results, callbacks = [], []
    monkeypatch.setattr(updater, "check_package", lambda ipk: "2.1.9")
    monkeypatch.setattr(updater, "installed_version", lambda: ver["v"])
    monkeypatch.setattr(updater, "files_version", lambda: files)
    monkeypatch.setattr(updater, "clean_pyc", lambda: 0)
    monkeypatch.setattr(updater, "_save_cache", lambda d: None)
    monkeypatch.setattr(updater, "_watchdogs", [])

    def run(cmd, cb):
        ver["v"] = after
        callbacks.append(cb)          # wynik "nie przychodzi"
    monkeypatch.setattr(updater, "run_console", run)
    updater.install_ipk("/tmp/x.ipk", lambda ok, msg: results.append(ok))
    return results, callbacks[0], updater._watchdogs[0]


def test_install_without_callback_is_confirmed_from_opkg_db(monkeypatch):
    results, callback, timer = _silent_install(monkeypatch, "2.1.9", "2.1.9")
    assert results == [] and timer.isActive()
    timer.fire()
    assert results == [True] and updater._watchdogs == [] and not timer.isActive()
    callback(0, "spozniony")                       # drugi raz nie otwiera nic
    assert results == [True]


def test_install_without_callback_and_no_new_version_gives_up(monkeypatch):
    results, _callback, timer = _silent_install(monkeypatch, "2.1.8", "2.1.8")
    for _ in range(updater.INSTALL_CHECK_MAX - 1):
        timer.fire()
    assert results == []
    timer.fire()
    assert results == [False]
