# -*- coding: utf-8 -*-
# PLMaker - jedyne miejsce importow enigma2/twisted, sciezki, zapis atomowy, watki (GPL-2.0-or-later)
# Copyright (C) 2026 Grabowski98
from __future__ import annotations

import os
import sys
import threading

try:  # pragma: no cover - zalezy od srodowiska
    import enigma as _enigma_probe  # noqa: F401
    IS_ENIGMA = True
except Exception:
    IS_ENIGMA = False

# ---------------------------------------------------------------- sciezki

ETC_E2 = "/etc/enigma2"
DATA_DIR = "/etc/enigma2/plmaker"
EPGIMPORT_DIR = "/etc/epgimport"
PLUGIN_DIR = "/usr/lib/enigma2/python/Plugins/Extensions/PLMaker"
LOG_FILE = "/tmp/plmaker.log"
ERROR_LOG_FILE = DATA_DIR + "/errors.log"     # tylko ostrzezenia i bledy; przezywa restart dekodera
HDD_DIR = "/media/hdd"

SYNC_THREADS = False                   # testy ustawiaja True

_root = ""
_session = None


def set_root(path: str) -> None:
    """Testy: wszystkie sciezki z path() dostaja prefiks `path`. "" = katalog glowny systemu."""
    global _root
    path = str(path or "")
    _root = path.rstrip("/\\") if path not in ("/", "\\") else ""


def get_root() -> str:
    return _root


def path(p: str) -> str:
    """path("/etc/enigma2/x") -> E2ROOT + "/etc/enigma2/x"."""
    p = str(p)
    if not _root:
        return p
    if p.startswith(_root):
        return p
    rel = p.lstrip("/\\")
    return os.path.join(_root, *rel.replace("\\", "/").split("/"))


def _log():
    from . import log
    return log.get_logger(__name__)


def ensure_dir(p: str, mode: int = 0o755) -> str:
    """Tworzy katalog (z rodzicami). Prawa ustawia tylko na swiezo utworzonym katalogu."""
    if not os.path.isdir(p):
        os.makedirs(p, exist_ok=True)
        try:
            os.chmod(p, mode)
        except OSError:
            pass
    return p


def _hdd_usable() -> bool:
    hdd = path(HDD_DIR)
    real = os.path.realpath(hdd)
    if not os.path.isdir(real):
        return False
    mounted = os.path.ismount(real)
    if not mounted and _root:
        mounted = True   # w testach katalog pod rootem traktujemy jak zamontowany
    return mounted and os.access(real, os.W_OK)


def media_mounted(p: str) -> bool:
    """False gdy sciezka lezy pod /media/<x>, a zaden katalog /media/<x>... na drodze do niej nie jest
    punktem montowania (dysk/pendrive odlaczony albo jeszcze niezamontowany) - zapis trafilby wtedy
    na flash (rootfs). Sciezki spoza /media zawsze True. W testach (set_root) zawsze True."""
    if _root or os.name != "posix":
        return True
    cur = os.path.normpath(os.path.realpath(str(p)))
    if not cur.startswith("/media/"):
        return True
    while cur.startswith("/media/"):
        try:
            if os.path.ismount(cur):
                return True
        except OSError:
            pass
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return False


def cache_dir(preferred: str = "auto") -> str:
    """Katalog cache (0700). "auto": /media/hdd/plmaker_cache gdy HDD zamontowany i zapisywalny,
    inaczej DATA_DIR/cache. Inna wartosc = jawna sciezka (z fallbackiem na "auto"); jawna sciezka
    pod /media bez zamontowanego dysku jest pomijana (nie zapisujemy na flash)."""
    candidates = []
    pref = (preferred or "auto").strip()
    if pref and pref != "auto":
        if media_mounted(path(pref)):
            candidates.append(path(pref))
        else:
            _log().warning("Katalog cache %s nie jest na zamontowanym dysku - uzywam domyslnego", pref)
    if _hdd_usable():
        candidates.append(path(HDD_DIR + "/plmaker_cache"))
    candidates.append(path(DATA_DIR + "/cache"))
    last_err = None
    for cand in candidates:
        try:
            ensure_dir(cand, 0o700)
            if os.access(cand, os.W_OK):
                return cand
        except OSError as e:
            last_err = e
    if last_err is not None:
        _log().warning("Nie mozna utworzyc katalogu cache: %s", last_err)
    return candidates[-1]


