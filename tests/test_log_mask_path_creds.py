# -*- coding: utf-8 -*-
# Login i haslo w sciezce linku (http://host/USER/PASS, XUI /playlist/USER/PASS/m3u_plus) nie trafiaja
# do plmaker.log ani do wyswietlanego linku. Dane wylacznie syntetyczne.
from __future__ import annotations

import pytest

from PLMaker import compat, failover, log, provider, settings, webui
from PLMaker.model import SourceConfig

LINKS = ["http://h.example:8080/kowalski/Haselko",
         "http://h.example:8080/playlist/kowalski/Haselko/m3u_plus"]


@pytest.fixture(autouse=True)
def _clean_secrets():
    log.clear_secrets()
    yield
    log.clear_secrets()


@pytest.mark.parametrize("link", LINKS)
def test_mask_link_hides_path_credentials_without_registration(link):
    shown = log.mask_link(link)
    assert "kowalski" not in shown and "Haselko" not in shown
    assert shown == "http://h.example:8080/***"


def test_mask_hides_playlist_path_in_messages():
    text = log.mask("blad http://h.example:8080/playlist/kowalski/Haselko/m3u_plus")
    assert "kowalski" not in text and "Haselko" not in text
    assert "/playlist/u***/p***/m3u_plus" in text


@pytest.mark.parametrize("link", LINKS)
def test_save_source_does_not_log_path_credentials(tmp_path, link):
    prev = compat.get_root()
    compat.set_root(str(tmp_path))
    try:
        ok, _msg = webui.save_source_from_form({"link": link})
        assert ok
        settings.save_source(SourceConfig(link=link))
        failover.save_backup_source(SourceConfig(link=link))
        log.get_logger("PLMaker.test").error("blad pobierania %s", link)
        log.flush()
        with open(log.log_path(), encoding="utf-8") as fh:
            content = fh.read()
    finally:
        compat.set_root(prev)
    assert "Zapisano zrodlo" in content
    assert "kowalski" not in content and "Haselko" not in content


@pytest.mark.parametrize("link", LINKS)
def test_load_source_registers_path_credentials(tmp_path, link):
    prev = compat.get_root()
    compat.set_root(str(tmp_path))
    try:
        settings.save_source(SourceConfig(link=link))
        log.clear_secrets()
        settings.load_source()
        assert log.mask("kowalski Haselko") == "*** ***"
        log.clear_secrets()
        failover.save_backup_source(SourceConfig(link=link))
        log.clear_secrets()
        failover.load_backup_source()
        assert log.mask("kowalski Haselko") == "*** ***"
    finally:
        compat.set_root(prev)


def test_detect_source_registers_xui_playlist_credentials():
    info = provider.detect_source(LINKS[1])
    assert info.kind == "m3u_url"
    assert log.mask("kowalski Haselko") == "*** ***"


@pytest.mark.parametrize("link", ["http://h.example/lists/polska.m3u", "http://h.example/playlist.m3u",
                                  "http://h.example/a/b/c/kanaly.m3u"])
def test_plain_m3u_paths_stay_visible(link):
    assert log.link_path_credentials(link) == []
    assert log.mask_link(link) == link


def test_technical_tokens_not_registered():
    provider.detect_source("http://h.example:8080/playlist/kowalski/Haselko/m3u_plus")
    assert log.mask("m3u_plus") == "m3u_plus"
    assert "m3u_plus" not in log.link_path_credentials(
        "http://h.example:8080/playlist/kowalski/Haselko/m3u_plus")
