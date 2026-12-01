# -*- coding: utf-8 -*-
# PLMaker - testy instalatora jedną linijką install.sh (GPL-2.0-or-later)
from __future__ import annotations

import os
import re
import shutil
import subprocess

import pytest

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
SCRIPT = os.path.join(ROOT, "install.sh")


def _text() -> str:
    with open(SCRIPT, "rb") as f:
        raw = f.read()
    assert b"\r\n" not in raw, "install.sh musi miec konce linii LF"
    return raw.decode("utf-8")


def _code() -> str:
    """Tresc bez komentarzy (linie zaczynajace sie od #)."""
    return "\n".join(line for line in _text().splitlines() if not line.lstrip().startswith("#"))


def test_shebang_and_set_u():
    text = _text()
    assert text.startswith("#!/bin/sh\n")
    assert re.search(r"^set -u$", text, re.M)
    assert text.rstrip().endswith('main "$@"')


@pytest.mark.parametrize("shell", ["sh", "dash", "busybox"])
def test_syntax(shell):
    exe = shutil.which(shell)
    if not exe:
        pytest.skip("brak %s" % shell)
    args = [exe, "sh", "-n", SCRIPT] if shell == "busybox" else [exe, "-n", SCRIPT]
    res = subprocess.run(args, capture_output=True, timeout=30)
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")


def test_reboot_only_full_never_gui_restart():
    code = _code()
    assert "init 3" not in code
    assert "killall -9 enigma2" not in code
    assert "TryQuitMainloop" not in code
    assert re.search(r"^\s*sync\s*$\n\s*reboot\s*$", code, re.M)
    assert "Uruchomić ponownie dekoder teraz? [T/n]" in code


def test_sha256_verification_present():
    code = _code()
    assert "SHA256SUMS" in code
    assert "sha256sum" in code and "hashlib.sha256" in code
    assert re.search(r'if \[ "\$act" != "\$exp" \]; then\s*\n\s*die ', code)
    assert "verify_sha \"$IPK\" \"$TMPD/SHA256SUMS\"" in code


def test_no_system_upgrade_or_package_removal():
    code = _code()
    assert "opkg upgrade" not in code
    assert "--autoremove" not in code
    assert "--force-depends" not in code
    removes = re.findall(r"opkg remove [^\n]*", code)
    assert removes == ['opkg remove "$PKG" || { restore_hint; die "opkg nie usunął pakietu (szczegóły w $LOG)."; }']


def test_never_touches_channel_settings():
    code = _code()
    for name in ("lamedb", "bouquets.tv", "userbouquet", "/etc/enigma2/settings"):
        assert name not in code


def test_safety_features():
    code = _code()
    assert "--force-reinstall" in code
    assert "trap cleanup EXIT" in code
    assert "/tmp/plmaker-install.log" in code
    assert "</dev/tty" in code
    assert "--uninstall" in code and "--dry-run" in code
    assert "PLMAKER_IPK" in code
    assert "__pycache__" in code


def test_no_bashisms():
    code = _code()
    assert "[[" not in code
    assert not re.search(r"^\s*(function\s|local\s)", code, re.M)
    assert "echo -e" not in code
    assert "<<<" not in code


def test_help_runs():
    exe = shutil.which("sh")
    if not exe:
        pytest.skip("brak sh")
    res = subprocess.run([exe, SCRIPT, "--help"], capture_output=True, timeout=30)
    assert res.returncode == 0
    assert b"--uninstall" in res.stdout
