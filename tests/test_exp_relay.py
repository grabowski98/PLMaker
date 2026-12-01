# -*- coding: utf-8 -*-
# EKSPERYMENTALNE: przekaznik strumienia z buforem (relay.py) - testy bez sieci (GPL-2.0-or-later)
from __future__ import annotations

import logging
import socket
import threading
import time

import pytest

from conftest import TEST_PASS, TEST_USER
from PLMaker import relay

TS = relay.TS
LIVE = "5002:0:1:1:0:0:0:0:0:0:http%3a//example.invalid%3a8080/live/testuser/testpass/1001.ts:TVP 1 HD"


# ====================================================================== atrapa dostawcy

def packet(conn_id, seq, pat=False):
    if pat:
        head = bytes([0x47, 0x40, 0x00, 0x10 | (seq & 0x0F)])
    else:
        head = bytes([0x47, 0x01, 0x00, 0x10 | (seq & 0x0F)])
    body = bytes([conn_id]) + seq.to_bytes(4, "big")
    return head + body + b"\xaa" * (TS - len(head) - len(body))


class FakeUpstream(object):
    """Serwer TS na 127.0.0.1. plan[i] = zachowanie i-tego polaczenia:
    ('stall', n) - n pakietow i cisza (polaczenie otwarte); ('eof', n) - n pakietow i zamkniecie;
    ('junk_eof', n) - smieci + polowa pakietu, potem n pakietow i EOF; ('redirect',) - 302 na /real;
    ('refuse',) - 503; ('stream',) - bez konca."""

    def __init__(self, plan):
        self.plan = list(plan)
        self.conns = 0
        self.max_parallel = 0
        self._active = 0
        self._lock = threading.Lock()
        self.stop = False
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.srv.settimeout(0.2)
        self.port = self.srv.getsockname()[1]
        self.url = "http://%s:%s@127.0.0.1:%d/live/%s/%s/1001.ts" % (TEST_USER, TEST_PASS, self.port,
                                                                     TEST_USER, TEST_PASS)
        self.t = threading.Thread(target=self._loop, daemon=True)
        self.t.start()

    def _loop(self):
        while not self.stop:
            try:
                c, _ = self.srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                idx = self.conns
                self.conns += 1
            threading.Thread(target=self._serve, args=(c, idx), daemon=True).start()

    def _serve(self, c, idx):
        with self._lock:
            self._active += 1
            self.max_parallel = max(self.max_parallel, self._active)
        try:
            req = b""
            while b"\r\n\r\n" not in req:
                d = c.recv(4096)
                if not d:
                    return
                req += d
            step = self.plan[idx] if idx < len(self.plan) else ("refuse",)
            kind = step[0]
            if kind == "redirect":
                c.sendall(b"HTTP/1.1 302 Found\r\nLocation: /real/stream.ts\r\nContent-Length: 0\r\n\r\n")
                return
            if kind == "refuse":
                c.sendall(b"HTTP/1.0 503 Busy\r\n\r\n")
                return
            c.sendall(b"HTTP/1.0 200 OK\r\nContent-Type: video/mp2t\r\n\r\n")
            if kind == "junk_eof":
                c.sendall(b"\x00junk" * 10 + packet(idx, 0)[100:])
            n = step[1] if len(step) > 1 else 10 ** 9
            seq = 0
            while seq < n and not self.stop:
                burst = b"".join(packet(idx, seq + k, pat=((seq + k) % 50 == 0)) for k in range(20))
                c.sendall(burst)
                seq += 20
                time.sleep(0.004)
            if kind == "stall":
                t0 = time.monotonic()
                while not self.stop and time.monotonic() - t0 < 30:
                    try:
                        c.settimeout(0.1)
                        if c.recv(1) == b"":
                            break
                    except socket.timeout:
                        continue
                    except OSError:
                        break
        except OSError:
            pass
        finally:
            with self._lock:
                self._active -= 1
            try:
                c.close()
            except OSError:
                pass

    def close(self):
        self.stop = True
        self.srv.close()


def fast_relay(**kw):
    opts = dict(port=0, buffer_bytes=2 * 1024 * 1024, prefill_s=0.05, resume_s=0.05, stall_s=0.5,
                give_up_s=3.0, schedule=(0.1, 0.2, 0.3), idle_close_s=0.5, null_keepalive_s=0.2,
                connect_timeout=2.0)
    opts.update(kw)
    r = relay.Relay(**opts)
    assert r.start()
    return r


def read_stream(url, seconds):
    """Czyta z przekaznika przez `seconds` s. Zwraca (dane, eof)."""
    p = url.split("/", 3)
    host, port = p[2].split(":")
    s = socket.create_connection((host, int(port)), timeout=5)
    s.sendall(("GET /%s HTTP/1.0\r\nHost: x\r\n\r\n" % p[3]).encode())
    s.settimeout(0.2)
    buf = bytearray()
    head_done = False
    eof = False
    t_end = time.monotonic() + seconds
    while time.monotonic() < t_end:
        try:
            d = s.recv(65536)
        except socket.timeout:
            continue
        if not d:
            eof = True
            break
        buf += d
        if not head_done and b"\r\n\r\n" in buf:
            head, _, rest = bytes(buf).partition(b"\r\n\r\n")
            assert head.startswith(b"HTTP/1.0 200")
            buf = bytearray(rest)
            head_done = True
    s.close()
    return bytes(buf), eof


