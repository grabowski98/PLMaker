# -*- coding: utf-8 -*-
# Copyright (C) 2026 Grabowski98
# Straznik: ekran Enigma2 (Screen dziedziczy po dict i GUISkin) nie moze nadpisywac metod dict ani wewnetrznych
# pol/metod Screen atrybutami. 30.11.2026: self.items = [...] w ekranie Playera wywracal Enigme (BSOD w
# Screen.deleteGUIScreen -> self.items()). Lista wg OpenATV 7.5 lib/python/Screens/Screen.py i StartEnigma.py.
import ast
import os

SRC = os.path.join(os.path.dirname(__file__), "..", "src", "PLMaker")

DICT_METHODS = {"items", "keys", "values", "get", "pop", "popitem", "update", "clear", "copy", "setdefault",
                "fromkeys"}
# pola ustawiane przez Screen.__init__ / GUISkin / Session (dialog.callback, returnValue, isTmp)
SCREEN_ATTRS = {"session", "parent", "mandatoryWidgets", "ignoreWidgets", "onFirstExecBegin", "onExecBegin",
                "onExecEnd", "onClose", "onLayoutFinish", "onShown", "onShow", "onHide", "execing", "shown",
                "alreadyShown", "renderer", "helpList", "closeOnNextExec", "standAlone", "keyboardMode", "desktop",
                "instance", "summaries", "screenPath", "screenTitle", "screenImage", "activeComponents",
                "additionalWidgets", "skinAttributes", "callback", "returnValue", "isTmp", "title", "image"}
SCREEN_METHODS = {"execBegin", "execEnd", "doClose", "close", "show", "hide", "isAlreadyShown", "getStandAlone",
                  "setStandAlone", "setTitle", "getTitle", "getScreenPath", "checkImage", "setImage", "getImage",
                  "callHelpAction", "showHelp", "setFocus", "setKeyboardModeNone", "setKeyboardModeAscii",
                  "saveKeyboardMode", "restoreKeyboardMode", "setDesktop", "setAnimationMode", "getRelatedScreen",
                  "callLater", "applySkin", "createGUIScreen", "deleteGUIScreen", "createSummary", "addSummary",
                  "removeSummary"}
FORBIDDEN_ASSIGN = DICT_METHODS | SCREEN_ATTRS | SCREEN_METHODS
# metod Screen/dict nie wolno nadpisywac definicja (def) - wyjatki: zamierzone nadpisania
FORBIDDEN_DEF = DICT_METHODS | (SCREEN_METHODS - {"createSummary", "setTitle"})
ALLOWED_DEF = {("uisafe.py", "SafeScreen", "close")}
# klasy wspolpracujace z ekranem (domieszki): sprawdzane tak samo
MIXINS = {"_Base", "_StepMixin", "PlayerMixin", "SafeScreen"}


def _all_classes(tree):
    return dict((n.name, n) for n in ast.walk(tree) if isinstance(n, ast.ClassDef))


def _screen_classes(tree):
    names = _all_classes(tree)
    screens = set(n for n in names if n in MIXINS)
    changed = True
    while changed:
        changed = False
        for name, node in names.items():
            if name in screens or name.startswith("_Fake") or name == "SessionHost":
                continue
            for b in node.bases:
                bn = b.id if isinstance(b, ast.Name) else getattr(b, "attr", "")
                if bn == "Screen" or bn in screens or bn.endswith("Screen") or bn in ("MoviePlayer",):
                    screens.add(name)
                    changed = True
                    break
    return [names[n] for n in screens]


def _sources():
    for fn in sorted(os.listdir(SRC)):
        if fn.endswith(".py"):
            with open(os.path.join(SRC, fn), encoding="utf-8") as fh:
                yield fn, ast.parse(fh.read())


def _self_assignments(cls):
    for node in ast.walk(cls):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                for el in (t.elts if isinstance(t, ast.Tuple) else [t]):
                    if isinstance(el, ast.Attribute) and isinstance(el.value, ast.Name) and el.value.id == "self":
                        yield el.attr, node.lineno


def test_screen_classes_found():
    found = set()
    for _fn, tree in _sources():
        found.update(c.name for c in _screen_classes(tree))
    for name in ("PlayerScreen", "DetailScreen", "NextEpisodeScreen", "PLMakerMainMenu", "PLMakerSetupPage",
                 "PLMakerGroupPage", "PLMakerProgress", "PLMakerUpdate", "WizardLinkStep", "PLMakerChecklist"):
        assert name in found, name


def test_no_screen_shadows_dict_methods():
    bad = []
    for fn, tree in _sources():
        for cls in _screen_classes(tree):
            for attr, line in _self_assignments(cls):
                if attr in DICT_METHODS:
                    bad.append("%s:%s.%s (linia %d)" % (fn, cls.name, attr, line))
    assert not bad, "Ekran nadpisuje metode dict: " + ", ".join(bad)


def test_no_screen_overwrites_enigma_internals():
    """self.session/instance/onClose/close/show/... = ... psuje Screen (doClose, execBegin, Session.close)."""
    bad = []
    for fn, tree in _sources():
        for cls in _screen_classes(tree):
            for attr, line in _self_assignments(cls):
                if attr in FORBIDDEN_ASSIGN:
                    bad.append("%s:%s.%s (linia %d)" % (fn, cls.name, attr, line))
    assert not bad, "Ekran nadpisuje pole/metode Enigmy: " + ", ".join(bad)


def test_no_screen_redefines_core_methods():
    bad = []
    for fn, tree in _sources():
        for cls in _screen_classes(tree):
            for node in cls.body:
                if isinstance(node, ast.FunctionDef) and node.name in FORBIDDEN_DEF | {"close"} and \
                        (fn, cls.name, node.name) not in ALLOWED_DEF:
                    bad.append("%s:%s.%s (linia %d)" % (fn, cls.name, node.name, node.lineno))
    assert not bad, "Ekran nadpisuje metode Screen/dict: " + ", ".join(bad)


def test_screens_use_safe_close_mixin():
    """Kazdy modalny ekran PLMaker (poza odtwarzaczem na MoviePlayer) ma SafeScreen PRZED Screen."""
    bad = []
    for fn, tree in _sources():
        for name, node in _all_classes(tree).items():
            bases = [b.id if isinstance(b, ast.Name) else getattr(b, "attr", "") for b in node.bases]
            if "Screen" in bases and not name.startswith("_Fake") and name not in ("SeekInfoScreen",) \
                    and "InfoBarBase" not in bases:
                if "SafeScreen" not in bases or bases.index("SafeScreen") > bases.index("Screen"):
                    bad.append("%s:%s" % (fn, name))
    assert not bad, "Brak SafeScreen: " + ", ".join(bad)


def test_no_raw_session_open_in_ui():
    """Ekrany otwieraja dialogi przez uisafe.open_screen (watek GUI, odroczenie gdy sesja nie jest w exec)."""
    bad = []
    for fn, tree in _sources():
        if not fn.startswith("ui"):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and \
                    node.func.attr in ("open", "openWithCallback"):
                owner = node.func.value
                name = owner.attr if isinstance(owner, ast.Attribute) else getattr(owner, "id", "")
                if name == "session" and fn != "uisafe.py":
                    bad.append("%s:%d" % (fn, node.lineno))
    assert not bad, "Bezposrednie session.open: " + ", ".join(bad)
