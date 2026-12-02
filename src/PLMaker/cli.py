# -*- coding: utf-8 -*-
# PLMaker - polecenie konsoli /usr/bin/plmaker (dekoder, poza Enigma).
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
#   plmaker link            link od dostawcy (wpisywanie ukryte), zapis do sources.json (0600)
#   plmaker update [media]  aktualizacja kanalow (albo filmow i seriali) w dzialajacej Enigmie
#   plmaker epg             import programu TV (EPGImport) w dzialajacej Enigmie
#   plmaker status          wersja, ostatnia aktualizacja, liczba kanalow, waznosc konta (bez sieci i sekretow)
#   plmaker startup [clear] kanal startowy Enigmy: stan / wyczyszczenie (zlecenie dla dzialajacej Enigmy)
#   plmaker help
#
# Import-safe poza Enigma: tylko modul settings (bez Components/enigma). Gdyby jego import sie nie udal,
# sources.json zapisujemy bezposrednio w tym samym formacie co settings.save_source. Link nigdy nie trafia
# na ekran, do logu ani do argumentow procesu (install.sh podaje go na stdin: --stdin).
from __future__ import annotations

import json
import os
import sys
import time
from typing import Callable, List, Optional, Tuple

from . import __version__, compat

SOURCES_PATH = "/etc/enigma2/plmaker/sources.json"
STATE_PATH = "/etc/enigma2/plmaker/state.json"
MAX_LINK = 2048
WAIT_TRIGGER_S = 12

HELP = """PLMaker %s – polecenie konsoli

Użycie:
  plmaker link            wklej link od dostawcy (M3U, get.php albo http://host:port);
                          wpisywany tekst nie jest widoczny; potem pytanie o aktualizację
  plmaker update          aktualizuj kanały w działającej Enigmie
  plmaker update media    aktualizuj filmy i seriale
  plmaker epg             pobierz teraz program TV (EPG)
  plmaker status          wersja, ostatnia aktualizacja, liczba kanałów, ważność konta
  plmaker startup         kanał startowy Enigmy: czy jest jeszcze na liście kanałów
  plmaker startup clear   wyczyść kanał startowy (Enigma włączy ostatnio oglądany kanał)
  plmaker help            ta pomoc

Postęp aktualizacji widać na telewizorze; wynik pokaże potem „plmaker status”."""


# ---------------------------------------------------------------------------
# link
# ---------------------------------------------------------------------------

def validate_link(link: str) -> Tuple[bool, str]:
    """(poprawny?, komunikat). Komunikat nigdy nie zawiera linku."""
    link = (link or "").strip()
    if not link:
        return False, "Pusty link."
    if len(link) > MAX_LINK:
        return False, "Link jest za długi (najwyżej %d znaków)." % MAX_LINK
    if any(ord(c) < 33 or ord(c) == 127 for c in link):
        return False, "Link nie może zawierać spacji ani znaków sterujących."
    if not link.lower().startswith(("http://", "https://")):
        return False, "Link musi zaczynać się od http:// albo https://."
    try:
        from urllib.parse import urlsplit
        parts = urlsplit(link)
        host = parts.hostname
        parts.port                                     # ValueError dla zlego portu
    except ValueError:
        return False, "To nie wygląda na poprawny adres."
    if not host:
        return False, "W linku brakuje adresu serwera."
    return True, ""