def packets(data):
    out = []
    for off in range(0, len(data) - TS + 1, TS):
        out.append(data[off:off + TS])
    return out


@pytest.fixture
def stop_all():
    items = []
    yield items
    for it in items:
        it.close() if hasattr(it, "close") else it.stop()


# ====================================================================== czyste funkcje

def test_reconnect_schedule():
    got = [relay.reconnect_delay(i) for i in range(8)]
    assert got == [3.0, 6.0, 10.0, 15.0, 20.0, 20.0, 20.0, 20.0]
    assert relay.reconnect_delay(-1) == 3.0
    assert relay.reconnect_delay(5, (1, 2)) == 2.0


def test_find_ts_start_alignment_and_pat():
    data = b"\x01\x02junk" + packet(1, 1) + packet(1, 2) + packet(1, 3, pat=True) + packet(1, 4)
    assert relay.find_ts_start(data, prefer_pat=False) == 6
    assert relay.find_ts_start(data, prefer_pat=True) == 6 + 2 * TS
    # falszywe 0x47 przed prawdziwa synchronizacja
    fake = b"\x47abc" + data
    assert relay.find_ts_start(fake, prefer_pat=False) == 10
    # brak PAT -> pierwsza synchronizacja; brak synchronizacji -> -1
    nopat = packet(1, 1) + packet(1, 2) + packet(1, 3)
    assert relay.find_ts_start(nopat, prefer_pat=True) == 0
    assert relay.find_ts_start(b"\x00" * 1000) == -1
    # 0x47 0x40 0x00 nie na granicy pakietu nie jest PAT
    tricky = bytearray(nopat)
    tricky[50:53] = b"\x47\x40\x00"
    assert relay.find_ts_start(bytes(tricky), prefer_pat=True) == 0


def test_make_relay_ref_rewrites_live_only(stop_all):
    r = fast_relay()
    stop_all.append(r)
    out = relay.make_relay_ref(LIVE, r)
    parts = out.split(":")
    assert parts[:10] == LIVE.split(":")[:10]
    assert out.endswith(":TVP 1 HD")
    assert parts[10].startswith("http%%3a//127.0.0.1%%3a%d/s/" % r.port)
    assert TEST_PASS not in out and TEST_USER not in out
    token = parts[10].rsplit("/", 1)[1]
    assert r._tokens[token] == "http://example.invalid:8080/live/testuser/testpass/1001.ts"
    # idempotentne i deterministyczne
    assert relay.make_relay_ref(out, r) == out
    assert relay.make_relay_ref(LIVE, r) == out
    # bez zmian: VOD, HLS, DVB, typ 1, za krotka, wylaczony przekaznik
    for ref in (LIVE.replace("/live/", "/movie/").replace("1001.ts", "1001.mkv"),
                LIVE.replace("1001.ts", "index.m3u8"),
                "1:0:19:1:1:1:C00000:0:0:0:", "8193:0:1:1:0:0:0:0:0:0:http%3a//h/x.ts:X", "5002:0:1"):
        assert relay.make_relay_ref(ref, r) == ref
    assert relay.make_relay_ref(LIVE, None) == LIVE        # singleton nie wystartowal
    # %25 i %3a dekodowane do prawdziwego URL
    enc = "4097:0:1:1:0:0:0:0:0:0:http%3a//h%3a81/live/a%25b/1.ts"
    out2 = relay.make_relay_ref(enc, r)
    tok2 = out2.split(":")[10].rsplit("/", 1)[1]
    assert r._tokens[tok2] == "http://h:81/live/a%b/1.ts"


# ====================================================================== strumien przez przekaznik

def test_stream_survives_stall_and_eof_with_ts_alignment(stop_all):
    up = FakeUpstream([("redirect",), ("stall", 400), ("junk_eof", 400), ("stream",)])
    r = fast_relay()
    stop_all.extend([up, r])
    token = r.register(up.url)
    data, eof = read_stream(r.url_for(token), 4.0)
    assert not eof, "przekaznik nie moze rozlaczac odtwarzacza w czasie ponownego laczenia"
    assert len(data) > 100 * TS
    pk = packets(data)
    # wyrownanie TS: kazdy pakiet zaczyna sie od 0x47, takze po zmianie polaczenia
    assert all(p[0] == 0x47 for p in pk)
    real = [p for p in pk if (p[1] & 0x1F, p[2]) != (0x1F, 0xFF)]
    conns = [p[4] for p in real]
    assert {1, 2, 3} <= set(conns), set(conns)
    # kazdy segment zaczyna sie od PAT
    for cid in (1, 2, 3):
        first = next(p for p in real if p[4] == cid)
        assert first[1:3] == b"\x40\x00"
    # w obrebie polaczenia numery rosna bez dziur (dane z bufora, bez gubienia)
    for cid in (1, 2):
        seqs = [int.from_bytes(p[5:9], "big") for p in real if p[4] == cid]
        assert seqs == list(range(seqs[0], seqs[0] + len(seqs)))
    # max_connections=1: nigdy dwa polaczenia naraz do dostawcy
    assert up.max_parallel == 1
    st = r.stats()
    assert st["running"] and st["reconnects_today"] >= 2 and st["last_reconnect_ts"] > 0


