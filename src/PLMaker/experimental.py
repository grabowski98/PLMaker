# -*- coding: utf-8 -*-
# PLMaker - integracja funkcji eksperymentalnych (strona ustawien "Funkcje eksperymentalne", SX).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Jedno miejsce, ktore wie, czy funkcja jest wlaczona, i ktore ja uruchamia / zatrzymuje:
#   start(session)        - plugin.sessionstart (reason 0)
#   stop()                - zamykanie Enigmy (plugin._on_shutdown)
#   apply_changes(a, b)   - zapis strony SX: wlaczenie/wylaczenie w trakcie pracy albo "Zadziała po restarcie"
#   + male haki dla workera, watchdoga, Playera i Plugins().
# Gwarancja: wszystko wylaczone (domyslnie) = zadnych watkow, portow, timerow ani zapisow - moduly
# eksperymentalne nie sa nawet importowane (poza odczytem extras.json, ktory bez pliku nic nie robi).
# Ustawienia: przelaczniki i parametry w config.plugins.plmaker.* (settings._DEFS); panel WWW, powiadomienia
# i sekrety (klucze, tokeny, hasla, PIN-y) w extras.json (0600) - nigdy w /etc/enigma2/settings.
from __future__ import annotations

import os
import sys
from typing import Callable, Dict, List, Optional

from . import compat, log

_log = log.get_logger(__name__)

# klucz funkcji -> (zrodlo przelacznika, klucz przelacznika)
FEATURES = (
    ("relay", "opt", "relay_enabled"),
    ("failover", "opt", "failover_enabled"),
    ("parental", "opt", "parental_enabled"),
    ("epg_catchup", "opt", "epg_catchup_enabled"),
    ("recorder", "opt", "recorder_enabled"),
    ("episodes", "opt", "episodes_notify"),
    ("subs", "opt", "subs_enabled"),
    ("webui", "extra", "webui_enabled"),
    ("notify", "extra", "notify_enabled"),
    ("feed", "opt", "feed_enabled"),
    ("speedtest", "opt", "speedtest_enabled"),
)
FEATURE_KEYS = tuple(f[0] for f in FEATURES)

# parametry, ktorych zmiana wymaga ponownego uruchomienia dzialajacej funkcji
RELAY_KEYS = ("relay_port", "relay_buffer_mb", "relay_prefill_s", "relay_give_up_s")
RECORDER_KEYS = ("recorder_backend", "recorder_path", "recorder_pad_before", "recorder_pad_after")
PARENTAL_KEYS = ("parental_lock_adult", "parental_use_enigma")
WEBUI_KEYS = ("webui_port", "webui_pin", "webui_port_enabled", "webui_openwebif")
EXTRA_KEYS = ("webui_enabled", "webui_openwebif", "webui_port_enabled", "webui_port", "webui_pin", "api_token", "notify_enabled", "telegram_token",
              "telegram_chat_id", "ha_webhook_url", "notify_expiry_days", "notify_update_failed", "notify_watchdog",
              "subs_api_key", "subs_username", "subs_password", "tmdb_api_key")
# wpisy w menu audycji (Plugins() -> WHERE_EVENTINFO) Enigma czyta tylko przy starcie
RESTART_FEATURES = ("epg_catchup", "recorder")
RESTART_TEXT = "Zadziała po restarcie dekodera"
_NAMES = {"epg_catchup": "Archiwum z programu TV", "recorder": "Nagrywanie kanałów IPTV"}


def _mod(name: str):
    """Modul eksperymentalny - import dopiero, gdy funkcja jest potrzebna."""
    import importlib
    return importlib.import_module("%s.%s" % (__package__, name))


def _loaded(name: str):
    """Modul tylko gdy juz zaladowany (stop() nie importuje niczego nowego przy zamykaniu Enigmy)."""
    return sys.modules.get("%s.%s" % (__package__, name))


def _options(options=None):
    if options is not None:
        return options
    from . import settings
    return settings.get_options()


def _extras(extras=None) -> dict:
    if extras is not None:
        return extras
    from . import notify_ext
    return notify_ext.load_extras()


def _o(options, key, default=None):
    try:
        v = getattr(options, key, default)
    except Exception:  # noqa: BLE001
        v = default
    return default if v is None else v


