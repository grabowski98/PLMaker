# -*- coding: utf-8 -*-
# Testy worker.py (grupa D).
# Czesc 1: orkiestracja run_pipeline/Worker/GuiBridge na atrapach provider/cleaner/bouquet/epg/picons
#          (niezalezna od szczegolow implementacji innych grup).
# Czesc 2: testy integracyjne na prawdziwych modulach (M3U z pliku, Xtream na fake_http z conftest);
#          pomijane, gdy brak modulow/fixture'ow.
# Dane wylacznie syntetyczne: host example.invalid, user testuser, haslo testpass.
import copy
import importlib.util
import json
import os
import sys
import threading
import types

import pytest

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if importlib.util.find_spec("PLMaker") is None:
    sys.path.insert(0, _SRC)

compat = pytest.importorskip("PLMaker.compat")
model = pytest.importorskip("PLMaker.model")
log = pytest.importorskip("PLMaker.log")
worker = pytest.importorskip("PLMaker.worker")

from PLMaker.model import (AccountInfo, BouquetPlan, BuildResult, BusyError, Category, Channel,  # noqa: E402
                           FetchError, KIND_EPISODE, KIND_LIVE, KIND_VOD, Options, PreviewDiff,
                           SeriesInfo, ServiceRef, SourceConfig, SourceInfo)

HOST = "example.invalid"
USER, PASS = "testuser", "testpass"
LINK = "http://%s:8080/get.php?username=%s&password=%s&type=m3u_plus" % (HOST, USER, PASS)


# ------------------------------------------------------------------ fixture'y

