# -*- coding: utf-8 -*-
# PLMaker - ponowienie zapytan do panelu po HTTP 404 (1.1.1)
import pytest
from PLMaker import provider
from PLMaker.model import FetchError


def test_panel_call_retries_404(monkeypatch):
    monkeypatch.setattr(provider, "PANEL_RETRY_DELAYS_S", (0.0, 0.0, 0.0))
    calls = []

    def fn():
        calls.append(1)
        if len(calls) < 3:
            raise FetchError("Serwer nie ma takiego zasobu (HTTP 404).", "", 404)
        return b"{}"
    assert provider._panel_call(fn) == b"{}"
    assert len(calls) == 3


def test_panel_call_gives_up_and_skips_other_errors(monkeypatch):
    monkeypatch.setattr(provider, "PANEL_RETRY_DELAYS_S", (0.0,))
    with pytest.raises(FetchError):
        provider._panel_call(lambda: (_ for _ in ()).throw(FetchError("x", "", 404)))
    n = []

    def f401():
        n.append(1)
        raise FetchError("x", "", 401)
    with pytest.raises(FetchError):
        provider._panel_call(f401)
    assert len(n) == 1
