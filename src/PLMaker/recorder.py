# -*- coding: utf-8 -*-
# PLMaker (eksperymentalne) - nagrywanie kanalow IPTV. Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Ustalenia (OpenATV 7.5, zrodla enigma2 i serviceapp):
#  * eServiceFactoryMP3::record (servicemp3.cpp) tworzy eServiceMP3Record dla kazdej referencji z "://" -
#    Enigma NAGRYWA natywnie uslugi 4097 z adresem HTTP (gstreamer). serviceapp (5001/5002, exteplayer3) nie ma
#    rekordera - timer na referencji 5002 konczy sie bledem. Backend "native": RecordTimerEntry na wariancie
#    4097 tej samej uslugi (Enigma sama pilnuje wybudzenia z glebokiego czuwania i miejsca na dysku).
#  * Backend "plmaker": wlasny downloader (strumien -> .ts w katalogu nagran + .ts.meta, widoczne w liscie
#    nagran). Uzywany gdy nie ma RecordTimer (albo wybrany w ustawieniu recorder_backend).
# Wspolne: margines 2 min przed / 5 min po, kontrola wolnego miejsca, ostrzezenie przy koncie z 1 polaczeniem,
# lista w /etc/enigma2/plmaker/recordings.json (BEZ adresow i sekretow - URL powstaje dopiero przy starcie z
# biezacego zrodla), petla eTimer co 15 s, przy zamykaniu Enigmy przerwanie i stan "przerwane".
from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Callable, List, Optional

from . import compat, log
from . import player as pdata

_log = log.get_logger(__name__)

STORE_PATH = compat.DATA_DIR + "/recordings.json"
DEFAULT_DIR = "/media/hdd/movie"
PAD_BEFORE_S = 2 * 60
PAD_AFTER_S = 5 * 60
TICK_MS = 15 * 1000
EST_BYTES_PER_S = 1000 * 1000          # ~8 Mbit/s (kanal HD) - szacunek potrzebnego miejsca
FREE_MARGIN = 500 * 1024 * 1024
RECONNECT_S = 5
CHUNK = 64 * 1024
KEEP_FINISHED = 50
STALE_S = 7 * 86400

SCHEDULED, RECORDING, DONE, FAILED, CANCELLED, INTERRUPTED = (
    "scheduled", "recording", "done", "failed", "cancelled", "interrupted")
STATUS_TEXT = {SCHEDULED: "Zaplanowane", RECORDING: "Nagrywanie", DONE: "Nagrane", FAILED: "Błąd",
               CANCELLED: "Anulowane", INTERRUPTED: "Przerwane"}
BACKENDS = (("auto", "Automatycznie"), ("native", "Enigma (timer 4097)"), ("plmaker", "PLMaker (własny zapis)"))

# ustawienia (config.plugins.plmaker.*) - czytane przez getattr z domyslnymi, gdy ich jeszcze nie ma
SETTINGS = (("recorder_enabled", "Nagrywanie IPTV", True),
            ("recorder_backend", "Sposób nagrywania", "auto"),
            ("recorder_path", "Folder nagrań", ""),            # "" = folder nagrań Enigmy
            ("recorder_pad_before", "Margines przed (min)", 2),
            ("recorder_pad_after", "Margines po (min)", 5))

SINGLE_CONN_WARN = ("Twoje konto pozwala na 1 połączenie – w czasie nagrywania nie obejrzysz innego kanału "
                    "IPTV. Najlepiej oglądaj nagrywany kanał.")
SINGLE_CONN_START = ("Nagrywanie „%s”: konto pozwala na 1 połączenie, a oglądasz inny kanał IPTV. "
                     "Przełącz na nagrywany kanał – nagrywanie ruszy, gdy połączenie się zwolni.")

FEATURE_OFF = "Funkcja jest wyłączona (Ustawienia → Zaawansowane → Funkcje eksperymentalne)."
MENU_NAME = "PLMaker: nagraj audycję"
MENU_DESCRIPTION = "Nagrywa audycję z kanału PLMaker (IPTV) na dysk"
LIST_MENU_NAME = "PLMaker: nagrania…"
LIST_MENU_DESCRIPTION = "Lista nagrań PLMaker: zaplanowane, trwające, nieudane i gotowe"
NATIVE_FAILED = "Enigma nie nagrywa tego kanału – nagrywa PLMaker (własny zapis)."
# komunikaty timera Enigmy (RecordTimer.log) oznaczajace, ze nagranie nie ruszy
_NATIVE_FAIL_MARKS = ("'record service' call failed", "record service call failed", "prepare failed",
                      "'prepare' failed")


class RecorderError(Exception):
    """Odmowa zaplanowania - tekst dla uzytkownika (po polsku)."""


def _opt(options, key, default):
    v = getattr(options, key, default) if options is not None else default
    return default if v in (None, "") else v


