# -*- coding: utf-8 -*-
# PLMaker - logger /tmp/plmaker.log z rotacja i maskowaniem sekretow (GPL-2.0-or-later)
# Copyright (C) 2026 Grabowski98
from __future__ import annotations

import logging
import logging.handlers
import os
import re
import tempfile
import threading

from . import compat

BASE_NAME = "PLMaker"
MAX_BYTES = 512 * 1024
BACKUP_COUNT = 1
LOG_FORMAT = "%(asctime)s %(levelname).1s %(name)s: %(message)s"

_secrets = set()
_secrets_lock = threading.Lock()
_setup_lock = threading.Lock()
_handler = None

# ---------------------------------------------------------------- maskowanie

_QUERY_RE = re.compile(r"(?i)(?<![\w-])(username|password|user|pass|passwd|pwd|token)=([^&\s\"'#<>]+)")
_PATH_RE = re.compile(r"(?i)/(live|movie|series|timeshift|playlist)/([^/\s?#\"'<>]+)/([^/\s?#\"'<>]+)/")
_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)([^/\s:@\"'<>]+):([^/\s@\"'<>]+)@")
# ukryty Xtream bez prefiksu: http://host:port/USER/PASS/123(.ts)
_HIDDEN_RE = re.compile(r"(?i)(\b[a-z][a-z0-9+.\-]*://[^/\s\"'<>]+)/([^/\s?#\"'<>]+)/([^/\s?#\"'<>]+)/(\d+(?:\.[a-z0-9]{1,5})?)(?=$|[\s?#\"'<>])")

_QUERY_PLACEHOLDER = {"username": "u", "user": "u", "password": "p", "pass": "p",
                      "passwd": "p", "pwd": "p", "token": "t"}


def register_secret(value: str) -> None:
    """Dokladne wartosci do zamaskowania (login, haslo). Ignoruje krotsze niz 2 znaki."""
    if value is None:
        return
    value = str(value)
    if len(value) < 2:
        return
    try:
        from urllib.parse import quote
        variants = {value, quote(value, safe=""), quote(value)}
    except Exception:  # pragma: no cover
        variants = {value}
    with _secrets_lock:
        for v in variants:
            if len(v) >= 2:
                _secrets.add(v)


def clear_secrets() -> None:
    with _secrets_lock:
        _secrets.clear()


def _query_sub(m):
    key = m.group(1)
    return "%s=%s***" % (key, _QUERY_PLACEHOLDER.get(key.lower(), "x"))


def mask(text) -> str:
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    if not text:
        return text
    with _secrets_lock:
        secrets = sorted(_secrets, key=len, reverse=True)
    for s in secrets:
        if s in text:
            text = text.replace(s, "***")
    text = _QUERY_RE.sub(_query_sub, text)
    text = _PATH_RE.sub(lambda m: "/%s/u***/p***/" % m.group(1), text)
    text = _USERINFO_RE.sub(lambda m: "%su***:p***@" % m.group(1), text)
    text = _HIDDEN_RE.sub(lambda m: "%s/u***/p***/%s" % (m.group(1), m.group(4)), text)
    # komunikaty wyjatkow requests/urllib3: "... with url: /lista.m3u?key=SEKRET (Caused by ...)"
    text = _EXC_URL_RE.sub(lambda m: m.group(1) + "***", text)
    return text


_EXC_URL_RE = re.compile(r"(?i)(\burl:\s*)(?!\*\*\*)[^\s()'\"]+")
_TECH_TOKENS_RE = re.compile(r"(?i)m3u8?|mp4|mkv|h26[45]|x26[45]")


def looks_secret(segment: str) -> bool:
    """Heurystyka: czy segment sciezki/wartosc parametru wyglada na token/haslo (cyfry poza
    'm3u8'/'mp4' itp. albo bardzo dlugi ciag). Uzywana dla dowolnych linkow M3U."""
    try:
        from urllib.parse import unquote
        s = unquote(segment or "")
    except Exception:  # pragma: no cover
        s = segment or ""
    if len(s) < 4:
        return False
    core = _TECH_TOKENS_RE.sub("", s)
    if re.search(r"\d", core):
        return True
    return len(s) >= 20


_PATH_TECH_TOKENS = ("m3u_plus", "m3u", "m3u8", "ts", "hls", "mpegts")


def link_path_credentials(link) -> list:
    """Login/haslo zapisane w sciezce linku (oryginal i po unquote), niezaleznie od looks_secret:
    http://host:port/USER/PASS (jak galaz e detect_source) i XUI http://host:port/playlist/USER/PASS/m3u_plus.
    Pomija tokeny techniczne (m3u_plus, m3u8, ts...) i wartosci krotsze niz 2 znaki."""
    try:
        from urllib.parse import unquote, urlsplit
        parts = urlsplit(str(link or "").strip())
    except ValueError:
        return []
    if not parts.scheme or not parts.netloc:
        return []
    segs = [s for s in parts.path.split("/") if s]
    if len(segs) == 2 and "." not in segs[1] and not parts.query:
        picked = segs
    elif len(segs) >= 3 and segs[0].lower() == "playlist":
        picked = segs[1:3]
    else:
        return []
    out = []
    for seg in picked:
        if len(seg) < 2 or seg.lower() in _PATH_TECH_TOKENS:
            continue
        for v in (seg, unquote(seg)):
            if len(v) >= 2 and v not in out:
                out.append(v)
    return out


def mask_link(url) -> str:
    """Do wyswietlania linku zrodla (UI, log): bez query, a gdy sciezka wyglada na zawierajaca token
    (np. http://h/playlist/AbC123xyz/m3u_plus) albo login/haslo (http://h/USER/PASS) - tylko
    scheme://host:port/***."""
    text = mask_url(url)
    try:
        from urllib.parse import urlsplit
        raw = str(url or "")
        parts = urlsplit(raw)
        if not parts.scheme or not parts.netloc:
            return text
        segs = [s for s in parts.path.split("/") if s]
        values = []
        for item in (parts.query or "").split("&"):
            if "=" in item:
                values.append(item.split("=", 1)[1])
        if link_path_credentials(raw) or any(looks_secret(s) for s in segs + values):
            host = parts.hostname or ""
            if ":" in host:
                host = "[%s]" % host
            port = ":%d" % parts.port if parts.port else ""
            return "%s://%s%s/***" % (parts.scheme.lower(), host, port)
    except ValueError:
        return text
    return text


def mask_url(url) -> str:
    """mask() + obciecie do scheme://host:port/sciezka (bez query i fragmentu)."""
    text = mask(url)
    for sep in ("?", "#"):
        idx = text.find(sep)
        if idx >= 0:
            text = text[:idx]
    return text


# ---------------------------------------------------------------- handler

class MaskingFilter(logging.Filter):
    """Maskuje komunikat (z argumentami) przed zapisem."""

    def filter(self, record):
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        record.msg = mask(msg)
        record.args = None
        return True


class _MaskingFormatter(logging.Formatter):
    def format(self, record):
        return mask(super().format(record))


class _PrivateRotatingHandler(logging.handlers.RotatingFileHandler):
    """RotatingFileHandler z plikami 0600."""

    def _open(self):
        stream = super()._open()
        try:
            os.chmod(self.baseFilename, 0o600)
        except OSError:
            pass
        return stream

    def doRollover(self):
        super().doRollover()
        for p in (self.baseFilename + ".1",):
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass


def _target_path() -> str:
    return compat.path(compat.LOG_FILE)


class _LazyLogHandler(logging.Handler):
    """Otwiera plik przy pierwszym wpisie i po zmianie compat.set_root (testy)."""

    fallback_name = "plmaker.log"
    max_bytes = MAX_BYTES

    def _target(self) -> str:
        return _target_path()

    def __init__(self):
        super().__init__()
        self._inner = None
        self._inner_path = None
        self.addFilter(MaskingFilter())
        self.setFormatter(_MaskingFormatter(LOG_FORMAT))

    def _make_inner(self, p):
        d = os.path.dirname(p)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        h = _PrivateRotatingHandler(p, maxBytes=self.max_bytes, backupCount=BACKUP_COUNT,
                                    encoding="utf-8", delay=False)
        h.setFormatter(self.formatter)
        return h

    def current_path(self):
        return self._inner_path

    def _ensure(self):
        want = self._target()
        if self._inner is not None and self._inner_path == want:
            return self._inner
        self.close_inner()
        for p in (want, os.path.join(tempfile.gettempdir(), self.fallback_name)):
            try:
                self._inner = self._make_inner(p)
                # przy fallbacku tez zapamietujemy `want`, aby nie probowac ponownie przy kazdym wpisie
                self._inner_path = want
                self._real_path = p
                return self._inner
            except OSError:
                continue
        self._inner = None
        self._inner_path = want
        self._real_path = None
        return None

    def close_inner(self):
        if self._inner is not None:
            try:
                self._inner.close()
            except Exception:
                pass
        self._inner = None
        self._inner_path = None

    def emit(self, record):
        try:
            self.acquire()
            try:
                inner = self._ensure()
                if inner is None:
                    return
                if self.formatter is not inner.formatter:
                    inner.setFormatter(self.formatter)
                inner.emit(record)
            finally:
                self.release()
        except Exception:  # pragma: no cover - logowanie nigdy nie wywraca pluginu
            pass

    def close(self):
        self.close_inner()
        super().close()

    def real_path(self):
        return getattr(self, "_real_path", None)


class _ErrorLogHandler(_LazyLogHandler):
    """Kopia ostrzezen i bledow na flashu (maly plik z rotacja) - /tmp znika po restarcie."""

    fallback_name = "plmaker-errors.log"
    max_bytes = 64 * 1024

    def __init__(self):
        super().__init__()
        self.setLevel(logging.WARNING)

    def _target(self) -> str:
        return compat.path(compat.ERROR_LOG_FILE)


def _setup():
    global _handler
    with _setup_lock:
        if _handler is not None:
            return
        base = logging.getLogger(BASE_NAME)
        base.propagate = False
        if base.level == logging.NOTSET:
            base.setLevel(logging.INFO)
        _handler = _LazyLogHandler()
        base.addHandler(_handler)
        base.addHandler(_ErrorLogHandler())


def get_logger(name: str = "PLMaker") -> logging.Logger:
    """Logger pluginu. Nazwy modulow (np. Plugins.Extensions.PLMaker.provider) -> PLMaker.provider."""
    _setup()
    short = (name or BASE_NAME).rsplit(".", 1)[-1]
    if short in (BASE_NAME, "__init__", "__main__", ""):
        return logging.getLogger(BASE_NAME)
    return logging.getLogger(BASE_NAME + "." + short)


def set_level(level: str) -> None:
    _setup()
    lvl = logging.DEBUG if str(level).lower() == "debug" else logging.INFO
    logging.getLogger(BASE_NAME).setLevel(lvl)


def log_path() -> str:
    """Faktyczna sciezka pliku logu (po ewentualnym fallbacku)."""
    _setup()
    rp = _handler.real_path() if _handler is not None else None
    return rp or _target_path()


def flush() -> None:
    if _handler is not None and _handler._inner is not None:
        try:
            _handler._inner.flush()
        except Exception:
            pass


def tail(lines: int = 300) -> list:
    """Ostatnie linie logu (zamaskowane) dla ekranu About."""
    flush()
    p = log_path()
    data = b""
    try:
        size = os.path.getsize(p)
        with open(p, "rb") as f:
            f.seek(max(0, size - 256 * 1024))
            data = f.read()
    except OSError:
        data = b""
    if not data:
        old = p + ".1"
        try:
            with open(old, "rb") as f:
                data = f.read()[-256 * 1024:]
        except OSError:
            return []
    text = data.decode("utf-8", errors="replace")
    out = [mask(x) for x in text.splitlines()]
    if lines and lines > 0:
        out = out[-int(lines):]
    return out
