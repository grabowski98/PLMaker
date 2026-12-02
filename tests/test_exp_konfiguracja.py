# -*- coding: utf-8 -*-
# PLMaker - link w instalatorze, polecenie plmaker (cli.py), plik zlecenia (remote.py), panel w OpenWebif.
from __future__ import annotations

import gzip
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import types

import pytest

from PLMaker import __version__, cli, compat, experimental, notify_ext, remote, settings, webui
from PLMaker.model import SourceConfig

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
INSTALL = os.path.join(ROOT, "install.sh")
LINK = "http://prov.example.invalid:8080/get.php?username=sekretnyuser&password=sekretnehaslo&type=m3u_plus"
PANEL_LINK = "http://panel.example.invalid:8080"
SECRETS = ("sekretnyuser", "sekretnehaslo", "prov.example.invalid", "panel.example.invalid", "tajnehaslo")
LAN = "192.168.1.20"
PIN = "482913"


def _no_secrets(text):
    for s in SECRETS:
        assert s not in text, s


# ====================================================================== install.sh

def _install_text():
    with open(INSTALL, "rb") as f:
        return f.read().decode("utf-8")


def _sh():
    for name in ("sh", "dash", "bash"):
        exe = shutil.which(name)
        if exe:
            return exe
    pytest.skip("brak powloki sh")


def _link_functions() -> str:
    """Funkcje link_problem i needs_login wyciete z install.sh (bez uruchamiania main)."""
    text = _install_text()
    start = text.index("# link_problem LINK")
    end = text.index("# save_link LINK")
    return text[start:end]


def test_install_prompt_text_and_hidden_input():
    text = _install_text()
    assert "Wklej link od dostawcy (M3U, get.php albo http://host:port) – Enter = pomiń" in text
    assert "stty -echo </dev/tty" in text and "stty echo </dev/tty" in text
    assert "IFS= read -r SECRET </dev/tty" in text
    # echo wraca w pulapce EXIT (cleanup) - takze po Ctrl+C (pulapka INT konczy przez exit)
    cleanup = text[text.index("cleanup() {"):text.index("}", text.index("cleanup() {"))]
    assert "tty_echo_on" in cleanup
    assert "trap cleanup EXIT" in text
    # pytanie o link przed pytaniem o restart
    fin = text[text.index("finish() {"):]
    assert fin.index("link_step") < fin.index("reboot_prompt")
    # -y i PLMAKER_LINK
    step = text[text.index("link_step() {"):text.index("finish() {")]
    assert "PLMAKER_LINK" in step and '"$ASSUME_YES" = 1' in step


def test_install_never_echoes_or_logs_link():
    text = _install_text()
    section = text[text.index("# ------------------------------------------------------------------ link od dostawcy"):
                   text.index("finish() {")]
    code = "\n".join(ln for ln in section.splitlines() if not ln.lstrip().startswith("#"))
    for var in ("link", "pass", "SECRET", "PLMAKER_LINK", "PLMAKER_PASS", "1"):
        # say/info/ok/warn/run z linkiem albo haslem w tresci = wyciek na ekran i do logu
        assert not re.search(r'\b(say|info|ok|warn|bad|die|run)\b[^\n]*\$\{?%s\b' % var, code), var
    assert "set -x" not in text
    # dane tylko na stdin pythona, nigdy w argumentach
    save = text[text.index("save_link() {"):text.index("link_step() {")]
    assert re.search(r"printf '%s\\n%s\\n%s\\n' \"\$1\" \"\$2\" \"\$3\" \| python3 -c \"\$PY_CLI\" link --stdin "
                     r"--first-run", save)
    assert "--first-run" in save


