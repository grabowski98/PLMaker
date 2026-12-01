#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# PLMaker - wlasny feed opkg z gotowych pakietow .ipk (czysty Python 3, bez opkg-make-index).
# Licencja: GPL-2.0-or-later
#
# Uzycie:  python packaging/make_feed.py [--out DIR] [--stamps] IPK [IPK ...]
# Wynik:   DIR/Packages, DIR/Packages.gz, (opcjonalnie DIR/Packages.stamps), kopie .ipk,
#          DIR/plmaker-feed.conf i DIR/index.html (strona informacyjna dla GitHub Pages).
# Na dekoderze: /etc/opkg/plmaker-feed.conf z "src/gz plmaker <adres feedu>", potem opkg update/upgrade
# (Menu -> Konfiguracja -> Aktualizacja oprogramowania).
# Deterministyczny: Packages.gz z mtime z SOURCE_DATE_EPOCH (jak build_ipk.py), wpisy posortowane.
from __future__ import annotations

import argparse
import gzip
import hashlib
import html
import io
import os
import re
import shutil
import sys
import tarfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_OUT = os.path.join(HERE, "dist", "feed")
FEED_CONF = os.path.join(HERE, "plmaker-feed.conf")
DEFAULT_EPOCH = 1764460800  # jak build_ipk.DEFAULT_EPOCH
MAX_IPK_BYTES = 10 * 1024 * 1024

# Kolejnosc pol jak w opkg-make-index; pola z control spoza tej listy sa pomijane (np. License zostaje).
CONTROL_FIELDS = ("Package", "Version", "Depends", "Recommends", "Suggests", "Provides", "Replaces", "Conflicts",
                  "Section", "Priority", "Architecture", "Maintainer", "License")
CHECKSUM_FIELDS = ("MD5Sum", "SHA256sum", "Size", "Filename")
REQUIRED_FIELDS = ("Package", "Version", "Architecture", "Maintainer", "Section", "Description",
                   "MD5Sum", "SHA256sum", "Size", "Filename")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")
_VERSION_RE = re.compile(r"^(?:\d+:)?[0-9][0-9A-Za-z.+~-]*$")
_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~-]*\.ipk$")


class FeedError(Exception):
    pass


# ---------------------------------------------------------------- odczyt .ipk

def _ar_members(blob: bytes):
    if blob[:8] != b"!<arch>\n":
        raise FeedError("To nie jest archiwum ar (.ipk)")
    pos = 8
    while pos + 60 <= len(blob):
        hdr = blob[pos:pos + 60]
        name = hdr[:16].decode("ascii", "replace").strip().rstrip("/")
        try:
            size = int(hdr[48:58].decode("ascii").strip())
        except ValueError:
            raise FeedError("Uszkodzony naglowek ar")
        yield name, blob[pos + 60:pos + 60 + size]
        pos += 60 + size + (size % 2)


def parse_control(text: str) -> dict:
    """Plik control (RFC822): {pole: wartosc}; linie kontynuacji (spacja/tab) doklejane z '\n'."""
    fields, last = {}, None
    for line in text.replace("\r\n", "\n").split("\n"):
        if not line.strip():
            continue
        if line[0] in " \t" and last:
            fields[last] += "\n" + line
            continue
        if ":" not in line:
            raise FeedError("Niepoprawna linia control: %r" % line)
        k, _s, v = line.partition(":")
        last = k.strip()
        fields[last] = v.strip()
    return fields


def read_control(ipk_path: str) -> dict:
    with open(ipk_path, "rb") as f:
        blob = f.read(MAX_IPK_BYTES + 1)
    if len(blob) > MAX_IPK_BYTES:
        raise FeedError("%s: pakiet wiekszy niz %d MB" % (ipk_path, MAX_IPK_BYTES >> 20))
    for name, data in _ar_members(blob):
        if name.startswith("control.tar"):
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as t:
                for m in t.getmembers():
                    if m.name.lstrip("./") == "control" and m.isfile():
                        return parse_control(t.extractfile(m).read().decode("utf-8"))
            break
    raise FeedError("%s: brak pliku control" % ipk_path)


def file_sums(path: str):
    md5, sha = hashlib.md5(), hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            md5.update(chunk)
            sha.update(chunk)
            size += len(chunk)
    return md5.hexdigest(), sha.hexdigest(), size


