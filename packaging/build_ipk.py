#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# PLMaker - budowanie pakietu .ipk na PC (czysty Python 3, bez systemowego ar/tar).
# Licencja: GPL-2.0-or-later
#
# Uzycie:  python packaging/build_ipk.py [--src DIR] [--out DIR]
# Wynik:   packaging/dist/enigma2-plugin-extensions-plmaker_<wersja>_all.ipk
# Deterministyczny: mtime z SOURCE_DATE_EPOCH (lub stalej), uid/gid 0, posortowane wpisy.
from __future__ import annotations

import argparse
import gzip
import io
import os
import re
import sys
import tarfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
DEFAULT_SRC = os.path.join(PROJECT, "src", "PLMaker")
DEFAULT_CONTROL = os.path.join(HERE, "CONTROL")
DEFAULT_OUT = os.path.join(HERE, "dist")
PACKAGE = "enigma2-plugin-extensions-plmaker"
INSTALL_PREFIX = "usr/lib/enigma2/python/Plugins/Extensions/PLMaker"
DEFAULT_EPOCH = 1764460800  # 2025-11-30 00:00:00 UTC
CONTROL_FILES = ("control", "preinst", "postinst", "prerm")
EXEC_FILES = ("preinst", "postinst", "prerm")

# pliki, bez ktorych pakiet 2.0 nie dziala - build_ipk przerywa, gdy ktoregos brakuje
REQUIRED_FILES = ("__init__.py", "plugin.py", "ui.py", "ui_lists.py", "ui_wizard.py", "player.py", "ui_player.py",
                  "picons.py", "keymap.xml", "plugin.png", "data/picons_pl.json", "data/pl_aliases.json",
                  "data/order_pl.json", "updater.py", "ui_updater.py", "logo_60.png", "logo_90.png",
                  # funkcje eksperymentalne (domyslnie wylaczone) i ich integracja
                  "experimental.py", "ui_experimental.py", "relay.py", "webui.py", "notify_ext.py",
                  "failover.py", "parental.py", "epg_catchup.py", "recorder.py", "episodes_watch.py",
                  "feed.py", "subtitles.py", "speedtest.py",
                  # polecenie plmaker (/usr/bin/plmaker -> cli.py), zlecenia z konsoli, panel w OpenWebif
                  "cli.py", "remote.py", "owif.py")
# pliki spoza katalogu wtyczki: (zrodlo wzgledem PROJECT, sciezka w pakiecie, tryb)
EXTRA_FILES = (("packaging/bin/plmaker", "usr/bin/plmaker", 0o755),)
EXCLUDE_DIRS = {"__pycache__", "tests", "test", ".git", ".pytest_cache", ".mypy_cache"}
EXCLUDE_SUFFIXES = (".pyc", ".pyo", ".orig", ".rej", ".bak", "~")


def read_version(src_dir: str) -> str:
    init = os.path.join(src_dir, "__init__.py")
    with open(init, "r", encoding="utf-8") as f:
        text = f.read()
    m = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', text, re.M)
    if not m:
        raise SystemExit("Brak __version__ w %s" % init)
    return m.group(1)


def source_epoch(epoch=None) -> int:
    if epoch is not None:
        return int(epoch)
    env = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if env.isdigit():
        return int(env)
    return DEFAULT_EPOCH


def _excluded_file(name: str) -> bool:
    if name.startswith("."):
        return True
    if name.endswith(EXCLUDE_SUFFIXES):
        return True
    if ".tmp." in name or name.startswith("test_") or name == "conftest.py":
        return True
    return False


def collect_files(src_dir: str) -> list:
    """Posortowana lista sciezek wzglednych (z '/') plikow pluginu."""
    out = []
    for root, dirs, files in os.walk(src_dir):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDE_DIRS and not d.startswith("."))
        for name in sorted(files):
            if _excluded_file(name):
                continue
            full = os.path.join(root, name)
            rel = os.path.relpath(full, src_dir).replace(os.sep, "/")
            out.append(rel)
    return sorted(out)


def missing_required(src_dir: str) -> list:
    """Wymagane pliki (REQUIRED_FILES), ktorych nie ma w liscie pakietu."""
    have = set(collect_files(src_dir))
    return [f for f in REQUIRED_FILES if f not in have]


def _tarinfo(name: str, epoch: int, size: int = 0, mode: int = 0o644, is_dir: bool = False) -> tarfile.TarInfo:
    ti = tarfile.TarInfo(name)
    ti.mtime = epoch
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = "root"
    if is_dir:
        ti.type = tarfile.DIRTYPE
        ti.mode = 0o755
        ti.size = 0
    else:
        ti.type = tarfile.REGTYPE
        ti.mode = mode
        ti.size = size
    return ti


