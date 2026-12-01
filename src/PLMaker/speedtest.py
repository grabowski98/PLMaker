# -*- coding: utf-8 -*-
# PLMaker (eksperymentalne) - test predkosci serwera dostawcy w "Status konta" (czy starczy na 4K).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# 10 s odczytu strumienia (biezacy kanal IPTV albo film z "Kontynuuj ogladanie") przez dlawik panelu
# (provider._panel_call), bez dekodowania. Wynik: Mbit/s i porownanie z tym, czego potrzebuje SD/HD/FHD/4K.
# Konto na 1 polaczenie: na czas testu grany kanal IPTV jest zatrzymywany, a potem wlaczany z powrotem.
# Adres strumienia ma login i haslo - nigdy do logu ani do wyniku.
from __future__ import annotations

import threading
import time
from typing import Callable, List, Optional, Tuple

from . import log

_log = log.get_logger(__name__)

TEST_SECONDS = 10.0
MAX_BYTES = 64 * 1024 * 1024          # 64 MB = ~51 Mbit/s przez 10 s; szybciej i tak starczy na 4K
# potrzebna przepustowosc (Mbit/s) z zapasem na wahania: typowe bitrate'y IPTV H.264/H.265
NEEDS = (("SD", 2.5), ("HD", 5.0), ("FHD", 8.0), ("4K", 25.0))
BORDER = 0.8                          # 80-100% potrzeb = "na granicy"

TITLE = "Test prędkości serwera"
INTRO = ("Pobieramy 10 s obrazu z serwera dostawcy i sprawdzamy, czy starczy na SD, HD, Full HD i 4K.\n"
         "Konto na 1 połączenie: grany kanał IPTV zatrzymamy na czas testu i włączymy z powrotem.")
RUNNING = "Test prędkości serwera… (10 s)"
NO_TARGET = ("Brak czego testować: włącz kanał PLMaker (IPTV) albo obejrzyj kawałek filmu w PLMaker Player "
             "(pojawi się w „Kontynuuj oglądanie”).")
FAILED = "Serwer nie wysłał obrazu. Spróbuj inny kanał albo za chwilę."
VPN_HINT = ("Internet jest szybki, a serwer wolny? Część operatorów spowalnia ruch IPTV. Pomóc może VPN "
            "(np. Proton VPN na routerze) – sprawdź wtedy test jeszcze raz.")

_busy = threading.Lock()