# ---------------------------------------------------------------- Packages

def package_entry(ipk_path: str, filename: str = "") -> dict:
    """Wpis Packages dla jednego .ipk (kolejnosc pol zachowana w dict)."""
    ctl = read_control(ipk_path)
    filename = filename or os.path.basename(ipk_path)
    m = re.match(r"^(.+)_([^_]+)_([^_]+)\.ipk$", filename)
    if m and (m.group(1) != ctl.get("Package") or m.group(2) != ctl.get("Version")):
        raise FeedError("%s: nazwa pliku nie zgadza sie z control (%s %s)"
                        % (filename, ctl.get("Package"), ctl.get("Version")))
    md5, sha, size = file_sums(ipk_path)
    entry = {}
    for k in CONTROL_FIELDS:
        if ctl.get(k):
            entry[k] = ctl[k]
    entry.update({"MD5Sum": md5, "SHA256sum": sha, "Size": str(size), "Filename": filename})
    entry["Description"] = ctl.get("Description", "")
    return entry


def format_entry(entry: dict) -> str:
    lines = []
    for k, v in entry.items():
        v = str(v)
        if "\n" in v:                      # wieloliniowe Description: kontynuacje zaczynaja sie spacja
            first, *rest = v.split("\n")
            lines.append("%s: %s" % (k, first))
            lines.extend(" " + r.strip() if r.strip() else " ." for r in rest)
        else:
            lines.append("%s: %s" % (k, v))
    return "\n".join(lines) + "\n"


def format_packages(entries) -> str:
    """Stanze oddzielone pusta linia, posortowane po (Package, Version), zakonczone '\n'."""
    ordered = sorted(entries, key=lambda e: (e["Package"], e["Version"]))
    return "\n".join(format_entry(e) for e in ordered)


def parse_packages(text: str) -> list:
    out = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip("\n")):
        if block.strip():
            out.append(parse_control(block))
    return out


def validate_packages(text: str, feed_dir: str = "") -> list:
    """Lista bledow (pusta = poprawny). Z feed_dir sprawdza tez pliki: rozmiar, MD5, SHA-256."""
    errors = []
    if text and not text.endswith("\n"):
        errors.append("Packages nie konczy sie znakiem nowej linii")
    try:
        entries = parse_packages(text)
    except FeedError as e:
        return [str(e)]
    if not entries:
        errors.append("Packages jest pusty")
    seen = set()
    for e in entries:
        name = e.get("Package", "?")
        for k in REQUIRED_FIELDS:
            if not e.get(k):
                errors.append("%s: brak pola %s" % (name, k))
        if not _NAME_RE.match(name):
            errors.append("%s: niepoprawna nazwa pakietu" % name)
        if e.get("Version") and not _VERSION_RE.match(e["Version"]):
            errors.append("%s: niepoprawna wersja %s" % (name, e["Version"]))
        if e.get("MD5Sum") and not re.match(r"^[0-9a-f]{32}$", e["MD5Sum"]):
            errors.append("%s: niepoprawne MD5Sum" % name)
        if e.get("SHA256sum") and not re.match(r"^[0-9a-f]{64}$", e["SHA256sum"]):
            errors.append("%s: niepoprawne SHA256sum" % name)
        if e.get("Size") and not e["Size"].isdigit():
            errors.append("%s: niepoprawne Size" % name)
        fn = e.get("Filename", "")
        if fn and not _FILENAME_RE.match(fn):
            errors.append("%s: niepoprawna nazwa pliku %s" % (name, fn))
        key = (name, e.get("Version"))
        if key in seen:
            errors.append("%s %s: zdublowany wpis" % key)
        seen.add(key)
        if feed_dir and fn and _FILENAME_RE.match(fn):
            p = os.path.join(feed_dir, fn)
            if not os.path.isfile(p):
                errors.append("%s: brak pliku %s" % (name, fn))
                continue
            md5, sha, size = file_sums(p)
            if e.get("Size") != str(size):
                errors.append("%s: Size %s, plik ma %d B" % (name, e.get("Size"), size))
            if e.get("MD5Sum") != md5:
                errors.append("%s: MD5Sum nie zgadza sie z plikiem" % name)
            if e.get("SHA256sum") != sha:
                errors.append("%s: SHA256sum nie zgadza sie z plikiem" % name)
    return errors


