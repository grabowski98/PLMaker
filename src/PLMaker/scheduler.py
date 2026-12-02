# -*- coding: utf-8 -*-
# PLMaker - automatyczna aktualizacja w tle.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Importy enigma2 tylko przez compat. Ustawienia i stan czytamy przez settings (import leniwy,
# bo settings.save_config() wola get_scheduler().reschedule()).
from __future__ import annotations

import datetime
import sys
import time
from typing import Optional

from . import compat, log
from .model import BusyError, Options

logger = log.get_logger(__name__)

MAX_TIMER_S = 3600          # timer nigdy dluzej niz godzina (dryf zegara, zmiana czasu z NTP)
WINDOW_S = 60               # okno +-60 s wokol terminu
RETRY_S = 300               # ponowienie, gdy worker zajety / odtwarzanie nagrania
WATCH_RETRY_S = 1800        # 1.1.2: ktos oglada -> auto-aktualizacja odlozona o 30 min ...
WATCH_MAX_POSTPONE = 3      # ... najwyzej 3 razy, potem rusza mimo to
EPG_STALE_S = 24 * 3600     # 1.1.2: po starcie dekodera import EPG, gdy dane starsze niz 24 h
EPG_BOOT_EXTRA_S = 180      # import EPG po starcie: opoznienie startowe + 3 min (po nadrobieniu aktualizacji)
EPG_STATE_KEY = "epg_last_import"   # state.json: kiedy PLMaker ostatnio uruchomil import EPG
CLOCK_SANE_TS = 1577836800  # 2020-01-01: wczesniejszy czas = zegar dekodera jeszcze nieustawiony (przed NTP)


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _parse_import_time(head: str) -> int:
    """Poczatek last_import EPGImport -> znacznik czasu albo 0. Formaty: liczba, OpenPLi
    "02.12.2026 - 11:43:12", asctime "Wed Dec  2 11:43:12 2026" (oe-alliance). asctime bez %a/%b
    w strptime - OpenATV ustawia LC_TIME na jezyk GUI, a nazwy sa zawsze angielskie."""
    head = (head or "").strip()
    try:
        return max(0, int(float(head)))
    except ValueError:
        pass
    try:
        return int(time.mktime(time.strptime(head, "%d.%m.%Y - %H:%M:%S")))
    except ValueError:
        pass
    p = head.split()
    if len(p) == 5 and p[1][:3].lower() in _MONTHS:
        h, mi, s = (int(x) for x in p[3].split(":"))
        ts = int(time.mktime((int(p[4]), _MONTHS.index(p[1][:3].lower()) + 1, int(p[2]), h, mi, s, 0, 0, -1)))
        return ts if ts >= CLOCK_SANE_TS else 0
    return 0


def _epgimport_last_import() -> int:
    """Czas ostatniego importu wg EPGImport (config.plugins.extra_epgimport.last_import = "data[, liczba]")
    albo 0. Bez Enigmy / innej wersji EPGImport - 0."""
    try:
        cfgmod = sys.modules.get("Components.config")
        if cfgmod is None:
            return 0
        sect = getattr(cfgmod.config.plugins, "extra_epgimport", None)
        el = getattr(sect, "last_import", None) if sect is not None else None
        text = str(getattr(el, "value", "") or "")
        return _parse_import_time(text.split(",", 1)[0])
    except Exception:  # noqa: BLE001 - cudzy config, dowolny format
        return 0


def epg_last_import() -> int:
    """Najpozniejszy znany import EPG: znacznik PLMaker w state.json albo EPGImport."""
    last = 0
    try:
        from . import settings
        last = int((settings.load_state() or {}).get(EPG_STATE_KEY) or 0)
    except Exception:  # noqa: BLE001
        last = 0
    return max(last, _epgimport_last_import())


def note_epg_import(now: Optional[int] = None) -> None:
    """Zapamietuje uruchomienie importu EPG (state.json) - dla importu po starcie dekodera."""
    try:
        from . import settings
        state = settings.load_state() or {}
        state[EPG_STATE_KEY] = int(now if now is not None else time.time())
        settings.save_state(state)
    except Exception as e:  # noqa: BLE001
        logger.debug("Znacznik importu EPG: %s", log.mask(str(e)))