@pytest.mark.parametrize("link,problem", [
    ("http://host.example:8080/get.php?username=a&password=b", False),
    ("https://host.example/list.m3u", False),
    ("http://host.example:8080", False),
    ("ftp://host.example/x", True),
    ("host.example:8080", True),
    ("http://", True),
    ("http://host.example/a b", True),
    ("http://h.example/" + "x" * 2100, True),
])
def test_install_link_problem(link, problem):
    script = _link_functions() + '\nmsg=$(link_problem "$1"); [ -n "$msg" ] && echo PROBLEM || echo OK\n'
    res = subprocess.run([_sh(), "-c", script, "sh", link], capture_output=True, timeout=30)
    out = res.stdout.decode("utf-8", "replace").strip()
    assert out == ("PROBLEM" if problem else "OK"), (link[:60], out, res.stderr)


@pytest.mark.parametrize("link,needs", [
    ("http://host.example:8080", True),
    ("http://host.example:8080/", True),
    ("http://host.example:8080/player_api.php", True),
    ("https://host.example/c/", True),
    ("http://host.example:8080/get.php?username=a&password=b", False),
    ("http://u:p@host.example:8080", False),
    ("http://host.example/list.m3u", False),
])
def test_install_needs_login_matches_python(link, needs):
    script = _link_functions() + '\nif needs_login "$1"; then echo YES; else echo NO; fi\n'
    res = subprocess.run([_sh(), "-c", script, "sh", link], capture_output=True, timeout=30)
    assert res.stdout.decode().strip() == ("YES" if needs else "NO"), res.stderr
    assert cli.link_needs_login(link) is needs


def test_install_direct_fallback_writes_same_format(e2root, tmp_path):
    """Zapas PY_DIRECT z install.sh: ten sam schemat co settings.save_source, flaga w state.json."""
    text = _install_text()
    m = re.search(r"^PY_DIRECT='(.*?)^'$", text, re.M | re.S)
    assert m
    data_dir = compat.path("/etc/enigma2/plmaker")
    code = m.group(1).replace('"/etc/enigma2/plmaker"', repr(data_dir))
    os.makedirs(data_dir, exist_ok=True)
    with open(os.path.join(data_dir, "state.json"), "w") as f:
        json.dump({"last_run": 5}, f)
    res = subprocess.run([sys.executable, "-c", code], input=("%s\n\n\n" % LINK).encode(), capture_output=True,
                         timeout=30)
    assert res.returncode == 0, res.stderr
    src = settings.load_source()
    assert src.link == LINK and src.name == "prov.example.invalid:8080" and not src.username
    with open(os.path.join(data_dir, "sources.json")) as f:
        raw = json.load(f)
    assert raw["version"] == 1 and set(raw["source"]) == {"link", "name", "password", "username"}
    state = settings.load_state()
    assert state["first_run_autoupdate"] is True and state["last_run"] == 5
    if os.name == "posix":
        assert os.stat(os.path.join(data_dir, "sources.json")).st_mode & 0o777 == 0o600


# ====================================================================== cli

class FakeIO(cli.IO):
    def __init__(self, secrets=(), answers=(), stdin_text=""):
        self.buf = io.StringIO()
        cli.IO.__init__(self, out=self.buf, err=self.buf, stdin=io.StringIO(stdin_text))
        self._secrets = list(secrets)
        self._answers = list(answers)
        self.asked = []

    def secret(self, prompt):
        self.asked.append(prompt)
        return self._secrets.pop(0) if self._secrets else ""

    def ask(self, prompt):
        self.asked.append(prompt)
        self.buf.write(prompt)
        return self._answers.pop(0) if self._answers else ""

    @property
    def text(self):
        return self.buf.getvalue()


def _clear_trigger():
    for p in (remote.trigger_path(), remote.trigger_path() + ".work"):
        if os.path.exists(p):
            os.remove(p)


