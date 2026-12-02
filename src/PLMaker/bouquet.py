# -*- coding: utf-8 -*-
# PLMaker - bukiety Enigma2: refy, linie #SERVICE, pliki userbouquet, bouquets.tv, kopie zapasowe.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import zlib
from dataclasses import dataclass, field
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple

from . import compat
from . import log
from .model import (KIND_EPISODE, KIND_LIVE, KIND_VOD, BouquetPlan, BuildError, BuildResult, Channel, Marker,
                    PreviewDiff, ServiceRef)

LOG = log.get_logger(__name__)

NS_LIVE = 0x504C0000
NS_VOD = 0x504C0010
NS_EPISODE = 0x504C0020

OUR_PREFIX = "userbouquet.plmaker_"
INDEX_NAME = "bouquets.tv"
INDEX_HEADER = "#NAME User - bouquets (TV)"
PLAN_KINDS = ("live", "vod", "series")
BACKUP_SUBDIR = "backup"
_BK_E2 = "enigma2"
_BK_EPG = "epgimport"
_BK_DATA = "plmaker"                       # wybor bukietow (selection.json) - UX_SPEC S15
SELECTION_NAME = "selection.json"
LIVE_CATEGORY_PREFIX = "c"                 # userbouquet.plmaker_live_c<id>.tv (uklad "jak u dostawcy")
_KIND_RANK = {"live": 0, "vod": 1, "series": 2}

_KEY_RE = re.compile(r"^[a-z0-9_]+$")
_FROM_BOUQUET_RE = re.compile(r'FROM BOUQUET\s+"([^"]+)"')
_TS_RE = re.compile(r"^(\d{8}-\d{6})")
_CUSTOM_SID_HEX = re.compile(r"^[0-9a-fA-F]{1,8}$")


# ---------------------------------------------------------------- pomocnicze


def _opt(options, name: str, default):
    value = getattr(options, name, default)
    return default if value is None else value


def _etc(name: str = "") -> str:
    base = compat.path(compat.ETC_E2)
    return os.path.join(base, name) if name else base


def _epg_dir() -> str:
    return compat.path(compat.EPGIMPORT_DIR)


def _backup_root() -> str:
    return os.path.join(compat.path(compat.DATA_DIR), BACKUP_SUBDIR)


def _index_path() -> str:
    return _etc(INDEX_NAME)


def _err(text: str, exc: Optional[BaseException] = None) -> str:
    if exc is not None:
        text = "%s: %s" % (text, exc)
    return log.mask(text)


def _is_our_file(name: str) -> bool:
    return name.startswith(OUR_PREFIX) and (name.endswith(".tv") or name.endswith(".tv.del") or ".tv" in name)


def _file_kind(name: str) -> str:
    """'userbouquet.plmaker_vod_komedie.tv' -> 'vod'."""
    rest = name[len(OUR_PREFIX):] if name.startswith(OUR_PREFIX) else name
    return rest.split("_", 1)[0]


def _list_our_files() -> List[str]:
    """Nazwy (bez katalogu) naszych plikow w /etc/enigma2, posortowane."""
    d = _etc()
    try:
        names = os.listdir(d)
    except OSError:
        return []
    return sorted(n for n in names if _is_our_file(n) and os.path.isfile(os.path.join(d, n)))


def _list_epg_files() -> List[str]:
    d = _epg_dir()
    try:
        names = os.listdir(d)
    except OSError:
        return []
    return sorted(n for n in names if n.startswith("plmaker.") and os.path.isfile(os.path.join(d, n)))


def _read(p: str) -> str:
    return compat.read_text(p, "")


def _read_strict(p: str) -> str:
    """Jak _read, ale brak pliku = "" a KAZDY inny blad odczytu = BuildError (nie wolno wtedy
    budowac bouquets.tv od zera - zniknelyby cudze bukiety)."""
    try:
        with open(p, "rb") as fh:
            data = fh.read()
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise BuildError(_err("Nie można odczytać %s – nic nie zmieniono" % os.path.basename(p), exc))
    # surrogateescape: bajty spoza UTF-8 w cudzych wierszach (np. #NAME w latin-2) wracaja do pliku bez zmian
    # (_write_index), zamiast zamieniac sie na U+FFFD przy kazdym zapisie bouquets.tv
    return data.decode("utf-8-sig", errors="surrogateescape")


def _write_index(p: str, text: str) -> bool:
    """Zapis atomowy indeksu bukietow (bouquets.tv/.radio) odczytanego przez _read_strict."""
    return compat.atomic_write_bytes(p, text.encode("utf-8", "surrogateescape"), 0o644)


_SURROGATES_RE = re.compile("[\ud800-\udfff]")


def _no_surrogates(text: str) -> str:
    """Samotne surogaty (np. uciete emoji z JSON-a) nie daja sie zakodowac w UTF-8 - usuwamy je."""
    return _SURROGATES_RE.sub("", text or "")


def _remove(p: str) -> bool:
    try:
        os.remove(p)
        return True
    except FileNotFoundError:
        return False


# ---------------------------------------------------------------- refy


def _sanitized_url(url: str) -> str:
    """URL bez loginu/hasla (log.mask_url); zapytanie zostaje (zamaskowane), zeby rozne kanaly mialy rozne ID."""
    s = log.mask_url(url or "")
    if "?" in (url or "") and "?" not in s:
        s = s + "?" + log.mask(url.split("?", 1)[1])
    return s


def stable_id(ch: Channel, source_host: str) -> int:
    if ch.stream_id is not None:
        try:
            n = int(ch.stream_id)
            if n >= 0:
                return n
        except (TypeError, ValueError):
            pass
    basis = _sanitized_url(ch.stream_url) if ch.stream_url else "name:" + (ch.name or "")
    return int(hashlib.sha1(basis.encode("utf-8", "replace")).hexdigest()[:8], 16)


def _ns_for(kind: str) -> int:
    if kind == KIND_VOD:
        return NS_VOD
    if kind == KIND_EPISODE:
        return NS_EPISODE
    return NS_LIVE


def _onid_for(host: str) -> int:
    return (zlib.crc32((host or "").lower().encode("utf-8", "replace")) & 0xFFFF) or 1