def test_dry_buffer_keeps_player_connected_then_gives_up(stop_all):
    up = FakeUpstream([("eof", 200)])        # potem tylko 503
    r = fast_relay(give_up_s=1.5, schedule=(0.2,))
    stop_all.extend([up, r])
    token = r.register(up.url)
    t0 = time.monotonic()
    data, eof = read_stream(r.url_for(token), 8.0)
    elapsed = time.monotonic() - t0
    assert eof and elapsed >= 1.4, elapsed
    pk = packets(data)
    assert all(p[0] == 0x47 for p in pk)
    assert any(p[1:3] == b"\x1f\xff" for p in pk), "w ciszy oczekiwane pakiety NULL (keepalive)"
    assert up.conns >= 3


def test_new_channel_closes_old_upstream_first(stop_all):
    up1 = FakeUpstream([("stream",)])
    up2 = FakeUpstream([("stream",)])
    r = fast_relay()
    stop_all.extend([up1, up2, r])
    t1 = r.register(up1.url)
    t2 = r.register(up2.url)
    d1, _ = read_stream(r.url_for(t1), 0.6)
    d2, _ = read_stream(r.url_for(t2), 0.6)
    assert d1 and d2
    time.sleep(0.3)
    assert up1._active == 0
    # brak odtwarzacza -> po idle_close_s polaczenie do dostawcy jest zwalniane
    deadline = time.monotonic() + 3
    while up2._active and time.monotonic() < deadline:
        time.sleep(0.05)
    assert up2._active == 0
    s = socket.create_connection(("127.0.0.1", r.port), timeout=5)
    s.sendall(b"GET /s/nieznany HTTP/1.0\r\n\r\n")
    assert s.recv(100).startswith(b"HTTP/1.0 404")
    s.close()


# ====================================================================== sekrety i cykl zycia

class _Collect(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.msgs = []

    def emit(self, record):
        self.msgs.append(record.getMessage() + (record.exc_text or ""))


def test_token_mapping_never_logs_url(stop_all):
    h = _Collect()
    base = logging.getLogger("PLMaker")
    base.addHandler(h)
    old = base.level
    base.setLevel(logging.DEBUG)
    try:
        up = FakeUpstream([("redirect",), ("eof", 100), ("refuse",), ("stream",)])
        r = fast_relay()
        stop_all.extend([up, r])
        token = r.register(up.url)
        read_stream(r.url_for(token), 1.5)
        relay.make_relay_ref(LIVE, r)
        st = r.stats()
        r.stop()
    finally:
        base.removeHandler(h)
        base.setLevel(old)
    text = "\n".join(h.msgs)
    assert h.msgs, "oczekiwane wpisy w logu"
    assert TEST_PASS not in text and TEST_USER not in text and "/live/" not in text
    assert "127.0.0.1:%d/live" % up.port not in text
    assert TEST_PASS not in repr(r) and TEST_PASS not in str(st)


def test_module_start_stop_idempotent_and_zap_hook(monkeypatch):
    import sys
    import types

    class Ref(object):
        def __init__(self, s):
            self.s = s

        def toString(self):
            return self.s

    fake_enigma = types.ModuleType("enigma")
    fake_enigma.eServiceReference = Ref
    monkeypatch.setitem(sys.modules, "enigma", fake_enigma)

    class Nav(object):
        def __init__(self):
            self.played = []

        def playService(self, ref, checkParentalControl=True, forceRestart=False):
            self.played.append(ref.toString())

    nav = Nav()
    session = types.SimpleNamespace(nav=nav)
    try:
        r = relay.start(port=0, session=session)
        assert r is not None and relay.start(port=0, session=session) is r
        assert relay.install_zap_hook(session)
        nav.playService(Ref(LIVE))
        nav.playService(Ref("1:0:19:1:1:1:C00000:0:0:0:"), forceRestart=True)
        assert "127.0.0.1%3a" in nav.played[0] and nav.played[0].endswith(":TVP 1 HD")
        assert nav.played[1] == "1:0:19:1:1:1:C00000:0:0:0:"
        assert relay.stats()["running"] is True
    finally:
        relay.stop()
        relay.stop()
    assert "playService" not in vars(nav)
    nav.playService(Ref(LIVE))
    assert nav.played[-1] == LIVE
    st = relay.stats()
    assert st["running"] is False and st["client_connected"] is False
    assert relay.make_relay_ref(LIVE) == LIVE
    # zadnych watkow przekaznika po stop()
    time.sleep(0.6)
    assert not [t for t in threading.enumerate() if t.name == "PLMakerRelay"]
