# -*- coding: utf-8 -*-
# PLMaker - EKSPERYMENTALNE: lokalny przekaznik strumienia z buforem w RAM (GPL-2.0-or-later)
# Copyright (C) 2026 Grabowski98
"""Przekaznik HTTP na 127.0.0.1: odtwarzacz otwiera http://127.0.0.1:<port>/s/<token>, przekaznik trzyma
JEDNO polaczenie do serwera dostawcy (max_connections=1) i bufor pierscieniowy w RAM. Gdy serwer
dostawcy przycina sie (brak danych 8 s) albo zamyka polaczenie, przekaznik laczy sie ponownie wg
harmonogramu (3, 6, 10, 15, 20 s...), a odtwarzacz w tym czasie dostaje dane z bufora. Pusty bufor =
cisza na gniezdzie (opcjonalnie pakiety TS NULL), a nie zamkniecie - odtwarzacz po prostu czeka.
Po 90 s bez dostawcy przekaznik zamyka klienta.

Watki (bez Twisted i bez notifierow fd) - bezpieczne przy zamykaniu Enigmy: stop() zamyka gniazda,
watki sa daemon i koncza sie same w ciagu ~1 s. Adres dostawcy (z loginem i haslem) jest tylko w
pamieci: nigdy nie trafia do logu, do statystyk ani do referencji uslugi - tam jest wylacznie token.
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import os
import socket
import threading
import time
from typing import Optional
from urllib.parse import unquote, urljoin, urlsplit

from . import log

LOG = log.get_logger(__name__)

DEFAULT_PORT = 8765
DEFAULT_BUFFER_MB = 24
DEFAULT_PREFILL_S = 4.0
DEFAULT_RESUME_S = 8.0            # po wyschnieciu bufora: ile zebrac zanim znowu podamy odtwarzaczowi
DEFAULT_STALL_S = 8.0
DEFAULT_GIVE_UP_S = 90.0
DEFAULT_IDLE_CLOSE_S = 6.0        # klient odszedl -> po tylu s zamykamy dostawce (zwalniamy max_conn=1)
PREEMPT_HOLD_S = 30.0             # po "Tak" (film/archiwum zamiast nagrania) rejestrator tyle s nie bierze przekaznika
DRY_S = 2.0                       # tyle s bez danych od dostawcy przy pustym buforze = "wysechl"
RECONNECT_SCHEDULE = (3.0, 6.0, 10.0, 15.0, 20.0)
DEFAULT_UA = "VLC/3.0.21 LibVLC/3.0.21"
FALLBACK_BPS = 6_000_000 // 8     # 6 Mbit/s zanim zmierzymy prawdziwa przeplywnosc
# Bufor jako zapas (B7, test na dekoderze 01.12.2026): odtwarzacz nie zabiera wszystkiego od razu do buforow
# gniazd, tylko dostaje dane w tempie dostawcy - w pierscieniu zostaje ok. prefill_s sekund zapasu na awarie.
START_BURST_S = 1.6               # po zebraniu prefill: tyle sekund od razu (odtwarzacz szybko rusza)
BURST_SHARE = 0.4                 # ...ale najwyzej taka czesc prefill (reszta to zapas: 2.4 s przy 4 s)
FREE_RUN_FACTOR = 2.0             # zapas ponad 2x prefill (np. za niski pomiar przeplywnosci): bez limitu
BUCKET_S = 0.5                    # pojemnosc "wiadra" tempa (s danych)
MIN_SEND = 16 * 1024              # mniejsze porcje tylko gdy wiecej nie ma (malo wywolan = malo CPU)
PACE_WAIT_S = 0.1
# B7 (ponowny test 01.12.2026: zapas 0.6-1.4 s zamiast ~2.4 s): tempo liczone z szybkiej sredniej przeplywnosci
# (skacze przy porcjach dostawcy) i bez sily "w gore" ponizej celu - zapas bladzil i osiadal przy dnie.
# Teraz: wolna srednia przeplywnosci bez pierwszych sekund po polaczeniu (tam dostawca oddaje zalegle dane -
# te maja zostac w pierscieniu jako zapas) i lagodne sprzezenie zwrotne do celu.
RATE_TAU_S = 10.0                 # stala czasowa wolnej sredniej
RATE_SKIP_S = 2.0                 # po (ponownym) polaczeniu: tyle s pomiaru pomijamy w wolnej sredniej
PACE_GAIN = 0.5                   # tempo = przeplyw * (1 + GAIN * (zapas - cel) / cel) ...
PACE_MIN = 0.95                   # ...ale ponizej celu najwyzej 5% wolniej (odtwarzacz nie glodzi)
PACE_MAX = 1.3                    # i powyzej celu najwyzej 1.3x szybciej

RELAY_TYPES = (4097, 5001, 5002)
TS = 188
SYNC = 0x47
RECV_CHUNK = 64 * 1024
SEND_CHUNK = 256 * 1024
PAT_SCAN_BYTES = 512 * 1024
NULL_PACKET = bytes([0x47, 0x1F, 0xFF, 0x10]) + b"\xff" * (TS - 4)
_VOD_HINTS = ("/movie/", "/movies/", "/series/", "/timeshift/", "timeshift.php", ".m3u8", ".m3u",
              ".mp4", ".mkv", ".avi", ".mov", ".m4v", ".wmv", ".flv", ".webm", ".mpg", ".mpeg")


# ====================================================================== czyste funkcje

def reconnect_delay(attempt: int, schedule=RECONNECT_SCHEDULE) -> float:
    """Opoznienie przed proba nr `attempt` (0 = pierwsza po zerwaniu): 3, 6, 10, 15, 20, 20, ..."""
    sched = tuple(schedule) or RECONNECT_SCHEDULE
    if attempt < 0:
        attempt = 0
    return float(sched[min(attempt, len(sched) - 1)])


def find_ts_start(buf, prefer_pat: bool = True, start: int = 0) -> int:
    """Przesuniecie poczatku pakietu TS w `buf` (3 kolejne bajty 0x47 co 188 B). Z prefer_pat - od
    pierwszego pakietu PAT (PID 0 z PUSI), gdy jest. -1 gdy brak synchronizacji."""
    n = len(buf)
    sync = -1
    i = buf.find(b"\x47", start) if n else -1
    while 0 <= i < start + TS and i + 2 * TS < n:
        if buf[i + TS] == SYNC and buf[i + 2 * TS] == SYNC:
            sync = i
            break
        i = buf.find(b"\x47", i + 1)
    if sync < 0 or not prefer_pat:
        return sync
    j = sync
    while True:
        j = buf.find(b"\x47\x40\x00", j)
        if j < 0 or j + TS > n:
            return sync
        if (j - sync) % TS == 0:
            return j
        j += 1


def is_relay_url(url: str, port: Optional[int] = None) -> bool:
    try:
        p = urlsplit(url)
    except ValueError:
        return False
    return p.hostname == "127.0.0.1" and p.path.startswith("/s/") and (port is None or p.port == port)


def relay_candidate(url: str) -> bool:
    """Tylko kanaly na zywo po http(s) w MPEG-TS (bez HLS, VOD, catch-up - te potrzebuja Range/seek)."""
    low = (url or "").lower().split("#", 1)[0]
    if not (low.startswith("http://") or low.startswith("https://")):
        return False
    if is_relay_url(low):
        return False
    path = low.split("?", 1)[0]
    return not any(h in path for h in _VOD_HINTS)


def _encode_ref_field(url: str) -> str:
    return url.replace("%", "%25").replace(":", "%3a")


def _split_ua(url: str):
    """'http://h/x.ts#User-Agent=abc' (konwencja Enigmy) -> (url, {'User-Agent': 'abc'})."""
    headers = {}
    if "#" in url:
        url, _, extra = url.partition("#")
        for item in extra.split("&"):
            k, sep, v = item.partition("=")
            if sep and k.strip():
                headers[k.strip()] = v
    return url, headers


def stream_key(url: str):
    """Klucz kanalu z adresu (host, numer strumienia) - ten sam kanal z bukietu i z rejestratora (B13), nawet gdy
    adresy roznia sie rozszerzeniem albo parametrami. Bez numeru: (host, sciezka)."""
    try:
        p = urlsplit(_split_ua(str(url or ""))[0])
        host = (p.hostname or "").lower()
    except ValueError:
        return None
    last = p.path.rstrip("/").rsplit("/", 1)[-1].split(".", 1)[0]
    return (host, last if last.isdigit() else p.path)


def same_stream(url_a: str, url_b: str) -> bool:
    """Ten sam kanal: ten sam klucz albo ten sam numer strumienia (inny host tego samego dostawcy)."""
    ka, kb = stream_key(url_a), stream_key(url_b)
    if ka is None or kb is None:
        return False
    return ka == kb or (ka[1] == kb[1] and isinstance(ka[1], str) and ka[1].isdigit())


class RateMeter(object):
    """Przeplywnosc dostawcy (B/s): szybka srednia (start, prefill) i wolna (tempo, statystyki). Czas z zewnatrz
    (testy: sztuczny zegar)."""

    def __init__(self, now):
        self.fast = 0.0
        self.slow = 0.0
        self.samples = 0
        self.restart(now)

    def restart(self, now):
        """Nowe polaczenie: okno od zera, pierwsze RATE_SKIP_S s (zalegle dane dostawcy) poza wolna srednia."""
        self._bytes = 0
        self._t0 = now
        self._skip_until = now + RATE_SKIP_S

    def add(self, n, now):
        self._bytes += n
        dt = now - self._t0
        if dt < 1.0:
            return
        inst = self._bytes / dt
        self.fast = inst if self.fast <= 0 else self.fast * 0.7 + inst * 0.3
        if now >= self._skip_until or self.slow <= 0:
            self.samples += 1
            alpha = max(min(1.0, dt / RATE_TAU_S), 1.0 / self.samples)
            self.slow = inst if self.slow <= 0 else self.slow + alpha * (inst - self.slow)
        self._bytes = 0
        self._t0 = now

    def rate(self) -> float:
        """Tempo wysylki i statystyki: wolna srednia, a zanim jest - szybka, a zanim jest - FALLBACK_BPS."""
        for v in (self.slow, self.fast):
            if v > 1000:
                return v
        return float(FALLBACK_BPS)

    def start_rate(self) -> float:
        return self.fast if self.fast > 1000 else self.rate()


class Pacer(object):
    """Tempo wysylki do odtwarzacza (B7). Po zebraniu prefill_s: od razu burst_s (obraz rusza), w pierscieniu
    zostaje reserve_s = prefill_s - burst_s jako zapas na przyciecia dostawcy. Potem dane ida w tempie
    dostawcy z lagodnym sprzezeniem do celu: ponizej - do 5% wolniej (zapas odbudowuje sie glownie z danych
    oddawanych przez dostawce po przycieciu), powyzej - do 1.3x szybciej. Czysta logika - czas z zewnatrz."""

    def __init__(self, prefill_s):
        self.prefill_s = max(0.0, float(prefill_s))
        self.burst_s = min(START_BURST_S, BURST_SHARE * self.prefill_s)
        self.reserve_s = max(0.0, self.prefill_s - self.burst_s)
        self.tokens = 0.0
        self.t = None

    def start(self, now, rate):
        self.tokens = self.burst_s * rate
        self.t = now

    def gain(self, avail, rate) -> float:
        target = self.reserve_s * rate
        if target <= 0:
            return PACE_MAX
        g = 1.0 + PACE_GAIN * (avail - target) / target
        return min(PACE_MAX, max(PACE_MIN, g))

    def allow(self, now, avail, rate, dead=False) -> int:
        """Ile bajtow mozna wyslac teraz (0 = poczekaj wait_s())."""
        if self.t is None:
            self.t = now
        g = self.gain(avail, rate)
        cap = max(BUCKET_S * rate, float(MIN_SEND))
        self.tokens = min(self.tokens + max(0.0, now - self.t) * rate * g, max(self.tokens, cap))
        self.t = now
        if dead or avail > FREE_RUN_FACTOR * max(self.prefill_s, 1.0) * rate:
            self.tokens = max(self.tokens, float(avail))      # koniec strumienia / za duze opoznienie
        n = min(avail, int(self.tokens), SEND_CHUNK)
        return n if n >= min(MIN_SEND, avail) else 0

    def sent(self, n):
        self.tokens -= n

    def wait_s(self, avail, rate) -> float:
        need = min(MIN_SEND, avail) - self.tokens
        return min(PACE_WAIT_S, max(0.01, need / max(1.0, rate * self.gain(avail, rate))))


# ====================================================================== bufor

class _Client(object):
    def __init__(self, sock, start_pos):
        self.sock = sock
        self.pos = start_pos
        self.alive = True
        self.dropped = 0


class _Sink(object):
    """Drugi odbiorca pierscienia (B13): zapis nagrania z tego samego polaczenia do dostawcy."""

    def __init__(self, start_pos):
        self.pos = start_pos
        self.alive = True
        self.dropped = 0


class _Session(object):
    """Jedno polaczenie do dostawcy + bufor pierscieniowy + co najwyzej jeden klient."""

    def __init__(self, relay, token, url):
        self.relay = relay
        self.token = token
        self.url = url
        self.ring = relay._ring
        self.mv = relay._ring_mv
        self.cap = len(self.ring)
        self.cond = threading.Condition()
        self.w = 0                 # pozycja zapisu (bezwzgledna)
        self.committed = 0         # do tej pozycji wolno czytac (granica pakietu TS)
        self.seg_start = 0
        self.ts_mode = None        # None = jeszcze nie wiadomo, True/False
        self.client = None
        self.sinks = []            # B13: nagrania z tego polaczenia (bez drugiego polaczenia do dostawcy)
        self.stopped = False
        self.dead = False
        self.sock = None
        self.last_data = time.monotonic()
        self.idle_since = time.monotonic()
        self.meter = RateMeter(time.monotonic())
        self.thread = threading.Thread(target=self._run, name="PLMakerRelayUp", daemon=True)

    # ------------------------------------------------------------ pomocnicze
    @property
    def bps(self) -> float:
        return self.meter.fast

    def rate(self) -> float:
        return self.meter.rate()

    def _account(self, n):
        now = time.monotonic()
        self.last_data = now
        self.meter.add(n, now)

    def _guard(self, upto):
        """Pod zamkiem: klient i nagrania nie moga czytac obszaru, ktory zaraz nadpiszemy (do pozycji `upto`)."""
        floor = upto - self.cap
        if self.ts_mode:
            floor = -(-floor // TS) * TS
        for r in [self.client] + self.sinks:
            if r is not None and r.pos < floor:
                r.dropped += floor - r.pos
                r.pos = floor

    def has_sinks(self) -> bool:
        return any(k.alive for k in self.sinks)

    def _commit(self):
        if self.ts_mode:
            self.committed = self.seg_start + ((self.w - self.seg_start) // TS) * TS
        else:
            self.committed = self.w

    def _append(self, data):
        """Kopia (tylko poczatek segmentu, maly bufor) z obsluga zawiniecia pierscienia."""
        mv = memoryview(data)
        while len(mv):
            with self.cond:
                n = min(len(mv), RECV_CHUNK)
                self._guard(self.w + n)
            phys = self.w % self.cap
            n = min(n, self.cap - phys)
            self.mv[phys:phys + n] = mv[:n]
            mv = mv[n:]
            with self.cond:
                self.w += n
                self._commit()
                self.cond.notify_all()

    # ------------------------------------------------------------ HTTP do dostawcy
    def _open(self):
        url, extra = _split_ua(self.url)
        headers = {"User-Agent": self.relay.user_agent, "Accept": "*/*", "Icy-MetaData": "0"}
        headers.update(extra)
        for _hop in range(6):
            p = urlsplit(url)
            host = p.hostname or ""
            secure = p.scheme == "https"
            port = p.port or (443 if secure else 80)
            sock = socket.create_connection((host, port), timeout=self.relay.connect_timeout)
            try:
                if secure:
                    import ssl
                    ctx = ssl.create_default_context()
                    if not self.relay.verify_ssl:
                        ctx.check_hostname = False
                        ctx.verify_mode = ssl.CERT_NONE
                    sock = ctx.wrap_socket(sock, server_hostname=host)
                path = (p.path or "/") + ("?" + p.query if p.query else "")
                hostport = host if p.port is None else "%s:%d" % (host, p.port)
                lines = ["GET %s HTTP/1.0" % path, "Host: %s" % hostport, "Connection: close"]
                lines += ["%s: %s" % kv for kv in headers.items()]
                sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace"))
                head = bytearray()
                while b"\r\n\r\n" not in head:
                    if self.stopped:
                        raise OSError("stopped")
                    chunk = sock.recv(4096)
                    if not chunk:
                        raise OSError("EOF w naglowkach")
                    head += chunk
                    if len(head) > 65536:
                        raise OSError("za dlugie naglowki")
                raw, _, body = bytes(head).partition(b"\r\n\r\n")
                hlines = raw.decode("latin-1", "replace").split("\r\n")
                parts = hlines[0].split(None, 2)
                code = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
                hdr = {}
                for ln in hlines[1:]:
                    k, sep, v = ln.partition(":")
                    if sep:
                        hdr[k.strip().lower()] = v.strip()
                if code in (301, 302, 303, 307, 308) and hdr.get("location"):
                    sock.close()
                    url = urljoin(url, hdr["location"])
                    continue
                if code not in (200, 206):
                    raise OSError("HTTP %d" % code)
                return sock, body
            except BaseException:
                try:
                    sock.close()
                except OSError:
                    pass
                raise
        raise OSError("za duzo przekierowan")

    # ------------------------------------------------------------ watek dostawcy
    def _run(self):
        attempt = 0
        outage_t0 = None
        while not self.stopped:
            if outage_t0 is not None:
                delay = reconnect_delay(attempt, self.relay.schedule)
                attempt += 1
                end = time.monotonic() + delay
                while not self.stopped and time.monotonic() < end:
                    if time.monotonic() - outage_t0 >= self.relay.give_up_s:
                        break
                    time.sleep(min(0.2, max(0.01, end - time.monotonic())))
                if self.stopped:
                    break
                if time.monotonic() - outage_t0 >= self.relay.give_up_s:
                    LOG.warning("Przekaznik [%s]: brak dostawcy od %.0f s - koniec", self.token,
                                time.monotonic() - outage_t0)
                    break
            try:
                sock, first = self._open()
            except Exception as e:  # noqa: BLE001
                # komunikat moze zawierac adres - logujemy tylko typ bledu
                LOG.info("Przekaznik [%s]: polaczenie nieudane (%s)", self.token, type(e).__name__)
                if outage_t0 is None:
                    outage_t0 = time.monotonic()
                continue
            if outage_t0 is not None:
                self.relay._note_reconnect()
                LOG.info("Przekaznik [%s]: polaczenie wznowione po %.0f s", self.token,
                         max(0.0, time.monotonic() - outage_t0))
            self.sock = sock
            got = self._pump(sock, first)
            self.sock = None
            try:
                sock.close()
            except OSError:
                pass
            if self.stopped:
                break
            if got:
                attempt = 0
                outage_t0 = self.last_data
            elif outage_t0 is None:
                outage_t0 = time.monotonic()
            LOG.info("Przekaznik [%s]: dostawca zerwal/przycial strumien - ponawiam", self.token)
        with self.cond:
            self.dead = True
            self.cond.notify_all()

    def _pump(self, sock, first) -> bool:
        """Czyta do EOF/zastoju. True gdy przyszly jakiekolwiek dane."""
        relay = self.relay
        got = False
        # nowy segment: odrzucamy niepelny pakiet z konca poprzedniego
        with self.cond:
            self.w = self.committed
            self.seg_start = self.w
        self.meter.restart(time.monotonic())
        scratch = bytearray(first)
        aligned = False
        if scratch:
            self._account(len(scratch))
            got = True
        sock.settimeout(0.5)
        last = time.monotonic()
        tmp = bytearray(RECV_CHUNK)
        tmv = memoryview(tmp)
        while not self.stopped:
            if not aligned:
                aligned = self._try_align(scratch, final=False)
                if aligned:
                    scratch = None
                    continue
                try:
                    n = sock.recv_into(tmv)
                except socket.timeout:
                    n = -1
                except OSError:
                    break
                if n == 0:
                    if scratch:
                        self._try_align(scratch, final=True)
                    break
                if n > 0:
                    scratch += tmv[:n]
                    self._account(n)
                    got = True
                    last = time.monotonic()
                elif time.monotonic() - last >= relay.stall_s:
                    break
                continue
            # wyrownane: recv_into prosto do pierscienia
            phys = self.w % self.cap
            room = min(RECV_CHUNK, self.cap - phys)
            with self.cond:
                self._guard(self.w + room)
            try:
                n = sock.recv_into(self.mv[phys:phys + room])
            except socket.timeout:
                if time.monotonic() - last >= relay.stall_s:
                    break
                continue
            except OSError:
                break
            if n == 0:
                break
            self._account(n)
            got = True
            last = time.monotonic()
            with self.cond:
                self.w += n
                self._commit()
                self.cond.notify_all()
        return got

    def _try_align(self, scratch, final) -> bool:
        if not scratch:
            return False
        if self.ts_mode is False:
            self._append(scratch)
            return True
        limit = PAT_SCAN_BYTES if self.relay.align_pat else 4 * TS
        if len(scratch) < 3 * TS and not final:
            return False
        off = find_ts_start(scratch, prefer_pat=False)
        if off < 0:
            if len(scratch) >= 8 * TS or final:
                if self.ts_mode is None:
                    LOG.info("Przekaznik [%s]: strumien nie wyglada na MPEG-TS - bez wyrownania", self.token)
                    self.ts_mode = False
                    self._append(scratch)
                    return True
                if not final:   # TS, ale smieci na poczatku - odrzuc i szukaj dalej
                    del scratch[:len(scratch) - 3 * TS]
            return False
        if self.relay.align_pat:
            pat = find_ts_start(scratch, prefer_pat=True, start=off)
            if pat == off and scratch[off + 1:off + 3] != b"\x40\x00" and len(scratch) < limit and not final:
                return False     # czekamy na PAT
            off = pat
        self.ts_mode = True
        end = off + ((len(scratch) - off) // TS) * TS
        rest = scratch[end:]
        self._append(memoryview(scratch)[off:end])
        if rest:
            self._append(rest)     # niepelny pakiet; _commit() trzyma committed na granicy
        return True

    def close_upstream(self):
        self.stopped = True
        s = self.sock
        if s is not None:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        with self.cond:
            self.cond.notify_all()

    # ------------------------------------------------------------ klient (odtwarzacz)
    def serve_client(self, sock):
        relay = self.relay
        with self.cond:
            old = self.client
            if old is not None:
                old.alive = False
            start = max(0, self.committed - self.cap + RECV_CHUNK + 2 * TS)
            if old is not None:
                start = max(start, old.pos)      # ponowne otwarcie tego samego kanalu: od miejsca w buforze
            else:
                # dolaczenie do trwajacego polaczenia (np. nagrywanie, B13): od prefill przed koncem, nie od
                # najstarszych danych w pierscieniu (24 MB = pol minuty opoznienia)
                start = max(start, self.committed - int(relay.prefill_s * self.meter.start_rate()) - 2 * TS)
            if self.ts_mode:
                start = -(-start // TS) * TS
            client = _Client(sock, start)
            self.client = client
            self.cond.notify_all()
        if old is not None:
            _close_sock(old.sock)
        try:
            sock.sendall(b"HTTP/1.0 200 OK\r\nContent-Type: video/mp2t\r\nConnection: close\r\n"
                         b"Cache-Control: no-cache\r\n\r\n")
            sock.settimeout(1.0)
            need = relay.prefill_s
            wait_t0 = time.monotonic()
            last_send = time.monotonic()
            pacer = Pacer(relay.prefill_s)    # tempo wysylki (B7)
            while client.alive and not relay._stopping:
                with self.cond:
                    avail = self.committed - client.pos
                    if need is not None:
                        enough = avail >= need * self.meter.start_rate()
                        late = avail > 0 and time.monotonic() - wait_t0 >= need + 2
                        if not (enough or late or (self.dead and avail > 0)):
                            if self.dead:
                                break
                            self.cond.wait(0.25)
                            chunk = None
                        else:
                            need = None
                            # poczatkowa porcja: odtwarzacz rusza od razu, a reszta zebranego zapasu zostaje
                            pacer.start(time.monotonic(), self.rate())
                            continue
                    elif avail <= 0:
                        if self.dead:
                            break
                        self.cond.wait(0.5)
                        chunk = None
                        if (self.committed - client.pos <= 0 and
                                time.monotonic() - self.last_data >= DRY_S):
                            # bufor wysechl przy awarii dostawcy: cisza (+NULL keepalive), potem
                            # zbieramy zapas resume_s zanim znowu podamy dane
                            need = relay.resume_s
                            wait_t0 = time.monotonic()
                    else:
                        rate = self.rate()
                        n = pacer.allow(time.monotonic(), avail, rate, self.dead)
                        if n <= 0:
                            # tempo: czekamy na kolejna porcje (zapas zostaje w pierscieniu)
                            self.cond.wait(pacer.wait_s(avail, rate))
                            chunk = None
                        else:
                            a = client.pos % self.cap
                            b = min(a + n, self.cap)
                            chunk = bytes(self.mv[a:b])
                            client.pos += len(chunk)
                            pacer.sent(len(chunk))
                if not client.alive:
                    break
                if chunk is None:
                    if (relay.null_keepalive_s and self.ts_mode and
                            time.monotonic() - last_send >= relay.null_keepalive_s):
                        _send_all(sock, NULL_PACKET, client)
                        last_send = time.monotonic()
                    continue
                if not _send_all(sock, chunk, client):
                    break
                last_send = time.monotonic()
        except OSError:
            pass
        finally:
            with self.cond:
                if self.client is client:
                    self.client = None
                    self.idle_since = time.monotonic()
            _close_sock(sock)

    # ------------------------------------------------------------ nagrywanie z pierscienia (B13)
    def add_sink(self) -> _Sink:
        with self.cond:
            sink = _Sink(self.committed)
            self.sinks.append(sink)
            return sink

    def remove_sink(self, sink) -> None:
        with self.cond:
            sink.alive = False
            if sink in self.sinks:
                self.sinks.remove(sink)
            if self.client is None:
                self.idle_since = time.monotonic()
            self.cond.notify_all()

    def feed_sink(self, sink, f, stop_ts, cancel, clock=time.time) -> int:
        """Pierscien -> plik az do konca okna, anulowania albo konca sesji. Bledy zapisu (dysk) - wyjatek."""
        written = 0
        while sink.alive and not cancel.is_set() and clock() < stop_ts and not self.stopped:
            with self.cond:
                avail = self.committed - sink.pos
                if avail <= 0:
                    if self.dead:
                        break
                    self.cond.wait(0.5)
                    continue
                a = sink.pos % self.cap
                b = min(a + min(avail, SEND_CHUNK), self.cap)
                chunk = bytes(self.mv[a:b])
                sink.pos += len(chunk)
            f.write(chunk)
            written += len(chunk)
        return written


def _has_sinks(sess) -> bool:
    return any(k.alive for k in getattr(sess, "sinks", ()) or ())


def _idle(sess) -> bool:
    """Sesja bez odtwarzacza i bez nagrania (czeka na zamkniecie po idle_close_s)."""
    return sess.client is None and not _has_sinks(sess)


def _send_all(sock, data, client) -> bool:
    mv = memoryview(data)
    while len(mv):
        if not client.alive:
            return False
        try:
            n = sock.send(mv)
        except socket.timeout:
            continue          # odtwarzacz wstrzymany - czekamy, nie gubimy wyrownania TS
        except OSError:
            client.alive = False
            return False
        mv = mv[n:]
    return True


def _close_sock(sock):
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


# ====================================================================== serwer

class Relay(object):
    def __init__(self, port=DEFAULT_PORT, buffer_mb=DEFAULT_BUFFER_MB, prefill_s=DEFAULT_PREFILL_S,
                 resume_s=DEFAULT_RESUME_S, stall_s=DEFAULT_STALL_S, give_up_s=DEFAULT_GIVE_UP_S,
                 schedule=RECONNECT_SCHEDULE, idle_close_s=DEFAULT_IDLE_CLOSE_S, align_pat=True,
                 null_keepalive_s=2.0, user_agent=DEFAULT_UA, verify_ssl=False, connect_timeout=8.0,
                 buffer_bytes=None):
        self.port = int(port)
        self.buffer_bytes = int(buffer_bytes or max(1, float(buffer_mb)) * 1024 * 1024)
        self.prefill_s = float(prefill_s)
        self.resume_s = float(resume_s)
        self.stall_s = float(stall_s)
        self.give_up_s = float(give_up_s)
        self.schedule = tuple(schedule)
        self.idle_close_s = float(idle_close_s)
        self.align_pat = bool(align_pat)
        self.null_keepalive_s = float(null_keepalive_s or 0)
        self.user_agent = user_agent or DEFAULT_UA
        self.verify_ssl = bool(verify_ssl)
        self.connect_timeout = float(connect_timeout)
        self._lock = threading.RLock()
        self._switch = threading.Lock()  # przelaczenia kanalu jedno po drugim (inaczej osierocona sesja)
        self._tokens = {}            # token -> url (tylko pamiec)
        self._fields = {}            # token -> oryginalne pole adresu z referencji (B1: EPG, nagrywanie)
        self._suspended = False      # czuwanie dekodera: bez polaczenia do dostawcy (B10)
        self._closed_in_standby = False
        self._salt = os.urandom(16)
        self._srv = None
        self._thread = None
        self._session = None
        self._stopping = False
        self._ring = None
        self._ring_mv = None
        self._reconnects_day = None
        self._reconnects = 0
        self._last_reconnect_ts = 0.0
        self._preempt_until = 0.0    # B13: nagranie przerwane na zyczenie (film/archiwum) - time.monotonic

    def __repr__(self):
        return "<Relay 127.0.0.1:%d tokens=%d>" % (self.port, len(self._tokens))

    # ------------------------------------------------------------ cykl zycia
    @property
    def running(self) -> bool:
        return self._srv is not None

    def start(self) -> bool:
        with self._lock:
            if self._srv is not None:
                return True
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                if os.name == "posix":
                    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                srv.bind(("127.0.0.1", self.port))
                srv.listen(4)
                srv.settimeout(0.5)
            except OSError as e:
                srv.close()
                LOG.warning("Przekaznik: nie mozna otworzyc portu %d: %s", self.port, e)
                return False
            self.port = srv.getsockname()[1]
            self._stopping = False
            self._srv = srv
            self._thread = threading.Thread(target=self._accept_loop, name="PLMakerRelay", daemon=True)
            self._thread.start()
            LOG.info("Przekaznik: nasluch na 127.0.0.1:%d (bufor %d MB)", self.port,
                     self.buffer_bytes // (1024 * 1024))
            return True

    def stop(self) -> None:
        with self._lock:
            srv, self._srv = self._srv, None
            if srv is None:
                return
            self._stopping = True
            sess, self._session = self._session, None
        _close_sock(srv)
        if sess is not None:
            self._end_session(sess, join_s=1.0)
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(2.0)
        self._thread = None
        self._ring = None
        self._ring_mv = None
        LOG.info("Przekaznik: zatrzymany")

    # ------------------------------------------------------------ tokeny
    def register(self, url: str, field: Optional[str] = None) -> str:
        """URL dostawcy -> token (deterministyczny w obrebie procesu). URL nie jest nigdzie logowany.
        field = pole adresu z referencji uslugi (zakodowane jak w bukiecie) - do odwrocenia referencji."""
        url = str(url)
        token = hmac.new(self._salt, url.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()[:20]
        with self._lock:
            self._tokens[token] = url
            if field:
                self._fields[token] = str(field)
        return token

    def original_field(self, token: str) -> Optional[str]:
        """Token -> pole adresu oryginalnej referencji (zakodowane jak w bukiecie) albo None."""
        with self._lock:
            field = self._fields.get(token)
            if field is None and token in self._tokens:
                field = _encode_ref_field(self._tokens[token])
        return field

    def url_for(self, token: str) -> str:
        return "http://127.0.0.1:%d/s/%s" % (self.port, token)

    def forget(self, token: str) -> None:
        with self._lock:
            self._tokens.pop(token, None)
            self._fields.pop(token, None)

    # ------------------------------------------------------------ czuwanie (B10)
    def suspend(self) -> bool:
        """Wejscie w czuwanie: od razu zamyka polaczenie do dostawcy (konto z 1 polaczeniem - panel zwalnia
        miejsce, zanim dekoder sie wybudzi). Tokeny zostaja: po wybudzeniu ta sama referencja gra dalej."""
        with self._lock:
            sess = self._session
            if sess is not None and _has_sinks(sess):
                # B13: trwa nagrywanie z tego polaczenia - zostaje (Enigma tez nagrywa w czuwaniu)
                LOG.info("Przekaznik [%s]: czuwanie - trwa nagrywanie, polaczenie zostaje", sess.token)
                return False
            self._suspended = True
            self._session = None
            self._closed_in_standby = sess is not None
        if sess is None:
            return False
        LOG.info("Przekaznik [%s]: czuwanie - zamykam polaczenie do dostawcy", sess.token)
        threading.Thread(target=self._end_session, args=(sess,), daemon=True).start()
        return True

    def release_now(self) -> bool:
        """Test predkosci: kanal zatrzymany - od razu zamyka polaczenie do dostawcy (bez czekania idle_close_s;
        konto z 1 polaczeniem odrzuciloby test). Trwa nagrywanie z tego polaczenia (B13) albo brak sesji -> False,
        nic nie zamykamy. Tokeny zostaja (wznowienie kanalu po tescie). Wolac poza watkiem GUI (join do 3 s)."""
        with self._switch:
            with self._lock:
                sess = self._session
                if sess is None or _has_sinks(sess):
                    return False
                self._session = None
            LOG.info("Przekaznik [%s]: zwalniam polaczenie do dostawcy (test predkosci)", sess.token)
            self._end_session(sess)
        return True

    def resume(self) -> bool:
        """Koniec czuwania. True gdy w czuwaniu zamknelismy polaczenie grajacego kanalu (B10: trzeba go wlaczyc
        od nowa - samo wybudzenie zostawialo odtwarzacz na zamknietym gniezdzie)."""
        with self._lock:
            was, self._suspended = self._suspended, False
            closed, self._closed_in_standby = self._closed_in_standby, False
        if was:
            LOG.info("Przekaznik: koniec czuwania%s", " - wlaczam kanal od nowa" if closed else "")
        return bool(was and closed)

    # ------------------------------------------------------------ sesje
    def _ensure_ring(self):
        if self._ring is None or len(self._ring) != self.buffer_bytes:
            self._ring = bytearray(self.buffer_bytes)
            self._ring_mv = memoryview(self._ring)

    def _end_session(self, sess, join_s=3.0):
        sess.close_upstream()
        c = sess.client
        if c is not None:
            c.alive = False
            _close_sock(c.sock)
        if sess.thread.is_alive() and sess.thread is not threading.current_thread():
            sess.thread.join(join_s)

    def _session_for(self, token, for_sink=False, take_idle=False):
        # Szybkie X->Y->Z: bez _switch watek Z mogl utworzyc sesje, gdy Y czekal na zamkniecie X,
        # a potem Y nadpisywal _session - sesja Z zostawala bez nadzoru z jedynym polaczeniem do dostawcy.
        with self._switch:
            return self._session_for_locked(token, for_sink, take_idle)

    def _session_for_locked(self, token, for_sink=False, take_idle=False):
        with self._lock:
            url = self._tokens.get(token)
            if url is None or self._stopping:
                return None
            cur = self._session
            if cur is not None and not cur.dead and (
                    cur.token == token or (_has_sinks(cur) and same_stream(cur.url, url))):
                return cur               # ten sam kanal (B13: takze z innym adresem, gdy nagrywa z niego rejestrator)
            if for_sink and cur is not None and not cur.dead and not (take_idle and _idle(cur)):
                # nagranie nie zamyka zywej sesji innego kanalu (wyscig: tee_download czekal na _switch, a w tym
                # czasie uzytkownik potwierdzil zmiane kanalu - nowy kanal dostawal EOF)
                return None
            if not for_sink:
                if self._suspended and _standby_active():
                    return None          # czuwanie: odtwarzacz nie powinien grac - nie zajmujemy konta
                self._suspended = False
            self._session = None
        if cur is not None:
            # nowy kanal = najpierw zamykamy stare polaczenie do dostawcy (max_connections=1)
            self._end_session(cur)
        with self._lock:
            if self._stopping:
                return None
            self._ensure_ring()
            sess = _Session(self, token, url)
            self._session = sess
        LOG.info("Przekaznik [%s]: start kanalu", token)
        sess.thread.start()
        return sess

    def _note_reconnect(self):
        today = datetime.date.today()
        with self._lock:
            if self._reconnects_day != today:
                self._reconnects_day = today
                self._reconnects = 0
            self._reconnects += 1
            self._last_reconnect_ts = time.time()

    # ------------------------------------------------------------ nagrywanie przez przekaznik (B13)
    def recording_url(self) -> Optional[str]:
        """Adres kanalu, z ktorego teraz nagrywa rejestrator (drugi odbiorca pierscienia), albo None. Sekrety -
        nie logowac."""
        sess = self._session
        if sess is None or sess.dead or not _has_sinks(sess):
            return None
        return sess.url

    def _preempt_hold(self) -> bool:
        return time.monotonic() < self._preempt_until

    def preempt_recording(self) -> bool:
        """B13: uzytkownik potwierdzil film/archiwum/kanal spoza przekaznika w trakcie nagrywania (konto z 1
        polaczeniem) - zamykamy sesje nagrania, zeby zwolnic polaczenie u dostawcy. Watek GUI: bez _switch
        (inny watek moze go trzymac do 3 s), zamkniecie w tle. True gdy cos przerwano."""
        with self._lock:
            sess = self._session
            if sess is None or not _has_sinks(sess):
                return False
            sess.preempted = True
            self._session = None
            self._preempt_until = time.monotonic() + PREEMPT_HOLD_S
        LOG.info("Przekaznik [%s]: nagrywanie przerwane na zyczenie - zwalniam polaczenie", sess.token)
        threading.Thread(target=self._end_session, args=(sess,), daemon=True).start()
        return True

    def tee_token(self, sid, url: str, take_idle=False) -> Optional[str]:
        """Rejestrator: token do nagrywania kanalu `sid` z pierscienia albo None (przekaznikiem gra inny kanal -
        wtedy wlasne polaczenie albo czekanie, jak dotad). Nic nie gra przez przekaznik -> nagrywanie i tak przez
        przekaznik: gdy potem wlaczysz ten kanal, odtwarzacz dolaczy do tego samego polaczenia.
        take_idle (konto z 1 polaczeniem): sesja innego kanalu bez odtwarzacza i bez nagrania (za chwile
        zamykana) nie blokuje - nagranie ja przejmie. Wywolanie z watku GUI - nic tu nie zamykamy."""
        if not self.running or self._stopping or self._preempt_hold():
            return None
        sess = self._session
        if sess is not None and not sess.dead:
            key = stream_key(sess.url)
            if key is not None and key[1] == str(sid):
                return sess.token
            return self.register(url) if take_idle and _idle(sess) else None
        return self.register(url)

    def _tee_session(self, token, take_idle=False):
        """(sesja albo None, czy inny kanal zajal przekaznik)."""
        with self._lock:
            url = self._tokens.get(token)
            if url is None or self._stopping or self._preempt_hold():
                return None, True
            cur = self._session
            if cur is not None and not cur.dead:
                if cur.token == token or same_stream(cur.url, url):
                    return cur, False
                if not (take_idle and _idle(cur)):
                    return None, True
        sess = self._session_for(token, for_sink=True, take_idle=take_idle)
        return sess, sess is None

    def tee_download(self, token, path, stop_ts, cancel, clock=time.time, fallback=None, take_idle=False) -> int:
        """B13: nagrywanie z pierscienia przekaznika (drugi odbiorca) - bez drugiego polaczenia do dostawcy.
        Konczy sie z koncem okna albo gdy przekaznik zajmie inny kanal (konto z 1 polaczeniem: nagranie
        przerwane, rejestrator sprobuje znowu). fallback(path, stop_ts, cancel) -> bajty: dalszy zapis wlasnym
        polaczeniem (konto z wieloma polaczeniami). take_idle: tylko przy pierwszym podpieciu (pozniej nowy kanal
        po potwierdzonym zapie, jeszcze bez odtwarzacza, nie moze stracic przekaznika). Zwraca liczbe bajtow."""
        written = 0
        attached = False
        preempted = False
        compat_dir = os.path.dirname(path)
        if compat_dir and not os.path.isdir(compat_dir):
            os.makedirs(compat_dir)
        LOG.info("Przekaznik [%s]: nagrywanie z bufora przekaznika (jedno polaczenie)", token)
        with open(path, "ab") as f:
            while not cancel.is_set() and clock() < stop_ts and not self._stopping:
                sess, taken = self._tee_session(token, take_idle and not attached)
                if sess is None:
                    if taken:
                        preempted = self._preempt_hold()
                        break
                    cancel.wait(1.0)
                    continue
                sink = sess.add_sink()
                attached = True
                try:
                    written += sess.feed_sink(sink, f, stop_ts, cancel, clock)
                finally:
                    sess.remove_sink(sink)
                if getattr(sess, "preempted", False):
                    preempted = True     # uzytkownik wybral film/archiwum - bez nowego polaczenia i bez fallbacku
                    break
                if not (sess.dead or sess.stopped):
                    continue
                cancel.wait(0.5)        # sesja skonczona (zerwanie/rezygnacja) - za chwile nowa albo inny kanal
        if fallback is not None and not preempted and not cancel.is_set() and clock() < stop_ts \
                and not self._stopping:
            LOG.info("Przekaznik [%s]: inny kanal w przekazniku - nagrywanie dalej wlasnym polaczeniem", token)
            return written + int(fallback(path, stop_ts, cancel) or 0)
        if not cancel.is_set() and clock() < stop_ts:
            LOG.info("Przekaznik [%s]: zmiana kanalu - nagrywanie przerwane", token)
        return written

    # ------------------------------------------------------------ HTTP serwer
    def _accept_loop(self):
        srv = self._srv
        while not self._stopping and srv is not None:
            try:
                conn, _addr = srv.accept()
            except socket.timeout:
                self._idle_check()
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), name="PLMakerRelayCli", daemon=True).start()

    def _idle_check(self):
        sess = self._session
        if sess is None or sess.client is not None:
            return
        if not sess.dead and _has_sinks(sess):
            return                       # B13: nagrywanie bez ogladania - polaczenie zostaje
        if sess.dead or time.monotonic() - sess.idle_since >= self.idle_close_s:
            with self._lock:
                if self._session is not sess:
                    return
                self._session = None
            LOG.info("Przekaznik [%s]: brak odtwarzacza - zamykam polaczenie do dostawcy", sess.token)
            threading.Thread(target=self._end_session, args=(sess,), daemon=True).start()

    def _handle(self, conn):
        try:
            conn.settimeout(5.0)
            req = bytearray()
            while b"\r\n\r\n" not in req and b"\n\n" not in req:
                chunk = conn.recv(4096)
                if not chunk:
                    _close_sock(conn)
                    return
                req += chunk
                if len(req) > 16384:
                    break
            first = bytes(req).split(b"\r\n", 1)[0].decode("latin-1", "replace").split()
            method = first[0].upper() if first else ""
            path = first[1] if len(first) > 1 else ""
            token = path.split("?", 1)[0][3:] if path.startswith("/s/") else ""
            if method == "HEAD" and token in self._tokens:
                conn.sendall(b"HTTP/1.0 200 OK\r\nContent-Type: video/mp2t\r\nConnection: close\r\n\r\n")
                _close_sock(conn)
                return
            sess = self._session_for(token) if method == "GET" and token else None
            if sess is None:
                conn.sendall(b"HTTP/1.0 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                _close_sock(conn)
                return
            try:
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            sess.serve_client(conn)
        except OSError:
            _close_sock(conn)
        except Exception:  # noqa: BLE001
            LOG.exception("Przekaznik: blad obslugi klienta")
            _close_sock(conn)

    # ------------------------------------------------------------ statystyki
    def stats(self) -> dict:
        sess = self._session
        today = datetime.date.today()
        with self._lock:
            reconnects = self._reconnects if self._reconnects_day == today else 0
            last_ts = self._last_reconnect_ts
        out = {"running": self.running, "client_connected": False, "buffer_seconds": 0.0,
               "reconnects_today": reconnects, "last_reconnect_ts": last_ts, "upstream_kbps": 0}
        if sess is not None and not sess.stopped:
            with sess.cond:
                c = sess.client
                buffered = max(0, sess.committed - c.pos) if c is not None else 0
            out["client_connected"] = c is not None and c.alive
            out["buffer_seconds"] = round(buffered / sess.rate(), 1)
            out["upstream_kbps"] = int(sess.bps * 8 / 1000)
        return out


# ====================================================================== referencje uslug

def make_relay_ref(service_ref_str, relay: "Optional[Relay]" = None) -> str:
    """'5002:0:1:..:http%3a//h/live/U/P/1.ts:Nazwa' -> '5002:0:1:..:http%3a//127.0.0.1%3a8765/s/<token>:Nazwa'.
    Gdy przekaznik nie dziala albo to nie jest kanal na zywo po http - zwraca wejscie bez zmian."""
    s = service_ref_str if isinstance(service_ref_str, str) else str(service_ref_str or "")
    relay = relay if relay is not None else _relay
    if relay is None or not relay.running:
        return s
    parts = s.split(":")
    if len(parts) < 11:
        return s
    try:
        stype = int(parts[0])
    except ValueError:
        return s
    if stype not in RELAY_TYPES:
        return s
    url = unquote(parts[10])
    if not relay_candidate(url):
        return s
    token = relay.register(url, parts[10])
    parts[10] = _encode_ref_field(relay.url_for(token))
    return ":".join(parts)


def token_of(url: str) -> str:
    """'http://127.0.0.1:8765/s/<token>' -> token ('' gdy to nie adres przekaznika)."""
    if not is_relay_url(url or ""):
        return ""
    return urlsplit(url).path[3:].split("/", 1)[0]


def unrelay_ref(service_ref_str, relay: "Optional[Relay]" = None) -> str:
    """Odwrotnosc make_relay_ref (B1): referencja grana przez przekaznik -> oryginalna referencja z bukietu.
    EPG (EventView), nagrywanie, archiwum, straznik i zrodlo zapasowe widza 'currently playing' z adresem
    127.0.0.1 - bez tego zaden kanal nie bylby rozpoznany jako kanal PLMaker. Nieznany token -> bez zmian."""
    s = service_ref_str if isinstance(service_ref_str, str) else str(service_ref_str or "")
    if "127.0.0.1" not in s:
        return s
    relay = relay if relay is not None else _relay
    if relay is None:
        return s
    parts = s.split(":")
    if len(parts) < 11:
        return s
    token = token_of(unquote(parts[10]))
    field = relay.original_field(token) if token else None
    if not field:
        return s
    parts[10] = field
    return ":".join(parts)


# ====================================================================== zap: podmiana przy przelaczaniu

_hook = None   # (nav, oryginalna playService)


def install_zap_hook(session) -> bool:
    """Opakowuje session.nav.playService: kanaly IPTV na zywo ida przez przekaznik. Idempotentne."""
    global _hook
    nav = getattr(session, "nav", None)
    if nav is None or not hasattr(nav, "playService"):
        return False
    if _hook is not None:
        return _hook[0] is nav
    orig = nav.playService

    def playService(ref, *args, **kw):
        try:
            if ref is not None and _relay is not None and _relay.running:
                s = ref.toString()
                if not _zap_bypass[0] and zap_breaks_recording(s):
                    # B13: konto z 1 polaczeniem, nagrywanie z przekaznika - najpierw pytanie (po zamknieciu
                    # listy kanalow - okno otwarte wewnatrz zap() psuje stos ekranow Enigmy)
                    _ask_zap(session, lambda: _play_confirmed(nav, ref, args, kw))
                    return 0
                new = make_relay_ref(s)
                if new != s:
                    from enigma import eServiceReference
                    ref = eServiceReference(new)
        except Exception:  # noqa: BLE001
            LOG.exception("Przekaznik: podmiana referencji nieudana - gram bez przekaznika")
        return orig(ref, *args, **kw)

    had_own = "playService" in vars(nav)
    nav.playService = playService
    _hook = (nav, orig, playService, had_own)
    return True


ZAP_WARN = ("Trwa nagrywanie – zmiana kanału przerwie nagranie (konto ma 1 połączenie). Kontynuować?")
_zap_bypass = [False]
_zap_pending = [False]


def _max_conn():
    try:
        from . import watchdog
        return watchdog.cached_max_connections()
    except Exception:  # noqa: BLE001
        return None


def zap_breaks_recording(refstr, relay: "Optional[Relay]" = None, max_conn=None) -> bool:
    """B13: wlaczenie `refstr` przerwaloby nagrywanie z przekaznika (konto z 1 polaczeniem, inny strumien
    IPTV - kanal na zywo przez przekaznik albo film/archiwum z wlasnym polaczeniem). DVB i ten sam kanal - nie."""
    r = relay if relay is not None else _relay
    if r is None or not r.running:
        return False
    rec_url = r.recording_url()
    if rec_url is None:
        return False
    if (max_conn if max_conn is not None else _max_conn()) != 1:
        return False
    parts = str(refstr or "").split(":")
    if len(parts) < 11:
        return False
    url = unquote(parts[10])
    if not url.lower().startswith(("http://", "https://")):
        return False
    tok = token_of(url)
    if tok:
        with r._lock:
            url = r._tokens.get(tok, url)
    return not same_stream(url, rec_url)


def _confirm_default(session, text, callback):
    from Screens.MessageBox import MessageBox
    from . import uisafe
    uisafe.open_screen(session, callback, MessageBox, text, MessageBox.TYPE_YESNO, default=False)


def _defer_default(fn):
    from . import uisafe
    uisafe._later(fn, 100)


_confirm = _confirm_default      # testy podmieniaja
_defer = _defer_default


def _ask_zap(session, on_yes) -> None:
    if _zap_pending[0]:
        return                       # pytanie juz na ekranie
    _zap_pending[0] = True

    def answer(yes):
        _zap_pending[0] = False
        if yes:
            LOG.info("Przekaznik: zmiana kanalu w trakcie nagrywania - potwierdzona (nagranie przerwane)")
            on_yes()
        else:
            LOG.info("Przekaznik: zmiana kanalu w trakcie nagrywania - anulowana")

    def ask():
        try:
            _confirm(session, ZAP_WARN, answer)
        except Exception:  # noqa: BLE001 - bez okna: nie blokujemy pilota, przelaczamy
            LOG.exception("Przekaznik: pytanie o zmiane kanalu")
            answer(True)

    try:
        _defer(ask)
    except Exception:  # noqa: BLE001
        _zap_pending[0] = False
        LOG.exception("Przekaznik: pytanie o zmiane kanalu")


def _play_confirmed(nav, ref, args, kw):
    _zap_bypass[0] = True
    try:
        try:
            s = ref.toString()
            r = _relay
            if r is not None and r.running and make_relay_ref(s) == s and zap_breaks_recording(s):
                # film/archiwum/kanal spoza przekaznika: przekaznik nie dostanie zadania, wiec sam nie zamknie
                # sesji nagrania - konto z 1 polaczeniem mialo dwa polaczenia naraz
                r.preempt_recording()
        except Exception:  # noqa: BLE001
            LOG.exception("Przekaznik: przerwanie nagrania po potwierdzeniu")
        nav.playService(ref, *args, **kw)
    except Exception:  # noqa: BLE001
        LOG.exception("Przekaznik: zmiana kanalu po potwierdzeniu")
    finally:
        _zap_bypass[0] = False


def remove_zap_hook() -> None:
    """Zdejmuje hak tylko gdy nikt nie opakowal playService po nas (nie psujemy cudzych hakow)."""
    global _hook
    if _hook is None:
        return
    nav, orig, wrapper, had_own = _hook
    _hook = None
    try:
        if vars(nav).get("playService") is wrapper:
            if had_own:
                nav.playService = orig
            else:
                del nav.playService
    except Exception:  # noqa: BLE001
        pass


# ====================================================================== czuwanie (B10)

def _standby_active() -> bool:
    try:
        import sys
        mod = sys.modules.get("Screens.Standby")
        return bool(mod is not None and getattr(mod, "inStandby", None) is not None)
    except Exception:  # noqa: BLE001
        return False


_standby_hooked = False


def on_standby_enter(*_args) -> None:
    """config.misc.standbyCounter (wejscie w czuwanie): zamknij polaczenie do dostawcy od razu."""
    r = _relay
    if r is None or not r.running:
        return
    try:
        r.suspend()
    except Exception:  # noqa: BLE001
        LOG.exception("Przekaznik: czuwanie")
    try:
        import sys
        mod = sys.modules.get("Screens.Standby")
        inst = getattr(mod, "inStandby", None) if mod is not None else None
        if inst is not None and on_standby_leave not in inst.onClose:
            inst.onClose.append(on_standby_leave)
    except Exception:  # noqa: BLE001
        pass


def on_standby_leave(*_args) -> None:
    global _wake
    r = _relay
    if r is None:
        return
    try:
        closed = r.resume()
    except Exception:  # noqa: BLE001
        LOG.exception("Przekaznik: koniec czuwania")
        return
    if closed and _session_obj is not None:
        if _wake is not None:
            _wake.cancel()
        _wake = WakeRezap(r, _session_obj)
        _wake.start()


# B10 (ponowny test 01.12.2026): po wybudzeniu czarny ekran ~114 s - odtwarzacz zostawal na gniezdzie zamknietym
# w czuwaniu, a straznik czekal relay_give_up_s + 15 s. Teraz przekaznik sam wlacza biezacy kanal od nowa: najpierw
# daje Enigmie WAKE_FIRST_S na wlasne wlaczenie (gdy obraz idzie - nic nie robimy), potem przy koncie z 1
# polaczeniem pyta panel o active_cons co WAKE_POLL_S (najdluzej WAKE_MAX_WAIT_S, potem i tak), i jeden raz
# playService(forceRestart). W tym czasie straznik nie restartuje (wake_pending()).
WAKE_FIRST_S = 3
WAKE_POLL_S = 4
WAKE_MAX_WAIT_S = 30
WAKE_HEALTHY_DATA_S = 3.0

_session_obj = None
_wake = None


def wake_pending() -> bool:
    """Straznik: trwa ponowne wlaczanie kanalu po wybudzeniu - bez wlasnych prob (bez wyscigu)."""
    w = _wake
    return w is not None and w.active


class WakeRezap(object):
    """Jedno ponowne wlaczenie kanalu po wybudzeniu z czuwania (B10). Watek GUI (eTimer); czas, timery,
    sprawdzanie polaczen i ostatni kanal - wstrzykiwane (testy)."""

    def __init__(self, relay, session, clock=time.monotonic, timer_factory=None, max_conn_getter=None,
                 cons_check=None, last_service_getter=None, data_clock=time.monotonic):
        self.relay = relay
        self.session = session
        self.clock = clock
        self.data_clock = data_clock
        from . import compat
        self._compat = compat
        self.timer = (timer_factory or compat.new_timer)(self._tick)
        self._max_conn_getter = max_conn_getter or _max_conn
        self._cons_check = cons_check if cons_check is not None else _cons_default
        self._last_service = last_service_getter or _last_service_default
        self.active = False
        self.t0 = 0.0
        self._gen = 0
        self.played = False

    def start(self):
        self.active = True
        self.t0 = self.clock()
        LOG.info("Przekaznik: wybudzenie - sprawdzam obraz za %d s", WAKE_FIRST_S)
        self.timer.start(WAKE_FIRST_S * 1000, True)

    def cancel(self):
        self.active = False
        self._gen += 1
        try:
            self.timer.stop()
        except Exception:  # noqa: BLE001
            pass

    def _finish(self, why):
        if self.active:
            LOG.info("Przekaznik: wybudzenie - %s", why)
        self.cancel()

    def _healthy(self) -> bool:
        """Odtwarzacz podlaczony do przekaznika i dane od dostawcy plyna = Enigma sama wlaczyla kanal."""
        sess = self.relay._session
        if sess is None or sess.dead or sess.stopped:
            return False
        c = sess.client
        return c is not None and c.alive and self.data_clock() - sess.last_data < WAKE_HEALTHY_DATA_S

    def _tick(self):
        try:
            self._step()
        except Exception:  # noqa: BLE001 - wyjatek w eTimer = BSOD
            LOG.exception("Przekaznik: wybudzenie")
            self.cancel()

    def _step(self):
        if not self.active:
            return
        if self._compat.is_shutting_down() or _standby_active() or not self.relay.running:
            self._finish("przerwane (czuwanie/zamykanie)")
            return
        if self._healthy():
            self._finish("obraz wrocil bez ponownego wlaczania")
            return
        waited = self.clock() - self.t0
        try:
            maxc = self._max_conn_getter()
        except Exception:  # noqa: BLE001
            maxc = None
        if maxc == 1 and self._cons_check and waited < WAKE_MAX_WAIT_S:
            self._gen += 1
            gen = self._gen
            # zabezpieczenie: brak odpowiedzi panelu -> kolejne pytanie po WAKE_POLL_S (a po limicie - i tak)
            self.timer.start(WAKE_POLL_S * 1000, True)
            self._compat.run_in_thread(self._cons_check, on_done=lambda r, g=gen: self._onCons(g, r),
                                       on_error=lambda e, g=gen: self._onCons(g, None))
            return
        if maxc == 1 and waited >= WAKE_MAX_WAIT_S:
            LOG.info("Przekaznik: wybudzenie - panel nadal liczy polaczenie po %d s, wlaczam i tak", int(waited))
        self._rezap()

    def _onCons(self, gen, result):
        if gen != self._gen or not self.active:
            return
        try:
            active, maximum = result if result else (None, None)
        except (TypeError, ValueError):
            active, maximum = None, None
        if active is not None and maximum and active >= maximum:
            LOG.info("Przekaznik: wybudzenie - panel liczy jeszcze polaczenie (%s z %s), czekam %d s",
                     active, maximum, WAKE_POLL_S)
            return                       # timer z _step zapyta znowu
        try:
            self.timer.stop()
        except Exception:  # noqa: BLE001
            pass
        self._rezap()

    def _target(self):
        """Biezacy kanal (albo ostatni z Enigmy), gdy to kanal IPTV dla przekaznika: (ref albo None, refstr)."""
        nav = getattr(self.session, "nav", None)
        ref = None
        get = getattr(nav, "getCurrentlyPlayingServiceReference", None)
        if callable(get):
            try:
                ref = get()
            except Exception:  # noqa: BLE001
                ref = None
        s = ""
        if ref is not None:
            try:
                s = ref.toString()
            except Exception:  # noqa: BLE001
                s = ""
        if not s:
            ref = None
            try:
                s = self._last_service() or ""
            except Exception:  # noqa: BLE001
                s = ""
        if not s:
            return None, ""
        orig = unrelay_ref(s, self.relay)
        if "127.0.0.1" not in s and make_relay_ref(orig, self.relay) == orig:
            return None, ""              # nie kanal IPTV na zywo (DVB, film) - nie nasza sprawa
        return ref, s

    def _rezap(self):
        if not self.active:
            return
        ref, s = self._target()
        if not s:
            self._finish("biezacy kanal to nie kanal IPTV - nic nie wlaczam")
            return
        self.played = True
        self.cancel()                    # jeden raz; od teraz pilnuje zwykly straznik
        mon = None
        try:
            from . import watchdog
            mon = watchdog.get_monitor()
            if mon is not None and getattr(mon, "restarting", False):
                mon._cancelRestart()     # nasze wlaczenie zastepuje probe straznika
        except Exception:  # noqa: BLE001
            mon = None
        LOG.info("Przekaznik: wybudzenie - wlaczam kanal od nowa (po %d s)", int(self.clock() - self.t0))
        nav = self.session.nav
        try:
            if ref is None:
                from enigma import eServiceReference
                ref = eServiceReference(s)
            try:
                nav.playService(ref, forceRestart=True)
            except TypeError:
                nav.playService(ref)
        except Exception:  # noqa: BLE001
            LOG.exception("Przekaznik: wybudzenie - wlaczenie kanalu nieudane")
        if mon is not None:
            try:
                mon.last_progress = mon.clock()      # straznik liczy od nowa od naszego wlaczenia
            except Exception:  # noqa: BLE001
                pass


def _cons_default():
    from . import watchdog
    return watchdog._check_connections(watchdog._options())


def _last_service_default() -> str:
    from . import watchdog
    return watchdog._last_service()


def install_standby_hook() -> bool:
    """Idempotentne. OpenATV: config.misc.standbyCounter rosnie przy kazdym wejsciu w czuwanie."""
    global _standby_hooked
    if _standby_hooked:
        return True
    try:
        from Components.config import config as e2config
        e2config.misc.standbyCounter.addNotifier(on_standby_enter, initial_call=False)
    except Exception:  # noqa: BLE001 - PC/testy
        return False
    _standby_hooked = True
    return True


# ====================================================================== singleton modulu

_relay = None


def start(port=DEFAULT_PORT, session=None, **opts) -> Optional[Relay]:
    """Idempotentne. Z plugin.sessionstart (gdy opcja wlaczona). session -> instaluje hak zapu."""
    global _relay, _session_obj
    if _relay is None or not _relay.running:
        r = Relay(port=port, **opts)
        if not r.start():
            return None
        _relay = r
    if session is not None:
        _session_obj = session
        # B9: hak dopiero gdy przekaznik juz slucha (r.start() wyzej); gdy kanal IPTV gra juz bez przekaznika
        # (wlaczenie funkcji w trakcie pracy albo pierwszy playService przed hakiem) - jedno ponowne wlaczenie.
        if install_zap_hook(session):
            rezap_unrelayed(session)
        install_standby_hook()
    return _relay


def rezap_unrelayed(session) -> bool:
    """Grany kanal IPTV na zywo nie idzie przez przekaznik -> playService jeszcze raz (przez hak). True = tak."""
    nav = getattr(session, "nav", None)
    get = getattr(nav, "getCurrentlyPlayingServiceReference", None)
    if not callable(get) or _relay is None or not _relay.running or _standby_active():
        return False
    try:
        ref = get()
        s = ref.toString() if ref is not None else ""
    except Exception:  # noqa: BLE001
        return False
    if not s or make_relay_ref(s) == s:
        return False
    LOG.info("Przekaznik: kanal gral bez przekaznika - wlaczam go ponownie przez przekaznik")
    try:
        try:
            nav.playService(ref, forceRestart=True)
        except TypeError:
            nav.playService(ref)
    except Exception:  # noqa: BLE001
        LOG.exception("Przekaznik: ponowne wlaczenie kanalu nieudane")
        return False
    return True


def stop() -> None:
    """Idempotentne; bezpieczne przy zamykaniu Enigmy (zamyka gniazda, zdejmuje hak zapu)."""
    global _relay, _wake
    remove_zap_hook()
    w, _wake = _wake, None
    if w is not None:
        w.cancel()
    r, _relay = _relay, None
    if r is not None:
        try:
            r.stop()
        except Exception:  # noqa: BLE001
            pass


def get_relay() -> Optional[Relay]:
    return _relay


def release_now() -> bool:
    """Relay.release_now na dzialajacym przekazniku (test predkosci). False gdy nic nie zamknieto."""
    r = _relay
    return bool(r is not None and r.running and r.release_now())


def stats() -> dict:
    r = _relay
    if r is None:
        return {"running": False, "client_connected": False, "buffer_seconds": 0.0,
                "reconnects_today": 0, "last_reconnect_ts": 0.0, "upstream_kbps": 0}
    return r.stats()
