# -*- coding: utf-8 -*-
# Copyright (C) 2026 Grabowski98
# EKSPERYMENTALNE: zrodlo zapasowe (failover.py)
import json
import logging
import os

import pytest

from PLMaker import compat, failover, log
from PLMaker.model import Channel, SourceConfig

BK_USER = "zapasuser"
BK_PASS = "zapasHaslo77"
BK_BASE = "http://backup.invalid:8000"


def _url(sid):
    return "%s/live/%s/%s/%d.ts" % (BK_BASE, BK_USER, BK_PASS, sid)


def _ch(name, sid, group="PL"):
    return Channel(name=name, stream_url=_url(sid), stream_id=sid, group=group)


PRIMARY_REF = "4097:0:1:1A2B:3C:4D5E:6F70000:0:0:0:http%3a//main.invalid/live/u/p/1.ts:TVN"
INDEX = {"version": 1, "categories": {}, "channels": [
    {"key": "tvn", "name": "TVN", "kept": True, "ref": "4097:0:1:1a2b:3c:4d5e:6f70000:0:0:0"},
    {"key": "polsat", "name": "Polsat", "kept": True, "ref": "4097:0:1:99:3c:4d5e:6f70000:0:0:0"},
    {"key": "tvpuls", "name": "TV Puls", "kept": True, "ref": "5002:0:1:77:3c:4d5e:6f70000:0:0:0"},
]}


@pytest.fixture(autouse=True)
def _clean(e2root):
    failover.reset_runtime()
    failover._map_cache = None
    yield
    failover.reset_runtime()


def test_canonical_key_variants():
    for n in ("PL: TVN HD", "TVN FHD", "PL | TVN", "TVN 4K", "POL - TVN", "TVN (HD)"):
        assert failover.canonical_key(n) == "tvn", n
    assert failover.canonical_key("Puls TV") == "tvpuls"          # alias z pl_aliases.json


def test_build_map_prefers_quality_and_variants():
    chans = [_ch("PL: TVN SD", 1), _ch("PL | TVN FHD", 2), _ch("TVN HD", 3), _ch("Polsat RAW", 4),
             _ch("POL - Polsat HD", 5), _ch("PL: Puls TV", 6), Channel(name="Bez adresu", stream_url="")]
    m = failover.build_map(chans)
    assert m["tvn"] == _url(2)                                      # FHD przed HD i SD
    assert m["polsat"] == _url(5)                                   # HD przed RAW
    assert m["tvpuls"] == _url(6)
    assert "bezadresu" not in m


def test_split_and_make_backup_ref_keeps_type_and_name():
    new = failover.make_backup_ref(PRIMARY_REF, _url(2))
    base, url, name = failover.split_ref(new)
    assert base == "4097:0:1:1A2B:3C:4D5E:6F70000:0:0:0"
    assert name == "TVN"
    assert url.startswith("http%3a//backup.invalid%3a8000/")
    ref5002 = "5002:0:1:77:3c:4d5e:6f70000:0:0:0:http%3a//x/1.ts:TV Puls: Na zywo"
    b2 = failover.make_backup_ref(ref5002, _url(6))
    assert b2.startswith("5002:0:1:77:") and b2.endswith(":TV Puls: Na zywo")


def test_on_primary_failed_switches_after_threshold():
    m = failover.build_map([_ch("PL: TVN HD", 2)])
    assert failover.on_primary_failed(PRIMARY_REF, 1, INDEX, m) is None       # za malo prob
    new = failover.on_primary_failed(PRIMARY_REF, 2, INDEX, m)
    assert new and failover.split_ref(new)[2] == "TVN"
    assert failover.is_backup_ref(new)
    assert failover.on_primary_failed(new, 5, INDEX, m) is None               # zapas tez lezy - bez petli
    assert failover.notice_text() == "Źródło zapasowe"


def test_no_mapping_returns_none():
    m = failover.build_map([_ch("PL: TVN HD", 2)])
    polsat = "4097:0:1:99:3c:4d5e:6f70000:0:0:0:http%3a//main/2.ts:Polsat"
    assert failover.on_primary_failed(polsat, 3, INDEX, m) is None            # brak u zapasowego
    other = "4097:0:1:1234:3c:4d5e:6f70000:0:0:0:http%3a//main/3.ts:Inny"
    assert failover.on_primary_failed(other, 3, INDEX, m) is None             # brak w indeksie
    assert failover.on_primary_failed(PRIMARY_REF, 3, INDEX, {}) is None      # pusta mapa
    assert failover.on_primary_failed(PRIMARY_REF, 3, None, m) is None        # brak indeksu na dysku