def flags(options=None, extras=None) -> Dict[str, bool]:
    """{funkcja: wlaczona?} - z Options i extras.json."""
    options = _options(options)
    extras = _extras(extras)
    out = {}
    for name, src, key in FEATURES:
        out[name] = bool(_o(options, key, False)) if src == "opt" else bool(extras.get(key, False))
    return out


def enabled(name: str, options=None, extras=None) -> bool:
    for fname, src, key in FEATURES:
        if fname == name:
            if src == "opt":
                return bool(_o(_options(options), key, False))
            return bool(_extras(extras).get(key, False))
    return False


def snapshot(options=None, extras=None) -> dict:
    """Wszystko, co decyduje o dzialaniu funkcji (porownanie przed/po zapisie strony SX)."""
    options = _options(options)
    extras = _extras(extras)
    snap = {"flags": flags(options, extras)}
    for key in RELAY_KEYS + RECORDER_KEYS + PARENTAL_KEYS:
        snap[key] = _o(options, key)
    for key in WEBUI_KEYS:
        snap[key] = extras.get(key)
    return snap


def summary(options=None, extras=None) -> str:
    """Wiersz "Funkcje eksperymentalne ›" w Zaawansowanych."""
    try:
        n = sum(1 for v in flags(options, extras).values() if v)
    except Exception:  # noqa: BLE001
        return ""
    return "wszystkie wyłączone" if n == 0 else "włączone: %d z %d" % (n, len(FEATURES))


# ---------------------------------------------------------------------------
# start / stop
# ---------------------------------------------------------------------------

def relay_kwargs(options) -> dict:
    try:
        port = int(_o(options, "relay_port", 8765))
    except (TypeError, ValueError):
        port = 8765
    if not 1024 <= port <= 65535:   # pole portu to ConfigNumber (bez zer na poczatku), wiec bez limitow
        port = 8765
    return {"port": port,
            "buffer_mb": int(_o(options, "relay_buffer_mb", 24)),
            "prefill_s": float(_o(options, "relay_prefill_s", 4)),
            "give_up_s": float(_o(options, "relay_give_up_s", 90)),
            "user_agent": _o(options, "user_agent", "") or None,
            "verify_ssl": bool(_o(options, "verify_ssl", True))}


def _start_relay(options, session) -> bool:
    kw = relay_kwargs(options)
    port = kw.pop("port")
    if kw.get("user_agent") is None:
        kw.pop("user_agent")
    r = _mod("relay").start(port=port, session=session, **kw)
    if r is None:
        _log.warning("Przekaznik strumienia nie wystartowal (port %d zajety?)", port)
    return r is not None


def _start_one(name: str, options, session) -> bool:
    if name == "relay":
        return _start_relay(options, session)
    if name == "webui":
        wu = _mod("webui")
        if not _extras().get("webui_port_enabled", True):   # tylko OpenWebif (/plmaker) - bez wlasnego portu
            wu.stop()
            wu.sync_pin()                                   # /plmaker z PIN-em z extras.json
            return True
        return bool(wu.start())
    if name == "notify":
        _mod("notify_ext").start()
        return True
    if name == "parental":
        par = _mod("parental")
        par.install_standby_hook()
        sync_parental(options)
        return True
    if name == "recorder":
        rec = _mod("recorder")
        rec.reset_recorder()
        return rec.start(session) is not None
    return False


def _stop_one(name: str) -> None:
    if name == "relay":
        m = _loaded("relay")
        if m is not None:
            m.stop()
    elif name == "webui":
        m = _loaded("webui")
        if m is not None:
            m.stop()
        n = _loaded("notify_ext")
        if n is not None and not _notify_running(n):
            n.remove_watchdog_hook()             # licznik wznowien byl tylko dla statusu panelu
    elif name == "notify":
        m = _loaded("notify_ext")
        if m is not None:
            m.stop()
            if not (_loaded("webui") is not None and _loaded("webui").is_running()):
                m.remove_watchdog_hook()
    elif name == "recorder":
        m = _loaded("recorder")
        if m is not None:
            m.stop()
            m.reset_recorder()


def _notify_running(m) -> bool:
    try:
        return bool(m.is_running())
    except Exception:  # noqa: BLE001
        return False


