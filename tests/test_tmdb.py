# -*- coding: utf-8 -*-
# Polskie opisy z TMDB (2.1.3).
from __future__ import annotations

import pytest

tmdb = pytest.importorskip("PLMaker.tmdb")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(tmdb, "_mem", {})
    monkeypatch.setattr(tmdb, "_loaded", False)
    monkeypatch.setattr(tmdb, "_cache_path", lambda: str(tmp_path / "tmdb_pl.json"))


def test_polish_overview_replaces_plot_and_is_cached():
    calls = []

    def get(url, key):
        calls.append((url, key))
        return {"overview": "Bliźniaczki June i Jennifer..."}

    a = tmdb.overview("movie", 123, key="k" * 32, get=get, now=1000)
    b = tmdb.overview("movie", 123, key="k" * 32, get=get, now=2000)
    assert a == b == "Bliźniaczki June i Jennifer..."
    assert len(calls) == 1 and "/movie/123?language=pl-PL" in calls[0][0]


def test_no_key_or_no_id_keeps_provider_plot(monkeypatch):
    monkeypatch.setattr(tmdb, "api_key", lambda: "")
    info = {"plot": "English plot", "tmdb_id": 5}
    assert tmdb.polish_plot(dict(info), "movie")["plot"] == "English plot"
    assert tmdb.overview("movie", 0, key="x") == ""


def test_error_or_missing_translation_keeps_english(monkeypatch):
    monkeypatch.setattr(tmdb, "api_key", lambda: "key")

    def boom(url, key):
        raise OSError("net")
    monkeypatch.setattr(tmdb, "_http_get", boom)
    assert tmdb.polish_plot({"plot": "EN", "tmdb_id": 7}, "tv")["plot"] == "EN"
    monkeypatch.setattr(tmdb, "_http_get", lambda url, key: {"overview": ""})
    assert tmdb.polish_plot({"plot": "EN", "tmdb_id": 8}, "tv")["plot"] == "EN"
