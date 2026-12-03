# -*- coding: utf-8 -*-
# PLMaker 2.0 - straznik zamrozonego strumienia IPTV i wznawianie filmow z bukietow (UX_SPEC par. 17.1, 17.9).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Dziala w tle od startu sesji, bez konfiguracji:
# - nasluchuje zdarzen session.nav (start/stop/EOF/zmiana info) i tylko gdy gra usluga IPTV
#   (4097/5001/5002/8193 z adresem http) uruchamia eTimer co 2 s;
# - brak postepu pozycji (PTS) albo brak obrazu z dekodera przez N s (domyslnie 10) -> zatrzymanie i ponowne
#   uruchomienie tej samej uslugi; film: najwyzej 3 proby na 2 minuty (3 s, 8 s, 15 s); kanal na zywo (i kazda
#   usluga na koncie z 1 polaczeniem): pierwsza proba po 10 s, potem 15, 20, 30, 30... s przez 5 minut - panel
#   liczy jeszcze stare polaczenie i szybka proba od razu dostaje EOF; przy max=1 przed proba jedno zapytanie
#   o active_cons (watchdog_check_cons); pierwsza proba 0 s = od razu, potem 3, 10, 15, 20, 30 s; komunikat w rogu bez przejmowania pilota; 60 s dobrego odtwarzania zeruje licznik;
#   film wraca na zapamietana pozycje;
# - film/odcinek z bukietu (adres /movie/ lub /series/): pozycja zapisywana przy wyjsciu, przy ponownym
#   wlaczeniu automatyczne wznowienie (z komunikatem). PLMaker Player robi to sam - wtedy nic nie robimy.
# - 01.12.2026 (test na dekoderze): gdy gra wlasny odtwarzacz PLMaker Player (pdata.player_active()), film,
#   odcinek i archiwum TV nie sa w ogole pilnowane (bez wykrywania zaciec i bez ponownych uruchomien) -
#   przewijanie archiwum to ponowne otwarcie strumienia, a pauza zatrzymuje strumien; bledy obsluguje Player.
#   Film z bukietu: skok pozycji (przewijanie przez uzytkownika) daje dodatkowy czas, zaciecie to tylko brak
#   postepu pozycji w stanie "odtwarzanie" przez N s. Kanaly na zywo - bez zmian.
# W logu nigdy nie ma adresu strumienia (tylko rodzaj i numer).
from __future__ import annotations

import time
from typing import Optional

from . import compat, log
from . import player as pdata

logger = log.get_logger(__name__)

TICK_MS = 2000
DEFAULT_SECONDS = 10
MAX_RESTARTS = 3
RESTART_WINDOW_S = 120
RESTART_DELAY_MS = 400       # najkrotsza przerwa (gdy RESTART_BACKOFF_MS sie skonczy - nie powinno)
RESTART_BACKOFF_MS = (3000, 8000, 15000)   # przerwa przed proba 1, 2, 3 (serwer IPTV ma czas sie podniesc)
GOOD_RESET_S = 60            # tyle sekund plynnego odtwarzania zeruje licznik prob
RESUME_TRIES = 20            # 20 x 2 s - czekanie, az film da sie przewinac
# Kanal na zywo (i kazda usluga przy koncie z 1 polaczeniem): panel dostawcy liczy jeszcze stare polaczenie
# przez kilkanascie sekund - szybkie proby dostaja od razu EOF. Pierwsza proba po watchdog_first_delay s,
# potem 15, 20, 30, 30... s, az do watchdog_max_minutes od pierwszego urwania (test na dekoderze, max=1).
LIVE_FIRST_DELAY_S = 10
CONS_TIMEOUT_S = 15           # tyle czekamy na odpowiedz panelu (polaczenia) zanim i tak wlaczymy kanal
LIVE_NEXT_DELAYS_S = (15, 20, 30)
# watchdog_first_delay = 0 (od razu, jak przelaczenie kanalu): kolejne proby 3, 10, 15, 20, 30, 30... s
LIVE_IMMEDIATE_DELAYS_S = (0, 3, 10, 15, 20, 30)
LIVE_MAX_MINUTES = 5
# B10 (test na dekoderze 01.12.2026): konto z 1 polaczeniem, panel liczy jeszcze stare polaczenie - czekamy na wolne
# miejsce (ponowne pytanie co SLOT_WAIT_S), zamiast zuzywac kolejne proby; limit watchdog_max_minutes zostaje.
SLOT_WAIT_S = 10
# B9 (test na dekoderze): po restarcie dekodera nic nie gralo az do recznego przelaczenia. Zabezpieczenie: gdy po
# BOOT_CHECK_S od startu nie gra zadna usluga, a ostatni kanal (config.tv.lastservice) to IPTV - wlaczamy go.
BOOT_CHECK_S = 30
BOOT_CHECK_TRIES = 2
RESUMED_AFTER_S = 4          # tyle sekund obrazu po probie = "Wznowiono"
TOAST_S = 4
SEEK_JUMP_S = 15             # zmiana pozycji wieksza niz tyle na takt = przewijanie (nie zaciecie)
START_GRACE_S = 8            # przed pierwsza klatka/pozycja: kanal IPTV czesto startuje 2-6 s - nie restartujemy
RELAY_MARGIN_S = 15          # eksperymentalny przekaznik: sam laczy sie ponownie - straznik czeka dluzej
# Nagrywanie IPTV timerem Enigmy: sprawdzane w watku GUI co tyle ms (iptv_recording() czyta tylko flage - test
# strumieni w tle nie otwiera drugiego polaczenia na koncie z 1 polaczeniem w trakcie nagrania).
REC_CHECK_MS = 10000
_native_recording = [False]

# iPlayableService (enigma) - wartosci zapasowe, gdy modul niedostepny
_EV_FALLBACK = {"evStart": 0, "evEnd": 1, "evTunedIn": 2, "evTuneFailed": 3, "evUpdatedEventInfo": 4,
                "evUpdatedInfo": 5, "evNewProgramInfo": 6, "evEOF": 7, "evSOF": 8, "evCuesheetChanged": 9,
                "evStopped": 18}


def _events():
    try:
        from enigma import iPlayableService
        return dict((k, getattr(iPlayableService, k, v)) for k, v in _EV_FALLBACK.items())
    except Exception:  # noqa: BLE001
        return dict(_EV_FALLBACK)


