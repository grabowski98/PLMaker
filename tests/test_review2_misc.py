# -*- coding: utf-8 -*-
# 2.0: przeglad kodu - updater, pobieranie, compat, instalator (GPL-2.0-or-later)
from __future__ import annotations

import os

import pytest

from PLMaker import compat, updater
from test_updater import ASSET, FakeGet, _info, _ipk_bytes, root  # noqa: F401 - fixture


def test_release_without_sha_is_refused(root, tmp_path):  # noqa: F811
    """Pakiet z GitHub bez sumy SHA-256 (wydanie bez SHA256SUMS) nie moze trafic do opkg."""
    data = _ipk_bytes(tmp_path)
    with pytest.raises(updater.UpdateError, match="Brak sumy"):
        updater.prepare_release(_info(sha="", expected=False), get=FakeGet({ASSET: data}))
    assert not os.path.exists(os.path.join(compat.path("/tmp"), ASSET))


def test_backup_tar_is_private(root, monkeypatch):  # noqa: F811
    """Kopia przed aktualizacja zawiera sources.json (login, haslo) - tylko 0600."""
    os.makedirs(compat.path("/etc/enigma2/plmaker"), exist_ok=True)
    with open(compat.path("/etc/enigma2/plmaker/sources.json"), "w") as f:
        f.write('{"password": "x"}')
    modes = []
    real_open = os.open

    def rec_open(p, flags, mode=0o777, *a, **kw):
        if str(p).endswith(".tar.gz"):
            modes.append(mode)
        return real_open(p, flags, mode, *a, **kw)
    monkeypatch.setattr(os, "open", rec_open)
    dest = updater.make_backup("9.1.0")
    assert os.path.isfile(dest)
    assert modes == [0o600]
    if os.name == "posix":
        assert (os.stat(dest).st_mode & 0o777) == 0o600