@pytest.fixture
def root(tmp_path, monkeypatch):
    compat.set_root(str(tmp_path))
    for d in ("etc/enigma2/plmaker", "etc/epgimport", "media/hdd/picon"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    (tmp_path / "etc" / "enigma2" / "bouquets.tv").write_text(
        '#NAME User - bouquets (TV)\n#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.favourites.tv" '
        'ORDER BY bouquet\n', encoding="utf-8")
    monkeypatch.setattr(compat, "IS_ENIGMA", False, raising=False)
    monkeypatch.setattr(compat, "SYNC_THREADS", True, raising=False)
    yield tmp_path
    compat.set_root("")


def _live_channels(n=3):
    out = []
    for i in range(1, n + 1):
        out.append(Channel(name="PL KANAL %d HD" % i, stream_id=i, source_kind=KIND_LIVE,
                           stream_url="http://%s:8080/live/%s/%s/%d.ts" % (HOST, USER, PASS, i),
                           group="PL| OGOLNE", order=i))
    return out


class FakeClient(object):
    def __init__(self, rec):
        self.rec = rec

    def account_info(self):
        return AccountInfo(auth=True, status="Active", exp_date=1900000000, max_connections=1, active_cons=0)

    def vod_categories(self):
        if self.rec.vod_error:
            raise FetchError("HTTP 500", status=500)
        return [Category("10", "PL| FILMY LEKTOR", "vod"), Category("11", "EN MOVIES", "vod"),
                Category("12", "PL XXX", "vod")]

    def series_categories(self):
        return [Category("20", "PL| SERIALE", "series")]


class Recorder(object):
    """Atrapy funkcji innych modulow + zapis wywolan."""

    def __init__(self):
        self.vod_error = False
        self.live_error = None
        self.cancel_in_live = None
        self.block_live = None
        self.series_results = None
        self.commits = 0
        self.epg_sources_selected = True
        self.stage_keep = None
        self.vod_cats = None
        self.reloads = 0
        self.epg_imports = 0
        self.epg_enabled = []


@pytest.fixture
def fakes(root, monkeypatch):
    rec = Recorder()
    P, C, B, E, PI = worker.provider, worker.cleaner, worker.bouquet, worker.epg, worker.picons

    def detect_source(link, username="", password=""):
        return SourceInfo(kind="xtream", base_url="http://%s:8080" % HOST, host=HOST,
                          username=username or USER, password=password or PASS)

    def fetch_live(source, http, cancel=None, progress=None):
        if rec.block_live is not None:
            rec.block_live.wait(5)
        if rec.cancel_in_live is not None:
            rec.cancel_in_live.set()
        if rec.live_error is not None:
            raise rec.live_error
        return _live_channels()

    def fetch_vod(client, categories, cancel=None, progress=None):
        rec.vod_cats = [c.category_id for c in categories]
        for i, c in enumerate(categories):
            yield Channel(name="PL Film %d (2020)" % i, stream_id=1000 + i, source_kind=KIND_VOD,
                          stream_url="http://%s:8080/movie/%s/%s/%d.mkv" % (HOST, USER, PASS, 1000 + i),
                          group=c.name, group_id=c.category_id, container_ext="mkv")

    def fetch_series_catalog(client, categories, cancel=None):
        return [SeriesInfo(1, "Serial Jeden", group="PL| SERIALE", group_id="20"),
                SeriesInfo(2, "Serial Dwa", group="PL| SERIALE", group_id="20")]

    def fetch_series_episodes(client, series, cache, threads=4, pause_ms=250, cancel=None, progress=None):
        if rec.series_results is not None:
            for item in rec.series_results(series):
                yield item
            return
        for s in series:
            yield s, [Channel(name="Odc 1", stream_id=5000 + s.series_id, source_kind=KIND_EPISODE,
                              stream_url="http://%s:8080/series/%s/%s/%d.mp4" % (HOST, USER, PASS, 5000 + s.series_id),
                              series_id=s.series_id, series_name=s.name, season=1, episode=1)]

    monkeypatch.setattr(P, "detect_source", detect_source)
    monkeypatch.setattr(P, "HttpClient", lambda options, cancel=None: object())
    monkeypatch.setattr(P, "XtreamClient", lambda source, http: FakeClient(rec))
    monkeypatch.setattr(P, "fetch_live", fetch_live)
    monkeypatch.setattr(P, "fetch_vod", fetch_vod)
    monkeypatch.setattr(P, "fetch_series_catalog", fetch_series_catalog)
    monkeypatch.setattr(P, "fetch_series_episodes", fetch_series_episodes)

    def process_live(channels, options, aliases, overrides=None):
        chans = list(channels)
        for c in chans:
            c.clean_name = c.name.replace("PL ", "").replace(" HD", "").title()
        plan = BouquetPlan("ogolne", "PLMaker Ogolne", "live", entries=chans, service_type=4097)
        return types.SimpleNamespace(plans=[plan], kept=chans, duplicates=[],
                                     stats={"live_in": len(chans), "live_kept": len(chans)})

    def process_vod(items, options):
        by = {}
        for ch in items:
            ch.clean_name = ch.name.replace("PL ", "")
            by.setdefault(ch.group_id, []).append(ch)
        return [BouquetPlan("vod_" + k, "PLMaker VOD - " + v[0].group, "vod", entries=v) for k, v in sorted(by.items())]

    def build_series_plans(results, options):
        entries = []
        for info, eps in results:
            entries.append(model.Marker(info.name))
            for e in eps:
                e.clean_name = "%s S%02dE%02d" % (info.name, e.season, e.episode)
                entries.append(e)
        return [BouquetPlan("series_pl", "PLMaker Seriale - PL", "series", entries=entries)] if entries else []

    def is_pl_category(name):
        return "PL" in name.upper().replace("|", " ").split()

    def is_adult(name, group=""):
        return "XXX" in (name + group).upper()

    monkeypatch.setattr(C, "load_aliases", lambda path=None: types.SimpleNamespace(lookup=lambda k: None))
    monkeypatch.setattr(C, "process_live", process_live)
    monkeypatch.setattr(C, "process_vod", process_vod)
    monkeypatch.setattr(C, "select_series", lambda series, options: list(series))
    monkeypatch.setattr(C, "build_series_plans", build_series_plans)
    monkeypatch.setattr(C, "is_pl_category", is_pl_category)
    monkeypatch.setattr(C, "is_adult", is_adult)

    def assign_refs(plans, source_host, options):
        for p in plans:
            for e in p.entries:
                if isinstance(e, Channel):
                    e.ref = ServiceRef(p.service_type, (e.stream_id or 1) % 65535 + 1, 1, 0x1234, 0x504C0000)
        return []

    def _render(plan):
        lines = ["#NAME %s" % plan.title]
        for e in plan.entries:
            if isinstance(e, Channel):
                lines.append("#SERVICE %s:%s:%s" % (e.ref.base(), e.stream_url.replace(":", "%3a"), e.clean_name))
            else:
                lines.append("#SERVICE 1:64:0:0:0:0:0:0:0:0::%s" % e.text)
        return "\n".join(lines) + "\n"

    def stage(plans, options, keep_kinds=()):
        rec.stage_keep = tuple(keep_kinds)
        files = {}
        for p in plans:
            files[compat.path("/etc/enigma2/userbouquet.plmaker_%s_%s.tv" % (p.kind, p.key))] = _render(p)
        changed = any(compat.read_text(k, None) != v for k, v in files.items())
        return types.SimpleNamespace(files=files, remove=[], index_content="", changed=changed)

    def preview(staged):
        return PreviewDiff(added_bouquets=sorted(os.path.basename(k) for k in staged.files), removed_bouquets=[],
                           changed={}, unchanged=[])

    def commit(staged, options):
        rec.commits += 1
        written = [k for k, v in sorted(staged.files.items()) if compat.atomic_write_text(k, v, 0o600)]
        return BuildResult(ok=True, files_written=written, changed=bool(written))

    def reload_enigma():
        rec.reloads += 1
        return True

    monkeypatch.setattr(B, "assign_refs", assign_refs)
    monkeypatch.setattr(B, "stage", stage)
    monkeypatch.setattr(B, "preview", preview)
    monkeypatch.setattr(B, "commit", commit)
    monkeypatch.setattr(B, "reload_enigma", reload_enigma)

    src = types.SimpleNamespace(key="iptvepg", description="PLMaker - Polska (iptv-epg.org)",
                                url="https://%s/epg.xml.gz" % HOST, alias_field="epg_id", offset="+0000")

    def map_channels(channels, aliases, options, indexes):
        n = 0
        for c in channels:
            if c.name in indexes.get("iptvepg", {}):
                c.epg_ids["iptvepg"] = indexes["iptvepg"][c.name]
                n += 1
        return {"iptvepg": n}

    def write_files(channels, options, source):
        p = compat.path("/etc/epgimport/plmaker.iptvepg.channels.xml")
        body = "".join('<channel id="%s">%s</channel>\n' % (c.epg_ids["iptvepg"], c.ref.epg_ref())
                       for c in channels if c.epg_ids)
        return [p] if compat.atomic_write_text(p, "<channels>\n%s</channels>\n" % body, 0o644) else []

    def trigger_import():
        rec.epg_imports += 1
        return True

    monkeypatch.setattr(E, "EPG_SOURCES", [src])
    monkeypatch.setattr(E, "active_sources", lambda options, source=None: [src], raising=False)
    monkeypatch.setattr(E, "build_xmltv_index",
                        lambda url, http, cache, cancel=None: {"PL KANAL 1 HD": "Kanal1.pl"})
    monkeypatch.setattr(E, "map_channels", map_channels)
    monkeypatch.setattr(E, "write_files", write_files)
    monkeypatch.setattr(E, "enable_in_epgimport", lambda d: rec.epg_enabled.append(list(d)) or True)
    monkeypatch.setattr(E, "remove_files", lambda: [])
    monkeypatch.setattr(E, "trigger_import", trigger_import)
    monkeypatch.setattr(E, "has_enabled_sources", lambda: rec.epg_sources_selected)
    monkeypatch.setattr(E, "pending_changes", lambda channels, options, source: False)
    monkeypatch.setattr(PI, "plan", lambda channels, aliases, options: [])
    monkeypatch.setattr(PI, "download", lambda *a, **k: {"new": 0, "copied": 0, "failed": 0, "skipped": 0})
    return rec


@pytest.fixture
def opts():
    o = Options.defaults()
    o.vod_enabled = True
    o.series_enabled = True
    o.picons_enabled = False
    o.epg_schedule = "after_update"      # testy importu EPG po aktualizacji (1.1.2: domyslnie "daily")
    return o


def _req(opts, mode="manual", apply=True):
    return worker.UpdateRequest(mode=mode, options=opts, source=SourceConfig(link=LINK), apply=apply)


def _our_files(root):
    etc = os.path.join(str(root), "etc", "enigma2")
    out = {}
    for f in sorted(os.listdir(etc)):
        if f.startswith("userbouquet.") or f == "bouquets.tv":
            with open(os.path.join(etc, f), encoding="utf-8") as fh:
                out[f] = fh.read()
    return out


def _all_files(root):
    for dirpath, _dirs, files in os.walk(str(root)):
        for f in files:
            yield os.path.join(dirpath, f)


# ------------------------------------------------------------------ czesc 1: orkiestracja

def test_pipeline_xtream_ok(fakes, opts, root):
    stages = []
    res, staged = worker.run_pipeline(_req(opts), stages.append, threading.Event())
    assert res.ok, res.error
    assert staged is not None and res.changed
    assert res.stats["live_kept"] == 3
    assert res.stats["vod_kept"] == 1                          # tylko kategoria PL (EN i XXX odfiltrowane)
    assert fakes.vod_cats == ["10"]
    assert res.stats["series_ok"] == 2 and res.stats["series_failed"] == 0
    assert res.stats["episodes_kept"] == 2
    assert res.stats["epg_mapped"] == 1
    for k in worker.STAT_KEYS:
        assert k in res.stats
    kinds = dict((p.kind, p.service_type) for p in res.plans)
    assert kinds == {"live": opts.service_type_live, "vod": opts.service_type_vod,
                     "series": opts.service_type_series}
    files = _our_files(root)
    assert "userbouquet.plmaker_live_ogolne.tv" in files
    assert "userbouquet.plmaker_vod_vod_10.tv" in files
    assert "userbouquet.plmaker_series_series_pl.tv" in files
    assert fakes.commits == 1 and fakes.stage_keep == ()
    assert fakes.epg_enabled == [["PLMaker - Polska (iptv-epg.org)"]]
    seen = [p.stage for p in stages]
    for st in seen:
        assert st in worker.STAGES
    assert seen[0] == "detect" and seen[-1] == "done"
    assert seen.index("live") < seen.index("vod") < seen.index("series") < seen.index("stage") < seen.index("commit")
    state = json.loads((root / "etc" / "enigma2" / "plmaker" / "state.json").read_text(encoding="utf-8"))
    assert state["last_ok"] is True and state["stats"]["live_kept"] == 3
    assert state["account"]["status"] == "Active"
    assert "userbouquet.plmaker_live_ogolne.tv" in state["files"]
    if os.name == "posix":
        assert (os.stat(str(root / "etc" / "enigma2" / "plmaker" / "state.json")).st_mode & 0o777) == 0o600


def test_pipeline_idempotent(fakes, opts, root):
    res1, _ = worker.run_pipeline(_req(opts), lambda p: None, threading.Event())
    before = _our_files(root)
    res2, _ = worker.run_pipeline(_req(opts), lambda p: None, threading.Event())
    assert res1.ok and res2.ok
    assert res2.changed is False and res2.files_written == []
    assert _our_files(root) == before


def test_live_error_is_critical_and_writes_nothing(fakes, opts, root):
    before = _our_files(root)
    fakes.live_error = FetchError("Timeout http://%s:8080/live/%s/%s/1.ts" % (HOST, USER, PASS))
    log.register_secret(PASS)
    res, staged = worker.run_pipeline(_req(opts), lambda p: None, threading.Event())
    assert res.ok is False and staged is None
    assert res.error and PASS not in res.error
    assert fakes.commits == 0
    assert _our_files(root) == before
    state = json.loads((root / "etc" / "enigma2" / "plmaker" / "state.json").read_text(encoding="utf-8"))
    assert state["last_ok"] is False and PASS not in json.dumps(state)


def test_auth_error_message_in_polish(fakes, opts, root, monkeypatch):
    def bad_client(source, http):
        c = FakeClient(fakes)
        c.account_info = lambda: (_ for _ in ()).throw(model.AuthError("konto wygaslo"))
        return c
    monkeypatch.setattr(worker.provider, "XtreamClient", bad_client)
    res, _ = worker.run_pipeline(_req(opts), lambda p: None, threading.Event())
    assert not res.ok and res.error.startswith("Błąd logowania")             # 1.1: polskie znaki w UI
    assert fakes.commits == 0


def test_empty_link_is_source_error(fakes, opts, root):
    req = worker.UpdateRequest(mode="manual", options=opts, source=SourceConfig(link="  "))
    res, _ = worker.run_pipeline(req, lambda p: None, threading.Event())
    assert not res.ok and "link" in res.error.lower()


def test_one_series_failure_does_not_break_update(fakes, opts, root):
    def results(series):
        yield series[0], [Channel(name="Odc", stream_id=7001, source_kind=KIND_EPISODE, season=1, episode=1,
                                  stream_url="http://%s/series/%s/%s/7001.mp4" % (HOST, USER, PASS))]
        yield series[1], FetchError("HTTP 500")
    fakes.series_results = results
    res, _ = worker.run_pipeline(_req(opts), lambda p: None, threading.Event())
    assert res.ok, res.error
    assert res.stats["series_failed"] == 1 and res.stats["series_ok"] == 1
    assert any("Serial Dwa" in w for w in res.warnings)
    assert fakes.stage_keep == ()


def test_all_series_failed_keeps_old_series(fakes, opts, root):
    fakes.series_results = lambda series: ((s, FetchError("HTTP 500")) for s in series)
    res, _ = worker.run_pipeline(_req(opts), lambda p: None, threading.Event())
    assert res.ok
    assert res.stats["series_failed"] == 2
    assert fakes.stage_keep == ("series",)
    assert not [p for p in res.plans if p.kind == "series"]


def test_vod_failure_keeps_old_vod(fakes, opts, root):
    fakes.vod_error = True
    res, _ = worker.run_pipeline(_req(opts), lambda p: None, threading.Event())
    assert res.ok
    assert fakes.stage_keep == ("vod",)
    assert any("VOD" in w for w in res.warnings)
    assert "userbouquet.plmaker_live_ogolne.tv" in _our_files(root)


def test_empty_vod_categories_from_provider_keeps_old_vod(fakes, opts, root, monkeypatch):
    monkeypatch.setattr(FakeClient, "vod_categories", lambda self: [])
    res, _ = worker.run_pipeline(_req(opts), lambda p: None, threading.Event())
    assert res.ok, res.error
    assert "vod" in fakes.stage_keep
    assert any("VOD" in w for w in res.warnings)


def test_empty_vod_streams_from_provider_keeps_old_vod(fakes, opts, root, monkeypatch):
    monkeypatch.setattr(worker.provider, "fetch_vod", lambda client, cats, cancel=None, progress=None: iter(()))
    res, _ = worker.run_pipeline(_req(opts), lambda p: None, threading.Event())
    assert res.ok and "vod" in fakes.stage_keep


def test_series_without_episodes_keeps_old_series(fakes, opts, root):
    fakes.series_results = lambda series: ((s, []) for s in series)     # panel zwraca {} / episodes=[]
    res, _ = worker.run_pipeline(_req(opts), lambda p: None, threading.Event())
    assert res.ok and "series" in fakes.stage_keep
    assert not [p for p in res.plans if p.kind == "series"]


def test_vod_filtered_out_by_user_removes_vod(fakes, opts, root):
    opts.vod_categories = ["999"]                                       # filtr uzytkownika, nie awaria
    res, _ = worker.run_pipeline(_req(opts), lambda p: None, threading.Event())
    assert res.ok and "vod" not in fakes.stage_keep


def test_auto_update_rejects_truncated_live_list(fakes, opts, root):
    state = root / "etc" / "enigma2" / "plmaker" / "state.json"
    state.write_text(json.dumps({"stats": {"live_in": 900}}), encoding="utf-8")
    res, staged = worker.run_pipeline(_req(opts, mode="auto"), lambda p: None, threading.Event())
    assert not res.ok and staged is None and fakes.commits == 0
    assert "3 z ok. 900" in res.error
    res2, _ = worker.run_pipeline(_req(opts, mode="manual"), lambda p: None, threading.Event())
    assert res2.ok                                                      # recznie - uzytkownik widzi wynik


def test_shrink_check_skips_stats_of_other_provider(root):
    from PLMaker import settings
    state = root / "etc" / "enigma2" / "plmaker" / "state.json"
    fp_a = settings.provider_fingerprint("http://hosta.invalid:8080/get.php")
    state.write_text(json.dumps({"stats": {"live_in": 14000}, "stats_provider": fp_a}), encoding="utf-8")
    live = _live_channels(3)
    other = worker.UpdateRequest(mode="auto", options=Options.defaults(),
                                 source=SourceConfig(link="http://hostb.invalid:8080/get.php"))
    worker._check_shrink(other, live)                                   # inny dostawca - bez bledu
    same = worker.UpdateRequest(mode="auto", options=Options.defaults(),
                                source=SourceConfig(link="http://hosta.invalid:8080/get.php"))
    with pytest.raises(worker.ParseError):
        worker._check_shrink(same, live)
    state.write_text(json.dumps({"stats": {"live_in": 14000}}), encoding="utf-8")   # stan sprzed poprawki
    with pytest.raises(worker.ParseError):
        worker._check_shrink(same, live)


def test_auto_update_after_provider_change_not_blocked(fakes, opts, root):
    from PLMaker import settings
    state = root / "etc" / "enigma2" / "plmaker" / "state.json"
    settings.save_source(SourceConfig(link="http://olddostawca.invalid:8080/get.php"))
    state.write_text(json.dumps({"stats": {"live_in": 900}}), encoding="utf-8")
    settings.save_source(SourceConfig(link=LINK))                       # zmiana dostawcy
    res, _ = worker.run_pipeline(_req(opts, mode="auto"), lambda p: None, threading.Event())
    assert res.ok, res.error
    saved = json.loads(state.read_text(encoding="utf-8"))
    assert saved["stats_provider"] == settings.provider_fingerprint(LINK)


def test_run_exclusive_blocks_update(fakes, opts, root):
    w = worker.Worker()
    seen = []

    def op():
        with pytest.raises(model.BusyError):
            w.start(_req(opts), None, None)
        return "ok"

    w.run_exclusive(op, on_done=seen.append)
    assert seen == ["ok"] and not w.is_running()


def test_cancel_during_live_writes_nothing(fakes, opts, root):
    before = _our_files(root)
    cancel = threading.Event()
    fakes.cancel_in_live = cancel
    res, staged = worker.run_pipeline(_req(opts), lambda p: None, cancel)
    assert res.ok is False and res.error == "Przerwano"
    assert staged is None and fakes.commits == 0
    assert _our_files(root) == before


def test_worker_busy(fakes, opts, root, monkeypatch):
    monkeypatch.setattr(compat, "SYNC_THREADS", False, raising=False)
    gate = threading.Event()
    fakes.block_live = gate
    done = threading.Event()
    results = []
    w = worker.Worker()

    def on_done(res):
        results.append(res)
        done.set()

    w.start(_req(opts), lambda p: None, on_done)
    try:
        assert w.is_running()
        with pytest.raises(BusyError):
            w.start(_req(opts), lambda p: None, on_done)
    finally:
        gate.set()
    assert done.wait(10)
    assert results[0].ok and not w.is_running()


def test_worker_cancel_sets_event(fakes, opts, root, monkeypatch):
    monkeypatch.setattr(compat, "SYNC_THREADS", False, raising=False)
    gate = threading.Event()
    fakes.block_live = gate
    done = threading.Event()
    results = []
    w = worker.Worker()
    w.start(_req(opts), lambda p: None, lambda r: (results.append(r), done.set()))
    w.cancel()
    gate.set()
    assert done.wait(10)
    assert results[0].ok is False and results[0].error == "Przerwano"
    assert fakes.commits == 0


def test_preview_then_apply_staged(fakes, opts, root):
    w = worker.Worker()
    out = []
    w.start(_req(opts, mode="preview", apply=False), lambda p: None, out.append)
    assert len(out) == 1 and out[0].ok
    assert isinstance(out[0].preview, PreviewDiff) and out[0].preview.added_bouquets
    assert fakes.commits == 0 and fakes.reloads == 0
    assert "userbouquet.plmaker_live_ogolne.tv" not in _our_files(root)
    assert w.has_staged()
    w.apply_staged(lambda p: None, out.append)
    assert len(out) == 2 and out[1].ok, out[1].error
    assert fakes.commits == 1 and fakes.reloads == 1 and fakes.epg_imports == 1
    assert "userbouquet.plmaker_live_ogolne.tv" in _our_files(root)
    assert not w.has_staged()
    w.apply_staged(lambda p: None, out.append)                 # nic do zatwierdzenia
    assert out[2].ok is False and out[2].error


def test_manual_update_reloads_and_imports_epg(fakes, opts, root):
    w = worker.Worker()
    out = []
    w.start(_req(opts), lambda p: None, out.append)
    assert out[0].ok and fakes.reloads == 1 and fakes.epg_imports == 1
    w.start(_req(opts), lambda p: None, out.append)            # bez zmian -> bez przeladowania
    assert out[1].ok and out[1].changed is False and fakes.reloads == 1


@pytest.mark.parametrize("schedule", ["daily", "epgimport"])
def test_epg_import_after_update_only_for_new_channels(fakes, opts, root, monkeypatch, schedule):
    # BACKLOG 4: przy "codziennie" nowe kanaly w channels.xml dostaja program TV od razu, nie o 05:00
    opts.epg_schedule = schedule
    w = worker.Worker()
    out = []
    w.start(_req(opts), lambda p: None, out.append)
    assert out[0].ok and out[0].stats["epg_new_refs"] == 1 and fakes.epg_imports == 1
    w.start(_req(opts), lambda p: None, out.append)            # bez zmian - bez importu
    assert out[1].ok and not out[1].stats.get("epg_new_refs") and fakes.epg_imports == 1
    two = {"PL KANAL 1 HD": "Kanal1.pl", "PL KANAL 2 HD": "Kanal2.pl"}
    monkeypatch.setattr(worker.epg, "build_xmltv_index", lambda url, http, cache, cancel=None: dict(two))
    w.start(_req(opts), lambda p: None, out.append)            # doszedl kanal z programem TV
    assert out[2].ok and out[2].stats["epg_new_refs"] == 1 and fakes.epg_imports == 2
    two.pop("PL KANAL 1 HD")
    two["PL KANAL 2 HD"] = "Kanal2.inny"
    w.start(_req(opts), lambda p: None, out.append)            # mniej kanalow / inne id - bez importu
    assert out[3].ok and out[3].stats["epg_new_refs"] == 0 and fakes.epg_imports == 2


def test_gui_bridge_timer_auto_popup(fakes, opts, root, monkeypatch):
    popups = []
    monkeypatch.setattr(compat, "add_popup", lambda text, type_="info", timeout=10: popups.append((text, type_)))
    got = []
    bridge = worker.GuiBridge("auto", opts, True, got.append, got.append, use_timer=True)
    bridge.progress(model.Progress("live", 1, 2, "a"))
    bridge.progress(model.Progress("live", 2, 2, "b"))
    res = BuildResult(ok=True, changed=True, stats={"live_kept": 5},
                      files_written=[compat.path("/etc/enigma2/userbouquet.plmaker_live_ogolne.tv")])
    bridge.done(res)
    assert got == []                                           # nic poza watkiem GUI
    bridge.drain()                                             # to robi timer co 200 ms
    assert got[0].stage == "live" and got[0].done == 2         # tylko najnowszy postep
    assert got[-1] is res
    assert fakes.reloads == 1 and fakes.epg_imports == 1
    assert popups and "kanały 5" in popups[0][0] and popups[0][1] == "info"
    bridge.done(res)
    bridge.drain()
    assert fakes.reloads == 1                                  # wynik dostarczony tylko raz


def test_no_secrets_outside_bouquets(fakes, opts, root):
    log.register_secret(PASS)
    res, _ = worker.run_pipeline(_req(opts), lambda p: None, threading.Event())
    assert res.ok
    assert PASS not in repr(_req(opts))
    for path in _all_files(root):
        name = os.path.basename(path)
        if name.startswith("userbouquet.plmaker_") or name == "sources.json":
            continue
        with open(path, "rb") as f:
            assert PASS.encode() not in f.read(), path
    for w in res.warnings:
        assert PASS not in w
    tail = getattr(log, "tail", None)
    if tail is not None:
        try:
            lines = tail(500)
        except Exception:
            lines = []
        assert PASS not in "".join(lines)


def test_m3u_series_grouping(fakes, opts):
    eps = [Channel(name="Serial A S01E02", series_name="Serial A", season=1, episode=2, group="PL SERIALE", order=2,
                   source_kind=KIND_EPISODE),
           Channel(name="Serial B S01E01", series_name="Serial B", season=1, episode=1, group="PL SERIALE", order=3,
                   source_kind=KIND_EPISODE),
           Channel(name="Serial A S01E01", series_name="Serial A", season=1, episode=1, group="PL SERIALE", order=1,
                   source_kind=KIND_EPISODE),
           Channel(name="Serial A S02E01", series_name="Serial A", season=2, episode=1, group="PL SERIALE", order=4,
                   source_kind=KIND_EPISODE)]
    pairs = list(worker._m3u_series_pairs(eps, opts))
    assert [p[0].name for p in pairs] == ["Serial A", "Serial B"]
    assert [(e.season, e.episode) for e in pairs[0][1]] == [(1, 1), (1, 2), (2, 1)]
    assert all(e.series_id == pairs[0][0].series_id for e in pairs[0][1])


def test_filter_categories(fakes, opts):
    cats = [Category("1", "PL| FILMY", "vod"), Category("2", "EN MOVIES", "vod"), Category("3", "PL XXX", "vod")]
    assert [c.category_id for c in worker._filter_categories(cats, [], True, "skip")] == ["1"]
    assert [c.category_id for c in worker._filter_categories(cats, [], True, "separate")] == ["1", "3"]
    assert [c.category_id for c in worker._filter_categories(cats, ["2", "3"], True, "skip")] == ["2"]
    assert [c.category_id for c in worker._filter_categories(cats, [], False, "skip")] == ["1", "2"]


def test_fetch_categories_error_is_masked(fakes, opts, root, monkeypatch):
    log.register_secret(PASS)

    def boom(link, username="", password=""):
        raise model.SourceError("Nieprawidlowy link %s" % link)
    monkeypatch.setattr(worker.provider, "detect_source", boom)
    errors, done = [], []
    worker.get_worker().fetch_categories(SourceConfig(link=LINK), opts, "live", done.append, errors.append)
    assert not done and errors and PASS not in errors[0]


def test_fetch_categories_xtream(fakes, opts, root):
    errors, done = [], []
    worker.get_worker().fetch_categories(SourceConfig(link=LINK), opts, "vod", done.append, errors.append)
    assert not errors
    cats = done[0]
    assert [c.category_id for c in cats] == ["10", "11", "12"]
    assert cats[0].is_pl and not cats[1].is_pl and cats[2].is_adult


# ------------------------------------------------------------------ czesc 2: integracja (prawdziwe moduly)

M3U_SAMPLE = (
    "﻿#EXTM3U\r\n"
    '#EXTINF:-1 tvg-id="TVN24.pl" tvg-name="PL TVN24 HD" group-title="PL| INFORMACYJNE",PL TVN24 HD\r\n'
    "http://example.invalid:8080/live/testuser/testpass/101.ts\r\n"
    '#EXTINF:-1 tvg-id="TVN24.pl" group-title="PL| INFORMACYJNE",PL TVN24 RAW\r\n'
    "http://example.invalid:8080/live/testuser/testpass/102.ts\r\n"
    '#EXTINF:-1 group-title="PL| SPORT",PL EUROSPORT 1 RAW\r\n'
    "http://example.invalid:8080/live/testuser/testpass/103.ts\r\n"
    '#EXTINF:-1 group-title="PL| INFORMACYJNE",### PL| INFORMACYJNE ###\r\n'
    "http://example.invalid:8080/live/testuser/testpass/104.ts\r\n"
    '#EXTINF:-1 group-title="PL| FILMY LEKTOR",PL Film Testowy (2021)\r\n'
    "http://example.invalid:8080/movie/testuser/testpass/2001.mkv\r\n"
    '#EXTINF:-1 group-title="PL| SERIALE",Serial Testowy S01E01\r\n'
    "http://example.invalid:8080/series/testuser/testpass/3001.mp4\r\n"
    '#EXTINF:-1 group-title="PL| SERIALE",Serial Testowy S01E02\r\n'
    "http://example.invalid:8080/series/testuser/testpass/3002.mp4\r\n"
)


def _real_modules():
    for name in ("provider", "cleaner", "bouquet", "epg"):
        mod = pytest.importorskip("PLMaker." + name)
        if getattr(mod, "__file__", "") and not os.path.abspath(mod.__file__).startswith(os.path.abspath(_SRC)):
            pytest.skip("integracja tylko na module z src/PLMaker")


def test_integration_m3u_file(root, tmp_path, monkeypatch):
    _real_modules()
    m3u = tmp_path / "lista_testowa.m3u"
    m3u.write_bytes(M3U_SAMPLE.encode("utf-8"))
    log.register_secret(PASS)
    o = Options.defaults()
    o.epg_enabled = False
    o.picons_enabled = False
    o.vod_enabled = True
    o.series_enabled = True
    o.vod_only_pl = True
    o.series_only_pl = True
    req = worker.UpdateRequest(mode="manual", options=o, source=SourceConfig(link=str(m3u)))
    res, staged = worker.run_pipeline(req, lambda p: None, threading.Event())
    assert res.ok, res.error
    assert res.stats["live_kept"] >= 1
    assert any(p.kind == "live" for p in res.plans)
    files = _our_files(root)
    assert any(f.startswith("userbouquet.plmaker_live_") for f in files)
    assert "userbouquet.favourites.tv" in files["bouquets.tv"]
    for path in _all_files(root):
        name = os.path.basename(path)
        if name.startswith("userbouquet.plmaker_") or name == "sources.json" or path == str(m3u):
            continue
        with open(path, "rb") as f:
            assert PASS.encode() not in f.read(), path
    res2, _ = worker.run_pipeline(req, lambda p: None, threading.Event())
    assert res2.ok and res2.changed is False


def test_integration_m3u_categories(root, tmp_path):
    _real_modules()
    m3u = tmp_path / "lista_testowa.m3u"
    m3u.write_bytes(M3U_SAMPLE.encode("utf-8"))
    errors, done = [], []
    worker.Worker().fetch_categories(SourceConfig(link=str(m3u)), Options.defaults(), "vod", done.append, errors.append)
    assert not errors, errors
    assert [c.name for c in done[0]] == ["PL| FILMY LEKTOR"]


def test_integration_xtream_fake_http(root, request, monkeypatch):
    _real_modules()
    try:
        fake_http = request.getfixturevalue("fake_http")
    except pytest.FixtureLookupError:
        pytest.skip("brak fixture fake_http (conftest grupy A)")
    monkeypatch.setattr(worker.provider, "HttpClient", lambda options, cancel=None: fake_http)
    o = Options.defaults()
    o.epg_enabled = False
    o.picons_enabled = False
    req = worker.UpdateRequest(mode="manual", options=o, source=SourceConfig(
        link="http://example.invalid:8080", username=USER, password=PASS))
    res, _ = worker.run_pipeline(req, lambda p: None, threading.Event())
    assert res.ok, res.error
    assert res.stats["live_kept"] >= 1
    assert any(f.startswith("userbouquet.plmaker_live_") for f in _our_files(root))


# ------------------------------------------------------------------ 1.0.1: szczegoly podgladu

def test_preview_details_from_pipeline(fakes, opts, root):
    res, staged = worker.run_pipeline(_req(opts, apply=False), lambda p: None, threading.Event())
    assert res.ok, res.error
    d = worker.preview_details(res, max_names=2, max_no_epg=1)
    titles = [b[0] for b in d["bouquets"]]
    assert titles == [p.title for p in res.plans]
    live = [b for b in d["bouquets"] if b[1] == "live"][0]
    assert live[2] == 3 and len(live[3]) == 2
    assert d["epg_checked"] is True
    assert d["no_epg_count"] == 3 - res.stats["epg_mapped"]
    assert len(d["no_epg"]) == 1
    text = repr(d)
    assert PASS not in text and USER not in text and "http" not in text


def test_preview_details_other_and_no_epg():
    n = {"sid": 0}

    def ch(name, epg=False, radio=False):
        n["sid"] += 1
        c = Channel(name="PL " + name, stream_id=n["sid"], source_kind=KIND_LIVE, is_radio=radio)
        c.clean_name = name
        c.ref = ServiceRef(5002, n["sid"], 1, 1, 1)
        if epg:
            c.epg_ids["iptvepg"] = name + ".pl"
        return c
    a, b, r = ch("TVN", epg=True), ch("Kanal X"), ch("Radio Y", radio=True)
    others = [ch("Inny %d" % i) for i in range(12)]
    b_copy = copy.copy(b)                     # Ulubione to kopie (copy.copy) z tym samym ref
    res = BuildResult(ok=True, stats={"epg_mapped": 1, "epg_checked": 15}, plans=[
        BouquetPlan(key="ulubione", title="Ulubione", kind=KIND_LIVE, entries=[a, b_copy]),
        BouquetPlan(key="ogolne", title="Ogolne", kind=KIND_LIVE, entries=[a, b, r]),
        BouquetPlan(key="inne", title="Inne", kind=KIND_LIVE, entries=others)])
    d = worker.preview_details(res)
    assert d["other_title"] == "Inne" and len(d["other"]) == 12          # "Inne" w calosci
    assert d["bouquets"][2][2] == 12 and len(d["bouquets"][2][3]) == 8    # pierwsze 8 nazw
    assert d["no_epg_count"] == 13                                         # bez radia, bez duplikatu z Ulubionych
    assert "Kanal X" in d["no_epg"] and "Radio Y" not in d["no_epg"]



def test_preview_details_no_epg_by_design_counted_apart():
    # 2.1.7: kanaly 24/7 / VOD / wydarzen bez programu nie sa liczone jako "bez EPG" (falszywy alarm)
    n = {"sid": 0}

    def ch(name):
        n["sid"] += 1
        c = Channel(name="PL " + name, stream_id=n["sid"], source_kind=KIND_LIVE)
        c.clean_name = name
        c.ref = ServiceRef(5002, n["sid"], 1, 1, 1)
        return c
    entries = [ch("Kanal X"), ch("24/7 Bajki"), ch("Polsat VOD Akcja"), ch("UEFA 1")]
    res = BuildResult(ok=True, stats={"epg_mapped": 0, "epg_checked": 4}, plans=[
        BouquetPlan(key="ogolne", title="Ogolne", kind=KIND_LIVE, entries=entries)])
    d = worker.preview_details(res)
    assert d["no_epg_count"] == 1 and d["no_epg"] == ["Kanal X"]
    assert d["no_epg_expected"] == 3


def test_preview_details_donor_channel_not_counted_as_no_epg():
    # §17.8: kanal z ref_from ma program dawcy (map_channels go pomija, epg_ids puste)
    c = Channel(name="PL TVN HD", stream_id=1, source_kind=KIND_LIVE, ref_from="1:0:19:3DCD:640:13E:820000:0:0:0:")
    c.clean_name = "TVN HD"
    c.ref = ServiceRef(5002, 1, 1, 1, 1)
    res = BuildResult(ok=True, stats={"epg_mapped": 0, "epg_checked": 1}, plans=[
        BouquetPlan(key="ogolne", title="Ogolne", kind=KIND_LIVE, entries=[c])])
    d = worker.preview_details(res)
    assert d["no_epg_count"] == 0 and d["no_epg"] == []

def test_unique_refs_counts_favourite_copies_once():
    a = Channel(name="PL TVN", stream_id=1, source_kind=KIND_LIVE)
    a.ref = ServiceRef(5002, 1, 1, 1, 1)
    b = Channel(name="PL TVP", stream_id=2, source_kind=KIND_LIVE)
    b.ref = ServiceRef(5002, 2, 1, 1, 1)
    noref = Channel(name="X", stream_id=3, source_kind=KIND_LIVE)
    got = worker._unique_refs([a, b, copy.copy(a), noref, copy.copy(noref)])
    assert got[:2] == [a, b] and len(got) == 4                 # bez ref - liczone po id()


def test_preview_details_epg_disabled_and_none():
    assert worker.preview_details(None)["bouquets"] == []
    res = BuildResult(ok=True, stats={"epg_mapped": 0}, plans=[])
    assert worker.preview_details(res)["epg_checked"] is False