def _parse_custom_sid(value: str) -> Optional[Tuple[int, int, int, int]]:
    """':0:1:a:b:c:d:0:0:0:' (lub '1:0:1:a:b:c:d:0:0:0') -> (SID, TSID, ONID, NS) albo None."""
    if not value:
        return None
    parts = [p for p in value.strip().strip(":").split(":")]
    if len(parts) == 10:
        parts = parts[1:]
    if len(parts) != 9:
        return None
    if not all(_CUSTOM_SID_HEX.match(p) for p in parts):
        return None
    vals = [int(p, 16) for p in parts]
    sid, tsid, onid, ns = vals[2], vals[3], vals[4], vals[5]
    if sid == 0 or tsid == 0 or onid == 0 or sid > 0xFFFF or tsid > 0xFFFF or onid > 0xFFFF:
        return None
    return sid, tsid, onid, ns


def make_ref(ch: Channel, service_type: int, source_host: str, use_custom_sid: bool = False) -> ServiceRef:
    if use_custom_sid and ch.source_kind == KIND_LIVE:
        parsed = _parse_custom_sid(ch.custom_sid)
        if parsed is not None:
            sid, tsid, onid, ns = parsed
            return ServiceRef(int(service_type), sid, tsid, onid, ns)
    n = stable_id(ch, source_host)
    sid = n % 65535 + 1
    tsid = n // 65535 % 65535 + 1
    return ServiceRef(int(service_type), sid, tsid, _onid_for(source_host), _ns_for(ch.source_kind))


def _channel_key(ch: Channel) -> Tuple[str, str]:
    return (ch.source_kind or KIND_LIVE, ch.stream_url or ("name:" + (ch.name or "")))


def _shift_tsid(tsid: int) -> int:
    return ((tsid - 1 + 0x8000) % 65535) + 1


def _donor_ids(ch: Channel):
    ref = getattr(ch, "ref_from", "") or ""
    if not ref:
        return None
    from .cleaner import donor_ids
    return donor_ids(ref)


def apply_players(plans: List[BouquetPlan], players: Optional[Dict[str, int]]) -> int:
    """§17.4: odtwarzacz per bukiet (selection.players {klucz bukietu: typ}) - nadpisuje typ uslugi planu.
    Zwraca liczbe zmienionych bukietow. Typy spoza 5002/4097/5001/1 sa pomijane."""
    n = 0
    for p in plans:
        t = (players or {}).get(p.key)
        try:
            t = int(t) if t is not None else None
        except (TypeError, ValueError):
            t = None
        if t in (5002, 4097, 5001, 1) and t != int(p.service_type):
            p.service_type = t
            n += 1
    return n


def list_user_services(name_fn=None, include_own: bool = True) -> List[Tuple[str, str, str]]:
    """Uslugi z bukietow uzytkownika (bouquets.tv): [(nazwa, referencja bez adresu, nazwa bukietu)].
    Tylko odczyt plikow userbouquet.* (lamedb nie jest czytany); nazwa z #DESCRIPTION, z nazwy w refie albo
    z name_fn(ref) (Enigma: eServiceCenter). Znaczniki/naglowki i podbukiety pomijane."""
    out: List[Tuple[str, str, str]] = []
    seen = set()
    try:
        index = _read(_index_path())
    except Exception:  # noqa: BLE001
        index = ""
    for line in index.splitlines():
        fname = _line_file(line)
        if not fname or "/" in fname or ".." in fname or (not include_own and _is_our_file(fname)):
            continue
        try:
            content = _read(_etc(fname))
        except Exception:  # noqa: BLE001
            continue
        title = ""
        pending = None
        for raw in content.splitlines() + ["#SERVICE "]:
            ln = raw.strip("\r")
            if ln.startswith("#NAME ") and not title:
                title = ln[6:].strip()
                continue
            if ln.startswith("#DESCRIPTION") and pending is not None:
                pending[0] = ln[12:].strip() or pending[0]
                continue
            if ln.startswith("#SERVICE "):
                if pending is not None and pending[1] not in seen:
                    seen.add(pending[1])
                    out.append((pending[0], pending[1], title or fname))
                pending = None
                body = ln[9:].strip()
                parts = body.split(":")
                if len(parts) < 10:
                    continue
                try:
                    flags = int(parts[1] or "0", 16)
                    sid = int(parts[3] or "0", 16)
                except ValueError:
                    continue
                if sid == 0 or flags & 0x40 or flags & 0x7 == 0x7 or "FROM BOUQUET" in body:
                    continue
                base = ":".join(parts[:10]) + ":"
                name = parts[-1].strip() if len(parts) > 11 else ""
                if not name and name_fn is not None:
                    try:
                        name = str(name_fn(base) or "")
                    except Exception:  # noqa: BLE001
                        name = ""
                pending = [name or base, base]
    return out


def assign_refs(plans: List[BouquetPlan], source_host: str, options) -> List[str]:
    warnings: List[str] = []
    use_custom = bool(_opt(options, "use_custom_sid", False))
    # unikalne kanaly (ten sam URL w kilku planach = ten sam ref)
    uniq: Dict[Tuple[str, str], Channel] = {}
    for plan in plans:
        for e in plan.entries:
            if isinstance(e, Channel):
                k = _channel_key(e)
                if k not in uniq:
                    uniq[k] = e
    natural: Dict[Tuple[str, str], Tuple[int, int, int, int]] = {}
    sort_info: Dict[Tuple[str, str], tuple] = {}
    for k, ch in uniq.items():
        r = make_ref(ch, 1, source_host, use_custom)
        natural[k] = (r.sid, r.tsid, r.onid, r.ns)
        sort_info[k] = (stable_id(ch, source_host), _sanitized_url(ch.stream_url), k[0], ch.name or "")
    # kolizje: deterministycznie, pierwszy (po stable_id/url) zachowuje swoj ref
    groups: Dict[Tuple[int, int, int, int], List[Tuple[str, str]]] = {}
    for k, ident in natural.items():
        groups.setdefault(ident, []).append(k)
    taken = set(natural.values())
    final: Dict[Tuple[str, str], Tuple[int, int, int, int]] = {}
    for ident in sorted(groups):
        members = sorted(groups[ident], key=lambda kk: sort_info[kk])
        final[members[0]] = ident
        for k in members[1:]:
            sid, tsid, onid, ns = ident
            for _ in range(65535):
                tsid = _shift_tsid(tsid)
                if (sid, tsid, onid, ns) not in taken:
                    break
            else:
                raise BuildError("Brak wolnych identyfikatorow uslug (kolizja refow)")
            taken.add((sid, tsid, onid, ns))
            final[k] = (sid, tsid, onid, ns)
            warnings.append("Kolizja identyfikatorow: '%s' dostal TSID %X" % (uniq[k].clean_name or uniq[k].name, tsid))
    for plan in plans:
        st = int(plan.service_type)
        for e in plan.entries:
            if isinstance(e, Channel):
                sid, tsid, onid, ns = final[_channel_key(e)]
                donor = _donor_ids(e)
                if donor is not None:
                    # §17.8 "EPG i logo z innego kanalu": identyfikatory dawcy (np. satelitarnego) - Enigma bierze
                    # jego program (EIT/EPGImport) i logo SRP; typ uslugi i adres strumienia zostaja nasze
                    sid, tsid, onid, ns = donor
                e.ref = ServiceRef(st, sid, tsid, onid, ns)
    for w in warnings:
        LOG.warning(w)
    return warnings


