# -*- coding: utf-8 -*-
# PLMaker (EKSPERYMENTALNE) - panel WWW na telefon + JSON API dla Home Assistant.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Serwer: Twisted (Enigma2: reactor.listenTCP na wlasnym porcie, domyslnie 8780). Bez Twisted (PC/testy)
# - zapasowo http.server w watku. Cala logika jest w Panel.handle(Request) -> Response (bez frameworka).
#
# Bezpieczenstwo:
# - tylko adresy prywatne/LAN (RFC1918, loopback, link-local, IPv6 ULA); inne -> 403,
# - logowanie 6-cyfrowym PINem (pokazywanym na TV albo zapisanym w extras.json), limit blednych prob
#   (na adres i globalnie), ciasteczko sesji HttpOnly + SameSite=Strict, token CSRF w kazdym POST,
#   sprawdzanie Origin, CSP bez skryptow, no-store,
# - link/login/haslo dostawcy NIGDY nie wracaja w odpowiedzi (tylko settings.mask_source), log - log.tail
#   (juz maskowany), API - tylko liczby i daty,
# - /api/status: token z extras.json (?token= albo naglowek X-PLMaker-Token / Authorization: Bearer).
#
# Dwa miejsca podpiecia (ta sama logika Panel.handle, osobne sesje, wspolny PIN):
# - osobny port (opcja webui_port_enabled, domyslnie tak): http://IP:8780/ ,
# - menu OpenWebif "Dodatki" (opcja webui_openwebif): http(s)://dekoder/plmaker/ - serwer OpenWebif
#   (port 80/443, takze przez proxy), Panel(base="/plmaker"), ciasteczko Path=/plmaker (owif.py).
from __future__ import annotations

import hmac
import html
import importlib
import ipaddress
import json
import secrets
import sys
import threading
import time
from http.cookies import SimpleCookie
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from . import keyfile
from . import __version__, compat, log
from . import notify_ext

_log = log.get_logger(__name__)

DEFAULT_PORT = 8780
COOKIE = "plm_sid"
MAX_BODY = 16 * 1024
SESSION_IDLE_S = 8 * 3600
SESSION_MAX_S = 24 * 3600
MAX_SESSIONS = 16
FAIL_WINDOW_S = 15 * 60
FAIL_MAX_PER_IP = 5
FAIL_MAX_GLOBAL = 30
LOG_LINES = 200

SECURITY_HEADERS = (
    ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; "
                                "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"),
    ("X-Frame-Options", "DENY"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "same-origin"),
    ("Cache-Control", "no-store"),
)


# ====================================================================== zadanie / odpowiedz

class Request(object):
    def __init__(self, method: str, path: str, query: str = "", headers: Optional[Dict[str, str]] = None,
                 body: bytes = b"", client_ip: str = "", secure: bool = False):
        self.secure = bool(secure)
        self.method = (method or "GET").upper()
        self.path = path or "/"
        self.query = parse_qs(query or "", keep_blank_values=True)
        self.headers = dict((str(k).lower(), str(v)) for k, v in (headers or {}).items())
        self.body = body or b""
        self.client_ip = client_ip or ""
        self._form = None

    def form(self) -> Dict[str, str]:
        if self._form is None:
            try:
                parsed = parse_qs(self.body.decode("utf-8", errors="replace"), keep_blank_values=True)
            except Exception:  # noqa: BLE001
                parsed = {}
            self._form = dict((k, v[0]) for k, v in parsed.items() if v)
        return self._form

    def cookie(self, name: str) -> str:
        raw = self.headers.get("cookie", "")
        if not raw:
            return ""
        try:
            c = SimpleCookie()
            c.load(raw)
            return c[name].value if name in c else ""
        except Exception:  # noqa: BLE001
            return ""

    def arg(self, name: str) -> str:
        v = self.query.get(name)
        return v[0] if v else ""


class Response(object):
    def __init__(self, status: int = 200, body=b"", ctype: str = "text/html; charset=utf-8",
                 headers: Optional[List[Tuple[str, str]]] = None):
        self.status = status
        self.body = body.encode("utf-8") if isinstance(body, str) else (body or b"")
        self.headers = [("Content-Type", ctype)] + list(SECURITY_HEADERS) + list(headers or [])

    def header(self, name: str) -> str:
        for k, v in self.headers:
            if k.lower() == name.lower():
                return v
        return ""

KEY_FIELDS = (("telegram_token", "Telegram – token bota"), ("telegram_chat_id", "Telegram – chat ID"),
              ("ha_token", "Token API dla Home Assistant"), ("ha_webhook_url", "Adres webhooka Home Assistant"),
              ("tmdb_api_key", "Klucz API TMDB"), ("subs_api_key", "Napisy – klucz API"),
              ("subs_username", "Napisy – login"), ("subs_password", "Napisy – hasło"))



def _redirect(where: str = "/", headers=None) -> Response:
    return Response(303, b"", "text/plain; charset=utf-8", [("Location", where)] + list(headers or []))


def _text(status: int, text: str) -> Response:
    return Response(status, text, "text/plain; charset=utf-8")


def _json(status: int, data) -> Response:
    return Response(status, json.dumps(data, ensure_ascii=False, sort_keys=True), "application/json; charset=utf-8")


# ====================================================================== adresy LAN

