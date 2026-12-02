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
    assert b"--no-reboot" in res.stdout


# ------------------------------------------------------------------ funkcje instalatora uruchamiane naprawde
# Skrypt bez ostatniej linii (main "$@") wczytany przez ".", reboot/sync/opkg podmienione funkcjami powloki.

def _sh():
    for name in ("dash", "sh"):
        exe = shutil.which(name)
        if exe:
            return exe
    pytest.skip("brak sh")


def _posix(p) -> str:
    return str(p).replace("\\", "/")


def _run_fn(tmp_path, body, env_extra=None):
    exe = _sh()
    text = _text().rstrip()
    assert text.endswith('main "$@"')
    lib = tmp_path / "install_lib.sh"
    lib.write_bytes(text[:-len('main "$@"')].encode("utf-8"))
    script = ('. "%s"\nLOG="%s"\nsync() { :; }\nreboot() { echo REBOOT-WYWOLANY; }\n%s\n'
              % (_posix(lib), _posix(tmp_path / "install.log"), body))
    env = {k: v for k, v in os.environ.items() if not k.startswith("PLMAKER_")}
    env.update(env_extra or {})
    res = subprocess.run([exe, "-c", script], capture_output=True, timeout=60, env=env,
                         stdin=subprocess.DEVNULL)
    return res.returncode, res.stdout.decode("utf-8", "replace") + res.stderr.decode("utf-8", "replace")


NO_TTY = "have_tty() { return 1; }\n"


def test_no_tty_ask_takes_default_instead_of_abort(tmp_path):
    rc, out = _run_fn(tmp_path, NO_TTY + 'ask "Pytanie [T/n]" T && echo TAK\nask "Usunac? [t/N]" N || echo NIE\n'
                                         'echo KONIEC')
    assert rc == 0, out
    assert "TAK" in out and "NIE" in out and "KONIEC" in out
    assert "brak terminala, odpowiedź domyślna" in out


def test_no_tty_without_yes_never_reboots(tmp_path):
    rc, out = _run_fn(tmp_path, NO_TTY + 'reboot_prompt "PLMaker zadziała po pełnym restarcie dekodera"\necho KONIEC')
    assert rc == 0, out
    assert "REBOOT-WYWOLANY" not in out and "KONIEC" in out
    assert "PLMaker zadziała po pełnym restarcie dekodera (w konsoli: reboot)." in out
    assert "ponad 2 minuty, odłącz zasilanie na 10 s" in out


def test_yes_reboots_after_h11s_warning(tmp_path):
    rc, out = _run_fn(tmp_path, NO_TTY + 'ASSUME_YES=1\nreboot_prompt "x"\necho NIE-POWINNO')
    assert rc == 0, out
    assert "REBOOT-WYWOLANY" in out and "NIE-POWINNO" not in out
    assert out.index("Zgemma H11S") < out.index("REBOOT-WYWOLANY")
    assert out.index("ponad 2 minuty") < out.index("REBOOT-WYWOLANY")


@pytest.mark.parametrize("env_val", ["1", "tak"])
def test_env_no_reboot_with_yes(tmp_path, env_val):
    rc, out = _run_fn(tmp_path, 'ASSUME_YES=1\nreboot_prompt "PLMaker zadziała po pełnym restarcie dekodera"\n'
                                'echo KONIEC', {"PLMAKER_NO_REBOOT": env_val})
    assert rc == 0, out
    assert "REBOOT-WYWOLANY" not in out and "KONIEC" in out
    assert "--no-reboot" in out and "ponad 2 minuty" in out


def test_env_no_reboot_zero_keeps_reboot(tmp_path):
    rc, out = _run_fn(tmp_path, 'ASSUME_YES=1\nreboot_prompt "x"', {"PLMAKER_NO_REBOOT": "0"})
    assert "REBOOT-WYWOLANY" in out, out


def test_no_reboot_option_is_known():
    exe = shutil.which("sh")
    if not exe:
        pytest.skip("brak sh")
    res = subprocess.run([exe, SCRIPT, "--no-reboot", "--nieznana"], capture_output=True, timeout=30,
                         stdin=subprocess.DEVNULL)
    assert res.returncode == 2
    out = res.stdout.decode("utf-8", "replace")
    assert "Nieznana opcja: --nieznana" in out
    assert "Nieznana opcja: --no-reboot" not in out