# ---------------------------------------------------------------- linie bukietu


def encode_url(url: str) -> str:
    out = []
    for c in url or "":
        if c == "%":
            out.append("%25")
        elif c == ":":
            out.append("%3a")
        elif ord(c) < 32:
            out.append("%%%02x" % ord(c))
        else:
            out.append(c)
    return "".join(out)


_WS_RE = re.compile(r"\s+")


def safe_name(name: str) -> str:
    s = "".join(c for c in _no_surrogates(name) if c not in ':"•' and ord(c) >= 32)
    return _WS_RE.sub(" ", s).strip()


def _ref_name(name: str) -> str:
    """Nazwa w czesci refa (po ostatnim ':') przechodzi w Enigmie przez urlDecode - '%' -> '%25'."""
    return name.replace("%", "%25")


def service_lines(ch: Channel) -> List[str]:
    if ch.ref is None:
        raise BuildError("Kanal bez identyfikatora uslugi: %s" % safe_name(ch.name))
    name = safe_name(ch.clean_name or ch.name) or "?"
    return ["#SERVICE %s:%s:%s" % (ch.ref.base(), encode_url(_no_surrogates(ch.stream_url)), _ref_name(name)),
            "#DESCRIPTION %s" % name]


def marker_lines(text: str, index: int) -> List[str]:
    t = safe_name(text)
    return ["#SERVICE 1:64:%x:0:0:0:0:0:0:0::%s" % (int(index), _ref_name(t)), "#DESCRIPTION %s" % t]


def live_category_key(category_id: str) -> str:
    """Klucz planu bukietu kategorii dostawcy: 'c' + slug(id) - ta sama regula co w cleaner.process_live
    (userbouquet.plmaker_live_c<id>.tv). Zalezy WYLACZNIE od tozsamosci kategorii (Xtream category_id,
    M3U g<hex8>), nigdy od nazwy wyswietlanej, wiec plik i ID uslug przetrwaja zmiane nazwy."""
    from .cleaner import slug
    return LIVE_CATEGORY_PREFIX + slug(str(category_id or ""))


def bouquet_filename(plan: BouquetPlan) -> str:
    return "%s%s_%s.tv" % (OUR_PREFIX, plan.kind, plan.key)


def render_bouquet(plan: BouquetPlan) -> str:
    title = _WS_RE.sub(" ", "".join(c for c in _no_surrogates(plan.title) if ord(c) >= 32)).strip() or "PLMaker"
    lines = ["#NAME %s" % title]
    marker_no = 0
    for e in plan.entries:
        if isinstance(e, Marker):
            marker_no += 1
            lines.extend(marker_lines(e.text, marker_no))
        elif isinstance(e, Channel):
            lines.extend(service_lines(e))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- bouquets.tv


def _index_line(filename: str) -> str:
    return '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "%s" ORDER BY bouquet' % filename


def _line_file(line: str) -> str:
    m = _FROM_BOUQUET_RE.search(line)
    return m.group(1) if m else ""


def _render_index(current: str, filenames: List[str], position: str, given_order: bool) -> str:
    lines = (current or "").splitlines()
    if not any(l.startswith("#NAME") for l in lines):
        lines.insert(0, INDEX_HEADER)
    wanted: List[str] = []
    for f in filenames:
        if f and f not in wanted:
            wanted.append(f)
    kept: List[str] = []
    existing: List[str] = []
    first_pos: Optional[int] = None
    for l in lines:
        if OUR_PREFIX in l:
            if first_pos is None:
                first_pos = len(kept)
            f = _line_file(l)
            if f and f not in existing:
                existing.append(f)
            continue
        kept.append(l)
    if given_order:
        order = wanted
    else:
        # istniejace w dotychczasowej kolejnosci (uzytkownik mogl je przestawic), nowe wstawiane
        # za ostatnim istniejacym, ktory poprzedza je w kolejnosci planu (live -> VOD -> seriale)
        order = [f for f in existing if f in wanted]
        for i, f in enumerate(wanted):
            if f in order:
                continue
            before = set(wanted[:i])
            pos = 0
            for j, g in enumerate(order):
                if g in before:
                    pos = j + 1
            order.insert(pos, f)
    block = [_index_line(f) for f in order]
    if first_pos is not None:
        insert_at = first_pos
    elif position == "top":
        insert_at = 0
        for i, l in enumerate(kept):
            if l.startswith("#NAME"):
                insert_at = i + 1
                break
    else:
        insert_at = len(kept)
        while insert_at > 0 and not kept[insert_at - 1].strip():
            insert_at -= 1
    out = kept[:insert_at] + block + kept[insert_at:]
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out) + "\n"


def render_bouquets_index(current: str, filenames: List[str], position: str = "bottom") -> str:
    return _render_index(current, filenames, position, False)


# ---------------------------------------------------------------- stage / preview / commit