def test_cli_link_saves_like_settings_and_asks_update(e2root):
    fio = FakeIO(secrets=[LINK], answers=["n"])
    assert cli.main(["link"], fio) == 0
    src = settings.load_source()
    assert src.link == LINK and src.name == "prov.example.invalid:8080"
    with open(compat.path(settings.SOURCES_PATH), encoding="utf-8") as f:
        raw = json.load(f)
    assert raw == {"version": 1, "source": {"link": LINK, "name": "prov.example.invalid:8080",
                                            "password": "", "username": ""}}
    assert any("Zaktualizować kanały teraz? [T/n]" in a for a in fio.asked)
    assert any("Wklej link od dostawcy" in a for a in fio.asked)
    _no_secrets(fio.text)
    assert not os.path.exists(remote.trigger_path())       # odpowiedz "n"
    if os.name == "posix":
        assert os.stat(compat.path(settings.SOURCES_PATH)).st_mode & 0o777 == 0o600


def test_cli_link_yes_writes_trigger(e2root):
    _clear_trigger()
    fio = FakeIO(secrets=[LINK], answers=[""])
    orig = cli.cmd_update
    try:
        cli.cmd_update = lambda io_, args: orig(io_, args, wait_s=0)
        assert cli.main(["link"], fio) == 0
    finally:
        cli.cmd_update = orig
    with open(remote.trigger_path()) as f:
        assert f.read() == "channels\n"
    _clear_trigger()


def test_cli_link_panel_asks_login_password(e2root):
    fio = FakeIO(secrets=[PANEL_LINK, "tajnehaslo"], answers=["login1", "n"])
    assert cli.main(["link"], fio) == 0
    src = settings.load_source()
    assert (src.link, src.username, src.password) == (PANEL_LINK, "login1", "tajnehaslo")
    _no_secrets(fio.text)


def test_cli_link_invalid_not_saved(e2root):
    settings.save_source(SourceConfig(link=LINK))
    fio = FakeIO(secrets=["ftp://zly.example.invalid/x"])
    assert cli.main(["link"], fio) == 2
    assert settings.load_source().link == LINK
    assert "zly.example.invalid" not in fio.text
    fio = FakeIO(secrets=[""])
    assert cli.main(["link"], fio) == 1                    # Enter = anuluj
    assert settings.load_source().link == LINK


def test_cli_link_stdin_first_run(e2root):
    settings.save_state({"last_run": 7})
    fio = FakeIO(stdin_text="%s\n\n\n" % LINK)
    assert cli.main(["link", "--stdin", "--first-run"], fio) == 0
    assert settings.load_source().link == LINK
    st = settings.load_state()
    assert st["first_run_autoupdate"] is True and st["last_run"] == 7
    assert not fio.asked                                   # bez pytan (instalator)
    _no_secrets(fio.text)
    # panel bez loginu z stdin -> blad, nic nie zapisane
    fio = FakeIO(stdin_text="%s\n\n\n" % PANEL_LINK)
    assert cli.main(["link", "--stdin"], fio) == 2
    assert settings.load_source().link == LINK


def test_cli_save_link_direct_fallback(e2root, monkeypatch):
    import PLMaker
    monkeypatch.setitem(sys.modules, "PLMaker.settings", None)     # import settings -> ImportError
    monkeypatch.delattr(PLMaker, "settings")
    assert cli.save_link(LINK) == "direct"
    monkeypatch.undo()
    assert settings.load_source().link == LINK


def test_cli_update_writes_trigger(e2root):
    _clear_trigger()
    fio = FakeIO()
    assert cli.cmd_update(fio, ["media"], wait_s=0) == 0
    with open(remote.trigger_path()) as f:
        assert f.read() == "media\n"
    assert remote.parse_trigger(open(remote.trigger_path(), "rb").read()) == "media"
    assert "nie odebrała" in fio.text
    _clear_trigger()
    assert cli.cmd_update(fio, ["cokolwiek"], wait_s=0) == 2
    assert not os.path.exists(remote.trigger_path())


def test_cli_update_reports_pickup(e2root):
    _clear_trigger()
    fio = FakeIO()

    def sleep(_s):          # "Enigma" przejmuje plik
        remote.take_trigger()

    assert cli.cmd_update(fio, [], wait_s=2, sleep=sleep) == 0
    assert "przyjął zlecenie" in fio.text


