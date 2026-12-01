# -*- coding: utf-8 -*-
# PLMaker - migracja instalacji 1.0.x wydanej pod stara nazwa produktu (PolIPTV) do PLMaker 1.1.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Jedyne miejsce w kodzie ze stara nazwa. Kroki (kazdy idempotentny, blad jednego nie blokuje innych):
#   data      - /etc/enigma2/poliptv -> /etc/enigma2/plmaker (KOPIA; stary katalog zostaje do recznego
#               usuniecia; cache pomijany - odtworzy sie sam), nazwy plikow w kopiach zapasowych
#   config    - config.plugins.poliptv.* (wiersze /etc/enigma2/settings) -> config.plugins.plmaker.*;
#               stare wiersze zostaja w pliku (Enigma i tak przechowuje nieznane klucze)
#   bouquets  - userbouquet.poliptv_*.tv -> userbouquet.plmaker_*.tv + wpisy w bouquets.tv (kopia przed
#               zmiana w DATA_DIR/migracja_poliptv, zapis atomowy, cudze bukiety nietkniete). Tresc plikow
#               i ID uslug bez zmian - picony (SRP z ID), EPG i timery dzialaja dalej.
#   epg       - /etc/epgimport/poliptv.* -> plmaker.* (opisy zrodel "PolIPTV - " -> "PLMaker - ") oraz
#               zaznaczenie zrodel w epgimport.conf. Gdy prerm starego pakietu zdazyl usunac pliki, uzywa
#               kopii z preinst (LEGACY_PREINST_EPG); bez kopii zostaje samo zaznaczenie - pliki odtworzy
#               najblizsza aktualizacja; gdy i jej brak - pliki z najnowszej kopii zapasowej 1.x.
#   cache     - domyslne katalogi cache 1.x (odpowiedzi dostawcy z loginem) sa usuwane.
#   Przed krokami: zatrzymanie harmonogramu 1.x, ktory po wymianie pakietu bez restartu GUI zyje w pamieci.
from __future__ import annotations

import json
import os
import pickle
import shutil
import time
from typing import Dict, List, Optional

from . import compat, log

LOG = log.get_logger(__name__)

LEGACY_NAME = "PolIPTV"
LEGACY_DATA_DIR = "/etc/enigma2/poliptv"
LEGACY_CONFIG_PREFIX = "config.plugins.poliptv."
LEGACY_BOUQUET_PREFIX = "userbouquet.poliptv_"
LEGACY_EPG_PREFIX = "poliptv."
LEGACY_EPG_DESCRIPTION_PREFIX = "PolIPTV - "
LEGACY_PREINST_EPG = LEGACY_DATA_DIR + "/epgimport_przed_plmaker"   # kopia z preinst pakietu 1.1
LEGACY_BACKUP_DATA = "poliptv"                                       # podkatalog wyboru w kopiach 1.x

NEW_NAME = "PLMaker"
NEW_BOUQUET_PREFIX = "userbouquet.plmaker_"
NEW_EPG_PREFIX = "plmaker."
NEW_EPG_DESCRIPTION_PREFIX = "PLMaker - "

MARKER_NAME = "migracja_poliptv.json"            # w DATA_DIR: wykonane kroki
MIGRATION_BACKUP_SUBDIR = "migracja_poliptv"     # w DATA_DIR: kopia bouquets.tv i bukietow przed zmiana nazw
SKIP_DATA = ("cache", "epgimport_przed_plmaker")  # nie kopiujemy (cache odtworzy sie sam)
SETTINGS_PATH = "/etc/enigma2/settings"
EPGIMPORT_CONF = "/etc/enigma2/epgimport.conf"


# ---------------------------------------------------------------- pomocnicze

def _data_dir() -> str:
    return compat.path(compat.DATA_DIR)


def _legacy_dir() -> str:
    return compat.path(LEGACY_DATA_DIR)


def _err(text: str, exc: BaseException) -> str:
    return log.mask("%s: %s: %s" % (text, exc.__class__.__name__, exc))