@dataclass
class StagedBuild:
    files: Dict[str, str] = field(default_factory=dict)
    remove: List[str] = field(default_factory=list)
    index_content: str = ""
    changed: bool = False
    # rozszerzenia (dla preview/commit)
    index_path: str = ""
    old_index: str = ""
    old: Dict[str, str] = field(default_factory=dict)       # sciezka -> aktualna tresc (nasze pliki)
    kept: List[str] = field(default_factory=list)           # pliki zachowane przez keep_kinds
    new_names: List[str] = field(default_factory=list)      # nazwy plikow z planu (kolejnosc planu)
    keep_kinds: Tuple[str, ...] = ()
    position: str = "bottom"
    given_order: bool = False                               # kolejnosc w bouquets.tv = kolejnosc planu


def _foreign_count(index_text: str) -> int:
    return sum(1 for l in (index_text or "").splitlines()
               if "FROM BOUQUET" in l and OUR_PREFIX not in l)


def _finalize(st: StagedBuild) -> None:
    """Liczy (od nowa) liste plikow do usuniecia/zachowania, nowy bouquets.tv i flage zmian na
    podstawie BIEZACEGO stanu dysku. Wolane w stage() i ponownie w commit() (podglad moze trwac minuty,
    a w tym czasie bouquets.tv mogl zmienic inny plugin albo uzytkownik)."""
    keep = set(st.keep_kinds or ())
    st.old = {}
    st.kept = []
    st.remove = []
    index_names = list(st.new_names)
    for name in _list_our_files():
        p = _etc(name)
        if name.endswith(".tv"):
            st.old[p] = _read(p)
        if name in st.new_names:
            continue
        if name.endswith(".tv") and _file_kind(name) in keep:
            st.kept.append(p)
            index_names.append(name)
            continue
        st.remove.append(p)
    st.old_index = _read_strict(st.index_path)
    if st.given_order:
        index_names = _ordered_names(st.new_names, [n for n in index_names if n not in st.new_names],
                                     st.old_index)
    st.index_content = _render_index(st.old_index, index_names, st.position, st.given_order)
    if _foreign_count(st.index_content) < _foreign_count(st.old_index):
        raise BuildError("Nowy bouquets.tv gubi cudze bukiety - przerwano zapis (nic nie zmieniono)")
    changed = bool(st.remove) or st.index_content != st.old_index
    if not changed:
        for p, content in st.files.items():
            if st.old.get(p) != content:
                changed = True
                break
    st.changed = changed


def _ordered_names(planned: List[str], kept: List[str], index_text: str) -> List[str]:
    """Kolejnosc bukietow przy given_order: pliki z planu w kolejnosci planu (wybor uzytkownika
    w PLMaker), pliki zachowane (keep_kinds) wstawione w obrebie swojego rodzaju (live -> filmy ->
    seriale) w dotychczasowej kolejnosci z bouquets.tv."""
    existing = [_line_file(l) for l in (index_text or "").splitlines() if OUR_PREFIX in l]
    pos = dict((f, i) for i, f in enumerate(existing))
    rows = []
    for i, f in enumerate(planned):
        rows.append((_KIND_RANK.get(_file_kind(f), 3), 0, i, f))
    for f in kept:
        rows.append((_KIND_RANK.get(_file_kind(f), 3), 1, pos.get(f, len(existing)), f))
    rows.sort(key=lambda r: (r[0], r[1], r[2], r[3]))
    return [r[3] for r in rows]


def stage(plans: List[BouquetPlan], options, keep_kinds: Sequence[str] = (),
          given_order: bool = False) -> StagedBuild:
    """given_order=True: kolejnosc naszych bukietow w bouquets.tv wynika z planu (UX 1.1 - kolejnosc
    ustawiana w PLMaker); False: istniejace zostaja tam, gdzie przestawil je uzytkownik (1.0)."""
    st = StagedBuild(index_path=_index_path(), keep_kinds=tuple(sorted(set(keep_kinds or ()))),
                     position=str(_opt(options, "bouquet_position", "bottom")), given_order=bool(given_order))
    for plan in plans:
        if plan.kind not in PLAN_KINDS:
            raise BuildError("Nieznany rodzaj bukietu: %s" % plan.kind)
        if not plan.key or not _KEY_RE.match(plan.key):
            raise BuildError("Nieprawidłowy klucz bukietu: %r" % plan.key)
        fn = bouquet_filename(plan)
        if fn in st.new_names:
            raise BuildError("Zduplikowany bukiet: %s" % fn)
        st.new_names.append(fn)
        st.files[_etc(fn)] = render_bouquet(plan)
    _finalize(st)
    return st


def _parse_bouquet(content: str) -> Tuple[str, List[str]]:
    title = ""
    names: List[str] = []
    marker = False
    for raw in (content or "").splitlines():
        line = raw.strip("\r")
        if line.startswith("#NAME ") and not title:
            title = line[6:].strip()
        elif line.startswith("#SERVICE"):
            body = line[8:].lstrip(": ").strip()
            marker = body.startswith("1:64:") or body.startswith("1:320:")
        elif line.startswith("#DESCRIPTION"):
            if not marker:
                names.append(line[12:].strip())
            marker = False
    return title, names


def _diff_names(old: List[str], new: List[str]) -> Tuple[List[str], List[str]]:
    from collections import Counter
    co, cn = Counter(old), Counter(new)
    added = []
    removed = []
    for n in new:
        if cn[n] > co.get(n, 0) and n not in added:
            added.append(n)
    for n in old:
        if co[n] > cn.get(n, 0) and n not in removed:
            removed.append(n)
    return added, removed


def preview(staged: StagedBuild) -> PreviewDiff:
    added_b: List[str] = []
    removed_b: List[str] = []
    changed: Dict[str, Dict[str, List[str]]] = {}
    unchanged: List[str] = []
    for p, content in staged.files.items():
        title, names = _parse_bouquet(content)
        title = title or os.path.basename(p)
        if p not in staged.old:
            added_b.append(title)
            continue
        old_content = staged.old[p]
        if old_content == content:
            unchanged.append(title)
            continue
        old_title, old_names = _parse_bouquet(old_content)
        a, r = _diff_names(old_names, names)
        changed[title] = {"added": a, "removed": r}
    for p in staged.kept:
        title, _n = _parse_bouquet(staged.old.get(p, ""))
        unchanged.append(title or os.path.basename(p))
    for p in staged.remove:
        if p.endswith(".tv"):
            title, _n = _parse_bouquet(staged.old.get(p, "") or _read(p))
            removed_b.append(title or os.path.basename(p))
    return PreviewDiff(added_bouquets=added_b, removed_bouquets=sorted(removed_b), changed=changed,
                       unchanged=unchanged)