def epg_import_due_after_boot(now: int, options: Options, last_import: int) -> bool:
    """CZYSTA funkcja: czy po starcie dekodera pobrac program TV (tryb "codziennie", dane > 24 h)."""
    if not getattr(options, "epg_enabled", True) or epg_schedule(options) != "daily":
        return False
    return int(now) - int(last_import or 0) >= EPG_STALE_S


def _clock(value, default):
    """[h, m] / (h, m) / "HH:MM" -> (h, m) w zakresie doby; smieci -> default."""
    t = value if value not in (None, "", []) else default
    if isinstance(t, str) and ":" in t:
        t = t.split(":", 1)
    try:
        h, m = int(t[0]), int(t[1])
    except (TypeError, ValueError, IndexError):
        h, m = default
    return min(max(h, 0), 23), min(max(m, 0), 59)


def _auto_time(options: Options):
    return _clock(getattr(options, "auto_time", None), (4, 30))


def _epg_time(options: Options):
    return _clock(getattr(options, "epg_time", None), (5, 0))


def epg_schedule(options: Options) -> str:
    """'after_update' | 'daily' | 'epgimport' (UX_SPEC S8). Bez pola epg_schedule (config 1.0):
    z epg_run_after_update."""
    sched = getattr(options, "epg_schedule", None)
    if sched in ("after_update", "daily", "epgimport"):
        return sched
    return "after_update" if getattr(options, "epg_run_after_update", True) else "epgimport"


def _local_ts(day: datetime.date, h: int, m: int) -> int:
    # mktime z tm_isdst=-1 sam rozstrzyga czas letni/zimowy
    return int(time.mktime((day.year, day.month, day.day, h, m, 0, 0, 0, -1)))


def compute_next_run(now: int, options: Options, last_run: int) -> int:
    """CZYSTA funkcja: unix ts nastepnej auto-aktualizacji albo 0 (wylaczona)."""
    if not getattr(options, "auto_update", False):
        return 0
    now = int(now)
    last_run = int(last_run or 0)
    delay = max(0, int(getattr(options, "auto_boot_delay", 120) or 0))
    if getattr(options, "auto_mode", "time") == "interval":
        try:
            hours = int(getattr(options, "auto_interval_h", 24))
        except (TypeError, ValueError):
            hours = 24
        hours = max(1, hours)
        return max(last_run + hours * 3600, now + delay)
    # tryb "time"
    h, m = _auto_time(options)
    today = datetime.date.fromtimestamp(now)
    candidates = [_local_ts(today + datetime.timedelta(days=d), h, m) for d in (-1, 0, 1, 2)]
    nxt = min(c for c in candidates if c > now)
    previous = max(c for c in candidates if c <= now) if any(c <= now for c in candidates) else 0
    if getattr(options, "auto_missed", True) and previous and last_run < previous:
        return min(nxt, now + delay)
    return nxt


def compute_next_epg_run(now: int, options: Options) -> int:
    """CZYSTA funkcja: unix ts nastepnego pobrania programu TV przy 'codziennie o godzinie' albo 0."""
    if not getattr(options, "epg_enabled", True) or epg_schedule(options) != "daily":
        return 0
    now = int(now)
    h, m = _epg_time(options)
    today = datetime.date.fromtimestamp(now)
    return min(c for c in (_local_ts(today + datetime.timedelta(days=d), h, m) for d in (0, 1, 2)) if c > now)


# ---------------------------------------------------------------- 2.0: filmy i seriale (osobny harmonogram)
MEDIA_RETRY_S = 3600            # nieudane odswiezenie filmow - ponowienie po godzinie
MEDIA_INTERVAL_S = 12 * 3600    # "co 12 h"


def media_mode(options) -> str:
    mode = str(getattr(options, "media_auto", "daily") or "daily")
    return mode if mode in ("daily", "12", "off") else "daily"


def _media_time(options):
    return _clock(getattr(options, "media_auto_time", None), (3, 30))