def _opkg_stub(installed_ver, before_ver="2.1.6", msg="Collected errors: * cudzy-pakiet"):
    # wersja w bazie opkg: before_ver przed "opkg install", installed_ver po (znacznik $TMPD/opkg-ran)
    return ('opkg() {\n case $1 in\n  install) : >"$TMPD/opkg-ran"; echo "%s"; return 255 ;;\n'
            '  list-installed) if [ -f "$TMPD/opkg-ran" ]; then v=%s; else v=%s; fi\n'
            '   echo "enigma2-plugin-extensions-plmaker - $v" ;;\n esac\n}\n' % (msg, installed_ver, before_ver))


def _plugin(tmp_path, ver):
    pdir = tmp_path / "PLMaker"
    pdir.mkdir()
    (pdir / "__init__.py").write_text('__version__ = "%s"\n' % ver, encoding="utf-8")
    return ('PLUGIN_DIR="%s"\nTMPD="%s"\nIPK="%s/x.ipk"\nIPK_VER=2.1.7\n'
            % (_posix(pdir), _posix(tmp_path), _posix(tmp_path)))


def test_install_ipk_opkg_error_but_plmaker_installed(tmp_path):
    rc, out = _run_fn(tmp_path, _plugin(tmp_path, "2.1.7") + _opkg_stub("2.1.7") + "install_ipk\necho DALEJ")
    assert rc == 0, out
    assert "DALEJ" in out and "kodem 255" in out and "PLMaker 2.1.7 jest zainstalowany" in out


def test_install_ipk_opkg_error_old_version_still_fails(tmp_path):
    rc, out = _run_fn(tmp_path, _plugin(tmp_path, "2.1.6") + _opkg_stub("2.1.6") + "install_ipk\necho DALEJ")
    assert rc == 1, out
    assert "DALEJ" not in out and "Instalacja PLMaker się nie powiodła." in out


def test_install_ipk_opkg_error_same_version_before_fails(tmp_path):
    """Reinstalacja tej samej wersji, opkg bez blokady - nic sie nie zmienilo, to nie sukces."""
    stub = _opkg_stub("2.1.7", before_ver="2.1.7", msg="Could not lock /run/opkg.lock")
    rc, out = _run_fn(tmp_path, _plugin(tmp_path, "2.1.7") + stub + "install_ipk\necho DALEJ")
    assert rc == 1, out
    assert "DALEJ" not in out and "Instalacja PLMaker się nie powiodła." in out


def test_install_ipk_opkg_error_package_debris_fails(tmp_path):
    msg = "Failed to extract data files for enigma2-plugin-extensions-plmaker. Package debris may remain!"
    rc, out = _run_fn(tmp_path, _plugin(tmp_path, "2.1.7") + _opkg_stub("2.1.7", msg=msg) + "install_ipk\necho DALEJ")
    assert rc == 1, out
    assert "DALEJ" not in out and "Instalacja PLMaker się nie powiodła." in out


def test_fetch_never_removes_dev_null(tmp_path):
    rc, out = _run_fn(tmp_path, 'rm() { echo "RM:$*"; }\ncurl() { return 0; }\n'
                                'fetch https://github.com/robots.txt /dev/null; echo RC=$?')
    assert "RM:-f /dev/null" not in out and "RC=0" in out, out


def test_no_fetch_to_dev_null_and_rm_guarded():
    text = _text()
    assert not re.search(r'fetch\s+\S+\s+/dev/null', text)
    for line in text.splitlines():
        if 'rm -f "$f_out"' in line:
            assert '[ "$f_out" = /dev/null ] ||' in line, line


def test_control_scripts_never_restart_gui_or_drop_user_data():
    cdir = os.path.join(ROOT, "packaging", "CONTROL")
    for name in ("preinst", "postinst", "prerm", "postrm"):
        p = os.path.join(cdir, name)
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8") as f:
            code = "\n".join(line for line in f.read().splitlines() if not line.lstrip().startswith("#"))
        for bad in ("init 3", "init 4", "killall", "powerstate", "reboot", "TryQuitMainloop", "py_compile",
                    "compileall", "userbouquet", "lamedb", "sources.json\n", "rm -rf /etc/enigma2/plmaker\n"):
            assert bad not in code, (name, bad)
    with open(os.path.join(cdir, "prerm"), encoding="utf-8") as f:
        prerm = f.read()
    # przy aktualizacji (opkg upgrade/--force-reinstall) prerm niczego nie usuwa - tylko przy "remove"
    assert re.search(r'if \[ "\$1" = "remove" \]; then\n(\t[^\n]*\n)+fi\n', prerm)
    assert prerm.count("rm ") == prerm.split('if [ "$1" = "remove" ]', 1)[1].count("rm ")