def _rollback_bouquets(backup_dir: str) -> None:
    """Po bledzie zapisu przywraca pliki userbouquet.plmaker_* z kopii (bouquets.tv nie byl jeszcze zmieniony)."""
    src = os.path.join(backup_dir, _BK_E2)
    saved = set()
    try:
        names = sorted(os.listdir(src))
    except OSError:
        names = []
    for n in names:
        if n.startswith(OUR_PREFIX):
            saved.add(n)
            try:
                with open(os.path.join(src, n), "rb") as fh:
                    compat.atomic_write_bytes(_etc(n), fh.read(), 0o600)
            except OSError as exc:
                LOG.error(_err("Nie udalo sie przywrocic %s" % n, exc))
    for n in _list_our_files():
        if n not in saved:
            try:
                _remove(_etc(n))
            except OSError:
                pass


def commit(staged: StagedBuild, options) -> BuildResult:
    res = BuildResult(ok=True, changed=bool(staged.changed))
    if isinstance(staged, StagedBuild):
        old_index = staged.old_index
        try:
            _finalize(staged)            # stan dysku mogl sie zmienic od stage() (podglad)
        except BuildError as exc:
            res.ok = False
            res.error = _err(str(exc))
            LOG.error(res.error)
            return res
        if staged.old_index != old_index:
            LOG.info("bouquets.tv zmienil sie od przygotowania podgladu - uwzgledniono biezaca wersje")
        res.changed = bool(staged.changed)
    if not staged.changed:
        LOG.info("Bukiety bez zmian - nic nie zapisano")
        return res
    try:
        res.backup_dir = backup_now()
    except (OSError, BuildError) as exc:
        res.ok = False
        res.error = _err("Nie udało się utworzyć kopii zapasowej – nic nie zmieniono", exc)
        LOG.error(res.error)
        return res
    try:
        for p in sorted(staged.files):
            if compat.atomic_write_text(p, staged.files[p], 0o600):
                res.files_written.append(p)
            else:
                _chmod(p, 0o600)
        for p in staged.remove:
            if _remove(p):
                res.files_removed.append(p)
        index_path = staged.index_path or _index_path()
        if _write_index(index_path, staged.index_content):
            res.files_written.append(index_path)
    except Exception as exc:  # noqa: BLE001 - OSError, ale tez np. UnicodeEncodeError: zawsze rollback
        _rollback_bouquets(res.backup_dir)
        res.ok = False
        res.error = _err("Błąd zapisu bukietów (przywrócono poprzedni stan)", exc)
        LOG.error(res.error)
        return res
    try:
        rotate_backups(int(_opt(options, "backups_keep", 5)))
    except OSError as exc:
        res.warnings.append(_err("Nie udało się usunąć starych kopii zapasowych", exc))
    LOG.info("Zapisano bukiety: %d plikow, usunieto %d", len(res.files_written), len(res.files_removed))
    return res


def _chmod(p: str, mode: int) -> None:
    try:
        os.chmod(p, mode)
    except OSError:
        pass


# ---------------------------------------------------------------- kopie zapasowe


def _label_slug(label: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (label or "").lower()).strip("_")
    return s[:30]


_PART_SUFFIX = ".part"
_PART_MAX_AGE = 3600


def _part_dir(final: str) -> str:
    """Katalog roboczy kopii (ukryty, pomijany przez list_backups) - na koncu zmiana nazwy na `final`.
    Niepelna kopia (dysk pelny, zanik zasilania) nigdy nie jest widoczna jako kopia do przywrocenia:
    przywrocenie jej usunieloby bukiety PLMaker, ktorych nie zdazono skopiowac."""
    return os.path.join(os.path.dirname(final), "." + os.path.basename(final) + _PART_SUFFIX)


def _publish_part(part: str, final: str) -> None:
    os.rename(part, final)
    compat._fsync_dir(os.path.dirname(final))


def backup_now(label: str = "") -> str:
    root = compat.ensure_dir(_backup_root(), 0o700)
    _chmod(compat.path(compat.DATA_DIR), 0o700)
    name = time.strftime("%Y%m%d-%H%M%S")
    slug = _label_slug(label)
    if slug:
        name += "_" + slug
    final = os.path.join(root, name)
    n = 2
    while os.path.exists(final):
        final = os.path.join(root, "%s-%d" % (name, n))
        n += 1
    target = _part_dir(final)
    shutil.rmtree(target, ignore_errors=True)
    try:
        compat.ensure_dir(target, 0o700)
        e2_dst = compat.ensure_dir(os.path.join(target, _BK_E2), 0o700)
        epg_dst = compat.ensure_dir(os.path.join(target, _BK_EPG), 0o700)
        count = 0
        for name_ in [INDEX_NAME] + [f for f in _list_our_files() if f.endswith(".tv")]:
            src = _etc(name_)
            if os.path.isfile(src):
                with open(src, "rb") as fh:
                    compat.atomic_write_bytes(os.path.join(e2_dst, name_), fh.read(), 0o600)
                count += 1
        for name_ in _list_epg_files():
            with open(os.path.join(_epg_dir(), name_), "rb") as fh:
                compat.atomic_write_bytes(os.path.join(epg_dst, name_), fh.read(), 0o600)
            count += 1
        sel = _selection_path()
        if os.path.isfile(sel):
            data_dst = compat.ensure_dir(os.path.join(target, _BK_DATA), 0o700)
            with open(sel, "rb") as fh:
                compat.atomic_write_bytes(os.path.join(data_dst, SELECTION_NAME), fh.read(), 0o600)
            count += 1
        _publish_part(target, final)
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise
    LOG.info("Kopia zapasowa: %s (%d plikow)", os.path.basename(final), count)
    return final


def _selection_path() -> str:
    return os.path.join(compat.path(compat.DATA_DIR), SELECTION_NAME)


def backup_files(backup_dir: str) -> List[str]:
    """Pliki w kopii (do INFO w S15), np. 'enigma2/bouquets.tv', 'plmaker/selection.json'."""
    if not _inside_backups(backup_dir):
        return []
    root = os.path.realpath(backup_dir)
    out: List[str] = []
    for sub in (_BK_E2, _BK_EPG, _BK_DATA):
        try:
            names = sorted(os.listdir(os.path.join(root, sub)))
        except OSError:
            continue
        out.extend("%s/%s" % (sub, n) for n in names if os.path.isfile(os.path.join(root, sub, n)))
    return out


