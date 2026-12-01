# -*- coding: utf-8 -*-
# Pokrycie EPG na prawdziwych nazwach kanalow (lista dostawcy po czyszczeniu, 2026-11-30, bez refow i sekretow)
# i probce indeksow XMLTV (tylko id + display-name, bez programow) - bez sieci.
from __future__ import annotations

import importlib.util
import os
import sys

import pytest

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if importlib.util.find_spec("PLMaker") is None:
    sys.path.insert(0, _SRC)

model = pytest.importorskip("PLMaker.model")
cleaner = pytest.importorskip("PLMaker.cleaner")
epg = pytest.importorskip("PLMaker.epg")

from PLMaker.model import Channel, ServiceRef  # noqa: E402

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
NAMES = os.path.join(DATA, "epg_coverage_names.tsv")
if not os.path.exists(NAMES):    # zrzut z dekodera - tylko lokalnie, nie ma go w publicznym repo
    pytest.skip("brak lokalnych danych (epg_coverage_names.tsv)", allow_module_level=True)
NON_TV = {"PolIPTV Radio", "PolIPTV Swiateczne"}     # nazwy bukietow 1.0 z pliku danych (tests/data)
MIN_TV_WITH_EPG = 249          # 1.0.0: 214/297, 1.0.1: 249/297 (reszta: kanaly bez EPG w zrodlach)


class FileHttp:
    def __init__(self, path):
        self.path = path

    def iter_lines(self, url):
        with open(self.path, encoding="utf-8") as fh:
            for line in fh:
                yield line.rstrip("\r\n")


def _names():
    out = []
    with open(NAMES, encoding="utf-8") as fh:
        next(fh)
        for line in fh:
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) >= 2:
                out.append((parts[0], parts[1]))
    return out


@pytest.fixture(scope="module")
def mapped():
    aliases = cleaner.load_aliases()
    indexes = {}
    for key in ("iptvepg", "epgshare01"):
        src = epg._source_by_key(key)
        indexes[key] = epg.build_xmltv_index(src.url, FileHttp(os.path.join(DATA, "epg_coverage_%s.xml" % key)), None)
    chans = []
    for i, (bouquet, name) in enumerate(_names()):
        key = cleaner.fix_typos(cleaner.norm(name))
        alias = aliases.lookup(key)
        ch = Channel(name=name, stream_url="http://example.invalid/%d" % i, stream_id=i + 1, source_kind="live",
                     clean_name=name, norm_key=key, alias_key=alias.key if alias is not None else "")
        ch.ref = ServiceRef(5002, i + 1, 1, 0x1234, 0x504C0000)
        chans.append((bouquet, ch))
    epg.map_channels([c for _, c in chans], aliases, model.Options.defaults(), indexes)
    return chans


def _ids(mapped, name):
    hits = [ch.epg_ids for _, ch in mapped if ch.name == name]
    assert hits, name
    return hits[0]


def test_coverage_tv(mapped):
    assert len(mapped) == 352
    tv = [ch for b, ch in mapped if b not in NON_TV]
    with_epg = [ch for ch in tv if ch.epg_ids]
    assert len(tv) == 297
    assert len(with_epg) >= MIN_TV_WITH_EPG, sorted(ch.name for ch in tv if not ch.epg_ids)


@pytest.mark.parametrize("name,expected", [
    ("TVP 1", "TVP1.pl"),
    ("TVN 7", "TVN7.pl"),
    ("Antena TV", "Antena.pl"),
    ("Domo+", "CANAL+DOMO.pl"),
    ("Kuchnia+", "CANAL+KUCHNIA.pl"),
    ("Itvn Extra", "iTVNExtraInternational.pl"),
    ("National Geo", "NationalGeographic.pl"),
    ("Science", "DiscoveryScience.pl"),
    ("Viasat Explore Polsat", "PolsatViasatExplore.pl"),
    ("Viasat Nature Polsat", "PolsatViasatNature.pl"),
    ("Eleven Sports 1 4K 3840P", "ElevenSports14K.pl"),
    ("Extreme Sports", "ExtremeChannel.pl"),
    ("Play+ Canal Sport", "CANAL+Sport.pl"),
    ("Play+ Canal+ Sport 2", "CANAL+Sport2.pl"),
    ("Play+ Canal+ 360", "CANAL+360.pl"),
    ("Play+ Canal+ Extra 1", "CANAL+EXTRA1.pl"),
    ("PLAY+ CANAL+ EXTRA 1 ᵁᴸᵀᴿᴬ", "CANAL+EXTRA1.pl"),
    ("Play+ Eleven Sports 3", "ElevenSports3.pl"),
    ("Trwam TV", "TVTrwam.pl"),
])
def test_main_source_mapping(mapped, name, expected):
    assert _ids(mapped, name) == {"iptvepg": expected}


def test_backup_source_fills_gap(mapped):
    assert _ids(mapped, "Love Nature 4K+") == {"epgshare01": "Love.Nature.4K.pl"}


@pytest.mark.parametrize("name", [
    "Polsat Sport Extra 1",       # kanal wydarzen - nie "Polsat Sport Extra"
    "Canal+ Sport 6",             # brak w zrodlach - nie wolno trafic w Sport 2..5 ani EXTRA
    "Eurosport 5",
    "Play+ Event 1",
    "TVP ABC 2",                  # nie TVP ABC
    "TVP Polonia 1",              # niejednoznaczne: TVP Polonia vs Polonia 1
    "Paramount Channel",          # nie Paramount Network
    "Sky Showtime 1",
    "TVN Moto",                   # kanaly TVN online - bez EPG
    "4FUN Gold Hits",
])
def test_no_forced_mapping(mapped, name):
    assert _ids(mapped, name) == {}


def test_radio_and_holiday_without_epg_is_ok(mapped):
    other = [ch for b, ch in mapped if b in NON_TV]
    assert len(other) == 55