def is_lan_address(ip: str) -> bool:
    """Prywatne/lokalne adresy: 10/8, 172.16/12, 192.168/16, 127/8, 169.254/16, fc00::/7, fe80::/10, ::1."""
    try:
        addr = ipaddress.ip_address((ip or "").split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if addr.is_unspecified or addr.is_multicast:
        return False
    if addr.is_loopback or addr.is_link_local:
        return True
    if isinstance(addr, ipaddress.IPv4Address):
        return any(addr in n for n in (ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.16.0.0/12"),
                                       ipaddress.ip_network("192.168.0.0/16")))
    return addr in ipaddress.ip_network("fc00::/7")


# ====================================================================== limit blednych prob

class FailLimiter(object):
    def __init__(self, clock: Callable[[], float] = time.time):
        self.clock = clock
        self._lock = threading.Lock()
        self._ip = {}            # type: Dict[str, List[float]]
        self._all = []           # type: List[float]

    def _prune(self, now):
        self._all = [t for t in self._all if now - t < FAIL_WINDOW_S]
        for ip in list(self._ip):
            self._ip[ip] = [t for t in self._ip[ip] if now - t < FAIL_WINDOW_S]
            if not self._ip[ip]:
                del self._ip[ip]

    def blocked(self, ip: str) -> bool:
        with self._lock:
            self._prune(self.clock())
            return len(self._ip.get(ip, ())) >= FAIL_MAX_PER_IP or len(self._all) >= FAIL_MAX_GLOBAL

    def fail(self, ip: str) -> None:
        with self._lock:
            now = self.clock()
            self._prune(now)
            self._ip.setdefault(ip, []).append(now)
            self._all.append(now)

    def ok(self, ip: str) -> None:
        with self._lock:
            self._ip.pop(ip, None)


# ====================================================================== status (wspolny dla strony i API)

_FORBIDDEN_KEYS = ("url", "link", "stream_url", "username", "password", "user", "pass", "token", "host")


def _scrub(obj, depth: int = 0):
    if depth > 4:
        return None
    if isinstance(obj, dict):
        return dict((str(k), _scrub(v, depth + 1)) for k, v in obj.items()
                    if str(k).lower() not in _FORBIDDEN_KEYS)
    if isinstance(obj, (list, tuple)):
        return [_scrub(v, depth + 1) for v in list(obj)[:50]]
    if isinstance(obj, (bool, int, float)) or obj is None:
        return obj
    return notify_ext.sanitize(obj)


def relay_stats():
    """Statystyki modulu relay (jesli istnieje): relay.stats / get_stats / status - dict albo wywolanie."""
    try:
        mod = importlib.import_module((__package__ or "PLMaker") + ".relay")
    except Exception:  # noqa: BLE001 - brak modulu = brak statystyk
        return None
    for name in ("stats", "get_stats", "status"):
        val = getattr(mod, name, None)
        if val is None:
            continue
        try:
            val = val() if callable(val) else val
        except Exception as exc:  # noqa: BLE001
            _log.debug("relay.%s: %s", name, log.mask(str(exc)))
            return None
        return _scrub(val) if isinstance(val, dict) else None
    return None


def _playing_and_standby():
    standby_mod = sys.modules.get("Screens.Standby")
    standby = bool(getattr(standby_mod, "inStandby", None)) if standby_mod is not None else False
    playing = False
    session = compat.get_session()
    if session is not None and not standby:
        try:
            ref = session.nav.getCurrentlyPlayingServiceReference()
            playing = ref is not None and (not hasattr(ref, "valid") or bool(ref.valid()))
        except Exception:  # noqa: BLE001
            playing = False
    return playing, standby


def _int_or_none(v):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return None
    return v


def collect_status(now: Optional[float] = None) -> dict:
    """Stan dla /api/status i strony. Bez linku, loginu, hasla i hosta dostawcy."""
    from . import settings
    now = time.time() if now is None else now
    try:
        state = settings.load_state() or {}
    except Exception:  # noqa: BLE001
        state = {}
    acc = state.get("account") if isinstance(state.get("account"), dict) else {}
    exp = _int_or_none(acc.get("exp_date")) or None
    stats = state.get("stats") if isinstance(state.get("stats"), dict) else {}
    channels = _int_or_none(stats.get("live_kept"))
    if channels is None:
        try:
            idx = settings.load_channels_index()
            channels = len(idx.get("channels") or []) if idx else None
        except Exception:  # noqa: BLE001
            channels = None
    media = state.get("media_update") if isinstance(state.get("media_update"), dict) else {}
    nxt = None
    try:
        from . import scheduler
        nxt = int(scheduler.get_scheduler().next_run() or 0) or None
    except Exception:  # noqa: BLE001
        nxt = None
    updating = False
    try:
        from . import worker
        updating = bool(worker.get_worker().is_running())
    except Exception:  # noqa: BLE001
        pass
    playing, standby = _playing_and_standby()
    last_run = _int_or_none(state.get("last_run")) or None
    return {
        "version": __version__,
        "account_status": notify_ext.sanitize(acc.get("status") or "") if acc else "",
        "account_expiry_ts": exp,
        "days_left": notify_ext.days_left(exp, now) if exp else None,
        "max_connections": _int_or_none(acc.get("max_connections")),
        "active_connections": _int_or_none(acc.get("active_cons")),
        "account_checked_ts": _int_or_none(acc.get("checked")),
        "last_update_ts": last_run,
        "last_update_ok": bool(state.get("last_ok")) if last_run else None,
        "last_success_ts": _int_or_none(state.get("last_success")) or None,
        "last_error": notify_ext.sanitize(state.get("last_error") or "") if last_run else "",
        "media_last_update_ts": _int_or_none(media.get("last_run")) or None,
        "media_last_update_ok": bool(media.get("ok")) if media.get("last_run") else None,
        "channels": channels,
        "next_auto_update_ts": nxt,
        "watchdog_restarts_today": notify_ext.watchdog_restarts_today(),
        "relay": relay_stats(),
        "playing": bool(playing),
        "standby": bool(standby),
        "updating": updating,
    }


# ====================================================================== akcje (watek GUI)

_jobs = {"test": None, "update": None}     # ostatni wynik zlecony z panelu: {"running", "ok", "text", "ts"}
_jobs_lock = threading.Lock()


def _set_job(name: str, **kw) -> None:
    with _jobs_lock:
        cur = dict(_jobs.get(name) or {})
        cur.update(kw)
        cur["ts"] = int(time.time())
        _jobs[name] = cur


def _call_gui(fn) -> None:
    """Na Enigmie: reactor.callFromThread (watek GUI). PC/testy: od razu."""
    if compat.IS_ENIGMA:
        try:
            from twisted.internet import reactor
            reactor.callFromThread(fn)
            return
        except ImportError:  # pragma: no cover
            pass
    fn()


def start_update(scope: str) -> Tuple[bool, str]:
    """Zlecenie aktualizacji ("channels" | "media") przez istniejacy worker. (zlecono?, komunikat)."""
    from . import settings, worker
    w = worker.get_worker()
    if w.is_running():
        return False, "Trwa inna aktualizacja – poczekaj na jej zakończenie."
    source = settings.load_source()
    if not (source.link or "").strip():
        return False, "Najpierw zapisz źródło (link do listy)."
    label = "kanałów" if scope == "channels" else "filmów i seriali"

    def done(res):
        ok = bool(getattr(res, "ok", False))
        _set_job("update", running=False, ok=ok,
                 text="Aktualizacja %s: %s" % (label, "zakończona" if ok else
                                               "nieudana – " + notify_ext.sanitize(getattr(res, "error", "") or "błąd")))
        if scope == "channels":
            try:
                from . import scheduler
                scheduler.get_scheduler().reschedule()
            except Exception:  # noqa: BLE001
                pass

    def go():
        try:
            opts = settings.get_options()
            # mode "auto": ochrona przed obcieta lista (nikt nie oglada podgladu na TV)
            if scope == "channels":
                req = worker.UpdateRequest(mode="auto", options=opts, source=source, apply=True,
                                           scope=worker.SCOPE_CHANNELS)
                w.start(req, None, done)
            else:
                req = worker.UpdateRequest(mode="auto", options=opts, source=source, apply=True,
                                           scope=worker.SCOPE_MEDIA)
                w.start_media(req, None, done)
        except Exception as exc:  # noqa: BLE001 - BusyError i inne
            _set_job("update", running=False, ok=False, text=notify_ext.sanitize(str(exc)))

    _set_job("update", running=True, ok=None, text="Trwa aktualizacja %s…" % label)
    _call_gui(go)
    _log.info("Panel WWW: zlecono aktualizacje %s", scope)
    return True, "Zlecono aktualizację %s." % label


def _connection_test_fn():
    from .ui import connection_test
    return connection_test


def start_connection_test() -> Tuple[bool, str]:
    from . import settings
    src = settings.load_source()
    if not (src.link or "").strip():
        return False, "Najpierw zapisz źródło (link do listy)."
    with _jobs_lock:
        if (_jobs.get("test") or {}).get("running"):
            return False, "Test już trwa."
    _set_job("test", running=True, ok=None, text="Sprawdzam połączenie…")
    fn = _connection_test_fn()

    def done(res):
        res = res or {}
        _set_job("test", running=False, ok=bool(res.get("ok")), text=notify_ext.sanitize(res.get("text") or ""))

    def failed(_exc):
        _set_job("test", running=False, ok=False, text="Nie można połączyć się z serwerem dostawcy.")

    compat.run_in_thread(fn, src, settings.get_options(), on_done=done, on_error=failed)
    return True, "Test połączenia uruchomiony."


def _link_needs_login(link: str) -> bool:
    try:
        from .ui import link_needs_login
        return link_needs_login(link)
    except Exception:  # noqa: BLE001 - zapasowo ta sama regula
        try:
            parts = urlsplit((link or "").strip())
        except ValueError:
            return False
        if not parts.scheme or not parts.netloc or "@" in parts.netloc or "username=" in (parts.query or "").lower():
            return False
        path = (parts.path or "").strip("/").lower()
        return path in ("", "player_api.php", "c", "panel")


def save_source_from_form(form: Dict[str, str]) -> Tuple[bool, str]:
    from . import settings
    from .model import SourceConfig
    link = (form.get("link") or "").strip()
    if not link:
        return False, "Wklej link do listy."
    if len(link) > 2048 or not link.lower().startswith(("http://", "https://")):
        return False, "To nie wygląda na link do listy IPTV (powinien zaczynać się od http:// lub https://)."
    if _link_needs_login(link):
        user, pw = (form.get("username") or "").strip(), form.get("password") or ""
        if not user or not pw:
            return False, "Ten adres wymaga loginu i hasła."
    else:
        user, pw = "", ""
    for s in (user, pw):
        if s and len(s) >= 2:
            log.register_secret(s)
    src = SourceConfig(link=link, username=user, password=pw, name=settings.host_from_link(link) or "IPTV")
    settings.save_source(src)                     # 0600, log zamaskowany
    try:
        from . import worker
        worker.invalidate_catalog()
    except Exception:  # noqa: BLE001
        pass
    _log.info("Panel WWW: zapisano nowe zrodlo")
    return True, "Zapisano źródło."


# ====================================================================== strona HTML

_CSS = """
:root{--bg:#0f1115;--card:#191c22;--fg:#e8e8ea;--mut:#9aa0aa;--acc:#3d8bfd;--ok:#3fb950;--err:#f85149;--bd:#2a2e36}
@media (prefers-color-scheme: light){:root{--bg:#f4f5f7;--card:#fff;--fg:#16181d;--mut:#5b616b;--bd:#dfe2e6}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.45 system-ui,sans-serif}
main{max-width:720px;margin:0 auto;padding:16px}h1{font-size:1.3em;margin:4px 0 12px}h2{font-size:1.05em;margin:0 0 8px}
section{background:var(--card);border:1px solid var(--bd);border-radius:12px;padding:14px;margin:0 0 14px}
table{width:100%;border-collapse:collapse}td{padding:4px 0;vertical-align:top}td:first-child{color:var(--mut);width:48%}
label{display:block;margin:8px 0 4px;color:var(--mut);font-size:.92em}
input{width:100%;padding:11px;border-radius:8px;border:1px solid var(--bd);background:var(--bg);color:var(--fg);font-size:16px}
button{width:100%;padding:12px;margin-top:10px;border:0;border-radius:8px;background:var(--acc);color:#fff;font-size:16px}
button.sec{background:transparent;color:var(--fg);border:1px solid var(--bd)}form{margin:0}
.row{display:grid;grid-template-columns:1fr 1fr;gap:10px}@media (max-width:420px){.row{grid-template-columns:1fr}}
.msg{padding:10px 12px;border-radius:8px;margin:0 0 14px;border:1px solid var(--bd)}.ok{color:var(--ok)}.err{color:var(--err)}
.mut{color:var(--mut);font-size:.9em}pre{white-space:pre-wrap;word-break:break-all;font-size:12px;max-height:60vh;overflow:auto;margin:0}
code{word-break:break-all}
"""


def _e(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def _fmt_ts(ts) -> str:
    if not ts:
        return "–"
    try:
        return time.strftime("%d.%m.%Y %H:%M", time.localtime(int(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return "–"


def _page(title: str, body: str, refresh: int = 0) -> str:
    meta = '<meta http-equiv="refresh" content="%d">' % refresh if refresh else ""
    return ('<!doctype html><html lang="pl"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">%s<title>%s</title>'
            '<style>%s</style></head><body><main>%s</main></body></html>' % (meta, _e(title), _CSS, body))


def login_page(msg: str = "", base: str = "") -> str:
    m = '<div class="msg err">%s</div>' % _e(msg) if msg else ""
    return _page("PLMaker – logowanie", (
        '<h1>PLMaker</h1>%s<section><h2>Podaj PIN</h2>'
        '<p class="mut">PIN widać na telewizorze: PLMaker → Ustawienia → Zaawansowane → Funkcje eksperymentalne → wiersz „Panel WWW na telefonie” (OK pokazuje adres i PIN).</p>'
        '<form method="post" action="%s/login"><label for="pin">PIN (6 cyfr)</label>'
        '<input id="pin" name="pin" inputmode="numeric" pattern="[0-9]{6}" maxlength="6" autocomplete="off" autofocus>'
        '<button type="submit">Zaloguj</button></form></section>') % (m, _e(base)))


def _yesno(v) -> str:
    if v is None:
        return "–"
    return '<span class="ok">tak</span>' if v else '<span class="err">nie</span>'


def main_page(sess: dict, status: dict, masked: dict, base: str = "") -> str:
    csrf = _e(sess["csrf"])
    hidden = '<input type="hidden" name="csrf" value="%s">' % csrf

    def btn(action, text, cls=""):
        return ('<form method="post" action="%s">%s<button type="submit"%s>%s</button></form>'
                % (_e(base + action), hidden, ' class="%s"' % cls if cls else "", _e(text)))

    flash = sess.pop("flash", None)
    parts = ['<h1>PLMaker %s</h1>' % _e(status.get("version"))]
    if flash:
        txt = _e(notify_ext.sanitize(flash[1]))
        if len(flash) > 2 and flash[2]:
            # swiezy token API poza sanitize: load_extras (OpenWebif, tick powiadomien) rejestruje go juz jako sekret
            txt += ' <code>%s</code>' % _e(flash[2])
        parts.append('<div class="msg %s">%s</div>' % ("ok" if flash[0] else "err", txt))
    with _jobs_lock:
        jobs = dict((k, dict(v)) for k, v in _jobs.items() if v)
    for name in ("update", "test"):
        j = jobs.get(name)
        if j:
            cls = "mut" if j.get("running") else ("ok" if j.get("ok") else "err")
            parts.append('<div class="msg %s">%s <span class="mut">(%s)</span></div>'
                         % (cls, _e(notify_ext.sanitize(j.get("text"))), _e(_fmt_ts(j.get("ts")))))
    dl = status.get("days_left")
    exp = _fmt_ts(status.get("account_expiry_ts")).split(" ")[0] if status.get("account_expiry_ts") else "–"
    if dl is not None:
        exp += " (%s)" % ("wygasło" if dl < 0 else "zostało %d %s" % (dl, "dzień" if dl == 1 else "dni"))
    cons = "–"
    if status.get("max_connections") is not None:
        cons = "%s z %s" % (status.get("active_connections") if status.get("active_connections") is not None
                            else "?", status.get("max_connections"))
    rows = [
        ("Wersja wtyczki", _e(status.get("version"))),
        ("Ostatnia aktualizacja", "%s %s" % (_e(_fmt_ts(status.get("last_update_ts"))),
                                             _yesno(status.get("last_update_ok")))),
        ("Kanały", _e(status.get("channels") if status.get("channels") is not None else "–")),
        ("Konto ważne do", _e(exp)),
        ("Połączenia", _e(cons)),
        ("Następna auto-aktualizacja", _e(_fmt_ts(status.get("next_auto_update_ts")))),
        ("Filmy i seriale", "%s %s" % (_e(_fmt_ts(status.get("media_last_update_ts"))),
                                       _yesno(status.get("media_last_update_ok")))),
        ("Wznowienia obrazu dziś", _e(status.get("watchdog_restarts_today"))),
        ("Dekoder", _e("czuwanie" if status.get("standby") else ("odtwarza" if status.get("playing") else "włączony"))),
    ]
    if status.get("last_update_ok") is False and status.get("last_error"):
        rows.append(("Błąd", '<span class="err">%s</span>' % _e(status.get("last_error"))))
    parts.append('<section><h2>Status</h2><table>%s</table></section>'
                 % "".join("<tr><td>%s</td><td>%s</td></tr>" % (_e(k), v) for k, v in rows))
    busy = status.get("updating")
    parts.append('<section><h2>Aktualizacja</h2>%s<div class="row">%s%s</div></section>' % (
        '<p class="mut">Trwa aktualizacja…</p>' if busy else "",
        btn("/update/channels", "Aktualizuj kanały"), btn("/update/media", "Aktualizuj filmy i seriale")))
    cur = masked.get("link") or "brak"
    if masked.get("username"):
        cur += " (login i hasło zapisane)"
    parts.append(
        '<section><h2>Źródło</h2><p class="mut">Obecnie: <code>%s</code></p>'
        '<form method="post" action="%s/source" autocomplete="off">%s'
        '<label for="link">Link do listy (albo adres panelu)</label>'
        '<input id="link" name="link" type="url" inputmode="url" autocomplete="off" autocapitalize="off" '
        'spellcheck="false" placeholder="http://…">'
        '<label for="u">Login (tylko gdy link to sam adres panelu)</label>'
        '<input id="u" name="username" autocomplete="off" autocapitalize="off" spellcheck="false">'
        '<label for="p">Hasło</label><input id="p" name="password" type="password" autocomplete="new-password">'
        '<button type="submit">Zapisz</button></form>%s</section>'
        % (_e(cur), _e(base), hidden, btn("/test", "Test połączenia", "sec")))
    fields = "".join(
        '<label for="k_%s">%s</label><input id="k_%s" name="%s" type="password" autocomplete="new-password">'
        % (name, _e(label), name, name) for name, label in KEY_FIELDS)
    parts.append('<section><h2>Klucze i długie linki</h2><p class="mut">Puste pole = bez zmian. Można też plikiem '
                 '<code>plmaker_klucze.txt</code> (/tmp albo USB), linie nazwa=wartość.</p>'
                 '<form method="post" action="%s/keys" autocomplete="off">%s%s'
                 '<button type="submit">Zapisz klucze</button></form></section>' % (_e(base), hidden, fields))
    parts.append('<section><h2>Home Assistant i powiadomienia</h2>'
                 '<p class="mut">API: <code>%s/api/status?token=…</code> (token pokazywany tylko raz).</p>'
                 '<div class="row">%s%s</div></section>'
                 % (_e(base), btn("/token", "Nowy token API", "sec"),
                    btn("/notify-test", "Wyślij test powiadomień", "sec")))
    lines = log.tail(LOG_LINES)                       # juz zamaskowane; dodatkowo znane sekrety zrodla
    parts.append('<section><h2>Log (ostatnie %d linii)</h2><pre>%s</pre></section>'
                 % (LOG_LINES, _e(notify_ext.scrub_secrets("\n".join(lines))) or "(pusty)"))
    parts.append(btn("/logout", "Wyloguj", "sec"))
    running = busy or any((j or {}).get("running") for j in jobs.values())
    return _page("PLMaker", "".join(parts), refresh=5 if running else 0)


# ====================================================================== panel

class Panel(object):
    def __init__(self, pin: Optional[str] = None, clock: Callable[[], float] = time.time,
                 extras: Optional[Callable[[], dict]] = None, base: str = ""):
        self.base = normalize_base(base)
        self.clock = clock
        self.extras = extras or notify_ext.load_extras
        self.limiter = FailLimiter(clock)
        self._lock = threading.Lock()
        self.sessions = {}       # type: Dict[str, dict]
        self.pin = pin if pin and valid_pin(pin) else new_pin()
        self.fixed = False       # True = staly PIN z extras.json (nie losowy)
        self.closed = False     # panel wylaczony: otwarte polaczenia keep-alive dostaja 503

    # --- sesje
    def _new_session(self) -> str:
        now = self.clock()
        with self._lock:
            if len(self.sessions) >= MAX_SESSIONS:
                oldest = min(self.sessions, key=lambda k: self.sessions[k]["seen"])
                self.sessions.pop(oldest, None)
            sid = secrets.token_urlsafe(32)
            self.sessions[sid] = {"csrf": secrets.token_urlsafe(32), "created": now, "seen": now}
        return sid

    def _session(self, req: Request) -> Optional[dict]:
        sid = req.cookie(COOKIE)
        if not sid:
            return None
        now = self.clock()
        with self._lock:
            sess = self.sessions.get(sid)
            if sess is None:
                return None
            if now - sess["seen"] > SESSION_IDLE_S or now - sess["created"] > SESSION_MAX_S:
                self.sessions.pop(sid, None)
                return None
            sess["seen"] = now
            sess["sid"] = sid
            return sess

    def logout_all(self) -> None:
        with self._lock:
            self.sessions.clear()

    def _cookie(self, sid: str, max_age: int = SESSION_MAX_S, secure: bool = False) -> Tuple[str, str]:
        return ("Set-Cookie", "%s=%s; Path=%s; HttpOnly; SameSite=Strict; Max-Age=%d%s"
                % (COOKIE, sid, self.base or "/", max_age, "; Secure" if secure else ""))

    @staticmethod
    def _is_secure(req: Request) -> bool:
        """https bezposrednio albo za proxy (X-Forwarded-Proto) - wtedy ciasteczko z atrybutem Secure."""
        return bool(getattr(req, "secure", False)) or \
            (req.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower() == "https"

    def _home(self) -> str:
        return (self.base or "") + "/"

    def _local_path(self, path: str) -> Optional[str]:
        """Sciezka zadania -> sciezka panelu ("/plmaker/login" -> "/login"); None = spoza panelu."""
        path = path or "/"
        if not self.base:
            return path.rstrip("/") or "/"
        if path == self.base or path.startswith(self.base + "/"):
            return path[len(self.base):].rstrip("/") or "/"
        return None

    # --- wejscie
    def handle(self, req: Request) -> Response:
        if self.closed:
            return Response(503, "Panel WWW wyłączony.", "text/plain; charset=utf-8",
                            headers=[("Connection", "close")])
        try:
            return self._handle(req)
        except Exception as exc:  # noqa: BLE001 - nigdy traceback ani sekrety w odpowiedzi
            _log.warning("Panel WWW: blad %s: %s", exc.__class__.__name__, log.mask(str(exc)))
            return _text(500, "Błąd wewnętrzny – szczegóły w logu.")

    def _origin_ok(self, req: Request) -> bool:
        origin = req.headers.get("origin")
        if not origin:
            return True
        if origin == "null":
            # przegladarki (Brave/Chrome przy Referrer-Policy no-referrer albo prywatnosci) wysylaja Origin: null
            # takze dla formularza z tej samej strony - wtedy decyduje Sec-Fetch-Site (nie da sie go podrobic z JS)
            return (req.headers.get("sec-fetch-site") or "") in ("same-origin", "none")
        try:
            got = (urlsplit(origin).netloc or "").lower()
        except ValueError:
            return False
        if not got:
            return False
        # za proxy (np. https://dekoder... -> OpenWebif) Host bywa adresem wewnetrznym; X-Forwarded-Host
        # ustawia proxy, a przegladarka nie moze go podrobic w zadaniu z obcej strony
        hosts = [req.headers.get("host") or ""]
        hosts += [h.strip() for h in (req.headers.get("x-forwarded-host") or "").split(",") if h.strip()]
        return any(got == h.lower() for h in hosts if h)

    def _handle(self, req: Request) -> Response:
        if not is_lan_address(req.client_ip):
            _log.warning("Panel WWW: odrzucono adres spoza sieci lokalnej")
            return _text(403, "Dostęp tylko z sieci lokalnej.")
        if len(req.body) > MAX_BODY:
            return _text(413, "Za duże zapytanie.")
        path = self._local_path(req.path)
        if path is None:
            return _text(404, "Nie znaleziono.")
        if path == "/api/status":
            return self._api_status(req)
        if req.method == "POST":
            if not self._origin_ok(req):
                return _text(403, "Nieprawidłowe pochodzenie zapytania.")
            if path == "/login":
                return self._login(req)
            sess = self._session(req)
            if sess is None:
                return _redirect(self._home())
            if not hmac.compare_digest(str(req.form().get("csrf", "")).encode("utf-8"),
                                       sess["csrf"].encode("utf-8")):
                return _text(403, "Nieprawidłowy token formularza – odśwież stronę.")
            return self._action(path, req, sess)
        if req.method not in ("GET", "HEAD"):
            return _text(405, "Metoda niedozwolona.")
        if path == "/":
            sess = self._session(req)
            if sess is None:
                return Response(200, login_page(base=self.base))
            return self._main(sess)
        return _text(404, "Nie znaleziono.")

    def _login(self, req: Request) -> Response:
        ip = req.client_ip
        if self.limiter.blocked(ip):
            return Response(429, login_page("Za dużo błędnych prób. Spróbuj za kilkanaście minut.", self.base),
                            headers=[("Retry-After", str(FAIL_WINDOW_S))])
        pin = (req.form().get("pin") or "").strip()
        if not (valid_pin(pin) and hmac.compare_digest(pin.encode("ascii"), self.pin.encode("ascii"))):
            self.limiter.fail(ip)
            _log.warning("Panel WWW: bledny PIN")
            return Response(401, login_page("Błędny PIN.", self.base))
        self.limiter.ok(ip)
        sid = self._new_session()
        _log.info("Panel WWW: zalogowano")
        return _redirect(self._home(), [self._cookie(sid, secure=self._is_secure(req))])

    def _main(self, sess: dict) -> Response:
        from . import settings
        try:
            masked = settings.mask_source(settings.load_source())
        except Exception:  # noqa: BLE001
            masked = {}
        return Response(200, main_page(sess, collect_status(self.clock()), masked, self.base))

    def _flash(self, sess: dict, ok: bool, text: str, extra: str = "") -> Response:
        with self._lock:
            s = self.sessions.get(sess.get("sid", ""))
            if s is not None:
                s["flash"] = (bool(ok), text, extra) if extra else (bool(ok), text)
        return _redirect(self._home())

    def _action(self, path: str, req: Request, sess: dict) -> Response:
        if path == "/logout":
            with self._lock:
                self.sessions.pop(sess.get("sid", ""), None)
            return _redirect(self._home(), [self._cookie("", 0, self._is_secure(req))])
        if path == "/source":
            ok, msg = save_source_from_form(req.form())
            return self._flash(sess, ok, msg)
        if path == "/keys":
            names = keyfile.save(dict((n, req.form().get(n, "")) for n, _l in KEY_FIELDS))
            if names:
                _log.info("Panel WWW: zapisano klucze: %s", ", ".join(names))
            return self._flash(sess, bool(names), "Zapisano klucze." if names else "Nic nie wpisano.")
        if path == "/test":
            return self._flash(sess, *start_connection_test())
        if path == "/update/channels":
            return self._flash(sess, *start_update("channels"))
        if path == "/update/media":
            return self._flash(sess, *start_update("media"))
        if path == "/token":
            tok = secrets.token_urlsafe(24)
            notify_ext.save_extras({"api_token": tok})
            _log.info("Panel WWW: wygenerowano nowy token API")
            return self._flash(sess, True, "Nowy token API (zapisz go teraz, nie zostanie pokazany ponownie):", tok)
        if path == "/notify-test":
            n = notify_ext.send_test()
            return self._flash(sess, bool(n), "Wysłano powiadomienie testowe." if n else
                               "Brak skonfigurowanego Telegrama/webhooka albo limit wysyłek.")
        return _text(404, "Nie znaleziono.")

    def _api_status(self, req: Request) -> Response:
        if req.method not in ("GET", "HEAD"):
            return _json(405, {"error": "method"})
        ip = req.client_ip
        if self.limiter.blocked(ip):
            return _json(429, {"error": "too_many_attempts"})
        want = str(self.extras().get("api_token") or "")
        if not want:
            return _json(403, {"error": "api_disabled"})
        got = req.arg("token") or req.headers.get("x-plmaker-token", "")
        auth = req.headers.get("authorization", "")
        if not got and auth.lower().startswith("bearer "):
            got = auth[7:].strip()
        if not got or not hmac.compare_digest(got.encode("utf-8"), want.encode("utf-8")):
            self.limiter.fail(ip)
            return _json(401, {"error": "unauthorized"})
        return _json(200, collect_status(self.clock()))


def normalize_base(base) -> str:
    """"plmaker/" -> "/plmaker"; "" i "/" -> "" (panel w katalogu glownym). Tylko [a-z0-9_-] w segmentach."""
    base = str(base or "").strip().strip("/")
    if not base:
        return ""
    segs = base.split("/")
    for seg in segs:
        if not seg or not all(c.isalnum() and c.isascii() or c in "-_" for c in seg):
            raise ValueError("niepoprawna sciezka panelu")
    return "/" + "/".join(segs)


def valid_pin(pin) -> bool:
    pin = "" if pin is None else str(pin)
    # tylko cyfry ASCII: str.isdigit() przepuszcza np. cyfry arabskie, a compare_digest(str) rzuca wtedy TypeError
    return len(pin) == 6 and all("0" <= ch <= "9" for ch in pin)


def new_pin() -> str:
    return "%06d" % secrets.randbelow(10 ** 6)


# ====================================================================== serwer (Twisted albo http.server)

_server = {"kind": None, "port": None, "handle": None, "panel": None}
_server_lock = threading.Lock()


def _hdr(v) -> str:
    return v.decode("latin-1") if isinstance(v, bytes) else str(v)


def request_from_twisted(request) -> Request:
    """twisted.web.server.Request -> Request (adres klienta bezposredni, nie z naglowkow)."""
    uri = _hdr(request.uri)
    path, _, query = uri.partition("?")
    headers = dict((_hdr(k), _hdr(v[-1])) for k, v in request.requestHeaders.getAllRawHeaders())
    try:
        body = request.content.read(MAX_BODY + 1) if request.content is not None else b""
    except Exception:  # noqa: BLE001
        body = b""
    try:
        ip = request.getClientAddress().host
    except Exception:  # noqa: BLE001
        ip = request.getClientIP() or ""
    try:
        secure = bool(request.isSecure())
    except Exception:  # noqa: BLE001
        secure = False
    return Request(_hdr(request.method), path, query, headers, body, ip, secure)


def render_twisted(panel: Panel, request) -> bytes:
    """Wspolny adapter Twisted: osobny port i zasob w OpenWebif."""
    resp = panel.handle(request_from_twisted(request))
    request.setResponseCode(resp.status)
    for k, v in resp.headers:
        request.setHeader(k.encode("latin-1"), v.encode("latin-1"))
    return resp.body


def _twisted_start(panel: Panel, port: int, interface: str):
    from twisted.internet import reactor
    from twisted.web import resource, server

    class _Res(resource.Resource):
        isLeaf = True

        def render(self, request):
            return render_twisted(panel, request)

    class _QuietSite(server.Site):
        def log(self, request):          # dziennik dostepu Twisted mialby ?token= - wylaczony
            pass

    site = _QuietSite(_Res())
    site.noisy = False
    listening = reactor.listenTCP(port, site, interface=interface)
    return listening, listening.getHost().port


def _stdlib_start(panel: Panel, port: int, interface: str):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class _H(BaseHTTPRequestHandler):
        server_version = "PLMaker"
        sys_version = ""

        def _do(self):
            path, _, query = self.path.partition("?")
            try:
                n = min(int(self.headers.get("Content-Length") or 0), MAX_BODY + 1)
            except ValueError:
                n = 0
            body = self.rfile.read(n) if n > 0 else b""
            resp = panel.handle(Request(self.command, path, query, dict(self.headers.items()), body,
                                        self.client_address[0]))
            self.send_response(resp.status)
            for k, v in resp.headers:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(resp.body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(resp.body)

        do_GET = do_POST = do_HEAD = _do

        def log_message(self, *args):    # bez dziennika dostepu (token w adresie)
            pass

    class _Srv(ThreadingHTTPServer):
        def server_bind(self):
            # HTTPServer.server_bind wola socket.getfqdn() - odwrotne DNS potrafi trwac 10 s i blokowac GUI
            import socketserver
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    srv = _Srv((interface or "0.0.0.0", port), _H)
    srv.daemon_threads = True
    th = threading.Thread(target=srv.serve_forever, name="PLMaker-webui", daemon=True)
    th.start()
    return srv, srv.server_address[1]


def _have_twisted() -> bool:
    try:
        import twisted.web.server  # noqa: F401
        return True
    except ImportError:
        return False


def port_enabled(cfg: Optional[dict] = None) -> bool:
    """Osobny port panelu (http://IP:port) - opcjonalny, gdy panel jest w menu OpenWebif."""
    cfg = notify_ext.load_extras() if cfg is None else cfg
    return bool(cfg.get("webui_port_enabled", True))


def start(port: Optional[int] = None, interface: str = "", pin: Optional[str] = None,
          use_twisted: Optional[bool] = None) -> int:
    """Idempotentne: dziala juz na tym porcie -> nic. Zwraca faktyczny port (0 = nie wystartowal).
    PIN: argument, albo webui_pin z extras.json, albo losowy (nowy przy kazdym starcie)."""
    cfg = notify_ext.load_extras()
    if port is None:
        port = int(cfg.get("webui_port") or DEFAULT_PORT)
    with _server_lock:
        if _server["handle"] is not None and port in (_server["port"], 0):
            return _server["port"]
    stop()
    owp = _owif.get("panel")
    fixed = pin if valid_pin(pin) else configured_pin(cfg)
    # losowy PIN wspolny z OpenWebif - ale nie stary staly (po wyczyszczeniu pola mialby zostac losowy)
    panel = Panel(fixed or (owp.pin if owp is not None and not owp.fixed else None))
    panel.fixed = bool(fixed)
    if use_twisted is None:
        use_twisted = _have_twisted() and compat.IS_ENIGMA
    try:
        handle, real = (_twisted_start if use_twisted else _stdlib_start)(panel, int(port), interface)
    except Exception as exc:  # noqa: BLE001 - zajety port itp.
        _log.error("Panel WWW nie wystartowal na porcie %s: %s", port, log.mask(str(exc)))
        return 0
    with _server_lock:
        _server.update(kind="twisted" if use_twisted else "stdlib", port=real, handle=handle, panel=panel)
    _share_pin(panel.pin, panel.fixed)                # /plmaker z tym samym PIN-em co osobny port
    notify_ext.install_watchdog_hook()               # licznik wznowien obrazu dla statusu
    _log.info("Panel WWW uruchomiony na porcie %d", real)
    return real


def stop() -> None:
    with _server_lock:
        kind, handle, panel = _server["kind"], _server["handle"], _server["panel"]
        _server.update(kind=None, port=None, handle=None, panel=None)
    if panel is not None:
        # stopListening zamyka tylko nasluch - polaczenia keep-alive (telefon z odswiezaniem co 5 s) zyly dalej
        panel.closed = True
        panel.logout_all()
    if handle is None:
        return
    try:
        if kind == "twisted":
            handle.stopListening()
        else:
            handle.shutdown()
            handle.server_close()
    except Exception as exc:  # noqa: BLE001
        _log.debug("Panel WWW stop: %s", log.mask(str(exc)))
    _log.info("Panel WWW zatrzymany")


def autostart() -> int:
    """Z plugin.sessionstart: start tylko gdy webui_enabled w extras.json."""
    cfg = notify_ext.load_extras()
    if not cfg.get("webui_enabled") or not port_enabled(cfg):
        return 0
    return start()


def is_running() -> bool:
    return _server["handle"] is not None


def current_port() -> Optional[int]:
    return _server["port"]


def current_pin() -> str:
    p = _server["panel"] or _owif.get("panel")
    if p is None and _owif.get("registered"):
        p = owif_panel()                  # /plmaker przed pierwszym wejsciem z telefonu - PIN juz ustalony
    return p.pin if p is not None else ""


def configured_pin(cfg: Optional[dict] = None) -> str:
    """Staly PIN z extras.json (jedyne zrodlo prawdy dla obu wejsc). "" = brak albo niepoprawny (losowy)."""
    cfg = notify_ext.load_extras() if cfg is None else cfg
    pin = str(cfg.get("webui_pin") or "").strip()
    if pin and not valid_pin(pin):
        _log.warning("Panel WWW: staly PIN w extras.json nie ma 6 cyfr - uzywam losowego")
        return ""
    return pin


def _panels() -> List[Panel]:
    return [p for p in (_server["panel"], _owif.get("panel")) if p is not None]


def _apply_pin(panels, pin: str, fixed: bool) -> None:
    for p in panels:
        if p.pin != pin or p.fixed != fixed:
            p.pin, p.fixed = pin, fixed
            p.logout_all()


def _share_pin(pin: str, fixed: bool) -> None:
    """Panel /plmaker (jesli juz jest) dostaje PIN osobnego portu."""
    owp = _owif.get("panel")
    if owp is not None:
        _apply_pin([owp], pin, fixed)


def set_pin(pin: str) -> bool:
    """Staly PIN z ustawien bez restartu serwera (Twisted zwalnia port dopiero w nastepnym obiegu reaktora,
    wiec stop+start na tym samym porcie konczyl sie "port zajety"). Pusty PIN = nowy losowy. Wylogowuje.
    Dotyczy obu wejsc (osobny port i /plmaker). False = osobny port nie dziala (trzeba go uruchomic)."""
    panels = _panels()
    pin = str(pin or "").strip()
    fixed = valid_pin(pin)
    new = pin if fixed else new_pin()
    for p in panels:
        p.pin, p.fixed = new, fixed
        p.logout_all()
    return _server["panel"] is not None


def sync_pin() -> None:
    """PIN z extras.json na oba wejscia (po zmianie ustawien); losowy PIN zostaje, chyba ze byl staly."""
    panels = _panels()
    fixed = configured_pin()
    if fixed:
        _apply_pin(panels, fixed, True)
        return
    stale = [p for p in panels if p.fixed]
    if stale:
        rnd = next((p.pin for p in panels if not p.fixed), None) or new_pin()
        _apply_pin(stale, rnd, False)


def new_session_pin() -> str:
    """Nowy losowy PIN (np. przycisk na TV) - wylogowuje wszystkie sesje (osobny port i OpenWebif).
    Przy stalym PIN-ie z ustawien tylko wylogowuje - PIN zostaje (zmienia sie go w ustawieniach)."""
    panels = _panels()
    if not panels:
        return ""
    fixed = configured_pin()
    pin = fixed or new_pin()
    for p in panels:
        p.pin, p.fixed = pin, bool(fixed)
        p.logout_all()
    return pin


# ---------------------------------------------------------------- panel w OpenWebif (/plmaker)

OWIF_BASE = "/plmaker"
_owif = {"panel": None, "registered": False}


def owif_panel() -> Panel:
    """Panel pod /plmaker (serwer OpenWebif). PIN wspolny z osobnym portem (albo staly z extras.json)."""
    with _server_lock:
        p = _owif.get("panel")
        if p is None:
            sp = _server["panel"]
            fixed = configured_pin()
            p = Panel(fixed or (sp.pin if sp is not None else None), base=OWIF_BASE)
            p.fixed = bool(fixed)
            _owif["panel"] = p
        return p


def owif_active(cfg: Optional[dict] = None) -> bool:
    """Zasob /plmaker odpowiada tylko, gdy panel WWW i opcja "Pokaż w menu OpenWebif" sa wlaczone."""
    cfg = notify_ext.load_extras() if cfg is None else cfg
    return bool(cfg.get("webui_enabled")) and bool(cfg.get("webui_openwebif", True))


def is_available() -> bool:
    """Panel dziala gdziekolwiek: osobny port albo zarejestrowany w OpenWebif i wlaczony."""
    if is_running():
        return True
    try:
        return bool(_owif.get("registered")) and owif_active()
    except Exception:  # noqa: BLE001
        return False


def local_ip() -> str:
    """Adres dekodera w LAN (UDP connect nie wysyla pakietow)."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0]
    except OSError:
        return "IP-dekodera"
    finally:
        s.close()


def pin_text() -> str:
    if not is_available():
        return "Panel WWW wyłączony."
    if not current_pin():
        owif_panel()
    where = []
    if is_running():
        where.append("http://%s:%d" % (local_ip(), current_port() or DEFAULT_PORT))
    if _owif.get("registered") and owif_active():
        where.append("http://%s%s  (OpenWebif → Dodatki → PLMaker)" % (local_ip(), OWIF_BASE))
    p = _server["panel"] or _owif.get("panel")
    return ("PLMaker – panel WWW na telefonie\n\nWejdź w przeglądarce telefonu na:\n%s\n\nPIN: %s%s\n\n"
            "(adres i PIN znajdziesz też w: Ustawienia → Zaawansowane → Funkcje eksperymentalne → Panel WWW)"
            % ("\n".join(where), current_pin(), " (stały, z ustawień)" if p is not None and p.fixed else ""))


def show_pin_on_tv(timeout: int = 90) -> None:
    """Okienko na TV z adresem i PINem (watek GUI)."""
    compat.add_popup(pin_text(), "info", timeout)
