# -*- coding: utf-8 -*-
# Przeglad przed wydaniem 2.0: bouquet.py / epg.py / picons.py / settings.py. Dane syntetyczne (example.invalid).
from __future__ import annotations

import errno
import json
import os

import pytest

from PLMaker import bouquet, compat, picons, settings
from PLMaker.model import BouquetPlan, Channel, Options

E2 = "/etc/enigma2/"


def _w(name, data):
    p = compat.path(E2 + name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode("utf-8"))


def _r(name):
    with open(compat.path(E2 + name), "rb") as f:
        return f.read()


def _line(name):
    return '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "%s" ORDER BY bouquet\n' % name


def _ours(e2root):
    _w("bouquets.tv", "#NAME User - bouquets (TV)\n" + _line("userbouquet.favourites.tv")
       + _line("userbouquet.plmaker_live_a.tv") + _line("userbouquet.plmaker_live_b.tv"))
    _w("userbouquet.plmaker_live_a.tv", "#NAME A\n")
    _w("userbouquet.plmaker_live_b.tv", "#NAME B\n")


def _fail_on_call(monkeypatch, n):
    real = compat.atomic_write_bytes
    calls = {"n": 0}

    def fake(p, data, mode=0o644):
        calls["n"] += 1
        if calls["n"] == n:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(p, data, mode)

    monkeypatch.setattr(compat, "atomic_write_bytes", fake)
    return calls


# ------------------------------------------------------------------ kopie zapasowe: niepelna kopia

def test_backup_failure_leaves_no_partial_backup(e2root, monkeypatch):
    _ours(e2root)
    _fail_on_call(monkeypatch, 2)                 # bouquets.tv skopiowany, pierwszy bukiet juz nie (dysk pelny)
    with pytest.raises(OSError):
        bouquet.backup_now()
    # niepelna kopia na liscie = przywrocenie jej usunieloby bukiety, ktorych w niej nie ma
    assert bouquet.list_backups() == []


def test_commit_backup_failure_then_restore_keeps_bouquets(e2root, monkeypatch):
    _ours(e2root)
    _fail_on_call(monkeypatch, 3)
    with pytest.raises(OSError):
        bouquet.backup_now()
    monkeypatch.undo()
    for p, _ts, _n in bouquet.list_backups():
        assert bouquet.restore_backup(p).ok
    assert os.path.exists(compat.path(E2 + "userbouquet.plmaker_live_b.tv"))


def test_delete_backup_failure_leaves_no_partial_backup(e2root, monkeypatch):
    _ours(e2root)
    before = _r("bouquets.tv")
    _fail_on_call(monkeypatch, 2)
    with pytest.raises(OSError):
        bouquet.delete_bouquets(["userbouquet.favourites.tv"], "wszystkie")
    assert _r("bouquets.tv") == before
    assert bouquet.list_backups() == []


# ------------------------------------------------------------------ przywracanie usunietych: prawa plikow

def test_restore_deleted_keeps_plmaker_bouquets_private(e2root, monkeypatch):
    _ours(e2root)
    bdir = bouquet.delete_bouquets(["userbouquet.plmaker_live_a.tv", "userbouquet.favourites.tv"], "wszystkie")
    modes = {}
    real = compat.atomic_write_bytes

    def spy(p, data, mode=0o644):
        modes[os.path.basename(p)] = mode
        return real(p, data, mode)

    monkeypatch.setattr(compat, "atomic_write_bytes", spy)
    res = bouquet.restore_backup(bdir)
    assert res.ok, res.error
    # bukiet PLMaker ma adresy z loginem i haslem - jak przy zwyklym zapisie: 0600
    assert modes["userbouquet.plmaker_live_a.tv"] == 0o600
    assert modes["userbouquet.favourites.tv"] == 0o644


# ------------------------------------------------------------------ bouquets.tv z bajtami spoza UTF-8

def test_commit_preserves_non_utf8_bytes_in_bouquets_tv(e2root):
    raw = (b"#NAME Bukiety u\xbfytkownika\n" + _line("userbouquet.favourites.tv").encode()
           + b"#SERVICE 1:64:1:0:0:0:0:0:0:0::Zesp\xf3\xb3\n")
    _w("bouquets.tv", raw)
    ch = Channel(name="TVN", stream_url="http://example.invalid/live/u/p/1.ts", stream_id=1, source_kind="live",
                 clean_name="TVN")
    plans = [BouquetPlan(key="a", title="A", kind="live", entries=[ch])]
    opts = Options.defaults()
    bouquet.assign_refs(plans, "example.invalid", opts)
    res = bouquet.commit(bouquet.stage(plans, opts), opts)
    assert res.ok, res.error
    out = _r("bouquets.tv")
    assert b"#NAME Bukiety u\xbfytkownika\n" in out           # cudze bajty bez zmian (nie U+FFFD)
    assert b"Zesp\xf3\xb3" in out
    assert b"userbouquet.plmaker_live_a.tv" in out


# ------------------------------------------------------------------ picony: niezamontowany dysk

def test_remove_own_with_missing_dir_keeps_manifest(e2root):
    opts = Options.defaults()
    opts.picons_path = "/media/usb/picon"           # katalog nie istnieje (pendrive odlaczony)
    manifest = {"1_0_1_1A_1_1_504C0000_0_0_0.png": "a" * 40}
    p = compat.path(picons.MANIFEST_PATH)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(manifest, f)
    assert picons.remove_own(opts) == 0
    # po podlaczeniu dysku picony nadal maja byc "nasze" (do usuniecia/nadpisania)
    assert picons._load_manifest() == manifest


# ------------------------------------------------------------------ import ustawien: uszkodzony plik

def _export_file(tmp_path, settings_value):
    data = {"format": settings.EXPORT_FORMAT, "version": settings.EXPORT_VERSION, "settings": settings_value}
    p = tmp_path / "plmaker-config.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return str(p)


def test_import_config_settings_not_object(e2root, tmp_path):
    diff = settings.import_config(_export_file(tmp_path, ["picons_threads", 3]), dry_run=True)
    assert not diff["ok"] and diff["error"]


def test_import_config_infinite_int_skipped(e2root, tmp_path):
    key = [k for k in settings.EXPORT_KEYS if settings._DEF_BY_KEY[k][1] == "int"][0]
    diff = settings.import_config(_export_file(tmp_path, {key: float("inf")}), dry_run=True)
    assert diff["ok"] and key in diff["skipped"]
