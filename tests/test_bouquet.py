# -*- coding: utf-8 -*-
# Testy bouquet.py (grupa C). Dane wylacznie syntetyczne: host example.invalid, testuser/testpass.
from __future__ import annotations

import importlib.util
import os
import sys

import pytest

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if importlib.util.find_spec("PLMaker") is None:
    sys.path.insert(0, _SRC)

compat = pytest.importorskip("PLMaker.compat")
model = pytest.importorskip("PLMaker.model")
pytest.importorskip("PLMaker.log")
bouquet = pytest.importorskip("PLMaker.bouquet")

from PLMaker.model import BouquetPlan, Channel, Marker, ServiceRef  # noqa: E402

HOST = "example.invalid"
BASE = "http://example.invalid:8080"
POSIX = os.name == "posix"


def live(sid, name="PL TVN24 HD", clean="TVN24", user="testuser", pw="testpass", kind="live", ext="ts"):
    folder = {"live": "live", "vod": "movie", "episode": "series"}[kind]
    return Channel(name=name, stream_url="%s/%s/%s/%s/%s.%s" % (BASE, folder, user, pw, sid, ext),
                   stream_id=sid, source_kind=kind, clean_name=clean)


@pytest.fixture
def root(tmp_path):
    compat.set_root(str(tmp_path))
    etc = tmp_path / "etc" / "enigma2"
    etc.mkdir(parents=True)
    (tmp_path / "etc" / "epgimport").mkdir(parents=True)
    (etc / "bouquets.tv").write_text(
        '#NAME User - bouquets (TV)\n'
        '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.favourites.tv" ORDER BY bouquet\n',
        encoding="utf-8")
    (etc / "userbouquet.favourites.tv").write_text("#NAME Favourites (TV)\n", encoding="utf-8")
    try:
        yield tmp_path
    finally:
        compat.set_root("")


@pytest.fixture
def opts():
    return model.Options.defaults()


def _plans():
    sport = BouquetPlan(key="sport", title="PLMaker Sport", kind="live",
                        entries=[live(10, "PL EUROSPORT 1 RAW", "Eurosport 1"), live(11, "PL CANAL+ SPORT", "Canal+ Sport")])
    info = BouquetPlan(key="informacyjne", title="PLMaker Informacyjne", kind="live",
                       entries=[Marker("Wiadomosci"), live(12)])
    return [info, sport]


def _commit(plans, opts, keep_kinds=()):
    bouquet.assign_refs(plans, HOST, opts)
    st = bouquet.stage(plans, opts, keep_kinds=keep_kinds)
    return st, bouquet.commit(st, opts)


# ------------------------------------------------------------------ linie


def test_encode_url_and_safe_name():
    assert bouquet.encode_url("http://h:80/a%20b") == "http%3a//h%3a80/a%2520b"
    assert bouquet.encode_url("a\tb") == "a%09b"
    assert bouquet.safe_name(' TVN:24 "HD" • Polska\n ') == "TVN24 HD Polska"


def test_service_lines_format():
    ch = live(123, clean="TVN24: Biznes • HD")
    ch.ref = ServiceRef(5002, 0x7C, 1, 0x1234, bouquet.NS_LIVE)
    lines = bouquet.service_lines(ch)
    assert len(lines) == 2
    assert lines[0].startswith("#SERVICE 5002:0:1:7c:1:1234:504c0000:0:0:0:http%3a//example.invalid%3a8080/live/")
    assert lines[0].endswith(":TVN24 Biznes HD")
    assert lines[0].count(":") == 11   # 10 pol refa + URL + nazwa, w URL-u brak surowych ':'
    assert lines[1] == "#DESCRIPTION TVN24 Biznes HD"


def test_service_lines_without_ref_raises():
    with pytest.raises(model.BuildError):
        bouquet.service_lines(live(1))


def test_marker_lines():
    assert bouquet.marker_lines("Sport: PL", 10) == ["#SERVICE 1:64:a:0:0:0:0:0:0:0::Sport PL", "#DESCRIPTION Sport PL"]


def test_render_bouquet_no_timestamps_and_markers(opts):
    plans = _plans()
    bouquet.assign_refs(plans, HOST, opts)
    text = bouquet.render_bouquet(plans[0])
    assert text.startswith("#NAME PLMaker Informacyjne\n#SERVICE 1:64:1:0:0:0:0:0:0:0::Wiadomosci\n")
    assert text.endswith("\n") and not text.endswith("\n\n")
    assert bouquet.render_bouquet(plans[0]) == text
    assert bouquet.bouquet_filename(plans[0]) == "userbouquet.plmaker_live_informacyjne.tv"