# ---------------------------------------------------------------- pliki

def _fsync_dir(d: str) -> None:
    if os.name != "posix":
        return
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write_bytes(p: str, data: bytes, mode: int = 0o644) -> bool:
    """Zapis przez p.tmp.<pid>, fsync, chmod, os.replace. False = tresc identyczna (nic nie zapisano)."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    try:
        with open(p, "rb") as f:
            current = f.read()
        if current == data:
            try:
                if (os.stat(p).st_mode & 0o777) != mode and os.name == "posix":
                    os.chmod(p, mode)
            except OSError:
                pass
            return False
    except OSError:
        pass
    d = os.path.dirname(p)
    if d:
        ensure_dir(d)
    tmp = "%s.tmp.%d.%d" % (p, os.getpid(), threading.get_ident() & 0xFFFFFF)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.chmod(tmp, mode)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(d or ".")
    return True


def atomic_write_text(p: str, text: str, mode: int = 0o644) -> bool:
    return atomic_write_bytes(p, text.encode("utf-8"), mode)


def read_text(p: str, default: str = "") -> str:
    try:
        with open(p, "rb") as f:
            data = f.read()
    except OSError:
        return default
    return data.decode("utf-8-sig", errors="replace")


def remove_file(p: str) -> bool:
    """Usuwa plik; True gdy usuniety, False gdy go nie bylo."""
    try:
        os.remove(p)
        return True
    except FileNotFoundError:
        return False


# ---------------------------------------------------------------- mozliwosci systemu

def has_pil() -> bool:
    try:
        from PIL import Image  # noqa: F401
        return True
    except Exception:
        return False


def has_requests() -> bool:
    try:
        import requests  # noqa: F401
        return True
    except Exception:
        return False


def has_epgimport() -> bool:
    return os.path.isdir(os.path.normpath(path(PLUGIN_DIR + "/../EPGImport")))


def _serviceapp_present() -> bool:
    base = os.path.normpath(path(PLUGIN_DIR + "/../../SystemPlugins/ServiceApp"))
    if os.path.isdir(base):
        return True
    for lib in ("/usr/lib/enigma2/python/Plugins/SystemPlugins/ServiceApp/serviceapp.so",):
        if os.path.exists(path(lib)):
            return True
    return False


def available_service_types() -> list:
    """[(4097,"4097 (gstreamer)"), (5001,...)?, (5002,...)?] wg zainstalowanych odtwarzaczy."""
    types = [(4097, "4097 (gstreamer)")]
    serviceapp = _serviceapp_present()
    gst = os.path.exists(path("/usr/bin/gstplayer"))
    ext = os.path.exists(path("/usr/bin/exteplayer3"))
    if not IS_ENIGMA and not serviceapp and not gst and not ext:
        # PC/testy: pelna lista, aby wartosc domyslna 5002 byla poprawna
        return [(4097, "4097 (gstreamer)"), (5001, "5001 (gstplayer)"), (5002, "5002 (exteplayer3)")]
    if serviceapp and gst:
        types.append((5001, "5001 (gstplayer)"))
    if serviceapp and ext:
        types.append((5002, "5002 (exteplayer3)"))
    return types


# ---------------------------------------------------------------- timery i watki

class FakeTimer(object):
    """Atrapa eTimer (PC/testy). fire() wywoluje callbacki recznie."""

    def __init__(self, callback=None):
        self.callback = []
        if callback is not None:
            self.callback.append(callback)
        self._active = False
        self.interval = 0
        self.single_shot = False

    def start(self, msec, singleshot=False):
        self._active = True
        self.interval = int(msec)
        self.single_shot = bool(singleshot)

    def startLongTimer(self, seconds):
        self.start(int(seconds) * 1000, True)

    def stop(self):
        self._active = False

    def isActive(self):
        return self._active

    def fire(self):
        if self.single_shot:
            self._active = False
        for cb in list(self.callback):
            cb()


def new_timer(callback) -> object:
    try:
        from enigma import eTimer
    except ImportError:
        return FakeTimer(callback)
    t = eTimer()
    try:
        t.callback.append(callback)
    except AttributeError:  # pragma: no cover - obrazy z timeout.connect
        t.conn = t.timeout.connect(callback)
    return t


def _call_safely(cb, arg, what):
    if cb is None:
        return
    try:
        cb(arg)
    except Exception:
        _log().exception("Blad w %s", what)


def run_in_thread(fn, *args, on_done=None, on_error=None, **kw) -> None:
    """Uruchamia fn w watku. Enigma: deferToThread, callbacki w watku GUI.
    PC/testy: threading.Thread (callbacki w tym watku) albo synchronicznie gdy SYNC_THREADS."""
    def _report_error(exc):
        if on_error is not None:
            _call_safely(on_error, exc, "on_error")
        else:
            _log().error("Blad w watku: %s", exc, exc_info=(type(exc), exc, exc.__traceback__))

    if SYNC_THREADS:
        try:
            result = fn(*args, **kw)
        except Exception as e:
            _report_error(e)
        else:
            _call_safely(on_done, result, "on_done")
        return

    if IS_ENIGMA and _shutting_down:
        _log().info("Zamykanie Enigmy - zadanie w tle pominiete")
        return

    if IS_ENIGMA:
        try:
            from twisted.internet import threads
        except ImportError:  # pragma: no cover
            threads = None
        if threads is not None:
            d = threads.deferToThread(fn, *args, **kw)

            def _ok(result):
                _call_safely(on_done, result, "on_done")

            def _fail(failure):
                _report_error(failure.value)

            d.addCallbacks(_ok, _fail)
            return

    def _runner():
        try:
            result = fn(*args, **kw)
        except Exception as e:
            _report_error(e)
        else:
            _call_safely(on_done, result, "on_done")

    th = threading.Thread(target=_runner, name="PLMaker-worker")
    th.daemon = True
    th.start()


# ---------------------------------------------------------------- Enigma

def reload_bouquets() -> bool:
    """eDVBDB.reloadBouquets() + refreshServiceList(). Tylko watek GUI. PC: no-op True."""
    try:
        from enigma import eDVBDB
    except ImportError:
        return True
    try:
        db = eDVBDB.getInstance()
        db.reloadBouquets()
    except Exception as e:
        _log().error("Przeladowanie bukietow nie powiodlo sie: %s", e)
        return False
    try:
        from Components.ServiceList import refreshServiceList
        refreshServiceList()
    except Exception as e:  # brak w niektorych obrazach - nie krytyczne
        _log().debug("refreshServiceList niedostepne: %s", e)
    return True


def get_session():
    return _session


def in_gui_thread() -> bool:
    """Enigma: True w glownym watku (petla Enigmy / reaktor Twisted). PC/testy: zawsze True."""
    if not IS_ENIGMA:
        return True
    return threading.current_thread() is threading.main_thread()


def call_in_gui(fn) -> bool:
    """Przekazuje fn do watku GUI (reactor.callFromThread). False = brak reaktora."""
    try:
        from twisted.internet import reactor
        reactor.callFromThread(fn)
        return True
    except Exception as e:  # noqa: BLE001
        _log().warning("Nie mozna przekazac zadania do watku GUI: %s", e.__class__.__name__)
        return False


def _ref_has_events(cache, ref: str):
    """True/False: czy cache EPG ma audycje (od teraz) dla refu; None = API nie odpowiada jak oczekiwano."""
    try:   # jak OpenWebif /api/epgservice: ['I', (ref, 0, -1 = od teraz, -1 = bez limitu)]
        rows = cache.lookupEvent(["I", (ref, 0, -1, -1)])
        if isinstance(rows, (list, tuple)):
            return any(isinstance(r, (list, tuple)) and r and isinstance(r[0], int) and r[0] > 0 for r in rows)
    except Exception:  # noqa: BLE001
        pass
    try:   # zapas: biezaca audycja (Components.Sources.EventInfo)
        from enigma import eServiceReference
        return cache.lookupEventTime(eServiceReference(ref), -1) is not None
    except Exception:  # noqa: BLE001
        return None


def epg_cache_has_events(refs):
    """Stan cache EPG Enigmy dla podanych refow: True = ktorys ma audycje, False = zaden,
    None = nie wiadomo (PC/testy, brak eEPGCache, inne API). Tylko watek GUI. Nigdy nie rzuca."""
    try:
        from enigma import eEPGCache
        cache = eEPGCache.getInstance()
    except Exception:  # noqa: BLE001
        return None
    if cache is None:
        return None
    answered = False
    for ref in refs or ():
        ref = str(ref or "").strip()
        if not ref:
            continue
        has = _ref_has_events(cache, ref)
        if has:
            return True
        if has is not None:
            answered = True
    return False if answered else None


# ---------------------------------------------------------------- zamykanie Enigmy
# Assert ebase.cpp "notifiers.find(fd) == notifiers.end()" przy restarcie dekodera: w trakcie zamykania nic
# z PLMaker nie moze rejestrowac nowych deskryptorow w petli Enigmy (eConsoleAppContainer, playService
# uslugi IPTV - serviceapp startuje odtwarzacz z potokami, EPGImport - gniazda Twisted, nowe watki z puli).
_shutting_down = False


def mark_shutting_down(value: bool = True) -> None:
    global _shutting_down
    _shutting_down = bool(value)


def is_shutting_down() -> bool:
    """True od zatrzymania PLMaker przy zamykaniu Enigmy albo gdy trwa TryQuitMainloop (restart/wylaczenie)."""
    if _shutting_down:
        return True
    standby = sys.modules.get("Screens.Standby")
    return bool(getattr(standby, "inTryQuitMainloop", False)) if standby is not None else False


def shutdown_final() -> bool:
    """True tylko przy faktycznym zamykaniu Enigmy (hak reaktora / sessionstart reason=1). Samo pytanie
    TryQuitMainloop ('Nagrywanie w toku - zrestartowac?') moze skonczyc sie na 'Nie': wtedy callbacki eTimerow
    pomijaja prace, ale uzbrajaja timer ponownie, inaczej PLMaker przestalby dzialac az do restartu."""
    return bool(_shutting_down)


def set_session(session) -> None:
    global _session
    _session = session


def desktop_width() -> int:
    try:
        from enigma import getDesktop
        return int(getDesktop(0).size().width())
    except Exception:
        return 1920


def add_popup(text: str, type_: str = "info", timeout: int = 10) -> None:
    """Notifications.AddPopup; tylko watek GUI. Tekst maskowany."""
    from . import log
    text = log.mask(text)
    if type_ in ("error", "warning"):
        _log().warning("Okno na TV: %s", " ".join(text.split()))
    try:
        from Tools import Notifications
        from Screens.MessageBox import MessageBox
    except ImportError:
        _log().info("Popup (%s): %s", type_, text)
        return
    mtype = {
        "info": getattr(MessageBox, "TYPE_INFO", 1),
        "error": getattr(MessageBox, "TYPE_ERROR", 3),
        "warning": getattr(MessageBox, "TYPE_WARNING", 2),
    }.get(type_, getattr(MessageBox, "TYPE_INFO", 1))
    try:
        Notifications.AddPopup(text, mtype, timeout, "PLMakerPopup")
    except Exception as e:
        _log().warning("Nie mozna pokazac komunikatu: %s", e)


def python_version() -> str:
    return "%d.%d.%d" % sys.version_info[:3]