def _options():
    try:
        from . import settings
        return settings.get_options()
    except Exception:  # noqa: BLE001
        return None


def cached_max_connections() -> Optional[int]:
    """max_connections z ostatniej aktualizacji (state.json, bez zapytania do panelu). None gdy nieznane."""
    try:
        from . import settings
        acc = settings.load_state().get("account")
        v = acc.get("max_connections") if isinstance(acc, dict) else None
        return int(v) if v not in (None, "") else None
    except Exception:  # noqa: BLE001
        return None


def iptv_playing() -> bool:
    """Gra (albo jest wlasnie wznawiana) usluga IPTV - wedlug straznika."""
    mon = _monitor
    return mon is not None and getattr(mon, "info", None) is not None


def _native_iptv_recording(session) -> bool:
    """TYLKO watek GUI: trwa timer nagrywania Enigmy (RecordTimer, stan 2 = StateRunning) na usludze IPTV
    (4097/5001/5002/8193 z adresem http)."""
    rt = getattr(getattr(session, "nav", None), "RecordTimer", None)
    for t in list(getattr(rt, "timer_list", None) or ()):
        try:
            if int(getattr(t, "state", 0)) != 2:
                continue
        except (TypeError, ValueError):
            continue
        if pdata.parse_iptv_ref(str(getattr(t, "service_ref", ""))) is not None:
            return True
    return False


def iptv_recording() -> bool:
    """Trwa nagrywanie IPTV: timer Enigmy (flaga z watku GUI, SessionMonitor._recTick), rejestrator PLMaker albo
    nagrywanie przez przekaznik (B13). Bez wywolan API Enigmy - bezpieczne z watku tla."""
    import sys
    if _native_recording[0]:
        return True
    mod = sys.modules.get("%s.relay" % __package__)
    try:
        r = mod.get_relay() if mod is not None else None
        if r is not None and r.running and r.recording_url() is not None:
            return True
    except Exception:  # noqa: BLE001
        pass
    mod = sys.modules.get("%s.recorder" % __package__)
    rec = getattr(mod, "_recorder", None) if mod is not None else None
    try:
        if rec is not None and any(r.get("status") == mod.RECORDING for r in rec.list()):
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def single_connection_busy() -> bool:
    """Konto z 1 polaczeniem i trwa ogladanie albo nagrywanie IPTV: drugie polaczenie (test strumieni, pobieranie)
    przerwaloby obraz albo nagranie."""
    return (iptv_playing() or iptv_recording()) and cached_max_connections() == 1


def _check_connections(options):
    """Watek roboczy: (active_cons, max_connections) z player_api albo None. Jedno zapytanie, bez ponowien."""
    si = pdata.load_source()
    if si is None:
        return None
    from . import provider
    http = provider.HttpClient(options, None)
    http.retries = 0
    http.timeout_connect = min(http.timeout_connect, 5)
    http.timeout_read = min(http.timeout_read, 8)
    info = pdata.fetch_account_status(si, http)
    if not info.get("http_ok"):
        return None
    return info.get("active_cons"), info.get("max_connections")


def _account_expired() -> str:
    """Komunikat, gdy zapamietane konto jest po terminie (zamiast samego 'wznawiam')."""
    try:
        from . import settings
        exp = int((settings.load_state().get("account") or {}).get("exp_date") or 0)
    except Exception:  # noqa: BLE001
        return ""
    if exp <= 0 or exp > time.time():
        return ""
    return "Konto wygasło – dostawca nie daje obrazu. Przedłuż konto."


class _Toast(object):
    """Maly komunikat bez przejmowania pilota (instantiateDialog bez exec, MessageBox bez akcji) - jak
    ZapError w OpenATV. Gdy sie nie da: Notifications.AddPopup z limitem czasu."""

    def __init__(self, session):
        self.session = session
        self.dlg = None
        self.timer = None

    def __call__(self, text, seconds=TOAST_S):
        text = log.mask(text)
        try:
            from Screens.MessageBox import MessageBox
        except ImportError:
            logger.info("Komunikat: %s", text)
            return
        try:
            self.hide()
            dlg = self.session.instantiateDialog(MessageBox, text=text, type=MessageBox.TYPE_INFO, timeout=-1,
                                                 enable_input=False)
            dlg.show()
            self.dlg = dlg
            if self.timer is None:
                self.timer = compat.new_timer(self.hide)
            self.timer.start(int(seconds) * 1000, True)
        except Exception as e:  # noqa: BLE001 - starszy obraz: zwykly popup z limitem czasu
            logger.debug("Komunikat w rogu niedostepny: %s", log.mask(str(e)))
            compat.add_popup(text, "info", int(seconds))

    def hide(self):
        if self.timer is not None:
            try:
                self.timer.stop()
            except Exception:  # noqa: BLE001
                pass
        dlg, self.dlg = self.dlg, None
        if dlg is None:
            return
        try:
            dlg.hide()
            self.session.deleteDialog(dlg)
        except Exception as e:  # noqa: BLE001
            logger.debug("Komunikat: zamkniecie: %s", log.mask(str(e)))


def _ref_str(ref) -> str:
    try:
        return ref.toString() if ref is not None else ""
    except Exception:  # noqa: BLE001
        return ""