def test_cli_status_without_secrets(e2root):
    settings.save_source(SourceConfig(link=LINK, username="sekretnyuser", password="sekretnehaslo"))
    now = 1_800_000_000
    settings.save_state({"last_run": now - 3600, "last_ok": True, "stats": {"live_kept": 321},
                         "account": {"exp_date": str(now + 10 * 86400), "username": "sekretnyuser",
                                     "status": "Active"},
                         "host": "prov.example.invalid", "last_error": "http://prov.example.invalid/x"})
    lines = cli.status_lines(now=now)
    text = "\n".join(lines)
    assert lines[0] == "PLMaker %s" % __version__
    assert "Kanały: 321" in text and "(OK)" in text and "zostało 10 dni" in text
    assert "Link od dostawcy: zapisany" in text
    _no_secrets(text)
    fio = FakeIO()
    assert cli.main(["status"], fio) == 0
    _no_secrets(fio.text)


def test_cli_help_and_unknown(e2root):
    fio = FakeIO()
    assert cli.main(["help"], fio) == 0
    assert "plmaker link" in fio.text and "plmaker update media" in fio.text
    assert cli.main(["xyz"], FakeIO()) == 2


def test_bin_plmaker_shim():
    with open(os.path.join(ROOT, "packaging", "bin", "plmaker"), "rb") as f:
        raw = f.read()
    assert raw.startswith(b"#!/usr/bin/env python3\n") and b"\r\n" not in raw
    assert b"sys.path.append" in raw and b"from Plugins.Extensions.PLMaker import cli" in raw


def test_build_ipk_ships_plmaker_command():
    spec = importlib.util.spec_from_file_location("build_ipk_konf", os.path.join(ROOT, "packaging", "build_ipk.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert {"cli.py", "remote.py", "owif.py"} <= set(mod.REQUIRED_FILES)
    data = mod.build_data_tar(mod.DEFAULT_SRC, 0)
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(data))) as tar:
        names = tar.getnames()
        ti = tar.getmember("./usr/bin/plmaker")
        assert ti.mode == 0o755 and ti.uid == 0
        assert b"\r\n" not in tar.extractfile(ti).read()
        assert "./usr/bin" in names
        assert "./usr/lib/enigma2/python/Plugins/Extensions/PLMaker/cli.py" in names


# ====================================================================== plik zlecenia i obserwator

@pytest.mark.parametrize("data,scope", [
    (b"channels\n", "channels"), (b"media", "media"), (b"  MEDIA \n\n", "media"), (b"kanaly\n", "channels"),
    (b"", None), (b"rm -rf /\n", None), (b"channels\nmedia\n", None), (b"x" * 100, None), (b"\xff\xfe", None),
])
def test_parse_trigger(data, scope):
    assert remote.parse_trigger(data) == scope


@pytest.fixture
def watcher(e2root, monkeypatch):
    os.makedirs(compat.path("/tmp"), exist_ok=True)
    _clear_trigger()
    calls = []
    monkeypatch.setattr(remote, "start_update", lambda scope, on_done=None: (calls.append(scope) or True, "ok"))
    popups = []
    monkeypatch.setattr(compat, "add_popup", lambda text, t="info", timeout=10: popups.append(text))
    w = remote.TriggerWatcher()
    w.start()
    w.calls, w.popups = calls, popups
    yield w
    w.stop()
    _clear_trigger()


def test_watcher_valid_starts_once_and_deletes(watcher):
    assert watcher.timer.interval == remote.WATCH_MS
    assert watcher.tick() is None and watcher.calls == []          # brak pliku: nic
    remote.write_trigger("channels")
    assert watcher.tick() == "channels"
    assert watcher.calls == ["channels"]
    assert not os.path.exists(remote.trigger_path()) and not os.path.exists(remote.trigger_path() + ".work")
    assert watcher.tick() is None and watcher.calls == ["channels"]  # raz
    assert watcher.timer.isActive()                                  # tyka dalej
    assert watcher.popups and "plmaker" in watcher.popups[0]


