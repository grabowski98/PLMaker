# -*- coding: utf-8 -*-
# Copyright (C) 2026 Grabowski98
# Wlasny feed opkg: packaging/make_feed.py (Packages, Packages.gz, sumy) i src/PLMaker/feed.py (plik conf).
import gzip
import hashlib
import importlib.util
import os

import pytest

from PLMaker import compat, feed

HERE = os.path.dirname(os.path.abspath(__file__))
PACKAGING = os.path.normpath(os.path.join(HERE, "..", "packaging"))


def _load(name):
    spec = importlib.util.spec_from_file_location("_pkg_" + name, os.path.join(PACKAGING, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


make_feed = _load("make_feed")
build_ipk = _load("build_ipk")


@pytest.fixture(scope="module")
def ipk(tmp_path_factory):
    out = str(tmp_path_factory.mktemp("ipk"))
    return build_ipk.build_ipk(out_dir=out)


@pytest.fixture
def feed_dir(ipk, tmp_path):
    out = str(tmp_path / "feed")
    res = make_feed.make_feed([ipk], out, stamps=True, epoch=1764460800)
    return out, res


def test_packages_fields_and_checksums(ipk, feed_dir):
    out, res = feed_dir
    with open(res["Packages"], encoding="utf-8") as f:
        text = f.read()
    entries = make_feed.parse_packages(text)
    assert len(entries) == 1
    e = entries[0]
    for k in ("Package", "Version", "Depends", "Section", "Architecture", "Maintainer", "MD5Sum", "SHA256sum",
              "Size", "Filename", "Description"):
        assert e.get(k), k
    assert e["Package"] == "enigma2-plugin-extensions-plmaker"
    assert e["Architecture"] == "all"
    assert e["Version"] == build_ipk.read_version(build_ipk.DEFAULT_SRC)
    assert e["Filename"] == os.path.basename(ipk)
    with open(ipk, "rb") as f:
        blob = f.read()
    assert e["Size"] == str(len(blob))
    assert e["MD5Sum"] == hashlib.md5(blob).hexdigest()
    assert e["SHA256sum"] == hashlib.sha256(blob).hexdigest()
    assert make_feed.validate_packages(text, out) == []
    # kolejnosc pol jak w opkg-make-index: Package pierwsze, sumy przed Description
    keys = list(e)
    assert keys[0] == "Package" and keys.index("MD5Sum") < keys.index("Filename") < keys.index("Description")
    assert text.endswith("\n") and "\r" not in text


def test_packages_gz_and_stamps(feed_dir):
    out, res = feed_dir
    with open(res["Packages"], "rb") as f:
        plain = f.read()
    with gzip.open(res["Packages.gz"], "rb") as f:
        assert f.read() == plain
    with open(res["Packages.stamps"], encoding="ascii") as f:
        line = f.read().strip()
    assert line.startswith("1764460800 enigma2-plugin-extensions-plmaker_")
    with open(res["plmaker-feed.conf"], encoding="utf-8") as f:
        assert f.read() == "src/gz plmaker https://grabowski98.github.io/PLMaker/feed\n"
    assert os.path.isfile(res["index.html"])


def test_feed_deterministic(ipk, tmp_path):
    a = make_feed.make_feed([ipk], str(tmp_path / "a"), epoch=1)
    b = make_feed.make_feed([ipk], str(tmp_path / "b"), epoch=1)
    for k in ("Packages", "Packages.gz"):
        with open(a[k], "rb") as fa, open(b[k], "rb") as fb:
            assert fa.read() == fb.read()


def test_validate_detects_corruption(feed_dir):
    out, res = feed_dir
    with open(res["Packages"], encoding="utf-8") as f:
        text = f.read()
    ipk_name = make_feed.parse_packages(text)[0]["Filename"]
    with open(os.path.join(out, ipk_name), "ab") as f:
        f.write(b"x")
    errs = make_feed.validate_packages(text, out)
    assert any("Size" in e for e in errs) and any("SHA256sum" in e for e in errs)


def test_validate_format_errors():
    bad = ("Package: Zle_Nazwa\nVersion: abc\nArchitecture: all\nMD5Sum: 123\nSHA256sum: xyz\nSize: 1a\n"
           "Filename: ../evil.ipk\n")
    errs = make_feed.validate_packages(bad)
    joined = "\n".join(errs)
    assert "brak pola Maintainer" in joined
    assert "niepoprawna nazwa pakietu" in joined
    assert "niepoprawna wersja" in joined
    assert "niepoprawne MD5Sum" in joined and "niepoprawne SHA256sum" in joined and "niepoprawne Size" in joined
    assert "niepoprawna nazwa pliku" in joined
    assert make_feed.validate_packages("") == ["Packages jest pusty"]


def test_multiline_description_roundtrip():
    entry = {"Package": "a-b", "Version": "1.0", "Description": "Krotki\nDruga linia\n\nTrzecia"}
    text = make_feed.format_entry(entry)
    assert text == "Package: a-b\nVersion: 1.0\nDescription: Krotki\n Druga linia\n .\n Trzecia\n"
    parsed = make_feed.parse_packages(text)[0]
    assert parsed["Description"].startswith("Krotki\n Druga linia")


def test_filename_must_match_control(ipk, tmp_path):
    other = tmp_path / "enigma2-plugin-extensions-plmaker_0.0.1_all.ipk"   # w control inna wersja
    with open(ipk, "rb") as f:
        other.write_bytes(f.read())
    with pytest.raises(make_feed.FeedError, match="nie zgadza sie z control"):
        make_feed.make_feed([ipk, str(other)], str(tmp_path / "f"), epoch=1)


def test_two_versions_sorted(tmp_path):
    entries = [{"Package": "b-pkg", "Version": "1.0"}, {"Package": "a-pkg", "Version": "2.0"},
               {"Package": "a-pkg", "Version": "1.0"}]
    text = make_feed.format_packages(entries)
    assert [(e["Package"], e["Version"]) for e in make_feed.parse_packages(text)] == \
        [("a-pkg", "1.0"), ("a-pkg", "2.0"), ("b-pkg", "1.0")]
    assert "\n\nPackage: a-pkg\nVersion: 2.0\n" in text


def test_rejects_non_ipk(tmp_path):
    p = tmp_path / "zly.ipk"
    p.write_bytes(b"nie ar")
    with pytest.raises(make_feed.FeedError):
        make_feed.make_feed([str(p)], str(tmp_path / "o"))
    with pytest.raises(make_feed.FeedError):
        make_feed.make_feed([], str(tmp_path / "o"))


def test_repo_conf_file_matches_module():
    with open(os.path.join(PACKAGING, "plmaker-feed.conf"), "rb") as f:
        assert f.read().decode("ascii") == feed.conf_text()


# ---------------------------------------------------------------- feed.py (plik /etc/opkg/plmaker-feed.conf)

def test_install_and_remove_feed(e2root):
    os.makedirs(compat.path(feed.OPKG_DIR), exist_ok=True)
    other = compat.path("/etc/opkg/all-feed.conf")
    with open(other, "w") as f:
        f.write("src/gz openatv-all http://feeds2.mynonpublic.com/7.5/all\n")
    assert not feed.is_installed()
    assert feed.install_feed() is True
    p = compat.path(feed.CONF_PATH)
    with open(p, "rb") as f:
        assert f.read() == b"src/gz plmaker https://grabowski98.github.io/PLMaker/feed\n"
    if os.name == "posix":
        assert os.stat(p).st_mode & 0o777 == 0o644
    assert feed.is_installed()
    assert feed.install_feed() is False          # bez zmian
    assert not [n for n in os.listdir(compat.path(feed.OPKG_DIR)) if ".tmp." in n]
    assert feed.remove_feed() is True
    assert not os.path.exists(p)
    assert feed.remove_feed() is False
    assert os.path.isfile(other)                  # cudze feedy nietkniete


def test_apply_setting(e2root, monkeypatch):
    monkeypatch.setattr(feed, "FEED_PUBLISHED", True)
    os.makedirs(compat.path(feed.OPKG_DIR), exist_ok=True)
    assert feed.apply_setting(True) is True and feed.is_installed()
    assert feed.apply_setting(False) is True and not feed.is_installed()


def test_apply_setting_unpublished_writes_nothing(e2root):
    os.makedirs(compat.path(feed.OPKG_DIR), exist_ok=True)
    assert feed.FEED_PUBLISHED is False                 # GitHub Pages bez feedu (404)
    assert feed.apply_setting(True) is False and not os.path.exists(feed.conf_path())


def test_install_without_opkg_dir(e2root):
    with pytest.raises(feed.FeedError):
        feed.install_feed()
    assert not os.path.exists(compat.path(feed.CONF_PATH))


@pytest.mark.parametrize("url", ["http://grabowski98.github.io/PLMaker/feed", "https://x.pl/feed\nsrc/gz evil x",
                                 "https://x.pl/a b", "ftp://x", ""])
def test_conf_text_rejects_bad_url(url):
    with pytest.raises(feed.FeedError):
        feed.conf_text(url)


def test_conf_text_rejects_bad_name():
    with pytest.raises(feed.FeedError):
        feed.conf_text(name="a b")
    assert feed.conf_text("https://x.example/feed/") == "src/gz plmaker https://x.example/feed\n"