def free_bytes(path: str) -> int:
    from .downloads import free_bytes as _fb
    return _fb(path)


def human(n) -> str:
    from .downloads import human as _h
    return _h(n)


def movie_dir(options=None) -> str:
    """recorder_path, a gdy puste - folder nagran Enigmy (config.usage.default_path), potem /media/hdd/movie."""
    p = str(_opt(options, "recorder_path", "") or "")
    if not p:
        try:
            from Components.config import config
            p = config.usage.default_path.value
        except Exception:  # noqa: BLE001 - PC/testy
            p = ""
    return compat.path((p or DEFAULT_DIR).rstrip("/") or DEFAULT_DIR)


def safe_name(text: str) -> str:
    text = log.mask(str(text or "")).replace("***", "")
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", text)
    return " ".join(text.split()).strip(" .")[:80]


def file_base(rec: dict) -> str:
    """Konwencja Enigmy: 'RRRRMMDD GGMM - Kanal - Tytul'."""
    lt = time.localtime(rec["begin"])
    return "%04d%02d%02d %02d%02d - %s - %s" % (lt.tm_year, lt.tm_mon, lt.tm_mday, lt.tm_hour, lt.tm_min,
                                                 safe_name(rec.get("channel")) or "IPTV",
                                                 safe_name(rec.get("name")) or "Nagranie")


def meta_text(rec: dict, size: int = 0) -> str:
    """Plik .ts.meta (lista nagran): referencja (bez adresu), tytul, opis, czas, tagi, dlugosc PTS, rozmiar."""
    ref = "4097:0:1:0:0:0:0:0:0:0::%s" % (safe_name(rec.get("channel")) or "IPTV")
    length = max(0, int(rec.get("end", 0)) - int(rec.get("start", 0))) * 90000
    return "\n".join([ref, safe_name(rec.get("name")) or "Nagranie", safe_name(rec.get("plot", ""))[:200],
                      str(int(rec.get("start") or rec["begin"])), "PLMaker", str(length), str(int(size)), ""])


def ref_4097(refstr: str) -> str:
    parts = str(refstr).split(":")
    parts[0] = "4097"
    return ":".join(parts)


# ====================================================================== pobieranie strumienia (watek)

class _DiskError(Exception):
    def __init__(self, error):
        Exception.__init__(self, str(error))
        self.error = error


def stream_download(url: str, path: str, stop_ts: float, cancel: threading.Event, options=None,
                    clock=time.time, opener=None, wait=None) -> int:
    """Strumien na zywo -> plik (dopisywanie). Zerwanie/EOF: ponowne polaczenie po 5 s az do stop_ts.
    Zwraca liczbe zapisanych bajtow. url ma sekrety - nigdy do logow."""
    wait = wait or (lambda s: cancel.wait(s))
    if opener is None:
        def opener(u):
            from urllib.request import Request, urlopen
            ua = getattr(options, "user_agent", "") or "VLC/3.0.21 LibVLC/3.0.21"
            return urlopen(Request(u, headers={"User-Agent": ua}),
                           timeout=max(10, int(getattr(options, "timeout_read", 30) or 30)))
    written = 0
    compat.ensure_dir(os.path.dirname(path))
    with open(path, "ab") as f:
        while not cancel.is_set() and clock() < stop_ts:
            resp = None
            try:
                resp = opener(url)
                while not cancel.is_set() and clock() < stop_ts:
                    data = resp.read(CHUNK)
                    if not data:
                        break
                    try:
                        f.write(data)
                    except OSError as exc:       # dysk pelny / odpiety: to nie zerwanie sieci - koniec
                        raise _DiskError(exc)
                    written += len(data)
            except _DiskError as exc:
                raise exc.error
            except Exception as exc:  # noqa: BLE001 - zerwanie: ponawiamy do konca okna
                _log.info("Nagrywanie: polaczenie przerwane (%s) - ponawiam", log.mask(str(exc))[:120])
            finally:
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:  # noqa: BLE001
                        pass
            if not cancel.is_set() and clock() < stop_ts:
                wait(RECONNECT_S)
    return written


# ====================================================================== backend Enigmy (RecordTimer)