def link_needs_login(link: str) -> bool:
    """Sam adres panelu (http://host:port, /player_api.php, /c, /panel) - wtedy potrzebny login i haslo.
    Ta sama regula co ui.link_needs_login (tu bez importu UI)."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit((link or "").strip())
    except ValueError:
        return False
    if not parts.scheme or not parts.netloc or "@" in parts.netloc or "username=" in (parts.query or "").lower():
        return False
    path = (parts.path or "").strip("/").lower()
    return path in ("", "player_api.php", "c", "panel")


def _host_from_link(link: str) -> str:
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(link)
        host = (parts.hostname or "").lower()
        return ("%s:%d" % (host, parts.port) if parts.port else host) or "IPTV"
    except ValueError:
        return "IPTV"


def _write_json_0600(p: str, payload: dict) -> None:
    d = os.path.dirname(p)
    if not os.path.isdir(d):
        os.makedirs(d, 0o700)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    tmp = "%s.tmp.%d" % (p, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def save_link(link: str, username: str = "", password: str = "") -> str:
    """Zapis zrodla jak settings.save_source (sources.json 0600). Zwraca "settings" albo "direct"."""
    link = (link or "").strip()
    name = _host_from_link(link)
    try:
        from . import settings
        from .model import SourceConfig
    except Exception:  # noqa: BLE001 - awaryjnie bez modulu ustawien
        settings = None
    if settings is not None:
        settings.save_source(SourceConfig(link=link, username=username or "", password=password or "", name=name))
        return "settings"
    payload = {"version": 1, "source": {"link": link, "name": name, "password": password or "",
                                        "username": username or ""}}
    _write_json_0600(compat.path(SOURCES_PATH), payload)
    return "direct"


def _load_state() -> dict:
    p = compat.path(STATE_PATH)
    try:
        with open(p, "rb") as f:
            data = json.loads(f.read().decode("utf-8-sig") or "{}")
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def set_first_run_flag() -> None:
    """state.json: first_run_autoupdate=True (wtyczka po restarcie sama zrobi pierwsza aktualizacje)."""
    try:
        from . import settings
        state = settings.load_state() or {}
        state["first_run_autoupdate"] = True
        settings.save_state(state)
        return
    except Exception:  # noqa: BLE001
        pass
    state = _load_state()
    state["first_run_autoupdate"] = True
    _write_json_0600(compat.path(STATE_PATH), state)


# ---------------------------------------------------------------------------
# wejscie/wyjscie
# ---------------------------------------------------------------------------

class IO(object):
    """Wejscie/wyjscie (testy podmieniaja)."""

    def __init__(self, out=None, err=None, stdin=None):
        self.out = out or sys.stdout
        self.err = err or sys.stderr
        self.stdin = stdin or sys.stdin

    def say(self, text: str = "") -> None:
        self.out.write(text + "\n")
        self.out.flush()

    def warn(self, text: str) -> None:
        self.err.write(text + "\n")
        self.err.flush()

    def secret(self, prompt: str) -> str:
        import getpass
        try:
            return getpass.getpass(prompt)
        except (EOFError, KeyboardInterrupt):
            self.say("")
            return ""

    def ask(self, prompt: str) -> str:
        try:
            self.out.write(prompt)
            self.out.flush()
            line = self.stdin.readline()
        except (EOFError, KeyboardInterrupt):
            return ""
        return (line or "").strip()

    def stdin_lines(self, n: int) -> List[str]:
        out = []
        for _ in range(n):
            line = self.stdin.readline()
            if not line:
                break
            out.append(line.rstrip("\r\n"))
        return out


def _yes(ans: str, default: bool = True) -> bool:
    ans = (ans or "").strip().lower()
    if not ans:
        return default
    return ans[0] in ("t", "y")


# ---------------------------------------------------------------------------
# polecenia
# ---------------------------------------------------------------------------

def cmd_link(io: IO, args: List[str]) -> int:
    from_stdin = "--stdin" in args
    first_run = "--first-run" in args
    no_update = "--no-update" in args or from_stdin
    if from_stdin:                                  # install.sh: link, login, haslo - po jednym w linii
        lines = io.stdin_lines(3) + ["", "", ""]
        link, user, pw = lines[0].strip(), lines[1].strip(), lines[2]
    else:
        link = io.secret("Wklej link od dostawcy (M3U, get.php albo http://host:port) – Enter = anuluj: ").strip()
        if not link:
            io.say("Nic nie zmieniłem.")
            return 1
        user = pw = ""
    ok, msg = validate_link(link)
    if not ok:
        io.warn("Błąd: %s Nic nie zapisałem." % msg)
        return 2
    if link_needs_login(link):
        if not from_stdin:
            user = io.ask("Login od dostawcy: ")
            pw = io.secret("Hasło od dostawcy (niewidoczne): ")
        if not user.strip() or not pw:
            io.warn("Błąd: ten adres wymaga loginu i hasła. Nic nie zapisałem.")
            return 2
    else:
        user, pw = "", ""
    try:
        save_link(link, user.strip(), pw)
        if first_run:
            set_first_run_flag()
    except Exception as exc:  # noqa: BLE001 - bez tresci (moglaby zawierac sciezke z linkiem)
        io.warn("Błąd: nie udało się zapisać linku (%s)." % exc.__class__.__name__)
        return 3
    io.say("Zapisano link od dostawcy (plik %s, prawa 0600)." % SOURCES_PATH)
    if no_update:
        return 0
    if _yes(io.ask("Zaktualizować kanały teraz? [T/n] ")):
        return cmd_update(io, [])
    io.say("Dobrze. Aktualizację uruchomisz poleceniem: plmaker update")
    return 0


def cmd_update(io: IO, args: List[str], wait_s: Optional[float] = None,
               sleep: Callable[[float], None] = time.sleep) -> int:
    what = (args[0].lower() if args else "channels")
    scope = {"media": "media", "filmy": "media", "channels": "channels", "kanaly": "channels",
             "kanały": "channels"}.get(what)
    if scope is None:
        io.warn("Nieznany rodzaj aktualizacji: użyj „plmaker update” albo „plmaker update media”.")
        return 2
    from . import remote
    try:
        p = remote.write_trigger(scope)
    except OSError as exc:
        io.warn("Błąd: nie mogę zapisać zlecenia (%s)." % exc.__class__.__name__)
        return 3
    label = remote.LABELS[scope]
    io.say("Zlecono aktualizację %s." % label)
    if not _wait_taken(io, p, wait_s, sleep):
        return 0
    io.say("PLMaker przyjął zlecenie – postęp i wynik widać na telewizorze, potem: plmaker status")
    return 0


def cmd_epg(io: IO, args: List[str], wait_s: Optional[float] = None,
            sleep: Callable[[float], None] = time.sleep) -> int:
    """plmaker epg - zlecenie importu programu TV (EPGImport) dla dzialajacej Enigmy (watek GUI)."""
    if args:
        io.warn("Nieznana opcja: użyj „plmaker epg”.")
        return 2
    from . import remote
    try:
        p = remote.write_trigger(remote.EPG)
    except OSError as exc:
        io.warn("Błąd: nie mogę zapisać zlecenia (%s)." % exc.__class__.__name__)
        return 3
    io.say("Zlecono pobranie programu TV.")
    if not _wait_taken(io, p, wait_s, sleep):
        return 0
    io.say("PLMaker przyjął zlecenie – wynik pokaże komunikat na telewizorze.")
    return 0


def _wait_taken(io: IO, p: str, wait_s: Optional[float], sleep: Callable[[float], None]) -> bool:
    """Czeka, az wtyczka przejmie plik zlecenia. False = jeszcze lezy (komunikat juz wypisany)."""
    from . import remote
    wait_s = WAIT_TRIGGER_S if wait_s is None else wait_s
    waited = 0.0
    while waited < wait_s and os.path.exists(p):
        sleep(0.5)
        waited += 0.5
    if os.path.exists(p):
        io.say("Enigma jeszcze nie odebrała zlecenia (czy dekoder jest włączony i PLMaker działa?).")
        io.say("Zlecenie poczeka do startu wtyczki. Plik: %s" % remote.TRIGGER_PATH)
        return False
    return True


def cmd_startup(io: IO, args: List[str], wait_s: Optional[float] = None,
                sleep: Callable[[float], None] = time.sleep) -> int:
    """plmaker startup - stan kanalu startowego; plmaker startup clear - zlecenie wyczyszczenia (watek GUI)."""
    from . import startup
    what = (args[0].lower() if args else "")
    if what in ("", "status", "stan"):
        for line in startup.status_lines():
            io.say(line)
        return 0
    if what not in ("clear", "wyczysc", "wyczyść"):
        io.warn("Nieznana opcja: użyj „plmaker startup” albo „plmaker startup clear”.")
        return 2
    from . import remote
    try:
        p = remote.write_trigger(remote.STARTUP_CLEAR)
    except OSError as exc:
        io.warn("Błąd: nie mogę zapisać zlecenia (%s)." % exc.__class__.__name__)
        return 3
    io.say("Zlecono wyczyszczenie kanału startowego Enigmy.")
    if not _wait_taken(io, p, wait_s, sleep):
        return 0
    io.say("PLMaker przyjął zlecenie – kanał startowy wyczyszczony (komunikat na telewizorze).")
    return 0


def _fmt_ts(ts) -> str:
    try:
        ts = int(ts or 0)
    except (TypeError, ValueError):
        return "–"
    if ts <= 0:
        return "–"
    return time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))


def _int(v) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def status_lines(state: Optional[dict] = None, now: Optional[float] = None) -> List[str]:
    """Tylko liczby i daty ze state.json - bez linku, loginu, hasla i hosta (bez sieci)."""
    state = _load_state() if state is None else state
    now = time.time() if now is None else now
    stats = state.get("stats") if isinstance(state.get("stats"), dict) else {}
    acc = state.get("account") if isinstance(state.get("account"), dict) else {}
    media = state.get("media_update") if isinstance(state.get("media_update"), dict) else {}
    last = _int(state.get("last_run")) or 0
    lines = ["PLMaker %s" % __version__]
    if last:
        res = "OK" if state.get("last_ok") else "błąd"
        lines.append("Ostatnia aktualizacja kanałów: %s (%s)" % (_fmt_ts(last), res))
    else:
        lines.append("Ostatnia aktualizacja kanałów: jeszcze nie było")
    ch = _int(stats.get("live_kept"))
    lines.append("Kanały: %s" % (ch if ch is not None else "–"))
    mlast = _int(media.get("last_run")) or 0
    if mlast:
        lines.append("Filmy i seriale: %s (%s)" % (_fmt_ts(mlast), "OK" if media.get("ok") else "błąd"))
    exp = _int(acc.get("exp_date")) or 0
    if exp:
        days = int((exp - now) // 86400)
        tail = "wygasło" if exp < now else "zostało %d %s" % (days, "dzień" if days == 1 else "dni")
        lines.append("Konto ważne do: %s (%s)" % (_fmt_ts(exp).split(" ")[0], tail))
    else:
        lines.append("Konto ważne do: –")
    has_link = False
    try:
        with open(compat.path(SOURCES_PATH), "rb") as f:
            data = json.loads(f.read().decode("utf-8-sig") or "{}")
        src = data.get("source") if isinstance(data, dict) and isinstance(data.get("source"), dict) else data
        has_link = bool(isinstance(src, dict) and str(src.get("link") or "").strip())
    except (OSError, ValueError):
        has_link = False
    lines.append("Link od dostawcy: %s" % ("zapisany" if has_link else "brak (plmaker link)"))
    if state.get("first_run_autoupdate"):
        lines.append("Pierwsza aktualizacja: ruszy po starcie Enigmy")
    return lines


def cmd_status(io: IO, args: List[str]) -> int:
    for line in status_lines():
        io.say(line)
    return 0


def main(argv: Optional[List[str]] = None, io: Optional[IO] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    io = io or IO()
    cmd = (argv[0].lower() if argv else "help")
    rest = argv[1:]
    try:
        if cmd == "link":
            return cmd_link(io, rest)
        if cmd == "update":
            return cmd_update(io, rest)
        if cmd == "status":
            return cmd_status(io, rest)
        if cmd == "epg":
            return cmd_epg(io, rest)
        if cmd == "startup":
            return cmd_startup(io, rest)
        if cmd in ("help", "-h", "--help", "pomoc"):
            io.say(HELP % __version__)
            return 0
    except KeyboardInterrupt:
        io.say("")
        io.say("Przerwano.")
        return 130
    io.say(HELP % __version__)
    io.warn("\nNieznane polecenie: %s" % cmd[:40])
    return 2
