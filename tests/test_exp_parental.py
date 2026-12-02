# -*- coding: utf-8 -*-
# Copyright (C) 2026 Grabowski98
# EKSPERYMENTALNE: blokada rodzicielska (parental.py)
import json
import os

import pytest

from PLMaker import compat, parental, settings


@pytest.fixture(autouse=True)
def _clean(e2root, monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(parental, "_now", lambda: now[0])
    parental.relock()
    yield now
    parental.relock()


def test_pin_hashed_with_salt_never_plain():
    parental.set_pin("4821")
    raw = open(compat.path(settings.STATE_PATH), encoding="utf-8").read()
    assert "4821" not in raw
    d = json.loads(raw)["parental"]
    assert len(bytes.fromhex(d["salt"])) == 16
    assert d["hash"] == parental.hash_pin("4821", bytes.fromhex(d["salt"]), d["rounds"])
    first = d["hash"]
    parental.set_pin("4821")
    assert json.loads(open(compat.path(settings.STATE_PATH), encoding="utf-8").read())["parental"]["hash"] != first
    assert parental.has_pin()


@pytest.mark.parametrize("bad", ["123", "12345", "abcd", "12 4", "", None])
def test_invalid_pin_rejected(bad):
    with pytest.raises(ValueError):
        parental.set_pin(bad)


def test_unlock_and_expiry(_clean):
    now = _clean
    parental.set_pin("1234")
    assert parental.is_locked("userbouquet.plmaker_live_dorosli.tv")
    assert not parental.unlock("0000")
    assert parental.unlock("1234")
    assert not parental.is_locked("userbouquet.plmaker_live_dorosli.tv")
    now[0] += parental.UNLOCK_S + 1
    assert parental.is_locked("userbouquet.plmaker_live_dorosli.tv")
    assert parental.unlock("1234")
    parental.relock()                                            # czuwanie
    assert parental.is_locked("userbouquet.plmaker_live_dorosli.tv")


def test_lockout_after_five_wrong_pins(_clean):
    now = _clean
    parental.set_pin("1234")
    for i in range(4):
        ok, msg = parental.check_pin("9999")
        assert not ok and ("%d." % (4 - i)) in msg
    ok, msg = parental.check_pin("9999")
    assert not ok and "5 min" in msg
    assert parental.lockout_remaining() == 300
    assert not parental.unlock("1234")                           # poprawny PIN tez nie przechodzi
    now[0] += 299
    assert not parental.unlock("1234")
    now[0] += 2
    assert parental.lockout_remaining() == 0
    assert parental.unlock("1234")
    assert json.loads(open(compat.path(settings.STATE_PATH), encoding="utf-8").read())["parental"]["fails"] == 0


def test_is_locked_rules():
    assert not parental.is_locked("userbouquet.plmaker_live_dorosli.tv")    # bez PIN-u nic nie blokujemy
    parental.set_pin("1234")
    parental.set_options(bouquets=["userbouquet.plmaker_live_sport.tv"])
    assert parental.is_locked('1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.plmaker_live_sport.tv" ORDER BY bouquet')
    assert parental.is_locked("XXX Adult")                       # kategoria VOD Playera
    assert parental.is_locked("Dla dorosłych 18+")
    assert not parental.is_locked("userbouquet.plmaker_live_informacyjne.tv")
    assert not parental.is_locked("Filmy akcji")
    parental.set_options(lock_adult=False)
    assert not parental.is_locked("XXX Adult")
    parental.set_options(enabled=False)
    assert not parental.is_locked("userbouquet.plmaker_live_sport.tv")
    parental.clear_pin()
    parental.set_options(enabled=True)
    assert not parental.config()["enabled"]                      # bez PIN-u nie da sie wlaczyc


def test_render_blacklist_keeps_user_lines():
    ours_old = [parental.bouquet_ref("userbouquet.plmaker_live_stary.tv")]
    current = "1:0:19:1B1D:802:2:11A0000:0:0:0:\n" + ours_old[0] + "\n\n"
    new = [parental.bouquet_ref("userbouquet.plmaker_live_dorosli.tv")]
    text = parental.render_blacklist(current, new, ours_old)
    assert text.splitlines() == ["1:0:19:1B1D:802:2:11A0000:0:0:0:", new[0]]
    assert parental.render_blacklist(text, new, new) == text      # idempotentne
    assert parental.render_blacklist(text, [], new) == "1:0:19:1B1D:802:2:11A0000:0:0:0:\n"


def test_sync_blacklist_file_in_test_root(tmp_path):
    real = "/etc/enigma2/blacklist"
    real_before = os.path.exists(real) and open(real, "rb").read()
    p = str(tmp_path / "blacklist")
    with open(p, "w", encoding="utf-8") as f:
        f.write("1:0:19:1B1D:802:2:11A0000:0:0:0:\n")
    parental.set_pin("1234")
    files = ["userbouquet.plmaker_live_dorosli.tv", "userbouquet.plmaker_live_sport.tv", "userbouquet.favourites.tv"]
    assert parental.sync_enigma_blacklist(files, path=p) == "file"
    lines = open(p, encoding="utf-8").read().splitlines()
    assert lines == ["1:0:19:1B1D:802:2:11A0000:0:0:0:",
                     parental.bouquet_ref("userbouquet.plmaker_live_dorosli.tv")]
    parental.set_options(enabled=False)
    assert parental.sync_enigma_blacklist(files, path=p) == "own"
    assert open(p, encoding="utf-8").read().splitlines() == ["1:0:19:1B1D:802:2:11A0000:0:0:0:"]
    assert (os.path.exists(real) and open(real, "rb").read()) == real_before


def test_sync_blacklist_uses_enigma_api():
    class FakePC(object):
        def __init__(self):
            self.blacklist, self.saved = {}, 0

        def protectService(self, ref):
            self.blacklist[ref] = 1

        def unProtectService(self, ref):
            self.blacklist.pop(ref, None)

        def save(self):
            self.saved += 1

    pc = FakePC()
    parental.set_pin("1234")
    parental.set_options(bouquets=["userbouquet.plmaker_live_sport.tv"])
    files = ["userbouquet.plmaker_live_dorosli.tv", "userbouquet.plmaker_live_sport.tv"]
    assert parental.sync_enigma_blacklist(files, path="unused", pc=pc) == "enigma"
    assert sorted(pc.blacklist) == sorted(parental.bouquet_ref(f) for f in files)
    parental.set_options(bouquets=[])
    parental.sync_enigma_blacklist(files, path="unused", pc=pc)
    assert list(pc.blacklist) == [parental.bouquet_ref("userbouquet.plmaker_live_dorosli.tv")]
    assert pc.saved == 2


def test_enigma_api_expands_new_channels_of_locked_bouquet():
    """openATV: protectService pomija bukiet, ktory juz jest w blacklist, a usluge rozwija tylko wtedy -
    nowe kanaly bukietu po aktualizacji musza trafic do blacklisty (open() przebudowuje z pliku)."""
    f = "userbouquet.plmaker_live_dorosli.tv"
    ref = parental.bouquet_ref(f)
    content = {ref: ["A"]}

    class OpenAtvPC(object):
        def __init__(self):
            self.blacklist, self.file = {}, []

        def _expand(self, r):
            self.blacklist[r] = "bouquet"
            for s in content.get(r, []):
                self.blacklist[s] = "service"

        def protectService(self, r):
            if r not in self.blacklist:
                self._expand(r)

        def unProtectService(self, r):
            if r in self.blacklist:
                self.blacklist.pop(r)
                for s in content.get(r, []):
                    self.blacklist.pop(s, None)

        def save(self):
            self.file = [r for r, kind in self.blacklist.items() if kind == "bouquet"]

        def open(self):
            self.blacklist = {}
            for r in self.file:
                self._expand(r)

    pc = OpenAtvPC()
    parental.set_pin("1234")
    parental.set_options(bouquets=[f])
    assert parental.sync_enigma_blacklist([f], path="unused", pc=pc) == "enigma"
    assert "A" in pc.blacklist
    content[ref] = ["B"]                                       # aktualizacja: A zniknal, B doszedl
    parental.sync_enigma_blacklist([f], path="unused", pc=pc)
    assert "B" in pc.blacklist and "A" not in pc.blacklist


def test_require_pin_runs_on_ok_when_not_locked(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "Screens.InputBox", None)   # jak na PC: brak okna PIN-u
    called = []
    assert parental.require_pin(None, lambda: called.append(1)) is True
    parental.set_pin("1234")
    assert parental.unlock("1234")
    assert parental.require_pin(None, lambda: called.append(2)) is True
    parental.relock()
    cancelled = []
    assert parental.require_pin(None, lambda: called.append(3), lambda: cancelled.append(1)) is False
    assert called == [1, 2] and cancelled == [1]                 # PC bez InputBox: odmowa
