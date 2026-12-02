# -*- coding: utf-8 -*-
# PLMaker (EKSPERYMENTALNE) - powiadomienia Telegram i webhook Home Assistant + wspolny magazyn ustawien
# funkcji eksperymentalnych (extras.json, 0600).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Zdarzenia: koniec konta za <= N dni (raz dziennie), nieudana aktualizacja (kanaly albo filmy i seriale),
# straznik obrazu (watchdog) sie poddal. Zrodlo zdarzen bez zmian w istniejacym kodzie:
# - state.json sprawdzany timerem co 60 s (last_run/last_ok, media_update, account.exp_date),
# - handler logowania na "PLMaker.watchdog" (liczy ponowne uruchomienia, wykrywa "koniec prob").
# Tresc powiadomien NIGDY nie zawiera linku dostawcy, loginu ani hasla (log.mask + usuniecie adresow + znane
# sekrety). Limit: to samo zdarzenie najwyzej raz na okno, wszystkich najwyzej MAX_PER_HOUR na godzine.
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from typing import Callable, Dict, Optional

from . import compat, log

_log = log.get_logger(__name__)

EXTRAS_PATH = compat.DATA_DIR + "/extras.json"        # przez compat.path(); 0600 (tokeny, PIN)

# klucz -> (domyslna, etykieta po polsku). Sekrety (PIN, tokeny, webhook) sa tylko w extras.json (0600),
# nigdy w /etc/enigma2/settings.
EXTRA_DEFS = (
    ("webui_enabled", False, "Panel WWW na telefonie"),
    ("webui_openwebif", True, "Pokaż w menu OpenWebif (Dodatki)"),
    ("webui_port_enabled", True, "Osobny port panelu"),
    ("webui_port", 8780, "Port panelu WWW"),
    ("webui_pin", "", "PIN panelu WWW (puste = nowy losowy przy każdym starcie)"),
    ("api_token", "", "Token API dla Home Assistant"),
    ("telegram_token", "", "Telegram – token bota"),
    ("telegram_chat_id", "", "Telegram – ID czatu"),
    ("ha_webhook_url", "", "Home Assistant – adres webhooka"),
    ("notify_expiry_days", 7, "Powiadom o końcu konta (dni wcześniej, 0 = nie)"),
    ("notify_update_failed", True, "Powiadom o nieudanej aktualizacji"),
    ("notify_watchdog", True, "Powiadom, gdy odświeżanie obrazu się podda"),
    # integracja (strona "Funkcje eksperymentalne"): glowny przelacznik powiadomien i sekrety napisow
    ("notify_enabled", False, "Powiadomienia Telegram / Home Assistant"),
    ("subs_api_key", "", "Klucz API OpenSubtitles"),
    ("subs_username", "", "Login OpenSubtitles"),
    ("subs_password", "", "Hasło OpenSubtitles"),
    ("tmdb_api_key", "", "Klucz API TMDB (polskie opisy)"),
)
EXTRA_DEFAULTS = dict((k, d) for k, d, _l in EXTRA_DEFS)
EXTRA_LABELS = dict((k, l) for k, _d, l in EXTRA_DEFS)
SECRET_KEYS = ("webui_pin", "api_token", "telegram_token", "ha_webhook_url", "subs_api_key", "subs_username",
               "subs_password", "tmdb_api_key")

_store_lock = threading.Lock()


def load_extras() -> dict:
    """Ustawienia eksperymentalne z extras.json uzupelnione domyslnymi (brak/uszkodzony plik -> domyslne)."""
    out = dict(EXTRA_DEFAULTS)
    p = compat.path(EXTRAS_PATH)
    try:
        with _store_lock:
            raw = compat.read_text(p, "") if os.path.exists(p) else ""
        data = json.loads(raw) if raw.strip() else {}
    except Exception as exc:  # noqa: BLE001
        _log.warning("extras.json nieczytelny (%s) - domyslne", exc.__class__.__name__)
        data = {}
    if isinstance(data, dict):
        for k, v in data.items():
            if k in EXTRA_DEFAULTS and v is not None:
                out[k] = _coerce(k, v)
            elif k == "_last_expiry_day":
                out[k] = str(v)
    for key in ("telegram_token", "api_token", "ha_webhook_url", "subs_api_key", "subs_password", "tmdb_api_key"):
        tok = out.get(key)
        if tok and len(str(tok)) >= 4:
            log.register_secret(str(tok))
    return out