def test_watcher_invalid_content_deleted_no_update(watcher):
    with open(remote.trigger_path(), "wb") as f:
        f.write(b"update; reboot\n")
    assert watcher.tick() is None
    assert watcher.calls == []
    assert not os.path.exists(remote.trigger_path())
    with open(remote.trigger_path(), "wb") as f:
        f.write(b"channels\n" * 20)                                  # za duzy
    assert watcher.tick() is None and watcher.calls == []
    assert not os.path.exists(remote.trigger_path())


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name != "posix", reason="dowiazania tylko na POSIX")
def test_watcher_rejects_symlink(watcher, tmp_path):
    target = tmp_path / "t"
    target.write_text("channels\n")
    os.symlink(str(target), remote.trigger_path())
    assert watcher.tick() is None and watcher.calls == []
    assert target.exists()


def test_watcher_stopped_and_shutdown(watcher):
    remote.write_trigger("media")
    compat.mark_shutting_down(True)
    try:
        assert watcher.tick() is None and watcher.calls == []
    finally:
        compat.mark_shutting_down(False)
    watcher.stop()
    assert watcher.tick() is None and watcher.calls == []


def test_start_update_real_worker_paths(e2root, monkeypatch):
    from PLMaker import worker
    started = []

    class W(object):
        def is_running(self):
            return False

        def start(self, req, prog, done):
            started.append(("channels", req.mode, req.scope))

        def start_media(self, req, prog, done):
            started.append(("media", req.mode, req.scope))

    monkeypatch.setattr(worker, "get_worker", lambda: W())
    assert remote.start_update("channels")[0] is False                 # brak linku
    settings.save_source(SourceConfig(link=LINK))
    assert remote.start_update("channels")[0] is True
    assert remote.start_update("media")[0] is True
    assert started == [("channels", "auto", worker.SCOPE_CHANNELS), ("media", "auto", worker.SCOPE_MEDIA)]
    assert remote.start_update("bogus")[0] is False


# ====================================================================== pierwsza aktualizacja po instalacji

@pytest.fixture
def first_run(e2root, monkeypatch):
    from PLMaker import worker
    calls = []
    monkeypatch.setattr(remote, "start_update", lambda scope, on_done=None: (calls.append(scope) or True, "ok"))
    popups = []
    monkeypatch.setattr(compat, "add_popup", lambda text, t="info", timeout=10: popups.append(text))
    busy = {"v": False}

    class W(object):
        def is_running(self):
            return busy["v"]

    monkeypatch.setattr(worker, "get_worker", lambda: W())
    fr = remote.FirstRun()
    fr.calls, fr.popups, fr.busy = calls, popups, busy
    yield fr
    fr.stop()


def test_first_run_autoupdate(first_run):
    settings.save_source(SourceConfig(link=LINK))
    settings.save_state({"first_run_autoupdate": True})
    assert first_run.start() is True
    assert first_run.timer.interval == remote.FIRST_RUN_DELAY_S * 1000
    assert first_run.tick() is True
    assert first_run.calls == ["channels"]
    st = settings.load_state()
    assert "first_run_autoupdate" not in st
    assert st["first_run_bouquets_asked"] is True                    # "Nie, dodaj poniżej"
    from PLMaker import ui
    assert remote.FIRST_RUN_ASKED_KEY == ui.FIRST_RUN_KEY
    assert first_run.popups == [remote.FIRST_RUN_NOTICE]
    assert first_run.tick() is False and first_run.calls == ["channels"]   # tylko raz


def test_first_run_busy_retries_and_no_link(first_run):
    settings.save_source(SourceConfig(link=LINK))
    settings.save_state({"first_run_autoupdate": True})
    first_run.start()
    first_run.busy["v"] = True
    assert first_run.tick() is False and first_run.calls == []
    assert settings.load_state().get("first_run_autoupdate") is True
    assert first_run.timer.interval == remote.FIRST_RUN_RETRY_S * 1000
    first_run.busy["v"] = False
    assert first_run.tick() is True
    settings.save_source(SourceConfig())
    settings.save_state({"first_run_autoupdate": True})
    fr2 = remote.FirstRun()
    fr2.start()
    assert fr2.tick() is False
    assert "first_run_autoupdate" not in settings.load_state()
    assert not settings.load_state().get("first_run_bouquets_asked")