_RUNTIME = ("relay", "webui", "notify", "parental", "recorder")


def start(session=None, options=None, extras=None) -> List[str]:
    """plugin.sessionstart: uruchamia tylko wlaczone funkcje. Zwraca liste uruchomionych (testy/log)."""
    try:   # plik feedu z 2.1.4-2.1.6 (feed nie istnieje - blad opkg update); modul feed tylko, gdy plik jest
        if os.path.exists(compat.path("/etc/opkg/plmaker-feed.conf")):
            _mod("feed").cleanup_unpublished()
    except Exception as exc:  # noqa: BLE001
        _log.warning("Feed opkg: %s", log.mask(str(exc)))
    try:
        options = _options(options)
        f = flags(options, extras)
    except Exception as exc:  # noqa: BLE001
        _log.warning("Funkcje eksperymentalne: odczyt ustawien: %s", log.mask(str(exc)))
        return []
    started = []
    for name in _RUNTIME:
        if not f.get(name):
            continue
        try:
            if _start_one(name, options, session):
                started.append(name)
        except Exception as exc:  # noqa: BLE001 - funkcja eksperymentalna nie moze zablokowac startu
            _log.error("Funkcja eksperymentalna %s nie wystartowala: %s", name, log.mask(str(exc)))
    if started:
        _log.info("Funkcje eksperymentalne uruchomione: %s", ", ".join(started))
    return started


def stop() -> None:
    """Zamykanie Enigmy: zatrzymuje to, co dziala (bez importu nowych modulow)."""
    for name in ("relay", "webui", "notify", "recorder"):
        try:
            _stop_one(name)
        except Exception as exc:  # noqa: BLE001
            _log.debug("Zatrzymanie %s: %s", name, log.mask(str(exc)))


def apply_changes(before: dict, after: dict, session=None, options=None) -> List[str]:
    """Po zapisie strony SX: start/stop funkcji bez restartu. Zwraca komunikaty dla uzytkownika
    (np. "Archiwum z programu TV: Zadziała po restarcie dekodera")."""
    options = _options(options)
    session = session if session is not None else compat.get_session()
    fb, fa = before.get("flags", {}), after.get("flags", {})
    notices = []

    def changed(keys):
        return any(before.get(k) != after.get(k) for k in keys)

    def run(fn, *a):
        try:
            return fn(*a)
        except Exception as exc:  # noqa: BLE001
            _log.error("Funkcje eksperymentalne: %s", log.mask(str(exc)))
            notices.append("Nie udało się przełączyć funkcji: %s" % log.mask(str(exc)))
            return None

    params = {"relay": RELAY_KEYS, "webui": WEBUI_KEYS, "recorder": RECORDER_KEYS, "notify": (),
              "parental": PARENTAL_KEYS}
    for name in _RUNTIME:
        was, now = bool(fb.get(name)), bool(fa.get(name))
        if was and not now:
            if name == "parental":
                run(sync_parental, options)
            else:
                run(_stop_one, name)
        elif now and was and name == "webui" and changed(params[name]) and not _webui_restart(before, after, run):
            # bez stop+start na tym samym porcie: Twisted zwalnia go dopiero w nastepnym obiegu reaktora,
            # wiec nowy listenTCP konczyl sie "port zajety" (PIN, Pokaz w menu OpenWebif)
            if after.get("webui_port_enabled", True) is False:
                run(_start_one, name, options, session)    # tylko /plmaker: stop portu + PIN z extras.json
            elif changed(("webui_pin",)):
                run(lambda: _mod("webui").set_pin(after.get("webui_pin") or ""))
            else:
                run(lambda: _mod("webui").sync_pin())
        elif now and (not was or changed(params[name])):
            if was and name != "parental":
                run(_stop_one, name)
            ok = run(_start_one, name, options, session)
            if ok is False and name in ("relay", "webui"):
                notices.append("%s nie wystartował – port może być zajęty." % (
                    "Przekaźnik strumienia" if name == "relay" else "Panel WWW"))
    if bool(fb.get("feed")) != bool(fa.get("feed")):
        run(lambda: _mod("feed").apply_setting(bool(fa.get("feed"))))
    if bool(fa.get("failover")) and not bool(fb.get("failover")):
        refresh_failover_async(options)
    for name in RESTART_FEATURES:
        if bool(fb.get(name)) != bool(fa.get(name)):
            notices.append("%s: %s" % (_NAMES[name], RESTART_TEXT))
    if owif_wanted(after) and not owif_wanted(before) and not _owif_registered() and openwebif_installed():
        notices.append("PLMaker w menu OpenWebif: %s" % RESTART_TEXT)
    return notices


