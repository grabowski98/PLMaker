# -*- coding: utf-8 -*-
# PLMaker (eksperymentalne) - archiwum TV prosto z EPG Enigmy. Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# Integracja (OpenATV 7.5, sprawdzone w zrodlach Screens/EventView.py i InfoBarGenerics.py):
#  * PluginDescriptor WHERE_EVENTINFO "PLMaker: odtwórz z archiwum". EPGSelection w 7.5 sam nie listuje tych
#    wtyczek, ale z EPG przycisk INFO otwiera EventView, a jego MENU (doContext) wola
#    plugin(session=, service=<ServiceReference>, event=<eServiceEvent>, eventName=). Lista wtyczek EPG
#    w pasku (przycisk EPG/INFO) wola plugin(session=, servicelist=) - bez audycji: wtedy tylko podpowiedz.
#  * Kanal PLMaker = usluga IPTV z adresem /live/U/P/<id>.ts (albo /U/P/<id>) na hoscie biezacego zrodla Xtream.
#    Archiwum: tv_archive=1 w get_live_streams (PlayerClient.get_archive_channels), limit dni z
#    tv_archive_duration. Odtwarzanie: PlayerClient.resolve_catchup + ui_player.start_player (ta sama droga co
#    "Archiwum TV" w PLMaker Player; ui_player nie ma funkcji modulu dla archiwum - play_catchup() to cienka
#    otoczka na PlayerContext/start_player).
# Zasady: adres strumienia (login/haslo) nigdy do logow; zadnej sieci w watku GUI.
from __future__ import annotations

import re
import time
from typing import Optional

from . import compat, log
from . import player as pdata

_log = log.get_logger(__name__)

MENU_NAME = "PLMaker: odtwórz z archiwum"
MENU_DESCRIPTION = "Minioną audycję z kanału PLMaker odtwarza z archiwum dostawcy"
SETTING_KEY = "epg_catchup_enabled"
SETTING_LABEL = "Archiwum z EPG (INFO → MENU)"
MIN_AGE_S = 60                    # audycja musi trwac co najmniej minute (jak norm_epg_listings)
MATCH_TOLERANCE_S = 5 * 60        # dopasowanie audycji EPG Enigmy do listy archiwum panelu

NO_EVENT = "Wybierz minioną audycję w EPG, naciśnij INFO, a potem MENU → %s." % MENU_NAME
NOT_PLMAKER = "To nie jest kanał PLMaker z panelu Xtream – archiwum niedostępne."
NO_ARCHIVE = "Ten kanał nie ma archiwum u dostawcy."
FUTURE = "Ta audycja jeszcze się nie zaczęła – archiwum dotyczy tylko minionych audycji."
TOO_OLD = "Ta audycja jest starsza niż archiwum kanału (%d dni)."
NO_SOURCE = "Archiwum działa tylko ze źródłem Xtream (link, login i hasło w Ustawieniach PLMaker)."
FAILED = "Nie udało się włączyć audycji z archiwum. Sprawdź internet i spróbuj ponownie."

_LIVE_ID_RE = re.compile(r"/(\d+)(?:\.([A-Za-z0-9]{1,5}))?/?$")


# ====================================================================== wejscie: usluga i audycja

def ref_string(service) -> str:
    """eServiceReference / ServiceReference (Components) / str -> ciag referencji ('' gdy brak)."""
    if service is None:
        return ""
    if isinstance(service, str):
        return service
    inner = getattr(service, "ref", None)          # Components.ServiceReference.ServiceReference
    if inner is not None and not isinstance(service, str):
        try:
            return inner.toString()
        except Exception:  # noqa: BLE001
            pass
    try:
        return service.toString()
    except Exception:  # noqa: BLE001
        try:
            return str(service)
        except Exception:  # noqa: BLE001
            return ""


def _call(obj, name, default=None):
    fn = getattr(obj, name, None)
    if fn is None:
        return default
    try:
        return fn() if callable(fn) else fn
    except Exception:  # noqa: BLE001
        return default


def event_info(event) -> Optional[dict]:
    """eServiceEvent (albo slownik/krotka (event, service) z list EPG) -> {begin, duration, name, plot}."""
    if isinstance(event, (tuple, list)) and event:
        event = event[0]
    if event is None:
        return None
    if isinstance(event, dict):
        begin, dur = event.get("begin"), event.get("duration")
        name, plot = event.get("name", ""), event.get("plot", "")
    else:
        begin, dur = _call(event, "getBeginTime"), _call(event, "getDuration")
        name = _call(event, "getEventName", "") or ""
        plot = _call(event, "getShortDescription", "") or _call(event, "getExtendedDescription", "") or ""
    try:
        begin, dur = int(begin or 0), int(dur or 0)
    except (TypeError, ValueError):
        return None
    if begin <= 0 or dur <= 0:
        return None
    return {"begin": begin, "duration": dur, "name": str(name or "").strip() or "Audycja",
            "plot": str(plot or "").strip()}