def test_first_run_not_pending(first_run):
    settings.save_state({})
    assert first_run.start() is False and first_run.timer is None


def test_plugin_sessionstart_starts_watcher(e2root, monkeypatch):
    from PLMaker import plugin
    started = []
    monkeypatch.setattr(remote, "start", lambda session=None: started.append(session))
    monkeypatch.setattr(remote, "stop", lambda: started.append("stop"))
    monkeypatch.setattr(plugin._background, "start", lambda: None)
    plugin.sessionstart(0, None)
    assert started == [None]
    plugin._shutdown_done = False
    plugin._on_shutdown()
    assert "stop" in started
    compat.mark_shutting_down(False)


# ====================================================================== OpenWebif

@pytest.fixture
def owif_env(e2root, monkeypatch):
    added = []
    names = ["Plugins", "Plugins.Extensions", "Plugins.Extensions.WebInterface",
             "Plugins.Extensions.WebInterface.WebChilds", "Plugins.Extensions.WebInterface.WebChilds.Toplevel"]
    for n in names:
        monkeypatch.setitem(sys.modules, n, sys.modules.get(n) or types.ModuleType(n))
    top = types.ModuleType(names[-1])
    top.addExternalChild = lambda args: added.append(args) or True
    monkeypatch.setitem(sys.modules, names[-1], top)
    monkeypatch.delitem(sys.modules, "PLMaker.owif", raising=False)
    webui._owif.update(panel=None, registered=False)
    yield added
    webui._owif.update(panel=None, registered=False)
    sys.modules.pop("PLMaker.owif", None)


def test_owif_registration_args(owif_env):
    extras = dict(notify_ext.EXTRA_DEFAULTS, webui_enabled=True)
    assert extras["webui_openwebif"] is True and extras["webui_port_enabled"] is True   # domyslnie wlaczone
    assert experimental.register_openwebif(extras) is True
    assert len(owif_env) == 1
    child = owif_env[0]
    assert child[0] == "plmaker" and child[2] == "PLMaker" and child[3] == __version__ and child[4] is True
    assert len(child) == 5                                  # bez WebTarget "_self": nowa karta (nw=1)
    assert getattr(child[1], "isLeaf", False) is True
    assert experimental.register_openwebif(extras) is True and len(owif_env) == 1   # raz


def test_owif_not_registered_when_disabled(owif_env):
    assert experimental.register_openwebif(dict(notify_ext.EXTRA_DEFAULTS)) is False
    assert "PLMaker.owif" not in sys.modules                 # wylaczone = bez importu
    extras = dict(notify_ext.EXTRA_DEFAULTS, webui_enabled=True, webui_openwebif=False)
    assert experimental.register_openwebif(extras) is False
    assert owif_env == []


def test_owif_missing_is_silent(e2root, monkeypatch):
    monkeypatch.setitem(sys.modules, "Plugins.Extensions.WebInterface.WebChilds.Toplevel", None)
    monkeypatch.delitem(sys.modules, "PLMaker.owif", raising=False)
    extras = dict(notify_ext.EXTRA_DEFAULTS, webui_enabled=True)
    assert experimental.register_openwebif(extras) is False
    sys.modules.pop("PLMaker.owif", None)


def test_plugins_registers_openwebif(owif_env, monkeypatch):
    from PLMaker import plugin
    notify_ext.save_extras({"webui_enabled": True})
    try:
        plugin.Plugins()
        assert [c[0] for c in owif_env] == ["plmaker"]
    finally:
        notify_ext.save_extras({"webui_enabled": False})


class FakeHeaders(object):
    def __init__(self, h):
        self.h = h

    def getAllRawHeaders(self):
        return [(k.encode(), [v.encode()]) for k, v in self.h.items()]