def test_switch_back_after_10_minutes(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(failover, "_clock", lambda: now[0])
    m = failover.build_map([_ch("TVN HD", 2)])
    backup = failover.on_primary_failed(PRIMARY_REF, 2, INDEX, m)
    now[0] += 60
    assert failover.switch_back_check(PRIMARY_REF) == backup     # glowny niedawno padl - zostajemy na zapasie
    assert failover.switch_back_check(backup) is None
    now[0] += failover.SWITCH_BACK_S
    assert failover.switch_back_check(backup) == PRIMARY_REF     # po 10 min - probujemy glownego
    assert failover.switch_back_check(PRIMARY_REF) is None       # zapomniane
    assert failover.switch_back_check("1:0:1:0:0:0:0:0:0:0:") is None


def test_backup_source_file_0600_and_masked(caplog):
    src = SourceConfig(link="%s/get.php?username=%s&password=%s&type=m3u_plus" % (BK_BASE, BK_USER, BK_PASS),
                       username="", password="", name="Zapas")
    with caplog.at_level(logging.DEBUG):
        failover.save_backup_source(src)
    p = compat.path(failover.BACKUP_SOURCES_PATH)
    assert os.path.isfile(p)
    if os.name == "posix":
        assert (os.stat(p).st_mode & 0o777) == 0o600
    assert failover.load_backup_source().link == src.link
    assert failover.has_backup()
    assert failover.backup_summary() == "backup.invalid:8000"
    masked = json.dumps(failover.mask_backup(src))
    assert BK_PASS not in masked and BK_USER not in masked
    assert BK_PASS not in caplog.text and BK_USER not in caplog.text
    failover.clear_backup_source()
    assert not failover.has_backup()
    assert failover.backup_summary() == "brak linku"


def test_refresh_map_writes_0600_and_never_logs_credentials(caplog):
    src = SourceConfig(link="%s/get.php?username=%s&password=%s" % (BK_BASE, BK_USER, BK_PASS), name="Zapas")
    failover.save_backup_source(src)
    chans = [_ch("PL: TVN HD", 2), _ch("Polsat", 5)]
    with caplog.at_level(logging.DEBUG):
        n = failover.refresh_map(fetch=lambda info, opts, cancel: chans)
        new = failover.on_primary_failed(PRIMARY_REF, 2, INDEX)
        missing = failover.on_primary_failed("4097:0:1:5555:3c:4d5e:6f70000:0:0:0::X", 2, INDEX)
    assert n == 2 and new and missing is None
    p = compat.path(failover.FAILOVER_MAP_PATH)
    if os.name == "posix":
        assert (os.stat(p).st_mode & 0o777) == 0o600
    assert failover.load_map()["tvn"] == _url(2)
    for secret in (BK_PASS, BK_USER, "backup.invalid:8000/live"):
        assert secret not in caplog.text
    assert BK_PASS not in log.mask(_url(2))


def test_refresh_map_errors_keep_old_map_and_mask(caplog):
    failover.save_backup_source(SourceConfig(link="%s/get.php?username=%s&password=%s" % (BK_BASE, BK_USER, BK_PASS)))
    failover.save_map({"tvn": _url(2)})

    def boom(info, opts, cancel):
        raise RuntimeError("blad pobierania %s" % _url(9))

    with caplog.at_level(logging.DEBUG):
        assert failover.refresh_map(fetch=boom) == -1
    assert failover.load_map() == {"tvn": _url(2)}
    assert BK_PASS not in caplog.text


def test_refresh_map_without_backup_removes_map():
    failover.save_map({"tvn": _url(2)})
    assert failover.refresh_map(fetch=lambda *a: []) == 0
    assert not os.path.exists(compat.path(failover.FAILOVER_MAP_PATH))
    assert failover.load_map() == {}


def test_key_for_ref_reads_channels_index():
    from PLMaker import settings
    settings.save_channels_index(INDEX)
    assert failover.key_for_ref(PRIMARY_REF) == "tvn"
    assert failover.key_for_ref("5002:0:1:77:3c:4d5e:6f70000:0:0:0:http%3a//a:Puls") == "tvpuls"
    assert failover.key_for_ref("") == ""
