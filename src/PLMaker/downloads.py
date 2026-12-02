# -*- coding: utf-8 -*-
# PLMaker 2.0 - pobieranie filmow i odcinkow na HDD/USB (UX_SPEC par. 17.10). Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Kolejka, jedno pobieranie naraz, wznawianie przez HTTP Range (plik .part), kontrola wolnego miejsca przed
# startem, ograniczenie predkosci, anulowanie. Nazwy plikow: tylko tytul + rok (albo serial + SxxEyy) -
# nigdy login, haslo ani URL. URL strumienia powstaje dopiero w watku pobierania i nie jest nigdzie zapisywany.
from __future__ import annotations

import os
import re
import shutil
import threading
import time
from typing import Callable, List, Optional

from . import compat, log, provider

logger = log.get_logger(__name__)

DEFAULT_PATH = "/media/hdd/movie"
DEFAULT_MAX_KBPS = 4096           # domyslnie ~4 MB/s, zeby nie zaglodzic ogladanej telewizji
CHUNK = 64 * 1024
MIN_FREE_MARGIN = 200 * 1024 * 1024
UNKNOWN_SIZE_NEED = 2 * 1024 * 1024 * 1024    # rozmiar nieznany: wymagamy co najmniej 2 GB wolnego

QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"
STATUS_TEXT = {QUEUED: "W kolejce", RUNNING: "Pobieranie", DONE: "Gotowe", FAILED: "Błąd",
               CANCELLED: "Anulowano"}


def _opt(options, key, default):
    v = getattr(options, key, default) if options is not None else default
    return default if v in (None, "") else v


def safe_filename(item) -> str:
    """'Matrix (1999).mkv' / 'Serial S01E02 Tytul.mp4' - bez znakow niedozwolonych i bez sekretow."""
    ext = re.sub(r"[^A-Za-z0-9]", "", str(item.get("ext") or "mp4"))[:5] or "mp4"
    if item.get("kind") == "episode":
        base = item.get("series_name") or "Serial"
        s, e = item.get("season"), item.get("episode")
        if s is not None and e is not None:
            base += " S%02dE%02d" % (int(s), int(e))
        title = item.get("title") or ""
        if title and title.lower() not in base.lower():
            base += " " + title
    else:
        base = item.get("title_clean") or item.get("name") or "Film"
        if item.get("year"):
            base += " (%s)" % item["year"]
    base = log.mask(base).replace("***", "")
    base = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", base)
    base = " ".join(base.split()).strip(" .")[:120] or "Film"
    return "%s.%s" % (base, ext.lower())


SINGLE_CONN_PLAYING = "Twoje konto pozwala na 1 połączenie – pobieranie przerwie oglądanie."
SINGLE_CONN_IDLE = "Twoje konto pozwala na 1 połączenie – w trakcie pobierania oglądanie nie zadziała."


def single_connection_warning() -> str:
    """'\\n' + ostrzezenie, gdy konto ma 1 polaczenie (pobieranie zajmie je na caly czas), inaczej ''."""
    try:
        from . import watchdog
        if watchdog.cached_max_connections() != 1:
            return ""
        return "\n" + (SINGLE_CONN_PLAYING if watchdog.iptv_playing() else SINGLE_CONN_IDLE)
    except Exception:  # noqa: BLE001
        return ""