# ------------------------------------------------------------------ refy


def test_make_ref_stable_and_kind_ns():
    a = bouquet.make_ref(live(123), 5002, HOST)
    b = bouquet.make_ref(live(123, name="inna nazwa"), 4097, HOST)
    assert (a.sid, a.tsid, a.onid, a.ns) == (b.sid, b.tsid, b.onid, b.ns)
    assert a.stype == 5002 and b.stype == 4097
    assert a.sid != 0 and a.tsid != 0 and a.onid != 0
    assert a.ns == bouquet.NS_LIVE
    assert bouquet.make_ref(live(123, kind="vod", ext="mkv"), 5002, HOST).ns == bouquet.NS_VOD
    assert bouquet.make_ref(live(123, kind="episode", ext="mp4"), 5002, HOST).ns == bouquet.NS_EPISODE
    z = bouquet.make_ref(live(0), 1, HOST)
    assert z.sid == 1 and z.tsid == 1
    import zlib
    assert a.onid == ((zlib.crc32(HOST.encode()) & 0xFFFF) or 1)


def test_stable_id_without_stream_id_ignores_password():
    c1 = Channel(name="X", stream_url="http://example.invalid/play.php?username=testuser&password=testpass&id=5")
    c2 = Channel(name="X", stream_url="http://example.invalid/play.php?username=testuser&password=nowehaslo&id=5")
    c3 = Channel(name="X", stream_url="http://example.invalid/play.php?username=testuser&password=testpass&id=6")
    assert bouquet.stable_id(c1, HOST) == bouquet.stable_id(c2, HOST)
    assert bouquet.stable_id(c1, HOST) != bouquet.stable_id(c3, HOST)


def test_custom_sid(opts):
    ch = live(5)
    ch.custom_sid = ":0:1:3E8:7D0:13E:820000:0:0:0:"
    r = bouquet.make_ref(ch, 5002, HOST, use_custom_sid=True)
    assert (r.sid, r.tsid, r.onid, r.ns) == (0x3E8, 0x7D0, 0x13E, 0x820000)
    ch.custom_sid = "bzdura"
    r2 = bouquet.make_ref(ch, 5002, HOST, use_custom_sid=True)
    assert r2.ns == bouquet.NS_LIVE


def test_assign_refs_collision_deterministic(opts):
    big = 5 + 65535 * 65535          # ten sam SID/TSID co stream_id 5
    def run(order):
        chans = {5: live(5, clean="A"), big: live(big, clean="B")}
        plan = BouquetPlan(key="x", title="X", kind="live", entries=[chans[i] for i in order])
        warns = bouquet.assign_refs([plan], HOST, opts)
        return chans[5].ref, chans[big].ref, warns
    a5, abig, w1 = run([5, big])
    b5, bbig, w2 = run([big, 5])
    assert a5 == b5 and abig == bbig
    assert (a5.sid, a5.tsid) != (abig.sid, abig.tsid)
    assert a5 == bouquet.make_ref(live(5), 5002, HOST)       # mniejszy stable_id zachowuje naturalny ref
    assert len(w1) == 1 and "TSID" in w1[0]
    assert "testpass" not in w1[0]


def test_assign_refs_same_url_same_ref(opts):
    a = live(77, clean="TVN")
    b = live(77, clean="TVN")      # kopia w Ulubionych
    plans = [BouquetPlan("ulubione", "U", "live", [a]), BouquetPlan("ogolne", "O", "live", [b])]
    assert bouquet.assign_refs(plans, HOST, opts) == []
    assert a.ref == b.ref


# ------------------------------------------------------------------ bouquets.tv


FOREIGN = '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.favourites.tv" ORDER BY bouquet'


def _ours(name):
    return '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "%s" ORDER BY bouquet' % name


def test_index_bottom_and_top():
    cur = "#NAME User - bouquets (TV)\r\n" + FOREIGN + "\r\n"
    out = bouquet.render_bouquets_index(cur, ["userbouquet.plmaker_live_a.tv"], "bottom")
    assert out.splitlines() == ["#NAME User - bouquets (TV)", FOREIGN, _ours("userbouquet.plmaker_live_a.tv")]
    out = bouquet.render_bouquets_index(cur, ["userbouquet.plmaker_live_a.tv"], "top")
    assert out.splitlines() == ["#NAME User - bouquets (TV)", _ours("userbouquet.plmaker_live_a.tv"), FOREIGN]
    assert bouquet.render_bouquets_index("", ["userbouquet.plmaker_live_a.tv"]).startswith("#NAME ")