class FakeTwistedRequest(object):
    def __init__(self, method, uri, headers=None, body=b"", ip=LAN, secure=False):
        self.method = method.encode()
        self.uri = uri.encode()
        self.requestHeaders = FakeHeaders(headers or {})
        self.content = io.BytesIO(body)
        self.ip = ip
        self.secure = secure
        self.code = None
        self.out_headers = []

    def getClientAddress(self):
        return types.SimpleNamespace(host=self.ip)

    def isSecure(self):
        return self.secure

    def setResponseCode(self, code):
        self.code = code

    def setHeader(self, k, v):
        self.out_headers.append((k.decode(), v.decode()))

    def header(self, name):
        for k, v in self.out_headers:
            if k.lower() == name.lower():
                return v
        return ""


def test_owif_resource_serves_panel_under_plmaker(owif_env):
    notify_ext.save_extras({"webui_enabled": True, "webui_pin": PIN})
    try:
        assert experimental.register_openwebif() is True
        res = owif_env[0][1]
        r = FakeTwistedRequest("GET", "/plmaker")
        body = res.render(r).decode("utf-8")
        assert r.code == 200 and 'action="/plmaker/login"' in body
        r = FakeTwistedRequest("POST", "/plmaker/login", {"Content-Type": "application/x-www-form-urlencoded",
                                                          "X-Forwarded-Proto": "https"}, b"pin=" + PIN.encode())
        res.render(r)
        assert r.code == 303 and r.header("Location") == "/plmaker/"
        cookie = r.header("Set-Cookie")
        assert "Path=/plmaker;" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie
        assert "Secure" in cookie
        sid = cookie.split(";", 1)[0].split("=", 1)[1]
        r = FakeTwistedRequest("GET", "/plmaker/", {"Cookie": "%s=%s" % (webui.COOKIE, sid)})
        body = res.render(r).decode("utf-8")
        assert r.code == 200 and 'action="/plmaker/update/channels"' in body and 'action="/plmaker/source"' in body
        assert 'action="/plmaker/logout"' in body
        r = FakeTwistedRequest("GET", "/plmaker", ip="8.8.8.8")
        res.render(r)
        assert r.code == 403                                  # tylko LAN
        # PIN wspolny z TV
        assert webui.current_pin() == PIN
        # wylaczenie opcji w trakcie pracy -> 404
        notify_ext.save_extras({"webui_openwebif": False})
        r = FakeTwistedRequest("GET", "/plmaker")
        res.render(r)
        assert r.code == 404
    finally:
        notify_ext.save_extras({"webui_enabled": False, "webui_openwebif": True, "webui_pin": ""})


# ====================================================================== Panel z base=/plmaker

def _req(method, path, body=None, cookie="", headers=None, ip=LAN):
    h = dict(headers or {})
    if cookie:
        h["Cookie"] = "%s=%s" % (webui.COOKIE, cookie)
    data = b""
    if body is not None:
        from urllib.parse import urlencode
        data = urlencode(body).encode()
    return webui.Request(method, path, "", h, data, ip)


@pytest.fixture
def bpanel(e2root, sync_threads):
    settings.save_source(SourceConfig(link=LINK))
    webui._jobs.update(test=None, update=None)
    return webui.Panel(PIN, base="/plmaker")


def _login(p, headers=None):
    r = p.handle(_req("POST", "/plmaker/login", {"pin": PIN}, headers=headers))
    assert r.status == 303
    sid = r.header("Set-Cookie").split(";", 1)[0].split("=", 1)[1]
    return sid, p.sessions[sid]["csrf"], r