def free_bytes(path: str) -> int:
    p = path
    while p and not os.path.isdir(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    try:
        return int(shutil.disk_usage(p or "/").free)
    except OSError:
        return 0


class Job(object):
    def __init__(self, item: dict, dest_dir: str):
        self.item = dict(item)
        self.key = "%s:%s" % (item.get("kind"), item.get("id"))
        self.filename = safe_filename(item)
        # .part z kluczem pozycji: dwie wersje tego samego filmu (4K/FHD, lektor/napisy) maja te sama nazwe
        # docelowa - wznowienie dokleja tylko do wlasnego strumienia, nigdy do cudzego .part
        self.part_name = "%s.%s-%s.part" % (self.filename, re.sub(r"[^A-Za-z0-9]", "", str(item.get("kind")))[:10],
                                            re.sub(r"[^A-Za-z0-9]", "", str(item.get("id")))[:20])
        self.dest_dir = dest_dir
        self.status = QUEUED
        self.done = 0
        self.total = 0
        self.error = ""
        self.cancel = threading.Event()
        self.started = 0.0

    @property
    def dest(self) -> str:
        return os.path.join(self.dest_dir, self.filename)

    @property
    def part(self) -> str:
        return os.path.join(self.dest_dir, self.part_name)

    @property
    def percent(self) -> int:
        return int(self.done * 100 / self.total) if self.total > 0 else 0

    def line(self) -> str:
        if self.status == RUNNING:
            if self.total:
                return "%d%%  %s / %s" % (self.percent, human(self.done), human(self.total))
            return human(self.done)
        if self.status == FAILED and self.error:
            return "Błąd: %s" % self.error
        return STATUS_TEXT.get(self.status, self.status)


def human(n: int) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%.0f %s" if unit in ("B", "KB") else "%.1f %s") % (n, unit)
        n /= 1024.0
    return "%.1f GB" % n


class DownloadManager(object):
    """Kolejka pobieran. url_for(item) -> URL (wolane w watku pobierania); opener(url, start) ->
    (odpowiedz, rozmiar, wznowiono) - domyslnie provider.open_range. notify(tekst) - powiadomienie."""

    def __init__(self, url_for: Optional[Callable] = None, options=None, opener=None,
                 notify: Optional[Callable[[str], None]] = None, sleep=time.sleep, clock=time.monotonic):
        self.url_for = url_for
        self.options = options
        self.opener = opener
        self.notify = notify or (lambda text: compat.add_popup(text, "info", 5))
        self.sleep = sleep
        self.clock = clock
        self.jobs = []      # type: List[Job]
        self._lock = threading.Lock()
        self._running = None

    # --- konfiguracja
    @property
    def path(self) -> str:
        return compat.path(str(_opt(self.options, "download_path", DEFAULT_PATH)).rstrip("/") or DEFAULT_PATH)

    @property
    def max_bps(self) -> int:
        try:
            kbps = int(_opt(self.options, "download_max_kbps", DEFAULT_MAX_KBPS))
        except (TypeError, ValueError):
            kbps = DEFAULT_MAX_KBPS
        return max(0, kbps) * 1024

    # --- kolejka
    def find(self, item) -> Optional[Job]:
        key = "%s:%s" % (item.get("kind"), item.get("id"))
        with self._lock:
            for j in self.jobs:
                if j.key == key and j.status in (QUEUED, RUNNING):
                    return j
        return None

    def add(self, item) -> tuple:
        """Dodaje do kolejki. (Job albo None, komunikat dla uzytkownika)."""
        if item.get("kind") not in ("vod", "episode") or item.get("id") is None:
            return None, "Tej pozycji nie można pobrać."
        if self.find(item) is not None:
            return None, "Ten film już się pobiera."
        dest = self.path
        if not compat.media_mounted(dest):
            return None, "Brak dysku lub pendrive'a (%s). Podłącz dysk albo zmień folder w Ustawieniach." % dest
        job = Job(item, dest)
        if os.path.isfile(job.dest):
            return None, "Ten film jest już pobrany: %s" % job.filename
        with self._lock:
            self.jobs.append(job)
            busy = self._running is not None
        self._kick()
        warn = single_connection_warning()
        if busy:
            return job, "Dodano do kolejki: %s" % job.filename + warn
        return job, "Pobieranie rozpoczęte: %s" % job.filename + warn

    def cancel(self, job: Job) -> None:
        job.cancel.set()
        with self._lock:
            if job.status == QUEUED:
                job.status = CANCELLED

    def clear_finished(self) -> None:
        with self._lock:
            self.jobs = [j for j in self.jobs if j.status in (QUEUED, RUNNING)]

    def active(self) -> Optional[Job]:
        return self._running

    def snapshot(self) -> List[Job]:
        with self._lock:
            return list(self.jobs)

    # --- wykonanie
    def _kick(self) -> None:
        with self._lock:
            if self._running is not None or compat.shutdown_final():
                return                                 # zamykanie Enigmy: zadnego nowego watku z puli
            job = next((j for j in self.jobs if j.status == QUEUED), None)
            if job is None:
                return
            job.status = RUNNING
            self._running = job
        compat.run_in_thread(self._run, job, on_done=lambda _r, j=job: self._finished(j, None),
                             on_error=lambda e, j=job: self._finished(j, e))

    def _finished(self, job: Job, exc) -> None:
        if exc is not None and job.status == RUNNING:
            job.status = FAILED
            job.error = _user_error(exc)
            logger.warning("Pobieranie %s nieudane: %s", job.filename, log.mask(str(exc)))
        if job.status == DONE:
            self._say("Pobrano: %s" % job.filename)
        elif job.status == FAILED:
            self._say("Nie udało się pobrać %s. %s" % (job.filename, job.error))
        with self._lock:
            self._running = None
        self._kick()

    def _say(self, text: str) -> None:
        try:
            self.notify(log.mask(text))
        except Exception as e:  # noqa: BLE001
            logger.debug("Powiadomienie: %s", e)

    def _run(self, job: Job) -> None:
        """Watek roboczy: pobiera job do .part (z wznawianiem), sprawdza miejsce, na koniec zmienia nazwe."""
        compat.ensure_dir(job.dest_dir)
        start = os.path.getsize(job.part) if os.path.isfile(job.part) else 0
        if self.url_for is None:
            raise provider.FetchError("Brak danych dostawcy.")
        url = self.url_for(job.item)                 # z loginem i haslem - tylko w tej zmiennej
        opener = self.opener or (lambda u, s: provider.open_range(u, self.options, s))
        resp, total, resumed = opener(url, start)
        try:
            if start and not resumed:
                start = 0                              # serwer nie wspiera Range - od poczatku
            job.total = int(total or 0)
            job.done = start
            need = (job.total - start) if job.total else UNKNOWN_SIZE_NEED
            free = free_bytes(job.dest_dir)
            if free and free < need + MIN_FREE_MARGIN:
                job.status = FAILED
                job.error = "Za mało miejsca na dysku (wolne %s, potrzeba %s)." % (human(free), human(need))
                return
            logger.info("Pobieranie: %s (%s, od %s)", job.filename, human(job.total), human(start))
            job.started = self.clock()
            t0, sent = self.clock(), 0
            with open(job.part, "ab" if start else "wb") as f:
                while True:
                    if job.cancel.is_set():
                        job.status = CANCELLED
                        break
                    data = resp.read(CHUNK)
                    if not data:
                        break
                    f.write(data)
                    job.done += len(data)
                    sent += len(data)
                    limit = self.max_bps
                    if limit:
                        ahead = sent / float(limit) - (self.clock() - t0)
                        if ahead > 0.05:
                            self.sleep(min(ahead, 1.0))
        finally:
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass
        if job.status == CANCELLED:
            logger.info("Pobieranie anulowane: %s (plik .part zostaje do wznowienia)", job.filename)
            return
        if job.total and job.done < job.total:
            raise provider.FetchError("Połączenie przerwane (%s z %s)." % (human(job.done), human(job.total)))
        dest = _free_dest(job.dest)                    # inna wersja tego tytulu juz gotowa - nie nadpisujemy
        job.filename = os.path.basename(dest)
        os.replace(job.part, dest)
        job.status = DONE
        logger.info("Pobrano: %s", job.filename)


def _free_dest(dest: str) -> str:
    """Wolna nazwa pliku: 'Matrix (1999).mkv', potem 'Matrix (1999) (2).mkv' itd."""
    if not os.path.exists(dest):
        return dest
    root, ext = os.path.splitext(dest)
    for n in range(2, 1000):
        cand = "%s (%d)%s" % (root, n, ext)
        if not os.path.exists(cand):
            return cand
    raise provider.FetchError("Brak wolnej nazwy pliku: %s" % os.path.basename(dest))


def _user_error(exc) -> str:
    status = getattr(exc, "status", None)
    if status in provider.AUTH_STATUSES:
        return "Dostawca odrzucił login – sprawdź konto."
    if isinstance(exc, OSError) and not isinstance(exc, provider.FetchError):
        return "Nie można zapisać na dysku – sprawdź dysk lub pendrive."
    return "Sprawdź internet i spróbuj ponownie (pobieranie zostanie wznowione)."


_manager = None
_manager_lock = threading.Lock()


def get_manager(url_for=None, options=None) -> DownloadManager:
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = DownloadManager(url_for, options)
        else:
            if url_for is not None:
                _manager.url_for = url_for
            if options is not None:
                _manager.options = options
        return _manager


def reset_manager() -> None:
    global _manager
    with _manager_lock:
        _manager = None
