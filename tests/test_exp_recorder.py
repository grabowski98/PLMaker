# -*- coding: utf-8 -*-
# Eksperymentalne: nagrywanie IPTV (recorder) - GPL-2.0-or-later
from __future__ import annotations

import io
import json
import os
import threading

import pytest

from conftest import TEST_BASE, TEST_PASS, TEST_USER
from PLMaker import recorder as rmod

NOW = 1764500000
SID = 1003
GB = 1024 ** 3


def _ref(sid=SID):
    url = "%s/live/%s/%s/%d.ts" % (TEST_BASE, TEST_USER, TEST_PASS, sid)
    return "5002:0:1:0:0:0:0:0:0:0:%s:TVP Info" % url.replace(":", "%3a")


class Clock(object):
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def mk(e2root, xtream_source, sync_threads, secrets):
    made = {}

    def make(free=100 * GB, maxc=None, playing=None, native=None, downloader=None):
        clock = Clock()
        calls = []

        def fake_down(url, path, stop, cancel):
            calls.append((url, path, stop))
            with open(path, "ab") as f:
                f.write(b"\x47" * 188)
            clock.t = stop                       # nagranie trwalo do konca okna
            return 188

        notes = []
        r = rmod.Recorder(path=os.path.join(e2root, "rec.json"), url_for=None,
                          downloader=downloader or fake_down, clock=clock,
                          free_bytes_fn=lambda p: free, max_conn_getter=lambda: maxc,
                          playing_getter=lambda: playing, native=native, notify=notes.append,
                          source_getter=lambda: xtream_source, directory=os.path.join(e2root, "movie"))
        made.update(r=r, clock=clock, calls=calls, notes=notes)
        return r
    return make, made


def test_schedule_padding_and_persist(mk):
    make, m = mk
    r = make()
    rec = r.schedule(_ref(), NOW + 3600, NOW + 5400, "Wiadomości")
    assert rec["start"] == NOW + 3600 - 120 and rec["end"] == NOW + 5400 + 300
    assert rec["status"] == rmod.SCHEDULED and rec["warning"] == "" and rec["backend"] == "plmaker"
    raw = open(r.path, encoding="utf-8").read()
    assert TEST_PASS not in raw and TEST_USER not in raw and "http" not in raw
    r2 = rmod.Recorder(path=r.path, clock=m["clock"])
    assert [x["id"] for x in r2.list()] == [rec["id"]]
    assert r.cancel(rec["id"]) and r.get(rec["id"])["status"] == rmod.CANCELLED
    assert not r.cancel("nope")


def test_timer_loop_records_and_writes_meta(mk):
    make, m = mk
    r = make()
    rec = r.schedule(_ref(), NOW + 600, NOW + 1200, "Film")
    r.tick()
    assert not m["calls"]                                  # jeszcze przed startem
    m["clock"].t = rec["start"]
    r.tick()
    url, path, stop = m["calls"][0]
    assert url.startswith(TEST_BASE + "/live/") and url.endswith("/%d.ts" % SID) and stop == rec["end"]
    got = r.get(rec["id"])
    assert got["status"] == rmod.DONE and os.path.getsize(path) == 188
    meta = open(path + ".meta", encoding="utf-8").read().split("\n")
    assert meta[0].startswith("4097:") and "http" not in meta[0] and meta[1] == "Film" and meta[6] == "188"
    assert any("Nagrano" in n for n in m["notes"])


def test_free_space_check(mk):
    make, _ = mk
    r = make(free=2 * GB)
    with pytest.raises(rmod.RecorderError) as e:
        r.schedule(_ref(), NOW + 600, NOW + 4 * 3600, "Długi film")
    assert "miejsca" in str(e.value)
    r.schedule(_ref(), NOW + 600, NOW + 900, "Krótki")      # 5+7 min ~ 0.7 GB + zapas - miesci sie