# ---------------------------------------------------------------------------
# panel WWW w menu OpenWebif (Dodatki)
# ---------------------------------------------------------------------------

def _webui_restart(before: dict, after: dict, run) -> bool:
    """Wlaczony panel po zmianie ustawien: restart serwera tylko przy innym porcie albo gdy osobny port nie dziala
    (wlaczenie "Osobny port panelu"). Inaczej PIN / OpenWebif / wylaczenie portu bez nowego listenTCP."""
    if after.get("webui_port_enabled", True) is False:
        return False
    if before.get("webui_port") != after.get("webui_port"):
        return True
    return not run(lambda: _mod("webui").is_running())


def owif_wanted(snap: dict) -> bool:
    """Ze snapshot(): panel WWW wlaczony i opcja "Pokaż w menu OpenWebif" (domyslnie tak)."""
    return bool((snap.get("flags") or {}).get("webui")) and snap.get("webui_openwebif") is not False


OPENWEBIF_DIR = "/usr/lib/enigma2/python/Plugins/Extensions/OpenWebif"


def openwebif_installed() -> bool:
    return os.path.isdir(compat.path(OPENWEBIF_DIR))


def _owif_registered() -> bool:
    m = _loaded("owif")
    return bool(m is not None and m.is_registered())


def register_openwebif(extras=None) -> bool:
    """Plugins(): rejestracja /plmaker w OpenWebif (przed startem jego serwera). Wylaczone = bez importu."""
    extras = _extras(extras)
    if not (extras.get("webui_enabled") and extras.get("webui_openwebif", True)):
        return False
    return bool(_mod("owif").register(extras))


# ---------------------------------------------------------------------------
# haki dla istniejacego kodu (kazdy sprawdza przelacznik i bez niego nic nie robi)
# ---------------------------------------------------------------------------

def plugin_descriptors(PD, options=None) -> list:
    """Plugins(): wpisy w menu audycji tylko dla wlaczonych funkcji (bez importu, gdy wylaczone)."""
    options = _options(options)
    out = []
    for name, mod in (("epg_catchup_enabled", "epg_catchup"), ("recorder_enabled", "recorder")):
        if bool(_o(options, name, False)):
            try:
                out += _mod(mod).plugin_descriptors(PD, options)
            except Exception as exc:  # noqa: BLE001
                _log.error("Wpis menu %s: %s", mod, log.mask(str(exc)))
    return out


def our_bouquet_files() -> List[str]:
    d = compat.path(compat.ETC_E2)
    try:
        names = os.listdir(d)
    except OSError:
        return []
    return sorted(n for n in names if n.startswith("userbouquet.plmaker_") and n.endswith((".tv", ".radio")))


def bouquet_title(fname: str) -> str:
    """'#NAME ...' z pliku bukietu (albo nazwa pliku)."""
    try:
        with open(os.path.join(compat.path(compat.ETC_E2), fname), encoding="utf-8", errors="replace") as f:
            first = f.readline().strip()
        if first.startswith("#NAME "):
            return first[6:].strip() or fname
    except OSError:
        pass
    return fname


def sync_parental(options=None, files=None) -> str:
    """Stan blokady w parental (state.json) = ustawienia SX; lista blokad Enigmy (blacklist) uzgodniona.
    Wylaczona funkcja: sprzata tylko nasze dawne wpisy (gdy jakies byly)."""
    options = _options(options)
    par = _mod("parental")
    on = bool(_o(options, "parental_enabled", False))
    par.set_options(enabled=on and par.has_pin(), lock_adult=bool(_o(options, "parental_lock_adult", True)),
                    use_enigma=bool(_o(options, "parental_use_enigma", True)))
    return par.sync_enigma_blacklist(our_bouquet_files() if files is None else files)


