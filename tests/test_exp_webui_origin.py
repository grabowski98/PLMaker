# -*- coding: utf-8 -*-
# Copyright (C) 2026 Grabowski98
# 01.12.2026 na telefonie (Brave): logowanie PIN-em -> "Nieprawidlowe pochodzenie zapytania" (Origin: null).
from PLMaker import webui


def _req(origin, site):
    h = {"Host": "192.168.1.10:8780"}
    if origin is not None:
        h["Origin"] = origin
    if site is not None:
        h["Sec-Fetch-Site"] = site
    return webui.Request("POST", "/login", headers=h, body=b"pin=000000", client_ip="10.0.10.5")


def test_null_origin_same_site_is_accepted():
    p = webui.Panel(pin="123456")
    assert p._origin_ok(_req("null", "same-origin"))


def test_null_origin_cross_site_is_rejected():
    p = webui.Panel(pin="123456")
    assert not p._origin_ok(_req("null", "cross-site"))
    assert not p._origin_ok(_req("null", None))


def test_matching_origin_ok_and_foreign_rejected():
    p = webui.Panel(pin="123456")
    assert p._origin_ok(_req("http://192.168.1.10:8780", None))
    assert not p._origin_ok(_req("http://evil.example", "cross-site"))


def test_referrer_policy_same_origin():
    assert ("Referrer-Policy", "same-origin") in webui.SECURITY_HEADERS