def _load_marker() -> Dict:
    try:
        with open(os.path.join(_data_dir(), MARKER_NAME), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _mark(step: str) -> None:
    data = _load_marker()
    steps = [s for s in (data.get("steps") or []) if isinstance(s, str)]
    if step in steps:
        return                      # bez zbednego zapisu na flash przy kazdym ladowaniu wtyczki
    steps.append(step)
    data["steps"] = steps
    data.setdefault("from", LEGACY_NAME)
    data["time"] = int(time.time())
    try:
        d = compat.ensure_dir(_data_dir(), 0o700)
        compat.atomic_write_text(os.path.join(d, MARKER_NAME), json.dumps(data, sort_keys=True) + "\n", 0o600)
    except OSError as exc:
        LOG.warning(_err("Nie zapisano znacznika migracji", exc))


def _done(step: str) -> bool:
    return step in (_load_marker().get("steps") or [])


def _mode(p: str, default: int) -> int:
    try:
        return os.stat(p).st_mode & 0o777
    except OSError:
        return default


def _read_bytes(p: str) -> bytes:
    with open(p, "rb") as fh:
        return fh.read()


def legacy_present() -> bool:
    """True gdy na dysku sa slady instalacji 1.0.x (katalog danych, bukiety albo pliki EPG)."""
    if os.path.isdir(_legacy_dir()):
        return True
    return bool(legacy_bouquet_files() or legacy_epg_files())


# ---------------------------------------------------------------- 1. katalog danych

def _copy_tree(src: str, dst: str, top: bool) -> int:
    """Kopiuje brakujace pliki (istniejacych w dst nie nadpisuje), zachowuje prawa (0600/0700)."""
    n = 0
    if not os.path.isdir(dst):
        os.makedirs(dst, exist_ok=True)
        try:
            os.chmod(dst, _mode(src, 0o700))
        except OSError:
            pass
    for name in sorted(os.listdir(src)):
        if top and name in SKIP_DATA:
            continue
        s = os.path.join(src, name)
        d = os.path.join(dst, name)
        if os.path.islink(s):
            continue
        if os.path.isdir(s):
            n += _copy_tree(s, d, False)
        elif os.path.isfile(s) and not os.path.exists(d):
            compat.atomic_write_bytes(d, _read_bytes(s), _mode(s, 0o600))
            n += 1
    return n


def _rename_in_backups() -> int:
    """Kopie zapasowe skopiowane z 1.x: nazwy plikow i wpisy bouquets.tv na nowe (restore szuka plmaker_*)."""
    from . import bouquet
    root = os.path.join(_data_dir(), bouquet.BACKUP_SUBDIR)
    n = 0
    try:
        dirs = sorted(os.listdir(root))
    except OSError:
        return 0
    for b in dirs:
        bdir = os.path.join(root, b)
        if not os.path.isdir(bdir):
            continue
        e2 = os.path.join(bdir, "enigma2")
        if os.path.isdir(e2):
            for name in sorted(os.listdir(e2)):
                p = os.path.join(e2, name)
                if name.startswith(LEGACY_BOUQUET_PREFIX):
                    target = os.path.join(e2, NEW_BOUQUET_PREFIX + name[len(LEGACY_BOUQUET_PREFIX):])
                    if not os.path.exists(target):
                        os.replace(p, target)
                        n += 1
                elif name == "bouquets.tv":
                    raw = _read_bytes(p)
                    new = rewrite_index_bytes(raw)
                    if new != raw:
                        compat.atomic_write_bytes(p, new, _mode(p, 0o600))
                        n += 1
        epgd = os.path.join(bdir, "epgimport")
        if os.path.isdir(epgd):
            for name in sorted(os.listdir(epgd)):
                if name.startswith(LEGACY_EPG_PREFIX):
                    p = os.path.join(epgd, name)
                    target = os.path.join(epgd, new_epg_name(name))
                    if not os.path.exists(target):
                        compat.atomic_write_bytes(target, rewrite_epg_bytes(_read_bytes(p)), _mode(p, 0o600))
                    os.remove(p)
                    n += 1
        old_sel = os.path.join(bdir, LEGACY_BACKUP_DATA)
        new_sel = os.path.join(bdir, bouquet._BK_DATA)
        if os.path.isdir(old_sel) and not os.path.exists(new_sel):
            os.replace(old_sel, new_sel)
            n += 1
    return n


def migrate_data() -> int:
    """Kopia katalogu danych 1.x (raz). Zwraca liczbe skopiowanych/zmienionych plikow."""
    if _done("data"):
        return 0
    src = _legacy_dir()
    if not os.path.isdir(src):
        return 0
    n = _copy_tree(src, _data_dir(), True)
    try:
        os.chmod(_data_dir(), 0o700)
    except OSError:
        pass
    sources = os.path.join(_data_dir(), "sources.json")
    if os.path.isfile(sources):
        try:
            os.chmod(sources, 0o600)
        except OSError:
            pass
    n += _rename_in_backups()
    _mark("data")
    LOG.info("Migracja %s -> %s: skopiowano katalog danych (%d plikow); stary katalog %s zostal - mozna go "
             "usunac recznie", LEGACY_NAME, NEW_NAME, n, LEGACY_DATA_DIR)
    return n


# ---------------------------------------------------------------- 2. ustawienia

def read_settings_lines(prefix: str = LEGACY_CONFIG_PREFIX) -> Dict[str, str]:
    """{klucz: tekst} z /etc/enigma2/settings dla podanego prefiksu (tylko klucze bez kropek)."""
    out = {}
    text = compat.read_text(compat.path(SETTINGS_PATH), "")
    for line in text.splitlines():
        if not line.startswith(prefix) or "=" not in line:
            continue
        k, v = line[len(prefix):].split("=", 1)
        k = k.strip()
        if k and "." not in k:
            out[k] = v.rstrip("\r")
    return out


def migrate_config(sect, new_prefix: str, keys: List[str], save_file) -> List[str]:
    """Wartosci config.plugins.poliptv.* do elementow nowej sekcji (tylko klucze, ktore nie maja jeszcze
    wlasnej zapisanej wartosci). save_file() - zapis /etc/enigma2/settings. Zwraca skopiowane klucze."""
    if sect is None or _done("config"):
        return []
    old = read_settings_lines(LEGACY_CONFIG_PREFIX)
    if not old:
        _mark("config")
        return []
    new = read_settings_lines(new_prefix)
    copied = []
    for key in keys:
        if key not in old or key in new:
            continue
        el = getattr(sect, key, None)
        if el is None:
            continue
        try:
            if el.saved_value is not None:
                continue
        except Exception:  # noqa: BLE001
            pass
        try:
            el.saved_value = old[key]
            el.load()
            copied.append(key)
        except Exception as exc:  # noqa: BLE001 - zla wartosc: zostaje domyslna
            LOG.warning("Migracja ustawienia %s pominieta (%s)", key, exc.__class__.__name__)
            try:
                el.saved_value = None
                el.load()
            except Exception:  # noqa: BLE001
                pass
    for key in copied:
        try:
            getattr(sect, key).save()
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Zapis ustawienia %s: %s", key, exc.__class__.__name__)
    if copied:
        save_file()
    _mark("config")
    LOG.info("Migracja %s -> %s: przeniesiono %d ustawien", LEGACY_NAME, NEW_NAME, len(copied))
    return copied


# ---------------------------------------------------------------- 3. bukiety

def legacy_bouquet_files() -> List[str]:
    d = compat.path(compat.ETC_E2)
    try:
        names = os.listdir(d)
    except OSError:
        return []
    return sorted(n for n in names if n.startswith(LEGACY_BOUQUET_PREFIX) and n.endswith(".tv")
                  and os.path.isfile(os.path.join(d, n)))


_B_LEGACY = b'"' + LEGACY_BOUQUET_PREFIX.encode("ascii")
_B_NEW = b'"' + NEW_BOUQUET_PREFIX.encode("ascii")


def _entry_name(line: bytes, marker: bytes) -> str:
    """Nazwa pliku z wpisu FROM BOUQUET "<marker>..." (ASCII) albo ""."""
    if b"FROM BOUQUET" not in line or marker not in line:
        return ""
    start = line.index(marker) + 1
    end = line.find(b'"', start)
    try:
        return line[start:end].decode("ascii") if end > start else ""
    except UnicodeDecodeError:
        return ""


def rewrite_index_bytes(data: bytes, only: Optional[List[str]] = None, drop: Optional[List[str]] = None) -> bytes:
    """Na BAJTACH (cudze nazwy w dowolnym kodowaniu, BOM i konce linii zostaja nietkniete):
    wpisy FROM BOUQUET "userbouquet.poliptv_*" -> "userbouquet.plmaker_*". only = stare nazwy do zmiany
    (None = wszystkie); drop = stare nazwy, ktorych wpisy usuwamy (nowy plik juz jest na liscie)."""
    out = []
    for line in (data or b"").split(b"\n"):
        name = _entry_name(line, _B_LEGACY)
        if name:
            if drop and name in drop:
                continue
            if only is None or name in only:
                start = line.index(_B_LEGACY) + 1
                line = line[:start] + NEW_BOUQUET_PREFIX.encode("ascii") + \
                    name[len(LEGACY_BOUQUET_PREFIX):].encode("ascii") + line[start + len(name):]
        out.append(line)
    return b"\n".join(out)


def rewrite_index(text: str, only: Optional[List[str]] = None) -> str:
    """Wersja tekstowa rewrite_index_bytes (UTF-8)."""
    return rewrite_index_bytes((text or "").encode("utf-8", "surrogateescape"), only).decode(
        "utf-8", "surrogateescape")


def _index_names(data: bytes, marker: bytes) -> List[str]:
    return [n for n in (_entry_name(l, marker) for l in (data or b"").split(b"\n")) if n]


def _foreign(data) -> int:
    if isinstance(data, str):
        data = data.encode("utf-8", "surrogateescape")
    return sum(1 for l in (data or b"").split(b"\n") if b"FROM BOUQUET" in l
               and _B_LEGACY not in l and _B_NEW not in l)


def migrate_bouquets() -> List[str]:
    """Zmienia nazwy plikow naszych bukietow i wpisy w bouquets.tv. Zwraca nowe nazwy plikow."""
    old_files = legacy_bouquet_files()
    if not old_files:
        return []
    etc = compat.path(compat.ETC_E2)
    index = os.path.join(etc, "bouquets.tv")
    try:
        with open(index, "rb") as fh:
            old_index = fh.read()
    except FileNotFoundError:
        old_index = b""
    except OSError as exc:
        LOG.error(_err("Migracja bukietow: nie mozna odczytac bouquets.tv - nic nie zmieniono", exc))
        return []
    listed_new = set(_index_names(old_index, _B_NEW))
    todo = []
    dups = []       # stary plik, gdy nowy juz istnieje (np. zapisal go jeszcze dzialajacy w pamieci harmonogram 1.0)
    for name in old_files:
        new_name = NEW_BOUQUET_PREFIX + name[len(LEGACY_BOUQUET_PREFIX):]
        if os.path.exists(os.path.join(etc, new_name)):
            dups.append(name)
            continue
        todo.append((name, new_name))
    if not todo and not dups:
        return []
    # kopia przed zmiana (poza katalogiem kopii z menu - "przywroc" nie moze jej pomylic z kopia 1.1)
    bdir = os.path.join(_data_dir(), MIGRATION_BACKUP_SUBDIR, time.strftime("%Y%m%d-%H%M%S"))
    try:
        compat.ensure_dir(_data_dir(), 0o700)
        compat.ensure_dir(os.path.dirname(bdir), 0o700)
        compat.ensure_dir(bdir, 0o700)
        if os.path.isfile(index):
            compat.atomic_write_bytes(os.path.join(bdir, "bouquets.tv"), old_index, 0o600)
        for name in [o for o, _n in todo] + dups:
            compat.atomic_write_bytes(os.path.join(bdir, name), _read_bytes(os.path.join(etc, name)), 0o600)
    except OSError as exc:
        LOG.error(_err("Migracja bukietow: nie udalo sie utworzyc kopii - nic nie zmieniono", exc))
        return []
    drop = [o for o in dups if NEW_BOUQUET_PREFIX + o[len(LEGACY_BOUQUET_PREFIX):] in listed_new]
    only = [o for o, _n in todo] + [o for o in dups if o not in drop]
    new_index = rewrite_index_bytes(old_index, only, drop)
    if _foreign(new_index) != _foreign(old_index):
        LOG.error("Migracja bukietow: nowy bouquets.tv zmienilby cudze wpisy - nic nie zmieniono")
        return []
    written = []
    try:
        for name, new_name in todo:
            src = os.path.join(etc, name)
            compat.atomic_write_bytes(os.path.join(etc, new_name), _read_bytes(src), _mode(src, 0o600))
            written.append(new_name)
        if new_index != old_index:
            compat.atomic_write_bytes(index, new_index, _mode(index, 0o644))
    except Exception as exc:  # noqa: BLE001 - wycofanie: stare pliki i bouquets.tv nietkniete
        for new_name in written:
            compat.remove_file(os.path.join(etc, new_name))
        LOG.error(_err("Migracja bukietow nie powiodla sie (wycofano)", exc))
        return []
    for name in [o for o, _n in todo] + dups:
        compat.remove_file(os.path.join(etc, name))
    if dups:
        LOG.warning("Migracja bukietow: %d starych plikow mialo juz odpowiednik %s* - stare usunieto (kopia: %s)",
                    len(dups), NEW_BOUQUET_PREFIX, os.path.basename(bdir))
    _rename_in_state(dict(todo))
    LOG.info("Migracja %s -> %s: zmieniono nazwy %d bukietow (kopia: %s)", LEGACY_NAME, NEW_NAME, len(written),
             os.path.basename(bdir))
    return written + [NEW_BOUQUET_PREFIX + o[len(LEGACY_BOUQUET_PREFIX):] for o in dups]


def _rename_in_state(names: Dict[str, str]) -> None:
    """state.json: lista plikow bukietow (informacyjna) z nowymi nazwami."""
    p = os.path.join(_data_dir(), "state.json")
    try:
        with open(p, "r", encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        return
    files = state.get("files") if isinstance(state, dict) else None
    if not isinstance(files, list):
        return
    new = sorted(names.get(f, f) if isinstance(f, str) else f for f in files)
    if new == files:
        return
    state["files"] = new
    try:
        compat.atomic_write_text(p, json.dumps(state, ensure_ascii=False, sort_keys=True), _mode(p, 0o600))
    except OSError as exc:
        LOG.warning(_err("Nie zaktualizowano state.json", exc))


# ---------------------------------------------------------------- 4. program TV (EPGImport)

def new_epg_name(name: str) -> str:
    return NEW_EPG_PREFIX + name[len(LEGACY_EPG_PREFIX):] if name.startswith(LEGACY_EPG_PREFIX) else name


def rewrite_epg_bytes(data: bytes) -> bytes:
    """Tresc poliptv.sources.xml / poliptv.*.channels.xml po zmianie nazwy (ID uslug bez zmian)."""
    for a, b in ((b"/" + LEGACY_EPG_PREFIX.encode(), b"/" + NEW_EPG_PREFIX.encode()),
                 (b'sourcecatname="' + LEGACY_NAME.encode() + b'"', b'sourcecatname="' + NEW_NAME.encode() + b'"'),
                 (b"<description>" + LEGACY_EPG_DESCRIPTION_PREFIX.encode(),
                  b"<description>" + NEW_EPG_DESCRIPTION_PREFIX.encode()),
                 (b"http%3a//poliptv", b"http%3a//plmaker")):
        data = data.replace(a, b)
    return data


def legacy_epg_files(d: Optional[str] = None) -> List[str]:
    d = d or compat.path(compat.EPGIMPORT_DIR)
    try:
        names = os.listdir(d)
    except OSError:
        return []
    return sorted(n for n in names if n.startswith(LEGACY_EPG_PREFIX) and os.path.isfile(os.path.join(d, n)))


def _conf_sources() -> List[str]:
    p = compat.path(EPGIMPORT_CONF)
    if not os.path.isfile(p):
        return []
    from . import epg
    try:
        return [s for s in (epg._load_conf(p).get("sources") or []) if isinstance(s, str)]
    except Exception:  # noqa: BLE001
        return []


def _restore_epg_from_backup(d: str) -> List[str]:
    """Ostatnia deska ratunku: prerm pakietu 1.0.x (wywolany przez opkg PRZED preinst nowego pakietu)
    usunal /etc/epgimport/poliptv.*, a kopii z preinst brak. Bierzemy pliki z najnowszej kopii zapasowej
    (DATA_DIR/backup/<data>/epgimport - kazda aktualizacja 1.0 ja robi; nazwy juz po _rename_in_backups)."""
    from . import bouquet
    root = os.path.join(_data_dir(), bouquet.BACKUP_SUBDIR)
    try:
        dirs = sorted(os.listdir(root), reverse=True)
    except OSError:
        return []
    for b in dirs:
        epgd = os.path.join(root, b, "epgimport")
        try:
            names = sorted(n for n in os.listdir(epgd) if n.startswith((NEW_EPG_PREFIX, LEGACY_EPG_PREFIX))
                           and os.path.isfile(os.path.join(epgd, n)))
        except OSError:
            continue
        if not names:
            continue
        out = []
        compat.ensure_dir(d, 0o755)
        for n in names:
            target = os.path.join(d, new_epg_name(n))
            if not os.path.exists(target):
                src = os.path.join(epgd, n)
                compat.atomic_write_bytes(target, rewrite_epg_bytes(_read_bytes(src)), _mode(src, 0o644))
                out.append(os.path.basename(target))
        LOG.info("Migracja EPG: pliki zrodel odtworzone z kopii zapasowej %s (%d)", b, len(out))
        return out
    return []


def _migrate_epgimport_conf() -> Optional[bool]:
    """True = zmieniono, False = nic do zmiany, None = blad."""
    p = compat.path(EPGIMPORT_CONF)
    if not os.path.isfile(p):
        return False
    from . import epg
    try:
        conf = epg._load_conf(p)
    except Exception as exc:  # noqa: BLE001 - nieczytelny plik zostawiamy EPGImport
        LOG.warning(_err("Migracja epgimport.conf pominieta", exc))
        return None
    src = conf.get("sources") or []
    if not any(isinstance(s, str) and s.startswith(LEGACY_EPG_DESCRIPTION_PREFIX) for s in src):
        return False
    out = []
    for s in src:
        if isinstance(s, str) and s.startswith(LEGACY_EPG_DESCRIPTION_PREFIX):
            s = NEW_EPG_DESCRIPTION_PREFIX + s[len(LEGACY_EPG_DESCRIPTION_PREFIX):]
        if s not in out:
            out.append(s)
    conf["sources"] = out
    try:
        compat.atomic_write_bytes(p, pickle.dumps(conf, protocol=2), _mode(p, 0o644))
    except OSError as exc:
        LOG.error(_err("Nie udalo sie zapisac epgimport.conf", exc))
        return None
    return True


def migrate_epg() -> List[str]:
    """Pliki zrodel EPGImport i zaznaczenie w epgimport.conf. Zwraca nowe nazwy plikow.
    Zrodla plikow po kolei: /etc/epgimport/poliptv.*, kopia z preinst, najnowsza kopia zapasowa 1.x."""
    d = compat.path(compat.EPGIMPORT_DIR)
    names = legacy_epg_files(d)
    if _done("epg") and not names:
        return []                   # po migracji: bez odczytu epgimport.conf i zapisu przy kazdym ladowaniu
    src_dir = d
    if not names:
        pre = compat.path(LEGACY_PREINST_EPG)
        names = legacy_epg_files(pre)
        src_dir = pre
    written = []
    errors = 0
    for name in names:
        src = os.path.join(src_dir, name)
        target = os.path.join(d, new_epg_name(name))
        try:
            if not os.path.exists(target):
                compat.ensure_dir(d, 0o755)
                compat.atomic_write_bytes(target, rewrite_epg_bytes(_read_bytes(src)), _mode(src, 0o644))
                written.append(os.path.basename(target))
            if src_dir == d:
                compat.remove_file(src)
        except OSError as exc:
            errors += 1
            LOG.error(_err("Migracja pliku EPG %s" % name, exc))
    conf = _migrate_epgimport_conf()
    if conf is None:
        errors += 1
    ours_selected = any(s.startswith(NEW_EPG_DESCRIPTION_PREFIX) for s in _conf_sources())
    if not names and ours_selected and not any(n.startswith(NEW_EPG_PREFIX) for n in _listdir(d)):
        try:
            written += _restore_epg_from_backup(d)
        except OSError as exc:
            errors += 1
            LOG.error(_err("Odtworzenie plikow EPG z kopii zapasowej", exc))
    if names or conf or written:
        LOG.info("Migracja %s -> %s: pliki EPG %d, epgimport.conf %s", LEGACY_NAME, NEW_NAME, len(written),
                 "zaktualizowany" if conf else "bez zmian")
    if errors:
        LOG.warning("Migracja EPG niepelna (%d bledow) - ponowienie przy nastepnym ladowaniu wtyczki", errors)
        return written
    _mark("epg")
    _remove_tree(compat.path(LEGACY_PREINST_EPG))     # kopia z preinst (sources.xml moze zawierac link)
    return written


def _listdir(d: str) -> List[str]:
    try:
        return os.listdir(d)
    except OSError:
        return []


def _remove_tree(p: str) -> bool:
    """Usuwa katalog wtyczki (nigdy dowiazania). True gdy usunieto."""
    if not p or os.path.islink(p) or not os.path.isdir(p):
        return False
    try:
        shutil.rmtree(p)
        return True
    except OSError as exc:
        LOG.warning(_err("Nie usunieto %s" % p, exc))
        return False


# ---------------------------------------------------------------- 5. stara pamiec podreczna (sekrety)

LEGACY_CACHE_DIRS = ("/media/hdd/poliptv_cache", LEGACY_DATA_DIR + "/cache")


def cleanup_legacy_cache() -> int:
    """Domyslne katalogi cache 1.x zawieraja odpowiedzi dostawcy (user_info z loginem i haslem). PLMaker
    ich nie uzywa (nowy cache: plmaker_cache) - usuwamy po migracji danych. Wlasna sciezka cache
    uzytkownika (opcja) nie jest ruszana. Zwraca liczbe usunietych katalogow."""
    if _done("cache") or not _done("data"):
        return 0
    n = sum(1 for p in LEGACY_CACHE_DIRS if _remove_tree(compat.path(p)))
    if n:
        LOG.info("Usunieto stara pamiec podreczna %s (%d katalogi)", LEGACY_NAME, n)
    if not any(os.path.isdir(compat.path(p)) for p in LEGACY_CACHE_DIRS):
        _mark("cache")
    return n


# ---------------------------------------------------------------- 6. dzialajacy w pamieci kod 1.x

LEGACY_MODULE = "Plugins.Extensions.PolIPTV"


def stop_legacy_runtime() -> bool:
    """Pakiet wymieniony bez restartu GUI: harmonogram 1.x (eTimer) nadal zyje w pamieci i o swojej porze
    zapisalby z powrotem userbouquet.poliptv_* (podwojne bukiety). Zatrzymujemy go i przerywamy prace w tle.
    Bez importowania czegokolwiek - tylko moduly juz zaladowane. True gdy cos zatrzymano."""
    import sys
    stopped = False
    m = sys.modules.get(LEGACY_MODULE + ".scheduler")
    if m is not None:
        try:
            m.get_scheduler().stop()
            stopped = True
        except Exception as exc:  # noqa: BLE001
            LOG.warning(_err("Zatrzymanie harmonogramu %s" % LEGACY_NAME, exc))
    w = sys.modules.get(LEGACY_MODULE + ".worker")
    if w is not None:
        try:
            w.get_worker().shutdown()
            stopped = True
        except Exception as exc:  # noqa: BLE001
            LOG.warning(_err("Przerwanie zadan %s" % LEGACY_NAME, exc))
    if stopped:
        LOG.info("Zatrzymano dzialajacy w pamieci harmonogram %s (pakiet wymieniony bez restartu GUI)", LEGACY_NAME)
    return stopped


# ---------------------------------------------------------------- calosc

def run(sect=None, new_prefix: str = "", keys: Optional[List[str]] = None, save_file=None) -> Dict[str, object]:
    """Wszystkie kroki; bledy logowane, nigdy nie rzuca (nie moze zablokowac ladowania wtyczki).
    Bez sladow 1.0.x nic nie robi (szybkie sprawdzenie katalogow)."""
    result = {"data": 0, "config": [], "bouquets": [], "epg": [], "cache": 0, "legacy_stopped": False}
    try:
        if not legacy_present() and not _legacy_settings_present():
            return result
    except Exception:  # noqa: BLE001
        return result
    try:
        result["legacy_stopped"] = stop_legacy_runtime()     # przed krokami - nic nie moze juz pisac poliptv_*
    except Exception as exc:  # noqa: BLE001
        LOG.warning(_err("Zatrzymanie %s" % LEGACY_NAME, exc))
    steps = (("data", migrate_data),
             ("config", lambda: migrate_config(sect, new_prefix, list(keys or []), save_file or (lambda: None))),
             ("bouquets", migrate_bouquets),
             ("epg", migrate_epg),
             ("cache", cleanup_legacy_cache))
    for name, fn in steps:
        try:
            result[name] = fn()
        except Exception as exc:  # noqa: BLE001
            LOG.error(_err("Migracja %s -> %s, krok %s" % (LEGACY_NAME, NEW_NAME, name), exc))
    if result["bouquets"]:
        try:
            compat.reload_bouquets()
        except Exception as exc:  # noqa: BLE001
            LOG.warning(_err("Przeladowanie bukietow po migracji", exc))
    return result


def _legacy_settings_present() -> bool:
    if _done("config"):
        return False
    return bool(read_settings_lines(LEGACY_CONFIG_PREFIX))
