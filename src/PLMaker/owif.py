# -*- coding: utf-8 -*-
# PLMaker (EKSPERYMENTALNE) - panel WWW w menu OpenWebif "Dodatki" pod /plmaker.
# Licencja: GPL-2.0-or-later
# Copyright (C) 2026 Grabowski98
#
# OpenWebif (E2OpenPlugins, pluginshook.src -> Plugins/Extensions/WebInterface/WebChilds/Toplevel.py):
#   addExternalChild((Link, Resource, Name, Version, HasGUI[, WebTarget]))
# httpserver.buildRootTree() robi root.putChild2(Link, Resource) dla kazdego wpisu, a controllers/base.py
# dodaje do menu "Dodatki" (Extras) wpisy z HasGUI == True (bez WebTarget "_self": nowa karta, 'nw'='1').
# Rejestracja musi nastapic przed startem serwera OpenWebif (jego sessionstart) - dlatego z Plugins().
# Serwer OpenWebif dziala na porcie 80/443 (takze za proxy), wiec panel jest pod http(s)://dekoder/plmaker/.
# Zabezpieczenia jak na osobnym porcie (webui.Panel): tylko LAN, PIN, CSRF, Origin, ciasteczko Path=/plmaker;
# dodatkowo ewentualne logowanie samego OpenWebif (AuthResource obejmuje wszystkie podstrony).
# Brak OpenWebif -> nic (bez komunikatu). Wylaczenie opcji w trakcie pracy -> /plmaker odpowiada 404
# (wpisu w menu OpenWebif nie da sie usunac bez restartu).
from __future__ import annotations

from typing import Optional

from . import __version__, log

_log = log.get_logger(__name__)

CHILD = "plmaker"
TITLE = "PLMaker"
TOPLEVEL_MODULE = "Plugins.Extensions.WebInterface.WebChilds.Toplevel"

_state = {"registered": False, "resource": None}


def _resource_base():
    try:
        from twisted.web import resource
        return resource.Resource
    except ImportError:         # PC/testy bez Twisted
        return object


def make_resource():
    """Zasob Twisted (isLeaf: /plmaker/... w calosci do Panel.handle)."""
    from . import webui
    base = _resource_base()

    class PLMakerOwifResource(base):
        isLeaf = True

        def __init__(self):
            if base is not object:
                base.__init__(self)

        def render(self, request):
            if not webui.owif_active():
                request.setResponseCode(404)
                request.setHeader(b"Content-Type", b"text/plain; charset=utf-8")
                return "Panel PLMaker jest wyłączony.".encode("utf-8")
            return webui.render_twisted(webui.owif_panel(), request)

    return PLMakerOwifResource()


def _add_external_child():
    import importlib
    mod = importlib.import_module(TOPLEVEL_MODULE)
    return getattr(mod, "addExternalChild")


def register(extras: Optional[dict] = None) -> bool:
    """Plugins(): jednorazowa rejestracja w OpenWebif, gdy panel WWW i opcja menu OpenWebif sa wlaczone."""
    from . import webui
    if _state["registered"]:
        return True
    try:
        if not webui.owif_active(extras):
            return False
    except Exception as exc:  # noqa: BLE001
        _log.debug("OpenWebif: ustawienia: %s", log.mask(str(exc)))
        return False
    try:
        add = _add_external_child()
    except Exception:  # noqa: BLE001 - brak OpenWebif: po cichu
        return False
    try:
        res = make_resource()
        ret = add((CHILD, res, TITLE, __version__, True))
    except Exception as exc:  # noqa: BLE001
        _log.warning("OpenWebif: rejestracja /%s nie powiodla sie: %s", CHILD, log.mask(str(exc)))
        return False
    if ret is False:
        _log.info("OpenWebif: sciezka /%s juz zajeta", CHILD)
        return False
    _state.update(registered=True, resource=res)
    webui._owif["registered"] = True
    _log.info("Panel WWW w menu OpenWebif (Dodatki): /%s", CHILD)
    return True


def is_registered() -> bool:
    return bool(_state["registered"])