def _backup_ts(path_: str) -> int:
    m = _TS_RE.match(os.path.basename(path_))
    if m:
        try:
            return int(time.mktime(time.strptime(m.group(1), "%Y%m%d-%H%M%S")))
        except (ValueError, OverflowError):
            pass
    try:
        return int(os.path.getmtime(path_))
    except OSError:
        return 0


def _count_files(d: str) -> int:
    n = 0
    for sub in (_BK_E2, _BK_EPG, _BK_DATA):
        try:
            n += sum(1 for f in os.listdir(os.path.join(d, sub)) if os.path.isfile(os.path.join(d, sub, f)))
        except OSError:
            pass
    return n


def list_backups() -> List[tuple]:
    root = _backup_root()
    try:
        names = os.listdir(root)
    except OSError:
        return []
    rows = []
    for n in names:
        if n.startswith("."):                        # kopia w trakcie tworzenia albo niepelna (_part_dir)
            continue
        p = os.path.join(root, n)
        if os.path.isdir(p) and os.path.isdir(os.path.join(p, _BK_E2)):
            try:
                mtime = os.stat(p).st_mtime_ns
            except OSError:
                mtime = 0
            rows.append((_backup_ts(p), mtime, n, p))
    rows.sort(reverse=True)
    return [(p, ts, _count_files(p)) for ts, _m, _n, p in rows]


_PROTECTED_LABELS = ("manual", "przed_")
PROTECTED_KEEP = 10


def _is_protected(path_: str) -> bool:
    """Kopie reczne i 'przed_przywroceniem'/'przed_usunieciem' maja osobny (wiekszy) limit; tak samo kopie
    przed usunieciem wszystkich bukietow ('<czas>-wszystkie', UX_SPEC §13a)."""
    name = os.path.basename(path_)
    if os.path.isfile(os.path.join(path_, DELETE_MANIFEST)):
        return True
    m = re.match(r"^\d{8}-\d{6}_(.+?)(?:-\d+)?$", name)
    return bool(m) and m.group(1).startswith(_PROTECTED_LABELS)


def rotate_backups(keep: int) -> int:
    keep = max(1, int(keep))
    root = os.path.realpath(_backup_root())
    removed = 0
    rows = list_backups()
    auto = [r for r in rows if not _is_protected(r[0])]
    protected = [r for r in rows if _is_protected(r[0])]
    for p, _ts, _n in auto[keep:] + protected[max(keep, PROTECTED_KEEP):]:
        rp = os.path.realpath(p)
        if os.path.dirname(rp) != root:
            continue
        shutil.rmtree(rp, ignore_errors=True)
        removed += 1
    # pozostalosci niepelnych kopii (zanik zasilania w trakcie backup_now/delete_bouquets)
    try:
        leftovers = [n for n in os.listdir(root) if n.startswith(".") and n.endswith(_PART_SUFFIX)]
    except OSError:
        leftovers = []
    for n in leftovers:
        p = os.path.join(root, n)
        try:
            old = time.time() - os.path.getmtime(p) > _PART_MAX_AGE
        except OSError:
            old = False
        if old and os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p, ignore_errors=True)
    return removed


def _inside_backups(backup_dir: str) -> bool:
    root = os.path.realpath(_backup_root())
    rp = os.path.realpath(backup_dir or "")
    return (os.path.dirname(rp) == root and not os.path.basename(rp).startswith(".")
            and os.path.isdir(os.path.join(rp, _BK_E2)))


def _block_was_top(index_text: str) -> bool:
    for line in (index_text or "").splitlines():
        if "FROM BOUQUET" in line:
            return OUR_PREFIX in line
    return False


def restore_backup(backup_dir: str) -> BuildResult:
    res = BuildResult(ok=True, changed=True)
    if not _inside_backups(backup_dir):
        res.ok = False
        res.changed = False
        res.error = "Nieprawidlowa kopia zapasowa"
        return res
    bdir = os.path.realpath(backup_dir)
    if os.path.isfile(os.path.join(bdir, DELETE_MANIFEST)):
        return _restore_deleted(bdir, res)
    e2_src = os.path.join(bdir, _BK_E2)
    epg_src = os.path.join(bdir, _BK_EPG)
    try:
        _read_strict(_index_path())                   # nieczytelny bouquets.tv = nic nie ruszamy
        res.backup_dir = backup_now("przed_przywroceniem")
        saved_bq = sorted(n for n in os.listdir(e2_src) if n.startswith(OUR_PREFIX) and n.endswith(".tv"))
        for n in saved_bq:
            with open(os.path.join(e2_src, n), "rb") as fh:
                if compat.atomic_write_bytes(_etc(n), fh.read(), 0o600):
                    res.files_written.append(_etc(n))
        for n in _list_our_files():
            if n not in saved_bq and _remove(_etc(n)):
                res.files_removed.append(_etc(n))
        saved_epg = []
        if os.path.isdir(epg_src):
            saved_epg = sorted(n for n in os.listdir(epg_src) if n.startswith("plmaker."))
        if saved_epg:
            compat.ensure_dir(_epg_dir(), 0o755)
        for n in saved_epg:
            with open(os.path.join(epg_src, n), "rb") as fh:
                data = fh.read()
            mode = 0o644
            if n.endswith(".sources.xml") and b"xmltv.php" in data:
                mode = 0o600
            if compat.atomic_write_bytes(os.path.join(_epg_dir(), n), data, mode):
                res.files_written.append(os.path.join(_epg_dir(), n))
        for n in _list_epg_files():
            if n not in saved_epg and _remove(os.path.join(_epg_dir(), n)):
                res.files_removed.append(os.path.join(_epg_dir(), n))
        # bouquets.tv: cudze wpisy z aktualnego pliku, nasze w kolejnosci z kopii
        saved_index = _read(os.path.join(e2_src, INDEX_NAME))
        order = []
        for line in saved_index.splitlines():
            f = _line_file(line)
            if f.startswith(OUR_PREFIX) and f in saved_bq and f not in order:
                order.append(f)
        for f in saved_bq:
            if f not in order:
                order.append(f)
        current = _read_strict(_index_path())        # ponownie: kopia przed chwila mogla trwac
        position = "top" if _block_was_top(saved_index) else "bottom"
        new_index = _render_index(current, order, position, True)
        if _write_index(_index_path(), new_index):
            res.files_written.append(_index_path())
        # wybor bukietow z kopii (kopie z 1.0 go nie maja - wtedy obecny wybor zostaje)
        saved_sel = os.path.join(bdir, _BK_DATA, SELECTION_NAME)
        if os.path.isfile(saved_sel):
            with open(saved_sel, "rb") as fh:
                data = fh.read()
            compat.ensure_dir(compat.path(compat.DATA_DIR), 0o700)
            if compat.atomic_write_bytes(_selection_path(), data, 0o600):
                res.files_written.append(_selection_path())
    except (OSError, ValueError, BuildError) as exc:
        res.ok = False
        res.error = _err("Błąd przywracania kopii zapasowej", exc)
        LOG.error(res.error)
        return res
    _sync_epgimport_conf(saved_epg)
    LOG.info("Przywrocono kopie %s", os.path.basename(bdir))
    return res