def measure(open_stream: Callable[[], object], seconds: float = TEST_SECONDS,
            clock: Callable[[], float] = time.monotonic, cancel: Optional[threading.Event] = None) -> dict:
    """Czyta strumien przez `seconds` s: {"ok", "mbps", "mb", "secs", "ttfb_ms"}. open_stream() zwraca
    iterator kawalkow bytes (np. HttpClient._open). Bledy -> ok False (bez adresu w wyniku)."""
    start = clock()
    first = None
    size = 0
    chunks = None
    try:
        chunks = open_stream()
        for chunk in chunks:
            now = clock()
            if first is None:
                first = now
            size += len(chunk)
            if now - start >= seconds or size >= MAX_BYTES or (cancel is not None and cancel.is_set()):
                break
    except Exception as exc:  # noqa: BLE001 - kazdy blad = brak wyniku
        _log.info("Test predkosci: %s", log.mask(str(exc))[:160])
        return {"ok": False, "mbps": 0.0, "mb": 0.0, "secs": 0.0, "ttfb_ms": 0}
    finally:
        close = getattr(chunks, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass
    end = clock()
    if first is None or size == 0:
        return {"ok": False, "mbps": 0.0, "mb": 0.0, "secs": 0.0, "ttfb_ms": 0}
    secs = max(0.001, end - first)
    return {"ok": True, "mbps": round(size * 8 / secs / 1e6, 1), "mb": round(size / 1048576.0, 1),
            "secs": round(secs, 1), "ttfb_ms": int((first - start) * 1000)}


def verdicts(mbps: float) -> List[Tuple[str, float, str]]:
    """[(SD, 2.5, 'wystarczy' | 'na granicy' | 'za mało'), ...]."""
    out = []
    for name, need in NEEDS:
        if mbps >= need:
            v = "wystarczy"
        elif mbps >= need * BORDER:
            v = "na granicy"
        else:
            v = "za mało"
        out.append((name, need, v))
    return out


def _num(x: float) -> str:
    return ("%.1f" % x).replace(".", ",")


def format_result(res: dict, what: str = "", vpn_hint: bool = False) -> str:
    """Tekst okna z wynikiem (po polsku, bez adresow)."""
    if not res.get("ok"):
        return FAILED
    lines = []
    if what:
        lines.append("Testowano: %s" % what)
    lines.append("Pobrano %s MB w %s s – %s Mbit/s (start po %d ms)." % (
        _num(res["mb"]), _num(res["secs"]), _num(res["mbps"]), res.get("ttfb_ms", 0)))
    lines.append("")
    for name, need, v in verdicts(res["mbps"]):
        lines.append("%s (potrzeba ok. %s Mbit/s): %s" % (name, _num(need), v))
    best = [n for n, _need, v in verdicts(res["mbps"]) if v == "wystarczy"]
    lines.append("")
    if not best:
        lines.append("Serwer jest za wolny nawet na SD – obraz będzie się zacinał.")
    elif best[-1] != "4K":
        lines.append("Najwyższa płynna jakość: %s. Wybierz wersje kanałów do %s." % (best[-1], best[-1]))
    else:
        lines.append("Serwer starczy na 4K.")
    if vpn_hint and "FHD" not in best:
        lines.append("")
        lines.append(VPN_HINT)
    return log.mask("\n".join(lines))


def targets(playing_ref: Optional[str], store) -> List[Tuple[str, str, dict]]:
    """Co mozna testowac: [(etykieta, rodzaj 'live'|'vod', dane)]. Kanal przez przekaznik (127.0.0.1) pomijamy -
    zmierzylibysmy lokalny bufor, nie serwer."""
    from . import player as pdata
    out = []
    info = pdata.parse_iptv_ref(playing_ref) if playing_ref else None
    if info and "127.0.0.1" not in info.get("url", "") and info.get("kind") == pdata.KIND_LIVE:
        out.append(("Bieżący kanał: %s" % (info.get("name") or "IPTV"), "live", {"ref": playing_ref}))
    try:
        items = list(store.continue_items()) + list(store.recent_items()) if store is not None else []
    except Exception:  # noqa: BLE001
        items = []
    seen = set()
    for it in items:
        if it.get("kind") not in (pdata.KIND_VOD, pdata.KIND_EPISODE) or it.get("id") is None:
            continue
        key = pdata.item_key(it)
        if key in seen:
            continue
        seen.add(key)
        name = pdata.continue_label(it)
        out.append(("Film: %s" % name, "vod", {"item": it}))
        if len(out) >= 6:
            break
    return out


def url_for(target: Tuple[str, str, dict], source) -> str:
    """Adres strumienia celu (z sekretami - nie logowac)."""
    from . import player as pdata
    _label, kind, data = target
    if kind == "live":
        info = pdata.parse_iptv_ref(data["ref"]) or {}
        return info.get("url", "")
    return pdata.stream_url(source, data["item"])


def run(url: str, options=None, measure_fn: Callable = measure, panel_call: Optional[Callable] = None) -> dict:
    """Watek roboczy: jeden test naraz, przez dlawik panelu dostawcy."""
    from . import provider
    if not _busy.acquire(False):
        return {"ok": False, "busy": True, "mbps": 0.0, "mb": 0.0, "secs": 0.0, "ttfb_ms": 0}
    try:
        http = provider.HttpClient(options)
        call = panel_call or provider._panel_call
        return call(lambda: measure_fn(lambda: http._open(url)))
    finally:
        _busy.release()


# ---------------------------------------------------------------------------- ekran (watek GUI)

def _playing_ref(session) -> str:
    try:
        ref = session.nav.getCurrentlyPlayingServiceReference()
        return ref.toString() if ref is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def start_flow(owner, source, options=None, on_done=None, store=None) -> bool:
    """Status konta → "Test prędkości serwera": wybor celu, zatrzymanie granego kanalu IPTV, pomiar w tle,
    wznowienie kanalu, okno z wynikiem. owner = ekran PLMaker (_choose/_message). False = brak celu."""
    from . import compat
    from . import player as pdata
    session = owner.session
    playing = _playing_ref(session)
    if store is None:
        try:
            store = pdata.get_store()
        except Exception:  # noqa: BLE001
            store = None
    choices = targets(playing, store)
    if not choices:
        owner._message(NO_TARGET, "info", callback=on_done)
        return False
    vpn = bool(getattr(options, "speedtest_vpn_hint", False))

    def finish(res, label, restore):
        if restore:
            try:
                session.nav.playService(restore)
            except Exception as exc:  # noqa: BLE001
                _log.info("Test predkosci: wznowienie kanalu: %s", log.mask(str(exc)))
        if res.get("busy"):
            owner._message("Test już trwa.", "info", callback=on_done)
            return
        owner._message(format_result(res, label, vpn), "info" if res.get("ok") else "error", callback=on_done)

    def chosen(idx=None):
        if idx is None:
            if on_done:
                on_done()
            return
        target = choices[int(idx)]
        try:
            url = url_for(target, source)
        except Exception as exc:  # noqa: BLE001
            _log.info("Test predkosci: %s", log.mask(str(exc)))
            url = ""
        if not url:
            owner._message(FAILED, "error", callback=on_done)
            return
        restore = None
        info = pdata.parse_iptv_ref(playing) if playing else None
        if info is not None:
            # grany strumien IPTV zajmuje polaczenie konta (czesto jedyne) - na czas testu stop
            try:
                restore = session.nav.getCurrentlyPlayingServiceReference()
                session.nav.stopService()
            except Exception as exc:  # noqa: BLE001
                _log.info("Test predkosci: zatrzymanie kanalu: %s", log.mask(str(exc)))
                restore = None
        try:
            owner["info"].setText(RUNNING)
        except Exception:  # noqa: BLE001
            pass
        _log.info("Test predkosci serwera: start (%s)", target[1])
        compat.run_in_thread(run, url, options,
                             on_done=lambda res: finish(res or {}, target[0], restore),
                             on_error=lambda exc: finish({"ok": False}, target[0], restore))

    owner._choose(TITLE, [(lbl, str(i)) for i, (lbl, _k, _d) in enumerate(choices)], chosen, text=INTRO)
    return True
