# -*- coding: utf-8 -*-
# PLMaker - test strumieni w tle (UX_SPEC §14.6): krotki odczyt kazdej wersji kanalu, wynik w state.json.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Zasady: tylko odczyt kilku sekund strumienia (bez dekodowania), zapytania przez dlawik panelu dostawcy
# (provider._panel_call - odstep miedzy zapytaniami), najwyzej N grup wersji na jedno uruchomienie, przerwanie
# przy nowej aktualizacji. W logu i w state.json nigdy nie ma adresow strumieni ani loginu - tylko stream_id.
from __future__ import annotations

import threading
import time
from typing import Callable, Dict, Iterable, List, Optional

from . import log

_log = log.get_logger(__name__)

STATE_KEY = "stream_test"            # state.json: {"results": {sid: {...}}, "last": ts}
PROBE_SECONDS = 3.0                  # tyle czytamy kazdy strumien
PROBE_MAX_BYTES = 8 * 1024 * 1024    # i nie wiecej niz tyle
RESULT_MAX_AGE_S = 14 * 86400        # starsze wyniki nie wplywaja na wybor wersji
MAX_RESULTS = 3000                   # limit wpisow w state.json

_cancel = threading.Event()
_running = threading.Lock()


def score(result: Optional[dict]) -> Optional[float]:
    """Punkty wersji z wyniku testu: None = brak testu, 0 = nie dziala, > 0 = kB odebrane w czasie testu
    pomniejszone o kare za dlugi start (1 pkt za kazde 100 ms ponad 1 s)."""
    if not isinstance(result, dict):
        return None
    if not result.get("ok"):
        return 0.0
    kb = float(result.get("kb") or 0)
    ttfb = float(result.get("ttfb") or 0)
    return max(0.1, kb - max(0.0, ttfb - 1000.0) / 100.0)


def scores(state: Optional[dict], now: Optional[float] = None) -> Dict[int, float]:
    """{stream_id: punkty} ze swiezych wynikow w state.json (dla cleaner.set_stream_scores)."""
    now = time.time() if now is None else now
    res = ((state or {}).get(STATE_KEY) or {}).get("results") or {}
    out = {}
    for sid, r in res.items():
        if not isinstance(r, dict) or now - float(r.get("t") or 0) > RESULT_MAX_AGE_S:
            continue
        sc = score(r)
        if sc is None:
            continue
        try:
            out[int(sid)] = sc
        except (TypeError, ValueError):
            continue
    return out