def test_index_keeps_user_order_and_foreign():
    other = '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.dvb.tv" ORDER BY bouquet'
    cur = "\n".join(["#NAME User - bouquets (TV)", FOREIGN, _ours("userbouquet.plmaker_live_b.tv"),
                     _ours("userbouquet.plmaker_live_old.tv"), _ours("userbouquet.plmaker_live_a.tv"), other]) + "\n"
    out = bouquet.render_bouquets_index(cur, ["userbouquet.plmaker_live_a.tv", "userbouquet.plmaker_live_b.tv",
                                              "userbouquet.plmaker_live_new.tv"], "top")
    assert out.splitlines() == ["#NAME User - bouquets (TV)", FOREIGN,
                                _ours("userbouquet.plmaker_live_b.tv"), _ours("userbouquet.plmaker_live_a.tv"),
                                _ours("userbouquet.plmaker_live_new.tv"), other]
    gone = bouquet.render_bouquets_index(cur, [])
    assert "plmaker" not in gone and FOREIGN in gone and other in gone


# ------------------------------------------------------------------ stage / commit


def test_stage_commit_idempotent(root, opts):
    st, res = _commit(_plans(), opts)
    assert res.ok and res.changed and res.backup_dir
    etc = root / "etc" / "enigma2"
    f = etc / "userbouquet.plmaker_live_sport.tv"
    assert f.is_file()
    if POSIX:
        assert (f.stat().st_mode & 0o777) == 0o600
    idx = (etc / "bouquets.tv").read_text(encoding="utf-8")
    assert "userbouquet.favourites.tv" in idx and "userbouquet.plmaker_live_informacyjne.tv" in idx
    assert idx.index("plmaker_live_informacyjne") < idx.index("plmaker_live_sport")
    before = f.read_bytes()
    n_backups = len(bouquet.list_backups())
    st2, res2 = _commit(_plans(), opts)
    assert st2.changed is False and res2.ok and res2.changed is False
    assert res2.backup_dir == "" and res2.files_written == []
    assert len(bouquet.list_backups()) == n_backups
    assert f.read_bytes() == before


def test_removed_plan_deletes_file_and_preview(root, opts):
    _commit(_plans(), opts)
    plans = _plans()[:1]
    plans[0].entries.append(live(99, clean="Polsat News"))
    bouquet.assign_refs(plans, HOST, opts)
    st = bouquet.stage(plans, opts)
    pv = bouquet.preview(st)
    assert pv.removed_bouquets == ["PLMaker Sport"]
    assert pv.changed == {"PLMaker Informacyjne": {"added": ["Polsat News"], "removed": []}}
    text = repr(pv)
    assert "testpass" not in text and "http" not in text
    res = bouquet.commit(st, opts)
    assert res.ok
    etc = root / "etc" / "enigma2"
    assert not (etc / "userbouquet.plmaker_live_sport.tv").exists()
    assert "plmaker_live_sport" not in (etc / "bouquets.tv").read_text(encoding="utf-8")


def test_preview_new_bouquets(root, opts):
    plans = _plans()
    bouquet.assign_refs(plans, HOST, opts)
    pv = bouquet.preview(bouquet.stage(plans, opts))
    assert pv.added_bouquets == ["PLMaker Informacyjne", "PLMaker Sport"]
    assert pv.removed_bouquets == [] and pv.unchanged == []


def test_keep_kinds(root, opts):
    plans = _plans() + [BouquetPlan("vod_komedie", "PLMaker VOD - Komedie", "vod",
                                    [live(500, "Film", "Film (2020)", kind="vod", ext="mkv")])]
    _commit(plans, opts)
    etc = root / "etc" / "enigma2"
    vod = etc / "userbouquet.plmaker_vod_vod_komedie.tv"
    assert vod.is_file()
    st, res = _commit(_plans(), opts, keep_kinds=("vod",))
    assert res.ok and vod.is_file()
    assert "plmaker_vod_vod_komedie" in (etc / "bouquets.tv").read_text(encoding="utf-8")
    st, res = _commit(_plans(), opts)
    assert not vod.exists()