_DESC_RE = re.compile(r"<description>([^<]*)</description>")


def _sync_epgimport_conf(saved_epg: List[str]) -> None:
    """Po przywroceniu: zaznaczenie w epgimport.conf dokladnie tych zrodel PLMaker, ktore sa w
    przywroconym plmaker.sources.xml (inaczej np. zrodlo 'dostawca' byloby w pliku, ale niezaznaczone)."""
    try:
        from . import epg
        from xml.sax.saxutils import unescape
        descs: List[str] = []
        if epg.SOURCES_FILE in saved_epg:
            text = _read(os.path.join(_epg_dir(), epg.SOURCES_FILE))
            descs = [unescape(d).strip() for d in _DESC_RE.findall(text) if d.strip()]
        epg.enable_in_epgimport(descs)
    except Exception as exc:  # noqa: BLE001 - kopia jest juz przywrocona
        LOG.warning(_err("Nie zaktualizowano epgimport.conf po przywroceniu", exc))


def remove_all() -> BuildResult:
    res = BuildResult(ok=True)
    ours = _list_our_files()
    try:
        current = _read_strict(_index_path())
    except BuildError:
        current = ""
    new_index = render_bouquets_index(current, []) if current else ""
    if not ours and (not current or new_index == current):
        return res
    res.changed = True
    try:
        res.backup_dir = backup_now("przed_usunieciem")
        if current and new_index != current:
            if _write_index(_index_path(), new_index):
                res.files_written.append(_index_path())
        for n in ours:
            if _remove(_etc(n)):
                res.files_removed.append(_etc(n))
    except OSError as exc:
        res.ok = False
        res.error = _err("Błąd usuwania bukietów PLMaker", exc)
        LOG.error(res.error)
        return res
    LOG.info("Usunieto bukiety PLMaker: %d plikow", len(res.files_removed))
    return res


# ---------------------------------------------------------------- "Usun wszystkie bukiety" (UX_SPEC §13a, §14.2)

RADIO_INDEX_NAME = "bouquets.radio"
INDEX_NAMES = (INDEX_NAME, RADIO_INDEX_NAME)
DELETE_MANIFEST = "usuniete_bukiety.json"      # w katalogu kopii: lista usunietych plikow (przywracanie)
_STREAM_TYPES = ("4097", "5001", "5002", "8193", "8739")


class BouquetInfo(NamedTuple):
    """Bukiet z bouquets.tv / bouquets.radio (lista do usuwania)."""
    name: str               # #NAME z pliku (albo nazwa pliku)
    file: str               # nazwa pliku w /etc/enigma2, np. "userbouquet.favourites.tv"
    channels: int           # liczba uslug bez markerow
    is_iptv_only: bool      # same uslugi strumieniowe (URL), bez DVB i bez podbukietow
    is_plmaker: bool        # userbouquet.plmaker_*
    index: str              # "bouquets.tv" | "bouquets.radio"
    has_dvb: bool           # choc jedna usluga DVB (satelita/kabel/naziemna) albo podbukiet

    @property
    def count(self) -> int:
        return self.channels


def _service_kind(line: str) -> str:
    """'#SERVICE ...' -> 'marker' | 'stream' | 'sub' | 'dvb' | '' (nie usluga)."""
    s = line.strip()
    if not s.upper().startswith("#SERVICE"):
        return ""
    ref = s[len("#SERVICE"):].strip()
    if "FROM BOUQUET" in ref:
        return "sub"
    parts = ref.split(":")
    if len(parts) > 1:
        try:
            flags = int(parts[1])
        except ValueError:
            flags = 0
        if flags & 64:                              # 1:64 marker, 1:832 numerowany marker
            return "marker"
    url = parts[10] if len(parts) > 10 else ""
    if parts[0] in _STREAM_TYPES or "%3a" in url.lower() or "://" in url:
        return "stream"
    return "dvb"


def _bouquet_info(fname: str, index: str) -> BouquetInfo:
    text = _read(_etc(fname)) if _safe_name(fname) else ""
    name = ""
    streams = dvb = 0
    for line in text.splitlines():
        if not name and line.startswith("#NAME"):
            name = line[5:].strip()
            continue
        kind = _service_kind(line)
        if kind == "stream":
            streams += 1
        elif kind in ("dvb", "sub"):
            dvb += 1
    return BouquetInfo(name=name or fname, file=fname, channels=streams + dvb,
                       is_iptv_only=streams > 0 and dvb == 0, is_plmaker=fname.startswith(OUR_PREFIX),
                       index=index, has_dvb=dvb > 0)


def _safe_name(fname: str) -> bool:
    """Tylko nazwa pliku w /etc/enigma2: bez katalogow, bez '..', nie lamedb ani indeksy bukietow."""
    if not isinstance(fname, str) or not fname or fname != os.path.basename(fname):
        return False
    if ".." in fname or "/" in fname or "\\" in fname:
        return False
    low = fname.lower()
    return not (low.startswith("lamedb") or low in INDEX_NAMES)


