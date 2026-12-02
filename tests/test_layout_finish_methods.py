# OpenATV Screen.applySkin wywoluje exec() na kazdym elemencie onLayoutFinish, ktory nie jest metoda
# powiazana - lambda/funkcja konczy sie TypeError. Pilnujemy, by w kodzie byly tylko self.<metoda>.
import ast
import pathlib
import types

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "PLMaker"


def test_on_layout_finish_only_bound_methods():
    bad = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("append", "insert")):
                continue
            target = node.func.value
            if not (isinstance(target, ast.Attribute) and target.attr == "onLayoutFinish"):
                continue
            arg = node.args[-1] if node.args else None
            ok = (isinstance(arg, ast.Attribute) and isinstance(arg.value, ast.Name)
                  and arg.value.id == "self")
            if not ok:
                bad.append("%s:%d" % (path.name, node.lineno))
    assert not bad, "onLayoutFinish dostaje cos innego niz metode ekranu: %s" % bad


# openATV 8.0: ten sam exec() jest tez w Screen.screenContentChanged (onContentChanged). self.<nazwa> musi
# byc zwykla metoda klasy (staticmethod/property/atrybut z lambda tez trafilyby do exec()).
EXEC_LISTS = ("onLayoutFinish", "onContentChanged")


def _classes():
    found = {}
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef):
                found.setdefault(node.name, []).append(node)
    return found


def _plain_method(classes, cls_name, name, seen=()):
    for cls in classes.get(cls_name, []):
        for item in cls.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == name:
                return not item.decorator_list
            if isinstance(item, (ast.Assign, ast.AnnAssign)):
                targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                if any(isinstance(t, ast.Name) and t.id == name for t in targets):
                    return False
        for base in cls.bases:
            bname = base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
            if bname and bname not in seen and bname in classes:
                res = _plain_method(classes, bname, name, seen + (bname,))
                if res is not None:
                    return res
    return None


def test_exec_lists_get_plain_methods_of_the_screen():
    classes = _classes()
    bad = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for cls in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
            for node in ast.walk(cls):
                where = "%s:%d" % (path.name, getattr(node, "lineno", 0))
                if isinstance(node, (ast.AugAssign, ast.Assign)):
                    targets = [node.target] if isinstance(node, ast.AugAssign) else node.targets
                    for t in targets:
                        if isinstance(t, ast.Attribute) and t.attr in EXEC_LISTS:
                            if isinstance(node, ast.AugAssign) or (isinstance(node.value, ast.List)
                                                                   and node.value.elts):
                                bad.append(where)       # += / [lambda...] omija sprawdzanie append
                    continue
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in ("append", "insert", "extend")
                        and isinstance(node.func.value, ast.Attribute) and node.func.value.attr in EXEC_LISTS):
                    continue
                arg = node.args[-1] if node.args else None
                if not (node.func.attr != "extend" and isinstance(arg, ast.Attribute)
                        and isinstance(arg.value, ast.Name) and arg.value.id == "self"
                        and _plain_method(classes, cls.name, arg.attr)):
                    bad.append(where)
    assert not bad, "lista z exec() w Screen dostaje cos innego niz zwykla metode ekranu: %s" % bad


def test_epg_progress_starts_timer_after_layout():
    from PLMaker import ui
    scr = ui.PLMakerEpgProgress.__new__(ui.PLMakerEpgProgress)
    started = []

    class T:
        def start(self, ms, single):
            started.append((ms, single))
    scr._timer = T()
    scr._startPolling()
    assert started == [(ui.PLMakerEpgProgress.POLL_MS, False)]


def test_epg_progress_bar_counts_sources_not_ticks():
    from PLMaker import ui
    vals = []

    class Bar:
        def setValue(self, v):
            vals.append(v)

    class Lbl:
        def setText(self, t):
            pass

    class Fake(dict):
        _total, _ticks = 0, 5
    scr = Fake(progress=Bar(), counter=Lbl())
    for left in (3, 3, 2, 1, 0, 0):
        ui.PLMakerEpgProgress._setSourceProgress(scr, left)
    assert vals == [0, 0, 25, 50, 75, 75]          # nigdy nie zaczyna od nowa


def test_epg_now_while_import_running_only_opens_progress(monkeypatch):
    # zolty "Pobierz program teraz" w trakcie importu: samo okno postepu, bez drugiego pelnego importu
    from PLMaker import epg, ui, uisafe
    opened, calls = [], []
    monkeypatch.setattr(uisafe, "open_screen", lambda session, cb, cls, *a, **kw: opened.append(cls))
    monkeypatch.setattr(epg, "trigger_import", lambda retry_if_running=True: calls.append(retry_if_running) or True)
    scr = types.SimpleNamespace(session=None)
    monkeypatch.setattr(epg, "import_status", lambda: (True, ""))
    ui.PLMakerSetupPage._epgNow(scr)
    assert calls == [] and opened == [ui.PLMakerEpgProgress]
    monkeypatch.setattr(epg, "import_status", lambda: (False, ""))
    ui.PLMakerSetupPage._epgNow(scr)
    assert calls == [False] and opened == [ui.PLMakerEpgProgress] * 2