def _targz(entries, epoch: int) -> bytes:
    """entries: lista (nazwa, bytes|None dla katalogu, tryb). Zwraca deterministyczny .tar.gz."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for name, data, mode in entries:
            if data is None:
                tar.addfile(_tarinfo(name, epoch, is_dir=True))
            else:
                tar.addfile(_tarinfo(name, epoch, size=len(data), mode=mode), io.BytesIO(data))
    gz = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=gz, mtime=epoch, compresslevel=9) as g:
        g.write(raw.getvalue())
    return gz.getvalue()


def _lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def build_control_tar(control_dir: str, version: str, epoch: int) -> bytes:
    entries = [("./", None, 0o755)]
    for name in CONTROL_FILES:
        path = os.path.join(control_dir, name)
        if not os.path.isfile(path):
            raise SystemExit("Brak pliku %s" % path)
        with open(path, "rb") as f:
            data = _lf(f.read())
        if name == "control":
            data = re.sub(rb"(?m)^Version:.*$", ("Version: %s" % version).encode("ascii"), data)
            if not data.endswith(b"\n"):
                data += b"\n"
        entries.append(("./" + name, data, 0o755 if name in EXEC_FILES else 0o644))
    return _targz(entries, epoch)


def build_data_tar(src_dir: str, epoch: int, extra_files=None) -> bytes:
    files = collect_files(src_dir)
    extra = EXTRA_FILES if extra_files is None else extra_files
    dirs = set()
    for prefix in [INSTALL_PREFIX] + [dst.rsplit("/", 1)[0] for _s, dst, _m in extra if "/" in dst]:
        parts = prefix.split("/")
        for i in range(1, len(parts) + 1):
            dirs.add("/".join(parts[:i]))
    for rel in files:
        segs = rel.split("/")[:-1]
        for i in range(1, len(segs) + 1):
            dirs.add(INSTALL_PREFIX + "/" + "/".join(segs[:i]))
    entries = [("./", None, 0o755)]
    for d in sorted(dirs):
        entries.append(("./" + d + "/", None, 0o755))
    for rel in files:
        with open(os.path.join(src_dir, *rel.split("/")), "rb") as f:
            data = f.read()
        entries.append(("./%s/%s" % (INSTALL_PREFIX, rel), data, 0o644))
    for src_rel, dst, mode in extra:
        with open(os.path.join(PROJECT, *src_rel.split("/")), "rb") as f:
            entries.append(("./" + dst, _lf(f.read()), mode))
    # katalogi przed plikami w tej samej galezi - sortowanie po sciezce zapewnia kolejnosc rodzic -> dziecko
    head, rest = entries[:1], entries[1:]
    rest.sort(key=lambda e: e[0].rstrip("/"))
    return _targz(head + rest, epoch)


def _ar_member(name: str, data: bytes, epoch: int) -> bytes:
    header = "%-16s%-12d%-6d%-6d%-8s%-10d`\n" % (name, epoch, 0, 0, "100644", len(data))
    hb = header.encode("ascii")
    if len(hb) != 60:
        raise ValueError("Niepoprawny naglowek ar dla %s" % name)
    out = hb + data
    if len(data) % 2:
        out += b"\n"
    return out


def build_ipk(src_dir: str = DEFAULT_SRC, out_dir: str = DEFAULT_OUT, control_dir: str = DEFAULT_CONTROL,
              epoch=None) -> str:
    """Buduje .ipk i zwraca jego sciezke."""
    src_dir = os.path.abspath(src_dir)
    if not os.path.isdir(src_dir):
        raise SystemExit("Brak katalogu zrodel: %s" % src_dir)
    missing = missing_required(src_dir)
    if missing:
        raise SystemExit("Brak wymaganych plikow w %s: %s" % (src_dir, ", ".join(missing)))
    version = read_version(src_dir)
    ts = source_epoch(epoch)
    control = build_control_tar(control_dir, version, ts)
    data = build_data_tar(src_dir, ts)
    blob = b"!<arch>\n"
    blob += _ar_member("debian-binary", b"2.0\n", ts)
    blob += _ar_member("control.tar.gz", control, ts)
    blob += _ar_member("data.tar.gz", data, ts)
    os.makedirs(out_dir, exist_ok=True)
    target = os.path.join(out_dir, "%s_%s_all.ipk" % (PACKAGE, version))
    tmp = target + ".tmp.%d" % os.getpid()
    with open(tmp, "wb") as f:
        f.write(blob)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, target)
    return target


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Buduje pakiet .ipk wtyczki PLMaker")
    ap.add_argument("--src", default=DEFAULT_SRC, help="katalog src/PLMaker")
    ap.add_argument("--out", default=DEFAULT_OUT, help="katalog wynikowy (domyslnie packaging/dist)")
    ap.add_argument("--control", default=DEFAULT_CONTROL, help="katalog z control/preinst/postinst/prerm")
    args = ap.parse_args(argv)
    path = build_ipk(args.src, args.out, args.control)
    print("Zbudowano: %s (%d B)" % (path, os.path.getsize(path)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