class NativeBackend(object):
    """Timer Enigmy na referencji 4097 (servicemp3record). Ref z adresem trafia tylko do timers.xml Enigmy."""

    def __init__(self, session):
        self.session = session
        self.entries = {}            # id wpisu PLMaker -> RecordTimerEntry (tylko pamiec)

    @staticmethod
    def available(session) -> bool:
        try:
            import RecordTimer  # noqa: F401
        except Exception:  # noqa: BLE001
            return False
        return getattr(getattr(session, "nav", None), "RecordTimer", None) is not None

    def add(self, rec: dict, refstr: str, dirname: str) -> bool:
        from RecordTimer import RecordTimerEntry
        from ServiceReference import ServiceReference
        entry = RecordTimerEntry(ServiceReference(refstr), int(rec["start"]), int(rec["end"]), rec["name"],
                                 rec.get("plot", ""), None, dirname=dirname.rstrip("/") + "/")
        conflicts = self.session.nav.RecordTimer.record(entry)
        if conflicts:
            _log.info("Nagrywanie: konflikt timerow Enigmy (%d)", len(conflicts))
            return False
        if rec.get("id"):
            self.entries[rec["id"]] = entry
        return True

    def find(self, rec: dict):
        """Timer Enigmy dla wpisu (z pamieci, a po restarcie - po poczatku i tytule w listach RecordTimer)."""
        entry = self.entries.get(rec.get("id"))
        if entry is not None:
            return entry
        rt = getattr(getattr(self.session, "nav", None), "RecordTimer", None)
        for t in list(getattr(rt, "timer_list", []) or []) + list(getattr(rt, "processed_timers", []) or []):
            ref = pdata.parse_iptv_ref(str(getattr(t, "service_ref", "")))
            if ref and ref["stype"] == 4097 and int(getattr(t, "begin", 0)) == int(rec["start"]) and \
                    getattr(t, "name", "") == rec["name"]:
                return t
        return None

    def state(self, rec: dict) -> Optional[str]:
        """B3: stan timera Enigmy - 'waiting', 'running', 'done', 'failed' albo None (brak timera).
        Na H11.S (ServiceApp/exteplayer3 zamiast servicemp3) RecordTimer przyjmuje timer, ale od razu konczy
        go bledem "The 'record service' call failed!" / "Prepare failed!" - to tez 'failed'."""
        t = self.find(rec)
        if t is None:
            return None
        if getattr(t, "failed", False):
            return "failed"
        for item in list(getattr(t, "log_entries", None) or ())[-20:]:
            text = str(item[-1] if isinstance(item, (tuple, list)) and item else item).lower()
            if any(m in text for m in _NATIVE_FAIL_MARKS):
                return "failed"
        try:
            st = int(getattr(t, "state", 0))
        except (TypeError, ValueError):
            st = 0
        if st == 2:
            return "running"
        if st == 4:
            return "failed"
        if st == 3:
            return "done"
        return "waiting"

    def remove(self, rec: dict) -> bool:
        rt = self.session.nav.RecordTimer
        entry = self.entries.pop(rec.get("id"), None)
        if entry is not None:
            rt.removeEntry(entry)
            return True
        for t in list(getattr(rt, "timer_list", [])):
            ref = pdata.parse_iptv_ref(str(getattr(t, "service_ref", "")))
            if ref and ref["stype"] == 4097 and int(getattr(t, "begin", 0)) == int(rec["start"]) and \
                    getattr(t, "name", "") == rec["name"]:
                rt.removeEntry(t)
                return True
        return False


def native_recording_reliable() -> bool:
    """B3: czy Enigma naprawde nagra usluge 4097 z adresem http. Natywne nagrywanie IPTV robi servicemp3
    (eServiceMP3Record). Gdy 4097 obsluguje ServiceApp (opcja "zastap servicemp3") albo to dekoder HiSilicon
    (odtwarzanie przez exteplayer3/libreader, test na H11.S 01.12.2026) - timer konczy sie "Prepare failed"."""
    try:
        from Components.config import config
        sa = getattr(getattr(config.plugins, "serviceapp", None), "servicemp3", None)
        replace = getattr(sa, "replace", None)
        if replace is not None and bool(replace.value):
            return False
    except Exception:  # noqa: BLE001 - brak ServiceApp / PC
        pass
    chip = ""
    for path in ("/proc/stb/info/chipset", "/proc/stb/info/socfamily"):
        chip = compat.read_text(compat.path(path), "").strip().lower()
        if chip:
            break
    if not chip:
        try:
            from Components.SystemInfo import BoxInfo
            chip = str(BoxInfo.getItem("socfamily") or BoxInfo.getItem("chipset") or "").lower()
        except Exception:  # noqa: BLE001
            chip = ""
    if chip.startswith(("hisi", "hi37", "hi3798", "3798")):
        return False
    return True


# ====================================================================== rejestrator