def compute_next_media_run(now: int, options, last_run: int, last_ok: bool = True) -> int:
    """CZYSTA funkcja: kiedy odswiezyc filmy i seriale (biblioteka Playera + bukiety trybu zgodnosci).
    0 = wylaczone. Termin <= now = juz pora (w tym nadrobienie po wylaczonym dekoderze)."""
    mode = media_mode(options)
    if mode == "off":
        return 0
    now, last_run = int(now), int(last_run or 0)
    if last_run and not last_ok:
        return last_run + MEDIA_RETRY_S
    if mode == "12":
        return last_run + MEDIA_INTERVAL_S if last_run else now
    h, m = _media_time(options)
    today = datetime.date.fromtimestamp(now)
    slots = [_local_ts(today + datetime.timedelta(days=d), h, m) for d in (-1, 0, 1)]
    previous = max(s for s in slots if s <= now)
    if last_run < previous:
        return previous                  # termin minal (np. dekoder byl wylaczony o 03:30) - nadrabiamy
    return min(s for s in slots if s > now)


def media_update_due(now: int, options, last_run: int, last_ok: bool = True) -> bool:
    nxt = compute_next_media_run(now, options, last_run, last_ok)
    return bool(nxt) and nxt <= int(now)


def _fmt(ts: int) -> str:
    if not ts:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