class SessionMonitor(object):
    """Jeden obiekt na sesje: watchdog + wznawianie VOD z bukietow. Bezpieczny no-op bez Enigmy."""

    def __init__(self, session, options_getter=None, clock=time.monotonic, store_getter=None, notify=None,
                 max_conn_getter=None, cons_check=None, last_service_getter=None):
        self.session = session
        self.clock = clock
        self._options_getter = options_getter or _options
        self._store_getter = store_getter or pdata.get_store
        self._toast = None
        if notify is None:
            self._toast = _Toast(session)
            notify = self._toast
        self._notify = notify
        self._max_conn_getter = max_conn_getter or cached_max_connections
        # cons_check(options) -> (active, max) albo None; wolane w watku, najwyzej raz na probe
        self._cons_check = _check_connections if cons_check is None else cons_check
        self._last_service_getter = last_service_getter or _last_service
        self.boot_timer = None
        self.boot_tries = 0
        self.rec_timer = None
        self.ev = _events()
        self.timer = compat.new_timer(self.tick)
        self.restart_timer = compat.new_timer(self._restartPlay)
        self.hooked = False
        self.enabled = True
        self.seconds = DEFAULT_SECONDS
        self.first_delay = LIVE_FIRST_DELAY_S
        self.max_minutes = LIVE_MAX_MINUTES
        self.check_cons = True           # watchdog_check_cons: pytaj panel o active_cons przed proba
        self.bouquet_resume = True
        self.failover_on = False         # eksperymentalne: zrodlo zapasowe (domyslnie wylaczone)
        self.relay_give_up = 0           # eksperymentalne: przekaznik - jego limit czekania na dostawce (s)
        self._alt_timer = None
        self._alt_ref = None
        self._gen = 0
        self._reset(None, "")

    def _reset(self, info, refstr):
        self._gen += 1                   # unieważnia odpowiedzi z watku sprawdzania polaczen
        self.max_conn = None             # z state.json przy starcie uslugi IPTV
        self.outage_start = None         # dluga seria prob (kanal na zywo / konto z 1 polaczeniem)
        self.attempt = 0
        self.gave_up = False
        self.await_resumed = False
        self.cons_checked = 0            # numer proby, dla ktorej juz pytalismy panel
        self._slot_said = False          # komunikat "czekam na wolne polaczenie" juz pokazany
        self.info = info                 # pdata.parse_iptv_ref (z URL-em - nie logowac)
        self.refstr = refstr
        self.ref = None
        self.last_pts = None
        self.last_progress = self.clock()
        self.restarts = []               # czasy prob (okno 2 min)
        self.good_since = None           # od kiedy odtwarzanie idzie bez zaciec (zerowanie licznika prob)
        self.restarting = False
        self.pending_seek = 0
        self.seek_tries = 0
        self.pos = 0
        self.length = 0
        self.resume_item = None
        self.limit_logged = False
        self._announce_resume = False
        self.pts_seen = False        # dekoder kiedykolwiek podal pozycje > 0 (inaczej oceniamy po obrazie)
        self.ever_progressed = False  # od startu uslugi byl juz obraz/postep (inaczej okres startowy)
        self.seek_grace_until = 0.0  # po przewinieciu przez uzytkownika: bez oceny zaciec do tej chwili

    # ------------------------------------------------------------ podpiecie
    def start(self) -> bool:
        nav = getattr(self.session, "nav", None)
        events = getattr(nav, "event", None)
        if not isinstance(events, list):
            logger.debug("Watchdog: brak session.nav.event - wylaczony")
            return False
        if self._onEvent not in events:
            events.append(self._onEvent)
        self.hooked = True
        self._loadOptions()
        self._evaluate()
        if self.boot_timer is None and self.boot_tries == 0:
            self.boot_timer = compat.new_timer(self._bootCheck)
            self.boot_timer.start(BOOT_CHECK_S * 1000, True)
        if self.rec_timer is None:
            self.rec_timer = compat.new_timer(self._recTick)
        self.rec_timer.start(REC_CHECK_MS, False)
        self._recTick()
        logger.info("Watchdog strumienia: wlaczony=%s, prog %d s", self.enabled, self.seconds)
        return True

    def stop(self) -> None:
        """Idempotentne: mozna wolac wiele razy (sessionstart reason=1 i hak zamykania reaktora)."""
        self._finishCurrent()
        events = getattr(getattr(self.session, "nav", None), "event", None)
        if isinstance(events, list) and self._onEvent in events:
            events.remove(self._onEvent)
        self.hooked = False
        self._stopTimers()
        self._stopRecTimer()
        _native_recording[0] = False
        self._gen += 1
        self.restarting = False
        if self._toast is not None:
            self._toast.hide()

    def _quiesce(self):
        """Zamykanie Enigmy: bez prob i timerow (stop() zrobi reszte w haku zamykania)."""
        self.restarting = False
        self._stopTimers()
        self._stopRecTimer()

    def _stopRecTimer(self):
        """rec_timer tylko przy stop()/zamykaniu: _stopTimers wolane jest tez przy przejsciu na kanal DVB albo
        w czuwanie - a wlasnie wtedy timer Enigmy czesto nagrywa IPTV w tle (flaga musi sie odswiezac)."""
        t = getattr(self, "rec_timer", None)
        if t is not None:
            try:
                t.stop()
            except Exception:  # noqa: BLE001
                pass

    def _stopTimers(self):
        for t in (self.timer, self.restart_timer, self._alt_timer, getattr(self, "boot_timer", None)):
            if t is None:
                continue
            try:
                t.stop()
            except Exception:  # noqa: BLE001
                pass

    def _loadOptions(self):
        opts = self._options_getter()
        self.enabled = bool(pdata._opt(opts, "watchdog_enabled", True))
        try:
            self.seconds = max(2, min(120, int(pdata._opt(opts, "watchdog_seconds", DEFAULT_SECONDS))))
        except (TypeError, ValueError):
            self.seconds = DEFAULT_SECONDS
        try:
            self.first_delay = max(0, min(60, int(pdata._opt(opts, "watchdog_first_delay", LIVE_FIRST_DELAY_S))))
        except (TypeError, ValueError):
            self.first_delay = LIVE_FIRST_DELAY_S
        try:
            self.max_minutes = max(1, min(30, int(pdata._opt(opts, "watchdog_max_minutes", LIVE_MAX_MINUTES))))
        except (TypeError, ValueError):
            self.max_minutes = LIVE_MAX_MINUTES
        self.check_cons = bool(pdata._opt(opts, "watchdog_check_cons", True))
        self.bouquet_resume = bool(pdata._opt(opts, "bouquet_resume", True))
        self.failover_on = bool(pdata._opt(opts, "failover_enabled", False))
        try:
            self.relay_give_up = int(pdata._opt(opts, "relay_give_up_s", 0))                 if pdata._opt(opts, "relay_enabled", False) else 0
        except (TypeError, ValueError):
            self.relay_give_up = 0

    # ------------------------------------------------------------ zdarzenia
    def _onEvent(self, ev):
        try:
            if compat.is_shutting_down():
                if compat.shutdown_final():
                    self._quiesce()
                return                   # samo pytanie o restart ('Nie' wraca do pracy): timery zostaja
            if self.restarting:
                # czekamy z ponowna proba (do 15 s) - jesli w tym czasie uzytkownik przelaczyl kanal,
                # rezygnujemy z proby i zajmujemy sie nowa usluga
                if ev == self.ev["evStart"] and self._userZapped():
                    self._cancelRestart()
                    self._loadOptions()
                    self._evaluate()
                return
            if ev == self.ev["evEOF"]:
                self._onEof()
                return
            if ev == self.ev["evStart"]:
                self._loadOptions()
                if self.gave_up:
                    # uzytkownik sam wlaczyl kanal ponownie po rezygnacji straznika - nowa seria prob
                    self._clearOutage()
            self._evaluate()
        except Exception as e:  # noqa: BLE001 - straznik nigdy nie moze przerwac Enigmy
            logger.debug("Watchdog: zdarzenie %s: %s", ev, log.mask(str(e)))

    # ------------------------------------------------------------ B9: start dekodera
    def _bootCheck(self):
        """Jednorazowo po starcie: nic nie gra (statusinfo bez uslugi, logo obrazu) a ostatni kanal to IPTV ->
        wlaczamy go (przez session.nav.playService - z przekaznikiem idzie przez jego hak). Dziala tez bez
        przekaznika: na dekoderze start przez exteplayer3 potrafi sie nie udac, gdy siec wstaje pozniej."""
        self.boot_tries += 1
        if not self.hooked or compat.is_shutting_down():
            return
        if _in_standby():
            return                       # start do czuwania / wybudzenie timerem - nic nie wlaczamy
        if pdata.player_active():
            return                       # PLMaker Player gra film/odcinek - nie wchodzimy w droge
        try:
            last = self._last_service_getter() or ""
        except Exception as e:  # noqa: BLE001
            logger.debug("Start: ostatni kanal: %s", log.mask(str(e)))
            last = ""
        info = pdata.parse_iptv_ref(last) if last else None
        if info is None:
            return
        # 01.12.2026 (dekoder): Enigma ma "biezacy ref" (martwy kanal startowy z innej wtyczki), ale nic nie gra -
        # statusinfo z pustym refem poza czuwaniem. Gramy = jest usluga i (obraz albo pozycja).
        service = self._service()
        if service is not None:
            pts, _length, video = self._read()
            if video or (pts or 0) > 0:
                return                   # cos gra - sprawdzenie niepotrzebne
            if self._sameService(_ref_str(self._current_ref()), last):
                # juz ten kanal (uzytkownik przelaczyl - Enigma zapisuje lastservice przy przelaczeniu - albo
                # nasza poprzednia proba): dalej pilnuje watchdog, bez drugiego playService
                return
        logger.info("Start: po %d s nic nie gra - wlaczam ostatni kanal IPTV (%s, proba %d/%d)", BOOT_CHECK_S,
                    '"%s"' % info.get("name") if info.get("name") else info.get("id"), self.boot_tries,
                    BOOT_CHECK_TRIES)
        try:
            self.session.nav.playService(_make_ref(last))
        except Exception as e:  # noqa: BLE001
            logger.warning("Start: wlaczenie ostatniego kanalu nieudane: %s", log.mask(str(e)))
        if self.boot_tries < BOOT_CHECK_TRIES and self.boot_timer is not None:
            self.boot_timer.start(BOOT_CHECK_S * 1000, True)

    @staticmethod
    def _sameService(cur: str, last: str) -> bool:
        """Ten sam kanal (takze grany przez przekaznik 127.0.0.1, inny typ uslugi albo inna nazwa)."""
        if not cur or not last:
            return False
        if cur == last:
            return True
        from . import startup
        info = pdata.parse_iptv_ref(cur)
        orig = info.get("ref", cur) if info else cur
        a, b = startup.normalize_ref(orig), startup.normalize_ref(last)
        return bool(a) and a == b

    def _current_ref(self):
        nav = getattr(self.session, "nav", None)
        for name in ("getCurrentlyPlayingServiceReference", "getCurrentlyPlayingServiceOrGroup"):
            fn = getattr(nav, name, None)
            if callable(fn):
                try:
                    return fn()
                except Exception:  # noqa: BLE001
                    continue
        return None

    def _evaluate(self):
        """Na kazde zdarzenie: czy gra (inna) usluga IPTV? Timer tylko wtedy."""
        ref = self._current_ref()
        refstr = _ref_str(ref)
        if refstr == self.refstr and refstr:
            if self.info is not None and not self.timer.isActive():
                self.timer.start(TICK_MS, False)
            return
        self._finishCurrent()
        info = self._parse(refstr)
        self._reset(info, refstr)
        self.ref = ref
        if info is None:
            self._stopTimers()
            return
        if self.failover_on and info["kind"] == pdata.KIND_LIVE and self._switchBack(refstr):
            return
        try:
            self.max_conn = self._max_conn_getter()
        except Exception:  # noqa: BLE001
            self.max_conn = None
        if info["kind"] in (pdata.KIND_VOD, pdata.KIND_EPISODE) and self.bouquet_resume \
                and not pdata.player_active():
            self.resume_item = pdata.resume_item_from_ref(refstr)
            if self.resume_item is not None:
                pos = self._store_getter().get_resume(self.resume_item)
                if pos >= pdata.RESUME_MIN_S:
                    self.pending_seek = pos
                    self.seek_tries = 0
                    self._announce_resume = True
        self.timer.start(TICK_MS, False)

    @staticmethod
    def _parse(refstr):
        """parse_iptv_ref + znacznik eksperymentalnego przekaznika (127.0.0.1:<port>/s/<token>)."""
        info = pdata.parse_iptv_ref(refstr) if refstr else None
        if info is not None and info.get("relay"):
            return info                  # przekaznik: adres, numer i nazwa z oryginalnej referencji (B1)
        if info is not None and "127.0.0.1" in info.get("url", ""):
            try:
                from . import experimental
                info["relay"] = experimental.relay_ref(info)
            except Exception:  # noqa: BLE001
                info["relay"] = False
        return info

    def _threshold(self) -> int:
        """Prog zaciecia. Przekaznik sam wznawia polaczenie (do relay_give_up_s) - straznik czeka dluzej.
        Przed pierwszym obrazem co najmniej START_GRACE_S (prog 2 s restartowalby kazdy wolniej startujacy kanal)."""
        base = self.seconds
        if not getattr(self, "ever_progressed", True):
            base = max(base, START_GRACE_S)
        if self.info is not None and self.info.get("relay") and self.relay_give_up > 0:
            return max(base, self.relay_give_up + RELAY_MARGIN_S)
        return base

    # ------------------------------------------------------------ eksperymentalne: zrodlo zapasowe
    def _switchBack(self, refstr) -> bool:
        """Kanal niedawno przelaczony na zapas (albo po 10 min - powrot na glowne): wlacz wlasciwy ref.
        Ref przez przekaznik (127.0.0.1) pomijamy - tam adres jest tokenem i porownanie refow by nie zadzialalo
        (ryzyko petli przelaczen); zabezpieczenie: ten sam ref zapasowy najwyzej raz na 30 s."""
        if self.info is not None and self.info.get("relay"):
            return False
        try:
            from . import experimental
            alt = experimental.failover_switch_back(refstr, self._options_getter())
        except Exception as e:  # noqa: BLE001
            logger.debug("Zrodlo zapasowe: %s", log.mask(str(e)))
            return False
        if not alt or alt == refstr:
            return False
        now = self.clock()
        last = getattr(self, "_alt_last", None)
        if last is not None and last[0] == alt and now - last[1] < 30:
            return False
        self._alt_last = (alt, now)
        self._alt_ref = alt
        if self._alt_timer is None:
            self._alt_timer = compat.new_timer(self._playAlt)
        self._alt_timer.start(10, True)          # nie wolamy playService z wnetrza zdarzenia nawigacji
        return True

    def _playAlt(self):
        alt, self._alt_ref = self._alt_ref, None
        if not alt or not self.hooked or compat.is_shutting_down() or _in_standby():
            return
        try:
            self.session.nav.playService(_make_ref(alt))
        except Exception as e:  # noqa: BLE001
            logger.warning("Zrodlo zapasowe: przelaczenie nieudane: %s", log.mask(str(e)))

    def _failoverRef(self):
        """Kanal na zywo po `failover_retries` probach: ref zapasowy (albo None)."""
        if not self.failover_on or self.info is None or self.info["kind"] != pdata.KIND_LIVE:
            return None
        try:
            from . import experimental, failover
            # przekaznik (B1): zrodlo zapasowe szuka kanalu po referencji z bukietu, nie po 127.0.0.1
            alt = experimental.failover_backup_ref(self.info.get("ref") or self.refstr, self.attempt,
                                                   self._options_getter())
            if not alt:
                return None
            notice = failover.notice_text()
        except Exception as e:  # noqa: BLE001
            logger.debug("Zrodlo zapasowe: %s", log.mask(str(e)))
            return None
        self.refstr = alt
        self.info = self._parse(alt) or self.info
        self.ref = None
        self._clearOutage()
        self._say(notice)
        return alt

    def _finishCurrent(self):
        """Zmiana uslugi/stop: zapis pozycji filmu z bukietu."""
        item = self.resume_item
        if item is None or pdata.player_active():
            return
        self.resume_item = None
        try:
            store = self._store_getter()
            store.set_resume(item, self.pos, self.length)
            store.save()
        except Exception as e:  # noqa: BLE001
            logger.debug("Wznawianie: zapis: %s", log.mask(str(e)))

    def _onEof(self):
        if self.info is None:
            return
        if self.info["kind"] == pdata.KIND_LIVE and self.enabled:
            logger.info("Watchdog: strumien na zywo sie urwal (EOF)")
            self._restart("koniec strumienia")
            return
        if self.resume_item is not None:      # film obejrzany do konca
            try:
                store = self._store_getter()
                store.clear_resume(self.resume_item)
                store.save()
            except Exception:  # noqa: BLE001
                pass
            self.resume_item = None
        self.timer.stop()

    def _playerOwns(self) -> bool:
        """Film/odcinek/archiwum w PLMaker Player: Player sam obsluguje przewijanie, pauze i bledy."""
        return self.info is not None and self.info["kind"] != pdata.KIND_LIVE and pdata.player_active()

    # ------------------------------------------------------------ odczyt stanu dekodera
    def _service(self):
        try:
            return self.session.nav.getCurrentService()
        except Exception:  # noqa: BLE001
            return None

    def _read(self):
        """(pts w s albo None, dlugosc w s albo 0, czy jest obraz: True/False/None)."""
        service = self._service()
        if service is None:
            return None, 0, False
        pts, length = None, 0
        try:
            seek = service.seek()
            if seek is not None:
                r = seek.getPlayPosition()
                if r and not r[0]:
                    pts = int(r[1]) // 90000
                ln = seek.getLength()
                if ln and not ln[0] and int(ln[1]) > 0:
                    length = int(ln[1]) // 90000
        except Exception:  # noqa: BLE001
            pass
        video = None
        try:
            from enigma import iServiceInformation
            info = service.info()
            if info is not None:
                w = info.getInfo(iServiceInformation.sVideoWidth)
                video = bool(w and int(w) > 0)
        except Exception:  # noqa: BLE001
            video = None
        return pts, length, video

    def _paused(self) -> bool:
        """Pauza, przewijanie lub timeshift - wtedy brak postepu jest zamierzony."""
        try:
            from Screens import InfoBar as ib
        except Exception:  # noqa: BLE001
            return False
        for cls_name in ("MoviePlayer", "InfoBar"):
            inst = getattr(getattr(ib, cls_name, None), "instance", None)
            if inst is None:
                continue
            state = getattr(inst, "seekstate", None)
            play = getattr(inst, "SEEK_STATE_PLAY", None)
            if state is not None and play is not None and state != play:
                return True
            try:
                if callable(getattr(inst, "timeshiftEnabled", None)) and inst.timeshiftEnabled() \
                        and getattr(inst, "timeshiftActivated", lambda: False)():
                    return True
            except Exception:  # noqa: BLE001
                pass
        try:
            from Screens.Standby import inStandby
            if inStandby is not None:
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _recTick(self):
        """eTimer (watek GUI): czy timer Enigmy nagrywa teraz usluge IPTV - flaga dla iptv_recording()."""
        if compat.is_shutting_down():
            return
        try:
            _native_recording[0] = _native_iptv_recording(self.session)
        except Exception:  # noqa: BLE001 - wyjatek w eTimer = BSOD
            _native_recording[0] = False

    # ------------------------------------------------------------ takt co 2 s
    def tick(self):
        if compat.is_shutting_down():
            if compat.shutdown_final():
                self._quiesce()
            return                       # samo pytanie o restart: bez proby, ale rec_timer dalej tyka
        if self.info is None or self.restarting:
            return
        now = self.clock()
        if _relay_wake_pending():
            # B10: przekaznik sam wlacza kanal po wybudzeniu z czuwania - bez wyscigu z nasza proba
            self.last_progress = now
            self.good_since = None
            return
        if self._playerOwns():
            # PLMaker Player: zadnej oceny zaciec (przewijanie archiwum = nowy strumien, pauza = stop)
            self.last_progress = now
            self.last_pts = None
            self.good_since = None
            return
        pts, length, video = self._read()
        if length:
            self.length = length
        if self.pending_seek:
            self._tryResumeSeek(length)
        progressed = False
        if pts:
            self.pts_seen = True
        if pts is not None and getattr(self, "pts_seen", False):
            if self.last_pts is None or pts != self.last_pts:
                progressed = True
            if self.last_pts is not None and self.info["kind"] != pdata.KIND_LIVE \
                    and abs(pts - self.last_pts) > SEEK_JUMP_S:
                # skok pozycji = przewijanie przez uzytkownika: strumien sie buforuje, to nie zaciecie
                self.seek_grace_until = now + self.seconds
            self.last_pts = pts
            if pts > 0 and self.info["kind"] != pdata.KIND_LIVE:
                self.pos = pts
        elif video or video is None:
            progressed = True        # dekoder nie podaje pozycji: oceniamy tylko po braku obrazu
        if progressed or self._paused():
            self.last_progress = now
            if progressed:
                self.ever_progressed = True
                self._goodPlayback(now)
            return
        self.good_since = None
        if not self.enabled:
            return
        if now < getattr(self, "seek_grace_until", 0.0):
            self.last_progress = now       # po przewinieciu: liczymy od nowa dopiero po buforowaniu
            return
        if now - self.last_progress >= self._threshold():
            reason = "brak obrazu" if video is False else "brak postepu"
            self._restart("%s przez %d s" % (reason, int(now - self.last_progress)))

    def _tryResumeSeek(self, length):
        self.seek_tries += 1
        service = self._service()
        seek = None
        try:
            seek = service.seek() if service is not None else None
        except Exception:  # noqa: BLE001
            seek = None
        if seek is not None and length > 0:
            target = self.pending_seek
            self.pending_seek = 0
            try:
                seek.seekTo(int(target) * 90000)
                self.pos = target
                self.last_pts = None
                self.last_progress = self.clock()
                if getattr(self, "_announce_resume", False):
                    self._announce_resume = False
                    self._notify("Wznowiono od %s." % pdata.fmt_time(target))
            except Exception as e:  # noqa: BLE001
                logger.debug("Wznawianie: %s", log.mask(str(e)))
            return
        if self.seek_tries >= RESUME_TRIES:
            self.pending_seek = 0

    def _goodPlayback(self, now):
        """60 s plynnego odtwarzania po probach -> licznik od zera (kolejne zaciecie znow od 3 s)."""
        if self.good_since is None:
            self.good_since = now
            return
        if self.await_resumed and now - self.good_since >= RESUMED_AFTER_S:
            logger.info("Watchdog: wznowiono (proba %d, po %d s)", self.attempt,
                        int(now - self.outage_start) if self.outage_start is not None else 0)
            self.await_resumed = False       # seria prob trwa dalej az do GOOD_RESET_S plynnego obrazu
            self._say("Wznowiono")
        if self.outage_start is not None and not self.await_resumed and now - self.good_since >= GOOD_RESET_S:
            logger.info("Watchdog: %d s bez zaciec - seria prob zakonczona", GOOD_RESET_S)
            self._clearOutage()
        if self.restarts and now - self.good_since >= GOOD_RESET_S:
            logger.info("Watchdog: %d s bez zaciec - licznik prob wyzerowany", GOOD_RESET_S)
            self.restarts = []
            self.limit_logged = False

    @staticmethod
    def backoff_ms(attempt: int) -> int:
        """Przerwa przed proba nr `attempt` (1, 2, 3...)."""
        if attempt < 1:
            attempt = 1
        idx = min(attempt, len(RESTART_BACKOFF_MS)) - 1
        return max(RESTART_DELAY_MS, int(RESTART_BACKOFF_MS[idx]))

    def live_delay_s(self, attempt: int) -> int:
        """Dluga seria: przerwa przed proba nr `attempt` - first_delay, potem 15, 20, 30, 30... s.
        first_delay = 0: od razu, potem 3, 10, 15, 20, 30, 30... s."""
        if int(self.first_delay) <= 0:
            return int(LIVE_IMMEDIATE_DELAYS_S[min(max(attempt, 1) - 1, len(LIVE_IMMEDIATE_DELAYS_S) - 1)])
        if attempt <= 1:
            return int(self.first_delay)
        nxt = LIVE_NEXT_DELAYS_S[min(attempt - 2, len(LIVE_NEXT_DELAYS_S) - 1)]
        return max(int(self.first_delay), int(nxt))

    def _long_mode(self) -> bool:
        return self.info is not None and (self.info["kind"] == pdata.KIND_LIVE or self.max_conn == 1)

    def _clearOutage(self):
        self.outage_start = None
        self.attempt = 0
        self.gave_up = False
        self.await_resumed = False
        self.cons_checked = 0
        self._slot_said = False

    def _say(self, text):
        dead = _account_expired()
        if dead:
            text = dead
        try:
            self._notify(text)
        except Exception as e:  # noqa: BLE001
            logger.debug("Watchdog: komunikat: %s", log.mask(str(e)))

    def _what(self):
        return "film" if self.info["kind"] != pdata.KIND_LIVE else "kanal"

    def _label(self) -> str:
        """Nazwa i numer kanalu do logu (B10: bylo samo 'kanal ,' przy przekazniku). Bez adresu."""
        info = self.info or {}
        name = " ".join(str(info.get("name") or "").split())[:60]
        sid = info.get("id")
        if name and sid is not None:
            return '"%s" %s' % (name, sid)
        if name:
            return '"%s"' % name
        return str(sid) if sid is not None else "?"

    def _scheduleLong(self, reason: str, stop_service: bool) -> bool:
        """Kolejna proba dlugiej serii (albo rezygnacja po max_minutes). True gdy zaplanowano."""
        now = self.clock()
        if self.gave_up:
            self.last_progress = now
            return False
        if self.outage_start is None:
            self.outage_start = now
            self.attempt = 0
        self.attempt += 1
        delay = self.live_delay_s(self.attempt)
        limit = int(self.max_minutes) * 60
        if now + delay - self.outage_start > limit:
            self.gave_up = True
            self.restarting = False
            self.await_resumed = False
            self.last_progress = now
            logger.warning("Watchdog: %s %s nie wrocil przez %d min (%d prob) - koniec prob, zmien kanal",
                           self._what(), self._label(), int(self.max_minutes), self.attempt - 1)
            self._say("Nie udało się wznowić strumienia. Włącz kanał ponownie za chwilę.")
            return False
        if self.info["kind"] != pdata.KIND_LIVE and self.pos > 0:
            self.pending_seek = self.pos
            self.seek_tries = 0
            self._announce_resume = False
        logger.info("Watchdog: %s (%s %s, typ %d, max polaczen %s) - wznowienie za %d s, proba %d, od %d s",
                    reason, self._what(), self._label(), self.info.get("stype", 0),
                    self.max_conn if self.max_conn is not None else "?", delay, self.attempt,
                    int(now - self.outage_start))
        self.restarting = True
        self.await_resumed = True
        self.good_since = None
        if stop_service:
            try:
                self.session.nav.stopService()
            except Exception as e:  # noqa: BLE001
                logger.debug("Watchdog: stop: %s", log.mask(str(e)))
        self.restart_timer.start(delay * 1000, True)
        self._say("Strumień przerwany – wznawiam…" if delay <= 0 else "Strumień przerwany – wznawiam za %d s…" % delay)
        return True

    # ------------------------------------------------------------ ponowne uruchomienie
    def _restart(self, reason: str) -> bool:
        if self._playerOwns():
            return False
        if _relay_wake_pending():
            self.last_progress = self.clock()      # B10: wybudzenie obsluguje przekaznik
            return False
        if self._long_mode():
            return self._scheduleLong(reason, True)
        now = self.clock()
        self.restarts = [t for t in self.restarts if now - t < RESTART_WINDOW_S]
        what = "film" if self.info["kind"] != pdata.KIND_LIVE else "kanal"
        if len(self.restarts) >= MAX_RESTARTS:
            if not self.limit_logged:
                self.limit_logged = True
                logger.warning("Watchdog: %s %s nadal stoi - limit %d prob na %d s, czekam",
                               what, self._label(), MAX_RESTARTS, RESTART_WINDOW_S)
            self.last_progress = now
            return False
        if self.info["kind"] != pdata.KIND_LIVE and self.pos <= 0 and self.restarts:
            # pozycja ani razu nie ruszyla (usunieta u dostawcy / blad HTTP) - nie ponawiamy w kolko
            if not self.gave_up:
                self.gave_up = True
                logger.warning("Watchdog: %s %s nie rusza - nie ponawiam", what, self._label())
                self._say("Ta pozycja się nie odtwarza – dostawca mógł ją usunąć. Wybierz inną.")
            self.last_progress = now
            return False
        self.restarts.append(now)
        self.limit_logged = False
        if self.info["kind"] != pdata.KIND_LIVE and self.pos > 0:
            self.pending_seek = self.pos
            self.seek_tries = 0
            self._announce_resume = False
        delay = self.backoff_ms(len(self.restarts))
        logger.info("Watchdog: %s (%s %s, typ %d) - ponowne uruchomienie za %d s, proba %d/%d", reason, what,
                    self._label(), self.info.get("stype", 0), delay // 1000, len(self.restarts),
                    MAX_RESTARTS)
        self.restarting = True
        self.good_since = None
        try:
            self.session.nav.stopService()
        except Exception as e:  # noqa: BLE001
            logger.debug("Watchdog: stop: %s", log.mask(str(e)))
        self.restart_timer.start(delay, True)
        return True

    def _userZapped(self) -> bool:
        cur = _ref_str(self._current_ref())
        return bool(cur) and cur != self.refstr

    def _cancelRestart(self):
        try:
            self.restart_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        self.restarting = False
        self._gen += 1

    def _restartPlay(self):
        if not self.restarting:
            return                       # proba odwolana (zmiana kanalu / czuwanie) - zalegly timer
        if not self.hooked or compat.is_shutting_down():
            # straznik zatrzymany / restart dekodera: playService uslugi IPTV startuje odtwarzacz z potokami
            # (eSocketNotifier) - w trakcie zamykania Enigmy to konczy sie assertem ebase.cpp
            self.restarting = False
            return
        if _in_standby():
            # w trakcie przerwy przed proba uzytkownik wlaczyl czuwanie - nie uruchamiamy kanalu w czuwaniu
            logger.info("Watchdog: czuwanie - ponowne uruchomienie odwolane")
            self._cancelRestart()
            self._stopTimers()
            return
        if self._userZapped():
            self._cancelRestart()
            self._evaluate()
            return
        if self._playerOwns():
            self._cancelRestart()          # w trakcie czekania otwarto PLMaker Player - on decyduje
            return
        if self.max_conn == 1 and _relay_serves(self.info):
            logger.info("Watchdog: przekaznik ma juz polaczenie do tego kanalu (nagrywanie) - wlaczam bez czekania")
            self._doPlay()
            return
        if self.max_conn == 1 and self.check_cons and self._cons_check and self.outage_start is not None \
                and self.cons_checked != self.attempt:
            # konto z 1 polaczeniem: jedno zapytanie do panelu na probe - czy zwolnil juz stare polaczenie
            self.cons_checked = self.attempt
            gen = self._gen
            opts = self._options_getter()
            # zabezpieczenie: gdy panel nie odpowie (albo watek tla nie wroci) - po CONS_TIMEOUT_S i tak
            # uruchamiamy kanal (ponowne wywolanie _restartPlay pominie sprawdzenie: cons_checked == attempt).
            # 30.11.2026 na dekoderze: brak odpowiedzi = straznik czekal w nieskonczonosc z czarnym ekranem.
            self.restart_timer.start(CONS_TIMEOUT_S * 1000, True)
            compat.run_in_thread(self._cons_check, opts,
                                 on_done=lambda r, g=gen: self._onCons(g, r),
                                 on_error=lambda e, g=gen: self._onCons(g, None))
            return
        self._doPlay()

    def _onCons(self, gen, result):
        """Watek GUI: wynik sprawdzenia polaczen w panelu."""
        if gen != self._gen or not self.restarting or not self.hooked or compat.is_shutting_down():
            return
        try:
            self.restart_timer.stop()    # odpowiedz przed limitem czasu - zabezpieczenie niepotrzebne
        except Exception:  # noqa: BLE001
            pass
        if _in_standby() or self._userZapped():
            self._restartPlay()          # te same sprawdzenia co przy timerze (czuwanie / zmiana kanalu)
            return
        try:
            active, maximum = result if result else (None, None)
        except (TypeError, ValueError):
            active, maximum = None, None
        if active is not None and maximum and active >= maximum:
            if _relay_serves(self.info):
                # to polaczenie przekaznika (nagrywanie tego kanalu) - ponowne wlaczenie dolaczy do niego
                logger.info("Watchdog: przekaznik ma juz polaczenie do tego kanalu (nagrywanie) - wlaczam bez "
                            "czekania")
                self._doPlay()
                return
            if self._waitSlot(active, maximum):
                return
            logger.info("Watchdog: panel liczy jeszcze polaczenie (%s z %s) - czekam dluzej", active, maximum)
            if not self._scheduleLong("polaczenie nadal zajete", False):
                self.restarting = False
            return
        self._doPlay()

    def _waitSlot(self, active, maximum) -> bool:
        """B10: panel liczy jeszcze polaczenie - czekamy SLOT_WAIT_S i pytamy znowu, bez zuzywania proby.
        False gdy czekanie przekroczyloby watchdog_max_minutes (wtedy zwykla sciezka konczy serie)."""
        now = self.clock()
        start = self.outage_start if self.outage_start is not None else now
        if now + SLOT_WAIT_S - start > int(self.max_minutes) * 60:
            return False
        logger.info("Watchdog: panel liczy jeszcze polaczenie (%s z %s) - czekam %d s na wolne miejsce "
                    "(%s %s, proba %d bez zmian)", active, maximum, SLOT_WAIT_S, self._what(), self._label(),
                    self.attempt)
        self.cons_checked = -1           # przy nastepnym takcie znowu pytamy panel
        self.restart_timer.start(SLOT_WAIT_S * 1000, True)
        if not getattr(self, "_slot_said", False):
            self._slot_said = True
            self._say("Czekam na wolne połączenie u dostawcy…")
        return True

    def _doPlay(self):
        ref = self.ref
        try:
            if self.failover_on and self._failoverRef():
                ref = None
            if ref is None:
                ref = _make_ref(self.refstr)
            try:
                self.session.nav.playService(ref, forceRestart=True)
            except TypeError:
                self.session.nav.playService(ref)
        except Exception as e:  # noqa: BLE001
            logger.warning("Watchdog: ponowne uruchomienie nieudane: %s", log.mask(str(e)))
        finally:
            self.restarting = False
            self.last_pts = None
            self.last_progress = self.clock()
            if self.info is not None:
                self.timer.start(TICK_MS, False)