class Recorder(object):
    """schedule(service_ref, begin, end, name) / list() / cancel(id); petla eTimer (start/stop).
    Wstrzykiwane (testy): url_for(rec) -> URL, downloader(url, path, stop_ts, cancel) -> bajty,
    free_bytes(path), max_conn_getter(), playing_getter() -> numer grajacego kanalu IPTV albo None,
    native (NativeBackend albo None), notify(tekst)."""

    def __init__(self, path: Optional[str] = None, options=None, url_for: Optional[Callable] = None,
                 downloader: Optional[Callable] = None, clock=time.time, free_bytes_fn=None,
                 max_conn_getter=None, playing_getter=None, native=None, notify=None, source_getter=None,
                 timer_factory=None, directory: Optional[str] = None, native_ok: Optional[Callable] = None,
                 relay_getter: Optional[Callable] = None):
        self.path = path or compat.path(STORE_PATH)
        self.options = options
        self.url_for = url_for
        self.downloader = downloader
        self.clock = clock
        self.free_bytes = free_bytes_fn or free_bytes
        self.max_conn_getter = max_conn_getter or _cached_max_connections
        self.playing_getter = playing_getter or _playing_stream_id
        self.native = native
        self.notify = notify or (lambda text: compat.add_popup(text, "info", 8))
        self.source_getter = source_getter or pdata.load_source
        self.timer_factory = timer_factory or compat.new_timer
        self.directory = directory
        self.native_ok = native_ok or native_recording_reliable
        self.relay_getter = relay_getter or _active_relay
        self._lock = threading.RLock()
        self._cancels = {}          # id -> threading.Event
        self._warned = set()
        self._warned_disk = set()
        self._warned_relay = set()
        self.timer = None
        self.stopped = False
        self.records = []           # type: List[dict]
        self.load()

    # ------------------------------------------------------------ magazyn
    def load(self) -> None:
        raw = compat.read_text(self.path, "")
        try:
            data = json.loads(raw) if raw.strip() else {}
        except ValueError:
            _log.warning("Nagrywanie: uszkodzony recordings.json - pusta lista")
            data = {}
        recs = data.get("recordings") if isinstance(data, dict) else None
        with self._lock:
            self.records = [r for r in recs if isinstance(r, dict) and r.get("id")] if isinstance(recs, list) else []
            for r in self.records:
                if r.get("status") == RECORDING and r.get("backend") != "native":
                    r["status"] = INTERRUPTED       # Enigma padla w trakcie - dokonczymy, jesli okno trwa
                    # (timer Enigmy - backend "native" - Enigma wznawia sama; stan wezmie _sync_native)

    def save(self) -> bool:
        with self._lock:
            text = json.dumps({"version": 1, "recordings": self.records}, ensure_ascii=False, indent=1,
                              sort_keys=True) + "\n"
        try:
            compat.ensure_dir(os.path.dirname(self.path))
            compat.atomic_write_text(self.path, text, 0o600)
            return True
        except OSError as exc:
            _log.warning("Nagrywanie: zapis recordings.json nieudany: %s", log.mask(str(exc)))
            return False

    # ------------------------------------------------------------ konfiguracja
    @property
    def pad_before(self) -> int:
        return _minutes(_opt(self.options, "recorder_pad_before", PAD_BEFORE_S // 60))

    @property
    def pad_after(self) -> int:
        return _minutes(_opt(self.options, "recorder_pad_after", PAD_AFTER_S // 60))

    @property
    def dest_dir(self) -> str:
        return self.directory or movie_dir(self.options)

    def backend(self) -> str:
        """'native' (timer Enigmy) albo 'plmaker'. Tryb auto: Enigma tylko gdy jej rekorder IPTV dziala (B3)."""
        mode = str(_opt(self.options, "recorder_backend", "auto"))
        if mode == "plmaker" or self.native is None:
            return "plmaker"
        if mode == "auto":
            try:
                if not self.native_ok():
                    return "plmaker"
            except Exception as exc:  # noqa: BLE001
                _log.debug("Nagrywanie: wykrywanie rekordera Enigmy: %s", log.mask(str(exc)))
        return "native"

    # ------------------------------------------------------------ API
    def schedule(self, service_ref, begin, end, name, plot: str = "") -> dict:
        """Planuje nagranie [begin-margines, end+margines]. Zwraca kopie wpisu (pole 'warning' - ostrzezenie
        dla uzytkownika albo ''). RecorderError(tekst) gdy sie nie da."""
        from .epg_catchup import channel_name_from_ref, ref_string, stream_id_from_ref
        refstr = ref_string(service_ref)
        source = self.source_getter()
        sid = stream_id_from_ref(refstr, source) if source is not None else None
        if sid is None:
            raise RecorderError("Nagrywać można tylko kanały PLMaker z panelu Xtream.")
        begin, end = int(begin), int(end)
        now = int(self.clock())
        if end <= begin:
            raise RecorderError("Koniec nagrania musi być po początku.")
        if end + self.pad_after <= now:
            raise RecorderError("Ta audycja już się skończyła – użyj archiwum (INFO → MENU).")
        rec = {"id": "r%d_%d_%d" % (sid, begin, int(time.time() * 1000) % 100000), "sid": sid,
               "channel": channel_name_from_ref(refstr) or ("Kanał %d" % sid), "name": str(name or "Nagranie"),
               "plot": str(plot or "")[:300], "begin": begin, "stop": end,
               "start": max(now, begin - self.pad_before),
               "end": end + self.pad_after, "status": SCHEDULED, "bytes": 0, "file": "", "error": ""}
        rec["backend"] = self.backend()
        self.tick(now)                   # stan timerow Enigmy i zakonczone okna - zanim sprawdzimy kolizje (B4)
        with self._lock:
            pending = [r for r in self.records if r.get("status") in (SCHEDULED, RECORDING, INTERRUPTED)
                       and int(r.get("end") or 0) > now]
        maxc = self.max_conn_getter()
        if maxc == 1:
            for r in pending:
                if r["start"] < rec["end"] and rec["start"] < r["end"]:
                    raise RecorderError("Konto pozwala na 1 połączenie, a w tym czasie jest już nagrywanie: "
                                        "%s – %s." % (r["channel"], r["name"]))
        directory = self.dest_dir
        if not compat.media_mounted(directory):
            raise RecorderError("Brak dysku (%s). Podłącz dysk albo zmień folder nagrań." % directory)
        need = sum(_need(r) for r in pending if r.get("backend") == rec["backend"]) + _need(rec)
        free = self.free_bytes(directory)
        if free < need + FREE_MARGIN:
            raise RecorderError("Za mało miejsca na dysku (wolne %s, potrzeba ok. %s)." % (
                human(free), human(need + FREE_MARGIN)))
        rec["file"] = os.path.join(directory, file_base(rec) + ".ts")
        if rec["backend"] == "native":
            url = self.url_for(rec) if self.url_for is not None else _live_url(source, sid)
            ref = "4097:0:1:0:0:0:0:0:0:0:%s:%s" % (url.replace(":", "%3a"), safe_name(rec["channel"]) or "IPTV")
            try:
                ok = self.native.add(rec, ref, directory)
            except Exception as exc:  # noqa: BLE001
                _log.warning("Nagrywanie: timer Enigmy nieudany: %s", log.mask(str(exc)))
                ok = False
            if not ok:
                raise RecorderError("Enigma nie przyjęła timera (konflikt z innym nagraniem?).")
            rec["plm_file"] = rec["file"]               # na wypadek przejscia na zapis PLMaker (B3)
            rec["file"] = ""                            # nazwe pliku nadaje Enigma
        rec["warning"] = SINGLE_CONN_WARN if maxc == 1 else ""
        with self._lock:
            self.records.append(rec)
            self._trim()
        self.save()
        _log.info("Nagrywanie zaplanowane: kanal %d, %s - %s (%s)", sid, _hm(rec["start"]), _hm(rec["end"]),
                  rec["backend"])
        self.tick()
        return dict(rec)

    def list(self) -> List[dict]:
        """Wszystkie wpisy (najblizsze najpierw) z polem 'status_text'."""
        with self._lock:
            out = [dict(r, status_text=STATUS_TEXT.get(r.get("status"), r.get("status", ""))) for r in self.records]
        out.sort(key=lambda r: (r.get("status") not in (RECORDING, SCHEDULED, INTERRUPTED), r.get("start", 0)))
        return out

    def get(self, rec_id) -> Optional[dict]:
        with self._lock:
            return next((r for r in self.records if r.get("id") == rec_id), None)

    def cancel(self, rec_id) -> bool:
        """Anuluje zaplanowane albo przerywa trwajace (nagrany fragment zostaje). False gdy nie ma wpisu."""
        rec = self.get(rec_id)
        if rec is None:
            return False
        ev = self._cancels.get(rec_id)
        if ev is not None:
            ev.set()
        if rec.get("backend") == "native" and self.native is not None and rec.get("status") == SCHEDULED:
            try:
                self.native.remove(rec)
            except Exception as exc:  # noqa: BLE001
                _log.info("Nagrywanie: usuwanie timera Enigmy: %s", log.mask(str(exc)))
        with self._lock:
            if rec.get("status") in (SCHEDULED, INTERRUPTED, RECORDING):
                rec["status"] = CANCELLED
        self.save()
        return True

    def remove(self, rec_id) -> bool:
        """Usuwa wpis z listy (plik nagrania zostaje)."""
        self.cancel(rec_id)
        with self._lock:
            n = len(self.records)
            self.records = [r for r in self.records if r.get("id") != rec_id]
            changed = len(self.records) != n
        if changed:
            self.save()
        return changed

    # ------------------------------------------------------------ petla eTimer
    def start(self) -> None:
        self.stopped = False
        if self.timer is None:
            self.timer = self.timer_factory(self._tick_timer)
        self.timer.start(TICK_MS, True)
        self.tick()

    def _tick_timer(self):
        try:
            self.tick()
        except Exception as exc:  # noqa: BLE001 - wyjatek w eTimer = BSOD
            _log.error("Nagrywanie: %s", log.mask(str(exc)))
        if not self.stopped and self.timer is not None and not compat.shutdown_final():
            self.timer.start(TICK_MS, True)        # samo pytanie o restart ('Nie') nie zatrzymuje petli

    def stop(self) -> None:
        """Zamykanie Enigmy / wylaczenie: przerywa zapis (stan 'przerwane' - po starcie dokonczy, jesli
        okno trwa). Czuwanie (standby) NIE zatrzymuje - nagrywanie trwa jak w Enigmie."""
        self.stopped = True
        if self.timer is not None:
            try:
                self.timer.stop()
            except Exception:  # noqa: BLE001
                pass
        changed = False
        with self._lock:
            for r in self.records:
                if r.get("status") == RECORDING and r.get("backend") == "plmaker":
                    r["status"] = INTERRUPTED
                    changed = True
            events = list(self._cancels.values())
        for ev in events:
            ev.set()
        if changed:
            self.save()

    def tick(self, now: Optional[float] = None) -> None:
        if compat.is_shutting_down():
            return
        now = int(self.clock() if now is None else now)
        changed = False
        with self._lock:
            recs = list(self.records)
        for r in recs:
            if r.get("backend") == "native":
                changed = self._sync_native(r, now) or changed
                if r.get("backend") == "native":
                    continue
            st = r.get("status")
            if st in (SCHEDULED, INTERRUPTED) and now >= r["end"]:
                r["status"] = DONE if r.get("bytes") else FAILED
                if not r.get("bytes"):
                    r["error"] = "Nagrywanie nie wystartowało (dekoder wyłączony?)."
                changed = True
            elif st in (SCHEDULED, INTERRUPTED) and r["start"] <= now < r["end"]:
                self._begin(r, now)
                changed = True
        if changed:
            self.save()

    def _sync_native(self, r: dict, now: int) -> bool:
        """B3: stan wpisu = stan timera Enigmy; nieudany timer -> przejscie na zapis PLMaker (gdy okno trwa)."""
        st = r.get("status")
        if st not in (SCHEDULED, RECORDING, INTERRUPTED):   # INTERRUPTED: wpisy zapisane tak przez starsze wersje
            return False
        state = None
        if self.native is not None:
            try:
                state = self.native.state(r)
            except Exception as exc:  # noqa: BLE001
                _log.debug("Nagrywanie: stan timera Enigmy: %s", log.mask(str(exc)))
        if state == "failed":
            try:
                self.native.remove(r)
            except Exception as exc:  # noqa: BLE001
                _log.info("Nagrywanie: usuwanie nieudanego timera Enigmy: %s", log.mask(str(exc)))
            if now < r["end"]:
                _log.warning("Nagrywanie: timer Enigmy nieudany (kanal %s) - przechodze na zapis PLMaker",
                             r.get("sid"))
                r["backend"] = "plmaker"
                r["fallback"] = True
                r["status"] = SCHEDULED
                r["file"] = r.get("plm_file") or os.path.join(self.dest_dir, file_base(r) + ".ts")
                self._say("%s\n%s – %s" % (NATIVE_FAILED, r.get("channel", ""), r.get("name", "")))
            else:
                r["status"], r["error"] = FAILED, "Enigma nie nagrała tego kanału."
            return True
        if state == "running" and st != RECORDING:
            r["status"] = RECORDING
            return True
        if state == "done" or (state in (None, "waiting") and now >= r["end"]):
            r["status"] = DONE                       # nagrywala Enigma - wynik w jej liscie nagran
            return True
        return False

    # ------------------------------------------------------------ wlasny zapis
    def _begin(self, rec: dict, now: int) -> None:
        folder = os.path.dirname(rec["file"]) or self.dest_dir
        if not compat.media_mounted(folder):
            # po restarcie dekodera USB/HDD montuje sie pozniej - zapis trafilby na flash; nastepny takt sprobuje
            if rec["id"] not in self._warned_disk:
                self._warned_disk.add(rec["id"])
                _log.info("Nagrywanie: folder nagran na niezamontowanym dysku - czekam")
            return
        free = self.free_bytes(os.path.dirname(rec["file"]) or self.dest_dir)
        need = max(0, rec["end"] - now) * EST_BYTES_PER_S
        if free < need + FREE_MARGIN:
            rec["status"] = FAILED
            rec["error"] = "Za mało miejsca na dysku (wolne %s)." % human(free)
            self._say("Nie nagrano „%s”: %s" % (rec["name"], rec["error"]))
            return
        playing = self.playing_getter()
        maxc = self.max_conn_getter()
        if maxc == 1 and playing is not None and playing != rec["sid"]:
            # konto na 1 polaczenie i oglada sie inny kanal: czekamy (dwa watki zrywalyby sobie strumien)
            if rec["id"] not in self._warned:
                self._warned.add(rec["id"])
                self._say(SINGLE_CONN_START % rec["name"])
            return
        try:
            url = self.url_for(rec) if self.url_for is not None else _live_url(self.source_getter(), rec["sid"])
        except Exception as exc:  # noqa: BLE001
            rec["status"] = FAILED
            rec["error"] = "Brak danych dostawcy."
            _log.warning("Nagrywanie: brak adresu: %s", log.mask(str(exc)))
            return
        own = self.downloader or (lambda u, p, s, c: stream_download(u, p, s, c, self.options, self.clock))
        down = self._relay_tee(rec, url, maxc, own)
        if down is None and maxc == 1 and self._relay_running():
            # konto z 1 polaczeniem, przekaznik zajety (inny kanal / film po "Tak"): wlasne polaczenie zrywaloby
            # obraz i nagranie co kilkanascie sekund - czekamy na nastepny takt
            if rec["id"] not in self._warned_relay:
                self._warned_relay.add(rec["id"])
                _log.info("Nagrywanie: przekaznik zajety (konto z 1 polaczeniem) - czekam")
            return
        cancel = threading.Event()
        self._cancels[rec["id"]] = cancel
        rec["status"] = RECORDING
        _write_meta(rec, 0)
        _log.info("Nagrywanie start: kanal %d do %s", rec["sid"], _hm(rec["end"]))
        down = down or own
        compat.run_in_thread(down, url, rec["file"], rec["end"], cancel,
                             on_done=lambda n, r=rec: self._finished(r, n, None),
                             on_error=lambda e, r=rec: self._finished(r, 0, e))

    def _relay_tee(self, rec: dict, url: str, maxc, own) -> Optional[Callable]:
        """B13: dziala przekaznik i (gra przez niego nagrywany kanal albo nic) -> zapis z jego pierscienia, bez
        drugiego polaczenia do dostawcy (konto z 1 polaczeniem zrywalo strumien co ~15 s). Inaczej None."""
        # konto z 1 polaczeniem: sesja innego kanalu bez odtwarzacza (za chwile zamykana) nie zmusza do wlasnego
        # polaczenia. Przy kilku polaczeniach nie - nie ma bramki "playing", przejelibysmy sesje ogladanego
        # kanalu w przerwie na ponowne polaczenie odtwarzacza.
        take_idle = maxc == 1
        try:
            r = self.relay_getter()
            token = r.tee_token(rec["sid"], url, take_idle=take_idle) if r is not None else None
        except Exception as exc:  # noqa: BLE001
            _log.debug("Nagrywanie: przekaznik: %s", log.mask(str(exc)))
            return None
        if not token:
            return None
        fallback = None
        if maxc != 1:
            # konto z kilkoma polaczeniami: gdy przekaznik zajmie inny kanal - dalej wlasnym polaczeniem
            def fallback(p, s, c, u=url):
                return own(u, p, s, c)
        _log.info("Nagrywanie: kanal %d z bufora przekaznika (bez drugiego polaczenia)", rec["sid"])
        return lambda u, p, s, c: r.tee_download(token, p, s, c, clock=self.clock, fallback=fallback,
                                                 take_idle=take_idle)

    def _relay_running(self) -> bool:
        try:
            r = self.relay_getter()
            return bool(r is not None and r.running)
        except Exception:  # noqa: BLE001
            return False

    def _finished(self, rec: dict, written, exc) -> None:
        self._cancels.pop(rec["id"], None)
        rec["bytes"] = int(rec.get("bytes") or 0) + int(written or 0)
        try:
            size = os.path.getsize(rec["file"])
        except OSError:
            size = rec["bytes"]
        if rec.get("status") == RECORDING:
            if exc is not None:
                rec["status"], rec["error"] = FAILED, "Nie można zapisać nagrania – sprawdź dysk."
                _log.warning("Nagrywanie nieudane: %s", log.mask(str(exc)))
            elif self.stopped or int(self.clock()) < rec["end"]:
                rec["status"] = INTERRUPTED
            else:
                rec["status"] = DONE if size else FAILED
        if size:
            _write_meta(rec, size)
        if rec["status"] == DONE:
            self._say("Nagrano: %s – %s" % (rec["channel"], rec["name"]))
        elif rec["status"] == FAILED:
            self._say("Nie nagrano „%s”. %s" % (rec["name"], rec.get("error") or ""))
        if self.stopped and _recorder is not self:
            return       # zastapiony (zmiana ustawien) - recordings.json nalezy juz do nowego rejestratora
        self.save()

    def _say(self, text: str) -> None:
        try:
            self.notify(log.mask(text))
        except Exception as exc:  # noqa: BLE001
            _log.debug("Powiadomienie: %s", exc)

    def _trim(self) -> None:
        now = self.clock()
        active = [r for r in self.records if r.get("status") in (SCHEDULED, RECORDING, INTERRUPTED)]
        old = [r for r in self.records if r not in active and now - r.get("end", 0) < STALE_S]
        self.records = active + old[-KEEP_FINISHED:]


# ====================================================================== pomocnicze

def _minutes(v) -> int:
    try:
        return max(0, int(v)) * 60
    except (TypeError, ValueError):
        return 0


def _need(rec: dict) -> int:
    return max(0, int(rec["end"]) - int(rec["start"])) * EST_BYTES_PER_S


def _hm(ts) -> str:
    return time.strftime("%d.%m %H:%M", time.localtime(int(ts)))


def _live_url(source, sid) -> str:
    """Adres kanalu .ts z biezacego zrodla (sekrety - nie logowac)."""
    if source is None:
        raise RecorderError("Brak źródła Xtream.")
    from . import provider
    return provider.make_url(source, pdata.KIND_LIVE, int(sid), "ts")


def _write_meta(rec: dict, size: int) -> None:
    try:
        compat.ensure_dir(os.path.dirname(rec["file"]))
        compat.atomic_write_text(rec["file"] + ".meta", meta_text(rec, size), 0o644)
    except OSError as exc:
        _log.info("Nagrywanie: plik .meta: %s", exc)


def _active_relay():
    """Eksperymentalny przekaznik, gdy dziala (modul tylko gdy juz zaladowany)."""
    import sys
    mod = sys.modules.get("%s.relay" % __package__)
    r = mod.get_relay() if mod is not None else None
    return r if r is not None and r.running else None


def _cached_max_connections():
    from . import watchdog
    return watchdog.cached_max_connections()


def _playing_stream_id():
    """Numer kanalu IPTV, ktory teraz gra (wg straznika), albo None."""
    try:
        from . import watchdog
        mon = watchdog.get_monitor()
        info = getattr(mon, "info", None) if mon is not None else None
        if not info:
            return None
        return info.get("id") if info.get("id") is not None else -1
    except Exception:  # noqa: BLE001
        return None


_recorder = None
_recorder_lock = threading.Lock()


def get_recorder(session=None) -> Recorder:
    """Wspolny rejestrator; backend Enigmy gdy jest RecordTimer i ustawienie != 'plmaker'."""
    global _recorder
    with _recorder_lock:
        if _recorder is None:
            opts = pdata.load_options()
            session = session or compat.get_session()
            native = NativeBackend(session) if session is not None and NativeBackend.available(session) else None
            _recorder = Recorder(options=opts, native=native)
        return _recorder


def reset_recorder() -> None:
    global _recorder
    with _recorder_lock:
        _recorder = None


def start(session=None) -> Optional[Recorder]:
    """SESSIONSTART (reason 0)."""
    rec = get_recorder(session)
    if not bool(getattr(rec.options, "recorder_enabled", True)):
        return None
    rec.start()
    return rec


def stop() -> None:
    """Zamykanie Enigmy (plugin._on_shutdown)."""
    if _recorder is not None:
        _recorder.stop()


# ====================================================================== WHERE_EVENTINFO: nagraj audycje

def eventinfo_handler(session, service=None, event=None, **kwargs):
    from .epg_catchup import _info, event_info
    if not _feature_on("recorder"):
        # wpis w menu audycji zostaje do restartu Enigmy - po wylaczeniu nic nie planujemy
        _info(session, FEATURE_OFF)
        return
    ev = event_info(event if event is not None else kwargs.get("selectedevent"))
    if ev is None:
        _info(session, "Wybierz audycję w EPG, naciśnij INFO, a potem MENU → %s." % MENU_NAME)
        return
    try:
        rec = get_recorder(session).schedule(service, ev["begin"], ev["begin"] + ev["duration"], ev["name"],
                                             ev.get("plot", ""))
    except RecorderError as exc:
        _info(session, str(exc))
        return
    text = "Zaplanowano nagranie: %s – %s (%s – %s)." % (rec["channel"], rec["name"], _hm(rec["start"]),
                                                         _hm(rec["end"]))
    if rec.get("warning"):
        text += "\n" + rec["warning"]
    _info(session, text)


def _feature_on(name: str) -> bool:
    try:
        from . import experimental
        return experimental.enabled(name)
    except Exception:  # noqa: BLE001
        return False


def plugin_descriptors(PD, options=None) -> list:
    opts = options if options is not None else pdata.load_options()
    if not bool(getattr(opts, "recorder_enabled", True)) or not hasattr(PD, "WHERE_EVENTINFO"):
        return []
    return [PD(name=MENU_NAME, description=MENU_DESCRIPTION, where=PD.WHERE_EVENTINFO, fnc=eventinfo_handler),
            PD(name=LIST_MENU_NAME, description=LIST_MENU_DESCRIPTION, where=PD.WHERE_EVENTINFO,
               fnc=list_handler)]


def list_handler(session, *args, **kwargs):
    """WHERE_EVENTINFO "PLMaker: nagrania…" (B4): lista nagran z anulowaniem i usuwaniem."""
    if not _feature_on("recorder"):
        from .epg_catchup import _info
        _info(session, FEATURE_OFF)
        return
    open_list(session)


def open_list(session, callback=None):
    from . import ui_experimental, uisafe
    return uisafe.open_screen(session, callback, ui_experimental.PLMakerRecordings)