def test_del_files_removed(root, opts):
    etc = root / "etc" / "enigma2"
    (etc / "userbouquet.plmaker_live_stary.tv.del").write_text("#NAME x\n", encoding="utf-8")
    (etc / "userbouquet.obcy.tv.del").write_text("#NAME y\n", encoding="utf-8")
    _commit(_plans(), opts)
    assert not (etc / "userbouquet.plmaker_live_stary.tv.del").exists()
    assert (etc / "userbouquet.obcy.tv.del").exists()


def test_bad_key_raises(root, opts):
    with pytest.raises(model.BuildError):
        bouquet.stage([BouquetPlan("Zly Klucz", "X", "live", [])], opts)


def test_restore_backup(root, opts):
    _commit(_plans(), opts)
    etc = root / "etc" / "enigma2"
    epgdir = root / "etc" / "epgimport"
    (epgdir / "plmaker.iptvepg.channels.xml").write_text("<channels/>\n", encoding="utf-8")
    first = (etc / "userbouquet.plmaker_live_sport.tv").read_text(encoding="utf-8")
    plans = [BouquetPlan("dzieci", "PLMaker Dzieci", "live", [live(300, clean="MiniMini+")])]
    st, res = _commit(plans, opts)
    backup = res.backup_dir          # stan sprzed drugiej aktualizacji
    assert not (etc / "userbouquet.plmaker_live_sport.tv").exists()
    (epgdir / "plmaker.iptvepg.channels.xml").unlink()
    r = bouquet.restore_backup(backup)
    assert r.ok, r.error
    assert (etc / "userbouquet.plmaker_live_sport.tv").read_text(encoding="utf-8") == first
    assert not (etc / "userbouquet.plmaker_live_dzieci.tv").exists()
    assert (epgdir / "plmaker.iptvepg.channels.xml").exists()
    idx = (etc / "bouquets.tv").read_text(encoding="utf-8")
    assert "plmaker_live_sport" in idx and "plmaker_live_dzieci" not in idx and "favourites" in idx
    assert r.backup_dir and os.path.isdir(r.backup_dir)
    bad = bouquet.restore_backup(str(root))
    assert bad.ok is False and bad.error


def test_rotate_backups(root, opts):
    for _ in range(4):
        bouquet.backup_now("test")
    assert len(bouquet.list_backups()) == 4
    assert bouquet.rotate_backups(2) == 2
    left = bouquet.list_backups()
    assert len(left) == 2
    assert all(n >= 1 for _p, _t, n in left)


def test_commit_rotates_by_option(root, opts):
    opts.backups_keep = 1
    _commit(_plans(), opts)
    _commit([BouquetPlan("dzieci", "D", "live", [live(1)])], opts)
    assert len(bouquet.list_backups()) == 1


def test_remove_all(root, opts):
    _commit(_plans(), opts)
    res = bouquet.remove_all()
    assert res.ok and res.changed and res.backup_dir
    etc = root / "etc" / "enigma2"
    assert not list(etc.glob("userbouquet.plmaker_*"))
    idx = (etc / "bouquets.tv").read_text(encoding="utf-8")
    assert "plmaker" not in idx and "userbouquet.favourites.tv" in idx
    again = bouquet.remove_all()
    assert again.ok and again.changed is False


def test_reload_enigma_calls_compat(monkeypatch):
    calls = []
    monkeypatch.setattr(compat, "reload_bouquets", lambda: calls.append(1) or True)
    assert bouquet.reload_enigma() is True
    assert calls == [1]


def test_reload_enigma_with_fake_edvbdb(monkeypatch, request):
    if "fake_enigma" not in request.fixturenames:
        try:
            request.getfixturevalue("fake_enigma")
        except pytest.FixtureLookupError:
            pytest.skip("brak fixture fake_enigma (conftest grupy A)")
    enigma = sys.modules.get("enigma")
    db = enigma.eDVBDB.getInstance() if enigma is not None else None
    before = getattr(db, "reload_count", None)
    assert bouquet.reload_enigma() is True
    if before is not None:
        assert db.reload_count >= before


def test_files_have_no_secrets_outside_bouquets(root, opts):
    _commit(_plans(), opts)
    for p in (root / "etc" / "enigma2").glob("*"):
        if p.name.startswith("userbouquet.plmaker_"):
            continue
        if p.is_file():
            assert "testpass" not in p.read_text(encoding="utf-8", errors="replace")


# ------------------------------------------------------------------ poprawki po przegladach