def stream_id_from_ref(refstr, source) -> Optional[int]:
    """Numer kanalu Xtream z referencji uslugi IPTV na hoscie biezacego zrodla (None: obcy kanal/brak)."""
    info = pdata.parse_iptv_ref(refstr)
    if not info or info["kind"] != pdata.KIND_LIVE or source is None:
        return None
    base = (getattr(source, "base_url", "") or "").rstrip("/").lower()
    url = info["url"].split("?", 1)[0]
    if not base or not url.lower().startswith(base + "/"):
        return None
    m = _LIVE_ID_RE.search(url)
    return int(m.group(1)) if m else None


def channel_name_from_ref(refstr) -> str:
    info = pdata.parse_iptv_ref(refstr)
    return (info or {}).get("name", "") or ""


# ====================================================================== decyzja (bez sieci)

def _name_key(name: str) -> str:
    """Klucz nazwy jak w channels_index ('PL: TVN 7 ᴴᴰ ◉' i 'TVN 7 HD' -> ten sam klucz)."""
    try:
        from .failover import canonical_key
        return canonical_key(name or "")
    except Exception:  # noqa: BLE001
        return ""


def archive_channel(channels, stream_id, epg_id: str = "", name: str = "", arch_id=None,
                    names=()) -> Optional[dict]:
    """Kanal z archiwum dla kanalu z bukietu (B2, test na dekoderze 01.12.2026): bukiety biora najlepsza wersje
    jakosci, a archiwum ma czesto inna pozycja tego samego kanalu. Kolejnosc: ten sam numer, numer z
    channels_index ('arch'), ten sam program TV (epg_channel_id), ta sama znormalizowana nazwa."""
    chans = [ch for ch in channels or () if isinstance(ch, dict)]
    for want in (stream_id, arch_id):
        if want is None:
            continue
        for ch in chans:
            if ch.get("id") == want:
                return ch
    epg = (epg_id or "").strip().lower()
    if epg:
        for ch in chans:
            if (ch.get("epg_id") or "").strip().lower() == epg:
                return ch
    keys = [k for k in (_name_key(n) for n in (name,) + tuple(names or ()) if n) if k]
    if keys:
        for ch in chans:
            if _name_key(ch.get("name") or "") in keys:
                return ch
    return None


def index_archive_id(stream_id, index=None) -> Optional[int]:
    """Numer kanalu z archiwum zapisany przy budowie bukietow (channels_index.json, pole 'arch')."""
    if index is None:
        try:
            from . import settings
            index = settings.load_channels_index()
        except Exception:  # noqa: BLE001
            index = None
    if not isinstance(index, dict):
        return None
    for row in index.get("channels") or ():
        if isinstance(row, dict) and row.get("sid") == stream_id and row.get("arch") is not None:
            try:
                return int(row["arch"])
            except (TypeError, ValueError):
                return None
    return None


def find_archive_channel(client, stream_id, ref_name: str = "", index=None) -> Optional[dict]:
    """Watek roboczy: kanal z archiwum dla numeru z bukietu (dokladny albo inna wersja tego samego kanalu)."""
    channels = client.get_archive_channels()
    ch = archive_channel(channels, stream_id)
    if ch is not None:
        return ch
    arch = index_archive_id(stream_id, index)
    live = None
    getter = getattr(client, "get_live_stream", None)
    if callable(getter):
        try:
            live = getter(stream_id)
        except Exception as exc:  # noqa: BLE001
            _log.info("Archiwum z EPG: dane kanalu niedostepne: %s", log.mask(str(exc)))
    live = live or {}
    ch = archive_channel(channels, None, epg_id=live.get("epg_id", ""), name=live.get("name", ""),
                         arch_id=arch, names=(ref_name,))
    if ch is not None:
        _log.info("Archiwum z EPG: kanal %s bez archiwum - archiwum z wersji %s", stream_id, ch.get("id"))
    return ch