def after_bouquets_reloaded(options=None) -> Optional[str]:
    """worker (watek GUI) po zapisie bukietow: nowe pliki bukietow -> lista blokad Enigmy."""
    if not bool(_o(_options(options), "parental_enabled", False)):
        return None
    return sync_parental(options)


def failover_refresh(options=None, cancel=None) -> Optional[int]:
    """worker._finish_v11 (watek tla): mapa kanalow zapasowego dostawcy - tylko gdy funkcja wlaczona."""
    options = _options(options)
    if not bool(_o(options, "failover_enabled", False)):
        return None
    return _mod("failover").refresh_map(options, cancel)


def refresh_failover_async(options=None) -> None:
    fo = _mod("failover")
    if not fo.has_backup():
        return
    compat.run_in_thread(fo.refresh_map, _options(options),
                         on_error=lambda exc: _log.info("Zrodlo zapasowe: %s", log.mask(str(exc))))


def after_media_update(result=None, options=None) -> bool:
    """plugin._Background._media_done (watek GUI): nowe odcinki ulubionych sprawdzane w watku roboczym."""
    if result is not None and not getattr(result, "ok", True):
        return False
    if not bool(_o(_options(options), "episodes_notify", False)):
        return False
    ew = _mod("episodes_watch")
    compat.run_in_thread(ew.after_media_update,
                         on_error=lambda exc: _log.info("Nowe odcinki: %s", log.mask(str(exc))))
    return True


def episodes_start_row(store=None, options=None) -> Optional[dict]:
    """Wiersz „Nowe odcinki ›” na ekranie startowym Playera (None: wylaczone albo pusto)."""
    if not bool(_o(_options(options), "episodes_notify", False)):
        return None
    try:
        ew = _mod("episodes_watch")
        return ew.start_row(ew.get_watch(), store)
    except Exception as exc:  # noqa: BLE001
        _log.debug("Nowe odcinki: %s", log.mask(str(exc)))
        return None


def parental_gate(session, category: str, go: Callable[[], None], options=None) -> bool:
    """Player: kategoria zablokowana -> PIN, potem go(). Funkcja wylaczona -> go() od razu. True = od razu."""
    if not bool(_o(_options(options), "parental_enabled", False)):
        go()
        return True
    par = _mod("parental")
    if not par.is_locked(category or ""):
        go()
        return True
    return par.require_pin(session, go)


def parental_hidden(options=None) -> Optional[Callable[[str], bool]]:
    """Player (Szukaj): predykat "kategoria zablokowana teraz" albo None (funkcja wylaczona - bez importu).
    Wyniki z zablokowanych kategorii sa ukryte; do kategorii wchodzi sie przez liste z PIN-em."""
    if not bool(_o(_options(options), "parental_enabled", False)):
        return None
    par = _mod("parental")
    cfg = par.config()
    if not cfg.get("enabled"):
        return None
    return lambda name: bool(name) and par.is_locked(name)


def subs_enabled(options=None) -> bool:
    return bool(_o(_options(options), "subs_enabled", False))


def relay_ref(info) -> bool:
    """Watchdog: czy grana usluga idzie przez lokalny przekaznik (127.0.0.1:<port>/s/<token>)."""
    url = (info or {}).get("url") or ""
    if "127.0.0.1" not in url:
        return False
    m = _loaded("relay")
    if m is None:
        return False
    try:
        return bool(m.is_relay_url(url))
    except Exception:  # noqa: BLE001
        return False


def failover_backup_ref(refstr: str, attempt: int, options=None) -> Optional[str]:
    """Watchdog: po `failover_retries` nieudanych probach kanalu na zywo - ref zapasowy albo None."""
    options = _options(options)
    if not bool(_o(options, "failover_enabled", False)):
        return None
    try:
        retries = max(1, int(_o(options, "failover_retries", 2)))
    except (TypeError, ValueError):
        retries = 2
    if int(attempt or 0) < retries:
        return None
    return _mod("failover").on_primary_failed(refstr, None)


def failover_switch_back(refstr: str, options=None) -> Optional[str]:
    if not bool(_o(_options(options), "failover_enabled", False)):
        return None
    return _mod("failover").switch_back_check(refstr)
