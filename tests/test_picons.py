# -*- coding: utf-8 -*-
# Testy picons.py (grupa D). Dane wylacznie syntetyczne (host example.invalid).
import hashlib
import importlib.util
import json
import os
import struct
import sys
import types
import zlib

import pytest

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if importlib.util.find_spec("PLMaker") is None:
    sys.path.insert(0, _SRC)

compat = pytest.importorskip("PLMaker.compat")
model = pytest.importorskip("PLMaker.model")
picons = pytest.importorskip("PLMaker.picons")
cleaner = pytest.importorskip("PLMaker.cleaner")

from PLMaker.model import Channel, FetchError, KIND_LIVE, KIND_VOD, Options, ServiceRef  # noqa: E402


# ------------------------------------------------------------------ pomocnicze

def make_png(w=4, h=2, color=(255, 0, 0, 255)):
    """Minimalny poprawny PNG RGBA bez PIL."""
    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes(color) * w for _ in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 32


class FakeHttp(object):
    def __init__(self, mapping):
        self.mapping = dict(mapping)
        self.calls = []

    def get_bytes(self, url, max_bytes=64 * 1024 * 1024):
        self.calls.append(url)
        if url not in self.mapping:
            raise FetchError("HTTP 404", url_masked=url, status=404)
        return self.mapping[url]


class FakeAliases(object):
    def __init__(self, entries):
        self.entries = entries

    def lookup(self, key):
        return self.entries.get(key)