def test_space_rechecked_at_start(mk):
    make, m = mk
    r = make()
    rec = r.schedule(_ref(), NOW + 600, NOW + 1200, "X")
    r.free_bytes = lambda p: 10
    m["clock"].t = rec["start"]
    r.tick()
    assert r.get(rec["id"])["status"] == rmod.FAILED and not m["calls"]


def test_rejects_foreign_and_past(mk):
    make, _ = mk
    r = make()
    with pytest.raises(rmod.RecorderError):
        r.schedule(_ref().replace("example.invalid", "other.invalid"), NOW + 60, NOW + 600, "X")
    with pytest.raises(rmod.RecorderError):
        r.schedule(_ref(), NOW - 7200, NOW - 3600, "Stare")
    with pytest.raises(rmod.RecorderError):
        r.schedule(_ref(), NOW + 600, NOW + 300, "Odwrotnie")


def test_single_connection_warning_and_overlap(mk):
    make, m = mk
    r = make(maxc=1, playing=999)
    rec = r.schedule(_ref(), NOW + 600, NOW + 1200, "A")
    assert "1 połączenie" in rec["warning"]
    with pytest.raises(rmod.RecorderError) as e:
        r.schedule(_ref(1004), NOW + 900, NOW + 1500, "B")
    assert "1 połączenie" in str(e.value)
    m["clock"].t = rec["start"]
    r.tick()
    assert any("Przełącz na nagrywany kanał" in n for n in m["notes"])


def test_running_recording_starts_immediately(mk):
    make, m = mk
    r = make()
    rec = r.schedule(_ref(), NOW - 600, NOW + 600, "Trwa")
    assert rec["start"] == NOW and m["calls"]


def test_shutdown_interrupts_and_resumes(mk):
    make, m = mk
    started = []

    def slow(url, path, stop, cancel):
        started.append(cancel)
        return 0                                           # watek wroci po przerwaniu

    r = make(downloader=slow)
    rec = r.schedule(_ref(), NOW + 60, NOW + 3600, "Długi")
    r.start()
    m["clock"].t = rec["start"] + 10
    # symulacja: zapis trwa (status RECORDING) i Enigma sie zamyka
    r.get(rec["id"])["status"] = rmod.RECORDING
    r._cancels[rec["id"]] = threading.Event()
    r.stop()
    assert r.get(rec["id"])["status"] == rmod.INTERRUPTED and r.stopped
    r2 = rmod.Recorder(path=r.path, clock=m["clock"], downloader=slow, free_bytes_fn=lambda p: 100 * GB,
                       max_conn_getter=lambda: None, playing_getter=lambda: None, notify=lambda t: None,
                       url_for=lambda rec: "http://x/1.ts")
    r2.tick()
    assert r2.get(rec["id"])["status"] in (rmod.RECORDING, rmod.INTERRUPTED) and len(started) >= 2


def test_native_backend_uses_4097(mk):
    make, _ = mk

    class Native(object):
        def __init__(self):
            self.added, self.removed = [], []

        def add(self, rec, ref, d):
            self.added.append(ref)
            return True

        def remove(self, rec):
            self.removed.append(rec["id"])
            return True

    nat = Native()
    r = make(native=nat)
    rec = r.schedule(_ref(), NOW + 600, NOW + 1200, "N")
    assert rec["backend"] == "native" and nat.added[0].startswith("4097:0:1:") and "%3a" in nat.added[0]
    assert r.cancel(rec["id"]) and nat.removed == [rec["id"]]
    assert TEST_PASS not in open(r.path, encoding="utf-8").read()


def test_stream_download_reconnects_until_stop(tmp_path):
    clock = Clock(0)
    opened = []

    def opener(url):
        opened.append(url)
        clock.t += 10
        return io.BytesIO(b"x" * 1000)

    cancel = threading.Event()
    n = rmod.stream_download("http://h/1.ts", str(tmp_path / "a.ts"), 25, cancel, clock=clock, opener=opener,
                             wait=lambda s: None)
    assert n == 2000 and len(opened) == 3          # trzecie polaczenie juz po stop_ts


def test_ref_4097():
    assert rmod.ref_4097(_ref()).startswith("4097:0:1:")