def test_lone_surrogates_do_not_break_commit(root, opts):
    plans = [BouquetPlan("filmy", "PLMaker VOD - Filmy \ud83c", "vod",
                         [live(500, "PL Film \ud83d (2020)", "Film \ud83d (2020)", kind="vod", ext="mkv")])]
    st, res = _commit(plans, opts)
    assert res.ok, res.error
    text = (root / "etc" / "enigma2" / "userbouquet.plmaker_vod_filmy.tv").read_text(encoding="utf-8")
    assert "Film (2020)" in text and "#NAME PLMaker VOD - Filmy" in text


def test_percent_in_name_is_encoded_in_ref_only():
    ch = live(7, clean="100% Hits")
    ch.ref = ServiceRef(5002, 8, 1, 0x1234, bouquet.NS_LIVE)
    svc, desc = bouquet.service_lines(ch)
    assert svc.endswith(":100%25 Hits") and desc == "#DESCRIPTION 100% Hits"
    m_svc, m_desc = bouquet.marker_lines("PL | 100% FILM", 1)
    assert m_svc.endswith("::PL | 100%25 FILM") and m_desc.endswith("100% FILM")


def test_commit_rereads_bouquets_tv_changed_after_stage(root, opts):
    plans = _plans()
    bouquet.assign_refs(plans, HOST, opts)
    st = bouquet.stage(plans, opts)
    idx = root / "etc" / "enigma2" / "bouquets.tv"
    other = '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.bmx_nowy.tv" ORDER BY bouquet'
    idx.write_text(idx.read_text(encoding="utf-8") + other + "\n", encoding="utf-8")   # np. BMX w trakcie podgladu
    res = bouquet.commit(st, opts)
    assert res.ok
    text = idx.read_text(encoding="utf-8")
    assert other in text and "userbouquet.favourites.tv" in text and "plmaker_live_sport" in text


def test_unreadable_bouquets_tv_aborts(root, opts):
    idx = root / "etc" / "enigma2" / "bouquets.tv"
    idx.unlink()
    idx.mkdir()                                   # odczyt rzuca OSError inny niz "brak pliku"
    plans = _plans()
    bouquet.assign_refs(plans, HOST, opts)
    with pytest.raises(model.BuildError):
        bouquet.stage(plans, opts)
    assert not list((root / "etc" / "enigma2").glob("userbouquet.plmaker_*"))


def test_rotate_keeps_manual_backups(root, opts):
    manual = bouquet.backup_now("manual")
    for _ in range(3):
        bouquet.backup_now()
    bouquet.rotate_backups(1)
    left = [p for p, _t, _n in bouquet.list_backups()]
    assert manual in left and len(left) == 2


def test_new_bouquet_inserted_by_plan_order():
    cur = "\n".join(["#NAME User - bouquets (TV)", _ours("userbouquet.plmaker_live_a.tv"),
                     _ours("userbouquet.plmaker_live_c.tv"), _ours("userbouquet.plmaker_vod_x.tv")]) + "\n"
    out = bouquet.render_bouquets_index(cur, ["userbouquet.plmaker_live_a.tv", "userbouquet.plmaker_live_b.tv",
                                              "userbouquet.plmaker_live_c.tv", "userbouquet.plmaker_vod_x.tv"])
    names = [l.split('"')[1] for l in out.splitlines() if "FROM BOUQUET" in l]
    assert names == ["userbouquet.plmaker_live_a.tv", "userbouquet.plmaker_live_b.tv",
                     "userbouquet.plmaker_live_c.tv", "userbouquet.plmaker_vod_x.tv"]


def test_restore_syncs_epgimport_conf(root, opts):
    import pickle
    epgdir = root / "etc" / "epgimport"
    (epgdir / "plmaker.sources.xml").write_text(
        '<sources><sourcecat sourcecatname="PLMaker"><source type="gen_xmltv">'
        '<description>PLMaker - Polska (iptv-epg.org)</description><url>https://x.invalid/a.xml.gz</url>'
        '</source></sourcecat></sources>\n', encoding="utf-8")
    _commit(_plans(), opts)
    backup = bouquet.list_backups()[0][0]
    (epgdir / "plmaker.sources.xml").unlink()
    _commit([BouquetPlan("dzieci", "D", "live", [live(300)])], opts)
    conf = root / "etc" / "enigma2" / "epgimport.conf"
    conf.write_bytes(pickle.dumps({"sources": ["Inne zrodlo"]}, protocol=2))
    r = bouquet.restore_backup(backup)
    assert r.ok, r.error
    data = pickle.loads(conf.read_bytes())
    assert data["sources"] == ["Inne zrodlo", "PLMaker - Polska (iptv-epg.org)"]