def gzip_bytes(data: bytes, epoch: int) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=epoch, compresslevel=9) as g:
        g.write(data)
    return buf.getvalue()


def _epoch(epoch=None) -> int:
    if epoch is not None:
        return int(epoch)
    env = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    return int(env) if env.isdigit() else DEFAULT_EPOCH


def _write(path: str, data: bytes) -> None:
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _index_html(entries) -> str:
    rows = "".join("<li><a href=\"%s\">%s</a> (%s, %s B)</li>" % (
        html.escape(e["Filename"]), html.escape(e["Filename"]), html.escape(e["Version"]), e["Size"])
        for e in sorted(entries, key=lambda e: e["Filename"]))
    return ("<!doctype html><html lang=\"pl\"><head><meta charset=\"utf-8\"><title>PLMaker feed opkg</title>"
            "</head><body><h1>PLMaker - feed opkg</h1><p>Na dekoderze: zapisz "
            "<a href=\"plmaker-feed.conf\">plmaker-feed.conf</a> jako /etc/opkg/plmaker-feed.conf, potem "
            "<code>opkg update</code>.</p><ul>%s</ul></body></html>\n" % rows)


def make_feed(ipks, out_dir: str = DEFAULT_OUT, stamps: bool = False, epoch=None,
              conf_path: str = FEED_CONF) -> dict:
    """Kopiuje .ipk do out_dir i pisze Packages/Packages.gz(/Packages.stamps). Zwraca {sciezka: ...}."""
    if not ipks:
        raise FeedError("Nie podano zadnego pliku .ipk")
    os.makedirs(out_dir, exist_ok=True)
    ts = _epoch(epoch)
    entries, names = [], set()
    for src in ipks:
        name = os.path.basename(src)
        if not _FILENAME_RE.match(name):
            raise FeedError("Niepoprawna nazwa pliku: %s" % name)
        if name in names:
            raise FeedError("Zdublowany plik: %s" % name)
        names.add(name)
        dest = os.path.join(out_dir, name)
        if os.path.abspath(src) != os.path.abspath(dest):
            shutil.copyfile(src, dest)
        os.utime(dest, (ts, ts))
        entries.append(package_entry(dest, name))
    text = format_packages(entries)
    errors = validate_packages(text, out_dir)
    if errors:
        raise FeedError("Niepoprawny Packages:\n" + "\n".join(errors))
    data = text.encode("utf-8")
    out = {"Packages": os.path.join(out_dir, "Packages"), "Packages.gz": os.path.join(out_dir, "Packages.gz")}
    _write(out["Packages"], data)
    _write(out["Packages.gz"], gzip_bytes(data, ts))
    if stamps:   # format opkg-make-index -s: "<mtime> <plik>"
        out["Packages.stamps"] = os.path.join(out_dir, "Packages.stamps")
        _write(out["Packages.stamps"], "".join("%d %s\n" % (ts, n) for n in sorted(names)).encode("ascii"))
    if conf_path and os.path.isfile(conf_path):
        out["plmaker-feed.conf"] = os.path.join(out_dir, "plmaker-feed.conf")
        with open(conf_path, "rb") as f:
            _write(out["plmaker-feed.conf"], f.read().replace(b"\r\n", b"\n"))
    out["index.html"] = os.path.join(out_dir, "index.html")
    _write(out["index.html"], _index_html(entries).encode("utf-8"))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Tworzy feed opkg (Packages, Packages.gz) z pakietow .ipk")
    ap.add_argument("ipks", nargs="+", help="pliki .ipk")
    ap.add_argument("--out", default=DEFAULT_OUT, help="katalog feedu (domyslnie packaging/dist/feed)")
    ap.add_argument("--stamps", action="store_true", help="dodatkowo Packages.stamps")
    args = ap.parse_args(argv)
    try:
        out = make_feed(args.ipks, args.out, stamps=args.stamps)
    except FeedError as e:
        print("BLAD: %s" % e, file=sys.stderr)
        return 1
    for k in sorted(out):
        print("%s: %s" % (k, out[k]))
    with open(out["Packages"], encoding="utf-8") as f:
        print(f.read())
    return 0


if __name__ == "__main__":
    sys.exit(main())
