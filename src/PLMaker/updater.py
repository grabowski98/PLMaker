# -*- coding: utf-8 -*-
# PLMaker - samoaktualizacja wtyczki z GitHub Releases (grabowski98/PLMaker): sprawdzenie wersji (cache 24 h),
# pobranie .ipk (limit 10 MB), weryfikacja SHA-256, kopia /etc/enigma2 + /etc/epgimport, opkg asynchronicznie,
# usuniecie *.pyc/__pycache__, restart CALEGO dekodera (TryQuitMainloop 2). Nigdy restart samego GUI (3).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Modul bez importow enigma2 na poziomie modulu - logika testowalna na PC; GUI w ui_updater.py.
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import shlex
import tarfile
import time
from typing import Callable, Dict, List, Optional, Tuple

from . import __version__, compat, log

_log = log.get_logger(__name__)

REPO = "grabowski98/PLMaker"
API_LATEST = "https://api.github.com/repos/%s/releases/latest" % REPO
API_LIST = "https://api.github.com/repos/%s/releases?per_page=10" % REPO
PACKAGE = "enigma2-plugin-extensions-plmaker"
ASSET_RE = re.compile(r"^enigma2-plugin-extensions-plmaker_([^_/]+)_all\.ipk$")
LOCAL_RE = re.compile(r"plmaker.*\.ipk$", re.I)
SUMS_NAMES = ("SHA256SUMS", "SHA256SUMS.txt", "sha256sums.txt")
USER_AGENT = "PLMaker/%s" % __version__

MAX_IPK_BYTES = 10 * 1024 * 1024
MAX_JSON_BYTES = 1024 * 1024
TIMEOUT_S = 15
CACHE_S = 24 * 3600
STATE_KEY = "updater"

DOWNLOAD_DIR = "/tmp"
BACKUP_DIR_HDD = "/media/hdd/backup"
BACKUP_SOURCES = (compat.ETC_E2, compat.EPGIMPORT_DIR)
BACKUP_SKIP = ("plmaker/cache", "epg.dat", ".tmp.")
LOCAL_DIRS = ("/tmp", "/media/hdd", "/media/usb", "/media/hdd/backup")

AUTO_ENABLED = compat.IS_ENIGMA   # PC/testy: bez automatycznego ruchu sieciowego

REBOOT_MODE = 2           # TryQuitMainloop(session, 2) = pelny restart dekodera
GUI_RESTART_MODE = 3       # NIE UZYWAC: restart samego GUI zawiesza H11.S

NO_INFO = "Brak informacji o nowej wersji"
UP_TO_DATE = "Masz najnowszą wersję PLMaker (%s)."
NETWORK_ERROR = "Nie udało się sprawdzić aktualizacji (brak połączenia z GitHub)."


class UpdateError(Exception):
    """Blad z polskim komunikatem dla uzytkownika."""


class HttpError(UpdateError):
    def __init__(self, code: int, msg: str = ""):
        UpdateError.__init__(self, msg or "HTTP %d" % code)
        self.code = code


# ---------------------------------------------------------------- wersje

# "-" (SemVer) albo "~" (opkg/Debian: 2.1.0~exp1 < 2.1.0) przed oznaczeniem wersji przedpremierowej
_VER_RE = re.compile(r"^\s*[vV]?(\d+(?:\.\d+)*)(?:[-~]([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?\s*$")


def parse_version(text) -> Tuple[Tuple[int, ...], Tuple]:
    """'v2.1.0-beta.2' -> ((2, 1, 0), ('beta', 2)). Niepoprawna -> ((0,), ())."""
    m = _VER_RE.match(str(text or ""))
    if not m:
        return (0,), ()
    nums = tuple(int(x) for x in m.group(1).split("."))
    while len(nums) > 1 and nums[-1] == 0:
        nums = nums[:-1]
    pre = ()
    if m.group(2):
        pre = tuple(int(p) if p.isdigit() else p for p in m.group(2).split("."))
    return nums, pre


def is_prerelease_version(text) -> bool:
    return bool(parse_version(text)[1])


def _pre_key(pre: Tuple):
    # SemVer 11: liczby < teksty; krotszy prefiks < dluzszy
    return tuple((0, p, "") if isinstance(p, int) else (1, 0, p) for p in pre)


