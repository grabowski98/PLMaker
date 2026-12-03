# -*- coding: utf-8 -*-
import os

from PLMaker import compat, keyfile, notify_ext


def test_keyfile_import_saves_and_removes(tmp_path, monkeypatch):
    p = tmp_path / "plmaker_klucze.txt"
    p.write_text("# komentarz\ntelegram_token = 123:abc\nha_token=xyz\ntmdb=k1\nnieznane=1\n", encoding="utf-8")
    saved = {}
    monkeypatch.setattr(keyfile, "PATHS", (str(p),))
    monkeypatch.setattr(compat, "path", lambda x: x)
    monkeypatch.setattr(notify_ext, "save_extras", saved.update)
    assert keyfile.import_files() == ["api_token", "telegram_token", "tmdb_api_key"]
    assert saved == {"telegram_token": "123:abc", "api_token": "xyz", "tmdb_api_key": "k1"}
    assert not os.path.exists(str(p))
    assert keyfile.save({"telegram_token": "", "obce": "x"}) == []


def test_prune_missing_history_and_favourites(tmp_path):
    from PLMaker import player
    st = player.PlayerStore(str(tmp_path / "player.json"))
    st.load()
    a = {"kind": player.KIND_VOD, "id": "1", "name": "Shrek"}
    b = {"kind": player.KIND_VOD, "id": "2", "name": "Znikniety"}
    st.data["resume"] = {player.item_key(a): a, player.item_key(b): b}
    st.data["recent"] = [a, b]
    st.data["favourites"] = [a, b]
    catalog = {"vod": [{"stream_id": 1, "name": "Shrek"}]}
    assert st.prune_missing(catalog) == 2
    assert list(st.data["resume"]) == [player.item_key(a)] and st.data["recent"] == [a]
    assert len(st.data["favourites"]) == 2 and st.is_missing(b) and not st.is_missing(a)
    assert st.prune_missing({}) == 0 and st.is_missing(b)
    # inna interpunkcja w katalogu to ten sam film; inny tytul pod tym samym numerem - juz nie
    c = {"kind": player.KIND_VOD, "id": "3", "name": "4K-PL - Gwiezdne wojny - Mandalorian i Grogu (2026)"}
    st.data["recent"] = [c]
    assert st.prune_missing({"vod": [{"stream_id": 3, "name": "4K-PL - Gwiezdne wojny: Mandalorian i Grogu (2026)"},
                                     {"stream_id": 1, "name": "Shrek"}]}) == 0
    assert st.prune_missing({"vod": [{"stream_id": 3, "name": "Zupelnie inny film"}]}) >= 1
    st.clear_list("favourites")
    assert st.data["favourites"] == [] and not st.is_missing(b)


def test_preload_modules_runs():
    from PLMaker import plugin
    plugin.preload_modules()


def test_watchdog_expired_message(monkeypatch):
    from PLMaker import settings, watchdog
    monkeypatch.setattr(settings, "load_state", lambda: {"account": {"exp_date": 1700000000}})
    assert "wygasło" in watchdog._account_expired()
    monkeypatch.setattr(settings, "load_state", lambda: {"account": {"exp_date": 4000000000}})
    assert watchdog._account_expired() == ""


def test_error_log_keeps_warnings_masked(tmp_path, monkeypatch):
    from PLMaker import log
    target = tmp_path / "errors.log"
    monkeypatch.setattr(compat, "ERROR_LOG_FILE", str(target))
    monkeypatch.setattr(compat, "path", lambda p: p if p == str(target) else str(tmp_path / "main.log"))
    logger = log.get_logger("test22")
    logger.info("zwykly wpis")
    logger.warning("blad http://h.example/live/user1/pass1/5.ts")
    text = target.read_text(encoding="utf-8")
    assert "blad" in text and "zwykly" not in text and "pass1" not in text