@pytest.fixture
def root(tmp_path):
    compat.set_root(str(tmp_path))
    for d in ("etc/enigma2/plmaker", "media/hdd/picon", "etc/epgimport"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    yield tmp_path
    compat.set_root("")


@pytest.fixture
def opts():
    o = Options.defaults()
    o.picons_threads = 2
    o.picons_scale = False
    return o


def chan(name="TVN24", sid=0x1A, stream_id=26, logo="", kind=KIND_LIVE):
    ch = Channel(name="PL " + name + " HD", stream_url="http://example.invalid/live/testuser/testpass/%d.ts" % stream_id,
                 stream_id=stream_id, source_kind=kind, logo_url=logo)
    ch.clean_name = name
    ch.norm_key = cleaner.legacy_snp(name)
    ch.alias_key = ch.norm_key
    ch.ref = ServiceRef(5002, sid, 1, 0x1234, 0x504C0000)
    return ch


def picon_dir(root):
    return os.path.join(str(root), "media", "hdd", "picon")


# ------------------------------------------------------------------ nazwy i formaty

def test_picon_filenames_modes():
    ch = chan()
    srp = ch.ref.picon_srp() + ".png"
    snp = cleaner.legacy_snp("TVN24") + ".png"
    assert picons.picon_filenames(ch, "srp") == [srp]
    assert picons.picon_filenames(ch, "snp") == [snp]
    assert picons.picon_filenames(ch, "both") == [srp, snp]
    assert srp.startswith("1_0_1_")


def test_picon_filenames_without_ref():
    ch = chan()
    ch.ref = None
    assert picons.picon_filenames(ch, "srp") == []


def test_is_png_is_jpeg():
    png = make_png()
    assert picons.is_png(png) and not picons.is_jpeg(png)
    assert picons.is_jpeg(JPEG) and not picons.is_png(JPEG)
    assert not picons.is_png(b"") and not picons.is_jpeg(b"<html>")


def test_convert_without_pil(monkeypatch):
    monkeypatch.setitem(sys.modules, "PIL", None)   # import PIL -> ImportError
    png = make_png()
    assert picons.convert(png, "220x132", True) == png
    assert picons.convert(png, "220x132", False) == png
    assert picons.convert(JPEG, "220x132", True) is None
    assert picons.convert(b"GIF89a....", "220x132", True) is None


def test_convert_with_pil_scales():
    Image = pytest.importorskip("PIL.Image")
    import io
    out = picons.convert(make_png(40, 10), "220x132", True)
    assert picons.is_png(out)
    img = Image.open(io.BytesIO(out))
    assert img.size == (220, 132) and img.mode == "RGBA"
    buf = io.BytesIO()
    Image.new("RGB", (30, 30), (0, 0, 255)).save(buf, "JPEG")
    out = picons.convert(buf.getvalue(), "400x240", True)
    assert picons.is_png(out)
    assert Image.open(io.BytesIO(out)).size == (400, 240)
    same = make_png(220, 132)
    assert picons.convert(same, "220x132", True) == same     # bez ponownego kodowania


# ------------------------------------------------------------------ plan

def test_plan_skips_foreign_existing_file(root, opts):
    ch = chan()
    fn = ch.ref.picon_srp() + ".png"
    foreign = os.path.join(picon_dir(root), fn)
    with open(foreign, "wb") as f:
        f.write(b"cudzy picon")
    aliases = FakeAliases({ch.norm_key: types.SimpleNamespace(picon_tvlogos="tvn24-pl.png",
                                                              picon_piconsorg="tvn24", picon_snp="tvn24")})
    assert picons.plan([ch], aliases, opts) == []
    opts.picons_overwrite = True                     # cudzego pliku i tak nie wolno ruszyc
    assert picons.plan([ch], aliases, opts) == []
    with open(foreign, "rb") as f:
        assert f.read() == b"cudzy picon"


def test_plan_overwrites_only_own_file(root, opts):
    ch = chan()
    fn = ch.ref.picon_srp() + ".png"
    data = make_png()
    with open(os.path.join(picon_dir(root), fn), "wb") as f:
        f.write(data)
    manifest = os.path.join(str(root), "etc", "enigma2", "plmaker", "picons.json")
    with open(manifest, "w") as f:
        json.dump({"version": 1, "files": {fn: hashlib.sha1(data).hexdigest()}}, f)
    aliases = FakeAliases({ch.norm_key: types.SimpleNamespace(picon_tvlogos="tvn24-pl.png",
                                                              picon_piconsorg="", picon_snp="")})
    assert picons.plan([ch], aliases, opts) == []            # picons_overwrite=False
    opts.picons_overwrite = True
    tasks = picons.plan([ch], aliases, opts)
    assert len(tasks) == 1 and tasks[0].filenames == [fn]


def test_plan_url_order_and_filters(root, opts):
    ch = chan(logo="http://example.invalid/logos/tvn24.png")
    vod = chan("Film", sid=0x99, stream_id=99, kind=KIND_VOD)
    noref = chan("Bez Ref", sid=0x98, stream_id=98)
    noref.ref = None
    # lokalny SNP z feedu oe-alliance
    with open(os.path.join(picon_dir(root), "tvn24.png"), "wb") as f:
        f.write(make_png())
    aliases = FakeAliases({ch.norm_key: types.SimpleNamespace(picon_tvlogos="tvn24-pl.png",
                                                              picon_piconsorg="tvn24", picon_snp="tvn24")})
    opts.picons_source = "pl_first"                           # 2.0: najpierw wzorcowe polskie, potem dostawca
    tasks = picons.plan([ch, vod, noref, ch], aliases, opts)
    assert len(tasks) == 1                                    # VOD, brak ref i duplikat pominiete
    urls = tasks[0].urls
    assert urls[0].startswith("file://") and urls[0].endswith("tvn24.png")
    assert urls[1] == picons.TVLOGOS_URL.format(plik="tvn24-pl.png")
    assert urls[2] == picons.PL_BASES["piconupdater"] + "tvn%2024%20hd.png"   # z data/picons_pl.json
    assert urls[3] == picons.PICONSORG_URL.format(logo="tvn24", wariant="default")
    assert urls[4] == picons.PICONSORG_URL.format(logo="tvn24", wariant="light")
    assert urls[5] == "http://example.invalid/logos/tvn24.png"
    assert "testpass" not in repr(tasks[0])


def test_plan_snp_target_not_copied_from_itself(root, opts):
    ch = chan()
    opts.picons_mode = "both"
    with open(os.path.join(picon_dir(root), "tvn24.png"), "wb") as f:
        f.write(make_png())
    tasks = picons.plan([ch], FakeAliases({}), opts)
    assert len(tasks) == 1
    assert tasks[0].filenames == [ch.ref.picon_srp() + ".png"]   # SNP juz jest (cudzy)
    assert tasks[0].urls[0].startswith("file://")


# ------------------------------------------------------------------ download

def test_download_writes_manifest_and_remembers_failures(root, opts):
    png = make_png()
    good = chan("TVN24", sid=1, stream_id=1)
    bad = chan("Polsat", sid=2, stream_id=2)
    t_good = picons.PiconTask(good, [good.ref.picon_srp() + ".png"],
                              ["https://example.invalid/missing.png", "https://example.invalid/tvn24.png"])
    t_bad = picons.PiconTask(bad, [bad.ref.picon_srp() + ".png"], ["https://example.invalid/missing.png"])
    http = FakeHttp({"https://example.invalid/tvn24.png": png})
    seen = []
    counts = picons.download([t_good, t_bad], opts, http, progress=seen.append)
    assert counts == {"new": 1, "copied": 0, "failed": 1, "skipped": 0}
    target = os.path.join(picon_dir(root), t_good.filenames[0])
    with open(target, "rb") as f:
        assert f.read() == png
    if os.name == "posix":
        assert (os.stat(target).st_mode & 0o777) == 0o644
    with open(os.path.join(str(root), "etc", "enigma2", "plmaker", "picons.json")) as f:
        manifest = json.load(f)
    assert manifest == {t_good.filenames[0]: hashlib.sha1(png).hexdigest()}
    assert seen and seen[-1].stage == "picons" and seen[-1].done == 2
    # drugi przebieg: nieudany URL zapamietany -> brak zapytania, zadanie pominiete
    calls = len(http.calls)
    counts = picons.download([t_bad], opts, http)
    assert counts["skipped"] == 1 and len(http.calls) == calls


def test_download_size_limit(root, opts):
    opts.picons_max_kb = 50
    big = make_png() + b"\x00" * (60 * 1024)
    ch = chan()
    task = picons.PiconTask(ch, [ch.ref.picon_srp() + ".png"], ["https://example.invalid/big.png"])
    counts = picons.download([task], opts, FakeHttp({"https://example.invalid/big.png": big}))
    assert counts["failed"] == 1 and counts["new"] == 0
    assert not os.path.exists(os.path.join(picon_dir(root), task.filenames[0]))


def test_download_local_copy_and_rejects_non_image(root, opts):
    src = os.path.join(picon_dir(root), "tvn24.png")
    png = make_png()
    with open(src, "wb") as f:
        f.write(png)
    ch = chan()
    other = chan("Polsat", sid=2, stream_id=2)
    t1 = picons.PiconTask(ch, [ch.ref.picon_srp() + ".png"], ["file://" + src.replace("\\", "/")])
    t2 = picons.PiconTask(other, [other.ref.picon_srp() + ".png"], ["https://example.invalid/page.html"])
    counts = picons.download([t1, t2], opts, FakeHttp({"https://example.invalid/page.html": b"<html></html>"}))
    assert counts["copied"] == 1 and counts["failed"] == 1
    with open(os.path.join(picon_dir(root), t1.filenames[0]), "rb") as f:
        assert f.read() == png


def test_download_never_overwrites_foreign(root, opts):
    ch = chan()
    fn = ch.ref.picon_srp() + ".png"
    path = os.path.join(picon_dir(root), fn)
    with open(path, "wb") as f:
        f.write(b"cudzy")
    task = picons.PiconTask(ch, [fn], ["https://example.invalid/tvn24.png"])
    counts = picons.download([task], opts, FakeHttp({"https://example.invalid/tvn24.png": make_png()}))
    assert counts["new"] == 0
    with open(path, "rb") as f:
        assert f.read() == b"cudzy"


def test_download_cancel(root, opts):
    import threading
    ev = threading.Event()
    ev.set()
    ch = chan()
    task = picons.PiconTask(ch, [ch.ref.picon_srp() + ".png"], ["https://example.invalid/tvn24.png"])
    with pytest.raises(model.CancelledError):
        picons.download([task], opts, FakeHttp({"https://example.invalid/tvn24.png": make_png()}), cancel=ev)


def test_remove_own(root, opts):
    png = make_png()
    ch1, ch2 = chan("A", sid=1, stream_id=1), chan("B", sid=2, stream_id=2)
    tasks = [picons.PiconTask(ch1, [ch1.ref.picon_srp() + ".png"], ["https://example.invalid/a.png"]),
             picons.PiconTask(ch2, [ch2.ref.picon_srp() + ".png"], ["https://example.invalid/b.png"])]
    picons.download(tasks, opts, FakeHttp({"https://example.invalid/a.png": png,
                                           "https://example.invalid/b.png": make_png(2, 2)}))
    # uzytkownik podmienil drugi picon -> przestaje byc nasz
    p2 = os.path.join(picon_dir(root), tasks[1].filenames[0])
    with open(p2, "wb") as f:
        f.write(b"wlasny picon uzytkownika")
    foreign = os.path.join(picon_dir(root), "cudzy.png")
    with open(foreign, "wb") as f:
        f.write(png)
    assert picons.remove_own(opts) == 1
    assert not os.path.exists(os.path.join(picon_dir(root), tasks[0].filenames[0]))
    assert os.path.exists(p2) and os.path.exists(foreign)


# ------------------------------------------------------------------ poprawki po przegladach

def test_provider_logo_from_private_network_is_ignored(root, opts):
    assert picons._public_url("http://example.invalid/a.png")
    for bad in ("http://10.99.99.1/a.png", "http://127.0.0.1/a.png", "http://172.16.0.5/a.png",
                "http://localhost/a.png", "http://[::1]/a.png", "http://169.254.1.1/a.png"):
        assert not picons._public_url(bad), bad


def test_prune_own_removes_only_stale_own_picons(root, opts):
    pdir = root / "media" / "hdd" / "picon"
    data = make_png()
    (pdir / "own_old.png").write_bytes(data)
    (pdir / "own_new.png").write_bytes(data)
    (pdir / "foreign.png").write_bytes(data)
    (pdir / "own_edited.png").write_bytes(b"zmieniony przez uzytkownika")
    sha = picons._sha1(data)
    picons._save_manifest({"own_old.png": sha, "own_new.png": sha, "own_edited.png": sha})
    assert picons.prune_own({"own_new.png"}, opts) == 1
    assert not (pdir / "own_old.png").exists()
    assert (pdir / "own_new.png").exists() and (pdir / "foreign.png").exists() and (pdir / "own_edited.png").exists()
    assert set(picons._load_manifest()) == {"own_new.png"}


def test_convert_rejects_huge_dimensions(monkeypatch):
    pytest.importorskip("PIL")
    monkeypatch.setattr(picons, "MAX_PIXELS", 10 * 10)
    assert picons.convert(make_png(20, 20), "220x132", True) is None