def _relay_wake_pending() -> bool:
    """B10: przekaznik (eksperymentalny) wlacza kanal po wybudzeniu - modul tylko gdy juz zaladowany."""
    import sys
    mod = sys.modules.get("%s.relay" % __package__)
    if mod is None:
        return False
    try:
        return bool(mod.wake_pending())
    except Exception:  # noqa: BLE001
        return False


def _relay_serves(info) -> bool:
    """B13: usluga grana przez przekaznik, ktory ma juz polaczenie do tego strumienia (nagrywanie) - ponowne
    wlaczenie dolaczy do niego, wolne miejsce u dostawcy niepotrzebne. Modul tylko gdy juz zaladowany."""
    if not info or not info.get("relay"):
        return False
    import sys
    mod = sys.modules.get("%s.relay" % __package__)
    if mod is None:
        return False
    try:
        r = mod.get_relay()
        rec = r.recording_url() if r is not None and r.running else None
        return bool(rec) and mod.same_stream(rec, info.get("url", ""))
    except Exception:  # noqa: BLE001
        return False


def _in_standby() -> bool:
    try:
        from Screens.Standby import inStandby
    except Exception:  # noqa: BLE001 - PC/testy
        return False
    return inStandby is not None


def _last_service() -> str:
    """Ostatni kanal Enigmy (config.tv.lastservice albo radio wg config.servicelist.lastmode)."""
    try:
        from Components.config import config
    except Exception:  # noqa: BLE001 - PC/testy
        return ""
    try:
        mode = config.servicelist.lastmode.value
    except Exception:  # noqa: BLE001
        mode = "tv"
    try:
        return str((config.radio if mode == "radio" else config.tv).lastservice.value or "")
    except Exception:  # noqa: BLE001
        return ""


def _make_ref(refstr):
    try:
        from enigma import eServiceReference
    except ImportError:
        return None
    return eServiceReference(refstr)


_monitor = None


def start(session) -> Optional[SessionMonitor]:
    """Z plugin.sessionstart. Na PC (bez session.nav.event) - None."""
    global _monitor
    if _monitor is not None:
        return _monitor
    if session is None:
        return None
    mon = SessionMonitor(session)
    if not mon.start():
        return None
    _monitor = mon
    return mon


def stop() -> None:
    global _monitor
    if _monitor is not None:
        try:
            _monitor.stop()
        except Exception:  # noqa: BLE001
            pass
    _monitor = None


def get_monitor() -> Optional[SessionMonitor]:
    return _monitor