def compare_versions(a, b) -> int:
    """-1 gdy a < b, 0 gdy rowne, 1 gdy a > b (SemVer; wersja bez -pre > z -pre)."""
    na, pa = parse_version(a)
    nb, pb = parse_version(b)
    if na != nb:
        return -1 if na < nb else 1
    if pa == pb:
        return 0
    if not pa:
        return 1
    if not pb:
        return -1
    ka, kb = _pre_key(pa), _pre_key(pb)
    return -1 if ka < kb else (1 if ka > kb else 0)


def clean_version(tag) -> str:
    return str(tag or "").strip().lstrip("vV")


# ---------------------------------------------------------------- HTTP (urllib)

def http_get(url: str, max_bytes: int = MAX_JSON_BYTES, timeout: int = TIMEOUT_S, dest: Optional[str] = None,
             accept: str = "application/vnd.github+json"):
    """GET z UA PLMaker/<ver>. dest=None -> bytes; dest=plik -> zapis strumieniowy, zwraca liczbe bajtow.
    Przekroczenie max_bytes -> UpdateError (plik czesciowy usuwany)."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        raise HttpError(int(e.code))
    except Exception as e:  # noqa: BLE001 - DNS, timeout, SSL
        raise UpdateError("Brak połączenia: %s" % e)
    with resp:
        length = resp.headers.get("Content-Length") if getattr(resp, "headers", None) else None
        if length and length.isdigit() and int(length) > max_bytes:
            raise UpdateError("Plik jest za duży (%d MB, limit %d MB)." % (int(length) >> 20, max_bytes >> 20))
        out = open(dest, "wb") if dest else io.BytesIO()
        total = 0
        try:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise UpdateError("Plik jest za duży (limit %d MB)." % (max_bytes >> 20))
                out.write(chunk)
        except BaseException:
            if dest:
                out.close()
                _remove(dest)
            raise
        if dest:
            out.close()
            return total
        return out.getvalue()


def _remove(p: str) -> None:
    try:
        os.remove(p)
    except OSError:
        pass


# ---------------------------------------------------------------- wydania

def pick_asset(release: dict) -> Optional[dict]:
    """Zasob .ipk pasujacy do enigma2-plugin-extensions-plmaker_*_all.ipk: {name, url, size, version}."""
    for a in (release or {}).get("assets") or []:
        name = str(a.get("name") or "")
        m = ASSET_RE.match(name)
        if m and a.get("browser_download_url"):
            return {"name": name, "url": a["browser_download_url"], "size": int(a.get("size") or 0),
                    "version": m.group(1)}
    return None


def _sums_asset(release: dict) -> Optional[str]:
    for a in (release or {}).get("assets") or []:
        if str(a.get("name") or "") in SUMS_NAMES and a.get("browser_download_url"):
            return a["browser_download_url"]
    return None


_HEX64 = re.compile(r"\b([0-9a-fA-F]{64})\b")


def sha_from_text(text: str, asset_name: str) -> str:
    """SHA-256 z SHA256SUMS albo z opisu wydania: linia z nazwa pliku; inaczej jedyny skrot w tekscie."""
    text = str(text or "")
    for line in text.splitlines():
        if asset_name in line:
            m = _HEX64.search(line)
            if m:
                return m.group(1).lower()
    found = set(h.lower() for h in _HEX64.findall(text))
    return found.pop() if len(found) == 1 else ""


def _fetch_release(beta: bool, get: Callable) -> Optional[dict]:
    """Najnowsze wydanie (bez draftow; pre-release tylko gdy beta). None = brak wydan (404)."""
    try:
        if not beta:
            rel = json.loads(get(API_LATEST).decode("utf-8"))
            return rel if isinstance(rel, dict) else None
        rels = json.loads(get(API_LIST).decode("utf-8"))
    except HttpError as e:
        if e.code == 404:
            return None
        raise
    except ValueError:
        raise UpdateError("Niepoprawna odpowiedź GitHub.")
    best = None
    for r in rels if isinstance(rels, list) else []:
        if not isinstance(r, dict) or r.get("draft"):
            continue
        if best is None or compare_versions(clean_version(r.get("tag_name")), clean_version(best.get("tag_name"))) > 0:
            best = r
    return best


def check_now(beta: bool = False, current: str = __version__, get: Optional[Callable] = None) -> dict:
    """Synchroniczne sprawdzenie (wolac w watku). Wynik (dict, do JSON):
    status: update | current | none | error; version, tag, body, asset, sha256, prerelease, message."""
    get = get or http_get
    info = {"status": "none", "current": current, "version": "", "tag": "", "body": "", "asset": None,
            "sha256": "", "prerelease": False, "message": NO_INFO, "checked_at": int(time.time())}
    try:
        rel = _fetch_release(beta, get)
    except UpdateError as e:
        _log.info("Sprawdzanie aktualizacji: %s", log.mask(str(e)))
        info.update(status="error", message=NETWORK_ERROR)
        return info
    if not rel:
        return info
    tag = str(rel.get("tag_name") or "")
    version = clean_version(tag)
    pre = bool(rel.get("prerelease")) or is_prerelease_version(version)
    asset = pick_asset(rel)
    info.update(version=version, tag=tag, body=str(rel.get("body") or ""), prerelease=pre, asset=asset)
    if (pre and not beta) or asset is None:
        return info          # "Brak informacji o nowej wersji"
    if compare_versions(version, current) <= 0:
        info.update(status="current", message=UP_TO_DATE % current)
        return info
    sha = ""
    sums = _sums_asset(rel)
    if sums:
        try:
            sha = sha_from_text(get(sums, max_bytes=64 * 1024, accept="application/octet-stream")
                                .decode("utf-8", "replace"), asset["name"])
        except UpdateError as e:
            _log.warning("Nie pobrano SHA256SUMS: %s", log.mask(str(e)))
    if not sha:
        sha = sha_from_text(info["body"], asset["name"])
    info.update(status="update", sha256=sha, sha_expected=bool(sums) or bool(sha),
                message="Jest nowa wersja PLMaker %s" % version)
    return info


# ---------------------------------------------------------------- cache w state.json

def _opt(name: str, default):
    try:
        from . import settings
        return getattr(settings.get_options(), name, default)
    except Exception:  # noqa: BLE001
        return default


def _load_cache() -> dict:
    try:
        from . import settings
        st = settings.load_state() or {}
        c = st.get(STATE_KEY)
        return c if isinstance(c, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_cache(data: dict) -> None:
    try:
        from . import settings
        st = settings.load_state() or {}
        st[STATE_KEY] = data
        settings.save_state(st)
    except Exception as e:  # noqa: BLE001
        _log.warning("Zapis stanu aktualizatora: %s", log.mask(str(e)))


def check(force: bool = False, beta: Optional[bool] = None, now: Optional[float] = None,
          get: Optional[Callable] = None) -> dict:
    """Sprawdzenie z cache 24 h (bledy sieci nie sa zapamietywane). Synchroniczne - patrz check_async."""
    now = time.time() if now is None else now
    beta = bool(_opt("update_beta", False)) if beta is None else bool(beta)
    cache = _load_cache()
    res = cache.get("result")
    if (not force and isinstance(res, dict) and cache.get("beta") == beta and cache.get("current") == __version__
            and 0 <= now - float(cache.get("checked_at") or 0) < CACHE_S):
        res = dict(res)
        if res.get("status") == "update" and compare_versions(res.get("version"), __version__) <= 0:
            res["status"] = "current"
        return res
    res = check_now(beta=beta, get=get)
    if res.get("status") != "error":
        _save_cache({"checked_at": int(now), "beta": beta, "current": __version__, "result": res,
                     "notified": cache.get("notified", "")})
    return res


def check_async(on_done: Callable[[dict], None], force: bool = False) -> None:
    """Sprawdzenie w watku (urllib z timeoutem), on_done w watku GUI."""
    def failed(exc):
        on_done({"status": "error", "message": NETWORK_ERROR})
    compat.run_in_thread(check, force, on_done=on_done, on_error=failed)


def should_notify(res: dict) -> bool:
    """Automatyczne powiadomienie: raz na wersje (klucz 'notified' w cache)."""
    if not res or res.get("status") != "update":
        return False
    return _load_cache().get("notified") != res.get("version")


def mark_notified(version: str) -> None:
    cache = _load_cache()
    cache["notified"] = version
    _save_cache(cache)


def auto_check(on_update: Callable[[dict], None]) -> bool:
    """Codzienne sprawdzenie (update_check, domyslnie wlaczone). Tani przy czestym wolaniu: dopoki cache
    jest swiezy, nie ma ruchu sieciowego. on_update(res) tylko dla nowej, jeszcze niezgloszonej wersji."""
    if not AUTO_ENABLED or not _opt("update_check", True):
        return False

    def done(res):
        if should_notify(res):
            mark_notified(res.get("version", ""))
            on_update(res)
    check_async(done)
    return True


# ---------------------------------------------------------------- pobieranie i weryfikacja

def sha256_file(p: str) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_sha(p: str, expected: str, required: bool) -> str:
    """Zwraca faktyczny skrot. Odmowa, gdy skrot oczekiwany a brak go, albo gdy sie nie zgadza."""
    actual = sha256_file(p)
    expected = (expected or "").strip().lower()
    if not expected:
        if required:
            raise UpdateError("Brak sumy kontrolnej SHA-256 dla pobranego pliku – instalacja przerwana.")
        return actual
    if actual != expected:
        raise UpdateError("Suma kontrolna SHA-256 się nie zgadza – plik może być uszkodzony. "
                          "Instalacja przerwana.")
    return actual


def download(info: dict, get: Optional[Callable] = None, dest_dir: str = DOWNLOAD_DIR) -> str:
    asset = info.get("asset") or {}
    name = str(asset.get("name") or "")
    if not ASSET_RE.match(name):
        raise UpdateError("Wydanie nie zawiera pakietu PLMaker (.ipk).")
    if int(asset.get("size") or 0) > MAX_IPK_BYTES:
        raise UpdateError("Pakiet jest za duży (limit %d MB)." % (MAX_IPK_BYTES >> 20))
    d = compat.path(dest_dir)
    compat.ensure_dir(d)
    dest = os.path.join(d, name)
    part = dest + ".part"
    (get or http_get)(asset["url"], max_bytes=MAX_IPK_BYTES, dest=part, timeout=60,
                      accept="application/octet-stream")
    os.replace(part, dest)
    return dest


# ---------------------------------------------------------------- plik .ipk (ar + control.tar.gz)

def read_ipk_control(p: str) -> Dict[str, str]:
    """Pola pliku control z .ipk (ar albo tar.gz). Bledny plik -> UpdateError."""
    try:
        with open(p, "rb") as f:
            blob = f.read(MAX_IPK_BYTES + 1)
    except OSError as e:
        raise UpdateError("Nie można odczytać pliku: %s" % e)
    control_tar = None
    if blob[:8] == b"!<arch>\n":
        pos = 8
        while pos + 60 <= len(blob):
            hdr = blob[pos:pos + 60]
            name = hdr[:16].decode("ascii", "replace").strip().rstrip("/")
            try:
                size = int(hdr[48:58].decode("ascii").strip())
            except ValueError:
                break
            data = blob[pos + 60:pos + 60 + size]
            if name.startswith("control.tar"):
                control_tar = data
                break
            pos += 60 + size + (size % 2)
    elif blob[:2] == b"\x1f\x8b":      # starsze ipk: zewnetrzny tar.gz
        try:
            with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as outer:
                for m in outer.getmembers():
                    if m.name.lstrip("./").startswith("control.tar"):
                        control_tar = outer.extractfile(m).read()
                        break
        except (tarfile.TarError, OSError):
            control_tar = None
    if control_tar is None:
        raise UpdateError("To nie jest poprawny pakiet .ipk.")
    try:
        with tarfile.open(fileobj=io.BytesIO(control_tar), mode="r:*") as t:
            for m in t.getmembers():
                if m.name.lstrip("./") == "control":
                    text = t.extractfile(m).read().decode("utf-8", "replace")
                    break
            else:
                raise UpdateError("Pakiet .ipk nie ma pliku control.")
    except (tarfile.TarError, OSError, EOFError, gzip.BadGzipFile):
        raise UpdateError("Uszkodzony pakiet .ipk.")
    fields = {}
    for line in text.splitlines():
        if ":" in line and not line.startswith((" ", "\t")):
            k, _s, v = line.partition(":")
            fields[k.strip()] = v.strip()
    return fields


def check_package(p: str) -> str:
    """Wersja z pliku control; odmowa, gdy to nie pakiet PLMaker."""
    fields = read_ipk_control(p)
    if fields.get("Package") != PACKAGE:
        raise UpdateError("To nie jest pakiet PLMaker (%s)." % (fields.get("Package") or "?"))
    return fields.get("Version", "")


def find_local_ipks(dirs=LOCAL_DIRS) -> List[Tuple[str, str]]:
    """[(sciezka, wersja)] plikow *plmaker*.ipk (bez podkatalogow), najnowsze najpierw."""
    out, seen = [], set()
    for d in dirs:
        real = compat.path(d)
        try:
            names = os.listdir(real)
        except OSError:
            continue
        for n in names:
            p = os.path.join(real, n)
            if not LOCAL_RE.search(n) or not os.path.isfile(p) or os.path.realpath(p) in seen:
                continue
            seen.add(os.path.realpath(p))
            try:
                ver = check_package(p)
            except UpdateError:
                continue
            out.append((p, ver))
    out.sort(key=lambda x: parse_version(x[1]), reverse=True)
    return out


# ---------------------------------------------------------------- kopia zapasowa

def backup_dir() -> str:
    hdd = compat.path(compat.HDD_DIR)
    try:
        if compat._hdd_usable() and compat.media_mounted(hdd):
            return compat.ensure_dir(compat.path(BACKUP_DIR_HDD))
    except OSError:
        pass
    return compat.ensure_dir(compat.path("/tmp"))


def _skip(arcname: str) -> bool:
    return any(s in arcname for s in BACKUP_SKIP)


def make_backup(version: str, now: Optional[float] = None) -> str:
    """/etc/enigma2 + /etc/epgimport -> <hdd>/backup/przed-plmaker-<ver>-<czas>.tar.gz (bez cache i epg.dat)."""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() if now is None else now))
    safe_ver = re.sub(r"[^0-9A-Za-z.+-]", "_", version or "x")
    dest = os.path.join(backup_dir(), "przed-plmaker-%s-%s.tar.gz" % (safe_ver, stamp))

    def flt(ti):
        return None if _skip(ti.name) else ti

    try:
        # w kopii jest sources.json (login i haslo) i bukiety z adresami - plik tylko dla roota (0600)
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as raw:
            os.chmod(dest, 0o600)
            with tarfile.open(fileobj=raw, mode="w:gz") as tar:
                for src in BACKUP_SOURCES:
                    real = compat.path(src)
                    if os.path.isdir(real):
                        tar.add(real, arcname=src.lstrip("/"), filter=flt)
    except (OSError, tarfile.TarError) as e:
        _remove(dest)
        raise UpdateError("Nie udało się zrobić kopii ustawień: %s" % e)
    return dest


# ---------------------------------------------------------------- instalacja

def plugin_dir() -> str:
    return compat.path(compat.PLUGIN_DIR)


def cleanup_command(pdir: Optional[str] = None) -> str:
    """Usuwa WSZYSTKIE *.pyc/*.pyo i __pycache__ (OpenATV trzyma stare .pyc obok .py i woli je od zrodel)."""
    q = shlex.quote(pdir or compat.PLUGIN_DIR)
    return ("find %s \\( -name '*.pyc' -o -name '*.pyo' \\) -type f -delete; "
            "find %s -depth -type d -name __pycache__ -exec rm -rf {} \\;" % (q, q))


def install_command(ipk: str, pdir: Optional[str] = None) -> str:
    # --no-install-recommends: aktualizacja wtyczki nie dociaga przy okazji cudzych pakietow (np. epgimport-rytec
    # ze starego feedu obrazu - blad pobrania dawal kod 255, chociaz PLMaker sie zainstalowal)
    return ("opkg install --force-reinstall --force-downgrade --no-install-recommends %s; rc=$?; %s; exit $rc"
            % (shlex.quote(ipk), cleanup_command(pdir)))


OPKG_INFO_DIRS = ("/var/lib/opkg/info", "/usr/lib/opkg/info")


def installed_version(pkg: str = PACKAGE) -> str:
    """Wersja zainstalowanego pakietu z bazy opkg ('' gdy brak)."""
    for d in OPKG_INFO_DIRS:
        p = os.path.join(compat.path(d), pkg + ".control")
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("Version:"):
                        return line.split(":", 1)[1].strip()
        except OSError:
            continue
    return ""


def files_version(pdir: Optional[str] = None) -> str:
    """__version__ z plikow wtyczki (jak version_of w install.sh), '' gdy brak."""
    try:
        with open(os.path.join(pdir or plugin_dir(), "__init__.py"), encoding="utf-8", errors="replace") as f:
            m = re.search(r"""^__version__\s*=\s*["']([^"']*)["']""", f.read(), re.M)
    except OSError:
        return ""
    return m.group(1) if m else ""


# Slady nieudanej instalacji samego PLMakera w wyjsciu opkg (male litery)
OPKG_FAIL_MARKERS = ("failed to extract", "package debris", "half-installed", "reinstreq", "could not lock")


def clean_pyc(pdir: Optional[str] = None) -> int:
    """To samo co cleanup_command, w Pythonie (zabezpieczenie po opkg). Zwraca liczbe usunietych pozycji."""
    import shutil
    pdir = pdir or plugin_dir()
    n = 0
    for root, dirs, files in os.walk(pdir, topdown=False):
        for f in files:
            if f.endswith((".pyc", ".pyo")):
                try:
                    os.remove(os.path.join(root, f))
                    n += 1
                except OSError:
                    pass
        for d in dirs:
            if d == "__pycache__":
                shutil.rmtree(os.path.join(root, d), ignore_errors=True)
                n += 1
    return n


_consoles = []                         # aktywne Console/eConsoleAppContainer (bez referencji GC je zbierze)
_watchdogs = []                        # timery zabezpieczajace install_ipk
INSTALL_CHECK_S = 180                  # po tylu sekundach bez wyniku opkg sprawdzamy baze pakietow
INSTALL_CHECK_MAX = 4                  # po tylu sprawdzeniach (12 min) ekran odpuszcza z komunikatem


def run_console(cmd: str, on_done: Callable[[int, str], None]) -> object:
    """Polecenie asynchronicznie (GUI nie stoi): Components.Console -> eConsoleAppContainer -> watek (PC)."""
    if compat.is_shutting_down():          # eConsoleAppContainer rejestruje potoki w petli Enigmy
        on_done(1, "Zamykanie systemu - polecenie pominięte.")
        return None
    try:
        from Components.Console import Console as _Console
        c = _Console()
        if hasattr(c, "ePopen"):
            def cb(result, retval, extra=None):
                if c in _consoles:
                    _consoles.remove(c)
                if isinstance(result, bytes):
                    result = result.decode("utf-8", "replace")
                on_done(int(retval or 0), result or "")
            # openATV: Console <-> eConsoleAppContainer tworza cykl bez zewnetrznej referencji - GC zbieral go
            # przed appClosed, callback nie przychodzil i ekran stal na "Instalowanie pakietu"
            _consoles.append(c)
            c.ePopen(cmd, cb)
            return c
    except ImportError:
        pass
    try:
        from enigma import eConsoleAppContainer
    except ImportError:
        eConsoleAppContainer = None
    if eConsoleAppContainer is not None:
        cont = eConsoleAppContainer()
        buf = []

        def data(d):
            buf.append(d.decode("utf-8", "replace") if isinstance(d, bytes) else str(d))

        def closed(rc):
            if cont in _consoles:
                _consoles.remove(cont)
            on_done(int(rc or 0), "".join(buf))
        _consoles.append(cont)             # ~eConsoleAppContainer zabija proces (SIGKILL) - trzymamy do konca
        cont.dataAvail.append(data)
        cont.appClosed.append(closed)
        if cont.execute(cmd):              # nie wystartowalo - appClosed nie przyjdzie (jak Components.Console)
            closed(1)
        return cont

    import subprocess

    def work():
        p = subprocess.run(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return p.returncode, p.stdout.decode("utf-8", "replace")
    compat.run_in_thread(work, on_done=lambda r: on_done(r[0], r[1]), on_error=lambda e: on_done(1, str(e)))
    return None


def prepare_release(info: dict, get: Optional[Callable] = None) -> Tuple[str, str]:
    """Kroki 1-3 (w watku): pobranie, SHA-256 (wymagany, gdy wydanie go deklaruje), kopia. -> (ipk, kopia)."""
    ipk = download(info, get=get)
    try:
        # release.yml zawsze publikuje SHA256SUMS - pakiet z GitHub bez sumy kontrolnej nie jest instalowany
        verify_sha(ipk, info.get("sha256", ""), required=True)
        ver = check_package(ipk)
        if info.get("version") and compare_versions(ver, info["version"]) != 0:
            raise UpdateError("Wersja w pakiecie (%s) różni się od wydania (%s)." % (ver, info["version"]))
    except UpdateError:
        _remove(ipk)
        raise
    return ipk, make_backup(info.get("version") or ver)


def prepare_file(p: str, expected_sha: str = "") -> Tuple[str, str]:
    """Kroki 2-3 dla pliku lokalnego: pakiet PLMaker, SHA opcjonalny, kopia. -> (wersja, kopia)."""
    ver = check_package(p)
    if os.path.getsize(p) > MAX_IPK_BYTES:
        raise UpdateError("Pakiet jest za duży (limit %d MB)." % (MAX_IPK_BYTES >> 20))
    verify_sha(p, expected_sha, required=False)
    return ver, make_backup(ver)


def install_ipk(ipk: str, on_done: Callable[[bool, str], None]) -> None:
    """Kroki 4-5: opkg --force-reinstall + usuniecie .pyc (polecenie i dodatkowo Python)."""
    try:
        target = check_package(ipk)
    except Exception:  # noqa: BLE001
        target = ""
    before = installed_version()
    state = {"done": False, "checks": 0, "timer": None}

    def stop_watchdog():
        timer = state["timer"]
        if timer is not None:
            try:
                timer.stop()
            except Exception:  # noqa: BLE001
                pass
            if timer in _watchdogs:
                _watchdogs.remove(timer)
            state["timer"] = None

    def check():
        """Zabezpieczenie: wynik opkg nie przyszedl - nie zostawiamy ekranu na zawsze."""
        if state["done"]:
            return
        state["checks"] += 1
        if target and installed_version() == target and files_version() == target:
            _log.warning("brak wyniku z opkg - instalacja %s potwierdzona z bazy pakietow", target)
            finished(0, "")
        elif state["checks"] >= INSTALL_CHECK_MAX:
            finished(1, "Brak odpowiedzi z opkg. Uruchom dekoder ponownie i sprawdź wersję wtyczki.")

    def finished(rc, output):
        if state["done"]:
            return
        state["done"] = True
        stop_watchdog()
        removed = clean_pyc()
        tail = "\n".join((output or "").strip().splitlines()[-6:])
        _log.info("opkg zakonczony kodem %s; usunieto pyc/__pycache__: %d", rc, removed)
        low = (output or "").lower()
        if (rc != 0 and target and before != target and installed_version() == target
                and files_version() == target and not any(m in low for m in OPKG_FAIL_MARKERS)):
            # opkg zglosil blad przy cudzym pakiecie (np. zalecany z nieaktualnego feedu obrazu),
            # ale PLMaker jest juz w nowej wersji - to sukces. Samo .control nie wystarcza: opkg zapisuje je
            # przed rozpakowaniem plikow (pelny flash), a reinstalacja tej samej wersji miala je juz wczesniej.
            _log.warning("opkg kod %s, ale PLMaker %s zainstalowany: %s", rc, target, log.mask(tail))
            _save_cache({})
            on_done(True, "Zainstalowano PLMaker %s. Zmiany zadziałają po ponownym uruchomieniu dekodera.\n"
                          "(Menedżer pakietów zgłosił problem z dodatkowym pakietem obrazu – PLMaker go "
                          "nie potrzebuje.)" % target)
            return
        if rc != 0:
            on_done(False, "Instalacja nie powiodła się (opkg, kod %s).\n%s" % (rc, log.mask(tail)))
            return
        _save_cache({})          # po instalacji nowa wersja: wynik sprawdzenia nieaktualny
        on_done(True, "Zainstalowano. Zmiany zadziałają po ponownym uruchomieniu dekodera.")
    _log.info("opkg start: %s", os.path.basename(ipk))
    run_console(install_command(ipk), finished)
    if not state["done"]:
        state["timer"] = compat.new_timer(check)
        _watchdogs.append(state["timer"])
        state["timer"].start(INSTALL_CHECK_S * 1000, False)


def reboot(session) -> None:
    """Pelny restart dekodera. NIGDY TryQuitMainloop(..., 3) - restart samego GUI zawiesza H11.S."""
    from Screens.Standby import TryQuitMainloop
    session.open(TryQuitMainloop, REBOOT_MODE)