def _coerce(key: str, value):
    default = EXTRA_DEFAULTS[key]
    try:
        if isinstance(default, bool):
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "tak", "yes", "on")
            return bool(value)
        if isinstance(default, int):
            return int(value)
        if key == "webui_pin":            # spacja z klawiatury ekranowej = PIN po cichu zamieniany na losowy
            return str(value).strip()
        return str(value)
    except (TypeError, ValueError):
        return default


def _guard_existing(p: str) -> None:
    """Przed zapisem: istniejacy, ale nieczytelny plik nie moze zostac nadpisany domyslnymi (zginalby staly
    PIN panelu i tokeny). Blad odczytu -> wyjatek (nic nie zapisujemy); uszkodzony JSON -> kopia obok."""
    if not os.path.exists(p):
        return
    try:
        with open(p, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise OSError("extras.json nieczytelny (%s) - zapis wstrzymany" % exc.__class__.__name__)
    try:
        data = json.loads(raw.decode("utf-8-sig")) if raw.strip() else {}
    except ValueError:
        data = None
    if not isinstance(data, dict):
        bad = p + ".uszkodzony"
        compat.atomic_write_bytes(bad, raw, 0o600)
        _log.warning("extras.json uszkodzony - kopia w %s, zapis nowego", os.path.basename(bad))


def save_extras(values: dict) -> dict:
    """Scala values z biezacymi i zapisuje atomowo (0600). Zwraca nowy stan."""
    _guard_existing(compat.path(EXTRAS_PATH))
    cur = load_extras()
    for k, v in (values or {}).items():
        cur[k] = _coerce(k, v) if k in EXTRA_DEFAULTS else v
    compat.ensure_dir(compat.path(compat.DATA_DIR), 0o700)
    p = compat.path(EXTRAS_PATH)
    text = json.dumps(cur, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    with _store_lock:
        compat.atomic_write_text(p, text, 0o600)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return cur


# ---------------------------------------------------------------- tresc bez sekretow

_URL_RE = re.compile(r"(?i)\b[a-z][a-z0-9+.\-]*://\S+")


def source_secrets() -> list:
    """Link, login, haslo, host dostawcy oraz wartosci z linku wygladajace na sekret (query, segmenty sciezki)."""
    try:
        from . import settings
        src = settings.load_source()
    except Exception:  # noqa: BLE001
        return []
    link = (src.link or "").strip()
    out = [link, src.username, src.password]
    try:
        from . import settings
        out.append(settings.host_from_link(link))
        from urllib.parse import parse_qsl, urlsplit
        parts = urlsplit(link)
        out.extend(v for _k, v in parse_qsl(parts.query or "", keep_blank_values=False))
        out.extend(seg for seg in (parts.path or "").split("/") if log.looks_secret(seg))
        if parts.username:
            out.append(parts.username)
        if parts.password:
            out.append(parts.password)
    except Exception:  # noqa: BLE001
        pass
    out = set((v or "").strip() for v in out)
    return sorted((v for v in out if len(v) >= 3), key=len, reverse=True)


def scrub_secrets(text) -> str:
    """log.mask + zastapienie znanych sekretow zrodla (bez usuwania adresow - np. linie logu)."""
    text = log.mask("" if text is None else str(text))
    for s in source_secrets():
        text = text.replace(s, "***")
    return text


def sanitize(text) -> str:
    """Tekst do wyslania na zewnatrz: bez adresow URL, linku, loginu, hasla i hosta dostawcy."""
    text = scrub_secrets(text)
    text = _URL_RE.sub("[adres ukryty]", text)
    return text[:900]


# ---------------------------------------------------------------- wysylka

def _http_post_json(url: str, payload: dict, timeout: int = 15) -> int:
    """Domyslny nadawca (watek roboczy). Zwraca kod HTTP; w logu nigdy adres (token Telegrama w sciezce)."""
    import urllib.request
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8",
                                          "User-Agent": "PLMaker"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - adres z ustawien uzytkownika
        return int(getattr(resp, "status", 200) or 200)


TELEGRAM_API = "https://api.telegram.org/bot%s/sendMessage"
MAX_PER_HOUR = 12
EVENT_MIN_INTERVAL_S = {"expiry": 20 * 3600, "update_failed": 30 * 60, "watchdog_gave_up": 30 * 60,
                        "test": 60}
TITLES = {
    "expiry": "Konto IPTV wkrótce wygaśnie",
    "update_failed": "Aktualizacja nieudana",
    "watchdog_gave_up": "Odświeżanie obrazu nie pomogło",
    "test": "Test powiadomień",
}


def telegram_payload(chat_id, event: str, message: str) -> dict:
    title = TITLES.get(event, event)
    return {"chat_id": str(chat_id), "text": "PLMaker: %s\n%s" % (title, sanitize(message)),
            "disable_web_page_preview": True}


def webhook_payload(event: str, message: str, data: Optional[dict] = None, now: Optional[float] = None) -> dict:
    out = {"source": "plmaker", "event": event, "title": TITLES.get(event, event), "message": sanitize(message),
           "ts": int(time.time() if now is None else now)}
    for k, v in (data or {}).items():
        if isinstance(v, (bool, int, float)) or v is None:
            out[k] = v
        else:
            out[k] = sanitize(v)
    return out


class Notifier(object):
    """Wysylka na skonfigurowane kanaly z limitem. sender(url, payload) -> kod HTTP; runner(fn) uruchamia w tle
    (domyslnie compat.run_in_thread; testy podaja synchroniczny)."""

    def __init__(self, sender: Optional[Callable] = None, runner: Optional[Callable] = None,
                 clock: Callable[[], float] = time.time, extras: Optional[Callable[[], dict]] = None):
        self.sender = sender or _http_post_json
        self.runner = runner
        self.clock = clock
        self.extras = extras or load_extras
        self._lock = threading.Lock()
        self._last = {}          # type: Dict[str, float]
        self._sent = []          # znaczniki czasu wysylek (limit godzinowy)

    def _allow(self, event: str, key: str) -> bool:
        now = self.clock()
        with self._lock:
            self._sent = [t for t in self._sent if now - t < 3600]
            if len(self._sent) >= MAX_PER_HOUR:
                return False
            last = self._last.get(key)
            if last is not None and now - last < EVENT_MIN_INTERVAL_S.get(event, 1800):
                return False
            self._last[key] = now
            self._sent.append(now)
            return True

    def targets(self, cfg: Optional[dict] = None):
        cfg = cfg if cfg is not None else self.extras()
        out = []
        tok, chat = str(cfg.get("telegram_token") or "").strip(), str(cfg.get("telegram_chat_id") or "").strip()
        if tok and chat:
            log.register_secret(tok)
            out.append(("telegram", TELEGRAM_API % tok, chat))
        hook = str(cfg.get("ha_webhook_url") or "").strip()
        if hook.lower().startswith(("http://", "https://")):
            out.append(("webhook", hook, None))
        return out

    def notify(self, event: str, message: str, data: Optional[dict] = None, key: Optional[str] = None) -> int:
        """Zwraca liczbe zleconych wysylek (0 = brak kanalow, limit albo zamykanie Enigmy)."""
        if compat.is_shutting_down():
            return 0
        tg = self.targets()
        if not tg or not self._allow(event, key or event):
            return 0
        jobs = []
        for kind, url, chat in tg:
            payload = telegram_payload(chat, event, message) if kind == "telegram" else \
                webhook_payload(event, message, data, self.clock())
            jobs.append((kind, url, payload))

        def send_all():
            for kind, url, payload in jobs:
                try:
                    code = self.sender(url, payload)
                    if code and int(code) >= 300:
                        _log.warning("Powiadomienie %s: odpowiedz HTTP %s", kind, code)
                except Exception as exc:  # noqa: BLE001 - bez adresu (token w sciezce)
                    code = getattr(exc, "code", None)
                    _log.warning("Powiadomienie %s nieudane (%s%s)", kind, exc.__class__.__name__,
                                 " %s" % code if code else "")
            return len(jobs)

        if self.runner is not None:
            self.runner(send_all)
        else:
            compat.run_in_thread(send_all)
        _log.info("Powiadomienie '%s' zlecone (%d)", event, len(jobs))
        return len(jobs)


# ---------------------------------------------------------------- straznik obrazu (log)

_wd = {"day": "", "restarts": 0}
_wd_lock = threading.Lock()


def _today(now: Optional[float] = None) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(time.time() if now is None else now))


def watchdog_restarts_today() -> int:
    with _wd_lock:
        return _wd["restarts"] if _wd["day"] == _today() else 0


class _WatchdogLogHook(logging.Handler):
    """Czyta wpisy loggera PLMaker.watchdog: liczy proby wznowienia i wykrywa poddanie sie."""

    RESTART_MARKERS = ("ponowne uruchomienie za", "wznowienie za")
    GAVE_UP_MARKERS = ("koniec prob", "nadal stoi - limit")

    def __init__(self, on_gave_up: Optional[Callable[[], None]] = None):
        super().__init__(logging.INFO)
        self.on_gave_up = on_gave_up

    def emit(self, record):
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return
        try:
            if any(m in msg for m in self.RESTART_MARKERS):
                day = _today()
                with _wd_lock:
                    if _wd["day"] != day:
                        _wd.update(day=day, restarts=0)
                    _wd["restarts"] += 1
            elif record.levelno >= logging.WARNING and any(m in msg for m in self.GAVE_UP_MARKERS):
                if self.on_gave_up is not None:
                    self.on_gave_up()
        except Exception:  # noqa: BLE001 - logowanie nigdy nie wywraca pluginu
            pass


_hook = None  # type: Optional[_WatchdogLogHook]


def install_watchdog_hook(on_gave_up: Optional[Callable[[], None]] = None) -> None:
    """Idempotentne. Licznik prob dziala zawsze (panel WWW/API), on_gave_up tylko gdy podany."""
    global _hook
    lg = log.get_logger("PLMaker.watchdog")
    if _hook is None:
        _hook = _WatchdogLogHook(on_gave_up)
        lg.addHandler(_hook)
    elif on_gave_up is not None:
        _hook.on_gave_up = on_gave_up


def remove_watchdog_hook() -> None:
    global _hook
    if _hook is not None:
        log.get_logger("PLMaker.watchdog").removeHandler(_hook)
    _hook = None


# ---------------------------------------------------------------- monitor stanu

def days_left(exp_ts, now: Optional[float] = None) -> Optional[int]:
    try:
        exp = int(exp_ts or 0)
    except (TypeError, ValueError):
        return None
    if exp <= 0:
        return None
    return int((exp - (time.time() if now is None else now)) // 86400)


class NotifyMonitor(object):
    CHECK_MS = 60 * 1000

    def __init__(self, notifier: Optional[Notifier] = None, load_state: Optional[Callable[[], dict]] = None):
        self.notifier = notifier or Notifier()
        self._load_state = load_state
        self.timer = None
        self.running = False
        self.seen = None         # (last_run, media_last_run) z chwili startu - stare bledy nie sa wysylane

    def _state(self) -> dict:
        if self._load_state is not None:
            return self._load_state() or {}
        from . import settings
        return settings.load_state() or {}

    @staticmethod
    def _runs(state: dict):
        media = state.get("media_update") if isinstance(state.get("media_update"), dict) else {}
        return int(state.get("last_run") or 0), int(media.get("last_run") or 0)

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        try:
            self.seen = self._runs(self._state())
        except Exception:  # noqa: BLE001
            self.seen = (0, 0)
        install_watchdog_hook(self.on_watchdog_gave_up)
        if self.timer is None:
            self.timer = compat.new_timer(self.tick)
        self.timer.start(self.CHECK_MS, False)

    def stop(self) -> None:
        self.running = False
        if self._hook_is_ours():
            _hook.on_gave_up = None             # licznik prob zostaje (panel WWW / API)
        if self.timer is not None:
            try:
                self.timer.stop()
            except Exception:  # noqa: BLE001
                pass

    def _hook_is_ours(self) -> bool:
        return _hook is not None and getattr(_hook.on_gave_up, "__self__", None) is self

    def tick(self, now: Optional[float] = None) -> list:
        """Jedno sprawdzenie; zwraca liste wyslanych zdarzen (testy)."""
        if compat.is_shutting_down():
            return []
        sent = []
        try:
            state = self._state()
            cfg = self.notifier.extras()
        except Exception as exc:  # noqa: BLE001
            _log.debug("Powiadomienia: %s", log.mask(str(exc)))
            return sent
        run, mrun = self._runs(state)
        seen = self.seen or (0, 0)
        if cfg.get("notify_update_failed", True):
            if run and run != seen[0] and not state.get("last_ok", True):
                if self.notifier.notify("update_failed", "Aktualizacja kanałów nieudana: %s"
                                        % (state.get("last_error") or "nieznany błąd"),
                                        {"scope": "channels", "last_update_ts": run}, key="update_failed:%d" % run):
                    sent.append("update_failed")
            media = state.get("media_update") if isinstance(state.get("media_update"), dict) else {}
            if mrun and mrun != seen[1] and not media.get("ok", True):
                if self.notifier.notify("update_failed", "Odświeżanie filmów i seriali nieudane: %s"
                                        % (media.get("error") or "nieznany błąd"),
                                        {"scope": "media", "last_update_ts": mrun}, key="media_failed:%d" % mrun):
                    sent.append("update_failed")
        self.seen = (run, mrun)
        if self.check_expiry(state, cfg, now):
            sent.append("expiry")
        return sent

    def check_expiry(self, state: dict, cfg: dict, now: Optional[float] = None) -> bool:
        try:
            limit = int(cfg.get("notify_expiry_days", 7) or 0)
        except (TypeError, ValueError):
            limit = 7
        acc = state.get("account") if isinstance(state.get("account"), dict) else {}
        left = days_left(acc.get("exp_date"), now)
        if limit <= 0 or left is None or left > limit:
            return False
        day = _today(now)
        if cfg.get("_last_expiry_day") == day:
            return False                                    # raz dziennie, takze po restarcie dekodera
        if left < 0:
            text = "Konto IPTV wygasło. Przedłuż abonament u dostawcy."
        elif left == 0:
            text = "Konto IPTV wygasa dziś. Przedłuż abonament u dostawcy."
        else:
            text = "Konto IPTV wygasa za %d dni. Przedłuż abonament u dostawcy." % left
        n = self.notifier.notify("expiry", text, {"days_left": left, "account_expiry_ts": int(acc["exp_date"])},
                                 key="expiry:%s" % day)
        if n:
            try:
                save_extras({"_last_expiry_day": day})
            except Exception as exc:  # noqa: BLE001
                _log.debug("extras.json: %s", log.mask(str(exc)))
        return bool(n)

    def on_watchdog_gave_up(self) -> None:
        try:
            if not self.notifier.extras().get("notify_watchdog", True):
                return
            self.notifier.notify("watchdog_gave_up",
                                 "Obraz nie wrócił mimo kilku prób. Zmień kanał albo sprawdź dostawcę.",
                                 {"watchdog_restarts_today": watchdog_restarts_today()})
        except Exception as exc:  # noqa: BLE001
            _log.debug("Powiadomienie watchdog: %s", log.mask(str(exc)))


_monitor = None  # type: Optional[NotifyMonitor]


def start() -> NotifyMonitor:
    """Idempotentne (np. z plugin.sessionstart). Bez skonfigurowanych kanalow tylko liczy proby watchdoga."""
    global _monitor
    if _monitor is None:
        _monitor = NotifyMonitor()
    _monitor.start()
    return _monitor


def stop() -> None:
    if _monitor is not None:
        _monitor.stop()


def is_running() -> bool:
    return _monitor is not None and bool(_monitor.running)


def send_test() -> int:
    """Testowe powiadomienie (przycisk w panelu WWW)."""
    n = _monitor.notifier if _monitor is not None else Notifier()
    return n.notify("test", "Powiadomienia PLMaker działają.", {})
