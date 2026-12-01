# -*- coding: utf-8 -*-
# Eksperymentalne: powiadomienia o nowych odcinkach (episodes_watch) - GPL-2.0-or-later
from __future__ import annotations

import os

import pytest

from PLMaker import episodes_watch as ew
from PLMaker import player as pdata

NOW = 1764500000
DAY = 86400


def _eps(n_s1, n_s2=0, sid=7):
    out = []
    i = 100
    for s, n in ((1, n_s1), (2, n_s2)):
        for e in range(1, n + 1):
            i += 1
            out.append({"kind": "episode", "id": i, "season": s, "episode": e, "title": "Odc %d" % e,
                        "ext": "mkv", "series_id": sid, "series_name": "Serial"})
    return out


class FakeClient(object):
    def __init__(self, data):
        self.data = data
        self.calls = []

    def get_series_info(self, sid, name="", force=False):
        self.calls.append((sid, force))
        if isinstance(self.data.get(sid), Exception):
            raise self.data[sid]
        return {"info": {}, "episodes": self.data.get(sid, [])}


FAVS = [{"kind": "series", "id": 7, "name": "Ranczo PL", "title_clean": "Ranczo"},
        {"kind": "vod", "id": 3, "name": "Film"}]


@pytest.fixture
def watch(e2root):
    return ew.EpisodesWatch(path=os.path.join(e2root, "ep.json"), clock=lambda: NOW)


def test_first_check_is_baseline(watch):
    c = FakeClient({7: _eps(10, 4)})
    assert watch.check(c, FAVS, NOW) == []
    assert c.calls == [(7, True)]                          # tylko seriale, swieze dane
    assert watch.data["series"]["7"]["count"] == 14 and not watch.new_items()


def test_new_episode_notice_and_list(watch):
    watch.check(FakeClient({7: _eps(10, 4)}), FAVS, NOW)
    notes = watch.check(FakeClient({7: _eps(10, 5)}), FAVS, NOW + DAY)
    assert notes == ["Nowy odcinek: Ranczo S02E05"]
    items = watch.new_items()
    assert len(items) == 1 and items[0]["season"] == 2 and items[0]["episode"] == 5
    assert items[0]["series_name"] == "Ranczo"
    row = ew.start_row(watch)
    assert row == {"key": "new_episodes", "label": "Nowe odcinki ›", "right": "1", "hint": ew.ROW_HINT}
    assert ew.row_items(watch)[0]["kind"] == "episode"
    raw = open(watch.path, encoding="utf-8").read()
    assert "http" not in raw


def test_many_new_collapsed(watch):
    watch.check(FakeClient({7: _eps(10)}), FAVS, NOW)
    notes = watch.check(FakeClient({7: _eps(10, 6)}), FAVS, NOW + DAY)
    assert notes == ["Nowe odcinki: Ranczo S02E01–S02E06 (6)"]
    assert len(watch.new_items()) == 6


def test_no_change_no_notice_and_daily_gate(watch):
    c = FakeClient({7: _eps(3)})
    watch.check(c, FAVS, NOW)
    assert not watch.due(NOW + 3600)
    assert watch.run_daily(c, FAVS, NOW + 3600) == [] and len(c.calls) == 1
    assert watch.run_daily(c, FAVS, NOW + DAY) == [] and len(c.calls) == 2


def test_watched_and_dismissed_hidden(watch, e2root):
    watch.check(FakeClient({7: _eps(2)}), FAVS, NOW)
    watch.check(FakeClient({7: _eps(4)}), FAVS, NOW + DAY)
    pdata.reset_store()
    store = pdata.PlayerStore(path=os.path.join(e2root, "player.json"))
    items = watch.new_items()
    store.mark_watched(items[0])
    assert len(watch.new_items(store)) == 1
    watch.dismiss(items[1])
    assert watch.new_items(store) == []
    assert ew.start_row(watch, store) is None


def test_failure_and_unfavourited(watch):
    watch.check(FakeClient({7: _eps(2)}), FAVS, NOW)
    assert watch.check(FakeClient({7: RuntimeError("siec")}), FAVS, NOW + DAY) == []
    assert "7" in watch.data["series"]                       # blad nie kasuje stanu
    watch.check(FakeClient({}), [], NOW + 2 * DAY)
    assert watch.data["series"] == {}


def test_persisted_reload(watch):
    watch.check(FakeClient({7: _eps(2)}), FAVS, NOW)
    watch.check(FakeClient({7: _eps(3)}), FAVS, NOW + DAY)
    w2 = ew.EpisodesWatch(path=watch.path)
    assert len(w2.new_items()) == 1 and w2.data["last_check"] == NOW + DAY


def test_diff_helper():
    assert ew.diff(None, _eps(3)) == []
    assert [e["episode"] for e in ew.diff([101, 102], _eps(3))] == [3]