def test_base_paths_and_cookie(bpanel):
    sid, csrf, r = _login(bpanel)
    assert r.header("Location") == "/plmaker/"
    assert "Path=/plmaker;" in r.header("Set-Cookie") and "Secure" not in r.header("Set-Cookie")
    assert bpanel.handle(_req("GET", "/")).status == 404
    assert bpanel.handle(_req("GET", "/plmakerx")).status == 404
    assert bpanel.handle(_req("GET", "/login")).status == 404
    page = bpanel.handle(_req("GET", "/plmaker/", cookie=sid))
    body = page.body.decode()
    assert page.status == 200 and "/plmaker/api/status" in body
    assert all(a.startswith("/plmaker/") for a in re.findall(r'action="([^"]+)"', body))
    assert "sekretnyuser" not in body and "sekretnehaslo" not in body
    r = bpanel.handle(_req("POST", "/plmaker/logout", {"csrf": csrf}, cookie=sid))
    assert r.header("Location") == "/plmaker/" and "Max-Age=0" in r.header("Set-Cookie")
    assert "Path=/plmaker;" in r.header("Set-Cookie")


def test_base_security_kept(bpanel):
    sid, csrf, _ = _login(bpanel)
    assert bpanel.handle(_req("GET", "/plmaker/", ip="203.0.113.5")).status == 403
    # bez CSRF
    assert bpanel.handle(_req("POST", "/plmaker/update/channels", {}, cookie=sid)).status == 403
    # obce Origin
    r = bpanel.handle(_req("POST", "/plmaker/update/channels", {"csrf": csrf}, cookie=sid,
                           headers={"Origin": "https://evil.example", "Host": "dekoder.lan"}))
    assert r.status == 403
    # proxy: Host wewnetrzny, Origin = X-Forwarded-Host
    r = bpanel.handle(_req("POST", "/plmaker/test", {"csrf": csrf}, cookie=sid,
                           headers={"Origin": "https://dekoder.example", "Host": "192.168.1.5",
                                    "X-Forwarded-Host": "dekoder.example"}))
    assert r.status == 303
    # bez sesji -> logowanie pod /plmaker
    r = bpanel.handle(_req("POST", "/plmaker/update/channels", {"csrf": csrf}))
    assert r.status == 303 and r.header("Location") == "/plmaker/"
    # bledny PIN
    assert bpanel.handle(_req("POST", "/plmaker/login", {"pin": "000000"})).status == 401


def test_root_panel_unchanged():
    p = webui.Panel(PIN)
    r = p.handle(_req("POST", "/login", {"pin": PIN}))
    assert r.header("Location") == "/" and "Path=/;" in r.header("Set-Cookie")


@pytest.mark.parametrize("bad", ["../x", "a b", "plm<", "a//b"])
def test_normalize_base_rejects(bad):
    with pytest.raises(ValueError):
        webui.normalize_base(bad)


def test_normalize_base_ok():
    assert webui.normalize_base("plmaker/") == "/plmaker"
    assert webui.normalize_base("/") == ""


def test_webui_port_optional(e2root, monkeypatch):
    """webui_port_enabled=False: funkcja panelu startuje bez wlasnego portu (tylko OpenWebif)."""
    calls = []
    fake = types.SimpleNamespace(start=lambda: calls.append("start") or 8780, stop=lambda: calls.append("stop"),
                                 sync_pin=lambda: calls.append("sync"))
    monkeypatch.setattr(experimental, "_mod", lambda name: fake)
    notify_ext.save_extras({"webui_port_enabled": False})
    try:
        assert experimental._start_one("webui", None, None) is True
        assert calls == ["stop", "sync"]                  # /plmaker dostaje PIN z extras.json
        notify_ext.save_extras({"webui_port_enabled": True})
        assert experimental._start_one("webui", None, None) is True
        assert calls == ["stop", "sync", "start"]
    finally:
        notify_ext.save_extras({"webui_port_enabled": True})


def test_sx_page_rows_for_openwebif():
    keys = [r[0] for r in settings.PAGES["SX"]]
    i = keys.index("webui_enabled")
    assert "webui_openwebif" in keys[i:i + 4] and "webui_port_enabled" in keys
    assert notify_ext.EXTRA_LABELS["webui_openwebif"] == "Pokaż w menu OpenWebif (Dodatki)"
    assert notify_ext.EXTRA_DEFAULTS["webui_openwebif"] is True