def probe(http, url: str, seconds: float = PROBE_SECONDS, clock: Callable[[], float] = time.monotonic) -> dict:
    """Odczyt strumienia przez `seconds` s: {"ok", "ttfb" (ms), "kb"}. Bledy -> ok False (bez adresu w wyniku)."""
    start = clock()
    first = None
    size = 0
    chunks = None
    try:
        chunks = http._open(url)
        for chunk in chunks:
            if first is None:
                first = clock()
            size += len(chunk)
            if clock() - start >= seconds or size >= PROBE_MAX_BYTES or _cancel.is_set():
                break
    except Exception as exc:  # noqa: BLE001 - kazdy blad = wersja nie dziala
        _log.debug("Test strumienia: %s", log.mask(str(exc))[:120])
        return {"ok": False, "ttfb": 0, "kb": 0}
    finally:
        close = getattr(chunks, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass
    if first is None or size == 0:
        return {"ok": False, "ttfb": 0, "kb": 0}
    return {"ok": True, "ttfb": int((first - start) * 1000), "kb": int(size // 1024)}


def variant_groups(channels: Iterable, index_entries: Optional[List[dict]]) -> List[List]:
    """Grupy wersji tego samego kanalu (klucz z indeksu), ktore trafily do bukietow i maja > 1 wersje.
    Zwraca listy kanalow (Channel z stream_url) w kolejnosci indeksu."""
    by_sid = {}
    for ch in channels or []:
        sid = getattr(ch, "stream_id", None)
        if sid is not None and getattr(ch, "stream_url", ""):
            by_sid.setdefault(int(sid), ch)
    groups = {}  # type: Dict[str, List[dict]]
    order = []
    for e in index_entries or []:
        if not isinstance(e, dict) or e.get("sid") is None or not e.get("key"):
            continue
        if not e.get("kept") and e.get("why") not in (None, "dup"):
            continue
        k = str(e["key"])
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(e)
    out = []
    for k in order:
        members = groups[k]
        if len(members) < 2 or not any(m.get("kept") for m in members):
            continue
        chans = []
        seen = set()
        for m in members:
            try:
                sid = int(m["sid"])
            except (TypeError, ValueError):
                continue
            if sid in by_sid and sid not in seen:
                seen.add(sid)
                chans.append(by_sid[sid])
        if len(chans) > 1:
            out.append(chans)
    return out


def pick_groups(groups: List[List], state: Optional[dict], limit: int) -> List[List]:
    """Najpierw grupy nigdy nietestowane, potem te z najstarszym wynikiem; najwyzej `limit`."""
    res = ((state or {}).get(STATE_KEY) or {}).get("results") or {}

    def age(group):
        ts = [float((res.get(str(ch.stream_id)) or {}).get("t") or 0) for ch in group]
        return min(ts) if ts else 0.0

    ranked = sorted(range(len(groups)), key=lambda i: (age(groups[i]), i))
    return [groups[i] for i in ranked[:max(0, int(limit))]]


def _single_connection_busy() -> bool:
    """Konto z 1 polaczeniem i trwa ogladanie albo nagrywanie IPTV - drugie polaczenie (test) przerwaloby obraz
    albo nagranie."""
    try:
        from . import watchdog
        return watchdog.single_connection_busy()
    except Exception:  # noqa: BLE001
        return False


def run(groups: List[List], http, state: dict, throttle: Optional[Callable] = None,
        now: Optional[float] = None, probe_fn: Callable = probe, busy: Callable[[], bool] = None) -> dict:
    """Testuje grupy i zapisuje wyniki w state[STATE_KEY] (zwraca state). throttle(fn) - dlawik panelu.
    busy() True (konto z 1 polaczeniem i ogladanie albo nagrywanie) - test przerwany, nic nie jest otwierane."""
    busy = _single_connection_busy if busy is None else busy
    now = int(time.time() if now is None else now)
    st = state.setdefault(STATE_KEY, {})
    results = st.setdefault("results", {})
    tested = 0
    for group in groups:
        for ch in group:
            if _cancel.is_set():
                break
            if busy():
                _log.info("Test strumieni wstrzymany: konto ma 1 polaczenie, a trwa ogladanie lub nagrywanie")
                _cancel.set()
                break
            url = ch.stream_url
            r = throttle(lambda u=url: probe_fn(http, u)) if throttle is not None else probe_fn(http, url)
            r = dict(r or {})
            r["t"] = now
            results[str(int(ch.stream_id))] = {k: r.get(k) for k in ("ok", "ttfb", "kb", "t")}
            tested += 1
        if _cancel.is_set():
            break
    if len(results) > MAX_RESULTS:
        keep = sorted(results, key=lambda k: float(results[k].get("t") or 0), reverse=True)[:MAX_RESULTS]
        st["results"] = dict((k, results[k]) for k in keep)
    st["last"] = now
    st["tested"] = tested
    _log.info("Test strumieni: sprawdzono %d wersji w %d grupach", tested, len(groups))
    return state


def cancel() -> None:
    """Przerywa trwajacy test (np. gdy rusza nowa aktualizacja)."""
    _cancel.set()


def start_background(groups: List[List], http, load_state: Callable[[], dict],
                     save_state: Callable[[dict], None], throttle: Optional[Callable] = None,
                     sync: bool = False) -> bool:
    """Uruchamia test w watku tla (najwyzej jeden naraz). Stan wczytywany i zapisywany na koncu."""
    if not groups:
        return False
    if not _running.acquire(False):
        return False
    _cancel.clear()

    def job():
        try:
            state = run(groups, http, {}, throttle)
            fresh = load_state() or {}
            old = (fresh.get(STATE_KEY) or {}).get("results") or {}
            old.update(state[STATE_KEY]["results"])
            state[STATE_KEY]["results"] = old
            fresh[STATE_KEY] = state[STATE_KEY]
            save_state(fresh)
        except Exception as exc:  # noqa: BLE001
            _log.warning("Test strumieni nieudany: %s", log.mask(str(exc)))
        finally:
            _running.release()

    if sync:
        job()
    else:
        threading.Thread(target=job, name="PLMakerStreamTest", daemon=True).start()
    return True