def list_all_bouquets(include_dvb: bool = False) -> List[BouquetInfo]:
    """Bukiety z bouquets.tv i bouquets.radio w ich kolejnosci. include_dvb=False: tylko czysto IPTV
    (same strumienie) i bukiety PLMaker; True: wszystkie (takze satelitarne, puste i z podbukietami)."""
    out: List[BouquetInfo] = []
    seen = set()
    for index in INDEX_NAMES:
        for line in _read(_etc(index)).splitlines():
            m = _FROM_BOUQUET_RE.search(line)
            if not m:
                continue
            fname = m.group(1).strip()
            if fname in seen or not _safe_name(fname):
                continue
            seen.add(fname)
            info = _bouquet_info(fname, index)
            if include_dvb or info.is_iptv_only or info.is_plmaker:
                out.append(info)
    return out


def _resolve_delete_name(item: str) -> str:
    """Nazwa pliku do usuniecia albo ValueError (sciezka spoza /etc/enigma2, '..', lamedb, indeks)."""
    s = str(item or "").strip()
    if ".." in s:
        raise ValueError("Niedozwolona ścieżka: %s" % log.mask(s))
    if os.path.isabs(s) or "/" in s or "\\" in s:
        if os.path.dirname(os.path.realpath(s)) != os.path.realpath(_etc()) \
                and os.path.dirname(os.path.normpath(s)).replace("\\", "/") != compat.ETC_E2:
            raise ValueError("Plik spoza /etc/enigma2: %s" % log.mask(s))
        s = os.path.basename(s)
    if not _safe_name(s):
        raise ValueError("Niedozwolony plik: %s" % log.mask(s))
    return s


def _new_backup_dir(tag: str) -> str:
    root = compat.ensure_dir(_backup_root(), 0o700)
    _chmod(compat.path(compat.DATA_DIR), 0o700)
    name = "%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), _label_slug(tag) or "wszystkie")
    target = os.path.join(root, name)
    n = 2
    while os.path.exists(target):
        target = os.path.join(root, "%s-%d" % (name, n))
        n += 1
    return target                                # tworzy go dopiero _publish_part (kopia kompletna)


def delete_bouquets(files: Sequence[str], backup_tag: str = "wszystkie", reload: bool = True) -> str:
    """Usuwa podane bukiety (UX_SPEC §13a): kopia bouquets.tv/.radio i usuwanych plikow do
    /etc/enigma2/plmaker/backup/<czas>-<tag>/, usuniecie linii z indeksow i plikow, reloadBouquets()
    (bez restartu GUI). lamedb nigdy nie jest ruszany. Zwraca katalog kopii (przywracanie: restore_backup).
    reload=False: bez reloadBouquets() - wolajacy z watku tla przeladowuje sam w watku GUI (reload_enigma).
    ValueError, gdy ktorykolwiek plik jest spoza /etc/enigma2 / ma '..' - wtedy nic nie zmienia."""
    names: List[str] = []
    for f in files or []:
        n = _resolve_delete_name(f)
        if n not in names:
            names.append(n)
    if not names:
        raise ValueError("Brak bukietów do usunięcia")
    indexes = dict((ix, _read_strict(_etc(ix))) for ix in INDEX_NAMES)
    target = _new_backup_dir(backup_tag)
    part = _part_dir(target)
    shutil.rmtree(part, ignore_errors=True)
    try:
        compat.ensure_dir(part, 0o700)
        e2_dst = compat.ensure_dir(os.path.join(part, _BK_E2), 0o700)
        saved = []
        for n in list(INDEX_NAMES) + names:
            src = _etc(n)
            if os.path.isfile(src):
                with open(src, "rb") as fh:
                    compat.atomic_write_bytes(os.path.join(e2_dst, n), fh.read(), 0o600)
                saved.append(n)
        manifest = {"version": 1, "kind": "delete", "tag": str(backup_tag or ""), "created": int(time.time()),
                    "deleted": names, "saved": saved}
        compat.atomic_write_text(os.path.join(part, DELETE_MANIFEST),
                                 json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", 0o600)
        _publish_part(part, target)
    except BaseException:
        shutil.rmtree(part, ignore_errors=True)
        raise
    gone = set(names)
    for ix, text in indexes.items():
        if not text:
            continue
        lines = text.splitlines(True)
        kept = [ln for ln in lines if not (_FROM_BOUQUET_RE.search(ln) and
                                           _FROM_BOUQUET_RE.search(ln).group(1).strip() in gone)]
        if len(kept) != len(lines):
            _write_index(_etc(ix), "".join(kept))
    removed = 0
    for n in names:
        if _remove(_etc(n)):
            removed += 1
    LOG.info("Usunieto bukiety: %d plikow (%d w indeksach), kopia %s", removed, len(names), os.path.basename(target))
    if reload:
        reload_enigma()
    return target


def _restore_deleted(bdir: str, res: BuildResult) -> BuildResult:
    """Przywrocenie kopii z delete_bouquets: indeksy i usuniete pliki bajt w bajt (lamedb bez zmian)."""
    e2_src = os.path.join(bdir, _BK_E2)
    try:
        with open(os.path.join(bdir, DELETE_MANIFEST), "r", encoding="utf-8") as fh:
            manifest = json.load(fh)
        saved = [n for n in (manifest.get("saved") or []) if isinstance(n, str) and (n in INDEX_NAMES or
                                                                                    _safe_name(n))]
        res.backup_dir = backup_now("przed_przywroceniem")
        for n in saved:
            src = os.path.join(e2_src, n)
            if not os.path.isfile(src):
                continue
            with open(src, "rb") as fh:
                data = fh.read()
            # bukiety PLMaker zawieraja adresy z loginem i haslem - 0600 jak w commit()
            mode = 0o600 if n.startswith(OUR_PREFIX) else 0o644
            if compat.atomic_write_bytes(_etc(n), data, mode):
                res.files_written.append(_etc(n))
    except (OSError, ValueError, AttributeError) as exc:
        res.ok = False
        res.error = _err("Błąd przywracania kopii zapasowej", exc)
        LOG.error(res.error)
        return res
    LOG.info("Przywrocono usuniete bukiety z kopii %s", os.path.basename(bdir))
    return res


def reload_enigma() -> bool:
    try:
        return bool(compat.reload_bouquets())
    except Exception as exc:  # noqa: BLE001 - nie wolno wywrocic GUI
        LOG.error(_err("Blad przeladowania listy kanalow", exc))
        return False