def catchup_item(channel: dict, ev: dict, now: Optional[float] = None, listings=None) -> tuple:
    """(pozycja catch-up dla Player albo None, komunikat odmowy). Pozycja ma te same pola co
    player.norm_epg_listings (start_str/duration_min -> player.catchup_url)."""
    now = time.time() if now is None else now
    if channel is None:
        return None, NO_ARCHIVE
    begin, stop = ev["begin"], ev["begin"] + ev["duration"]
    if begin > now - MIN_AGE_S:
        return None, FUTURE
    days = int(channel.get("days") or 0) or 7          # jak norm_epg_listings: brak liczby dni -> 7
    if begin < now - days * 86400:
        return None, TOO_OLD % days
    start_str = ""
    # panel podaje czas startu w swojej strefie: najlepiej wziac start_str z listy archiwum panelu
    for p in listings or ():
        if abs(int(p.get("start_ts") or 0) - begin) <= MATCH_TOLERANCE_S:
            start_str = p.get("start_str") or ""
            begin, stop = int(p["start_ts"]), int(p.get("stop_ts") or stop)
            break
    if not start_str:
        start_str = time.strftime("%Y-%m-%d:%H-%M", time.localtime(begin))
    item = {"kind": pdata.KIND_CATCHUP, "id": int(channel["id"]), "channel": channel.get("name", ""),
            "name": ev["name"], "plot": ev.get("plot", ""), "start_ts": begin, "stop_ts": stop,
            "start_str": start_str, "duration_min": max(1, (stop - begin + 59) // 60)}
    return item, ""


def resolve(client, refstr, ev, now=None) -> tuple:
    """Watek roboczy: (pozycja, komunikat). Lista kanalow z archiwum z lokalnej kopii (siec tylko gdy brak)."""
    sid = stream_id_from_ref(refstr, getattr(client, "source", None))
    if sid is None:
        return None, NOT_PLMAKER
    channel = find_archive_channel(client, sid, channel_name_from_ref(refstr))
    if channel is None:
        return None, NO_ARCHIVE
    item, why = catchup_item(channel, ev, now)
    if item is None:
        return None, why
    try:
        listings = client.get_archive_epg(channel, now=now)
    except Exception as exc:  # noqa: BLE001 - lista archiwum tylko poprawia strefe czasu
        _log.info("Archiwum z EPG: lista audycji niedostepna: %s", log.mask(str(exc)))
        listings = []
    return catchup_item(channel, ev, now, listings)


# ====================================================================== odtwarzanie

def play_catchup(session, client, item, store=None):
    """Cienka otoczka na sciezke PlayerScreen.playCatchup bez ekranu listy: resolve_catchup w tle
    (format /timeshift/ albo timeshift.php), potem ui_player.start_player; po wyjsciu powrot do kanalu."""
    from . import ui_player, uisafe
    prev = ui_player._current_service(session)
    ctx = ui_player.PlayerContext(session, client, store or pdata.get_store(), prev,
                                  account=pdata.cached_account())

    def closed(*args):
        client.cancel.set()
        ui_player.restore_service(session, prev)

    def done(resolved):
        ui_player.start_player(session, ctx, [resolved], 0, 0, callback=closed)

    def failed(exc):
        _log.info("Archiwum z EPG: %s", log.mask(str(exc)))
        uisafe.show_error(session, FAILED)

    compat.run_in_thread(client.resolve_catchup, item, on_done=uisafe.guard(done, "archiwum z EPG", session),
                         on_error=uisafe.guard(failed, "archiwum z EPG", session))
    return ctx


def _info(session, text):
    from . import uisafe
    try:
        from Screens.MessageBox import MessageBox
    except ImportError:
        _log.info("Archiwum z EPG: %s", text)
        return
    uisafe.open_screen(session, None, MessageBox, text, MessageBox.TYPE_INFO, timeout=8)


def eventinfo_handler(session, service=None, event=None, **kwargs):
    """fnc dla WHERE_EVENTINFO. EventView: (session, service, event, eventName); pasek EPG: (session,
    servicelist) - bez audycji tylko podpowiedz."""
    from .recorder import FEATURE_OFF, _feature_on
    if not _feature_on("epg_catchup"):
        _info(session, FEATURE_OFF)               # wpis w menu zostaje do restartu Enigmy
        return
    ev = event_info(event if event is not None else kwargs.get("selectedevent"))
    if ev is None:
        _info(session, NO_EVENT)
        return
    refstr = ref_string(service)
    if not refstr:
        _info(session, NOT_PLMAKER)
        return
    source = pdata.load_source()
    if source is None:
        _info(session, NO_SOURCE)
        return
    if stream_id_from_ref(refstr, source) is None:
        _info(session, NOT_PLMAKER)
        return
    client = pdata.PlayerClient(source, options=pdata.load_options())

    def done(res):
        item, why = res
        if item is None:
            _info(session, why)
            return
        _log.info("Archiwum z EPG: kanal %s, start %s, %d min", item["id"], item["start_str"],
                  item["duration_min"])
        play_catchup(session, client, item)

    def failed(exc):
        _log.info("Archiwum z EPG: %s", log.mask(str(exc)))
        _info(session, FAILED)

    from . import uisafe
    compat.run_in_thread(resolve, client, refstr, ev, on_done=uisafe.guard(done, "archiwum z EPG", session),
                         on_error=uisafe.guard(failed, "archiwum z EPG", session))


def enabled(options=None) -> bool:
    opts = options if options is not None else pdata.load_options()
    return bool(getattr(opts, SETTING_KEY, True))


def plugin_descriptors(PD, options=None) -> list:
    """Wpisy do Plugins(): [PD(WHERE_EVENTINFO)] gdy wlaczone (ustawienie epg_catchup_enabled)."""
    if not enabled(options) or not hasattr(PD, "WHERE_EVENTINFO"):
        return []
    return [PD(name=MENU_NAME, description=MENU_DESCRIPTION, where=PD.WHERE_EVENTINFO, fnc=eventinfo_handler)]