class AutoUpdateScheduler(object):
    def __init__(self):
        self._timer = None
        self._next = 0
        self._started = False
        self._running = False
        self._epg_timer = None      # drugi timer: program TV "codziennie o godzinie" (UX_SPEC S8)
        self._epg_next = 0
        self._epg_postponed = False  # dzisiejszy import EPG odlozony (trwa aktualizacja) - reschedule go nie kasuje
        self._boot_timer = None     # 1.1.2: jednorazowy import EPG po starcie, gdy dane starsze niz 24 h
        self._boot_epg_at = 0
        self._started_at = 0        # start w tym uruchomieniu Enigmy (import po nim = juz byl)
        self._watch_postponed = 0   # ile razy odlozono auto-aktualizacje, bo ktos oglada
        self._ran_slot = 0          # termin, dla ktorego ostatnio wystartowala auto-aktualizacja

    # --- dostep do ustawien (leniwie: settings importuje scheduler)
    @staticmethod
    def _options() -> Options:
        from . import settings
        return settings.get_options()

    @staticmethod
    def _last_run() -> int:
        from . import settings
        try:
            state = settings.load_state() or {}
            return int(state.get("last_run") or state.get("last_update") or 0)
        except Exception:
            return 0

    def _ensure_timer(self):
        if self._timer is None:
            self._timer = compat.new_timer(self._on_timer)
        return self._timer

    def _arm(self, seconds: int) -> None:
        t = self._ensure_timer()
        try:
            t.stop()
        except Exception:
            pass
        t.startLongTimer(int(max(1, min(MAX_TIMER_S, seconds))))

    # --- API
    def start(self) -> None:
        self._started = True
        if not self._started_at:
            self._started_at = int(time.time())
        self.reschedule()
        self._arm_boot_epg()

    def stop(self) -> None:
        self._started = False
        self._next = 0
        self._epg_next = 0
        self._epg_postponed = False
        self._boot_epg_at = 0
        for t in (self._timer, self._epg_timer, self._boot_timer):
            if t is not None:
                try:
                    t.stop()
                except Exception:
                    pass

    def next_run(self) -> int:
        return self._next

    def next_epg_run(self) -> int:
        return self._epg_next

    # --- program TV codziennie o godzinie
    def _arm_epg(self, seconds: int) -> None:
        if self._epg_timer is None:
            self._epg_timer = compat.new_timer(self._on_epg_timer)
        try:
            self._epg_timer.stop()
        except Exception:
            pass
        self._epg_timer.startLongTimer(int(max(1, min(MAX_TIMER_S, seconds))))

    def _reschedule_epg(self, options: Options, now: int, after: int = 0) -> None:
        """after: licz termin dopiero po tej chwili (po wykonanym imporcie - nie drugi raz w oknie)."""
        nxt = compute_next_epg_run(max(now, after), options)
        if self._epg_postponed and not after and self._epg_next and nxt:
            # odlozony dzisiejszy termin czeka na koniec aktualizacji - nie nadpisujemy go jutrem
            self._arm_epg(max(1, self._epg_next - now))
            return
        self._epg_postponed = False
        self._epg_next = nxt
        if not self._epg_next:
            if self._epg_timer is not None:
                try:
                    self._epg_timer.stop()
                except Exception:
                    pass
            return
        logger.info("Nastepne pobranie programu TV: %s", _fmt(self._epg_next))
        self._arm_epg(self._epg_next - now)

    def _postpone_epg(self, reason: str) -> None:
        self._epg_next = int(time.time()) + RETRY_S
        logger.info("Pobranie programu TV przesuniete o %d s: %s", RETRY_S, reason)
        self._arm_epg(RETRY_S)
        self._epg_postponed = True

    def _on_epg_timer(self) -> None:
        if not self._started:
            return
        if compat.is_shutting_down():
            if not compat.shutdown_final():
                self._arm_epg(RETRY_S)               # pytanie o restart ('Nie'): termin _epg_next bez zmian
            return
        now = int(time.time())
        if not self._epg_next:
            self.reschedule()
            return
        if self._epg_next < CLOCK_SANE_TS <= now:
            # termin liczony przed ustawieniem zegara (start z 1970, potem NTP) - liczymy od nowa,
            # bez importu o przypadkowej godzinie
            self._epg_postponed = False
            try:
                self._reschedule_epg(self._options(), now)
            except Exception as e:  # noqa: BLE001
                logger.warning("Program TV: blad harmonogramu: %s", log.mask(str(e)))
                self._postpone_epg("brak ustawien")
            return
        if now < self._epg_next - WINDOW_S:
            self._arm_epg(self._epg_next - now)
            return
        try:
            options = self._options()
        except Exception as e:
            logger.warning("Program TV: brak ustawien (%s)", log.mask(str(e)))
            self._postpone_epg("brak ustawien")
            return
        if not options.epg_enabled or epg_schedule(options) != "daily":
            self._reschedule_epg(options, now)
            return
        from . import worker
        if worker.get_worker().is_running() or self._running:
            # import w trakcie zapisu bukietow wczytalby stare refy - po aktualizacji
            self._postpone_epg("trwa aktualizacja")
            return
        from . import epg
        try:
            if epg.sources_deselected():
                logger.info("Program TV: zrodla PLMaker odznaczone w EPGImport - pominieto")
            elif epg.trigger_import():
                note_epg_import(now)
                logger.info("Program TV: uruchomiono pobieranie wg harmonogramu")
        except Exception as e:  # noqa: BLE001 - blad cudzego pluginu nie moze wywrocic GUI
            logger.warning("Program TV: blad uruchamiania importu: %s", log.mask(str(e)))
        # nastepny termin liczony od chwili po oknie (zeby nie wystartowac drugi raz tego samego dnia)
        self._reschedule_epg(options, now, max(now, self._epg_next) + WINDOW_S + 1)

    # --- program TV po starcie dekodera (1.1.2, UX_SPEC §14.7): niezalezny od aktualizacji kanalow,
    #     tylko uruchamia EPGImport w tle (nigdy restart GUI)
    def _arm_boot_epg(self) -> None:
        if self._boot_epg_at:
            return                          # juz zaplanowany / wykonany w tym uruchomieniu
        try:
            delay = int(getattr(self._options(), "auto_boot_delay", 120) or 120)
        except Exception:  # noqa: BLE001
            delay = 120
        delay = max(30, delay) + EPG_BOOT_EXTRA_S
        self._boot_epg_at = int(time.time()) + delay
        if self._boot_timer is None:
            self._boot_timer = compat.new_timer(self._on_boot_epg_timer)
        try:
            self._boot_timer.stop()
        except Exception:
            pass
        self._boot_timer.startLongTimer(int(max(1, min(MAX_TIMER_S, delay))))

    def _on_boot_epg_timer(self) -> None:
        if not self._started or not self._boot_epg_at:
            return
        if compat.is_shutting_down():
            if not compat.shutdown_final():
                self._boot_timer.startLongTimer(RETRY_S)   # pytanie o restart ('Nie'): sprobujemy pozniej
            return
        now = int(time.time())
        if now < self._boot_epg_at - WINDOW_S:
            self._boot_timer.startLongTimer(int(max(1, min(MAX_TIMER_S, self._boot_epg_at - now))))
            return
        try:
            options = self._options()
        except Exception as e:  # noqa: BLE001
            logger.warning("Program TV po starcie: brak ustawien (%s)", log.mask(str(e)))
            return
        last_import = epg_last_import()
        if now < last_import:
            # zegar jeszcze nie ustawiony (start z 1970 przed NTP) - sprawdzimy ponownie pozniej
            self._boot_epg_at = now + RETRY_S
            self._boot_timer.startLongTimer(RETRY_S)
            return
        reason = "dane starsze niz 24 h"
        if not epg_import_due_after_boot(now, options, last_import):
            if not self._epg_cache_empty(options, last_import):
                return
            reason = "pusty cache EPG (np. nowy obraz albo kopia bez epg.dat)"
        from . import worker
        if worker.get_worker().is_running() or self._running:
            logger.info("Program TV po starcie przesuniety o %d s: trwa aktualizacja", RETRY_S)
            self._boot_epg_at = now + RETRY_S
            self._boot_timer.startLongTimer(RETRY_S)
            return
        from . import epg
        try:
            if not epg.has_enabled_sources():
                logger.info("Program TV po starcie: brak zaznaczonych zrodel PLMaker w EPGImport - pominieto")
            elif epg.trigger_import():
                note_epg_import(now)
                logger.info("Program TV po starcie: %s - uruchomiono pobieranie", reason)
        except Exception as e:  # noqa: BLE001 - blad cudzego pluginu nie moze wywrocic GUI
            logger.warning("Program TV po starcie: blad uruchamiania importu: %s", log.mask(str(e)))

    def _epg_cache_empty(self, options: Options, last_import: int) -> bool:
        """Znacznik importu swiezy, ale cache EPG Enigmy pusty dla kanalow PLMaker (migracja obrazu, przywrocona
        kopia state.json/settings bez epg.dat). Nie wiadomo (PC, brak API) = False - jak dotad."""
        if not getattr(options, "epg_enabled", True) or epg_schedule(options) not in ("daily", "after_update"):
            return False
        if self._started_at >= CLOCK_SANE_TS and last_import >= self._started_at:
            return False                    # import juz ruszyl w tym uruchomieniu (np. po aktualizacji)
        from . import epg
        try:
            if epg.import_status()[0]:
                return False
            refs = epg.sample_mapped_refs()
            if not refs:
                return False
            has = compat.epg_cache_has_events(refs)
        except Exception as e:  # noqa: BLE001
            logger.debug("Program TV po starcie: stan cache EPG: %s", log.mask(str(e)))
            return False
        if has is False:
            logger.info("Program TV po starcie: brak audycji w cache EPG dla %d sprawdzonych kanalow", len(refs))
        return has is False

    def reschedule(self) -> None:
        if not self._started or compat.is_shutting_down():
            return
        try:
            options = self._options()
        except Exception as e:
            logger.warning("Auto-aktualizacja: brak ustawien (%s)", log.mask(str(e)))
            self._next = 0
            return
        now = int(time.time())
        try:
            self._reschedule_epg(options, now)
        except Exception as e:  # noqa: BLE001 - harmonogram EPG nie moze zablokowac auto-aktualizacji
            logger.warning("Program TV: blad harmonogramu: %s", log.mask(str(e)))
        last_run, base = self._last_run(), now
        slot = self._ran_slot
        if slot and last_run >= slot - WINDOW_S:
            # aktualizacja wystartowana w oknie przed terminem (timer o kilka s za wczesnie) mogla skonczyc sie
            # przed nim - to byl przebieg TEGO terminu, nie liczymy go drugi raz (ani jako "pominiety")
            last_run, base = max(last_run, slot), max(now, slot + 1)
        self._next = compute_next_run(base, options, last_run)
        if not self._next:
            if self._timer is not None:
                try:
                    self._timer.stop()
                except Exception:
                    pass
            logger.info("Auto-aktualizacja wylaczona")
            return
        logger.info("Nastepna auto-aktualizacja: %s", _fmt(self._next))
        self._arm(self._next - now)

    def _postpone(self, reason: str, seconds: int = RETRY_S) -> None:
        self._next = int(time.time()) + seconds
        logger.info("Auto-aktualizacja przesunieta o %d s: %s", seconds, reason)
        self._arm(seconds)

    @staticmethod
    def _watching_reason() -> str:
        """1.1.2 (UX_SPEC §14.8): ktos oglada = dekoder poza czuwaniem (wlaczony obraz, zmiany kanalow).
        Bez modulu Screens.Standby (PC/testy) nie wiadomo - "" (nie odkladamy)."""
        standby = sys.modules.get("Screens.Standby")
        if standby is None:
            return ""
        if getattr(standby, "inStandby", None):
            return ""
        return "dekoder nie jest w trybie czuwania (ktoś ogląda)"

    @staticmethod
    def _busy_reason() -> str:
        """Powod odlozenia aktualizacji (pusty = mozna). Odtwarzanie nagrania poza standby."""
        standby = sys.modules.get("Screens.Standby")
        in_standby = bool(getattr(standby, "inStandby", None)) if standby is not None else False
        if in_standby:
            return ""
        session = compat.get_session()
        if session is None:
            return ""
        try:
            ref = session.nav.getCurrentlyPlayingServiceReference()
            path = ref.getPath() if ref is not None else ""
        except Exception:
            path = ""
        if path and not path.lower().startswith(("http://", "https://")) and path.startswith("/"):
            return "odtwarzane jest nagranie"
        return ""

    def _on_timer(self) -> None:
        if not self._started:
            return
        if compat.is_shutting_down():
            if not compat.shutdown_final():
                self._arm(RETRY_S)                   # pytanie o restart ('Nie'): termin _next bez zmian
            return
        now = int(time.time())
        if not self._next:
            self.reschedule()
            return
        if self._next < CLOCK_SANE_TS <= now:
            # termin liczony przed ustawieniem zegara (start z 1970, potem NTP) - liczymy od nowa;
            # naprawde pominiety termin nadrobi compute_next_run (auto_missed)
            logger.info("Auto-aktualizacja: zmiana czasu systemowego - termin liczony od nowa")
            self.reschedule()
            return
        if now < self._next - WINDOW_S:
            self._arm(self._next - now)      # jeszcze za wczesnie (timer max 1 h)
            return
        try:
            options = self._options()
        except Exception as e:
            logger.warning("Auto-aktualizacja: brak ustawien (%s)", log.mask(str(e)))
            self._postpone("brak ustawien")
            return
        if not options.auto_update:
            self.reschedule()
            return
        from . import worker
        w = worker.get_worker()
        if w.is_running() or self._running:
            self._postpone("trwa inna aktualizacja")
            return
        reason = self._busy_reason()
        if reason:
            self._postpone(reason)
            return
        watching = self._watching_reason()
        if watching and self._watch_postponed < WATCH_MAX_POSTPONE:
            self._watch_postponed += 1
            self._postpone("%s (%d/%d)" % (watching, self._watch_postponed, WATCH_MAX_POSTPONE), WATCH_RETRY_S)
            return
        if watching:
            logger.info("Auto-aktualizacja mimo ogladania: odlozona juz %d razy", self._watch_postponed)
        self._watch_postponed = 0
        from . import settings
        source = settings.load_source()
        if not (source.link or "").strip():
            logger.warning("Auto-aktualizacja pominieta: brak skonfigurowanego zrodla")
            # bez zrodla nie ma sensu probowac co 5 minut - nastepny termin liczony jak po wykonaniu
            # (od chwili po terminie: timer w oknie przed terminem nie moze trafic znow w ten sam)
            done_at = max(now, self._next)
            self._next = compute_next_run(done_at + 1, options, done_at)
            if self._next:
                self._arm(self._next - now)
            return
        req = worker.UpdateRequest(mode="auto", options=options, source=source, apply=True,
                                   scope=worker.SCOPE_CHANNELS)      # 2.0: filmy i seriale - osobny harmonogram
        self._running = True
        slot, prev_slot = self._next, self._ran_slot
        self._ran_slot = slot
        try:
            logger.info("Start auto-aktualizacji")
            w.start(req, None, self._on_done)
        except BusyError:
            self._running = False
            self._ran_slot = prev_slot
            self._postpone("trwa inna aktualizacja")
        except Exception as e:
            self._running = False
            self._ran_slot = prev_slot
            logger.error("Auto-aktualizacja nie wystartowala: %s", log.mask(str(e)))
            done_at = max(now, slot)
            self._next = compute_next_run(done_at + 1, options, done_at)
            if self._next:
                self._arm(self._next - now)

    def _on_done(self, result) -> None:
        self._running = False
        if result is not None:
            logger.info("Auto-aktualizacja zakonczona: %s",
                        "OK" if result.ok else log.mask(result.error or "blad"))
        # worker zapisal state.json (last_run) i pokazal popup - liczymy kolejny termin
        self.reschedule()


_scheduler = None  # type: Optional[AutoUpdateScheduler]


def get_scheduler() -> AutoUpdateScheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = AutoUpdateScheduler()
    return _scheduler
